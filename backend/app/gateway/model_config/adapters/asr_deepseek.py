"""DeepSeek 语音识别（``POST /v1/tools/asr``，multipart，Bearer）：整段一次上传，按音频时长计费，只回整段文字。

绑定：``upstream_model`` 只是显示标签（没有模型档位），不进请求；没有语种参数（上游自动识别）。
**不返回时间戳**：没有分句与字级信息，``Transcript`` 只有 ``text`` 与时长。

上游只收 16 位 PCM WAV（采样率 8000–48000）或 Ogg Opus。工作区里的录音常见 mp3 / m4a / 视频，这里先在网关里
归一成 16 kHz 单声道 PCM WAV 再上传；本来就是合规 WAV 的原样上传（不重新编码，免得掉质量）。
单段最长 120 秒、最大 8 MiB：超了是这条渠道的上限而不是请求不合法，按「值得换下一条绑定」抛出。
静音 / 无语音时上游的行为文档没写：返回空文字时按 ``EmptyResult``（探活算调通，分发换下一条绑定）。
"""

from __future__ import annotations

from typing import Any

from app.gateway.model_config.adapters import media
from app.gateway.model_config.adapters.base import AdapterError, AudioInput, EmptyResult, Transcript
from app.gateway.model_config.adapters.deepseek_base import DeepSeekToolsAdapter
from app.gateway.model_config.adapters.registry import register
from app.gateway.model_config.schemas import MULTIPART_ASR

PATH = "/v1/tools/asr"
MAX_SECONDS = 120
MAX_BYTES = 8 * 1024 * 1024
#: 文档列出的采样率；不在这张表里的 WAV 也先归一
_SAMPLE_RATES = frozenset({8000, 16000, 22050, 24000, 32000, 44100, 48000})
#: 错误码里带这些字的是临时故障
_TRANSIENT_CODES = ("timeout", "server_error", "unavailable", "temporar")


def _uploadable(data: bytes) -> bool:
    facts = media.wav_facts(data)
    return facts is not None and facts.audio_format == 1 and facts.bits == 16 and facts.sample_rate in _SAMPLE_RATES and facts.data_bytes > 0


class AsrDeepSeekAdapter(DeepSeekToolsAdapter):
    #: 上游要求 10 分钟内传完
    timeout_seconds = 300.0

    def _headers(self) -> dict[str, str]:
        # multipart 的 Content-Type（含 boundary）由 httpx 写，这里不能带
        return {"Authorization": f"Bearer {self.api_key}"}

    @property
    def endpoint(self) -> str:
        return self.root + PATH

    async def transcribe(self, audio: AudioInput) -> Transcript:
        if not audio.data:
            raise AdapterError("这条渠道只支持上传音频字节（本地文件），不支持 URL。")
        # 归一化的输出封顶在 media.MAX_SECONDS：超长录音不会把整段 PCM 灌进内存，下面的时长校验照样拦得住
        wav = audio.data if _uploadable(audio.data) else await media.to_pcm16_wav(audio.data)
        self._check_limits(wav)
        response = await self._request("POST", self.root + PATH, headers=self._headers(), files={"file": ("audio.wav", wav, "audio/wav")})
        # 计费按音频时长：信封里的时长缺了或不可用时，用送出去这段音频自己的时长（上传前量过，不是猜的）
        return self._parse(self._json(response), sent_ms=media.wav_duration_ms(wav))

    def _check_limits(self, wav: bytes) -> None:
        duration_ms = media.wav_duration_ms(wav)
        if duration_ms is None:
            raise AdapterError("音频无法解码成 PCM WAV（文件可能已损坏）。")
        if duration_ms > MAX_SECONDS * 1000:
            raise AdapterError(f"音频 {duration_ms / 1000:.0f} 秒，超过这条渠道的上限（{MAX_SECONDS} 秒）：超长录音请先切段再识别。", status_code=413, retryable=True)
        if len(wav) > MAX_BYTES:
            raise AdapterError(f"音频 {len(wav) / 1024 / 1024:.1f}MB，超过这条渠道的上限（{MAX_BYTES // 1024 // 1024}MB）：请压缩后重试。", status_code=413, retryable=True)

    def _parse(self, payload: Any, *, sent_ms: int | None = None) -> Transcript:
        if not isinstance(payload, dict):
            raise AdapterError("语音识别的响应不是 JSON 对象。", status_code=502, retryable=True)
        error = payload.get("error")
        if isinstance(error, dict):
            raise self._error_object("语音识别", error, transient=_TRANSIENT_CODES)
        if "text" not in payload:
            raise AdapterError("语音识别的响应里没有转写结果（响应结构与文档不符）。", status_code=502, retryable=True)
        billed = _duration(payload.get("duration_ms"))
        duration_ms = billed if billed is not None else sent_ms
        text = str(payload["text"] or "").strip()
        if not text:
            # 信封是完整的，只是这一段没有识别出东西。静音照样计费：时长带出去，账本按它估花费
            raise EmptyResult("没有识别出任何内容。", duration_ms=duration_ms)
        return Transcript(text=text, utterances=(), duration_ms=duration_ms)


def _duration(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


register(MULTIPART_ASR, "deepseek", AsrDeepSeekAdapter)
