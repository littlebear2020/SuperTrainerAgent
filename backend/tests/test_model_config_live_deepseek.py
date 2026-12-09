"""DeepSeek 的五个工具类能力各打一次真实上游（opt-in，付费）。

计划验证清单「八能力各一条真实调用断言」里的文档识别一项，以及 DeepSeek 的搜索 / 抓取 / 语音合成 / 语音识别：
在网关进程内直接调 adapter，验的是请求构造与响应解析对不对得上真实上游（``MockTransport`` 上的样本是照文档写的，
文档与实现之间有出入只有真调才看得出）。

默认整文件跳过。要跑（DeepSeek 开放平台的 Bearer key，与对话模型同一把）：

    RUN_LIVE=1 MC_LIVE_DEEPSEEK_API_KEY=<key> \\
        cd backend && PYTHONPATH=. uv run pytest tests/test_model_config_live_deepseek.py -q

花费（官方牌价）：搜索与抓取各 1 次（各 ¥0.005）、文档识别 1 页（¥0.0015）、语音识别两段共几秒（¥0.78 / 小时）、
语音合成三小段共十来个字（¥3 / 万计费字符）——合计不到 ¥0.02。密钥只经环境变量进来：用例不打印它，断言失败时的
上游报错也先过 adapter 的擦除。上游回报里的字段随用例属性落进 JUnit XML（``--junitxml``），回填 changelog 时用。
"""

from __future__ import annotations

import io
import os

import pytest

from app.gateway.model_config.adapters import asr_deepseek, fetch_deepseek, media, ocr_deepseek, search_deepseek, tts_deepseek
from app.gateway.model_config.adapters.base import AudioInput, DocumentInput
from app.gateway.model_config.materialize import DispatchTarget

KEY_ENV = "MC_LIVE_DEEPSEEK_API_KEY"

_skip_reason = None
if os.environ.get("RUN_LIVE", "").lower() not in ("1", "true"):
    _skip_reason = "Live DeepSeek tool calls are opt-in — set RUN_LIVE=1 (a few cents of paid calls)"
elif not os.environ.get(KEY_ENV):
    _skip_reason = f"RUN_LIVE=1 set but {KEY_ENV} is not set"
if _skip_reason:
    pytest.skip(_skip_reason, allow_module_level=True)

pytestmark = pytest.mark.live


def _adapter(family: str, capability: str, *, upstream_model: str, params: dict | None = None):
    return DispatchTarget(
        binding_id="live",
        name=f"live {family}",
        capability=capability,
        channel_id="live",
        channel_name="DeepSeek",
        protocol_family=family,
        preset="deepseek",
        base_url="https://api.deepseek.com",
        api_key=os.environ[KEY_ENV],
        upstream_model=upstream_model,
        params=params or {},
    )


@pytest.mark.asyncio
async def test_live_search_returns_results_with_links(record_property) -> None:
    result = await search_deepseek.SearchDeepSeekAdapter(_adapter("json_search", "search", upstream_model="DeepSeek 网页搜索")).search("DeepSeek API 文档", max_results=3)

    record_property("deepseek_search_items", [item.url for item in result.items])
    assert result.items, "真实搜索不该一条都没有"
    assert all(item.url.startswith(("http://", "https://")) for item in result.items)
    assert any(item.content for item in result.items), "条目要有摘要"


@pytest.mark.asyncio
async def test_live_fetch_reads_a_public_page(record_property) -> None:
    page = await fetch_deepseek.FetchDeepSeekAdapter(_adapter("json_fetch", "fetch", upstream_model="DeepSeek 网页抓取")).fetch("https://example.com")

    record_property("deepseek_fetch_chars", len(page.text))
    assert "Example Domain" in page.text and page.pages == 1


@pytest.mark.asyncio
async def test_live_ocr_reads_text_from_an_image(record_property) -> None:
    """一张自己渲染的小图（不依赖系统字体）：真实上游要能把字读出来。"""
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (320, 80), "white")
    ImageDraw.Draw(image).text((16, 24), "Hello SuperTrainer 2026", fill="black", font=ImageFont.load_default(size=32))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")

    result = await ocr_deepseek.OcrDeepSeekAdapter(_adapter("multipart_ocr", "ocr", upstream_model="DeepSeek 文档识别")).recognize(DocumentInput(data=buffer.getvalue(), suffix=".png"))

    record_property("deepseek_ocr_text", result.text)
    assert "SuperTrainer" in result.text and result.pages == 1


@pytest.mark.asyncio
async def test_live_tts_returns_playable_audio_in_both_containers(record_property) -> None:
    text = "你好，语音识别测试"
    mp3 = await tts_deepseek.TTSDeepSeekAdapter(_adapter("stream_tts", "tts", upstream_model="stella", params={"gender": "female"})).synthesize(text, output_format="mp3")
    wav = await tts_deepseek.TTSDeepSeekAdapter(_adapter("stream_tts", "tts", upstream_model="stella", params={"gender": "female"})).synthesize(text, output_format="wav")

    record_property("deepseek_tts_bytes", {"mp3": len(mp3.audio), "wav": len(wav.audio), "duration_ms": media.wav_duration_ms(wav.audio), "billable_chars": wav.billable_chars})
    assert len(mp3.audio) > 1000 and (mp3.audio[:3] == b"ID3" or mp3.audio[0] == 0xFF), "转码后的 mp3 要有帧同步或 ID3 头"
    assert media.is_pcm16_wav(wav.audio), "上游的 wav 头要是 16 位 PCM（时长校验与截断检测靠它）"
    assert (wav.words, wav.billable_chars) == ((), tts_deepseek.billable_chars(text))


@pytest.mark.asyncio
async def test_live_tts_over_websocket_reads_until_the_finish_event(record_property) -> None:
    """握手带 Authorization 头、整段文字两帧发完、收二进制音频帧到 finish：这条路径只在打桩下验过。"""
    speech = await tts_deepseek.TTSDeepSeekAdapter(_adapter("stream_tts", "tts", upstream_model="tide", params={"gender": "male", "transport": "ws"})).synthesize("你好，暗潮", output_format="wav")

    record_property("deepseek_tts_ws_bytes", len(speech.audio))
    assert media.is_pcm16_wav(speech.audio) and media.wav_duration_ms(speech.audio) > 500


@pytest.mark.asyncio
async def test_live_asr_transcribes_what_tts_just_said(record_property) -> None:
    """合成一段话再送识别：识别结果里要找得到原文的关键词。"""
    text = "今天上海的天气怎么样"
    speech = await tts_deepseek.TTSDeepSeekAdapter(_adapter("stream_tts", "tts", upstream_model="stella", params={"gender": "female"})).synthesize(text, output_format="mp3")
    transcript = await asr_deepseek.AsrDeepSeekAdapter(_adapter("multipart_asr", "asr", upstream_model="DeepSeek 语音识别")).transcribe(AudioInput(data=speech.audio, suffix=".mp3"))

    record_property("deepseek_asr_text", transcript.text)
    assert "天气" in transcript.text and (transcript.duration_ms or 0) > 1000, "mp3 要先在网关里归一成 PCM WAV 再上传"
    assert transcript.utterances == (), "这条上游不返回时间戳"


@pytest.mark.asyncio
async def test_live_asr_on_silence_is_recorded_not_assumed(record_property) -> None:
    """静音时上游的行为文档没写：这条用例把真实行为记下来，不预设它是「空结果」还是带文字的转写。"""
    from app.gateway.model_config.adapters.base import AdapterError, EmptyResult
    from app.gateway.model_config.adapters.probing import _silence

    try:
        transcript = await asr_deepseek.AsrDeepSeekAdapter(_adapter("multipart_asr", "asr", upstream_model="DeepSeek 语音识别")).transcribe(AudioInput(data=_silence(2000), suffix=".wav"))
    except EmptyResult as exc:
        record_property("deepseek_silence_outcome", f"EmptyResult: {exc}")
        return
    except AdapterError as exc:
        pytest.fail(f"两秒静音被上游当成错误：{exc}")

    record_property("deepseek_silence_text", transcript.text)
    assert transcript.text == transcript.text.strip(), "有文字时是去掉首尾空白后的形态"
