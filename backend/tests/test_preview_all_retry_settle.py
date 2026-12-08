"""批量预览重试结案 + 预览在途删帧收口（2026-12-04 预览按轮次结案与任务级入口防护计划 Task 3 / D4 / D12）。

修前：批量重试不清旧 ``preview_error``，前端把「有 ``preview_error``」当已结案（``unresolvedPreviewCount``），
点「失败 N 帧，点击重试」后页面立刻认为批量完成、停止轮询；后端在重试，新图要刷新才出现。

本文件经真实路由 + 真实 VideoGenService 钉住：``_preview_all_bg`` 成功读到快照之后、创建帧任务之前，经**一次**
``svc._update_storyboard`` 对全部 ``frame_indices`` 帧 pop 旧 ``preview_error``（不写 ``running``，D4）；
路由「去重检查 → 登记 ``_preview_all_running``」之间保持零 await（人为占住写锁时两个并发请求只启动一个循环）。
时序一律用 Event 挂起，不靠 sleep 猜。
"""

import asyncio
import json

import pytest
from _regen_helpers import frame_id
from test_frame_regenerate_target_outcome import _make_route_request
from test_frame_visual_operation_conflicts import (
    _CountingGateProvider,
    _drain,
    _fr,
    _k,
    _svc,
)

_WAIT = 5


@pytest.fixture(autouse=True)
def _clean_tables(monkeypatch):
    """清 inflight 表 + 隔离角色/锚图 helper + 重建并发闸单例。"""
    from app.gateway.routers import video_gen as router
    from app.gateway.video_gen import service as svc_mod

    names = (
        "_preview_inflight",
        "_regen_inflight",
        "_preview_all_running",
        "_regen_visual_inflight",
        "_task_level_starting",
    )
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
    return next(f for f in json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))["frames"] if f["index"] == idx)


def _seed_old_errors(task_dir, indices: list[int], message: str = "上一轮失败") -> None:
    """给指定帧写入上一轮的 error 终态（无图），模拟「失败 N 帧，点击重试」的前态。"""
    path = task_dir / "storyboard.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for f in data["frames"]:
        if f.get("index") in indices:
            f["preview_error"] = message
            f["preview_state"] = "error"
            f["preview_state_at"] = "2026-12-04T05:00:00.000000+00:00"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _svc_with(tmp_path, task_id: str, count: int = 3, provider=None):
    preview_p = provider or _CountingGateProvider(count)
    svc, task_dir = _svc(
        tmp_path,
        task_id,
        [_fr(i, url=None) for i in range(count)],
        preview_provider=preview_p,
        regen_provider=_CountingGateProvider(1),
    )
    return svc, task_dir, preview_p


# ── ① 重试：后台任务启动后旧错误已清、无 running；放行后按结果落 done ─────────


@pytest.mark.asyncio
async def test_retry_clears_old_errors_once_without_running(tmp_path):
    from app.gateway.routers import video_gen as vg

    svc, task_dir, preview_p = _svc_with(tmp_path, "rs3_retry")
    _seed_old_errors(task_dir, [0, 1, 2])

    r = await vg.preview_all_frames(_make_route_request(svc), "rs3_retry")
    assert r["status"] == "started"
    assert r["count"] == 3

    # 后台任务已启动、Provider 挂起：盘面上旧错误/旧状态已成对清掉、不得写 running（D4）
    await asyncio.wait_for(preview_p.entered_all.wait(), _WAIT)
    for idx in (0, 1, 2):
        on_disk = _frame(task_dir, idx)
        assert "preview_error" not in on_disk, f"帧 {idx} 旧 preview_error 须在派发前清掉"
        assert "preview_state" not in on_disk, f"帧 {idx} 旧终态须成对清掉（不留 state=error 半清理态）"
        assert "preview_state_at" not in on_disk, f"帧 {idx} 旧时间戳须成对清掉"

    preview_p.release.set()
    await _drain(vg._preview_all_running, "rs3_retry")

    after = _frame(task_dir, 0)
    assert after.get("visual_url"), "放行后按正常结果落图"
    assert "preview_error" not in after


@pytest.mark.asyncio
async def test_retry_clears_old_errors_for_all_frames_in_a_single_write(tmp_path):
    """3 帧的旧错误只允许**一次**清错写：一次 ``_update_storyboard`` 的 updater 遍历全部待派发帧（2026-12-07 加固批 T-6）。
    清错若散成逐帧各写一次盘，会记录到多次「各清 1 帧」——本用例红。"""
    from app.gateway.routers import video_gen as vg

    svc, task_dir, preview_p = _svc_with(tmp_path, "rs3_once")
    _seed_old_errors(task_dir, [0, 1, 2])
    orig_update = svc._update_storyboard
    clear_writes: list[int] = []

    async def _spy(target_dir, updater, **kwargs):
        if getattr(updater, "__name__", "") == "_clear_old_errors":

            def _count_then_clear(d: dict) -> None:
                clear_writes.append(sum(1 for f in d.get("frames", []) if isinstance(f, dict) and f.get("preview_error") is not None))
                updater(d)

            return await orig_update(target_dir, _count_then_clear)
        return await orig_update(target_dir, updater, **kwargs)

    svc._update_storyboard = _spy  # type: ignore[method-assign]

    r = await vg.preview_all_frames(_make_route_request(svc), "rs3_once")
    assert r["count"] == 3

    await asyncio.wait_for(preview_p.entered_all.wait(), _WAIT)
    assert clear_writes == [3], f"3 帧旧错误须由一次清错写覆盖，实际：{clear_writes}"

    preview_p.release.set()
    await _drain(vg._preview_all_running, "rs3_once")


# ── ② 对照：_one 不逐帧写状态；空提示词帧写跳过态；画面重生在途帧不写错误 ─────


@pytest.mark.asyncio
async def test_one_does_not_write_per_frame_state(tmp_path):
    from app.gateway.routers import video_gen as vg

    preview_p = _CountingGateProvider(1)  # 只有帧 0 会真正调到 Provider（帧 1 空提示词、帧 2 重生在途）
    frames = [_fr(i, url=None) for i in range(3)]
    frames[1].image_prompt = ""  # 空提示词 → 跳过态
    svc, task_dir = _svc(
        tmp_path,
        "rs3_control",
        frames,
        preview_provider=preview_p,
        regen_provider=_CountingGateProvider(1),
    )
    _seed_old_errors(task_dir, [0, 1, 2])

    # 空提示词帧的跳过态写入完成后再断言（不靠 sleep 猜时序）
    written = asyncio.Event()

    async def _spy_write_error(task_id, fid, user_id, exc, *, op_id, open_round_on_terminal=False):
        await orig_write_error(task_id, fid, user_id, exc, op_id=op_id, open_round_on_terminal=open_round_on_terminal)
        if fid == frame_id(task_dir, 1):  # 帧身份计划 PR1b：写回按帧 id
            written.set()

    orig_write_error = svc._write_preview_error
    svc._write_preview_error = _spy_write_error  # type: ignore[method-assign]

    r = await vg.preview_all_frames(_make_route_request(svc), "rs3_control")
    assert r["status"] == "started"

    # 入口检查通过后才启动的画面重生：_one 必须跳过（不调 Provider、不写错误）
    vg._regen_visual_inflight.add(_k("rs3_control", task_dir, 2))

    await asyncio.wait_for(preview_p.entered_all.wait(), _WAIT)  # 帧 0 与帧 1? 帧 1 为空跳过
    await asyncio.wait_for(written.wait(), _WAIT)

    skip = _frame(task_dir, 1)
    # 既有口径：非 PreviewSupersededError 的 preview_error 带「类名: 原文」前缀（用户可见文案沿用现状）
    assert skip.get("preview_error") == "RuntimeError: 缺少画面描述（image_prompt 为空）：请编辑画面描述后生成预览图"
    assert skip.get("preview_state") == "error", "空提示词帧的跳过态经 _write_preview_error 落 error（既有口径）"
    regen_skipped = _frame(task_dir, 2)
    # OCR R2：跳过且不写新终态的帧必须保留旧错误——清掉会悬空为「无图无错」，前端要等 5 分钟兜底
    assert regen_skipped.get("preview_error") == "上一轮失败"
    assert regen_skipped.get("preview_state") == "error"
    normal = _frame(task_dir, 0)
    assert "preview_error" not in normal, "确定会派发的帧旧错误须已清"
    assert "preview_state" not in normal, "_one 不得逐帧写 running，旧终态已成对清掉"

    preview_p.release.set()
    await _drain(vg._preview_all_running, "rs3_control")
    vg._regen_visual_inflight.discard(_k("rs3_control", task_dir, 2))


# ── ③ 原子性：占住写锁时两个并发 /preview-all 只启动一个循环 ──────────────────


@pytest.mark.asyncio
async def test_concurrent_preview_all_starts_single_loop(tmp_path):
    from app.gateway.routers import video_gen as vg

    preview_p = _CountingGateProvider(3)
    svc, task_dir, _ = _svc_with(tmp_path, "rs3_atomic", provider=preview_p)

    # 占住写锁：后台任务的清错写会停在这里，路由必须仍能完成「检查 → 登记」（零 await）
    await svc._sb_write_lock.acquire()
    try:
        r1, r2 = await asyncio.gather(
            vg.preview_all_frames(_make_route_request(svc), "rs3_atomic"),
            vg.preview_all_frames(_make_route_request(svc), "rs3_atomic"),
        )
    finally:
        svc._sb_write_lock.release()

    assert sorted([r1["status"], r2["status"]]) == ["already_running", "started"]
    assert "rs3_atomic" in vg._preview_all_running, "只应有一份循环登记"

    await asyncio.wait_for(preview_p.entered_all.wait(), _WAIT)
    assert sorted(preview_p.calls) == sorted([_fr(i, url=None).image_prompt for i in range(3)]), "调用数不得翻倍"

    preview_p.release.set()
    await _drain(vg._preview_all_running, "rs3_atomic")


# ── OCR R3：清错后被跳过的帧恢复旧错误（写盘到派发之间的在途登记竞态）────────────


@pytest.mark.asyncio
async def test_frame_skipped_after_clear_restores_old_error(tmp_path):
    from app.gateway.routers import video_gen as vg

    svc, task_dir, preview_p = _svc_with(tmp_path, "rs3_race")
    _seed_old_errors(task_dir, [0, 1, 2])

    orig_update = svc._update_storyboard
    calls = {"n": 0}
    restored = asyncio.Event()

    async def _spy(target_dir, updater, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            # 写盘期间（_will_dispatch 已算完）并发启动画面重生 → _one 会跳过帧 2
            vg._regen_visual_inflight.add(_k("rs3_race", task_dir, 2))
        await orig_update(target_dir, updater, **kwargs)
        if calls["n"] >= 2:
            restored.set()

    svc._update_storyboard = _spy  # type: ignore[method-assign]

    r = await vg.preview_all_frames(_make_route_request(svc), "rs3_race")
    assert r["status"] == "started"

    await asyncio.wait_for(preview_p.entered.wait(), _WAIT)  # 帧 0/1 在跑
    await asyncio.wait_for(restored.wait(), _WAIT)  # 帧 2 的恢复写盘已落盘

    skipped = _frame(task_dir, 2)
    assert skipped.get("preview_error") == "上一轮失败", "被跳过且不写新终态的帧须恢复本批清掉的旧错误"
    assert skipped.get("preview_state") == "error"
    assert skipped.get("preview_state_at") == "2026-12-04T05:00:00.000000+00:00"

    preview_p.release.set()
    await _drain(vg._preview_all_running, "rs3_race")
    vg._regen_visual_inflight.discard(_k("rs3_race", task_dir, 2))
