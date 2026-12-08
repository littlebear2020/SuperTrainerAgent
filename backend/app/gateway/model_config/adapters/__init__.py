"""协议族 × 预设 → adapter 的登记处。

「可建的组合」（``schemas.COMBOS``）与「调用已接入」是两件事：组合决定管理员能不能建出这条绑定，
登记在这里的 adapter 决定它运行时生不生效——没有 adapter 的绑定不进分发目标，管理页会说明
「调用尚未接入」。组合按预设登记的（如 360 的四个协议族）这里也按 ``(协议族, 预设)`` 精确登记；
「不限预设」的组合（如 Reader 抓取）给每个具体的预设各登记一个。
"""

from __future__ import annotations

from app.gateway.model_config.adapters.base import Adapter, AdapterError

ADAPTERS: dict[tuple[str, str | None], type[Adapter]] = {}


def register(protocol_family: str, preset: str | None, adapter: type[Adapter]) -> None:
    key = (protocol_family, preset)
    if key in ADAPTERS and ADAPTERS[key] is not adapter:
        raise ValueError(f"adapter for {protocol_family!r} × {preset!r} is already registered")
    ADAPTERS[key] = adapter


def lookup(protocol_family: str, preset: str | None) -> type[Adapter] | None:
    return ADAPTERS.get((protocol_family, preset))


def build(target) -> Adapter:
    """按分发目标建一个 adapter 实例：一次调用一个，用完即弃（实例持有解密后的凭据）。"""
    adapter = lookup(target.protocol_family, target.preset)
    if adapter is None:
        raise AdapterError(f"协议族 {target.protocol_family} × 预设 {target.preset} 的调用尚未接入。")
    return adapter(target)


__all__ = ["ADAPTERS", "Adapter", "AdapterError", "build", "lookup", "register"]
