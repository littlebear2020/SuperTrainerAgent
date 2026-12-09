"""豆包的三个工具类能力各打一次真实上游（opt-in，付费）。

计划验证清单「八能力各一条真实调用断言」里的实时语音识别一项，以及豆包的网页搜索 / 网页解析：在网关进程内直接调
adapter，验的是请求构造与响应解析对不对得上真实上游——``MockTransport`` 上的样本是照官方文档与官方示例写的，
文档与实现之间有出入只有真调才看得出（``session.create`` 的嵌套、静音时会不会正常收尾、有没有字词时间戳）。

默认整文件跳过。要跑（两把 Key 分属两个控制台：搜索是「豆包搜索」的 Bearer Key，实时识别是「豆包语音」的 API Key）：

    RUN_LIVE=1 MC_LIVE_DOUBAO_SEARCH_API_KEY=<key> MC_LIVE_DOUBAO_SPEECH_API_KEY=<key> \\
        cd backend && PYTHONPATH=. uv run pytest tests/test_model_config_live_volcengine.py -q --junitxml=/tmp/doubao-live.xml

只配了其中一把 Key 时，缺 Key 的那几条用例各自跳过。

花费（官方牌价，2026-12-09 查）：网页搜索 1 次 ¥0.020、网页解析 1 次 ¥0.003（**只有「按量后付费」的 Key 能调**）、
实时识别三秒左右的音频（¥1 / 小时，约 ¥0.001）——默认三条合计约 ¥0.024。设 ``MC_LIVE_DOUBAO_EXTRA=1`` 再多打两条
识别（约 ¥0.002）：两秒静音（探活走的就是这条路）与「字词时间戳 + 连发」。密钥只经环境变量进来：用例不打印它，上游
报错也先过 adapter 的擦除。上游回报里的字段随用例属性落进 JUnit XML（``--junitxml``），回填 changelog 时用。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess

import pytest

from app.gateway.model_config.adapters import asr_volcengine, fetch_volcengine, media, search_volcengine
from app.gateway.model_config.adapters.base import AudioInput
from app.gateway.model_config.materialize import DispatchTarget

SEARCH_KEY_ENV = "MC_LIVE_DOUBAO_SEARCH_API_KEY"
SPEECH_KEY_ENV = "MC_LIVE_DOUBAO_SPEECH_API_KEY"
EXTRA_ENV = "MC_LIVE_DOUBAO_EXTRA"

_skip_reason = None
if os.environ.get("RUN_LIVE", "").lower() not in ("1", "true"):
    _skip_reason = "Live Doubao tool calls are opt-in — set RUN_LIVE=1 (a few cents of paid calls)"
elif not os.environ.get(SEARCH_KEY_ENV) and not os.environ.get(SPEECH_KEY_ENV):
    _skip_reason = f"RUN_LIVE=1 set but neither {SEARCH_KEY_ENV} nor {SPEECH_KEY_ENV} is set"
if _skip_reason:
    pytest.skip(_skip_reason, allow_module_level=True)

pytestmark = pytest.mark.live

SEARCH_BASE_URL = "https://open.feedcoopapi.com"
SPEECH_BASE_URL = "https://openspeech.bytedance.com"


def _search_adapter(family: str, capability: str, adapter_class):
    if not os.environ.get(SEARCH_KEY_ENV):
        pytest.skip(f"{SEARCH_KEY_ENV} is not set")
    target = DispatchTarget(
        binding_id="live",
        name=f"live {family}",
        capability=capability,
        channel_id="live",
        channel_name="豆包搜索",
        protocol_family=family,
        preset="volcengine_search",
        base_url=SEARCH_BASE_URL,
        api_key=os.environ[SEARCH_KEY_ENV],
        upstream_model="豆包搜索",
        params={},
    )
    return adapter_class(target)


def _asr_adapter(params: dict | None = None) -> asr_volcengine.ASRVolcengineAdapter:
    if not os.environ.get(SPEECH_KEY_ENV):
        pytest.skip(f"{SPEECH_KEY_ENV} is not set")
    return asr_volcengine.ASRVolcengineAdapter(
        DispatchTarget(
            binding_id="live",
            name="live ws_asr",
            capability="asr",
            channel_id="live",
            channel_name="豆包语音",
            protocol_family="ws_asr",
            preset="volcengine",
            base_url=SPEECH_BASE_URL,
            api_key=os.environ[SPEECH_KEY_ENV],
            upstream_model="豆包实时识别",
            params=params or {},
        )
    )


def _extra() -> None:
    """多出来的两条识别调用：默认不跑，免得一次 live 把调用数翻倍。"""
    if os.environ.get(EXTRA_ENV, "").lower() not in ("1", "true"):
        pytest.skip(f"set {EXTRA_ENV}=1 for the extra paid ASR calls")


@pytest.mark.asyncio
async def test_live_search_returns_results_with_links(record_property) -> None:
    result = await _search_adapter("json_search", "search", search_volcengine.SearchVolcengineAdapter).search("火山引擎 联网搜索 API 文档", max_results=3)

    record_property("doubao_search_items", [(item.title, item.url, len(item.content)) for item in result.items])
    assert result.items, "真实搜索不该一条都没有"
    assert all(item.url.startswith(("http://", "https://")) for item in result.items), "NeedUrl：条目都要有落地页"
    assert any(item.content for item in result.items), "条目要有摘要"


@pytest.mark.asyncio
async def test_live_fetch_reads_a_public_page(record_property) -> None:
    page = await _search_adapter("json_fetch", "fetch", fetch_volcengine.FetchVolcengineAdapter).fetch("https://example.com")

    record_property("doubao_fetch_chars", len(page.text))
    assert "Example Domain" in page.text and page.pages == 1
    assert page.text.startswith("# "), "标题以一级标题放在正文前面"


def _spoken_sample(tmp_path, text: str) -> bytes:
    """一段本地现合成的中文语音（macOS 的 ``say``）：不为了一条识别用例再去打付费的合成接口。"""
    say = shutil.which("say")
    if say is None:
        pytest.skip("需要 macOS 的 say 命令来现生成一段语音（不打付费的合成接口）")
    listed = subprocess.run([say, "-v", "?"], capture_output=True, text=True, check=True).stdout
    # ``say -v '?'`` 每行：语音名、区域、示例文本
    chinese = next((match.group(1) for line in listed.splitlines() if (match := re.match(r"^(\S+)\s+zh_CN\b", line))), None)
    if chinese is None:
        pytest.skip("这台机器的 say 没有中文语音（say -v '?' 里找不到 zh_CN）")
    source = tmp_path / "sample.aiff"
    subprocess.run([say, "-v", chinese, "-o", str(source), text], check=True, capture_output=True)
    return source.read_bytes()


@pytest.mark.asyncio
async def test_live_realtime_asr_transcribes_local_speech(tmp_path, record_property) -> None:
    """整段语音按音频时钟推给上游、收到 ``session.closed`` 才算完：这条路径只在打桩下验过。"""
    text = "今天上海的天气怎么样"
    wav = await media.to_pcm16_wav(_spoken_sample(tmp_path, text))

    transcript = await _asr_adapter().transcribe(AudioInput(data=wav, suffix=".wav"))

    record_property("doubao_asr_text", transcript.text)
    record_property("doubao_asr_utterances", [(u.start_ms, u.end_ms, u.text, len(u.words)) for u in transcript.utterances])
    record_property("doubao_asr_duration_ms", transcript.duration_ms)
    assert "天气" in transcript.text, "识别结果里要找得到原文的关键词"
    assert (transcript.duration_ms or 0) > 1000, "按上游报的已处理时长记账"
    assert transcript.utterances and all(u.end_ms >= u.start_ms for u in transcript.utterances), "句的起止来自 speech_started / speech_stopped"


@pytest.mark.asyncio
async def test_live_realtime_asr_on_silence_closes_the_session_cleanly(record_property) -> None:
    """两秒静音：探活送的就是这条路。上游的行为文档没写——这条用例把真实行为记下来，不预设它是「空结果」还是带文字的转写。"""
    from app.gateway.model_config.adapters.base import AdapterError, EmptyResult
    from app.gateway.model_config.adapters.probing import _silence

    _extra()
    adapter = _asr_adapter()
    try:
        transcript = await adapter.transcribe(AudioInput(data=_silence(2000), suffix=".wav"))
    except EmptyResult as exc:
        record_property("doubao_silence_outcome", f"EmptyResult: {exc} (duration_ms={exc.duration_ms})")
        return
    except AdapterError as exc:
        pytest.fail(f"两秒静音被上游当成错误：{exc}")

    record_property("doubao_silence_text", transcript.text)
    assert transcript.text == transcript.text.strip(), "有文字时是去掉首尾空白后的形态"


@pytest.mark.asyncio
async def test_live_realtime_asr_fast_mode_with_word_timestamps(tmp_path, record_property) -> None:
    """连发 + 字词时间戳：两个都没有实测过的开关放在一条用例里，结果记进属性。"""
    _extra()
    text = "明天北京的天气怎么样"
    wav = await media.to_pcm16_wav(_spoken_sample(tmp_path, text))

    transcript = await _asr_adapter({"send_mode": "fast", "show_words_timestamps": True}).transcribe(AudioInput(data=wav, suffix=".wav"))

    record_property("doubao_asr_fast_words", [(u.start_ms, u.end_ms, u.text, [(w.text, w.start_ms, w.end_ms) for w in u.words]) for u in transcript.utterances])
    assert "天气" in transcript.text, "连发模式下音频也要被完整处理：少了几秒就会丢掉后半句"
    assert (transcript.duration_ms or 0) > 1000
