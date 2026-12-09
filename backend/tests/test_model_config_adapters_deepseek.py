"""model-config 批次 3：DeepSeek 的五个 adapter（请求构造 / 响应解析 / 错误语义 / 输入输出归一）。

对应计划验证清单「adapter：每个协议族的请求构造与响应解析（mock + 录制的响应样本）」。样本取自 DeepSeek
开放平台的接口文档（``api-docs.deepseek.com``）：网页搜索 ``/v1/tools/search``、网页抓取 ``/v1/tools/fetch``、
文档识别 ``/v1/tools/ocr``（multipart）、语音合成 ``/v1/tools/tts``（HTTP 流式音频 / WebSocket）、语音识别
``/v1/tools/asr``（multipart）。全部走 ``httpx.MockTransport`` 与打桩的 ffmpeg / WebSocket，不打真实上游。

测试里的密钥值都是现场生成的占位串。
"""

from __future__ import annotations

import asyncio
import json
import secrets as pysecrets
import struct
import subprocess
import zlib
from typing import Any

import httpx
import pytest
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.http11 import Response

from app.gateway.model_config import adapters
from app.gateway.model_config.adapters import asr_deepseek, fetch_deepseek, media, ocr_deepseek, search_deepseek, tts_deepseek, ws
from app.gateway.model_config.adapters import base as adapter_base
from app.gateway.model_config.adapters.base import Adapter, AdapterError, AudioInput, DocumentInput, EmptyResult, FetchResult, OcrResult, SearchItem, SearchResult, Speech, Transcript
from app.gateway.model_config.materialize import DispatchTarget

KEY = "sk-deepseek-" + pysecrets.token_hex(8)
BASE_URL = "https://api.deepseek.com"


def _target(family: str, *, capability: str, upstream_model: str, params: dict | None = None, preset: str | None = "deepseek", base_url: str = BASE_URL) -> DispatchTarget:
    return DispatchTarget(
        binding_id="b-1",
        name=f"绑定-{family}",
        capability=capability,
        channel_id="c-1",
        channel_name="DeepSeek",
        protocol_family=family,
        preset=preset,
        base_url=base_url,
        api_key=KEY,
        upstream_model=upstream_model,
        params=params or {},
        pricing_provider="deepseek_" + capability,
    )


def _client(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def _wav(seconds: float = 0.5, *, rate: int = 16000, channels: int = 1, bits: int = 16, audio_format: int = 1) -> bytes:
    """一段（近似的）静音 WAV：头按参数写，时长够算。"""
    block_align = channels * bits // 8
    payload = b"\x00" * int(rate * seconds) * block_align
    fmt_chunk = struct.pack("<IHHIIHH", 16, audio_format, channels, rate, rate * block_align, block_align, bits)
    return b"RIFF" + struct.pack("<I", 36 + len(payload)) + b"WAVEfmt " + fmt_chunk + b"data" + struct.pack("<I", len(payload)) + payload


def _png() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"\x00\xff\xff\xff")) + chunk(b"IEND", b"")


def _multipart(request: httpx.Request) -> tuple[dict[str, bytes], dict[str, tuple[str, bytes, str]]]:
    """把 httpx 编码好的 multipart 请求体拆回「字段 → 值」与「文件字段 → (文件名, 字节, MIME)」。"""
    boundary = request.headers["content-type"].split("boundary=", 1)[1].encode()
    fields: dict[str, bytes] = {}
    files: dict[str, tuple[str, bytes, str]] = {}
    for raw in request.content.split(b"--" + boundary):
        if not raw.startswith(b"\r\n"):
            continue  # 首尾的分隔符残片
        raw = raw[2:]
        head, body = raw.split(b"\r\n\r\n", 1)
        name = head.split(b'name="', 1)[1].split(b'"', 1)[0].decode()
        if b"filename=" in head:
            filename = head.split(b'filename="', 1)[1].split(b'"', 1)[0].decode()
            mime = head.split(b"Content-Type: ", 1)[1].split(b"\r\n", 1)[0].decode()
            files[name] = (filename, body[:-2] if body.endswith(b"\r\n") else body, mime)
        else:
            fields[name] = body[:-2] if body.endswith(b"\r\n") else body
    return fields, files


async def _no_executor(fn, *args, **kwargs):
    """替掉专用线程池：直接在事件循环里跑同步函数。"""
    return fn(*args, **kwargs)


# ---------------------------------------------------------------------------
# 登记处
# ---------------------------------------------------------------------------


def test_the_deepseek_adapters_are_registered_under_the_deepseek_preset() -> None:
    assert adapters.lookup("json_search", "deepseek") is search_deepseek.SearchDeepSeekAdapter
    assert adapters.lookup("json_fetch", "deepseek") is fetch_deepseek.FetchDeepSeekAdapter
    assert adapters.lookup("multipart_ocr", "deepseek") is ocr_deepseek.OcrDeepSeekAdapter
    assert adapters.lookup("multipart_asr", "deepseek") is asr_deepseek.AsrDeepSeekAdapter
    assert adapters.lookup("stream_tts", "deepseek") is tts_deepseek.TTSDeepSeekAdapter
    # 组合按「协议族 × 预设」登记：别的预设不跟着成立
    assert adapters.lookup("json_fetch", "qihu") is None and adapters.lookup("stream_tts", "qihu") is None and adapters.lookup("multipart_ocr", None) is None
    for adapter in (search_deepseek.SearchDeepSeekAdapter, fetch_deepseek.FetchDeepSeekAdapter, ocr_deepseek.OcrDeepSeekAdapter, asr_deepseek.AsrDeepSeekAdapter, tts_deepseek.TTSDeepSeekAdapter):
        assert adapter.credential_required is True


@pytest.mark.asyncio
async def test_an_adapter_only_implements_its_own_protocol() -> None:
    adapter = ocr_deepseek.OcrDeepSeekAdapter(_target("multipart_ocr", capability="ocr", upstream_model="DeepSeek 文档识别"))

    for call in (adapter.search("q"), adapter.fetch("https://a.example"), adapter.transcribe(AudioInput(data=b"x")), adapter.synthesize("你好")):
        with pytest.raises(AdapterError, match="不支持"):
            await call


# ---------------------------------------------------------------------------
# 网页搜索 POST /v1/tools/search
# ---------------------------------------------------------------------------

_SEARCH_REPLY = {
    "results": [
        {
            "rerank_score": 2.4,
            "title": "DeepSeek V4 发布",
            "url": "https://example.com/v4",
            "snippet": "短摘要",
            "summary": "给模型读的长摘要",
            "content": "",
            "site_name": "Example",
            "site_icon": None,
            "date": "2026-06-01T00:00:00+00:00",
            "authority": 3,
        },
        {"rerank_score": 1.1, "title": "没有链接的条目", "url": "", "snippet": "s", "summary": "l", "content": "", "site_name": None, "site_icon": None, "date": None, "authority": -1},
        {"rerank_score": 0.9, "title": "只有短摘要", "url": "https://example.com/only-snippet", "snippet": "飘红摘要", "summary": "", "content": ""},
    ]
}


@pytest.mark.asyncio
async def test_search_posts_the_query_with_the_bearer_key_and_reads_the_summary() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(path=request.url.path, auth=request.headers.get("authorization"), body=json.loads(request.content))
        return httpx.Response(200, json=_SEARCH_REPLY)

    adapter = search_deepseek.SearchDeepSeekAdapter(_target("json_search", capability="search", upstream_model="DeepSeek 网页搜索"), transport=_client(handler))

    result = await adapter.search("DeepSeek V4", max_results=5)

    assert (seen["path"], seen["auth"]) == ("/v1/tools/search", f"Bearer {KEY}")
    assert seen["body"] == {"query": "DeepSeek V4", "count": 5, "need_content": False}, "上游模型只是显示标签，不进请求；默认不要正文"
    assert result == SearchResult(
        query="DeepSeek V4",
        items=(SearchItem(title="DeepSeek V4 发布", url="https://example.com/v4", content="给模型读的长摘要"), SearchItem(title="只有短摘要", url="https://example.com/only-snippet", content="飘红摘要")),
    ), "没有链接的条目丢掉；content 给长摘要，没有再退短摘要"


@pytest.mark.asyncio
async def test_search_can_ask_for_the_page_body_and_caps_the_count() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"results": [{"title": "t", "url": "https://a.example/", "snippet": "s", "summary": "l", "content": "页面正文"}]})

    adapter = search_deepseek.SearchDeepSeekAdapter(_target("json_search", capability="search", upstream_model="x", params={"count": 3, "need_content": True}), transport=_client(handler))

    result = await adapter.search("q", max_results=99)

    assert seen["body"] == {"query": "q", "count": 3, "need_content": True}, "条数取调用方与绑定参数里较小的"
    assert result.items[0].content == "页面正文"


@pytest.mark.asyncio
async def test_search_never_asks_the_upstream_for_more_than_fifty_results() -> None:
    """官方上限是 50 条；调用方要得再多也只发 50，不然上游直接 400。"""
    seen: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["count"])
        return httpx.Response(200, json={"results": []})

    adapter = search_deepseek.SearchDeepSeekAdapter(_target("json_search", capability="search", upstream_model="x"), transport=_client(handler))

    await adapter.search("q", max_results=99)
    await adapter.search("q", max_results=1)

    assert seen == [50, 1]


@pytest.mark.asyncio
async def test_search_tolerates_a_base_url_that_already_ends_in_v1() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, json={"results": []})

    adapter = search_deepseek.SearchDeepSeekAdapter(_target("json_search", capability="search", upstream_model="x", base_url="https://proxy.example/v1"), transport=_client(handler))

    await adapter.search("q")

    assert seen == ["/v1/tools/search"], "预设端点不带 /v1，管理员照对话端点的习惯带上也不该变成 /v1/v1"


@pytest.mark.asyncio
async def test_an_empty_search_is_an_empty_result() -> None:
    adapter = search_deepseek.SearchDeepSeekAdapter(_target("json_search", capability="search", upstream_model="x"), transport=_client(lambda request: httpx.Response(200, json={"results": []})))

    assert await adapter.search("q") == SearchResult(query="q", items=())


@pytest.mark.asyncio
async def test_a_query_over_the_limit_is_left_to_the_next_binding() -> None:
    """超长是这条渠道的上限：别的搜索渠道上限不同（甚至没有），值得换下一条绑定——不拦着整个搜索。"""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["query"])
        return httpx.Response(200, json={"results": []})

    adapter = search_deepseek.SearchDeepSeekAdapter(_target("json_search", capability="search", upstream_model="x"), transport=_client(handler))

    with pytest.raises(AdapterError, match="128") as refused:
        await adapter.search("长" * 129)

    assert refused.value.retryable is True, "超了这条渠道的上限，但在发请求之前就拦下"
    assert seen == []
    await adapter.search("短" * 128)
    assert seen == ["短" * 128], "刚好到上限不拦"


@pytest.mark.asyncio
async def test_a_blank_query_is_refused_before_the_call() -> None:
    adapter = search_deepseek.SearchDeepSeekAdapter(_target("json_search", capability="search", upstream_model="x"), transport=_client(lambda request: pytest.fail("不该发请求")))

    for blank in ("", "   ", "\n\t"):
        with pytest.raises(AdapterError, match="不能为空") as refused:
            await adapter.search(blank)

        assert refused.value.retryable is False


@pytest.mark.asyncio
async def test_the_page_body_is_only_preferred_when_the_upstream_actually_returned_it() -> None:
    """打开了「要正文」但上游没给：退回摘要，不交一个空条目出去。"""
    adapter = search_deepseek.SearchDeepSeekAdapter(
        _target("json_search", capability="search", upstream_model="x", params={"need_content": True}),
        transport=_client(lambda request: httpx.Response(200, json={"results": [{"title": "t", "url": "https://a.example/", "snippet": "短摘要", "summary": "长摘要", "content": ""}]})),
    )

    assert (await adapter.search("q")).items[0].content == "长摘要"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "retryable"),
    [
        ({"error": {"message": "Invalid query", "type": "invalid_request_error", "param": None, "code": "invalid_request_error"}}, False),
        ({"errno": 1}, True),
        (["not", "a", "dict"], True),
        ({"results": "not-a-list"}, True),
    ],
)
async def test_a_search_reply_without_a_result_list_fails_instead_of_looking_empty(payload: Any, retryable: bool) -> None:
    adapter = search_deepseek.SearchDeepSeekAdapter(_target("json_search", capability="search", upstream_model="x"), transport=_client(lambda request: httpx.Response(200, json=payload)))

    with pytest.raises(AdapterError) as exc:
        await adapter.search("q")

    assert exc.value.retryable is retryable


@pytest.mark.asyncio
@pytest.mark.parametrize(("code", "retryable"), [("gateway_timeout_error", True), ("server_error", True), ("invalid_request_error", False), ("content_filter", False)])
async def test_a_transient_error_inside_a_200_reply_is_left_to_the_next_binding(code: str, retryable: bool) -> None:
    """与抓取 / 文档识别 / 语音识别同一份口径：上游在 200 的 body 里回的超时、服务端临时故障值得换下一条绑定。"""
    adapter = search_deepseek.SearchDeepSeekAdapter(_target("json_search", capability="search", upstream_model="x"), transport=_client(lambda request: httpx.Response(200, json={"error": {"code": code, "message": "upstream said no"}})))

    with pytest.raises(AdapterError, match=code) as exc:
        await adapter.search("q")

    assert exc.value.retryable is retryable


#: 四个「HTTP 200 的 body 里回错误对象」的 adapter：同一份口径要在这四家都成立
_BODY_ERROR_CALLS = [
    ("json_search", "search", lambda adapter: adapter.search("q")),
    ("json_fetch", "fetch", lambda adapter: adapter.fetch("https://a.example")),
    ("multipart_ocr", "ocr", lambda adapter: adapter.recognize(DocumentInput(data=b"x", suffix=".pdf"))),
    ("multipart_asr", "asr", lambda adapter: adapter.transcribe(AudioInput(data=_wav(0.5), suffix=".wav"))),
]
_BODY_ERROR_IDS = ["search", "fetch", "ocr", "asr"]


def _body_error_adapter(family: str, capability: str, code: str) -> Adapter:
    adapter = adapters.lookup(family, "deepseek")
    assert adapter is not None
    return adapter(_target(family, capability=capability, upstream_model="x"), transport=_client(lambda request: httpx.Response(200, json={"error": {"code": code, "message": "slow down"}})))


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["rate_limit_exceeded", "429", "quota_exceeded", "insufficient_quota", "too_many_requests", "RateLimitError"])
@pytest.mark.parametrize(("family", "capability", "call"), _BODY_ERROR_CALLS, ids=_BODY_ERROR_IDS)
async def test_a_rate_limit_inside_a_200_reply_is_left_to_the_next_binding(family: str, capability: str, call, code: str) -> None:
    """限流走 HTTP 429 时是降级的（``retryable_status``）；上游把同一个限流塞进 200 的 body 时不能反过来当成
    「换一条绑定也不会好」——换一条绑定（另一个渠道、另一把 key）很可能就没被限。"""
    adapter = _body_error_adapter(family, capability, code)

    with pytest.raises(AdapterError, match=code) as exc:
        await call(adapter)

    assert exc.value.retryable is True


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["invalid_request_error", "content_filter", "invalid_authentication", "permission_denied"])
@pytest.mark.parametrize(("family", "capability", "call"), _BODY_ERROR_CALLS, ids=_BODY_ERROR_IDS)
async def test_a_config_error_inside_a_200_reply_still_stops_right_there(family: str, capability: str, call, code: str) -> None:
    """收敛成一份口径不能顺手放行：请求本身不合法、鉴权、内容审核的问题换一条绑定也不会好。"""
    adapter = _body_error_adapter(family, capability, code)

    with pytest.raises(AdapterError, match=code) as exc:
        await call(adapter)

    assert exc.value.retryable is False


@pytest.mark.parametrize(
    ("codes", "retryable"),
    [
        (("gateway_timeout_error",), True),
        (("server_error",), True),
        (("service_unavailable",), True),
        (("temporarily_unavailable",), True),
        (("rate_limit_exceeded",), True),
        (("429",), True),
        (("insufficient_quota",), True),
        (("TOO_MANY_REQUESTS",), True),
        (("throttled",), True),
        (("internal_error", "server_error"), True),
        (("invalid_request_error",), False),
        (("invalid_request_error", "invalid_session"), False),
        (("invalid_authentication",), False),
        (("content_filter",), False),
        (("", None), False),
    ],
)
def test_one_shared_set_decides_which_error_codes_degrade(codes: tuple, retryable: bool) -> None:
    """口径只有一份（``base.TRANSIENT_ERROR_MARKERS``）：超时、服务端临时故障、限流与额度降级，其余不降级。"""
    assert adapter_base.transient_error_code(*codes) is retryable


# ---------------------------------------------------------------------------
# 网页抓取 POST /v1/tools/fetch
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_posts_the_url_and_prefixes_the_title_unless_the_body_already_has_it() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(path=request.url.path, auth=request.headers.get("authorization"), body=json.loads(request.content))
        return httpx.Response(200, json={"title": "Python 教程", "content": "第一段正文\n\n第二段"})

    adapter = fetch_deepseek.FetchDeepSeekAdapter(_target("json_fetch", capability="fetch", upstream_model="DeepSeek 网页抓取"), transport=_client(handler))

    result = await adapter.fetch("https://a.example/doc")

    assert (seen["path"], seen["auth"], seen["body"]) == ("/v1/tools/fetch", f"Bearer {KEY}", {"url": "https://a.example/doc"}), "上游模型只是显示标签，不进请求"
    assert result == FetchResult(text="# Python 教程\n\n第一段正文\n\n第二段", pages=1), "标题以一级标题的形式放在正文前面"
    titled = fetch_deepseek.FetchDeepSeekAdapter(_target("json_fetch", capability="fetch", upstream_model="x"), transport=_client(lambda request: httpx.Response(200, json={"title": "t", "content": "# 已经有标题\n\n正文"})))
    assert (await titled.fetch("https://a.example")).text == "# 已经有标题\n\n正文", "正文自己以标题开头就不重复加"
    indented = fetch_deepseek.FetchDeepSeekAdapter(_target("json_fetch", capability="fetch", upstream_model="x"), transport=_client(lambda request: httpx.Response(200, json={"title": "t", "content": "\n\n# 已经有标题\n\n正文"})))
    assert (await indented.fetch("https://a.example")).text == "\n\n# 已经有标题\n\n正文", "标题前面有空白行也不重复加"


@pytest.mark.asyncio
async def test_fetch_truncates_like_the_reader_tools() -> None:
    adapter = fetch_deepseek.FetchDeepSeekAdapter(_target("json_fetch", capability="fetch", upstream_model="x"), transport=_client(lambda request: httpx.Response(200, json={"title": "", "content": "字" * 9000})))

    assert len((await adapter.fetch("https://a.example")).text) == fetch_deepseek.MAX_CHARS == 4096


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "retryable", "reason"), [(404, True, "没拿到可用内容"), (403, False, "HTTP 403"), (429, True, "HTTP 429"), (500, True, "HTTP 500")])
async def test_a_page_this_fetcher_could_not_read_is_left_to_the_next_binding(status: int, retryable: bool, reason: str) -> None:
    """404 是「这个抓取实现没拿到可用内容」（目标不可达 / 被拦截 / 没正文）：换一个实现可能就读得到。403 是安全策略，不绕。"""
    adapter = fetch_deepseek.FetchDeepSeekAdapter(
        _target("json_fetch", capability="fetch", upstream_model="x"), transport=_client(lambda request: httpx.Response(status, json={"error": {"message": "x" * 500, "type": "t", "param": None, "code": "c"}}))
    )

    with pytest.raises(AdapterError) as exc:
        await adapter.fetch("https://a.example")

    assert (exc.value.retryable, exc.value.status_code) == (retryable, status)
    assert reason in str(exc.value)
    assert KEY not in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "retryable"),
    [
        ({"title": "t", "content": 42}, True),
        ({"error": {"message": "downstream timed out", "type": "gateway_timeout_error", "param": None, "code": "gateway_timeout_error"}}, True),
        ({"error": {"message": "blocked", "type": "invalid_request_error", "param": None, "code": "invalid_request_error"}}, False),
    ],
)
async def test_a_reply_without_a_page_is_a_failure_not_an_empty_page(payload: Any, retryable: bool) -> None:
    adapter = fetch_deepseek.FetchDeepSeekAdapter(_target("json_fetch", capability="fetch", upstream_model="x"), transport=_client(lambda request: httpx.Response(200, json=payload)))

    with pytest.raises(AdapterError) as exc:
        await adapter.fetch("https://a.example")

    assert exc.value.retryable is retryable


@pytest.mark.asyncio
async def test_a_page_without_any_text_is_an_empty_page_not_a_failure() -> None:
    """200 却没有正文：上游调用是成功的、也计费，只是没读到内容——交给下一条绑定（Reader）去抓，但不在账本里记一条并不存在的 502。"""
    adapter = fetch_deepseek.FetchDeepSeekAdapter(_target("json_fetch", capability="fetch", upstream_model="x"), transport=_client(lambda request: httpx.Response(200, json={"title": "t", "content": "  "})))

    with pytest.raises(EmptyResult) as empty:
        await adapter.fetch("https://a.example")

    assert (empty.value.retryable, empty.value.status_code) == (True, None)
    assert empty.value.pages == 1, "这一页确实抓过了：按一页记账，与读到正文时同一个用量"


# ---------------------------------------------------------------------------
# 文档识别 POST /v1/tools/ocr（multipart）
# ---------------------------------------------------------------------------

_OCR_REPLY = {
    "id": "ocr-9b2f4c1e-7d0e-4c3a-9f1b-2a5e8c4d6a7b",
    "object": "ocr.result",
    "created": 1762790000,
    "purpose": "rich_layout_recognition",
    "page_count": 2,
    "pages": [
        {"index": 0, "text": "第一页\n<｜ref｜>图 1<｜/ref｜><｜box｜>[[52, 40, 948, 96]]<｜/box｜>", "finish_reason": "stop"},
        {"index": 1, "text": "第二页", "finish_reason": "length"},
    ],
    "usage": {"input_tokens": 1536, "output_tokens": 412, "total_tokens": 1948},
}


@pytest.mark.asyncio
async def test_ocr_uploads_the_file_with_its_name_and_the_purpose() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(path=request.url.path, auth=request.headers.get("authorization"))
        seen["fields"], seen["files"] = _multipart(request)
        return httpx.Response(200, json=_OCR_REPLY)

    adapter = ocr_deepseek.OcrDeepSeekAdapter(_target("multipart_ocr", capability="ocr", upstream_model="DeepSeek 文档识别", params={"purpose": "rich_layout_recognition"}), transport=_client(handler))

    result = await adapter.recognize(DocumentInput(data=b"%PDF-1.4 bytes", suffix=".pdf"))

    assert (seen["path"], seen["auth"]) == ("/v1/tools/ocr", f"Bearer {KEY}")
    assert seen["fields"] == {"purpose": b"rich_layout_recognition"}, "purpose 是必填的两档之一；多一个字段上游会 400"
    assert seen["files"] == {"file": ("document.pdf", b"%PDF-1.4 bytes", "application/pdf")}, "file 必须带文件名（上游靠它判断格式），字节原样"
    assert result == OcrResult(text="第一页\n图 1\n\n第二页\n\n（本页输出达到上限，内容不完整）", pages=2), "去掉版面标记、保留里面的字；被截断的页尾随一句说明"
    assert result.pages == _OCR_REPLY["page_count"], "页数进成本账本（按页计价）"


@pytest.mark.asyncio
async def test_ocr_default_purpose_is_plain_text_and_survives_the_keepalive_newlines() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["fields"] = _multipart(request)[0]
        return httpx.Response(200, content=b"\n\n\n" + json.dumps({"pages": [{"index": 0, "text": "A", "finish_reason": "stop"}], "page_count": 1}).encode())

    adapter = ocr_deepseek.OcrDeepSeekAdapter(_target("multipart_ocr", capability="ocr", upstream_model="x"), transport=_client(handler))

    result = await adapter.recognize(DocumentInput(data=_png(), suffix=".png"))

    assert seen["fields"] == {"purpose": b"text_recognition"}
    assert result == OcrResult(text="A", pages=1), "处理期间的保活换行在响应体前面，照样按 JSON 解析"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("suffix", "filename", "mime"),
    [
        (".doc", "document.doc", "application/msword"),
        (".docx", "document.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        (".ppt", "document.ppt", "application/vnd.ms-powerpoint"),
        (".pptx", "document.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
        (".gif", "document.gif", "image/gif"),
        (".JPG", "document.jpg", "image/jpeg"),
        (".tiff", "document.tiff", "image/tiff"),
    ],
)
async def test_ocr_names_every_document_format_the_channel_accepts(suffix: str, filename: str, mime: str) -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["files"] = _multipart(request)[1]
        return httpx.Response(200, json={"pages": [{"index": 0, "text": "字", "finish_reason": "stop"}], "page_count": 1})

    adapter = ocr_deepseek.OcrDeepSeekAdapter(_target("multipart_ocr", capability="ocr", upstream_model="x"), transport=_client(handler))

    await adapter.recognize(DocumentInput(data=b"bytes", suffix=suffix))

    assert seen["files"]["file"] == (filename, b"bytes", mime), "MIME 写死在表里，不交给 mimetypes 按平台猜"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "retryable"),
    [
        ({"message": "OCR did not finish in time", "type": "gateway_timeout_error", "param": None, "code": "gateway_timeout_error"}, True),
        ({"message": "service temporarily unavailable", "type": "server_error", "param": None, "code": "server_error"}, True),
        ({"message": "cannot decode image", "type": "invalid_request_error", "param": None, "code": "invalid_request_error"}, False),
        ({"message": "busy", "type": "service_unavailable", "param": None, "code": "service_unavailable"}, True),
    ],
)
async def test_a_failure_after_http_200_is_in_the_body(error: dict, retryable: bool) -> None:
    """上游在 HTTP 200 之后才失败时，错误在 body 里：要改文件的（解码不了 / 加密）不换绑定，超时类的才换。"""
    adapter = ocr_deepseek.OcrDeepSeekAdapter(_target("multipart_ocr", capability="ocr", upstream_model="x"), transport=_client(lambda request: httpx.Response(200, json={"error": error})))

    with pytest.raises(AdapterError) as exc:
        await adapter.recognize(DocumentInput(data=b"x", suffix=".pdf"))

    assert (exc.value.retryable, error["code"] in str(exc.value)) == (retryable, True)


@pytest.mark.asyncio
async def test_ocr_refuses_unsupported_files_and_an_unknown_purpose_before_uploading() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"pages": [], "page_count": 0})

    adapter = ocr_deepseek.OcrDeepSeekAdapter(_target("multipart_ocr", capability="ocr", upstream_model="x"), transport=_client(handler))

    with pytest.raises(AdapterError, match="不支持的文件格式") as refused:
        await adapter.recognize(DocumentInput(data=b"x", suffix=".exe"))
    with pytest.raises(AdapterError, match="purpose") as bad_purpose:
        await ocr_deepseek.OcrDeepSeekAdapter(_target("multipart_ocr", capability="ocr", upstream_model="x", params={"purpose": "layout_v3"}), transport=_client(handler)).recognize(DocumentInput(data=b"x", suffix=".pdf"))

    assert refused.value.retryable is False and bad_purpose.value.retryable is False and seen == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("page_count", "billed"), [(1, 1), (None, 1), (0, 1)])
async def test_a_blank_page_is_empty_not_garbage(page_count: Any, billed: int) -> None:
    """空白页：信封完整、没识别出文字——是空结果不是故障。这一页也送去过识别，账本按处理过的页数记：
    ``page_count`` 可读就用它，没有或不可读退回 upstream 回的页数。"""
    payload: dict[str, Any] = {"pages": [{"index": 0, "text": "  \n", "finish_reason": "stop"}]}
    if page_count is not None:
        payload["page_count"] = page_count
    adapter = ocr_deepseek.OcrDeepSeekAdapter(_target("multipart_ocr", capability="ocr", upstream_model="x"), transport=_client(lambda request: httpx.Response(200, json=payload)))

    with pytest.raises(EmptyResult) as empty:
        await adapter.recognize(DocumentInput(data=_png(), suffix=".png"))

    assert empty.value.pages == billed


@pytest.mark.asyncio
@pytest.mark.parametrize("page_count", [None, 0, "2", -1, True])
async def test_ocr_counts_the_pages_that_have_text_when_the_header_count_is_unusable(page_count: Any) -> None:
    """``page_count`` 缺失或不是正整数时，按有文字的页数计（按页计价，别记成 0 页）。"""
    payload = {"pages": [{"index": 0, "text": "第一页", "finish_reason": "stop"}, {"index": 1, "text": "  ", "finish_reason": "stop"}, {"index": 2, "text": "第三页", "finish_reason": "stop"}]}
    payload["page_count"] = page_count
    adapter = ocr_deepseek.OcrDeepSeekAdapter(_target("multipart_ocr", capability="ocr", upstream_model="x"), transport=_client(lambda request: httpx.Response(200, json=payload)))

    assert (await adapter.recognize(DocumentInput(data=b"x", suffix=".pdf"))).pages == 2


@pytest.mark.asyncio
async def test_ocr_without_a_page_list_is_a_broken_envelope() -> None:
    adapter = ocr_deepseek.OcrDeepSeekAdapter(_target("multipart_ocr", capability="ocr", upstream_model="x"), transport=_client(lambda request: httpx.Response(200, json={"id": "ocr-1", "object": "ocr.result"})))

    with pytest.raises(AdapterError) as exc:
        await adapter.recognize(DocumentInput(data=_png(), suffix=".png"))

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)


# ---------------------------------------------------------------------------
# 语音合成 POST /v1/tools/tts（HTTP 流式音频）/ WebSocket
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tts_streams_the_audio_and_returns_no_timestamps() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(path=request.url.path, auth=request.headers.get("authorization"), body=json.loads(request.content))
        return httpx.Response(200, content=_wav(20), headers={"content-type": "audio/wav"})

    adapter = tts_deepseek.TTSDeepSeekAdapter(_target("stream_tts", capability="tts", upstream_model="tide", params={"gender": "male"}), transport=_client(handler))

    speech = await adapter.synthesize("字" * 100, speed=1.4, output_format="wav", section_id="s-1", emotion="cheerful")

    assert (seen["path"], seen["auth"]) == ("/v1/tools/tts", f"Bearer {KEY}")
    assert seen["body"] == {"text": "字" * 100, "voice_id": "tide", "format": "wav"}, "这条上游没有语速参数：任务语速对它不生效，请求里也没有"
    assert speech == Speech(audio=_wav(20), audio_format="wav", words=(), billable_chars=200), "不返回时间戳：用它配音的片段没有字级字幕"


@pytest.mark.asyncio
async def test_tts_transcodes_when_the_caller_wants_another_container(monkeypatch: pytest.MonkeyPatch) -> None:
    """视频链的落盘与试听要 mp3，这条上游只出 wav / pcm：向它要 wav，再在网关里转码。"""
    calls: list[tuple[bytes, str]] = []

    async def fake_convert(data: bytes, output_format: str) -> bytes:
        calls.append((data, output_format))
        return b"MP3" + data[:4]

    monkeypatch.setattr(media, "convert_audio", fake_convert)
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=_wav(2), headers={"content-type": "audio/wav"})

    adapter = tts_deepseek.TTSDeepSeekAdapter(_target("stream_tts", capability="tts", upstream_model="stella", params={"gender": "female"}), transport=_client(handler))

    speech = await adapter.synthesize("你好", output_format="mp3")

    assert seen["body"]["format"] == "wav" and calls == [(_wav(2), "mp3")]
    assert (speech.audio, speech.audio_format) == (b"MP3RIFF", "mp3")


@pytest.mark.asyncio
async def test_a_long_text_is_refused_before_synthesizing(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    async def fake_over_http(self: tts_deepseek.TTSDeepSeekAdapter, text: str, **kwargs: bool) -> bytes:
        seen.append(text)
        return _wav(1)

    monkeypatch.setattr(tts_deepseek.TTSDeepSeekAdapter, "_over_http", fake_over_http)
    adapter = tts_deepseek.TTSDeepSeekAdapter(_target("stream_tts", capability="tts", upstream_model="stella", params={"gender": "female"}), transport=_client(lambda request: pytest.fail("该拦的要在发请求之前拦")))

    with pytest.raises(AdapterError, match="10000") as refused:
        await adapter.synthesize("中" * 5001)  # 中文一个字算 2 个计费字符

    assert refused.value.retryable is False and seen == [], "请求本身超长：换一条同样上限的绑定也不会好"
    await adapter.synthesize("中" * 5000, output_format="wav")
    assert seen == ["中" * 5000], "刚好到上限不拦"


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"", b'{"error": {"message": "Content Exists Risk", "type": "invalid_request_error"}}'])
async def test_tts_without_wav_audio_fails_instead_of_returning_silence(body: bytes) -> None:
    adapter = tts_deepseek.TTSDeepSeekAdapter(
        _target("stream_tts", capability="tts", upstream_model="stella", params={"gender": "female"}), transport=_client(lambda request: httpx.Response(200, content=body, headers={"content-type": "application/json"}))
    )

    with pytest.raises(AdapterError) as exc:
        await adapter.synthesize("你好")

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raised", "status"),
    [
        (httpx.Response(429, text="rate limited"), 429),
        (httpx.Response(503, text="busy"), 503),
        (httpx.Response(400, json={"error": {"message": "Content Exists Risk", "type": "invalid_request_error"}}), 400),
        (httpx.ReadTimeout("slow"), 504),
        (httpx.ConnectError("refused"), 502),
        (httpx.RemoteProtocolError("cut"), 502),
    ],
)
async def test_tts_http_errors_and_transport_failures_follow_the_fallback_rule(raised: Any, status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if isinstance(raised, httpx.Response):
            return raised
        raise raised

    adapter = tts_deepseek.TTSDeepSeekAdapter(_target("stream_tts", capability="tts", upstream_model="stella", params={"gender": "female"}), transport=_client(handler))

    with pytest.raises(AdapterError) as exc:
        await adapter.synthesize("你好")

    assert (exc.value.status_code, exc.value.retryable) == (status, status in (429, 503, 504, 502))


@pytest.mark.asyncio
async def test_an_unknown_transport_is_refused_before_any_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tts_deepseek, "connect", lambda url, headers: pytest.fail("不该连"))
    adapter = tts_deepseek.TTSDeepSeekAdapter(_target("stream_tts", capability="tts", upstream_model="tide", params={"gender": "male", "transport": "grpc"}), transport=_client(lambda request: pytest.fail("不该发请求")))

    with pytest.raises(AdapterError, match="transport") as refused:
        await adapter.synthesize("你好")

    assert refused.value.retryable is False


@pytest.mark.asyncio
async def test_a_stream_that_ends_early_is_a_failure_not_a_short_clip() -> None:
    """上游文档：合成中途失败表现为响应提前结束，没有错误帧。100 个字的音频不可能只有 0.3 秒。"""
    adapter = tts_deepseek.TTSDeepSeekAdapter(
        _target("stream_tts", capability="tts", upstream_model="stella", params={"gender": "female"}), transport=_client(lambda request: httpx.Response(200, content=_wav(0.3), headers={"content-type": "audio/wav"}))
    )

    with pytest.raises(AdapterError, match="提前结束") as exc:
        await adapter.synthesize("字" * 100, output_format="wav")

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)
    brisk = tts_deepseek.TTSDeepSeekAdapter(
        _target("stream_tts", capability="tts", upstream_model="stella", params={"gender": "female"}), transport=_client(lambda request: httpx.Response(200, content=_wav(6), headers={"content-type": "audio/wav"}))
    )
    with pytest.raises(AdapterError, match="提前结束"):
        await brisk.synthesize("字" * 100, output_format="wav"), "100 个字挤在 6 秒里（每秒 17 个字）：没有人的嘴有这么快，也是被掐断了"
    fast = tts_deepseek.TTSDeepSeekAdapter(
        _target("stream_tts", capability="tts", upstream_model="stella", params={"gender": "female"}), transport=_client(lambda request: httpx.Response(200, content=_wav(12.6), headers={"content-type": "audio/wav"}))
    )
    assert (await fast.synthesize("字" * 100, output_format="wav")).audio == _wav(12.6), "语速快到每秒 8 个字仍然算正常：宁可漏判，不把好音频判坏"


@pytest.mark.asyncio
async def test_markdown_links_do_not_inflate_the_truncation_check() -> None:
    """上游默认先滤掉 markdown（``filter_markdown``）再朗读：链接里的地址不会被读出来。按原文估音节数会把一段完整的音频判成
    「被掐断」——那是可换绑定的失败，桥会重试三次、每次都计费，最后整段配音失败。"""
    links = "\n".join(f"- [第{i}篇](https://example.com/articles/2026/{i:04d}/a-fairly-long-slug-name?utm_source=rss&utm_medium=feed)" for i in range(60))
    text = links + "\n\n" + "字" * 100
    whole = tts_deepseek.TTSDeepSeekAdapter(
        _target("stream_tts", capability="tts", upstream_model="stella", params={"gender": "female"}), transport=_client(lambda request: httpx.Response(200, content=_wav(13), headers={"content-type": "audio/wav"}))
    )

    assert (await whole.synthesize(text, output_format="wav")).audio == _wav(13), "要读的是那 100 个字：13 秒是完整的"

    cut = tts_deepseek.TTSDeepSeekAdapter(
        _target("stream_tts", capability="tts", upstream_model="stella", params={"gender": "female"}), transport=_client(lambda request: httpx.Response(200, content=_wav(3), headers={"content-type": "audio/wav"}))
    )
    with pytest.raises(AdapterError, match="提前结束"):
        await cut.synthesize(text, output_format="wav"), "链接不读了，该拦的照样拦：100 个字只有 3 秒"


@pytest.mark.asyncio
async def test_raw_pcm_comes_from_the_channel_itself_not_from_ffmpeg(monkeypatch: pytest.MonkeyPatch) -> None:
    """这条上游自己就能出原始 PCM（24 kHz、16 位、单声道）：要 pcm 时直接向它要。``pcm`` 不是 ffmpeg 的封装格式名（那里叫
    ``s16le``），交给 ``convert_audio`` 只会得到一句难排查的报错。"""
    monkeypatch.setattr(media, "convert_audio", lambda *args: pytest.fail("原始 PCM 不该再过 ffmpeg"))
    pcm = b"\x00\x01" * (24000 * 3)  # 3 秒
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content)["format"])
        return httpx.Response(200, content=pcm, headers={"content-type": "audio/pcm"})

    adapter = tts_deepseek.TTSDeepSeekAdapter(_target("stream_tts", capability="tts", upstream_model="stella", params={"gender": "female"}), transport=_client(handler))

    speech = await adapter.synthesize("字" * 20, output_format="pcm")

    assert asked == ["pcm"] and (speech.audio, speech.audio_format) == (pcm, "pcm")
    short = tts_deepseek.TTSDeepSeekAdapter(
        _target("stream_tts", capability="tts", upstream_model="stella", params={"gender": "female"}), transport=_client(lambda request: httpx.Response(200, content=pcm[: 24000 * 2 * 8 // 5], headers={"content-type": "audio/pcm"}))
    )
    with pytest.raises(AdapterError, match="提前结束"):
        # 1.6 秒：20 个字至少要读 2.5 秒。时长按「字节数 ÷（采样率 × 2）」算——少除一个 2 就成了 3.2 秒，这段被掐断的流会放过去
        await short.synthesize("字" * 20, output_format="pcm"), "原始 PCM 没有头：时长按字节数算，被掐断的流照样拦"


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"", b'{"error": {"message": "Content Exists Risk", "type": "invalid_request_error"}}'])
async def test_pcm_that_is_not_audio_fails_instead_of_returning_the_error_bytes(body: bytes) -> None:
    """原始 PCM 没有魔数可认：空响应、或 200 里回了 JSON，都不能当成音频交出去。"""
    adapter = tts_deepseek.TTSDeepSeekAdapter(
        _target("stream_tts", capability="tts", upstream_model="stella", params={"gender": "female"}), transport=_client(lambda request: httpx.Response(200, content=body, headers={"content-type": "application/json"}))
    )

    with pytest.raises(AdapterError, match="没有返回音频|不是音频") as exc:
        await adapter.synthesize("字" * 20, output_format="pcm")

    assert (exc.value.retryable, exc.value.status_code) == (True, 502) and KEY not in str(exc.value)


@pytest.mark.asyncio
async def test_a_stream_that_keeps_coming_is_cut_off_instead_of_buffered(monkeypatch: pytest.MonkeyPatch) -> None:
    """整段流式响应体要有上限：上游异常（停不下来的流）不能把它整段读进内存。正常长度的一段音频在上限之内原样读完。"""
    monkeypatch.setattr(adapter_base, "MAX_STREAM_BYTES", 44 + 16000 * 2)
    small = tts_deepseek.TTSDeepSeekAdapter(
        _target("stream_tts", capability="tts", upstream_model="stella", params={"gender": "female"}), transport=_client(lambda request: httpx.Response(200, content=_wav(1), headers={"content-type": "audio/wav"}))
    )
    assert (await small.synthesize("字" * 5, output_format="wav")).audio == _wav(1), "刚好到上限不拦"

    endless = tts_deepseek.TTSDeepSeekAdapter(
        _target("stream_tts", capability="tts", upstream_model="stella", params={"gender": "female"}), transport=_client(lambda request: httpx.Response(200, content=_wav(1.5), headers={"content-type": "audio/wav"}))
    )
    with pytest.raises(AdapterError, match="超过") as exc:
        await endless.synthesize("字" * 5, output_format="wav")

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)


@pytest.mark.asyncio
async def test_a_byte_stream_that_drips_forever_is_cut_off_by_the_whole_call_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """httpx 的 timeout 是「两次读之间的间隔」：上游稳稳地滴水就能一直占着连接与内存，整体墙钟预算要拦得住。"""
    monkeypatch.setattr(adapter_base, "MAX_STREAM_SECONDS", 0.2)

    async def drip():
        while True:
            yield b"\x00\x01" * 100
            await asyncio.sleep(0.02)

    adapter = tts_deepseek.TTSDeepSeekAdapter(
        _target("stream_tts", capability="tts", upstream_model="stella", params={"gender": "female"}),
        transport=_client(lambda request: httpx.Response(200, content=drip(), headers={"content-type": "audio/pcm"})),
    )

    with pytest.raises(AdapterError, match="分钟") as exc:
        await adapter.synthesize("你好", output_format="pcm")

    assert (exc.value.retryable, exc.value.status_code) == (True, 504)


@pytest.mark.asyncio
async def test_wav_from_the_channel_becomes_an_mp3_the_video_pipeline_can_use() -> None:
    """行为级：上游的 wav → 视频链落盘要的 mp3，真跑一遍 ffmpeg（CI 镜像里有）。"""
    adapter = tts_deepseek.TTSDeepSeekAdapter(
        _target("stream_tts", capability="tts", upstream_model="stella", params={"gender": "female"}), transport=_client(lambda request: httpx.Response(200, content=_wav(3), headers={"content-type": "audio/wav"}))
    )

    speech = await adapter.synthesize("字" * 20, output_format="mp3")

    assert speech.audio_format == "mp3" and len(speech.audio) > 500
    assert speech.audio[:3] == b"ID3" or speech.audio[0] == 0xFF, "要么是 ID3 头，要么一上来就是 MPEG 帧同步"


@pytest.mark.asyncio
async def test_tts_reports_the_billed_character_count() -> None:
    """上游按「中文 2、字母数字空格 1」计费：成本账本要记它实际计费的字符数，不是原文长度。"""
    adapter = tts_deepseek.TTSDeepSeekAdapter(
        _target("stream_tts", capability="tts", upstream_model="stella", params={"gender": "female"}), transport=_client(lambda request: httpx.Response(200, content=_wav(2), headers={"content-type": "audio/wav"}))
    )

    speech = await adapter.synthesize("你好 GPT-5", output_format="wav")

    assert (speech.billable_chars, len("你好 GPT-5")) == (10, 8)


class _FakeSocket:
    """按文档的 WS 协议回放：记下客户端发来的帧，再把 ``frames`` 一帧帧发回去；``error`` 是流到一半抛的异常。"""

    def __init__(self, frames: list[Any], error: BaseException | None = None) -> None:
        self.frames = frames
        self.error = error
        self.sent: list[str] = []

    async def __aenter__(self) -> _FakeSocket:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    async def send(self, message: str) -> None:
        self.sent.append(message)

    def __aiter__(self) -> _FakeSocket:
        return self

    async def __anext__(self) -> Any:
        if not self.frames:
            if self.error is not None:
                raise self.error
            raise StopAsyncIteration
        return self.frames.pop(0)


def _patch_connect(monkeypatch: pytest.MonkeyPatch, *sockets: _FakeSocket) -> list[tuple[str, dict[str, str]]]:
    """把 WS 连接依次换成假插座；返回每次连接拿到的 (url, headers)。"""
    opened: list[tuple[str, dict[str, str]]] = []
    queue = list(sockets)

    def fake_connect(url: str, headers: dict[str, str]) -> _FakeSocket:
        opened.append((url, headers))
        return queue.pop(0)

    monkeypatch.setattr(tts_deepseek, "connect", fake_connect)
    return opened


def _ws_adapter() -> tts_deepseek.TTSDeepSeekAdapter:
    return tts_deepseek.TTSDeepSeekAdapter(_target("stream_tts", capability="tts", upstream_model="tide", params={"gender": "male", "transport": "ws"}), transport=_client(lambda request: pytest.fail("WS 传输不该发 HTTP 请求")))


@pytest.mark.asyncio
async def test_tts_over_websocket_reads_until_the_finish_event(monkeypatch: pytest.MonkeyPatch) -> None:
    pcm = b"\x00\x01" * 24000  # 24 kHz、16 位：半秒
    socket = _FakeSocket([pcm[:4000], pcm[4000:], json.dumps({"event": "finish", "code": "success"})])
    opened = _patch_connect(monkeypatch, socket)

    speech = await _ws_adapter().synthesize("你好", speed=1.5, output_format="wav")

    ((url, headers),) = opened
    assert url == "wss://api.deepseek.com/v1/tools/tts?voice_id=tide&format=pcm", "WS 只认 pcm / opus：要 wav 就自己包一个头；没有语速参数可传"
    assert headers == {"Authorization": f"Bearer {KEY}"}, "握手时就带鉴权头"
    assert [json.loads(frame) for frame in socket.sent] == [{"event": "text", "text": "你好"}, {"event": "finish_text"}], "整段文字一次发完就收尾，然后只收不发"
    assert speech == Speech(audio=media.pcm16_to_wav(pcm, sample_rate=24000), audio_format="wav", words=(), billable_chars=4), "收齐到 finish 为止；WS 默认的 pcm 是 24 kHz、16 位、单声道，按这个包头"
    assert tts_deepseek.WS_TIMEOUT_SECONDS >= 30 * 60, "上游单次 / 单会话允许 30 分钟音频：总时长上限不能比它短，否则最长的那段合法文本在 WS 上必然超时"


@pytest.mark.asyncio
async def test_raw_pcm_over_websocket_is_returned_as_it_arrived(monkeypatch: pytest.MonkeyPatch) -> None:
    pcm = b"\x00\x01" * 24000
    _patch_connect(monkeypatch, _FakeSocket([pcm[:4000], pcm[4000:], json.dumps({"event": "finish", "code": "success"})]))

    speech = await _ws_adapter().synthesize("你好", output_format="pcm")

    assert (speech.audio, speech.audio_format) == (pcm, "pcm"), "WS 收到的本来就是原始 PCM：调用方要 pcm 就原样给，不包 WAV 头"


@pytest.mark.asyncio
async def test_a_websocket_session_without_a_successful_finish_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    pcm = b"\x00\x01" * 24000
    base_url = "http://proxy.example/v1"

    def socket(*frames: Any, error: BaseException | None = None) -> _FakeSocket:
        return _FakeSocket(list(frames), error)

    opened = _patch_connect(
        monkeypatch,
        socket(pcm, json.dumps({"event": "finish", "code": "content_filter", "message": "Content Exists Risk"})),
        socket(pcm, json.dumps({"event": "finish", "code": "service_error", "message": "boom"})),
        socket(pcm),
        socket(pcm, error=ConnectionClosed(None, None)),
    )
    adapter = tts_deepseek.TTSDeepSeekAdapter(_target("stream_tts", capability="tts", upstream_model="tide", params={"gender": "male", "transport": "ws"}, base_url=base_url))

    with pytest.raises(AdapterError, match="content_filter") as exc:
        await adapter.synthesize("你好")
    assert exc.value.retryable is False, "内容审核不通过：换一次也不会好"

    with pytest.raises(AdapterError) as exc:
        await adapter.synthesize("你好")
    assert exc.value.retryable is True, "服务端错误值得再试"

    with pytest.raises(AdapterError, match="提前结束") as exc:
        await adapter.synthesize("你好")
    assert (exc.value.retryable, exc.value.status_code) == (True, 502), "连接正常关闭却没等到 finish：音频不完整"

    with pytest.raises(AdapterError, match="中断") as exc:
        await adapter.synthesize("你好")
    assert (exc.value.retryable, exc.value.status_code) == (True, 502)

    assert [url.split("?")[0] for url, _ in opened] == ["ws://proxy.example/v1/tools/tts"] * 4, "管理员配了 http 端点就升到 ws，不硬写 wss"
    assert KEY not in " ".join(url for url, _ in opened), "密钥走握手头，不进 URL（URL 会进日志）"


@pytest.mark.asyncio
async def test_a_websocket_finish_without_any_audio_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """上游说「成功了」却一帧音频都没发：不能交一段空音频出去。"""
    _patch_connect(monkeypatch, _FakeSocket([json.dumps({"event": "finish", "code": "success"})]))

    with pytest.raises(AdapterError, match="没有返回音频") as exc:
        await _ws_adapter().synthesize("你好")

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)


@pytest.mark.asyncio
async def test_a_websocket_stream_that_keeps_coming_is_cut_off_instead_of_buffered(monkeypatch: pytest.MonkeyPatch) -> None:
    """WS 累计收下的帧也要有上限：上游异常（停不下来的音频帧）不能一段段堆进内存，更不能交出半截音频。"""
    monkeypatch.setattr(ws, "MAX_STREAM_BYTES", 100)
    pcm = b"\x00\x01" * 100
    _patch_connect(monkeypatch, _FakeSocket([pcm, pcm, json.dumps({"event": "finish", "code": "success"})]))

    with pytest.raises(AdapterError, match="超过") as exc:
        await _ws_adapter().synthesize("你好")

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)


def test_connect_caps_a_single_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    """``max_size=None`` 是「多大都收」：单条帧就能把内存吃光（库要先收齐一整条才交出来），连接时就要设上限。"""
    import sys
    from types import SimpleNamespace

    captured: dict[str, Any] = {}
    monkeypatch.setitem(sys.modules, "websockets.asyncio.client", SimpleNamespace(connect=lambda url, **kwargs: captured.update(url=url, kwargs=kwargs)))

    ws.connect("wss://up.example/v1/tools/tts", {"Authorization": "Bearer k"})

    assert captured["kwargs"]["max_size"] == ws.MAX_WS_MESSAGE_BYTES and ws.MAX_WS_MESSAGE_BYTES is not None


@pytest.mark.asyncio
async def test_a_text_frame_that_only_mentions_finish_is_ignored_until_the_real_finish_event(monkeypatch: pytest.MonkeyPatch) -> None:
    """文本帧不都是事件：一个不是 JSON、只是提到 finish 的帧不能让解析异常穿出桥，也不能当成结束。"""
    pcm = b"\x00\x01" * 24000
    socket = _FakeSocket([pcm, 'the session is about to "finish"', "{not json", pcm[:10], json.dumps({"event": "finish", "code": "success"})])
    _patch_connect(monkeypatch, socket)

    speech = await _ws_adapter().synthesize("你好", output_format="wav")

    assert speech.audio == media.pcm16_to_wav(b"".join([pcm, pcm[:10]]), sample_rate=24000), "第一帧之后的两条杂音被跳过，音频帧照收"


@pytest.mark.asyncio
async def test_an_unexpected_exception_from_the_websocket_library_becomes_a_degradable_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """``websockets`` 是第三方库：它冒出来的别的异常（坏帧的解码错误之类）也翻成 AdapterError，不让它以原始形态穿出桥的重试环。"""

    class _Broken(_FakeSocket):
        async def __anext__(self) -> Any:
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    _patch_connect(monkeypatch, _Broken([]))

    with pytest.raises(AdapterError, match="UnicodeDecodeError") as exc:
        await _ws_adapter().synthesize("你好")

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)


@pytest.mark.asyncio
async def test_a_gateway_without_websockets_reports_the_missing_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    """``websockets`` 只是传递依赖：网关里没装时不能让 ImportError 以原始形态穿出桥的重试环。这是环境问题，换绑定也不会好。"""
    import sys

    monkeypatch.setitem(sys.modules, "websockets.exceptions", None)
    monkeypatch.setitem(sys.modules, "websockets.asyncio.client", None)

    with pytest.raises(AdapterError, match="websockets") as exc:
        await _ws_adapter().synthesize("你好")

    assert exc.value.retryable is False, "缺的是网关的依赖：重试、换绑定都不会好；REST 传输不受影响"


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "retryable"), [(401, False), (403, False), (429, True), (503, True)])
async def test_a_rejected_websocket_handshake_keeps_the_http_status(monkeypatch: pytest.MonkeyPatch, status: int, retryable: bool) -> None:
    def fake_connect(url: str, headers: dict[str, str]) -> None:
        raise InvalidStatus(Response(status, "rejected", []))

    monkeypatch.setattr(tts_deepseek, "connect", fake_connect)
    adapter = tts_deepseek.TTSDeepSeekAdapter(_target("stream_tts", capability="tts", upstream_model="tide", params={"gender": "male", "transport": "ws"}))

    with pytest.raises(AdapterError) as exc:
        await adapter.synthesize("你好")

    assert (exc.value.retryable, exc.value.status_code) == (retryable, status)


@pytest.mark.asyncio
async def test_an_endpoint_without_a_scheme_is_a_configuration_error_on_the_websocket_path_too(monkeypatch: pytest.MonkeyPatch) -> None:
    """渠道端点不带 scheme 拼不出 ws 地址：是配置问题，重试、换绑定都无济于事，不当成可降级的连接失败（PR #108 评审第 3 轮的低优先级项，在批次 4 补）。"""
    monkeypatch.setattr(tts_deepseek, "connect", lambda url, headers: pytest.fail("不该连"))
    adapter = tts_deepseek.TTSDeepSeekAdapter(_target("stream_tts", capability="tts", upstream_model="tide", params={"gender": "male", "transport": "ws"}, base_url="api.deepseek.com"))

    with pytest.raises(AdapterError, match="http://") as exc:
        await adapter.synthesize("你好")

    assert (exc.value.retryable, exc.value.status_code) == (False, None)


# ---------------------------------------------------------------------------
# 语音识别 POST /v1/tools/asr（multipart，整段上传，没有时间戳）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_transcribe_uploads_a_pcm16_wav_as_is_and_returns_plain_text() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(path=request.url.path)
        seen["files"] = _multipart(request)[1]
        return httpx.Response(200, json={"request_id": "0b8c1c7e", "text": "今天上海的天气怎么样？", "duration_ms": 3200})

    adapter = asr_deepseek.AsrDeepSeekAdapter(_target("multipart_asr", capability="asr", upstream_model="DeepSeek 语音识别"), transport=_client(handler))
    wav = _wav(3.2)

    transcript = await adapter.transcribe(AudioInput(data=wav, suffix=".wav"))

    assert seen["path"] == "/v1/tools/asr"
    assert seen["files"] == {"file": ("audio.wav", wav, "audio/wav")}, "本来就是 16 位 PCM WAV 的原样上传；没有语言参数，也不带上游模型"
    assert transcript == Transcript(text="今天上海的天气怎么样？", utterances=(), duration_ms=3200), "没有时间戳：只有整段文字"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("suffix", "data"),
    [
        ("mp3", b"ID3fake"),
        ("ogg", b"OggS"),
        (".m4a", b"\x00\x00\x00\x18ftypM4A "),
        ("mp4", b"\x00\x00\x00\x18ftypisom"),
        ("wav", _wav(1.0, bits=24)),
        ("wav", _wav(1.0, audio_format=3)),
        ("wav", _wav(1.0, rate=96000)),
        ("wav", _wav(1.0, rate=4000)),
    ],
)
async def test_other_containers_are_normalised_to_pcm16_wav_first(monkeypatch: pytest.MonkeyPatch, suffix: str, data: bytes) -> None:
    """工作区里的录音常见 mp3 / m4a / 视频，直接送会被拒；非 16 位 PCM 或采样率不在支持列表里的 WAV 也一样。"""
    seen: list[bytes] = []

    async def fake_to_wav(raw: bytes) -> bytes:
        seen.append(raw)
        return _wav(0.2)

    monkeypatch.setattr(media, "to_pcm16_wav", fake_to_wav)
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["files"] = _multipart(request)[1]
        return httpx.Response(200, json={"request_id": "r", "text": "字", "duration_ms": 200})

    adapter = asr_deepseek.AsrDeepSeekAdapter(_target("multipart_asr", capability="asr", upstream_model="x"), transport=_client(handler))

    await adapter.transcribe(AudioInput(data=data, suffix=suffix))

    assert seen == [data] and captured["files"]["file"] == ("audio.wav", _wav(0.2), "audio/wav")


@pytest.mark.asyncio
@pytest.mark.parametrize("rate", [8000, 22050, 24000, 32000, 44100, 48000])
async def test_every_documented_sample_rate_is_uploaded_without_transcoding(rate: int) -> None:
    seen: dict[str, Any] = {}
    data = _wav(0.5, rate=rate, channels=2)

    def handler(request: httpx.Request) -> httpx.Response:
        seen["files"] = _multipart(request)[1]
        return httpx.Response(200, json={"request_id": "r", "text": "字", "duration_ms": 500})

    await asr_deepseek.AsrDeepSeekAdapter(_target("multipart_asr", capability="asr", upstream_model="x"), transport=_client(handler)).transcribe(AudioInput(data=data, suffix=".wav"))

    assert seen["files"]["file"] == ("audio.wav", data, "audio/wav"), "文档列的采样率、单 / 双声道都收：双声道由上游取左声道"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("audio", "limit"),
    [(AudioInput(data=_wav(121), suffix=".wav"), "120 秒"), (AudioInput(data=_wav(100, rate=48000), suffix=".wav"), "8MB")],
)
async def test_audio_over_this_channels_limits_is_left_to_the_next_binding(audio: AudioInput, limit: str) -> None:
    """超的是这条渠道的上限，不是请求本身不合法：换一条绑定可能就收。"""
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"request_id": "r", "text": "x", "duration_ms": 1})

    adapter = asr_deepseek.AsrDeepSeekAdapter(_target("multipart_asr", capability="asr", upstream_model="x"), transport=_client(handler))

    with pytest.raises(AdapterError, match=limit) as refused:
        await adapter.transcribe(audio)

    assert (refused.value.retryable, refused.value.status_code, calls) == (True, 413, [])


@pytest.mark.asyncio
async def test_a_recording_in_another_container_reaches_the_channel_as_16khz_pcm_wav() -> None:
    """行为级：mp3 → 16 kHz 单声道 PCM WAV，真跑一遍 ffmpeg（CI 镜像里有）。"""
    mp3 = await media.convert_audio(_wav(1.0), "mp3")
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["files"] = _multipart(request)[1]
        return httpx.Response(200, json={"request_id": "r", "text": "字", "duration_ms": 1000})

    assert media.is_pcm16_wav(mp3) is False, "前提：mp3 不是上游收的形态"

    await asr_deepseek.AsrDeepSeekAdapter(_target("multipart_asr", capability="asr", upstream_model="x"), transport=_client(handler)).transcribe(AudioInput(data=mp3, suffix=".mp3"))

    uploaded = seen["files"]["file"][1]
    facts = media.wav_facts(uploaded)
    assert (facts.audio_format, facts.channels, facts.sample_rate, facts.bits) == (1, 1, 16000, 16)
    assert 950 <= media.wav_duration_ms(uploaded) <= 1150, "mp3 编码器的起止垫片会多出零点几秒"


@pytest.mark.asyncio
async def test_an_hours_long_recording_is_cut_to_size_and_then_refused_without_uploading() -> None:
    """行为级：200 秒的录音归一后只留 125 秒（不把整段 PCM 灌进内存），随后被 120 秒的上限拦下，一个字节都不上传。"""
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"request_id": "r", "text": "x", "duration_ms": 1})

    with pytest.raises(AdapterError, match="120 秒") as refused:
        await asr_deepseek.AsrDeepSeekAdapter(_target("multipart_asr", capability="asr", upstream_model="x"), transport=_client(handler)).transcribe(AudioInput(data=_wav(200, rate=44100), suffix=".wav"))

    assert (refused.value.retryable, refused.value.status_code, calls) == (True, 413, [])
    capped = await media.to_pcm16_wav(_wav(600, rate=44100))
    assert media.wav_duration_ms(capped) == media.MAX_SECONDS * 1000


@pytest.mark.asyncio
async def test_the_duration_and_size_limits_are_inclusive(monkeypatch: pytest.MonkeyPatch) -> None:
    """刚好到上限放行，超了就拦：上限本身是「不超过」。"""
    seen: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(_multipart(request)[1]["file"][1])
        return httpx.Response(200, json={"request_id": "r", "text": "x", "duration_ms": 1000})

    adapter = asr_deepseek.AsrDeepSeekAdapter(_target("multipart_asr", capability="asr", upstream_model="x"), transport=_client(handler))
    monkeypatch.setattr(asr_deepseek, "MAX_SECONDS", 1)
    monkeypatch.setattr(asr_deepseek, "MAX_BYTES", 10 * 1024 * 1024)
    await adapter.transcribe(AudioInput(data=_wav(1.0), suffix=".wav"))
    with pytest.raises(AdapterError, match="1 秒"):
        await adapter.transcribe(AudioInput(data=_wav(1.01), suffix=".wav"))

    monkeypatch.setattr(asr_deepseek, "MAX_SECONDS", 10)
    monkeypatch.setattr(asr_deepseek, "MAX_BYTES", len(_wav(0.5)))
    await adapter.transcribe(AudioInput(data=_wav(0.5), suffix=".wav"))
    monkeypatch.setattr(asr_deepseek, "MAX_BYTES", len(_wav(0.5)) - 1)
    with pytest.raises(AdapterError, match="0MB"):
        await adapter.transcribe(AudioInput(data=_wav(0.5), suffix=".wav"))

    assert len(seen) == 2, "两次刚好到上限的放行，两次超出的都拦在上传之前"


@pytest.mark.asyncio
async def test_an_unusable_duration_in_the_reply_falls_back_to_the_audio_sent() -> None:
    """计费按音频时长：信封里的时长不可用时，用送出去那段音频自己的时长（上传前量过，不是猜的），账本才估得出这一笔。"""
    adapter = asr_deepseek.AsrDeepSeekAdapter(_target("multipart_asr", capability="asr", upstream_model="x"), transport=_client(lambda request: httpx.Response(200, json={"request_id": "r", "text": "字", "duration_ms": "1.2s"})))

    assert (await adapter.transcribe(AudioInput(data=_wav(0.2), suffix=".wav"))).duration_ms == 200


@pytest.mark.asyncio
async def test_transcribe_tells_silence_apart_from_a_broken_envelope() -> None:
    silent = asr_deepseek.AsrDeepSeekAdapter(_target("multipart_asr", capability="asr", upstream_model="x"), transport=_client(lambda request: httpx.Response(200, json={"request_id": "r", "text": "", "duration_ms": 200})))
    with pytest.raises(EmptyResult) as heard_nothing:
        await silent.transcribe(AudioInput(data=_wav(0.2), suffix=".wav"))

    assert heard_nothing.value.duration_ms == 200, "静音照样计费：信封里的时长带出去，账本按它估花费"

    broken = asr_deepseek.AsrDeepSeekAdapter(_target("multipart_asr", capability="asr", upstream_model="x"), transport=_client(lambda request: httpx.Response(200, json={"request_id": "r"})))
    with pytest.raises(AdapterError) as exc:
        await broken.transcribe(AudioInput(data=_wav(0.2), suffix=".wav"))

    assert (exc.value.retryable, exc.value.status_code) == (True, 502), "响应结构与文档不符：不当成「没识别出东西」"


@pytest.mark.asyncio
async def test_an_empty_transcript_without_a_duration_in_the_envelope_is_billed_by_the_audio_sent() -> None:
    """静音照样计费：信封里没带时长时按送出去那段音频的时长带出用量，账本那一行不只标 empty。"""
    silent = asr_deepseek.AsrDeepSeekAdapter(_target("multipart_asr", capability="asr", upstream_model="x"), transport=_client(lambda request: httpx.Response(200, json={"request_id": "r", "text": ""})))

    with pytest.raises(EmptyResult) as heard_nothing:
        await silent.transcribe(AudioInput(data=_wav(0.2), suffix=".wav"))

    assert heard_nothing.value.duration_ms == 200


@pytest.mark.asyncio
async def test_transcribe_needs_bytes_not_a_url() -> None:
    adapter = asr_deepseek.AsrDeepSeekAdapter(_target("multipart_asr", capability="asr", upstream_model="x"), transport=_client(lambda request: pytest.fail("不该发请求")))

    with pytest.raises(AdapterError, match="上传") as refused:
        await adapter.transcribe(AudioInput(url="https://cdn.example/a.wav", suffix=".wav"))

    assert refused.value.retryable is False


# ---------------------------------------------------------------------------
# 本地媒体处理（WAV 头与 ffmpeg 管道）
# ---------------------------------------------------------------------------


def test_wav_facts_are_read_from_the_header() -> None:
    assert media.wav_facts(_wav(1.5)) == media.WavFacts(audio_format=1, channels=1, sample_rate=16000, byte_rate=32000, bits=16, data_bytes=48000)
    assert media.wav_facts(_wav(1.0, rate=44100, channels=2)) == media.WavFacts(audio_format=1, channels=2, sample_rate=44100, byte_rate=176400, bits=16, data_bytes=176400)
    assert media.is_pcm16_wav(_wav(0.1)) is True
    assert media.is_pcm16_wav(_wav(0.1, bits=24)) is False and media.is_pcm16_wav(b"ID3") is False and media.is_pcm16_wav(b"RIFF\x00\x00\x00\x00WAVE") is False


def test_wav_duration_falls_back_to_the_bytes_actually_present() -> None:
    """流式写出的 WAV 头里 data 长度可能是占位值：按实际字节数算。"""
    assert media.wav_duration_ms(_wav(1.5)) == 1500
    for placeholder in (0, 0xFFFFFFFF):
        streamed = bytearray(_wav(2.0))
        streamed[-4 - 64000 : -64000] = struct.pack("<I", placeholder)  # 把 data 长度改成占位值，保留 2 秒的数据
        assert media.wav_duration_ms(bytes(streamed)) == 2000
    assert media.wav_duration_ms(b"not a wav") is None


def test_raw_pcm_gets_a_wav_header() -> None:
    wrapped = media.pcm16_to_wav(b"\x00\x01" * 24000, sample_rate=24000)

    assert media.is_pcm16_wav(wrapped) is True and (media.wav_facts(wrapped).sample_rate, media.wav_duration_ms(wrapped)) == (24000, 1000)


class _Proc:
    def __init__(self, returncode: int = 0, stdout: bytes = b"", stderr: bytes = b"") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


@pytest.mark.asyncio
async def test_to_pcm16_wav_runs_ffmpeg_on_the_dedicated_pool_and_caps_the_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """输出封顶在「上限多一点」：几小时的录音也不会把整段 PCM 灌进内存，时长校验照样拦得住。"""
    runs: list[dict[str, Any]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> _Proc:
        runs.append({"argv": argv, **kwargs})
        return _Proc(stdout=b"RIFF-normalised")

    monkeypatch.setattr(media.subprocess, "run", fake_run)
    monkeypatch.setattr(media, "run_ffmpeg", _no_executor)

    assert await media.to_pcm16_wav(b"ID3raw") == b"RIFF-normalised"

    assert runs == [
        {
            "argv": ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", "pipe:0", "-vn", "-t", "125", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav", "pipe:1"],
            "input": b"ID3raw",
            "capture_output": True,
            "timeout": media.TIMEOUT_SECONDS,
        }
    ]


@pytest.mark.asyncio
async def test_converting_reads_from_the_pipe_and_writes_the_requested_container(monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> _Proc:
        runs.append(argv)
        return _Proc(stdout=b"MP3")

    monkeypatch.setattr(media.subprocess, "run", fake_run)
    monkeypatch.setattr(media, "run_ffmpeg", _no_executor)

    assert await media.convert_audio(b"RIFF", "mp3") == b"MP3"

    assert runs == [["ffmpeg", "-nostdin", "-loglevel", "error", "-i", "pipe:0", "-vn", "-f", "mp3", "pipe:1"]], "输入输出都走管道：字节不落盘"


@pytest.mark.asyncio
async def test_a_format_name_cannot_smuggle_ffmpeg_options(monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> _Proc:
        runs.append(argv)
        return _Proc(stdout=b"x")

    monkeypatch.setattr(media.subprocess, "run", fake_run)
    monkeypatch.setattr(media, "run_ffmpeg", _no_executor)

    for sneaky in ("-y", "mp3 -f concat", "", "mp3\x00"):
        with pytest.raises(AdapterError, match="音频格式") as exc:
            await media.convert_audio(b"RIFF", sneaky)

        assert exc.value.retryable is False
    assert runs == [], "格式名来自落盘路径的后缀，不来自用户输入；真进来了也不交给 ffmpeg 当参数"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "retryable", "reason"),
    [(FileNotFoundError(), False, "ffmpeg"), (subprocess.TimeoutExpired(cmd="ffmpeg", timeout=120), True, "超时"), (_Proc(returncode=1, stderr=b"Invalid data found when processing input"), False, "Invalid data")],
)
async def test_ffmpeg_failures_are_reported_not_raised_raw(monkeypatch: pytest.MonkeyPatch, failure: Any, retryable: bool, reason: str) -> None:
    def fake_run(argv: list[str], **kwargs: Any) -> _Proc:
        if isinstance(failure, _Proc):
            return failure
        raise failure

    monkeypatch.setattr(media.subprocess, "run", fake_run)
    monkeypatch.setattr(media, "run_ffmpeg", _no_executor)

    with pytest.raises(AdapterError, match=reason) as exc:
        await media.convert_audio(b"RIFF", "mp3")

    assert exc.value.retryable is retryable
