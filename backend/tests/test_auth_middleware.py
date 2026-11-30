"""Tests for the global AuthMiddleware (fail-closed safety net)."""

import pytest
from starlette.testclient import TestClient

from app.gateway.auth_middleware import AuthMiddleware, _is_public

# ── _is_public unit tests ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "path",
    [
        "/health",
        "/health/",
        "/docs",
        "/docs/",
        "/redoc",
        "/openapi.json",
        "/api/v1/auth/login/local",
        "/api/v1/auth/register",
        "/api/v1/auth/logout",
        "/api/v1/auth/setup-status",
        "/api/v1/auth/csrf-token",
    ],
)
def test_public_paths(path: str):
    assert _is_public(path) is True


@pytest.mark.parametrize(
    "path",
    [
        "/api/models",
        "/api/mcp/config",
        "/api/memory",
        "/api/skills",
        "/api/threads/123",
        "/api/threads/123/uploads",
        "/api/agents",
        "/api/channels",
        "/api/runs/stream",
        "/api/threads/123/runs",
        "/api/v1/auth/me",
        "/api/v1/auth/change-password",
        "/api/v1/auth/me/avatar",
        "/api/v1/auth/users/00000000-0000-4000-8000-000000000000/avatar",
        "/api/v1/auth/admin/users",
    ],
)
def test_protected_paths(path: str):
    assert _is_public(path) is False


# ── Trailing slash / normalization edge cases ─────────────────────────────


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/auth/login/local/",
        "/api/v1/auth/register/",
        "/api/v1/auth/logout/",
        "/api/v1/auth/setup-status/",
    ],
)
def test_public_auth_paths_with_trailing_slash(path: str):
    assert _is_public(path) is True


@pytest.mark.parametrize(
    "path",
    [
        "/api/models/",
        "/api/v1/auth/me/",
        "/api/v1/auth/change-password/",
    ],
)
def test_protected_paths_with_trailing_slash(path: str):
    assert _is_public(path) is False


def test_unknown_api_path_is_protected():
    """Fail-closed: any new /api/* path is protected by default."""
    assert _is_public("/api/new-feature") is False
    assert _is_public("/api/v2/something") is False
    assert _is_public("/api/v1/auth/new-endpoint") is False


# ── Middleware integration tests ──────────────────────────────────────────


def _make_app():
    """Create a minimal FastAPI app with AuthMiddleware for testing."""
    from fastapi import FastAPI

    app = FastAPI()
    app.add_middleware(AuthMiddleware)

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.get("/api/v1/auth/me")
    async def auth_me():
        return {"id": "1", "email": "test@test.com"}

    @app.get("/api/v1/auth/setup-status")
    async def setup_status():
        return {"needs_setup": False}

    @app.get("/api/v1/auth/csrf-token")
    async def csrf_token():
        return {"token": "x"}

    @app.get("/api/models")
    async def models_get():
        return {"models": []}

    @app.put("/api/mcp/config")
    async def mcp_put():
        return {"ok": True}

    @app.delete("/api/threads/abc")
    async def thread_delete():
        return {"ok": True}

    @app.patch("/api/threads/abc")
    async def thread_patch():
        return {"ok": True}

    @app.post("/api/threads/abc/runs/stream")
    async def stream():
        return {"ok": True}

    @app.get("/api/future-endpoint")
    async def future():
        return {"ok": True}

    return app


@pytest.fixture
def client():
    return TestClient(_make_app())


def test_public_path_no_cookie(client):
    res = client.get("/health")
    assert res.status_code == 200


def test_public_auth_path_no_cookie(client):
    """Public auth endpoints (login/register) pass without cookie."""
    res = client.get("/api/v1/auth/setup-status")
    assert res.status_code == 200


def test_csrf_token_endpoint_no_cookie(client):
    """GET /api/v1/auth/csrf-token must be public — the frontend bootstraps the
    csrf cookie on mount BEFORE the session exists. If this 401s, no cookie is
    ever set and every state-changing POST silently 403s (the no-auth/dev-bypass
    trap). 429ff184 added the endpoint but didn't mark it public."""
    res = client.get("/api/v1/auth/csrf-token")
    assert res.status_code == 200


def test_protected_auth_path_no_cookie(client):
    """/auth/me requires cookie even though it's under /api/v1/auth/."""
    res = client.get("/api/v1/auth/me")
    assert res.status_code == 401


def test_protected_path_no_cookie_returns_401(client):
    res = client.get("/api/models")
    assert res.status_code == 401
    body = res.json()
    assert body["detail"]["code"] == "not_authenticated"


def test_protected_path_with_junk_cookie_rejected(client):
    """Junk cookie → 401. Middleware strictly validates the JWT now
    (AUTH_TEST_PLAN test 7.5.8); it no longer silently passes bad
    tokens through to the route handler."""
    res = client.get("/api/models", cookies={"access_token": "some-token"})
    assert res.status_code == 401


def test_protected_post_no_cookie_returns_401(client):
    res = client.post("/api/threads/abc/runs/stream")
    assert res.status_code == 401


def test_protected_post_with_internal_auth_header_passes():
    from app.gateway.internal_auth import create_internal_auth_headers

    app = _make_app()
    client = TestClient(app)

    res = client.post(
        "/api/threads/abc/runs/stream",
        headers=create_internal_auth_headers(),
    )

    assert res.status_code == 200


@pytest.mark.parametrize("user_id", [None, "channel-user-1"], ids=["default-user", "per-user-override"])
def test_internal_callers_are_exempt_from_the_forced_password_check(user_id):
    """The internal identity is a ``SimpleNamespace(id, system_role)`` with no password-flag attributes: reading them must not 500, and it is never "forced"."""
    from app.gateway.internal_auth import create_internal_auth_headers

    client = TestClient(_make_app())

    for method, path in (("POST", "/api/threads/abc/runs/stream"), ("GET", "/api/models"), ("PATCH", "/api/threads/abc")):
        res = client.request(method, path, headers=create_internal_auth_headers(user_id))
        assert res.status_code == 200, (method, path, res.text)


# ── Method matrix: PUT/DELETE/PATCH also protected ────────────────────────


def test_protected_put_no_cookie(client):
    res = client.put("/api/mcp/config")
    assert res.status_code == 401


def test_protected_delete_no_cookie(client):
    res = client.delete("/api/threads/abc")
    assert res.status_code == 401


def test_protected_patch_no_cookie(client):
    res = client.patch("/api/threads/abc")
    assert res.status_code == 401


def test_put_with_junk_cookie_rejected(client):
    """Junk cookie on PUT → 401 (strict JWT validation in middleware)."""
    client.cookies.set("access_token", "tok")
    res = client.put("/api/mcp/config")
    assert res.status_code == 401


def test_delete_with_junk_cookie_rejected(client):
    """Junk cookie on DELETE → 401 (strict JWT validation in middleware)."""
    client.cookies.set("access_token", "tok")
    res = client.delete("/api/threads/abc")
    assert res.status_code == 401


# ── Fail-closed: unknown future endpoints ─────────────────────────────────


def test_unknown_endpoint_no_cookie_returns_401(client):
    """Any new /api/* endpoint is blocked by default without cookie."""
    res = client.get("/api/future-endpoint")
    assert res.status_code == 401


def test_unknown_endpoint_with_junk_cookie_rejected(client):
    """New endpoints are also protected by strict JWT validation."""
    client.cookies.set("access_token", "tok")
    res = client.get("/api/future-endpoint")
    assert res.status_code == 401


# ── Forced password change: deny by default, allow exactly two routes ─────


def _catch_all_app():
    """An app where every method/path answers 200, so the only thing that can refuse a request is the middleware."""
    from fastapi import FastAPI

    app = FastAPI()
    app.add_middleware(AuthMiddleware)

    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def anything(full_path: str):
        return {"ok": True}

    return app


def _signed_in_as(monkeypatch, **flags):
    """A client whose session resolves to a real ``User`` carrying *flags* (the JWT/DB lookup is stubbed, not the middleware)."""
    from app.gateway import deps
    from app.gateway.auth.models import User

    user = User(email="forced@example.com", password_hash="x", **flags)

    async def resolve(_request):
        return user

    monkeypatch.setattr(deps, "get_current_user_from_request", resolve)
    client = TestClient(_catch_all_app())
    client.cookies.set("access_token", "stubbed")
    return client


_FORCED_FLAGS = [{"must_change_password": True}, {"needs_setup": True}, {"must_change_password": True, "needs_setup": True}]
_FORCED_IDS = ["must_change_password", "needs_setup", "both"]


@pytest.mark.parametrize("flags", _FORCED_FLAGS, ids=_FORCED_IDS)
@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/api/v1/auth/me"), ("GET", "/api/v1/auth/me/"), ("POST", "/api/v1/auth/complete-password-setup")],
)
def test_forced_session_can_use_exactly_the_two_allowed_routes(monkeypatch, flags, method, path):
    assert _signed_in_as(monkeypatch, **flags).request(method, path).status_code == 200


@pytest.mark.parametrize("flags", _FORCED_FLAGS, ids=_FORCED_IDS)
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("PATCH", "/api/v1/auth/me"),
        ("POST", "/api/v1/auth/me"),
        ("DELETE", "/api/v1/auth/me"),
        ("POST", "/api/v1/auth/me/avatar"),
        ("DELETE", "/api/v1/auth/me/avatar"),
        ("GET", "/api/v1/auth/users/00000000-0000-4000-8000-000000000000/avatar"),
        ("POST", "/api/v1/auth/change-password"),
        ("GET", "/api/v1/auth/complete-password-setup"),
        ("PUT", "/api/v1/auth/complete-password-setup"),
        ("GET", "/api/v1/auth/me-but-longer"),
        ("GET", "/api/v1/auth/invite-config"),
        ("GET", "/api/v1/auth/admin/users"),
        ("POST", "/api/v1/auth/admin/users"),
        ("GET", "/api/models"),
        ("POST", "/api/threads/abc/runs/stream"),
        ("PUT", "/api/mcp/config"),
        ("GET", "/api/a-path-no-route-exists-for"),
    ],
)
def test_forced_session_is_refused_everywhere_else_with_a_contract_error(monkeypatch, flags, method, path):
    res = _signed_in_as(monkeypatch, **flags).request(method, path)

    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "password_change_required"


def test_a_session_that_is_not_forced_is_never_restricted(monkeypatch):
    client = _signed_in_as(monkeypatch)

    for method, path in (("PATCH", "/api/v1/auth/me"), ("GET", "/api/models"), ("POST", "/api/v1/auth/complete-password-setup"), ("GET", "/api/v1/auth/admin/users")):
        assert client.request(method, path).status_code == 200, (method, path)


def test_public_paths_stay_reachable_for_a_forced_session(monkeypatch):
    client = _signed_in_as(monkeypatch, must_change_password=True)

    for method, path in (("POST", "/api/v1/auth/logout"), ("GET", "/api/v1/auth/csrf-token"), ("GET", "/health"), ("GET", "/api/v1/auth/setup-status")):
        assert client.request(method, path).status_code == 200, (method, path)


def test_a_stale_token_is_401_before_the_forced_check_is_even_considered(monkeypatch):
    from fastapi import HTTPException

    from app.gateway import deps

    async def revoked(_request):
        raise HTTPException(status_code=401, detail={"code": "token_invalid", "message": "Token revoked (password changed)"})

    monkeypatch.setattr(deps, "get_current_user_from_request", revoked)
    client = TestClient(_catch_all_app())
    client.cookies.set("access_token", "stale")

    res = client.get("/api/models")

    assert res.status_code == 401 and res.json()["detail"]["code"] == "token_invalid"
