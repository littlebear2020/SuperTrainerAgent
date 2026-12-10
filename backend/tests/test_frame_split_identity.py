"""H2（2026-12-09 帧身份复核批）：拆帧首段继承父帧 id + 承接盘上扩展键。

修前 `_split_long_narration_frames` 把整张帧表换成 `asdict(新帧)`：
- 首段是**新**帧 → 拿到新 id，在途预览 / 重生的按 id 写回全部落空（找不到帧）；
- 帧上的协议键（`preview_op_id` / `preview_round` / `preview_state` / `regen_failed_stage` 等，
  不是 dataclass 字段）被 `asdict` 抹掉。

修后首段继承父帧 id（它语义上就是父帧，只缩短了旁白），`_persist` 按 id 把旧帧有、新帧没有的
键补回去——`graphic_spec` / `visible_*` 是 dataclass 字段且为 None，**不会**被救回，
「故意不透传」的决定不受影响。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.gateway.video_gen.service import _PREVIEW_FINGERPRINT_INPUT_KEYS, VideoGenService, _preview_commit_fingerprint
from app.gateway.video_gen.storyboard import Storyboard, StoryboardConfig, StoryboardFrame, ensure_frame_ids

# 预算 = round(12.0 × 3.33 × tts_speed=1.0) = 40 字；首段 25 字、次段 19 字、合计 44 → 拆成 2 段
FIRST = "首段旁白内容" * 4 + "。"
SECOND = "次段旁白内容" * 3 + "。"
SHORT = "短旁白。"


def _raw_storyboard() -> dict:
    sb = Storyboard(
        title="t",
        config=StoryboardConfig(video_type="ai_image", width=1080, height=1920, tts_speed=1.0),
        frames=[
            StoryboardFrame(index=0, narration=FIRST + SECOND, image_prompt="p0", graphic_spec={"title": "原图文卡"}, visible_characters=[{"name": "主角"}]),
            StoryboardFrame(index=1, narration=SHORT, image_prompt="p1"),
        ],
    )
    raw = sb.to_dict()
    ensure_frame_ids(raw)
    return raw


def _service() -> VideoGenService:
    svc = VideoGenService.__new__(VideoGenService)

    async def _update_storyboard(task_dir: Path, updater) -> None:
        path = Path(task_dir) / "storyboard.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        updater(data)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    svc._update_storyboard = _update_storyboard
    return svc


async def _split(tmp_path: Path, raw: dict) -> dict:
    """落盘 → 走真 `_split_long_narration_frames` → 返回盘面。"""
    task_dir = tmp_path / "tasks" / "vg_split"
    task_dir.mkdir(parents=True)
    (task_dir / "storyboard.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    storyboard = Storyboard.from_dict(json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8")))
    await _service()._split_long_narration_frames(storyboard, task_dir)
    return json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))


@pytest.mark.asyncio
async def test_split_first_segment_inherits_parent_id_and_extra_keys(tmp_path):
    """首段继承父帧 id 与四个扩展键；次段是新 id 且不带这些键；未拆的帧保留自己的扩展键。"""
    raw = _raw_storyboard()
    parent_id = raw["frames"][0]["id"]
    short_id = raw["frames"][1]["id"]
    raw["frames"][0].update({"preview_op_id": "op_parent", "preview_round": 7, "preview_state": "running", "regen_failed_stage": "tts"})
    raw["frames"][1].update({"regen_state": "error", "regen_op_id": "op_short"})

    disk = await _split(tmp_path, raw)
    frames = disk["frames"]
    assert len(frames) == 3, "长旁白帧拆成 2 段 + 1 个未拆的帧"

    first, second, short = frames
    assert first["id"] == parent_id, "首段必须继承父帧 id（在途预览 / 重生的按 id 写回才不会落空）"
    assert first["preview_op_id"] == "op_parent"
    assert first["preview_round"] == 7
    assert first["preview_state"] == "running"
    assert first["regen_failed_stage"] == "tts"

    assert second["id"] not in (parent_id, short_id), "次段是新帧 → 新 id"
    for key in ("preview_op_id", "preview_round", "preview_state", "regen_failed_stage"):
        assert key not in second, f"次段不应带父帧的协议键 {key}"

    assert short["id"] == short_id
    assert short["regen_state"] == "error" and short["regen_op_id"] == "op_short", "未拆的帧保留自己的扩展键"


@pytest.mark.asyncio
async def test_split_first_segment_keeps_graphic_spec_none(tmp_path):
    """父帧有 graphic_spec → 首段仍为 None（setdefault 不救回「故意不透传」的字段）。"""
    raw = _raw_storyboard()
    assert raw["frames"][0]["graphic_spec"] == {"title": "原图文卡"}

    disk = await _split(tmp_path, raw)

    assert disk["frames"][0]["graphic_spec"] is None, "graphic_spec 故意不透传，承接扩展键时不得救回"
    assert disk["frames"][0]["visible_characters"] is None, "visible_* 同 graphic_spec 口径"


@pytest.mark.asyncio
async def test_split_keeps_root_pending_regen_frames(tmp_path):
    """根级 pending_regen_frames 拆帧前后不变（updater 只替换 frames）。"""
    raw = _raw_storyboard()
    raw["pending_regen_frames"] = [0, 1]

    disk = await _split(tmp_path, raw)

    assert disk["pending_regen_frames"] == [0, 1]


@pytest.mark.asyncio
async def test_preview_commit_after_split_is_visible_not_silent(tmp_path):
    """首段继承了 id 但指纹变了 → 差异落在输入组 → 提交点走 `input` 分支落可见 error。

    若首段拿的是新 id，在途预览的提交点按 id 找不到帧，会走 `gone` 静默收口——用户看不到任何提示。
    """
    raw = _raw_storyboard()
    parent_before = dict(raw["frames"][0])

    disk = await _split(tmp_path, raw)
    first_after = disk["frames"][0]
    assert first_after["id"] == parent_before["id"], "按 id 找得到帧（不是 gone）"

    before = _preview_commit_fingerprint(parent_before)
    after = _preview_commit_fingerprint(first_after)
    n_input = len(_PREVIEW_FINGERPRINT_INPUT_KEYS)

    assert before != after, "graphic_spec / visible_* 变空 → 指纹必然变"
    assert before[n_input:] == after[n_input:], "视觉三字段继承 → 差异不在视觉组"
    assert before[:n_input] != after[:n_input], "差异落在输入组 → 提交点走 input 分支、落 preview_state=error"
