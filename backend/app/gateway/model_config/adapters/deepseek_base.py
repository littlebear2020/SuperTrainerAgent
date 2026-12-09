"""DeepSeek 五个工具类 adapter（搜索 / 抓取 / 文档识别 / 语音合成 / 语音识别）共用的底座：端点的根与 Bearer 头。

鉴权与对话模型同一把 key（``Authorization: Bearer <key>``）。
"""

from __future__ import annotations

from app.gateway.model_config.adapters.base import Adapter


def tools_root(base_url: str) -> str:
    """预设端点不带 ``/v1``（对话接口对带不带都兼容）；管理员照对话端点的习惯带上时去掉——工具路径里自带 ``/v1``。"""
    root = base_url.rstrip("/")
    return root[: -len("/v1")] if root.endswith("/v1") else root


class DeepSeekToolsAdapter(Adapter):
    timeout_seconds = 60.0

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    @property
    def root(self) -> str:
        return tools_root(self.base_url)
