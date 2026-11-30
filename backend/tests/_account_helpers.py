"""Shared scaffolding for the account-flow tests (admin create / reset, forced password change).

Every test built on this runs the real CSRF → Auth → router → SQLite chain: the app comes from
``create_app()``, users live in a throw-away SQLite file, and clients authenticate with a real JWT
cookie (or a real ``/login/local`` round trip) plus the Double Submit CSRF pair.
"""

from __future__ import annotations

import asyncio
import logging
import re
from contextlib import contextmanager

from fastapi.testclient import TestClient

from app.gateway.auth import create_access_token
from app.gateway.auth.config import AuthConfig, set_auth_config
from app.gateway.auth.models import User

SECRET = "test-secret-key-account-flows-min-32-chars"
CSRF = "csrf-token-for-account-flow-tests"
ADMIN_LOGGER = "app.gateway.routers.auth_admin"
ADMIN_USERS = "/api/v1/auth/admin/users"
DEFAULT_PASSWORD = "Str0ng!Pass99"


@contextmanager
def account_env(tmp_path, monkeypatch):
    """Point the gateway at an empty SQLite database and reset every module-level cache that survives a test."""
    from app.gateway import deps
    from app.gateway.routers import auth as auth_router
    from deerflow.persistence.engine import close_engine, init_engine

    monkeypatch.setenv("DEER_FLOW_HOME", str(tmp_path / "home"))
    set_auth_config(AuthConfig(jwt_secret=SECRET))
    asyncio.run(init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path}/account.db", sqlite_dir=str(tmp_path)))

    def reset() -> None:
        deps._cached_local_provider = None
        deps._cached_repo = None
        auth_router._SETUP_STATUS_CACHE.clear()
        auth_router._SETUP_STATUS_INFLIGHT.clear()
        auth_router._login_attempts.clear()  # failed logins are part of these tests; never let them lock the next one out
        auth_router._account_attempts.clear()

    reset()
    try:
        yield
    finally:
        reset()
        asyncio.run(close_engine())


def provider():
    from app.gateway.deps import get_local_provider

    return get_local_provider()


def make_user(email: str, *, role: str = "user", password: str | None = DEFAULT_PASSWORD, username: str | None = None) -> User:
    user = asyncio.run(provider().create_user(email=email, password=password, system_role=role))
    if username is not None:
        user = asyncio.run(provider().set_username(str(user.id), username))
    return user


def reload_user(user_id) -> User | None:
    """The row as it is in the database right now (never the object a test is holding)."""
    return asyncio.run(provider().get_user(str(user_id)))


def client_for(app, user: User, *, csrf: bool = True, raise_server_exceptions: bool = True) -> TestClient:
    """A client holding *user*'s current-version JWT cookie and (unless ``csrf=False``) the CSRF pair."""
    client = TestClient(app, raise_server_exceptions=raise_server_exceptions)
    client.cookies.set("access_token", create_access_token(str(user.id), token_version=user.token_version))
    if csrf:
        client.cookies.set("csrf_token", CSRF)
        client.headers["X-CSRF-Token"] = CSRF
    return client


def login(app, email: str, password: str):
    """Real ``POST /login/local``; returns ``(client, response)`` with the CSRF header already armed from the login cookie."""
    client = TestClient(app)
    response = client.post("/api/v1/auth/login/local", data={"username": email, "password": password})
    token = client.cookies.get("csrf_token")
    if token:
        client.headers["X-CSRF-Token"] = token
    return client, response


def error_code(response) -> str:
    return response.json()["detail"]["code"]


def admin_records(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == ADMIN_LOGGER]


def capture_logs(caplog) -> None:
    """INFO from every logger (what a default deployment emits) plus DEBUG from this codebase's own modules.

    Third-party DEBUG is deliberately left out: ``aiosqlite`` traces every statement *with its bound
    parameters* at DEBUG, so a blanket DEBUG capture would "find" the stored password hash in a log line
    that no deployment produces unless an operator turns on global DEBUG themselves.
    """
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.DEBUG, logger="app")
    caplog.set_level(logging.DEBUG, logger="deerflow")


_ADMIN_LOG_LINE = re.compile(r"^admin_user_action actor_id=(?P<actor>\S+) target_user_id=(?P<target>\S+) action=(?P<action>\S+) occurred_at=(?P<at>\S+?)(?: reason=(?P<reason>\S+))?$")


def parse_admin_record(record: logging.LogRecord) -> dict[str, str | None]:
    """Split one admin-operation log line into ``actor``/``target``/``action``/``at``/``reason`` (the contract format, nothing else)."""
    match = _ADMIN_LOG_LINE.match(record.getMessage())
    assert match is not None, f"not an admin_user_action line: {record.getMessage()!r}"
    return match.groupdict()
