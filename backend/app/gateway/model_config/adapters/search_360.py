"""360 智搜：``GET /v2/mwebsearch``，裸 key 鉴权（``Authorization: <key>``，不带 Bearer）。

绑定：``upstream_model`` = 接口档位（``ref_prom``：``aiso-sr`` / ``aiso-km-e2`` / ``aiso-pro`` / ``aiso-max`` /
``aiso-news`` / ``360so-s1``，须是该账号开通的套餐之一）。档位写在上游模型上，所以同一个 360 账号可以
按档位各建一条绑定、按档位建模型级的价。

**响应信封官方没给 schema**（接口文档里是空对象、标 developing）：这里按常见形态容错地找「第一条像搜索
结果的列表」；找不到任何结果列表、也不像空结果时按失败处理——宁可报错换下一条绑定，也不把「结构不
认识」当成「没有结果」交出去。实测后回填（计划「未决与待探针」）。

**空结果不换下一条绑定**：智搜回了结果列表、里面没有条目，是一家搜索引擎的确定性答复——直接回空结果
（工具回「No results found」）。DuckDuckGo 的「No results found」要换，是因为那句话里混着网络失败、
分不开（见 ``legacy.py``）。
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from app.gateway.model_config.adapters.base import Adapter, AdapterError, SearchItem, SearchResult
from app.gateway.model_config.adapters.registry import register
from app.gateway.model_config.schemas import JSON_SEARCH

_TAG_RE = re.compile(r"<[^>]+>")
_USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36"

#: 结果条目里「标题 / 链接 / 摘要」的可能字段名（智搜系列带 ``summary_ai``，360so-s1 是传统搜索的飘红摘要）
_TITLE_KEYS = ("title", "title_raw", "name")
_URL_KEYS = ("url", "link", "url_raw")
_CONTENT_KEYS = ("summary_ai", "summary", "content", "contentdtl", "snippet", "abstract", "description")
#: 结果列表在信封里的常见位置
_LIST_KEYS = ("result", "results", "items", "list", "records")


def _first(item: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _plain(text: str) -> str:
    """摘要里可能带飘红标签：去掉标签、压平空白。"""
    return " ".join(_TAG_RE.sub("", text).split())


def _candidate_lists(payload: dict[str, Any]) -> list[list]:
    """信封里所有可能是结果列表的数组。``data`` 是数组时就是它；是对象时连同它里面登记过的键一起找。"""
    data = payload.get("data")
    if isinstance(data, list):
        return [data]
    containers = [payload]
    if isinstance(data, dict):
        containers.append(data)
    out: list[list] = []
    for container in containers:
        for key in _LIST_KEYS:
            if isinstance(container.get(key), list):
                out.append(container[key])
    return out


class Search360Adapter(Adapter):
    timeout_seconds = 20.0
    PATH = "/v2/mwebsearch"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": self.api_key, "Content-Type": "application/json", "User-Agent": _USER_AGENT}

    def _root(self) -> str:
        # 预设端点带 /v1（对话 / 音频都在它下面）；智搜在 /v2 下
        return self.base_url[: -len("/v1")] if self.base_url.endswith("/v1") else self.base_url

    @property
    def endpoint(self) -> str:
        return self._root() + self.PATH

    async def search(self, query: str, *, max_results: int = 5) -> SearchResult:
        count = max(1, min(int(max_results), int(self.params.get("count") or max_results), 20))
        params: dict[str, Any] = {"q": query, "ref_prom": self.upstream_model, "sid": str(uuid.uuid4()), "count": str(count)}
        for key in ("summary_len", "fresh_day", "date_range"):
            if self.params.get(key):
                params[key] = self.params[key]
        response = await self._request("GET", self._root() + self.PATH, headers=self._headers(), params=params)
        return self._parse(query, self._json(response))

    def _parse(self, query: str, payload: Any) -> SearchResult:
        if not isinstance(payload, dict):
            raise AdapterError("搜索响应不是 JSON 对象。", status_code=502, retryable=True)
        error = payload.get("error")
        errno = payload.get("errno")
        if isinstance(error, dict) or (isinstance(errno, int) and not isinstance(errno, bool) and errno != 0):
            # 接口自己报的错（鉴权 / 没开通这个档位 / 参数不合法…）：换一条同样的绑定也不会好
            detail = error if isinstance(error, dict) else payload.get("message")
            raise AdapterError(f"搜索接口返回错误：{self._excerpt(json.dumps(detail, ensure_ascii=False))}")
        lists = _candidate_lists(payload)
        if not lists:
            raise AdapterError("搜索响应里找不到结果列表（响应结构与文档不符）。", status_code=502, retryable=True)
        candidates = [entry for entries in lists for entry in entries]
        entries = [entry for entry in candidates if isinstance(entry, dict)]
        if candidates and not entries:
            # 列表里有东西、却一条都不是对象：结构与文档不符，不能当成「没搜到」交出去（只有空列表才是空结果）
            raise AdapterError("搜索结果列表里的条目不是对象（响应结构与文档不符）。", status_code=502, retryable=True)
        if entries and not any(_first(entry, _URL_KEYS) for entry in entries):
            raise AdapterError("搜索结果条目里没有链接字段（响应结构与文档不符）。", status_code=502, retryable=True)
        items = tuple(SearchItem(title=_plain(_first(entry, _TITLE_KEYS)), url=_first(entry, _URL_KEYS), content=_plain(_first(entry, _CONTENT_KEYS))) for entry in entries if _first(entry, _URL_KEYS))
        return SearchResult(query=query, items=items)


register(JSON_SEARCH, "qihu", Search360Adapter)
