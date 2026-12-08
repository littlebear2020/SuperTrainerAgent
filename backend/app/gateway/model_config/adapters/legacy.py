"""既有实现的 adapter：不写新协议代码，只把已经在跑的搜索 / 抓取 / 合成接到分发段上。

- DuckDuckGo 搜索、Jina / InfoQuest 抓取：直接调用 ``deerflow.community`` 里现成的工具对象，行为与
  输出形态同 yaml 时代一模一样（``tools:`` 段配的就是它们）。这些实现自己读宿主 env 里的 key
  （``JINA_API_KEY`` / ``INFOQUEST_API_KEY``）——绑定上的凭据只用来判断「这条绑定算不算配好了」，
  不传给它们（既有的工具不收这个参数，本期不改 ``deerflow/community``）。
- 火山 openspeech TTS：与静态目录音色同一个客户端，只是用绑定自己的凭据、报绑定自己的音色——
  目录外的 speaker 也能以渠道音色的身份上架。

既有工具把异常吞掉、回一个「错误形态」的输出（DuckDuckGo 回 ``{"error": …}``，Reader 回 ``Error: …``）。
这里把它们翻成 ``AdapterError(retryable=True)``：既然分不清是网络、限流还是别的，就交给下一条绑定。
"""

from __future__ import annotations

import importlib
import json
from typing import Any

from app.gateway.model_config.adapters.base import Adapter, AdapterError, FetchResult, SearchItem, SearchResult, Speech
from app.gateway.model_config.adapters.registry import register
from app.gateway.model_config.schemas import DDG_SEARCH, OPENSPEECH_TTS, READER_FETCH

_EXCERPT = 200


def _existing_tool(module: str, name: str) -> Any:
    """用到时才 import：这些模块有的很重，不该跟着名册时钟的导入一起被拉起来。"""
    return getattr(importlib.import_module(module), name)


class DuckDuckGoSearchAdapter(Adapter):
    credential_required = False

    async def search(self, query: str, *, max_results: int = 5) -> SearchResult:
        raw = await _existing_tool("deerflow.community.ddg_search.tools", "web_search_tool").ainvoke({"query": query, "max_results": max_results})
        try:
            payload = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError as exc:
            raise AdapterError(f"搜索返回了无法解析的内容：{str(raw)[:_EXCERPT]}", status_code=502, retryable=True) from exc
        if not isinstance(payload, dict):
            raise AdapterError(f"搜索返回了无法识别的内容：{str(raw)[:_EXCERPT]}", status_code=502, retryable=True)
        if payload.get("error"):
            # 它把网络失败与「确实没有结果」都回成同一句话：分不开，一律交给下一条绑定
            raise AdapterError(f"搜索失败：{str(payload['error'])[:_EXCERPT]}", status_code=502, retryable=True)
        return SearchResult(query=query, items=tuple(SearchItem(title=str(item.get("title", "")), url=str(item.get("url", "")), content=str(item.get("content", ""))) for item in payload.get("results") or [] if isinstance(item, dict)))


class _ReaderFetchAdapter(Adapter):
    MODULE = ""

    async def fetch(self, url: str) -> FetchResult:
        raw = await _existing_tool(self.MODULE, "web_fetch_tool").ainvoke({"url": url})
        # 与既有 Reader 工具同一个判定：失败输出是「Error: …」这一行；正文以 Error 开头（技术文档常见）不算
        if not isinstance(raw, str) or not raw.strip() or raw.startswith("Error:"):
            detail = raw if isinstance(raw, str) else repr(raw)
            raise AdapterError(f"抓取失败：{detail[:_EXCERPT]}", status_code=502, retryable=True)
        return FetchResult(text=raw, pages=1)


class JinaFetchAdapter(_ReaderFetchAdapter):
    #: 没有 key 也能用（匿名、限流更严）：既有行为
    MODULE = "deerflow.community.jina_ai.tools"
    credential_required = False


class InfoQuestFetchAdapter(_ReaderFetchAdapter):
    MODULE = "deerflow.community.infoquest.tools"


class VolcengineTTSAdapter(Adapter):
    #: 火山的客户端自己会写 external_api_calls（provider=doubao_tts，与静态目录音色同一本账）
    self_records_ledger = True

    async def synthesize(self, text: str, *, speed: float = 1.0, output_format: str = "mp3", section_id: str | None = None, emotion: str | None = None) -> Speech:
        from app.gateway.voice_twin.doubao_tts_client import DoubaoTTSClient

        audio, words = await DoubaoTTSClient(access_key=self.api_key).synthesize_sse_with_timestamps(speaker=self.upstream_model, text=text, output_format=output_format, speed_ratio=speed, section_id=section_id, emotion=emotion)
        return Speech(audio=audio, audio_format=output_format, words=tuple(words))


register(DDG_SEARCH, "ddg", DuckDuckGoSearchAdapter)
register(READER_FETCH, "jina", JinaFetchAdapter)
register(READER_FETCH, "infoquest", InfoQuestFetchAdapter)
register(OPENSPEECH_TTS, "volcengine", VolcengineTTSAdapter)
