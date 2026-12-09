"""DeepSeek 语音合成（``POST /v1/tools/tts``，Bearer）：音频在响应体里边合成边流式返回（原始字节，不是 SSE）。

绑定：``upstream_model`` 是音色 id——``stella``（女声）/ ``tide``（男声）。**没有语速参数**：调用方给的任务语速
对这条渠道不生效。**不返回时间戳**：用它配音的片段没有字级字幕（视频链回落到句级字幕）。只出 wav / pcm：
视频链要 mp3 时在网关里转码。计费按「中文 2、字母数字空格 1」的计费字符数，``Speech.billable_chars`` 报的就是它。

两种传输（绑定参数 ``transport``）：
- ``rest``（默认）：一次 POST，整段文字给过去，读回音频流。上游文档写明「合成中途失败表现为响应提前结束」
  且没有错误帧，所以读完按「音节数对不对得上时长」推断音频是否被掐断（``_over_http``；只拦明显不够长的）；
- ``ws``：WebSocket——同样的整段文字走 ``text`` / ``finish_text`` 两帧发过去，收二进制音频帧直到 ``finish`` 事件。
  它有显式的结束事件，完整与否不用推断；经代理出网、HTTP 流式响应被中途掐断时可以换它。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib.parse import urlencode

from app.gateway.model_config.adapters import media
from app.gateway.model_config.adapters.base import AdapterError, Speech, retryable_status
from app.gateway.model_config.adapters.deepseek_base import DeepSeekToolsAdapter
from app.gateway.model_config.adapters.registry import register
from app.gateway.model_config.schemas import STREAM_TTS

PATH = "/v1/tools/tts"
#: 单次合成的计费字符上限（中文一个字算 2 个）
MAX_BILLABLE_CHARS = 10000
#: WS 只认 pcm / opus；pcm 是 24 kHz、16 位、单声道的原始采样
PCM_SAMPLE_RATE = 24000
#: WS 整个会话的上限。REST 那边是「两次收到数据之间的间隔」上限（``timeout_seconds``），这里是总时长
WS_TIMEOUT_SECONDS = 600.0
_TRANSPORTS = ("rest", "ws")
#: ``finish`` 事件的错误码里值得再试的
_TRANSIENT_FINISH_CODES = ("service_error", "input_timeout")
#: 正常语速的硬上限：再快的嘴也到不了每秒 8 个音节
_MAX_UNITS_PER_SECOND = 8
#: 太短的文本时长抖动大，不拿来判断
_MIN_UNITS_TO_JUDGE = 20
_NOT_WAV_EXCERPT = 300


def billable_chars(text: str) -> int:
    """上游的计费口径：中文算 2、字母数字空格算 1。这里按「CJK 及其后的字符（全角标点、假名…）算 2、其余算 1」近似。"""
    return sum(2 if ord(char) > 0x2E7F else 1 for char in text)


def _speech_units(text: str) -> float:
    """粗估这段文字读出来有多少「音节」：汉字与谚文一个字一个音节，假名半个（音拍），拉丁字母与数字三个折一个。"""
    units = 0.0
    for char in text:
        code = ord(char)
        if 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF or 0xAC00 <= code <= 0xD7AF:
            units += 1
        elif 0x3040 <= code <= 0x30FF:
            units += 0.5
        elif char.isascii() and char.isalnum():
            units += 1 / 3
    return units


def _connect(url: str, headers: dict[str, str]):
    """按需 import：``websockets`` 目前只是 uv.lock 里的传递依赖，默认的 REST 路径不依赖它。"""
    from websockets.asyncio.client import connect

    return connect(url, additional_headers=headers, open_timeout=20.0, close_timeout=5.0, max_size=None)


def _ws_url(root: str, voice_id: str) -> str:
    """``https://`` 升到 ``wss://``、``http://`` 升到 ``ws://``；鉴权走握手头，密钥不进 URL。"""
    return "ws" + root[len("http") :] + PATH + "?" + urlencode({"voice_id": voice_id, "format": "pcm"})


class TTSDeepSeekAdapter(DeepSeekToolsAdapter):
    timeout_seconds = 120.0

    @property
    def endpoint(self) -> str:
        return self.root + PATH

    async def synthesize(self, text: str, *, speed: float = 1.0, output_format: str = "mp3", section_id: str | None = None, emotion: str | None = None) -> Speech:
        billed = billable_chars(text)
        if billed > MAX_BILLABLE_CHARS:
            # 请求本身超长：换一条同样上限的绑定也不会好
            raise AdapterError(f"文本 {billed} 个计费字符（中文一个字算 2 个），超过这条渠道的单次上限（{MAX_BILLABLE_CHARS} 个）：请分段合成。")
        transport = self.params.get("transport") or _TRANSPORTS[0]
        if transport not in _TRANSPORTS:
            raise AdapterError(f"语音合成的 transport 只能是 {' 或 '.join(_TRANSPORTS)}。")
        wav = await (self._over_websocket(text) if transport == "ws" else self._over_http(text))
        # 没有语速参数可传：``speed`` 对这条渠道不生效，``section_id`` / ``emotion`` 同理
        audio = wav if output_format == "wav" else await media.convert_audio(wav, output_format)
        return Speech(audio=audio, audio_format=output_format, words=(), billable_chars=billed)

    async def _over_http(self, text: str) -> bytes:
        audio, _content_type = await self._stream_bytes(self.root + PATH, headers=self._headers(), json_body={"text": text, "voice_id": self.upstream_model, "format": "wav"}, timeout=self.timeout_seconds)
        wav = _require_wav(audio, self)
        units = _speech_units(text)
        duration_ms = media.wav_duration_ms(wav)
        if units >= _MIN_UNITS_TO_JUDGE and duration_ms is not None and duration_ms < units * 1000 / _MAX_UNITS_PER_SECOND:
            # 上游文档：合成中途失败表现为响应提前结束，没有错误帧。时长明显不够就是流被掐断了
            raise AdapterError(f"语音合成的音频流提前结束（只有 {duration_ms} 毫秒，这段文字至少要读 {units / _MAX_UNITS_PER_SECOND:.0f} 秒）。", status_code=502, retryable=True)
        return wav

    async def _over_websocket(self, text: str) -> bytes:
        from websockets.exceptions import InvalidStatus, WebSocketException

        chunks: list[bytes] = []
        finish: dict[str, Any] | None = None
        try:
            async with asyncio.timeout(WS_TIMEOUT_SECONDS):
                async with _connect(_ws_url(self.root, self.upstream_model), {"Authorization": f"Bearer {self.api_key}"}) as socket:
                    await socket.send(json.dumps({"event": "text", "text": text}, ensure_ascii=False))
                    await socket.send(json.dumps({"event": "finish_text"}))
                    async for message in socket:
                        if isinstance(message, (bytes, bytearray)):
                            chunks.append(bytes(message))
                            continue
                        # 文本帧不都是事件：解析不了的对象帧跳过，不当成结束，也不让解析异常穿出
                        event = _json_object(message)
                        if event is not None and event.get("event") == "finish":
                            finish = event
                            break
        except InvalidStatus as exc:
            status = exc.response.status_code
            raise AdapterError(f"上游拒绝了 WebSocket 握手（HTTP {status}）", status_code=status, retryable=retryable_status(status)) from exc
        except WebSocketException as exc:
            # 含 ConnectionClosed：连接被关掉——音频不完整，不能当成功
            raise AdapterError(f"语音合成的 WebSocket 连接中断：{type(exc).__name__}", status_code=502, retryable=True) from exc
        except (OSError, TimeoutError) as exc:
            raise AdapterError("语音合成的 WebSocket 连接超时或失败。", status_code=504, retryable=True) from exc
        except Exception as exc:
            # ``websockets`` 是第三方库：它冒出来的别的异常（坏帧的解码错误之类）也归一——这条路径只有桥的重试环兜着
            raise AdapterError(f"语音合成的 WebSocket 会话失败：{type(exc).__name__}: {self._excerpt(str(exc))}", status_code=502, retryable=True) from exc
        if finish is None:
            raise AdapterError("语音合成的 WebSocket 流提前结束（没等到 finish 事件）：音频不完整。", status_code=502, retryable=True)
        code = str(finish.get("code") or "")
        if code != "success":
            raise AdapterError(f"语音合成返回错误 {code}：{self._excerpt(str(finish.get('message', '')))}", retryable=code in _TRANSIENT_FINISH_CODES)
        if not chunks:
            raise AdapterError("语音合成没有返回音频。", status_code=502, retryable=True)
        return media.pcm16_to_wav(b"".join(chunks), sample_rate=PCM_SAMPLE_RATE)


def _json_object(message: Any) -> dict[str, Any] | None:
    if not isinstance(message, str):
        return None
    try:
        event = json.loads(message)
    except ValueError:
        return None
    return event if isinstance(event, dict) else None


def _require_wav(audio: bytes, adapter: TTSDeepSeekAdapter) -> bytes:
    if not audio:
        raise AdapterError("语音合成没有返回音频。", status_code=502, retryable=True)
    if media.wav_facts(audio) is None:
        # 不是 WAV：多半是上游在 200 里回的错误正文
        raise AdapterError(f"语音合成返回的不是 WAV 音频：{adapter._excerpt(audio[:_NOT_WAV_EXCERPT].decode('utf-8', 'replace'))}", status_code=502, retryable=True)
    return audio


register(STREAM_TTS, "deepseek", TTSDeepSeekAdapter)
