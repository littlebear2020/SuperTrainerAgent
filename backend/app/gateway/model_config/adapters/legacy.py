"""既有实现的 adapter：不写新协议代码，只把已经在跑的搜索 / 抓取 / 合成接到分发段上。

- DuckDuckGo 搜索、Jina / InfoQuest 抓取：直接调用 ``deerflow.community`` 里现成的工具对象，行为与
  输出形态同 yaml 时代一模一样（``tools:`` 段配的就是它们）。这些实现自己读宿主 env 里的 key
  （``JINA_API_KEY`` / ``INFOQUEST_API_KEY``）——绑定上的凭据只用来判断「这条绑定算不算配好了」，
  不传给它们（既有的工具不收这个参数，本期不改 ``deerflow/community``）。
- 火山 openspeech TTS：与静态目录音色同一个客户端，只是用绑定自己的凭据、报绑定自己的音色——
  目录外的 speaker 也能以渠道音色的身份上架。客户端抛的是它自己的异常（``DoubaoTTSHTTPError`` /
  ``RuntimeError`` / 传输层错误），这里翻成 ``AdapterError``，重试口径与原豆包路径的
  ``_is_retryable_doubao_error`` 一致——不翻的话 ``tts_bridge`` 的重试环兜不住它（音色属于渠道，
  这条路径只有这一处重试）。

既有工具把异常吞掉、回一个「错误形态」的输出（DuckDuckGo 回 ``{"error": …}``，Reader 回 ``Error: …``）。
这里把它们翻成 ``AdapterError(retryable=True)``：既然分不清是网络、限流还是别的，就交给下一条绑定；
DuckDuckGo 的「No results found」是空结果（``EmptyResult``）：照样换下一条绑定，但不记成上游故障。
adapter 只抛 ``AdapterError``：包裹的客户端冒出来的别的异常也在这里归一，不让它以原始形态穿出分发层。
"""

from __future__ import annotations

import asyncio
import importlib
import json
from typing import Any

import httpx

from app.gateway.model_config.adapters.base import Adapter, AdapterError, EmptyResult, FetchResult, SearchItem, SearchResult, Speech, retryable_status
from app.gateway.model_config.adapters.registry import register
from app.gateway.model_config.schemas import DDG_SEARCH, OPENSPEECH_TTS, READER_FETCH

_EXCERPT = 200
_TIMEOUTS = (httpx.TimeoutException, asyncio.TimeoutError)
#: DuckDuckGo 工具在「确实没有结果」时回的那一句（``ddg_search/tools.py``）
_NO_RESULTS = "No results found"


def _existing_tool(module: str, name: str) -> Any:
    """用到时才 import：这些模块有的很重，不该跟着名册时钟的导入一起被拉起来。"""
    return getattr(importlib.import_module(module), name)


async def _invoke(module: str, name: str, payload: dict[str, Any]) -> Any:
    """调既有工具。它没吞干净的异常（解析异常页面、宿主配置没初始化、延迟 import 失败）也翻成可降级的
    ``AdapterError``：分发层只认它，否则这一条绑定不记账、不降级，原始异常直接穿出。"""
    try:
        return await _existing_tool(module, name).ainvoke(payload)
    except AdapterError:
        raise
    except Exception as exc:
        raise AdapterError(f"既有工具调用失败：{type(exc).__name__}: {str(exc)[:_EXCERPT]}", status_code=502, retryable=True) from exc


class DuckDuckGoSearchAdapter(Adapter):
    credential_required = False

    async def search(self, query: str, *, max_results: int = 5) -> SearchResult:
        raw = await _invoke("deerflow.community.ddg_search.tools", "web_search_tool", {"query": query, "max_results": max_results})
        try:
            payload = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError as exc:
            raise AdapterError(f"搜索返回了无法解析的内容：{str(raw)[:_EXCERPT]}", status_code=502, retryable=True) from exc
        if not isinstance(payload, dict):
            raise AdapterError(f"搜索返回了无法识别的内容：{str(raw)[:_EXCERPT]}", status_code=502, retryable=True)
        error = payload.get("error")
        if error and str(error).strip() == _NO_RESULTS:
            # 既有工具的正常空结果形态。它把网络失败也吞成同一句话、分不开，所以照样交给下一条绑定；
            # 但这是「调通了、没有内容」，不是上游故障——试过的绑定都空时，工具回的是「没有结果」而不是「服务不可用」
            raise EmptyResult("没有找到任何结果。")
        if error:
            raise AdapterError(f"搜索失败：{str(error)[:_EXCERPT]}", status_code=502, retryable=True)
        return SearchResult(query=query, items=tuple(SearchItem(title=str(item.get("title", "")), url=str(item.get("url", "")), content=str(item.get("content", ""))) for item in payload.get("results") or [] if isinstance(item, dict)))


class _ReaderFetchAdapter(Adapter):
    MODULE = ""

    async def fetch(self, url: str) -> FetchResult:
        raw = await _invoke(self.MODULE, "web_fetch_tool", {"url": url})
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
        from app.gateway.voice_twin._retry import TRANSPORT_TTS_ERRORS
        from app.gateway.voice_twin.doubao_tts_client import DoubaoTTSClient, DoubaoTTSHTTPError

        try:
            audio, words = await DoubaoTTSClient(access_key=self.api_key).synthesize_sse_with_timestamps(speaker=self.upstream_model, text=text, output_format=output_format, speed_ratio=speed, section_id=section_id, emotion=emotion)
        except DoubaoTTSHTTPError as exc:
            # 与原豆包路径同一个口径：429 / 5xx 值得再试，其余 4xx（鉴权 / 配置）不试
            raise AdapterError(self._excerpt(str(exc)), status_code=exc.status_code, retryable=retryable_status(exc.status_code)) from exc
        except TRANSPORT_TTS_ERRORS as exc:
            timed_out = isinstance(exc, _TIMEOUTS)
            raise AdapterError(f"连接{'超时' if timed_out else '中断'}：{type(exc).__name__}", status_code=504 if timed_out else 502, retryable=True) from exc
        except RuntimeError as exc:
            # 上游在 SSE 里报的错（会话失败 / 错误码 / 没有音频）：原路径同样不重试
            raise AdapterError(self._excerpt(str(exc))) from exc
        except Exception as exc:
            # 客户端的别的失败（解码不了的音频片段之类）：分不清是不是偶发，按「值得再试」处理，但不以原始形态穿出
            raise AdapterError(f"语音合成失败：{type(exc).__name__}: {self._excerpt(str(exc))}", status_code=502, retryable=True) from exc
        return Speech(audio=audio, audio_format=output_format, words=tuple(words))


register(DDG_SEARCH, "ddg", DuckDuckGoSearchAdapter)
register(READER_FETCH, "jina", JinaFetchAdapter)
register(READER_FETCH, "infoquest", InfoQuestFetchAdapter)
register(OPENSPEECH_TTS, "volcengine", VolcengineTTSAdapter)
