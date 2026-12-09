"""豆包网页解析（``POST /search_api/fetch``，Bearer）：回页面的纯文本正文，按次计费。

绑定：``upstream_model`` 只是显示标签。**只解析静态内容、不执行 JavaScript**；正文是纯文本（不是 Markdown），上游最多
返回 50000 个字符。**必须是「按量后付费」的 Key**：订阅套餐的 Key 调不了这个接口。

三种结果分开看：接口错误（``ResponseMetadata.Error``，``Result`` 为 null）；目标网页异常（``Data.StatusCode`` 是
403 / 404 / 500 等）；网页访问成功但没有正文（``ContentText`` 为空）。目标网页的 404 算「这个实现没拿到可用内容」，
交给下一条绑定（Reader）再抓；403 是目标站拒绝访问，不绕。
"""

from __future__ import annotations

from typing import Any

from app.gateway.model_config.adapters.base import AdapterError, EmptyResult, FetchResult, retryable_status
from app.gateway.model_config.adapters.registry import register
from app.gateway.model_config.adapters.volcengine_base import FeedcoopAdapter, _text
from app.gateway.model_config.schemas import JSON_FETCH

PATH = "/search_api/fetch"
#: 与 Jina / InfoQuest 的 ``web_fetch``、360 网页分析、DeepSeek 网页抓取同一个上限
MAX_CHARS = 4096


class FetchVolcengineAdapter(FeedcoopAdapter):
    timeout_seconds = 60.0

    @property
    def endpoint(self) -> str:
        return self.root + PATH

    async def fetch(self, url: str) -> FetchResult:
        response = await self._request("POST", self.endpoint, headers=self._headers(), json={"Url": url})
        return self._parse(self._json(response))

    def _parse(self, payload: Any) -> FetchResult:
        data = self._result(payload, "网页解析接口").get("Data")
        if not isinstance(data, dict):
            raise AdapterError("网页解析的响应里没有 Data（响应结构与文档不符）。", status_code=502, retryable=True)
        status = data.get("StatusCode")
        if isinstance(status, int) and not isinstance(status, bool) and status >= 400:
            # 目标网页自己回的错误码，与接口错误分开：404 是「这个实现没拿到可用内容」，换 Reader 可能就读得到
            raise AdapterError(f"网页解析没拿到内容（目标网页 HTTP {status}）。", status_code=status, retryable=status == 404 or retryable_status(status))
        content = data.get("ContentText")
        if content is None:
            # 文档：未解析到正文时为空（示例里是 null）
            content = ""
        if not isinstance(content, str):
            raise AdapterError("网页解析的响应里 ContentText 不是字符串（响应结构与文档不符）。", status_code=502, retryable=True)
        if not content.strip():
            # 页面访问成功却没有正文（要 JavaScript 才能渲染、或本身没有正文）：这次调用是计费的，按一页记账
            raise EmptyResult("网页解析没有拿到正文（页面可能需要 JavaScript，或本身没有正文）。", pages=1)
        title = _text(data.get("Title"))
        return FetchResult(text=(f"# {title}\n\n{content}" if title and not content.lstrip().startswith("#") else content)[:MAX_CHARS], pages=1)


register(JSON_FETCH, "volcengine_search", FetchVolcengineAdapter)
