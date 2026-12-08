"""帧稳定身份 PR1b Slice 1e：重生与批量配音的在途登记按帧 id（2026-12-08 帧身份计划 D4）。

受理按 ``X-Frame-Id`` 解析出帧，在途登记的键是 ``(task_id, frame_id)``；重生后台的内部逻辑（音频拼接、
``pending_regen_frames``、``dirty_frames``、文件名）继续按 index（依据是计划 §1 的不变量 + 结构编辑的
「重生在途 → 409」加固）。
"""

from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from _regen_helpers import frame_id, raw_frame
from fastapi import HTTPException
from test_frame_preview_writeback_isolation import _StubImageProvider
from test_frame_regenerate_target_outcome import U, _make_route_request, _make_service, _ready_task, _route_svc, _stage_error, _task_dir

from app.gateway.routers.video_gen import (
    RegenerateFrameRequest,
    _preview_inflight,
    _regen_inflight,
    _regen_visual_inflight,
    preview_frame_visual,
    regenerate_all_audio,
    regenerate_frame,
)
from app.gateway.video_gen.service import _reset_preview_sem_for_test
from app.gateway.video_gen.storyboard import find_frame_by_id

T = "rg_id"
_OP_ID = re.compile(r"^[0-9a-f]{32}$")


def _ready_service(tmp_path, *, n: int = 3):
    """n 镜 ready 任务 + 真 service；返回 (task_dir, svc, frame_ids)。"""
    task_dir = _task_dir(tmp_path, T, "ai_image", n=n)
    svc = _make_service(tmp_path)
    svc.repo.get = AsyncMock(return_value=_ready_task("ai_image"))
    svc.repo.update = AsyncMock()
    svc.repo.add_dirty_frame = AsyncMock()
    svc.repo.clear_dirty_frames = AsyncMock()
    _route_svc(svc, "ai_image")
    return task_dir, svc, [frame_id(task_dir, i) for i in range(n)]


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    from app.gateway.video_gen import service as svc_mod

    monkeypatch.setattr(svc_mod, "_inject_project_character_context", lambda *a, **k: None)
    monkeypatch.setattr(svc_mod, "_warn_if_image_provider_not_i2i", lambda *a, **k: None)
    monkeypatch.setattr(svc_mod, "_character_ref_paths_from_payload", lambda p: None)
    _reset_preview_sem_for_test()
    for table in (_preview_inflight, _regen_inflight, _regen_visual_inflight):
        table.clear()
    yield
    _reset_preview_sem_for_test()
    for table in (_preview_inflight, _regen_inflight, _regen_visual_inflight):
        table.clear()


async def _settle(table: dict, key: tuple) -> None:
    entry = table.get(key)
    if entry is not None and entry.task is not None:
        await asyncio.wait_for(asyncio.shield(entry.task), 5)


@pytest.mark.asyncio
async def test_regenerate_resolves_frame_id_and_writes_state_by_id(tmp_path):
    """路径 index 是错的（0），带头 → 按 id 受理：running 写在帧 1 上、登记键是 ``(task, frame id)``；
    帧 0 不被碰；结束后出登记。"""
    task_dir, svc, fids = _ready_service(tmp_path)
    svc._regenerate_frame = AsyncMock(side_effect=_stage_error("visual", "provider down"))

    resp = await regenerate_frame(_make_route_request(svc), T, 0, body=RegenerateFrameRequest(mode="visual_only"), x_frame_id=fids[1])

    assert resp["status"] == "started" and resp["mode"] == "visual_only" and resp["started_at"]
    entry = _regen_inflight[(T, fids[1])]
    assert entry.frame_id == fids[1] and entry.frame_index == 1 and entry.op_id
    running = raw_frame(task_dir, fids[1])
    assert running["regen_state"] == "running" and running["regen_op_id"] == entry.op_id, "开轮时把本轮 op_id 写在帧上"
    assert running["visual_committed"] is False
    assert "regen_state" not in raw_frame(task_dir, fids[0]), "路径 index 指向的帧 0 不被碰"
    assert (T, fids[0]) not in _regen_inflight and (T, fids[1]) in _regen_visual_inflight

    await _settle(_regen_inflight, (T, fids[1]))

    done = raw_frame(task_dir, fids[1])
    assert done["regen_state"] == "error" and done["regen_failed_stage"] == "visual", "终态按 id 写回同一帧"
    assert (T, fids[1]) not in _regen_inflight and (T, fids[1]) not in _regen_visual_inflight, "结束后出登记"


@pytest.mark.asyncio
async def test_regenerate_all_audio_registers_frame_ids(tmp_path):
    """批量配音：登记键都是 ``(task, frame_id)``，op_ids 覆盖全部目标帧（键为 frame id）；逐帧摘登记。"""
    _, svc, fids = _ready_service(tmp_path)
    captured: dict = {}

    async def _capture(task_id, user_id, op_ids):
        captured["args"] = (task_id, user_id, op_ids)
        return {"regenerated": len(op_ids), "failed_frames": [], "skipped_frames": []}

    svc.regenerate_all_audio = _capture

    resp = await asyncio.wait_for(regenerate_all_audio(_make_route_request(svc), T), 5)

    assert resp["status"] == "started" and resp["frames"] == [0, 1, 2]
    assert {k for k in _regen_inflight if k[0] == T} == {(T, f) for f in fids}, "登记键按帧 id"
    await asyncio.wait_for(asyncio.shield(_regen_inflight[(T, fids[0])].task), 5)
    op_ids = captured["args"][2]
    assert captured["args"][:2] == (T, U)
    assert set(op_ids) == set(fids) and all(_OP_ID.match(v) for v in op_ids.values()), "op_ids 覆盖全部目标帧"
    assert not any(k[0] == T for k in _regen_inflight), "结束后全部出登记"


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True], ids=["done", "error"])
async def test_regen_terminal_write_skipped_when_op_id_differs(tmp_path, fails):
    """重生通道的终态守卫②（计划 §3.4：重生只走 ①②，没有指纹复核）：在途期间帧上 ``regen_op_id`` 被换成别的值
    （被更新的一轮取代）后再写终态——成功与失败两条路径都不写，帧上仍是换上去的那一轮；结束后照样出登记。"""
    task_dir, svc, fids = _ready_service(tmp_path)
    gate = asyncio.Event()

    async def _finish(*args, **kwargs):
        await gate.wait()
        if fails:
            raise _stage_error("visual", "provider down")
        return {"frame_index": 1}

    svc._regenerate_frame = _finish
    assert (await regenerate_frame(_make_route_request(svc), T, 1, body=RegenerateFrameRequest(mode="visual_only"), x_frame_id=fids[1]))["status"] == "started"
    assert raw_frame(task_dir, fids[1])["regen_op_id"] == _regen_inflight[(T, fids[1])].op_id

    await svc._update_storyboard(task_dir, lambda d: find_frame_by_id(d, fids[1]).__setitem__("regen_op_id", "a-newer-round"))
    gate.set()
    await _settle(_regen_inflight, (T, fids[1]))

    f = raw_frame(task_dir, fids[1])
    assert f["regen_state"] == "running" and f["regen_op_id"] == "a-newer-round", "终态没写：仍是换上去的那一轮"
    assert "regen_error" not in f and f["visual_committed"] is False, "失败路径也不得写错误终态"
    assert (T, fids[1]) not in _regen_inflight, "结束后照样出登记"


@pytest.mark.asyncio
async def test_preview_regen_visual_mutual_exclusion_keyed_by_frame_id(tmp_path):
    """同一个 id 的画面重生与预览互斥 409（双向），不同帧互不影响。"""
    task_dir, svc, fids = _ready_service(tmp_path)
    gate = asyncio.Event()

    async def _blocked(*args, **kwargs):
        await gate.wait()

    svc._regenerate_frame = _blocked
    provider = _StubImageProvider(gate=True)
    svc._providers = SimpleNamespace(make_ai_image=lambda name: provider)
    req = _make_route_request(svc)

    assert (await regenerate_frame(req, T, 1, body=RegenerateFrameRequest(mode="visual_only"), x_frame_id=fids[1]))["status"] == "started"

    # 同帧预览 → 409，不调 Provider
    with pytest.raises(HTTPException) as same:
        await preview_frame_visual(req, T, 1, x_frame_id=fids[1])
    assert same.value.status_code == 409 and "重新生成画面" in same.value.detail
    assert provider.calls == []

    # 不同帧的预览不受影响
    assert (await preview_frame_visual(req, T, 2, x_frame_id=fids[2]))["status"] == "started"
    await asyncio.wait_for(provider.entered.wait(), 5)

    # 反向：帧 2 的预览在途 → 帧 2 的画面重生 409
    with pytest.raises(HTTPException) as reverse:
        await regenerate_frame(req, T, 2, body=RegenerateFrameRequest(mode="visual_only"), x_frame_id=fids[2])
    assert reverse.value.status_code == 409 and "生成预览图" in reverse.value.detail
    assert "regen_state" not in raw_frame(task_dir, fids[2]), "被拒的重生不写 running"
    assert (T, fids[2]) not in _regen_inflight, "被拒的重生不留登记"

    gate.set()
    provider.release.set()
    await _settle(_regen_inflight, (T, fids[1]))
    await _settle(_preview_inflight, (T, fids[2]))
    assert raw_frame(task_dir, fids[2])["preview_state"] == "done"
