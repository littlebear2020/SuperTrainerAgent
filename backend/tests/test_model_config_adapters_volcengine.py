"""model-config 批次 4：豆包的三个 adapter（请求构造 / 响应解析 / 错误语义 / realtime 会话）。

对应计划验证清单「adapter：每个协议族的请求构造与响应解析（mock + 录制的响应样本）」。样本取自火山引擎的接口文档
与官方的本地文件示例：网页搜索 ``POST /search_api/web_search``、网页解析 ``POST /search_api/fetch``（都是 Bearer，
业务错误走 HTTP 200 的 ``ResponseMetadata.Error``）、实时语音识别
``wss://openspeech.bytedance.com/api/v3/speech-to-text/realtime``（握手头 ``X-Api-Key``）。全部走 ``httpx.MockTransport``
与打桩的 WebSocket / ffmpeg，不打真实上游。

测试里的密钥值都是现场生成的占位串。
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
import secrets as pysecrets
import struct
import time
import uuid
from typing import Any

import httpx
import pytest
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.http11 import Response

from app.gateway.model_config import adapters
from app.gateway.model_config.adapters import asr_volcengine, fetch_volcengine, media, search_volcengine, ws
from app.gateway.model_config.adapters.base import AdapterError, AudioInput, EmptyResult, FetchResult, SearchItem, SearchResult, Transcript, Utterance, Word
from app.gateway.model_config.materialize import DispatchTarget
from app.gateway.model_config.schemas import JSON_FETCH, JSON_SEARCH, WS_ASR

KEY = "volc-" + pysecrets.token_hex(12)
SEARCH_BASE_URL = "https://open.feedcoopapi.com"
OPENSPEECH = "https://openspeech.bytedance.com"
REALTIME_URL = "wss://openspeech.bytedance.com/api/v3/speech-to-text/realtime"


def _target(family: str, preset: str, *, capability: str, upstream_model: str, params: dict | None = None, base_url: str) -> DispatchTarget:
    return DispatchTarget(
        binding_id="b-1",
        name=f"绑定-{family}",
        capability=capability,
        channel_id="c-1",
        channel_name="豆包",
        protocol_family=family,
        preset=preset,
        base_url=base_url,
        api_key=KEY,
        upstream_model=upstream_model,
        params=params or {},
        pricing_provider="doubao_" + capability,
    )


def _client(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def _wav(seconds: float = 0.5, *, rate: int = 16000, channels: int = 1, bits: int = 16, audio_format: int = 1) -> bytes:
    """一段（近似的）静音 WAV：头按参数写（44 字节），时长够算。"""
    block_align = channels * bits // 8
    payload = b"\x00" * int(rate * seconds) * block_align
    fmt_chunk = struct.pack("<IHHIIHH", 16, audio_format, channels, rate, rate * block_align, block_align, bits)
    return b"RIFF" + struct.pack("<I", 36 + len(payload)) + b"WAVEfmt " + fmt_chunk + b"data" + struct.pack("<I", len(payload)) + payload


async def _no_executor(fn, *args, **kwargs):
    """替掉专用线程池：直接在事件循环里跑同步函数。"""
    return fn(*args, **kwargs)


# ---------------------------------------------------------------------------
# 登记处
# ---------------------------------------------------------------------------


def test_the_volcengine_adapters_are_registered_under_their_presets() -> None:
    assert adapters.lookup(JSON_SEARCH, "volcengine_search") is search_volcengine.SearchVolcengineAdapter
    assert adapters.lookup(JSON_FETCH, "volcengine_search") is fetch_volcengine.FetchVolcengineAdapter
    assert adapters.lookup(WS_ASR, "volcengine") is asr_volcengine.ASRVolcengineAdapter, "实时识别挂在既有的 openspeech 预设下：同一类 API Key、同一个主机"


@pytest.mark.asyncio
async def test_an_adapter_only_implements_its_own_protocol() -> None:
    nothing = _client(lambda request: pytest.fail("不该发请求"))
    with pytest.raises(AdapterError, match="不支持"):
        await search_volcengine.SearchVolcengineAdapter(_target("json_search", "volcengine_search", capability="search", upstream_model="x", base_url=SEARCH_BASE_URL), transport=nothing).fetch("https://a.example")
    with pytest.raises(AdapterError, match="不支持"):
        await fetch_volcengine.FetchVolcengineAdapter(_target("json_fetch", "volcengine_search", capability="fetch", upstream_model="x", base_url=SEARCH_BASE_URL), transport=nothing).search("q")


# ---------------------------------------------------------------------------
# 网页搜索 POST /search_api/web_search
# ---------------------------------------------------------------------------

_ITEM = {
    "Id": "5f4408b2",
    "SortId": 1,
    "Title": "Example Domain",
    "SiteName": "Example",
    "Url": "https://example.com/",
    "Snippet": "snip " * 40,
    "Summary": "the summary",
    "Content": "the page body",
    "PublishTime": "2026-08-22T09:16:00+08:00",
    "AuthInfoDes": "正常权威",
    "AuthInfoLevel": 2,
}


def _search_response(items: list | None = None) -> dict[str, Any]:
    items = [_ITEM] if items is None else items
    return {
        "ResponseMetadata": {"RequestId": "req-1", "Action": "WebSearch", "Version": "2025-01-01", "Service": "volc_torchlight_api", "Region": "cn-beijing"},
        "Result": {"ResultCount": len(items), "WebResults": items, "SearchContext": {"OriginQuery": "q", "SearchType": "web"}, "TimeCost": 372, "LogId": "req-1", "CardResults": None},
    }


def _search(params: dict | None = None, handler=None, base_url: str = SEARCH_BASE_URL) -> search_volcengine.SearchVolcengineAdapter:
    return search_volcengine.SearchVolcengineAdapter(
        _target("json_search", "volcengine_search", capability="search", upstream_model="豆包搜索", params=params, base_url=base_url), transport=_client(handler or (lambda request: httpx.Response(200, json=_search_response())))
    )


@pytest.mark.asyncio
async def test_search_posts_the_query_with_the_bearer_key_and_reads_the_summary() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(path=request.url.path, auth=request.headers.get("authorization"), body=json.loads(request.content))
        return httpx.Response(200, json=_search_response())

    result = await _search(handler=handler).search("北京游玩攻略", max_results=5)

    assert (seen["path"], seen["auth"]) == ("/search_api/web_search", f"Bearer {KEY}")
    assert seen["body"] == {"Query": "北京游玩攻略", "SearchType": "web", "Count": 5, "Filter": {"NeedUrl": True}}, "上游模型一栏只是显示名，不进请求；强制要有链接（滤掉没有落地页的如意卡片）"
    assert KEY not in json.dumps(seen["body"], ensure_ascii=False), "密钥只走请求头"
    assert [(item.title, item.url, item.content) for item in result.items] == [("Example Domain", "https://example.com/", "the summary")], "给模型读的是 Summary（上游推荐给大模型场景），不是只够列表展示的 Snippet"


@pytest.mark.asyncio
async def test_search_asks_for_the_page_body_and_site_filters_when_the_binding_says_so() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=_search_response())

    params = {"content_format": "markdown", "sites": "example.com, docs.example.com ,", "need_content": True, "query_rewrite": True, "count": 3}

    result = await _search(params, handler).search("q", max_results=10)

    assert seen["body"]["Count"] == 3, "绑定上的条数上限与调用方要的取小"
    assert seen["body"]["Filter"] == {"NeedUrl": True, "NeedContent": True, "Sites": "example.com|docs.example.com"}, "绑定参数是一个逗号分隔的字符串；发给上游时用竖线拼，空白项丢掉"
    assert seen["body"]["ContentFormats"] == "markdown" and seen["body"]["QueryControl"] == {"QueryRewrite": True}
    assert result.items[0].content == "the page body", "要了正文格式：正文才是给模型读的那一份"


@pytest.mark.asyncio
@pytest.mark.parametrize(("params", "max_results", "count"), [({}, 60, 50), ({"count": 0}, 5, 5), ({"count": 500}, 60, 50), ({"count": 7}, 10, 7), ({"count": 7}, 3, 3), ({"count": 0}, 0, 1)])
async def test_search_count_stays_inside_what_the_upstream_accepts(params: dict, max_results: int, count: int) -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=_search_response())

    await _search(params, handler).search("q", max_results=max_results)

    assert seen["body"]["Count"] == count, "上游最多 50 条、至少 1 条"


@pytest.mark.asyncio
async def test_an_empty_search_is_an_empty_result() -> None:
    """一家搜索引擎回了空的结果列表，就是「没有结果」的确定性答复：不换下一条绑定（与 360 智搜、DeepSeek 同一个口径）。"""
    result = await _search(handler=lambda request: httpx.Response(200, json=_search_response(items=[]))).search("q")

    assert result == SearchResult(query="q", items=())


@pytest.mark.asyncio
async def test_entries_without_a_url_are_dropped() -> None:
    items: list[Any] = [{"Title": "no url", "Snippet": "s"}, "not a dict", {"Title": "ok", "Url": "https://a.example/", "Snippet": "   "}, {"Title": "t", "Url": "https://b.example/", "Snippet": "short", "Summary": "longer"}]

    result = await _search(handler=lambda request: httpx.Response(200, json=_search_response(items))).search("q")

    assert result.items == (SearchItem(title="ok", url="https://a.example/", content=""), SearchItem(title="t", url="https://b.example/", content="longer")), "没有链接的条目丢掉；内容取 Summary，没有再退 Snippet"


@pytest.mark.asyncio
async def test_a_query_over_the_limit_is_left_to_the_next_binding() -> None:
    """超过 100 个字符是这条渠道的上限：别的搜索渠道上限不同（甚至没有），值得换下一条绑定。"""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["Query"])
        return httpx.Response(200, json=_search_response(items=[]))

    with pytest.raises(AdapterError, match="100") as refused:
        await _search(handler=handler).search("长" * 101)

    assert refused.value.retryable is True, "在发请求之前就拦下，但交给下一条绑定"
    assert seen == []
    await _search(handler=handler).search("  " + "短" * 100 + "  ")
    assert seen == ["短" * 100], "strip 之后刚好到上限（带空白的 104 个字符）不拦；发出去的是 strip 之后的搜索词"


@pytest.mark.asyncio
@pytest.mark.parametrize("web_results", ["x", {"a": 1}, 123, True])
async def test_a_reply_whose_result_list_is_not_a_list_is_a_failure_not_an_empty_search(web_results: Any) -> None:
    """缺 ``Result`` 的信封不当成「没有结果」，``WebResults`` 不是数组也一样：结构坏了是失败，不记成一次成功的空搜索。"""
    payload = {"ResponseMetadata": {"RequestId": "r"}, "Result": {"ResultCount": 1, "WebResults": web_results}}

    with pytest.raises(AdapterError) as exc:
        await _search(handler=lambda request: httpx.Response(200, json=payload)).search("q")

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)


@pytest.mark.asyncio
async def test_a_blank_query_is_refused_before_the_call() -> None:
    for blank in ("", "   ", "\n\t"):
        with pytest.raises(AdapterError, match="不能为空") as refused:
            await _search().search(blank)

        assert refused.value.retryable is False, "空搜索词换一条绑定也不会好"


@pytest.mark.asyncio
@pytest.mark.parametrize(("code", "retryable"), [(10500, True), (700429, True), (10400, False), (10402, False), (10403, False), (10406, False), (10409, False), (10412, False)])
async def test_search_api_errors_inside_a_200_reply_follow_the_fallback_rule(code: int, retryable: bool) -> None:
    """业务错误走 HTTP 200：参数 / 权限 / 额度 / 套餐的问题换一条绑定也不会好；只有内部错误与限流值得换。"""
    payload = {"ResponseMetadata": {"RequestId": "r", "Error": {"CodeN": code, "Code": str(code), "Message": f"denied: Bearer {KEY}"}}, "Result": None}

    with pytest.raises(AdapterError, match=str(code)) as exc:
        await _search(handler=lambda request: httpx.Response(200, json=payload)).search("q")

    assert (exc.value.retryable, KEY in str(exc.value)) == (retryable, False), "上游回显里带着密钥也先擦掉"


@pytest.mark.asyncio
@pytest.mark.parametrize(("error", "retryable"), [({"Code": "700429", "Message": "slow down"}, True), ({"CodeN": "10400", "Message": "bad"}, False), ({"Code": "", "Message": "no code"}, False), ("not an object", False)])
async def test_an_error_object_is_read_however_the_upstream_writes_it(error: Any, retryable: bool) -> None:
    payload = {"ResponseMetadata": {"RequestId": "r", "Error": error}, "Result": None}

    with pytest.raises(AdapterError, match="搜索接口") as exc:
        await _search(handler=lambda request: httpx.Response(200, json=payload)).search("q")

    assert exc.value.retryable is retryable


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [None, {"Result": {}}, {"ResponseMetadata": {}, "Result": None}, {"ResponseMetadata": "x"}, {"ResponseMetadata": {"RequestId": "r"}}, ["not", "a", "dict"]])
async def test_a_reply_without_a_result_is_a_failure_not_an_empty_search(payload: Any) -> None:
    with pytest.raises(AdapterError) as exc:
        await _search(handler=lambda request: httpx.Response(200, json=payload)).search("q")

    assert (exc.value.retryable, exc.value.status_code) == (True, 502), "没有 Result 的信封不能当成「没有结果」"


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "retryable"), [(429, True), (503, True), (408, True), (400, False), (401, False), (403, False)])
async def test_search_http_errors_follow_the_fallback_rule(status: int, retryable: bool) -> None:
    with pytest.raises(AdapterError) as exc:
        await _search(handler=lambda request: httpx.Response(status, text=f"denied: Bearer {KEY}")).search("q")

    assert (exc.value.status_code, exc.value.retryable, KEY in str(exc.value)) == (status, retryable, False)


@pytest.mark.asyncio
async def test_a_base_url_that_already_contains_the_api_path_is_not_doubled() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, json=_search_response(items=[]))

    for base in (SEARCH_BASE_URL, SEARCH_BASE_URL + "/", SEARCH_BASE_URL + "/search_api", SEARCH_BASE_URL + "/search_api/web_search"):
        await _search(handler=handler, base_url=base).search("q")

    assert seen == ["/search_api/web_search"] * 4, "管理员照接口文档把路径填进来也不重复"
    assert _search().endpoint == SEARCH_BASE_URL + "/search_api/web_search"


# ---------------------------------------------------------------------------
# 网页解析 POST /search_api/fetch
# ---------------------------------------------------------------------------


def _fetch_response(**data: Any) -> dict[str, Any]:
    return {
        "ResponseMetadata": {"RequestId": "r", "Action": "Fetch", "Version": "2025-01-01", "Service": "volc_torchlight_api", "Region": "cn-north-1"},
        "Result": {"Data": {"StatusCode": 200, "Url": "https://www.example.com/article", "RedirectedUrl": None, "Title": "示例网页标题", "PublishTime": 1788496200, "ContentText": "示例网页正文内容", **data}, "LogId": "r"},
    }


def _fetch(handler=None) -> fetch_volcengine.FetchVolcengineAdapter:
    return fetch_volcengine.FetchVolcengineAdapter(
        _target("json_fetch", "volcengine_search", capability="fetch", upstream_model="豆包网页解析", base_url=SEARCH_BASE_URL), transport=_client(handler or (lambda request: httpx.Response(200, json=_fetch_response())))
    )


@pytest.mark.asyncio
async def test_fetch_posts_the_url_and_returns_the_page_text() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(path=request.url.path, auth=request.headers.get("authorization"), body=json.loads(request.content))
        return httpx.Response(200, json=_fetch_response())

    result = await _fetch(handler).fetch("https://www.example.com/article")

    assert (seen["path"], seen["auth"], seen["body"]) == ("/search_api/fetch", f"Bearer {KEY}", {"Url": "https://www.example.com/article"}), "一次一个地址；上游模型一栏只是显示名"
    assert result == FetchResult(text="# 示例网页标题\n\n示例网页正文内容", pages=1), "标题以一级标题放在正文前面，与 DeepSeek 抓取同一个形状"


@pytest.mark.asyncio
async def test_fetch_does_not_prefix_the_title_when_the_body_already_starts_with_a_heading() -> None:
    result = await _fetch(handler=lambda request: httpx.Response(200, json=_fetch_response(ContentText="# 示例网页标题\n\n正文第一段"))).fetch("https://www.example.com/article")

    assert result.text == "# 示例网页标题\n\n正文第一段", "正文自己带一级标题时不重复加"


@pytest.mark.asyncio
async def test_fetch_truncates_like_the_reader_tools() -> None:
    result = await _fetch(handler=lambda request: httpx.Response(200, json=_fetch_response(ContentText="正" * 6000))).fetch("https://www.example.com/article")

    assert len(result.text) == fetch_volcengine.MAX_CHARS == 4096 and result.text.startswith("# 示例网页标题"), "与 Jina / InfoQuest、360、DeepSeek 同一个上限"


@pytest.mark.asyncio
@pytest.mark.parametrize("content", ["", "   \n", None])
async def test_a_page_without_body_is_an_empty_page_that_is_still_billed(content: Any) -> None:
    """网页访问成功却没有正文（要 JavaScript 才能渲染、或本身没有正文）：这次调用是计费的，按一页记账，交给下一条绑定再抓。"""
    with pytest.raises(EmptyResult) as empty:
        await _fetch(handler=lambda request: httpx.Response(200, json=_fetch_response(Title=None, PublishTime=None, ContentText=content))).fetch("https://www.example.com/article")

    assert empty.value.pages == 1 and empty.value.retryable is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "retryable"), [(404, True), (500, True), (503, True), (429, True), (403, False), (401, False), (410, False)])
async def test_a_target_page_error_is_left_to_the_next_binding_only_when_another_reader_might_succeed(status: int, retryable: bool) -> None:
    """目标网页自己回的错误码（``Data.StatusCode``），与接口错误分开看：404 是「这个实现没拿到可用内容」；403 是目标站拒绝访问，不绕。"""
    with pytest.raises(AdapterError, match=str(status)) as exc:
        await _fetch(handler=lambda request: httpx.Response(200, json=_fetch_response(StatusCode=status, Title=None, ContentText=None))).fetch("https://www.example.com/gone")

    assert (exc.value.retryable, exc.value.status_code) == (retryable, status)


@pytest.mark.asyncio
@pytest.mark.parametrize(("code", "retryable"), [(10502, True), (10500, True), (700429, True), (10413, False), (10409, False), (10406, False), (10403, False)])
async def test_fetch_api_errors_inside_a_200_reply_follow_the_fallback_rule(code: int, retryable: bool) -> None:
    """10413 是 robots / 合规校验拒绝：换 URL，不对同一个地址重试；10409 是订阅套餐的 Key 调不了这个接口。"""
    payload = {"ResponseMetadata": {"RequestId": "r", "Error": {"CodeN": code, "Code": str(code), "Message": "no"}}, "Result": None}

    with pytest.raises(AdapterError, match=str(code)) as exc:
        await _fetch(handler=lambda request: httpx.Response(200, json=payload)).fetch("https://www.example.com/article")

    assert exc.value.retryable is retryable


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"ResponseMetadata": {"RequestId": "r"}, "Result": None},
        {"ResponseMetadata": {"RequestId": "r"}, "Result": {"LogId": "r"}},
        {"ResponseMetadata": {"RequestId": "r"}, "Result": {"Data": "not a dict"}},
        {"ResponseMetadata": {"RequestId": "r"}, "Result": {"Data": {"StatusCode": 200, "ContentText": 12}}},
    ],
)
async def test_a_fetch_reply_without_usable_data_is_a_broken_envelope(payload: Any) -> None:
    with pytest.raises(AdapterError) as exc:
        await _fetch(handler=lambda request: httpx.Response(200, json=payload)).fetch("https://www.example.com/article")

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)


# ---------------------------------------------------------------------------
# 实时语音识别 wss://openspeech.bytedance.com/api/v3/speech-to-text/realtime
# ---------------------------------------------------------------------------

_DISCONNECT = ConnectionClosed(None, None)
_EOF = StopAsyncIteration()


class _RealtimeServer:
    """按官方示例回放一路 realtime 会话：收到 ``session.create`` 回 ``session.created``；收到 ``session.close`` 后把 ``replies``
    一帧帧发回去，最后发 ``session.closed``。

    ``acknowledge=False``：不回 ``session.created``（上游迟迟不确认建会话）。``after_create``：建会话之后立刻发的帧
    （``error`` / ``session.failed`` / 提前的 ``session.closed`` / 认不出的帧）。``hang=True``：音频发完后上游不收尾。
    ``drop=True``：没发 ``session.closed`` 就断开。``eof=True``：没发 ``session.closed`` 就正常关流。
    ``on_connect``：连接一建立就发的帧（建会话的确认之前）。``fail_after_chunks`` + ``mid_stream``：收到第 N 包音频时回的帧。
    """

    def __init__(
        self,
        *,
        replies: list[dict[str, Any]] | None = None,
        acknowledge: bool = True,
        after_create: Any = None,
        hang: bool = False,
        drop: bool = False,
        eof: bool = False,
        stall: bool = False,
        on_connect: Any = None,
        fail_after_chunks: int | None = None,
        mid_stream: Any = None,
    ) -> None:
        self.replies = replies if replies is not None else []
        self.acknowledge = acknowledge
        self.after_create = after_create
        self.hang, self.drop, self.eof, self.stall = hang, drop, eof, stall
        self.on_connect, self.fail_after_chunks, self.mid_stream = on_connect, fail_after_chunks, mid_stream
        self.chunks_received = 0
        #: 连接是否已经关掉（``__aexit__`` 跑过）
        self.exited = False
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.sent: list[dict[str, Any]] = []
        self.audio_sent = 0
        #: (事件类型, 收到时刻)：验发包节奏用
        self.stamps: list[tuple[str, float]] = []

    async def __aenter__(self) -> _RealtimeServer:
        if self.on_connect is not None:
            await self.incoming.put(self.on_connect)
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        self.exited = True

    async def send(self, message: str) -> None:
        event = json.loads(message)
        self.sent.append(event)
        kind = event.get("type")
        self.stamps.append((kind, time.monotonic()))
        if kind == "session.create":
            if self.acknowledge:
                await self.incoming.put(json.dumps({"type": "session.created", "event_id": "srv-1", "session": {"id": "sess-1"}}))
            if self.after_create is not None:
                await self.incoming.put(self.after_create)
        elif kind == "input_audio_buffer.append":
            self.audio_sent += len(base64.b64decode(event["audio"]))
            self.chunks_received += 1
            if self.stall:
                await asyncio.Event().wait()  # 发包卡死：只有整个会话的预算能救
            if self.fail_after_chunks is not None and self.chunks_received == self.fail_after_chunks:
                await self.incoming.put(self.mid_stream)
        elif kind == "session.close":
            for reply in self.replies:
                await self.incoming.put(json.dumps(reply))
            if self.drop:
                await self.incoming.put(_DISCONNECT)
            elif self.eof:
                await self.incoming.put(_EOF)
            elif not self.hang:
                await self.incoming.put(json.dumps({"type": "session.closed", "event_id": "srv-9"}))

    def __aiter__(self) -> _RealtimeServer:
        return self

    async def __anext__(self) -> Any:
        item = await self.incoming.get()
        if isinstance(item, BaseException):
            raise item
        return item


_SPEECH = [
    {"type": "input_audio_buffer.speech_started", "event_id": "srv-2", "item_id": "i-1", "audio_start_ms": 120},
    {"type": "conversation.item.input_audio_transcription.partial", "event_id": "srv-3", "item_id": "i-1", "content_index": 0, "partial_transcript": "你", "words": [], "usage": {"type": "duration", "audio_duration_ms": 300}},
    {"type": "input_audio_buffer.speech_stopped", "event_id": "srv-4", "item_id": "i-1", "audio_end_ms": 480},
    {"type": "conversation.item.input_audio_transcription.completed", "event_id": "srv-5", "item_id": "i-1", "content_index": 0, "transcript": "你好。", "words": [], "usage": {"type": "duration", "audio_duration_ms": 480}},
]


def _asr(params: dict | None = None, base_url: str = OPENSPEECH) -> asr_volcengine.ASRVolcengineAdapter:
    return asr_volcengine.ASRVolcengineAdapter(_target("ws_asr", "volcengine", capability="asr", upstream_model="豆包实时识别", params=params, base_url=base_url), transport=_client(lambda request: pytest.fail("WS 传输不该发 HTTP 请求")))


def _patch_realtime(monkeypatch: pytest.MonkeyPatch, **server_kwargs: Any) -> tuple[_RealtimeServer, list[tuple[str, dict[str, str]]]]:
    """把 WS 连接换成假服务端；返回 (服务端, 每次连接拿到的 (url, headers))。"""
    server = _RealtimeServer(**server_kwargs)
    opened: list[tuple[str, dict[str, str]]] = []

    def fake_connect(url: str, headers: dict[str, str]) -> _RealtimeServer:
        opened.append((url, headers))
        return server

    monkeypatch.setattr(asr_volcengine, "connect", fake_connect)
    return server, opened


def _sent_audio(server: _RealtimeServer) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """(session.create, 音频包…, session.close)。"""
    create, *rest = server.sent
    return create, [event for event in rest if event["type"] == "input_audio_buffer.append"], rest[-1]


@pytest.mark.asyncio
async def test_transcribe_creates_a_session_streams_raw_pcm_and_reads_until_the_session_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    server, opened = _patch_realtime(monkeypatch, replies=_SPEECH)

    result = await _asr({"delay": "low", "silence_duration_ms": 600, "show_words_timestamps": True}).transcribe(AudioInput(data=_wav(0.5), suffix=".wav"))

    assert opened == [(REALTIME_URL, {"X-Api-Key": KEY})], "鉴权走握手头 X-Api-Key（不带 Bearer），密钥不进 URL"
    create, appends, close = _sent_audio(server)
    assert close["type"] == "session.close", "音频发完才请求收尾"
    assert create["type"] == "session.create"
    assert create["session"] == {
        "id": create["session"]["id"],
        "type": "transcription",
        "audio": {"input": {"format": {"type": "pcm", "rate": 16000}, "transcription": {"model": "seed-asr-realtime-2.0", "delay": "low"}, "turn_detection": {"type": "server_vad", "silence_duration_ms": 600}}},
    }, "嵌套照官方示例：transcription 与 turn_detection 都在 session.audio.input 下面（文档的平铺写法不对）"
    assert create["extension"] == {"request": {"enable_itn": True, "enable_punc": True, "show_words_timestamps": True}}
    uuid.UUID(create["session"]["id"])
    assert all(event.get("event_id") for event in server.sent), "会话 id 是 UUID；每条上行事件带自己的 event_id，上游的报错能关联回来"
    assert KEY not in json.dumps(server.sent, ensure_ascii=False)
    assert [len(base64.b64decode(event["audio"])) for event in appends] == [3200] * 5, "16 kHz、16 位、单声道：100 毫秒一包是 3200 字节，0.5 秒的录音是 5 包"
    assert b"".join(base64.b64decode(event["audio"]) for event in appends) == _wav(0.5)[44:], "本来就是合规的 PCM WAV：去掉 44 字节的头原样发，不过 ffmpeg"
    assert result == Transcript(text="你好。", utterances=(Utterance(text="你好。", start_ms=120, end_ms=480),), duration_ms=480), "句的起止取 speech_started / speech_stopped 给的音频位置；上游没给字词时间戳就只有句级"


@pytest.mark.asyncio
async def test_word_timestamps_are_used_only_when_asked_for_and_only_when_the_upstream_gives_them(monkeypatch: pytest.MonkeyPatch) -> None:
    words = [{"text": "你", "start_ms": 120.5, "end_ms": 300}, {"text": "好", "start_ms": 300, "end_ms": 480}, "not a dict", {"text": "坏", "start_ms": "x", "end_ms": 5}]
    completed = {**_SPEECH[-1], "words": words}
    _patch_realtime(monkeypatch, replies=[_SPEECH[0], completed])
    asked = await _asr({"show_words_timestamps": True}).transcribe(AudioInput(data=_wav(0.5), suffix=".wav"))
    assert asked.utterances[0].words == (Word(text="你", start_ms=120, end_ms=300), Word(text="好", start_ms=300, end_ms=480)), "认不出形状的条目跳过"

    _patch_realtime(monkeypatch, replies=[_SPEECH[0], completed])
    default = await _asr().transcribe(AudioInput(data=_wav(0.5), suffix=".wav"))
    assert default.utterances[0].words == (), "没打开 show_words_timestamps：只用句级（计划：字词时间戳未确认前字幕链只用段级）"

    _patch_realtime(monkeypatch, replies=[completed])  # 没有 speech_started / speech_stopped
    bare = await _asr({"show_words_timestamps": True}).transcribe(AudioInput(data=_wav(0.5), suffix=".wav"))
    assert (bare.utterances[0].start_ms, bare.utterances[0].end_ms) == (120, 480), "上游没给句的边界：退到第一个 / 最后一个字词的位置"

    _patch_realtime(monkeypatch, replies=[{**_SPEECH[-1], "words": []}, {**_SPEECH[-1], "item_id": "i-2", "transcript": "再见。"}])
    no_bounds = await _asr().transcribe(AudioInput(data=_wav(0.5), suffix=".wav"))
    assert [(u.start_ms, u.end_ms) for u in no_bounds.utterances] == [(0, 0), (0, 0)] and no_bounds.text == "你好。\n再见。", "连句的边界都没有：从上一句的末尾起算，不凭空编时长"


@pytest.mark.asyncio
async def test_silence_is_an_empty_result_billed_by_the_audio_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    server, _ = _patch_realtime(monkeypatch)

    with pytest.raises(EmptyResult) as heard_nothing:
        await _asr().transcribe(AudioInput(data=_wav(0.2), suffix=".wav"))

    assert heard_nothing.value.duration_ms == 200, "会话正常收尾、一句都没识别出来：上游没报已处理时长，就按送出去那段音频的时长记账"
    assert server.sent[-1]["type"] == "session.close" and heard_nothing.value.retryable is True


@pytest.mark.asyncio
async def test_the_duration_the_upstream_reported_is_what_the_ledger_bills(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_realtime(monkeypatch, replies=[{**_SPEECH[-1], "usage": {"type": "duration", "audio_duration_ms": 512}}])

    result = await _asr().transcribe(AudioInput(data=_wav(0.5), suffix=".wav"))

    assert result.duration_ms == 512, "上游报了已处理时长就按它记账"

    _patch_realtime(monkeypatch, replies=[{**_SPEECH[1], "usage": {"audio_duration_ms": "123"}}, {**_SPEECH[-1], "usage": None}])
    result = await _asr().transcribe(AudioInput(data=_wav(0.5), suffix=".wav"))
    assert result.duration_ms == 500, "usage 认不出来：退到送出去那段音频的时长"


@pytest.mark.asyncio
async def test_other_containers_are_normalised_to_16khz_pcm_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """行为级：mp3 → 16 kHz 单声道 PCM WAV → 原始 PCM 分包，真跑一遍 ffmpeg（CI 镜像里有）。"""
    mp3 = await media.convert_audio(_wav(0.3), "mp3")
    server, _ = _patch_realtime(monkeypatch)

    with pytest.raises(EmptyResult):
        await _asr().transcribe(AudioInput(data=mp3, suffix=".mp3"))

    create, appends, _close = _sent_audio(server)
    assert create["session"]["audio"]["input"]["format"] == {"type": "pcm", "rate": 16000}
    pcm = b"".join(base64.b64decode(event["audio"]) for event in appends)
    assert len(pcm) % 3200 < 3200 and 0.3 * 32000 - 1600 <= len(pcm) <= 0.3 * 32000 + 4800, "按 100 毫秒分包；mp3 往返会多出一小段编码器垫片"


@pytest.mark.asyncio
@pytest.mark.parametrize("rate", sorted(asr_volcengine.SAMPLE_RATES))
async def test_every_supported_sample_rate_is_uploaded_without_transcoding(monkeypatch: pytest.MonkeyPatch, rate: int) -> None:
    monkeypatch.setattr(media, "to_pcm16_wav", lambda *args, **kwargs: pytest.fail("合规的单声道 PCM WAV 不该重新编码"))
    server, _ = _patch_realtime(monkeypatch)

    with pytest.raises(EmptyResult):
        await _asr().transcribe(AudioInput(data=_wav(0.1, rate=rate), suffix=".wav"))

    assert server.sent[0]["session"]["audio"]["input"]["format"] == {"type": "pcm", "rate": rate}, "采样率照实报，上游自己重采样到 16 kHz"


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [_wav(0.2, channels=2), _wav(0.2, bits=24), _wav(0.2, rate=11025), _wav(0.2, audio_format=3), b"ID3" + b"\x00" * 400, b"not audio at all"])
async def test_anything_else_is_normalised_instead_of_being_sent_as_is(monkeypatch: pytest.MonkeyPatch, data: bytes) -> None:
    calls: list[bytes] = []

    async def fake_normalise(source: bytes, **kwargs: Any) -> bytes:
        calls.append(source)
        return _wav(0.05)

    monkeypatch.setattr(media, "to_pcm16_wav", fake_normalise)
    server, _ = _patch_realtime(monkeypatch)

    with pytest.raises(EmptyResult):  # 归一化之后是静音：会话正常收尾，只是什么都没识别出来
        await _asr().transcribe(AudioInput(data=data, suffix=".wav"))

    assert calls == [data] and len(_sent_audio(server)[1]) == math.ceil(1600 / 3200), "立体声 / 24 位 / 不在表里的采样率 / 别的容器：先归一成 16 kHz 单声道 PCM WAV"


@pytest.mark.asyncio
async def test_audio_that_cannot_be_decoded_is_refused_before_connecting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asr_volcengine, "connect", lambda url, headers: pytest.fail("解不出音频不该连"))

    async def broken(source: bytes, **kwargs: Any) -> bytes:
        raise AdapterError("ffmpeg 转码失败：Invalid data found when processing input")

    monkeypatch.setattr(media, "to_pcm16_wav", broken)
    with pytest.raises(AdapterError, match="ffmpeg") as refused:
        await _asr().transcribe(AudioInput(data=b"not audio at all", suffix=".mp3"))
    assert refused.value.retryable is False, "解码失败原样透出：换一条绑定的输入还是这段字节"


@pytest.mark.asyncio
async def test_audio_over_the_limit_is_left_to_the_next_binding_without_connecting(monkeypatch: pytest.MonkeyPatch) -> None:
    """按音频时钟发包时一段录音要等满它的全长：超过 15 分钟的录音不走这条渠道，交给下一条绑定。连发模式的上限宽得多。"""
    monkeypatch.setattr(asr_volcengine, "connect", lambda url, headers: pytest.fail("超长的录音不该连"))
    monkeypatch.setattr(asr_volcengine, "MAX_REALTIME_SECONDS", 1)

    for seconds in (1, 1.5):
        with pytest.raises(AdapterError, match="上限") as too_long:
            await _asr().transcribe(AudioInput(data=_wav(seconds), suffix=".wav"))
        assert (too_long.value.retryable, too_long.value.status_code) == (True, 413), "到了上限值也拦：归一化封顶处的录音原样可能更长"

    monkeypatch.setattr(asr_volcengine, "MAX_FAST_SECONDS", 2)
    server, _ = _patch_realtime(monkeypatch)
    with pytest.raises(EmptyResult):
        await _asr({"send_mode": "fast"}).transcribe(AudioInput(data=_wav(1.5), suffix=".wav")), "连发模式下 1.5 秒在上限之内"
    with pytest.raises(AdapterError, match="上限"):
        await _asr({"send_mode": "fast"}).transcribe(AudioInput(data=_wav(2.5), suffix=".wav"))


@pytest.mark.asyncio
async def test_a_recording_that_hit_the_normalisation_cap_is_refused_rather_than_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    """归一化的输出封顶在上限值：到了封顶值的录音原样比它长，不能当成完整的转写交出去。"""
    monkeypatch.setattr(asr_volcengine, "MAX_FAST_SECONDS", 2)
    asked: list[float] = []

    async def capped(source: bytes, *, max_seconds: float) -> bytes:
        asked.append(max_seconds)
        return _wav(2.0)

    monkeypatch.setattr(media, "to_pcm16_wav", capped)
    monkeypatch.setattr(asr_volcengine, "connect", lambda url, headers: pytest.fail("不该连"))

    with pytest.raises(AdapterError, match="上限"):
        await _asr({"send_mode": "fast"}).transcribe(AudioInput(data=b"mp3-bytes", suffix=".mp3"))

    assert asked == [2], "归一化的封顶跟着连发模式的上限走，不是 DeepSeek 识别那边的 125 秒"


@pytest.mark.asyncio
async def test_audio_is_sent_on_the_audio_clock_by_default_and_as_fast_as_possible_in_fast_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """官方的本地文件示例按音频时钟发包：默认照它来（一段录音要等满它的全长）；绑定参数 send_mode=fast 才连发。"""

    async def run(params: dict | None) -> tuple[list[float], float]:
        server, _ = _patch_realtime(monkeypatch)
        started = time.monotonic()
        with pytest.raises(EmptyResult):
            await _asr(params).transcribe(AudioInput(data=_wav(0.4), suffix=".wav"))
        appends = [stamp for kind, stamp in server.stamps if kind == "input_audio_buffer.append"]
        return [stamp - started for stamp in appends], server.stamps[-1][1] - started  # 最后一条上行事件是 session.close

    paced, paced_close = await run(None)
    burst, burst_close = await run({"send_mode": "fast"})
    assert len(paced) == len(burst) == 4, "0.4 秒的录音是 4 包"
    assert all(later - paced[0] >= index * 0.1 - 0.02 for index, later in enumerate(paced)), f"按音频时钟发包：第 N 包在录音里第 N×100 毫秒的位置才发（实测 {[round(t, 3) for t in paced]}）"
    assert paced_close - paced[3] >= 0.1 - 0.02, "最后一包的时长走完才请求收尾：尾句才判得完"
    assert burst_close - burst[0] < 0.3, f"连发：不等音频时钟，几毫秒发完 0.4 秒的录音（实测 {burst_close:.3f}）"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event", "retryable", "code"),
    [
        ({"type": "error", "event_id": "srv-2", "error": {"type": "invalid_request_error", "code": "invalid_session", "message": "bad session", "param": "session"}}, False, "invalid_session"),
        ({"type": "error", "event_id": "srv-2", "error": {"type": "server_error", "code": "internal_error", "message": f"boom {KEY}"}}, True, "internal_error"),
        ({"type": "session.failed", "event_id": "srv-2", "error": {"type": "server_error", "code": "server_busy", "message": "busy"}}, True, "server_busy"),
        # 限流与额度：这条 WS 没有 HTTP 状态可看，上游把限流放在事件里时与 200 body 同一份口径（换下一条绑定再试）
        ({"type": "error", "event_id": "srv-2", "error": {"type": "invalid_request_error", "code": "rate_limit_exceeded", "message": "slow down"}}, True, "rate_limit_exceeded"),
        ({"type": "session.failed", "event_id": "srv-2", "error": {"type": "rate_limit_error", "code": "429", "message": "slow down"}}, True, "429"),
        ({"type": "session.failed", "event_id": "srv-2", "error": {"type": "invalid_request_error", "code": "quota_exceeded", "message": "no"}}, True, "quota_exceeded"),
        ({"type": "session.failed", "event_id": "srv-2", "error": {"type": "invalid_request_error", "code": "invalid_authentication", "message": "bad key"}}, False, "invalid_authentication"),
    ],
)
async def test_an_error_event_fails_the_call_instead_of_leaving_a_gap(monkeypatch: pytest.MonkeyPatch, event: dict[str, Any], retryable: bool, code: str) -> None:
    """上游说 error 之后会话还能继续，但被拒的那一包音频就丢了——不带着缺口交转写。"""
    _patch_realtime(monkeypatch, after_create=json.dumps(event))

    with pytest.raises(AdapterError, match=code) as exc:
        await _asr().transcribe(AudioInput(data=_wav(0.1), suffix=".wav"))

    assert (exc.value.retryable, KEY in str(exc.value)) == (retryable, False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("frame", "reason"),
    [
        (json.dumps({"type": "session.closed", "event_id": "srv-2"}), "还没发结束请求"),
        ("the session is about to close", "认不出的帧"),
        ("{not json", "认不出的帧"),
        ("5", "认不出的帧"),
        (b"\x00\x01", "认不出的帧"),
        (json.dumps({"type": "session.closed", "event_id": "srv-2"}).encode(), "认不出的帧"),
    ],
)
async def test_a_session_that_ends_or_garbles_before_the_audio_is_sent_is_a_failure(monkeypatch: pytest.MonkeyPatch, frame: Any, reason: str) -> None:
    """还没发结束请求就收到 ``session.closed``、或收到认不出的帧（不是 JSON 对象的文本帧、二进制帧）：转写不完整。
    认不出的帧按「认不出」报出来，不是靠它在下游炸出别的异常才变成失败。"""
    server, _ = _patch_realtime(monkeypatch, after_create=frame)

    with pytest.raises(AdapterError, match=reason) as exc:
        await _asr().transcribe(AudioInput(data=_wav(0.1), suffix=".wav"))

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)
    assert "input_audio_buffer.append" not in [event["type"] for event in server.sent], "接收侧已经结束：不再往上发音频"


@pytest.mark.asyncio
async def test_a_session_that_fails_before_it_is_even_confirmed_reports_the_upstream_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """建会话的确认还没到，上游先发了 ``session.failed``（鉴权 / 额度在这一路没有 HTTP 状态可看）：报的是上游给的原因，
    不是「等了 30 秒没确认」——后者会把一把坏 key 说成上游迟钝。"""
    server, _ = _patch_realtime(
        monkeypatch,
        acknowledge=False,
        on_connect=json.dumps({"type": "session.failed", "event_id": "srv-0", "error": {"type": "invalid_request_error", "code": "invalid_authentication", "message": "bad key"}}),
    )

    with pytest.raises(AdapterError, match="invalid_authentication") as exc:
        await _asr().transcribe(AudioInput(data=_wav(0.1), suffix=".wav"))

    assert (exc.value.retryable, exc.value.status_code) == (False, None)
    assert [event["type"] for event in server.sent] == ["session.create"], "会话已经失败了：不再往上发音频"


@pytest.mark.asyncio
async def test_a_session_that_fails_while_the_audio_is_still_being_sent_stops_sending(monkeypatch: pytest.MonkeyPatch) -> None:
    """发包到一半上游回了 ``error``：被拒的那一包之后音频就丢了，剩下的包再发也没用——按音频时钟发包时尤其不能把整段
    录音的时长干等完才发现。"""
    server, _ = _patch_realtime(monkeypatch, fail_after_chunks=2, mid_stream=json.dumps({"type": "error", "event_id": "srv-5", "error": {"type": "server_error", "code": "internal_error", "message": "boom"}}))

    with pytest.raises(AdapterError, match="internal_error") as exc:
        await _asr().transcribe(AudioInput(data=_wav(0.5), suffix=".wav"))

    assert exc.value.retryable is True
    kinds = [event["type"] for event in server.sent]
    assert kinds.count("input_audio_buffer.append") == 2 and "session.close" not in kinds, "出错之后不再发剩下的三包，也不请求收尾"


@pytest.mark.asyncio
async def test_completed_events_without_text_do_not_become_empty_utterances(monkeypatch: pytest.MonkeyPatch) -> None:
    """上游对噪声也会回 ``completed``，只是 ``transcript`` 为空：不往转写里塞空行；全是空的就什么都没识别出来。"""
    blank = {**_SPEECH[-1], "transcript": "  ", "words": []}
    _patch_realtime(monkeypatch, replies=[blank, _SPEECH[0], {**_SPEECH[-1], "item_id": "i-2", "transcript": "你好。"}])

    heard = await _asr().transcribe(AudioInput(data=_wav(0.5), suffix=".wav"))

    assert (heard.text, len(heard.utterances)) == ("你好。", 1)

    _patch_realtime(monkeypatch, replies=[blank])
    with pytest.raises(EmptyResult):
        await _asr().transcribe(AudioInput(data=_wav(0.5), suffix=".wav"))


@pytest.mark.asyncio
@pytest.mark.parametrize("server_kwargs", [{"drop": True}, {"eof": True}])
async def test_a_connection_that_ends_before_session_closed_is_a_failure(monkeypatch: pytest.MonkeyPatch, server_kwargs: dict[str, Any]) -> None:
    _patch_realtime(monkeypatch, replies=_SPEECH, **server_kwargs)

    with pytest.raises(AdapterError) as exc:
        await _asr().transcribe(AudioInput(data=_wav(0.5), suffix=".wav"))

    assert (exc.value.retryable, exc.value.status_code) == (True, 502), "定稿文字到了也不算完：只有 session.closed 才算成功"


@pytest.mark.asyncio
async def test_a_realtime_session_that_keeps_sending_is_cut_off_instead_of_buffered(monkeypatch: pytest.MonkeyPatch) -> None:
    """WS 累计收下的帧也要有上限：上游异常（停不下来的事件流）不能一直占着内存。"""
    monkeypatch.setattr(ws, "MAX_STREAM_BYTES", 200)
    _patch_realtime(monkeypatch, replies=[{**_SPEECH[-1], "transcript": "字" * 100}, {**_SPEECH[-1], "transcript": "字" * 100}])

    with pytest.raises(AdapterError, match="超过") as exc:
        await _asr().transcribe(AudioInput(data=_wav(0.5), suffix=".wav"))

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)


@pytest.mark.asyncio
async def test_a_session_that_never_confirms_the_create_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asr_volcengine, "CREATE_TIMEOUT", 0.05)
    server, _ = _patch_realtime(monkeypatch, acknowledge=False)

    with pytest.raises(AdapterError, match="session.created") as exc:
        await _asr().transcribe(AudioInput(data=_wav(0.1), suffix=".wav"))

    assert (exc.value.retryable, exc.value.status_code) == (True, 504)
    assert [event["type"] for event in server.sent] == ["session.create"], "没等到确认就不发音频"


@pytest.mark.asyncio
async def test_a_session_that_never_closes_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asr_volcengine, "FINISH_TIMEOUT", 0.05)
    _patch_realtime(monkeypatch, replies=_SPEECH, hang=True)

    with pytest.raises(AdapterError, match="没有结束会话") as exc:
        await _asr().transcribe(AudioInput(data=_wav(0.1), suffix=".wav"))

    assert (exc.value.retryable, exc.value.status_code) == (True, 504), "定稿文字到了、session.closed 一直不来：completed 不代表会话正常收尾"


@pytest.mark.asyncio
async def test_the_whole_session_has_a_budget_even_when_a_send_stalls(monkeypatch: pytest.MonkeyPatch) -> None:
    """单次发包没有独立超时：卡死的发送只能靠整个会话的预算兜住。"""
    monkeypatch.setattr(asr_volcengine, "_BUDGET_MARGIN", 0.05)
    monkeypatch.setattr(asr_volcengine, "CREATE_TIMEOUT", 0.5)
    monkeypatch.setattr(asr_volcengine, "FINISH_TIMEOUT", 0.5)
    server, _ = _patch_realtime(monkeypatch, stall=True)
    pending_before = await _settled_pending_tasks()

    with pytest.raises(AdapterError, match="会话超时") as exc:
        await _asr({"send_mode": "fast"}).transcribe(AudioInput(data=_wav(1), suffix=".wav"))

    assert (exc.value.retryable, exc.value.status_code) == (True, 504)
    assert server.exited, "连接已经关掉"
    assert await _settled_pending_tasks() == pending_before, "会话结束了：监听任务不留下来"


async def _settled_pending_tasks() -> int:
    """让已经请求取消的任务跑完取消，再数还挂着的任务（不含当前这个）。"""
    for _ in range(3):
        await asyncio.sleep(0)
    return len([task for task in asyncio.all_tasks() if task is not asyncio.current_task() and not task.done()])


@pytest.mark.asyncio
async def test_cancelling_the_call_mid_session_closes_the_connection_and_stops_the_listener(monkeypatch: pytest.MonkeyPatch) -> None:
    """调用方等不下去了（客户端断开）：取消要原样穿出去，不留下一路还开着的会话和一个挂在接收上的任务。"""
    server, _ = _patch_realtime(monkeypatch)
    pending_before = await _settled_pending_tasks()
    call = asyncio.create_task(_asr().transcribe(AudioInput(data=_wav(2), suffix=".wav")))  # 按音频时钟发包：要发 2 秒

    await asyncio.sleep(0.25)  # 已经发出去两三包
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    kinds = [event["type"] for event in server.sent]
    assert 1 <= kinds.count("input_audio_buffer.append") <= 4 and "session.close" not in kinds, "取消之后不再发包"
    assert server.exited, "连接已经关掉"
    assert await _settled_pending_tasks() == pending_before, "监听任务不留下来"


@pytest.mark.parametrize(
    ("seconds", "realtime", "expected"),
    [(60, True, 160), (60, False, 115), (900, True, 1000), (3600, False, 1000)],
)
def test_the_session_budget_is_create_plus_finish_plus_the_audio_plus_a_margin(seconds: float, realtime: bool, expected: float) -> None:
    """建会话 30 秒 + 收尾 60 秒 + 音频时长（连发模式按上游至少四倍于实时）+ 10 秒余量：卡死的发送靠这份预算兜住。"""
    assert asr_volcengine._budget(seconds, realtime) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "retryable"), [(401, False), (403, False), (429, True), (503, True)])
async def test_a_rejected_handshake_keeps_the_http_status(monkeypatch: pytest.MonkeyPatch, status: int, retryable: bool) -> None:
    def fake_connect(url: str, headers: dict[str, str]) -> None:
        raise InvalidStatus(Response(status, "rejected", []))

    monkeypatch.setattr(asr_volcengine, "connect", fake_connect)

    with pytest.raises(AdapterError, match="握手") as exc:
        await _asr().transcribe(AudioInput(data=_wav(0.1), suffix=".wav"))

    assert (exc.value.retryable, exc.value.status_code) == (retryable, status)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raised", "status", "reason"),
    [(OSError("connection reset"), 504, "超时或失败"), (TimeoutError(), 504, "超时或失败"), (UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"), 502, "会话失败")],
)
async def test_transport_failures_and_library_exceptions_are_degradable_failures(monkeypatch: pytest.MonkeyPatch, raised: BaseException, status: int, reason: str) -> None:
    """``websockets`` 冒出来的别的异常（连不上、坏帧的解码错误…）统一翻成可换绑定的失败，不让原始形态穿出。"""

    def fake_connect(url: str, headers: dict[str, str]) -> None:
        raise raised

    monkeypatch.setattr(asr_volcengine, "connect", fake_connect)

    with pytest.raises(AdapterError, match=reason) as exc:
        await _asr().transcribe(AudioInput(data=_wav(0.1), suffix=".wav"))

    assert (exc.value.retryable, exc.value.status_code) == (True, status)


# ---------------------------------------------------------------------------
# 本地媒体处理：实时识别直接要原始 PCM
# ---------------------------------------------------------------------------


def _wav_with_a_list_chunk() -> tuple[bytes, bytes]:
    """ffmpeg 从管道写出的 WAV 形态：``fmt `` 与 ``data`` 之间多一个 ``LIST`` 块，数据的起点不是 44 字节。"""
    payload = b"\x00\x01" * 1600
    fmt_chunk = struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16)
    list_chunk = b"LIST" + struct.pack("<I", 14) + b"INFO" + b"ISFT" + struct.pack("<I", 2) + b"\x00\x00"  # INFO 列表里一个 2 字节的 ISFT 子块
    return b"RIFF" + struct.pack("<I", 4 + 8 + len(fmt_chunk) + len(list_chunk) + 8 + len(payload)) + b"WAVEfmt " + fmt_chunk + list_chunk + b"data" + struct.pack("<I", len(payload)) + payload, payload


def test_pcm16_mono_reads_the_data_offset_from_the_header_instead_of_assuming_44_bytes() -> None:
    wav, payload = _wav_with_a_list_chunk()

    assert wav[36:40] == b"LIST", "这份样本的 data 块确实不在第 44 字节"
    assert media.pcm16_mono(wav) == (payload, 16000)
    assert media.pcm16_mono(_wav(0.1)) == (_wav(0.1)[44:], 16000)


def test_a_truncated_wav_only_counts_the_bytes_actually_present() -> None:
    """流式写出的文件头里 data 长度是占位值：按实际跟着的字节算，不按头里声明的。"""
    wav, payload = _wav_with_a_list_chunk()
    truncated = wav[: -len(payload) + 800]

    assert media.pcm16_mono(truncated) == (payload[:800], 16000), "只取出实际在的那 800 字节"
    assert media.wav_duration_ms(truncated) == 25, "时长按实际字节算：800 字节 / 每秒 32000 字节"


@pytest.mark.asyncio
@pytest.mark.parametrize(("max_seconds", "expected"), [(media.MAX_SECONDS, str(media.MAX_SECONDS)), (3600, "3600"), (2, "2")])
async def test_normalisation_caps_the_output_at_the_seconds_the_channel_asks_for(monkeypatch: pytest.MonkeyPatch, max_seconds: float, expected: str) -> None:
    """输出封顶跟着调用方的渠道上限走：DeepSeek 识别是 125 秒，豆包连发模式是一小时——不放宽的话长录音会被悄悄截掉一截。"""
    seen: list[list[str]] = []

    async def fake_run(fn, argv, data):
        seen.append(argv)
        return b"RIFF"

    monkeypatch.setattr(media, "run_ffmpeg", fake_run)

    await media.to_pcm16_wav(b"x", max_seconds=max_seconds)

    (argv,) = seen
    assert argv[argv.index("-t") + 1] == expected, "封顶是 ffmpeg 的 -t 参数"
    assert argv[argv.index("-ac") + 1] == "1" and argv[argv.index("-ar") + 1] == "16000", "16 kHz 单声道 PCM WAV 是固定口径"


@pytest.mark.asyncio
async def test_a_gateway_without_websockets_reports_the_missing_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    """``websockets`` 只是传递依赖：网关里没装时不能让 ImportError 以原始形态穿出。这是环境问题，换绑定也不会好。"""
    import sys

    monkeypatch.setitem(sys.modules, "websockets.exceptions", None)
    monkeypatch.setitem(sys.modules, "websockets.asyncio.client", None)

    with pytest.raises(AdapterError, match="websockets") as exc:
        await _asr().transcribe(AudioInput(data=_wav(0.1), suffix=".wav"))

    assert exc.value.retryable is False


@pytest.mark.asyncio
async def test_an_unknown_send_mode_is_refused_before_any_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asr_volcengine, "connect", lambda url, headers: pytest.fail("不该连"))

    with pytest.raises(AdapterError, match="send_mode") as refused:
        await _asr({"send_mode": "turbo"}).transcribe(AudioInput(data=_wav(0.1), suffix=".wav"))

    assert refused.value.retryable is False


@pytest.mark.asyncio
async def test_transcribe_needs_bytes_not_a_url() -> None:
    with pytest.raises(AdapterError, match="上传") as refused:
        await _asr().transcribe(AudioInput(url="https://cdn.example/a.wav", suffix=".wav"))

    assert refused.value.retryable is False


@pytest.mark.asyncio
async def test_a_base_url_that_already_contains_the_realtime_path_is_not_doubled(monkeypatch: pytest.MonkeyPatch) -> None:
    server, opened = _patch_realtime(monkeypatch)
    for base in (OPENSPEECH, OPENSPEECH + "/", OPENSPEECH + "/api/v3/speech-to-text/realtime", REALTIME_URL):
        with pytest.raises(EmptyResult):
            await _asr(base_url=base).transcribe(AudioInput(data=_wav(0.05), suffix=".wav"))

    assert len(opened) == 4 and {url for url, _ in opened} == {REALTIME_URL}, "http 升到 wss；管理员照文档把完整地址填进来也不重复"
    assert _asr().endpoint == REALTIME_URL


@pytest.mark.asyncio
async def test_an_endpoint_without_a_scheme_is_a_configuration_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """渠道端点不带 scheme：拼不出合法的 ws 地址，当场说清楚是配置问题（不可换绑定），不落到 WS 的异常兜底里。"""
    monkeypatch.setattr(asr_volcengine, "connect", lambda url, headers: pytest.fail("不该连"))

    with pytest.raises(AdapterError, match="http://") as exc:
        await _asr(base_url="openspeech.bytedance.com").transcribe(AudioInput(data=_wav(0.05), suffix=".wav"))

    assert exc.value.retryable is False
    assert _asr(base_url="openspeech.bytedance.com").endpoint == "openspeech.bytedance.com", "审计里要记的端点照原样给，不在读属性时抛"
