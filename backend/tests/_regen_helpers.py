"""单帧重生测试桩（2026-11-29 严格验收起）。

service 后置验收后，视觉源 render "什么都不做" = 目标镜没有新画面 = 失败（修前被当作成功）。
需要走通 ``_regenerate_frame`` 既有路径的测试改用本桩：render 给目标帧写新视觉并调 on_frame_done。
"""

from __future__ import annotations

import json
from pathlib import Path

from app.gateway.video_gen.storyboard import ensure_frame_ids, find_frame_by_id

NEW_VISUAL_URL = "http://cdn/regen-new.png"


def frame_id(task_dir: Path, index: int) -> str:
    """盘上第 ``index`` 镜的帧 id（2026-12-08 帧身份计划 PR1b 起在途登记按帧 id 键）。

    旧分镜（无 id）就地补齐后再取——等价于线上的 GET 懒迁移，测试不必先打一次 GET。
    """
    sb_path = Path(task_dir) / "storyboard.json"
    raw = json.loads(sb_path.read_text(encoding="utf-8"))
    if ensure_frame_ids(raw):
        sb_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    frame = next(f for f in raw["frames"] if isinstance(f, dict) and f.get("index") == index)
    return frame["id"]


def raw_frame(task_dir: Path, fid: str) -> dict | None:
    """盘上按 id 取原始帧 dict。"""
    return find_frame_by_id(json.loads((Path(task_dir) / "storyboard.json").read_text(encoding="utf-8")), fid)


def fkey(task_id: str, task_dir: Path, index: int) -> tuple[str, str]:
    """在途登记键 ``(task_id, frame_id)``——按盘上第 ``index`` 镜取帧 id。"""
    return (task_id, frame_id(task_dir, index))


def inflight_op(task_dir: Path, index: int, *, task=None, op_id: str = "0" * 32):  # noqa: ANN201
    """在途条目 ``InflightOp``（帧身份计划 PR1b：登记值不再是裸 Task）。``task`` 缺省为当前任务——用来模拟「该帧在途」。"""
    import asyncio

    from app.gateway.routers.video_gen import InflightOp

    return InflightOp(frame_id=frame_id(task_dir, index), frame_index=index, op_id=op_id, task=task if task is not None else asyncio.current_task())


async def drain(table: dict, key: tuple) -> None:
    """等在途条目的后台任务结束（登记值是 ``InflightOp``；没有后台任务则立即返回）。"""
    import asyncio

    entry = table.get(key)
    task = getattr(entry, "task", None) if entry is not None else None
    if task is not None and task is not asyncio.current_task():
        await asyncio.wait_for(asyncio.shield(task), 10)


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
