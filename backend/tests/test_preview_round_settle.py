"""单帧预览同步受理 + 按轮次结案（2026-12-04 预览按轮次结案与任务级入口防护计划 Task 2 / D2）。

修前 ``preview_frame_visual`` 只创建后台任务就返回 202，``running`` 由后台任务调度后才写、还要等写锁；成功/失败两个
终态写入点都不刷新 ``preview_state_at``。后果：前端拿不到本轮锚点，POST 因网络失败没到服务端时回读到上一轮的
``done`` 即结案（假成功）；另一标签页已完成瞬间再点得到无时间戳的 ``already_running``，永远等不到更晚终态。

本文件经真实路由 + 真实 VideoGenService 钉住：路由返回 202 前盘面已是 ``running`` 且 ``started_at`` 等于帧上
``preview_state_at``；并发请求在占位期等到真实 ``started_at``；写 running 失败不派发不留登记；两条终态都带新时间戳。
时序一律用 Event 挂起，不靠 sleep 猜。
"""

import asyncio
from datetime import UTC, datetime

import pytest
from _regen_helpers import frame_id, inflight_op
from fastapi import HTTPException
from test_frame_regenerate_target_outcome import U, _make_route_request
from test_frame_visual_operation_conflicts import _drain, _fr, _GateProvider, _k, _svc

_WAIT = 5


@pytest.fixture(autouse=True)
def _clean_tables(monkeypatch):
    """清 inflight 表 + 隔离角色/锚图 helper + 重建并发闸单例。"""
    from app.gateway.routers import video_gen as router
    from app.gateway.video_gen import service as svc_mod

    names = ("_preview_inflight", "_regen_inflight", "_preview_all_running", "_regen_visual_inflight", "_task_level_starting")
    tables = [getattr(router, n) for n in names if hasattr(router, n)]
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


def _frame(task_dir, idx: int) -> dict:
    import json

    return next(f for f in json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))["frames"] if f["index"] == idx)


def _ts(value) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def _svc_with(tmp_path, task_id: str):
    preview_p = _GateProvider()
    svc, task_dir = _svc(tmp_path, task_id, [_fr(i) for i in range(3)], preview_provider=preview_p, regen_provider=_GateProvider())
    return svc, task_dir, preview_p


# ── ① 路由返回 202 时盘面已是 running，started_at 与帧上一致 ───────────────────


@pytest.mark.asyncio
async def test_route_writes_running_before_202_and_returns_started_at(tmp_path):
    from app.gateway.routers import video_gen as vg

    svc, task_dir, preview_p = _svc_with(tmp_path, "rs_202")
    req = _make_route_request(svc)
    r = await vg.preview_frame_visual(req, "rs_202", 1)

    assert r["status"] == "started"
    on_disk = _frame(task_dir, 1)
    assert on_disk["preview_state"] == "running", "返回 202 时盘面须已是 running（不等后台任务调度）"
    assert "preview_error" not in on_disk, "受理即清旧错误"
    assert r["started_at"] == on_disk["preview_state_at"], "started_at = 该帧 running 的 preview_state_at"
    preview_p.release.set()
    await _drain(vg._preview_inflight, _k("rs_202", task_dir, 1))


# ── ② 并发第二请求在占位期等到真实 started_at ─────────────────────────────────


@pytest.mark.asyncio
async def test_concurrent_request_waits_for_placeholder_and_gets_real_started_at(tmp_path, monkeypatch):
    """先到请求还在写 running（占位未完成）时，第二请求不得立即返回无时间戳的 already_running——等占位拿到真实
    started_at；running 只写一次。"""
    from app.gateway.routers import video_gen as vg

    svc, task_dir, preview_p = _svc_with(tmp_path, "rs_dup")
    req = _make_route_request(svc)
    entered, release = asyncio.Event(), asyncio.Event()
    orig = svc._set_preview_state
    writes: list[str] = []

    async def _slow_running(task_id, fid, user_id, state, error=None, *, op_id):  # 按帧 id + 本轮 op_id
        writes.append(state)
        if state == "running":
            entered.set()
            await release.wait()
        return await orig(task_id, fid, user_id, state, error, op_id=op_id)

    monkeypatch.setattr(svc, "_set_preview_state", _slow_running)
    first = asyncio.create_task(vg.preview_frame_visual(req, "rs_dup", 1))
    try:
        await asyncio.wait_for(entered.wait(), _WAIT)
        second = asyncio.create_task(vg.preview_frame_visual(req, "rs_dup", 1))
        await asyncio.sleep(0)  # 让第二请求跑到第一个真正挂起点（占位），不靠时间猜
        assert not second.done(), "占位期第二请求须等待，不得立即返回 already_running"
    finally:
        release.set()
    r1 = await asyncio.wait_for(first, _WAIT)
    r2 = await asyncio.wait_for(second, _WAIT)

    assert r1["status"] == "started"
    assert r2["status"] == "already_running"
    assert r2["started_at"] == r1["started_at"], "already_running 带该帧 running 的真实 started_at"
    assert r1["started_at"] == _frame(task_dir, 1)["preview_state_at"]
    assert writes.count("running") == 1, "并发请求只写一次 running"
    preview_p.release.set()
    await _drain(vg._preview_inflight, _k("rs_dup", task_dir, 1))


# ── ③ 写 running 失败 → 不派发、不留在途登记 ─────────────────────────────────


@pytest.mark.asyncio
async def test_running_write_failure_does_not_dispatch_or_register(tmp_path, monkeypatch):
    from app.gateway.routers import video_gen as vg

    svc, task_dir, preview_p = _svc_with(tmp_path, "rs_fail")
    req = _make_route_request(svc)

    async def _boom(*a, **k):
        raise OSError("disk full")

    # 调用计数桩，不用 pytest.fail（2026-12-07 加固批 T-1）：路由把 bg 交给 asyncio.create_task（fire-and-forget），
    # 函数体里的 pytest.fail 只会让那个没人 await 的 task 出错，测试照样绿——这一半断言修前恒真。
    dispatched: list[tuple[str, int]] = []

    async def _bg(_svc, task_id, frame_index, _user_id):
        dispatched.append((task_id, frame_index))

    monkeypatch.setattr(svc, "_set_preview_state", _boom)
    monkeypatch.setattr(vg, "_preview_frame_bg", _bg)

    with pytest.raises(OSError):
        await vg.preview_frame_visual(req, "rs_fail", 1)

    assert _k("rs_fail", task_dir, 1) not in vg._preview_inflight, "失败路径须摘占位"
    for _ in range(2):  # 若仍派发了 bg，后台任务在这两拍内必然跑过函数体
        await asyncio.sleep(0)
    assert dispatched == [], "写 running 失败不得派发后台任务"
    assert _k("rs_fail", task_dir, 1) not in vg._preview_inflight


@pytest.mark.asyncio
async def test_waiter_does_not_hang_when_first_running_write_fails(tmp_path, monkeypatch):
    """先到请求写 running 失败、撤掉占位之后，等在占位上的并发请求不得悬挂：失败路径须给占位置结果（None），
    第二请求据此改走正常路径受理（拿到自己的真实 started_at）。删掉 except 里的 ``placeholder.set_result`` 即悬挂。"""
    from app.gateway.routers import video_gen as vg

    svc, task_dir, preview_p = _svc_with(tmp_path, "rs_waiter")
    req = _make_route_request(svc)
    entered, release = asyncio.Event(), asyncio.Event()
    orig = svc._set_preview_state
    writes: list[str] = []

    async def _fail_first(task_id, fid, user_id, state, error=None, *, op_id):
        writes.append(state)
        if len(writes) == 1:
            entered.set()
            await release.wait()
            raise OSError("disk full")
        return await orig(task_id, fid, user_id, state, error, op_id=op_id)

    monkeypatch.setattr(svc, "_set_preview_state", _fail_first)
    first = asyncio.create_task(vg.preview_frame_visual(req, "rs_waiter", 1))
    second: asyncio.Task | None = None
    try:
        await asyncio.wait_for(entered.wait(), _WAIT)
        second = asyncio.create_task(vg.preview_frame_visual(req, "rs_waiter", 1))
        for _ in range(3):
            await asyncio.sleep(0)  # 让第二请求跑到占位上挂起，不靠时间猜
        assert not second.done(), "前提：第二请求等在占位上"
        release.set()
        with pytest.raises(OSError):
            await asyncio.wait_for(first, _WAIT)
        r2 = await asyncio.wait_for(second, _WAIT)
        running_at = _frame(task_dir, 1)["preview_state_at"]  # 先记：finally 放行 Provider 后盘面会翻成 done
    finally:
        release.set()
        preview_p.release.set()
        for t in (first, second):
            if t is not None and not t.done():
                t.cancel()
        await asyncio.gather(first, *([second] if second is not None else []), return_exceptions=True)
        await _drain(vg._preview_inflight, _k("rs_waiter", task_dir, 1))

    assert r2["status"] == "started", "占位被置结果后第二请求改走正常路径"
    assert r2["started_at"] == running_at, "started_at = 第二请求自己写的那次 running 的时间戳"
    assert writes == ["running", "running"], "先到的一次失败、第二请求自己写一次"


# ── ④ 成功与失败两条终态写入都刷新 preview_state_at ───────────────────────────


@pytest.mark.asyncio
async def test_success_terminal_refreshes_preview_state_at(tmp_path):
    svc, task_dir, preview_p = _svc_with(tmp_path, "rs_done")
    preview_p.release.set()  # 预览立即成功

    fid = frame_id(task_dir, 1)
    await svc._set_preview_state("rs_done", fid, U, "running", op_id="op-done")  # 路由写 running 与后台提交用同一个 op_id
    running_at = _frame(task_dir, 1)["preview_state_at"]

    await svc._generate_frame_preview("rs_done", fid, U, op_id="op-done")

    f = _frame(task_dir, 1)
    assert f["preview_state"] == "done" and f["visual_url"]
    assert _ts(f["preview_state_at"]) > _ts(running_at), "成功终态须刷新 preview_state_at（前端按 ≥ started_at 判代）"


@pytest.mark.asyncio
async def test_error_terminal_refreshes_preview_state_at(tmp_path):
    svc, task_dir, preview_p = _svc_with(tmp_path, "rs_err")

    fid = frame_id(task_dir, 1)
    await svc._set_preview_state("rs_err", fid, U, "running", op_id="op-err")
    running_at = _frame(task_dir, 1)["preview_state_at"]

    await svc._write_preview_error("rs_err", fid, U, RuntimeError("ark boom"), op_id="op-err")

    f = _frame(task_dir, 1)
    assert f["preview_state"] == "error" and "ark boom" in f["preview_error"]
    assert _ts(f["preview_state_at"]) > _ts(running_at), "失败终态须刷新 preview_state_at"


# ── 对照：受理不改变既有 409 / 去重语义 ──────────────────────────────────────


@pytest.mark.asyncio
async def test_conflict_rejections_leave_no_running_state(tmp_path):
    """同帧画面重生在途 → 同步 409，且不写 running（被拒请求不改盘面）。"""
    from app.gateway.routers import video_gen as vg

    svc, task_dir, preview_p = _svc_with(tmp_path, "rs_409")
    req = _make_route_request(svc)
    vg._regen_visual_inflight.add(_k("rs_409", task_dir, 1))
    vg._regen_inflight[_k("rs_409", task_dir, 1)] = inflight_op(task_dir, 1)
    try:
        with pytest.raises(HTTPException) as ei:
            await vg.preview_frame_visual(req, "rs_409", 1)
        assert ei.value.status_code == 409
        assert "preview_state" not in _frame(task_dir, 1), "被拒的请求不得写 running"
        assert _k("rs_409", task_dir, 1) not in vg._preview_inflight
    finally:
        vg._regen_visual_inflight.discard(_k("rs_409", task_dir, 1))
        vg._regen_inflight.pop(_k("rs_409", task_dir, 1), None)


# ── OCR R4：already_running 的 started_at 必须按帧身份定位，不按列表下标 ─────
# （帧身份计划 PR1b 起帧身份 = 帧 id：同一道保证，定位键从 index 换成 id；用例随签名改名）


def test_preview_started_at_locates_frame_by_id_not_position(tmp_path):
    """frames 顺序与 index 不对齐（删/插帧后重排、旧数据缺帧）时，按下标取会读到别的镜的时间戳。"""
    import json

    from app.gateway.routers import video_gen as vg

    sb = tmp_path / "storyboard.json"
    sb.write_text(
        json.dumps(
            {
                "frames": [
                    {"index": 1, "id": "f1", "preview_state": "running", "preview_state_at": "T1"},
                    {"index": 0, "id": "f0", "preview_state": "done", "preview_state_at": "T0"},
                ]
            }
        ),
        encoding="utf-8",
    )
    assert vg._preview_started_at(sb, "f0") is None, "帧 0 已终态，不得读到帧 1 的 running 时间戳"
    assert vg._preview_started_at(sb, "f1") == "T1", "帧 1 的 running 时间戳须按帧 id 找到"
    assert vg._preview_started_at(sb, "f-gone") is None, "已删的帧读不到任何时间戳"
