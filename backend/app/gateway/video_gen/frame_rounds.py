"""帧身份与单帧操作轮次协议（2026-12-08 帧身份计划 D5–D8、§3.3 / §3.4）。

「这是哪一轮」不靠时间戳推断：每开一轮，在同一次锁内写入里给帧写 ``<通道>_op_id``（本轮身份）与递增的
``<通道>_round``。单帧操作在写 running 时开轮；批量预览不写 running，在终态写入时开轮；批量配音逐帧写
running 时开轮。终态写入只认「帧上记着本轮 op_id」——op_id 由客户端经 ``Idempotency-Key`` 带来，
同一个 key 重发返回 ``replayed``、不开新轮、不调 Provider。

只依赖标准库：service 与 router 共用，谁也不反向依赖谁。
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Literal, NamedTuple

Channel = Literal["preview", "regen"]

# Idempotency-Key 的合法形态（D6）：客户端用 uuid 一类的 token，长度 1–64，只含字母 / 数字 / 连字符。
_IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")

# 条目 35（2026-09-12 缺陷批）：preview_state/regen_state="running" 崩溃滞留无 TTL
# → storyboard.json 永久脏数据 + 崩溃后需手动重点。失效阈值 10min = 最长 provider
# 超时（240-300s，seedream/gpt_image2 read_timeout）×2 余量，不误杀合法在途。
# 实现位：POST 入口落盘重置（service._expire_stale_running_state）；
# GET storyboard 高频轮询路径只读出折算（service.fold_stale_running_states）**不落盘**。
# 无 *_at 时间戳的旧数据不触发（向后兼容）。定义在这里：终态守卫要知道「帧上那一轮」是否仍在途。
RUNNING_STATE_STALE_SECONDS = 600


class RoundStart(NamedTuple):
    """一轮开成后的身份：``started_at`` 是写 running 时落盘的 ``<通道>_state_at``（202 的 ``started_at``，旧前端按它
    判终态），``round`` 是本轮序号。``round == 0`` 表示这一写没有开成轮（帧已不在盘上）。"""

    started_at: str
    round: int


def _running_since(frame: dict, state_key: str, at_key: str) -> datetime | None:
    """帧上 running 态的起始时间；非 running / 缺或不可解析时间戳 → ``None``。"""
    if not isinstance(frame, dict) or frame.get(state_key) != "running":
        return None
    try:
        ts = datetime.fromisoformat(str(frame.get(at_key)))
    except (TypeError, ValueError):
        return None
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts


def _frame_state_is_stale(frame: dict, state_key: str, at_key: str) -> bool:
    """帧的 running 态是否超过失效阈值（非 running / 缺时间戳 → False）。"""
    ts = _running_since(frame, state_key, at_key)
    return ts is not None and (datetime.now(UTC) - ts).total_seconds() > RUNNING_STATE_STALE_SECONDS


def frame_state_blocks_edit(frame: dict, state_key: str, at_key: str) -> bool:
    """编辑守卫用：帧上的 running 是否**可证在途**到要挡住输入编辑 / 上传替换。

    只有 running **且**时间戳可解析**且**未过折算线才算在途。缺 / 不可解析时间戳的 running
    （2026-09-12 之前的旧数据、脏数据）不算：真实在途的一轮由 service._set_regen_state 同时写
    state 与 state_at，不会缺时间戳；而 GET 侧折算按向后兼容不动这类帧，守卫若也挡住，这一帧的
    每次 PUT / 上传都 409、永久锁死（2026-12-10 评审复核 M-3）。
    """
    ts = _running_since(frame, state_key, at_key)
    return ts is not None and (datetime.now(UTC) - ts).total_seconds() <= RUNNING_STATE_STALE_SECONDS


def parse_idempotency_key(raw: str | None) -> str | None:
    """``Idempotency-Key`` 请求头 → 本轮 op_id。缺省（旧客户端 / 批量）返回 ``None``，由调用方生成 uuid4().hex；
    带了但不合法 → ``ValueError``（路由转 400 ``Invalid Idempotency-Key``）。空串算不合法：它不是「缺省」。"""
    if raw is None:
        return None
    if not _IDEMPOTENCY_KEY_RE.fullmatch(raw):
        raise ValueError("Invalid Idempotency-Key")
    return raw


def begin_round(frame: dict, channel: Channel, op_id: str) -> int:
    """开新一轮（调用方负责在 storyboard 写锁内调用）：帧上 ``<通道>_round = 旧值 + 1``、``<通道>_op_id = op_id``，
    返回新 round。旧数据没有 round、或值不是正整数 → 从 1 起。"""
    previous = frame.get(f"{channel}_round")
    if not isinstance(previous, int) or isinstance(previous, bool) or previous < 1:
        previous = 0
    frame[f"{channel}_round"] = previous + 1
    frame[f"{channel}_op_id"] = op_id
    return previous + 1


def owns_round(frame: dict, channel: Channel, op_id: str) -> bool:
    """终态写入守卫②（计划 §3.4 / D5）：本轮是否还拥有这一帧的终态写入权。

    帧上记着**别的**轮的 ``<通道>_op_id``，且那一轮仍在途（状态 running、未过 10 分钟折算线）→ ``False``
    （被更新的一轮取代，调用方不写、删本轮产物）。其余一律 ``True``：

    - 帧上 op_id **缺失 → 继续**：整文件写盘会抹掉这些原始键（D17），按「不符」处理会让付费结果被静默丢弃；
    - 帧上残留**已结束**的旧轮 op_id → 继续（PR #100 评审第 1 轮）：单帧预览失败 / 本地化失败都会把那一轮的
      op_id 留在帧上，而批量预览不写 running、不在帧上占位——重试这类帧时本轮 op_id 与帧上不同是常态，
      按「不符即不写」会让付费结果被丢弃、连错误都不写，这一帧永远出不了图。崩溃滞留的 running 同理：
      过了折算线就不算在途。
    """
    current = frame.get(f"{channel}_op_id")
    if current is None or current == op_id:
        return True
    return not (frame.get(f"{channel}_state") == "running" and not _frame_state_is_stale(frame, f"{channel}_state", f"{channel}_state_at"))
