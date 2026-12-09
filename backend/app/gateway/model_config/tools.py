"""名册里的能力挂成 agent 工具：搜索 / 抓取走分发（按绑定优先级），语音识别 / 文档识别是内置工具。

工具定义在 app 侧（要读名册快照、写成本账本），harness 只留一个挂载点（``deerflow.tools.tools.get_available_tools``
调 ``registry_overlay.registry_tools``），注入与摘除在 ``registry_clock`` 的启停里。

- 只有运行时名册取自库时才挂（分发目标只在库快照里）：yaml 模式（回滚）、名册 degraded、时钟没起，都是 ``tools:``
  段照旧——回滚时搜索 / 抓取回到 DDG + Jina，识别工具不挂载。
- 搜索 / 抓取的名字与说明沿用 yaml 时代的那两个工具对象，提示词里的工具说明不变；``tools:`` 段里同名的工具让位，
  别的照常加载。
- 识别工具只读工作区 / 上传 / 产物目录下的文件，字节交给 adapter；每次调用经 ``dispatch`` 记一行成本账本。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from langchain.tools import ToolRuntime, tool
from langchain_core.tools import BaseTool
from langgraph.typing import ContextT

from app.gateway.model_config import dispatch
from app.gateway.model_config.adapters.base import AdapterError, AudioInput, DocumentInput, EmptyResult, Transcript
from app.gateway.model_config.dispatch import CapabilityUnavailable
from app.gateway.model_config.schemas import CAPABILITY_ASR, CAPABILITY_FETCH, CAPABILITY_OCR, CAPABILITY_SEARCH
from deerflow.agents.thread_state import ThreadState
from deerflow.config.paths import VIRTUAL_PATH_PREFIX

#: 识别工具能读的三个目录（与 ``view_image_tool`` 同一组）
_ALLOWED_ROOTS: tuple[str, ...] = tuple(f"{VIRTUAL_PATH_PREFIX}/{name}" for name in ("workspace", "uploads", "outputs"))
_ALLOWED_ROOTS_TEXT = ", ".join(_ALLOWED_ROOTS)
_AUDIO_SUFFIXES: tuple[str, ...] = (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".amr", ".wma", ".webm", ".mp4", ".mov", ".avi", ".mkv")
#: 各家文档识别渠道收的格式的并集（目前只有 DeepSeek：PDF / Word / PPT / 图片）；某一家不收的后缀由它的 adapter 报出来
_DOCUMENT_SUFFIXES: tuple[str, ...] = (".pdf", ".doc", ".docx", ".ppt", ".pptx", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff")
_MAX_AUDIO_BYTES = 50 * 1024 * 1024
_MAX_DOCUMENT_BYTES = 20 * 1024 * 1024


def _all_empty(exc: CapabilityUnavailable) -> str | None:
    """试过的绑定都是「调通了、只是没有内容」（没有结果 / 静音 / 没读到正文）：这不是服务故障，返回最后一条的说明，
    好让模型知道发生了什么。混着真正的失败就还是 None——照「服务不可用」报，不因为前一条是空的就改口。"""
    if not exc.failures or not all(isinstance(error, EmptyResult) for _, error in exc.failures):
        return None
    return str(exc.failures[-1][1])


# ── 搜索 / 抓取：分发工具 ────────────────────────────────────────────────────


@tool("web_search", parse_docstring=True)
async def web_search(query: str, max_results: int = 5) -> str:
    """Search the web for information. Use this tool to find current information, news, articles, and facts from the internet.

    Args:
        query: Search keywords describing what you want to find. Be specific for better results.
        max_results: Maximum number of results to return. Default is 5.
    """
    try:
        result = await dispatch.run(CAPABILITY_SEARCH, lambda adapter: adapter.search(query, max_results=max_results))
    except AdapterError as exc:
        return f"搜索失败：{exc}"
    except CapabilityUnavailable as exc:
        if _all_empty(exc) is not None:
            # 试过的绑定都是「调通了、没有结果」：不是服务不可用
            return json.dumps({"error": "No results found", "query": query}, ensure_ascii=False)
        return f"搜索服务不可用：{exc}。请明确告知用户搜索功能当前不可用，并尝试用已有材料完成任务。"
    if not result.items:
        # 与 yaml 时代的 DuckDuckGo 工具同一句话、同一个形状
        return json.dumps({"error": "No results found", "query": query}, ensure_ascii=False)
    return json.dumps({"query": query, "total_results": len(result.items), "results": [{"title": item.title, "url": item.url, "content": item.content} for item in result.items]}, indent=2, ensure_ascii=False)


@tool("web_fetch", parse_docstring=True)
async def web_fetch(url: str) -> str:
    """Fetch the contents of a web page at a given URL.
    Only fetch EXACT URLs that have been provided directly by the user or have been returned in results from the web_search and web_fetch tools.
    This tool can NOT access content that requires authentication, such as private Google Docs or pages behind login walls.
    Do NOT add www. to URLs that do NOT have them.
    URLs must include the schema: https://example.com is a valid URL while example.com is an invalid URL.

    Args:
        url: The URL to fetch the contents of.
    """
    try:
        result = await dispatch.run(CAPABILITY_FETCH, lambda adapter: adapter.fetch(url))
    except AdapterError as exc:
        # 与 Reader 工具同一个「Error: …」约定
        return f"Error: {exc}"
    except CapabilityUnavailable as exc:
        if (empty := _all_empty(exc)) is not None:
            return f"Error: {empty}"
        return f"Error: 抓取服务不可用：{exc}"
    return result.text


# ── 语音识别 / 文档识别：内置工具 ────────────────────────────────────────────


def _read_workspace_file(path_text: str, runtime: ToolRuntime[ContextT, ThreadState], *, suffixes: tuple[str, ...], max_bytes: int, what: str) -> tuple[Path, bytes] | str:
    """读一个工作区里的文件：先过路径校验，再查存在 / 格式 / 大小。返回错误说明（``Error: …``）时不抛。"""
    from deerflow.sandbox.exceptions import SandboxRuntimeError
    from deerflow.sandbox.tools import get_thread_data, resolve_and_validate_user_data_path, validate_local_tool_path

    if not any(path_text == root or path_text.startswith(f"{root}/") for root in _ALLOWED_ROOTS):
        return f"Error: Only files under {_ALLOWED_ROOTS_TEXT} can be read"
    thread_data = get_thread_data(runtime)
    try:
        validate_local_tool_path(path_text, thread_data, read_only=True)
        actual_path = resolve_and_validate_user_data_path(path_text, thread_data)
    except (PermissionError, SandboxRuntimeError) as exc:
        return f"Error: {exc}"
    path = Path(actual_path)
    if not path.is_file():
        return f"Error: File not found: {path_text}"
    if path.suffix.lower() not in suffixes:
        return f"Error: Unsupported file format: {path.suffix}. Supported formats: {', '.join(suffixes)}"
    size = path.stat().st_size
    if size > max_bytes:
        return f"Error: {what}太大（{size / 1024 / 1024:.1f}MB），无法处理。请压缩到 {max_bytes // 1024 // 1024}MB 以内后重试。"
    return path, path.read_bytes()


def _stamp(ms: int) -> str:
    seconds, millis = divmod(max(int(ms), 0), 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def _transcript_text(transcript: Transcript) -> str:
    lines = [f"[{_stamp(utterance.start_ms)} → {_stamp(utterance.end_ms)}] {utterance.text}" for utterance in transcript.utterances if utterance.text]
    return "\n".join(lines) or transcript.text


@tool("transcribe_audio", parse_docstring=True)
async def transcribe_audio(audio_path: str, runtime: ToolRuntime[ContextT, ThreadState]) -> str:
    """Transcribe a recording or a video in the workspace into text, with sentence timestamps.

    Use it for meetings, lectures, voice notes, interviews, and audio or video files the user uploaded or that
    were generated earlier. Read the transcript before summarizing or quoting the recording.

    Args:
        audio_path: Absolute /mnt/user-data virtual path to the audio or video file (workspace, uploads or outputs).
    """
    read = await asyncio.to_thread(_read_workspace_file, audio_path, runtime, suffixes=_AUDIO_SUFFIXES, max_bytes=_MAX_AUDIO_BYTES, what="音频 / 视频")
    if isinstance(read, str):
        return read
    path, data = read
    try:
        transcript = await dispatch.run(CAPABILITY_ASR, lambda adapter: adapter.transcribe(AudioInput(data=data, suffix=path.suffix.lower())))
    except AdapterError as exc:
        return f"识别失败：{exc}"
    except CapabilityUnavailable as exc:
        if (empty := _all_empty(exc)) is not None:
            return empty
        return f"语音识别服务不可用：{exc}"
    return _transcript_text(transcript)


@tool("ocr_document", parse_docstring=True)
async def ocr_document(file_path: str, runtime: ToolRuntime[ContextT, ThreadState]) -> str:
    """Extract the text from a document in the workspace: a PDF, a Word or PowerPoint file, or an image with text.

    Use it for scanned PDFs, Office documents, screenshots, photos of text, and slides before summarizing or translating them.

    Args:
        file_path: Absolute /mnt/user-data virtual path to the document (workspace, uploads or outputs).
    """
    read = await asyncio.to_thread(_read_workspace_file, file_path, runtime, suffixes=_DOCUMENT_SUFFIXES, max_bytes=_MAX_DOCUMENT_BYTES, what="文档")
    if isinstance(read, str):
        return read
    path, data = read
    try:
        result = await dispatch.run(CAPABILITY_OCR, lambda adapter: adapter.recognize(DocumentInput(data=data, suffix=path.suffix.lower())))
    except AdapterError as exc:
        return f"识别失败：{exc}"
    except CapabilityUnavailable as exc:
        if (empty := _all_empty(exc)) is not None:
            return empty
        return f"文档识别服务不可用：{exc}"
    return result.text


# 挂载点据此把搜索 / 抓取算进 web 组（「web 组却没有任何 web 工具」的兜底不该在名册供上工具时触发）
for _mounted in (web_search, web_fetch):
    _mounted.metadata = {"group": "web"}


# ── 挂载清单 ─────────────────────────────────────────────────────────────────


def registry_tools(groups: list[str] | None) -> list[BaseTool]:
    """给 harness 挂载点的清单：搜索 / 抓取跟着 web 组，识别工具与其它内置工具一样不随组过滤。

    分发目标只存在于取自库的快照里：yaml 模式（回滚）、名册 degraded、时钟没起都没有快照，于是什么都不挂。
    取自库时也只挂「有启用的绑定」的能力。
    """
    mounted: list[BaseTool] = []
    if groups is None or "web" in groups:
        if dispatch.capability_targets(CAPABILITY_SEARCH):
            mounted.append(web_search)
        if dispatch.capability_targets(CAPABILITY_FETCH):
            mounted.append(web_fetch)
    if dispatch.capability_targets(CAPABILITY_ASR):
        mounted.append(transcribe_audio)
    if dispatch.capability_targets(CAPABILITY_OCR):
        mounted.append(ocr_document)
    return mounted


__all__ = ["ocr_document", "registry_tools", "transcribe_audio", "web_fetch", "web_search"]
