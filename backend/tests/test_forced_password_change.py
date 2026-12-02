"""强制改密后端闭环（计划 Task 10）：``complete-password-setup``、AuthMiddleware 强制会话限制、认证列条件更新与 CLI。

整条真实链路 CSRF → Auth → 路由 → SQLite。交错（并发）用例不依赖线程：在被测流程“已经读到用户、尚未写回”的
那一刻，由替身函数让另一笔管理员重置真正落库，再看流程收尾时有没有把重置覆盖掉。
"""

from __future__ import annotations

import ast
import asyncio
import stat
from pathlib import Path
from uuid import uuid4

import bcrypt
import pytest
from _account_helpers import ADMIN_USERS, DEFAULT_PASSWORD, account_env, client_for, error_code, login, make_user, provider, reload_user
from fastapi.testclient import TestClient

from app.gateway.auth.models import User
from app.gateway.auth.password import hash_password, verify_password
from app.gateway.auth.repositories.base import PasswordSetupNotRequiredError, PasswordStateConflictError, UserNotFoundError

ME = "/api/v1/auth/me"
COMPLETE = "/api/v1/auth/complete-password-setup"
CHANGE = "/api/v1/auth/change-password"
FORCED = "password_change_required"
ADMIN_EMAIL = "admin@example.com"
TARGET_EMAIL = "target@example.com"
INITIAL_PASSWORD = "Init#Pass-2026-x"
NEW_PASSWORD = "Brand#New-Pass-77"
SECOND_TEMPORARY = "Second#Temp-Pass-31"


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    with account_env(tmp_path, monkeypatch):
        yield


@pytest.fixture
def app():
    from app.gateway.app import create_app

    return create_app()


@pytest.fixture
def admin():
    return make_user(ADMIN_EMAIL, role="admin")


def _reset_as_admin(app, admin, target_id) -> str:
    response = client_for(app, admin).post(f"{ADMIN_USERS}/{target_id}/reset-password")
    assert response.status_code == 200, response.text
    return response.json()["temporary_password"]


def _complete(client, new_password):
    return client.post(COMPLETE, json={"new_password": new_password})


def _assert_forced_block(response) -> None:
    assert response.status_code == 403 and error_code(response) == FORCED, response.text


def _forced_user(*, needs_setup: bool = False, must_change_password: bool = True, email: str = "forced@example.com") -> User:
    return asyncio.run(provider().create_user(email=email, password=INITIAL_PASSWORD, needs_setup=needs_setup, must_change_password=must_change_password))


# ── 管理员重置 → 强制改密 → 恢复正常 ─────────────────────────────────


def test_a_reset_user_can_only_read_me_until_a_different_password_is_set(app, admin) -> None:
    target = make_user(TARGET_EMAIL)
    laptop, _ = login(app, TARGET_EMAIL, DEFAULT_PASSWORD)
    phone, _ = login(app, TARGET_EMAIL, DEFAULT_PASSWORD)
    temporary = _reset_as_admin(app, admin, target.id)
    assert laptop.get(ME).status_code == 401 and phone.get(ME).status_code == 401, "两个旧客户端立即 401"

    session, logged_in = login(app, TARGET_EMAIL, temporary)
    assert logged_in.status_code == 200
    assert (logged_in.json()["must_change_password"], logged_in.json()["needs_setup"]) == (True, False)
    me = session.get(ME)
    assert me.status_code == 200 and (me.json()["must_change_password"], me.json()["needs_setup"]) == (True, False), "GET /me 可读"

    for refused in (
        session.patch(ME, json={"username": "Sneaky"}),
        session.post("/api/v1/auth/me/avatar", files={"file": ("a.png", b"not-even-read", "image/png")}),
        session.delete("/api/v1/auth/me/avatar"),
        session.get(f"/api/v1/auth/users/{target.id}/avatar", params={"v": "0" * 32}),
        session.post(CHANGE, json={"current_password": temporary, "new_password": NEW_PASSWORD}),
        session.get("/api/models"),
        session.post("/api/threads/abc/runs/stream"),
        session.get(ADMIN_USERS),
        session.get("/api/future-endpoint-that-does-not-exist"),
    ):
        _assert_forced_block(refused)
    assert reload_user(target.id).username is None, "被拒绝的写入没有任何副作用"

    bare = TestClient(app)
    bare.cookies.set("access_token", session.cookies.get("access_token"))
    no_csrf = _complete(bare, NEW_PASSWORD)
    assert no_csrf.status_code == 403 and "CSRF token missing" in no_csrf.json()["detail"], "CSRF 在 Auth 之外层：无 CSRF 先得到普通 403"

    reuse = _complete(session, temporary)
    assert reuse.status_code == 422 and error_code(reuse) == "password_reuse"
    stored = reload_user(target.id)
    assert (stored.must_change_password, stored.token_version) == (True, 1), "拒绝复用时强制标记与版本都不变"
    _assert_forced_block(session.patch(ME, json={"username": "Sneaky"}))

    done = _complete(session, NEW_PASSWORD)
    assert done.status_code == 200
    assert (done.json()["must_change_password"], done.json()["needs_setup"], done.json()["email"]) == (False, False, TARGET_EMAIL)
    assert "access_token=" in done.headers.get("set-cookie", ""), "同时重签 cookie"
    stored = reload_user(target.id)
    assert (stored.must_change_password, stored.needs_setup, stored.token_version) == (False, False, 2)

    assert session.patch(ME, json={"username": "Legit"}).status_code == 200, "新 cookie 可访问业务 API"
    assert login(app, TARGET_EMAIL, temporary)[1].status_code == 401, "临时密码失效"
    relogin = login(app, TARGET_EMAIL, NEW_PASSWORD)[1]
    assert relogin.status_code == 200 and relogin.json()["must_change_password"] is False


def test_a_precreated_account_is_forced_from_its_first_login(app, admin) -> None:
    created = client_for(app, admin).post(ADMIN_USERS, json={"email": "Fresh@EXAMPLE.COM", "initial_password": INITIAL_PASSWORD, "username": "FreshName"}).json()

    session, logged_in = login(app, created["email"], INITIAL_PASSWORD)

    assert logged_in.status_code == 200 and logged_in.json()["must_change_password"] is True
    _assert_forced_block(session.get("/api/models"))
    reuse = _complete(session, INITIAL_PASSWORD)
    assert reuse.status_code == 422 and error_code(reuse) == "password_reuse"
    done = _complete(session, NEW_PASSWORD)
    assert done.status_code == 200 and (done.json()["username"], done.json()["must_change_password"]) == ("FreshName", False), "资料不受改密影响"
    assert login(app, created["email"], INITIAL_PASSWORD)[1].status_code == 401
    assert login(app, created["email"], NEW_PASSWORD)[1].status_code == 200


def test_a_legacy_needs_setup_user_uses_the_same_flow(app) -> None:
    legacy = _forced_user(needs_setup=True, must_change_password=False, email="legacy@example.com")

    session, logged_in = login(app, legacy.email, INITIAL_PASSWORD)

    assert (logged_in.json()["needs_setup"], logged_in.json()["must_change_password"]) == (True, False)
    _assert_forced_block(session.get("/api/models"))
    assert _complete(session, INITIAL_PASSWORD).status_code == 422
    done = _complete(session, NEW_PASSWORD)
    assert done.status_code == 200 and (done.json()["needs_setup"], done.json()["must_change_password"]) == (False, False)
    stored = reload_user(legacy.id)
    assert (stored.needs_setup, stored.must_change_password) == (False, False)
    assert session.patch(ME, json={"username": "OldTimer"}).status_code == 200


def test_an_oauth_only_user_can_finish_after_being_reset(app, admin) -> None:
    oauth_only = asyncio.run(provider()._repo.create_user(User(email="oauth@example.com", password_hash=None, oauth_provider="github", oauth_id="gh-7")))
    temporary = _reset_as_admin(app, admin, oauth_only.id)

    session, logged_in = login(app, "oauth@example.com", temporary)

    assert logged_in.status_code == 200 and logged_in.json()["must_change_password"] is True
    assert _complete(session, NEW_PASSWORD).status_code == 200
    stored = reload_user(oauth_only.id)
    assert (stored.oauth_provider, stored.oauth_id, stored.must_change_password) == ("github", "gh-7", False)
    assert login(app, "oauth@example.com", NEW_PASSWORD)[1].status_code == 200


# ── complete-password-setup 的拒绝路径 ───────────────────────────────


def test_a_user_who_is_not_forced_gets_409_and_nothing_changes(app) -> None:
    plain = make_user("plain@example.com")
    session, _ = login(app, "plain@example.com", DEFAULT_PASSWORD)
    before = reload_user(plain.id)

    response = _complete(session, NEW_PASSWORD)

    assert response.status_code == 409 and error_code(response) == "password_setup_not_required"
    assert reload_user(plain.id) == before


@pytest.mark.parametrize("weak", ["short7!", "iloveyou", "PASSWORD123"], ids=["too-short", "common", "common-upper"])
def test_a_weak_new_password_is_a_default_422_and_leaves_the_forced_state_alone(app, weak) -> None:
    forced = _forced_user()
    session, _ = login(app, forced.email, INITIAL_PASSWORD)

    response = _complete(session, weak)

    assert response.status_code == 422 and isinstance(response.json()["detail"], list), "强度类 422 保持 FastAPI 默认列表形态"
    stored = reload_user(forced.id)
    assert (stored.must_change_password, stored.token_version) == (True, 0)


@pytest.mark.parametrize("extra", [{"current_password": "x"}, {"new_email": "other@example.com"}, {"system_role": "admin"}], ids=["current_password", "new_email", "system_role"])
def test_complete_rejects_unknown_fields(app, extra) -> None:
    forced = _forced_user()
    session, _ = login(app, forced.email, INITIAL_PASSWORD)

    response = session.post(COMPLETE, json={"new_password": NEW_PASSWORD, **extra})

    assert response.status_code == 422
    assert any(entry["type"] == "extra_forbidden" for entry in response.json()["detail"])
    assert reload_user(forced.id).must_change_password is True


def test_complete_is_not_reachable_anonymously_and_needs_a_csrf_pair(app) -> None:
    forced = _forced_user()
    anonymous = TestClient(app)
    anonymous.cookies.set("csrf_token", "c")
    assert anonymous.post(COMPLETE, json={"new_password": NEW_PASSWORD}, headers={"X-CSRF-Token": "c"}).status_code == 401

    session, _ = login(app, forced.email, INITIAL_PASSWORD)
    del session.headers["X-CSRF-Token"]
    assert _complete(session, NEW_PASSWORD).status_code == 403
    assert reload_user(forced.id).must_change_password is True


# ── 普通改密保持原样、不再接受 new_email ────────────────────────────


def test_change_password_still_needs_the_current_password_and_rejects_new_email(app) -> None:
    plain = make_user("plain@example.com")
    session, _ = login(app, "plain@example.com", DEFAULT_PASSWORD)
    old_cookie = session.cookies.get("access_token")

    wrong = session.post(CHANGE, json={"current_password": "Wrong#Pass-123", "new_password": NEW_PASSWORD})
    assert wrong.status_code == 400 and error_code(wrong) == "invalid_credentials"

    smuggled = session.post(CHANGE, json={"current_password": DEFAULT_PASSWORD, "new_password": NEW_PASSWORD, "new_email": "stolen@example.com"})
    assert smuggled.status_code == 422 and any(e["type"] == "extra_forbidden" for e in smuggled.json()["detail"])
    unchanged = reload_user(plain.id)
    assert (unchanged.email, unchanged.token_version) == ("plain@example.com", 0)
    assert verify_password(DEFAULT_PASSWORD, unchanged.password_hash)

    ok = session.post(CHANGE, json={"current_password": DEFAULT_PASSWORD, "new_password": NEW_PASSWORD})
    assert ok.status_code == 200
    stored = reload_user(plain.id)
    assert (stored.email, stored.token_version, stored.needs_setup, stored.must_change_password) == ("plain@example.com", 1, False, False)
    assert verify_password(NEW_PASSWORD, stored.password_hash)
    assert session.get(ME).status_code == 200, "重签的 cookie 可用"
    stale = TestClient(app)
    stale.cookies.set("access_token", old_cookie)
    assert stale.get(ME).status_code == 401, "旧 cookie 失效"


def test_self_service_accounts_are_never_forced(app, admin) -> None:
    registered = TestClient(app).post("/api/v1/auth/register", json={"email": "walkin@example.com", "password": NEW_PASSWORD})
    assert registered.status_code == 201
    assert (registered.json()["must_change_password"], registered.json()["needs_setup"]) == (False, False)
    logged_in = login(app, "walkin@example.com", NEW_PASSWORD)[1]
    assert (logged_in.json()["must_change_password"], logged_in.json()["needs_setup"]) == (False, False)


# ── 管理员 CLI ───────────────────────────────────────────────────────


def test_cli_reset_forces_a_password_change_and_keeps_the_email(app, tmp_path, capsys) -> None:
    from app.gateway.auth import reset_admin
    from deerflow.persistence.engine import get_session_factory

    admin = make_user(ADMIN_EMAIL, role="admin")
    bystander = make_user("bystander@example.com")

    code = asyncio.run(reset_admin.reset_password(get_session_factory(), None))

    out = capsys.readouterr().out
    assert code == 0
    stored = reload_user(admin.id)
    assert (stored.email, stored.must_change_password, stored.needs_setup, stored.token_version) == (ADMIN_EMAIL, True, False, 1)
    assert reload_user(bystander.id).token_version == 0

    credentials = tmp_path / "home" / "admin_initial_credentials.txt"
    assert stat.S_IMODE(credentials.stat().st_mode) == 0o600
    fields = dict(line.split(": ", 1) for line in credentials.read_text(encoding="utf-8").splitlines() if ": " in line and not line.startswith("#"))
    assert fields["email"] == ADMIN_EMAIL and verify_password(fields["password"], stored.password_hash)
    assert fields["password"] not in out, "密码只写文件，不进 stdout"
    assert "password change" in out and "new email" not in out.lower(), "不再要求改邮箱"

    session, logged_in = login(app, ADMIN_EMAIL, fields["password"])
    assert logged_in.json()["must_change_password"] is True
    _assert_forced_block(session.get(ADMIN_USERS))
    assert _complete(session, NEW_PASSWORD).status_code == 200
    assert session.get(ADMIN_USERS).status_code == 200


def test_cli_can_target_any_user_by_email_and_reports_a_missing_one(capsys) -> None:
    from app.gateway.auth import reset_admin
    from deerflow.persistence.engine import get_session_factory

    plain = make_user("plain@example.com")

    assert asyncio.run(reset_admin.reset_password(get_session_factory(), "plain@example.com")) == 0
    assert reload_user(plain.id).must_change_password is True

    assert asyncio.run(reset_admin.reset_password(get_session_factory(), "nobody@example.com")) == 1
    assert "not found" in capsys.readouterr().err


def test_cli_changes_nothing_when_the_credentials_file_cannot_be_written(app, monkeypatch, capsys) -> None:
    """The cleartext only ever exists in the file: if it cannot be written, the stored password must stay."""
    from app.gateway.auth import reset_admin
    from deerflow.persistence.engine import get_session_factory

    admin = make_user(ADMIN_EMAIL, role="admin")
    before = reload_user(admin.id)

    def disk_full(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(reset_admin, "write_initial_credentials", disk_full)

    assert asyncio.run(reset_admin.reset_password(get_session_factory(), ADMIN_EMAIL)) == 1
    after = reload_user(admin.id)
    assert (after.password_hash, after.token_version, after.must_change_password) == (before.password_hash, before.token_version, before.must_change_password)
    err = capsys.readouterr().err
    assert "No space left on device" in err and "not changed" in err


def test_cli_withdraws_the_credentials_file_when_the_reset_did_not_land(app, tmp_path, monkeypatch, capsys) -> None:
    """A file that names a password the account does not have must not be left for an operator to pick up."""
    from app.gateway.auth import reset_admin
    from app.gateway.auth.repositories.base import UserNotFoundError
    from deerflow.persistence.engine import get_session_factory

    make_user("plain@example.com")

    async def vanished(self: object, user_id: str, password_hash: str) -> None:
        raise UserNotFoundError(user_id)

    monkeypatch.setattr(reset_admin.SQLiteUserRepository, "reset_local_password", vanished)

    assert asyncio.run(reset_admin.reset_password(get_session_factory(), "plain@example.com")) == 1
    assert "disappeared" in capsys.readouterr().err
    assert not (tmp_path / "home" / "admin_initial_credentials.txt").exists()


# ── 交错：另一笔重置恰好落在“已读、未写”之间 ─────────────────────────


def test_a_reset_landing_during_a_login_rehash_is_not_overwritten(app, admin, monkeypatch) -> None:
    from app.gateway.auth import local_provider

    legacy_hash = bcrypt.hashpw(DEFAULT_PASSWORD.encode(), bcrypt.gensalt()).decode()
    target = asyncio.run(provider()._repo.create_user(User(email=TARGET_EMAIL, password_hash=legacy_hash)))
    real_hash = local_provider.hash_password_async

    async def hash_then_get_reset(password):
        new_hash = await real_hash(password)
        await provider().reset_local_password(str(target.id), hash_password(SECOND_TEMPORARY))  # 管理员重置恰好此刻落库
        return new_hash

    with monkeypatch.context() as interleave:
        interleave.setattr(local_provider, "hash_password_async", hash_then_get_reset)
        session, logged_in = login(app, TARGET_EMAIL, DEFAULT_PASSWORD)

    assert logged_in.status_code == 200
    stored = reload_user(target.id)
    assert verify_password(SECOND_TEMPORARY, stored.password_hash), "重置写入的哈希没有被 rehash 覆盖"
    assert (stored.token_version, stored.must_change_password) == (1, True), "token_version 没有被写回旧值"
    assert session.get(ME).status_code == 401, "用旧读取签出的 cookie 仍是 401"
    assert login(app, TARGET_EMAIL, SECOND_TEMPORARY)[1].status_code == 200, "最新临时密码可登录"


def test_a_reset_landing_during_logout_is_neither_rolled_back_nor_resurrected(app, admin, monkeypatch) -> None:
    from app.gateway.routers import auth as auth_router

    target = make_user(TARGET_EMAIL)
    session, _ = login(app, TARGET_EMAIL, DEFAULT_PASSWORD)
    real_read = auth_router.get_optional_user_from_request

    async def read_then_get_reset(request):
        user = await real_read(request)  # logout 已读到 token_version=0 的用户
        await provider().reset_local_password(str(target.id), hash_password(SECOND_TEMPORARY))
        return user

    with monkeypatch.context() as interleave:
        interleave.setattr(auth_router, "get_optional_user_from_request", read_then_get_reset)
        assert session.post("/api/v1/auth/logout").status_code == 200

    stored = reload_user(target.id)
    assert verify_password(SECOND_TEMPORARY, stored.password_hash) and not verify_password(DEFAULT_PASSWORD, stored.password_hash), "旧密码没有复活"
    assert stored.token_version == 2, "重置 +1、登出 +1：单调递增，没有回滚"
    assert login(app, TARGET_EMAIL, SECOND_TEMPORARY)[1].status_code == 200


def test_a_second_reset_during_complete_wins_and_complete_is_a_409(app, admin, monkeypatch) -> None:
    from app.gateway.routers import auth as auth_router

    target = make_user(TARGET_EMAIL)
    session, _ = login(app, TARGET_EMAIL, _reset_as_admin(app, admin, target.id))
    real_hash = auth_router.hash_password_async

    async def hash_then_get_reset_again(password):
        new_hash = await real_hash(password)
        await provider().reset_local_password(str(target.id), hash_password(SECOND_TEMPORARY))
        return new_hash

    with monkeypatch.context() as interleave:
        interleave.setattr(auth_router, "hash_password_async", hash_then_get_reset_again)
        response = _complete(session, NEW_PASSWORD)

    assert response.status_code == 409 and error_code(response) == "password_state_conflict"
    stored = reload_user(target.id)
    assert verify_password(SECOND_TEMPORARY, stored.password_hash) and not verify_password(NEW_PASSWORD, stored.password_hash), "第二次重置不被覆盖"
    assert (stored.token_version, stored.must_change_password) == (2, True)
    assert session.get(ME).status_code == 401, "输掉竞态的会话已失效；前端据此提示重新登录"


def test_a_change_password_that_loses_to_a_reset_is_409(app, admin, monkeypatch) -> None:
    from app.gateway.routers import auth as auth_router

    target = make_user(TARGET_EMAIL)
    session, _ = login(app, TARGET_EMAIL, DEFAULT_PASSWORD)
    real_hash = auth_router.hash_password_async

    async def hash_then_get_reset(password):
        new_hash = await real_hash(password)
        await provider().reset_local_password(str(target.id), hash_password(SECOND_TEMPORARY))
        return new_hash

    with monkeypatch.context() as interleave:
        interleave.setattr(auth_router, "hash_password_async", hash_then_get_reset)
        response = session.post(CHANGE, json={"current_password": DEFAULT_PASSWORD, "new_password": NEW_PASSWORD})

    assert response.status_code == 409 and error_code(response) == "password_state_conflict"
    stored = reload_user(target.id)
    assert verify_password(SECOND_TEMPORARY, stored.password_hash) and stored.token_version == 1


def test_two_resets_in_a_row_keep_the_last_one_and_count_both() -> None:
    user = make_user(TARGET_EMAIL)

    asyncio.run(provider().reset_local_password(str(user.id), "first-hash"))
    asyncio.run(provider().reset_local_password(str(user.id), "second-hash"))

    stored = reload_user(user.id)
    assert (stored.password_hash, stored.token_version, stored.must_change_password) == ("second-hash", 2, True)


# ── 仓储：聚焦的条件更新 ─────────────────────────────────────────────


def test_complete_password_setup_clears_both_flags_in_one_conditional_update() -> None:
    user = _forced_user(needs_setup=True, must_change_password=True)

    updated = asyncio.run(provider().complete_password_setup(str(user.id), expected_token_version=0, password_hash="h2"))

    assert (updated.password_hash, updated.token_version, updated.needs_setup, updated.must_change_password) == ("h2", 1, False, False)
    assert reload_user(user.id) == updated


def test_complete_password_setup_with_a_stale_version_conflicts_and_changes_nothing() -> None:
    user = _forced_user()
    asyncio.run(provider().reset_local_password(str(user.id), "reset-hash"))
    before = reload_user(user.id)

    with pytest.raises(PasswordStateConflictError):
        asyncio.run(provider().complete_password_setup(str(user.id), expected_token_version=0, password_hash="h2"))

    assert reload_user(user.id) == before


def test_complete_password_setup_for_a_plain_or_missing_user_says_which() -> None:
    plain = make_user("plain@example.com")

    with pytest.raises(PasswordSetupNotRequiredError):
        asyncio.run(provider().complete_password_setup(str(plain.id), expected_token_version=0, password_hash="h2"))
    with pytest.raises(UserNotFoundError):
        asyncio.run(provider().complete_password_setup(str(uuid4()), expected_token_version=0, password_hash="h2"))
    assert reload_user(plain.id).password_hash != "h2"


def test_change_password_is_conditional_on_the_token_version_and_leaves_flags_alone() -> None:
    forced = _forced_user()

    updated = asyncio.run(provider().change_password(str(forced.id), expected_token_version=0, password_hash="h2"))
    assert (updated.password_hash, updated.token_version, updated.must_change_password) == ("h2", 1, True), "只有 complete 才清强制标记"

    with pytest.raises(PasswordStateConflictError):
        asyncio.run(provider().change_password(str(forced.id), expected_token_version=0, password_hash="h3"))
    with pytest.raises(UserNotFoundError):
        asyncio.run(provider().change_password(str(uuid4()), expected_token_version=0, password_hash="h3"))
    assert reload_user(forced.id).password_hash == "h2"


def test_bump_token_version_counts_in_the_database_not_from_a_stale_copy() -> None:
    user = make_user(TARGET_EMAIL)
    asyncio.run(provider().reset_local_password(str(user.id), "h"))
    asyncio.run(provider().reset_local_password(str(user.id), "h"))

    assert asyncio.run(provider().bump_token_version(str(user.id))) == 3, "持有的 user 对象版本是 0，数据库里是 2"
    assert reload_user(user.id).token_version == 3
    with pytest.raises(UserNotFoundError):
        asyncio.run(provider().bump_token_version(str(uuid4())))


def test_rehash_replaces_only_the_hash_it_was_computed_from() -> None:
    user = asyncio.run(provider()._repo.create_user(User(email=TARGET_EMAIL, password_hash="old-hash")))

    assert asyncio.run(provider().rehash_password_hash(str(user.id), old_hash="old-hash", new_hash="new-hash")) is True
    assert asyncio.run(provider().rehash_password_hash(str(user.id), old_hash="old-hash", new_hash="other-hash")) is False, "哈希已被替换：不覆盖"
    stored = reload_user(user.id)
    assert (stored.password_hash, stored.token_version) == ("new-hash", 0), "不碰 token_version"


# ── 收口：app 代码里不再有人用整行写回 ───────────────────────────────


def test_no_app_code_calls_update_user_except_the_provider_passthrough() -> None:
    class UpdateUserCalls(ast.NodeVisitor):
        def __init__(self, module: str) -> None:
            self.module, self.scope, self.found = module, ["<module>"], set()

        def _enter(self, node) -> None:
            self.scope.append(node.name)
            self.generic_visit(node)
            self.scope.pop()

        visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _enter  # noqa: N815

        def visit_Call(self, node: ast.Call) -> None:
            if isinstance(node.func, ast.Attribute) and node.func.attr == "update_user":
                self.found.add((self.module, ".".join(self.scope[1:]) or "<module>"))
            self.generic_visit(node)

    app_dir = Path(__file__).resolve().parents[1] / "app"
    callers: set[tuple[str, str]] = set()
    for path in sorted(app_dir.rglob("*.py")):
        visitor = UpdateUserCalls(path.relative_to(app_dir).as_posix())
        visitor.visit(ast.parse(path.read_text(encoding="utf-8")))
        callers |= visitor.found
    assert callers == {("gateway/auth/local_provider.py", "LocalAuthProvider.update_user")}, "认证列的写入必须走聚焦的条件更新（计划 Q18）；整行写回只剩 provider 里的透传"
