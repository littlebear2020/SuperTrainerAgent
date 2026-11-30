"""Tests for CSRF middleware."""

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.gateway.csrf_middleware import CSRFMiddleware


def _make_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(CSRFMiddleware)

    @app.post("/api/v1/auth/login/local")
    async def login_local():
        return {"ok": True}

    @app.post("/api/v1/auth/register")
    async def register():
        return {"ok": True}

    @app.post("/api/threads/abc/runs/stream")
    async def protected_mutation():
        return {"ok": True}

    @app.patch("/api/v1/auth/me")
    async def patch_me():
        return {"ok": True}

    @app.post("/api/v1/auth/me/avatar")
    async def upload_my_avatar():
        return {"ok": True}

    @app.delete("/api/v1/auth/me/avatar")
    async def delete_my_avatar():
        return {"ok": True}

    return app


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("PATCH", "/api/v1/auth/me"),
        ("PATCH", "/api/v1/auth/me/"),  # 尾斜杠不能绕过
        ("POST", "/api/v1/auth/me/avatar"),
        ("DELETE", "/api/v1/auth/me/avatar"),
    ],
)
def test_profile_mutations_no_longer_exempt_from_csrf(method, path):
    """/api/v1/auth/me 不再有「全方法豁免」：已认证的资料写接口一律要 Double Submit。"""
    client = TestClient(_make_app(), base_url="https://deerflow.example")

    missing = client.request(method, path, headers={"Origin": "https://deerflow.example"}, follow_redirects=False)
    assert missing.status_code == 403
    assert missing.json()["detail"] == "CSRF token missing. Include X-CSRF-Token header."

    client.cookies.set("csrf_token", "known-token")
    ok = client.request(method, path, headers={"Origin": "https://deerflow.example", "X-CSRF-Token": "known-token"}, follow_redirects=False)
    assert ok.status_code in (200, 307), ok.text  # 307 = Starlette 的尾斜杠重定向，已过 CSRF 这一关
    mismatch = client.request(method, path, headers={"Origin": "https://deerflow.example", "X-CSRF-Token": "different"}, follow_redirects=False)
    assert mismatch.status_code == 403 and mismatch.json()["detail"] == "CSRF token mismatch."


def test_login_and_register_remain_exempt_from_the_double_submit_token():
    """不扩大也不收紧既有的认证入口豁免。"""
    client = TestClient(_make_app(), base_url="https://deerflow.example")
    for path in ("/api/v1/auth/login/local", "/api/v1/auth/register"):
        assert client.post(path, headers={"Origin": "https://deerflow.example"}).status_code == 200


def test_auth_post_rejects_cross_origin_browser_request():
    """CSRF-exempt auth routes must not accept hostile browser origins.

    Login/register endpoints intentionally skip the double-submit token because
    first-time callers do not have a token yet. They still set an auth session,
    so a hostile cross-site form POST must be rejected to avoid login CSRF /
    session fixation.
    """
    client = TestClient(_make_app(), base_url="https://deerflow.example")

    response = client.post(
        "/api/v1/auth/login/local",
        headers={"Origin": "https://evil.example"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Cross-site auth request denied."


def test_auth_post_allows_same_origin_browser_request():
    client = TestClient(_make_app(), base_url="https://deerflow.example")

    response = client.post(
        "/api/v1/auth/login/local",
        headers={"Origin": "https://deerflow.example"},
    )

    assert response.status_code == 200
    assert response.cookies.get("csrf_token")


def test_auth_post_rejects_malformed_origin_with_path():
    client = TestClient(_make_app(), base_url="https://deerflow.example")

    response = client.post(
        "/api/v1/auth/login/local",
        headers={"Origin": "https://deerflow.example/path"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Cross-site auth request denied."
    assert response.cookies.get("csrf_token") is None


def test_auth_post_rejects_malformed_origin_with_invalid_port():
    client = TestClient(_make_app(), base_url="https://deerflow.example")

    response = client.post(
        "/api/v1/auth/login/local",
        headers={"Origin": "https://deerflow.example:bad"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Cross-site auth request denied."
    assert response.cookies.get("csrf_token") is None


def test_auth_post_allows_same_origin_default_port_equivalence():
    client = TestClient(_make_app(), base_url="https://deerflow.example")

    response = client.post(
        "/api/v1/auth/login/local",
        headers={"Origin": "https://deerflow.example:443"},
    )

    assert response.status_code == 200
    assert response.cookies.get("csrf_token")


def test_auth_post_allows_forwarded_same_origin(monkeypatch):
    """R2 (2026-09-09): forwarded headers are only honored when the TCP peer
    is an AUTH_TRUSTED_PROXIES entry — model the nginx chain accordingly."""
    monkeypatch.setenv("AUTH_TRUSTED_PROXIES", "127.0.0.1")
    client = TestClient(_make_app(), base_url="http://internal:8000", client=("127.0.0.1", 50000))

    response = client.post(
        "/api/v1/auth/login/local",
        headers={
            "Origin": "https://deerflow.example",
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "deerflow.example, internal:8000",
        },
    )

    assert response.status_code == 200
    assert response.cookies.get("csrf_token")


def test_auth_post_allows_rfc_forwarded_same_origin(monkeypatch):
    monkeypatch.setenv("AUTH_TRUSTED_PROXIES", "127.0.0.1")
    client = TestClient(_make_app(), base_url="http://internal:8000", client=("127.0.0.1", 50000))

    response = client.post(
        "/api/v1/auth/login/local",
        headers={
            "Origin": "https://deerflow.example",
            "Forwarded": "proto=https;host=deerflow.example",
        },
    )

    assert response.status_code == 200
    assert response.cookies.get("csrf_token")
    assert "secure" in response.headers["set-cookie"].lower()


def test_auth_post_allows_explicit_configured_origin(monkeypatch):
    monkeypatch.setenv("GATEWAY_CORS_ORIGINS", "https://app.example")
    client = TestClient(_make_app(), base_url="https://api.example")

    response = client.post(
        "/api/v1/auth/register",
        headers={"Origin": "https://app.example"},
    )

    assert response.status_code == 200
    assert response.cookies.get("csrf_token")


def test_auth_post_does_not_treat_wildcard_cors_as_allowed_origin(monkeypatch):
    monkeypatch.setenv("GATEWAY_CORS_ORIGINS", "*")
    client = TestClient(_make_app(), base_url="https://api.example")

    response = client.post(
        "/api/v1/auth/login/local",
        headers={"Origin": "https://evil.example"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Cross-site auth request denied."


def test_auth_post_sets_strict_samesite_csrf_cookie():
    client = TestClient(_make_app(), base_url="https://deerflow.example")

    response = client.post(
        "/api/v1/auth/login/local",
        headers={"Origin": "https://deerflow.example"},
    )

    assert response.status_code == 200
    set_cookie = response.headers["set-cookie"].lower()
    assert "csrf_token=" in set_cookie
    assert "samesite=strict" in set_cookie
    assert "secure" in set_cookie


def test_auth_post_without_origin_still_allows_non_browser_clients():
    client = TestClient(_make_app(), base_url="https://deerflow.example")

    response = client.post("/api/v1/auth/login/local")

    assert response.status_code == 200
    assert response.cookies.get("csrf_token")


def test_non_auth_mutation_still_requires_double_submit_token():
    client = TestClient(_make_app(), base_url="https://deerflow.example")

    response = client.post(
        "/api/threads/abc/runs/stream",
        headers={"Origin": "https://deerflow.example"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "CSRF token missing. Include X-CSRF-Token header."


def test_non_auth_mutation_allows_valid_double_submit_token():
    client = TestClient(_make_app(), base_url="https://deerflow.example")
    client.cookies.set("csrf_token", "known-token")

    response = client.post(
        "/api/threads/abc/runs/stream",
        headers={
            "Origin": "https://deerflow.example",
            "X-CSRF-Token": "known-token",
        },
    )

    assert response.status_code == 200


def test_non_auth_mutation_rejects_mismatched_double_submit_token():
    client = TestClient(_make_app(), base_url="https://deerflow.example")
    client.cookies.set("csrf_token", "cookie-token")

    response = client.post(
        "/api/threads/abc/runs/stream",
        headers={
            "Origin": "https://deerflow.example",
            "X-CSRF-Token": "header-token",
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "CSRF token mismatch."


# ---------------------------------------------------------------------------
# R2 / SEC-M4 (2026-09-09): scheme detection only trusts proxy headers from
# AUTH_TRUSTED_PROXIES peers
# ---------------------------------------------------------------------------


def test_untrusted_peer_forged_forwarded_proto_ignored(monkeypatch):
    """R2: direct/unproxied mode (no AUTH_TRUSTED_PROXIES) — a client forging
    ``X-Forwarded-Proto: https`` must not flip the CSRF cookie to Secure."""
    monkeypatch.delenv("AUTH_TRUSTED_PROXIES", raising=False)
    client = TestClient(_make_app(), base_url="http://internal:8000")

    response = client.post(
        "/api/v1/auth/login/local",
        headers={"X-Forwarded-Proto": "https"},
    )

    assert response.status_code == 200
    assert response.cookies.get("csrf_token")
    assert "secure" not in response.headers["set-cookie"].lower()


def test_out_of_list_ip_peer_forged_forwarded_proto_ignored(monkeypatch):
    """R2: even with AUTH_TRUSTED_PROXIES set, a peer outside the list cannot
    get its forged header honored."""
    monkeypatch.setenv("AUTH_TRUSTED_PROXIES", "10.0.0.0/8")
    client = TestClient(_make_app(), base_url="http://internal:8000", client=("192.0.2.99", 50000))

    response = client.post(
        "/api/v1/auth/login/local",
        headers={"X-Forwarded-Proto": "https"},
    )

    assert response.status_code == 200
    assert "secure" not in response.headers["set-cookie"].lower()


def test_trusted_peer_forwarded_proto_sets_secure_cookie(monkeypatch):
    """R2: trusted proxy peer + X-Forwarded-Proto: https → Secure cookie —
    the normal nginx chain (base_url http, scheme only via the header)."""
    monkeypatch.setenv("AUTH_TRUSTED_PROXIES", "10.0.0.0/8")
    client = TestClient(_make_app(), base_url="http://internal:8000", client=("10.1.2.3", 50000))

    response = client.post(
        "/api/v1/auth/login/local",
        headers={"X-Forwarded-Proto": "https"},
    )

    assert response.status_code == 200
    assert "secure" in response.headers["set-cookie"].lower()
