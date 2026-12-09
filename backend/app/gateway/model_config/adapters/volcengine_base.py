"""豆包搜索 / 网页解析（``open.feedcoopapi.com``）共用的底座：Bearer 头与 ``ResponseMetadata.Error`` 信封。

鉴权用的是豆包搜索控制台的 API Key（``Authorization: Bearer <key>``）。两个接口的业务错误都走 HTTP 200、放在
``ResponseMetadata.Error`` 里（``CodeN`` 数值、``Code`` 字符串、``Message``），这时 ``Result`` 为 null。
"""

from __future__ import annotations

from typing import Any

from app.gateway.model_config.adapters.base import Adapter, AdapterError

#: 两个接口的错误码里值得换下一条绑定再试的：10500 内部错误、10502 抓取失败、700429 并发超过 QPS
_TRANSIENT_CODES = frozenset({"10500", "10502", "700429"})
_PATH_SUFFIXES = ("/search_api/web_search", "/search_api/fetch", "/search_api")


def feedcoop_root(base_url: str) -> str:
    """预设端点只是主机名；管理员照接口文档把 ``/search_api`` 甚至完整路径填进来时去掉，路径由各 adapter 自己接。"""
    root = base_url.strip().rstrip("/")
    for suffix in _PATH_SUFFIXES:
        if root.endswith(suffix):
            return root[: -len(suffix)]
    return root


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


class FeedcoopAdapter(Adapter):
    timeout_seconds = 30.0

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    @property
    def root(self) -> str:
        return feedcoop_root(self.base_url)

    def _result(self, payload: Any, what: str) -> dict[str, Any]:
        """成功时返回 ``Result`` 对象；接口错误、结构不符都抛 ``AdapterError``。"""
        if not isinstance(payload, dict) or not isinstance(payload.get("ResponseMetadata"), dict):
            raise AdapterError(f"{what}的响应不是预期结构（缺 ResponseMetadata）。", status_code=502, retryable=True)
        error = payload["ResponseMetadata"].get("Error")
        if error:
            # 接口错误走 HTTP 200。参数 / 权限 / 额度 / 合规的问题是换一条绑定也不会好的；只有内部错误、抓取失败与限流值得换
            code = error.get("CodeN") if isinstance(error, dict) else None
            code = str(code if code is not None else (error.get("Code") if isinstance(error, dict) else "") or "").strip()
            message = _text(error.get("Message")) if isinstance(error, dict) else ""
            raise AdapterError(f"{what}返回错误 {code}：{self._excerpt(message)}", retryable=code in _TRANSIENT_CODES)
        result = payload.get("Result")
        if not isinstance(result, dict):
            raise AdapterError(f"{what}的响应里没有 Result（响应结构与文档不符）。", status_code=502, retryable=True)
        return result


__all__ = ["FeedcoopAdapter", "feedcoop_root"]
