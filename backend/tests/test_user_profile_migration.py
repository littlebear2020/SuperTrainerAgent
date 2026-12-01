"""users 资料字段迁移：username / avatar_url / must_change_password + lower(username) 唯一索引。

计划：docs/plans/2026-11-28-user-account-system-plan.md Task 1。

SQLAlchemy 的 SQLite 反射会跳过表达式索引，所以索引存在与否一律经 ``sqlite_master`` 断言；
``test_user_profile_revision_upgrades_previous_head`` 升到 **head** 后再查一次索引，兼作日后
对 ``users`` 做 SQLite batch 重建的 revision 静默丢索引的回归哨兵。
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command as alembic_command
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine.url import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateIndex

import deerflow.persistence.models  # noqa: F401 — populate Base.metadata
from app.gateway.auth.models import User
from app.gateway.auth.repositories.base import EmailAlreadyExistsError, UsernameAlreadyExistsError
from app.gateway.auth.repositories.sqlite import SQLiteUserRepository
from deerflow.persistence.bootstrap import _get_alembic_config, _get_head_revision, _stamp, _upgrade, bootstrap_schema
from deerflow.persistence.migrations._helpers import _normalize_default, safe_create_index, safe_drop_index
from deerflow.persistence.user.model import UserRow

PREVIOUS_HEAD = "q0d1e2f3a4b5"
PROFILE_REVISION = "r1a2b3c4d5e6"
INDEX_NAME = "uq_users_username_lower"
PROFILE_COLUMNS = {"username", "avatar_url", "must_change_password"}

asyncio_test = pytest.mark.asyncio


def _url(tmp_path: Path, name: str = "profile_migration.db") -> str:
    return f"sqlite+aiosqlite:///{(tmp_path / name).as_posix()}"


async def _inspect(engine, fn):
    async with engine.connect() as conn:
        return await conn.run_sync(lambda c: fn(sa.inspect(c)))


async def _users_index_sql(engine) -> dict[str, str | None]:
    """users 表全部索引 name → DDL（含表达式索引；``None`` = SQLite 自动索引）。"""
    async with engine.connect() as conn:
        rows = await conn.execute(sa.text("SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'users'"))
        return {name: sql for name, sql in rows.all()}


async def _users_table_info(engine) -> dict[str, tuple]:
    async with engine.connect() as conn:
        rows = await conn.execute(sa.text("PRAGMA table_info(users)"))
        return {r[1]: (str(r[2]).upper(), r[3], r[4]) for r in rows.all()}


async def _insert_user(conn, user_id: str, email: str, username: str | None = None) -> None:
    await conn.execute(
        sa.text("INSERT INTO users (id, email, system_role, created_at, needs_setup, token_version, username) VALUES (:id, :email, 'user', '2026-01-01 00:00:00', 0, 0, :username)"),
        {"id": user_id, "email": email, "username": username},
    )


def _normalize_ddl(sql: str | None) -> str:
    return re.sub(r"\s+", " ", (sql or "").strip()).lower()


# ---------------------------------------------------------------------------
# 模型声明
# ---------------------------------------------------------------------------


def test_user_row_declares_profile_columns_and_lower_unique_index() -> None:
    cols = UserRow.__table__.c
    assert cols.username.nullable is True and cols.username.type.length == 32
    assert cols.avatar_url.nullable is True and cols.avatar_url.type.length == 64
    assert cols.must_change_password.nullable is False
    assert cols.must_change_password.server_default is not None

    indexes = {ix.name: ix for ix in UserRow.__table__.indexes}
    assert INDEX_NAME in indexes
    assert indexes[INDEX_NAME].unique is True


def test_lower_username_index_compiles_for_both_dialects() -> None:
    idx = next(ix for ix in UserRow.__table__.indexes if ix.name == INDEX_NAME)
    pg_ddl = str(CreateIndex(idx).compile(dialect=postgresql.dialect()))
    sqlite_ddl = str(CreateIndex(idx).compile(dialect=sqlite.dialect()))
    for ddl in (pg_ddl, sqlite_ddl):
        assert "UNIQUE INDEX uq_users_username_lower" in ddl
        assert "lower(username)" in ddl


# ---------------------------------------------------------------------------
# SQLite 迁移
# ---------------------------------------------------------------------------


@asyncio_test
async def test_user_profile_revision_upgrades_previous_head(tmp_path: Path) -> None:
    engine = create_async_engine(_url(tmp_path))
    try:
        cfg = _get_alembic_config(engine)
        await asyncio.to_thread(_upgrade, cfg, PREVIOUS_HEAD)
        async with engine.begin() as conn:  # 旧 schema 还没有 username 列：不能用 _insert_user
            await conn.execute(sa.text("INSERT INTO users (id, email, system_role, created_at, needs_setup, token_version) VALUES ('legacy-1', 'old@example.com', 'user', '2026-01-01 00:00:00', 0, 0)"))
        before = await _inspect(engine, lambda i: {c["name"] for c in i.get_columns("users")})
        assert not (PROFILE_COLUMNS & before)

        await asyncio.to_thread(_upgrade, cfg, "head")

        cols = await _inspect(engine, lambda i: {c["name"]: c for c in i.get_columns("users")})
        assert PROFILE_COLUMNS <= set(cols)
        assert cols["username"]["nullable"] is True
        assert cols["avatar_url"]["nullable"] is True
        assert cols["must_change_password"]["nullable"] is False

        async with engine.connect() as conn:
            row = (await conn.execute(sa.text("SELECT username, avatar_url, must_change_password FROM users WHERE id = 'legacy-1'"))).one()
        assert row[0] is None and row[1] is None
        assert not row[2], "存量用户 must_change_password 必须为 false"

        # 表达式索引经 sqlite_master 断言（inspector 会跳过它）；此处已升到 head，兼作 batch 重建丢索引的哨兵
        index_sql = await _users_index_sql(engine)
        assert INDEX_NAME in index_sql
        ddl = _normalize_ddl(index_sql[INDEX_NAME])
        assert "unique" in ddl and "lower(username)" in ddl

        script = ScriptDirectory.from_config(cfg)
        assert script.get_revision(PROFILE_REVISION).down_revision == PREVIOUS_HEAD
        assert PROFILE_REVISION in {r.revision for r in script.walk_revisions()}
        assert script.get_heads() == [_get_head_revision()], "迁移链必须只有一个 head"
    finally:
        await engine.dispose()


@asyncio_test
async def test_username_lower_unique_and_multiple_null(tmp_path: Path) -> None:
    engine = create_async_engine(_url(tmp_path))
    try:
        cfg = _get_alembic_config(engine)
        await asyncio.to_thread(_upgrade, cfg, "head")

        async with engine.begin() as conn:
            await _insert_user(conn, "u-null-1", "n1@example.com", None)
            await _insert_user(conn, "u-null-2", "n2@example.com", None)  # 多个 NULL 合法
            await _insert_user(conn, "u-alice", "alice@example.com", "Alice")

        for clash in ("alice", "ALICE", "aLiCe"):
            with pytest.raises(IntegrityError):
                async with engine.begin() as conn:
                    await _insert_user(conn, f"u-{clash}", f"{clash}@example.com", clash)
    finally:
        await engine.dispose()


@asyncio_test
async def test_user_profile_revision_is_idempotent_for_expression_index(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """应用回滚后前滚：版本号改回旧 head，revision 在已有三列与索引的库上重跑必须静默跳过。"""
    engine = create_async_engine(_url(tmp_path))
    try:
        cfg = _get_alembic_config(engine)
        await asyncio.to_thread(_upgrade, cfg, "head")
        await asyncio.to_thread(_stamp, cfg, PREVIOUS_HEAD)

        with caplog.at_level(logging.WARNING, logger="deerflow.persistence.migrations._helpers"):
            await asyncio.to_thread(_upgrade, cfg, "head")

        index_sql = await _users_index_sql(engine)
        assert list(index_sql).count(INDEX_NAME) == 1
        drift = [r.getMessage() for r in caplog.records if "drifts" in r.getMessage()]
        assert not drift, f"重跑不应报「已存在但定义漂移」: {drift}"
        async with engine.connect() as conn:
            version = (await conn.execute(sa.text("SELECT version_num FROM alembic_version"))).scalar()
        assert version == _get_head_revision()
    finally:
        await engine.dispose()


@asyncio_test
async def test_user_profile_revision_downgrades_cleanly(tmp_path: Path) -> None:
    engine = create_async_engine(_url(tmp_path))
    try:
        cfg = _get_alembic_config(engine)
        await asyncio.to_thread(_upgrade, cfg, "head")
        assert INDEX_NAME in await _users_index_sql(engine)

        await asyncio.to_thread(alembic_command.downgrade, cfg, PREVIOUS_HEAD)

        cols = await _inspect(engine, lambda i: {c["name"] for c in i.get_columns("users")})
        assert not (PROFILE_COLUMNS & cols)
        index_sql = await _users_index_sql(engine)
        assert INDEX_NAME not in index_sql
        # downgrade 走 SQLite batch 重建表：既有的普通/部分唯一索引必须原样保留
        assert "ix_users_email" in index_sql
        assert "idx_users_oauth_identity" in index_sql
        assert "where" in _normalize_ddl(index_sql["idx_users_oauth_identity"])
        async with engine.connect() as conn:
            version = (await conn.execute(sa.text("SELECT version_num FROM alembic_version"))).scalar()
        assert version == PREVIOUS_HEAD
    finally:
        await engine.dispose()


@asyncio_test
async def test_empty_bootstrap_has_profile_schema(tmp_path: Path) -> None:
    """空库 create_all + stamp 与逐 revision 升级得到同形的三列与同一条表达式索引。"""
    bootstrapped = create_async_engine(_url(tmp_path, "bootstrapped.db"))
    migrated = create_async_engine(_url(tmp_path, "migrated.db"))
    try:
        await bootstrap_schema(bootstrapped, backend="sqlite")
        await asyncio.to_thread(_upgrade, _get_alembic_config(migrated), "head")

        info_a = await _users_table_info(bootstrapped)
        info_b = await _users_table_info(migrated)
        assert PROFILE_COLUMNS <= set(info_a)
        for name in PROFILE_COLUMNS:
            assert info_a[name] == info_b[name], f"{name}: create_all={info_a[name]} revision={info_b[name]}"

        sql_a = await _users_index_sql(bootstrapped)
        sql_b = await _users_index_sql(migrated)
        assert INDEX_NAME in sql_a and INDEX_NAME in sql_b
        assert _normalize_ddl(sql_a[INDEX_NAME]) == _normalize_ddl(sql_b[INDEX_NAME])
    finally:
        await bootstrapped.dispose()
        await migrated.dispose()


# ---------------------------------------------------------------------------
# helpers：表达式索引的幂等创建/删除（inspector 反射会跳过 SQLite 表达式索引）
# ---------------------------------------------------------------------------


def test_safe_index_helpers_handle_sqlite_expression_index(tmp_path: Path) -> None:
    engine = sa.create_engine(f"sqlite:///{(tmp_path / 'helpers.db').as_posix()}")
    try:
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE t (id INTEGER PRIMARY KEY, name VARCHAR(10))"))
            with Operations.context(MigrationContext.configure(conn)):
                # 前提：inspector 看不到表达式索引——这正是 helper 必须改走 sqlite_master 的原因
                safe_create_index("t", "uq_t_lower_name", [sa.text("lower(name)")], unique=True)
                assert "uq_t_lower_name" not in {ix["name"] for ix in sa.inspect(conn).get_indexes("t")}
                safe_create_index("t", "uq_t_lower_name", [sa.text("lower(name)")], unique=True)  # 第二次必须是 no-op

                names = [r[0] for r in conn.execute(sa.text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 't'"))]
                assert names.count("uq_t_lower_name") == 1
                conn.execute(sa.text("INSERT INTO t (name) VALUES ('Bob')"))
                with pytest.raises(IntegrityError):
                    conn.execute(sa.text("INSERT INTO t (name) VALUES ('bob')"))

            with Operations.context(MigrationContext.configure(conn)):
                safe_drop_index("t", "uq_t_lower_name")
                safe_drop_index("t", "uq_t_lower_name")  # 已删除：no-op
                names = [r[0] for r in conn.execute(sa.text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 't'"))]
                assert "uq_t_lower_name" not in names
    finally:
        engine.dispose()


def test_normalize_default_treats_boolean_false_as_equivalent_across_dialects() -> None:
    """SQLite 反射 BOOLEAN DEFAULT 0 得到 ``'0'``，Postgres 得到 ``'false'``；声明侧 ``sa.false()`` 与二者都不能报漂移。"""
    desired = _normalize_default(sa.schema.DefaultClause(sa.false()), is_bool=True)
    assert desired == _normalize_default("0", is_bool=True) == _normalize_default("false", is_bool=True) == _normalize_default("(0)", is_bool=True)
    assert _normalize_default(sa.schema.DefaultClause(sa.true()), is_bool=True) == _normalize_default("1", is_bool=True) == _normalize_default("true", is_bool=True)
    assert desired != _normalize_default(sa.schema.DefaultClause(sa.true()), is_bool=True)


def test_normalize_default_does_not_fold_boolean_spellings_for_non_boolean_columns() -> None:
    """字符串列的 ``DEFAULT '1'`` 与 ``DEFAULT 'true'`` 是两个不同的默认值——折叠只许发生在 Boolean 列上，否则会掩盖真实漂移。"""
    assert _normalize_default("'1'") == "1"
    assert _normalize_default("'true'") == "true"
    assert _normalize_default("'1'") != _normalize_default("'true'")
    assert _normalize_default("'0'") != _normalize_default("'false'")
    assert _normalize_default("TRUE") == "TRUE", "非 Boolean 列保持原样（含大小写），不做布尔归一"


def test_drift_check_only_folds_boolean_defaults_on_boolean_columns(caplog: pytest.LogCaptureFixture) -> None:
    """端到端：同一对默认值，在 Boolean 列上不报漂移，在字符串列上必须报。"""
    from deerflow.persistence.migrations._helpers import _check_column_drift

    def default_drift_warnings(column_type, desired_default: str, reflected_default: str) -> list[str]:
        desired = sa.Column("flag", column_type, server_default=sa.text(desired_default), nullable=False)
        reflected = {"name": "flag", "type": column_type, "nullable": False, "default": reflected_default}
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="deerflow.persistence.migrations._helpers"):
            _check_column_drift("t", desired, reflected)
        return [r.getMessage() for r in caplog.records if "server_default" in r.getMessage()]

    assert default_drift_warnings(sa.Boolean(), "0", "false") == [], "Boolean 列：0 与 false 是同一个默认值"
    assert default_drift_warnings(sa.Boolean(), "false", "0") == []
    assert default_drift_warnings(sa.String(8), "'1'", "'true'"), "字符串列：'1' 与 'true' 不同，必须报默认值漂移"
    assert default_drift_warnings(sa.String(8), "'0'", "'false'"), "字符串列：'0' 与 'false' 不同，必须报默认值漂移"
    assert default_drift_warnings(sa.String(8), "'1'", "'1'") == [], "同一个字符串默认值不报"


# ---------------------------------------------------------------------------
# 真实 Postgres（默认跳过；Task 12 行为验收时用 TEST_POSTGRES_URL 指向一次性容器）
# ---------------------------------------------------------------------------


@pytest.mark.integration
@asyncio_test
async def test_postgres_profile_revision_round_trip() -> None:
    """真实 Postgres 往返：空库 create_all 的同形 → 退回上一 head → upgrade → downgrade → upgrade → 重跑。

    不从 base 逐 revision 升级：既有 ``a0b1c2d3e4f5`` 的 ``HAVING c > 1``（SELECT 别名）在 Postgres
    上本来就报 ``column "c" does not exist``，与本批无关——所以这里用 ``bootstrap_schema`` 的空库路径
    建出当前 schema，再把 users 手工退回上一 head 的形状。
    """
    pytest.importorskip("asyncpg")  # asyncpg 是可选 extra：默认 venv 未装时必须 skip，不能在建引擎处 ImportError
    base_url = os.environ.get("TEST_POSTGRES_URL")
    if not base_url:
        pytest.skip("TEST_POSTGRES_URL 未设置：真实 Postgres 往返在 Task 12 验收时执行")

    # 每次在同一实例里新建一个随机库，结束即删——不碰 URL 所指库里的任何既有数据
    db_name = f"deerflow_plan_{uuid.uuid4().hex[:12]}"
    parsed = make_url(base_url)
    maint = create_async_engine(parsed.set(database="postgres"), isolation_level="AUTOCOMMIT")
    async with maint.connect() as conn:
        await conn.execute(sa.text(f'CREATE DATABASE "{db_name}"'))
    engine = create_async_engine(parsed.set(database=db_name))

    async def index_count() -> int:
        async with engine.connect() as conn:
            return (await conn.execute(sa.text("SELECT count(*) FROM pg_indexes WHERE tablename = 'users' AND indexname = :n"), {"n": INDEX_NAME})).scalar()

    async def profile_columns() -> set[str]:
        return PROFILE_COLUMNS & await _inspect(engine, lambda i: {c["name"] for c in i.get_columns("users")})

    try:
        # 1. 空库路径：create_all + stamp head，同样要有三列与表达式索引
        await bootstrap_schema(engine, backend="postgres")
        assert await profile_columns() == PROFILE_COLUMNS
        assert await index_count() == 1

        # 2. 手工退回上一 head 的 users 形状并 stamp（索引先于列），再放一个存量用户
        async with engine.begin() as conn:
            await conn.execute(sa.text(f"DROP INDEX {INDEX_NAME}"))
            for column in sorted(PROFILE_COLUMNS):
                await conn.execute(sa.text(f"ALTER TABLE users DROP COLUMN {column}"))
            await conn.execute(sa.text("INSERT INTO users (id, email, system_role, created_at, needs_setup, token_version) VALUES ('legacy-1', 'old@example.com', 'user', now(), false, 0)"))
        cfg = _get_alembic_config(engine)
        await asyncio.to_thread(_stamp, cfg, PREVIOUS_HEAD)
        assert await profile_columns() == set() and await index_count() == 0

        # 3. upgrade：加列 + 建表达式索引
        await asyncio.to_thread(_upgrade, cfg, "head")
        cols = await _inspect(engine, lambda i: {c["name"]: c for c in i.get_columns("users")})
        assert PROFILE_COLUMNS <= set(cols)
        assert cols["username"]["nullable"] is True and cols["avatar_url"]["nullable"] is True
        assert cols["must_change_password"]["nullable"] is False
        async with engine.connect() as conn:
            row = (await conn.execute(sa.text("SELECT username, avatar_url, must_change_password FROM users WHERE id = 'legacy-1'"))).one()
            indexdef = (await conn.execute(sa.text("SELECT indexdef FROM pg_indexes WHERE tablename = 'users' AND indexname = :n"), {"n": INDEX_NAME})).scalar()
        assert row[0] is None and row[1] is None and row[2] is False
        assert indexdef and "UNIQUE" in indexdef and "lower(" in indexdef

        # 4. 大小写不敏感唯一、多个 NULL 合法
        async with engine.begin() as conn:
            await _insert_user_pg(conn, "u-null-1", "n1@example.com", None)
            await _insert_user_pg(conn, "u-null-2", "n2@example.com", None)
            await _insert_user_pg(conn, "u-alice", "alice@example.com", "Alice")
        with pytest.raises(IntegrityError):
            async with engine.begin() as conn:
                await _insert_user_pg(conn, "u-alice-2", "alice2@example.com", "alice")

        # 4b. 仓储层冲突映射：Postgres 走 asyncpg 的 constraint_name（ix_users_email / uq_users_username_lower）
        repo = SQLiteUserRepository(async_sessionmaker(engine, expire_on_commit=False))
        await repo.create_user(User(email="pg-first@example.com", password_hash="h", username="PgName"))
        with pytest.raises(EmailAlreadyExistsError):
            await repo.create_user(User(email="pg-first@example.com", password_hash="h"))
        with pytest.raises(UsernameAlreadyExistsError):
            await repo.create_user(User(email="pg-second@example.com", password_hash="h", username="pgNAME"))
        assert await repo.get_user_by_email("pg-second@example.com") is None  # 失败的 INSERT 不留行
        other = await repo.create_user(User(email="pg-third@example.com", password_hash="h"))
        with pytest.raises(UsernameAlreadyExistsError):
            await repo.set_username(str(other.id), "PGNAME")
        assert (await repo.set_username(str(other.id), "PgOther")).username == "PgOther"
        # set_avatar 的 CAS 在 Postgres 上渲染成 IS NOT DISTINCT FROM（含 NULL = NULL），rowcount 经 asyncpg 回传
        first_key, second_key = uuid.uuid4().hex + ".png", uuid.uuid4().hex + ".png"
        updated, replaced = await repo.set_avatar(str(other.id), first_key)
        assert (updated.avatar_url, replaced) == (first_key, None)
        updated, replaced = await repo.set_avatar(str(other.id), second_key)
        assert (updated.avatar_url, replaced) == (second_key, first_key)
        updated, replaced = await repo.set_avatar(str(other.id), None)
        assert (updated.avatar_url, replaced) == (None, second_key)
        # list_users 的转义 LIKE 在 Postgres 渲染成 ILIKE ... ESCAPE：大小写不敏感，% 按字面
        found, found_total = await repo.list_users(q="PG-FIRST", page=1, page_size=20)
        assert [u.email for u in found] == ["pg-first@example.com"] and found_total == 1
        assert await repo.list_users(q="%", page=1, page_size=20) == ([], 0)

        # 5. downgrade：索引与三列都消失
        await asyncio.to_thread(alembic_command.downgrade, cfg, PREVIOUS_HEAD)
        assert await profile_columns() == set() and await index_count() == 0

        # 6. 再 upgrade；然后模拟「应用回滚后前滚」——版本号改回旧 head 后重跑，须静默跳过已有的三列与索引
        await asyncio.to_thread(_upgrade, cfg, "head")
        assert await profile_columns() == PROFILE_COLUMNS and await index_count() == 1
        await asyncio.to_thread(_stamp, cfg, PREVIOUS_HEAD)
        await asyncio.to_thread(_upgrade, cfg, "head")
        assert await profile_columns() == PROFILE_COLUMNS and await index_count() == 1
    finally:
        await engine.dispose()
        async with maint.connect() as conn:
            await conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
        await maint.dispose()


async def _insert_user_pg(conn, user_id: str, email: str, username: str | None) -> None:
    await conn.execute(
        sa.text("INSERT INTO users (id, email, system_role, created_at, needs_setup, token_version, username) VALUES (:id, :email, 'user', now(), false, 0, :username)"),
        {"id": user_id, "email": email, "username": username},
    )
