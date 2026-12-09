"""DeepSeek 网页抓取（``POST /v1/tools/fetch``，Bearer）：回页面的 Markdown 正文，按次计费。

绑定：``upstream_model`` 只是显示标签，不进请求。页面的 ``title`` 以一级标题的形式放在正文前面（正文自己
以标题开头时不重复加），模型拿到的第一行就是页面标题。与 Reader 系工具同一个 ``MAX_CHARS`` 上限。

**404 算「这个实现没拿到可用内容」**（目标不可达 / 被拦截 / 页面没有正文），值得换下一条绑定（Reader）再抓；
403 是上游的安全策略，不绕。200 却没有正文（页面本身是空的）是空结果（``EmptyResult``）：同样换下一条绑定，
但这次调用是成功且计费的，不记成上游故障。
"""

from __future__ import annotations

from typing import Any

import httpx

from app.gateway.model_config.adapters.base import AdapterError, EmptyResult, FetchResult
from app.gateway.model_config.adapters.deepseek_base import DeepSeekToolsAdapter
from app.gateway.model_config.adapters.registry import register
from app.gateway.model_config.schemas import JSON_FETCH

PATH = "/v1/tools/fetch"
#: 与 Jina / InfoQuest 的 ``web_fetch``、360 网页分析同一个上限
MAX_CHARS = 4096
#: 错误码里带这些字的是临时故障（如 ``gateway_timeout_error``）
_TRANSIENT_CODES = ("timeout", "server_error", "unavailable")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


class FetchDeepSeekAdapter(DeepSeekToolsAdapter):
    @property
    def endpoint(self) -> str:
        return self.root + PATH

    def _http_error(self, response: httpx.Response) -> AdapterError:
        if response.status_code == 404:
            excerpt = self._excerpt(response.text)
            return AdapterError("网页抓取没拿到可用内容（HTTP 404）" + (f"：{excerpt}" if excerpt else ""), status_code=404, retryable=True)
        return super()._http_error(response)

    async def fetch(self, url: str) -> FetchResult:
        response = await self._request("POST", self.root + PATH, headers=self._headers(), json={"url": url})
        return self._parse(self._json(response))

    def _parse(self, payload: Any) -> FetchResult:
        if not isinstance(payload, dict):
            raise AdapterError("抓取响应不是 JSON 对象。", status_code=502, retryable=True)
        error = payload.get("error")
        if isinstance(error, dict):
            raise self._error_object("抓取接口", error, transient=_TRANSIENT_CODES)
        content = payload.get("content")
        if not isinstance(content, str):
            # 200 却没有正文字段：响应结构与文档不符，交给下一条绑定（Reader）去抓
            raise AdapterError("网页抓取没有返回正文。", status_code=502, retryable=True)
        if not content.strip():
            # 页面本身没有正文：上游调用是成功的、也计费，只是没读到内容——交给下一条绑定（Reader）去抓，
            # 但不在账本里记一条并不存在的 502；这一页确实抓过了，按一页记账
            raise EmptyResult("网页抓取没有拿到正文。", pages=1)
        title = _text(payload.get("title"))
        text = content if not title or content.lstrip().startswith("#") else f"# {title}\n\n{content}"
        return FetchResult(text=text[:MAX_CHARS], pages=1)


register(JSON_FETCH, "deepseek", FetchDeepSeekAdapter)
