"""帧身份 PR2：单帧预览 / 重生的轮次协议（2026-12-08 帧身份计划 §3.3 / §3.4、D5–D8）。

修前「这是哪一轮」只在 202 响应里（``started_at``），而响应会慢、会丢：同一个请求重发会开新轮、再调一次
Provider（重复扣费）；加入他人在途轮次的请求拿不到那一轮的身份。修后每轮的身份是客户端生成的
``Idempotency-Key``（= 本轮 ``op_id``）与帧上递增的 ``<ch>_round``：同一个 key 重发返回 ``replayed``、不派发；
加入在途轮次返回那一轮的 op_id / round。Provider 一律用桩并断言调用次数。
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from _regen_helpers import frame_id, raw_frame
from fastapi import HTTPException
from test_frame_preview_writeback_isolation import (
    U,
    _dict,
    _frame,
    _make_route_request,
    _preview_service,
    _StubImageProvider,
    _write_task,
)
from test_frame_regenerate_target_outcome import _make_service, _ready_task, _route_svc, _task_dir
from test_video_gen_edit_effectiveness import _fake_request, _ffmpeg_fake, _regen_service, _seed_regen_task

from app.gateway.routers.video_gen import (
    RegenerateFrameRequest,
    _preview_all_bg,
    _preview_inflight,
    _regen_inflight,
    preview_frame_visual,
    regenerate_all_audio,
    regenerate_frame,
)
from app.gateway.video_gen.service import STALE_PREVIEW_RESET_MESSAGE, fold_stale_running_states
from app.gateway.video_gen.storyboard import StoryboardFrame

T = "op_proto"
BATCH = "vg_edit"  # 批量配音夹具（test_video_gen_edit_effectiveness）的任务 id
_HEX32 = re.compile(r"^[0-9a-f]{32}$")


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
    tables = (router._preview_inflight, router._regen_inflight, router._regen_visual_inflight, router._preview_all_running)
    svc_mod._reset_preview_sem_for_test()
    for table in tables:
        table.clear()
    yield
    svc_mod._reset_preview_sem_for_test()
    for table in tables:
        table.clear()


async def _preview(svc, task_id: str, idx: int, fid: str | None, key: str | None = None) -> dict:
    """经路由入口发起单帧预览（``X-Frame-Id`` + 可选 ``Idempotency-Key``）。"""
    return await asyncio.wait_for(preview_frame_visual(_make_route_request(svc), task_id, idx, x_frame_id=fid, idempotency_key=key), 5)


async def _settle(table: dict, key: tuple) -> None:
    """等在途条目的后台任务结束。"""
    entry = table.get(key)
    if entry is not None and entry.task is not None:
        await asyncio.wait_for(asyncio.shield(entry.task), 5)


async def _until(predicate) -> None:  # noqa: ANN001
    """有界等待某个同步条件成立（只用在「后台任务跑到登记点」这类时序上，每拍让出一次）。"""
    for _ in range(500):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("条件在 500 拍内未成立")


def _ready_service(tmp_path, *, n: int = 3):
    """n 镜 ready 任务 + 真 service；返回 (task_dir, svc, frame_ids)。"""
    task_dir = _task_dir(tmp_path, T, "ai_image", n=n)
    svc = _make_service(tmp_path)
    svc.repo.get = AsyncMock(return_value=_ready_task("ai_image"))
    svc.repo.update = AsyncMock()
    svc.repo.add_dirty_frame = AsyncMock()
    _route_svc(svc, "ai_image")
    return task_dir, svc, [frame_id(task_dir, i) for i in range(n)]


# ── 开轮：op_id 与 round 写在帧上 ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_running_write_begins_round_with_idempotency_key(tmp_path):
    """两轮各带自己的 key：``preview_round`` 1 → 2、``preview_op_id`` = 本轮 key；202 带 op_id / round / started_at，
    终态保留本轮的 op / round。"""
    task_dir = _write_task(tmp_path, T, [_frame(0)], {})
    svc = _preview_service(tmp_path, _StubImageProvider())
    fid = frame_id(task_dir, 0)

    r1 = await _preview(svc, T, 0, fid, "k1")
    assert r1["status"] == "started" and r1["op_id"] == "k1" and r1["round"] == 1 and r1["started_at"], r1
    running = raw_frame(task_dir, fid)
    assert (running["preview_op_id"], running["preview_round"]) == ("k1", 1), "写 running 的同一次落盘里开轮"
    assert r1["started_at"] == running["preview_state_at"]
    await _settle(_preview_inflight, (T, fid))

    r2 = await _preview(svc, T, 0, fid, "k2")
    assert r2["status"] == "started" and r2["op_id"] == "k2" and r2["round"] == 2, r2
    await _settle(_preview_inflight, (T, fid))

    done = raw_frame(task_dir, fid)
    assert done["preview_state"] == "done" and (done["preview_op_id"], done["preview_round"]) == ("k2", 2)


# ── 幂等重放（D7）：同一个 key 不开新轮、不派发 ─────────────────────────────


@pytest.mark.asyncio
async def test_replay_while_in_flight_returns_replayed_without_second_dispatch(tmp_path):
    """在途期间同一个 key 重发 → ``replayed``（op_id 为 k1）；Provider 只调用 1 次、登记里只有 1 个后台任务。"""
    task_dir = _write_task(tmp_path, T, [_frame(0)], {})
    provider = _StubImageProvider(gate=True)
    svc = _preview_service(tmp_path, provider)
    fid = frame_id(task_dir, 0)

    assert (await _preview(svc, T, 0, fid, "k1"))["status"] == "started"
    await asyncio.wait_for(provider.entered.wait(), 5)

    again = await _preview(svc, T, 0, fid, "k1")

    assert again["status"] == "replayed" and again["op_id"] == "k1" and again["round"] == 1, again
    assert [k for k in _preview_inflight if k[0] == T] == [(T, fid)], "登记里只有 1 个后台任务"
    provider.release.set()
    await _settle(_preview_inflight, (T, fid))
    assert provider.calls == ["p0"], "重放不得再调 Provider"
    assert raw_frame(task_dir, fid)["preview_round"] == 1


@pytest.mark.asyncio
async def test_replay_after_completion_does_not_start_new_round(tmp_path):
    """一轮跑完后再发同一个 key → ``replayed``：``preview_round`` 不变、Provider 仍只调用 1 次。"""
    task_dir = _write_task(tmp_path, T, [_frame(0)], {})
    provider = _StubImageProvider()
    svc = _preview_service(tmp_path, provider)
    fid = frame_id(task_dir, 0)

    await _preview(svc, T, 0, fid, "k1")
    await _settle(_preview_inflight, (T, fid))

    again = await _preview(svc, T, 0, fid, "k1")

    assert again["status"] == "replayed" and again["op_id"] == "k1" and again["round"] == 1, again
    assert provider.calls == ["p0"]
    f = raw_frame(task_dir, fid)
    assert f["preview_state"] == "done" and (f["preview_op_id"], f["preview_round"]) == ("k1", 1), "重放不改盘面"
    assert not _preview_inflight, "重放不派发"


# ── 加入在途轮次（D8）：拿到那一轮的 op_id / round；key 记进 aliases ────────


@pytest.mark.asyncio
async def test_join_returns_round_op_id_and_alias_replays(tmp_path):
    """k1 在跑时发 k2 → ``already_running``、op_id 为 k1；再发 k2 → ``replayed``、op_id 仍是 k1。"""
    task_dir = _write_task(tmp_path, T, [_frame(0)], {})
    provider = _StubImageProvider(gate=True)
    svc = _preview_service(tmp_path, provider)
    fid = frame_id(task_dir, 0)

    assert (await _preview(svc, T, 0, fid, "k1"))["status"] == "started"
    await asyncio.wait_for(provider.entered.wait(), 5)

    joined = await _preview(svc, T, 0, fid, "k2")
    assert joined["status"] == "already_running" and joined["op_id"] == "k1" and joined["round"] == 1, joined
    assert joined["started_at"], "already_running 仍带该帧 running 的 started_at（旧前端用）"

    replayed = await _preview(svc, T, 0, fid, "k2")
    assert replayed["status"] == "replayed" and replayed["op_id"] == "k1" and replayed["round"] == 1, replayed

    provider.release.set()
    await _settle(_preview_inflight, (T, fid))
    assert provider.calls == ["p0"] and raw_frame(task_dir, fid)["preview_round"] == 1, "加入在途轮次不开新轮"


@pytest.mark.asyncio
async def test_bulk_terminal_begins_round_and_click_joins_queued_frame(tmp_path):
    """批量预览排队中的帧 B（已登记、未开轮）：带 k9 点它 → ``already_running``、round 为 None、op_id 为批量给该帧
    生成的 id；放行后帧 B 的 ``preview_op_id`` 等于该 id、``preview_round == 1``（批量在终态写入时开轮）。"""
    task_dir = _write_task(tmp_path, T, [_pending(0), _pending(1)], {})
    provider = _StubImageProvider(gate=True)
    svc = _preview_service(tmp_path, provider)
    svc._config.preview_all_concurrency = 1
    fids = [frame_id(task_dir, i) for i in range(2)]

    bg = asyncio.create_task(_preview_all_bg(svc, T, [fids[0], fids[1]], U))
    try:
        await asyncio.wait_for(provider.entered.wait(), 5)  # 帧 0 在 Provider 里挂起，帧 1 在并发闸外排队
        await _until(lambda: (T, fids[1]) in _preview_inflight)
        bulk_op = _preview_inflight[(T, fids[1])].op_id

        joined = await _preview(svc, T, 1, fids[1], "k9")

        assert joined["status"] == "already_running" and joined["round"] is None and joined["op_id"] == bulk_op, joined
        assert "preview_round" not in raw_frame(task_dir, fids[1]), "批量不写 running：点的时候帧上还没开轮"
    finally:
        provider.release.set()
        await asyncio.wait_for(bg, 5)

    f1 = raw_frame(task_dir, fids[1])
    assert f1["preview_state"] == "done" and (f1["preview_op_id"], f1["preview_round"]) == (bulk_op, 1), "终态写入时开轮"
    assert provider.calls == ["p0", "p1"]


@pytest.mark.asyncio
async def test_preview_frame_deleted_during_acceptance_writes_nothing(tmp_path):
    """受理快照之后、写 running 之前帧被删（另一个标签页）：running 没落盘——响应仍是 202 ``started``（与修前一致），
    ``round`` 为 ``None``；盘上没有本轮任何状态（邻帧也不沾），Provider 不被调用。"""
    task_dir = _write_task(tmp_path, T, [_frame(0), _frame(1)], {})
    provider = _StubImageProvider()
    svc = _preview_service(tmp_path, provider)
    fid = frame_id(task_dir, 0)
    real_expire = svc._expire_stale_running_state

    async def _expire_then_delete(*args, **kwargs):
        await real_expire(*args, **kwargs)
        raw = _dict(task_dir)
        raw["frames"] = [f for f in raw["frames"] if f["id"] != fid]  # 删掉帧 0，帧 1 顶上来
        for i, f in enumerate(raw["frames"]):
            f["index"] = i
        (task_dir / "storyboard.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

    svc._expire_stale_running_state = _expire_then_delete

    resp = await _preview(svc, T, 0, fid, "k1")

    assert (resp["status"], resp["op_id"], resp["round"]) == ("started", "k1", None), resp
    await _settle(_preview_inflight, (T, fid))
    assert provider.calls == [], "帧已不在盘上：后台不调 Provider"
    survivors = _dict(task_dir)["frames"]
    assert len(survivors) == 1 and not {"preview_state", "preview_state_at", "preview_op_id", "preview_round"} & set(survivors[0]), "顶上来的帧不沾本轮状态"
    assert not _preview_inflight


# ── 重生通道同构 ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_regen_round_writes_mode(tmp_path):
    """mode=visual_only：受理即写 ``regen_mode``，``regen_round == 1``、``regen_op_id`` = key，``visual_committed``
    为 False（running 期间）；202 带 op_id / round / mode。"""
    task_dir, svc, fids = _ready_service(tmp_path)
    gate = asyncio.Event()

    async def _blocked(*args, **kwargs):
        await gate.wait()
        return {"frame_index": 1}

    svc._regenerate_frame_staged = _blocked

    resp = await asyncio.wait_for(regenerate_frame(_make_route_request(svc), T, 1, body=RegenerateFrameRequest(mode="visual_only"), x_frame_id=fids[1], idempotency_key="rk1"), 5)

    assert resp["status"] == "started" and resp["mode"] == "visual_only" and resp["op_id"] == "rk1" and resp["round"] == 1, resp
    running = raw_frame(task_dir, fids[1])
    assert (running["regen_mode"], running["regen_round"], running["regen_op_id"]) == ("visual_only", 1, "rk1")
    assert running["regen_state"] == "running" and running["visual_committed"] is False

    gate.set()
    await _settle(_regen_inflight, (T, fids[1]))
    done = raw_frame(task_dir, fids[1])
    assert done["regen_state"] == "done" and (done["regen_mode"], done["regen_round"]) == ("visual_only", 1), "终态保留本轮的 mode / round"


@pytest.mark.asyncio
async def test_regen_replay_same_key_in_flight_and_after_completion(tmp_path):
    """重生通道同构（§3.4 第 4、5 步）：rk1 在途时重发 rk1 → ``replayed``、重生只跑 1 次；跑完后再发 rk1 → 仍
    ``replayed``（``started_at`` 为 null）、``regen_round`` 不变——修前会再开一轮，再付一次生图 + 配音。"""
    task_dir, svc, fids = _ready_service(tmp_path)
    gate = asyncio.Event()
    runs: list[int] = []

    async def _blocked(*args, **kwargs):
        runs.append(1)
        await gate.wait()
        return {"frame_index": 1}

    svc._regenerate_frame_staged = _blocked

    async def _regen(key):
        return await asyncio.wait_for(regenerate_frame(_make_route_request(svc), T, 1, body=RegenerateFrameRequest(mode="visual_only"), x_frame_id=fids[1], idempotency_key=key), 5)

    r1 = await _regen("rk1")
    assert r1["status"] == "started" and (r1["op_id"], r1["round"]) == ("rk1", 1), r1

    again = await _regen("rk1")
    assert again["status"] == "replayed" and (again["op_id"], again["round"], again["mode"]) == ("rk1", 1, "visual_only"), again

    gate.set()
    await _settle(_regen_inflight, (T, fids[1]))
    done = raw_frame(task_dir, fids[1])
    assert (done["regen_state"], done["regen_op_id"], done["regen_round"]) == ("done", "rk1", 1)

    after = await _regen("rk1")
    assert after["status"] == "replayed" and (after["op_id"], after["round"], after["started_at"]) == ("rk1", 1, None), after
    assert runs == [1] and raw_frame(task_dir, fids[1])["regen_round"] == 1, "同一个 key 不开新轮、不再派发"
    assert not _regen_inflight, "重放不派发"


@pytest.mark.asyncio
async def test_batch_audio_join_returns_batch_op_id(tmp_path, monkeypatch):
    """批量配音已登记、帧 2 还在排队（未开轮）时点帧 2 重生 → ``already_running``、round 为 None、op_id 等于批量为
    该帧生成的 id；帧 2 轮到并结束后帧上 ``regen_mode == "audio_only"``。"""
    task_dir, sb = _seed_regen_task(tmp_path)
    sb["config"]["tts_speed"] = 1.5  # 强制全帧 CAS miss，走到 TTS
    (task_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")
    entered, release = asyncio.Event(), asyncio.Event()

    async def _synth(narration, *, voice_id=None, speed=1.0, output_path=None, fallback_voice=None, **kw):  # noqa: ANN001, ANN003
        if narration == "甲句旁白":
            entered.set()
            await release.wait()
        Path(output_path).write_bytes(b"mp3data")
        return SimpleNamespace(audio_path=str(output_path), srt="", duration=1.2, actual_voice_id=None)

    monkeypatch.setattr("app.gateway.video_gen.orchestration.tts.synthesize", _synth)
    monkeypatch.setattr("app.gateway.video_gen.service.run_ffmpeg", _ffmpeg_fake)
    svc = _regen_service(tmp_path)
    svc.get_task = AsyncMock(return_value=SimpleNamespace(status="ready", task_type="ai_image", payload="{}"))
    fids = [frame_id(task_dir, i) for i in range(2)]

    assert (await asyncio.wait_for(regenerate_all_audio(_fake_request(svc), BATCH), 5))["status"] == "started"
    bg = _regen_inflight[(BATCH, fids[0])].task  # 全部目标帧共用同一个后台任务
    try:
        await asyncio.wait_for(entered.wait(), 5)  # 帧 1 在 TTS 里挂起，帧 2 排队
        batch_op = _regen_inflight[(BATCH, fids[1])].op_id

        resp = await asyncio.wait_for(regenerate_frame(_fake_request(svc), BATCH, 1, body=RegenerateFrameRequest(mode="audio_only"), x_frame_id=fids[1], idempotency_key="rk9"), 5)

        assert resp["status"] == "already_running" and resp["round"] is None and resp["op_id"] == batch_op, resp
        assert resp["mode"] == "audio_only", "加入的其实是在途的批量配音：mode 从条目读出"
        assert "regen_round" not in raw_frame(task_dir, fids[1]), "点的时候帧 2 还没轮到"
    finally:
        release.set()
        await asyncio.wait_for(asyncio.shield(bg), 15)

    f1 = raw_frame(task_dir, fids[1])
    assert f1["regen_state"] == "done" and (f1["regen_mode"], f1["regen_op_id"], f1["regen_round"]) == ("audio_only", batch_op, 1), "批量配音逐帧开轮时记 mode"
    assert not [k for k in _regen_inflight if k[0] == BATCH], "结束后全部出登记"


# ── 头部校验与旧客户端 ──────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["k" * 65, "bad_key", ""])
async def test_invalid_idempotency_key_400(tmp_path, bad):
    """Idempotency-Key 不合法（65 个字符 / 含 `_` / 空串）→ 400，不写盘、不调 Provider。"""
    task_dir = _write_task(tmp_path, T, [_frame(0)], {})
    provider = _StubImageProvider()
    svc = _preview_service(tmp_path, provider)
    fid = frame_id(task_dir, 0)  # 夹具落盘时帧 id 为 null：先取 id（就地补齐会重写文件），再记基线
    before = (task_dir / "storyboard.json").read_bytes()

    with pytest.raises(HTTPException) as ei:
        await _preview(svc, T, 0, fid, bad)

    assert ei.value.status_code == 400 and ei.value.detail == "Invalid Idempotency-Key"
    assert (task_dir / "storyboard.json").read_bytes() == before and provider.calls == [] and not _preview_inflight


@pytest.mark.asyncio
async def test_legacy_request_without_key_still_works(tmp_path):
    """两个头都不带（旧前端）→ 照常 202 ``started``：``started_at`` 非空、op_id 由服务端生成、round 为 1。"""
    task_dir = _write_task(tmp_path, T, [_frame(0)], {})
    provider = _StubImageProvider()
    svc = _preview_service(tmp_path, provider)

    resp = await asyncio.wait_for(preview_frame_visual(_make_route_request(svc), T, 0), 5)

    assert resp["status"] == "started" and resp["started_at"] and resp["round"] == 1
    assert _HEX32.match(resp["op_id"]), "缺省时由服务端生成 uuid4().hex"
    fid = frame_id(task_dir, 0)
    await _settle(_preview_inflight, (T, fid))
    assert raw_frame(task_dir, fid)["preview_op_id"] == resp["op_id"] and provider.calls == ["p0"]


# ── 折算与过期重置不动轮次身份 ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_fold_and_expire_keep_round_identity(tmp_path):
    """滞留 running：GET 折算后 op / round 不变；新一轮受理时过期重置写 error 也不改 op / round，
    随后开的新轮 round = 旧值 + 1。"""
    task_dir = _write_task(tmp_path, T, [_frame(0)], {})
    stale_at = (datetime.now(UTC) - timedelta(minutes=11)).isoformat()
    raw = _dict(task_dir)
    raw["frames"][0].update({"preview_state": "running", "preview_state_at": stale_at, "preview_op_id": "k-old", "preview_round": 3})
    (task_dir / "storyboard.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    provider = _StubImageProvider()
    svc = _preview_service(tmp_path, provider)
    fid = frame_id(task_dir, 0)

    folded = {"frames": [dict(raw_frame(task_dir, fid))]}
    fold_stale_running_states(folded)
    assert folded["frames"][0]["preview_state"] == "error"
    assert (folded["frames"][0]["preview_op_id"], folded["frames"][0]["preview_round"]) == ("k-old", 3), "折算不动轮次身份"

    await svc._expire_stale_running_state(T, fid, U, state_key="preview_state", error_key="preview_error", message=STALE_PREVIEW_RESET_MESSAGE)
    expired = raw_frame(task_dir, fid)
    assert expired["preview_state"] == "error" and expired["preview_error"] == STALE_PREVIEW_RESET_MESSAGE
    assert (expired["preview_op_id"], expired["preview_round"]) == ("k-old", 3), "过期重置不动轮次身份"

    resp = await _preview(svc, T, 0, fid, "k-new")
    assert resp["round"] == 4 and resp["op_id"] == "k-new", "新一轮 round = 旧值 + 1"
    await _settle(_preview_inflight, (T, fid))
    assert (raw_frame(task_dir, fid)["preview_round"], raw_frame(task_dir, fid)["preview_op_id"]) == (4, "k-new")
