"""360 语音合成（``POST /v1/audio/stream_speech``，Bearer，SSE）：每条事件带一段 base64 音频与字级时间戳。

绑定：``upstream_model`` = 音色 id（如 ``zh_female_vv_uranus_bigtts``）；合成模型是参数 ``model``
（留空用 ``volcengine/seed-tts-2.0``）。语速：调用方给什么就传什么 ``speed_ratio``，只有 1.0（或没给）时不下发——
文档的请求示例里没有这个字段，默认路径上只发文档写明的参数；0.0 这样的坏值不在这里悄悄吞掉，原样交给上游
报参数错误。绑定自己的 ``speed_ratio`` 是音色的展示属性，不参与合成（任务语速才是生效的那个）。
"""

from __future__ import annotations

import base64
import json
from typing import Any

from app.gateway.model_config.adapters.base import Adapter, AdapterError, Speech
from app.gateway.model_config.adapters.registry import register
from app.gateway.model_config.schemas import SSE_TTS

_PATH = "/audio/stream_speech"
DEFAULT_MODEL = "volcengine/seed-tts-2.0"
SAMPLE_RATE = 24000
#: 成功码（去空白后）：缺失 / 空串 / 0；火山 V3 流末尾的 SessionFinish 是 20000000，被透传进来也是成功
_SUCCESS_CODES = (None, "", "0", "20000000")


class TTS360Adapter(Adapter):
    timeout_seconds = 120.0

    @property
    def endpoint(self) -> str:
        return self.base_url + _PATH

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    async def synthesize(self, text: str, *, speed: float = 1.0, output_format: str = "mp3", section_id: str | None = None, emotion: str | None = None) -> Speech:
        audio_params: dict[str, Any] = {"format": output_format, "sample_rate": SAMPLE_RATE, "enable_timestamp": True}
        req_params: dict[str, Any] = {"text": text, "speaker": self.upstream_model, "audio_params": audio_params, "additions": json.dumps({"disable_markdown_filter": True})}
        if speed is not None and speed != 1.0:
            req_params["speed_ratio"] = speed
        body = {"model": self.params.get("model") or DEFAULT_MODEL, "response_format": output_format, "extra_body": {"user": {"uid": "deerflow"}, "req_params": req_params}}

        chunks: list[bytes] = []
        words: list[dict[str, Any]] = []

        async def on_event(event: dict[str, Any]) -> None:
            # 与豆包客户端同一套归一化：360 网关会把成功的 code 下发成数字 0、字符串 "0" 或空串，按数字严格比较
            # 会让整条绑定恒定不可用（成功事件被当成错误）
            code = event.get("code")
            if (None if code is None else str(code).strip()) not in _SUCCESS_CODES:
                raise AdapterError(f"语音合成返回错误 {code}：{self._excerpt(str(event.get('message', '')))}")
            data = event.get("data")
            if isinstance(data, str) and data:
                try:
                    # 先去掉空白（有的上游把 base64 折行），再严格校验：标准解码器会静默丢掉杂字符，
                    # 被污染的片段会解成乱码拼进音频
                    chunks.append(base64.b64decode("".join(data.split()), validate=True))
                except ValueError as exc:  # binascii.Error 是它的子类
                    raise AdapterError("语音合成返回的音频片段不是合法 base64。", status_code=502, retryable=True) from exc
            sentence = event.get("sentence")
            for word in (sentence.get("words") or []) if isinstance(sentence, dict) else []:
                if isinstance(word, dict) and word.get("word"):
                    words.append({"word": str(word["word"]), "startTime": _seconds(word.get("startTime")), "endTime": _seconds(word.get("endTime")), "confidence": word.get("confidence")})

        await self._stream_sse(self.base_url + _PATH, headers=self._headers(), json_body=body, on_event=on_event, timeout=self.timeout_seconds)
        if not chunks:
            raise AdapterError("语音合成没有返回音频。", status_code=502, retryable=True)
        return Speech(audio=b"".join(chunks), audio_format=output_format, words=tuple(words))


def _seconds(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


register(SSE_TTS, "qihu", TTS360Adapter)
