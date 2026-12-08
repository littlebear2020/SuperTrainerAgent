"""单帧预览异步化：202 立即返回 + 后台生成 + 失败写 preview_error + 在途去重。

2026-12-04（预览按轮次结案 D2）：running 改由路由派发前同步写，202 响应带 started_at（= 帧上 running 的
preview_state_at），already_running 也带——本文件的 _Svc 桩同样落盘，供 already_running 回读。
"""

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from _regen_helpers import frame_id
from fastapi import HTTPException

from app.gateway.video_gen.frame_rounds import RoundStart
from app.gateway.video_gen.service import VideoGenService
from app.gateway.video_gen.storyboard import ensure_frame_ids

_PREVIEW_TS = "2026-12-04T00:00:00.000000+00:00"


def _write_preview_state(storage_dir, task_id, fid, state):
    """桩版 _set_preview_state：落盘 preview_state/preview_state_at 并返回 RoundStart（与真实现同契约；按帧 id 定位）。"""
    p = Path(storage_dir) / "test-user-autouse" / "tasks" / task_id / "storyboard.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    for f in data["frames"]:
        if f.get("id") == fid:
            f["preview_state"] = state
            f["preview_state_at"] = _PREVIEW_TS
    p.write_text(json.dumps(data), encoding="utf-8")
    return RoundStart(_PREVIEW_TS, 1)


def _make_request(svc):
    class _Req:
        class app:
            class state:
                video_gen_service = svc

    return _Req()


def _write_storyboard(tmp_path, task_id="vg_a", frames=None):
    task_dir = tmp_path / "test-user-autouse" / "tasks" / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    sb = {
        "title": "t",
        "config": {"video_type": "ai_image", "width": 1080, "height": 1920},
        "frames": frames if frames is not None else [{"index": 0, "narration": "n0", "image_prompt": "p0"}],
    }
    ensure_frame_ids(sb)  # 帧身份计划 PR1b：受理按帧 id，夹具落盘即带 id（= 真实盘面首次写入后的形态）
    (task_dir / "storyboard.json").write_text(json.dumps(sb), encoding="utf-8")
    return task_dir


@pytest.fixture(autouse=True)
def _clean_preview_state():
    from app.gateway.routers import video_gen as vg

    vg._preview_inflight.clear()
    vg._preview_all_running.clear()
    yield
    vg._preview_inflight.clear()
    vg._preview_all_running.clear()


class _Task:
    def __init__(self, status="draft"):
        self.status = status


@pytest.mark.asyncio
async def test_preview_returns_started_immediately(tmp_path, monkeypatch):
    """合法请求 → {"status": "started"}，后台函数被调度（测试里替换为 noop）。"""
    from app.gateway.routers import video_gen as vg

    _write_storyboard(tmp_path, "vg_ok")

    class _Svc:
        _storage_dir = str(tmp_path)
        _active_tasks: dict = {}  # 任务级 × 预览互斥反方向预检读取（D11）：无在途管线
        _frame_ids_ready = VideoGenService._frame_ids_ready  # 夹具已带帧 id → 真实现只读盘、不取写锁

        async def get_task(self, task_id, user_id):
            return _Task()

        async def _expire_stale_running_state(self, *a, **kw):  # 条目 35：POST 入口失效重置（no-op）
            return None

        async def _set_preview_state(self, task_id, fid, user_id, state, error=None, *, op_id):
            return _write_preview_state(self._storage_dir, task_id, fid, state)

    spawned = {"n": 0}

    async def _noop_bg(*a):
        spawned["n"] += 1

    monkeypatch.setattr(vg, "_preview_frame_bg", _noop_bg)
    result = await vg.preview_frame_visual(_make_request(_Svc()), "vg_ok", 0)
    assert {k: v for k, v in result.items() if k != "op_id"} == {"status": "started", "round": 1, "started_at": _PREVIEW_TS}  # 轮次协议 PR2：202 带 op_id / round
    assert re.fullmatch(r"[0-9a-f]{32}", result["op_id"]), "缺省 key 由服务端生成"
    await asyncio.sleep(0)  # 让调度的后台任务跑完
    assert spawned["n"] == 1


@pytest.mark.asyncio
async def test_preview_validation_still_synchronous_400(tmp_path):
    """无 image_prompt → 仍同步 400（不起后台任务）。"""
    from app.gateway.routers import video_gen as vg

    _write_storyboard(tmp_path, "vg_noprompt", frames=[{"index": 0, "narration": "n0"}])

    class _Svc:
        _storage_dir = str(tmp_path)
        _active_tasks: dict = {}  # 任务级 × 预览互斥反方向预检读取（D11）：无在途管线
        _frame_ids_ready = VideoGenService._frame_ids_ready  # 夹具已带帧 id → 真实现只读盘、不取写锁

        async def get_task(self, task_id, user_id):
            return _Task()

        async def _expire_stale_running_state(self, *a, **kw):  # 条目 35：POST 入口失效重置（no-op）
            return None

        async def _set_preview_state(self, task_id, fid, user_id, state, error=None, *, op_id):
            return _write_preview_state(self._storage_dir, task_id, fid, state)

    with pytest.raises(HTTPException) as exc:
        await vg.preview_frame_visual(_make_request(_Svc()), "vg_noprompt", 0)
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_preview_inflight_dedup(tmp_path, monkeypatch):
    """同帧已在途 → already_running，不重复生成。"""
    from app.gateway.routers import video_gen as vg

    _write_storyboard(tmp_path, "vg_dup")

    class _Svc:
        _storage_dir = str(tmp_path)
        _active_tasks: dict = {}  # 任务级 × 预览互斥反方向预检读取（D11）：无在途管线
        _frame_ids_ready = VideoGenService._frame_ids_ready  # 夹具已带帧 id → 真实现只读盘、不取写锁

        async def get_task(self, task_id, user_id):
            return _Task()

        async def _expire_stale_running_state(self, *a, **kw):  # 条目 35：POST 入口失效重置（no-op）
            return None

        async def _set_preview_state(self, task_id, fid, user_id, state, error=None, *, op_id):
            return _write_preview_state(self._storage_dir, task_id, fid, state)

    gate = asyncio.Event()

    async def _slow_bg(*a):
        await gate.wait()

    monkeypatch.setattr(vg, "_preview_frame_bg", _slow_bg)
    req = _make_request(_Svc())
    r1 = await vg.preview_frame_visual(req, "vg_dup", 0)
    r2 = await vg.preview_frame_visual(req, "vg_dup", 0)
    assert r1["status"] == "started" and r1["round"] == 1 and r1["started_at"] == _PREVIEW_TS
    assert r2 == {"status": "already_running", "op_id": r1["op_id"], "round": 1, "started_at": _PREVIEW_TS}, "already_running 带在途那一轮的 op_id / round 与该帧 running 的 started_at"
    gate.set()


@pytest.mark.asyncio
async def test_preview_bg_failure_writes_preview_error(tmp_path):
    """后台生成异常 → storyboard.json 对应帧写入 preview_error；在途登记被清理。"""
    from app.gateway.routers import video_gen as vg
    from app.gateway.video_gen.service import VideoGenService

    task_dir = _write_storyboard(tmp_path, "vg_err")

    svc = VideoGenService.__new__(VideoGenService)
    svc._storage_dir = str(tmp_path)
    svc._sb_write_lock = asyncio.Lock()

    async def _boom(task_id, fid, user_id, *, op_id):
        raise RuntimeError("ark boom")

    svc._generate_frame_preview = _boom
    await vg._preview_frame_bg(svc, "vg_err", frame_id(task_dir, 0), "test-user-autouse")

    data = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    assert "RuntimeError" in data["frames"][0]["preview_error"]
    assert ("vg_err", frame_id(task_dir, 0)) not in vg._preview_inflight


@pytest.mark.asyncio
async def test_generate_frame_preview_success_clears_preview_error(tmp_path, monkeypatch):
    """重生成功 → visual_url 写入且旧 preview_error 被清除。"""
    from app.gateway.video_gen import service as svc_mod
    from app.gateway.video_gen.service import VideoGenService

    task_dir = _write_storyboard(
        tmp_path,
        "vg_clr",
        frames=[{"index": 0, "narration": "n0", "image_prompt": "p0", "preview_error": "old"}],
    )

    svc = VideoGenService.__new__(VideoGenService)
    svc._storage_dir = str(tmp_path)
    svc._sb_write_lock = asyncio.Lock()
    svc._config = SimpleNamespace(ai_image_provider="seedream")

    class _Repo:
        async def get(self, task_id, user_id=None):
            return SimpleNamespace(payload="{}")

    svc.repo = _Repo()

    class _Img:
        async def generate_image(self, prompt, **kwargs):
            return SimpleNamespace(url="http://x/p.png")

    # E7：预览图经 make_ai_image(payload.image_provider) 与正式渲染同源——
    # None（未选择）→ 默认实例。
    _img = _Img()
    svc._providers = SimpleNamespace(ai_image=_img, make_ai_image=lambda name: _img)
    monkeypatch.setattr(svc_mod, "_inject_project_character_context", lambda *a, **k: None)
    monkeypatch.setattr(svc_mod, "_warn_if_image_provider_not_i2i", lambda *a, **k: None)

    # 2026-12-04 Task 4（D6）：存本地失败不再标 done+URL——成功路径须真实落盘（修前依赖下载失败仍 done）
    from app.gateway.video_gen.visual_sources import ai_image as ai_image_mod

    async def _localize_ok(url, frame, task_dir_, **kwargs):
        rel = "visuals/img_0000_test.png"
        (task_dir_ / "visuals").mkdir(parents=True, exist_ok=True)
        (task_dir_ / rel).write_bytes(b"img")
        return rel

    monkeypatch.setattr(ai_image_mod, "_localize_image", _localize_ok)

    url = await svc._generate_frame_preview("vg_clr", frame_id(task_dir, 0), "test-user-autouse", op_id="op-clr")
    assert url == "http://x/p.png"
    data = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    assert data["frames"][0]["visual_url"] == "http://x/p.png"
    assert "preview_error" not in data["frames"][0]
