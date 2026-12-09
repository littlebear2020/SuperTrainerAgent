"""能力 adapter 的公共底座：错误语义、结果形状、HTTP 调用。

adapter 只依赖协议（搜索 / 抓取 / 识别 / 合成），不依赖具体渠道；「协议族 × 预设」决定用哪个 adapter。
一次调用建一个实例：它持有分发目标——包括解密后的凭据，所以不可跨调用复用、不进日志。

错误语义（计划「回退与可见性」）：``AdapterError.retryable`` 为真表示值得换下一条绑定再试——408 / 429 /
5xx / 超时 / 传输层失败；其余 4xx 是配置或请求本身的问题，换一条绑定也不会好，直接抛给调用方。上游把限流或
临时故障塞进 HTTP 200 的 body（或 WebSocket 事件）里时同一口径：``transient_error_code``。
"""

from __future__ import annotations

import asyncio
import base64
import codecs
import json
import mimetypes
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from app.gateway.model_config.materialize import DispatchTarget

#: 测试钩子：换成 ``httpx.MockTransport`` 就不必打真实上游（与 ``probe.py`` 同一手法）。
_transport: httpx.AsyncBaseTransport | None = None

#: 整段流式响应体的上限。上游单会话最长 30 分钟的 24 kHz、16 位、单声道音频约 86 MB，再大的响应不是正常音频
MAX_STREAM_BYTES = 100 * 1024 * 1024

#: 整段流式响应的墙钟预算（秒）。httpx 的 ``timeout`` 是「两次读之间的间隔」而不是总时长：上游稳稳地滴水就能把
#: 连接、worker 与内存一直占着。上游单会话最长 30 分钟音频（与 ``tts_deepseek.WS_TIMEOUT_SECONDS`` 同一口径）。
MAX_STREAM_SECONDS = 1800.0


class AdapterError(Exception):
    """adapter 调用失败。``status_code`` 是上游的 HTTP 状态（超时 / 传输层失败时是网关侧的等效码）。"""

    def __init__(self, message: str, *, status_code: int | None = None, retryable: bool = False) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


class EmptyResult(AdapterError):
    """上游调用成功、信封也完整，只是这一段输入没有产生任何内容（比如一段静音）。

    值得换下一条绑定再试（所以 ``retryable`` 为真）；探活则把它算作「调通」——探活验的是这把 key、这个端点、
    这个上游模型认不认，不是识别质量。``pages`` / ``duration_ms`` 是这次调用的计费用量：没有内容的调用照样计费
    （静音按秒、没读到正文的网页分析按页），分发层按它记账。
    """

    def __init__(self, message: str, *, pages: int | None = None, duration_ms: int | None = None) -> None:
        super().__init__(message, retryable=True)
        self.pages = pages
        self.duration_ms = duration_ms


# ── 结果形状 ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class SearchItem:
    title: str
    url: str
    content: str


@dataclass(frozen=True)
class SearchResult:
    query: str
    items: tuple[SearchItem, ...] = ()


@dataclass(frozen=True)
class FetchResult:
    text: str
    #: 抓了几页：``per_page`` 价目按它计
    pages: int = 1


@dataclass(frozen=True)
class Word:
    text: str
    start_ms: int
    end_ms: int
    confidence: float | None = None


@dataclass(frozen=True)
class Utterance:
    text: str
    start_ms: int
    end_ms: int
    words: tuple[Word, ...] = ()


@dataclass(frozen=True)
class Transcript:
    text: str
    utterances: tuple[Utterance, ...] = ()
    duration_ms: int | None = None


@dataclass(frozen=True)
class DocumentInput:
    """送去识别的文档：一段字节（本地文件读出来的）或一个上游能访问的 URL。"""

    data: bytes | None = None
    url: str | None = None
    suffix: str = ".pdf"


@dataclass(frozen=True)
class OcrResult:
    text: str
    #: 识别了几页：``per_page`` 价目按它计
    pages: int = 1


@dataclass(frozen=True)
class Speech:
    """一次合成的音频。``words`` 的形状与字节 SSE 的字级时间戳相同（``word`` / ``startTime`` /
    ``endTime`` / ``confidence``，秒），字幕生成可以复用同一段代码。"""

    audio: bytes
    audio_format: str
    words: tuple[dict[str, Any], ...] = ()
    #: 上游实际计费的字符数（有的渠道中文一个字算两个）；None = 上游没有单独的口径，按原文长度记
    billable_chars: int | None = None


@dataclass(frozen=True)
class AudioInput:
    """送去识别的音频：一段字节（本地文件读出来的）或一个上游能访问的 URL。"""

    data: bytes | None = None
    url: str | None = None
    suffix: str = ".mp3"
    duration_ms: int | None = field(default=None, repr=False)


# ── 基类 ─────────────────────────────────────────────────────────────────────


def retryable_status(status: int) -> bool:
    """HTTP 状态是否值得换下一条绑定再试：408（上游读请求体超时）/ 429 / 5xx 是，其余 4xx 不是。"""
    return status in (408, 429) or status >= 500


#: 上游在 HTTP 200 的 body（或 WebSocket 事件）里回的错误码 / 错误类型里，出现这些片段就值得换下一条绑定再试：
#: 超时、服务端临时故障、限流与额度。限流与额度放在这里是为了和 HTTP 层同一口径（``retryable_status``：429 降级）——
#: 上游把限流塞进 200 的 body 时不能反过来当成「换一条绑定也不会好」（下一条绑定是另一个渠道、另一把 key）。
#: 各 adapter 不再各带一份：口径只认这一份。
TRANSIENT_ERROR_MARKERS = ("timeout", "server_error", "unavailable", "temporar", "rate_limit", "ratelimit", "throttl", "too_many_requests", "quota", "429")


def transient_error_code(*codes: object) -> bool:
    """错误码 / 错误类型（``code`` 与 ``type`` 都看）里是否带临时故障或限流的片段。大小写不敏感。"""
    haystack = " ".join(str(code) for code in codes if code).lower()
    return any(marker in haystack for marker in TRANSIENT_ERROR_MARKERS)


class Adapter:
    """按协议实现自己那一个方法，其余保持「不支持」。"""

    #: 没有可用凭据时这条绑定还能不能用：无密钥的免费实现是 False
    credential_required: bool = True
    #: 被包裹的既有实现自己会写 ``external_api_calls``（火山的客户端一直这么做）：分发层不再记一遍
    self_records_ledger: bool = False
    timeout_seconds: float = 30.0

    def __init__(self, target: DispatchTarget, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.target = target
        self.api_key = target.api_key or ""
        self.params = dict(target.params or {})
        self.upstream_model = target.upstream_model
        self._transport = transport

    @property
    def base_url(self) -> str:
        return (self.target.base_url or "").rstrip("/")

    @property
    def endpoint(self) -> str | None:
        """这类调用最终打的上游地址（探活审计用）。由 adapter 自己给：端点由宿主配置决定的既有实现给 None。"""
        return None

    async def search(self, query: str, *, max_results: int = 5) -> SearchResult:
        raise self._unsupported("搜索")

    async def fetch(self, url: str) -> FetchResult:
        raise self._unsupported("抓取")

    async def transcribe(self, audio: AudioInput) -> Transcript:
        raise self._unsupported("语音识别")

    async def synthesize(self, text: str, *, speed: float = 1.0, output_format: str = "mp3", section_id: str | None = None, emotion: str | None = None) -> Speech:
        raise self._unsupported("语音合成")

    async def recognize(self, document: DocumentInput) -> OcrResult:
        raise self._unsupported("文档识别")

    def _unsupported(self, what: str) -> AdapterError:
        return AdapterError(f"绑定 {self.target.name} 的协议族 {self.target.protocol_family} 不支持{what}。")

    # ── HTTP ──

    def _json(self, response: httpx.Response) -> Any:
        try:
            return response.json()
        except ValueError as exc:
            raise AdapterError("上游返回的不是 JSON。", status_code=502, retryable=True) from exc

    def _excerpt(self, text: str | None) -> str:
        """上游报错正文：先擦掉密钥再截断（顺序不能反）。与探针共用同一段擦除，密钥与 ``Bearer …`` 形态都掩掉。"""
        from app.gateway.model_config import probe

        return probe._excerpt(text, self.api_key or None)

    def _http_error(self, response: httpx.Response) -> AdapterError:
        status = response.status_code
        excerpt = self._excerpt(response.text)
        suffix = f"：{excerpt}" if excerpt else ""
        if status in (401, 403):
            head = f"鉴权失败（HTTP {status}）"
        else:
            head = f"上游返回 HTTP {status}"
        return AdapterError(head + suffix, status_code=status, retryable=retryable_status(status))

    def _error_object(self, what: str, error: Mapping[str, Any]) -> AdapterError:
        """上游在 HTTP 200 的 body 里回的错误对象（OpenAI 兼容形态：``message`` / ``type`` / ``code``）。

        ``code`` 或 ``type`` 里带临时故障 / 限流片段的值得换下一条绑定（``transient_error_code``）；其余按
        「换一条绑定也不会好」处理。
        """
        code = str(error.get("code") or error.get("type") or "").strip()
        return AdapterError(f"{what}返回错误 {code}：{self._excerpt(str(error.get('message', '')))}", retryable=transient_error_code(error.get("code"), error.get("type")))

    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        data: Mapping[str, Any] | None = None,
        files: Mapping[str, Any] | None = None,
        timeout: float | None = None,
    ) -> httpx.Response:
        """发一次请求、整段读回。``json`` 是 JSON 请求体；``data`` + ``files`` 是 multipart（表单字段与文件，
        ``Content-Type`` 的 boundary 由 httpx 写，``headers`` 里不要再带它）。"""
        timeout = self.timeout_seconds if timeout is None else timeout
        try:
            async with httpx.AsyncClient(transport=self._transport or _transport, timeout=timeout) as client:
                response = await client.request(method, url, headers=headers, params=params, json=json, data=data, files=files)
        except httpx.TimeoutException as exc:
            raise AdapterError(f"连接超时（{timeout:g} 秒内无响应）", status_code=504, retryable=True) from exc
        except httpx.HTTPError as exc:
            raise AdapterError(f"连接失败：{type(exc).__name__}", status_code=502, retryable=True) from exc
        if response.is_error:
            raise self._http_error(response)
        return response

    async def _stream_bytes(self, url: str, *, headers: Mapping[str, str], json_body: Any, timeout: float) -> tuple[bytes, str]:
        """POST 一个 JSON、把响应体整段读回（上游边生成边流的音频）；返回 (字节, 响应的 content-type)。"""
        try:
            async with asyncio.timeout(MAX_STREAM_SECONDS):
                return await self._read_bytes(url, headers=headers, json_body=json_body, timeout=timeout)
        except TimeoutError as exc:
            # 走到这里的只有整体预算超时：单次读的超时在 _read_bytes 里已经归一成 AdapterError
            raise AdapterError(f"上游的流式响应超过 {MAX_STREAM_SECONDS / 60:.0f} 分钟仍未结束：已中止读取。", status_code=504, retryable=True) from exc

    async def _read_bytes(self, url: str, *, headers: Mapping[str, str], json_body: Any, timeout: float) -> tuple[bytes, str]:
        try:
            async with httpx.AsyncClient(transport=self._transport or _transport, timeout=timeout) as client:
                async with client.stream("POST", url, headers=headers, json=json_body) as response:
                    if response.is_error:
                        await response.aread()
                        raise self._http_error(response)
                    chunks = []
                    received = 0
                    async for chunk in response.aiter_bytes():
                        received += len(chunk)
                        if received > MAX_STREAM_BYTES:
                            # 上游异常（比如停不下来的流）：不把它整段读进内存
                            raise AdapterError(f"上游的流式响应超过 {MAX_STREAM_BYTES // 1024 // 1024} MB，不是正常的音频：已中止读取。", status_code=502, retryable=True)
                        chunks.append(chunk)
                    return b"".join(chunks), response.headers.get("content-type", "")
        except AdapterError:
            raise
        except (httpx.TimeoutException, TimeoutError) as exc:
            raise AdapterError(f"连接超时（{timeout:g} 秒内无响应）", status_code=504, retryable=True) from exc
        except httpx.HTTPError as exc:
            raise AdapterError(f"连接失败：{type(exc).__name__}", status_code=502, retryable=True) from exc

    async def _stream_sse(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        json_body: Any,
        on_event: Callable[[dict[str, Any]], Awaitable[None]],
        timeout: float,
    ) -> None:
        """POST 一个 JSON、逐条读回 SSE（``data: {…}``）；每条交给 ``on_event``。"""
        try:
            async with asyncio.timeout(MAX_STREAM_SECONDS):
                await self._read_sse(url, headers=headers, json_body=json_body, on_event=on_event, timeout=timeout)
        except TimeoutError as exc:
            raise AdapterError(f"上游的 SSE 响应超过 {MAX_STREAM_SECONDS / 60:.0f} 分钟仍未结束：已中止读取。", status_code=504, retryable=True) from exc

    async def _read_sse(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        json_body: Any,
        on_event: Callable[[dict[str, Any]], Awaitable[None]],
        timeout: float,
    ) -> None:
        try:
            async with httpx.AsyncClient(transport=self._transport or _transport, timeout=timeout) as client:
                async with client.stream("POST", url, headers=headers, json=json_body) as response:
                    if response.is_error:
                        await response.aread()
                        raise self._http_error(response)
                    received = 0

                    async def deliver(line: str) -> None:
                        if not line.startswith("data:"):
                            return
                        payload = line[len("data:") :].strip()
                        if not payload or payload == "[DONE]":
                            return
                        try:
                            event = json.loads(payload)
                        except ValueError:
                            return
                        if isinstance(event, dict):
                            await on_event(event)

                    # 累计量按原始字节算，并且逐块检查：上游异常（停不下来的事件流）不能一段段堆进内存。按行交出的话，
                    # 没有换行的流会一直堆在行缓冲里，计数那一步永远等不到。
                    decoder = codecs.getincrementaldecoder(response.encoding or "utf-8")(errors="replace")
                    parts: list[str] = []
                    async for chunk in response.aiter_bytes():
                        received += len(chunk)
                        if received > MAX_STREAM_BYTES:
                            raise AdapterError(f"上游的 SSE 响应累计超过 {MAX_STREAM_BYTES // 1024 // 1024} MB，不是正常的音频：已中止读取。", status_code=502, retryable=True)
                        text = decoder.decode(chunk)
                        parts.append(text)
                        # 换行只可能出现在新解码的这段里（切完后留下的尾部不含换行符）：每来一块就把整段行缓冲重扫一遍是 O(n²)
                        if "\n" not in text and "\r" not in text:
                            continue
                        # SSE 的行尾可以是 \n、\r\n 或 \r：统一成 \n 再切，切出来的空行无所谓（只有 data: 开头的行算数）
                        lines = "".join(parts).replace("\r\n", "\n").replace("\r", "\n").split("\n")
                        parts = [lines.pop()]
                        for line in lines:
                            await deliver(line)
                    if parts:
                        # 流尾那一行可以没有换行符
                        await deliver("".join(parts))
        except AdapterError:
            raise
        except (httpx.TimeoutException, TimeoutError) as exc:
            raise AdapterError(f"连接超时（{timeout:g} 秒内无响应）", status_code=504, retryable=True) from exc
        except httpx.HTTPError as exc:
            raise AdapterError(f"连接失败：{type(exc).__name__}", status_code=502, retryable=True) from exc

    def _timed(self) -> _Stopwatch:
        return _Stopwatch()


@dataclass
class _Stopwatch:
    started: float = field(default_factory=time.monotonic)

    @property
    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)


#: 后缀 → MIME。不交给 ``mimetypes`` 猜：它跟着平台的系统表走（同一份 .wav 在 macOS 上是 ``audio/wav``、
#: 在 Linux 上是 ``audio/x-wav``），发往上游的请求形态不该取决于网关跑在哪台机器上
_AUDIO_MIME: dict[str, str] = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".amr": "audio/amr",
    ".wma": "audio/x-ms-wma",
    ".webm": "audio/webm",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".avi": "video/x-msvideo",
    ".mkv": "video/x-matroska",
}


def data_url(audio: AudioInput) -> str:
    """本地音频 → ``data:`` URL（字节走 base64）。既没有字节也没有 URL 是调用方的编程错误：当场说清楚，
    不生成一个空音频的 data: URL 发给上游换一条难排查的报错。"""
    if not audio.data:
        raise AdapterError("音频输入为空：既没有本地字节，也没有可访问的 URL。")
    mime = _AUDIO_MIME.get(audio.suffix.lower()) or mimetypes.guess_type(f"audio{audio.suffix}")[0] or "audio/mpeg"
    return f"data:{mime};base64,{base64.b64encode(audio.data or b'').decode('ascii')}"


__all__ = [
    "TRANSIENT_ERROR_MARKERS",
    "Adapter",
    "AdapterError",
    "AudioInput",
    "DocumentInput",
    "EmptyResult",
    "FetchResult",
    "OcrResult",
    "SearchItem",
    "SearchResult",
    "Speech",
    "Transcript",
    "Utterance",
    "Word",
    "data_url",
    "retryable_status",
    "transient_error_code",
]
