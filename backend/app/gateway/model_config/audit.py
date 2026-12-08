"""审计行写入：字段级前后值，密钥只记末四位。

审计对象是渠道 / 凭据 / 绑定的每次变更，以及探针结论。探针**不写** ``external_api_calls``
成本账本（它有四个读者，单独归组改不干净），只写这里 + 应用日志；单渠道每日探针上限也按本表
``action='probe'`` 的行数计。

落库前统一过 :func:`redact_changes` / :func:`scrub`：字段名像密钥的只留 ``****末四位``，
嵌套里的密钥键整段丢弃，已知密钥值在字符串里的出现替换成掩码（探针的错误信息可能回显鉴权头）。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from app.gateway.model_config import secrets as sec
from deerflow.persistence.model_channel.model import ModelConfigAuditRow

_MASK = "****"
#: 每次写入都跟着变的簿记列，不进字段级 diff（审计只回答「哪个业务字段从什么改成了什么」）
_VOLATILE_FIELDS = frozenset({"version", "created_at", "updated_at"})


def diff(before: dict[str, Any] | None, after: dict[str, Any] | None) -> dict[str, Any]:
    """两个平铺视图之间变化了的字段 → ``{field: [before, after]}``。"""
    before = before or {}
    after = after or {}
    return {key: [before.get(key), after.get(key)] for key in sorted(set(before) | set(after)) if key not in _VOLATILE_FIELDS and before.get(key) != after.get(key)}


def _mask(value: Any) -> str | None:
    if value is None or value == "":
        return None
    return f"{_MASK}{sec.last4(str(value))}"


def _clean(value: Any, secrets: tuple[str | None, ...]) -> Any:
    if isinstance(value, str):
        return sec.scrub(value, secrets)
    if isinstance(value, dict):
        return {str(key): _clean(inner, secrets) for key, inner in value.items() if not sec.looks_like_secret_key(str(key))}
    if isinstance(value, (list, tuple)):
        return [_clean(inner, secrets) for inner in value]
    return value


def redact_changes(changes: dict[str, Any] | None, *, secrets: Iterable[str | None] = ()) -> dict[str, Any] | None:
    """``{field: [before, after]}`` → 可落库形态。"""
    if changes is None:
        return None
    known = tuple(secrets)
    out: dict[str, Any] = {}
    for field, pair in changes.items():
        before, after = pair if isinstance(pair, (list, tuple)) and len(pair) == 2 else (None, pair)
        if sec.looks_like_secret_key(str(field)):
            out[field] = [_mask(before), _mask(after)]
        else:
            out[field] = [_clean(before, known), _clean(after, known)]
    return out


def append(
    session,
    *,
    actor: str,
    action: str,
    object_type: str,
    object_id: str,
    channel_id: str | None = None,
    capability: str | None = None,
    changes: dict[str, Any] | None = None,
    endpoint: str | None = None,
    http_status: int | None = None,
    duration_ms: int | None = None,
    estimated_cost: float | None = None,
    detail: str | None = None,
    secrets: Iterable[str | None] = (),
) -> ModelConfigAuditRow:
    """往会话里加一行审计；由调用方提交事务。"""
    known = tuple(secrets)
    cleaned_detail = sec.scrub(detail, known) if detail else None
    row = ModelConfigAuditRow(
        id=str(uuid.uuid4()),
        created_at=datetime.now(UTC),
        actor=actor or "",
        action=action,
        object_type=object_type,
        object_id=object_id,
        channel_id=channel_id,
        capability=capability,
        endpoint=(sec.scrub(endpoint, known) or None) if endpoint else None,
        http_status=http_status,
        duration_ms=duration_ms,
        estimated_cost=estimated_cost,
        changes_json=redact_changes(changes, secrets=known),
        detail=cleaned_detail[:1024] if cleaned_detail else None,
    )
    session.add(row)
    return row


def view(row: ModelConfigAuditRow) -> dict[str, Any]:
    """审计行 → API 形态。"""
    return {
        "id": row.id,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "actor": row.actor,
        "action": row.action,
        "object_type": row.object_type,
        "object_id": row.object_id,
        "channel_id": row.channel_id,
        "capability": row.capability,
        "endpoint": row.endpoint,
        "http_status": row.http_status,
        "duration_ms": row.duration_ms,
        "estimated_cost": row.estimated_cost,
        "changes": row.changes_json,
        "detail": row.detail,
    }
