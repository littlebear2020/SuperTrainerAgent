"""单镜画面独立重生（2026-12-03 分镜画面独立重生与预览竞态治理计划 PR1 Task 1）。

修前复现（计划 §2.1）：``_regenerate_frame`` 的 H7 段按旧 ``local_visual_path`` 相等，把目标帧的新路径传播给
共享同一文件的其他帧（拆帧继承的子帧、遗留 image_reuse 冻结帧、共享 i2v 首帧图的帧）并标 dirty——
用户连续重生 10、20 后两镜同图。本文件先固定 RED：单镜视觉操作只改变目标帧的素材引用与文件，
非目标帧的视觉三字段 / regen 字段 / ``visual_committed`` / dirty / Provider 调用一律不变；
旧文件按全帧引用检查后才清理（兄弟帧仍引用 → 保留；最后引用迁走 → 删除）。

现有图片桩所有帧返回同一字节（``_NEW_PNG``），「路径不同」与「内容不同」必须分别断言——
本文件的 ``_UniqueImageProvider`` 按调用序号产出互异字节。
"""

import base64
import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from _regen_helpers import frame_id, inflight_op
from test_frame_regenerate_target_outcome import (
    VOICE,
    U,
    _make_service,
    _OkVideoProvider,
    _old_bytes,
    _ready_task,
    _use_real_source,
    _video_localize_stub,
)

from app.gateway.video_gen.storyboard import Storyboard, StoryboardConfig, StoryboardFrame

_KEYS = ("visual_url", "local_visual_path", "visual_type", "regen_state", "regen_state_at", "visual_committed")
_UPLOAD_BYTES = b"\x89PNG-upload" + b"\x02" * 600


class _UniqueImageProvider:
    """每次 ``generate_image`` 返回互异字节的 data URI（``_localize_image`` 直接解码落盘）。"""

    def __init__(self) -> None:
        self.calls = 0

    async def generate_image(self, prompt, **kwargs):  # noqa: ANN001, ANN202
        from app.gateway.video_gen.providers.base import ImageRef

        self.calls += 1
        raw = b"\x89PNG" + b"\x01" * 600 + self.calls.to_bytes(4, "big")
        return ImageRef(url="data:image/png;base64," + base64.b64encode(raw).decode(), width=1080, height=1920)


def _image_frame(i: int, rel: str, *, visual_type: str = "image", url: str | None = None) -> StoryboardFrame:
    return StoryboardFrame(index=i, narration=f"旁白{i}", image_prompt=f"p{i}", visual_url=url if url is not None else f"http://old/{i}.png", visual_type=visual_type, local_visual_path=rel, duration=2.0)


def _write_task(tmp_path, task_id: str, frames: list[StoryboardFrame], *, task_type: str, files: dict[str, bytes]) -> Path:
    task_dir = tmp_path / U / "tasks" / task_id
    (task_dir / "visuals").mkdir(parents=True)
    for rel, data in files.items():
        (task_dir / rel).write_bytes(data)
    sb = Storyboard(title="t", config=StoryboardConfig(video_type=task_type, width=1080, height=1920, voice_id=VOICE), frames=frames)
    (task_dir / "storyboard.json").write_text(json.dumps(sb.to_dict(), ensure_ascii=False), encoding="utf-8")
    return task_dir


def _shared_pair_task(tmp_path, task_id: str, *, child_type: str) -> Path:
    """两帧共享 ``visuals/img_0000.png``：帧 0 为源（image），帧 1 的 ``visual_type`` 由 child_type 决定
    （image = 拆帧继承的子帧；image_reuse = 遗留冻结帧）。只写一份文件。"""
    frames = [_image_frame(0, "visuals/img_0000.png"), _image_frame(1, "visuals/img_0000.png", visual_type=child_type)]
    return _write_task(tmp_path, task_id, frames, task_type="ai_image", files={"visuals/img_0000.png": _old_bytes(0)})


def _shared_i2v_task(tmp_path, task_id: str) -> Path:
    """ai_video 任务：帧 0/1 都保留同一张预览图作 i2v 首帧（``visual_type=image`` + 同一 ``local_visual_path``）。"""
    frames = [_image_frame(0, "visuals/img_0000.png"), _image_frame(1, "visuals/img_0000.png")]
    files = {"visuals/img_0000.png": _old_bytes(0)}
    for i in (2, 3):
        rel = f"visuals/shot_{i:04d}.mp4"
        frames.append(StoryboardFrame(index=i, narration=f"p{i}", image_prompt=f"p{i}", visual_url=f"http://old/{i}.mp4", visual_type="video", local_visual_path=rel, duration=2.0))
        files[rel] = b"\x00\x00\x00\x18ftypmp42-old" + bytes([i]) * 1024
    return _write_task(tmp_path, task_id, frames, task_type="ai_video", files=files)


def _snapshot(task_dir: Path) -> dict[int, dict]:
    """每帧的视觉三字段、regen 字段、``visual_committed`` 与 ``local_visual_path`` 所指文件的 sha256（缺文件 = None）。"""
    data = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    out: dict[int, dict] = {}
    for f in data["frames"]:
        rel = f.get("local_visual_path")
        path = task_dir / rel if rel else None
        entry = {k: f.get(k) for k in _KEYS}
        entry["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest() if path is not None and path.exists() else None
        out[f["index"]] = entry
    return out


def _assert_only_target_changed(before: dict[int, dict], after: dict[int, dict], *, target: int) -> None:
    """非目标帧全部字段（含文件字节）不变；目标帧落新路径、新字节并 done + committed。"""
    changed = [i for i in before if i != target and before[i] != after[i]]
    assert not changed, f"非目标帧被改写: {[(i, before[i], after[i]) for i in changed]}"
    assert after[target]["local_visual_path"] != before[target]["local_visual_path"], "目标帧须落新路径"
    assert after[target]["sha256"] != before[target]["sha256"], "目标帧须落新字节"
    assert after[target]["regen_state"] == "done" and after[target]["visual_committed"] is True


def _dirty(svc) -> set[tuple[str, int]]:  # noqa: ANN001
    return {c.args for c in svc.repo.add_dirty_frame.await_args_list}


async def _regen(svc, task_id: str, idx: int) -> None:  # noqa: ANN001
    """直接调路由 bg（先例 test_frame_regenerate_target_outcome.py:220-236）；finally 清自己登记的 inflight。"""
    from app.gateway.routers.video_gen import _regen_inflight, _regenerate_frame_bg

    task_dir = Path(svc._storage_dir) / U / "tasks" / task_id
    fid = frame_id(task_dir, idx)  # 帧身份计划 PR1b：在途登记与状态写回按帧 id；bg 内部逻辑仍按 index
    key = (task_id, fid)
    _regen_inflight[key] = inflight_op(task_dir, idx)
    try:
        await _regenerate_frame_bg(svc, task_id, fid, idx, U, mode="visual_only")
    finally:
        _regen_inflight.pop(key, None)


# ── Step 1：用户序列 ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_sequence_9_12_14_19_keeps_each_regenerated_frame_independent(tmp_path):
    """20 镜任务、9/19 共享旧图；依次重生 9→12→14→19：每轮只有目标帧变，9 保持第一轮结果，
    最终 9/19 路径与字节都不同，dirty 恰为四个目标，Provider 恰调 4 次。"""
    svc = _make_service(tmp_path)
    frames, files = [], {}
    for i in range(20):
        src = 9 if i == 19 else i  # 帧 19 拆帧继承帧 9 的图
        rel = f"visuals/img_{src:04d}.png"
        frames.append(_image_frame(i, rel))
        files[rel] = _old_bytes(src)
    task_dir = _write_task(tmp_path, "vg_iso_seq", frames, task_type="ai_image", files=files)
    svc.repo.get = AsyncMock(return_value=_ready_task("ai_image"))
    svc.repo.add_dirty_frame = AsyncMock()
    provider = _UniqueImageProvider()
    _use_real_source(svc, "ai_image", provider)

    before = _snapshot(task_dir)
    assert before[9]["sha256"] == before[19]["sha256"], "夹具前置：9/19 共享旧图"
    round_result: dict[int, dict] = {}
    done_targets: list[int] = []
    for idx in (9, 12, 14, 19):
        await _regen(svc, "vg_iso_seq", idx)
        after = _snapshot(task_dir)
        _assert_only_target_changed(before, after, target=idx)
        done_targets.append(idx)
        assert _dirty(svc) == {("vg_iso_seq", j) for j in done_targets}, "dirty 恰为已重生的目标帧"
        if idx == 9:
            assert (task_dir / "visuals/img_0009.png").exists(), "帧 19 仍引用旧文件 → 第一轮后不得删除"
        round_result[idx] = after[idx]
        before = after

    final = _snapshot(task_dir)
    assert final[9] == round_result[9], "帧 9 须保持第一轮结果"
    assert final[9]["local_visual_path"] != final[19]["local_visual_path"]
    assert final[9]["sha256"] != final[19]["sha256"]
    assert not (task_dir / "visuals/img_0009.png").exists(), "最后一个引用迁走后旧文件才清理"
    assert provider.calls == 4, "非目标帧不得触发 Provider 调用"


# ── Step 2：共享形态参数化（源帧 / 子帧各为目标）─────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [0, 1], ids=["source", "child"])
@pytest.mark.parametrize("shape", ["split_inherit", "legacy_image_reuse"])
async def test_shared_image_pair_regen_only_touches_target(tmp_path, shape, target):
    """(a) 拆帧继承 / (b) 遗留 image_reuse / (c) 目标本身是子帧：非目标视觉三字段、regen 字段、
    visual_committed 完全不变，旧文件字节保留，dirty 只含目标。"""
    svc = _make_service(tmp_path)
    tid = f"vg_iso_{shape}_{target}"
    task_dir = _shared_pair_task(tmp_path, tid, child_type="image" if shape == "split_inherit" else "image_reuse")
    svc.repo.get = AsyncMock(return_value=_ready_task("ai_image"))
    svc.repo.add_dirty_frame = AsyncMock()
    provider = _UniqueImageProvider()
    _use_real_source(svc, "ai_image", provider)
    other = 1 - target
    before = _snapshot(task_dir)
    assert before[0]["sha256"] == before[1]["sha256"], "夹具前置：两帧共享旧图"

    await _regen(svc, tid, target)

    after = _snapshot(task_dir)
    _assert_only_target_changed(before, after, target=target)
    assert after[other]["local_visual_path"] == "visuals/img_0000.png"
    assert (task_dir / "visuals/img_0000.png").read_bytes() == _old_bytes(0), "非目标仍引用旧文件 → 字节必须保留（缓存 segment 由它编码而来）"
    assert _dirty(svc) == {(tid, target)}
    assert provider.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [0, 1], ids=["source", "child"])
async def test_shared_i2v_first_frame_regen_only_touches_target(tmp_path, monkeypatch, target):
    """(d) ai_video：两帧共享同一 i2v 首帧图路径——重生其一，另一帧仍是 image 且引用旧首帧图，文件保留。"""
    svc = _make_service(tmp_path)
    tid = f"vg_iso_i2v_{target}"
    task_dir = _shared_i2v_task(tmp_path, tid)
    svc.repo.get = AsyncMock(return_value=_ready_task("ai_video"))
    svc.repo.add_dirty_frame = AsyncMock()
    _use_real_source(svc, "ai_video", _OkVideoProvider())
    _video_localize_stub(monkeypatch)
    other = 1 - target
    before = _snapshot(task_dir)

    await _regen(svc, tid, target)

    after = _snapshot(task_dir)
    _assert_only_target_changed(before, after, target=target)
    assert after[target]["visual_type"] == "video" and after[target]["local_visual_path"].startswith(f"visuals/shot_{target:04d}_")
    assert after[other]["visual_type"] == "image" and after[other]["local_visual_path"] == "visuals/img_0000.png"
    assert (task_dir / "visuals/img_0000.png").read_bytes() == _old_bytes(0), "非目标仍引用旧首帧图 → 字节必须保留"
    assert _dirty(svc) == {(tid, target)}


# ── Step 3：旧文件与 segment 一致性 ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_old_file_retained_until_last_reference_migrates(tmp_path):
    """源帧重生后旧文件字节保留（兄弟帧仍引用）、只有源帧进 dirty；兄弟帧也重生（最后引用迁走）后旧文件才删除，
    第二轮不改动第一轮结果。"""
    svc = _make_service(tmp_path)
    task_dir = _shared_pair_task(tmp_path, "vg_iso_keep", child_type="image")
    svc.repo.get = AsyncMock(return_value=_ready_task("ai_image"))
    svc.repo.add_dirty_frame = AsyncMock()
    provider = _UniqueImageProvider()
    _use_real_source(svc, "ai_image", provider)
    before = _snapshot(task_dir)

    await _regen(svc, "vg_iso_keep", 0)

    after0 = _snapshot(task_dir)
    _assert_only_target_changed(before, after0, target=0)
    assert after0[1]["local_visual_path"] == "visuals/img_0000.png"
    assert (task_dir / "visuals/img_0000.png").read_bytes() == _old_bytes(0)
    assert _dirty(svc) == {("vg_iso_keep", 0)}

    await _regen(svc, "vg_iso_keep", 1)

    after1 = _snapshot(task_dir)
    assert after1[0] == after0[0], "第二轮不得改动第一轮结果"
    assert after1[1]["local_visual_path"].startswith("visuals/img_0001_")
    assert after1[1]["sha256"] != after0[0]["sha256"]
    assert not (task_dir / "visuals/img_0000.png").exists(), "最后引用迁走后旧 AI 文件清理"
    assert _dirty(svc) == {("vg_iso_keep", 0), ("vg_iso_keep", 1)}
    assert provider.calls == 2


@pytest.mark.asyncio
async def test_shared_user_upload_is_never_deleted(tmp_path):
    """两帧共享用户上传文件：重生其一，兄弟帧的引用不得被改写成新 AI 路径（修前 H7 的跟随只按路径相等、
    不看前缀），上传文件本身原样保留（非 AI 前缀不在清理范围）。"""
    frames = [
        StoryboardFrame(index=0, narration="a", image_prompt="p0", visual_url=None, visual_type="image", local_visual_path="visuals/frame_000.png", duration=2.0),
        StoryboardFrame(index=1, narration="b", image_prompt="p1", visual_url=None, visual_type="image", local_visual_path="visuals/frame_000.png", duration=2.0),
    ]
    svc = _make_service(tmp_path)
    task_dir = _write_task(tmp_path, "vg_iso_upload", frames, task_type="ai_image", files={"visuals/frame_000.png": _UPLOAD_BYTES})
    svc.repo.get = AsyncMock(return_value=_ready_task("ai_image"))
    svc.repo.add_dirty_frame = AsyncMock()
    _use_real_source(svc, "ai_image", _UniqueImageProvider())
    before = _snapshot(task_dir)

    await _regen(svc, "vg_iso_upload", 0)

    after = _snapshot(task_dir)
    _assert_only_target_changed(before, after, target=0)
    assert after[1]["local_visual_path"] == "visuals/frame_000.png"
    assert (task_dir / "visuals/frame_000.png").read_bytes() == _UPLOAD_BYTES
    assert _dirty(svc) == {("vg_iso_upload", 0)}
