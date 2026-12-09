"""360 语音识别（``POST /v1/audios/generations``，Bearer）：一句话识别，回分句与字级时间戳。

绑定：``upstream_model`` = 识别模型（如 ``volcengine/asr-turbo``）。

音频输入：官方文档只写了 ``extra_body.audio.url``（上游自己去下载）。本地文件走 ``data:`` URL（base64）
——这一形态**文档没有写、待实测**；上游不认时会原样报错，工具把报错交给调用方，不静默成空结果。
``extra_data`` 是一段 JSON 字符串，转写与时间戳都在里面；时间是毫秒。
"""

from __future__ import annotations

import json
import math
from typing import Any

from app.gateway.model_config.adapters.base import Adapter, AdapterError, AudioInput, EmptyResult, Transcript, Utterance, Word, data_url
from app.gateway.model_config.adapters.registry import register
from app.gateway.model_config.schemas import JSON_ASR

_PATH = "/audios/generations"


def _int(value: Any, default: int = 0) -> int:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        # NaN / Infinity 不是整数：``int()`` 会抛 ValueError / OverflowError，不能让上游 200 里的一个坏数字把整条能力带倒
        return default
    return int(number)


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _extra_data(raw: Any) -> dict[str, Any]:
    """``extra_data`` 按文档是 JSON 字符串；万一上游直接给了对象也认。"""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


class ASR360Adapter(Adapter):
    timeout_seconds = 120.0

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    @property
    def endpoint(self) -> str:
        return self.base_url + _PATH

    async def transcribe(self, audio: AudioInput) -> Transcript:
        body = {
            "model": self.upstream_model,
            # ``request.model_name`` 照 360 官方 OpenAPI「字节语音识别」示例原样带（360 的文档，不是智谱的接口）；
            # 文档没说它的作用、是否必填，待实测
            "extra_body": {"user": {"uid": "deerflow"}, "audio": {"url": audio.url or data_url(audio)}, "request": {"model_name": "bigmodel"}},
        }
        response = await self._request("POST", self.base_url + _PATH, headers=self._headers(), json=body)
        return self._parse(self._json(response))

    def _parse(self, payload: Any) -> Transcript:
        if not isinstance(payload, dict):
            raise AdapterError("语音识别的响应不是 JSON 对象。", status_code=502, retryable=True)
        error = payload.get("error")
        if isinstance(error, dict):
            raise AdapterError(f"语音识别返回错误 {error.get('code', '')}：{self._excerpt(str(error.get('message', '')))}")
        data = payload.get("data")
        extra = _extra_data(data.get("extra_data") if isinstance(data, dict) else None)
        result = extra.get("result") if isinstance(extra.get("result"), dict) else {}
        text = str(result.get("text") or "")
        utterances = tuple(_utterance(item) for item in result.get("utterances") or [] if isinstance(item, dict))
        audio_info = extra.get("audio_info") if isinstance(extra.get("audio_info"), dict) else {}
        if not text and not utterances:
            if not isinstance(data, dict) or not extra:
                raise AdapterError("语音识别的响应里没有转写结果（响应结构与文档不符）。", status_code=502, retryable=True)
            # 信封是完整的（data 与 extra_data 都解析出来了），只是没识别到东西。静音照样计费：信封里带时长就按它记账
            raise EmptyResult("没有识别出任何内容。", duration_ms=_int(audio_info.get("duration")) or None)
        duration = audio_info.get("duration")
        return Transcript(text=text, utterances=utterances, duration_ms=_int(duration, 0) or None)


def _utterance(item: dict[str, Any]) -> Utterance:
    return Utterance(
        text=str(item.get("text") or ""),
        start_ms=_int(item.get("start_time")),
        end_ms=_int(item.get("end_time")),
        words=tuple(Word(text=str(word.get("text") or ""), start_ms=_int(word.get("start_time")), end_ms=_int(word.get("end_time")), confidence=_float(word.get("confidence"))) for word in item.get("words") or [] if isinstance(word, dict)),
    )


register(JSON_ASR, "qihu", ASR360Adapter)
