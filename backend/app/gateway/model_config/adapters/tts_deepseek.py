"""DeepSeek 语音合成（``POST /v1/tools/tts``，Bearer）：音频在响应体里边合成边流式返回（原始字节，不是 SSE）。

绑定：``upstream_model`` 是音色 id——``stella``（女声）/ ``tide``（男声）。**没有语速参数**：调用方给的任务语速
对这条渠道不生效。**不返回时间戳**：用它配音的片段没有字级字幕（视频链回落到句级字幕）。只出 wav / pcm：
视频链要 mp3 时在网关里转码。计费按「中文 2、字母数字空格 1」的计费字符数，``Speech.billable_chars`` 报的就是它。

两种传输（绑定参数 ``transport``）：
- ``rest``（默认）：一次 POST，整段文字给过去，读回音频流。上游文档写明「合成中途失败表现为响应提前结束」
  且没有错误帧，所以读完按「音节数对不对得上时长」推断音频是否被掐断（``_over_http``；只拦明显不够长的，
  音节数按滤掉 markdown 之后算——上游默认先滤再读）；
- ``ws``：WebSocket——同样的整段文字走 ``text`` / ``finish_text`` 两帧发过去，收二进制音频帧直到 ``finish`` 事件。
  它有显式的结束事件，完整与否不用推断；经代理出网、HTTP 流式响应被中途掐断时可以换它。
"""

from __future__ import annotations

import asyncio
import json
import re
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
#: WS 整个会话的上限。REST 那边是「两次收到数据之间的间隔」上限（``timeout_seconds``），这里是总时长。
#: 上游单次 / 单会话允许 30 分钟音频：上限不能比它短，否则最长的那段合法文本在 WS 上必然超时
WS_TIMEOUT_SECONDS = 1800.0
_TRANSPORTS = ("rest", "ws")
#: ``finish`` 事件的错误码里值得再试的
_TRANSIENT_FINISH_CODES = ("service_error", "input_timeout")
#: 正常语速的硬上限：再快的嘴也到不了每秒 8 个音节
_MAX_UNITS_PER_SECOND = 8
#: 太短的文本时长抖动大，不拿来判断
_MIN_UNITS_TO_JUDGE = 20
_NOT_WAV_EXCERPT = 300
#: 上游默认先滤掉的 markdown：整条的图片 / 链接（连文字一起）与裸地址
_MARKDOWN_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)|\[[^\]]*\]\([^)]*\)|<?https?://[^\s)>\"']+|www\.[^\s)>\"']+", re.IGNORECASE)
_NOT_AUDIO_CONTENT_TYPES = ("json", "text/", "xml")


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


def spoken_units(text: str) -> float:
    """读出来的音节数：上游默认先滤掉 markdown（``filter_markdown``），链接里的地址不会被读出来。

    按原文估，一段带几十条链接的文字会被判成「至少要读几分钟」——而音频是完整的。链接是只去地址还是整条去掉，文档没写：
    这里按「读出来的最少」估（整条去掉）。估少了只会漏判被掐断的流，估多了会把好音频判坏。
    """
    return _speech_units(_MARKDOWN_RE.sub("", text))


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
        # 原始 PCM 这条上游自己就能出：要 pcm 就直接向它要，不过 ffmpeg（``pcm`` 不是 ffmpeg 的封装格式名，转码只会报错）
        raw = output_format == "pcm"
        audio = await (self._over_websocket(text, raw=raw) if transport == "ws" else self._over_http(text, raw=raw))
        # 没有语速参数可传：``speed`` 对这条渠道不生效，``section_id`` / ``emotion`` 同理
        if output_format not in ("wav", "pcm"):
            audio = await media.convert_audio(audio, output_format)
        return Speech(audio=audio, audio_format=output_format, words=(), billable_chars=billed)

    async def _over_http(self, text: str, *, raw: bool = False) -> bytes:
        audio, content_type = await self._stream_bytes(self.root + PATH, headers=self._headers(), json_body={"text": text, "voice_id": self.upstream_model, "format": "pcm" if raw else "wav"}, timeout=self.timeout_seconds)
        if raw:
            if not audio:
                raise AdapterError("语音合成没有返回音频。", status_code=502, retryable=True)
            if any(marker in content_type.lower() for marker in _NOT_AUDIO_CONTENT_TYPES):
                # 原始 PCM 没有魔数可认：200 里回了 JSON / 文本（多半是错误体）不能当成音频交出去
                raise AdapterError(f"语音合成返回的不是音频：{self._excerpt(audio[:_NOT_WAV_EXCERPT].decode('utf-8', 'replace'))}", status_code=502, retryable=True)
            duration_ms = len(audio) * 1000 // (PCM_SAMPLE_RATE * 2)
        else:
            duration_ms = media.wav_duration_ms(_require_wav(audio, self))
        units = spoken_units(text)
        if units >= _MIN_UNITS_TO_JUDGE and duration_ms is not None and duration_ms < units * 1000 / _MAX_UNITS_PER_SECOND:
            # 上游文档：合成中途失败表现为响应提前结束，没有错误帧。时长明显不够就是流被掐断了
            raise AdapterError(f"语音合成的音频流提前结束（只有 {duration_ms} 毫秒，这段文字至少要读 {units / _MAX_UNITS_PER_SECOND:.0f} 秒）。", status_code=502, retryable=True)
        return audio

    async def _over_websocket(self, text: str, *, raw: bool = False) -> bytes:
        chunks: list[bytes] = []
        finish: dict[str, Any] | None = None
        try:
            # 按需 import：``websockets`` 只是 uv.lock 里的传递依赖，网关里没装时这里就是 ImportError，同样要归一
            from websockets.exceptions import InvalidStatus, WebSocketException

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
        except ImportError as exc:
            # 环境里缺依赖：重试、换一条同样走 WS 的绑定都不会好（REST 传输不受影响）
            raise AdapterError("网关里没有安装 websockets，无法使用 WebSocket 传输。") from exc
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
        audio = b"".join(chunks)
        return audio if raw else media.pcm16_to_wav(audio, sample_rate=PCM_SAMPLE_RATE)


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
