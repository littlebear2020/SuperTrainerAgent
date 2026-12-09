"""把 adapter 当探针：用绑定自己的凭据发一次最小的真实调用，验「这把 key + 这个端点 + 这个上游模型能不能调通」。

与 ``probe.py`` 的约定一致——结论只进审计表与日志，**不写** ``external_api_calls``：

- 这里直接打 adapter，不经 ``dispatch.run``：账本是分发层记的，探针绕开它；
- ``openspeech_tts`` 不登记：它包裹的火山客户端自己会写账本，探活不该在成本页留一行。这条绑定照常可以不经探活启用。
- 文档识别（批次 3）送的是一张现渲染的小图（写着「A」）：大多数时候什么也读不出来，按空结果算调通。
- 实时语音识别（批次 4，WebSocket）送的也是这段 200 毫秒静音：会话正常收尾就算调通；按音频时长计费，所以这一档
  的探活照样要等满 0.2 秒。

只有「真实调用」一档：这几个协议没有「不出钱的只读端点」可打，``connect`` 档与渠道级（不带绑定）的探活
在 ``probe.validate`` 里显式拒绝——不拿「连通 / 鉴权」的名义发计费请求。

对 ``materialize`` 的依赖都放在函数里：登记随 ``adapters`` 的 import 生效，而 ``materialize`` 反过来 import
``adapters``，模块级的互相引用会绕成环。
"""

from __future__ import annotations

import asyncio
import io
import struct
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, NamedTuple

from app.gateway._shared import media_pricing_resolver
from app.gateway._shared.media_constants import METHOD_TO_MEDIA_TYPE
from app.gateway.model_config import adapters, probe
from app.gateway.model_config.adapters.base import Adapter, AdapterError, AudioInput, DocumentInput, EmptyResult
from app.gateway.model_config.schemas import (
    CAPABILITY_ASR,
    CAPABILITY_COST_METHODS,
    CAPABILITY_FETCH,
    CAPABILITY_OCR,
    CAPABILITY_SEARCH,
    CAPABILITY_TTS,
    CHAT_BROWSER,
    DDG_SEARCH,
    JSON_ASR,
    JSON_FETCH,
    JSON_SEARCH,
    MULTIPART_ASR,
    MULTIPART_OCR,
    READER_FETCH,
    SSE_TTS,
    STREAM_TTS,
    WS_ASR,
)

if TYPE_CHECKING:
    from app.gateway.model_config.materialize import DispatchTarget

#: 最小调用的输入：搜索 1 条、读一页、合成 1 个字；识别送去的是一段静音（信封完整就算调通）
SEARCH_QUERY = "connectivity test"
FETCH_URL = "https://example.com"
TTS_TEXT = "好"
SILENCE_MS = 200
_SAMPLE_RATE = 8000
_OCR_TEXT = "A"


def _silence(duration_ms: int) -> bytes:
    """一段静音的 PCM WAV（16-bit 单声道）：识别探针的最小输入，不往仓库里放音频文件。"""
    payload = b"\x00\x00" * (_SAMPLE_RATE * duration_ms // 1000)
    fmt = struct.pack("<IHHIIHH", 16, 1, 1, _SAMPLE_RATE, _SAMPLE_RATE * 2, 2, 16)
    return b"RIFF" + struct.pack("<I", 36 + len(payload)) + b"WAVEfmt " + fmt + b"data" + struct.pack("<I", len(payload)) + payload


def _text_image() -> bytes:
    """一张写着 ``A`` 的小图（Pillow 自带的位图字体，不依赖系统字体）：文档识别探针的最小输入。"""
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (64, 64), "white")
    ImageDraw.Draw(image).text((8, 8), _OCR_TEXT, fill="black", font=ImageFont.load_default(size=40))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


# ── 最小的一次调用 ───────────────────────────────────────────────────────────


async def _search(adapter: Adapter) -> dict[str, Any]:
    result = await adapter.search(SEARCH_QUERY, max_results=1)
    return {"results": len(result.items)}


async def _fetch(adapter: Adapter) -> dict[str, Any]:
    await adapter.fetch(FETCH_URL)
    return {"page": 1}


async def _transcribe(adapter: Adapter) -> dict[str, Any]:
    result = await adapter.transcribe(AudioInput(data=_silence(SILENCE_MS), suffix=".wav", duration_ms=SILENCE_MS))
    return {"duration": (result.duration_ms or SILENCE_MS) / 1000}


async def _synthesize(adapter: Adapter) -> dict[str, Any]:
    speech = await adapter.synthesize(TTS_TEXT)
    # 按上游自己的计费口径（有的渠道中文一个字算两个计费字符），没有单独口径的按原文长度
    return {"char_count": speech.billable_chars if speech.billable_chars is not None else len(TTS_TEXT)}


async def _recognize(adapter: Adapter) -> dict[str, Any]:
    await adapter.recognize(DocumentInput(data=_text_image(), suffix=".png"))
    return {"page": 1}


class _Minimal(NamedTuple):
    call: Callable[[Adapter], Awaitable[dict[str, Any]]]
    #: 上游回「空结果」时的计费用量：调用确实发生了，按最小用量计
    empty: dict[str, Any]


#: 能力 → 最小的一次调用 + 上游回空结果时按它估花费的计费用量（文档识别随它的 adapter 在后续批次加入）
_MINIMAL: dict[str, _Minimal] = {
    CAPABILITY_SEARCH: _Minimal(_search, {}),
    #: 网页分析没读到正文、抓取回空页面：这一页也分析 / 抓过了，按一页记
    CAPABILITY_FETCH: _Minimal(_fetch, {"page": 1}),
    CAPABILITY_ASR: _Minimal(_transcribe, {"duration": SILENCE_MS / 1000}),
    CAPABILITY_TTS: _Minimal(_synthesize, {}),
    CAPABILITY_OCR: _Minimal(_recognize, {"page": 1}),
}

#: 登记了探针的协议族（``probe.validate`` 据此拒绝它们的连通档与渠道级探活）。除了自己写账本的 ``openspeech_tts``，
#: 每个 adapter 家族都在这里——``test_model_config_probing.py`` 守着这条完整性
PROBED_FAMILIES: frozenset[str] = frozenset({JSON_SEARCH, DDG_SEARCH, CHAT_BROWSER, READER_FETCH, JSON_ASR, SSE_TTS, JSON_FETCH, MULTIPART_OCR, MULTIPART_ASR, STREAM_TTS, WS_ASR})


def _dispatch_target(target: probe.ProbeTarget) -> DispatchTarget:
    """字段口径与 ``materialize._build_capabilities`` 相同；凭据是探活这一刻解析出来的那一把。"""
    from app.gateway.model_config.materialize import _ENDPOINT_KEYS, DispatchTarget, _binding_endpoint, channel_voice_id, resolve_pricing_provider, voice_namespace

    channel, binding = target.channel, target.binding or {}
    family, preset = channel["protocol_family"], channel.get("preset")
    capability = binding.get("capability") or ""
    params = dict(binding.get("params") or {})
    endpoint = _binding_endpoint(params) or channel.get("base_url")
    for key in _ENDPOINT_KEYS:  # 端点键只落在 base_url 上，不留在参数里（与物化同一个口径）
        params.pop(key, None)
    return DispatchTarget(
        binding_id=binding.get("id") or "",
        name=binding.get("name") or "",
        capability=capability,
        channel_id=channel["id"],
        channel_name=channel.get("name") or "",
        protocol_family=family,
        preset=preset,
        base_url=endpoint,
        api_key=target.secret.value if target.secret else None,
        upstream_model=binding.get("upstream_model") or "",
        params=params,
        visible_to_users=bool(binding.get("visible_to_users")),
        pricing_provider=resolve_pricing_provider(params, capability, family, preset),
        voice_id=channel_voice_id(voice_namespace(preset, channel["id"]), binding.get("upstream_model") or "") if capability == CAPABILITY_TTS else None,
    )


def _cost(target: DispatchTarget, usage: dict[str, Any]) -> tuple[float | None, str | None]:
    """按绑定的价目与这次最小调用的用量估花费，返回 (花费, 币种)；绑定不进账本、没配价、或用量估不出来都是 (None, None)（不猜）。

    币种跟 ``estimated_cost`` 一起回：界面上这个数字要按它格式化，不能默认当成人民币。
    """
    if target.pricing_provider is None:
        return None, None
    method = CAPABILITY_COST_METHODS.get(target.capability)
    if method is None:
        return None, None
    entry = media_pricing_resolver.resolve_media_price(target.pricing_provider, target.upstream_model, METHOD_TO_MEDIA_TYPE[method])
    cost = media_pricing_resolver._estimate_call_cost(usage, method, entry)
    if cost is None:
        return None, None
    return cost, str((entry or {}).get("currency") or "") or None


async def _probe_via_adapter(session_factory, target: probe.ProbeTarget) -> probe.ProbeOutcome:
    dispatch_target = _dispatch_target(target)
    adapter: Adapter | None = None
    started = time.monotonic()
    minimal = _MINIMAL[dispatch_target.capability]
    try:
        # build 也在 try 里：组合登记了、adapter 却没接上时回一条失败结论，不让 AdapterError 穿出探针
        adapter = adapters.build(dispatch_target)
        async with asyncio.timeout(probe.GENERATE_TIMEOUT_SECONDS):
            usage = await minimal.call(adapter)
    except EmptyResult:
        # 上游回空结果（静音、空白页、没读到正文）：按这个能力的最小调用自己那一份计费用量估——每个能力各带一份，
        # 不必去读异常上的 pages / duration_ms（探针送出去的就是 200 毫秒、一张图、一页，与它相同）
        usage = dict(minimal.empty)
    except AdapterError as exc:
        return probe.ProbeOutcome(False, exc.status_code, _elapsed_ms(started), endpoint=adapter.endpoint if adapter else dispatch_target.base_url, error=str(exc))
    except TimeoutError:
        return probe.ProbeOutcome(False, 504, _elapsed_ms(started), endpoint=adapter.endpoint if adapter else None, error=f"探针超时（{probe.GENERATE_TIMEOUT_SECONDS:g} 秒内没有完成）")
    cost, currency = _cost(dispatch_target, usage)
    return probe.ProbeOutcome(True, 200, _elapsed_ms(started), endpoint=adapter.endpoint, estimated_cost=cost, estimated_cost_currency=currency)


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


# 同一族下各预设共用这一份最小调用
for _family in sorted(PROBED_FAMILIES):
    probe.register_prober(_family, _probe_via_adapter)

__all__ = ["PROBED_FAMILIES", "SEARCH_QUERY", "SILENCE_MS", "TTS_TEXT"]
