"""WebSocket 传输共用的一小段：按需 import ``websockets``、拼地址、把库里的异常翻成 ``AdapterError``。

``websockets`` 目前只是 ``uv.lock`` 里的传递依赖（``pyproject.toml`` 没有显式声明）：默认走 REST 的渠道不依赖它，
所以 import 放在函数里。没装的时候冒出来的 ``ImportError`` 同样要归一——这条路径只有分发层 / 桥的重试环兜着，
原始异常不能穿出去。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from app.gateway.model_config.adapters.base import AdapterError, retryable_status

MISSING_WEBSOCKETS = "网关里没有安装 websockets，无法使用 WebSocket 传输。"


def connect(url: str, headers: dict[str, str]):
    from websockets.asyncio.client import connect as open_socket

    return open_socket(url, additional_headers=headers, open_timeout=20.0, close_timeout=5.0, max_size=None)


def ws_url(root: str, path: str) -> str:
    """``https://`` 升到 ``wss://``、``http://`` 升到 ``ws://``，再接上路径；已经是 ``ws://`` / ``wss://`` 的原样用。
    鉴权走握手头，密钥不进 URL。"""
    if root.startswith(("ws://", "wss://")):
        # 管理员照接口文档把 ws 地址填成了端点（只走 WebSocket 的渠道可以这样配）
        return root + path
    if not root.startswith(("http://", "https://")):
        # 不带 scheme 的端点拼不出合法地址：这是配置问题，重试、换绑定都无济于事，当场说清楚，不落到 WS 的异常兜底里
        raise AdapterError(f"端点 {root!r} 不带 http:// 或 https://（或 ws:// / wss://）：渠道的端点配置不合法。")
    return "ws" + root[len("http") :] + path


def json_object(message: Any) -> dict[str, Any] | None:
    """文本帧里的 JSON 对象：不是字符串、不是 JSON、不是对象的都返回 None（不当成事件，也不让解析异常穿出）。"""
    if not isinstance(message, str):
        return None
    try:
        event = json.loads(message)
    except ValueError:
        return None
    return event if isinstance(event, dict) else None


def ws_failure(exc: BaseException, what: str, excerpt: Callable[[str], str]) -> AdapterError:
    """``websockets`` 冒出来的异常一律翻成 ``AdapterError``。

    握手被拒保留 HTTP 状态（401 / 403 不换绑定，429 / 5xx 换）；连接中断、超时都是可换绑定的失败；没装这个库是
    环境问题，重试、换绑定都不会好。``excerpt`` 是 adapter 的 ``_excerpt``：上游回显里带着密钥时先擦掉。
    """
    try:
        from websockets.exceptions import InvalidStatus, WebSocketException
    except ImportError:
        # 连异常类都 import 不到：手里这个只可能是 connect 处的 ImportError
        return AdapterError(MISSING_WEBSOCKETS)
    if isinstance(exc, InvalidStatus):
        status = exc.response.status_code
        return AdapterError(f"上游拒绝了{what}的 WebSocket 握手（HTTP {status}）", status_code=status, retryable=retryable_status(status))
    if isinstance(exc, WebSocketException):
        # 含 ConnectionClosed：连接被关掉——结果不完整，不能当成功
        return AdapterError(f"{what}的 WebSocket 连接中断：{type(exc).__name__}", status_code=502, retryable=True)
    if isinstance(exc, (OSError, TimeoutError)):
        return AdapterError(f"{what}的 WebSocket 连接超时或失败。", status_code=504, retryable=True)
    if isinstance(exc, ImportError):
        return AdapterError(MISSING_WEBSOCKETS)
    # 第三方库的别的异常（坏帧的解码错误之类）也归一
    return AdapterError(f"{what}的 WebSocket 会话失败：{type(exc).__name__}: {excerpt(str(exc))}", status_code=502, retryable=True)


__all__ = ["MISSING_WEBSOCKETS", "connect", "json_object", "ws_failure", "ws_url"]
