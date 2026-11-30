"""管理员重置普通用户密码（计划 Task 9 Step 3–4）：``POST /api/v1/auth/admin/users/{id}/reset-password``。

重置只对普通用户生效，临时密码只在这一次响应里出现；旧会话对新请求立即失效，且除“再次重置”外没有任何路径能读回它。
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import string
from uuid import uuid4

import pytest
from _account_helpers import ADMIN_USERS, CSRF, DEFAULT_PASSWORD, account_env, admin_records, capture_logs, client_for, error_code, login, make_user, parse_admin_record, provider, reload_user
from fastapi.testclient import TestClient

from app.gateway.auth.models import User
from app.gateway.auth.password import TEMPORARY_PASSWORD_ALPHABET, generate_temporary_password, verify_password
from app.gateway.auth.repositories.base import UserNotFoundError

ADMIN_EMAIL = "admin@example.com"
TARGET_EMAIL = "target@example.com"
SENTINEL_TEMP = "Sentinel-Temp-Pw-5521"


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


def _reset_url(user_id) -> str:
    return f"{ADMIN_USERS}/{user_id}/reset-password"


def _reset(client, user_id) -> str:
    response = client.post(_reset_url(user_id))
    assert response.status_code == 200, response.text
    return response.json()["temporary_password"]


# ── 生成器 ───────────────────────────────────────────────────────────


def test_temporary_password_alphabet_excludes_every_ambiguous_character() -> None:
    assert len(TEMPORARY_PASSWORD_ALPHABET) == 55
    assert set(TEMPORARY_PASSWORD_ALPHABET) == set(string.ascii_letters + string.digits) - set("0O1oIlL")


def test_generated_temporary_password_is_twelve_characters_from_the_alphabet() -> None:
    samples = {generate_temporary_password() for _ in range(300)}

    assert len(samples) == 300, "300 个样本两两不同（12 位 × 55 字符，碰撞概率可忽略）"
    for sample in samples:
        assert len(sample) == 12 and set(sample) <= set(TEMPORARY_PASSWORD_ALPHABET)


def test_generator_draws_every_character_with_secrets_choice(monkeypatch) -> None:
    real_choice = secrets.choice
    draws: list[object] = []

    def spy(sequence):
        draws.append(sequence)
        return real_choice(sequence)

    monkeypatch.setattr(secrets, "choice", spy)

    password = generate_temporary_password()

    assert len(password) == 12
    assert draws == [TEMPORARY_PASSWORD_ALPHABET] * 12, "必须逐字符经 secrets.choice 取自同一 alphabet（不是 random）"


# ── 重置成功 ─────────────────────────────────────────────────────────


def test_reset_returns_a_one_time_password_and_forces_a_change(app, admin) -> None:
    target = make_user(TARGET_EMAIL, username="Target")

    response = client_for(app, admin).post(_reset_url(target.id))

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert set(response.json()) == {"temporary_password"}
    temporary = response.json()["temporary_password"]
    assert len(temporary) == 12 and set(temporary) <= set(TEMPORARY_PASSWORD_ALPHABET)

    stored = reload_user(target.id)
    assert stored is not None
    assert (stored.token_version, stored.must_change_password, stored.needs_setup) == (1, True, False), "token_version 只 +1"
    assert stored.password_hash is not None
    assert verify_password(temporary, stored.password_hash) and not verify_password(DEFAULT_PASSWORD, stored.password_hash)
    assert (stored.email, stored.username, stored.system_role) == (TARGET_EMAIL, "Target", "user"), "只动认证列，资料与邮箱不变"


def test_both_old_sessions_are_revoked_for_new_requests_immediately(app, admin) -> None:
    make_user(TARGET_EMAIL)
    laptop, laptop_login = login(app, TARGET_EMAIL, DEFAULT_PASSWORD)
    phone, phone_login = login(app, TARGET_EMAIL, DEFAULT_PASSWORD)
    assert laptop_login.status_code == phone_login.status_code == 200
    assert laptop.get("/api/v1/auth/me").status_code == phone.get("/api/v1/auth/me").status_code == 200
    target_id = laptop.get("/api/v1/auth/me").json()["id"]

    _reset(client_for(app, admin), target_id)

    for old_session in (laptop, phone):
        denied = old_session.get("/api/v1/auth/me")
        assert denied.status_code == 401 and error_code(denied) == "token_invalid"
    assert reload_user(target_id).token_version == 1


def test_oauth_only_plain_user_can_be_reset_and_keeps_the_oauth_link(app, admin) -> None:
    oauth_only = asyncio.run(provider()._repo.create_user(User(email="oauth@example.com", password_hash=None, oauth_provider="github", oauth_id="gh-42")))

    temporary = _reset(client_for(app, admin), oauth_only.id)

    stored = reload_user(oauth_only.id)
    assert stored is not None and stored.password_hash is not None
    assert verify_password(temporary, stored.password_hash)
    assert (stored.oauth_provider, stored.oauth_id, stored.must_change_password, stored.token_version) == ("github", "gh-42", True, 1)


def test_a_second_reset_supersedes_the_first_temporary_password(app, admin) -> None:
    target = make_user(TARGET_EMAIL)
    client = client_for(app, admin)

    first = _reset(client, target.id)
    second = _reset(client, target.id)

    assert first != second
    assert login(app, TARGET_EMAIL, first)[1].status_code == 401, "第一个临时密码立即失效"
    assert login(app, TARGET_EMAIL, second)[1].status_code == 200
    assert reload_user(target.id).token_version == 2


# ── 保密边界 ─────────────────────────────────────────────────────────


def test_the_temporary_password_and_hash_stay_out_of_logs_and_later_reads(app, admin, caplog) -> None:
    capture_logs(caplog)
    target = make_user(TARGET_EMAIL)
    client = client_for(app, admin)

    temporary = _reset(client, target.id)
    stored_hash = reload_user(target.id).password_hash
    listing = client.get(ADMIN_USERS, params={"q": "target@"})

    assert listing.status_code == 200
    for label, text in (("用户列表", listing.text), ("日志", caplog.text)):
        assert temporary not in text, label
        assert stored_hash not in text, label

    (record,) = admin_records(caplog)
    assert record.levelno == logging.INFO
    line = parse_admin_record(record)
    assert (line["actor"], line["target"], line["action"], line["reason"]) == (str(admin.id), str(target.id), "password_reset", None)


def test_no_route_can_read_a_temporary_password_back(app) -> None:
    routes = [(method, getattr(route, "path", "")) for route in app.routes for method in (getattr(route, "methods", None) or ())]
    assert {(m, p) for m, p in routes if p.startswith(ADMIN_USERS)} == {
        ("GET", ADMIN_USERS),
        ("POST", ADMIN_USERS),
        ("PATCH", f"{ADMIN_USERS}/{{user_id}}"),
        ("POST", f"{ADMIN_USERS}/{{user_id}}/avatar"),
        ("DELETE", f"{ADMIN_USERS}/{{user_id}}/avatar"),
        ("POST", f"{ADMIN_USERS}/{{user_id}}/reset-password"),
    }
    assert [(m, p) for m, p in routes if "password" in p and m in ("GET", "HEAD")] == [], "任何含 password 的路径都不得提供读取（GET/HEAD）"


def test_a_failed_database_write_never_reveals_a_password(app, admin, monkeypatch, caplog) -> None:
    from app.gateway.routers import auth_admin

    capture_logs(caplog)
    target = make_user(TARGET_EMAIL)
    before = reload_user(target.id)
    monkeypatch.setattr(auth_admin, "generate_temporary_password", lambda: SENTINEL_TEMP)

    async def database_is_down(*_args, **_kwargs):
        raise RuntimeError("database is down")

    monkeypatch.setattr(provider(), "reset_local_password", database_is_down)

    response = client_for(app, admin, raise_server_exceptions=False).post(_reset_url(target.id))

    assert response.status_code == 500
    assert SENTINEL_TEMP not in response.text and SENTINEL_TEMP not in caplog.text
    assert reload_user(target.id) == before


def test_the_endpoint_returns_what_the_generator_produced_and_stores_only_its_hash(app, admin, monkeypatch) -> None:
    from app.gateway.routers import auth_admin

    target = make_user(TARGET_EMAIL)
    monkeypatch.setattr(auth_admin, "generate_temporary_password", lambda: SENTINEL_TEMP)

    response = client_for(app, admin).post(_reset_url(target.id))

    assert response.json() == {"temporary_password": SENTINEL_TEMP}
    stored = reload_user(target.id)
    assert stored is not None and stored.password_hash is not None and SENTINEL_TEMP not in stored.password_hash
    assert verify_password(SENTINEL_TEMP, stored.password_hash)


# ── 目标与权限 ───────────────────────────────────────────────────────


def test_admin_targets_including_the_caller_are_refused_and_untouched(app, admin, caplog) -> None:
    other_admin = make_user("admin2@example.com", role="admin")
    caplog.set_level(logging.INFO)
    client = client_for(app, admin)

    for target in (other_admin, admin):
        before = reload_user(target.id)
        response = client.post(_reset_url(target.id))
        assert response.status_code == 403 and error_code(response) == "admin_target_forbidden"
        assert "temporary_password" not in response.text
        assert reload_user(target.id) == before, "目标 admin 的哈希与 token_version 都不变"

    lines = [parse_admin_record(r) for r in admin_records(caplog)]
    assert [(line["target"], line["action"], line["reason"]) for line in lines] == [(str(other_admin.id), "password_reset", "admin_target_forbidden"), (str(admin.id), "password_reset", "admin_target_forbidden")]
    assert all(r.levelno == logging.WARNING for r in admin_records(caplog))


def test_unknown_target_is_404_user_not_found_and_logged(app, admin, caplog) -> None:
    caplog.set_level(logging.INFO)
    ghost = uuid4()

    response = client_for(app, admin).post(_reset_url(ghost))

    assert response.status_code == 404 and error_code(response) == "user_not_found"
    (record,) = admin_records(caplog)
    assert record.levelno == logging.WARNING
    assert parse_admin_record(record)["target"] == str(ghost) and parse_admin_record(record)["reason"] == "user_not_found"


def test_malformed_target_id_is_a_redacted_422(app, admin) -> None:
    response = client_for(app, admin).post(_reset_url("not-a-uuid"))

    assert response.status_code == 422
    assert all(set(entry) == {"type", "loc", "msg"} for entry in response.json()["detail"])


def test_only_admins_holding_a_csrf_pair_can_reset(app, admin) -> None:
    plain = make_user("plain@example.com")
    target = make_user(TARGET_EMAIL)
    before = reload_user(target.id)
    url = _reset_url(target.id)

    forbidden = client_for(app, plain).post(url)
    assert forbidden.status_code == 403 and forbidden.json()["detail"] == "Admin access required"

    anonymous = TestClient(app)
    anonymous.cookies.set("csrf_token", CSRF)
    unauthenticated = anonymous.post(url, headers={"X-CSRF-Token": CSRF})
    assert unauthenticated.status_code == 401 and error_code(unauthenticated) == "not_authenticated"

    missing = client_for(app, admin, csrf=False).post(url)
    assert missing.status_code == 403 and "CSRF token missing" in missing.json()["detail"]

    mismatched = client_for(app, admin)
    mismatched.headers["X-CSRF-Token"] = "not-the-cookie-value"
    assert mismatched.post(url).status_code == 403

    assert reload_user(target.id) == before, "被拒的请求没有任何副作用"
    assert client_for(app, admin).post(url).status_code == 200, "合法 CSRF 才进入业务校验"


# ── 仓储方法 ─────────────────────────────────────────────────────────


def test_reset_local_password_updates_only_the_credential_columns() -> None:
    legacy = asyncio.run(provider().create_user(email="repo@example.com", password=DEFAULT_PASSWORD, needs_setup=True))  # 旧 CLI 重置过的账号：needs_setup=true
    user = asyncio.run(provider().set_username(str(legacy.id), "RepoName"))
    stale = reload_user(user.id)
    assert stale is not None and stale.needs_setup is True

    updated = asyncio.run(provider().reset_local_password(str(user.id), "new-hash-value"))

    assert (updated.password_hash, updated.token_version, updated.must_change_password, updated.needs_setup) == ("new-hash-value", stale.token_version + 1, True, False), "强制标记收敛为 must=true、needs_setup=false"
    assert (updated.email, updated.username, updated.avatar_url, updated.system_role) == (stale.email, "RepoName", None, "user")
    assert reload_user(user.id) == updated


def test_reset_local_password_on_a_missing_user_raises_user_not_found() -> None:
    with pytest.raises(UserNotFoundError):
        asyncio.run(provider().reset_local_password(str(uuid4()), "whatever"))
