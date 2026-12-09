"""能力分发：一次调用按绑定优先级依次尝试，失败了按错误语义决定换不换下一条。

计划「回退与可见性」：同能力内按 ``priority`` 顺序最多尝试 2 条；429 / 5xx / 超时降级，4xx 不降级。
语音合成不走这里——音色属于渠道，选了音色即选了渠道，不跨渠道降级（见 ``tts_bridge``）。

成本与打点：每次尝试写一行 ``external_api_calls``（成功与失败都记），provider 是绑定的价目键；没有
价目键的绑定（无密钥的免费实现）不进账本。``method`` 一律写字面量——``tests/test_media_constants.py``
的守卫按调用点收集，写成变量就漏检了。降级另发一条 run 事件（不在 run 上下文里时静默跳过）。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from app.gateway._shared.llm_usage_sink import record_external_api_call
from app.gateway.model_config import adapters
from app.gateway.model_config.adapters.base import Adapter, AdapterError, EmptyResult, FetchResult, OcrResult, SearchResult, Transcript
from app.gateway.model_config.materialize import DispatchTarget
from app.gateway.model_config.registry_clock import capability_targets
from app.gateway.model_config.schemas import CAPABILITY_ASR, CAPABILITY_COST_METHODS, CAPABILITY_FETCH, CAPABILITY_OCR, CAPABILITY_SEARCH, CAPABILITY_TTS

logger = logging.getLogger(__name__)

#: 同能力内最多尝试的绑定数
MAX_ATTEMPTS = 2
_ERROR_EXCERPT = 200

#: 走分发的四个能力 → 成本账本的 method。语音合成同在 ``CAPABILITY_COST_METHODS`` 里，但不走 ``run``：音色属于渠道
LEDGER_METHODS: dict[str, str] = {capability: method for capability, method in CAPABILITY_COST_METHODS.items() if capability != CAPABILITY_TTS}


class CapabilityUnavailable(Exception):
    """这个能力现在调不通：没有启用中的绑定，或试过的绑定都失败了（``failures`` 带着各自的原因）。"""

    def __init__(self, capability: str, failures: tuple[tuple[str, AdapterError], ...] = ()) -> None:
        self.capability = capability
        self.failures = failures
        if not failures:
            message = f"能力 {capability} 没有启用中的绑定。"
        else:
            message = f"能力 {capability} 试过的绑定都没调通：" + "；".join(f"{name}（{error}）" for name, error in failures)
        super().__init__(message)


async def run[T](capability: str, call: Callable[[Adapter], Awaitable[T]], *, max_attempts: int = MAX_ATTEMPTS) -> T:
    """按优先级把 ``call`` 依次交给前 ``max_attempts`` 条绑定的 adapter。"""
    if capability not in LEDGER_METHODS:
        raise ValueError(f"能力 {capability!r} 不走分发。")
    targets = capability_targets(capability)[:max_attempts]
    if not targets:
        raise CapabilityUnavailable(capability)
    failures: list[tuple[str, AdapterError]] = []
    for index, target in enumerate(targets):
        try:
            adapter = adapters.build(target)
        except AdapterError as exc:
            # 组合登记了、adapter 却没接上（分批落地时一头先到；或「不限预设」的组合挑了个没登记的预设）：
            # 这一条绑定调不了，换下一条——不让它以原始形态穿出、把整个能力带倒。没打上游，不记账
            failures.append((target.name, exc))
            logger.warning("model-config: 绑定 %s 不可用（%s），换下一条绑定", target.name, exc)
            if index + 1 < len(targets):
                _emit_fallback_event(capability, target, targets[index + 1], exc)
            continue
        stopwatch = adapter._timed()
        try:
            value = await call(adapter)
        except EmptyResult as exc:
            # 上游调用是成功的、也计费（静音识别、没读到正文的网页分析、没有结果的搜索），只是没有内容：记一行成功并标上
            # empty，不在账本里留一条并不存在的「上游错误」；成本估算只认成功行，这次调用的花费也才算得进去。
            # 换不换下一条绑定照 retryable 来，降级事件照发
            await _record(capability, target, adapter, "success", stopwatch.elapsed_ms, value=exc)
            failures.append((target.name, exc))
            if index + 1 < len(targets):
                _emit_fallback_event(capability, target, targets[index + 1], exc)
            continue
        except AdapterError as exc:
            await _record(capability, target, adapter, "error", stopwatch.elapsed_ms, error=exc)
            failures.append((target.name, exc))
            if not exc.retryable:
                raise
            if index + 1 < len(targets):
                _emit_fallback_event(capability, target, targets[index + 1], exc)
            continue
        except Exception as exc:
            # adapter 冒出来的原始异常（上游 200 里的坏形状、第三方库的解析错误）不能以原始形态穿出：这一条绑定
            # 记一行 error、翻成可降级的 AdapterError 换下一条；都失败就照常抛 CapabilityUnavailable。
            # BaseException（CancelledError / KeyboardInterrupt / SystemExit）不在这条分支里：取消与中断不是
            # 「这条绑定调不通」，照常穿出。
            wrapped = AdapterError(f"绑定 {target.name} 的调用以 {type(exc).__name__} 失败：{adapter._excerpt(str(exc))}", status_code=502, retryable=True)
            logger.warning("model-config: 绑定 %s 的调用抛出 %s，换下一条绑定", target.name, type(exc).__name__, exc_info=True)
            await _record(capability, target, adapter, "error", stopwatch.elapsed_ms, error=wrapped)
            failures.append((target.name, wrapped))
            if index + 1 < len(targets):
                _emit_fallback_event(capability, target, targets[index + 1], wrapped)
            continue
        await _record(capability, target, adapter, "success", stopwatch.elapsed_ms, value=value)
        return value
    raise CapabilityUnavailable(capability, tuple(failures))


async def _record(capability: str, target: DispatchTarget, adapter: Adapter, status: str, elapsed_ms: int, *, error: AdapterError | None = None, value: Any = None) -> None:
    if target.pricing_provider is None or adapter.self_records_ledger:
        return
    extra: dict[str, Any] = {"capability": capability, "binding": target.name, "model": target.upstream_model}
    if isinstance(value, EmptyResult):
        # 「调通了、没有内容」：标上 empty，计费用量照记（adapter 知道多少记多少），不挂错误文案
        extra["empty"] = True
        if value.pages is not None:
            extra["page"] = value.pages
        if value.duration_ms:
            extra["duration"] = round(value.duration_ms / 1000, 3)
    elif isinstance(value, SearchResult):
        extra["results"] = len(value.items)
    elif isinstance(value, (FetchResult, OcrResult)):
        extra["page"] = value.pages
    elif isinstance(value, Transcript) and value.duration_ms:
        extra["duration"] = round(value.duration_ms / 1000, 3)
    if error is not None:
        extra["error"] = str(error)[:_ERROR_EXCERPT]
        if error.status_code is not None:
            extra["status_code"] = error.status_code
    await _RECORDERS[capability](provider=target.pricing_provider, status=status, elapsed_ms=elapsed_ms, extra=extra)


async def _record_search(*, provider: str, status: str, elapsed_ms: int, extra: dict[str, Any]) -> None:
    await record_external_api_call(provider=provider, method="web_search", status=status, elapsed_ms=elapsed_ms, extra=extra)


async def _record_fetch(*, provider: str, status: str, elapsed_ms: int, extra: dict[str, Any]) -> None:
    await record_external_api_call(provider=provider, method="web_fetch", status=status, elapsed_ms=elapsed_ms, extra=extra)


async def _record_transcribe(*, provider: str, status: str, elapsed_ms: int, extra: dict[str, Any]) -> None:
    await record_external_api_call(provider=provider, method="transcribe", status=status, elapsed_ms=elapsed_ms, extra=extra)


async def _record_recognize(*, provider: str, status: str, elapsed_ms: int, extra: dict[str, Any]) -> None:
    await record_external_api_call(provider=provider, method="recognize", status=status, elapsed_ms=elapsed_ms, extra=extra)


_RECORDERS: dict[str, Callable[..., Awaitable[None]]] = {
    CAPABILITY_SEARCH: _record_search,
    CAPABILITY_FETCH: _record_fetch,
    CAPABILITY_ASR: _record_transcribe,
    CAPABILITY_OCR: _record_recognize,
}


def _emit_fallback_event(capability: str, failed: DispatchTarget, next_target: DispatchTarget, error: AdapterError) -> None:
    try:
        from langgraph.config import get_stream_writer

        get_stream_writer()({"type": "capability_fallback", "capability": capability, "failed_binding": failed.name, "next_binding": next_target.name, "status_code": error.status_code, "reason": str(error)[:_ERROR_EXCERPT]})
    except Exception:
        logger.debug("model-config: 降级事件没发出去（不在 run 上下文里）", exc_info=True)


__all__ = ["LEDGER_METHODS", "MAX_ATTEMPTS", "CapabilityUnavailable", "run"]
