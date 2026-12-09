"""模型渠道三表 + 审计 / baseline / meta 表的迁移、幂等与约束。

计划：docs/plans/2026-12-08-model-config-plan.md 批次 1a（验证清单「迁移幂等」与
「store：…同能力 priority 唯一、凭据 active 唯一、系统默认唯一」的库层那一半）。

SQLAlchemy 的 SQLite 反射会跳过部分索引的 where 子句语义，所以约束一律用**真写入**来断言，
而不是读 ``get_indexes()``。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import pytest_asyncio
import sqlalchemy as sa
from alembic import command as alembic_command
from alembic.script import ScriptDirectory
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

import deerflow.persistence.models  # noqa: F401 — populate Base.metadata
from deerflow.persistence.base import Base
from deerflow.persistence.bootstrap import _get_alembic_config, _get_head_revision, _stamp, _upgrade, bootstrap_schema
from deerflow.persistence.model_channel.model import (
    CapabilityBindingRow,
    ModelChannelCredentialRow,
    ModelChannelRow,
    ModelConfigAuditRow,
    ModelRegistryBaselineRow,
    ModelRegistryMetaRow,
)

PREVIOUS_HEAD = "r1a2b3c4d5e6"
REVISION = "s2b3c4d5e6f7"

MODEL_CHANNEL_TABLES = frozenset(
    {
        "model_channels",
        "model_channel_credentials",
        "capability_bindings",
        "model_config_audit",
        "model_registry_baseline",
        "model_registry_meta",
    }
)

asyncio_test = pytest.mark.asyncio


def _url(tmp_path: Path, name: str) -> str:
    return f"sqlite+aiosqlite:///{(tmp_path / name).as_posix()}"


async def _table_names(engine) -> set[str]:
    async with engine.connect() as conn:
        return await conn.run_sync(lambda c: set(sa.inspect(c).get_table_names()))


async def _table_info(engine, table: str) -> dict[str, tuple]:
    """``name → (TYPE, notnull, pk)``；默认值不比（create_all 的 Python 侧默认不落 DDL）。"""
    async with engine.connect() as conn:
        rows = await conn.execute(sa.text(f"PRAGMA table_info({table})"))
        return {r[1]: (str(r[2]).upper(), r[3], r[4]) for r in rows.all()}


async def _alembic_version(engine) -> str:
    async with engine.connect() as conn:
        return (await conn.execute(sa.text("SELECT version_num FROM alembic_version"))).scalar_one()


async def _index_sql(engine, table: str) -> dict[str, str | None]:
    async with engine.connect() as conn:
        rows = await conn.execute(sa.text("SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = :t"), {"t": table})
        return {name: sql for name, sql in rows.all()}


async def _indexes_and_fks(engine, table: str) -> tuple[list[tuple], list[tuple]]:
    """``PRAGMA index_list`` + ``PRAGMA foreign_key_list`` 的原样形态（不走 SQLAlchemy 反射——它会丢掉部分索引的 where）。

    下面的约束用例跑在 ``create_all`` 出来的库上，所以「迁移漏了一个索引 / 一条外键」只有比形状才看得出来。
    索引连名字与建表 SQL 一起比（去空白、忽略大小写），外键比 from / to 与更新、删除动作。
    """
    sql_by_name = await _index_sql(engine, table)
    async with engine.connect() as conn:
        index_rows = (await conn.execute(sa.text(f"PRAGMA index_list({table})"))).all()
        fk_rows = (await conn.execute(sa.text(f"PRAGMA foreign_key_list({table})"))).all()
    # index_list: (seq, name, unique, origin, partial)
    indexes = sorted((row[1], row[2], row[3], row[4], " ".join((sql_by_name.get(row[1]) or "").split()).lower()) for row in index_rows)
    # foreign_key_list: (id, seq, table, from, to, on_update, on_delete, match)
    foreign_keys = sorted((row[2], row[3], row[4], row[5], row[6], row[7]) for row in fk_rows)
    return indexes, foreign_keys


def _channel(channel_id: str, name: str) -> ModelChannelRow:
    return ModelChannelRow(id=channel_id, name=name, protocol_family="openai_chat")


def _credential(cred_id: str, channel_id: str, *, active: bool, env_var: str = "TEST_KEY_A") -> ModelChannelCredentialRow:
    return ModelChannelCredentialRow(id=cred_id, channel_id=channel_id, source="env", env_var=env_var, active=active)


def _binding(
    binding_id: str,
    channel_id: str,
    *,
    capability: str = "llm",
    name: str | None = None,
    upstream_model: str = "upstream-a",
    priority: int = 1,
    is_system_default: bool = False,
) -> CapabilityBindingRow:
    return CapabilityBindingRow(
        id=binding_id,
        channel_id=channel_id,
        capability=capability,
        name=name or f"{capability}-{binding_id}",
        upstream_model=upstream_model,
        priority=priority,
        is_system_default=is_system_default,
    )


# ---------------------------------------------------------------------------
# 迁移链
# ---------------------------------------------------------------------------


@asyncio_test
async def test_revision_upgrades_previous_head(tmp_path: Path) -> None:
    engine = create_async_engine(_url(tmp_path, "upgrade.db"))
    try:
        cfg = _get_alembic_config(engine)
        await asyncio.to_thread(_upgrade, cfg, PREVIOUS_HEAD)
        assert not (MODEL_CHANNEL_TABLES & await _table_names(engine))

        await asyncio.to_thread(_upgrade, cfg, "head")

        assert MODEL_CHANNEL_TABLES <= await _table_names(engine)
        script = ScriptDirectory.from_config(cfg)
        assert script.get_revision(REVISION).down_revision == PREVIOUS_HEAD
        assert script.get_heads() == [_get_head_revision()], "迁移链必须只有一个 head"
        assert await _alembic_version(engine) == _get_head_revision()
    finally:
        await engine.dispose()


@asyncio_test
async def test_revision_is_idempotent(tmp_path: Path) -> None:
    """应用回滚后前滚：版本号改回旧 head，revision 在六张表都已存在的库上重跑必须静默跳过。"""
    engine = create_async_engine(_url(tmp_path, "idempotent.db"))
    try:
        cfg = _get_alembic_config(engine)
        await asyncio.to_thread(_upgrade, cfg, "head")
        await asyncio.to_thread(_stamp, cfg, PREVIOUS_HEAD)

        await asyncio.to_thread(_upgrade, cfg, "head")

        assert MODEL_CHANNEL_TABLES <= await _table_names(engine)
        assert await _alembic_version(engine) == _get_head_revision()
        for table in sorted(MODEL_CHANNEL_TABLES):
            names = list(await _index_sql(engine, table))
            assert len(names) == len(set(names))
    finally:
        await engine.dispose()


@asyncio_test
async def test_empty_bootstrap_same_shape_as_migrated(tmp_path: Path) -> None:
    """空库 create_all + stamp 与逐 revision 升级得到同形的表。"""
    bootstrapped = create_async_engine(_url(tmp_path, "bootstrapped.db"))
    migrated = create_async_engine(_url(tmp_path, "migrated.db"))
    try:
        await bootstrap_schema(bootstrapped, backend="sqlite")
        await asyncio.to_thread(_upgrade, _get_alembic_config(migrated), "head")

        assert MODEL_CHANNEL_TABLES <= await _table_names(bootstrapped)
        assert await _alembic_version(bootstrapped) == _get_head_revision()
        for table in sorted(MODEL_CHANNEL_TABLES):
            info_a = await _table_info(bootstrapped, table)
            info_b = await _table_info(migrated, table)
            assert info_a == info_b, f"{table}: create_all={info_a} revision={info_b}"
            indexes_a, fks_a = await _indexes_and_fks(bootstrapped, table)
            indexes_b, fks_b = await _indexes_and_fks(migrated, table)
            assert indexes_a == indexes_b, f"{table} 索引: create_all={indexes_a} revision={indexes_b}"
            assert fks_a == fks_b, f"{table} 外键: create_all={fks_a} revision={fks_b}"
    finally:
        await bootstrapped.dispose()
        await migrated.dispose()


@asyncio_test
async def test_downgrade_drops_model_channel_tables(tmp_path: Path) -> None:
    engine = create_async_engine(_url(tmp_path, "downgrade.db"))
    try:
        cfg = _get_alembic_config(engine)
        await asyncio.to_thread(_upgrade, cfg, "head")
        assert MODEL_CHANNEL_TABLES <= await _table_names(engine)

        await asyncio.to_thread(alembic_command.downgrade, cfg, PREVIOUS_HEAD)

        assert not (MODEL_CHANNEL_TABLES & await _table_names(engine))
        assert await _alembic_version(engine) == PREVIOUS_HEAD
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 约束：用真写入断言
# ---------------------------------------------------------------------------


def _fk_engine(url: str):
    """开外键的引擎（aiosqlite 默认关，生产引擎是开的）。"""
    engine = create_async_engine(url)

    @sa.event.listens_for(engine.sync_engine, "connect")
    def _enable_fk(dbapi_conn, _record) -> None:  # noqa: ARG001 — SQLAlchemy contract
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    return engine


@pytest_asyncio.fixture()
async def db(tmp_path: Path):
    """独立库：只建本批六张表，约束测试不依赖其余业务表。"""
    engine = _fk_engine(_url(tmp_path, "constraints.db"))
    try:
        async with engine.begin() as conn:
            tables = [Base.metadata.tables[name] for name in sorted(MODEL_CHANNEL_TABLES)]
            await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=tables))
        yield engine
    finally:
        await engine.dispose()


async def _insert(engine, *rows) -> None:
    """走 ORM 会话插入，让列默认值生效（Core 直插会绕开 Python 侧默认）。"""
    async with AsyncSession(engine) as session:
        session.add_all(rows)
        await session.commit()


async def _cannot_insert(engine, *rows) -> None:
    with pytest.raises(IntegrityError):
        await _insert(engine, *rows)


@asyncio_test
async def test_channel_name_unique_and_fk(db) -> None:
    await _insert(db, _channel("ch-1", "360"), _channel("ch-2", "ark"))
    await _cannot_insert(db, _channel("ch-3", "360"))
    # 凭据与绑定都必须挂在已存在的渠道上
    await _cannot_insert(db, _credential("c-x", "missing", active=False))
    await _cannot_insert(db, _binding("b-x", "missing"))


@asyncio_test
async def test_credential_active_unique_per_channel(db) -> None:
    await _insert(db, _channel("ch-1", "360"), _channel("ch-2", "ark"))
    await _insert(db, _credential("c-1", "ch-1", active=True), _credential("c-2", "ch-1", active=False), _credential("c-3", "ch-2", active=True))
    # 同渠道第二条 active 撞唯一索引；不同渠道各自一条 active 合法
    await _cannot_insert(db, _credential("c-4", "ch-1", active=True))
    await _insert(db, _credential("c-5", "ch-1", active=False))


@asyncio_test
async def test_binding_channel_capability_model_unique(db) -> None:
    await _insert(db, _channel("ch-1", "360"))
    await _insert(db, _binding("b-1", "ch-1", priority=1), _binding("b-2", "ch-1", upstream_model="upstream-b", priority=2))
    # 同 (channel, capability, upstream_model) 重复被拒；换能力即另一条
    await _cannot_insert(db, _binding("b-3", "ch-1", priority=3))
    await _insert(db, _binding("b-4", "ch-1", capability="tts", priority=1))


@asyncio_test
async def test_binding_capability_priority_unique(db) -> None:
    await _insert(db, _channel("ch-1", "360"), _channel("ch-2", "ark"))
    await _insert(db, _binding("b-1", "ch-1", priority=1), _binding("b-2", "ch-2", upstream_model="upstream-b", priority=2))
    # 同能力 priority 重复被拒（跨渠道也不行）；停用的绑定同样占位
    await _cannot_insert(db, _binding("b-3", "ch-2", upstream_model="upstream-c", priority=1))
    disabled = _binding("b-4", "ch-2", upstream_model="upstream-d", priority=3)
    disabled.enabled = False
    await _insert(db, disabled)
    await _cannot_insert(db, _binding("b-5", "ch-1", upstream_model="upstream-e", priority=3))


@asyncio_test
async def test_system_default_unique_per_capability(db) -> None:
    await _insert(db, _channel("ch-1", "360"), _channel("ch-2", "ark"))
    await _insert(db, _binding("b-1", "ch-1", priority=1, is_system_default=True), _binding("b-2", "ch-2", priority=2))
    await _cannot_insert(db, _binding("b-3", "ch-1", upstream_model="upstream-b", priority=3, is_system_default=True))
    # 非默认的多条并存合法；「系统默认只允许 LLM」由写入口校验，不在库层
    await _insert(db, _binding("b-4", "ch-2", upstream_model="upstream-c", priority=3))


@asyncio_test
async def test_fallback_binding_must_reference_existing_binding(db) -> None:
    await _insert(db, _channel("ch-1", "360"))
    orphan = _binding("b-1", "ch-1")
    orphan.fallback_binding_id = "missing"
    await _cannot_insert(db, orphan)
    await _insert(db, _binding("b-0", "ch-1", upstream_model="primary", priority=1))
    with_fallback = _binding("b-1", "ch-1", priority=2)
    with_fallback.fallback_binding_id = "b-0"
    await _insert(db, with_fallback)


@asyncio_test
async def test_audit_baseline_meta_round_trip(db) -> None:
    await _insert(
        db,
        ModelChannelRow(id="ch-1", name="360", protocol_family="openai_chat", extra_json={"skill_env_exports": ["QIHU_API_KEY"]}),
        ModelConfigAuditRow(id="a-1", actor="admin-1", action="create", object_type="channel", object_id="ch-1", channel_id="ch-1", changes_json={"enabled": [None, True]}),
        ModelRegistryBaselineRow(name="qwen", entry_json={"use": "x", "api_key": "$QIHU_API_KEY"}),
        ModelRegistryMetaRow(key="registry_version", int_value=7),
        ModelRegistryMetaRow(key="seed", int_value=1, json_value={"models": 11}),
    )
    async with db.connect() as conn:
        audit = (await conn.execute(sa.text("SELECT changes_json FROM model_config_audit WHERE object_id = 'ch-1'"))).scalar_one()
        exports = (await conn.execute(sa.text("SELECT extra_json FROM model_channels WHERE id = 'ch-1'"))).scalar_one()
        baseline = (await conn.execute(sa.text("SELECT entry_json FROM model_registry_baseline"))).scalar_one()
        versions = (await conn.execute(sa.text("SELECT key, int_value FROM model_registry_meta ORDER BY key"))).all()
    assert "enabled" in audit and "skill_env_exports" in exports and "$QIHU_API_KEY" in baseline
    assert [tuple(row) for row in versions] == [("registry_version", 7), ("seed", 1)]


@asyncio_test
async def test_models_registry_exports_all_six_tables() -> None:
    """``persistence/models/__init__.py`` 是唯一必需的注册处（env.py 与 bootstrap 都整包 import 它）。"""
    registered = {cls.__tablename__ for cls in (ModelChannelRow, ModelChannelCredentialRow, CapabilityBindingRow, ModelConfigAuditRow, ModelRegistryBaselineRow, ModelRegistryMetaRow)}
    assert registered == MODEL_CHANNEL_TABLES
    assert registered <= set(Base.metadata.tables)
