"""admin 模型配置：渠道的上游模型列表接口（只读）。

计划：docs/plans/2026-12-10-model-config-easy-setup-plan.md §4.4 / §5 批次 1。
对应验证清单「新接口的 9 条断言」：只对 ``openai_chat`` 开放、不占探活冷却 / 日额度、不写审计、
失败一律 502 且不回显响应体与密钥。

测试里的密钥值都是现场生成的占位串；上游 HTTP 全部走 ``httpx.MockTransport``，不打真实接口。
"""

from __future__ import annotations

import logging
import secrets as pysecrets
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from _router_auth_helpers import make_authed_test_app
from fastapi.testclient import TestClient

from app.gateway import deps
from app.gateway.csrf_middleware import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, CSRFMiddleware
from app.gateway.model_config import probe as probe_mod
from app.gateway.model_config import store as store_mod
from app.gateway.routers import admin_model_config
from deerflow.config.app_config import AppConfig
from deerflow.config.model_config import ModelConfig
from deerflow.config.sandbox_config import SandboxConfig
from deerflow.persistence.engine import close_engine, get_session_factory, init_engine

ADMIN_ID = "33333333-3333-3333-3333-333333333333"
USER_ID = "11111111-1111-1111-1111-111111111111"
CSRF_TOKEN = "test-csrf-token"
BASE_URL = "https://gw.example.test/v1"
KEY_ENV = "MODELS_LIST_TEST_KEY"

pytestmark = pytest.mark.anyio


@pytest.fixture()
async def db(tmp_path):
    await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path / 'models_list.db'}", sqlite_dir=str(tmp_path))
    try:
        yield get_session_factory()
    finally:
        await close_engine()


@pytest.fixture(autouse=True)
def _clean_probe_cooldowns():
    store_mod.reset_probe_cooldowns()
    yield
    store_mod.reset_probe_cooldowns()


@pytest.fixture()
def key_env(monkeypatch: pytest.MonkeyPatch) -> str:
    value = "sk-list-" + pysecrets.token_hex(8)
    monkeypatch.setenv(KEY_ENV, value)
    return value


@pytest.fixture()
def upstream(monkeypatch: pytest.MonkeyPatch) -> _Upstream:
    stub = _Upstream()
    monkeypatch.setattr(probe_mod, "_transport", httpx.MockTransport(stub))
    return stub


def _client(*, user_id: str = ADMIN_ID, system_role: str = "admin") -> TestClient:
    def factory():
        from app.gateway.auth.models import User

        return User(email=f"{user_id}@example.com", password_hash="x", system_role=system_role, id=user_id)

    app = make_authed_test_app(user_factory=factory)
    app.add_middleware(CSRFMiddleware)
    app.dependency_overrides[deps.get_config] = _config
    app.include_router(admin_model_config.router)
    client = TestClient(app)
    client.cookies.set(CSRF_COOKIE_NAME, CSRF_TOKEN)
    client.headers[CSRF_HEADER_NAME] = CSRF_TOKEN
    return client


def _config() -> AppConfig:
    return AppConfig(sandbox=SandboxConfig(use="local"), models=[ModelConfig(name="m-a", use="u", model="up-a", modes=["flash"])])


def _channel(client: TestClient, name: str = "360", **extra: Any) -> dict:
    body = {"name": name, "protocol_family": "openai_chat", "base_url": BASE_URL, "auth_style": "bearer", **extra}
    response = client.post("/api/admin/model-channels", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _env_credential(client: TestClient, channel_id: str) -> dict:
    response = client.post(f"/api/admin/model-channels/{channel_id}/credentials", json={"source": "env", "env_var": KEY_ENV})
    assert response.status_code == 201, response.text
    return response.json()


def _ready_channel(client: TestClient, **extra: Any) -> dict:
    """一个带端点与 env 凭据的对话渠道——列表接口的前置条件齐了。"""
    channel = _channel(client, **extra)
    _env_credential(client, channel["id"])
    return channel


async def _probe_audit_count(channel_id: str) -> int:
    async with get_session_factory()() as session:
        return (await session.execute(sa.text("SELECT COUNT(*) FROM model_config_audit WHERE action = 'probe' AND channel_id = :cid"), {"cid": channel_id})).scalar_one()


class _Upstream:
    """``httpx.MockTransport`` 的处理器：记录请求，按构造参数回固定响应。"""

    def __init__(self, *, status: int = 200, body: Any = None, text: str | None = None, echo_auth: bool = False, refuse: bool = False) -> None:
        self.status = status
        self.body = body
        self.text = text
        self.echo_auth = echo_auth
        self.refuse = refuse
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.refuse:
            raise httpx.ConnectError("connection refused", request=request)
        if self.echo_auth:
            # 有些网关会把收到的 token 原样写进 4xx 的 body
            return httpx.Response(self.status, json={"error": f"bad key: {request.headers.get('authorization')}"})
        if self.text is not None:
            return httpx.Response(self.status, text=self.text)
        return httpx.Response(self.status, json=self.body if self.body is not None else {"object": "list", "data": [{"id": "up-a"}]})


# ---------------------------------------------------------------------------
# ① 正常路径
# ---------------------------------------------------------------------------


async def test_openai_chat_channel_returns_sorted_unique_model_ids(db, upstream: _Upstream, key_env: str) -> None:
    upstream.body = {"object": "list", "data": [{"id": "b"}, {"id": "a"}, {"id": "b"}]}
    with _client() as client:
        channel = _ready_channel(client)
        response = client.get(f"/api/admin/model-channels/{channel['id']}/models")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["models"] == ["a", "b"], "去重 + 排序"
    assert payload["endpoint"] == f"{BASE_URL}/models"
    assert payload["truncated"] is False
    assert isinstance(payload["duration_ms"], int) and payload["duration_ms"] >= 0
    assert len(upstream.requests) == 1
    request = upstream.requests[0]
    assert request.method == "GET" and str(request.url) == f"{BASE_URL}/models"
    assert request.headers["authorization"] == f"Bearer {key_env}", "用渠道自己的凭据"


# ---------------------------------------------------------------------------
# ② ③ 前置校验
# ---------------------------------------------------------------------------


async def test_non_chat_channel_is_refused(db, upstream: _Upstream, key_env: str) -> None:
    with _client() as client:
        channel = _channel(client, protocol_family="json_search", preset="qihu")
        _env_credential(client, channel["id"])
        response = client.get(f"/api/admin/model-channels/{channel['id']}/models")
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "models_list_unsupported"
    assert upstream.requests == [], "不该打上游"


async def test_unknown_channel_is_404(db, upstream: _Upstream) -> None:
    with _client() as client:
        response = client.get("/api/admin/model-channels/does-not-exist/models")
    assert response.status_code == 404, response.text
    assert response.json()["detail"]["code"] == "channel_not_found"
    assert upstream.requests == []


@pytest.mark.parametrize(
    ("with_credential", "base_url", "code"),
    [(False, BASE_URL, "credential_missing"), (True, None, "missing_base_url")],
)
async def test_channel_without_credential_or_endpoint_is_refused(db, upstream: _Upstream, key_env: str, with_credential: bool, base_url: str | None, code: str) -> None:
    """前置校验复用 ``probe.validate``：凭据 / 端点缺失原样报错，且不打上游。"""
    with _client() as client:
        channel = _channel(client, base_url=base_url)
        if with_credential:
            _env_credential(client, channel["id"])
        response = client.get(f"/api/admin/model-channels/{channel['id']}/models")
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == code
    assert upstream.requests == []


# ---------------------------------------------------------------------------
# ④ 上游失败：502，且不漏密钥
# ---------------------------------------------------------------------------


async def test_upstream_auth_failure_is_502_without_leaking_the_secret(db, upstream: _Upstream, key_env: str, caplog: pytest.LogCaptureFixture) -> None:
    upstream.status, upstream.echo_auth = 401, True
    with caplog.at_level(logging.DEBUG), _client() as client:
        channel = _ready_channel(client)
        response = client.get(f"/api/admin/model-channels/{channel['id']}/models")
    assert response.status_code == 502, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "models_list_failed"
    assert detail["message"].startswith("鉴权失败（HTTP 401）"), detail["message"]
    assert len(detail["message"]) <= 200, "上游错误摘录有长度上限"
    assert key_env not in response.text, "响应回显了密钥"
    assert key_env not in caplog.text, "日志里出现了密钥明文"


async def test_connection_failure_is_502(db, upstream: _Upstream, key_env: str) -> None:
    upstream.refuse = True
    with _client() as client:
        channel = _ready_channel(client)
        response = client.get(f"/api/admin/model-channels/{channel['id']}/models")
    assert response.status_code == 502, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "models_list_failed" and "连接失败" in detail["message"]
    assert key_env not in response.text


# ---------------------------------------------------------------------------
# ⑥ 不占探活额度
# ---------------------------------------------------------------------------


async def test_listing_does_not_consume_probe_cooldown_or_write_audit(db, upstream: _Upstream, key_env: str) -> None:
    """「拉列表 → 保存 → 自动探活」不能撞 10 秒冷却：列表接口不调 ``check_probe_allowed`` / ``record_probe``。"""
    with _client() as client:
        channel = _ready_channel(client)
        assert client.get(f"/api/admin/model-channels/{channel['id']}/models").status_code == 200
        assert await _probe_audit_count(channel["id"]) == 0, "列表接口不写审计"
        probe_response = client.post(f"/api/admin/model-channels/{channel['id']}/probe")
    assert probe_response.status_code == 200, probe_response.text
    assert probe_response.json()["ok"] is True
    assert await _probe_audit_count(channel["id"]) == 1, "只有那一次探活自己落了一行"


# ---------------------------------------------------------------------------
# ⑦ 管理员闸门
# ---------------------------------------------------------------------------


async def test_regular_user_is_refused(db, upstream: _Upstream) -> None:
    with _client(user_id=USER_ID, system_role="user") as client:
        response = client.get("/api/admin/model-channels/c1/models")
    assert response.status_code == 403, response.text
    assert upstream.requests == []


# ---------------------------------------------------------------------------
# ⑧ 响应形态不合法
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"object": "list"}, id="缺 data"),
        pytest.param({"data": "up-a"}, id="data 不是数组"),
        pytest.param([{"id": "a"}], id="顶层是数组"),
    ],
)
async def test_payload_without_a_data_array_is_502(db, upstream: _Upstream, key_env: str, body: Any) -> None:
    upstream.body = body
    with _client() as client:
        channel = _ready_channel(client)
        response = client.get(f"/api/admin/model-channels/{channel['id']}/models")
    assert response.status_code == 502, response.text
    assert response.json()["detail"]["code"] == "models_list_failed"


async def test_non_json_payload_is_502_without_echoing_the_body(db, upstream: _Upstream, key_env: str) -> None:
    upstream.text = "<html>gateway login page</html>"
    with _client() as client:
        channel = _ready_channel(client)
        response = client.get(f"/api/admin/model-channels/{channel['id']}/models")
    assert response.status_code == 502, response.text
    assert response.json()["detail"]["code"] == "models_list_failed"
    assert "gateway login page" not in response.text, "不回显上游响应体"


async def test_entries_without_a_usable_id_are_skipped(db, upstream: _Upstream, key_env: str) -> None:
    upstream.body = {"data": [{"id": "a"}, {"object": "model"}, {"id": 7}, {"id": None}, {"id": ""}, {"id": "b"}, "not-an-object"]}
    with _client() as client:
        channel = _ready_channel(client)
        response = client.get(f"/api/admin/model-channels/{channel['id']}/models")
    assert response.status_code == 200, response.text
    assert response.json()["models"] == ["a", "b"]


async def test_all_entries_skipped_is_an_empty_list_not_a_failure(db, upstream: _Upstream, key_env: str) -> None:
    upstream.body = {"data": [{"object": "model"}, {"id": 7}]}
    with _client() as client:
        channel = _ready_channel(client)
        response = client.get(f"/api/admin/model-channels/{channel['id']}/models")
    assert response.status_code == 200, response.text
    assert response.json()["models"] == []
    assert response.json()["truncated"] is False


# ---------------------------------------------------------------------------
# ⑨ 截断
# ---------------------------------------------------------------------------


async def test_more_than_500_ids_are_truncated(db, upstream: _Upstream, key_env: str) -> None:
    upstream.body = {"data": [{"id": f"m-{index:04d}"} for index in range(501)]}
    with _client() as client:
        channel = _ready_channel(client)
        response = client.get(f"/api/admin/model-channels/{channel['id']}/models")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload["models"]) == 500
    assert payload["models"][0] == "m-0000" and payload["models"][-1] == "m-0499", "排序后取前 500 个"
    assert payload["truncated"] is True
