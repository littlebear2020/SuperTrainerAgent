"""model-config 批次 2：360 的四个 adapter 与既有实现的包裹（请求构造 / 响应解析 / 错误语义）。

对应计划验证清单「adapter：每个协议族的请求构造与响应解析（mock + 录制的响应样本）」。样本取自
360 开放平台的接口文档（``ai.360.com/docs``）：智搜 ``/v2/mwebsearch``、网页分析 ``/v1/chat/completions``
的 browser 工具、语音识别 ``/v1/audios/generations``、语音合成 ``/v1/audio/stream_speech``。
全部走 ``httpx.MockTransport``，不打真实上游。

测试里的密钥值都是现场生成的占位串。
"""

from __future__ import annotations

import asyncio
import base64
import json
import secrets as pysecrets
import time

import httpx
import pytest

from app.gateway.model_config import adapters
from app.gateway.model_config.adapters import asr_360, base, fetch_360, legacy, search_360, tts_360
from app.gateway.model_config.adapters.base import Adapter, AdapterError, AudioInput, EmptyResult, FetchResult, SearchItem, SearchResult, Speech, Transcript, Utterance, Word, data_url
from app.gateway.model_config.materialize import DispatchTarget
from app.gateway.voice_twin.doubao_tts_client import DoubaoTTSHTTPError

KEY = "sk-360-" + pysecrets.token_hex(8)
BASE_URL = "https://api.360.cn/v1"


def _target(family: str, *, capability: str, upstream_model: str, params: dict | None = None, preset: str | None = "qihu", base_url: str = BASE_URL) -> DispatchTarget:
    return DispatchTarget(
        binding_id="b-1",
        name=f"绑定-{family}",
        capability=capability,
        channel_id="c-1",
        channel_name="360",
        protocol_family=family,
        preset=preset,
        base_url=base_url,
        api_key=KEY,
        upstream_model=upstream_model,
        params=params or {},
        pricing_provider="qihu_" + capability,
    )


def _client(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def _sse(*events: dict) -> bytes:
    return b"".join(f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode() for event in events) + b"data: [DONE]\n\n"


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


# ---------------------------------------------------------------------------
# 登记处
# ---------------------------------------------------------------------------


def test_the_360_adapters_and_the_legacy_implementations_are_registered() -> None:
    assert adapters.lookup("json_search", "qihu") is search_360.Search360Adapter
    assert adapters.lookup("chat_browser", "qihu") is fetch_360.Fetch360Adapter
    assert adapters.lookup("json_asr", "qihu") is asr_360.ASR360Adapter
    assert adapters.lookup("sse_tts", "qihu") is tts_360.TTS360Adapter
    # 本期不写新协议的既有实现：按各自的预设登记
    assert adapters.lookup("ddg_search", "ddg") is legacy.DuckDuckGoSearchAdapter
    assert adapters.lookup("reader_fetch", "jina") is legacy.JinaFetchAdapter
    assert adapters.lookup("reader_fetch", "infoquest") is legacy.InfoQuestFetchAdapter
    assert adapters.lookup("openspeech_tts", "volcengine") is legacy.VolcengineTTSAdapter
    # 组合是按预设登记的：别的预设不跟着成立
    assert adapters.lookup("sse_tts", "volcengine") is None and adapters.lookup("json_search", None) is None


def test_which_implementations_work_without_a_credential() -> None:
    """无密钥的免费实现不算「凭据解析不出来」：DuckDuckGo 与 Jina 没有凭据也能用。"""
    assert legacy.DuckDuckGoSearchAdapter.credential_required is False
    assert legacy.JinaFetchAdapter.credential_required is False
    assert legacy.InfoQuestFetchAdapter.credential_required is True
    for adapter in (search_360.Search360Adapter, fetch_360.Fetch360Adapter, asr_360.ASR360Adapter, tts_360.TTS360Adapter, legacy.VolcengineTTSAdapter):
        assert adapter.credential_required is True


def test_registering_a_different_adapter_for_a_taken_key_is_a_programming_error() -> None:
    with pytest.raises(ValueError, match="already registered"):
        adapters.register("json_search", "qihu", Adapter)
    adapters.register("json_search", "qihu", search_360.Search360Adapter), "重复登记同一个类是无操作"


def test_building_a_target_without_an_adapter_says_so() -> None:
    with pytest.raises(AdapterError, match="尚未接入"):
        adapters.build(_target("json_fetch", capability="fetch", upstream_model="x", preset=None))


@pytest.mark.asyncio
async def test_an_adapter_only_implements_its_own_protocol() -> None:
    adapter = search_360.Search360Adapter(_target("json_search", capability="search", upstream_model="aiso-pro"))

    for call in (adapter.fetch("https://a.example"), adapter.transcribe(AudioInput(data=b"x")), adapter.synthesize("你好")):
        with pytest.raises(AdapterError, match="不支持"):
            await call


# ---------------------------------------------------------------------------
# 智搜 GET /v2/mwebsearch
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_search_sends_the_raw_key_the_tier_and_the_count() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(method=request.method, path=request.url.path, auth=request.headers.get("authorization"), ua=request.headers.get("user-agent"), params=dict(request.url.params))
        return httpx.Response(
            200, json={"errno": 0, "message": "success", "items": [{"title": "车厘子和樱桃的区别", "url": "https://fruit.example/1", "summary_ai": "车厘子是<em>欧洲甜樱桃</em>", "site_name": "果品网", "type": "web", "from": "aiso"}]}
        )

    adapter = search_360.Search360Adapter(_target("json_search", capability="search", upstream_model="aiso-pro", params={"count": 8}), transport=_client(handler))

    result = await adapter.search("车厘子和樱桃有什么区别", max_results=5)

    assert (seen["method"], seen["path"]) == ("GET", "/v2/mwebsearch"), "预设端点带 /v1，智搜在 /v2 下"
    assert seen["auth"] == KEY, "裸 key 鉴权，不带 Bearer"
    assert seen["ua"], "官方示例要求带 User-Agent"
    params = seen["params"]
    assert params["q"] == "车厘子和樱桃有什么区别" and params["ref_prom"] == "aiso-pro", "档位来自绑定的上游模型"
    assert len(params["sid"]) == 36 and "-" in params["sid"], "sid 是每次请求的 uuid"
    assert params["count"] == "5", "调用方要 5 条：不超过绑定的 count"
    assert set(params) == {"q", "ref_prom", "sid", "count"}, "没配的可选参数不下发"
    assert result == SearchResult(query="车厘子和樱桃有什么区别", items=(SearchItem(title="车厘子和樱桃的区别", url="https://fruit.example/1", content="车厘子是欧洲甜樱桃"),)), "飘红标签去掉"


@pytest.mark.asyncio
async def test_search_count_is_the_smaller_of_the_caller_and_the_binding() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["count"] = request.url.params["count"]
        return httpx.Response(200, json={"items": []})

    adapter = search_360.Search360Adapter(_target("json_search", capability="search", upstream_model="aiso-max", params={"count": 8, "fresh_day": 7}), transport=_client(handler))
    await adapter.search("q", max_results=10)
    assert seen["count"] == "8"
    await adapter.search("q", max_results=3)
    assert seen["count"] == "3"

    uncapped = search_360.Search360Adapter(_target("json_search", capability="search", upstream_model="aiso-max", base_url="https://api.360.cn"), transport=_client(handler))
    await uncapped.search("q", max_results=50)
    assert seen["count"] == "20", "官方上限 20；端点没带 /v1 也能拼出智搜地址"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"errno": 0, "message": "success", "items": [{"title": "t", "url": "https://a.example/", "summary": "s"}]},
        {"data": {"result": [{"title": "t", "link": "https://a.example/", "content": "s"}], "total": 1}},
        {"data": [{"title": "t", "url": "https://a.example/", "abstract": "s"}]},
        {"result": [{"name": "t", "url": "https://a.example/", "snippet": "s"}]},
    ],
)
async def test_search_envelopes_are_parsed_tolerantly(payload: dict) -> None:
    """响应信封官方没给 schema：几种常见形态都要能取到结果。"""
    adapter = search_360.Search360Adapter(_target("json_search", capability="search", upstream_model="aiso-pro"), transport=_client(lambda request: httpx.Response(200, json=payload)))

    result = await adapter.search("q")

    assert [(item.title, item.url, item.content) for item in result.items] == [("t", "https://a.example/", "s")]


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [{"errno": 0, "items": []}, {"data": {"result": []}}, {"data": []}])
async def test_an_empty_result_is_an_empty_search_not_a_failure(payload: dict) -> None:
    adapter = search_360.Search360Adapter(_target("json_search", capability="search", upstream_model="aiso-pro"), transport=_client(lambda request: httpx.Response(200, json=payload)))

    assert await adapter.search("q") == SearchResult(query="q")


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [{"errno": 0, "data": ["boom"]}, {"data": {"result": ["boom", 1]}}])
async def test_a_result_list_without_any_object_entry_fails_loudly_and_degrades(payload: dict) -> None:
    """列表里有东西、却一条都不是对象：结构与文档不符，报可降级的错交给下一条绑定——只有空列表才是「没搜到」。"""
    adapter = search_360.Search360Adapter(_target("json_search", capability="search", upstream_model="aiso-pro"), transport=_client(lambda request: httpx.Response(200, json=payload)))

    with pytest.raises(AdapterError) as exc:
        await adapter.search("q")

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [{"foo": "bar"}, {"items": [{"x": 1}]}, ["not", "a", "dict"]])
async def test_an_unrecognizable_search_envelope_fails_loudly_and_degrades(payload) -> None:
    """结构不认识不等于没有结果：报可降级的错，交给下一条绑定，不把「没看懂」当成「没搜到」。"""
    adapter = search_360.Search360Adapter(_target("json_search", capability="search", upstream_model="aiso-pro"), transport=_client(lambda request: httpx.Response(200, json=payload)))

    with pytest.raises(AdapterError) as exc:
        await adapter.search("q")

    assert exc.value.retryable is True


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [{"errno": 10943, "message": f"invalid ref_prom for {KEY}"}, {"error": {"code": "10943", "message": f"bad request {KEY}"}}])
async def test_an_error_envelope_is_not_retried_and_does_not_echo_the_key(payload: dict) -> None:
    adapter = search_360.Search360Adapter(_target("json_search", capability="search", upstream_model="aiso-pro"), transport=_client(lambda request: httpx.Response(200, json=payload)))

    with pytest.raises(AdapterError) as exc:
        await adapter.search("q")

    assert exc.value.retryable is False, "接口自己报的错（没开通这个档位 / 参数不合法）：换一条同样的绑定也不会好"
    assert KEY not in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "retryable"), [(429, True), (500, True), (503, True), (408, True), (400, False), (401, False), (403, False), (402, False)])
async def test_http_errors_follow_the_fallback_rule_and_never_echo_the_key(status: int, retryable: bool) -> None:
    adapter = search_360.Search360Adapter(_target("json_search", capability="search", upstream_model="aiso-pro"), transport=_client(lambda request: httpx.Response(status, text=f"denied: Authorization {KEY}")))

    with pytest.raises(AdapterError) as exc:
        await adapter.search("q")

    assert (exc.value.retryable, exc.value.status_code) == (retryable, status)
    assert KEY not in str(exc.value), "有的网关把收到的 key 原样写进 4xx 的正文：异常消息里要擦掉"


@pytest.mark.asyncio
@pytest.mark.parametrize(("error", "status"), [(httpx.ReadTimeout("slow"), 504), (httpx.ConnectTimeout("slow"), 504), (httpx.ConnectError("refused"), 502)])
async def test_timeouts_and_transport_failures_are_retryable(error: Exception, status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    adapter = search_360.Search360Adapter(_target("json_search", capability="search", upstream_model="aiso-pro"), transport=_client(handler))

    with pytest.raises(AdapterError) as exc:
        await adapter.search("q")

    assert (exc.value.retryable, exc.value.status_code) == (True, status)


# ---------------------------------------------------------------------------
# 网页分析 chat_browser
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_asks_the_browser_tool_for_the_page_text() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(path=request.url.path, auth=request.headers.get("authorization"), body=json.loads(request.content))
        return httpx.Response(200, json={"id": "chatcmpl-x", "model": "360gpt-pro", "choices": [{"index": 0, "message": {"role": "assistant", "content": "这是网页的正文。"}}]})

    adapter = fetch_360.Fetch360Adapter(_target("chat_browser", capability="fetch", upstream_model="360gpt-pro"), transport=_client(handler))

    result = await adapter.fetch("https://news.example/a/1")

    assert (seen["path"], seen["auth"]) == ("/v1/chat/completions", f"Bearer {KEY}")
    body = seen["body"]
    assert (body["model"], body["stream"]) == ("360gpt-pro", False)
    assert body["tools"] == [{"type": "browser", "browser": {"open_url": {"url": ["https://news.example/a/1"]}}}]
    assert body["messages"] == [{"role": "user", "content": fetch_360._PROMPT}], "固定提示词：要正文，不要总结"
    assert "保持原文" in fetch_360._PROMPT and "不要总结" in fetch_360._PROMPT
    assert result == FetchResult(text="这是网页的正文。", pages=1)


@pytest.mark.asyncio
async def test_fetch_truncates_like_the_reader_tools() -> None:
    adapter = fetch_360.Fetch360Adapter(_target("chat_browser", capability="fetch", upstream_model="360gpt-pro"), transport=_client(lambda request: httpx.Response(200, json={"choices": [{"message": {"content": "字" * 6000}}]})))

    result = await adapter.fetch("https://a.example")

    assert len(result.text) == fetch_360.MAX_CHARS == 4096, "与 Jina / InfoQuest 的 web_fetch 同一个上限"


@pytest.mark.asyncio
@pytest.mark.parametrize("content", ["", "   ", "无正文"])
async def test_a_page_the_browser_could_not_read_degrades_to_the_next_binding(content: str) -> None:
    """静态页抓不到、要动态加载——这是网页分析的已知损失，交给下一条绑定（Reader）去抓。"""
    adapter = fetch_360.Fetch360Adapter(_target("chat_browser", capability="fetch", upstream_model="360gpt-pro"), transport=_client(lambda request: httpx.Response(200, json={"choices": [{"message": {"content": content}}]})))

    with pytest.raises(EmptyResult) as exc:
        await adapter.fetch("https://a.example")

    assert (exc.value.retryable, exc.value.status_code) == (True, None), "上游调用是成功的、只是没有正文：交给下一条绑定，但别在账本里记一个并不存在的 502"
    assert exc.value.pages == 1, "这一页确实分析过了：按一页记账，与读到正文时同一个用量"


@pytest.mark.asyncio
async def test_a_browser_tool_error_is_not_retried() -> None:
    adapter = fetch_360.Fetch360Adapter(_target("chat_browser", capability="fetch", upstream_model="360gpt-pro"), transport=_client(lambda request: httpx.Response(200, json={"error": {"code": "10943", "message": f"no model {KEY}"}})))

    with pytest.raises(AdapterError) as exc:
        await adapter.fetch("https://a.example")

    assert (exc.value.retryable, KEY in str(exc.value)) == (False, False)


# ---------------------------------------------------------------------------
# 语音识别 POST /v1/audios/generations
# ---------------------------------------------------------------------------

_EXTRA_DATA = {
    "audio_info": {"duration": 65448},
    "result": {
        "additions": {"duration": "65448"},
        "text": "有宝贝打出了鼓励",
        "utterances": [{"end_time": 3610, "start_time": 530, "text": "有宝贝打出了鼓励", "words": [{"confidence": 0, "end_time": 610, "start_time": 530, "text": "有"}, {"confidence": 0, "end_time": 810, "start_time": 690, "text": "宝"}]}],
    },
}


@pytest.mark.asyncio
async def test_transcribe_sends_local_audio_as_a_data_url_and_parses_timestamps() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(path=request.url.path, auth=request.headers.get("authorization"), body=json.loads(request.content))
        return httpx.Response(200, json={"created": 1752142489, "data": {"id": "2025071018144680A1FC555C9FD9CF7165", "status": "", "extra_data": json.dumps(_EXTRA_DATA, ensure_ascii=False)}})

    adapter = asr_360.ASR360Adapter(_target("json_asr", capability="asr", upstream_model="volcengine/asr-turbo"), transport=_client(handler))

    result = await adapter.transcribe(AudioInput(data=b"ID3fake-audio", suffix=".mp3", duration_ms=65448))

    assert (seen["path"], seen["auth"]) == ("/v1/audios/generations", f"Bearer {KEY}")
    assert seen["body"] == {
        "model": "volcengine/asr-turbo",
        "extra_body": {"user": {"uid": "deerflow"}, "audio": {"url": "data:audio/mpeg;base64," + _b64(b"ID3fake-audio")}, "request": {"model_name": "bigmodel"}},
    }
    assert result == Transcript(
        text="有宝贝打出了鼓励",
        utterances=(Utterance(text="有宝贝打出了鼓励", start_ms=530, end_ms=3610, words=(Word(text="有", start_ms=530, end_ms=610, confidence=0.0), Word(text="宝", start_ms=690, end_ms=810, confidence=0.0))),),
        duration_ms=65448,
    ), "extra_data 是一段 JSON 字符串；时间是毫秒"


@pytest.mark.asyncio
async def test_transcribe_prefers_a_public_url_and_accepts_an_extra_data_object() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"data": {"id": "x", "status": "", "extra_data": _EXTRA_DATA}})

    adapter = asr_360.ASR360Adapter(_target("json_asr", capability="asr", upstream_model="volcengine/asr-turbo"), transport=_client(handler))

    result = await adapter.transcribe(AudioInput(url="https://cdn.example/a.mp3", data=b"ignored"))

    assert seen["body"]["extra_body"]["audio"] == {"url": "https://cdn.example/a.mp3"}
    assert result.text == "有宝贝打出了鼓励", "extra_data 万一直接是对象也认"


@pytest.mark.asyncio
async def test_transcribe_surfaces_upstream_errors_without_the_key() -> None:
    adapter = asr_360.ASR360Adapter(
        _target("json_asr", capability="asr", upstream_model="volcengine/asr-turbo"), transport=_client(lambda request: httpx.Response(200, json={"error": {"code": "21701", "message": f"internal error, audio download failed {KEY}"}}))
    )

    with pytest.raises(AdapterError) as exc:
        await adapter.transcribe(AudioInput(data=b"x"))

    assert ("21701" in str(exc.value)) and exc.value.retryable is False and KEY not in str(exc.value)


@pytest.mark.asyncio
async def test_transcribe_rejects_a_response_without_any_transcript() -> None:
    adapter = asr_360.ASR360Adapter(_target("json_asr", capability="asr", upstream_model="volcengine/asr-turbo"), transport=_client(lambda request: httpx.Response(200, json={"data": {"id": "x", "status": "", "extra_data": "{}"}})))

    with pytest.raises(AdapterError) as exc:
        await adapter.transcribe(AudioInput(data=b"x"))

    assert exc.value.retryable is True, "结构与文档不符：不静默成「没识别到语音」"
    assert type(exc.value) is AdapterError, "信封残缺是协议问题，不是「这段音频里没有话」"


@pytest.mark.asyncio
async def test_transcribe_tells_silence_apart_from_a_broken_envelope() -> None:
    """信封完整、只是没识别到东西（比如一段静音）是 EmptyResult：值得换下一条绑定，探活却算调通。"""
    extra = json.dumps({"audio_info": {"duration": 200}, "result": {"text": "", "utterances": []}})
    adapter = asr_360.ASR360Adapter(_target("json_asr", capability="asr", upstream_model="volcengine/asr-turbo"), transport=_client(lambda request: httpx.Response(200, json={"data": {"id": "x", "status": "", "extra_data": extra}})))

    with pytest.raises(EmptyResult) as recognized_nothing:
        await adapter.transcribe(AudioInput(data=b"x"))

    assert recognized_nothing.value.retryable is True, "交给下一条绑定再试"
    assert recognized_nothing.value.duration_ms == 200, "静音照样计费：信封里的时长带出去，账本按它估花费"


@pytest.mark.asyncio
async def test_an_empty_transcript_without_a_duration_in_the_envelope_carries_no_usage() -> None:
    """信封里没有 audio_info 也不猜：用量留空，账本那一行只标 empty。"""
    extra = json.dumps({"result": {"text": "", "utterances": []}})
    adapter = asr_360.ASR360Adapter(_target("json_asr", capability="asr", upstream_model="volcengine/asr-turbo"), transport=_client(lambda request: httpx.Response(200, json={"data": {"id": "x", "status": "", "extra_data": extra}})))

    with pytest.raises(EmptyResult) as recognized_nothing:
        await adapter.transcribe(AudioInput(data=b"x"))

    assert recognized_nothing.value.duration_ms is None


@pytest.mark.asyncio
@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity"])
async def test_non_finite_numbers_in_the_envelope_do_not_crash_the_capability(number: str) -> None:
    """上游 200 里的 NaN / Infinity 不是整数：``int()`` 会抛 ValueError / OverflowError，不能让它把整条能力带倒。"""
    extra = json.dumps(
        {"audio_info": {"duration": number}, "result": {"text": "你好", "utterances": [{"start_time": number, "end_time": number, "text": "你好", "words": [{"start_time": number, "end_time": number, "text": "你", "confidence": 0.9}]}]}}
    )
    adapter = asr_360.ASR360Adapter(_target("json_asr", capability="asr", upstream_model="volcengine/asr-turbo"), transport=_client(lambda request: httpx.Response(200, json={"data": {"id": "x", "status": "", "extra_data": extra}})))

    result = await adapter.transcribe(AudioInput(data=b"x"))

    assert result.text == "你好", "转写本身是好的：坏数字只当它没给"
    assert result.duration_ms is None and (result.utterances[0].start_ms, result.utterances[0].end_ms) == (0, 0)


def test_the_data_url_mime_type_does_not_depend_on_the_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(base.mimetypes, "guess_type", lambda *_args, **_kwargs: ("audio/x-wav", None))

    assert data_url(AudioInput(data=b"RIFF", suffix=".wav")) == "data:audio/wav;base64,UklGRg=="
    assert data_url(AudioInput(data=b"ID3", suffix=".MP3")).startswith("data:audio/mpeg;base64,"), "后缀不分大小写"
    assert data_url(AudioInput(data=b"x", suffix=".unknown")).startswith("data:audio/x-wav;base64,"), "表里没有的才交给 mimetypes"


# ---------------------------------------------------------------------------
# 语音合成 POST /v1/audio/stream_speech
# ---------------------------------------------------------------------------

_WORDS = [
    {"confidence": 0.89597625, "endTime": 0.335, "startTime": 0.195, "word": "你"},
    {"confidence": 0.9182152, "endTime": 0.725, "startTime": 0.335, "word": "好，"},
]


def _tts_events() -> bytes:
    return _sse(
        {"code": 0, "message": "OK", "data": _b64(b"MP3A"), "sentence": {"phonemes": [], "text": "你好，语音测试", "words": _WORDS}, "usage": {"text_words": 7}},
        {"code": 0, "message": "OK", "data": _b64(b"MP3B"), "sentence": {"phonemes": [], "text": "", "words": []}, "usage": {"text_words": 0}},
    )


@pytest.mark.asyncio
async def test_synthesize_streams_base64_chunks_and_word_timestamps() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(path=request.url.path, auth=request.headers.get("authorization"), body=json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_tts_events())

    adapter = tts_360.TTS360Adapter(_target("sse_tts", capability="tts", upstream_model="zh_female_vv_uranus_bigtts", params={"gender": "female"}), transport=_client(handler))

    speech = await adapter.synthesize("你好，语音测试")

    assert (seen["path"], seen["auth"]) == ("/v1/audio/stream_speech", f"Bearer {KEY}")
    assert seen["body"] == {
        "model": "volcengine/seed-tts-2.0",
        "response_format": "mp3",
        "extra_body": {
            "user": {"uid": "deerflow"},
            "req_params": {"text": "你好，语音测试", "speaker": "zh_female_vv_uranus_bigtts", "audio_params": {"format": "mp3", "sample_rate": 24000, "enable_timestamp": True}, "additions": '{"disable_markdown_filter": true}'},
        },
    }, "默认路径只发文档写明的参数：语速是 1.0 时不下发 speed_ratio"
    assert speech == Speech(
        audio=b"MP3AMP3B",
        audio_format="mp3",
        words=({"word": "你", "startTime": 0.195, "endTime": 0.335, "confidence": 0.89597625}, {"word": "好，", "startTime": 0.335, "endTime": 0.725, "confidence": 0.9182152}),
    ), "words 的形状与字节 SSE 的字级时间戳相同，字幕生成可以复用"


@pytest.mark.asyncio
@pytest.mark.parametrize(("speed", "sent"), [(0.0, 0.0), (0.7, 0.7), (1.0, None), (None, None)])
async def test_only_the_default_speed_is_left_out_of_the_request(speed: float | None, sent: float | None) -> None:
    """语速是 1.0（或没给）才不下发；0.0 这样的坏值原样交给上游报参数错误，不悄悄按默认语速出一段与请求不符的音频。"""
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["req_params"] = json.loads(request.content)["extra_body"]["req_params"]
        return httpx.Response(200, content=_sse({"code": 0, "data": _b64(b"MP3A"), "sentence": {"text": "你", "words": []}}))

    adapter = tts_360.TTS360Adapter(_target("sse_tts", capability="tts", upstream_model="speaker-1"), transport=_client(handler))

    await adapter.synthesize("你好", speed=speed)

    assert seen["req_params"].get("speed_ratio") == sent, "只有默认的 1.0 与没给不下发"


@pytest.mark.asyncio
async def test_synthesize_passes_a_non_default_speed_and_a_pinned_model() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_tts_events())

    adapter = tts_360.TTS360Adapter(_target("sse_tts", capability="tts", upstream_model="speaker-1", params={"gender": "male", "model": "qihoo/tts-x"}), transport=_client(handler))

    speech = await adapter.synthesize("你好", speed=1.3, output_format="wav")

    req_params = seen["body"]["extra_body"]["req_params"]
    assert (seen["body"]["model"], seen["body"]["response_format"], req_params["speed_ratio"], req_params["speaker"]) == ("qihoo/tts-x", "wav", 1.3, "speaker-1")
    assert req_params["audio_params"]["format"] == "wav" and speech.audio_format == "wav"


@pytest.mark.asyncio
async def test_a_non_zero_sse_code_is_an_error_without_the_key() -> None:
    body = _sse({"code": 500, "message": f"speaker not found: {KEY}", "data": ""})
    adapter = tts_360.TTS360Adapter(
        _target("sse_tts", capability="tts", upstream_model="speaker-1", params={"gender": "male"}), transport=_client(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body))
    )

    with pytest.raises(AdapterError) as exc:
        await adapter.synthesize("你好")

    assert exc.value.retryable is False and KEY not in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["0", "", "   ", 20000000, "20000000"])
async def test_a_success_code_arriving_as_a_string_or_blank_is_still_a_success(code: object) -> None:
    """360 网关会把成功的 code 下发成字符串 "0" 或空串（豆包客户端 2026-07-22 审计遇到的是同一类形态）；火山 V3 流末尾的
    SessionFinish 是 20000000，被透传进来也是成功。按数字严格比较会让整条绑定恒定不可用。"""
    body = _sse({"code": code, "message": "OK", "data": _b64(b"MP3A"), "sentence": {"text": "你", "words": []}})
    adapter = tts_360.TTS360Adapter(
        _target("sse_tts", capability="tts", upstream_model="speaker-1", params={"gender": "male"}), transport=_client(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body))
    )

    speech = await adapter.synthesize("你好")

    assert speech.audio == b"MP3A"


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["500", " 500 ", "45000001"])
async def test_a_failure_code_in_any_shape_is_reported_with_that_code(code: str) -> None:
    body = _sse({"code": code, "message": f"speaker not found: {KEY}", "data": ""})
    adapter = tts_360.TTS360Adapter(
        _target("sse_tts", capability="tts", upstream_model="speaker-1", params={"gender": "male"}), transport=_client(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body))
    )

    with pytest.raises(AdapterError) as exc:
        await adapter.synthesize("你好")

    assert code.strip() in str(exc.value) and exc.value.retryable is False and KEY not in str(exc.value)


@pytest.mark.asyncio
async def test_synthesize_without_any_audio_fails_instead_of_returning_silence() -> None:
    body = _sse({"code": 0, "message": "OK", "data": "", "sentence": {"phonemes": [], "text": "", "words": []}, "usage": {"text_words": 0}})
    adapter = tts_360.TTS360Adapter(
        _target("sse_tts", capability="tts", upstream_model="speaker-1", params={"gender": "male"}), transport=_client(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body))
    )

    with pytest.raises(AdapterError) as exc:
        await adapter.synthesize("你好")

    assert exc.value.retryable is True


@pytest.mark.asyncio
async def test_a_bad_base64_chunk_is_an_adapter_error_not_a_raw_exception() -> None:
    """SSE 的音频片段不是合法 base64：转成可降级的 AdapterError，不让 binascii.Error 以原始形态穿出 HTTP 处理链。"""
    body = _sse({"code": 0, "message": "OK", "data": "broken!", "sentence": {"phonemes": [], "text": "你好", "words": []}})
    adapter = tts_360.TTS360Adapter(
        _target("sse_tts", capability="tts", upstream_model="speaker-1", params={"gender": "male"}), transport=_client(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body))
    )

    with pytest.raises(AdapterError) as exc:
        await adapter.synthesize("你好")

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)


@pytest.mark.asyncio
@pytest.mark.parametrize("chunk", ["MP3A!", "MP3A\x00", "MP3A=!", "👊MP3A"])
async def test_a_chunk_with_stray_characters_is_rejected_instead_of_decoded_into_garbage(chunk: str) -> None:
    """标准解码器会静默丢掉非 base64 字符：''MP3A!'' 照样解出 3 个字节、拼进音频——下游拿到一段定位不了的损坏音频。"""
    body = _sse({"code": 0, "message": "OK", "data": chunk, "sentence": {"phonemes": [], "text": "你好", "words": []}})
    adapter = tts_360.TTS360Adapter(
        _target("sse_tts", capability="tts", upstream_model="speaker-1", params={"gender": "male"}), transport=_client(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body))
    )

    with pytest.raises(AdapterError, match="base64") as exc:
        await adapter.synthesize("你好")

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)


@pytest.mark.asyncio
async def test_line_wrapped_base64_still_decodes() -> None:
    """严格校验之前先去掉空白：有的上游会把 base64 折行，这不是损坏。"""
    wrapped = _b64(b"MP3AUDIO")
    body = _sse({"code": 0, "message": "OK", "data": "\n".join((wrapped[:4], wrapped[4:8], wrapped[8:])), "sentence": {"phonemes": [], "text": "你好", "words": []}})
    adapter = tts_360.TTS360Adapter(
        _target("sse_tts", capability="tts", upstream_model="speaker-1", params={"gender": "male"}), transport=_client(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body))
    )

    assert (await adapter.synthesize("你好")).audio == b"MP3AUDIO"


@pytest.mark.asyncio
async def test_a_stream_that_breaks_off_midway_is_retryable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("stalled", request=request)

    adapter = tts_360.TTS360Adapter(_target("sse_tts", capability="tts", upstream_model="speaker-1", params={"gender": "male"}), transport=_client(handler))

    with pytest.raises(AdapterError) as exc:
        await adapter.synthesize("你好")

    assert (exc.value.retryable, exc.value.status_code) == (True, 504)


@pytest.mark.asyncio
async def test_an_sse_stream_that_keeps_coming_is_cut_off_instead_of_buffered(monkeypatch: pytest.MonkeyPatch) -> None:
    """SSE 也要有累计字节上限：上游异常（停不下来的事件流）不能把音频一段段堆进内存，交出半截音频。"""
    monkeypatch.setattr(base, "MAX_STREAM_BYTES", 400)
    event = {"code": 0, "message": "OK", "data": _b64(b"MP3A" * 40), "sentence": {"phonemes": [], "text": "你好", "words": []}}
    adapter = tts_360.TTS360Adapter(
        _target("sse_tts", capability="tts", upstream_model="speaker-1", params={"gender": "male"}),
        transport=_client(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(event, event, event, event))),
    )

    with pytest.raises(AdapterError, match="超过") as exc:
        await adapter.synthesize("你好")

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)


@pytest.mark.asyncio
async def test_an_sse_stream_that_drips_forever_is_cut_off_by_the_whole_call_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """httpx 的 timeout 是「两次读之间的间隔」：上游稳稳地滴水就能一直占着连接与内存，整体墙钟预算要拦得住。"""
    monkeypatch.setattr(base, "MAX_STREAM_SECONDS", 0.2)

    async def drip():
        while True:
            yield b'data: {"code": 0, "message": "OK", "data": "", "sentence": {"words": []}}\n\n'
            await asyncio.sleep(0.02)

    adapter = tts_360.TTS360Adapter(
        _target("sse_tts", capability="tts", upstream_model="speaker-1", params={"gender": "male"}),
        transport=_client(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=drip())),
    )

    with pytest.raises(AdapterError, match="分钟") as exc:
        await adapter.synthesize("你好")

    assert (exc.value.retryable, exc.value.status_code) == (True, 504)


@pytest.mark.asyncio
async def test_an_sse_stream_without_line_breaks_is_cut_off_before_it_is_buffered(monkeypatch: pytest.MonkeyPatch) -> None:
    """累计上限不能被「没有换行的流」绕开：``aiter_lines`` 要先收齐一整行才交得出来，没有 ``\\n`` 的上游会在
    httpx 的行缓冲里一直堆，计数那一步永远等不到。"""
    monkeypatch.setattr(base, "MAX_STREAM_BYTES", 400)
    produced = 0

    async def without_newlines():
        nonlocal produced
        for _ in range(1000):
            produced += 1
            yield b"x" * 1024
            await asyncio.sleep(0)

    adapter = tts_360.TTS360Adapter(
        _target("sse_tts", capability="tts", upstream_model="speaker-1", params={"gender": "male"}),
        transport=_client(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=without_newlines())),
    )

    with pytest.raises(AdapterError, match="超过") as exc:
        await adapter.synthesize("你好")

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)
    assert produced < 10, f"应该在第一块就中止，实际读了 {produced} 块（1 MB 全进了行缓冲）"


@pytest.mark.asyncio
async def test_one_very_long_line_is_buffered_in_linear_time() -> None:
    """一整行很长的流（base64 音频分片、或根本没有换行的异常流）要按线性时间收：每来一块就把整段行缓冲复制
    并重扫一遍是 O(n²)，在 100 MB 上限内会累计几十 GB 的同步拷贝，跑在事件循环上会卡住同一 worker 的其它请求。"""
    chunk_count, chunk_size = 8000, 8192

    async def one_long_line():
        for _ in range(chunk_count):
            yield b"x" * chunk_size

    adapter = tts_360.TTS360Adapter(
        _target("sse_tts", capability="tts", upstream_model="speaker-1", params={"gender": "male"}),
        transport=_client(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=one_long_line())),
    )

    started = time.perf_counter()
    with pytest.raises(AdapterError, match="没有返回音频"):
        await adapter.synthesize("你好")
    elapsed = time.perf_counter() - started

    # 线性处理这 64 MB 只要零点几秒（实测 0.65 秒；按块整段重扫是 8.5 秒）；阈值留了六倍给慢机器与并行跑测的抖动
    assert elapsed < 4.0, f"{chunk_count} 块 × {chunk_size} 字节的一整行花了 {elapsed:.2f} 秒：处理时间随块数平方增长"


@pytest.mark.asyncio
async def test_a_final_event_without_a_trailing_newline_is_still_delivered() -> None:
    """流尾那一行可以没有换行符（SSE 允许最后一条不带终止符）：仍然要交出去。"""
    event = {"code": 0, "message": "OK", "data": _b64(b"MP3AUDIO"), "sentence": {"phonemes": [], "text": "你好", "words": []}}
    body = f"data: {json.dumps(event, ensure_ascii=False)}".encode()

    adapter = tts_360.TTS360Adapter(
        _target("sse_tts", capability="tts", upstream_model="speaker-1", params={"gender": "male"}),
        transport=_client(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)),
    )

    assert (await adapter.synthesize("你好")).audio == b"MP3AUDIO"


# ---------------------------------------------------------------------------
# 既有实现：行为不变，只把「错误形态的输出」翻成可降级的错
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_duckduckgo_is_invoked_through_its_existing_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    import deerflow.community.ddg_search.tools as ddg

    calls: list[dict] = []

    class _Tool:
        async def ainvoke(self, args: dict):
            calls.append(args)
            return json.dumps({"query": args["query"], "total_results": 1, "results": [{"title": "t", "url": "https://a.example/", "content": "c"}]}, ensure_ascii=False)

    monkeypatch.setattr(ddg, "web_search_tool", _Tool())
    adapter = legacy.DuckDuckGoSearchAdapter(_target("ddg_search", capability="search", upstream_model="DuckDuckGo", preset="ddg", base_url=None))

    result = await adapter.search("q", max_results=7)

    assert calls == [{"query": "q", "max_results": 7}], "参数原样交给既有工具（它自己再按 tools 段的配置决定条数）"
    assert result.items == (SearchItem(title="t", url="https://a.example/", content="c"),), "输出形态与 yaml 时代一致"


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [json.dumps({"error": "No results found", "query": "q"}), json.dumps({"error": " No results found "})])
async def test_duckduckgos_no_results_line_is_an_empty_result_not_a_failure(monkeypatch: pytest.MonkeyPatch, reply: str) -> None:
    """「No results found」是既有工具的正常空结果形态。它把网络失败（DDG 直连不通是常态）也吞成同一句话，分不开——
    所以照样交给下一条绑定；但它是「调通了、没有内容」，不是上游故障：账本不记错误、试过的都空时工具回「没有结果」。"""
    import deerflow.community.ddg_search.tools as ddg

    class _Tool:
        async def ainvoke(self, args: dict):
            return reply

    monkeypatch.setattr(ddg, "web_search_tool", _Tool())
    adapter = legacy.DuckDuckGoSearchAdapter(_target("ddg_search", capability="search", upstream_model="DuckDuckGo", preset="ddg", base_url=None))

    with pytest.raises(EmptyResult) as exc:
        await adapter.search("q")

    assert (exc.value.retryable, exc.value.status_code) == (True, None), "换下一条绑定，但不是一个并不存在的 502"


@pytest.mark.asyncio
async def test_any_other_duckduckgo_error_output_is_a_degradable_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    import deerflow.community.ddg_search.tools as ddg

    class _Tool:
        async def ainvoke(self, args: dict):
            return json.dumps({"error": "backend returned status 500"})

    monkeypatch.setattr(ddg, "web_search_tool", _Tool())
    adapter = legacy.DuckDuckGoSearchAdapter(_target("ddg_search", capability="search", upstream_model="DuckDuckGo", preset="ddg", base_url=None))

    with pytest.raises(AdapterError) as exc:
        await adapter.search("q")

    assert (exc.value.retryable, exc.value.status_code) == (True, 502) and not isinstance(exc.value, EmptyResult)


@pytest.mark.asyncio
@pytest.mark.parametrize(("preset", "adapter_class"), [("jina", legacy.JinaFetchAdapter), ("infoquest", legacy.InfoQuestFetchAdapter)])
async def test_reader_fetch_runs_the_existing_web_fetch_tool(monkeypatch: pytest.MonkeyPatch, preset: str, adapter_class) -> None:
    import deerflow.community.infoquest.tools as infoquest
    import deerflow.community.jina_ai.tools as jina

    calls: list[dict] = []
    module = jina if preset == "jina" else infoquest

    class _Tool:
        async def ainvoke(self, args: dict):
            calls.append(args)
            return "# 标题\n\n正文"

    monkeypatch.setattr(module, "web_fetch_tool", _Tool())
    adapter = adapter_class(_target("reader_fetch", capability="fetch", upstream_model="Reader", preset=preset, base_url=None))

    assert await adapter.fetch("https://a.example") == FetchResult(text="# 标题\n\n正文", pages=1)
    assert calls == [{"url": "https://a.example"}]


@pytest.mark.asyncio
async def test_a_reader_error_line_becomes_a_degradable_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    import deerflow.community.jina_ai.tools as jina

    class _Tool:
        async def ainvoke(self, args: dict):
            return "Error: Jina API returned status 451"

    monkeypatch.setattr(jina, "web_fetch_tool", _Tool())
    adapter = legacy.JinaFetchAdapter(_target("reader_fetch", capability="fetch", upstream_model="Reader", preset="jina", base_url=None))

    with pytest.raises(AdapterError, match="451"):
        await adapter.fetch("https://a.example")


@pytest.mark.asyncio
async def test_a_page_whose_text_starts_with_error_is_still_a_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """与既有 Reader 工具同一个判定：失败输出是「Error: …」这一行。正文以 Error 开头（技术文档常见）不是失败。"""
    import deerflow.community.jina_ai.tools as jina

    class _Tool:
        async def ainvoke(self, args: dict):
            return "Error handling in Python\n\nExceptions are cheap in Python."

    monkeypatch.setattr(jina, "web_fetch_tool", _Tool())
    adapter = legacy.JinaFetchAdapter(_target("reader_fetch", capability="fetch", upstream_model="Reader", preset="jina", base_url=None))

    assert await adapter.fetch("https://a.example") == FetchResult(text="Error handling in Python\n\nExceptions are cheap in Python.", pages=1)


@pytest.mark.asyncio
async def test_volcengine_tts_reuses_the_existing_client_with_the_bindings_own_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.gateway.voice_twin.doubao_tts_client as client_module

    seen: list[dict] = []

    class _FakeClient:
        def __init__(self, *, access_key: str) -> None:
            seen.append({"access_key": access_key})

        async def synthesize_sse_with_timestamps(self, **kwargs):
            seen.append(kwargs)
            return b"audio-bytes", [{"word": "你", "startTime": 0.1, "endTime": 0.2, "confidence": 0.9}]

    monkeypatch.setattr(client_module, "DoubaoTTSClient", _FakeClient)
    adapter = legacy.VolcengineTTSAdapter(_target("openspeech_tts", capability="tts", upstream_model="zh_female_qingxin", preset="volcengine", base_url="https://openspeech.bytedance.com"))

    speech = await adapter.synthesize("你好", speed=1.2, section_id="s-1", emotion="happy")

    assert seen[0] == {"access_key": KEY}, "用绑定自己的凭据，不读宿主 env"
    assert seen[1] == {"speaker": "zh_female_qingxin", "text": "你好", "output_format": "mp3", "speed_ratio": 1.2, "section_id": "s-1", "emotion": "happy"}
    assert speech == Speech(audio=b"audio-bytes", audio_format="mp3", words=({"word": "你", "startTime": 0.1, "endTime": 0.2, "confidence": 0.9},))
    assert legacy.VolcengineTTSAdapter.self_records_ledger is True, "客户端自己会写 external_api_calls：分发层不再记一遍"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raised", "status", "retryable"),
    [
        (DoubaoTTSHTTPError(429, "rate limited"), 429, True),
        (DoubaoTTSHTTPError(503, "busy"), 503, True),
        (DoubaoTTSHTTPError(401, f"denied: Authorization: {KEY}; Bearer {KEY}"), 401, False),
        (httpx.ReadTimeout("slow"), 504, True),
        (httpx.ConnectTimeout("slow"), 504, True),
        (TimeoutError(), 504, True),
        (httpx.ConnectError("refused"), 502, True),
        (httpx.RemoteProtocolError("cut"), 502, True),
        (RuntimeError("doubao TTS session failed (code=45000001): upstream said no"), None, False),
        (RuntimeError("doubao TTS returned no audio data"), None, False),
        (ValueError("could not convert string to float: 'soon'"), 502, True),
    ],
)
async def test_volcengine_tts_translates_the_clients_errors_into_the_adapter_contract(monkeypatch: pytest.MonkeyPatch, raised: BaseException, status: int | None, retryable: bool) -> None:
    """火山的客户端抛自己的异常：不翻成 AdapterError，桥的重试环就兜不住它。口径与原豆包路径的 ``_is_retryable_doubao_error`` 一致——传输层与 429 / 5xx 值得再试，其余 4xx 与上游在 SSE 里报的错不试。"""
    import app.gateway.voice_twin.doubao_tts_client as client_module

    class _FakeClient:
        def __init__(self, *, access_key: str) -> None:
            pass

        async def synthesize_sse_with_timestamps(self, **kwargs):
            raise raised

    monkeypatch.setattr(client_module, "DoubaoTTSClient", _FakeClient)
    adapter = legacy.VolcengineTTSAdapter(_target("openspeech_tts", capability="tts", upstream_model="zh_female_qingxin", preset="volcengine", base_url="https://openspeech.bytedance.com"))

    with pytest.raises(AdapterError) as exc:
        await adapter.synthesize("你好")

    assert (exc.value.status_code, exc.value.retryable) == (status, retryable)
    assert KEY not in str(exc.value), "上游回显里带着鉴权头也先擦掉"


@pytest.mark.asyncio
async def test_asr_refuses_an_input_with_neither_bytes_nor_a_url_before_the_call() -> None:
    """两样都空时不再生成一个空音频的 data: URL 发给上游：那是调用方的编程错误，当场说清楚。"""
    adapter = asr_360.ASR360Adapter(_target("json_asr", capability="asr", upstream_model="volcengine/asr-turbo"), transport=_client(lambda request: pytest.fail("不该发请求")))

    with pytest.raises(AdapterError, match="音频输入为空") as refused:
        await adapter.transcribe(AudioInput(data=None, url=None))

    assert refused.value.retryable is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("adapter_class", "call"),
    [
        (legacy.DuckDuckGoSearchAdapter, lambda adapter: adapter.search("q")),
        (legacy.JinaFetchAdapter, lambda adapter: adapter.fetch("https://a.example")),
        (legacy.InfoQuestFetchAdapter, lambda adapter: adapter.fetch("https://a.example")),
    ],
)
async def test_an_unexpected_exception_from_an_existing_tool_becomes_a_degradable_failure(monkeypatch: pytest.MonkeyPatch, adapter_class, call) -> None:
    """既有工具没吞干净的异常（解析异常页面、宿主配置没初始化、延迟 import 失败）也要翻成 AdapterError：
    分发层只认它，否则这一条绑定不记账、不降级，原始异常直接穿出。"""

    class _Boom:
        async def ainvoke(self, args: dict):
            raise RuntimeError("readability exploded")

    monkeypatch.setattr(legacy, "_existing_tool", lambda module, name: _Boom())
    family = "ddg_search" if adapter_class is legacy.DuckDuckGoSearchAdapter else "reader_fetch"
    adapter = adapter_class(_target(family, capability="search" if family == "ddg_search" else "fetch", upstream_model="x", preset="ddg" if family == "ddg_search" else "jina", base_url=None))

    with pytest.raises(AdapterError, match="RuntimeError") as exc:
        await call(adapter)

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)


@pytest.mark.asyncio
async def test_a_missing_community_module_is_a_degradable_failure_too(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(module: str, name: str):
        raise ModuleNotFoundError(f"No module named {module!r}")

    monkeypatch.setattr(legacy, "_existing_tool", missing)

    with pytest.raises(AdapterError, match="No module named") as exc:
        await legacy.JinaFetchAdapter(_target("reader_fetch", capability="fetch", upstream_model="x", preset="jina", base_url=None)).fetch("https://a.example")

    assert (exc.value.retryable, exc.value.status_code) == (True, 502), "这一条绑定坏了，下一条（别的实现）可能好好的"
