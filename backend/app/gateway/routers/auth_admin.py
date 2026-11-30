"""Admin user management: list, create, correct a profile, reset a password (用户账号系统 Task 5 / 9).

Mounted at ``/api/v1/auth/admin/users``. The router carries ``Depends(require_admin)`` at the
declaration — never ``require_permission`` (it cannot express "admin", see ``admin_auth``) — so
every route, including ones added later, is admin-only.

An admin may correct *any* user's name/avatar (admins included) but never email, role or status.
Account creation is plain users only and password reset refuses administrator targets (their
passwords go through the server CLI).

Admin operations are logged as one line each — ``actor_id``, ``target_user_id``, ``action``,
``occurred_at`` (UTC ISO 8601), plus ``reason`` on failures — and nothing else: no passwords, hashes,
upload bytes, original filenames or user-supplied values.

The router's ``route_class`` strips ``input``/``ctx`` from every 422 entry: the create form carries a
password, and FastAPI's default validation error would echo it back (see ``RedactedValidationRoute``).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, EmailStr

from app.gateway.admin_auth import require_admin
from app.gateway.auth.avatar import AvatarService, get_avatar_service
from app.gateway.auth.errors import AuthErrorCode, AuthErrorResponse
from app.gateway.auth.models import AdminUserListResponse, AdminUserResponse, User, UsernameUpdateRequest
from app.gateway.auth.password import generate_temporary_password, hash_password_async, password_meets_policy
from app.gateway.auth.repositories.base import MAX_LIST_PAGE_SIZE, EmailAlreadyExistsError, UsernameAlreadyExistsError, UserNotFoundError
from app.gateway.auth.serializers import user_to_admin_response
from app.gateway.deps import get_local_provider
from app.gateway.routers.auth_profile import apply_avatar_removal, apply_avatar_upload, apply_username, user_not_found, validated_username

logger = logging.getLogger(__name__)


class RedactedValidationRoute(APIRoute):
    """Routes whose failed validation answers with ``type``/``loc``/``msg`` only (plan Q23).

    FastAPI's default 422 echoes the offending value as ``input`` (and parser details as ``ctx``).
    When the request body is not a JSON object — an array, a bare string, form-encoded text —
    Pydantic reports the *whole body* as the input, so a password typed into the create form would
    come straight back in the error; declaring the field as ``Any`` cannot prevent that. Dropping
    ``input``/``ctx`` from every entry, for every route of the router, can.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def redacted_handler(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                detail = [{"type": error["type"], "loc": list(error["loc"]), "msg": error["msg"]} for error in exc.errors()]
                return JSONResponse(status_code=422, content={"detail": detail})

        return redacted_handler


router = APIRouter(prefix="/api/v1/auth/admin/users", tags=["auth-admin"], dependencies=[Depends(require_admin)], route_class=RedactedValidationRoute)

# Contract values for the ``action`` field of the admin operation log.
ACTION_USER_CREATE = "user_create"
ACTION_PASSWORD_RESET = "password_reset"
ACTION_USERNAME_UPDATE = "username_update"
ACTION_AVATAR_UPDATE = "avatar_update"
ACTION_AVATAR_DELETE = "avatar_delete"


class AdminUserCreateRequest(BaseModel):
    """Body of ``POST /admin/users``: a plain-user account an admin sets up for someone else.

    ``email`` and ``initial_password`` are declared loosely on purpose (optional / ``Any``): a missing
    or malformed value must reach the route, which answers with a localizable code
    (``email_required`` / ``initial_password_invalid``) instead of a Pydantic error list.
    """

    model_config = ConfigDict(extra="forbid")

    email: EmailStr | None = None
    initial_password: Any = None
    username: str | None = None


class TemporaryPasswordResponse(BaseModel):
    """The one place a temporary password is ever returned."""

    temporary_password: str


def _error(status_code: int, code: AuthErrorCode, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail=AuthErrorResponse(code=code, message=message).model_dump())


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


def _failure_reason(exc: HTTPException) -> str:
    detail = exc.detail
    reason = detail.get("code") if isinstance(detail, dict) else None
    return str(reason or f"http_{exc.status_code}")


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
        _log_admin_action(actor_id=actor_id, target_user_id=target, action=action, reason=_failure_reason(exc))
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


# ── Create ────────────────────────────────────────────────────────────────


async def _create_plain_user(body: AdminUserCreateRequest) -> User:
    """Validate the create request and insert the account; every refusal is an ``HTTPException`` with a contract code."""
    if body.email is None:
        raise _error(422, AuthErrorCode.EMAIL_REQUIRED, "Email is required")
    if not password_meets_policy(body.initial_password):
        raise _error(422, AuthErrorCode.INITIAL_PASSWORD_INVALID, "Initial password must be at least 8 characters and not a commonly used password")
    username = None if body.username is None else validated_username(body.username)
    try:
        return await get_local_provider().create_user(
            email=str(body.email),
            password=body.initial_password,
            system_role="user",
            needs_setup=False,
            username=username,
            must_change_password=True,
        )
    except EmailAlreadyExistsError as exc:
        raise _error(409, AuthErrorCode.EMAIL_ALREADY_EXISTS, "Email already registered") from exc
    except UsernameAlreadyExistsError as exc:
        raise _error(409, AuthErrorCode.USERNAME_TAKEN, "Username is already taken") from exc


@router.post("", response_model=AdminUserResponse, status_code=201)
async def create_user(body: AdminUserCreateRequest, request: Request) -> AdminUserResponse:
    """Create a plain-user account with an admin-chosen initial password that must be changed at first login.

    No session is issued (the admin stays signed in as themselves), no invite code is consumed, and
    the initial password appears in neither the response nor the log. The delivered login email is
    the one in the response — it is normalized (domain lower-cased) and login matches it exactly.
    """
    actor_id = _actor_id(request)
    try:
        user = await _create_plain_user(body)
    except HTTPException as exc:
        _log_admin_action(actor_id=actor_id, target_user_id=None, action=ACTION_USER_CREATE, reason=_failure_reason(exc))
        raise
    _log_admin_action(actor_id=actor_id, target_user_id=str(user.id), action=ACTION_USER_CREATE)
    return user_to_admin_response(user)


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


# ── Reset a password ──────────────────────────────────────────────────────


async def _reset_password(user_id: UUID) -> str:
    """Replace a plain user's password with a fresh temporary one; returns that plaintext, to be shown once."""
    provider = get_local_provider()
    target = await provider.get_user(str(user_id))
    if target is None:
        raise user_not_found()
    if target.system_role == "admin":
        raise _error(403, AuthErrorCode.ADMIN_TARGET_FORBIDDEN, "Administrator passwords can only be reset from the server CLI")
    temporary_password = generate_temporary_password()
    password_hash = await hash_password_async(temporary_password)
    try:
        await provider.reset_local_password(str(user_id), password_hash)
    except UserNotFoundError as exc:
        raise user_not_found() from exc
    return temporary_password


@router.post("/{user_id}/reset-password", response_model=TemporaryPasswordResponse)
async def reset_user_password(user_id: UUID, request: Request, response: Response) -> TemporaryPasswordResponse:
    """Give a plain user a new one-time password and sign them out everywhere.

    The temporary password is in this response and nowhere else: only its hash is stored, it is never
    logged, and no route reads it back. The user must replace it at the next login. Administrator
    targets — the caller included — are refused with 403 ``admin_target_forbidden``.
    """
    temporary_password = await _audited(request, user_id, ACTION_PASSWORD_RESET, lambda: _reset_password(user_id))
    response.headers["Cache-Control"] = "no-store"
    return TemporaryPasswordResponse(temporary_password=temporary_password)
