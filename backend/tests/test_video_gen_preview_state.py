"""preview_state 状态机（2026-09-07 方案 A）：单帧预览 running→done/error 写入时序。

修前缺陷：重新生成已有预览图的帧，前端用「visual_url 存在」判结案 → 点击瞬间误结案
（spinner 秒停+假成功 toast+停轮询），后端新图永远拉不回（docs/plans/2026-09-07-preview-regen-stale-image-plan.md）。
本文件锁后端三写入点：路由 preview_frame_visual 派发前同步写 running（2026-12-04 D2 起；此前由
_preview_frame_bg 开始时写）；_generate_frame_preview 成功分支写 done（与 visual_url 同批落盘）；
_write_preview_error 写 error（旧 visual_url 保留）。

harness 参考 test_preview_async_endpoint.py（__new__ + 手设 _sb_write_lock/_storage_dir）。
"""

import asyncio
import json
from types import SimpleNamespace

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


@pytest.fixture(autouse=True)
def _clean_preview_inflight():
    from app.gateway.routers import video_gen as vg

    vg._preview_inflight.clear()
    yield
    vg._preview_inflight.clear()


@pytest.mark.asyncio
async def test_preview_route_writes_running_then_bg_completes_done(tmp_path, monkeypatch):
    """成功全流程（2026-12-04 D2：running 由路由受理时同步写，bg 不再写）：路由返回时 storyboard.json 已见
    running 且 preview_state_at 等于 202 的 started_at；生成期间在途标记对前端轮询可见；终值 done+visual_url 同批、
    无 preview_error、preview_state_at 刷新为更晚时间戳。"""
    from unittest.mock import AsyncMock

    from app.gateway.routers import video_gen as vg
    from app.gateway.video_gen import service as svc_mod
    from app.gateway.video_gen.service import VideoGenService
    from app.gateway.video_gen.visual_sources import ai_image as ai_image_mod

    task_dir = _write_storyboard(tmp_path, "vg_done")

    svc = VideoGenService.__new__(VideoGenService)
    svc._storage_dir = str(tmp_path)
    svc._sb_write_lock = asyncio.Lock()
    svc._config = SimpleNamespace(ai_image_provider="seedream")
    svc.get_task = AsyncMock(return_value=SimpleNamespace(status="draft"))
    svc._active_tasks = {}
    svc._expire_stale_running_state = AsyncMock()

    class _Repo:
        async def get(self, task_id, user_id=None):
            return SimpleNamespace(payload="{}")

    svc.repo = _Repo()

    class _Img:
        async def generate_image(self, prompt, **kwargs):
            return SimpleNamespace(url="http://x/new.png")

    svc._providers = SimpleNamespace(ai_image=_Img(), make_ai_image=lambda name: _Img())
    monkeypatch.setattr(svc_mod, "_inject_project_character_context", lambda *a, **k: None)
    monkeypatch.setattr(svc_mod, "_warn_if_image_provider_not_i2i", lambda *a, **k: None)

    async def _localize_ok(url, frame, task_dir, **kwargs):  # 预览自 2026-12-03 起传 asset_tag（操作专属路径）
        # 2026-12-04 Task 4（D6）：存本地失败不再标 done——成功路径须真实落盘并返回相对路径
        rel = "visuals/img_0000_test.png"
        (task_dir / "visuals").mkdir(parents=True, exist_ok=True)
        (task_dir / rel).write_bytes(b"img")
        return rel

    monkeypatch.setattr(ai_image_mod, "_localize_image", _localize_ok)

    # 生成期间（_generate_frame_preview 已开始）快照 storyboard：应见 running
    real_gen = svc._generate_frame_preview
    observed = {}

    async def _spy(task_id, fid, user_id, *, op_id):  # 帧身份计划 PR1b：后台预览按帧 id + 本轮 op_id
        observed["during"] = _read_frame(task_dir)
        return await real_gen(task_id, fid, user_id, op_id=op_id)

    svc._generate_frame_preview = _spy

    class _Req:
        class app:
            class state:
                video_gen_service = svc

    resp = await vg.preview_frame_visual(_Req(), "vg_done", 0)

    assert resp["status"] == "started"
    accepted = _read_frame(task_dir)
    assert accepted.get("preview_state") == "running", "路由返回时盘面须已是 running（受理即可见）"
    assert resp["started_at"] == accepted.get("preview_state_at"), "started_at = 受理时写入的 preview_state_at"
    await asyncio.wait_for(vg._preview_inflight[("vg_done", frame_id(task_dir, 0))].task, 5)  # 登记键 = (task_id, frame_id)

    assert observed["during"].get("preview_state") == "running", "生成期间在途标记必须对前端轮询可见"
    final = _read_frame(task_dir)
    assert final["preview_state"] == "done"
    assert final["visual_url"] == "http://x/new.png"
    assert "preview_error" not in final
    assert final["preview_state_at"] > resp["started_at"], "成功终态刷新 preview_state_at（同格式 ISO 串可直接比大小）"
    assert ("vg_done", frame_id(task_dir, 0)) not in vg._preview_inflight


@pytest.mark.asyncio
async def test_preview_bg_failure_writes_error_and_keeps_old_visual(tmp_path):
    """失败路径：preview_state=error + preview_error 非空；旧 visual_url 保留（UX 约定：失败仍显旧图）。"""
    from app.gateway.routers import video_gen as vg
    from app.gateway.video_gen.service import VideoGenService

    task_dir = _write_storyboard(
        tmp_path,
        "vg_err",
        frames=[{"index": 0, "narration": "n0", "image_prompt": "p0", "visual_url": "http://x/old.png"}],
    )

    svc = VideoGenService.__new__(VideoGenService)
    svc._storage_dir = str(tmp_path)
    svc._sb_write_lock = asyncio.Lock()

    async def _boom(task_id, fid, user_id, *, op_id):
        raise RuntimeError("ark boom")

    svc._generate_frame_preview = _boom
    await vg._preview_frame_bg(svc, "vg_err", frame_id(task_dir, 0), "test-user-autouse")

    f0 = _read_frame(task_dir)
    assert f0["preview_state"] == "error"
    assert "RuntimeError" in f0["preview_error"]
    assert f0["visual_url"] == "http://x/old.png"


@pytest.mark.asyncio
async def test_set_preview_state_running_clears_stale_error(tmp_path):
    """running 单测：写入 running 且清掉旧 preview_error（新一次尝试开始，旧错误失效）。"""
    from app.gateway.video_gen.service import VideoGenService

    task_dir = _write_storyboard(
        tmp_path,
        "vg_run",
        frames=[{"index": 0, "narration": "n0", "preview_error": "上次失败"}],
    )

    svc = VideoGenService.__new__(VideoGenService)
    svc._storage_dir = str(tmp_path)
    svc._sb_write_lock = asyncio.Lock()

    await svc._set_preview_state("vg_run", frame_id(task_dir, 0), "test-user-autouse", "running", op_id="op-run")

    f0 = _read_frame(task_dir)
    assert f0["preview_state"] == "running"
    assert "preview_error" not in f0


@pytest.mark.asyncio
async def test_set_preview_state_error_truncates_message(tmp_path):
    """error 单测：附截断 200 字消息（对齐 _set_regen_state 语义）。"""
    from app.gateway.video_gen.service import VideoGenService

    task_dir = _write_storyboard(tmp_path, "vg_err2")

    svc = VideoGenService.__new__(VideoGenService)
    svc._storage_dir = str(tmp_path)
    svc._sb_write_lock = asyncio.Lock()

    await svc._set_preview_state("vg_err2", frame_id(task_dir, 0), "test-user-autouse", "error", error="x" * 300, op_id="op-err")

    f0 = _read_frame(task_dir)
    assert f0["preview_state"] == "error"
    assert len(f0["preview_error"]) == 200


# ── 条目 35（2026-09-12 缺陷批）：running 态崩溃滞留 10min 失效 ─────────────


def _write_storyboard_running(tmp_path, task_id, minutes_ago, extra_frame=None):
    from datetime import UTC, datetime, timedelta

    task_dir = tmp_path / "test-user-autouse" / "tasks" / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    at = (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat()
    frame = {
        "index": 0,
        "narration": "n0",
        "image_prompt": "p0",
        "preview_state": "running",
        "preview_state_at": at,
        "regen_state": "running",
        "regen_state_at": at,
    }
    frame.update(extra_frame or {})
    (task_dir / "storyboard.json").write_text(
        json.dumps({"title": "t", "config": {"video_type": "ai_image", "width": 1080, "height": 1920}, "frames": [frame]}),
        encoding="utf-8",
    )
    return task_dir


@pytest.mark.asyncio
async def test_set_preview_state_writes_timestamp(tmp_path):
    """条目 35：_set_preview_state 同时写 preview_state_at（失效判定依据）。"""
    from app.gateway.video_gen.service import VideoGenService

    task_dir = _write_storyboard(tmp_path, "vg_at")
    svc = VideoGenService.__new__(VideoGenService)
    svc._storage_dir = str(tmp_path)
    svc._sb_write_lock = asyncio.Lock()
    await svc._set_preview_state("vg_at", frame_id(task_dir, 0), "test-user-autouse", "running", op_id="op-at")
    f0 = _read_frame(task_dir)
    assert f0["preview_state"] == "running"
    from datetime import datetime

    datetime.fromisoformat(f0["preview_state_at"])  # ISO 可解析


def test_fold_stale_running_states_20min_error_5min_running():
    """GET 折算：>10min running → error（只改响应 dict）；5min → 保持 running；
    无时间戳的旧数据不触发（向后兼容）。"""
    from datetime import UTC, datetime, timedelta

    from app.gateway.video_gen.service import STALE_PREVIEW_RESET_MESSAGE, fold_stale_running_states

    at20 = (datetime.now(UTC) - timedelta(minutes=20)).isoformat()
    at5 = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    data = {
        "frames": [
            {"index": 0, "preview_state": "running", "preview_state_at": at20, "regen_state": "running", "regen_state_at": at20},
            {"index": 1, "preview_state": "running", "preview_state_at": at5, "regen_state": "running", "regen_state_at": at5},
            {"index": 2, "preview_state": "running"},  # 旧数据无 _at → 不触发
        ]
    }
    fold_stale_running_states(data)
    f20, f5, f_legacy = data["frames"]
    assert f20["preview_state"] == "error"
    assert f20["preview_error"] == STALE_PREVIEW_RESET_MESSAGE
    assert f20["regen_state"] == "error"
    assert "重新生成中断" in f20["regen_error"]
    assert f5["preview_state"] == "running" and f5["regen_state"] == "running"
    assert f_legacy["preview_state"] == "running"


@pytest.mark.asyncio
async def test_expire_stale_running_state_resets_on_post_entry(tmp_path):
    """POST 入口落盘重置：20min running → 磁盘真的变 error+可重试文案；5min 不动。"""
    from app.gateway.video_gen.service import STALE_PREVIEW_RESET_MESSAGE, VideoGenService

    svc = VideoGenService.__new__(VideoGenService)
    svc._storage_dir = str(tmp_path)
    svc._sb_write_lock = asyncio.Lock()

    task_dir = _write_storyboard_running(tmp_path, "vg_stale", 20)
    await svc._expire_stale_running_state("vg_stale", frame_id(task_dir, 0), "test-user-autouse", state_key="preview_state", error_key="preview_error", message=STALE_PREVIEW_RESET_MESSAGE)
    f0 = _read_frame(task_dir)
    assert f0["preview_state"] == "error"
    assert f0["preview_error"] == "预览中断，请重试"

    task_dir2 = _write_storyboard_running(tmp_path, "vg_fresh", 5)
    await svc._expire_stale_running_state("vg_fresh", frame_id(task_dir2, 0), "test-user-autouse", state_key="preview_state", error_key="preview_error", message=STALE_PREVIEW_RESET_MESSAGE)
    assert _read_frame(task_dir2)["preview_state"] == "running"


def test_get_storyboard_folds_stale_running_without_disk_write(tmp_path):
    """GET storyboard 集成：>10min running 读出折算为 error；磁盘保持 running（不落盘）。"""
    from unittest.mock import AsyncMock, MagicMock

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.gateway.routers.video_gen import router

    task_dir = _write_storyboard_running(tmp_path, "vg_fold", 20, extra_frame={"id": "b" * 32})
    app = FastAPI()
    app.include_router(router)
    svc = MagicMock()
    svc.get_task = AsyncMock(return_value=SimpleNamespace(status="ready", payload="{}", progress=100))
    svc._storage_dir = str(tmp_path)
    app.state.video_gen_service = svc
    client = TestClient(app)

    resp = client.get("/api/video/tasks/vg_fold/storyboard")
    assert resp.status_code == 200, resp.text
    f0 = resp.json()["frames"][0]
    assert f0["preview_state"] == "error"
    assert f0["preview_error"] == "预览中断，请重试"
    # 不落盘：磁盘仍是 running（写入口才落盘）
    assert _read_frame(task_dir)["preview_state"] == "running"


# ── 2026-12-09 复核批 M7：GET 折算跳过本进程在途帧 ───────────────────────────


def _write_two_running_frames(tmp_path, task_id):
    """两帧都在 20 分钟前写了 running（远超 10 分钟折算线），帧 id 固定为 a*32 / b*32。"""
    from datetime import UTC, datetime, timedelta

    task_dir = tmp_path / "test-user-autouse" / "tasks" / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    at = (datetime.now(UTC) - timedelta(minutes=20)).isoformat()
    frames = [{"index": i, "id": c * 32, "narration": f"n{i}", "image_prompt": f"p{i}", "regen_state": "running", "regen_state_at": at, "preview_state": "running", "preview_state_at": at} for i, c in enumerate("ab")]
    (task_dir / "storyboard.json").write_text(json.dumps({"title": "t", "config": {"video_type": "ai_image", "width": 1080, "height": 1920}, "frames": frames}), encoding="utf-8")
    return task_dir


def test_get_storyboard_does_not_fold_inflight_running_frame(tmp_path):
    """GET 集成：同一份盘面，帧 a 在 ``_regen_inflight`` / ``_preview_inflight`` 里 → 读出仍是 running；
    帧 b 不在途 → 照常折成 error。清空登记表后两帧都折成 error（证明只跳过在途，不是整体不折算）。
    修前本进程仍在途的长生重生（最坏约 13.5min > 10min 阈值）被折成 error → 前端判 resolved →
    假失败 + 轮询停 → 真成功永不提示。"""
    from unittest.mock import AsyncMock, MagicMock

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.gateway.routers import video_gen as vg
    from app.gateway.routers.video_gen import router

    task_dir = _write_two_running_frames(tmp_path, "vg_inflight_fold")
    app = FastAPI()
    app.include_router(router)
    svc = MagicMock()
    svc.get_task = AsyncMock(return_value=SimpleNamespace(status="ready", payload="{}", progress=100))
    svc._storage_dir = str(tmp_path)
    app.state.video_gen_service = svc
    client = TestClient(app)

    vg._regen_inflight[("vg_inflight_fold", "a" * 32)] = vg.InflightOp(frame_id="a" * 32, frame_index=0, op_id="op-regen", task=None)
    vg._preview_inflight[("vg_inflight_fold", "a" * 32)] = vg.InflightOp(frame_id="a" * 32, frame_index=0, op_id="op-preview", task=None)
    try:
        frames = client.get("/api/video/tasks/vg_inflight_fold/storyboard").json()["frames"]
        assert frames[0]["regen_state"] == "running" and frames[0]["preview_state"] == "running", "本进程在途的帧不得被折算"
        assert frames[1]["regen_state"] == "error" and frames[1]["preview_state"] == "error", "不在途的帧照常折算"
    finally:
        vg._regen_inflight.clear()
        vg._preview_inflight.clear()

    frames = client.get("/api/video/tasks/vg_inflight_fold/storyboard").json()["frames"]
    assert [f["regen_state"] for f in frames] == ["error", "error"], "没有在途登记时两帧都折算（跨进程 / 崩溃残留兜底不变）"
    assert _read_frame(task_dir)["regen_state"] == "running", "折算只改响应，不落盘"


def test_fold_stale_running_states_skips_inflight_frames():
    """纯函数级：``skip_frame_ids`` 命中 / 未命中 / ``None`` 三态（缺省行为不变）。"""
    from datetime import UTC, datetime, timedelta

    from app.gateway.video_gen.service import fold_stale_running_states

    at20 = (datetime.now(UTC) - timedelta(minutes=20)).isoformat()

    def _frame(fid: str) -> dict:
        return {"index": 0, "id": fid, "preview_state": "running", "preview_state_at": at20, "regen_state": "running", "regen_state_at": at20}

    data = {"frames": [_frame("hit"), _frame("miss")]}
    fold_stale_running_states(data, skip_frame_ids={"hit"})
    assert data["frames"][0]["regen_state"] == "running" and data["frames"][0]["preview_state"] == "running"
    assert data["frames"][1]["regen_state"] == "error" and data["frames"][1]["preview_state"] == "error"

    for kwargs in ({}, {"skip_frame_ids": None}, {"skip_frame_ids": set()}):
        d = {"frames": [_frame("hit")]}
        fold_stale_running_states(d, **kwargs)
        assert d["frames"][0]["regen_state"] == "error" and d["frames"][0]["preview_state"] == "error", kwargs


# ── 2026-12-09 复核批 M9 后端半：GET storyboard 合并 audio_regen_running ──────


@pytest.mark.parametrize("payload,expected", [('{"audio_regen_running": true}', True), ("{}", False), ('{"audio_regen_running": false}', False)])
def test_get_storyboard_exposes_audio_regen_running(tmp_path, payload, expected):
    """课程分镜页的 batchAudioRunning 原来读冻结的 task payload（``enabled:false``），改读随 storyboard 轮询的
    实时字段：GET 响应必须带 ``audio_regen_running``（payload 有 / 无该键两种）。"""
    from unittest.mock import AsyncMock, MagicMock

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.gateway.routers.video_gen import router

    _write_two_running_frames(tmp_path, "vg_audio_flag")
    app = FastAPI()
    app.include_router(router)
    svc = MagicMock()
    svc.get_task = AsyncMock(return_value=SimpleNamespace(status="ready", payload=payload, progress=100))
    svc._storage_dir = str(tmp_path)
    app.state.video_gen_service = svc

    resp = TestClient(app).get("/api/video/tasks/vg_audio_flag/storyboard")

    assert resp.status_code == 200, resp.text
    assert resp.json()["audio_regen_running"] is expected
