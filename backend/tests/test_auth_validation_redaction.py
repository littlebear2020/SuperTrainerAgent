"""密码类认证路由的 422 不回显提交的值（计划 Q23 的延伸；PR #78 OCR medium）。

管理端 router 早已用 ``RedactedValidationRoute`` 去掉每条错误的 ``input`` / ``ctx``。``routers/auth.py`` 承载的
register / change-password / complete-password-setup / initialize 的请求体同样带密码：FastAPI 默认的 422 会把
**被拒的那个密码**放进 ``input``；请求体根本不是 JSON 对象（数组、字符串、表单编码、被截断的 JSON）时，还会把
**整个请求体**——其中可能是一个合法密码——原样放进去。这里钉住：这些路由的校验类 422 仍是默认的列表形态，
但每条只剩 ``type`` / ``loc`` / ``msg``（前端只读这三项），并且任何提交的值都不会出现在响应里。
"""

from __future__ import annotations

import asyncio
import json

import pytest
from _account_helpers import DEFAULT_PASSWORD, account_env, login, make_user, provider
from fastapi.testclient import TestClient

INITIAL_PASSWORD = "Init#Pass-2026-x"
STRONG = "Valid#Pass-12345"  # 合法密码：只会出现在“请求体根本不是 JSON 对象”的用例里
SHORT = "Zq7!xK"  # 6 位：被 min_length 拒绝
COMMON = "password123"  # 在常见密码黑名单里：被 validator 拒绝
CANARY = "leak-canary@example.com"  # 夹带的多余字段的值：extra_forbidden 的 input 就是它

JSON_HEADERS = {"Content-Type": "application/json"}
FORM_HEADERS = {"Content-Type": "application/x-www-form-urlencoded"}

COMPLETE = "/api/v1/auth/complete-password-setup"
CHANGE = "/api/v1/auth/change-password"
REGISTER = "/api/v1/auth/register"


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    with account_env(tmp_path, monkeypatch):
        yield


@pytest.fixture
def app():
    from app.gateway.app import create_app

    return create_app()


def _forced_client(app) -> TestClient:
    asyncio.run(provider().create_user(email="forced@example.com", password=INITIAL_PASSWORD, must_change_password=True))
    client, response = login(app, "forced@example.com", INITIAL_PASSWORD)
    assert response.status_code == 200, response.text
    return client


def _plain_client(app) -> TestClient:
    make_user("plain@example.com")
    client, response = login(app, "plain@example.com", DEFAULT_PASSWORD)
    assert response.status_code == 200, response.text
    return client


def _anonymous_client(app) -> TestClient:
    return TestClient(app)


# route → (url, 构造一个“字段齐全”的合法形态请求体的函数, 该路由的客户端, 是否拒绝多余字段)
ROUTES = {
    "complete-password-setup": (COMPLETE, lambda password: {"new_password": password}, _forced_client, True),
    "change-password": (CHANGE, lambda password: {"current_password": DEFAULT_PASSWORD, "new_password": password}, _plain_client, True),
    "register": (REGISTER, lambda password: {"email": "fresh@example.com", "password": password}, _anonymous_client, False),
}

# case → 由“字段齐全的请求体构造函数”得到 ``client.post`` 的参数
CASES = {
    "rejected-too-short": lambda body: {"json": body(SHORT)},
    "rejected-too-common": lambda body: {"json": body(COMMON)},
    "json-array": lambda body: {"content": json.dumps([STRONG]), "headers": JSON_HEADERS},
    "json-string": lambda body: {"content": json.dumps(STRONG), "headers": JSON_HEADERS},
    "form-encoded": lambda body: {"content": f"new_password={STRONG}&password={STRONG}", "headers": FORM_HEADERS},
    "truncated-json": lambda body: {"content": '{"new_password": "' + STRONG, "headers": JSON_HEADERS},
    "unknown-field": lambda body: {"json": {**body(STRONG), "new_email": CANARY}},
}


def _matrix():
    for route, (_url, _body, _client, forbids_extra) in ROUTES.items():
        for case in CASES:
            if case == "unknown-field" and not forbids_extra:
                continue  # register 的请求体不拒绝多余字段（它会直接建号），这里没有这类 422
            yield pytest.param(route, case, id=f"{route}:{case}")


@pytest.mark.parametrize(("route", "case"), list(_matrix()))
def test_validation_errors_keep_only_type_loc_msg_and_echo_nothing_submitted(app, route, case) -> None:
    url, body, make_client, _ = ROUTES[route]
    client = make_client(app)

    response = client.post(url, **CASES[case](body))

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert isinstance(detail, list) and detail, "校验类 422 仍是默认的列表形态"
    for entry in detail:
        assert set(entry) == {"type", "loc", "msg"}, f"每条错误只保留 type/loc/msg，不得含 input/ctx：{entry}"
    for submitted in (SHORT, COMMON, STRONG, CANARY):
        assert submitted not in response.text, f"响应回显了提交的值 {submitted!r}"


def test_redaction_keeps_what_the_frontend_reads(app) -> None:
    """前端 ``parseAuthError`` 只认 ``type === "value_error"`` 的 ``msg``；脱敏不能改动这三项。"""
    client = _forced_client(app)

    short = client.post(COMPLETE, json={"new_password": SHORT})
    common = client.post(COMPLETE, json={"new_password": COMMON})

    assert short.json() == {"detail": [{"type": "string_too_short", "loc": ["body", "new_password"], "msg": "String should have at least 8 characters"}]}
    (entry,) = common.json()["detail"]
    assert (entry["type"], entry["loc"]) == ("value_error", ["body", "new_password"])
    assert "too common" in entry["msg"]


def test_structured_errors_and_successes_are_untouched(app) -> None:
    """脱敏只作用于 ``RequestValidationError``：路由自己抛的结构化错误与成功响应原样返回。"""
    client = _forced_client(app)

    reuse = client.post(COMPLETE, json={"new_password": INITIAL_PASSWORD})
    assert reuse.status_code == 422 and reuse.json()["detail"]["code"] == "password_reuse"

    done = client.post(COMPLETE, json={"new_password": STRONG})
    assert done.status_code == 200 and done.json()["must_change_password"] is False
