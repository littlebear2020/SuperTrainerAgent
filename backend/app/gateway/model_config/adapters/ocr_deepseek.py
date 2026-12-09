"""DeepSeek 文档识别（``POST /v1/tools/ocr``，multipart，Bearer）：按页计费，回每一页的文字。

绑定：``upstream_model`` 只是显示标签，不进请求；``purpose`` 是绑定参数——``text_recognition``（纯文字提取）
或 ``rich_layout_recognition``（带版面，所有文件逐页识别），两档都必填给上游。``file`` 必须带文件名：上游靠它
判断格式，所以后缀表与 MIME 写死在这里，不交给 ``mimetypes`` 按平台猜。

版面模式会在文字里插 ``<｜ref｜>…`` / ``<｜box｜>…`` 标记，这里去掉标记、保留里面的字（模型要的是文字，不是
坐标）。``finish_reason == "length"`` 的页在末尾注明被截断，不静默丢。

**上游在 HTTP 200 之后也会失败**（处理超时的 ``gateway_timeout_error`` 等）：错误在 body 的 ``error`` 对象里。
其中临时性的（超时 / 服务端临时故障）值得换下一条绑定再试；要改文件才好的（解码不了 / 加密 / 页数超限）不换。
处理期间服务端会往响应体前面发保活换行——对 JSON 解析没有影响。
"""

from __future__ import annotations

import re
from typing import Any

from app.gateway.model_config.adapters.base import AdapterError, DocumentInput, EmptyResult, OcrResult
from app.gateway.model_config.adapters.deepseek_base import DeepSeekToolsAdapter
from app.gateway.model_config.adapters.registry import register
from app.gateway.model_config.schemas import MULTIPART_OCR

PATH = "/v1/tools/ocr"
PURPOSES = ("text_recognition", "rich_layout_recognition")
#: 后缀 → MIME（上游按文件实际内容判断格式，文件名只是给它一个提示）
_MIME: dict[str, str] = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}
#: 版面模式的标记（``｜`` 是全角竖线；也认半角形态）：``<｜ref｜>文字<｜/ref｜><｜box｜>[[坐标]]<｜/box｜>``
_REF = re.compile(r"<[｜|]ref[｜|]>(.*?)<[｜|]/ref[｜|]>", re.S)
_BOX = re.compile(r"<[｜|]box[｜|]>\[\[.*?\]\]<[｜|]/box[｜|]>", re.S)
#: 错误码里带这些字的是临时故障（如 ``gateway_timeout_error``）
_TRANSIENT_CODES = ("timeout", "server_error", "unavailable", "temporar")
_TRUNCATED_NOTE = "\n\n（本页输出达到上限，内容不完整）"


class OcrDeepSeekAdapter(DeepSeekToolsAdapter):
    timeout_seconds = 180.0

    def _headers(self) -> dict[str, str]:
        # multipart 的 Content-Type（含 boundary）由 httpx 写，这里不能带
        return {"Authorization": f"Bearer {self.api_key}"}

    @property
    def endpoint(self) -> str:
        return self.root + PATH

    async def recognize(self, document: DocumentInput) -> OcrResult:
        suffix = document.suffix.lower()
        if suffix not in _MIME:
            raise AdapterError(f"不支持的文件格式 {document.suffix or '（无后缀）'}：这条渠道支持 PDF / Word / PPT / PNG / JPEG / WebP / GIF / BMP / TIFF。")
        if not document.data:
            raise AdapterError("这条渠道只支持上传文档字节（本地文件），不支持 URL。")
        purpose = self.params.get("purpose") or PURPOSES[0]
        if purpose not in PURPOSES:
            raise AdapterError(f"文档识别的 purpose 只能是 {PURPOSES[0]}（纯文字）或 {PURPOSES[1]}（带版面）。")
        response = await self._request("POST", self.root + PATH, headers=self._headers(), data={"purpose": purpose}, files={"file": (f"document{suffix}", document.data, _MIME[suffix])})
        return self._parse(self._json(response))

    def _parse(self, payload: Any) -> OcrResult:
        if not isinstance(payload, dict):
            raise AdapterError("文档识别的响应不是 JSON 对象。", status_code=502, retryable=True)
        error = payload.get("error")
        if isinstance(error, dict):
            raise self._error_object("文档识别", error, transient=_TRANSIENT_CODES)
        pages = payload.get("pages")
        if not isinstance(pages, list):
            raise AdapterError("文档识别的响应里没有页列表（响应结构与文档不符）。", status_code=502, retryable=True)
        texts: list[str] = []
        for page in pages:
            text = _plain(str(page["text"])) if isinstance(page, dict) and page.get("text") else ""
            if text.strip():
                texts.append(text + (_TRUNCATED_NOTE if page.get("finish_reason") == "length" else ""))
        if not texts:
            # 一页空白 / 纯图片：信封完整，只是没识别出文字。这几页也送去过识别，账本按处理过的页数记
            raise EmptyResult("没有识别出任何文字。", pages=_page_count(payload.get("page_count"), len(pages)))
        return OcrResult(text="\n\n".join(texts), pages=_page_count(payload.get("page_count"), len(texts)))


def _plain(text: str) -> str:
    """去版面标记：引用标记只去壳、留下被引用的文字（``<｜ref｜>图 1<｜/ref｜>`` → ``图 1``），坐标标记整段去掉。"""
    return _BOX.sub("", _REF.sub(r"\1", text))


def _page_count(value: Any, fallback: int) -> int:
    """账本按 ``page_count`` 计（上游只对成功识别的页计费）；没有或不是正整数时退回有文字的页数。"""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else fallback


register(MULTIPART_OCR, "deepseek", OcrDeepSeekAdapter)
