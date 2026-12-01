"""真实 Postgres 上的用户仓储 SQL（用户账号系统 计划 Task 12 Step 1）。

``test_user_profile_migration.py`` 的 Postgres 往返只覆盖 schema 与唯一冲突映射。这里补的是**认证列写入本身**：
计划 Q18 要求 ``token_version = token_version + 1``、``UPDATE … WHERE token_version = :expected``、
``IS NOT DISTINCT FROM`` 全部在数据库内完成，而 SQLite 单写者串行、``rowcount`` / ``LIKE`` / NULL 比较又各有脾气——
只在 SQLite 上绿，不能证明这些语句在 Postgres 上同样原子、同样命中行数。

默认跳过：需要 ``TEST_POSTGRES_URL`` 指向一次性实例（每次在其中新建随机库、结束即删）与可选依赖 ``asyncpg``。
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections import Counter

import pytest
import pytest_asyncio
import sqlalchemy as sa
from sqlalchemy.engine.url import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import deerflow.persistence.models  # noqa: F401 — populate Base.metadata
from app.gateway.auth.models import User
from app.gateway.auth.repositories.base import (
    EmailAlreadyExistsError,
    PasswordSetupNotRequiredError,
    PasswordStateConflictError,
    UsernameAlreadyExistsError,
    UserNotFoundError,
)
from app.gateway.auth.repositories.sqlite import SQLiteUserRepository
from deerflow.persistence.bootstrap import bootstrap_schema

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest_asyncio.fixture
async def repo():
    pytest.importorskip("asyncpg")  # 可选 extra：默认 venv 未装时必须 skip，不能在建引擎处 ImportError
    base_url = os.environ.get("TEST_POSTGRES_URL")
    if not base_url:
        pytest.skip("TEST_POSTGRES_URL 未设置：真实 Postgres 校验在 Task 12 验收时执行")

    db_name = f"deerflow_users_{uuid.uuid4().hex[:12]}"
    parsed = make_url(base_url)
    maintenance = create_async_engine(parsed.set(database="postgres"), isolation_level="AUTOCOMMIT")
    async with maintenance.connect() as conn:
        await conn.execute(sa.text(f'CREATE DATABASE "{db_name}"'))
    engine = create_async_engine(parsed.set(database=db_name), pool_size=20, max_overflow=0)
    try:
        await bootstrap_schema(engine, backend="postgres")
        yield SQLiteUserRepository(async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()
        async with maintenance.connect() as conn:
            await conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
        await maintenance.dispose()


async def _user(repo: SQLiteUserRepository, email: str, **fields) -> User:
    return await repo.create_user(User(email=email, password_hash="old-hash", **fields))


async def test_reset_local_password_sets_every_credential_column_in_one_statement(repo) -> None:
    user = await _user(repo, "reset@example.com", needs_setup=True, username="Keep_Me")

    updated = await repo.reset_local_password(str(user.id), "reset-hash")

    assert (updated.password_hash, updated.token_version, updated.must_change_password, updated.needs_setup) == ("reset-hash", 1, True, False)
    assert (updated.email, updated.username) == ("reset@example.com", "Keep_Me")
    assert await repo.get_user_by_id(str(user.id)) == updated
    with pytest.raises(UserNotFoundError):
        await repo.reset_local_password(str(uuid.uuid4()), "whatever")


async def test_complete_password_setup_is_conditional_and_says_why_it_missed(repo) -> None:
    forced = await _user(repo, "forced@example.com", must_change_password=True)

    done = await repo.complete_password_setup(str(forced.id), expected_token_version=0, password_hash="new-hash")
    assert (done.password_hash, done.token_version, done.needs_setup, done.must_change_password) == ("new-hash", 1, False, False)

    with pytest.raises(PasswordSetupNotRequiredError):  # 标记已清：不再是强制用户
        await repo.complete_password_setup(str(forced.id), expected_token_version=1, password_hash="again")

    raced = await _user(repo, "raced@example.com", must_change_password=True)
    await repo.reset_local_password(str(raced.id), "admin-reset-hash")  # 管理员在中途重置：版本 0 → 1
    with pytest.raises(PasswordStateConflictError):
        await repo.complete_password_setup(str(raced.id), expected_token_version=0, password_hash="stale-write")
    still = await repo.get_user_by_id(str(raced.id))
    assert still is not None and (still.password_hash, still.token_version, still.must_change_password) == ("admin-reset-hash", 1, True)

    with pytest.raises(UserNotFoundError):
        await repo.complete_password_setup(str(uuid.uuid4()), expected_token_version=0, password_hash="x")


async def test_change_password_only_applies_to_the_version_it_was_read_at(repo) -> None:
    user = await _user(repo, "change@example.com", must_change_password=True)

    changed = await repo.change_password(str(user.id), expected_token_version=0, password_hash="h1")
    assert (changed.password_hash, changed.token_version, changed.must_change_password) == ("h1", 1, True), "普通改密不清强制标记"
    with pytest.raises(PasswordStateConflictError):
        await repo.change_password(str(user.id), expected_token_version=0, password_hash="h2")
    with pytest.raises(UserNotFoundError):
        await repo.change_password(str(uuid.uuid4()), expected_token_version=0, password_hash="h2")


async def test_rehash_replaces_only_the_hash_it_was_computed_from(repo) -> None:
    user = await _user(repo, "rehash@example.com")

    assert await repo.rehash_password_hash(str(user.id), old_hash="old-hash", new_hash="v2-hash") is True
    assert await repo.rehash_password_hash(str(user.id), old_hash="old-hash", new_hash="other") is False
    stored = await repo.get_user_by_id(str(user.id))
    assert stored is not None and (stored.password_hash, stored.token_version) == ("v2-hash", 0)


async def test_concurrent_bumps_never_lose_an_increment(repo) -> None:
    """读-改-写会在这里丢更新；``token_version = token_version + 1`` 在数据库内完成，必须恰好 +N。"""
    user = await _user(repo, "bump@example.com")
    attempts = 24

    versions = await asyncio.gather(*(repo.bump_token_version(str(user.id)) for _ in range(attempts)))

    assert sorted(versions) == list(range(1, attempts + 1)), "每次返回的新版本互不相同且连续"
    stored = await repo.get_user_by_id(str(user.id))
    assert stored is not None and stored.token_version == attempts
    with pytest.raises(UserNotFoundError):
        await repo.bump_token_version(str(uuid.uuid4()))


async def test_concurrent_reset_and_complete_never_let_the_stale_write_win(repo) -> None:
    """交错：管理员重置与用户改密抢同一行。无论谁先到，最终要么是重置的哈希、要么是用户的哈希 + 单调递增的版本，从不回滚。"""
    for round_no in range(12):
        user = await _user(repo, f"race{round_no}@example.com", must_change_password=True)
        outcomes = await asyncio.gather(
            repo.complete_password_setup(str(user.id), expected_token_version=0, password_hash="user-chosen"),
            repo.reset_local_password(str(user.id), "admin-reset"),
            return_exceptions=True,
        )
        stored = await repo.get_user_by_id(str(user.id))
        assert stored is not None
        complete_ok = not isinstance(outcomes[0], Exception)
        if complete_ok:
            # 用户先落库（版本 0→1，标记清除），随后管理员重置（1→2，标记重新置位，哈希是重置的）
            assert (stored.password_hash, stored.token_version, stored.must_change_password) == ("admin-reset", 2, True)
        else:
            assert isinstance(outcomes[0], PasswordStateConflictError | PasswordSetupNotRequiredError)
            assert (stored.password_hash, stored.token_version, stored.must_change_password) == ("admin-reset", 1, True)


async def test_set_avatar_compare_and_swap_returns_the_key_it_really_overwrote(repo) -> None:
    user = await _user(repo, "avatar@example.com")
    first, second = "a" * 32 + ".png", "b" * 32 + ".png"

    after_first, overwritten = await repo.set_avatar(str(user.id), first)
    assert (after_first.avatar_url, overwritten) == (first, None), "NULL → 值：IS NOT DISTINCT FROM 必须匹配 NULL"
    after_second, overwritten = await repo.set_avatar(str(user.id), second)
    assert (after_second.avatar_url, overwritten) == (second, first)
    cleared, overwritten = await repo.set_avatar(str(user.id), None)
    assert (cleared.avatar_url, overwritten) == (None, second)
    again, overwritten = await repo.set_avatar(str(user.id), None)
    assert (again.avatar_url, overwritten) == (None, None), "已无头像时清除也成功（NULL IS NOT DISTINCT FROM NULL）"

    keys = [f"{c}" * 32 + ".png" for c in "cdefghij"]
    results = await asyncio.gather(*(repo.set_avatar(str(user.id), key) for key in keys), return_exceptions=True)
    stored = await repo.get_user_by_id(str(user.id))
    assert stored is not None and stored.avatar_url in keys
    won = [r for r in results if not isinstance(r, Exception)]  # a writer may give up (AvatarWriteConflictError); it wrote nothing
    assert won, "at least one concurrent writer must succeed"
    assert stored.avatar_url not in {overwritten for _user, overwritten in won}, "最终留下的头像不会同时被报告为“已被覆盖”（否则调用方会删掉正在使用的文件）"
    # CAS 的另一半承诺：成功的写入首尾相接——每个被替换的值恰好被报告一次（起点是上面清空后的 NULL，终点是最后留下的那个 key），
    # 没有哪个 key 既没留下又没被报告（那是永远删不掉的孤儿文件）。去掉 CAS 谓词时，多个写入会读到同一个旧值、重复报告它。
    assert Counter(overwritten for _user, overwritten in won) == Counter([None] + [u.avatar_url for u, _overwritten in won if u.avatar_url != stored.avatar_url])


async def test_username_uniqueness_is_case_insensitive_and_a_user_may_recase_their_own(repo) -> None:
    alice = await _user(repo, "alice@example.com")
    bob = await _user(repo, "bob@example.com")

    await repo.set_username(str(alice.id), "Alice")
    with pytest.raises(UsernameAlreadyExistsError):
        await repo.set_username(str(bob.id), "aLiCe")
    recased = await repo.set_username(str(alice.id), "ALICE")
    assert recased.username == "ALICE"
    with pytest.raises(UsernameAlreadyExistsError):
        await repo.create_user(User(email="third@example.com", password_hash="h", username="alice"))
    with pytest.raises(EmailAlreadyExistsError):
        await repo.create_user(User(email="alice@example.com", password_hash="h"))


async def test_list_users_filters_case_insensitively_with_literal_wildcards_and_stable_paging(repo) -> None:
    for name in ("percent", "under_score", "plain"):
        await _user(repo, f"{name}@example.com")
    named = await _user(repo, "named@example.com")
    await repo.set_username(str(named.id), "Has_100%_Done")

    def emails(users: list[User]) -> set[str]:
        return {u.email for u in users}

    users, total = await repo.list_users(q="UNDER_", page=1, page_size=20)
    assert (emails(users), total) == ({"under_score@example.com"}, 1), "ILIKE 不区分大小写，且 _ 按字面匹配（不是单字符通配）"
    users, total = await repo.list_users(q="%", page=1, page_size=20)
    assert (emails(users), total) == ({"named@example.com"}, 1), "% 按字面匹配：只有用户名里真有 % 的那一行"
    users, total = await repo.list_users(q="has_100", page=1, page_size=20)
    assert emails(users) == {"named@example.com"}
    users, total = await repo.list_users(q="", page=1, page_size=3)
    assert (len(users), total) == (3, 4)
    rest, _ = await repo.list_users(q="", page=2, page_size=3)
    assert len(rest) == 1 and emails(users).isdisjoint(emails(rest))
    beyond, total = await repo.list_users(q="", page=9, page_size=3)
    assert (beyond, total) == ([], 4)
