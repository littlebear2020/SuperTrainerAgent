"""管理员预建普通账号（计划 Task 9 Step 1–2）：``POST /api/v1/auth/admin/users``。

真实 CSRF → Auth → 路由 → SQLite 链路。重点是两件事：创建出来的账号形态（强制改密、无会话、邮箱归一化），
以及初始密码的保密边界——响应、422 错误体、日志、后续列表任何位置都不得出现它。
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime

import pytest
from _account_helpers import ADMIN_USERS, CSRF, DEFAULT_PASSWORD, account_env, admin_records, capture_logs, client_for, error_code, login, make_user, parse_admin_record, provider, reload_user
from fastapi.testclient import TestClient

from app.gateway.auth.password import verify_password

ADMIN_EMAIL = "admin@example.com"
GOOD_PASSWORD = "Init#Pass-2026-x"
SENTINEL = "Sentinel-Init-Pw-9137"  # 仅用于“它不得出现在任何地方”的断言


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


def _exists(email: str) -> bool:
    return asyncio.run(provider().get_user_by_email(email)) is not None


def _assert_redacted(response) -> None:
    detail = response.json()["detail"]
    assert isinstance(detail, list) and detail, "Pydantic 校验类 422 保持默认的列表形态"
    for entry in detail:
        assert set(entry) == {"type", "loc", "msg"}, f"每条错误只保留 type/loc/msg，不得含 input/ctx：{entry}"


# ── 成功路径 ─────────────────────────────────────────────────────────


def test_create_returns_a_normalized_forced_plain_user_and_leaves_the_admin_session_alone(app, admin) -> None:
    client = client_for(app, admin)

    response = client.post(ADMIN_USERS, json={"email": "User@EXAMPLE.COM", "initial_password": GOOD_PASSWORD, "username": "  Newbie  "})

    assert response.status_code == 201
    body = response.json()
    assert body["email"] == "User@example.com", "域名小写、本地部分保留；交付给用户的登录邮箱以响应为准"
    assert (body["system_role"], body["username"], body["avatar_url"]) == ("user", "Newbie", None)
    assert (body["must_change_password"], body["needs_setup"], body["status"]) == (True, False, "normal")
    assert datetime.fromisoformat(body["created_at"]).tzinfo is not None
    assert set(body) == {"id", "email", "system_role", "needs_setup", "must_change_password", "username", "avatar_url", "created_at", "status"}

    stored = reload_user(body["id"])
    assert stored is not None
    assert (stored.token_version, stored.avatar_url, stored.oauth_provider, stored.oauth_id) == (0, None, None, None)
    assert stored.password_hash is not None and verify_password(GOOD_PASSWORD, stored.password_hash)

    assert "set-cookie" not in response.headers, "预建不签发任何会话 cookie"
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200 and me.json()["email"] == ADMIN_EMAIL, "管理员自己的会话不受影响"


@pytest.mark.parametrize("extra", [{}, {"username": None}], ids=["omitted", "null"])
def test_create_without_username_leaves_it_null(app, admin, extra) -> None:
    response = client_for(app, admin).post(ADMIN_USERS, json={"email": "plain@example.com", "initial_password": GOOD_PASSWORD, **extra})

    assert response.status_code == 201 and response.json()["username"] is None
    stored = reload_user(response.json()["id"])
    assert stored is not None and stored.username is None


def test_create_ignores_the_invite_gate_and_does_not_consume_a_code(app, admin) -> None:
    client = client_for(app, admin)
    enabled = client.put("/api/v1/auth/invite-config", json={"enabled": True, "code": "INVITE-ONE-1", "max_uses": 1, "expires_at": None})
    assert enabled.status_code == 200 and enabled.json()["enabled"] is True
    walk_in = TestClient(app).post("/api/v1/auth/register", json={"email": "walkin@example.com", "password": GOOD_PASSWORD})
    assert walk_in.status_code == 400 and error_code(walk_in) == "invite_code_invalid", "前提：邀请码门确实开着"

    created = client.post(ADMIN_USERS, json={"email": "by-admin@example.com", "initial_password": GOOD_PASSWORD})

    assert created.status_code == 201
    assert client.get("/api/v1/auth/invite-config").json()["current_uses"] == 0, "预建不消耗邀请码"


def test_created_account_logs_in_with_the_normalized_email_only(app, admin) -> None:
    created = client_for(app, admin).post(ADMIN_USERS, json={"email": "Case.User@EXAMPLE.COM", "initial_password": GOOD_PASSWORD, "username": "CaseUser"}).json()
    assert created["email"] == "Case.User@example.com"

    _, raw_input_login = login(app, "Case.User@EXAMPLE.COM", GOOD_PASSWORD)
    assert raw_input_login.status_code == 401, "登录按库内精确匹配：表单原始输入的大写域名登不进去（所以确认框写明“以创建成功后的登录邮箱为准”）"

    session, ok = login(app, created["email"], GOOD_PASSWORD)
    assert ok.status_code == 200
    me = session.get("/api/v1/auth/me").json()
    assert (me["email"], me["username"], me["must_change_password"], me["needs_setup"]) == (created["email"], "CaseUser", True, False)


# ── 保密边界 ─────────────────────────────────────────────────────────


def test_initial_password_and_hash_never_leave_the_database(app, admin, caplog) -> None:
    capture_logs(caplog)
    client = client_for(app, admin)

    created = client.post(ADMIN_USERS, json={"email": "quiet@example.com", "initial_password": GOOD_PASSWORD})
    listing = client.get(ADMIN_USERS, params={"q": "quiet@"})

    assert created.status_code == 201 and listing.status_code == 200
    assert [i["email"] for i in listing.json()["items"]] == ["quiet@example.com"]
    stored_hash = reload_user(created.json()["id"]).password_hash
    for label, text in (("创建响应", created.text), ("列表响应", listing.text), ("日志", caplog.text)):
        assert GOOD_PASSWORD not in text, label
        assert stored_hash not in text, label

    (record,) = admin_records(caplog)
    assert record.levelno == logging.INFO
    line = parse_admin_record(record)
    assert (line["actor"], line["target"], line["action"], line["reason"]) == (str(admin.id), created.json()["id"], "user_create", None)
    assert datetime.fromisoformat(line["at"]).utcoffset().total_seconds() == 0, "occurred_at 为 UTC ISO 8601"


# ── 冲突 ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("email", ["taken@example.com", "taken@EXAMPLE.COM"], ids=["same", "domain-case-variant"])
def test_duplicate_email_is_409_and_the_existing_account_is_untouched(app, admin, email) -> None:
    existing = make_user("taken@example.com", username="Holder")
    before = reload_user(existing.id)

    response = client_for(app, admin).post(ADMIN_USERS, json={"email": email, "initial_password": GOOD_PASSWORD})

    assert response.status_code == 409 and error_code(response) == "email_already_exists"
    assert reload_user(existing.id) == before


def test_duplicate_username_is_409_case_insensitively_and_creates_nothing(app, admin) -> None:
    make_user("holder@example.com", username="Alice")

    response = client_for(app, admin).post(ADMIN_USERS, json={"email": "new@example.com", "initial_password": GOOD_PASSWORD, "username": "aLICE"})

    assert response.status_code == 409 and error_code(response) == "username_taken"
    assert not _exists("new@example.com")


@pytest.mark.parametrize(("race", "code"), [("email", "email_already_exists"), ("username", "username_taken")])
def test_a_conflict_that_appears_mid_request_is_still_a_clean_409(app, admin, monkeypatch, race, code) -> None:
    """请求在哈希密码期间，另一笔写入抢先占了邮箱/用户名：由唯一索引兜底，仍是契约化 409 而不是 500。"""
    from app.gateway.auth import local_provider

    real_hash = local_provider.hash_password_async
    armed = {"on": True}

    async def hash_then_lose_the_race(password):
        hashed = await real_hash(password)
        if armed["on"]:
            armed["on"] = False
            rival = await provider().create_user(email="racer@example.com" if race == "email" else "rival@example.com", password=DEFAULT_PASSWORD)
            if race == "username":
                await provider().set_username(str(rival.id), "RaceName")
        return hashed

    monkeypatch.setattr(local_provider, "hash_password_async", hash_then_lose_the_race)
    fields = {"email": "racer@example.com", "initial_password": GOOD_PASSWORD} if race == "email" else {"email": "late@example.com", "initial_password": GOOD_PASSWORD, "username": "racename"}

    response = client_for(app, admin).post(ADMIN_USERS, json=fields)

    assert response.status_code == 409 and error_code(response) == code
    assert not _exists("late@example.com")


# ── 校验 ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("username", ["", " ", "a", "x" * 33, "has space", "***", "\U0001f600\U0001f600"], ids=["empty", "blank", "short", "long", "inner-space", "punctuation", "emoji"])
def test_invalid_username_is_422_username_invalid_and_creates_nothing(app, admin, username) -> None:
    response = client_for(app, admin).post(ADMIN_USERS, json={"email": "bad-name@example.com", "initial_password": GOOD_PASSWORD, "username": username})

    assert response.status_code == 422 and error_code(response) == "username_invalid"
    assert not _exists("bad-name@example.com")


def test_unknown_fields_are_rejected_in_the_default_list_shape(app, admin) -> None:
    response = client_for(app, admin).post(ADMIN_USERS, json={"email": "extra@example.com", "initial_password": SENTINEL + "-ok", "system_role": "admin"})

    assert response.status_code == 422
    _assert_redacted(response)
    assert any(e["type"] == "extra_forbidden" and e["loc"] == ["body", "system_role"] for e in response.json()["detail"])
    assert SENTINEL not in response.text
    assert not _exists("extra@example.com"), "也就不可能经此创建管理员"


_ABSENT = object()


@pytest.mark.parametrize(
    "value",
    [_ABSENT, None, "", "Short7!", "password123", "PASSWORD123", 12345678, True, [SENTINEL], {"value": SENTINEL}],
    ids=["missing", "null", "empty", "too-short", "common", "common-upper", "number", "bool", "array", "object"],
)
def test_unacceptable_initial_password_is_422_initial_password_invalid_without_echo(app, admin, caplog, value) -> None:
    capture_logs(caplog)
    fields = {"email": "weak@example.com"}
    if value is not _ABSENT:
        fields["initial_password"] = value

    response = client_for(app, admin).post(ADMIN_USERS, json=fields)

    assert response.status_code == 422 and error_code(response) == "initial_password_invalid"
    assert SENTINEL not in response.text and SENTINEL not in caplog.text
    assert not _exists("weak@example.com")


@pytest.mark.parametrize("fields", [{}, {"email": None}], ids=["missing", "null"])
def test_missing_email_is_email_required_and_never_echoes_the_password(app, admin, caplog, fields) -> None:
    capture_logs(caplog)

    response = client_for(app, admin).post(ADMIN_USERS, json={**fields, "initial_password": SENTINEL})

    assert response.status_code == 422 and error_code(response) == "email_required"
    assert SENTINEL not in response.text and SENTINEL not in caplog.text


def test_malformed_email_is_a_default_list_422_with_no_input_echo(app, admin) -> None:
    response = client_for(app, admin).post(ADMIN_USERS, json={"email": "not-an-email", "initial_password": SENTINEL})

    assert response.status_code == 422
    _assert_redacted(response)
    assert SENTINEL not in response.text


@pytest.mark.parametrize(
    ("content", "content_type"),
    [
        (json.dumps([SENTINEL]), "application/json"),
        (json.dumps(SENTINEL), "application/json"),
        (f"initial_password={SENTINEL}&email=x%40example.com", "application/x-www-form-urlencoded"),
        ('{"email": "x@example.com", "initial_password": "' + SENTINEL, "application/json"),
    ],
    ids=["json-array", "json-string", "form-encoded", "truncated-json"],
)
def test_a_body_that_is_not_a_json_object_is_422_with_no_input_echo(app, admin, caplog, content, content_type) -> None:
    """Q23：请求体整体不是 JSON 对象时，Pydantic 默认把整个 body 放进每条错误的 ``input``——route_class 必须兜住。"""
    capture_logs(caplog)

    response = client_for(app, admin).post(ADMIN_USERS, content=content, headers={"Content-Type": content_type})

    assert response.status_code == 422
    _assert_redacted(response)
    assert SENTINEL not in response.text and SENTINEL not in caplog.text


def test_every_admin_route_strips_input_and_ctx_while_other_routes_keep_the_default(app, admin) -> None:
    client = client_for(app, admin)
    target = make_user("target@example.com")

    bad_patch = client.patch(f"{ADMIN_USERS}/{target.id}", json={"username": 12345})
    bad_page = client.get(ADMIN_USERS, params={"page": 0})
    for response in (bad_patch, bad_page):
        assert response.status_code == 422
        _assert_redacted(response)

    default_shape = client.patch("/api/v1/auth/me", json={"username": 12345})
    assert default_shape.status_code == 422
    assert all("input" in entry for entry in default_shape.json()["detail"]), "管理端之外的路由保持 FastAPI 默认 422"


# ── 权限、CSRF 与日志 ────────────────────────────────────────────────


def test_only_admins_holding_a_csrf_pair_can_create(app, admin) -> None:
    plain = make_user("plain@example.com")
    body = {"email": "nobody@example.com", "initial_password": GOOD_PASSWORD}

    forbidden = client_for(app, plain).post(ADMIN_USERS, json=body)
    assert forbidden.status_code == 403 and forbidden.json()["detail"] == "Admin access required"

    anonymous = TestClient(app)
    anonymous.cookies.set("csrf_token", CSRF)
    unauthenticated = anonymous.post(ADMIN_USERS, json=body, headers={"X-CSRF-Token": CSRF})
    assert unauthenticated.status_code == 401 and error_code(unauthenticated) == "not_authenticated"

    missing = client_for(app, admin, csrf=False).post(ADMIN_USERS, json=body)
    assert missing.status_code == 403 and "CSRF token missing" in missing.json()["detail"]

    mismatched = client_for(app, admin)
    mismatched.headers["X-CSRF-Token"] = "not-the-cookie-value"
    assert mismatched.post(ADMIN_USERS, json=body).status_code == 403

    assert not _exists("nobody@example.com")
    assert client_for(app, admin).post(ADMIN_USERS, json=body).status_code == 201, "合法 CSRF 才进入业务校验"


_REFUSALS = [
    ("email_required", {"initial_password": GOOD_PASSWORD}),
    ("initial_password_invalid", {"email": "w@example.com", "initial_password": {"value": SENTINEL}}),
    ("username_invalid", {"email": "w@example.com", "initial_password": GOOD_PASSWORD, "username": "x"}),
    ("email_already_exists", {"email": ADMIN_EMAIL, "initial_password": GOOD_PASSWORD}),
    ("username_taken", {"email": "w@example.com", "initial_password": GOOD_PASSWORD, "username": "takenname"}),
]


@pytest.mark.parametrize(("reason", "fields"), _REFUSALS, ids=[reason for reason, _ in _REFUSALS])
def test_each_refusal_logs_one_warning_with_a_null_target_and_its_reason(app, admin, caplog, reason, fields) -> None:
    make_user("holder@example.com", username="TakenName")
    caplog.set_level(logging.INFO)

    response = client_for(app, admin).post(ADMIN_USERS, json=fields)

    assert response.status_code in (409, 422) and error_code(response) == reason
    (record,) = admin_records(caplog)
    assert record.levelno == logging.WARNING
    line = parse_admin_record(record)
    assert (line["actor"], line["target"], line["action"], line["reason"]) == (str(admin.id), "None", "user_create", reason)
    for secret in (GOOD_PASSWORD, SENTINEL):
        assert secret not in caplog.text


def test_an_unexpected_failure_while_creating_is_a_500_that_still_leaves_a_failed_admin_action_line(app, admin, caplog, monkeypatch) -> None:
    """数据库不可用等非 ``HTTPException``：响应仍是 500，但管理操作日志不能漏掉这次创建尝试（与 ``_audited`` 一致，PR #78 OCR）。

    行带 ``reason`` = 异常类名、``target_user_id`` 为空（账号没有建出来），且**不回显异常消息**——
    驱动层的错误消息可能带连接串或绑定参数。
    """
    from app.gateway.auth.local_provider import LocalAuthProvider

    async def database_down(self, *args, **kwargs):
        raise RuntimeError("connection refused: postgresql://svc:hunter2@db/prod")

    monkeypatch.setattr(LocalAuthProvider, "create_user", database_down)
    capture_logs(caplog)

    response = client_for(app, admin, raise_server_exceptions=False).post(ADMIN_USERS, json={"email": "new@example.com", "initial_password": GOOD_PASSWORD})

    assert response.status_code == 500
    (record,) = admin_records(caplog)
    assert record.levelno == logging.WARNING
    line = parse_admin_record(record)
    assert (line["actor"], line["target"], line["action"], line["reason"]) == (str(admin.id), "None", "user_create", "RuntimeError")
    assert "hunter2" not in record.getMessage() and "connection refused" not in record.getMessage(), "管理操作日志不含异常消息里的内容"
    assert GOOD_PASSWORD not in response.text and GOOD_PASSWORD not in record.getMessage()
    assert not _exists("new@example.com")
