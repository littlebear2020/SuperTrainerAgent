"""model-config 批次 2：能力分发（``dispatch.py``）。

对应计划「回退与可见性」：同能力内按 ``priority`` 顺序最多尝试 2 条；429 / 5xx / 超时降级，4xx 不降级；
降级写 run 事件 + ``external_api_calls``。以及「成本与打点」：新 adapter 在网关进程内直接走
``record_external_api_call``，方法名 ``web_search`` / ``web_fetch`` / ``transcribe`` / ``recognize``。
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from app.gateway.model_config import adapters, dispatch
from app.gateway.model_config.adapters import base as adapter_base
from app.gateway.model_config.adapters.base import Adapter, AdapterError, DocumentInput, EmptyResult, FetchResult, OcrResult, SearchItem, SearchResult, Speech, Transcript
from app.gateway.model_config.materialize import DispatchTarget


class _Fake(Adapter):
    """按剧本回放：``fail`` 是 (状态, 可否降级)，``empty`` 是「调通了、没有内容」，否则回一个该能力的结果。每次调用记进 ``calls``。"""

    fail: tuple[int, bool] | None = None
    empty: EmptyResult | None = None
    calls: list[tuple[str, str]] = []

    async def search(self, query: str, *, max_results: int = 5) -> SearchResult:
        return await self._act("search", SearchResult(query=query))

    async def fetch(self, url: str) -> FetchResult:
        return await self._act("fetch", FetchResult(text="正文"))

    async def transcribe(self, audio) -> Transcript:
        return await self._act("transcribe", Transcript(text="转写", duration_ms=4200))

    async def recognize(self, document) -> OcrResult:
        return await self._act("recognize", OcrResult(text="文字", pages=3))

    async def synthesize(self, text: str, *, speed: float = 1.0, output_format: str = "mp3", section_id=None, emotion=None) -> Speech:
        return await self._act("synthesize", Speech(audio=b"x", audio_format=output_format))

    async def _act(self, method: str, ok: Any) -> Any:
        _Fake.calls.append((self.target.name, method))
        if _Fake.fail is not None:
            status, retryable = _Fake.fail
            raise AdapterError(f"upstream {status}", status_code=status, retryable=retryable)
        if _Fake.empty is not None:
            raise _Fake.empty
        return ok


class _Backup(Adapter):
    """第二条绑定：总是成功。"""

    async def search(self, query: str, *, max_results: int = 5) -> SearchResult:
        return await self._ok("search", SearchResult(query=query, items=(SearchItem(title="t", url="https://a.example", content="c"),)))

    async def fetch(self, url: str) -> FetchResult:
        return await self._ok("fetch", FetchResult(text="正文"))

    async def transcribe(self, audio) -> Transcript:
        return await self._ok("transcribe", Transcript(text="转写", duration_ms=4200))

    async def _ok(self, method: str, value: Any) -> Any:
        _Fake.calls.append((self.target.name, method))
        return value


class _Raw(_Fake):
    """抛出原始异常（不是 AdapterError）的 adapter：上游 200 里的坏形状、第三方库的解析错误。"""

    raw: BaseException = ValueError("cannot convert float NaN to integer")

    async def _act(self, method: str, ok: Any) -> Any:
        _Fake.calls.append((self.target.name, method))
        raise self.raw


def _target(name: str, *, family: str = "json_search", pricing_provider: str | None = "qihu_search", capability: str = "search", preset: str | None = None, base_url: str | None = None, api_key: str | None = None) -> DispatchTarget:
    return DispatchTarget(
        binding_id=f"id-{name}",
        name=name,
        capability=capability,
        channel_id="c",
        channel_name="360",
        protocol_family=family,
        preset=preset or ("qihu" if family != "ddg_search" else "ddg"),
        base_url=base_url,
        api_key=api_key,
        upstream_model="aiso-pro",
        params={},
        pricing_provider=pricing_provider,
    )


@pytest.fixture()
def targets(monkeypatch: pytest.MonkeyPatch):
    """把分发段换成测试给的绑定序列，adapter 换成按剧本回放的桩。"""

    def install(*targets: DispatchTarget, capability: str = "search") -> tuple[DispatchTarget, ...]:
        given = targets
        monkeypatch.setattr(dispatch, "capability_targets", lambda wanted: given if wanted == capability else ())
        return given

    monkeypatch.setitem(adapters.ADAPTERS, ("json_search", "qihu"), _Fake)
    monkeypatch.setitem(adapters.ADAPTERS, ("ddg_search", "ddg"), _Backup)
    _Fake.calls = []
    _Fake.fail = None
    _Fake.empty = None
    return install


@pytest.fixture()
def ledger(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    rows: list[dict] = []

    async def record(**row) -> None:
        rows.append(row)

    monkeypatch.setattr(dispatch, "record_external_api_call", record)
    return rows


@pytest.fixture()
def events(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """拿到 run 的 stream writer：记下分发层发的事件。"""
    import langgraph.config

    written: list[dict] = []
    monkeypatch.setattr(langgraph.config, "get_stream_writer", lambda: written.append)
    return written


@pytest.mark.asyncio
async def test_the_first_binding_answers_and_one_ledger_row_is_written(targets, ledger, events) -> None:
    targets(_target("360 智搜"), _target("DuckDuckGo 搜索", family="ddg_search", pricing_provider=None))

    result = await dispatch.run("search", lambda adapter: adapter.search("车厘子"))

    assert result.query == "车厘子" and _Fake.calls == [("360 智搜", "search")], "第一条通了就不碰第二条"
    assert [(row["provider"], row["method"], row["status"]) for row in ledger] == [("qihu_search", "web_search", "success")]
    extra = ledger[0]["extra"]
    assert (extra["binding"], extra["model"], extra["capability"]) == ("360 智搜", "aiso-pro", "search")
    assert isinstance(ledger[0]["elapsed_ms"], int) and events == [], "没有降级就不发事件"


@pytest.mark.asyncio
async def test_a_retryable_failure_moves_to_the_next_binding_which_answers(targets, ledger, events) -> None:
    targets(_target("360 智搜"), _target("DuckDuckGo 搜索", family="ddg_search", pricing_provider=None))
    _Fake.fail = (429, True)

    result = await dispatch.run("search", lambda adapter: adapter.search("q"))

    assert result.query == "q" and [name for name, _ in _Fake.calls] == ["360 智搜", "DuckDuckGo 搜索"], "429：换下一条绑定再试"
    assert [(row["status"], row["extra"]["binding"]) for row in ledger] == [("error", "360 智搜")], "DuckDuckGo 不进账本"
    assert (ledger[0]["extra"]["error"], ledger[0]["extra"]["status_code"]) == ("upstream 429", 429)
    assert [(event["type"], event["capability"], event["failed_binding"], event["next_binding"]) for event in events] == [("capability_fallback", "search", "360 智搜", "DuckDuckGo 搜索")], "降级要写 run 事件"


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["rate_limit_exceeded", "429", "quota_exceeded"])
async def test_a_rate_limit_inside_a_200_reply_moves_to_the_next_binding(targets, ledger, events, monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    """真 adapter + 分发层：上游把限流塞进 HTTP 200 的 body 时，与 HTTP 429 同一口径——换下一条绑定再试，
    而不是当场把整个能力带倒（下一条绑定是另一个渠道、另一把 key，很可能没被限）。"""
    monkeypatch.setattr(adapter_base, "_transport", httpx.MockTransport(lambda request: httpx.Response(200, json={"error": {"code": code, "message": "slow down"}})))
    targets(
        _target("DeepSeek 搜索", preset="deepseek", base_url="https://api.deepseek.com", api_key="test-key", pricing_provider="deepseek_search"),
        _target("DuckDuckGo 搜索", family="ddg_search", pricing_provider=None),
    )

    result = await dispatch.run("search", lambda adapter: adapter.search("车厘子"))

    assert result.items and [name for name, _ in _Fake.calls] == ["DuckDuckGo 搜索"], f"200 body 里的 {code}：第二条绑定接手（真 adapter 不进桩的调用表）"
    assert [(row["status"], row["extra"]["binding"], code in row["extra"]["error"]) for row in ledger] == [("error", "DeepSeek 搜索", True)], "第一条打过上游：记一行 error"
    assert [(event["type"], event["failed_binding"], event["next_binding"]) for event in events] == [("capability_fallback", "DeepSeek 搜索", "DuckDuckGo 搜索")], "降级要写 run 事件"


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "retryable"), [(429, True), (500, True), (503, True), (502, True), (504, True)])
async def test_only_infrastructure_failures_degrade(targets, ledger, events, status: int, retryable: bool) -> None:
    targets(_target("360 智搜"), _target("二"))
    _Fake.fail = (status, retryable)

    with pytest.raises(dispatch.CapabilityUnavailable):
        await dispatch.run("search", lambda adapter: adapter.search("q"))

    assert [name for name, _ in _Fake.calls] == ["360 智搜", "二"] and len(events) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
async def test_other_client_errors_stop_right_there(targets, ledger, events, status: int) -> None:
    targets(_target("360 智搜"), _target("二"))
    _Fake.fail = (status, False)

    with pytest.raises(AdapterError) as exc:
        await dispatch.run("search", lambda adapter: adapter.search("q"))

    assert exc.value.status_code == status
    assert [name for name, _ in _Fake.calls] == ["360 智搜"], "鉴权 / 参数问题是配置或请求本身的事：换一条绑定也不会好"
    assert [row["status"] for row in ledger] == ["error"] and events == []


@pytest.mark.asyncio
async def test_a_raw_exception_from_an_adapter_is_recorded_and_degrades_to_the_next_binding(targets, ledger, events, monkeypatch: pytest.MonkeyPatch) -> None:
    """adapter 冒出来的原始异常（上游 200 里的坏形状、第三方库的解析错误）不能以原始形态穿出：记一行 error、换下一条绑定。"""
    monkeypatch.setitem(adapters.ADAPTERS, ("json_search", "qihu"), _Raw)
    targets(_target("360 智搜"), _target("DuckDuckGo 搜索", family="ddg_search", pricing_provider=None))

    result = await dispatch.run("search", lambda adapter: adapter.search("q"))

    assert result.items, "第二条绑定照常接手"
    assert [name for name, _ in _Fake.calls] == ["360 智搜", "DuckDuckGo 搜索"]
    assert [(row["status"], row["extra"]["binding"]) for row in ledger] == [("error", "360 智搜")], "这一条绑定打过上游：账本要记一行"
    assert "ValueError" in ledger[0]["extra"]["error"]
    assert [event["type"] for event in events] == ["capability_fallback"]


@pytest.mark.asyncio
async def test_raw_exceptions_from_every_binding_end_in_capability_unavailable(targets, ledger, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(adapters.ADAPTERS, ("json_search", "qihu"), _Raw)
    targets(_target("一"), _target("二"))

    with pytest.raises(dispatch.CapabilityUnavailable) as exc:
        await dispatch.run("search", lambda adapter: adapter.search("q"))

    assert [name for name, _ in _Fake.calls] == ["一", "二"]
    assert [row["status"] for row in ledger] == ["error", "error"]
    assert all(isinstance(error, AdapterError) and error.retryable for _, error in exc.value.failures), "原始异常翻成可降级的 AdapterError 再往外报"


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [asyncio.CancelledError(), KeyboardInterrupt()])
async def test_base_exceptions_are_not_swallowed(targets, ledger, monkeypatch: pytest.MonkeyPatch, raw: BaseException) -> None:
    """取消与中断不是「这条绑定调不通」：CancelledError / KeyboardInterrupt 必须照常穿出，不记账、不换绑定。"""
    monkeypatch.setitem(adapters.ADAPTERS, ("json_search", "qihu"), _Raw)
    monkeypatch.setattr(_Raw, "raw", raw)
    targets(_target("一"), _target("二"))

    with pytest.raises(type(raw)):
        await dispatch.run("search", lambda adapter: adapter.search("q"))

    assert [name for name, _ in _Fake.calls] == ["一"] and ledger == []


@pytest.mark.asyncio
async def test_at_most_two_bindings_are_tried(targets, ledger, events) -> None:
    targets(_target("一"), _target("二"), _target("三"))
    _Fake.fail = (503, True)

    with pytest.raises(dispatch.CapabilityUnavailable) as exc:
        await dispatch.run("search", lambda adapter: adapter.search("q"))

    assert [name for name, _ in _Fake.calls] == ["一", "二"], "最多 2 条"
    assert [(name, error.status_code) for name, error in exc.value.failures] == [("一", 503), ("二", 503)], "两条各自为什么失败要带出来"
    assert len(ledger) == 2 and len(events) == 1, "第三条没被试到，也就不为它发降级事件"


@pytest.mark.asyncio
async def test_without_any_enabled_binding_it_says_so(targets, ledger) -> None:
    targets()

    with pytest.raises(dispatch.CapabilityUnavailable, match="没有启用"):
        await dispatch.run("search", lambda adapter: adapter.search("q"))

    assert _Fake.calls == [] and ledger == []


@pytest.mark.asyncio
async def test_an_unmetered_binding_writes_no_ledger_row(targets, ledger) -> None:
    targets(_target("DuckDuckGo 搜索", pricing_provider=None))

    await dispatch.run("search", lambda adapter: adapter.search("q"))

    assert ledger == [], "无密钥的免费实现不进成本账本"


@pytest.mark.asyncio
async def test_a_missing_stream_writer_does_not_break_the_fallback(targets, ledger, monkeypatch: pytest.MonkeyPatch) -> None:
    import langgraph.config

    def no_writer():
        raise RuntimeError("no stream context")

    monkeypatch.setattr(langgraph.config, "get_stream_writer", no_writer)
    targets(_target("360 智搜"), _target("二"))
    _Fake.fail = (503, True)

    with pytest.raises(dispatch.CapabilityUnavailable):
        await dispatch.run("search", lambda adapter: adapter.search("q"))

    assert [name for name, _ in _Fake.calls] == ["360 智搜", "二"], "发不出 run 事件不妨碍换下一条绑定"


@pytest.mark.parametrize(
    ("capability", "call", "method", "quantity"),
    [
        ("search", lambda adapter: adapter.search("q"), "web_search", None),
        ("fetch", lambda adapter: adapter.fetch("https://a.example"), "web_fetch", ("page", 1)),
        ("asr", lambda adapter: adapter.transcribe(DocumentInput(data=b"x")), "transcribe", ("duration", 4.2)),
        ("ocr", lambda adapter: adapter.recognize(DocumentInput(data=b"x")), "recognize", ("page", 3)),
    ],
)
@pytest.mark.asyncio
async def test_every_capability_writes_its_own_ledger_method_and_quantity(targets, ledger, capability: str, call, method: str, quantity) -> None:
    """``per_page`` / ``per_second`` 价目按 metadata 里的 page / duration 计。"""
    targets(_target("绑定-甲", capability=capability), capability=capability)

    await dispatch.run(capability, call)

    (row,) = ledger
    assert (row["provider"], row["method"], row["status"]) == ("qihu_search", method, "success")
    if quantity is not None:
        assert row["extra"][quantity[0]] == quantity[1]


@pytest.mark.parametrize(
    ("capability", "family", "call", "empty", "method", "quantity"),
    [
        ("asr", "json_asr", lambda adapter: adapter.transcribe(DocumentInput(data=b"x")), EmptyResult("没有识别出任何内容。", duration_ms=3000), "transcribe", {"duration": 3.0}),
        ("fetch", "chat_browser", lambda adapter: adapter.fetch("https://a.example"), EmptyResult("网页分析没有读到正文。", pages=1), "web_fetch", {"page": 1}),
        ("search", "json_search", lambda adapter: adapter.search("q"), EmptyResult("没有找到任何结果。"), "web_search", {}),
    ],
)
@pytest.mark.asyncio
async def test_an_empty_result_is_a_successful_billed_call_not_an_upstream_error(targets, ledger, events, monkeypatch: pytest.MonkeyPatch, capability: str, family: str, call, empty: EmptyResult, method: str, quantity: dict) -> None:
    """静音识别、没读到正文的网页分析、没有结果的搜索：上游调用是成功的、也计费，只是没有内容。账本记一行成功并标上
    ``empty``、用量照记（成本估算只认成功行），不挂错误文案；再换下一条绑定，降级事件照发。"""
    monkeypatch.setitem(adapters.ADAPTERS, (family, "qihu"), _Fake)
    targets(_target("绑定-甲", family=family, pricing_provider=f"qihu_{capability}", capability=capability), _target("绑定-乙", family="ddg_search", pricing_provider=None, capability=capability), capability=capability)
    _Fake.empty = empty

    await dispatch.run(capability, call)

    assert [name for name, _ in _Fake.calls] == ["绑定-甲", "绑定-乙"], "空结果值得换下一条绑定再试"
    (row,) = ledger
    assert (row["provider"], row["method"], row["status"]) == (f"qihu_{capability}", method, "success"), "记成成功：成本页不该出现一条并不存在的「上游错误」，这次调用的花费也要算进去"
    extra = row["extra"]
    assert extra["empty"] is True and "error" not in extra and "status_code" not in extra
    assert {key: extra[key] for key in quantity} == quantity, "计费用量照记"
    assert [(event["type"], event["capability"], event["failed_binding"], event["next_binding"]) for event in events] == [("capability_fallback", capability, "绑定-甲", "绑定-乙")], "降级事件照发：换过绑定要看得见"


@pytest.mark.asyncio
async def test_when_the_only_binding_comes_back_empty_the_failures_say_it_was_empty(targets, ledger) -> None:
    """工具层据此回「没有结果」而不是「服务不可用」：failures 里带着 EmptyResult 本身。"""
    targets(_target("绑定-甲"))
    _Fake.empty = EmptyResult("没有找到任何结果。")

    with pytest.raises(dispatch.CapabilityUnavailable) as unavailable:
        await dispatch.run("search", lambda adapter: adapter.search("q"))

    assert [(name, type(error)) for name, error in unavailable.value.failures] == [("绑定-甲", EmptyResult)]
    assert [(row["status"], row["extra"]["empty"]) for row in ledger] == [("success", True)]


def test_the_ledger_methods_are_the_ones_the_media_types_know() -> None:
    from app.gateway._shared.media_constants import METHOD_TO_MEDIA_TYPE

    assert {capability: METHOD_TO_MEDIA_TYPE[method] for capability, method in dispatch.LEDGER_METHODS.items()} == {"search": "search", "fetch": "fetch", "asr": "asr", "ocr": "ocr"}


@pytest.mark.asyncio
async def test_a_binding_whose_adapter_is_not_wired_yields_to_the_next_one(targets, ledger, events) -> None:
    """「不限预设」的组合（Reader 抓取）可以让管理员挑一个没登记 adapter 的预设。这条绑定调不了就换下一条——
    不让「调用尚未接入」以原始形态穿出分发层、把整个能力带倒。"""
    unwired = _target("Reader × 360", family="reader_fetch", pricing_provider=None)  # ("reader_fetch", "qihu") 没登记 adapter
    targets(unwired, _target("DuckDuckGo 搜索", family="ddg_search", pricing_provider=None))

    result = await dispatch.run("search", lambda adapter: adapter.search("车厘子"))

    assert result.query == "车厘子" and [name for name, _ in _Fake.calls] == ["DuckDuckGo 搜索"]
    assert ledger == [], "没打上游，不记账"
    assert [(event["type"], event["failed_binding"], event["next_binding"]) for event in events] == [("capability_fallback", "Reader × 360", "DuckDuckGo 搜索")]
    assert "调用尚未接入" in events[0]["reason"]


@pytest.mark.asyncio
async def test_when_the_only_binding_is_not_wired_the_capability_says_so(targets, ledger) -> None:
    targets(_target("Reader × 360", family="reader_fetch", pricing_provider=None))

    with pytest.raises(dispatch.CapabilityUnavailable) as unavailable:
        await dispatch.run("search", lambda adapter: adapter.search("车厘子"))

    assert [name for name, _ in unavailable.value.failures] == ["Reader × 360"] and "调用尚未接入" in str(unavailable.value)
    assert (_Fake.calls, ledger) == ([], [])
