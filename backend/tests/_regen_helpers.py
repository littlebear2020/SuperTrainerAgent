"""单帧重生测试桩（2026-11-29 严格验收起）。

service 后置验收后，视觉源 render "什么都不做" = 目标镜没有新画面 = 失败（修前被当作成功）。
需要走通 ``_regenerate_frame`` 既有路径的测试改用本桩：render 给目标帧写新视觉并调 on_frame_done。
"""

from __future__ import annotations

NEW_VISUAL_URL = "http://cdn/regen-new.png"


async def generating_render(storyboard, *, only_frames=None, on_frame_done=None, task_dir=None, visual_type="image", **kwargs):  # noqa: ANN001, ANN003
    """可直接赋给 ``fake_visual.render`` 的协程：目标帧写 visual_url/visual_type + on_frame_done。"""
    for frame in storyboard.frames:
        if only_frames is not None and frame.index not in only_frames:
            continue
        frame.visual_url = NEW_VISUAL_URL
        frame.visual_type = visual_type
        if visual_type == "video":
            # 真实 ai_video 源成功后会覆写本地路径；残留的 i2v 预览 .png 会被 service 后置验收拒绝
            frame.local_visual_path = None
        if on_frame_done:
            await on_frame_done(frame.index)


class GeneratingVisualSource:
    """最小"会生成"的视觉源；``awaited``/``render_kwargs`` 替代 AsyncMock 的 assert_awaited。"""

    def __init__(self, *, visual_type: str = "image") -> None:
        self.visual_type = visual_type
        self.awaited = 0
        self.render_kwargs: list[dict] = []

    async def render(self, storyboard, *, only_frames=None, on_frame_done=None, task_dir=None, **kwargs):  # noqa: ANN001, ANN003
        self.awaited += 1
        self.render_kwargs.append({"only_frames": only_frames, "task_dir": task_dir, **kwargs})
        await generating_render(storyboard, only_frames=only_frames, on_frame_done=on_frame_done, task_dir=task_dir, visual_type=self.visual_type)
