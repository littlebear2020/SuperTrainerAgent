"""VisualSource protocol: fills each storyboard frame's visual_url/visual_type."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol

from ..storyboard import Storyboard


class TargetRegenError(RuntimeError):
    """单镜重生严格模式（``require_all_targets=True``）：目标镜没有得到真实新画面。

    2026-11-29 单镜重生计划：整批覆盖率闸按全分镜计分，其他镜的旧 URL 会把单帧失败的
    覆盖率抬过 ``MIN_COVERAGE`` → render 不抛 → 路由写 done + dirty → 重合成沿用旧镜。
    严格模式下目标镜失败一律抛本异常；``RuntimeError`` 基类使路由既有 except/日志路径不变。
    ``reason`` 是面向用户的可读原因（含上游原文），``str(exc)`` 即 reason。
    """

    regen_stage = "visual"

    def __init__(self, frame_index: int, reason: str) -> None:
        super().__init__(reason)
        self.frame_index = frame_index
        self.reason = reason


def check_strict_targets(frames, frame_errors: dict[int, str], *, expected_type: str) -> None:  # noqa: ANN001
    """严格模式逐镜验收：无异常 + 新视觉 URL + 期望类型 + 非占位；任一不满足抛 TargetRegenError。

    ``frame_errors`` 是 render 期间记录的逐镜异常原文（``{frame_index: reason}``）。
    占位识别谓词 = ``local_visual_path`` 以 ``visuals/placeholder_`` 开头（ai_video 命名约定），
    不用「无 URL 且有本地路径」这种把合法本地化视频也算进去的模糊口径。
    """
    for frame in frames:
        if frame.index in frame_errors:
            raise TargetRegenError(frame.index, frame_errors[frame.index])
        local = getattr(frame, "local_visual_path", None)
        if local and str(local).startswith("visuals/placeholder_"):
            raise TargetRegenError(frame.index, "画面生成失败，仅得到静态占位画面")
        if not getattr(frame, "visual_url", None):
            raise TargetRegenError(frame.index, "未生成新画面（视觉源未返回 URL）")
        if getattr(frame, "visual_type", None) != expected_type:
            raise TargetRegenError(frame.index, f"视觉类型不符（期望 {expected_type}，得到 {getattr(frame, 'visual_type', None)}）")


def tagged_visual_name(prefix: str, frame_index: int, asset_tag: str | None, ext: str) -> str:
    """本地化文件名：``visuals/{prefix}_{index:04d}{_asset_tag}{ext}``。

    单镜重生传 ``asset_tag``（本次操作 started_at 毫秒）、单帧预览传 ``uuid4().hex``（2026-12-03
    分镜画面隔离）→ 新素材先落到操作专属路径，storyboard 写回成功才算提交；旧文件在提交前不被覆盖
    （写前覆盖 = 任何标志都保不住旧镜；固定文件名会原地覆盖拆帧继承共享该文件的兄弟帧）。
    全量/批量渲染不传（没有旧镜要保护，维持固定文件名）。
    """
    tag = f"_{asset_tag}" if asset_tag else ""
    return f"visuals/{prefix}_{frame_index:04d}{tag}{ext}"


class VisualSource(Protocol):
    async def render(
        self,
        storyboard: Storyboard,
        *,
        only_frames: list[int] | None = None,
        on_frame_done: Callable[[int], Awaitable[None]] | None = None,
    ) -> None:
        """Populate frame.visual_url and frame.visual_type.

        If only_frames is given, only process frames whose index is in the list.
        If on_frame_done is given, it is awaited after each frame's visual is set.
        """
        ...
