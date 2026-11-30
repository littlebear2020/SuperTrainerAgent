"""SQLiteUserRepository 的资料字段与聚焦更新（计划 Task 2）。

全部走真实 SQLite（``bootstrap_schema`` 空库路径，自带 ``lower(username)`` 唯一索引）。
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from app.gateway.auth.models import User
from app.gateway.auth.repositories.base import EmailAlreadyExistsError, UsernameAlreadyExistsError, UserNotFoundError
from app.gateway.auth.repositories.sqlite import SQLiteUserRepository, _classify_unique_violation
from app.gateway.auth.username import validate_username
from deerflow.persistence.bootstrap import bootstrap_schema

AVATAR_KEY = "0123456789abcdef0123456789abcdef.png"


class _RaceSession(Session):
    """仅用于并发竞态测试：让测试能在 flush 前挂钩子，且不污染全局 Session。"""


@pytest_asyncio.fixture
async def env(tmp_path: Path):
    db_path = tmp_path / "users.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    await bootstrap_schema(engine, backend="sqlite")
    sf = async_sessionmaker(engine, expire_on_commit=False, sync_session_class=_RaceSession)
    yield SimpleNamespace(repo=SQLiteUserRepository(sf), engine=engine, sf=sf, db_path=db_path)
    await engine.dispose()


def _user(email: str, **kw) -> User:
    return User(email=email, password_hash="hash", **kw)


async def _row(env, user_id: UUID | str) -> dict:
    async with env.engine.connect() as conn:
        result = await conn.execute(sa.text("SELECT * FROM users WHERE id = :id"), {"id": str(user_id)})
        return dict(result.mappings().one())


# ── 新字段 round-trip ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_new_profile_fields_round_trip(env) -> None:
    created = await env.repo.create_user(_user("a@example.com", username="Alice", avatar_url=AVATAR_KEY, must_change_password=True))
    assert (created.username, created.avatar_url, created.must_change_password) == ("Alice", AVATAR_KEY, True)

    by_id = await env.repo.get_user_by_id(str(created.id))
    by_email = await env.repo.get_user_by_email("a@example.com")
    for fetched in (by_id, by_email):
        assert fetched is not None
        assert (fetched.username, fetched.avatar_url, fetched.must_change_password) == ("Alice", AVATAR_KEY, True)


@pytest.mark.asyncio
async def test_defaults_for_users_created_without_profile_fields(env) -> None:
    created = await env.repo.create_user(_user("plain@example.com"))
    assert (created.username, created.avatar_url, created.must_change_password) == (None, None, False)
    fetched = await env.repo.get_user_by_id(str(created.id))
    assert fetched is not None and (fetched.username, fetched.avatar_url, fetched.must_change_password) == (None, None, False)


@pytest.mark.asyncio
async def test_row_inserted_without_new_columns_reads_back_with_defaults(env) -> None:
    """存量行 / 旧代码 INSERT（不带新列）：username/avatar 为 NULL，must_change_password 由 server_default 补 false。"""
    uid = str(uuid4())
    async with env.engine.begin() as conn:
        await conn.execute(sa.text("INSERT INTO users (id, email, system_role, created_at, needs_setup, token_version) VALUES (:id, 'old@example.com', 'user', '2026-01-01 00:00:00', 0, 0)"), {"id": uid})
    fetched = await env.repo.get_user_by_id(uid)
    assert fetched is not None
    assert (fetched.username, fetched.avatar_url, fetched.must_change_password) == (None, None, False)


# ── set_username ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_set_username_writes_value_and_returns_fresh_user(env) -> None:
    user = await env.repo.create_user(_user("a@example.com"))
    updated = await env.repo.set_username(str(user.id), "Alice")
    assert updated.username == "Alice" and updated.email == "a@example.com"
    assert (await _row(env, user.id))["username"] == "Alice"


@pytest.mark.asyncio
async def test_set_username_same_user_may_change_case_only(env) -> None:
    user = await env.repo.create_user(_user("a@example.com", username="alice"))
    updated = await env.repo.set_username(str(user.id), "Alice")
    assert updated.username == "Alice"
    # 原样重复保存也不算与自己冲突
    assert (await env.repo.set_username(str(user.id), "Alice")).username == "Alice"


@pytest.mark.asyncio
@pytest.mark.parametrize("clash", ["alice", "ALICE", "aLiCe"])
async def test_set_username_rejects_case_variant_of_another_users_name(env, clash: str) -> None:
    await env.repo.create_user(_user("a@example.com", username="Alice"))
    other = await env.repo.create_user(_user("b@example.com"))
    with pytest.raises(UsernameAlreadyExistsError):
        await env.repo.set_username(str(other.id), clash)
    assert (await _row(env, other.id))["username"] is None


@pytest.mark.asyncio
async def test_set_username_compat_han_spelling_collides_with_base_block_name(env) -> None:
    """Q24：U+F900 与 U+8C48 NFC 等价；校验归并后写入，同形名必须冲突。"""
    first = await env.repo.create_user(_user("a@example.com"))
    second = await env.repo.create_user(_user("b@example.com"))
    await env.repo.set_username(str(first.id), validate_username("\u8c48ab"))  # 基本区写法先占用
    with pytest.raises(UsernameAlreadyExistsError):
        await env.repo.set_username(str(second.id), validate_username("\uf900ab"))  # 兼容区写法，NFC 后同名


@pytest.mark.asyncio
async def test_set_username_unknown_user_raises_user_not_found(env) -> None:
    with pytest.raises(UserNotFoundError):
        await env.repo.set_username(str(uuid4()), "Alice")


@pytest.mark.asyncio
async def test_set_username_touches_only_the_username_column(env) -> None:
    user = await env.repo.create_user(_user("a@example.com", token_version=7))
    before = await _row(env, user.id)
    await env.repo.set_username(str(user.id), "Alice")
    after = await _row(env, user.id)
    assert {k for k in before if before[k] != after[k]} == {"username"}


@pytest.mark.asyncio
async def test_set_username_db_race_maps_unique_violation(env) -> None:
    """应用层查重通过后、提交前被他人占用：唯一索引兜底，仍映射为 UsernameAlreadyExistsError 且不改动目标行。"""
    target = await env.repo.create_user(_user("target@example.com"))
    rival_id = str(uuid4())
    fired: list[bool] = []

    def _rival_takes_the_name(*_args, **_kwargs) -> None:
        if fired:
            return
        fired.append(True)
        # 另开一条连接抢先提交：此时本会话的 SELECT 查重早已通过
        raw = sqlite3.connect(env.db_path)
        try:
            raw.execute(
                "INSERT INTO users (id, email, system_role, created_at, needs_setup, token_version, username) VALUES (?, 'rival@example.com', 'user', '2026-01-01 00:00:00', 0, 0, 'ALICE')",
                (rival_id,),
            )
            raw.commit()
        finally:
            raw.close()

    event.listen(_RaceSession, "before_flush", _rival_takes_the_name)
    try:
        with pytest.raises(UsernameAlreadyExistsError):
            await env.repo.set_username(str(target.id), "alice")
    finally:
        event.remove(_RaceSession, "before_flush", _rival_takes_the_name)
    assert fired, "竞态钩子必须真的触发过，否则这条用例什么也没证明"
    assert (await _row(env, target.id))["username"] is None
    assert (await _row(env, rival_id))["username"] == "ALICE"


@pytest.mark.asyncio
async def test_database_rejects_case_variants_inserted_directly(env) -> None:
    """不经过应用层：lower(username) 唯一索引本身拒绝仅大小写不同的重名，多个 NULL 不冲突。"""
    insert = sa.text("INSERT INTO users (id, email, system_role, created_at, needs_setup, token_version, username) VALUES (:id, :email, 'user', '2026-01-01 00:00:00', 0, 0, :u)")
    async with env.engine.begin() as conn:
        await conn.execute(insert, {"id": str(uuid4()), "email": "n1@example.com", "u": None})
        await conn.execute(insert, {"id": str(uuid4()), "email": "n2@example.com", "u": None})
        await conn.execute(insert, {"id": str(uuid4()), "email": "a@example.com", "u": "Alice"})
    with pytest.raises(IntegrityError):
        async with env.engine.begin() as conn:
            await conn.execute(insert, {"id": str(uuid4()), "email": "b@example.com", "u": "alice"})


# ── create_user 冲突映射 ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_user_email_conflict_raises_email_already_exists(env) -> None:
    await env.repo.create_user(_user("dup@example.com", username="First"))
    with pytest.raises(EmailAlreadyExistsError) as excinfo:
        await env.repo.create_user(_user("dup@example.com", username="Second"))
    assert isinstance(excinfo.value, ValueError), "既有 register 的 `except ValueError` 必须继续生效"


@pytest.mark.asyncio
async def test_create_user_username_conflict_raises_username_already_exists_not_email(env) -> None:
    await env.repo.create_user(_user("a@example.com", username="Alice"))
    with pytest.raises(UsernameAlreadyExistsError) as excinfo:
        await env.repo.create_user(_user("b@example.com", username="aLICE"))
    assert not isinstance(excinfo.value, EmailAlreadyExistsError)
    assert await env.repo.get_user_by_email("b@example.com") is None


@pytest.mark.asyncio
async def test_create_user_other_integrity_errors_propagate_unchanged(env) -> None:
    first = await env.repo.create_user(_user("a@example.com"))
    clash = _user("b@example.com")
    clash.id = first.id  # 主键冲突：既不是 email 也不是 username
    with pytest.raises(IntegrityError):
        await env.repo.create_user(clash)


def _integrity_error(message: str, *, cause_constraint: str | None = None, orig_constraint: str | None = None) -> IntegrityError:
    orig = Exception(message)
    if orig_constraint is not None:
        orig.constraint_name = orig_constraint  # type: ignore[attr-defined]
    if cause_constraint is not None:  # asyncpg 的 UniqueViolationError 挂在适配层异常的 __cause__ 上
        cause = Exception("asyncpg.exceptions.UniqueViolationError")
        cause.constraint_name = cause_constraint  # type: ignore[attr-defined]
        orig.__cause__ = cause
    return IntegrityError("INSERT INTO users ...", {}, orig)


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        # SQLite：约束名不统一，email 只有列名，username 是表达式索引名
        (_integrity_error("UNIQUE constraint failed: users.email"), "email"),
        (_integrity_error("UNIQUE constraint failed: index 'uq_users_username_lower'"), "username"),
        (_integrity_error("UNIQUE constraint failed: users.id"), None),
        # Postgres（asyncpg）：驱动异常挂在 orig.__cause__ 上，带 constraint_name
        (_integrity_error("duplicate key", cause_constraint="ix_users_email"), "email"),
        (_integrity_error("duplicate key", cause_constraint="uq_users_username_lower"), "username"),
        (_integrity_error("duplicate key", cause_constraint="users_pkey"), None),
        (_integrity_error("duplicate key", orig_constraint="ix_users_email"), "email"),
        # 有 constraint_name 时以它为准，不再回退到文案子串匹配
        (_integrity_error("UNIQUE constraint failed: users.email", cause_constraint="users_pkey"), None),
    ],
)
def test_classify_unique_violation(exc: IntegrityError, expected: str | None) -> None:
    assert _classify_unique_violation(exc) == expected


# ── list_users ────────────────────────────────────────────────────────


async def _seed_many(env, count: int) -> list[User]:
    base = datetime(2026, 1, 1, tzinfo=UTC)
    users = []
    for i in range(count):
        users.append(await env.repo.create_user(_user(f"user{i:02d}@example.com", created_at=base + timedelta(minutes=i))))
    return users


@pytest.mark.asyncio
async def test_list_users_paginates_with_total_and_empty_out_of_range_page(env) -> None:
    await _seed_many(env, 21)
    first, total = await env.repo.list_users(q="", page=1, page_size=20)
    second, total2 = await env.repo.list_users(q="", page=2, page_size=20)
    beyond, total3 = await env.repo.list_users(q="", page=3, page_size=20)
    assert (len(first), len(second), len(beyond)) == (20, 1, 0)
    assert total == total2 == total3 == 21
    assert {u.email for u in first} | {u.email for u in second} == {f"user{i:02d}@example.com" for i in range(21)}


@pytest.mark.asyncio
async def test_list_users_orders_newest_first_with_id_tiebreak(env) -> None:
    same = datetime(2026, 5, 1, tzinfo=UTC)
    ids = ["00000000-0000-0000-0000-00000000000a", "00000000-0000-0000-0000-00000000000b", "00000000-0000-0000-0000-00000000000c"]
    for i, uid in enumerate(ids):
        await env.repo.create_user(_user(f"tie{i}@example.com", id=UUID(uid), created_at=same))
    newest = await env.repo.create_user(_user("newest@example.com", created_at=same + timedelta(days=1)))
    items, _ = await env.repo.list_users(q="", page=1, page_size=10)
    assert [str(u.id) for u in items] == [str(newest.id), ids[2], ids[1], ids[0]]


@pytest.mark.asyncio
async def test_list_users_search_matches_email_or_username_case_insensitively(env) -> None:
    await env.repo.create_user(_user("Zhang.San@example.com", username="张三"))
    await env.repo.create_user(_user("li@example.com", username="LiSi"))
    await env.repo.create_user(_user("wang@example.com"))

    by_email, total = await env.repo.list_users(q="  ZHANG.san  ", page=1, page_size=20)  # trim + 大小写不敏感
    assert [u.email for u in by_email] == ["Zhang.San@example.com"] and total == 1
    by_name, _ = await env.repo.list_users(q="lisi", page=1, page_size=20)
    assert [u.email for u in by_name] == ["li@example.com"]
    by_han, _ = await env.repo.list_users(q="张", page=1, page_size=20)
    assert [u.email for u in by_han] == ["Zhang.San@example.com"]
    blank, blank_total = await env.repo.list_users(q="   ", page=1, page_size=20)  # 全空白 = 不过滤
    assert len(blank) == blank_total == 3
    none, none_total = await env.repo.list_users(q="nope", page=1, page_size=20)
    assert none == [] and none_total == 0


@pytest.mark.asyncio
async def test_list_users_search_treats_like_wildcards_literally(env) -> None:
    await env.repo.create_user(_user("a_b@example.com"))
    await env.repo.create_user(_user("axb@example.com"))
    await env.repo.create_user(_user("c@example.com", username="100%real"))
    await env.repo.create_user(_user("d@example.com", username="100xreal"))
    underscore, _ = await env.repo.list_users(q="a_b", page=1, page_size=20)
    assert [u.email for u in underscore] == ["a_b@example.com"]
    percent, _ = await env.repo.list_users(q="100%", page=1, page_size=20)
    assert [u.email for u in percent] == ["c@example.com"]
    only_percent, _ = await env.repo.list_users(q="%", page=1, page_size=20)
    assert [u.email for u in only_percent] == ["c@example.com"]
    backslash, backslash_total = await env.repo.list_users(q="\\", page=1, page_size=20)
    assert backslash == [] and backslash_total == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(("page", "page_size"), [(0, 20), (-1, 20), (1, 0), (1, -5), (1, 101)])
async def test_list_users_rejects_out_of_contract_paging(env, page: int, page_size: int) -> None:
    with pytest.raises(ValueError):
        await env.repo.list_users(q="", page=page, page_size=page_size)


# ── update_user 不碰新列 ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_update_user_with_stale_object_does_not_roll_back_profile_columns(env) -> None:
    """模拟 logout / rehash 路径：读到旧对象 → 期间资料与强制标记被改 → 整行写回旧对象。新列必须保持库值。"""
    user = await env.repo.create_user(_user("a@example.com"))
    stale = await env.repo.get_user_by_id(str(user.id))
    assert stale is not None

    await env.repo.set_username(str(user.id), "Alice")
    async with env.engine.begin() as conn:  # set_avatar 到 Task 3 才实现，这里直接写库
        await conn.execute(sa.text("UPDATE users SET avatar_url = :a, must_change_password = 1 WHERE id = :id"), {"a": AVATAR_KEY, "id": str(user.id)})

    stale.token_version += 1
    await env.repo.update_user(stale)

    row = await _row(env, user.id)
    assert row["username"] == "Alice"
    assert row["avatar_url"] == AVATAR_KEY
    assert row["must_change_password"] in (1, True)
    assert row["token_version"] == 1, "既有认证列照常写回"
