"""360 网页分析（``chat_browser``）：借对话模型读网页正文。

**有损**：官方说明只抓静态页面、需要动态加载的页面效果差；自动去掉广告等无关内容、只保留正文。
新建的绑定默认排在能力内最后（优先级 = 现有最大值 + 1），所以只在 Reader 抓取之后才轮到它。
绑定：``upstream_model`` = 用来读网页的对话模型（如 ``360gpt-pro``）。
"""

from __future__ import annotations

import json
from typing import Any

from app.gateway.model_config.adapters.base import Adapter, AdapterError, EmptyResult, FetchResult
from app.gateway.model_config.adapters.registry import register
from app.gateway.model_config.schemas import CHAT_BROWSER

#: 与 Jina / InfoQuest 的 ``web_fetch`` 同一个上限
MAX_CHARS = 4096
_PROMPT = "请完整输出这个网页的正文（去掉导航、广告、评论等与正文无关的部分），保持原文、不要总结、不要添加说明。页面没有正文时只回复：无正文"
_EMPTY_REPLY = "无正文"


class Fetch360Adapter(Adapter):
    timeout_seconds = 60.0
    PATH = "/chat/completions"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    @property
    def endpoint(self) -> str:
        return self.base_url + self.PATH

    async def fetch(self, url: str) -> FetchResult:
        body = {
            "model": self.upstream_model,
            "messages": [{"role": "user", "content": _PROMPT}],
            "stream": False,
            "tools": [{"type": "browser", "browser": {"open_url": {"url": [url]}}}],
        }
        response = await self._request("POST", self.base_url + self.PATH, headers=self._headers(), json=body)
        text = self._text(self._json(response))
        if not text.strip() or text.strip() == _EMPTY_REPLY:
            # 页面要动态加载、或本身没有正文：上游调用是成功的，只是没有内容——这是「网页分析」的已知损失，
            # 交给下一条绑定（Reader）去抓。不记 502：账本里那会是一条并不存在的上游错误，探活也会把它误判成失败；
            # 但这一页确实分析过了，按一页记账
            raise EmptyResult("网页分析没有读到正文（页面可能需要动态加载，或本身没有正文）。", pages=1)
        return FetchResult(text=text[:MAX_CHARS], pages=1)

    def _text(self, payload: Any) -> str:
        if not isinstance(payload, dict):
            raise AdapterError("网页分析的响应不是 JSON 对象。", status_code=502, retryable=True)
        error = payload.get("error")
        if isinstance(error, dict):
            raise AdapterError(f"网页分析返回错误：{self._excerpt(json.dumps(error, ensure_ascii=False))}")
        content = None
        choices = payload.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            message = choices[0].get("message")
            content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise AdapterError("网页分析的响应里没有正文（响应结构与文档不符）。", status_code=502, retryable=True)
        return content


register(CHAT_BROWSER, "qihu", Fetch360Adapter)
