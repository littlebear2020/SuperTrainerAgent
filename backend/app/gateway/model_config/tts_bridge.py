"""渠道音色的合成：音色属于渠道，选了音色即选了渠道，不跨渠道降级。

视频链与音色工坊原先只认豆包目录音色与克隆音色（``orchestration.tts`` / ``voice_twin`` 的客户端）。名册里启用
的 TTS 绑定以「渠道音色」的身份出现在选择器里（``<前缀>:<音色 id>``，见 ``materialize.voice_namespace``），合成
走这里：按音色 id 找到那条绑定的 adapter，发一次合成，写一行成本账本（``synthesize_sse``，provider 是绑定的
价目键；火山 openspeech 的客户端自己记账，这里不再记一遍）。豆包与克隆照旧走原来的路径——本模块的
``synthesize`` 对它们只是转发，签名与结果类型都与 ``orchestration.tts.synthesize`` 相同，视频链把合成入口整个
换到这里即可。

这里的一切查找都只读名册快照（同步、不触库）：音色停用或下架后，下一次名册刷新就找不到，合成按「不支持的
音色」失败，不会悄悄换到别的渠道。
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from app.gateway._shared.executors import run_ffmpeg
from app.gateway._shared.llm_usage_sink import record_external_api_call
from app.gateway.model_config import adapters
from app.gateway.model_config.adapters.base import Adapter, AdapterError, Speech
from app.gateway.model_config.materialize import DispatchTarget
from app.gateway.model_config.registry_clock import capability_targets
from app.gateway.model_config.schemas import CAPABILITY_TTS
from app.gateway.video_gen.orchestration.tts import TTSResult

logger = logging.getLogger(__name__)

DEFAULT_VOICE_ID = "doubao:zh_female_vv_uranus_bigtts"
#: 渠道音色默认的并发档位：付费云 TTS 有限流，按 3 走（与豆包同一档）；绑定参数 ``concurrency`` 可以往下调
DEFAULT_CHANNEL_CONCURRENCY = 3
#: 同一条绑定最多试 3 次（429 / 5xx / 超时），与豆包那条路径同一个口径
RETRY_ATTEMPTS = 3
RETRY_WAIT_SECONDS = 2.0
VIMAX_CHANNEL_VOICE_ERROR = "ViMax 视频暂不支持渠道音色，请改选豆包音色或克隆音色"
_ERROR_EXCERPT = 200
#: 「调用方没传这个参数」——转发时要和不传区分开
_UNSET: Any = object()


class TTSChannelError(RuntimeError):
    """渠道音色合成失败：重试用尽，或上游回了一个再来一次也不会好的错误。"""


# ── 旁表：按音色 id 查绑定 ──────────────────────────────────────────────────


def channel_voice_targets() -> tuple[DispatchTarget, ...]:
    """名册里全部启用中的 TTS 绑定（上没上架都在），按优先级；名册不取自库时为空。"""
    return capability_targets(CAPABILITY_TTS)


def channel_voice_target(voice_id: str | None) -> DispatchTarget | None:
    """音色 id → 名册里那条启用的 TTS 绑定；不是渠道音色返回 None。"""
    if not voice_id:
        return None
    return next((target for target in channel_voice_targets() if target.voice_id == voice_id), None)


def is_channel_voice(voice_id: str | None) -> bool:
    return channel_voice_target(voice_id) is not None


def channel_voice_as_dict(target: DispatchTarget) -> dict[str, str]:
    """渠道音色的五键形态（与视频 ``/voices`` 的 legacy 字典同形，性别首字母大写）：``provider`` 是 id 的前缀，即渠道的预设名。"""
    voice_id = target.voice_id or ""
    params = dict(target.params or {})
    return {
        "id": voice_id,
        "name": target.name,
        "locale": str(params.get("locale") or "zh-CN"),
        "gender": "Male" if params.get("gender") == "male" else "Female",
        "provider": voice_id.split(":", 1)[0],
    }


def channel_voice_as_preset(target: DispatchTarget) -> dict[str, Any]:
    """与内置音色 ``CatalogVoice`` 同形的一条（音色工坊的选择器按这套键渲染：性别小写，带说明 / 标签 / 试听样例）。

    渠道音色没有标签与样例：``scenario`` / ``tone`` 给空的，试听走合成端点。
    """
    voice = channel_voice_as_dict(target)
    gender = (target.params or {}).get("gender")
    return {**voice, "gender": "male" if gender == "male" else "female", "description": f"模型渠道「{target.channel_name}」上架的音色", "scenario": [], "tone": [], "preview_url": None}


def channel_voice_concurrency(voice_id: str | None) -> int | None:
    """这条渠道的并发档位（绑定参数 ``concurrency``，留空 3）；不是渠道音色返回 None。"""
    target = channel_voice_target(voice_id)
    if target is None:
        return None
    try:
        return max(1, min(int((target.params or {}).get("concurrency") or DEFAULT_CHANNEL_CONCURRENCY), 10))
    except (TypeError, ValueError):
        return DEFAULT_CHANNEL_CONCURRENCY


def channel_voice_pricing(voice_id: str | None) -> tuple[str | None, str] | None:
    """(成本账本里的 provider 键, 模型级的键 = 音色的上游 id)；不是渠道音色返回 None。"""
    target = channel_voice_target(voice_id)
    return (target.pricing_provider, target.upstream_model) if target is not None else None


def looks_like_channel_voice(voice_id: str | None) -> bool:
    """形状像渠道音色：前缀是某个预设名（``qihu`` / ``volcengine`` / …）或 ``channel-<id>``，且不是内置 / 克隆 / 退役的那几种。

    形状像、名册里却找不到 = 那条绑定被停用了。准入据此把它和完全陌生的 id 区分开：前者当场说清楚，后者照旧交给下游。
    """
    if not voice_id or voice_id.startswith(("doubao:", "clone:", "preset:", "edge:")):
        return False
    from app.gateway.model_config.schemas import PRESETS

    namespace = voice_id.split(":", 1)[0]
    return namespace in PRESETS or namespace.startswith("channel-")


def ensure_vimax_allows_voice(voice_id: str | None) -> None:
    """ViMax 各入口在既有校验之后再过这一道：它的旁白合成还不认渠道音色，在付费前拒绝。"""
    if is_channel_voice(voice_id):
        raise ValueError(VIMAX_CHANNEL_VOICE_ERROR)


# ── 合成 ───────────────────────────────────────────────────────────────────


async def _record(target: DispatchTarget, adapter: Adapter, status: str, elapsed_ms: int, text: str, *, error: AdapterError | None = None) -> None:
    if target.pricing_provider is None or adapter.self_records_ledger:
        return
    extra: dict[str, Any] = {"model": target.upstream_model, "voice_id": target.voice_id, "binding": target.name, "char_count": len(text)}
    if error is not None:
        extra["error"] = str(error)[:_ERROR_EXCERPT]
        if error.status_code is not None:
            extra["status_code"] = error.status_code
    await record_external_api_call(provider=target.pricing_provider, method="synthesize_sse", status=status, elapsed_ms=elapsed_ms, extra=extra)


async def _synthesize_with_retry(target: DispatchTarget, text: str, *, speed: float, output_format: str, section_id: str | None = None, emotion: str | None = None) -> Speech:
    """429 / 5xx / 超时最多试 3 次（每次各记一行账）；其余 4xx 直接失败。没有第二条绑定可换——音色属于渠道。"""
    adapter = adapters.build(target)
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        stopwatch = adapter._timed()
        try:
            speech = await adapter.synthesize(text, speed=speed, output_format=output_format, section_id=section_id, emotion=emotion)
        except AdapterError as exc:
            await _record(target, adapter, "error", stopwatch.elapsed_ms, text, error=exc)
            if not exc.retryable or attempt == RETRY_ATTEMPTS:
                raise TTSChannelError(f"语音合成失败：{exc}") from exc
            logger.warning("model-config: 渠道音色 %s 第 %d 次合成失败（%s），%g 秒后重试", target.voice_id, attempt, exc, RETRY_WAIT_SECONDS)
            await asyncio.sleep(RETRY_WAIT_SECONDS)
        else:
            await _record(target, adapter, "success", stopwatch.elapsed_ms, text)
            return speech
    raise AssertionError("unreachable")


async def synthesize_speech(voice_id: str, text: str, *, speed: float = 1.0, output_format: str = "mp3") -> bytes:
    """合成一段音频字节（音色工坊用）。"""
    target = channel_voice_target(voice_id)
    if target is None:
        raise TTSChannelError(f"音色 {voice_id} 不是启用中的渠道音色。")
    speech = await _synthesize_with_retry(target, text, speed=speed, output_format=output_format)
    return speech.audio


async def synthesize(
    text: str,
    *,
    voice_id: str = DEFAULT_VOICE_ID,
    speed: float = 1.0,
    output_path: str,
    section_id: str | None = _UNSET,
    emotion: str | None = _UNSET,
) -> TTSResult:
    """与 ``orchestration.tts.synthesize`` 同签名、同结果：渠道音色在这里合成，豆包与克隆原样转发。

    经模块属性调用原路径：既有用例与 conftest 打在 ``orchestration.tts.synthesize`` 上的桩照常生效——所以
    **没传的可选参数不往下传**（与 service 调用点的条件 kwargs 同一个约定）：那些桩的签名是窄的，多带一个
    ``section_id=None`` 就 ``TypeError``。
    """
    target = channel_voice_target(voice_id)
    if target is None:
        from app.gateway.video_gen.orchestration import tts

        forwarded = {key: value for key, value in (("section_id", section_id), ("emotion", emotion)) if value is not _UNSET and value is not None}
        return await tts.synthesize(text, voice_id=voice_id, speed=speed, output_path=output_path, **forwarded)

    audio_format = Path(output_path).suffix.lstrip(".").lower() or "mp3"
    speech = await _synthesize_with_retry(target, text, speed=speed, output_format=audio_format, section_id=None if section_id is _UNSET else section_id, emotion=None if emotion is _UNSET else emotion)
    Path(output_path).write_bytes(speech.audio)
    from app.gateway.video_gen.orchestration import tts

    duration = await run_ffmpeg(tts._get_audio_duration, output_path)
    words = [dict(word) for word in speech.words]
    word_cues = [(str(word.get("word", "")), float(word.get("startTime", 0.0)), float(word.get("endTime", 0.0))) for word in words if word.get("word")] or None
    return TTSResult(audio_path=str(output_path), srt=tts._words_to_srt(words), duration=duration, actual_voice_id=voice_id, word_cues=word_cues)


__all__ = [
    "DEFAULT_CHANNEL_CONCURRENCY",
    "RETRY_ATTEMPTS",
    "RETRY_WAIT_SECONDS",
    "TTSChannelError",
    "TTSResult",
    "VIMAX_CHANNEL_VOICE_ERROR",
    "channel_voice_as_dict",
    "channel_voice_as_preset",
    "channel_voice_concurrency",
    "channel_voice_pricing",
    "channel_voice_target",
    "channel_voice_targets",
    "ensure_vimax_allows_voice",
    "is_channel_voice",
    "looks_like_channel_voice",
    "synthesize",
    "synthesize_speech",
]
