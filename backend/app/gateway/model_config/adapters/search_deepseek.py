"""DeepSeek 网页搜索（``POST /v1/tools/search``，Bearer）：按次计费，回「标题 / 链接 / 摘要」的列表。

绑定：``upstream_model`` 只是显示标签（这项工具没有模型档位），不进请求。条目的 ``content`` 给 ``summary``
（给模型读的长摘要），没有再退 ``snippet``；绑定参数 ``need_content`` 打开时才要页面正文（默认上游不返回）。
没有链接的条目丢掉——搜索结果的价值就在链接。
"""

from __future__ import annotations

from typing import Any

from app.gateway.model_config.adapters.base import AdapterError, SearchItem, SearchResult
from app.gateway.model_config.adapters.deepseek_base import DeepSeekToolsAdapter
from app.gateway.model_config.adapters.registry import register
from app.gateway.model_config.schemas import JSON_SEARCH

PATH = "/v1/tools/search"
#: 查询词的字符上限（上游硬限制）
MAX_QUERY_CHARS = 128
#: ``count`` 的合法区间（上游默认 10）
COUNT_RANGE = (1, 50)
#: 错误码里带这些字的是临时故障（如 ``gateway_timeout_error``），与抓取 / 文档识别 / 语音识别同一份口径
_TRANSIENT_CODES = ("timeout", "server_error", "unavailable")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


class SearchDeepSeekAdapter(DeepSeekToolsAdapter):
    timeout_seconds = 20.0

    @property
    def endpoint(self) -> str:
        return self.root + PATH

    async def search(self, query: str, *, max_results: int = 5) -> SearchResult:
        if not query.strip():
            # 请求本身不合法：换一条绑定也不会好
            raise AdapterError("搜索词不能为空。")
        if len(query) > MAX_QUERY_CHARS:
            # 超了这条渠道的上限：别的搜索渠道上限不同（甚至没有），值得换下一条绑定——不拦着整个搜索
            raise AdapterError(f"搜索词超过 {MAX_QUERY_CHARS} 个字符（这条渠道的上限）。", retryable=True)
        count = max(COUNT_RANGE[0], min(int(max_results), int(self.params.get("count") or max_results), COUNT_RANGE[1]))
        body: dict[str, Any] = {"query": query, "count": count, "need_content": bool(self.params.get("need_content"))}
        response = await self._request("POST", self.root + PATH, headers=self._headers(), json=body)
        return self._parse(query, self._json(response))

    def _parse(self, query: str, payload: Any) -> SearchResult:
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            # 信封里有 ``results`` 列表才算成功：错误信封、结构不认识都不能当成「没有结果」
            error = payload.get("error") if isinstance(payload, dict) else None
            if isinstance(error, dict):
                raise self._error_object("搜索接口", error, transient=_TRANSIENT_CODES)
            raise AdapterError("搜索响应里没有结果列表（响应结构与文档不符）。", status_code=502, retryable=True)
        items = []
        for entry in payload["results"]:
            if not isinstance(entry, dict) or not _text(entry.get("url")):
                continue
            content = _text(entry.get("summary")) or _text(entry.get("snippet"))
            if self.params.get("need_content"):
                content = _text(entry.get("content")) or content
            items.append(SearchItem(title=_text(entry.get("title")), url=_text(entry["url"]), content=content))
        return SearchResult(query=query, items=tuple(items))


register(JSON_SEARCH, "deepseek", SearchDeepSeekAdapter)
