"""model-config：WebSocket 传输共用件（``adapters.ws``）的累计上限。

按帧收消息时累计量按字节算：文本帧是 ``str``，``len()`` 数的是字符，中文这种多字节内容会被低估 3~4 倍，
上限形同虚设。这里直接测共用件本身，不经过具体 adapter。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.gateway.model_config.adapters import ws
from app.gateway.model_config.adapters.base import AdapterError


class _Socket:
    """按顺序吐出给定的帧，``async for`` 一次交一条。"""

    def __init__(self, messages: list[Any]) -> None:
        self._messages = messages

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for message in self._messages:
            yield message


@pytest.mark.asyncio
async def test_text_frames_count_utf8_bytes_towards_the_cumulative_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ws, "MAX_STREAM_BYTES", 10)

    with pytest.raises(AdapterError, match="超过") as exc:
        async for _ in ws.frames(_Socket(["字" * 4]), what="语音合成"):
            pass

    assert (exc.value.retryable, exc.value.status_code) == (True, 502)


@pytest.mark.asyncio
async def test_frames_under_the_cap_pass_through_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ws, "MAX_STREAM_BYTES", 10)

    got = [message async for message in ws.frames(_Socket([b"12345", "字"]), what="语音合成")]

    assert got == [b"12345", "字"]
