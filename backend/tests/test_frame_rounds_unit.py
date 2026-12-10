"""帧身份纯函数补测（2026-12-09 帧身份复核批 Task 1.8）。

上次评审列出、至今零断言 / 永不可失败的两处：

- ``frame_rounds.owns_round`` 的「过 10 分钟折算线」分支：经路由的批量用例里 ``_clear_old_errors`` 先 pop 了
  状态，这一支永远走不到；这里直接对函数断言（``owns_round`` + ``_frame_state_is_stale`` 组合）。
- ``service._required_index`` 零断言：按 id 定位到的帧必须带整数 ``index``，缺了不替它猜 0。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.gateway.video_gen.frame_rounds import RUNNING_STATE_STALE_SECONDS, _frame_state_is_stale, owns_round
from app.gateway.video_gen.service import FrameGoneError, _required_index


def _running(channel: str, op_id: str, *, age_seconds: float) -> dict:
    """帧上记着 ``op_id`` 这一轮、状态 running、已过去 ``age_seconds`` 秒。"""
    return {
        "id": "f" * 32,
        f"{channel}_op_id": op_id,
        f"{channel}_state": "running",
        f"{channel}_state_at": (datetime.now(UTC) - timedelta(seconds=age_seconds)).isoformat(),
    }


@pytest.mark.parametrize("channel", ["preview", "regen"])
def test_owns_round_other_round_running_past_stale_line_still_owns(channel):
    """帧上记着**别的**轮的 op_id 且仍 running，但已过 10 分钟折算线 → 不算在途 → 本轮仍有终态写入权
    （崩溃滞留的 running 不得让付费结果被静默丢弃）。"""
    frame = _running(channel, "other", age_seconds=RUNNING_STATE_STALE_SECONDS + 60)

    assert _frame_state_is_stale(frame, f"{channel}_state", f"{channel}_state_at") is True
    assert owns_round(frame, channel, "mine") is True


@pytest.mark.parametrize("channel", ["preview", "regen"])
def test_owns_round_other_round_running_within_stale_line_does_not_own(channel):
    """对照：别的轮次 running 且未过折算线 → 本轮不写（被更新的一轮取代）。"""
    frame = _running(channel, "other", age_seconds=60)

    assert _frame_state_is_stale(frame, f"{channel}_state", f"{channel}_state_at") is False
    assert owns_round(frame, channel, "mine") is False


def test_required_index_returns_disk_index_including_zero():
    """正常分支：返回盘上的 index；0 是合法值，不得被当成假值。"""
    assert _required_index({"id": "x", "index": 0}, "x") == 0
    assert _required_index({"id": "x", "index": 7}, "x") == 7


def test_required_index_missing_index_raises_frame_gone():
    """缺 index：不替它猜 0（后续按 index 记的 dirty / pending / 文件名会落到别的帧上）。"""
    with pytest.raises(FrameGoneError, match="has no index"):
        _required_index({"id": "x"}, "x")


@pytest.mark.parametrize("bad", ["2", 2.0, True, None, [1]])
def test_required_index_non_integer_index_raises_frame_gone(bad):
    """index 不是整数（字符串 / 浮点 / bool / null / 列表）→ 同缺 index：``_disk_index`` 退不回落到
    受理时的路径 index（bool 是 int 子类，必须显式排除）。"""
    with pytest.raises(FrameGoneError, match="has no index"):
        _required_index({"id": "x", "index": bad}, "x")
