"""model-config 批次 2：工具类协议族的探活——用绑定自己的凭据发一次最小的真实调用。

计划「探针不打进成本账本」：探针**不写** ``external_api_calls``，写审计表一行 + 日志。这条不变式在对话协议族上
已有 HTTP 级用例（``test_admin_model_config_router.py``）；这里补的是搜索 / 抓取 / 语音识别 / 语音合成——
它们没有「不出钱的只读端点」，探活只有「真实调用」一档：

- ``generate``：走 adapter 本身，发一次最小的请求（搜索 1 条、抓取 example.com、识别 200 毫秒静音、合成 1 个字）；
- ``connect``：显式拒绝（``probe_unsupported``），不打上游——不拿「连通 / 鉴权（不出钱）」的名义发计费请求；
- 渠道级探活（不带绑定）：``tier_needs_binding``——没有绑定就不知道打哪个端点、用哪个上游模型；
- ``openspeech_tts`` 不登记：它包裹的火山客户端自己会写账本，探活不该在成本页留下一行。

上游 HTTP 全部走 ``httpx.MockTransport``，不打真实接口；测试里的密钥值都是现场生成的占位串。
"""

from __future__ import annotations

import asyncio
import base64
import json
import secrets as pysecrets
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from _router_auth_helpers import make_authed_test_app
from fastapi.testclient import TestClient
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response

from app.gateway import deps
from app.gateway._shared import media_pricing_resolver
from app.gateway._shared.media_constants import METHOD_TO_MEDIA_TYPE
from app.gateway.auth.models import User
from app.gateway.csrf_middleware import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, CSRFMiddleware
from app.gateway.model_config import adapters, dispatch, probe
from app.gateway.model_config import store as store_mod
from app.gateway.model_config.adapters import asr_volcengine, legacy, probing
from app.gateway.model_config.adapters import base as adapter_base
from app.gateway.model_config.errors import ModelConfigError
from app.gateway.model_config.schemas import CAPABILITY_ASR, CAPABILITY_COST_METHODS, CAPABILITY_FETCH, CAPABILITY_OCR, CAPABILITY_SEARCH, CAPABILITY_TTS
from app.gateway.routers import admin_model_config
from deerflow.config.app_config import AppConfig
from deerflow.config.model_config import ModelConfig
from deerflow.config.sandbox_config import SandboxConfig
from deerflow.persistence.base import Base
from deerflow.persistence.engine import close_engine, get_engine, get_session_factory, init_engine
from deerflow.persistence.external_api_calls.model import ExternalApiCallRow
from deerflow.persistence.media_pricing.model import MediaPricingRow

pytestmark = pytest.mark.anyio

ADMIN_ID = "33333333-3333-3333-3333-333333333333"
CSRF_TOKEN = "test-csrf-token"
BASE_URL = "https://api.360.example/v1"
KEY = "sk-360-" + pysecrets.token_hex(8)
KEY_ENV = "MC_PROBING_KEY"

#: 360 的四个工具类协议族：协议族 → (能力, 绑定上的上游模型, 上游路径, 鉴权头, 成本账本里的 provider 键)
FAMILIES: dict[str, tuple[str, str, str, str, str]] = {
    "json_search": ("search", "aiso-pro", "/v2/mwebsearch", KEY, "qihu_search"),
    "chat_browser": ("fetch", "360gpt-pro", "/v1/chat/completions", f"Bearer {KEY}", "qihu_fetch"),
    "json_asr": ("asr", "volcengine/asr-turbo", "/v1/audios/generations", f"Bearer {KEY}", "qihu_asr"),
    "sse_tts": ("tts", "zh_female_vv_uranus_bigtts", "/v1/audio/stream_speech", f"Bearer {KEY}", "qihu_tts"),
}


@pytest.fixture()
async def db(tmp_path):
    await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path / 'probing.db'}", sqlite_dir=str(tmp_path))
    async with get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.create_all)  # 账本与价目两张表：前者用来断言「没写」，后者用来估花费
    media_pricing_resolver.invalidate_media_pricing_cache()
    try:
        yield get_session_factory()
    finally:
        media_pricing_resolver.invalidate_media_pricing_cache()
        await close_engine()


@pytest.fixture(autouse=True)
def _clean_probe_cooldowns():
    store_mod.reset_probe_cooldowns()
    yield
    store_mod.reset_probe_cooldowns()


@pytest.fixture(autouse=True)
def key_env(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv(KEY_ENV, KEY)
    return KEY


class _Upstream:
    """``httpx.MockTransport`` 的处理器：记录请求，按上游路径回一份调得通的最小响应。"""

    def __init__(self, *, status: int = 200, delay: float = 0.0) -> None:
        self.status = status
        self.delay = delay
        self.requests: list[httpx.Request] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"code": self.status, "message": f"bad key: {request.headers.get('authorization')}"}})
        if request.url.path.endswith("/mwebsearch"):
            return httpx.Response(200, json={"errno": 0, "message": "success", "data": [{"title": "Example Domain", "url": "https://example.com", "summary_ai": "This domain is for use in examples."}]})
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(200, json={"choices": [{"message": {"content": "Example Domain. This domain is for use in illustrative examples."}}]})
        if request.url.path.endswith("/audios/generations"):
            # 静音：信封完整，只是什么都没识别出来
            extra = json.dumps({"audio_info": {"duration": 200}, "result": {"text": "", "utterances": []}})
            return httpx.Response(200, json={"created": 1752142489, "data": {"id": "x", "status": "", "extra_data": extra}})
        if request.url.path.endswith("/stream_speech"):
            event = json.dumps({"code": 0, "message": "OK", "data": base64.b64encode(b"MP3A").decode("ascii"), "sentence": {"text": "好", "words": []}, "usage": {"text_words": 1}})
            return httpx.Response(200, content=f"data: {event}\n\ndata: [DONE]\n\n".encode(), headers={"content-type": "text/event-stream"})
        raise AssertionError(f"探活不该打这个端点：{request.url}")


@pytest.fixture()
def upstream(monkeypatch: pytest.MonkeyPatch) -> _Upstream:
    stub = _Upstream()
    monkeypatch.setattr(adapter_base, "_transport", httpx.MockTransport(stub))
    return stub


def _client() -> TestClient:
    def factory() -> User:
        return User(email=f"{ADMIN_ID}@example.com", password_hash="x", system_role="admin", id=ADMIN_ID)

    app = make_authed_test_app(user_factory=factory)
    app.add_middleware(CSRFMiddleware)
    # 停用守卫在请求期读 AppConfig；测试环境没有 config.yaml，统一注入一份
    app.dependency_overrides[deps.get_config] = lambda: AppConfig(sandbox=SandboxConfig(use="local"), models=[ModelConfig(name="m-a", use="u", model="up-a", modes=["flash"])])
    app.include_router(admin_model_config.router)
    client = TestClient(app)
    client.cookies.set(CSRF_COOKIE_NAME, CSRF_TOKEN)
    client.headers[CSRF_HEADER_NAME] = CSRF_TOKEN
    return client


async def _tooled(client: TestClient, family: str, *, name: str = "360 工具") -> tuple[dict, dict]:
    """一条 360 工具渠道（按协议族各建一条）+ 一条 env 凭据 + 一条绑定。"""
    capability, model, _, _, _ = FAMILIES[family]
    channel = client.post("/api/admin/model-channels", json={"name": f"{name} {family}", "protocol_family": family, "preset": "qihu", "base_url": BASE_URL, "auth_style": "bearer"})
    assert channel.status_code == 201, channel.text
    credential = client.post(f"/api/admin/model-channels/{channel.json()['id']}/credentials", json={"source": "env", "env_var": KEY_ENV})
    assert credential.status_code == 201, credential.text
    body: dict[str, Any] = {"channel_id": channel.json()["id"], "capability": capability, "name": f"绑定 {family}", "upstream_model": model}
    if family == "sse_tts":
        body["params"] = {"gender": "female"}  # TTS 绑定 = 一个音色，性别必填
    binding = client.post("/api/admin/capability-bindings", json=body)
    assert binding.status_code == 201, binding.text
    return channel.json(), binding.json()


def _probe(client: TestClient, binding: dict, tier: str = "generate") -> Any:
    return client.post(f"/api/admin/capability-bindings/{binding['id']}/probe", params={"tier": tier})


def _probe_audit(client: TestClient) -> list[dict]:
    response = client.get("/api/admin/model-config/audit")
    assert response.status_code == 200, response.text
    return [row for row in response.json()["items"] if row["action"] == "probe"]


async def _rows(model) -> list:
    async with get_session_factory()() as session:
        return list((await session.execute(sa.select(model))).scalars().all())


async def _priced(rows: list[tuple[str, str | None, str, str, float]], *, currency: str = "CNY") -> None:
    """往价目表里写几行（币种默认 CNY），并把进程内的价目缓存刷新。"""
    async with get_session_factory()() as session:
        session.add_all([MediaPricingRow(provider=provider, model_id=model_id, media_type=media_type, unit=unit, unit_price=price, currency=currency) for provider, model_id, media_type, unit, price in rows])
        await session.commit()
    media_pricing_resolver.invalidate_media_pricing_cache()
    await media_pricing_resolver._load_media_pricing()


# ---------------------------------------------------------------------------
# 真实调用档：一次最小的请求，结论只进审计表
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("family", list(FAMILIES))
async def test_generate_probe_makes_one_minimal_call_and_writes_the_audit_table_only(db, upstream: _Upstream, family: str) -> None:
    capability, model, path, auth, _ = FAMILIES[family]
    with _client() as client:
        _, binding = await _tooled(client, family)

        response = _probe(client, binding)

        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["ok"], body["probe_status"], body["http_status"], body["tier"], body["estimated_cost"]) == (True, "pass", 200, "generate", None), "没配价就不猜花费"
        assert body["estimated_cost_currency"] is None, "没估出花费就没有币种可报"
        assert body["error"] is None
        assert [request.url.path for request in upstream.requests] == [path], "只发一次最小调用"
        assert upstream.requests[0].headers["authorization"] == auth
        assert KEY not in response.text
        audit = _probe_audit(client)
        assert [(row["action"], row["object_type"], row["object_id"], row["capability"], row["endpoint"], row["http_status"], row["actor"]) for row in audit] == [
            ("probe", "binding", binding["id"], capability, BASE_URL[: -len("/v1")] + path, 200, ADMIN_ID)
        ], "审计行记对象、能力、端点、HTTP 状态；搜索的端点在 /v1 之外"
        assert await _rows(ExternalApiCallRow) == [], "探针不写成本账本"
        assert client.get(f"/api/admin/capability-bindings/{binding['id']}").json()["probe_status"] == "pass"


async def test_search_probe_asks_for_a_single_result_in_the_bound_tier(db, upstream: _Upstream) -> None:
    with _client() as client:
        _, binding = await _tooled(client, "json_search")
        client.patch(f"/api/admin/capability-bindings/{binding['id']}", json={"version": binding["version"], "params": {"count": 20}})

        _probe(client, binding)

    request = upstream.requests[0]
    params = dict(request.url.params)
    assert (params["q"], params["ref_prom"], params["count"]) == ("connectivity test", "aiso-pro", "1"), "绑定参数里的 count 是常规调用的条数，探活只取 1 条"
    assert params["sid"], "会话 id 每次调用现生成"


async def test_fetch_probe_reads_one_public_page(db, upstream: _Upstream) -> None:
    with _client() as client:
        _, binding = await _tooled(client, "chat_browser")

        assert _probe(client, binding).json()["ok"] is True

    body = json.loads(upstream.requests[0].content)
    assert body["model"] == "360gpt-pro"
    assert body["tools"] == [{"type": "browser", "browser": {"open_url": {"url": ["https://example.com"]}}}]
    assert body["stream"] is False


async def test_a_browser_probe_that_reads_no_body_still_counts_as_reachable(db, monkeypatch: pytest.MonkeyPatch) -> None:
    """模型对 example.com 回「无正文」是上游正常回话：key、端点、模型都是好的，探活算调通，不算失败。"""

    class _NoBody(_Upstream):
        async def __call__(self, request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return httpx.Response(200, json={"choices": [{"message": {"content": "无正文"}}]})

    monkeypatch.setattr(adapter_base, "_transport", httpx.MockTransport(_NoBody()))
    with _client() as client:
        _, binding = await _tooled(client, "chat_browser")

        response = _probe(client, binding)

    assert (response.status_code, response.json()["ok"], response.json()["probe_status"]) == (200, True, "pass")


async def test_a_browser_probe_that_reads_no_body_is_still_billed_as_one_page(db, monkeypatch: pytest.MonkeyPatch) -> None:
    """「无正文」这一页也分析过了：探活的估花费按一页记（网页分析的价目是 per_page，只读 ``page`` 键）。用量取
    ``EmptyResult`` 带出来的 ``pages``，而不是探针给静音准备的那段时长——按它估，这一档的审计花费会一直是空的。"""

    class _NoBody(_Upstream):
        async def __call__(self, request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return httpx.Response(200, json={"choices": [{"message": {"content": "无正文"}}]})

    monkeypatch.setattr(adapter_base, "_transport", httpx.MockTransport(_NoBody()))
    await _priced([("qihu_fetch", "360gpt-pro", "fetch", "per_page", 0.01)])
    with _client() as client:
        _, binding = await _tooled(client, "chat_browser")

        assert _probe(client, binding).json()["estimated_cost"] == pytest.approx(0.01), "一页 × 0.01"

    assert _probe_audit(client)[0]["estimated_cost"] == pytest.approx(0.01), "审计行里的估算花费与响应一致"


async def test_asr_probe_sends_a_fifth_of_a_second_of_silence(db, upstream: _Upstream) -> None:
    """静音什么也识别不出来——只要信封完整就算调通：探活验的是「这把 key + 这个模型认不认」，不是识别质量。"""
    with _client() as client:
        _, binding = await _tooled(client, "json_asr")

        assert _probe(client, binding).json()["ok"] is True

    audio = json.loads(upstream.requests[0].content)["extra_body"]["audio"]["url"]
    header, _, payload = audio.partition(";base64,")
    assert header == "data:audio/wav"
    raw = base64.b64decode(payload)
    assert (raw[:4], raw[8:12]) == (b"RIFF", b"WAVE"), "本地字节走 data: URL"
    assert len(raw) - 44 == 2 * 8000 * 200 // 1000, "8kHz / 16-bit 单声道 200 毫秒"


async def test_tts_probe_synthesizes_one_character(db, upstream: _Upstream) -> None:
    with _client() as client:
        _, binding = await _tooled(client, "sse_tts")

        assert _probe(client, binding).json()["ok"] is True

    req_params = json.loads(upstream.requests[0].content)["extra_body"]["req_params"]
    assert (req_params["text"], req_params["speaker"]) == ("好", "zh_female_vv_uranus_bigtts")


@pytest.mark.parametrize(
    ("family", "media_type", "unit", "price", "expected"),
    [
        ("json_search", "search", "per_request", 0.02, 0.02),
        ("chat_browser", "fetch", "per_page", 0.01, 0.01),
        ("json_asr", "asr", "per_second", 0.0006, 0.00012),
        ("sse_tts", "tts", "per_kilo_char", 0.12, 0.00012),
    ],
)
async def test_probe_cost_follows_the_binding_price_and_its_minimal_usage(db, upstream: _Upstream, family: str, media_type: str, unit: str, price: float, expected: float) -> None:
    _, model, _, _, provider = FAMILIES[family]
    await _priced([(provider, model, media_type, unit, price)])
    with _client() as client:
        _, binding = await _tooled(client, family)

        response = _probe(client, binding)

        assert response.json()["estimated_cost"] == pytest.approx(expected)
        assert response.json()["estimated_cost_currency"] == "CNY"
        audit = _probe_audit(client)
        assert len(audit) == 1 and audit[0]["estimated_cost"] == pytest.approx(expected), "审计行里的估算花费与响应一致"


async def test_probe_cost_carries_the_currency_of_the_price_row(db, upstream: _Upstream) -> None:
    """界面要按币种格式化估算花费：数字与价目行的币种一起回，币种不是写死的 CNY。"""
    _, model, _, _, provider = FAMILIES["json_search"]
    await _priced([(provider, model, "search", "per_request", 0.02)], currency="USD")
    with _client() as client:
        _, binding = await _tooled(client, "json_search")

        body = _probe(client, binding).json()

    assert body["estimated_cost"] == pytest.approx(0.02)
    assert body["estimated_cost_currency"] == "USD"


async def test_asr_probe_cost_uses_the_length_of_the_silence_it_sent(db, upstream: _Upstream) -> None:
    """静音的信封里没有可用的识别时长：按秒计价时按「送出去的 200 毫秒」估——探活知道自己发了多长。"""
    await _priced([("qihu_asr", "volcengine/asr-turbo", "asr", "per_second", 0.001)])
    with _client() as client:
        _, binding = await _tooled(client, "json_asr")

        assert _probe(client, binding).json()["estimated_cost"] == pytest.approx(0.0002), "200 毫秒 × 0.001"


async def test_a_failed_upstream_is_recorded_with_its_status_and_without_the_key(db, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adapter_base, "_transport", httpx.MockTransport(_Upstream(status=401)))
    with _client() as client:
        _, binding = await _tooled(client, "json_search")

        response = _probe(client, binding)

        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["ok"], body["probe_status"], body["http_status"], body["estimated_cost"]) == (False, "fail", 401, None)
        assert "鉴权失败（HTTP 401）" in body["error"]
        assert KEY not in response.text, "上游把鉴权头原样回显也不能透出去"
        audit = _probe_audit(client)
        assert (audit[0]["http_status"], audit[0]["endpoint"]) == (401, BASE_URL[: -len("/v1")] + "/v2/mwebsearch")
        assert await _rows(ExternalApiCallRow) == []
        assert client.get(f"/api/admin/capability-bindings/{binding['id']}").json()["last_probe_error"].startswith("鉴权失败")


async def test_a_binding_whose_adapter_is_not_registered_probes_as_failed(db, upstream: _Upstream, monkeypatch: pytest.MonkeyPatch) -> None:
    """组合登记了、adapter 却没接上（分批落地时一头先到）：探针回一条失败结论，不让 AdapterError 穿出去变成 500。"""
    monkeypatch.delitem(adapters.ADAPTERS, ("sse_tts", "qihu"))
    with _client() as client:
        channel, binding = await _tooled(client, "sse_tts")

    outcome = await probing._probe_via_adapter(store_mod.ModelConfigStore(db, actor="admin-1").session_factory, probe.ProbeTarget(channel=channel, binding=binding, secret=None, tier="generate"))

    assert (outcome.ok, outcome.http_status) == (False, None), "回一条失败结论，不让 AdapterError 穿出探针"
    assert outcome.error is not None and "调用尚未接入" in outcome.error
    assert upstream.requests == []


async def test_a_tts_binding_without_a_voice_id_probes_to_a_conclusion_instead_of_crashing(db, upstream: _Upstream) -> None:
    """``upstream_model``（音色 id）在分发目标里按可选处理，``voice_id`` 那一行却直接取下标：缺了它是 KeyError，而探活
    路由只兜 AdapterError / TimeoutError，原始异常会穿出探针变成 500。"""
    with _client() as client:
        channel, binding = await _tooled(client, "sse_tts")

    headless = {key: value for key, value in binding.items() if key != "upstream_model"}
    outcome = await probing._probe_via_adapter(store_mod.ModelConfigStore(db, actor="admin-1").session_factory, probe.ProbeTarget(channel=channel, binding=headless, secret=None, tier="generate"))

    assert isinstance(outcome, probe.ProbeOutcome), "回的是一条探针结论，不是 KeyError"
    assert probing._dispatch_target(probe.ProbeTarget(channel=channel, binding=headless, secret=None, tier="generate")).voice_id == "qihu:"


async def test_a_hanging_upstream_fails_the_probe_instead_of_waiting_for_the_adapter_timeout(db, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adapter_base, "_transport", httpx.MockTransport(_Upstream(delay=0.5)))
    monkeypatch.setattr(probe, "GENERATE_TIMEOUT_SECONDS", 0.05)
    with _client() as client:
        _, binding = await _tooled(client, "sse_tts")

        response = _probe(client, binding)

    body = response.json()
    assert (body["ok"], body["http_status"]) == (False, 504)
    assert body["error"] is not None and "超时" in body["error"]


async def test_adapter_probes_share_the_ten_second_cooldown(db, upstream: _Upstream) -> None:
    with _client() as client:
        _, binding = await _tooled(client, "json_search")

        assert _probe(client, binding).status_code == 200
        again = _probe(client, binding)

        assert again.status_code == 429 and again.json()["detail"]["code"] == "probe_cooldown"
        assert len(upstream.requests) == 1, "被冷却拒绝的请求不打上游"


# ---------------------------------------------------------------------------
# 没有免费的只读端点：连通档与渠道级探活都显式拒绝
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("family", list(FAMILIES))
async def test_the_connect_tier_is_refused_because_these_protocols_have_no_free_endpoint(db, upstream: _Upstream, family: str) -> None:
    with _client() as client:
        _, binding = await _tooled(client, family)

        response = _probe(client, binding, tier="connect")

        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "probe_unsupported"
        assert "不出钱的只读端点" in response.json()["detail"]["message"]
        assert upstream.requests == [], "不拿「连通 / 鉴权」的名义发计费请求"
        assert _probe_audit(client) == [], "被拒的探活不落结论"
        assert client.get(f"/api/admin/capability-bindings/{binding['id']}").json()["probe_status"] == "unverified"


@pytest.mark.parametrize("family", list(FAMILIES))
async def test_a_channel_level_probe_is_refused_like_the_connect_tier(db, upstream: _Upstream, family: str) -> None:
    """渠道级探针端点只有连通档（不带绑定）：对这几个协议族等于「没有可打的端点」，同样显式拒绝。"""
    with _client() as client:
        channel, _ = await _tooled(client, family)

        response = client.post(f"/api/admin/model-channels/{channel['id']}/probe")

        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "probe_unsupported"
        assert "具体绑定" in response.json()["detail"]["message"]
        assert _probe_audit(client) == [], "被拒的探活不落结论"
    assert upstream.requests == []


@pytest.mark.parametrize("family", list(FAMILIES))
async def test_the_generate_tier_needs_a_binding(db, upstream: _Upstream, family: str) -> None:
    """没有绑定就不知道打哪个端点、用哪个上游模型：``validate`` 这一层就拒，先于冷却校验。"""
    with _client() as client:
        channel, _ = await _tooled(client, family)
        secret = store_mod.ResolvedSecret(value=KEY, source="env", credential_id="c-1")

        with pytest.raises(ModelConfigError) as refused:
            probe.validate(channel, None, secret, probe.TIER_GENERATE)

    assert refused.value.code == "tier_needs_binding"
    assert upstream.requests == []


async def test_openspeech_tts_is_not_probed_because_its_client_writes_the_ledger(db, upstream: _Upstream) -> None:
    """火山 openspeech 的客户端无条件写 external_api_calls：登记探针就等于让探活出现在成本页。绑定照常可以不经探活启用。"""
    assert ("openspeech_tts", "volcengine") in adapters.ADAPTERS, "调用接入了"
    assert "openspeech_tts" not in probe.PROBERS, "探针没有"

    with _client() as client:
        channel = client.post("/api/admin/model-channels", json={"name": "火山 openspeech", "protocol_family": "openspeech_tts", "preset": "volcengine", "base_url": BASE_URL, "auth_style": "bearer"})
        assert channel.status_code == 201, channel.text
        credential = client.post(f"/api/admin/model-channels/{channel.json()['id']}/credentials", json={"source": "env", "env_var": KEY_ENV})
        assert credential.status_code == 201, credential.text
        binding = client.post("/api/admin/capability-bindings", json={"channel_id": channel.json()["id"], "capability": "tts", "name": "火山目录外音色", "upstream_model": "zh_female_xxx", "params": {"gender": "female"}})
        assert binding.status_code == 201, binding.text

        for tier in ("connect", "generate"):
            response = _probe(client, binding.json(), tier=tier)

            assert response.status_code == 422, response.text
            assert response.json()["detail"]["code"] == "probe_unsupported"

        assert upstream.requests == []
        enabled = client.patch(f"/api/admin/capability-bindings/{binding.json()['id']}", json={"version": binding.json()["version"], "enabled": True})
        assert enabled.status_code == 200 and enabled.json()["enabled"] is True, "探不了不等于不能用"


# ---------------------------------------------------------------------------
# 既有实现的绑定：同样走一次最小调用
# ---------------------------------------------------------------------------


class _FakeTool:
    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls: list[dict] = []

    async def ainvoke(self, payload: dict) -> str:
        self.calls.append(payload)
        return self.reply


async def test_a_keyless_duckduckgo_binding_probes_through_its_existing_tool(db, upstream: _Upstream, monkeypatch: pytest.MonkeyPatch) -> None:
    """上游模型名故意撞上别的渠道的别名价目（``seedance`` 在 PROVIDER_MODEL_ALIASES 里）：免费实现不进账本，也就没有花费可估。"""
    await _priced([("seedance", None, "search", "per_request", 9.0)])
    tool = _FakeTool(json.dumps({"query": "connectivity test", "total_results": 1, "results": [{"title": "Example", "url": "https://example.com", "content": "…"}]}))
    monkeypatch.setattr(legacy, "_existing_tool", lambda module, name: tool)
    with _client() as client:
        channel = client.post("/api/admin/model-channels", json={"name": "DuckDuckGo", "protocol_family": "ddg_search", "preset": "ddg", "auth_style": "none"})
        assert channel.status_code == 201, channel.text
        binding = client.post("/api/admin/capability-bindings", json={"channel_id": channel.json()["id"], "capability": "search", "name": "DuckDuckGo 搜索", "upstream_model": "seedance"})
        assert binding.status_code == 201, binding.text

        response = _probe(client, binding.json())

        assert response.status_code == 200, response.text
        assert (response.json()["ok"], response.json()["estimated_cost"]) == (True, None), "无密钥的免费实现不进账本：撞上别名价目也不估"
        assert tool.calls == [{"query": "connectivity test", "max_results": 1}]
        assert _probe_audit(client)[0]["endpoint"] is None, "既有实现自己读宿主配置决定端点：探针不替它编一个"
        assert client.get(f"/api/admin/capability-bindings/{binding.json()['id']}").json()["probe_status"] == "pass"


async def test_a_reader_binding_whose_tool_fails_probes_as_failed(db, upstream: _Upstream, monkeypatch: pytest.MonkeyPatch) -> None:
    tool = _FakeTool("Error: jina reader timed out")
    monkeypatch.setattr(legacy, "_existing_tool", lambda module, name: tool)
    with _client() as client:
        channel = client.post("/api/admin/model-channels", json={"name": "Jina Reader", "protocol_family": "reader_fetch", "preset": "jina", "auth_style": "bearer"})
        assert channel.status_code == 201, channel.text
        binding = client.post("/api/admin/capability-bindings", json={"channel_id": channel.json()["id"], "capability": "fetch", "name": "Jina Reader 抓取", "upstream_model": "jina-reader"})
        assert binding.status_code == 201, binding.text

        response = _probe(client, binding.json())

        assert response.json()["ok"] is False
        assert "jina reader timed out" in response.json()["error"]
    assert tool.calls == [{"url": "https://example.com"}]


# ---------------------------------------------------------------------------
# 登记的完整性
# ---------------------------------------------------------------------------


def test_every_adapter_family_has_a_prober_except_the_one_that_writes_the_ledger() -> None:
    """「哪一批 adapter 落地就登记哪一批的探针」：后续批次新增协议族时，漏登记在这里就红。"""
    for family, _preset in adapters.ADAPTERS:
        if family == "openspeech_tts":
            assert family not in probe.PROBERS, "火山客户端自己写 external_api_calls：探活不能在成本页留一行"
        else:
            assert family in probe.PROBERS, f"协议族 {family} 接入了调用却没接探针"
    assert set(probing.PROBED_FAMILIES) <= set(probe.PROBERS)


def test_channel_probe_families_match_what_channel_level_validation_accepts() -> None:
    """前端按 ``channel_probe_families`` 决定渠道行渲不渲染「探活」按钮，所以这个列表必须与 ``validate`` 同口径。

    多导出一个族 = 按钮点下去必然 422；少导出一个族 = 本来能探的渠道没有按钮。
    """
    families = probe.channel_probe_families()
    assert families == ["openai_chat"]
    for family in {family for family, _preset in adapters.ADAPTERS} | set(probe.PROBERS):
        channel = {"id": "c1", "protocol_family": family, "preset": None, "base_url": "https://up.example/v1", "auth_style": "none", "extra_json": {}}
        code = None
        try:
            probe.validate(channel, None, None, probe.TIER_CONNECT)
        except ModelConfigError as exc:
            code = exc.code
        assert (code == "probe_unsupported") == (family not in families), f"{family}: validate={code}"


def test_every_cost_method_reverse_looks_up_to_its_media_type() -> None:
    assert set(CAPABILITY_COST_METHODS) == {CAPABILITY_TTS, CAPABILITY_SEARCH, CAPABILITY_FETCH, CAPABILITY_ASR, CAPABILITY_OCR}
    assert {method: METHOD_TO_MEDIA_TYPE[method] for method in CAPABILITY_COST_METHODS.values()} == {"synthesize_sse": "tts", "web_search": "search", "web_fetch": "fetch", "transcribe": "asr", "recognize": "ocr"}
    assert set(dispatch.LEDGER_METHODS) == set(CAPABILITY_COST_METHODS) - {CAPABILITY_TTS}, "语音合成不走 dispatch.run：音色属于渠道，不跨渠道降级"


# ---------------------------------------------------------------------------
# 批次 3：DeepSeek 的五个工具类协议族
# ---------------------------------------------------------------------------

DS_KEY_ENV = "MC_PROBING_DS_KEY"
DS_KEY = "sk-deepseek-" + pysecrets.token_hex(8)
DS_BASE_URL = "https://api.deepseek.example"
#: DeepSeek 的五个协议族：协议族 → (能力, 上游路径, 成本账本里的 provider 键)。预设端点不带 /v1，路径里自带
DS_FAMILIES: dict[str, tuple[str, str, str]] = {
    "json_search": ("search", "/v1/tools/search", "deepseek_search"),
    "json_fetch": ("fetch", "/v1/tools/fetch", "deepseek_fetch"),
    "multipart_ocr": ("ocr", "/v1/tools/ocr", "deepseek_ocr"),
    "stream_tts": ("tts", "/v1/tools/tts", "deepseek_tts"),
    "multipart_asr": ("asr", "/v1/tools/asr", "deepseek_asr"),
}


class _DeepSeekUpstream:
    """``httpx.MockTransport`` 的处理器：按工具路径回一份调得通的最小响应。"""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        #: 识别探针那份静音回里带的时长（毫秒）；None = 信封里没带时长
        self.asr_duration_ms: int | None = 200

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path.endswith("/tools/search"):
            return httpx.Response(200, json={"results": [{"title": "Example Domain", "url": "https://example.com", "snippet": "This domain is for use in examples.", "summary": "", "content": ""}]})
        if path.endswith("/tools/fetch"):
            return httpx.Response(200, json={"title": "Example Domain", "content": "This domain is for use in illustrative examples."})
        if path.endswith("/tools/ocr"):
            # 一张写着 A 的小图：按「空结果」回——信封完整就算调通
            return httpx.Response(200, content=b"\n" + json.dumps({"pages": [{"index": 0, "text": "", "finish_reason": "stop"}], "page_count": 1}).encode())
        if path.endswith("/tools/tts"):
            return httpx.Response(200, content=probing._silence(300), headers={"content-type": "audio/wav"})
        if path.endswith("/tools/asr"):
            reply: dict[str, Any] = {"request_id": "r", "text": ""}
            if self.asr_duration_ms is not None:
                reply["duration_ms"] = self.asr_duration_ms
            return httpx.Response(200, json=reply)
        raise AssertionError(f"探活不该打这个端点：{request.url}")


@pytest.fixture()
def ds_upstream(monkeypatch: pytest.MonkeyPatch) -> _DeepSeekUpstream:
    stub = _DeepSeekUpstream()
    monkeypatch.setattr(adapter_base, "_transport", httpx.MockTransport(stub))
    monkeypatch.setenv(DS_KEY_ENV, DS_KEY)
    return stub


async def _ds_tooled(client: TestClient, family: str) -> tuple[dict, dict]:
    """一条 DeepSeek 工具渠道（按协议族各建一条）+ 一条 env 凭据 + 一条绑定。上游模型在这些工具上只是显示名。"""
    capability, _, _ = DS_FAMILIES[family]
    channel = client.post("/api/admin/model-channels", json={"name": f"DeepSeek {family}", "protocol_family": family, "preset": "deepseek", "base_url": DS_BASE_URL, "auth_style": "bearer"})
    assert channel.status_code == 201, channel.text
    credential = client.post(f"/api/admin/model-channels/{channel.json()['id']}/credentials", json={"source": "env", "env_var": DS_KEY_ENV})
    assert credential.status_code == 201, credential.text
    body: dict[str, Any] = {"channel_id": channel.json()["id"], "capability": capability, "name": f"DeepSeek {family}", "upstream_model": "DeepSeek 文档识别" if family == "multipart_ocr" else "tide"}
    if family == "stream_tts":
        body["params"] = {"gender": "male"}
    binding = client.post("/api/admin/capability-bindings", json=body)
    assert binding.status_code == 201, binding.text
    return channel.json(), binding.json()


@pytest.mark.parametrize("family", list(DS_FAMILIES))
async def test_each_deepseek_tool_probes_with_one_minimal_call_and_audits_only(db, ds_upstream: _DeepSeekUpstream, family: str) -> None:
    capability, path, _ = DS_FAMILIES[family]
    with _client() as client:
        _, binding = await _ds_tooled(client, family)

        response = _probe(client, binding)

        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["ok"], body["probe_status"], body["http_status"], body["tier"], body["estimated_cost"]) == (True, "pass", 200, "generate", None), "没配价就不猜花费"
        assert [request.url.path for request in ds_upstream.requests] == [path], "只发一次最小调用；管理员的端点不带 /v1，路径里自带"
        assert ds_upstream.requests[0].headers["authorization"] == f"Bearer {DS_KEY}"
        assert DS_KEY not in response.text
        audit = _probe_audit(client)
        assert [(row["object_type"], row["object_id"], row["capability"], row["endpoint"], row["http_status"]) for row in audit] == [("binding", binding["id"], capability, DS_BASE_URL + path, 200)]
        assert await _rows(ExternalApiCallRow) == [], "探针不写成本账本"
        assert client.get(f"/api/admin/capability-bindings/{binding['id']}").json()["probe_status"] == "pass"


async def test_connect_tier_is_refused_for_the_deepseek_families_too(db, ds_upstream: _DeepSeekUpstream) -> None:
    """这几个协议也没有「不出钱的只读端点」：连通档显式拒绝，不打上游。"""
    with _client() as client:
        for family in DS_FAMILIES:
            _, binding = await _ds_tooled(client, family)

            response = _probe(client, binding, tier="connect")

            assert (response.status_code, response.json()["detail"]["code"]) == (422, "probe_unsupported"), family
    assert ds_upstream.requests == []


async def test_ocr_probe_uploads_a_small_text_image_and_counts_one_page(db, ds_upstream: _DeepSeekUpstream) -> None:
    await _priced([("deepseek_ocr", None, "ocr", "per_page", 0.0015)])
    with _client() as client:
        _, binding = await _ds_tooled(client, "multipart_ocr")

        assert _probe(client, binding).json()["estimated_cost"] == pytest.approx(0.0015), "上游回空结果也算发过这一页"

    request = ds_upstream.requests[0]
    content_type = request.headers["content-type"]
    assert content_type.startswith("multipart/form-data; boundary="), "file 必须带文件名：走 multipart"
    body = request.content
    assert b'name="purpose"\r\n\r\ntext_recognition' in body, "purpose 必填，默认档是纯文字提取"
    assert b'filename="document.png"' in body and b"Content-Type: image/png" in body
    assert body.count(b"\x89PNG\r\n\x1a\n") == 1, "一张最小的文字图"


async def test_tts_probe_bills_by_the_channels_own_character_count(db, ds_upstream: _DeepSeekUpstream) -> None:
    """DeepSeek 按计费字符收费（中文一个字算 2 个）：探一个「好」字按 2 个计费字符估，不是按原文长度 1。"""
    await _priced([("deepseek_tts", "tide", "tts", "per_kilo_char", 0.3)])
    with _client() as client:
        _, binding = await _ds_tooled(client, "stream_tts")

        assert _probe(client, binding).json()["estimated_cost"] == pytest.approx(0.0006), "2 / 1000 × 0.3"

    assert json.loads(ds_upstream.requests[0].content) == {"text": "好", "voice_id": "tide", "format": "wav"}


async def test_asr_probe_sends_the_silence_as_a_pcm16_wav_file(db, ds_upstream: _DeepSeekUpstream) -> None:
    await _priced([("deepseek_asr", None, "asr", "per_second", 0.00078)])
    with _client() as client:
        _, binding = await _ds_tooled(client, "multipart_asr")

        assert _probe(client, binding).json()["estimated_cost"] == pytest.approx(0.00078 * 0.2), "按秒计价：探针送出去的是 200 毫秒静音 → 0.00078 × 0.2"

    body = ds_upstream.requests[0].content
    assert b'filename="audio.wav"' in body and b"Content-Type: audio/wav" in body and b"RIFF" in body, "整段 WAV 当一个文件上传，不走 data: URL"
    assert b"purpose" not in body, "语音识别没有别的表单字段"


async def test_an_empty_reply_is_billed_by_the_silence_the_probe_sent(db, ds_upstream: _DeepSeekUpstream) -> None:
    """静音的信封里没带时长也估得出：空结果按这个能力最小调用自带的那一份用量算（探针知道自己送出去的是 200 毫秒），
    不依赖异常上带没带计费用量。"""
    ds_upstream.asr_duration_ms = None
    await _priced([("deepseek_asr", None, "asr", "per_second", 0.001)])
    with _client() as client:
        _, binding = await _ds_tooled(client, "multipart_asr")

        assert _probe(client, binding).json()["estimated_cost"] == pytest.approx(0.0002), "200 毫秒 × 0.001"


async def test_deepseek_fetch_probe_reads_one_page(db, ds_upstream: _DeepSeekUpstream) -> None:
    with _client() as client:
        _, binding = await _ds_tooled(client, "json_fetch")

        assert _probe(client, binding).json()["ok"] is True

    assert json.loads(ds_upstream.requests[0].content) == {"url": "https://example.com"}


async def test_deepseek_search_probe_asks_for_one_result(db, ds_upstream: _DeepSeekUpstream) -> None:
    await _priced([("deepseek_search", None, "search", "per_request", 0.005)])
    with _client() as client:
        _, binding = await _ds_tooled(client, "json_search")

        assert _probe(client, binding).json()["estimated_cost"] == pytest.approx(0.005)

    assert json.loads(ds_upstream.requests[0].content) == {"query": "connectivity test", "count": 1, "need_content": False}


# ---------------------------------------------------------------------------
# 批次 4：豆包的三个协议族
# ---------------------------------------------------------------------------

VOLC_KEY_ENV = "MC_PROBING_VOLC_KEY"
VOLC_KEY = "volc-" + pysecrets.token_hex(8)
FEEDCOOP_BASE_URL = "https://open.feedcoopapi.example"
OPENSPEECH_BASE_URL = "https://openspeech.example"
#: 豆包的三个协议族：协议族 → (能力, 预设, 渠道端点, 上游路径或完整 ws 地址, 成本账本里的 provider 键)
VOLC_FAMILIES: dict[str, tuple[str, str, str, str, str]] = {
    "json_search": ("search", "volcengine_search", FEEDCOOP_BASE_URL, "/search_api/web_search", "doubao_search"),
    "json_fetch": ("fetch", "volcengine_search", FEEDCOOP_BASE_URL, "/search_api/fetch", "doubao_fetch"),
    "ws_asr": ("asr", "volcengine", OPENSPEECH_BASE_URL, "/api/v3/speech-to-text/realtime", "doubao_asr"),
}


class _FeedcoopUpstream:
    """``httpx.MockTransport`` 的处理器：按接口路径回一份调得通的最小响应（业务信封与文档一致）。"""

    def __init__(self, *, fetch_body: str = "This domain is for use in illustrative examples.") -> None:
        self.requests: list[httpx.Request] = []
        self.fetch_body = fetch_body

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/search_api/web_search":
            results = [{"Title": "Example Domain", "Url": "https://example.com", "Summary": "This domain is for use in examples."}]
            return httpx.Response(200, json={"ResponseMetadata": {"RequestId": "r"}, "Result": {"ResultCount": 1, "WebResults": results}})
        if request.url.path == "/search_api/fetch":
            data = {"StatusCode": 200, "Url": "https://example.com", "Title": "Example Domain", "ContentText": self.fetch_body}
            return httpx.Response(200, json={"ResponseMetadata": {"RequestId": "r"}, "Result": {"Data": data}})
        raise AssertionError(f"探活不该打这个端点：{request.url}")


@pytest.fixture()
def volc_upstream(monkeypatch: pytest.MonkeyPatch) -> _FeedcoopUpstream:
    stub = _FeedcoopUpstream()
    monkeypatch.setattr(adapter_base, "_transport", httpx.MockTransport(stub))
    monkeypatch.setenv(VOLC_KEY_ENV, VOLC_KEY)
    return stub


async def _volc_tooled(client: TestClient, family: str) -> tuple[dict, dict]:
    """一条豆包渠道（搜索 / 网页解析共用豆包搜索的预设，实时识别用 openspeech 那个预设）+ 一条 env 凭据 + 一条绑定。"""
    capability, preset, base_url, _, _ = VOLC_FAMILIES[family]
    channel = client.post("/api/admin/model-channels", json={"name": f"豆包 {family}", "protocol_family": family, "preset": preset, "base_url": base_url, "auth_style": "bearer" if preset == "volcengine_search" else "raw"})
    assert channel.status_code == 201, channel.text
    credential = client.post(f"/api/admin/model-channels/{channel.json()['id']}/credentials", json={"source": "env", "env_var": VOLC_KEY_ENV})
    assert credential.status_code == 201, credential.text
    binding = client.post("/api/admin/capability-bindings", json={"channel_id": channel.json()["id"], "capability": capability, "name": f"豆包 {family}", "upstream_model": "豆包搜索" if preset == "volcengine_search" else "豆包实时识别"})
    assert binding.status_code == 201, binding.text
    return channel.json(), binding.json()


@pytest.mark.parametrize("family", ["json_search", "json_fetch"])
async def test_each_doubao_http_tool_probes_with_one_minimal_call_and_audits_only(db, volc_upstream: _FeedcoopUpstream, family: str) -> None:
    capability, _, base_url, path, _ = VOLC_FAMILIES[family]
    with _client() as client:
        _, binding = await _volc_tooled(client, family)

        response = _probe(client, binding)

        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["ok"], body["probe_status"], body["http_status"], body["tier"], body["estimated_cost"]) == (True, "pass", 200, "generate", None), "没配价就不猜花费"
        assert [request.url.path for request in volc_upstream.requests] == [path], "只发一次最小调用"
        assert volc_upstream.requests[0].headers["authorization"] == f"Bearer {VOLC_KEY}", "搜索 / 网页解析走 Bearer（搜索控制台的 Key）"
        assert VOLC_KEY not in response.text
        audit = _probe_audit(client)
        assert [(row["object_type"], row["object_id"], row["capability"], row["endpoint"], row["http_status"]) for row in audit] == [("binding", binding["id"], capability, base_url + path, 200)]
        assert await _rows(ExternalApiCallRow) == [], "探针不写成本账本"
        assert client.get(f"/api/admin/capability-bindings/{binding['id']}").json()["probe_status"] == "pass"


@pytest.mark.parametrize("family", list(VOLC_FAMILIES))
async def test_connect_tier_is_refused_for_the_doubao_families_too(db, volc_upstream: _FeedcoopUpstream, family: str) -> None:
    """这三个协议也没有「不出钱的只读端点」：连通档显式拒绝，不打上游。"""
    with _client() as client:
        _, binding = await _volc_tooled(client, family)

        response = _probe(client, binding, tier="connect")

        assert (response.status_code, response.json()["detail"]["code"]) == (422, "probe_unsupported"), family
        assert _probe_audit(client) == []
    assert volc_upstream.requests == []


async def test_doubao_search_probe_asks_for_one_result_and_is_billed_per_request(db, volc_upstream: _FeedcoopUpstream, monkeypatch: pytest.MonkeyPatch) -> None:
    """回空结果列表（探针搜的词多半没有结果）也算搜过这一次：搜索是按次计费的。"""
    await _priced([("doubao_search", None, "search", "per_request", 0.02)])

    class _NoHits(_FeedcoopUpstream):
        async def __call__(self, request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return httpx.Response(200, json={"ResponseMetadata": {"RequestId": "r"}, "Result": {"ResultCount": 0, "WebResults": []}})

    stub = _NoHits()
    monkeypatch.setattr(adapter_base, "_transport", httpx.MockTransport(stub))
    with _client() as client:
        _, binding = await _volc_tooled(client, "json_search")

        response = _probe(client, binding)

        assert (response.json()["ok"], response.json()["estimated_cost"]) == (True, pytest.approx(0.02))
        assert _probe_audit(client)[0]["estimated_cost"] == pytest.approx(0.02)
    assert json.loads(stub.requests[0].content) == {"Query": "connectivity test", "SearchType": "web", "Count": 1, "Filter": {"NeedUrl": True}}


async def test_doubao_fetch_probe_reads_one_page(db, volc_upstream: _FeedcoopUpstream) -> None:
    await _priced([("doubao_fetch", None, "fetch", "per_request", 0.003)])
    with _client() as client:
        _, binding = await _volc_tooled(client, "json_fetch")

        assert _probe(client, binding).json()["estimated_cost"] == pytest.approx(0.003)

    assert json.loads(volc_upstream.requests[0].content) == {"Url": "https://example.com"}


async def test_a_doubao_page_without_a_body_still_counts_as_reachable_and_billed(db, monkeypatch: pytest.MonkeyPatch) -> None:
    """网页访问成功却没有正文（要 JavaScript 才渲染）：这次调用计费，探活算调通，估花费按一页记。"""
    stub = _FeedcoopUpstream(fetch_body="")
    monkeypatch.setattr(adapter_base, "_transport", httpx.MockTransport(stub))
    monkeypatch.setenv(VOLC_KEY_ENV, VOLC_KEY)
    await _priced([("doubao_fetch", None, "fetch", "per_request", 0.003)])
    with _client() as client:
        _, binding = await _volc_tooled(client, "json_fetch")

        assert _probe(client, binding).json()["estimated_cost"] == pytest.approx(0.003)


class _RealtimeSocket:
    """一路最小的 realtime 会话：建会话回 ``session.created``，关会话回 ``session.closed``（静音：一句都识别不出来）。"""

    def __init__(self) -> None:
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.sent: list[dict] = []

    async def __aenter__(self) -> _RealtimeSocket:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    async def send(self, message: str) -> None:
        event = json.loads(message)
        self.sent.append(event)
        if event["type"] == "session.create":
            await self.incoming.put(json.dumps({"type": "session.created"}))
        elif event["type"] == "session.close":
            await self.incoming.put(json.dumps({"type": "session.closed"}))

    def __aiter__(self) -> _RealtimeSocket:
        return self

    async def __anext__(self) -> Any:
        return await self.incoming.get()


async def test_realtime_asr_probe_sends_200ms_of_silence_over_one_websocket_session(db, volc_upstream: _FeedcoopUpstream, monkeypatch: pytest.MonkeyPatch) -> None:
    """豆包实时识别按音频时长计费：探针送的就是 200 毫秒静音，按它估（价目表按秒填）。握手头是 X-Api-Key，不带 Bearer。"""
    await _priced([("doubao_asr", None, "asr", "per_second", 0.001)])
    socket = _RealtimeSocket()
    opened: list[tuple[str, dict[str, str]]] = []

    def fake_connect(url: str, headers: dict[str, str]) -> _RealtimeSocket:
        opened.append((url, headers))
        return socket

    monkeypatch.setattr(asr_volcengine, "connect", fake_connect)
    with _client() as client:
        _, binding = await _volc_tooled(client, "ws_asr")

        response = _probe(client, binding)

        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["ok"], body["probe_status"], body["http_status"]) == (True, "pass", 200), "静音：信封完整就算调通"
        assert body["estimated_cost"] == pytest.approx(0.0002), "200 毫秒 × 0.001"
        assert VOLC_KEY not in response.text
        audit = _probe_audit(client)
        assert [(row["endpoint"], row["estimated_cost"]) for row in audit] == [("wss://openspeech.example/api/v3/speech-to-text/realtime", pytest.approx(0.0002))], "审计里记的是真正连的 ws 地址"
        assert client.get(f"/api/admin/capability-bindings/{binding['id']}").json()["probe_status"] == "pass"
    assert opened == [("wss://openspeech.example/api/v3/speech-to-text/realtime", {"X-Api-Key": VOLC_KEY})], "只连一次；密钥走握手头"
    appended = [event for event in socket.sent if event["type"] == "input_audio_buffer.append"]
    assert [event["type"] for event in socket.sent][:1] == ["session.create"] and socket.sent[-1]["type"] == "session.close"
    assert sum(len(base64.b64decode(event["audio"])) for event in appended) == 2 * 8000 * 200 // 1000, "8 kHz / 16-bit 单声道 200 毫秒，分包发出"
    assert await _rows(ExternalApiCallRow) == [], "探针不写成本账本"


async def test_a_rejected_realtime_handshake_is_recorded_with_its_status_and_without_the_key(db, volc_upstream: _FeedcoopUpstream, monkeypatch: pytest.MonkeyPatch) -> None:
    def rejected(url: str, headers: dict[str, str]) -> None:
        raise InvalidStatus(Response(401, "unauthorized", []))

    monkeypatch.setattr(asr_volcengine, "connect", rejected)
    with _client() as client:
        _, binding = await _volc_tooled(client, "ws_asr")

        response = _probe(client, binding)

        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["ok"], body["probe_status"], body["http_status"]) == (False, "fail", 401)
        assert "握手" in body["error"] and VOLC_KEY not in response.text
        assert (_probe_audit(client)[0]["http_status"], _probe_audit(client)[0]["endpoint"]) == (401, "wss://openspeech.example/api/v3/speech-to-text/realtime")
        assert await _rows(ExternalApiCallRow) == []
