"""帧稳定身份 PR1b Slice 1d：预览的在途登记与写回按帧 id（2026-12-08 帧身份计划 D4 / D16 / D17）。

修前（计划 §1 #1 #2）：在途登记、提交、错误写回都按 index——在途单帧预览遇到前面的帧被删，提交时
指纹不符而让位、付费图丢弃，「本次预览未应用」写到**邻帧**；批量预览排队中的帧改去处理挪过来的邻帧
（已有图也重新生成，重复扣费）。修后受理、登记、提交、错误写回全部按帧 id：帧在途中被删 → 不写任何
状态、删本次产物。Provider 一律用桩并断言 ``generate_image`` 调用次数。
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from _regen_helpers import frame_id, raw_frame
from test_frame_preview_writeback_isolation import (
    U,
    _dict,
    _frame,
    _make_route_request,
    _old_bytes,
    _png,
    _preview_service,
    _StubImageProvider,
    _upload,
    _write_task,
)

from app.gateway.routers.video_gen import _preview_all_bg
from app.gateway.video_gen.service import PREVIEW_SUPERSEDED_VISUAL_MESSAGE
from app.gateway.video_gen.storyboard import StoryboardFrame

T = "pv_id"
_TAGGED = re.compile(r"^img_\d{4}_[0-9a-f]{32}\.png$")
_YIELD_VISUAL = PREVIEW_SUPERSEDED_VISUAL_MESSAGE


def _pending(i: int) -> StoryboardFrame:
    """待生成帧：有画面描述、没有图。"""
    return StoryboardFrame(index=i, narration=f"旁白{i}", image_prompt=f"p{i}", duration=2.0)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    """隔离角色 / 锚图 / i2i 提示 helper；信号量与在途表每用例重置。"""
    from app.gateway.routers import video_gen as router
    from app.gateway.video_gen import service as svc_mod

    monkeypatch.setattr(svc_mod, "_inject_project_character_context", lambda *a, **k: None)
    monkeypatch.setattr(svc_mod, "_warn_if_image_provider_not_i2i", lambda *a, **k: None)
    monkeypatch.setattr(svc_mod, "_character_ref_paths_from_payload", lambda p: None)
    svc_mod._reset_preview_sem_for_test()
    for table in (router._preview_inflight, router._regen_inflight, router._regen_visual_inflight, router._preview_all_running):
        table.clear()
    yield
    svc_mod._reset_preview_sem_for_test()
    for table in (router._preview_inflight, router._regen_inflight, router._regen_visual_inflight, router._preview_all_running):
        table.clear()


async def _preview(svc, task_id: str, idx: int, fid: str | None):
    """经路由入口发起单帧预览（带 ``X-Frame-Id``；fid=None 表示旧客户端不带头）。"""
    from app.gateway.routers.video_gen import preview_frame_visual

    return await asyncio.wait_for(preview_frame_visual(_make_route_request(svc), task_id, idx, x_frame_id=fid), 5)


async def _settle(table: dict, key: tuple) -> None:
    """等在途条目的后台任务结束。"""
    entry = table.get(key)
    if entry is not None and entry.task is not None:
        await asyncio.wait_for(asyncio.shield(entry.task), 5)


def _tagged_files(task_dir: Path) -> list[str]:
    return sorted(p.name for p in (task_dir / "visuals").glob("img_*") if _TAGGED.match(p.name))


# ── 单帧预览：在途期间增删帧 ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_inflight_preview_survives_earlier_frame_delete(tmp_path):
    """对帧 2（id X）发起预览，桩挂起期间删掉帧 0，再放行 → id X 的帧（现在是第 2 镜）拿到新
    ``visual_url``、``preview_state == done``；现在 index 2 上的那帧没有 ``preview_error`` /
    ``preview_state``；``(task, X)`` 已出登记。修前：提交按 index 让位，错误写到邻帧。"""
    from app.gateway.routers.video_gen import _preview_inflight

    task_dir = _write_task(tmp_path, T, [_frame(i) for i in range(4)], {})
    provider = _StubImageProvider(gate=True)
    svc = _preview_service(tmp_path, provider)
    fid = frame_id(task_dir, 2)

    resp = await _preview(svc, T, 2, fid)
    assert resp["status"] == "started" and resp["started_at"]
    await asyncio.wait_for(provider.entered.wait(), 5)
    assert _preview_inflight[(T, fid)].frame_index == 2, "在途登记按 (task, frame id) 键"

    await svc._delete_frame(T, U, 0)  # 另一个标签页删掉帧 0
    provider.release.set()
    await _settle(_preview_inflight, (T, fid))

    assert provider.calls == ["p2"], "Provider 只被调用一次"
    f = raw_frame(task_dir, fid)
    assert f["index"] == 1 and f["visual_url"] == _png(1) and f["preview_state"] == "done", "结果落在原帧上"
    assert f["local_visual_path"] and (task_dir / f["local_visual_path"]).exists()
    now_at_2 = _dict(task_dir)["frames"][2]
    assert "preview_error" not in now_at_2 and "preview_state" not in now_at_2, "现在 index 2 上的那帧不被写入"
    assert not any("preview_error" in fr for fr in _dict(task_dir)["frames"]), "任何帧都没有本次写入的错误"
    assert (T, fid) not in _preview_inflight, "完成后出登记"


@pytest.mark.asyncio
async def test_deleted_target_writes_nothing_and_drops_artifact(tmp_path):
    """生成途中删掉目标帧 → 任何帧都没有本次写入的 ``preview_error``；本次本地化的文件已删除。"""
    from app.gateway.routers.video_gen import _preview_inflight

    task_dir = _write_task(tmp_path, T, [_frame(0), _frame(1)], {})
    provider = _StubImageProvider(gate=True)
    svc = _preview_service(tmp_path, provider)
    fid = frame_id(task_dir, 1)

    assert (await _preview(svc, T, 1, fid))["status"] == "started"
    await asyncio.wait_for(provider.entered.wait(), 5)
    await svc._delete_frame(T, U, 1)
    provider.release.set()
    await _settle(_preview_inflight, (T, fid))

    assert provider.calls == ["p1"]
    assert raw_frame(task_dir, fid) is None
    assert not any("preview_error" in fr or fr.get("preview_state") == "error" for fr in _dict(task_dir)["frames"]), "错误不得写到任何帧"
    assert _tagged_files(task_dir) == [], "本次产物已删除"


# ── 批量预览：排队中的帧按 id 跟随 ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_bulk_preview_queued_frames_follow_ids_after_delete(tmp_path):
    """并发 1：5 帧中帧 1 已有图，其余 4 帧待生成。第一张（帧 2）挂起时删掉仍在排队的帧 0 →
    ``generate_image`` 总调用次数 == 3（存活的待生成帧数），各帧拿到**自己提示词**那张图，帧 1 的
    ``visual_url`` 不变、不被重新生成。修前按 index 重读：index 0 落到挪过来的帧 1（已有图也重生成、
    覆盖原图），帧 2 的结果写到挪过来的帧 3 上。"""
    task_dir = _write_task(tmp_path, T, [_pending(0), _frame(1), _pending(2), _pending(3), _pending(4)], {"visuals/img_0001.png": _old_bytes(1)})
    provider = _StubImageProvider(gate=True)
    svc = _preview_service(tmp_path, provider)
    svc._config.preview_all_concurrency = 1
    fids = [frame_id(task_dir, i) for i in range(5)]

    bg = asyncio.create_task(_preview_all_bg(svc, T, [fids[2], fids[0], fids[3], fids[4]], U))
    await asyncio.wait_for(provider.entered.wait(), 5)
    assert provider.calls == ["p2"], "第一张在 Provider 里挂起，其余 3 帧在并发闸外排队"
    await svc._delete_frame(T, U, 0)
    provider.release.set()
    await asyncio.wait_for(bg, 5)

    assert provider.calls == ["p2", "p3", "p4"], f"只生成存活的待生成帧：{provider.calls}"
    for fid, n in ((fids[2], 1), (fids[3], 2), (fids[4], 3)):
        f = raw_frame(task_dir, fid)
        assert f["visual_url"] == _png(n) and f["preview_state"] == "done", f"帧 {fid[:6]} 应拿到自己提示词那张图"
    assert raw_frame(task_dir, fids[0]) is None
    assert raw_frame(task_dir, fids[1])["visual_url"] == "http://old/1.png", "已有图的帧不被重新生成、不被覆盖"
    referenced = {fr["local_visual_path"] for fr in _dict(task_dir)["frames"]}
    assert sorted(p.name for p in (task_dir / "visuals").glob("img_*") if _TAGGED.match(p.name)) == sorted(Path(x).name for x in referenced if x), "无孤儿产物"


# ── 终态写入守卫：帧上 op_id ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_preview_terminal_write_skipped_when_op_id_differs(tmp_path):
    """帧上 ``preview_op_id`` 被换成别的值（被更新的一轮取代）后再写终态 → 不生效：视觉三字段不动、
    不写错误、本次产物删除。"""
    from app.gateway.routers.video_gen import _preview_inflight
    from app.gateway.video_gen.storyboard import find_frame_by_id

    task_dir = _write_task(tmp_path, T, [_frame(0)], {})
    provider = _StubImageProvider(gate=True)
    svc = _preview_service(tmp_path, provider)
    fid = frame_id(task_dir, 0)

    assert (await _preview(svc, T, 0, fid))["status"] == "started"
    await asyncio.wait_for(provider.entered.wait(), 5)
    assert raw_frame(task_dir, fid)["preview_op_id"], "开轮时把本轮 op_id 写在帧上"

    await svc._update_storyboard(task_dir, lambda d: find_frame_by_id(d, fid).__setitem__("preview_op_id", "a-newer-round"))
    provider.release.set()
    await _settle(_preview_inflight, (T, fid))

    f = raw_frame(task_dir, fid)
    assert f["visual_url"] == "http://old/0.png" and f["local_visual_path"] is None, "终态没写：仍是上一轮的视觉"
    assert not f.get("preview_error"), "不写错误"
    assert _tagged_files(task_dir) == [], "被取代的一轮，产物删除"
    assert provider.calls == ["p0"]


@pytest.mark.asyncio
async def test_preview_terminal_write_proceeds_when_op_key_missing(tmp_path):
    """在途期间整表替换 ``data["frames"]`` 抹掉 ``preview_op_id``（草稿期拆帧写盘的形态，D17）→
    终态照常提交（与修前一致），不因 op 键缺失被静默丢弃。"""
    from app.gateway.routers.video_gen import _preview_inflight

    task_dir = _write_task(tmp_path, T, [_frame(0)], {})
    provider = _StubImageProvider(gate=True)
    svc = _preview_service(tmp_path, provider)
    fid = frame_id(task_dir, 0)

    assert (await _preview(svc, T, 0, fid))["status"] == "started"
    await asyncio.wait_for(provider.entered.wait(), 5)

    def _wholesale_replace(data: dict) -> None:
        data["frames"] = [{k: v for k, v in f.items() if not k.startswith("preview_")} for f in data["frames"]]

    await svc._update_storyboard(task_dir, _wholesale_replace)
    assert "preview_op_id" not in raw_frame(task_dir, fid)
    provider.release.set()
    await _settle(_preview_inflight, (T, fid))

    f = raw_frame(task_dir, fid)
    assert f["visual_url"] == _png(1) and f["preview_state"] == "done" and "preview_error" not in f, "op 键缺失 → 继续，付费结果照常提交"
    assert f["local_visual_path"] and (task_dir / f["local_visual_path"]).exists()


# ── 提交点指纹复核保留（D16）：预览在途时对同帧上传 ─────────────────────────


@pytest.mark.asyncio
async def test_upload_during_preview_is_not_overwritten(tmp_path):
    """预览挂起时对同一帧上传 → 上传的三字段保留、预览不覆盖、``preview_state == error``、文案为
    「画面已被其他操作更新，本次预览未应用」。按 id 定位取代的是指纹复核原来的 index 语义，不是它本身。"""
    from app.gateway.routers.video_gen import _preview_inflight, upload_frame_visual

    task_dir = _write_task(tmp_path, T, [_frame(0, "visuals/img_0000.png")], {"visuals/img_0000.png": _old_bytes(0)})
    provider = _StubImageProvider(gate=True)
    svc = _preview_service(tmp_path, provider, status="ready")
    fid = frame_id(task_dir, 0)

    assert (await _preview(svc, T, 0, fid))["status"] == "started"
    await asyncio.wait_for(provider.entered.wait(), 5)
    up = await upload_frame_visual(_make_route_request(svc), T, 0, file=_upload(), x_frame_id=fid)
    assert up["ok"] is True
    provider.release.set()
    await _settle(_preview_inflight, (T, fid))

    f = raw_frame(task_dir, fid)
    assert f["local_visual_path"] == up["path"] and f["visual_url"] is None and (task_dir / up["path"]).exists(), "上传结果须保留"
    assert f["preview_state"] == "error" and f["preview_error"] == _YIELD_VISUAL
    assert _tagged_files(task_dir) == [], "让位的预览文件须删除"
    assert provider.calls == ["p0"]


# ── 旧分镜 × 任务级管线在途：补 id 被锁内复核放弃 → 409 ─────────────────────


@pytest.mark.asyncio
async def test_preview_legacy_storyboard_while_pipeline_active_is_409_not_500(tmp_path):
    """旧分镜（无帧 id）+ 任务级管线在途：补 id 的写盘被锁内复核放弃（PR #99 评审第 2 轮），预览入口须 409
    「任务正在合成中」且不写盘、不调 Provider、不登记——不得带着缺 id 的分镜往下走（``frame["id"]``
    KeyError → 500）。"""
    from fastapi import HTTPException

    from app.gateway.routers.video_gen import _preview_inflight, preview_frame_visual

    task_dir = _write_task(tmp_path, T, [_frame(0)], {})
    sb_path = task_dir / "storyboard.json"
    legacy = _dict(task_dir)
    for f in legacy["frames"]:
        f.pop("id", None)
    sb_path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    before = sb_path.read_bytes()
    provider = _StubImageProvider()
    svc = _preview_service(tmp_path, provider)
    blocker = asyncio.create_task(asyncio.sleep(30))
    svc._active_tasks = {T: blocker}  # 模拟 recompose / render 在跑
    try:
        with pytest.raises(HTTPException) as ei:
            await asyncio.wait_for(preview_frame_visual(_make_route_request(svc), T, 0), 5)
        assert ei.value.status_code == 409 and "任务正在合成中" in ei.value.detail
    finally:
        blocker.cancel()

    assert sb_path.read_bytes() == before, "管线在途时不得写盘（composing 期 worker 直接改写本文件）"
    assert provider.calls == [] and not _preview_inflight, "被拒的预览不调 Provider、不登记"


# ── 旧客户端：不带头照常工作 ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_preview_without_frame_id_still_works_and_gets_frame_id(tmp_path):
    """不带头（旧前端）：按 index 受理，但登记键与写回仍是帧 id；响应仍是 ``started`` + ``started_at``。"""
    from app.gateway.routers.video_gen import _preview_inflight

    task_dir = _write_task(tmp_path, T, [_frame(0), _frame(1)], {})
    provider = _StubImageProvider()
    svc = _preview_service(tmp_path, provider)

    resp = await _preview(svc, T, 1, None)

    assert resp["status"] == "started" and resp["started_at"]
    fid = frame_id(task_dir, 1)
    await _settle(_preview_inflight, (T, fid))
    assert raw_frame(task_dir, fid)["visual_url"] == _png(1) and raw_frame(task_dir, fid)["preview_state"] == "done"
    assert raw_frame(task_dir, frame_id(task_dir, 0))["visual_url"] == "http://old/0.png"
    assert (T, fid) not in _preview_inflight


# ── 终态守卫②只认「仍在途的更新一轮」：帧上残留的旧 op_id 不算 ──────────────


class _FailOnceProvider(_StubImageProvider):
    """第一次调用抛错，之后成功（上一轮失败 → 重试）。"""

    async def generate_image(self, prompt, **kwargs):  # noqa: ANN001, ANN003
        if not self.calls:
            self.calls.append(prompt)
            raise RuntimeError("ark 429")
        return await super().generate_image(prompt, **kwargs)


@pytest.mark.asyncio
async def test_bulk_retry_recovers_frame_with_stale_op_from_failed_single_preview(tmp_path):
    """单帧预览失败会在帧上留下那一轮的 ``preview_op_id``（state=error、无图）。用户点「失败重试」走批量——批量
    不写 running，本轮 op_id 与帧上残留的不同是常态；终态守卫只认「仍在途的更新一轮」，不得把付费结果当成被取代
    而丢弃、也不得连错误都不写（那会让这一帧永远出不了图）。"""
    from app.gateway.routers.video_gen import _preview_inflight

    task_dir = _write_task(tmp_path, T, [_pending(0)], {})
    provider = _FailOnceProvider()
    svc = _preview_service(tmp_path, provider)
    fid = frame_id(task_dir, 0)

    assert (await _preview(svc, T, 0, fid))["status"] == "started"
    await _settle(_preview_inflight, (T, fid))
    failed = raw_frame(task_dir, fid)
    assert failed["preview_state"] == "error" and failed["preview_op_id"] and not failed.get("visual_url"), "前提：失败的一轮把 op_id 留在帧上"
    assert "RuntimeError" in failed["preview_error"]

    await asyncio.wait_for(_preview_all_bg(svc, T, [fid], U), 5)

    f = raw_frame(task_dir, fid)
    assert f["preview_state"] == "done" and f["visual_url"] and f["local_visual_path"], "批量重试须出图"
    assert f["preview_op_id"] != failed["preview_op_id"], "帧上换成本轮（批量生成）的 op_id"
    assert provider.calls == ["p0", "p0"], "两次生成：一次失败、一次成功"


@pytest.mark.asyncio
async def test_bulk_retry_recovers_frame_with_stale_running(tmp_path):
    """崩溃滞留的 running（带上一轮 op_id、已过 10 分钟折算线）不是在途轮次：批量重试照常提交。"""
    from datetime import UTC, datetime, timedelta

    from app.gateway.video_gen.storyboard import find_frame_by_id

    task_dir = _write_task(tmp_path, T, [_pending(0)], {})
    stale_at = (datetime.now(UTC) - timedelta(minutes=11)).isoformat()
    svc = _preview_service(tmp_path, _StubImageProvider())
    fid = frame_id(task_dir, 0)
    await svc._update_storyboard(task_dir, lambda d: find_frame_by_id(d, fid).update({"preview_state": "running", "preview_state_at": stale_at, "preview_op_id": "k-crashed"}))

    await asyncio.wait_for(_preview_all_bg(svc, T, [fid], U), 5)

    f = raw_frame(task_dir, fid)
    assert f["preview_state"] == "done" and f["visual_url"] and f["preview_op_id"] != "k-crashed"


# ── 脏帧标记用提交时的 index ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_preview_dirty_marks_commit_time_index(tmp_path):
    """ready 任务：生成期间前面的帧被删 → dirty 标在提交时该帧的当前 index，而不是进并发闸时读到的旧 index
    （后者会把脏帧标记打到挪过来的邻帧上，重新合成的增量漏掉真正换图的帧）。"""
    from app.gateway.routers.video_gen import _preview_inflight

    task_dir = _write_task(tmp_path, T, [_frame(0), _frame(1)], {})
    provider = _StubImageProvider(gate=True)
    svc = _preview_service(tmp_path, provider, status="ready")
    fid = frame_id(task_dir, 1)

    assert (await _preview(svc, T, 1, fid))["status"] == "started"
    await asyncio.wait_for(provider.entered.wait(), 5)
    await svc._delete_frame(T, U, 0)
    provider.release.set()
    await _settle(_preview_inflight, (T, fid))

    f = raw_frame(task_dir, fid)
    assert f["index"] == 0 and f["visual_url"] == _png(1) and f["preview_state"] == "done"
    svc.repo.add_dirty_frame.assert_awaited_once_with(T, 0), "dirty 标在提交时目标帧的 index"
