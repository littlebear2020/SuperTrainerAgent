"""在途重生期间不得改帧输入（2026-12-09 帧身份复核批 M3 + N1）。

修前：帧重生在途时 PUT 帧（改 ``image_prompt`` / ``visual_source``）、任务级一键关图文卡、重生画面描述
（付费 LLM 写 ``image_prompt``）都只有状态门、没有在途守卫——写进去就与在途那一轮的结果不符：随后按旧提示词
生成的付费图被提交并标 ``visual_committed=True``，用户以为改生效了。

只挡**在途重生**（D2）：在途预览由预览提交点的指纹复核收口（不符时落可见 error 终态），不在本批加 409。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_frame_id_addressing import BASE, T, _app, _disk, _hdr, _ids

REGEN_IN_FLIGHT = "该镜正在重新生成，请等待完成后再操作"


def _set_frame(task_dir, index: int, **fields) -> None:
    """直接改写盘面某一帧的字段（模拟「那一轮重生正在跑」的盘面形态）。"""
    raw = _disk(task_dir)
    raw["frames"][index].update(fields)
    (task_dir / "storyboard.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")


def _running_at(minutes_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat()


@pytest.fixture(autouse=True)
def _clean_registries():
    from app.gateway.routers import video_gen as router_mod

    router_mod._regen_inflight.clear()
    yield
    router_mod._regen_inflight.clear()


# ── M3：PUT 帧 ───────────────────────────────────────────────────────────────


def test_put_frame_rejected_while_frame_regen_running(tmp_path):
    """目标帧 regen_state=running 且未过 10 分钟折算线 → PUT 409；盘面一个字节都不变（updater 提前 return），
    ``pending_regen_frames`` 不被创建。锁内复核是必须的：入口快照与写盘之间有窗口。"""
    client, task_dir, _ = _app(tmp_path, status="ready", n=3)
    ids = _ids(task_dir)
    _set_frame(task_dir, 1, regen_state="running", regen_state_at=_running_at(1))
    before = _disk(task_dir)

    resp = client.put(f"{BASE}/storyboard/frames/1", json={"image_prompt": "新提示词", "narration": "新旁白"}, headers=_hdr(ids[1]))

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == REGEN_IN_FLIGHT
    assert _disk(task_dir) == before, "被拒的编辑不得写盘（含 pending / subtitle_locked 等副作用）"
    assert "pending_regen_frames" not in _disk(task_dir)


def test_put_frame_allowed_when_regen_running_is_stale(tmp_path):
    """regen_state_at 早于 10 分钟（进程重启后 bg 丢失、GET 侧已折算 error）→ 豁免：PUT 200 且写入生效。
    与上传端点同口径（``_frame_state_is_stale``）。"""
    client, task_dir, _ = _app(tmp_path, status="ready", n=3)
    ids = _ids(task_dir)
    _set_frame(task_dir, 1, regen_state="running", regen_state_at=_running_at(20))

    resp = client.put(f"{BASE}/storyboard/frames/1", json={"image_prompt": "新提示词"}, headers=_hdr(ids[1]))

    assert resp.status_code == 200, resp.text
    assert _disk(task_dir)["frames"][1]["image_prompt"] == "新提示词"


def test_put_frame_other_frame_regen_running_allowed(tmp_path):
    """别的帧在途 → 本帧 PUT 照常 200（帧级守卫，不误伤）。"""
    client, task_dir, _ = _app(tmp_path, status="ready", n=3)
    ids = _ids(task_dir)
    _set_frame(task_dir, 0, regen_state="running", regen_state_at=_running_at(1))

    resp = client.put(f"{BASE}/storyboard/frames/1", json={"image_prompt": "新提示词"}, headers=_hdr(ids[1]))

    assert resp.status_code == 200, resp.text
    assert _disk(task_dir)["frames"][1]["image_prompt"] == "新提示词"


# ── N1：任务级一键关图文卡 / 重生画面描述 ────────────────────────────────────


def test_bulk_disable_graphic_rejected_while_regen_in_flight(tmp_path):
    """``visual_source`` 在预览提交指纹的输入组里：任务有帧重生在途时一键关图文卡 → 409，盘面 visual_source 不变。"""
    from app.gateway.routers.video_gen import InflightOp

    client, task_dir, _ = _app(tmp_path, status="ready", n=3)
    ids = _ids(task_dir)
    _set_frame(task_dir, 0, visual_source="graphic")
    before = _disk(task_dir)

    from app.gateway.routers import video_gen as router_mod

    router_mod._regen_inflight[(T, ids[1])] = InflightOp(frame_id=ids[1], frame_index=1, op_id="op-inflight", task=MagicMock())
    try:
        resp = client.post(f"{BASE}/storyboard/visual-source/bulk", json={"action": "disable_graphic"})
    finally:
        router_mod._regen_inflight.pop((T, ids[1]), None)

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == "有帧正在重新生成，请等待完成后再关闭图文卡"
    assert _disk(task_dir) == before, "被拒的批量关图文卡不得写盘"
    assert _disk(task_dir)["frames"][0]["visual_source"] == "graphic"


def test_regenerate_prompt_rejected_while_frame_regen_running(tmp_path):
    """重生画面描述是付费 LLM 写 ``image_prompt`` 的帧输入写入口：目标帧在途 → 409，且 planner 一次都没被调用。"""
    from app.gateway.routers.video_gen import InflightOp

    client, task_dir, _ = _app(tmp_path, n=3)
    ids = _ids(task_dir)
    _set_frame(task_dir, 1, regen_state="running", regen_state_at=_running_at(1))
    before = _disk(task_dir)
    calls: list[int] = []

    async def _spy(*args, **kwargs):
        calls.append(1)
        return ["重生后的画面描述"]

    from app.gateway.routers import video_gen as router_mod

    router_mod._regen_inflight[(T, ids[1])] = InflightOp(frame_id=ids[1], frame_index=1, op_id="op-inflight", task=MagicMock())
    try:
        with patch("deerflow.models.create_chat_model", return_value=MagicMock()), patch("app.gateway.video_gen.orchestration.storyboard_planner._generate_image_prompts", new=AsyncMock(side_effect=_spy)):
            resp = client.post(f"{BASE}/storyboard/frames/1/regenerate_prompt", headers=_hdr(ids[1]))
    finally:
        router_mod._regen_inflight.pop((T, ids[1]), None)

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == REGEN_IN_FLIGHT
    assert calls == [], "被拒的请求不得调用付费 LLM"
    assert _disk(task_dir) == before


# ── M-3（2026-12-10 评审复核）：缺 / 不可解析时间戳的 running 不算「可证在途」 ──────────
# 修前守卫是 `not _frame_state_is_stale(...)`，缺时间戳时它返回 False → 每次 PUT / 上传都 409；
# GET 侧折算按向后兼容也不动它 → 这一帧永久锁死，只能点「重新生成」才解。
# 真实在途的一轮由 service._set_regen_state 同时写 state 与 state_at，不会缺时间戳。


def test_put_frame_allowed_when_regen_running_has_no_timestamp(tmp_path):
    """running 但 regen_state_at 缺失（2026-09-12 之前的旧数据 / 脏数据）→ 豁免：PUT 200 且写入生效。"""
    client, task_dir, _ = _app(tmp_path, status="ready", n=3)
    ids = _ids(task_dir)
    _set_frame(task_dir, 1, regen_state="running", regen_state_at=None)

    resp = client.put(f"{BASE}/storyboard/frames/1", json={"image_prompt": "新提示词"}, headers=_hdr(ids[1]))

    assert resp.status_code == 200, resp.text
    assert _disk(task_dir)["frames"][1]["image_prompt"] == "新提示词"


def test_put_frame_allowed_when_regen_running_timestamp_unparseable(tmp_path):
    """running 但 regen_state_at 不是 ISO 时间（脏数据）→ 同样豁免。"""
    client, task_dir, _ = _app(tmp_path, status="ready", n=3)
    ids = _ids(task_dir)
    _set_frame(task_dir, 1, regen_state="running", regen_state_at="昨天")

    resp = client.put(f"{BASE}/storyboard/frames/1", json={"image_prompt": "新提示词"}, headers=_hdr(ids[1]))

    assert resp.status_code == 200, resp.text
    assert _disk(task_dir)["frames"][1]["image_prompt"] == "新提示词"


def test_upload_rejected_while_frame_regen_running(tmp_path):
    """目标帧在途（时间戳新鲜）→ 上传替换 409、不写盘（既有守卫，钉住不被 M-3 豁免误伤）。"""
    client, task_dir, _ = _app(tmp_path, status="ready", n=3)
    ids = _ids(task_dir)
    _set_frame(task_dir, 1, regen_state="running", regen_state_at=_running_at(1))

    resp = client.post(f"{BASE}/frames/1/upload-visual", files={"file": ("f.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32, "image/png")}, headers=_hdr(ids[1]))

    assert resp.status_code == 409, resp.text
    assert _disk(task_dir)["frames"][1].get("local_visual_path") is None, "被拒的上传不得写盘"


def test_upload_allowed_when_regen_running_has_no_timestamp(tmp_path):
    """running 但缺时间戳 → 上传替换照常 200：它是这类帧的免费出口，不能堵成「请等待完成」。"""
    client, task_dir, _ = _app(tmp_path, status="ready", n=3)
    ids = _ids(task_dir)
    _set_frame(task_dir, 1, regen_state="running", regen_state_at=None)

    resp = client.post(f"{BASE}/frames/1/upload-visual", files={"file": ("f.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32, "image/png")}, headers=_hdr(ids[1]))

    assert resp.status_code == 200, resp.text
    frame = _disk(task_dir)["frames"][1]
    assert frame["local_visual_path"] == resp.json()["path"]
    assert "regen_state" not in frame, "上传是有效修复，清掉滞留的 running"
