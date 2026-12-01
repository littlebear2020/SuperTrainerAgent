"""管理端用户列表与用户名/头像纠错（计划 Task 5）：真实 CSRF → Auth → 路由 → SQLite + 磁盘链路。

预建账号与重置密码是 Task 9 的范围，这里只覆盖列表、用户名纠错与代传/代删头像。
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.gateway.auth import create_access_token
from app.gateway.auth.config import AuthConfig, set_auth_config

SECRET = "test-secret-key-admin-users-min-32-chars"
CSRF = "csrf-token-for-admin-user-tests"
ADMIN_LOGGER = "app.gateway.routers.auth_admin"
FILENAME_MARKER = "super-secret-original-name"


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    from app.gateway import deps
    from app.gateway.routers.auth import _SETUP_STATUS_CACHE, _SETUP_STATUS_INFLIGHT
    from deerflow.persistence.engine import close_engine, init_engine

    monkeypatch.setenv("DEER_FLOW_HOME", str(tmp_path / "home"))
    set_auth_config(AuthConfig(jwt_secret=SECRET))
    asyncio.run(init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path}/admin_users.db", sqlite_dir=str(tmp_path)))
    deps._cached_local_provider = None
    deps._cached_repo = None
    _SETUP_STATUS_CACHE.clear()
    _SETUP_STATUS_INFLIGHT.clear()
    try:
        yield
    finally:
        deps._cached_local_provider = None
        deps._cached_repo = None
        _SETUP_STATUS_CACHE.clear()
        _SETUP_STATUS_INFLIGHT.clear()
        asyncio.run(close_engine())


@pytest.fixture
def app():
    from app.gateway.app import create_app

    return create_app()


def _provider():
    from app.gateway.deps import get_local_provider

    return get_local_provider()


def _make_user(email: str, *, role: str = "user", username: str | None = None, created_at: datetime | None = None):
    from app.gateway.auth.models import User

    if created_at is not None:  # 直接建带指定时间的行，保证列表顺序可预测
        user = asyncio.run(_provider()._repo.create_user(User(email=email, password_hash="hash", system_role=role, created_at=created_at)))
    else:
        user = asyncio.run(_provider().create_user(email=email, password="Str0ng!Pass99", system_role=role))
    if username is not None:
        user = asyncio.run(_provider().set_username(str(user.id), username))
    return user


def _client(app, user, *, csrf: bool = True) -> TestClient:
    client = TestClient(app)
    client.cookies.set("access_token", create_access_token(str(user.id), token_version=user.token_version))
    if csrf:
        client.cookies.set("csrf_token", CSRF)
        client.headers["X-CSRF-Token"] = CSRF
    return client


def _png(color=(10, 120, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="PNG")
    return buf.getvalue()


def _code(response) -> str:
    return response.json()["detail"]["code"]


def _admin_records(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == ADMIN_LOGGER]


LIST = "/api/v1/auth/admin/users"


def _user_url(user, suffix: str = "") -> str:
    return f"{LIST}/{user.id}{suffix}"


# ── 权限 ─────────────────────────────────────────────────────────────


def test_router_level_dependency_is_require_admin(app) -> None:
    from app.gateway.admin_auth import require_admin
    from app.gateway.routers import auth_admin

    assert any(dep.dependency is require_admin for dep in auth_admin.router.dependencies), "必须在 router 声明处挂 require_admin，不能改用 require_permission"
    admin_paths = [r for r in app.routes if getattr(r, "path", "").startswith(LIST)]
    assert admin_paths, "管理端路由必须挂到 app 上"


@pytest.mark.parametrize(
    ("method", "suffix", "kwargs"),
    [
        ("GET", "", {}),
        ("PATCH", "/{id}", {"json": {"username": "Alice"}}),
        ("POST", "/{id}/avatar", {"files": {"file": ("a.png", _png(), "image/png")}}),
        ("DELETE", "/{id}/avatar", {}),
    ],
)
def test_non_admin_gets_403_and_anonymous_401_on_every_route(app, method, suffix, kwargs) -> None:
    target = _make_user("target@example.com", username="Target")
    plain = _make_user("plain@example.com")
    url = LIST + suffix.replace("/{id}", f"/{target.id}")

    forbidden = _client(app, plain).request(method, url, **kwargs)
    assert forbidden.status_code == 403 and forbidden.json()["detail"] == "Admin access required"

    anon = TestClient(app)
    anon.cookies.set("csrf_token", CSRF)
    unauth = anon.request(method, url, headers={"X-CSRF-Token": CSRF}, **kwargs)
    assert unauth.status_code == 401 and _code(unauth) == "not_authenticated"

    # 普通用户的 403 没有副作用
    assert _client(app, _make_user("admin@example.com", role="admin")).get(LIST).status_code == 200
    items = {i["id"]: i for i in _client(app, _make_user("admin2@example.com", role="admin")).get(LIST, params={"q": "target@"}).json()["items"]}
    assert items[str(target.id)]["username"] == "Target" and items[str(target.id)]["avatar_url"] is None


# ── 列表 ─────────────────────────────────────────────────────────────


def _seed_21(admin_email="admin@example.com"):
    base = datetime(2026, 1, 1, tzinfo=UTC)
    admin = _make_user(admin_email, role="admin", created_at=base + timedelta(days=1))
    for i in range(20):
        _make_user(f"user{i:02d}@example.com", created_at=base + timedelta(minutes=i))
    return admin


def test_list_defaults_to_20_per_page_and_reports_totals(app) -> None:
    admin = _seed_21()
    client = _client(app, admin)
    first = client.get(LIST).json()
    assert (first["total"], first["page"], first["page_size"], first["total_pages"]) == (21, 1, 20, 2)
    assert len(first["items"]) == 20
    assert first["items"][0]["email"] == "admin@example.com", "created_at 倒序：最新创建的在最前"
    second = client.get(LIST, params={"page": 2}).json()
    assert len(second["items"]) == 1 and second["page"] == 2
    seen = [i["id"] for i in first["items"]] + [i["id"] for i in second["items"]]
    assert len(set(seen)) == 21, "两页不重复不遗漏"


def test_list_out_of_range_page_is_empty_not_404(app) -> None:
    admin = _seed_21()
    resp = _client(app, admin).get(LIST, params={"page": 9})
    assert resp.status_code == 200
    body = resp.json()
    assert body["items"] == [] and body["total"] == 21 and body["total_pages"] == 2


def test_list_total_pages_is_at_least_one_when_empty_result(app) -> None:
    admin = _make_user("admin@example.com", role="admin")
    body = _client(app, admin).get(LIST, params={"q": "no-such-user"}).json()
    assert (body["items"], body["total"], body["total_pages"]) == ([], 0, 1)


@pytest.mark.parametrize("params", [{"page": 0}, {"page": -1}, {"page_size": 0}, {"page_size": 101}, {"page": "x"}])
def test_list_rejects_out_of_contract_paging(app, params) -> None:
    admin = _make_user("admin@example.com", role="admin")
    assert _client(app, admin).get(LIST, params=params).status_code == 422


def test_list_page_size_100_is_accepted(app) -> None:
    admin = _seed_21()
    body = _client(app, admin).get(LIST, params={"page_size": 100}).json()
    assert len(body["items"]) == 21 and body["total_pages"] == 1


def test_list_search_matches_email_and_username_case_insensitively(app) -> None:
    admin = _make_user("admin@example.com", role="admin")
    _make_user("Zhang.San@example.com", username="张三")
    _make_user("li@example.com", username="LiSi")
    _make_user("wang@example.com")
    client = _client(app, admin)
    assert [i["email"] for i in client.get(LIST, params={"q": "ZHANG.SAN"}).json()["items"]] == ["Zhang.San@example.com"]
    assert [i["email"] for i in client.get(LIST, params={"q": "lisi"}).json()["items"]] == ["li@example.com"]
    assert [i["email"] for i in client.get(LIST, params={"q": "张"}).json()["items"]] == ["Zhang.San@example.com"]
    assert client.get(LIST, params={"q": "%"}).json()["total"] == 0, "% 按字面搜索，不是通配"


def test_list_search_term_is_bounded_by_the_longest_possible_email(app) -> None:
    """邮箱最长 254 个字符：刚好这么长的搜索词可用，再长一个字符就是 422（不让超长子串原样进 LIKE）。"""
    admin = _make_user("admin@example.com", role="admin")
    client = _client(app, admin)
    assert client.get(LIST, params={"q": "a" * 254}).status_code == 200
    assert client.get(LIST, params={"q": "a" * 255}).status_code == 422


# ── 非 HTTP 异常：仍是 500，但管理操作日志必须留一行失败记录 ──────────────


def _quiet_client(app, user) -> TestClient:
    """Like ``_client`` but answers a server error with its 500 response instead of re-raising it into the test."""
    client = TestClient(app, raise_server_exceptions=False)
    client.cookies.set("access_token", create_access_token(str(user.id), token_version=user.token_version))
    client.cookies.set("csrf_token", CSRF)
    client.headers["X-CSRF-Token"] = CSRF
    return client


def test_an_unexpected_failure_is_a_500_that_still_leaves_a_failed_admin_action_line(app, caplog, monkeypatch) -> None:
    """头像 CAS 连续三次落空（``AvatarWriteConflictError``，计划 Q22 定为 500、不新增错误码）不是 HTTPException：
    响应保持 500，但此前它会绕过 ``_audited``、管理操作日志里没有这次尝试。现在必须记一条 warning（带 ``reason`` = 异常类名）。"""
    from app.gateway.auth.avatar import AvatarService
    from app.gateway.auth.repositories.base import AvatarWriteConflictError

    admin = _make_user("admin@example.com", role="admin")
    target = _make_user("target@example.com")

    async def lost_every_race(self, user_id, file):
        raise AvatarWriteConflictError(f"avatar of user {user_id} kept changing; gave up after 3 attempts")

    monkeypatch.setattr(AvatarService, "upload", lost_every_race)
    with caplog.at_level(logging.INFO, logger=ADMIN_LOGGER):
        response = _quiet_client(app, admin).post(_user_url(target, "/avatar"), files={"file": ("a.png", _png(), "image/png")})

    assert response.status_code == 500
    (record,) = _admin_records(caplog)
    assert record.levelno == logging.WARNING
    line = record.getMessage()
    assert f"actor_id={admin.id}" in line and f"target_user_id={target.id}" in line and "action=avatar_update" in line
    assert line.endswith("reason=AvatarWriteConflictError")
    assert "kept changing" not in line, "只记异常类名，不记异常消息（消息里可能带任意内部细节）"


def test_an_unexpected_failure_log_never_echoes_the_exception_message(app, caplog, monkeypatch) -> None:
    from app.gateway.auth.local_provider import LocalAuthProvider

    admin = _make_user("admin@example.com", role="admin")
    target = _make_user("target@example.com")

    async def database_down(self, user_id, username):
        raise RuntimeError("connection refused: postgresql://svc:hunter2@db/prod")

    monkeypatch.setattr(LocalAuthProvider, "set_username", database_down)
    with caplog.at_level(logging.INFO, logger=ADMIN_LOGGER):
        response = _quiet_client(app, admin).patch(_user_url(target), json={"username": "Fresh_Name"})

    assert response.status_code == 500
    (record,) = _admin_records(caplog)
    assert record.levelno == logging.WARNING
    assert re.fullmatch(r"admin_user_action actor_id=\S+ target_user_id=\S+ action=username_update occurred_at=\S+ reason=RuntimeError", record.getMessage())
    assert "hunter2" not in record.getMessage() and "connection refused" not in record.getMessage(), "管理操作日志不含异常消息里的内容"


def test_list_items_shape_and_secrets(app) -> None:
    admin = _make_user("admin@example.com", role="admin")
    named = _make_user("named@example.com", username="Named")
    _make_user("unnamed@example.com")
    resp = _client(app, admin).get(LIST)
    items = {i["email"]: i for i in resp.json()["items"]}
    assert set(items["named@example.com"]) == {"id", "email", "system_role", "needs_setup", "must_change_password", "username", "avatar_url", "created_at", "status"}
    assert items["unnamed@example.com"]["username"] is None
    assert items["named@example.com"]["id"] == str(named.id)
    assert {i["status"] for i in items.values()} == {"normal"}
    assert {i["system_role"] for i in items.values()} == {"admin", "user"}
    datetime.fromisoformat(items["named@example.com"]["created_at"].replace("Z", "+00:00"))  # 合法时间
    for forbidden in ("password_hash", "oauth_id", "oauth_provider", "token_version", "$dfv"):
        assert forbidden not in resp.text


def test_list_response_is_never_cacheable(app) -> None:
    """列表含全员邮箱，不得被浏览器/中间层缓存。"""
    admin = _make_user("admin@example.com", role="admin")
    assert _client(app, admin).get(LIST).headers["cache-control"] == "no-store"


# ── 用户名纠错 ───────────────────────────────────────────────────────


def test_admin_can_correct_any_users_username_including_admins(app) -> None:
    admin = _make_user("admin@example.com", role="admin")
    other_admin = _make_user("boss@example.com", role="admin", username="Boss")
    plain = _make_user("plain@example.com")
    client = _client(app, admin)

    resp = client.patch(_user_url(plain), json={"username": "  Plain_01 "})
    assert resp.status_code == 200 and resp.json()["username"] == "Plain_01"
    assert {"created_at", "status"} <= set(resp.json())

    resp = client.patch(_user_url(other_admin), json={"username": "Boss2"})
    assert resp.status_code == 200 and resp.json()["username"] == "Boss2"
    assert resp.json()["email"] == "boss@example.com" and resp.json()["system_role"] == "admin", "邮箱与角色不可改"


def test_admin_can_correct_their_own_username(app) -> None:
    admin = _make_user("admin@example.com", role="admin", username="Old_Name")
    assert _client(app, admin).patch(_user_url(admin), json={"username": "New_Name"}).json()["username"] == "New_Name"


def test_admin_username_errors_follow_the_contract(app) -> None:
    admin = _make_user("admin@example.com", role="admin")
    taken = _make_user("a@example.com", username="Alice")
    target = _make_user("b@example.com", username="Keep_Me")
    client = _client(app, admin)

    assert client.patch(_user_url(target), json={"username": "aLICE"}).status_code == 409
    assert _code(client.patch(_user_url(target), json={"username": "ALICE"})) == "username_taken"
    bad = client.patch(_user_url(target), json={"username": "a b"})
    assert bad.status_code == 422 and _code(bad) == "username_invalid"
    missing = client.patch(f"{LIST}/00000000-0000-4000-8000-000000000000", json={"username": "Whoever"})
    assert missing.status_code == 404 and _code(missing) == "user_not_found"
    assert client.patch(f"{LIST}/not-a-uuid", json={"username": "Whoever"}).status_code == 422
    assert client.patch(_user_url(target), json={"username": "Fine_Name", "email": "x@example.com"}).status_code == 422
    assert client.get(LIST, params={"q": "b@example.com"}).json()["items"][0]["username"] == "Keep_Me"
    assert taken.email == "a@example.com"


# ── 代传 / 代删头像 ─────────────────────────────────────────────────


def test_admin_can_upload_and_remove_avatar_for_any_user(app) -> None:
    admin = _make_user("admin@example.com", role="admin")
    plain = _make_user("plain@example.com")
    client = _client(app, admin)

    up = client.post(_user_url(plain, "/avatar"), files={"file": ("a.png", _png(), "image/png")})
    assert up.status_code == 200
    url = up.json()["avatar_url"]
    assert re.fullmatch(rf"/api/v1/auth/users/{plain.id}/avatar\?v=[0-9a-f]{{32}}", url)
    assert client.get(url).status_code == 200
    assert _client(app, plain).get("/api/v1/auth/me").json()["avatar_url"] == url, "目标用户自己看到同一个头像"

    gone = client.delete(_user_url(plain, "/avatar"))
    assert gone.status_code == 200 and gone.json()["avatar_url"] is None
    assert client.get(url).status_code == 404
    assert client.delete(_user_url(plain, "/avatar")).status_code == 200, "已无头像时幂等"


def test_admin_avatar_errors_follow_the_contract(app) -> None:
    admin = _make_user("admin@example.com", role="admin")
    plain = _make_user("plain@example.com")
    client = _client(app, admin)
    url = _user_url(plain, "/avatar")

    assert _code(client.post(url, files={"file": ("a.png", b"<svg/>", "image/png")})) == "avatar_unsupported_type"
    assert _code(client.post(url, files={"file": ("a.png", _png() + b"\x00" * 2 * 1024 * 1024, "image/png")})) == "avatar_too_large"
    assert _code(client.post(url, files={"file": ("a.png", _png()[:100], "image/png")})) == "avatar_invalid"
    ghost = "00000000-0000-4000-8000-000000000000"
    up = client.post(f"{LIST}/{ghost}/avatar", files={"file": ("a.png", _png(), "image/png")})
    assert up.status_code == 404 and _code(up) == "user_not_found"
    assert client.delete(f"{LIST}/{ghost}/avatar").status_code == 404
    assert _client(app, plain).get("/api/v1/auth/me").json()["avatar_url"] is None


def test_admin_avatar_replace_keeps_the_new_file_readable(app) -> None:
    admin = _make_user("admin@example.com", role="admin")
    plain = _make_user("plain@example.com")
    client = _client(app, admin)
    first = client.post(_user_url(plain, "/avatar"), files={"file": ("a.png", _png((1, 2, 3)), "image/png")}).json()["avatar_url"]
    second = client.post(_user_url(plain, "/avatar"), files={"file": ("b.png", _png((9, 9, 9)), "image/png")}).json()["avatar_url"]
    assert first != second and client.get(first).status_code == 404 and client.get(second).status_code == 200


# ── CSRF ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("method", "suffix", "kwargs"),
    [
        ("PATCH", "", {"json": {"username": "Alice"}}),
        ("POST", "/avatar", {"files": {"file": ("a.png", _png(), "image/png")}}),
        ("DELETE", "/avatar", {}),
    ],
)
def test_admin_writes_need_a_valid_csrf_token(app, method, suffix, kwargs) -> None:
    admin = _make_user("admin@example.com", role="admin")
    target = _make_user("target@example.com")
    url = _user_url(target, suffix)

    missing = _client(app, admin, csrf=False).request(method, url, **kwargs)
    assert missing.status_code == 403 and "CSRF" in str(missing.json()["detail"])

    wrong = _client(app, admin, csrf=False)
    wrong.cookies.set("csrf_token", "cookie-value")
    assert wrong.request(method, url, headers={"X-CSRF-Token": "other"}, **kwargs).status_code == 403

    assert _client(app, admin).request(method, url, **kwargs).status_code == 200


# ── 操作日志 ─────────────────────────────────────────────────────────


def test_success_logs_carry_actor_target_action_time_and_no_secrets(app, caplog) -> None:
    admin = _make_user("admin@example.com", role="admin")
    plain = _make_user("plain@example.com")
    client = _client(app, admin)
    with caplog.at_level(logging.INFO, logger=ADMIN_LOGGER):
        client.patch(_user_url(plain), json={"username": "Plain_01"})
        client.post(_user_url(plain, "/avatar"), files={"file": (f"{FILENAME_MARKER}.png", _png(), "image/png")})
        client.delete(_user_url(plain, "/avatar"))

    records = _admin_records(caplog)
    messages = [r.getMessage() for r in records]
    for action in ("username_update", "avatar_update", "avatar_delete"):
        line = next(m for m in messages if f"action={action}" in m)
        assert f"actor_id={admin.id}" in line and f"target_user_id={plain.id}" in line
        assert re.search(r"occurred_at=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", line)
    assert all(r.levelno == logging.INFO for r in records)
    blob = "\n".join(messages) + caplog.text
    for secret in ("password_hash", "$dfv", "Str0ng!Pass99", FILENAME_MARKER, "Plain_01", "plain@example.com"):
        assert secret not in blob, f"日志不得包含 {secret!r}"


def test_failure_logs_are_warnings_with_a_reason(app, caplog) -> None:
    admin = _make_user("admin@example.com", role="admin")
    _make_user("a@example.com", username="Alice")
    target = _make_user("b@example.com")
    client = _client(app, admin)
    ghost = "00000000-0000-4000-8000-000000000000"
    with caplog.at_level(logging.INFO, logger=ADMIN_LOGGER):
        client.patch(_user_url(target), json={"username": "alice"})  # 重名
        client.patch(f"{LIST}/{ghost}", json={"username": "Whoever"})  # 目标不存在
        client.patch(_user_url(target), json={"username": "a b"})  # 非法

    warnings = [r.getMessage() for r in _admin_records(caplog) if r.levelno == logging.WARNING]
    assert len(warnings) == 3
    assert any("reason=username_taken" in m and f"target_user_id={target.id}" in m for m in warnings)
    assert any("reason=user_not_found" in m and f"target_user_id={ghost}" in m for m in warnings)
    assert any("reason=username_invalid" in m for m in warnings)
    assert all("action=username_update" in m and f"actor_id={admin.id}" in m and "occurred_at=" in m for m in warnings)
    assert "Alice" not in "\n".join(warnings) and "a b" not in "\n".join(warnings), "失败日志也不带用户输入"
