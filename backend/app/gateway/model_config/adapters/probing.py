"""把 adapter 当探针：用绑定自己的凭据发一次最小的真实调用，验「这把 key + 这个端点 + 这个上游模型能不能调通」。

与 ``probe.py`` 的约定一致——结论只进审计表与日志，**不写** ``external_api_calls``：

- 这里直接打 adapter，不经 ``dispatch.run``：账本是分发层记的，探针绕开它；
- ``openspeech_tts`` 不登记：它包裹的火山客户端自己会写账本，探活不该在成本页留一行。这条绑定照常可以不经探活启用。

只有「真实调用」一档：这几个协议没有「不出钱的只读端点」可打，``connect`` 档与渠道级（不带绑定）的探活
在 ``probe.validate`` 里显式拒绝——不拿「连通 / 鉴权」的名义发计费请求。

对 ``materialize`` 的依赖都放在函数里：登记随 ``adapters`` 的 import 生效，而 ``materialize`` 反过来 import
``adapters``，模块级的互相引用会绕成环。
"""

from __future__ import annotations

import asyncio
import struct
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from app.gateway._shared import media_pricing_resolver
from app.gateway._shared.media_constants import METHOD_TO_MEDIA_TYPE
from app.gateway.model_config import adapters, probe
from app.gateway.model_config.adapters.base import Adapter, AdapterError, AudioInput, EmptyResult
from app.gateway.model_config.schemas import CAPABILITY_ASR, CAPABILITY_COST_METHODS, CAPABILITY_FETCH, CAPABILITY_SEARCH, CAPABILITY_TTS, CHAT_BROWSER, DDG_SEARCH, JSON_ASR, JSON_SEARCH, READER_FETCH, SSE_TTS

if TYPE_CHECKING:
    from app.gateway.model_config.materialize import DispatchTarget

#: 最小调用的输入：搜索 1 条、读一页、合成 1 个字；识别送去的是一段静音（信封完整就算调通）
SEARCH_QUERY = "connectivity test"
FETCH_URL = "https://example.com"
TTS_TEXT = "好"
SILENCE_MS = 200
_SAMPLE_RATE = 8000


def _silence(duration_ms: int) -> bytes:
    """一段静音的 PCM WAV（16-bit 单声道）：识别探针的最小输入，不往仓库里放音频文件。"""
    payload = b"\x00\x00" * (_SAMPLE_RATE * duration_ms // 1000)
    fmt = struct.pack("<IHHIIHH", 16, 1, 1, _SAMPLE_RATE, _SAMPLE_RATE * 2, 2, 16)
    return b"RIFF" + struct.pack("<I", 36 + len(payload)) + b"WAVEfmt " + fmt + b"data" + struct.pack("<I", len(payload)) + payload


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
    await adapter.synthesize(TTS_TEXT)
    return {"char_count": len(TTS_TEXT)}


#: 能力 → 最小的一次调用，返回这次调用的计费用量（估花费用）。文档识别随它的 adapter 在后续批次加入
_MINIMAL: dict[str, Callable[[Adapter], Awaitable[dict[str, Any]]]] = {
    CAPABILITY_SEARCH: _search,
    CAPABILITY_FETCH: _fetch,
    CAPABILITY_ASR: _transcribe,
    CAPABILITY_TTS: _synthesize,
}

#: 登记了探针的协议族（``probe.validate`` 据此拒绝它们的连通档与渠道级探活）
PROBED_FAMILIES: frozenset[str] = frozenset({JSON_SEARCH, DDG_SEARCH, CHAT_BROWSER, READER_FETCH, JSON_ASR, SSE_TTS})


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


def _cost(target: DispatchTarget, usage: dict[str, Any]) -> float | None:
    """按绑定的价目与这次最小调用的用量估花费；绑定不进账本、没配价、或用量估不出来都是 None（不猜）。"""
    if target.pricing_provider is None:
        return None
    method = CAPABILITY_COST_METHODS.get(target.capability)
    if method is None:
        return None
    entry = media_pricing_resolver.resolve_media_price(target.pricing_provider, target.upstream_model, METHOD_TO_MEDIA_TYPE[method])
    return media_pricing_resolver._estimate_call_cost(usage, method, entry)


async def _probe_via_adapter(session_factory, target: probe.ProbeTarget) -> probe.ProbeOutcome:
    dispatch_target = _dispatch_target(target)
    adapter: Adapter | None = None
    started = time.monotonic()
    try:
        # build 也在 try 里：组合登记了、adapter 却没接上时回一条失败结论，不让 AdapterError 穿出探针
        adapter = adapters.build(dispatch_target)
        async with asyncio.timeout(probe.GENERATE_TIMEOUT_SECONDS):
            usage = await _MINIMAL[dispatch_target.capability](adapter)
    except EmptyResult as exc:
        # adapter 知道这次调用的计费用量就用它的（没读到正文的网页分析按一页、静音按信封里的时长）；
        # 它也不知道时才按探针自己发出去的静音时长估
        usage = {"page": exc.pages} if exc.pages is not None else {"duration": (exc.duration_ms or SILENCE_MS) / 1000}
    except AdapterError as exc:
        return probe.ProbeOutcome(False, exc.status_code, _elapsed_ms(started), endpoint=adapter.endpoint if adapter else dispatch_target.base_url, error=str(exc))
    except TimeoutError:
        return probe.ProbeOutcome(False, 504, _elapsed_ms(started), endpoint=adapter.endpoint if adapter else None, error=f"探针超时（{probe.GENERATE_TIMEOUT_SECONDS:g} 秒内没有完成）")
    return probe.ProbeOutcome(True, 200, _elapsed_ms(started), endpoint=adapter.endpoint, estimated_cost=_cost(dispatch_target, usage))


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


# 同一族下各预设共用这一份最小调用
for _family in sorted(PROBED_FAMILIES):
    probe.register_prober(_family, _probe_via_adapter)

__all__ = ["PROBED_FAMILIES", "SEARCH_QUERY", "SILENCE_MS", "TTS_TEXT"]
