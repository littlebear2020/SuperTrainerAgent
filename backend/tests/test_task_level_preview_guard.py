"""任务级入口与预览入口双向原子 admission（2026-12-04 预览按轮次结案与任务级入口防护计划 Task 1 / D11）。

修前任务级三入口（/recompose、/re-render、/render）的预检只查 ``_regen_inflight``、/render 无预检，预览两入口只在入口读
一次任务状态——互相看不到对方：批量预览没跑完就点「开始渲染」，被草稿渲染跳过的帧在成片里变成占位黑场；重合成通过预检
后、在远程探测期间被预览插入，同样产出旧 payload。本文件经真实路由钉住两个方向：预览在途 → 任务级入口 409（文案说清
在等哪几镜）；任务级管线启动中/在途 → 预览入口 409；被拒请求不留登记、不启动管线。``audio_only`` 与批量配音不进新 guard
（批量配音仍被既有 ``_regen_inflight`` 预检按原文案拒绝）。

全部登记都是单 Gateway 进程内结构（``_preview_inflight`` / ``_preview_all_running`` / ``_task_level_starting`` /
``svc._active_tasks``），``GATEWAY_WORKERS`` 调大即同时失效。时序一律用 Event 挂起，不靠 sleep 猜。
"""

import asyncio
from unittest.mock import AsyncMock

import pytest
from _regen_helpers import inflight_op
from fastapi import HTTPException
from test_frame_regenerate_target_outcome import _make_route_request
from test_frame_visual_operation_conflicts import _drain, _fr, _GateProvider, _GateTTS, _k, _svc

_WAIT = 5
PIPELINE_ACTIVE = "任务正在合成中，请等待完成后再生成预览图"
REGEN_IN_FLIGHT_RECOMPOSE = "有帧正在重新生成，请等待完成后再重新合成"
REGEN_IN_FLIGHT_RERENDER = "有帧正在重新生成，请等待完成后再重新生成画面"
REGEN_IN_FLIGHT_RENDER = "有帧正在重新生成，请等待完成后再开始渲染"  # 2026-12-09 复核批 H1：/render 补上在途重生预检
# (入口, 用户向动词)
_ENTRIES = (("recompose", "重新合成"), ("re-render", "重新生成画面"), ("render", "开始渲染"))


@pytest.fixture(autouse=True)
def _clean_tables(monkeypatch):
    """清五张 inflight 表 + 隔离角色/锚图 helper + 重建并发闸单例。"""
    from app.gateway.routers import video_gen as router
    from app.gateway.video_gen import service as svc_mod

    # 不做 getattr 兜底（2026-12-07 加固批 T-2）：路由若删掉 / 改名了任务级标记，兜底会让清理静默跳过、
    # 下面所有 `tid not in _starting()` 断言对空集恒真——属性不在就让它在本夹具里直接 AttributeError。
    names = ("_preview_inflight", "_regen_inflight", "_preview_all_running", "_regen_visual_inflight", "_task_level_starting")
    tables = [getattr(router, n) for n in names]
    for t in tables:
        t.clear()
    monkeypatch.setattr(svc_mod, "_inject_project_character_context", lambda *a, **k: None)
    monkeypatch.setattr(svc_mod, "_warn_if_image_provider_not_i2i", lambda *a, **k: None)
    monkeypatch.setattr(svc_mod, "_character_ref_paths_from_payload", lambda p: None)
    svc_mod._reset_preview_sem_for_test()
    yield
    for t in tables:
        t.clear()
    svc_mod._reset_preview_sem_for_test()


def _starting() -> set:
    """路由的任务级「启动中」标记。直接访问：属性不存在就让用例在各自断言点 AttributeError，不退回空集。"""
    from app.gateway.routers import video_gen as router

    return router._task_level_starting


def _stub_task_level(svc, *, side_effect=None) -> AsyncMock:
    """三入口的 service 调用统一桩：默认立即返回 {"ok": True}；side_effect 可挂起。返回同一个 AsyncMock 便于计数。"""
    stub = AsyncMock(side_effect=side_effect, return_value={"ok": True})
    svc.recompose_task = stub
    svc.re_render_task = stub
    svc.resume_draft = stub
    return stub


async def _call_entry(name: str, req, task_id: str):
    from app.gateway.routers.video_gen import RenderRequest, re_render_task, recompose_task, render_from_draft

    if name == "recompose":
        return await recompose_task(req, task_id)
    if name == "re-render":
        return await re_render_task(req, task_id)
    return await render_from_draft(req, task_id, RenderRequest())


def _slug(entry: str) -> str:
    return "tl_" + entry.replace("-", "_")


# ── (a)(b) 正向：预览在途 → 任务级入口 409 ─────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("entry,verb", _ENTRIES)
async def test_task_level_entry_rejected_while_frame_preview_in_flight(tmp_path, entry, verb):
    """单帧预览在途 → 入口 409、文案含镜号（1 基升序）；不启动管线、不留启动中标记。"""
    from app.gateway.routers.video_gen import _preview_inflight, preview_frame_visual

    tid = _slug(entry) + "_single"
    preview_p = _GateProvider()
    svc, _task_dir = _svc(tmp_path, tid, [_fr(i) for i in range(3)], preview_provider=preview_p, regen_provider=_GateProvider())
    req = _make_route_request(svc)
    assert (await preview_frame_visual(req, tid, 1))["status"] == "started"
    await asyncio.wait_for(preview_p.entered.wait(), _WAIT)
    pipeline = _stub_task_level(svc)

    try:
        with pytest.raises(HTTPException) as ei:
            await _call_entry(entry, req, tid)

        assert ei.value.status_code == 409
        assert f"第 2 镜正在生成预览图，请等待完成后再{verb}" in ei.value.detail
        assert pipeline.call_count == 0, "被拒的请求不得启动管线"
        assert svc._active_tasks == {}, "被拒的请求不得留下管线登记"
        assert tid not in _starting(), "被拒的请求不得留下启动中标记"
    finally:
        preview_p.release.set()
        await _drain(_preview_inflight, _k(tid, _task_dir, 1))


@pytest.mark.asyncio
@pytest.mark.parametrize("entry,verb", _ENTRIES)
async def test_task_level_entry_rejected_while_batch_preview_in_flight(tmp_path, entry, verb):
    """批量预览在途 → 入口 409、文案为批量口径（不逐帧展开镜号）；不启动管线、不留标记。"""
    from app.gateway.routers.video_gen import _preview_all_running, preview_all_frames

    tid = _slug(entry) + "_batch"
    preview_p = _GateProvider()
    svc, _task_dir = _svc(tmp_path, tid, [_fr(0, url=None), _fr(1, url=None)], preview_provider=preview_p, regen_provider=_GateProvider())
    req = _make_route_request(svc)
    assert await preview_all_frames(req, tid) == {"status": "started", "count": 2}
    await asyncio.wait_for(preview_p.entered.wait(), _WAIT)
    pipeline = _stub_task_level(svc)

    try:
        with pytest.raises(HTTPException) as ei:
            await _call_entry(entry, req, tid)

        assert ei.value.status_code == 409
        assert f"本任务正在批量生成预览图，请等待完成后再{verb}" in ei.value.detail
        assert pipeline.call_count == 0, "被拒的请求不得启动管线"
        assert svc._active_tasks == {}, "被拒的请求不得留下管线登记"
        assert tid not in _starting(), "被拒的请求不得留下启动中标记"
    finally:
        preview_p.release.set()
        await _drain(_preview_all_running, tid)


# ── (c) 反向：任务级管线启动中 / 在途 → 预览入口 409 ─────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("entry,verb", _ENTRIES)
async def test_preview_entries_rejected_while_task_level_pipeline_starting(tmp_path, entry, verb):
    """入口通过预检后挂在 service 调用上（管线尚未登记 _active_tasks）→ 单帧与批量预览各 409 且不登记、不调 Provider；
    service 返回（管线已登记）即摘启动中标记，其后预览恢复受理。"""
    from app.gateway.routers.video_gen import _preview_all_running, _preview_inflight, preview_all_frames, preview_frame_visual

    tid = _slug(entry) + "_starting"
    preview_p = _GateProvider()
    svc, _task_dir = _svc(tmp_path, tid, [_fr(0, url=None), _fr(1, url=None), _fr(2)], preview_provider=preview_p, regen_provider=_GateProvider())
    req = _make_route_request(svc)
    entered, release = asyncio.Event(), asyncio.Event()

    async def _hang(*args, **kwargs):  # resume_draft 带 frame_edits/quality_override 关键字
        entered.set()
        await release.wait()
        return {"ok": True}

    pipeline = _stub_task_level(svc, side_effect=_hang)
    task_level = asyncio.create_task(_call_entry(entry, req, tid))
    try:
        await asyncio.wait_for(entered.wait(), _WAIT)
        assert svc._active_tasks == {}, "前提：service 挂起期间管线尚未登记 _active_tasks"

        with pytest.raises(HTTPException) as ei:
            await preview_frame_visual(req, tid, 2)
        assert ei.value.status_code == 409 and PIPELINE_ACTIVE in ei.value.detail
        assert _k(tid, _task_dir, 2) not in _preview_inflight, "被拒的预览不得登记"
        assert preview_p.calls == [], "被拒的预览不得调用 Provider"

        with pytest.raises(HTTPException) as ei:
            await preview_all_frames(req, tid)
        assert ei.value.status_code == 409 and PIPELINE_ACTIVE in ei.value.detail
        assert tid not in _preview_all_running, "被拒的批量预览不得启动循环"
        assert preview_p.calls == []

        release.set()
        assert await asyncio.wait_for(task_level, _WAIT) == {"ok": True}
        assert pipeline.call_count == 1
    finally:
        release.set()
        preview_p.release.set()
        await asyncio.gather(task_level, return_exceptions=True)
        await _drain(_preview_inflight, _k(tid, _task_dir, 2))
        await _drain(_preview_all_running, tid)

    assert tid not in _starting(), "service 返回即摘启动中标记"
    assert (await preview_frame_visual(req, tid, 2))["status"] == "started", "管线已登记后预览恢复受理"
    await _drain(_preview_inflight, _k(tid, _task_dir, 2))
    assert preview_p.calls == ["p2"]


@pytest.mark.asyncio
async def test_preview_entries_rejected_while_task_pipeline_active(tmp_path):
    """_active_tasks 已有未完成管线（含「等信号量、尚未写 running」窗口）→ 单帧与批量预览各 409 且不登记；
    管线结束后恢复受理。"""
    from app.gateway.routers.video_gen import _preview_all_running, _preview_inflight, preview_all_frames, preview_frame_visual

    preview_p = _GateProvider()
    svc, _task_dir = _svc(tmp_path, "tl_active", [_fr(0, url=None), _fr(1, url=None), _fr(2)], preview_provider=preview_p, regen_provider=_GateProvider())
    req = _make_route_request(svc)
    svc._active_tasks["tl_active"] = asyncio.create_task(asyncio.Event().wait())
    try:
        with pytest.raises(HTTPException) as ei:
            await preview_frame_visual(req, "tl_active", 2)
        assert ei.value.status_code == 409 and PIPELINE_ACTIVE in ei.value.detail

        with pytest.raises(HTTPException) as ei:
            await preview_all_frames(req, "tl_active")
        assert ei.value.status_code == 409 and PIPELINE_ACTIVE in ei.value.detail

        assert _preview_inflight == {} and _preview_all_running == {}, "被拒的预览不得登记"
        assert preview_p.calls == [], "被拒的预览不得调用 Provider"
    finally:
        active = svc._active_tasks["tl_active"]
        active.cancel()
        await asyncio.gather(active, return_exceptions=True)
        preview_p.release.set()

    assert (await preview_frame_visual(req, "tl_active", 2))["status"] == "started", "管线结束后预览恢复受理"
    await _drain(_preview_inflight, _k("tl_active", _task_dir, 2))
    assert preview_p.calls == ["p2"]


@pytest.mark.asyncio
@pytest.mark.parametrize("entry,verb", _ENTRIES)
async def test_duplicate_task_level_request_rejected_before_service(tmp_path, entry, verb):
    """同任务重复的任务级请求在进入 service 之前 409（OCR R2·low）：resume_draft 先 repo.update(payload) 再登记
    管线，被 service 拒绝的重复请求已把自己的 frame_edits/quality 写进 DB（后续失败重试/续跑读到被拒请求的参数）。
    先到的请求挂在 service 内（启动中）与 _active_tasks 已有未完成管线两种情况都不得进入 service；文案沿用
    service 既有拒绝文案。"""
    tid = _slug(entry) + "_dup"
    svc, _task_dir = _svc(tmp_path, tid, [_fr(i) for i in range(3)], preview_provider=_GateProvider(), regen_provider=_GateProvider())
    req = _make_route_request(svc)
    entered, release = asyncio.Event(), asyncio.Event()

    async def _hang(*args, **kwargs):
        entered.set()
        await release.wait()
        return {"ok": True}

    pipeline = _stub_task_level(svc, side_effect=_hang)
    first = asyncio.create_task(_call_entry(entry, req, tid))
    await asyncio.wait_for(entered.wait(), _WAIT)
    try:
        with pytest.raises(HTTPException) as ei:
            await asyncio.wait_for(_call_entry(entry, req, tid), _WAIT)
        assert ei.value.status_code == 409
        assert "任务正在处理中，请等待当前渲染完成后再试" in ei.value.detail
        assert pipeline.call_count == 1, "重复请求不得进入 service"
    finally:
        release.set()
        assert await asyncio.wait_for(first, _WAIT) == {"ok": True}
    assert tid not in _starting()

    svc._active_tasks[tid] = asyncio.create_task(asyncio.Event().wait())
    try:
        with pytest.raises(HTTPException) as ei:
            await asyncio.wait_for(_call_entry(entry, req, tid), _WAIT)
        assert ei.value.status_code == 409
        assert "任务正在处理中，请等待当前渲染完成后再试" in ei.value.detail
        assert pipeline.call_count == 1, "管线在途时重复请求不得进入 service"
    finally:
        active = svc._active_tasks[tid]
        active.cancel()
        await asyncio.gather(active, return_exceptions=True)

    # 先到请求已返回（标记摘除）、管线已结束：任务级入口恢复受理，且不留标记
    svc.recompose_task = svc.re_render_task = svc.resume_draft = AsyncMock(return_value={"ok": True})
    assert await _call_entry(entry, req, tid) == {"ok": True}
    assert tid not in _starting()


# ── 任务级标记自身的生命周期（直接断言 _starting()，不经由 409 间接体现）──────


@pytest.mark.asyncio
@pytest.mark.parametrize("entry,verb", _ENTRIES)
@pytest.mark.parametrize("outcome", ["returns", "raises"])
async def test_starting_marker_held_only_while_service_call_in_flight(tmp_path, entry, verb, outcome):
    """任务级「启动中」标记：service 调用期间在位，service 返回或抛错后立即摘除。
    直接对 `_starting()` 断言——删掉登记（`.add`）或摘除（`finally` 里的 `.discard`）本用例直接红。"""
    tid = _slug(entry) + "_marker_" + outcome
    svc, _task_dir = _svc(tmp_path, tid, [_fr(i) for i in range(3)], preview_provider=_GateProvider(), regen_provider=_GateProvider())
    req = _make_route_request(svc)
    entered, release = asyncio.Event(), asyncio.Event()

    async def _hang(*args, **kwargs):
        entered.set()
        await release.wait()
        if outcome == "raises":
            raise ValueError("任务正在处理中，请等待当前渲染完成后再试")
        return {"ok": True}

    _stub_task_level(svc, side_effect=_hang)
    assert tid not in _starting(), "前提：调用前无标记"
    call = asyncio.create_task(_call_entry(entry, req, tid))
    try:
        await asyncio.wait_for(entered.wait(), _WAIT)
        assert tid in _starting(), "service 调用期间（管线尚未登记 _active_tasks）标记须在位"
    finally:
        release.set()
        result = await asyncio.gather(call, return_exceptions=True)

    assert tid not in _starting(), "service 返回 / 抛错后须摘除标记"
    if outcome == "returns":
        assert result == [{"ok": True}]
    else:
        assert isinstance(result[0], HTTPException) and result[0].status_code == 409


# ── (d) 对照：配音在途不进新 guard；无预览在途时三入口行为不变 ─────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["audio_only", "batch_dubbing"])
@pytest.mark.parametrize("entry,original", [("recompose", REGEN_IN_FLIGHT_RECOMPOSE), ("re-render", REGEN_IN_FLIGHT_RERENDER), ("render", REGEN_IN_FLIGHT_RENDER)])
async def test_dubbing_in_flight_does_not_trigger_new_guard(tmp_path, monkeypatch, entry, original, kind):
    """(d) 对照：配音在途不进新 guard——三入口都只被**既有** ``_regen_inflight`` 预检按原文案 409
    （不是新 guard 的预览文案，也不是「正常受理」）；/render 原先没有 regen 预检、照常走到 service，
    2026-12-09 复核批（H1）补上后同样 409。
    audio_only = 真实路由 + 挂起 TTS；batch_dubbing = 与 regenerate_all_audio 入口同形：只登记 _regen_inflight。"""
    from app.gateway.routers.video_gen import RegenerateFrameRequest, _regen_inflight, regenerate_frame

    tid = _slug(entry) + "_" + kind
    tts = _GateTTS()
    monkeypatch.setattr("app.gateway.video_gen.orchestration.tts.synthesize", tts)
    monkeypatch.setattr("app.gateway.video_gen.service.run_ffmpeg", AsyncMock())
    svc, _task_dir = _svc(tmp_path, tid, [_fr(i) for i in range(2)], preview_provider=_GateProvider(), regen_provider=_GateProvider())
    req = _make_route_request(svc)
    pipeline = _stub_task_level(svc)
    if kind == "audio_only":
        assert (await regenerate_frame(req, tid, 1, RegenerateFrameRequest(mode="audio_only")))["status"] == "started"
        await asyncio.wait_for(tts.entered.wait(), _WAIT)
    else:
        for i in (0, 1):
            _regen_inflight[_k(tid, _task_dir, i)] = inflight_op(_task_dir, i)
    try:
        with pytest.raises(HTTPException) as ei:
            await _call_entry(entry, req, tid)
        assert ei.value.status_code == 409 and original in ei.value.detail
        assert pipeline.call_count == 0, "被拒的请求不得启动管线"
        assert tid not in _starting()
    finally:
        tts.release.set()
        await _drain(_regen_inflight, _k(tid, _task_dir, 1))
        for i in (0, 1):
            _regen_inflight.pop(_k(tid, _task_dir, i), None)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry,verb", _ENTRIES)
async def test_task_level_entry_passes_when_no_preview_in_flight(tmp_path, entry, verb):
    """无预览在途：三入口照常调用 service 并返回其结果，不留启动中标记。"""
    tid = _slug(entry) + "_clean"
    svc, _task_dir = _svc(tmp_path, tid, [_fr(i) for i in range(3)], preview_provider=_GateProvider(), regen_provider=_GateProvider())
    req = _make_route_request(svc)
    pipeline = _stub_task_level(svc)

    assert await _call_entry(entry, req, tid) == {"ok": True}

    assert pipeline.call_count == 1
    assert tid not in _starting()


# ── (e) /render 归属校验先于含镜号的文案 ────────────────────────────────────


@pytest.mark.asyncio
async def test_render_returns_404_for_non_owner_even_with_preview_in_flight(tmp_path):
    """/render 对非属主任务（get_task → None）返回 404，而不是泄露「第 N 镜正在生成预览图」的 409。"""
    from app.gateway.routers.video_gen import RenderRequest, _preview_inflight, preview_frame_visual, render_from_draft

    preview_p = _GateProvider()
    svc, _task_dir = _svc(tmp_path, "tl_owner", [_fr(i) for i in range(3)], preview_provider=preview_p, regen_provider=_GateProvider())
    req = _make_route_request(svc)
    assert (await preview_frame_visual(req, "tl_owner", 1))["status"] == "started"
    await asyncio.wait_for(preview_p.entered.wait(), _WAIT)
    svc.get_task = AsyncMock(return_value=None)  # 非属主：repo.get(task_id, user_id) 查不到
    pipeline = _stub_task_level(svc)

    try:
        with pytest.raises(HTTPException) as ei:
            await render_from_draft(req, "tl_owner", RenderRequest())

        assert ei.value.status_code == 404
        assert pipeline.call_count == 0, "未通过归属校验不得启动管线"
    finally:
        preview_p.release.set()
        await _drain(_preview_inflight, _k("tl_owner", _task_dir, 1))


# ── (f) 2026-12-09 复核批 H1：/render 补在途重生预检；帧级三入口认「任务级启动中」 ──


@pytest.mark.asyncio
async def test_render_rejected_while_frame_regen_in_flight(tmp_path):
    """同任务有帧重生在途（``_regen_inflight`` 有条目）→ POST /render 409；不登记启动中、不进 service。
    修前 /render 只查在途预览与重复任务级请求，在途重生的后台正在改写 audio.mp3/storyboard，
    渲染会静默用旧图（与 /recompose、/re-render 的既有预检同款判定）。"""
    from app.gateway.routers.video_gen import RenderRequest, _regen_inflight, render_from_draft

    tid = "tl_render_regen"
    svc, _task_dir = _svc(tmp_path, tid, [_fr(i) for i in range(3)], preview_provider=_GateProvider(), regen_provider=_GateProvider())
    req = _make_route_request(svc)
    pipeline = _stub_task_level(svc)
    _regen_inflight[_k(tid, _task_dir, 1)] = inflight_op(_task_dir, 1)
    try:
        with pytest.raises(HTTPException) as ei:
            await render_from_draft(req, tid, RenderRequest())

        assert ei.value.status_code == 409
        assert REGEN_IN_FLIGHT_RENDER in ei.value.detail
        assert tid not in _starting(), "被拒的请求不得留下启动中标记"
        assert pipeline.call_count == 0, "被拒的请求不得启动管线"
        assert svc._active_tasks == {}, "被拒的请求不得留下管线登记"
    finally:
        _regen_inflight.pop(_k(tid, _task_dir, 1), None)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["regenerate", "dismiss", "regenerate-audio"])
async def test_frame_entries_rejected_while_task_level_starting(tmp_path, entry):
    """任务级管线「启动中」（``_active_tasks`` 空、只在 ``_task_level_starting``）→ 帧级三入口各 409。
    帧 id 已齐时 ``_frame_ids_ready`` 的 guard 不会被咨询，这道是启动中窗口的唯一防线。"""
    from app.gateway.routers import video_gen as vg

    tid = "tl_" + entry.replace("-", "_") + "_starting"
    svc, _task_dir = _svc(tmp_path, tid, [_fr(i) for i in range(3)], preview_provider=_GateProvider(), regen_provider=_GateProvider())
    req = _make_route_request(svc)
    expected = {
        "regenerate": "任务正在合成中，请等待完成后再重新生成帧",
        "dismiss": "任务正在合成中，请等待完成后再操作",
        "regenerate-audio": "任务正在合成中，请等待完成后再重生配音",
    }[entry]
    _starting().add(tid)
    try:
        with pytest.raises(HTTPException) as ei:
            if entry == "regenerate":
                await vg.regenerate_frame(req, tid, 1, vg.RegenerateFrameRequest())
            elif entry == "dismiss":
                await vg.dismiss_frame_regen(req, tid, 1)
            else:
                await vg.regenerate_all_audio(req, tid)

        assert ei.value.status_code == 409
        assert expected in ei.value.detail
        assert vg._regen_inflight == {}, "被拒的请求不得登记在途"
    finally:
        _starting().discard(tid)
        for key in [k for k in vg._regen_inflight if k[0] == tid]:
            entry_op = vg._regen_inflight.pop(key, None)
            bg = getattr(entry_op, "task", None)
            if bg is not None and bg is not asyncio.current_task():
                bg.cancel()
                await asyncio.gather(bg, return_exceptions=True)
