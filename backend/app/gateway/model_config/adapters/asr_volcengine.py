"""豆包实时语音识别（``wss://openspeech.bytedance.com/api/v3/speech-to-text/realtime``，握手头 ``X-Api-Key``）。

整段录音当成一路实时音频推给上游：建会话 → 按包发 base64 的原始 PCM → 关会话，收到 ``session.closed`` 才算完。
上游用 Server VAD 分句，每句回一次定稿文字；按音频时长计费（``usage.audio_duration_ms``）。

绑定：``upstream_model`` 只是显示标签（模型固定 ``seed-asr-realtime-2.0``），不进请求。

- **音频**：本来就是单声道 16 位 PCM WAV（采样率在上游的表里）的原样发，别的（mp3 / m4a / 视频 / 立体声）先归一成
  16 kHz 单声道 PCM WAV。
- **发包节奏**（绑定参数 ``send_mode``）：上游文档建议按实时节奏连续发送，官方的本地文件示例也是按音频时钟发包
  ——``realtime``（默认）就是这样，一段录音要等满它的全长，所以超过 15 分钟的录音不走这条渠道（交给下一条绑定）。
  ``fast`` 受连接背压约束地连发，几秒发完几分钟的录音；**连发有没有被上游完整处理没有实测过**。
- **时间戳默认按句**（``speech_started`` / ``speech_stopped`` 给的音频位置）。绑定参数 ``show_words_timestamps`` 打开时
  用上游的字词时间戳（现行文档有这一项，同样没有实测过；上游没给时回落到句级）。
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.gateway.model_config.adapters import media
from app.gateway.model_config.adapters.base import Adapter, AdapterError, AudioInput, EmptyResult, Transcript, Utterance, Word, transient_error_code
from app.gateway.model_config.adapters.registry import register
from app.gateway.model_config.adapters.ws import connect, frames, json_object, ws_failure, ws_url
from app.gateway.model_config.schemas import WS_ASR

PATH = "/api/v3/speech-to-text/realtime"
#: 上游写死的识别模型
MODEL = "seed-asr-realtime-2.0"
#: 上游接受的上传采样率（官方本地文件示例列出的）
SAMPLE_RATES = frozenset({8000, 16000, 22050, 24000, 32000, 44100, 48000})
#: 每包音频 100 毫秒（上游建议 20–100 毫秒一包）
CHUNK_MS = 100
#: 按音频时钟发包时一段录音要等满它的全长：再长的录音不走这条渠道
MAX_REALTIME_SECONDS = 15 * 60
#: 连发模式下归一化输出的封顶：一小时的 16 kHz 单声道 PCM 约 115 MB，不再往上放
MAX_FAST_SECONDS = 3600
#: 等上游确认建会话 / 音频发完后等它结束会话的上限（与官方示例一致）
CREATE_TIMEOUT = 30.0
FINISH_TIMEOUT = 60.0
#: 连发模式下按「上游至少四倍于实时」给处理时间
_FAST_SPEED = 4
#: 整个会话的预算在建会话、发包、收尾三段之外再留的余量（秒）
_BUDGET_MARGIN = 10.0
_SEND_MODES = ("realtime", "fast")
_COMPLETED = "conversation.item.input_audio_transcription.completed"
_PARTIAL = "conversation.item.input_audio_transcription.partial"


@dataclass
class _Session:
    """一次会话里收到的、拼转写要用的事实。"""

    created: asyncio.Event = field(default_factory=asyncio.Event)
    #: item_id → 这一句在录音里的起止位置（毫秒）
    starts: dict[str, int] = field(default_factory=dict)
    stops: dict[str, int] = field(default_factory=dict)
    #: 每句的定稿文字，按上游给的顺序
    finals: list[tuple[str, str, list[Any]]] = field(default_factory=list)
    #: 上游回报的已处理音频时长（毫秒）；None = 还没有任何事件带 usage
    processed_ms: int | None = None
    closed: bool = False


def _ms(value: Any) -> int | None:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _words(words: list[Any]) -> tuple[Word, ...]:
    stamps = []
    for word in words:
        if not isinstance(word, dict):
            continue
        start, end = _ms(word.get("start_ms")), _ms(word.get("end_ms"))
        if start is None or end is None:
            continue
        stamps.append(Word(text=_text(word.get("text")), start_ms=start, end_ms=end))
    return tuple(stamps)


def _event_error(event: dict[str, Any], adapter: ASRVolcengineAdapter, *, what: str) -> AdapterError:
    error = event.get("error") if isinstance(event.get("error"), dict) else {}
    kind = _text(error.get("type"))
    # 这条 WS 没有 HTTP 状态可看：上游把限流 / 临时故障放在事件里时与 200 body 同一份口径（base.transient_error_code）
    return AdapterError(f"{what} {error.get('code') or kind or '未知错误'}：{adapter._excerpt(str(error.get('message', '')))}", retryable=transient_error_code(error.get("code"), kind))


def _budget(seconds: float, realtime: bool) -> float:
    """整个会话的时间预算：建会话 + 收尾 + 音频时长（连发模式按上游至少四倍于实时）+ 余量。"""
    return CREATE_TIMEOUT + FINISH_TIMEOUT + _BUDGET_MARGIN + (seconds if realtime else seconds / _FAST_SPEED)


class ASRVolcengineAdapter(Adapter):
    @property
    def endpoint(self) -> str:
        """探活审计里记的地址。端点不带 scheme 时拼不出 ws 地址——读属性不抛，照原样给；真正要连接时才报配置错误。"""
        try:
            return self._realtime_url()
        except AdapterError:
            return self.base_url

    def _realtime_url(self) -> str:
        # 管理员可能照文档把带路径的完整地址填进来：主机与路径分开升 scheme，路径不重复
        root = self.base_url.strip().rstrip("/")
        return ws_url(root[: -len(PATH)] if root.endswith(PATH) else root, PATH)

    async def transcribe(self, audio: AudioInput) -> Transcript:
        if not audio.data:
            raise AdapterError("这条渠道只支持上传音频字节（本地文件），不支持 URL。")
        send_mode = self.params.get("send_mode") or _SEND_MODES[0]
        if send_mode not in _SEND_MODES:
            raise AdapterError(f"语音识别的 send_mode 只能是 {' 或 '.join(_SEND_MODES)}。")
        # 归一化的输出封顶在 MAX_FAST_SECONDS：到了封顶值的录音原样比它长，下面的时长校验照样拦得住
        wav = audio.data if _uploadable(audio.data) else await media.to_pcm16_wav(audio.data, max_seconds=MAX_FAST_SECONDS)
        payload = media.pcm16_mono(wav)
        if payload is None or not payload[0]:
            raise AdapterError("音频无法解码成 PCM WAV（文件可能已损坏，或里面没有声音）。")
        pcm, rate = payload
        sent_ms = len(pcm) * 1000 // (rate * 2)
        cap = MAX_REALTIME_SECONDS if send_mode == "realtime" else MAX_FAST_SECONDS
        if sent_ms >= cap * 1000:
            raise AdapterError(
                f"音频 {sent_ms / 1000:.0f} 秒，超过这条渠道在当前发包节奏下的上限（{cap // 60} 分钟）：超长录音请先切段，或换一条识别绑定。",
                status_code=413,
                retryable=True,
            )
        state = await self._recognise(pcm, rate, realtime=send_mode == "realtime")
        return self._transcript(state, sent_ms)

    def _session_config(self, rate: int) -> dict[str, Any]:
        """``session.create`` 的会话配置，嵌套照官方示例：``transcription`` 与 ``turn_detection`` 都在 ``session.audio.input`` 下面。"""
        return {
            "session": {
                "id": str(uuid.uuid4()),
                "type": "transcription",
                "audio": {
                    "input": {
                        "format": {"type": "pcm", "rate": rate},
                        "transcription": {"model": MODEL, "delay": self.params.get("delay") or "high"},
                        "turn_detection": {"type": "server_vad", "silence_duration_ms": int(self.params.get("silence_duration_ms") or 800)},
                    },
                },
            },
            "extension": {"request": {"enable_itn": True, "enable_punc": True, "show_words_timestamps": bool(self.params.get("show_words_timestamps"))}},
        }

    async def _recognise(self, pcm: bytes, rate: int, *, realtime: bool) -> _Session:
        budget = _budget(len(pcm) / (rate * 2), realtime)
        url = self._realtime_url()  # 端点配置不合法在这里就抛，不进下面的异常归一
        state = _Session()
        closing = asyncio.Event()
        try:
            async with asyncio.timeout(budget):
                try:
                    async with connect(url, {"X-Api-Key": self.api_key}) as socket:
                        listener = asyncio.create_task(self._listen(socket, state, closing))
                        try:
                            await self._feed(socket, pcm, rate, state, closing, listener, realtime=realtime)
                            try:
                                # 音频发完不代表识别完成：尾句结果与 session.closed 还在路上
                                await asyncio.wait_for(listener, FINISH_TIMEOUT)
                            except TimeoutError as exc:
                                raise AdapterError(f"音频发完后 {FINISH_TIMEOUT:g} 秒内上游没有结束会话。", status_code=504, retryable=True) from exc
                        finally:
                            listener.cancel()
                            await asyncio.gather(listener, return_exceptions=True)
                except AdapterError:
                    raise
                except Exception as exc:
                    raise ws_failure(exc, "语音识别", self._excerpt) from exc
        except AdapterError:
            raise
        except TimeoutError as exc:
            # 库自己的超时在上面已经归一过：走到这里的只有整个会话的预算超时
            raise AdapterError(f"语音识别的 WebSocket 会话超时（{budget:.0f} 秒内没有结束）。", status_code=504, retryable=True) from exc
        if not state.closed:
            raise AdapterError("语音识别的会话在没有等到 session.closed 的情况下结束了：转写不完整。", status_code=502, retryable=True)
        return state

    async def _feed(self, socket, pcm: bytes, rate: int, state: _Session, closing: asyncio.Event, listener: asyncio.Task, *, realtime: bool) -> None:
        await _push(socket, {"type": "session.create", **self._session_config(rate)})
        confirmed = asyncio.create_task(state.created.wait())
        try:
            done, _ = await asyncio.wait({confirmed, listener}, timeout=CREATE_TIMEOUT, return_when=asyncio.FIRST_COMPLETED)
            if listener in done:
                await self._ended_early(listener, "还没开始发音频")
            if confirmed not in done:
                raise AdapterError(f"等了 {CREATE_TIMEOUT:g} 秒没等到上游确认建会话（session.created）。", status_code=504, retryable=True)
        finally:
            confirmed.cancel()
        chunk = rate * CHUNK_MS // 1000 * 2
        bytes_per_second = rate * 2
        started = time.monotonic()
        for offset in range(0, len(pcm), chunk):
            if realtime:
                # 按音频时钟发包：这一包在录音里的位置到了才发，网络耗时不会累积成额外停顿
                await asyncio.sleep(max(0.0, started + offset / bytes_per_second - time.monotonic()))
            if listener.done():
                # 接收侧已经结束：等音频时钟的这段时间里上游多半回了 error，剩下的包再发也没用
                await self._ended_early(listener, "音频还没发完")
            await _push(socket, {"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm[offset : offset + chunk]).decode("ascii")})
        if realtime:
            # 最后一包的时长走完再请上游收尾，尾句才判得完
            await asyncio.sleep(max(0.0, started + len(pcm) / bytes_per_second - time.monotonic()))
        closing.set()
        await _push(socket, {"type": "session.close"})

    @staticmethod
    async def _ended_early(listener: asyncio.Task, when: str) -> None:
        """接收侧先结束了：失败就抛它的错；它正常返回只可能是上游提前发了 ``session.closed``。"""
        await listener
        raise AdapterError(f"上游在{when}就结束了会话：转写不完整。", status_code=502, retryable=True)

    async def _listen(self, socket, state: _Session, closing: asyncio.Event) -> None:
        async for message in frames(socket, what="语音识别"):
            event = json_object(message)
            if event is None:
                # 上游这一路只发 JSON 文本事件：二进制帧、解析不了的帧都不能当没看见
                raise AdapterError("语音识别的 WebSocket 会话里出现了认不出的帧。", status_code=502, retryable=True)
            kind = event.get("type")
            item_id = event.get("item_id")
            key = item_id if isinstance(item_id, str) else ""
            if kind == "session.created":
                state.created.set()
            elif kind == "input_audio_buffer.speech_started" and _ms(event.get("audio_start_ms")) is not None:
                state.starts[key] = _ms(event["audio_start_ms"]) or 0
            elif kind == "input_audio_buffer.speech_stopped" and _ms(event.get("audio_end_ms")) is not None:
                state.stops[key] = _ms(event["audio_end_ms"]) or 0
            elif kind in (_COMPLETED, _PARTIAL):
                usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
                processed = _ms(usage.get("audio_duration_ms"))
                if processed is not None:
                    state.processed_ms = max(state.processed_ms or 0, processed)
                if kind == _COMPLETED:
                    words = event.get("words") if isinstance(event.get("words"), list) else []
                    state.finals.append((key, _text(event.get("transcript")), words))
            elif kind == "error":
                # 本次请求被上游拒绝。会话还能继续，但被拒的那一包音频就丢了——不带着缺口交转写
                raise _event_error(event, self, what="语音识别返回错误")
            elif kind == "session.failed":
                raise _event_error(event, self, what="语音识别会话失败")
            elif kind == "session.closed":
                if not closing.is_set():
                    raise AdapterError("还没发结束请求上游就关闭了会话：转写不完整。", status_code=502, retryable=True)
                state.closed = True
                return
        raise AdapterError("语音识别的 WebSocket 连接在 session.closed 之前就结束了：转写不完整。", status_code=502, retryable=True)

    def _transcript(self, state: _Session, sent_ms: int) -> Transcript:
        heard = [(item_id, text, words) for item_id, text, words in state.finals if text]
        if not heard:
            # 信封是完整的（收到了 session.closed），只是没有识别出东西。静音照样计费：上游报了已处理时长就按它记账
            raise EmptyResult("没有识别出任何内容。", duration_ms=state.processed_ms if state.processed_ms is not None else sent_ms)
        want_words = bool(self.params.get("show_words_timestamps"))
        utterances: list[Utterance] = []
        cursor = 0
        for item_id, text, words in heard:
            start, end = state.starts.get(item_id), state.stops.get(item_id)
            stamps = _words(words) if want_words else ()
            if stamps:
                # 上游没给句的边界时才退到字词时间戳：字级戳没有实测过，有句级边界（VAD）就以它为准
                start = stamps[0].start_ms if start is None else start
                end = stamps[-1].end_ms if end is None else end
            start = cursor if start is None else start
            end = max(start, end) if end is not None else start
            cursor = end
            utterances.append(Utterance(text=text, start_ms=start, end_ms=end, words=stamps))
        return Transcript(text="\n".join(utterance.text for utterance in utterances), utterances=tuple(utterances), duration_ms=state.processed_ms if state.processed_ms is not None else sent_ms)


def _uploadable(data: bytes) -> bool:
    pcm = media.pcm16_mono(data)
    return pcm is not None and pcm[1] in SAMPLE_RATES


async def _push(socket, event: dict[str, Any]) -> None:
    """每条上行事件带自己的 ``event_id``，上游的报错能关联回来。"""
    await socket.send(json.dumps({**event, "event_id": "evt_" + uuid.uuid4().hex}, ensure_ascii=False))


register(WS_ASR, "volcengine", ASRVolcengineAdapter)
