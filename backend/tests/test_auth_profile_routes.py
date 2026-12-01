"""当前用户资料与私有头像 API（计划 Task 4）：整条真实链路 = CSRFMiddleware → AuthMiddleware → 路由 → 真实 SQLite + 磁盘。

头像落在 ``DEER_FLOW_HOME`` 指向的临时目录；用户经 provider 直接建好，再用同一个 JWT 工具签 cookie，
不走登录接口（登录/改密另有专门测试）。
"""

from __future__ import annotations

import asyncio
import io
import logging
import re

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.gateway.auth import create_access_token
from app.gateway.auth.config import AuthConfig, set_auth_config

SECRET = "test-secret-key-profile-routes-min-32-chars"
CSRF = "csrf-token-for-profile-tests"


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    from app.gateway import deps
    from app.gateway.routers.auth import _SETUP_STATUS_CACHE, _SETUP_STATUS_INFLIGHT
    from deerflow.persistence.engine import close_engine, init_engine

    monkeypatch.setenv("DEER_FLOW_HOME", str(tmp_path / "home"))
    set_auth_config(AuthConfig(jwt_secret=SECRET))
    asyncio.run(init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path}/profile_routes.db", sqlite_dir=str(tmp_path)))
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


def _make_user(email: str, *, role: str = "user", username: str | None = None):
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


def _anon(app) -> TestClient:
    return TestClient(app)


def _png(size=(64, 48), color=(10, 120, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _upload(client: TestClient, data: bytes, *, filename="me.png", content_type="image/png", url="/api/v1/auth/me/avatar"):
    return client.post(url, files={"file": (filename, data, content_type)})


def _code(response) -> str:
    return response.json()["detail"]["code"]


def _avatar_url_pattern(user_id) -> re.Pattern:
    return re.compile(rf"^/api/v1/auth/users/{user_id}/avatar\?v=[0-9a-f]{{32}}$")


# ── GET /me ──────────────────────────────────────────────────────────


def test_get_me_exposes_profile_fields_with_defaults(app) -> None:
    user = _make_user("plain@example.com")
    body = _client(app, user).get("/api/v1/auth/me").json()
    assert body == {
        "id": str(user.id),
        "email": "plain@example.com",
        "system_role": "user",
        "needs_setup": False,
        "must_change_password": False,
        "username": None,
        "avatar_url": None,
    }


def test_get_me_reflects_username_and_avatar(app) -> None:
    user = _make_user("a@example.com", username="Alice")
    client = _client(app, user)
    assert _upload(client, _png()).status_code == 200
    body = client.get("/api/v1/auth/me").json()
    assert body["username"] == "Alice"
    assert _avatar_url_pattern(user.id).match(body["avatar_url"])


def test_register_and_initialize_responses_carry_the_new_fields(app) -> None:
    client = _anon(app)
    init = client.post("/api/v1/auth/initialize", json={"email": "admin@example.com", "password": "Str0ng!Pass99"})
    assert init.status_code == 201
    assert (init.json()["username"], init.json()["avatar_url"], init.json()["must_change_password"]) == (None, None, False)
    reg = _anon(app).post("/api/v1/auth/register", json={"email": "new@example.com", "password": "Str0ng!Pass99"})
    assert reg.status_code == 201
    assert (reg.json()["username"], reg.json()["avatar_url"], reg.json()["must_change_password"]) == (None, None, False)


# ── PATCH /me ────────────────────────────────────────────────────────


def test_patch_me_trims_saves_and_keeps_email(app) -> None:
    user = _make_user("a@example.com")
    client = _client(app, user)
    resp = client.patch("/api/v1/auth/me", json={"username": "  Alice_01  "})
    assert resp.status_code == 200
    assert resp.json()["username"] == "Alice_01"
    assert resp.json()["email"] == "a@example.com"
    assert client.get("/api/v1/auth/me").json()["username"] == "Alice_01"


def test_patch_me_same_user_may_change_case(app) -> None:
    user = _make_user("a@example.com", username="alice")
    assert _client(app, user).patch("/api/v1/auth/me", json={"username": "Alice"}).json()["username"] == "Alice"


@pytest.mark.parametrize("bad", ["", "   ", "a", "a" * 33, "bad name", "a/b", "__", "\U0001f600\U0001f600"])
def test_patch_me_rejects_invalid_usernames(app, bad) -> None:
    user = _make_user("a@example.com", username="Keep_Me")
    resp = _client(app, user).patch("/api/v1/auth/me", json={"username": bad})
    assert resp.status_code == 422 and _code(resp) == "username_invalid"
    assert _client(app, user).get("/api/v1/auth/me").json()["username"] == "Keep_Me"


def test_patch_me_conflict_is_case_insensitive(app) -> None:
    _make_user("a@example.com", username="Alice")
    other = _make_user("b@example.com")
    resp = _client(app, other).patch("/api/v1/auth/me", json={"username": "aLICE"})
    assert resp.status_code == 409 and _code(resp) == "username_taken"


def test_patch_me_compat_han_spelling_conflicts_with_base_block_name(app) -> None:
    _make_user("a@example.com", username="\u8c48ab")
    other = _make_user("b@example.com")
    resp = _client(app, other).patch("/api/v1/auth/me", json={"username": "\uf900ab"})
    assert resp.status_code == 409 and _code(resp) == "username_taken"


@pytest.mark.parametrize("extra", [{"email": "x@example.com"}, {"system_role": "admin"}, {"avatar_url": "x.png"}, {"nope": 1}])
def test_patch_me_rejects_unknown_fields(app, extra) -> None:
    user = _make_user("a@example.com")
    resp = _client(app, user).patch("/api/v1/auth/me", json={"username": "Alice", **extra})
    assert resp.status_code == 422
    assert isinstance(resp.json()["detail"], list), "Pydantic 校验类 422 保持 FastAPI 默认列表形态"
    assert resp.json()["detail"][0]["type"] == "extra_forbidden"
    assert _client(app, user).get("/api/v1/auth/me").json()["email"] == "a@example.com"


def test_patch_me_missing_username_is_422(app) -> None:
    user = _make_user("a@example.com")
    assert _client(app, user).patch("/api/v1/auth/me", json={}).status_code == 422


# ── CSRF 与鉴权 ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("method", "url", "kwargs"),
    [
        ("PATCH", "/api/v1/auth/me", {"json": {"username": "Alice"}}),
        ("POST", "/api/v1/auth/me/avatar", {"files": {"file": ("a.png", _png(), "image/png")}}),
        ("DELETE", "/api/v1/auth/me/avatar", {}),
    ],
)
def test_self_service_writes_need_a_valid_csrf_token(app, method, url, kwargs) -> None:
    user = _make_user("a@example.com")
    no_token = _client(app, user, csrf=False).request(method, url, **kwargs)
    assert no_token.status_code == 403 and "CSRF" in str(no_token.json()["detail"])

    wrong = _client(app, user, csrf=False)
    wrong.cookies.set("csrf_token", "cookie-value")
    mismatch = wrong.request(method, url, headers={"X-CSRF-Token": "other-value"}, **kwargs)
    assert mismatch.status_code == 403

    ok = _client(app, user).request(method, url, **kwargs)
    assert ok.status_code == 200, ok.text


@pytest.mark.parametrize(
    ("method", "url", "kwargs"),
    [
        ("GET", "/api/v1/auth/me", {}),
        ("PATCH", "/api/v1/auth/me", {"json": {"username": "Alice"}}),
        ("POST", "/api/v1/auth/me/avatar", {"files": {"file": ("a.png", _png(), "image/png")}}),
        ("DELETE", "/api/v1/auth/me/avatar", {}),
    ],
)
def test_anonymous_requests_are_rejected_with_401(app, method, url, kwargs) -> None:
    client = _anon(app)
    client.cookies.set("csrf_token", CSRF)
    resp = client.request(method, url, headers={"X-CSRF-Token": CSRF}, **kwargs)
    assert resp.status_code == 401 and _code(resp) == "not_authenticated"


def test_no_response_ever_contains_password_hash(app) -> None:
    user = _make_user("a@example.com")
    client = _client(app, user)
    bodies = [
        client.get("/api/v1/auth/me").text,
        client.patch("/api/v1/auth/me", json={"username": "Alice"}).text,
        _upload(client, _png()).text,
        client.delete("/api/v1/auth/me/avatar").text,
    ]
    for body in bodies:
        assert "password_hash" not in body and "$dfv" not in body and "token_version" not in body


# ── 头像：上传 / 读取 / 版本 / 缓存头 ─────────────────────────────────


def test_upload_returns_versioned_protected_url_and_serves_png(app) -> None:
    user = _make_user("a@example.com")
    client = _client(app, user)
    resp = _upload(client, _png((800, 600)))
    assert resp.status_code == 200
    url = resp.json()["avatar_url"]
    assert _avatar_url_pattern(user.id).match(url)

    got = client.get(url)
    assert got.status_code == 200
    assert got.headers["content-type"] == "image/png"
    image = Image.open(io.BytesIO(got.content))
    assert image.format == "PNG" and max(image.size) == 512
    # 刷新（新会话）后仍可读
    assert _client(app, user).get(url).status_code == 200


def test_avatar_response_headers_are_private_and_nosniff(app) -> None:
    user = _make_user("a@example.com")
    client = _client(app, user)
    got = client.get(_upload(client, _png()).json()["avatar_url"])
    cache_control = {part.strip() for part in got.headers["cache-control"].split(",")}
    assert {"private", "no-cache"} <= cache_control and "public" not in cache_control
    assert "cookie" in got.headers["vary"].lower()
    assert got.headers["x-content-type-options"] == "nosniff"


def test_replacing_the_avatar_changes_the_version_and_kills_the_old_url(app) -> None:
    user = _make_user("a@example.com")
    client = _client(app, user)
    first = _upload(client, _png()).json()["avatar_url"]
    second = _upload(client, _png(color=(250, 0, 0))).json()["avatar_url"]
    assert first != second
    assert client.get(first).status_code == 404 and client.get(second).status_code == 200
    assert _code(client.get(first)) == "avatar_not_found"


@pytest.mark.parametrize("version", [None, "", "zz", "A" * 32, "a" * 31, "a" * 33, "../x", "0" * 32])
def test_avatar_get_requires_the_exact_current_version(app, version) -> None:
    user = _make_user("a@example.com")
    client = _client(app, user)
    current = _upload(client, _png()).json()["avatar_url"]
    base = current.split("?")[0]
    assert version != current.split("v=")[1]
    resp = client.get(base if version is None else f"{base}?v={version}")
    assert resp.status_code == 404 and _code(resp) == "avatar_not_found"
    assert client.get(current).status_code == 200


def test_delete_clears_avatar_and_is_idempotent(app) -> None:
    user = _make_user("a@example.com")
    client = _client(app, user)
    old = _upload(client, _png()).json()["avatar_url"]
    first = client.delete("/api/v1/auth/me/avatar")
    assert first.status_code == 200 and first.json()["avatar_url"] is None
    assert client.get(old).status_code == 404, "删除后旧版本 URL 立即不可读"
    again = client.delete("/api/v1/auth/me/avatar")
    assert again.status_code == 200 and again.json()["avatar_url"] is None


def test_other_logged_in_users_can_read_but_anonymous_cannot(app) -> None:
    owner = _make_user("owner@example.com")
    viewer = _make_user("viewer@example.com")
    url = _upload(_client(app, owner), _png()).json()["avatar_url"]
    assert _client(app, viewer).get(url).status_code == 200
    anon = _anon(app).get(url)
    assert anon.status_code == 401 and _code(anon) == "not_authenticated"


def test_avatar_get_for_unknown_user_is_404_and_bad_id_is_422(app) -> None:
    viewer = _make_user("viewer@example.com")
    client = _client(app, viewer)
    resp = client.get(f"/api/v1/auth/users/00000000-0000-4000-8000-000000000000/avatar?v={'a' * 32}")
    assert resp.status_code == 404 and _code(resp) == "avatar_not_found"
    assert client.get(f"/api/v1/auth/users/not-a-uuid/avatar?v={'a' * 32}").status_code == 422


def test_avatar_get_for_user_without_avatar_is_404(app) -> None:
    owner = _make_user("owner@example.com")
    viewer = _make_user("viewer@example.com")
    resp = _client(app, viewer).get(f"/api/v1/auth/users/{owner.id}/avatar?v={'a' * 32}")
    assert resp.status_code == 404 and _code(resp) == "avatar_not_found"


@pytest.mark.parametrize("stored_key", ["not a key.png", "../../etc/passwd.png", "0123456789abcdef0123456789abcdef".upper() + ".png", "short.png", "0" * 32])
def test_avatar_get_with_a_malformed_stored_key_is_404_not_500(app, caplog, stored_key) -> None:
    """库里若残留不合格式的 key（历史数据或人工改库），``avatar_version`` 照样能算出一个与之相等的 ``v``，
    ``resolve`` 随后抛 ``ValueError``——这里必须当作“没有头像”，返回 404 并记一条 warning，而不是 500，更不能碰文件系统。"""
    from app.gateway.auth.avatar import avatar_version

    owner = _make_user("owner@example.com")
    viewer = _make_user("viewer@example.com")
    asyncio.run(_provider().set_avatar(str(owner.id), stored_key))  # 直接写库，绕过服务层的格式保证
    quiet = TestClient(app, raise_server_exceptions=False)
    quiet.cookies.set("access_token", create_access_token(str(viewer.id), token_version=viewer.token_version))

    with caplog.at_level(logging.WARNING, logger="app.gateway.routers.auth_profile"):
        resp = quiet.get(f"/api/v1/auth/users/{owner.id}/avatar", params={"v": avatar_version(stored_key)})

    assert resp.status_code == 404 and _code(resp) == "avatar_not_found"
    assert any("malformed" in r.getMessage() for r in caplog.records), "运维要能从日志里看到库里有坏 key"
    assert stored_key not in caplog.text, "日志里只说用户 id，不回显库里的原始值"


def test_one_user_cannot_overwrite_anothers_avatar_through_self_routes(app) -> None:
    owner = _make_user("owner@example.com")
    attacker = _make_user("attacker@example.com")
    owner_url = _upload(_client(app, owner), _png(color=(1, 1, 1))).json()["avatar_url"]
    _upload(_client(app, attacker), _png(color=(2, 2, 2)))
    _client(app, attacker).delete("/api/v1/auth/me/avatar")
    assert _client(app, owner).get(owner_url).status_code == 200


# ── 头像：拒绝路径不破坏旧头像 ────────────────────────────────────────


def test_rejected_uploads_use_contract_codes_and_keep_the_old_avatar(app) -> None:
    user = _make_user("a@example.com")
    client = _client(app, user)
    good = _upload(client, _png()).json()["avatar_url"]

    too_big = _upload(client, _png() + b"\x00" * (2 * 1024 * 1024))
    assert too_big.status_code == 413 and _code(too_big) == "avatar_too_large"

    svg = _upload(client, b'<svg xmlns="http://www.w3.org/2000/svg"/>', filename="a.png")
    assert svg.status_code == 415 and _code(svg) == "avatar_unsupported_type"

    corrupt = _upload(client, _png((300, 300))[:200])
    assert corrupt.status_code == 422 and _code(corrupt) == "avatar_invalid"

    empty = _upload(client, b"")
    assert empty.status_code == 422 and _code(empty) == "avatar_invalid"

    assert client.get(client.get("/api/v1/auth/me").json()["avatar_url"]).status_code == 200
    assert client.get("/api/v1/auth/me").json()["avatar_url"] == good


def test_upload_without_a_file_part_is_422(app) -> None:
    user = _make_user("a@example.com")
    resp = _client(app, user).post("/api/v1/auth/me/avatar", data={"other": "x"})
    assert resp.status_code == 422


def test_exactly_two_mib_is_accepted(app) -> None:
    user = _make_user("a@example.com")
    base = _png()
    data = base + b"\x00" * (2 * 1024 * 1024 - len(base))
    assert _upload(_client(app, user), data).status_code == 200
