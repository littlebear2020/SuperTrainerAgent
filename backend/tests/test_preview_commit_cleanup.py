"""预览提交失败清理 + 存本地失败不标完成（2026-12-04 预览按轮次结案与任务级入口防护计划 Task 4 / D6）。

修前：``_update_storyboard`` 在 storyboard 文件不存在时静默返回，调用方据此继续标 dirty 并返回 URL
（删任务时预览「成功」返回、本地化把 ``visuals/`` 重建出来留孤儿目录；提交抛错时新文件不清理）；
``_localize_image`` 返回 ``None`` 时仍写 ``preview_state="done"``、只留会过期的临时地址。

本文件钉住：未执行（分镜文件不存在）→ 删刚本地化的文件并抛 ``PreviewSupersededError``；抛错 → 删文件再上抛；
存本地失败（D6）→ 不写视觉三字段、保留旧图、落 ``preview_state=error`` + 文案、不标 dirty、不返回 URL；
data URI 半写 → 不残留目标文件。harness 参考 ``test_video_gen_preview_state.py``（``__new__`` + 手设锁/存储目录）。
"""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from _regen_helpers import frame_id


def _write_storyboard(tmp_path, task_id, frames=None):
    task_dir = tmp_path / "test-user-autouse" / "tasks" / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    sb = {
        "title": "t",
        "config": {"video_type": "ai_image", "width": 1080, "height": 1920},
        "frames": frames if frames is not None else [{"index": 0, "narration": "n0", "image_prompt": "p0"}],
    }
    (task_dir / "storyboard.json").write_text(json.dumps(sb), encoding="utf-8")
    return task_dir


def _read_frame(task_dir, index=0):
    data = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    return next(f for f in data["frames"] if f["index"] == index)


def _make_svc(tmp_path, task_id, monkeypatch):
    import asyncio

    from app.gateway.video_gen import service as svc_mod
    from app.gateway.video_gen.service import VideoGenService

    svc = VideoGenService.__new__(VideoGenService)
    svc._storage_dir = str(tmp_path)
    svc._sb_write_lock = asyncio.Lock()
    svc._config = SimpleNamespace(ai_image_provider="seedream")
    svc._active_tasks = {}
    svc.get_task = AsyncMock(return_value=SimpleNamespace(status="draft", payload="{}"))

    class _Repo:
        async def get(self, task_id, user_id=None):
            return SimpleNamespace(status="draft", payload="{}")

        add_dirty_frame = AsyncMock()

    svc.repo = _Repo()

    class _Img:
        async def generate_image(self, prompt, **kwargs):
            return SimpleNamespace(url="http://x/new.png")

    svc._providers = SimpleNamespace(ai_image=_Img(), make_ai_image=lambda name: _Img())
    monkeypatch.setattr(svc_mod, "_inject_project_character_context", lambda *a, **k: None)
    monkeypatch.setattr(svc_mod, "_warn_if_image_provider_not_i2i", lambda *a, **k: None)
    monkeypatch.setattr(svc_mod, "_character_ref_paths_from_payload", lambda p: None)
    svc_mod._reset_preview_sem_for_test()
    return svc, svc_mod


@pytest.fixture(autouse=True)
def _clean_tables():
    from app.gateway.routers import video_gen as router

    for n in ("_preview_inflight", "_regen_inflight", "_preview_all_running", "_regen_visual_inflight", "_task_level_starting"):
        t = getattr(router, n, None)
        if t is not None:
            t.clear()
    yield
    for n in ("_preview_inflight", "_regen_inflight", "_preview_all_running", "_regen_visual_inflight", "_task_level_starting"):
        t = getattr(router, n, None)
        if t is not None:
            t.clear()


@pytest.mark.asyncio
async def test_commit_skipped_when_storyboard_missing_deletes_localized_file_and_raises(tmp_path, monkeypatch):
    """分镜文件在预览生成后被删（整份消失）→ 删刚本地化的文件、抛让位异常、不标 dirty（P6）。"""
    from app.gateway.video_gen.service import PreviewSupersededError
    from app.gateway.video_gen.visual_sources import ai_image as ai_image_mod

    task_dir = _write_storyboard(tmp_path, "pc_missing")
    svc, _ = _make_svc(tmp_path, "pc_missing", monkeypatch)

    async def _localize_then_delete_sb(url, frame, task_dir_, **kwargs):
        rel = "visuals/img_0000_deadbeef.png"
        (task_dir_ / "visuals").mkdir(parents=True, exist_ok=True)
        (task_dir_ / rel).write_bytes(b"new")
        (task_dir_ / "storyboard.json").unlink()  # 生成后被删（整份消失）
        return rel

    monkeypatch.setattr(ai_image_mod, "_localize_image", _localize_then_delete_sb)

    with pytest.raises(PreviewSupersededError) as ei:
        await svc._generate_frame_preview("pc_missing", frame_id(task_dir, 0), "test-user-autouse", op_id="op-pc_missing")

    assert str(ei.value) == "分镜数据已不存在，本次预览未应用"
    assert not (task_dir / "visuals/img_0000_deadbeef.png").exists(), "未执行路径须删除刚本地化的文件"
    svc.repo.add_dirty_frame.assert_not_called()


@pytest.mark.asyncio
async def test_commit_failure_deletes_localized_file_and_reraises(tmp_path, monkeypatch):
    """提交抛错（写盘失败）→ 删除刚本地化的文件并原样上抛（不留孤儿）。"""
    from app.gateway.video_gen.visual_sources import ai_image as ai_image_mod

    task_dir = _write_storyboard(tmp_path, "pc_raise")
    svc, _ = _make_svc(tmp_path, "pc_raise", monkeypatch)

    async def _localize(url, frame, task_dir_, **kwargs):
        rel = "visuals/img_0000_cafebabe.png"
        (task_dir_ / "visuals").mkdir(parents=True, exist_ok=True)
        (task_dir_ / rel).write_bytes(b"new")
        return rel

    async def _boom(target_dir, updater):
        raise OSError("disk full")

    monkeypatch.setattr(ai_image_mod, "_localize_image", _localize)
    svc._update_storyboard = _boom

    with pytest.raises(OSError):
        await svc._generate_frame_preview("pc_raise", frame_id(task_dir, 0), "test-user-autouse", op_id="op-pc_raise")

    assert not (task_dir / "visuals/img_0000_cafebabe.png").exists(), "提交抛错须删除刚本地化的文件"
    svc.repo.add_dirty_frame.assert_not_called()


@pytest.mark.asyncio
async def test_localize_failure_lands_error_keeps_old_visual_and_no_dirty(tmp_path, monkeypatch):
    """存本地失败（D6）：不写视觉三字段、保留旧图、落 preview_state=error + 文案、不标 dirty、不返回 URL。"""
    from app.gateway.video_gen.visual_sources import ai_image as ai_image_mod

    task_dir = _write_storyboard(
        tmp_path,
        "pc_localize_none",
        frames=[
            {
                "index": 0,
                "narration": "n0",
                "image_prompt": "p0",
                "visual_url": "http://old/0.png",
                "local_visual_path": "visuals/img_0000_old.png",
                "visual_type": "image",
            }
        ],
    )
    svc, _ = _make_svc(tmp_path, "pc_localize_none", monkeypatch)

    async def _localize_none(url, frame, task_dir_, **kwargs):
        return None

    monkeypatch.setattr(ai_image_mod, "_localize_image", _localize_none)

    result = await svc._generate_frame_preview("pc_localize_none", frame_id(task_dir, 0), "test-user-autouse", op_id="op-pc_localize_none")

    frame = _read_frame(task_dir)
    assert result is None, "存本地失败不得返回 URL（调用方按失败处理）"
    assert frame.get("visual_url") == "http://old/0.png", "保留旧图"
    assert frame.get("local_visual_path") == "visuals/img_0000_old.png"
    assert frame.get("visual_type") == "image"
    assert frame.get("preview_state") == "error"
    assert frame.get("preview_error") == "预览图已生成但保存到本地失败，请重试"
    svc.repo.add_dirty_frame.assert_not_called()


@pytest.mark.asyncio
async def test_localize_data_uri_write_failure_leaves_no_partial_file(tmp_path, monkeypatch):
    """data URI 写盘半写抛错 → 返回 None 且目标文件不残留。"""
    from app.gateway.video_gen.visual_sources.ai_image import _localize_image
    from app.gateway.video_gen.visual_sources.base import tagged_visual_name

    task_dir = tmp_path / "task"
    task_dir.mkdir()
    rel = tagged_visual_name("img", 0, "t1", ".png")

    def _half_write_then_raise(self, data):  # noqa: ANN001
        Path(self).parent.mkdir(parents=True, exist_ok=True)
        with open(self, "wb") as fh:
            fh.write(data[:8])  # 半写
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_bytes", _half_write_then_raise)

    out = await _localize_image(
        "data:image/png;base64," + "iVBORw0KGgo=",
        SimpleNamespace(index=0),
        task_dir,
        asset_tag="t1",
    )

    assert out is None
    assert not (task_dir / rel).exists(), "半写残片须删除"
