"""豆包网页搜索（``POST /search_api/web_search``，Bearer）：按次计费，回「标题 / 链接 / 摘要」的列表。

绑定：``upstream_model`` 只是显示标签（这项工具没有模型档位），不进请求。条目内容取 ``Summary``（上游注明推荐给
大模型场景），没有再退 ``Snippet``；绑定参数 ``content_format`` 要 markdown 时取 ``Content``（正文）。
没有链接的条目丢掉——搜索结果的价值就在链接。``Query`` 上游限制 1–100 个字符：超了在发请求之前拦下，交给下一条绑定。

**回空列表不换下一条绑定**：一家搜索引擎回了空列表就是没有结果（与 360 智搜、DeepSeek 同一个口径）。
"""

from __future__ import annotations

from typing import Any

from app.gateway.model_config.adapters.base import AdapterError, SearchItem, SearchResult
from app.gateway.model_config.adapters.registry import register
from app.gateway.model_config.adapters.volcengine_base import FeedcoopAdapter, _text
from app.gateway.model_config.schemas import JSON_SEARCH, MAX_SITES, split_sites

PATH = "/search_api/web_search"
#: ``Query`` 的字符上限（上游硬限制）
MAX_QUERY_CHARS = 100
#: ``Count`` 的合法上限（上游默认 10）
MAX_COUNT = 50


class SearchVolcengineAdapter(FeedcoopAdapter):
    @property
    def endpoint(self) -> str:
        return self.root + PATH

    async def search(self, query: str, *, max_results: int = 5) -> SearchResult:
        query = query.strip()
        if not query:
            # 请求本身不合法：换一条绑定也不会好
            raise AdapterError("搜索词不能为空。")
        if len(query) > MAX_QUERY_CHARS:
            # 超了这条渠道的上限：别的搜索渠道上限不同（甚至没有），值得换下一条绑定——不拦着整个搜索
            raise AdapterError(f"搜索词超过 {MAX_QUERY_CHARS} 个字符（这条渠道的上限）。", retryable=True)
        # 调用方要的条数与绑定上的上限取小，再夹进上游的区间
        count = max(1, min(int(max_results), int(self.params.get("count") or max_results), MAX_COUNT))
        body: dict[str, Any] = {"Query": query, "SearchType": "web", "Count": count, "Filter": {"NeedUrl": True}}
        if self.params.get("need_content"):
            body["Filter"]["NeedContent"] = True
        sites = split_sites(self.params.get("sites"))[:MAX_SITES]
        if sites:
            body["Filter"]["Sites"] = "|".join(sites)
        if self.params.get("query_rewrite"):
            body["QueryControl"] = {"QueryRewrite": True}
        if self.params.get("content_format"):
            body["ContentFormats"] = self.params["content_format"]
        response = await self._request("POST", self.endpoint, headers=self._headers(), json=body)
        return self._parse(query, self._json(response))

    def _parse(self, query: str, payload: Any) -> SearchResult:
        results = self._result(payload, "搜索接口")
        entries = results.get("WebResults")
        if entries is not None and not isinstance(entries, list):
            # 「没有结果」是空数组；结构坏了是失败——不当成一次成功的空搜索记进账本
            raise AdapterError("搜索接口的响应里 WebResults 不是数组（响应结构与文档不符）。", status_code=502, retryable=True)
        items = []
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            url = _text(entry.get("Url"))
            if not url:
                continue
            content = _text(entry.get("Summary")) or _text(entry.get("Snippet"))
            if self.params.get("content_format"):
                # 要了正文格式：正文才是给模型读的那一份，没有再退摘要
                content = _text(entry.get("Content")) or content
            items.append(SearchItem(title=_text(entry.get("Title")), url=url, content=content))
        return SearchResult(query=query, items=tuple(items))


register(JSON_SEARCH, "volcengine_search", SearchVolcengineAdapter)
