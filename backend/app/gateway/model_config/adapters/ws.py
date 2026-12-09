"""WebSocket 传输共用的一小段：按需 import ``websockets``、拼地址、把库里的异常翻成 ``AdapterError``。

``websockets`` 目前只是 ``uv.lock`` 里的传递依赖（``pyproject.toml`` 没有显式声明）：默认走 REST 的渠道不依赖它，
所以 import 放在函数里。没装的时候冒出来的 ``ImportError`` 同样要归一——这条路径只有分发层 / 桥的重试环兜着，
原始异常不能穿出去。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any

from app.gateway.model_config.adapters.base import MAX_STREAM_BYTES, AdapterError, retryable_status

MISSING_WEBSOCKETS = "网关里没有安装 websockets，无法使用 WebSocket 传输。"

#: 单条 WebSocket 消息的上限。``max_size=None`` 是「多大都收」，而库要先收齐一整条才交出来：上游异常时一条帧
#: 就能把内存吃光。累计量由 ``frames`` 管（与 HTTP 流式响应同一个上限）。
MAX_WS_MESSAGE_BYTES = 16 * 1024 * 1024


def connect(url: str, headers: dict[str, str]):
    from websockets.asyncio.client import connect as open_socket

    return open_socket(url, additional_headers=headers, open_timeout=20.0, close_timeout=5.0, max_size=MAX_WS_MESSAGE_BYTES)


async def frames(socket: Any, *, what: str) -> AsyncIterator[Any]:
    """按帧收 WebSocket 消息；累计收下的字节超过 ``MAX_STREAM_BYTES`` 就中止，不让上游一直往内存里堆。

    单条消息的上限由 ``connect`` 的 ``max_size`` 管；这里管累计量——一条条小帧同样能堆出几个 GB。
    """
    received = 0
    async for message in socket:
        # 文本帧是 str，len() 数的是字符：中文这种多字节内容会被低估好几倍，累计量要按 UTF-8 字节算
        received += len(message.encode("utf-8", "ignore")) if isinstance(message, str) else len(message)
        if received > MAX_STREAM_BYTES:
            raise AdapterError(f"{what}的 WebSocket 累计收下超过 {MAX_STREAM_BYTES // 1024 // 1024} MB，不是正常的响应：已中止读取。", status_code=502, retryable=True)
        yield message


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


__all__ = ["MAX_WS_MESSAGE_BYTES", "MISSING_WEBSOCKETS", "connect", "frames", "json_object", "ws_failure", "ws_url"]
