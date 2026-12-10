"""admin 模型配置路由（批次 1a）：渠道 / 凭据 / 绑定的 HTTP 形态、reorder、探针与审计。

计划：docs/plans/2026-12-08-model-config-plan.md「接口与页面」。对应验证清单
「422 只回 type/loc/msg；日志与审计行不含明文或密文」「/reorder 在唯一约束下不冲突」
「探针：10 秒冷却生效；日上限按审计表计数；探针**不产生** external_api_calls 行」
「两个管理员并发保存 → 第二个 409」「停用被引用的模型 → 拒绝并给出引用点」的 HTTP 层。

测试里的密钥值都是现场生成的占位串；上游 HTTP 全部走 ``httpx.MockTransport``，不打真实接口。
测试 app 挂了真实的 ``CSRFMiddleware``：每个写用例同时证明写接口在 CSRF 约束之内。
"""

from __future__ import annotations

import asyncio
import importlib
import json
import secrets as pysecrets
import time
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
import yaml
from _router_auth_helpers import make_authed_test_app
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.gateway import deps
from app.gateway._shared.redacted_validation import RedactedValidationRoute
from app.gateway.admin_auth import require_admin
from app.gateway.auth.models import User
from app.gateway.csrf_middleware import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, CSRFMiddleware
from app.gateway.model_config import bootstrap, registry_clock
from app.gateway.model_config import probe as probe_mod
from app.gateway.model_config import store as store_mod
from app.gateway.routers import admin_model_config
from deerflow.config.app_config import AppConfig, reset_app_config, set_app_config
from deerflow.config.model_config import ModelConfig
from deerflow.config.sandbox_config import SandboxConfig
from deerflow.persistence.engine import close_engine, get_session_factory, init_engine
from deerflow.persistence.model_channel.model import CapabilityBindingRow, ModelChannelCredentialRow, ModelChannelRow, ModelRegistryMetaRow
from deerflow.persistence.model_pricing.model import ModelPricingRow

ADMIN_ID = "33333333-3333-3333-3333-333333333333"
OTHER_ADMIN_ID = "44444444-4444-4444-4444-444444444444"
USER_ID = "11111111-1111-1111-1111-111111111111"
CSRF_TOKEN = "test-csrf-token"
BASE_URL = "https://gw.example.test/v1"
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

pytestmark = pytest.mark.anyio


@pytest.fixture()
async def db(tmp_path):
    await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path / 'admin_model_config.db'}", sqlite_dir=str(tmp_path))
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
def master_key(monkeypatch: pytest.MonkeyPatch) -> str:
    key = pysecrets.token_hex(32)
    monkeypatch.setenv("CREDENTIAL_ENCRYPTION_KEY", key)
    return key


@pytest.fixture()
def upstream(monkeypatch: pytest.MonkeyPatch) -> _Upstream:
    stub = _Upstream()
    monkeypatch.setattr(probe_mod, "_transport", httpx.MockTransport(stub))
    return stub


def _client(*, user_id: str = ADMIN_ID, system_role: str = "admin", config: AppConfig | None = None, csrf: str | None = CSRF_TOKEN, extra_router: Any = None) -> TestClient:
    def factory() -> User:
        return User(email=f"{user_id}@example.com", password_hash="x", system_role=system_role, id=user_id)

    app = make_authed_test_app(user_factory=factory)
    app.add_middleware(CSRFMiddleware)
    # 停用守卫在请求期读 AppConfig；测试环境没有 config.yaml，统一注入一份
    app.dependency_overrides[deps.get_config] = lambda: config if config is not None else _config()
    app.include_router(admin_model_config.router)
    if extra_router is not None:
        app.include_router(extra_router)
    client = TestClient(app)
    if csrf:
        client.cookies.set(CSRF_COOKIE_NAME, csrf)
        client.headers[CSRF_HEADER_NAME] = csrf
    return client


def _config(**extra) -> AppConfig:
    return AppConfig(sandbox=SandboxConfig(use="local"), models=[ModelConfig(name="m-a", use="u", model="up-a", modes=["flash"]), ModelConfig(name="m-b", use="u", model="up-b")], **extra)


async def _rows(model) -> list:
    async with get_session_factory()() as session:
        return list((await session.execute(sa.select(model))).scalars().all())


async def _dump_db() -> str:
    """整库字符串化——用来断言密钥值没有落到任何一列。"""
    chunks: list[str] = []
    async with get_session_factory()() as session:
        tables = [name for (name,) in (await session.execute(sa.text("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"))).all()]
        for table in tables:
            rows = (await session.execute(sa.text(f'SELECT * FROM "{table}"'))).all()
            chunks.append(f"{table}: {rows!r}")
    return "\n".join(chunks)


def _channel(client: TestClient, name: str = "360", **extra: Any) -> dict:
    body = {"name": name, "protocol_family": "openai_chat", "base_url": BASE_URL, "auth_style": "bearer", **extra}
    response = client.post("/api/admin/model-channels", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _binding(client: TestClient, channel_id: str, name: str = "m-a", model: str | None = None, **extra: Any) -> dict:
    body = {"channel_id": channel_id, "capability": "llm", "name": name, "upstream_model": model or f"up-{name}", **extra}
    response = client.post("/api/admin/capability-bindings", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _env_credential(client: TestClient, channel_id: str, env_var: str = "PROBE_TEST_KEY", **extra: Any) -> dict:
    response = client.post(f"/api/admin/model-channels/{channel_id}/credentials", json={"source": "env", "env_var": env_var, **extra})
    assert response.status_code == 201, response.text
    return response.json()


def _audit(client: TestClient, **params: Any) -> list[dict]:
    response = client.get("/api/admin/model-config/audit", params=params)
    assert response.status_code == 200, response.text
    return response.json()["items"]


class _Upstream:
    """``httpx.MockTransport`` 的处理器：记录请求，按路径回固定的响应。"""

    def __init__(self, *, status: int = 200, body: Any = None, echo_auth: bool = False) -> None:
        self.status = status
        self.body = body
        self.echo_auth = echo_auth
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.echo_auth:
            return httpx.Response(self.status, json={"error": f"bad key: {request.headers.get('authorization')}"})
        if request.url.path.endswith("/models"):
            return httpx.Response(self.status, json=self.body if self.body is not None else {"object": "list", "data": [{"id": "up-a"}]})
        return httpx.Response(self.status, json=self.body if self.body is not None else {"choices": [{"message": {"content": "好"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11}})


def _assert_redacted(response: httpx.Response, *must_not_contain: str) -> None:
    """422 只回 type / loc / msg；且不含任何提交上来的值。"""
    assert response.status_code == 422, response.text
    for entry in response.json()["detail"]:
        assert set(entry) <= {"type", "loc", "msg"}, entry
    for value in must_not_contain:
        assert value not in response.text, f"响应回显了 {value!r}"


# ---------------------------------------------------------------------------
# 管理员闸门
# ---------------------------------------------------------------------------


def _routes() -> list[tuple[str, str]]:
    return [(method, route.path) for route in admin_model_config.router.routes for method in route.methods]  # type: ignore[attr-defined]


def _fill(path: str) -> str:
    return path.replace("{channel_id}", "c1").replace("{credential_id}", "k1").replace("{binding_id}", "b1")


def test_router_declares_admin_dependency_and_redacted_route_class() -> None:
    assert any(dependency.dependency is require_admin for dependency in admin_model_config.router.dependencies)
    assert issubclass(admin_model_config.router.route_class, RedactedValidationRoute)
    assert {method for method, _ in _routes()} <= {"GET", *WRITE_METHODS}, "不含凭据的读接口，不提供 PUT 式全量替换"


@pytest.mark.parametrize(("method", "path"), [(method, path) for method, path in _routes() if method in WRITE_METHODS])
async def test_every_write_route_requires_csrf_token(db, method: str, path: str) -> None:
    with _client(csrf=None) as client:
        response = client.request(method, path, json={})
    assert response.status_code == 403, response.text
    assert "CSRF" in response.json()["detail"]


@pytest.mark.parametrize(("method", "path"), _routes())
async def test_regular_user_is_refused_on_every_route(db, method: str, path: str) -> None:
    """管理员闸门是 router 级依赖：逐条路由确认非管理员拿不到（体内 check 会漏掉将来的新端点）。"""
    with _client(user_id=USER_ID, system_role="user") as client:
        response = client.request(method, _fill(path), json={})
    assert response.status_code == 403, (method, path, response.text)


async def test_refused_write_stores_nothing(db) -> None:
    with _client(user_id=USER_ID, system_role="user") as client:
        client.post("/api/admin/model-channels", json={"name": "x", "protocol_family": "openai_chat"})
    assert await _rows(ModelRegistryMetaRow) == []


# ---------------------------------------------------------------------------
# 渠道
# ---------------------------------------------------------------------------


async def test_channel_create_list_get_patch_disable(db) -> None:
    with _client() as client:
        channel = _channel(client, preset="qihu")
        assert channel["version"] == 1 and channel["enabled"] is True and channel["credentials"] == []
        assert channel["preset"] == "qihu" and channel["base_url"] == BASE_URL
        assert "secret_enc" not in channel

        listed = client.get("/api/admin/model-channels").json()
        assert [item["id"] for item in listed["channels"]] == [channel["id"]]
        assert listed["registry_version"] == 1

        assert client.get(f"/api/admin/model-channels/{channel['id']}").json()["name"] == "360"
        patched = client.patch(f"/api/admin/model-channels/{channel['id']}", json={"version": 1, "sort_order": 5, "base_url": None})
        assert patched.status_code == 200, patched.text
        assert patched.json()["sort_order"] == 5 and patched.json()["base_url"] is None, "显式 null = 清空端点"
        assert patched.json()["version"] == 2

        stale = client.patch(f"/api/admin/model-channels/{channel['id']}", json={"version": 1, "sort_order": 6})
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "version_conflict"
        assert stale.json()["detail"]["details"]["current_version"] == 2

        disabled = client.delete(f"/api/admin/model-channels/{channel['id']}", params={"version": 2})
        assert disabled.status_code == 200 and disabled.json()["enabled"] is False, "不提供硬删：DELETE 即停用"
        assert [item["id"] for item in client.get("/api/admin/model-channels").json()["channels"]] == [channel["id"]]


async def test_channel_delete_requires_version(db) -> None:
    with _client() as client:
        channel = _channel(client)
        response = client.delete(f"/api/admin/model-channels/{channel['id']}")
        assert response.status_code == 422


async def test_channel_patch_explicit_null_is_422_not_500_or_silent_false(db) -> None:
    """PATCH 里显式 null ≠ 未传：sort_order 收到 null 不能 500，enabled 收到 null 不能被当成 false 静默停用。"""
    with _client() as client:
        channel = _channel(client)
        sort_order = client.patch(f"/api/admin/model-channels/{channel['id']}", json={"version": 1, "sort_order": None})
        assert sort_order.status_code == 422, sort_order.text
        enabled = client.patch(f"/api/admin/model-channels/{channel['id']}", json={"version": 1, "enabled": None})
        _assert_redacted(enabled)
        fresh = client.get(f"/api/admin/model-channels/{channel['id']}").json()
        assert (fresh["enabled"], fresh["sort_order"], fresh["version"]) == (True, 0, 1), "被拒的请求不能留下任何改动"

        # 未传 = 不改；可空字段的显式 null = 清空：两种语义都还在
        kept = client.patch(f"/api/admin/model-channels/{channel['id']}", json={"version": 1, "sort_order": 5})
        assert kept.status_code == 200 and kept.json()["sort_order"] == 5 and kept.json()["base_url"] == BASE_URL
        cleared = client.patch(f"/api/admin/model-channels/{channel['id']}", json={"version": 2, "base_url": None, "preset": None})
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["base_url"] is None and cleared.json()["preset"] is None


async def test_binding_patch_explicit_null_is_422_not_silent_disable(db) -> None:
    """绑定的 enabled / visible_to_users 收到显式 null：422，不能 bool(None)=False 把绑定静默停用 + 下架。"""
    with _client() as client:
        channel = _channel(client)
        _binding(client, channel["id"], "m-a")  # 占住系统默认，m-b 才能被停用
        other = _binding(client, channel["id"], "m-b")
        shown = client.patch(f"/api/admin/capability-bindings/{other['id']}", json={"version": other["version"], "visible_to_users": True})
        assert shown.status_code == 200 and shown.json()["visible_to_users"] is True

        response = client.patch(f"/api/admin/capability-bindings/{other['id']}", json={"version": shown.json()["version"], "enabled": None, "visible_to_users": None})
        _assert_redacted(response)
        fresh = client.get(f"/api/admin/capability-bindings/{other['id']}").json()
        assert fresh["enabled"] is True and fresh["visible_to_users"] is True


async def test_channel_validation_surfaces_as_422_or_409_with_code(db) -> None:
    with _client() as client:
        _channel(client)
        dup = client.post("/api/admin/model-channels", json={"name": "360", "protocol_family": "openai_chat"})
        assert dup.status_code == 409 and dup.json()["detail"]["code"] == "name_taken"

        unknown = client.post("/api/admin/model-channels", json={"name": "x", "protocol_family": "openai_chat", "totally_unknown": "y"})
        _assert_redacted(unknown)
        missing = client.get("/api/admin/model-channels/nope")
        assert missing.status_code == 404 and missing.json()["detail"]["code"] == "channel_not_found"


async def test_secret_in_channel_config_is_rejected_and_never_echoed(db) -> None:
    secret = "fake-" + pysecrets.token_hex(8)
    with _client() as client:
        response = client.post("/api/admin/model-channels", json={"name": "x", "protocol_family": "openai_chat", "extra_json": {"api_key": secret}})
    assert response.status_code == 422 and response.json()["detail"]["code"] == "secret_field_not_allowed"
    assert secret not in response.text


async def test_channel_writes_are_audited_with_actor(db) -> None:
    with _client() as client:
        channel = _channel(client)
        client.patch(f"/api/admin/model-channels/{channel['id']}", json={"version": 1, "sort_order": 5})
    actions = [(item["action"], item["actor"], item["object_id"]) for item in _audit(client, channel_id=channel["id"])]
    assert actions == [("channel.update", ADMIN_ID, channel["id"]), ("channel.create", ADMIN_ID, channel["id"])], "按时间倒序"
    changes = _audit(client, channel_id=channel["id"])[0]["changes"]
    assert changes == {"sort_order": [0, 5]}, "只记业务字段的变化，不记 version / updated_at 这类簿记列"


# ---------------------------------------------------------------------------
# 凭据
# ---------------------------------------------------------------------------


async def test_env_credential_view_carries_name_and_last4_only(db, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROBE_TEST_KEY", "fake-" + pysecrets.token_hex(8))
    with _client() as client:
        channel = _channel(client)
        cred = _env_credential(client, channel["id"])
        assert cred["source"] == "env" and cred["env_var"] == "PROBE_TEST_KEY" and cred["active"] is True
        assert set(cred) == {"id", "label", "source", "env_var", "secret_last4", "active", "version", "created_at", "updated_at", "updated_by"}, "读视图不设 secret_enc 这个键"
        assert "secret_enc" not in client.get(f"/api/admin/model-channels/{channel['id']}").text


async def test_encrypted_credential_never_returns_or_stores_plaintext(db, master_key: str) -> None:
    secret = "fake-" + pysecrets.token_hex(12)
    with _client() as client:
        channel = _channel(client)
        cred = client.post(
            f"/api/admin/model-channels/{channel['id']}/credentials",
            json={"source": "encrypted", "secret": secret, "label": "生产"},
        )
        assert cred.status_code == 201, cred.text
        assert cred.json()["source"] == "encrypted" and cred.json()["secret_last4"] == secret[-4:] and cred.json()["env_var"] is None
        shown = client.get(f"/api/admin/model-channels/{channel['id']}").text
        assert secret not in shown and "secret_enc" not in shown
    assert secret not in await _dump_db(), "库里只能有 AES-GCM 密文"
    stored = await _rows(ModelChannelCredentialRow)
    assert stored[0].secret_enc and secret not in stored[0].secret_enc


async def test_encrypted_credential_requires_master_key(db, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CREDENTIAL_ENCRYPTION_KEY", raising=False)
    with _client() as client:
        channel = _channel(client)
        response = client.post(f"/api/admin/model-channels/{channel['id']}/credentials", json={"source": "encrypted", "secret": "fake-nokey"})
        forms = client.get("/api/admin/model-config/forms").json()
    assert response.status_code == 422 and response.json()["detail"]["code"] == "master_key_missing"
    assert forms["master_key_configured"] is False


async def test_credential_rotation_deactivates_previous_and_is_audited(db) -> None:
    with _client() as client:
        channel = _channel(client)
        first = _env_credential(client, channel["id"], "OLD_KEY", label="旧")
        second = _env_credential(client, channel["id"], "NEW_KEY", label="新")
        creds = {item["id"]: item for item in client.get(f"/api/admin/model-channels/{channel['id']}").json()["credentials"]}
        assert creds[first["id"]]["active"] is False and creds[second["id"]]["active"] is True
        renamed = client.patch(f"/api/admin/model-channels/{channel['id']}/credentials/{first['id']}", json={"version": creds[first["id"]]["version"], "label": "已轮换"})
        assert renamed.json()["label"] == "已轮换"
        assert client.delete(f"/api/admin/model-channels/{channel['id']}/credentials/{first['id']}", params={"version": creds[first["id"]]["version"]}).status_code == 409, "改名后 version 已抬，旧版本删不掉"
        assert client.delete(f"/api/admin/model-channels/{channel['id']}/credentials/{first['id']}", params={"version": renamed.json()["version"]}).status_code == 204
        assert [item["id"] for item in client.get(f"/api/admin/model-channels/{channel['id']}").json()["credentials"]] == [second["id"]]
    actions = sorted(item["action"] for item in _audit(client, channel_id=channel["id"]))
    assert actions == ["channel.create", "credential.create", "credential.delete", "credential.rotate", "credential.update"], "轮换本身是一行 credential.rotate"


async def test_credential_endpoints_are_scoped_to_their_channel(db) -> None:
    """凭据端点是 `/model-channels/{渠道}/credentials/{凭据}`：凭据不属于路径上的渠道时 404，不能跨渠道操作。"""
    with _client() as client:
        mine, other = _channel(client, "mine"), _channel(client, "other")
        cred = _env_credential(client, mine["id"])
        stranger = f"/api/admin/model-channels/{other['id']}/credentials/{cred['id']}"
        assert client.patch(stranger, json={"version": cred["version"], "label": "改名"}).status_code == 404
        assert client.delete(stranger, params={"version": cred["version"]}).status_code == 404
        shown = client.get(f"/api/admin/model-channels/{mine['id']}").json()["credentials"]
        assert [item["id"] for item in shown] == [cred["id"]] and shown[0]["label"] == cred["label"], "被拒的请求不落任何改动"


async def test_credential_delete_requires_the_current_version(db) -> None:
    """删除凭据也受乐观锁约束：不带 version 422，版本不符 409，带着读取时的 version 才删得掉。"""
    with _client() as client:
        channel = _channel(client)
        cred = _env_credential(client, channel["id"])
        path = f"/api/admin/model-channels/{channel['id']}/credentials/{cred['id']}"
        assert client.delete(path).status_code == 422
        assert client.delete(path, params={"version": cred["version"] + 1}).status_code == 409
        assert len(client.get(f"/api/admin/model-channels/{channel['id']}").json()["credentials"]) == 1
        assert client.delete(path, params={"version": cred["version"]}).status_code == 204
        assert client.get(f"/api/admin/model-channels/{channel['id']}").json()["credentials"] == []


async def test_probe_excerpt_is_scrubbed_before_it_is_truncated(db, monkeypatch: pytest.MonkeyPatch) -> None:
    """先脱敏再截断：上游回显的密钥恰好跨在截断点上时，剩下的半截也不能进审计 / 响应。"""
    secret = "fake-" + pysecrets.token_hex(12)
    monkeypatch.setenv("PROBE_TEST_KEY", secret)
    # raw 鉴权下回显的密钥前面没有 Bearer，token 形态的正则兜不住；正文凑到截断点落在密钥开头之后 12 个字符处
    padding = "x" * (probe_mod._EXCERPT - len('{"error": "') - 13)
    monkeypatch.setattr(probe_mod, "_transport", httpx.MockTransport(_Upstream(status=401, body={"error": f"{padding} {secret}"})))
    with _client() as client:
        channel = _channel(client, auth_style="raw")
        _env_credential(client, channel["id"])
        binding = _binding(client, channel["id"], "m-a", "up-a")
        response = client.post(f"/api/admin/capability-bindings/{binding['id']}/probe")
        assert response.status_code == 200 and response.json()["ok"] is False
        assert secret[:12] not in response.text, "截断点落在密钥中间时不能漏出前半截"
        assert secret[:12] not in client.get(f"/api/admin/capability-bindings/{binding['id']}").text
    audit = _audit(client, channel_id=channel["id"])[0]
    assert audit["http_status"] == 401 and secret[:12] not in repr(audit)
    assert secret not in await _dump_db()


async def test_validation_error_never_echoes_submitted_secret(db) -> None:
    """凭据路由的 422 只回 type / loc / msg：body 不是对象时默认 422 会把整个 body（含密钥）回显。"""
    secret = "fake-" + pysecrets.token_hex(12)
    with _client() as client:
        channel = _channel(client)
        as_array = client.post(f"/api/admin/model-channels/{channel['id']}/credentials", json=[{"source": "encrypted", "secret": secret}])
        _assert_redacted(as_array, secret)
        business = client.post(f"/api/admin/model-channels/{channel['id']}/credentials", json={"source": "encrypted", "secret": secret, "env_var": "X"})
        assert business.status_code == 422 and business.json()["detail"]["code"] == "encrypted_credential_has_env"
        assert secret not in business.text


async def test_audit_rows_never_contain_secret_or_ciphertext(db, master_key: str) -> None:
    secret = "fake-" + pysecrets.token_hex(12)
    with _client() as client:
        channel = _channel(client)
        client.post(f"/api/admin/model-channels/{channel['id']}/credentials", json={"source": "encrypted", "secret": secret})
        client.post(f"/api/admin/model-channels/{channel['id']}/credentials", json={"source": "encrypted", "secret": "fake-" + pysecrets.token_hex(12)})
    stored = await _rows(ModelChannelCredentialRow)
    audit_text = repr(_audit(client))
    assert secret not in audit_text
    for row in stored:
        assert row.secret_enc not in audit_text
    masked = [item["changes"] for item in _audit(client) if item["action"].startswith("credential")]
    assert all("secret_enc" not in change for change in masked)
    assert any(change.get("secret_last4") == [None, "****" + secret[-4:]] for change in masked), "审计只记掩码 + 末四位"


async def test_logs_never_contain_secret_or_ciphertext(db, master_key: str, upstream: _Upstream, caplog: pytest.LogCaptureFixture) -> None:
    """凭据新增 / 轮换 / 改名 / 删除与探针全流程里，应用日志（INFO 及以上）不出现明文或密文。

    边界：DEBUG 级的 SQL echo 会打印绑定参数（密文）——那是 SQLAlchemy / aiosqlite 的框架行为，
    对所有表一视同仁，不属于应用日志；本断言钉的是 INFO 及以上。
    """
    secret = "fake-" + pysecrets.token_hex(12)
    with caplog.at_level("INFO"):
        with _client() as client:
            channel = _channel(client)
            first = client.post(f"/api/admin/model-channels/{channel['id']}/credentials", json={"source": "encrypted", "secret": secret}).json()
            client.post(f"/api/admin/model-channels/{channel['id']}/credentials", json={"source": "encrypted", "secret": "fake-" + pysecrets.token_hex(12)})
            assert client.post(f"/api/admin/model-channels/{channel['id']}/probe").status_code == 200
            client.patch(f"/api/admin/model-channels/{channel['id']}/credentials/{first['id']}", json={"version": first["version"], "label": "改名"})
            client.delete(f"/api/admin/model-channels/{channel['id']}/credentials/{first['id']}", params={"version": first["version"]})
    assert any(record.name == "app.gateway.routers.admin_model_config" for record in caplog.records), "探针留一行应用日志"
    dumped = "\n".join(f"{record.name}: {record.getMessage()}" for record in caplog.records)
    assert secret not in dumped
    for row in await _rows(ModelChannelCredentialRow):
        assert row.secret_enc not in dumped


# ---------------------------------------------------------------------------
# 绑定
# ---------------------------------------------------------------------------


async def test_binding_create_list_filter_get(db) -> None:
    with _client() as client:
        channel = _channel(client)
        first = _binding(client, channel["id"], "m-a")
        second = _binding(client, channel["id"], "m-b")
        assert first["priority"] == 1 and second["priority"] == 2, "优先级不填则能力内顺延"
        assert first["channel_name"] == "360" and first["restart_required"] is False and first["unpriced"] is True
        assert client.get("/api/admin/capability-bindings").json()["bindings"][0]["id"] == first["id"]
        assert [item["id"] for item in client.get("/api/admin/capability-bindings", params={"capability": "tts"}).json()["bindings"]] == []
        assert client.get("/api/admin/capability-bindings", params={"capability": "nope"}).status_code == 422
        assert client.get(f"/api/admin/capability-bindings/{second['id']}").json()["name"] == "m-b"


async def test_two_admins_saving_concurrently_second_gets_409(db) -> None:
    with _client() as reader:
        binding = _binding(reader, _channel(reader)["id"], "m-a")
        stale_version = binding["version"]
    with _client() as admin_a, _client(user_id=OTHER_ADMIN_ID) as admin_b:
        first = admin_a.patch(f"/api/admin/capability-bindings/{binding['id']}", json={"version": stale_version, "params": {"max_tokens": 10}})
        second = admin_b.patch(f"/api/admin/capability-bindings/{binding['id']}", json={"version": stale_version, "params": {"max_tokens": 20}})
    assert first.status_code == 200
    assert second.status_code == 409 and second.json()["detail"]["code"] == "version_conflict"
    with _client() as client:
        assert client.get(f"/api/admin/capability-bindings/{binding['id']}").json()["params"] == {"max_tokens": 10}, "后到的写入不落库"


async def test_disabling_referenced_model_is_rejected_with_reference_points(db) -> None:
    config = _config(mode_defaults={"flash": "m-a"}, summarization={"model_name": "m-a"})
    with _client(config=config) as client:
        channel = _channel(client)
        _binding(client, channel["id"], "sys", "up-sys")  # 占掉系统默认位：默认绑定本来就不允许停用
        binding = _binding(client, channel["id"], "m-a")
        response = client.patch(f"/api/admin/capability-bindings/{binding['id']}", json={"version": binding["version"], "enabled": False})
        assert response.status_code == 422 and response.json()["detail"]["code"] == "model_referenced"
        assert {ref["field"] for ref in response.json()["detail"]["details"]["references"]} == {"mode_defaults.flash", "summarization.model_name"}
        assert "summarization.model_name" in response.json()["detail"]["message"]
        assert client.get(f"/api/admin/capability-bindings/{binding['id']}").json()["enabled"] is True


async def test_priority_patch_points_to_reorder(db) -> None:
    with _client() as client:
        binding = _binding(client, _channel(client)["id"], "m-a")
        response = client.patch(f"/api/admin/capability-bindings/{binding['id']}", json={"version": 1, "priority": 5})
        assert response.status_code == 422 and response.json()["detail"]["code"] == "use_reorder"


async def test_reorder_holds_under_the_unique_priority_constraint(db) -> None:
    with _client() as client:
        channel = _channel(client)
        ids = [_binding(client, channel["id"], name)["id"] for name in ("m-a", "m-b", "m-c")]
        done = client.post("/api/admin/capability-bindings/reorder", json={"capability": "llm", "ordered_ids": list(reversed(ids))})
        assert done.status_code == 200, done.text
        assert [(item["id"], item["priority"]) for item in done.json()["bindings"]] == list(zip(reversed(ids), (1, 2, 3)))
        assert [item["id"] for item in client.get("/api/admin/capability-bindings").json()["bindings"]] == list(reversed(ids))

        mismatch = client.post("/api/admin/capability-bindings/reorder", json={"capability": "llm", "ordered_ids": ids[:2]})
        assert mismatch.status_code == 422 and mismatch.json()["detail"]["code"] == "reorder_set_mismatch"
        assert [item["id"] for item in client.get("/api/admin/capability-bindings").json()["bindings"]] == list(reversed(ids)), "被拒的重排不动现有序"


async def test_system_default_cannot_be_disabled_or_deleted(db) -> None:
    with _client(config=_config()) as client:
        channel = _channel(client)
        default = _binding(client, channel["id"], "m-a")
        other = _binding(client, channel["id"], "m-b")
        assert default["is_system_default"] is True, "首条启用的对话模型绑定自动成为系统默认"
        assert other["is_system_default"] is False
        for response in (client.delete(f"/api/admin/capability-bindings/{default['id']}", params={"version": 1}), client.patch(f"/api/admin/capability-bindings/{default['id']}", json={"version": 1, "enabled": False})):
            assert response.status_code == 422 and response.json()["detail"]["code"] == "system_default_required"
        switched = client.patch(f"/api/admin/capability-bindings/{other['id']}", json={"version": 1, "is_system_default": True})
        assert switched.json()["is_system_default"] is True
        assert client.get(f"/api/admin/capability-bindings/{default['id']}").json()["is_system_default"] is False
        off = client.delete(f"/api/admin/capability-bindings/{default['id']}", params={"version": switched.json()["version"]})
        assert off.status_code == 200 and off.json()["enabled"] is False, "换掉默认后原默认才可停用"


async def test_media_binding_is_flagged_restart_required(db) -> None:
    with _client() as client:
        ark = _channel(client, "ark", protocol_family="ark_async_task", preset="ark", auth_style="bearer")
        image = client.post(
            "/api/admin/capability-bindings",
            json={"channel_id": ark["id"], "capability": "image", "name": "方舟生图", "upstream_model": "doubao-seedream", "params": {"provider": "seedream"}},
        )
        assert image.status_code == 201, image.text
        assert image.json()["restart_required"] is True
        system_default = client.post(
            "/api/admin/capability-bindings",
            json={"channel_id": ark["id"], "capability": "image", "name": "二", "upstream_model": "x", "params": {"provider": "gpt-image-2"}, "is_system_default": True},
        )
        assert system_default.status_code == 422 and system_default.json()["detail"]["code"] == "system_default_not_allowed"


# ---------------------------------------------------------------------------
# 探针
# ---------------------------------------------------------------------------


async def test_connect_probe_marks_binding_and_writes_audit_only(db, monkeypatch: pytest.MonkeyPatch, upstream: _Upstream) -> None:
    monkeypatch.setenv("PROBE_TEST_KEY", "fake-" + pysecrets.token_hex(8))
    with _client() as client:
        channel = _channel(client)
        _env_credential(client, channel["id"])
        binding = _binding(client, channel["id"], "m-a", "up-a")
        response = client.post(f"/api/admin/capability-bindings/{binding['id']}/probe")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ok"] is True and body["probe_status"] == "pass" and body["http_status"] == 200 and body["tier"] == "connect"
        assert body["error"] is None and body["estimated_cost"] is None
        assert client.get(f"/api/admin/capability-bindings/{binding['id']}").json()["probe_status"] == "pass"
        audit = _audit(client, channel_id=channel["id"])[0]
        assert (audit["action"], audit["http_status"], audit["actor"], audit["endpoint"]) == ("probe", 200, ADMIN_ID, BASE_URL + "/models")
        assert audit["duration_ms"] is not None

    (request,) = upstream.requests
    assert request.method == "GET" and str(request.url) == BASE_URL + "/models"
    async with get_session_factory()() as session:
        ledger = (await session.execute(sa.text("SELECT COUNT(*) FROM external_api_calls"))).scalar_one()
    assert ledger == 0, "探针不打进成本账本"


@pytest.mark.parametrize(("auth_style", "extra", "expected"), [("bearer", None, "Bearer fake-abc"), ("raw", None, "fake-abc"), ("header", {"auth_header_name": "X-Api-Key"}, "fake-abc")])
async def test_probe_sends_credential_in_the_channels_auth_shape(db, monkeypatch: pytest.MonkeyPatch, upstream: _Upstream, auth_style: str, extra: dict | None, expected: str) -> None:
    monkeypatch.setenv("PROBE_TEST_KEY", "fake-abc")
    with _client() as client:
        channel = _channel(client, auth_style=auth_style, extra_json=extra)
        _env_credential(client, channel["id"])
        binding = _binding(client, channel["id"], "m-a", "up-a")
        assert client.post(f"/api/admin/capability-bindings/{binding['id']}/probe").status_code == 200
    (request,) = upstream.requests
    header = (extra or {}).get("auth_header_name", "Authorization")
    assert request.headers[header] == expected


async def test_failed_probe_records_status_without_leaking_secret(db, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "fake-" + pysecrets.token_hex(12)
    monkeypatch.setenv("PROBE_TEST_KEY", secret)
    monkeypatch.setattr(probe_mod, "_transport", httpx.MockTransport(_Upstream(status=401, echo_auth=True)))
    with _client() as client:
        channel = _channel(client)
        _env_credential(client, channel["id"])
        binding = _binding(client, channel["id"], "m-a", "up-a")
        response = client.post(f"/api/admin/capability-bindings/{binding['id']}/probe")
        assert response.status_code == 200 and response.json()["ok"] is False and response.json()["http_status"] == 401
        assert secret not in response.text, "上游回显了鉴权头，响应里也不能带出来"
        shown = client.get(f"/api/admin/capability-bindings/{binding['id']}")
        assert shown.json()["probe_status"] == "fail" and secret not in shown.text
    audit = _audit(client, channel_id=channel["id"])[0]
    assert secret not in repr(audit) and audit["http_status"] == 401
    assert secret not in await _dump_db()


async def test_probe_cooldown_rejects_second_call_within_ten_seconds(db, monkeypatch: pytest.MonkeyPatch, upstream: _Upstream) -> None:
    """冷却在进程内：两次请求各建各的 store，仍要被拦。"""
    monkeypatch.setenv("PROBE_TEST_KEY", "fake-abc")
    with _client() as client:
        channel = _channel(client)
        _env_credential(client, channel["id"])
        binding = _binding(client, channel["id"], "m-a", "up-a")
        assert client.post(f"/api/admin/capability-bindings/{binding['id']}/probe").status_code == 200
        again = client.post(f"/api/admin/capability-bindings/{binding['id']}/probe")
    assert again.status_code == 429 and again.json()["detail"]["code"] == "probe_cooldown"
    assert len(upstream.requests) == 1, "被冷却拦下的请求不打上游"


async def test_save_then_probe_then_enable_survives_the_probe_writing_its_result(db, monkeypatch: pytest.MonkeyPatch, upstream: _Upstream) -> None:
    """「保存后探活 → 通过才启用」是跨三个请求的流程：启用时用的是创建返回的 version。
    探活落结论若抬绑定版本戳，这条流程每一步都成功、合起来必然 409——探活通过的绑定反而永远停在停用。"""
    monkeypatch.setenv("PROBE_TEST_KEY", "fake-abc")
    with _client() as client:
        channel = _channel(client)
        _env_credential(client, channel["id"])
        created = client.post("/api/admin/capability-bindings", json={"channel_id": channel["id"], "capability": "llm", "name": "m-a", "upstream_model": "up-a", "enabled": False})
        assert created.status_code == 201, created.text
        created = created.json()
        assert created["enabled"] is False and created["probe_status"] == "unverified"

        probe = client.post(f"/api/admin/capability-bindings/{created['id']}/probe")
        assert probe.status_code == 200 and probe.json()["ok"] is True, probe.text

        enabled = client.patch(f"/api/admin/capability-bindings/{created['id']}", json={"version": created["version"], "enabled": True})
        assert enabled.status_code == 200, enabled.text
        assert (enabled.json()["enabled"], enabled.json()["probe_status"]) == (True, "pass"), "探活结论不能被启用这一步冲掉"
        assert enabled.json()["version"] == created["version"] + 1, "只有管理员的编辑抬版本戳"


async def test_channel_probe_records_a_channel_level_audit_row(db, monkeypatch: pytest.MonkeyPatch, upstream: _Upstream) -> None:
    monkeypatch.setenv("PROBE_TEST_KEY", "fake-abc")
    with _client() as client:
        channel = _channel(client)
        _env_credential(client, channel["id"])
        response = client.post(f"/api/admin/model-channels/{channel['id']}/probe")
        assert response.status_code == 200 and response.json()["ok"] is True and response.json()["binding_id"] is None
        audit = _audit(client, channel_id=channel["id"])[0]
    assert (audit["action"], audit["object_type"], audit["object_id"]) == ("probe", "channel", channel["id"])


async def test_probe_needs_a_credential_unless_the_channel_has_no_auth(db, monkeypatch: pytest.MonkeyPatch, upstream: _Upstream) -> None:
    monkeypatch.setenv("PROBE_TEST_KEY", "fake-abc")
    with _client() as client:
        channel = _channel(client)
        binding = _binding(client, channel["id"], "m-a", "up-a")
        response = client.post(f"/api/admin/capability-bindings/{binding['id']}/probe")
        assert response.status_code == 422 and response.json()["detail"]["code"] == "credential_missing"

        _env_credential(client, channel["id"])
        assert client.post(f"/api/admin/capability-bindings/{binding['id']}/probe").status_code == 200, "补了凭据就能探"

        open_channel = _channel(client, "open-gw", auth_style="none")
        open_binding = _binding(client, open_channel["id"], "m-b", "up-b")
        assert client.post(f"/api/admin/capability-bindings/{open_binding['id']}/probe").status_code == 200, "auth_style=none 的渠道不需要凭据"
    (_, request) = upstream.requests
    assert "authorization" not in request.headers, "auth_style=none 的渠道不带鉴权头"


async def test_probe_on_a_channel_without_an_endpoint_is_an_input_error_not_a_failed_probe(db, monkeypatch: pytest.MonkeyPatch, upstream: _Upstream) -> None:
    """渠道与绑定都没填 base_url：要回 422 让管理员去改，不能记成一次「探活未通过」还占掉冷却。"""
    monkeypatch.setenv("PROBE_TEST_KEY", "fake-abc")
    with _client() as client:
        channel = _channel(client, base_url=None)
        _env_credential(client, channel["id"])
        binding = _binding(client, channel["id"], "m-a", "up-a")
        response = client.post(f"/api/admin/capability-bindings/{binding['id']}/probe")
        assert response.status_code == 422 and response.json()["detail"]["code"] == "missing_base_url", response.text
        assert client.get(f"/api/admin/capability-bindings/{binding['id']}").json()["probe_status"] == "unverified", "输入错误不落探活结论"

        fixed = client.patch(f"/api/admin/model-channels/{channel['id']}", json={"version": channel["version"], "base_url": BASE_URL})
        assert fixed.status_code == 200, fixed.text
        assert client.post(f"/api/admin/capability-bindings/{binding['id']}/probe").status_code == 200, "被拒的请求不占冷却额度：补上端点立刻能探"
    assert len(upstream.requests) == 1, "被拒的请求没打上游"


async def test_probe_on_a_family_without_a_prober_is_explicit(db) -> None:
    """批次 1a 只接了 openai_chat 的探针：其余协议族显式说不支持，不假装探过。"""
    with _client() as client:
        channel = _channel(client, "DuckDuckGo", protocol_family="ddg_search", preset="ddg", auth_style="none", base_url=None)
        binding = client.post("/api/admin/capability-bindings", json={"channel_id": channel["id"], "capability": "search", "name": "DDG", "upstream_model": "ddg"})
        assert binding.status_code == 201, binding.text
        response = client.post(f"/api/admin/capability-bindings/{binding.json()['id']}/probe")
    assert response.status_code == 422 and response.json()["detail"]["code"] == "probe_unsupported"


async def test_generate_probe_sends_minimal_completion_and_estimates_cost(db, monkeypatch: pytest.MonkeyPatch, upstream: _Upstream) -> None:
    monkeypatch.setenv("PROBE_TEST_KEY", "fake-abc")
    async with get_session_factory()() as session:
        session.add(ModelPricingRow(model_name="m-a", currency="CNY", input_per_million=1000.0, output_per_million=2000.0))
        await session.commit()
    with _client() as client:
        channel = _channel(client)
        _env_credential(client, channel["id"])
        binding = _binding(client, channel["id"], "m-a", "up-a")
        response = client.post(f"/api/admin/capability-bindings/{binding['id']}/probe", params={"tier": "generate"})
        assert response.status_code == 200, response.text
        assert response.json()["tier"] == "generate" and response.json()["ok"] is True
        assert response.json()["estimated_cost"] == pytest.approx(0.012), "10 输入 × 1000/M + 1 输出 × 2000/M，与控制台同一公式"
        assert response.json()["estimated_cost_currency"] == "CNY"
        assert _audit(client, channel_id=channel["id"])[0]["estimated_cost"] == pytest.approx(0.012)

    (request,) = upstream.requests
    sent = json.loads(request.content)
    assert str(request.url) == BASE_URL + "/chat/completions"
    assert sent["model"] == "up-a" and sent["max_tokens"] == 1 and len(sent["messages"]) == 1 and "stream" not in sent


async def test_generate_probe_reports_the_currency_of_the_fallback_price(db, monkeypatch: pytest.MonkeyPatch, upstream: _Upstream) -> None:
    """绑定没进 ``model_pricing`` 表时用绑定参数里的兜底价：币种跟着那份兜底价走，界面才格式化得对。"""
    monkeypatch.setenv("PROBE_TEST_KEY", "fake-abc")
    with _client() as client:
        channel = _channel(client)
        _env_credential(client, channel["id"])
        binding = _binding(client, channel["id"], "m-b", "up-b", params={"pricing": {"input_per_million": 1000.0, "output_per_million": 2000.0, "currency": "USD"}})
        response = client.post(f"/api/admin/capability-bindings/{binding['id']}/probe", params={"tier": "generate"})
    assert response.status_code == 200, response.text
    assert response.json()["estimated_cost"] == pytest.approx(0.012)
    assert response.json()["estimated_cost_currency"] == "USD"


# ---------------------------------------------------------------------------
# 元信息
# ---------------------------------------------------------------------------


async def test_forms_export_schema_and_enums(db, master_key: str) -> None:
    with _client() as client:
        forms = client.get("/api/admin/model-config/forms").json()
    assert forms["master_key_configured"] is True
    assert [item["name"] for item in forms["capabilities"]] == ["llm", "image", "video", "tts", "asr", "ocr", "search", "fetch"]
    llm = next(item for item in forms["combos"] if item["capability"] == "llm")
    assert llm["params_schema"]["type"] == "object" and "modes" in llm["params_schema"]["properties"]
    assert forms["skill_export_env_names"] == ["QIHU_API_KEY", "VOLCENGINE_VOICE_ACCESS_KEY", "ASR_360_API_KEY"]
    by_family = {item["name"]: item["capabilities"] for item in forms["protocol_families"]}
    assert by_family["sse_tts"] == ["tts"] and by_family["json_search"] == ["search"] and by_family["openai_chat"] == ["llm"]
    assert by_family["multipart_ocr"] == ["ocr"], "DeepSeek 文档识别接上了 adapter：这个协议族可建了"
    assert by_family["ws_asr"] == ["asr"], "批次 4 接上了豆包实时识别：能力表里声明的协议族现在都可建"
    assert all(family["capabilities"] for family in forms["protocol_families"]), "没有「选得到却建不了」的协议族"


async def test_forms_export_the_families_whose_channels_can_be_probed(db, master_key: str) -> None:
    """渠道行的「探活」按钮按这个列表渲染：工具类协议族没有不出钱的只读端点，渠道级探活必然 422。"""
    with _client() as client:
        forms = client.get("/api/admin/model-config/forms").json()
    assert forms["channel_probe_families"] == ["openai_chat"]


async def test_forms_export_probe_families_and_provider_slots(db, master_key: str) -> None:
    """行级「测试」按钮按 ``probe_families`` 渲染；生图 / 生视频的槽位选择器按 ``provider_slots`` 渲染。"""
    from app.gateway.model_config import materialize, schemas
    from app.gateway.model_config.adapters import probing
    from app.gateway.video_gen.config import VideoGenConfig
    from app.gateway.video_gen.providers import registry

    with _client() as client:
        forms = client.get("/api/admin/model-config/forms").json()
    assert forms["probe_families"] == sorted({*probing.PROBED_FAMILIES, "openai_chat"})
    assert len(forms["probe_families"]) == 12, "对话 + 11 个工具类协议族"
    assert forms["channel_probe_families"] == ["openai_chat"], "渠道级探活口径不变"

    slots = forms["provider_slots"]
    assert [item["id"] for item in slots["image"]] == list(schemas.IMAGE_PROVIDER_SLOTS)
    assert [item["id"] for item in slots["video"]] == list(schemas.VIDEO_PROVIDER_SLOTS)
    labels = {"image": registry._IMAGE_PROVIDER_LABELS, "video": registry._VIDEO_PROVIDER_LABELS}
    vendors = {"ark_api_key": "ark", "qihu_api_key": "qihu", "dashscope_api_key": "dashscope"}
    for capability, items in slots.items():
        for item in items:
            credential, endpoint, model = materialize.SLOT_FIELDS[item["id"]]
            hardcoded = materialize._HARDCODED_MODELS.get(item["id"])
            editable = model is not None and hardcoded is None
            assert item["label"] == labels[capability][item["id"]]
            assert item["credential_field"] == credential
            assert item["vendor"] == vendors[credential]
            assert item["uses_endpoint"] is (endpoint is not None)
            assert item["model_editable"] is editable
            assert item["fixed_model"] == hardcoded
            assert item["default_model"] == (VideoGenConfig.model_fields[model].default if editable else None)
    by_id = {item["id"]: item for item in slots["image"]}
    assert by_id["dashscope"]["uses_endpoint"] is False and by_id["dashscope"]["model_editable"] is False
    for slot in ("gpt-image-2", "gpt-image-2.5-flare", "gpt-image-2.5-sunburst"):
        assert by_id[slot]["model_editable"] is False and by_id[slot]["fixed_model"]
    editable_items = [item for items in slots.values() for item in items if item["model_editable"]]
    assert len(editable_items) == 6 and all(item["default_model"] for item in editable_items)


async def test_registry_summary_reports_unpriced_and_source(db) -> None:
    with _client() as client:
        _binding(client, _channel(client)["id"], "m-a")
        summary = client.get("/api/admin/model-config/registry").json()
    assert summary["counts"] == {"channels": 1, "credentials": 0, "bindings": 1}
    assert [item["name"] for item in summary["unpriced_bindings"]] == ["m-a"]
    assert summary["registry_source"] == "yaml" and summary["seeded"] is False
    assert summary["probe_limits"] == {"cooldown_seconds": 10.0, "daily_limit": 50}


async def test_audit_list_filters_and_paginates(db) -> None:
    with _client() as client:
        first = _channel(client, "one")
        second = _channel(client, "two")
        assert len(_audit(client)) == 2
        assert [item["object_id"] for item in _audit(client, channel_id=second["id"])] == [second["id"]]
        assert len(_audit(client, limit=1)) == 1
        older = _audit(client, limit=1, offset=1)
        assert [item["object_id"] for item in older] == [first["id"]]
        assert client.get("/api/admin/model-config/audit", params={"object_id": first["id"]}).json()["total"] == 1


# ---------------------------------------------------------------------------
# 接线：router 挂载 + lifespan 首启 seed
# ---------------------------------------------------------------------------


def test_router_is_mounted_on_the_gateway_app() -> None:
    from app.gateway.app import create_app

    paths = {route.path for route in create_app().routes}
    assert {"/api/admin/model-channels", "/api/admin/capability-bindings", "/api/admin/model-config/registry"} <= paths


async def _noop_warm(*_args, **_kwargs) -> None:
    return None


async def test_lifespan_seeds_the_yaml_roster_on_first_boot(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """首启把 yaml 名册 seed 进库；再起一次不重复 seed（以库为准）。seed 失败不阻断启动。"""
    gateway_app = importlib.import_module("app.gateway.app")  # app.gateway.__init__ 把 FastAPI 实例 re-export 成 app，取模块要走 importlib
    from app.gateway.app import lifespan

    monkeypatch.setenv("PROBE_TEST_KEY", "fake-" + pysecrets.token_hex(8))
    config_file = tmp_path / "config.yaml"
    roster = [{"name": name, "use": "u", "model": f"up-{name}", "api_key": "$PROBE_TEST_KEY", "base_url": BASE_URL} for name in ("m-a", "m-b")]
    config_file.write_text(yaml.safe_dump({"models": roster}), encoding="utf-8")
    monkeypatch.setenv("DEER_FLOW_CONFIG_PATH", str(config_file))
    # 已加载的配置与原始 yaml 出自同一份名册（生产里是同一个文件），端点才会进渠道
    startup_config = AppConfig(
        sandbox=SandboxConfig(use="local"),
        models=[ModelConfig(name="m-a", use="u", model="up-a", base_url=BASE_URL), ModelConfig(name="m-b", use="u", model="up-b", base_url=BASE_URL)],
    )

    @asynccontextmanager
    async def runtime_with_db(_app, _startup_config):
        await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path / 'lifespan.db'}", sqlite_dir=str(tmp_path))
        try:
            yield
        finally:
            await close_engine()

    original_seed = gateway_app.seed_on_startup
    calls: list[Any] = []

    async def counting_seed(config):
        calls.append(config)
        await original_seed(config)

    monkeypatch.setattr(gateway_app, "seed_on_startup", counting_seed)
    monkeypatch.setattr(gateway_app, "langgraph_runtime", runtime_with_db)
    monkeypatch.setattr(gateway_app, "get_app_config", lambda: startup_config)
    monkeypatch.setattr(gateway_app, "get_gateway_config", lambda: __import__("unittest").mock.MagicMock(host="x", port=0))
    monkeypatch.setattr(gateway_app, "_warm_tiktoken_encoding_cache", _noop_warm)

    async with lifespan(FastAPI()):
        channels = {row.name: row for row in await _rows(ModelChannelRow)}
        bindings = {row.name: row for row in await _rows(CapabilityBindingRow)}
        assert set(channels) == {"gw.example.test"}, "同一把 key + 同一端点的模型共用一个渠道，渠道名取网关域名"
        assert bindings["m-a"].is_system_default is True and bindings["m-b"].is_system_default is False
        assert bindings["m-a"].priority == 1 and bindings["m-b"].priority == 2
        assert await _rows(ModelRegistryMetaRow), "seed 标记已打"

    async with lifespan(FastAPI()):
        channels = await _rows(ModelChannelRow)
        assert len(channels) == 1, "第二次启动不重复 seed"
    assert calls and calls[0] is startup_config


# ---------------------------------------------------------------------------
# 接线：名册时钟（批次 1b）——行为级
# ---------------------------------------------------------------------------


def _roster_config(tmp_path, monkeypatch: pytest.MonkeyPatch) -> tuple[AppConfig, list[dict[str, Any]]]:
    """一份两名模型的 yaml 名册：(已加载的配置, 原始条目)，二者出自同一份（生产里是同一个文件）。"""
    key_env = "PROBE_TEST_KEY"
    monkeypatch.setenv(key_env, "fake-" + pysecrets.token_hex(8))
    roster = [{"name": name, "use": "u", "model": f"up-{name}", "api_key": f"${key_env}", "base_url": BASE_URL} for name in ("m-a", "m-b")]
    config_file = tmp_path / "config.yaml"
    config_file.write_text(yaml.safe_dump({"models": roster}), encoding="utf-8")
    monkeypatch.setenv("DEER_FLOW_CONFIG_PATH", str(config_file))
    startup_config = AppConfig(sandbox=SandboxConfig(use="local"), models=[ModelConfig(name="m-a", use="u", model="up-a", base_url=BASE_URL), ModelConfig(name="m-b", use="u", model="up-b", base_url=BASE_URL)])
    return startup_config, roster


def _patch_lifespan(gateway_app, tmp_path, monkeypatch: pytest.MonkeyPatch, startup_config: AppConfig) -> None:
    """与首启 seed 那条用例同一套打桩：运行时只起一个临时库，配置恒返回 ``startup_config``。"""

    @asynccontextmanager
    async def runtime_with_db(_app, _startup_config):
        await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path / 'lifespan.db'}", sqlite_dir=str(tmp_path))
        try:
            yield
        finally:
            await close_engine()

    monkeypatch.setattr(gateway_app, "langgraph_runtime", runtime_with_db)
    monkeypatch.setattr(gateway_app, "get_app_config", lambda: startup_config)
    monkeypatch.setattr(gateway_app, "get_gateway_config", lambda: __import__("unittest").mock.MagicMock(host="x", port=0))
    monkeypatch.setattr(gateway_app, "_warm_tiktoken_encoding_cache", _noop_warm)
    monkeypatch.setattr(registry_clock, "POLL_SECONDS", 0.05)


async def _poll_models(client: httpx.AsyncClient, until, timeout: float = 3.0) -> dict[str, Any]:
    """有界轮询 ``/api/models``：条件满足或超时（返回最后一次的响应，用例随即失败）。"""
    deadline = time.monotonic() + timeout
    body: dict[str, Any] = {}
    while time.monotonic() < deadline:
        body = (await client.get("/api/models")).json()
        if until(body):
            return body
        await asyncio.sleep(0.02)
    return body


async def test_lifespan_serves_the_db_roster_on_the_first_request_and_polls_for_writes(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """lifespan 完成后**首个请求**即命中库名册（首发已 await，不依赖轮询时序）；写库后不发请求、不重启，
    轮询周期内 ``/api/models`` 可见新模型。"""
    gateway_app = importlib.import_module("app.gateway.app")
    from app.gateway.app import lifespan
    from app.gateway.routers.models import router as models_router

    startup_config, roster = _roster_config(tmp_path, monkeypatch)
    # 进 lifespan 之前先 seed、再加一条只在库里的模型：首个请求看得到它，就证明读的是库而不是 yaml
    await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path / 'lifespan.db'}", sqlite_dir=str(tmp_path))
    store = store_mod.ModelConfigStore(get_session_factory())
    await store.seed_if_needed(config=startup_config, raw_yaml={"models": roster})
    channel = (await store.list_channels())[0]
    await store.create_binding(channel_id=channel["id"], capability="llm", name="m-db", upstream_model="up-db")
    await close_engine()
    _patch_lifespan(gateway_app, tmp_path, monkeypatch, startup_config)
    set_app_config(startup_config)

    app = FastAPI()
    app.include_router(models_router)
    try:
        async with lifespan(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gateway.test") as client:
                first = (await client.get("/api/models")).json()
                assert first["registry_source"] == "db", "首发已 await：不带 degraded 标记"
                assert [item["name"] for item in first["models"]] == ["m-a", "m-b", "m-db"]

                await store_mod.ModelConfigStore(get_session_factory()).create_binding(channel_id=channel["id"], capability="llm", name="m-late", upstream_model="up-late")
                seen = await _poll_models(client, lambda body: "m-late" in [item["name"] for item in body["models"]])

                assert [item["name"] for item in seen["models"]] == ["m-a", "m-b", "m-db", "m-late"], "≤3s 内可见"
                assert seen["registry_source"] == "db"
        assert bootstrap.registry_source() == "yaml", "停机后 overlay 摘掉"
    finally:
        reset_app_config()


async def test_lifespan_survives_a_failed_first_snapshot_and_self_heals(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """首版快照构建失败：进程照常起、``/api/models`` 报 yaml-degraded 并服务 yaml 基线；恢复后下个周期自动清除。"""
    gateway_app = importlib.import_module("app.gateway.app")
    from app.gateway.app import lifespan
    from app.gateway.routers.models import router as models_router

    startup_config, _roster = _roster_config(tmp_path, monkeypatch)
    _patch_lifespan(gateway_app, tmp_path, monkeypatch, startup_config)
    real_build = registry_clock.build_registry_snapshot
    attempts = {"count": 0}

    async def flaky(*args, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise OSError("db down")
        return await real_build(*args, **kwargs)

    monkeypatch.setattr(registry_clock, "build_registry_snapshot", flaky)
    set_app_config(startup_config)

    app = FastAPI()
    app.include_router(models_router)
    try:
        async with lifespan(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gateway.test") as client:
                first = (await client.get("/api/models")).json()
                assert first["registry_source"] == "yaml-degraded"
                assert [item["name"] for item in first["models"]] == ["m-a", "m-b"], "降级期间服务 yaml 基线"

                healed = await _poll_models(client, lambda body: body["registry_source"] == "db")

                assert healed["registry_source"] == "db"
                assert registry_clock.registry_status()["registry_error"] is None
    finally:
        reset_app_config()


async def test_models_and_registry_endpoints_report_the_three_registry_sources(db, monkeypatch: pytest.MonkeyPatch) -> None:
    """``registry_source`` 三态经 HTTP 可断言；管理端的名册状态带构建失败原因、待重启与物化提醒。"""
    from app.gateway.model_config import registry_clock
    from app.gateway.routers.models import router as models_router

    config = _config()
    set_app_config(config)
    app = FastAPI()
    try:
        with _client(extra_router=models_router) as client:
            assert client.get("/api/models").json()["registry_source"] == "yaml", "时钟没起过：yaml，不是 degraded"
            summary = client.get("/api/admin/model-config/registry").json()
            assert summary["registry_source"] == "yaml" and summary["registry_error"] is None and summary["media_restart_pending"] is False and summary["materialize_warnings"] == []

        async def broken(*args, **kwargs):
            raise OSError("db down")

        monkeypatch.setattr(registry_clock, "build_registry_snapshot", broken)
        await registry_clock.start_registry_clock(app, config)
        with _client(extra_router=models_router) as client:
            assert client.get("/api/models").json()["registry_source"] == "yaml-degraded"
            assert client.get("/api/admin/model-config/registry").json()["registry_error_code"] == "build_failed"

        monkeypatch.setattr(registry_clock, "build_registry_snapshot", registry_clock.build_registry_snapshot)
        await registry_clock.stop_registry_clock(app)
        monkeypatch.setenv(registry_clock.REGISTRY_SOURCE_ENV, "yaml")
        await registry_clock.start_registry_clock(app, config)
        with _client(extra_router=models_router) as client:
            assert client.get("/api/models").json()["registry_source"] == "yaml", "部署方显式回滚：yaml，不带 degraded 标记"
    finally:
        await registry_clock.stop_registry_clock(app)
        reset_app_config()
