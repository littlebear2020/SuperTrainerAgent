"""Admin user management: list users, correct a user's display name and avatar (用户账号系统 Task 5).

Mounted at ``/api/v1/auth/admin/users``. The router carries ``Depends(require_admin)`` at the
declaration — never ``require_permission`` (it cannot express "admin", see ``admin_auth``) — so
every route, including ones added later, is admin-only.

An admin may correct *any* user's name/avatar (admins included) but never email, role or status.
Creating and resetting accounts are separate routes (Task 9) and are not here.

Admin operations are logged as one line each — ``actor_id``, ``target_user_id``, ``action``,
``occurred_at`` (UTC ISO 8601), plus ``reason`` on failures — and nothing else: no passwords, hashes,
upload bytes, original filenames or user-supplied values.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile

from app.gateway.admin_auth import require_admin
from app.gateway.auth.avatar import AvatarService, get_avatar_service
from app.gateway.auth.models import AdminUserListResponse, AdminUserResponse, UsernameUpdateRequest
from app.gateway.auth.repositories.base import MAX_LIST_PAGE_SIZE
from app.gateway.auth.serializers import user_to_admin_response
from app.gateway.deps import get_local_provider
from app.gateway.routers.auth_profile import apply_avatar_removal, apply_avatar_upload, apply_username

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/auth/admin/users", tags=["auth-admin"], dependencies=[Depends(require_admin)])

# Contract values for the ``action`` field of the admin operation log.
ACTION_USERNAME_UPDATE = "username_update"
ACTION_AVATAR_UPDATE = "avatar_update"
ACTION_AVATAR_DELETE = "avatar_delete"


def _actor_id(request: Request) -> str:
    return str(request.state.auth.user.id)


def _log_admin_action(*, actor_id: str, target_user_id: str | None, action: str, reason: str | None = None) -> None:
    """One structured line per admin operation. Success is info; a refusal is a warning that carries ``reason``."""
    occurred_at = datetime.now(UTC).isoformat(timespec="seconds")
    line = f"admin_user_action actor_id={actor_id} target_user_id={target_user_id} action={action} occurred_at={occurred_at}"
    if reason is None:
        logger.info(line)
    else:
        logger.warning("%s reason=%s", line, reason)


async def _audited(request: Request, target_user_id: UUID, action: str, operation: Callable[[], Awaitable[Any]]) -> Any:
    """Run *operation*, logging success, the contract error code of an ``HTTPException``, or the exception class name.

    An unexpected exception still surfaces as a 500 (e.g. ``AvatarWriteConflictError`` giving up its CAS,
    plan Q22); the operation log keeps the attempt visible with ``reason=<exception class>`` — never the
    message, which can carry internals. ``CancelledError`` is a ``BaseException`` and passes through.
    """
    actor_id = _actor_id(request)
    target = str(target_user_id)
    try:
        result = await operation()
    except HTTPException as exc:
        detail = exc.detail
        reason = detail.get("code") if isinstance(detail, dict) else None
        _log_admin_action(actor_id=actor_id, target_user_id=target, action=action, reason=str(reason or f"http_{exc.status_code}"))
        raise
    except Exception as exc:  # noqa: BLE001 -- audit the attempt, then re-raise unchanged
        _log_admin_action(actor_id=actor_id, target_user_id=target, action=action, reason=type(exc).__name__)
        raise
    _log_admin_action(actor_id=actor_id, target_user_id=target, action=action)
    return result


# ── List ──────────────────────────────────────────────────────────────────


@router.get("", response_model=AdminUserListResponse)
async def list_users(
    response: Response,
    q: str = Query("", max_length=254, description="Case-insensitive substring of email or username (at most one email long)"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=MAX_LIST_PAGE_SIZE),
) -> AdminUserListResponse:
    """Users newest first. ``total_pages`` is at least 1; a page past the end is an empty list, not a 404."""
    users, total = await get_local_provider().list_users(q=q, page=page, page_size=page_size)
    response.headers["Cache-Control"] = "no-store"  # the list holds every user's email
    return AdminUserListResponse(
        items=[user_to_admin_response(u) for u in users],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=max(1, math.ceil(total / page_size)),
    )


# ── Correct a user's profile ──────────────────────────────────────────────


@router.patch("/{user_id}", response_model=AdminUserResponse)
async def update_user_username(user_id: UUID, body: UsernameUpdateRequest, request: Request) -> AdminUserResponse:
    """Set any user's display name (same rules and error codes as the self-service route)."""
    updated = await _audited(request, user_id, ACTION_USERNAME_UPDATE, lambda: apply_username(get_local_provider(), str(user_id), body.username))
    return user_to_admin_response(updated)


@router.post("/{user_id}/avatar", response_model=AdminUserResponse)
async def upload_user_avatar(user_id: UUID, request: Request, file: UploadFile = File(...), service: AvatarService = Depends(get_avatar_service)) -> AdminUserResponse:
    """Upload an avatar on behalf of a user (multipart field ``file``)."""
    updated = await _audited(request, user_id, ACTION_AVATAR_UPDATE, lambda: apply_avatar_upload(service, str(user_id), file))
    return user_to_admin_response(updated)


@router.delete("/{user_id}/avatar", response_model=AdminUserResponse)
async def delete_user_avatar(user_id: UUID, request: Request, service: AvatarService = Depends(get_avatar_service)) -> AdminUserResponse:
    """Remove a user's avatar; 200 with ``avatar_url: null`` even if they had none."""
    updated = await _audited(request, user_id, ACTION_AVATAR_DELETE, lambda: apply_avatar_removal(service, str(user_id)))
    return user_to_admin_response(updated)
