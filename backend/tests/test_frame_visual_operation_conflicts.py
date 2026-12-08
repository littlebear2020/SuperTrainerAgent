"""同帧画面互斥（2026-12-03 分镜画面独立重生与预览竞态治理计划 PR2 Task 3B / D4、D8）。

修前 ``/preview`` 与 ``/regenerate`` 各查各的 inflight 表、全文件无交叉检查：同帧的画面预览与画面重生可同时
在途——两路生成各花一次钱，迟到者覆盖先提交者；``/preview-all`` 对画面重生在途的帧照常派发。本文件经真实
路由钉住：同帧画面预览 ⇄ 画面模式重生双向 409；``/preview-all`` 待生成帧含画面在途帧时整体 409 并列出镜号；
``audio_only`` 与批量配音不进入画面互斥集；不同帧预览仍并发、同帧去重与占位语义不变。

互斥范围只作用于同一 ``(task_id, frame_id)`` 的画面预览与画面模式重生——全部登记都在单 Gateway 进程内。
"""

import asyncio
import base64
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from _regen_helpers import frame_id, inflight_op
from fastapi import HTTPException
from test_frame_regenerate_target_outcome import VOICE, U, _make_route_request, _make_service, _ready_task, _route_svc, _use_real_source

from app.gateway.video_gen.providers.base import ImageRef
from app.gateway.video_gen.storyboard import Storyboard, StoryboardConfig, StoryboardFrame, ensure_frame_ids

VISUAL_IN_FLIGHT = "该镜正在重新生成画面，请等待完成后再生成预览图"
PREVIEW_IN_FLIGHT = "该镜正在生成预览图，请等待完成后再重新生成"
BULK_BLOCKED = "正在重新生成画面，请等待完成后再批量生成预览"
_WAIT = 5


def _png(n: int) -> str:
    return "data:image/png;base64," + base64.b64encode(b"\x89PNG-new" + bytes([n]) * 600).decode()


def _fr(i: int, *, url: str | None = "http://old/{i}.png", rel: str | None = None) -> StoryboardFrame:
    u = url.replace("{i}", str(i)) if url else None
    return StoryboardFrame(index=i, narration=f"旁白{i}", image_prompt=f"p{i}", visual_url=u, visual_type="image" if u else None, local_visual_path=rel, duration=2.0)


def _write_task(tmp_path, task_id: str, frames: list[StoryboardFrame], files: dict[str, bytes] | None = None) -> Path:
    task_dir = tmp_path / U / "tasks" / task_id
    (task_dir / "visuals").mkdir(parents=True)
    for rel, data in (files or {}).items():
        (task_dir / rel).write_bytes(data)
    sb = Storyboard(title="t", config=StoryboardConfig(video_type="ai_image", width=1080, height=1920, voice_id=VOICE), frames=frames)
    raw = sb.to_dict()
    ensure_frame_ids(raw)  # 帧身份计划 PR1b：在途登记键是帧 id，夹具落盘即带 id（= 真实盘面首次写入后的形态）
    (task_dir / "storyboard.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return task_dir


class _GateProvider:
    """generate_image 进入后挂起直到 release（模拟生成在途）；按调用序号返回互异字节。"""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def generate_image(self, prompt, **kwargs):  # noqa: ANN001, ANN202
        self.calls.append(prompt)
        self.entered.set()
        await self.release.wait()
        return ImageRef(url=_png(len(self.calls)), width=1080, height=1920)


class _CountingGateProvider(_GateProvider):
    """多帧并发观测：in_flight 峰值 + 到达 expected 路即置位（有界等待，不靠 sleep 猜时序）。"""

    def __init__(self, expected: int) -> None:
        super().__init__()
        self.expected = expected
        self.in_flight = 0
        self.max_in_flight = 0
        self.entered_all = asyncio.Event()

    async def generate_image(self, prompt, **kwargs):  # noqa: ANN001, ANN202
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        if self.in_flight >= self.expected:
            self.entered_all.set()
        try:
            return await super().generate_image(prompt, **kwargs)
        finally:
            self.in_flight -= 1


class _GateTTS:
    """audio_only 重生在途：synthesize 进入后挂起。"""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def __call__(self, text, *, voice_id, speed, output_path, fallback_voice=None):  # noqa: ANN001
        from app.gateway.video_gen.orchestration.tts import TTSResult

        self.entered.set()
        await self.release.wait()
        Path(output_path).write_bytes(b"new-tts-mp3")
        return TTSResult(audio_path=output_path, srt="", duration=2.5, actual_voice_id=voice_id)


def _svc(tmp_path, task_id: str, frames: list[StoryboardFrame], *, preview_provider, regen_provider, files=None):
    """真实 VideoGenService + 路由所需的桩：预览走 _providers.make_ai_image，重生走真实 AIImageVisualSource + 桩。"""
    svc = _make_service(tmp_path)
    task_dir = _write_task(tmp_path, task_id, frames, files)
    svc._providers = SimpleNamespace(make_ai_image=lambda name: preview_provider)
    _use_real_source(svc, "ai_image", regen_provider)
    svc.repo.get = AsyncMock(return_value=_ready_task("ai_image"))
    svc.repo.update = AsyncMock()
    svc.repo.add_dirty_frame = AsyncMock()
    _route_svc(svc, "ai_image")
    return svc, task_dir


def _frame(task_dir: Path, idx: int) -> dict:
    return next(f for f in json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))["frames"] if f["index"] == idx)


def _k(task_id: str, task_dir: Path, idx: int) -> tuple[str, str]:
    """在途登记键 ``(task_id, frame_id)``（帧身份计划 PR1b：不再按 index）。"""
    return (task_id, frame_id(task_dir, idx))


async def _drain(inflight: dict, key) -> None:
    """等在途条目的后台任务结束：登记值是 ``InflightOp``（取 ``.task``），``_preview_all_running`` 仍是裸 Task。"""
    entry = inflight.get(key)
    t = getattr(entry, "task", entry)
    if t is not None and t is not asyncio.current_task():
        await asyncio.wait_for(t, _WAIT)


@pytest.fixture(autouse=True)
def _clean_tables(monkeypatch):
    """清四张 inflight 表 + 隔离角色/锚图 helper + 重建并发闸单例。"""
    from app.gateway.routers import video_gen as router
    from app.gateway.video_gen import service as svc_mod

    tables = [getattr(router, n) for n in ("_preview_inflight", "_regen_inflight", "_preview_all_running", "_regen_visual_inflight") if hasattr(router, n)]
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


def _visual() -> set:
    """路由的画面在途集合（修前不存在 → 空集，让用例在各自行为点红而不是在夹具里 AttributeError）。"""
    from app.gateway.routers import video_gen as router

    return getattr(router, "_regen_visual_inflight", set())


# ── Step 1：冲突矩阵（真实路由 + Event 挂起，不靠 sleep 猜时序）────────────────


@pytest.mark.asyncio
async def test_visual_regen_rejected_while_frame_preview_in_flight(tmp_path):
    from app.gateway.routers.video_gen import RegenerateFrameRequest, _preview_inflight, _regen_inflight, preview_frame_visual, regenerate_frame

    preview_p, regen_p = _GateProvider(), _GateProvider()
    svc, task_dir = _svc(tmp_path, "vc_p2r", [_fr(i) for i in range(3)], preview_provider=preview_p, regen_provider=regen_p)
    req = _make_route_request(svc)
    assert (await preview_frame_visual(req, "vc_p2r", 1))["status"] == "started"
    await asyncio.wait_for(preview_p.entered.wait(), _WAIT)

    with pytest.raises(HTTPException) as ei:
        await regenerate_frame(req, "vc_p2r", 1, RegenerateFrameRequest(mode="visual_only"))

    assert ei.value.status_code == 409 and PREVIEW_IN_FLIGHT in ei.value.detail
    assert _k("vc_p2r", task_dir, 1) not in _regen_inflight, "409 不得留下占位"
    assert _k("vc_p2r", task_dir, 1) not in _visual()
    assert regen_p.calls == []
    preview_p.release.set()
    await _drain(_preview_inflight, _k("vc_p2r", task_dir, 1))


@pytest.mark.asyncio
async def test_frame_preview_rejected_while_visual_regen_in_flight(tmp_path):
    from app.gateway.routers.video_gen import RegenerateFrameRequest, _preview_inflight, _regen_inflight, preview_frame_visual, regenerate_frame

    preview_p, regen_p = _GateProvider(), _GateProvider()
    svc, task_dir = _svc(tmp_path, "vc_r2p", [_fr(i) for i in range(3)], preview_provider=preview_p, regen_provider=regen_p)
    req = _make_route_request(svc)
    assert (await regenerate_frame(req, "vc_r2p", 1, RegenerateFrameRequest(mode="visual_only")))["status"] == "started"
    await asyncio.wait_for(regen_p.entered.wait(), _WAIT)

    with pytest.raises(HTTPException) as ei:
        await preview_frame_visual(req, "vc_r2p", 1)

    assert ei.value.status_code == 409 and VISUAL_IN_FLIGHT in ei.value.detail
    assert _k("vc_r2p", task_dir, 1) not in _preview_inflight
    assert preview_p.calls == [], "被拒的预览不得调用 Provider"
    regen_p.release.set()
    await _drain(_regen_inflight, _k("vc_r2p", task_dir, 1))
    assert _k("vc_r2p", task_dir, 1) not in _visual(), "重生收尾须摘除画面在途登记"
    assert _frame(task_dir, 1)["regen_state"] == "done"


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked,listed", [([1], "第 2 镜"), ([0, 2], "第 1、3 镜")])
async def test_preview_all_rejected_when_pending_frame_has_visual_regen_in_flight(tmp_path, blocked, listed):
    """待生成帧（无 visual_url）含画面在途帧 → 整个请求 409、文案列出镜号（1 基升序）、不登记、Provider 未调。"""
    from app.gateway.routers.video_gen import RegenerateFrameRequest, _preview_all_running, _regen_inflight, preview_all_frames, regenerate_frame

    preview_p = _GateProvider()
    regen_p = _GateProvider()
    svc, task_dir = _svc(tmp_path, "vc_bulk", [_fr(0, url=None), _fr(1, url=None), _fr(2, url=None)], preview_provider=preview_p, regen_provider=regen_p)
    req = _make_route_request(svc)
    for i in blocked:
        assert (await regenerate_frame(req, "vc_bulk", i, RegenerateFrameRequest(mode="visual_only")))["status"] == "started"
    await asyncio.wait_for(regen_p.entered.wait(), _WAIT)

    with pytest.raises(HTTPException) as ei:
        await preview_all_frames(req, "vc_bulk")

    assert ei.value.status_code == 409
    assert f"{listed}{BULK_BLOCKED}" in ei.value.detail
    assert "vc_bulk" not in _preview_all_running, "不启动循环"
    assert preview_p.calls == []
    regen_p.release.set()
    for i in blocked:
        await _drain(_regen_inflight, _k("vc_bulk", task_dir, i))


@pytest.mark.asyncio
async def test_preview_entries_start_normally_when_only_audio_regen_in_flight(tmp_path, monkeypatch):
    """对照：批量配音在途（与 regenerate_all_audio 入口同形的 _regen_inflight 登记）与 audio_only 重生在途
    （真实路由 + 挂起 TTS）都不进画面互斥集——/preview-all 与 /preview 照常 started。"""
    from app.gateway.routers.video_gen import RegenerateFrameRequest, _preview_all_running, _preview_inflight, _regen_inflight, preview_all_frames, preview_frame_visual, regenerate_frame

    preview_p = _GateProvider()
    preview_p.release.set()  # 预览立即返回
    svc, task_dir = _svc(tmp_path, "vc_audio", [_fr(0, url=None), _fr(1, url=None)], preview_provider=preview_p, regen_provider=_GateProvider())
    req = _make_route_request(svc)

    # 批量配音在途：regenerate_all_audio 入口把全部帧登记进 _regen_inflight（不进画面集合）
    for i in (0, 1):
        _regen_inflight[_k("vc_audio", task_dir, i)] = inflight_op(task_dir, i)
    try:
        r = await preview_all_frames(req, "vc_audio")
        assert r == {"status": "started", "count": 2}, "配音重生在途不得挡批量预览"
        await _drain(_preview_all_running, "vc_audio")
        assert sorted(preview_p.calls) == ["p0", "p1"]
    finally:
        for i in (0, 1):
            _regen_inflight.pop(_k("vc_audio", task_dir, i), None)

    # audio_only 重生在途：真实路由派发，TTS 挂起
    tts = _GateTTS()
    monkeypatch.setattr("app.gateway.video_gen.orchestration.tts.synthesize", tts)
    monkeypatch.setattr("app.gateway.video_gen.service.run_ffmpeg", AsyncMock())
    assert (await regenerate_frame(req, "vc_audio", 1, RegenerateFrameRequest(mode="audio_only")))["status"] == "started"
    await asyncio.wait_for(tts.entered.wait(), _WAIT)
    assert _k("vc_audio", task_dir, 1) not in _visual(), "audio_only 不登记画面在途集合"

    assert (await preview_frame_visual(req, "vc_audio", 1))["status"] == "started", "配音重生在途不得挡同帧预览"
    await _drain(_preview_inflight, _k("vc_audio", task_dir, 1))
    tts.release.set()
    await _drain(_regen_inflight, _k("vc_audio", task_dir, 1))


# ── Step 2：派发前重查 + 并发/去重对照 ──────────────────────────────────────


@pytest.mark.asyncio
async def test_preview_all_one_skips_frame_whose_visual_regen_started_after_entry(tmp_path):
    """窄竞态：入口检查通过后、_one 派发前才登记画面重生 → _one 重查跳过：不调 Provider、不写 preview_error；
    其余帧照常生成。（该帧随后无图也无错误，走既有 5 分钟无进展兜底——计划风险表已知边界。）"""
    from app.gateway.routers.video_gen import _preview_all_running, _regen_inflight, _regen_visual_inflight, preview_all_frames

    preview_p = _GateProvider()
    preview_p.release.set()  # 预览立即返回，不挂起
    svc, task_dir = _svc(tmp_path, "vc_race", [_fr(0, url=None), _fr(1, url=None)], preview_provider=preview_p, regen_provider=_GateProvider())
    req = _make_route_request(svc)
    assert await preview_all_frames(req, "vc_race") == {"status": "started", "count": 2}
    bg = _preview_all_running["vc_race"]
    # bg 已创建但尚未运行（无 await 让出）→ 此刻登记帧 1 的画面重生，模拟路由在入口检查之后、派发之前启动
    _regen_visual_inflight.add(_k("vc_race", task_dir, 1))
    _regen_inflight[_k("vc_race", task_dir, 1)] = inflight_op(task_dir, 1)
    try:
        await asyncio.wait_for(bg, _WAIT)
    finally:
        _regen_inflight.pop(_k("vc_race", task_dir, 1), None)
        _regen_visual_inflight.discard(_k("vc_race", task_dir, 1))

    assert preview_p.calls == ["p0"], "画面在途帧不得调用 Provider"
    f0, f1 = _frame(task_dir, 0), _frame(task_dir, 1)
    assert f0["preview_state"] == "done" and f0["visual_url"]
    assert "preview_error" not in f1 and not f1.get("visual_url"), "跳过的帧不写 preview_error、不出图"


@pytest.mark.asyncio
async def test_different_frames_preview_concurrently_and_same_frame_dedupes(tmp_path):
    """对照：不同帧预览可同时进入 Provider（并发上限不降）；同帧重复预览 already_running；
    同帧重生去重与 started_at 判代语义不变，画面在途集合恰一条。"""
    from app.gateway.routers.video_gen import RegenerateFrameRequest, _preview_inflight, _regen_inflight, preview_frame_visual, regenerate_frame

    counting = _CountingGateProvider(expected=2)
    regen_p = _GateProvider()
    svc, task_dir = _svc(tmp_path, "vc_conc", [_fr(i) for i in range(4)], preview_provider=counting, regen_provider=regen_p)
    req = _make_route_request(svc)
    assert (await preview_frame_visual(req, "vc_conc", 0))["status"] == "started"
    assert (await preview_frame_visual(req, "vc_conc", 0))["status"] == "already_running", "同帧重复预览仍 already_running"
    assert (await preview_frame_visual(req, "vc_conc", 1))["status"] == "started"
    await asyncio.wait_for(counting.entered_all.wait(), _WAIT)
    assert counting.max_in_flight == 2, "不同帧预览须能同时进入 Provider"

    r1 = await regenerate_frame(req, "vc_conc", 3, RegenerateFrameRequest(mode="visual_only"))
    r2 = await regenerate_frame(req, "vc_conc", 3, RegenerateFrameRequest(mode="visual_only"))
    assert r1["status"] == "started" and r2 == {"status": "already_running", "op_id": r1["op_id"], "round": 1, "started_at": r1["started_at"], "mode": "visual_only"}  # 轮次协议 PR2：带在途那一轮的 op_id / round / mode
    assert _visual() == {_k("vc_conc", task_dir, 3)}

    counting.release.set()
    regen_p.release.set()
    for key in (_k("vc_conc", task_dir, 0), _k("vc_conc", task_dir, 1)):
        await _drain(_preview_inflight, key)
    await _drain(_regen_inflight, _k("vc_conc", task_dir, 3))
