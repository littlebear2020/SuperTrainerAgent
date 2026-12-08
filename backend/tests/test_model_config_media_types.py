"""model-config 批次 2：新媒体类型与计价单位（后端三处）。

对应计划验证清单：
- 「媒体类型反查：四个新 method 都能反查到各自类型；``media_pricing`` 接受四种新 ``VALID_MEDIA_TYPES``
  与 ``per_page`` / ``per_request``」
- 「新单位估算：``per_request`` 一次调用即计价；``per_page`` 有 ``metadata.page`` 才计价、缺失返回 None
  （不猜）；两者配置价后不落 unpriced」

只扩 ``METHOD_TO_MEDIA_TYPE`` 的结果是新能力永远建不了价（``routers/media_pricing.py`` 的白名单是第二道
闸）；只加白名单不补估算分支，新单位静默返回 None、落进 unpriced。守卫测试（按调用点收集）与前端的两处
在各自的测试里。
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from _router_auth_helpers import make_authed_test_app
from fastapi.testclient import TestClient

from app.gateway._shared import media_pricing_resolver, task_cost
from app.gateway._shared.media_constants import METHOD_TO_MEDIA_TYPE
from app.gateway._shared.media_pricing_resolver import _estimate_call_cost
from app.gateway.auth.models import User
from app.gateway.model_config import adapters, dispatch
from app.gateway.model_config.adapters.base import Adapter, FetchResult, OcrResult, SearchResult, Transcript
from app.gateway.model_config.materialize import DispatchTarget
from app.gateway.routers import media_pricing
from deerflow.persistence.engine import close_engine, get_session_factory, init_engine
from deerflow.persistence.external_api_calls.model import ExternalApiCallRow

ADMIN_ID = "33333333-3333-3333-3333-333333333333"


def test_the_four_new_methods_reverse_lookup_to_their_media_type() -> None:
    assert {method: METHOD_TO_MEDIA_TYPE[method] for method in ("web_search", "web_fetch", "transcribe", "recognize")} == {"web_search": "search", "web_fetch": "fetch", "transcribe": "asr", "recognize": "ocr"}


def test_the_price_table_accepts_every_metered_media_type_and_both_new_units() -> None:
    assert media_pricing.VALID_MEDIA_TYPES == set(METHOD_TO_MEDIA_TYPE.values()), "写不进价目的媒体类型，成本永远估不出来"
    assert media_pricing.VALID_UNITS == {"per_image", "per_kilo_token", "per_second", "per_kilo_char", "per_page", "per_request"}


class TestNewUnits:
    def test_per_request_counts_every_call(self) -> None:
        pricing = {"unit": "per_request", "unit_price": 0.02, "currency": "CNY"}
        assert _estimate_call_cost({}, "web_search", pricing) == 0.02
        assert _estimate_call_cost({"model": "aiso-pro"}, "recognize", pricing) == 0.02

    def test_per_page_needs_a_page_count(self) -> None:
        pricing = {"unit": "per_page", "unit_price": 0.01, "currency": "CNY"}
        assert _estimate_call_cost({"page": 3}, "recognize", pricing) == pytest.approx(0.03)
        for missing in ({}, {"page": 0}, {"page": -1}, {"page": "many"}, {"page": None}):
            assert _estimate_call_cost(missing, "web_fetch", pricing) is None, "页数缺失或不可读就不猜"

    def test_recognition_duration_feeds_per_second(self) -> None:
        pricing = {"unit": "per_second", "unit_price": 0.0006, "currency": "CNY"}
        assert _estimate_call_cost({"duration": 4.2}, "transcribe", pricing) == pytest.approx(0.00252)


# ---------------------------------------------------------------------------
# 管理端能建价；建完之后真实的账本行不再落 unpriced
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture()
async def db(tmp_path):
    from deerflow.persistence.base import Base
    from deerflow.persistence.engine import get_engine

    await init_engine("sqlite", url=f"sqlite+aiosqlite:///{tmp_path / 'media_types.db'}", sqlite_dir=str(tmp_path))
    async with get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    media_pricing_resolver.invalidate_media_pricing_cache()
    try:
        yield get_session_factory()
    finally:
        media_pricing_resolver.invalidate_media_pricing_cache()
        await close_engine()


def _client() -> TestClient:
    def factory() -> User:
        return User(email="a@example.com", password_hash="x", system_role="admin", id=ADMIN_ID)

    app = make_authed_test_app(user_factory=factory)
    app.include_router(media_pricing.router)
    return TestClient(app)


def _entry(provider: str, media_type: str, unit: str, price: float) -> dict:
    return {"entry": {"provider": provider, "media_type": media_type, "unit": unit, "unit_price": price, "currency": "CNY"}}


@pytest.mark.anyio
async def test_the_admin_can_price_the_four_new_types(db) -> None:
    with _client() as client:
        for path in (_entry("qihu_search", "search", "per_request", 0.02), _entry("qihu_fetch", "fetch", "per_page", 0.003), _entry("qihu_asr", "asr", "per_second", 0.0006), _entry("deepseek_ocr", "ocr", "per_page", 0.05)):
            response = client.patch("/api/admin/media-pricing", json=path)
            assert response.status_code == 200, response.text
        assert client.patch("/api/admin/media-pricing", json=_entry("x", "podcast", "per_request", 1)).status_code == 422, "没登记的媒体类型照旧 422"
        assert client.patch("/api/admin/media-pricing", json=_entry("x", "search", "per_click", 1)).status_code == 422, "没登记的计价单位照旧 422"


class _Metered(Adapter):
    async def search(self, query: str, *, max_results: int = 5) -> SearchResult:
        return SearchResult(query=query)

    async def fetch(self, url: str) -> FetchResult:
        return FetchResult(text="正文")

    async def transcribe(self, audio) -> Transcript:
        return Transcript(text="转写", duration_ms=4200)

    async def recognize(self, document) -> OcrResult:
        return OcrResult(text="文字", pages=3)


def _target(name: str, capability: str, provider: str) -> DispatchTarget:
    return DispatchTarget(
        binding_id=f"id-{name}", name=name, capability=capability, channel_id="c", channel_name="渠道", protocol_family="json_search", preset="qihu", base_url=None, api_key=None, upstream_model="up", params={}, pricing_provider=provider
    )


@pytest.mark.anyio
async def test_priced_calls_no_longer_land_in_unpriced(db, monkeypatch: pytest.MonkeyPatch) -> None:
    """真实的链路：分发写账本 → 成本聚合逐行计价。没建价时落 unpriced，按新单位建价之后估得出钱。"""
    monkeypatch.setitem(adapters.ADAPTERS, ("json_search", "qihu"), _Metered)
    plan = {"search": _target("搜索", "search", "qihu_search"), "fetch": _target("抓取", "fetch", "qihu_fetch"), "asr": _target("识别", "asr", "qihu_asr"), "ocr": _target("文档", "ocr", "deepseek_ocr")}
    monkeypatch.setattr(dispatch, "capability_targets", lambda capability: (plan[capability],))
    calls = {"search": lambda adapter: adapter.search("q"), "fetch": lambda adapter: adapter.fetch("https://a.example"), "asr": lambda adapter: adapter.transcribe(None), "ocr": lambda adapter: adapter.recognize(None)}
    for capability, call in calls.items():
        await dispatch.run(capability, call)

    async def evaluated() -> dict[str, task_cost.MediaCallCost]:
        await media_pricing_resolver._load_media_pricing()
        async with get_session_factory()() as session:
            from sqlalchemy import select

            rows = (await session.execute(select(ExternalApiCallRow))).scalars().all()
        return {row.method: task_cost.evaluate_media_call(row.provider, row.method, row.status, row.metadata_json) for row in rows}

    before = await evaluated()
    assert set(before) == {"web_search", "web_fetch", "transcribe", "recognize"}, "四个能力各写了一行账"
    assert {result.source for result in before.values()} == {"unpriced"}, "没建价：显式 unpriced，不是 0 元"

    with _client() as client:
        for entry in (_entry("qihu_search", "search", "per_request", 0.02), _entry("qihu_fetch", "fetch", "per_page", 0.003), _entry("qihu_asr", "asr", "per_second", 0.0006), _entry("deepseek_ocr", "ocr", "per_page", 0.05)):
            assert client.patch("/api/admin/media-pricing", json=entry).status_code == 200

    after = await evaluated()
    assert {method: result.source for method, result in after.items()} == {"web_search": "estimated", "web_fetch": "estimated", "transcribe": "estimated", "recognize": "estimated"}
    assert after["web_search"].cost == pytest.approx(0.02)
    assert after["web_fetch"].cost == pytest.approx(0.003), "抓了一页"
    assert after["transcribe"].cost == pytest.approx(4.2 * 0.0006), "识别按音频时长"
    assert after["recognize"].cost == pytest.approx(3 * 0.05), "识别了三页"
