"""Current-user profile endpoints: display name and private avatar (用户账号系统 Task 4).

All writes need the Double Submit CSRF token (``/api/v1/auth/me`` is no longer exempt). Reads of
an avatar need a logged-in session — any logged-in user may read any user's avatar, anonymous may
not — and only the *current* version URL works, so replacing or removing an avatar kills the old URL.

The ``apply_*`` helpers hold the validation/storage/error-mapping once; the admin router
(``auth_admin``) calls them for its "correct a user's name/avatar" routes instead of re-implementing it.
"""

from __future__ import annotations

import asyncio
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile

from app.gateway.auth.avatar import (
    AvatarInvalidError,
    AvatarService,
    AvatarStore,
    AvatarTooLargeError,
    AvatarUnsupportedTypeError,
    avatar_version,
    get_avatar_service,
)
from app.gateway.auth.errors import AuthErrorCode, AuthErrorResponse
from app.gateway.auth.local_provider import LocalAuthProvider
from app.gateway.auth.models import User, UsernameUpdateRequest, UserResponse
from app.gateway.auth.repositories.base import UsernameAlreadyExistsError, UserNotFoundError
from app.gateway.auth.serializers import user_to_response
from app.gateway.auth.username import UsernameValidationError, validate_username
from app.gateway.deps import get_current_user_from_request, get_local_provider

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/auth", tags=["auth-profile"])


def _error(status_code: int, code: AuthErrorCode, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail=AuthErrorResponse(code=code, message=message).model_dump())


def user_not_found() -> HTTPException:
    return _error(404, AuthErrorCode.USER_NOT_FOUND, "User not found")


def _avatar_not_found() -> HTTPException:
    return _error(404, AuthErrorCode.AVATAR_NOT_FOUND, "Avatar not found")


# ── Shared operations (also used by the admin router) ────────────────────


def validated_username(raw_username: str) -> str:
    """NFC + trim + format check; the form that gets stored, or the contract ``username_invalid`` error."""
    try:
        return validate_username(raw_username)
    except UsernameValidationError as exc:
        raise _error(422, AuthErrorCode.USERNAME_INVALID, "Username must be 2-32 characters: Chinese characters, English letters, digits, '_', '.' or '-'") from exc


async def apply_username(provider: LocalAuthProvider, user_id: str, raw_username: str) -> User:
    """Validate (NFC, trim, format) and store a display name; raise ``HTTPException`` with the contract codes."""
    username = validated_username(raw_username)
    try:
        return await provider.set_username(user_id, username)
    except UsernameAlreadyExistsError as exc:
        raise _error(409, AuthErrorCode.USERNAME_TAKEN, "Username is already taken") from exc
    except UserNotFoundError as exc:
        raise user_not_found() from exc


async def apply_avatar_upload(service: AvatarService, user_id: str, file: UploadFile) -> User:
    """Store an uploaded avatar; raise ``HTTPException`` with the contract codes for each rejection."""
    try:
        return await service.upload(user_id, file)
    except AvatarTooLargeError as exc:
        raise _error(413, AuthErrorCode.AVATAR_TOO_LARGE, "Avatar must be 2 MiB or smaller") from exc
    except AvatarUnsupportedTypeError as exc:
        raise _error(415, AuthErrorCode.AVATAR_UNSUPPORTED_TYPE, "Avatar must be a JPEG, PNG or WEBP image") from exc
    except AvatarInvalidError as exc:
        raise _error(422, AuthErrorCode.AVATAR_INVALID, "Avatar image is empty, corrupt or too large in dimensions") from exc
    except UserNotFoundError as exc:
        raise user_not_found() from exc


async def apply_avatar_removal(service: AvatarService, user_id: str) -> User:
    """Clear a user's avatar (idempotent: no avatar is still 200)."""
    try:
        return await service.remove(user_id)
    except UserNotFoundError as exc:
        raise user_not_found() from exc


# ── Current user ──────────────────────────────────────────────────────────


@router.patch("/me", response_model=UserResponse)
async def update_my_username(request: Request, body: UsernameUpdateRequest) -> UserResponse:
    """Set the current user's display name. Email, role and status are never editable here."""
    user = await get_current_user_from_request(request)
    updated = await apply_username(get_local_provider(), str(user.id), body.username)
    return user_to_response(updated)


@router.post("/me/avatar", response_model=UserResponse)
async def upload_my_avatar(request: Request, file: UploadFile = File(...), service: AvatarService = Depends(get_avatar_service)) -> UserResponse:
    """Upload or replace the current user's avatar (multipart field ``file``)."""
    user = await get_current_user_from_request(request)
    updated = await apply_avatar_upload(service, str(user.id), file)
    return user_to_response(updated)


@router.delete("/me/avatar", response_model=UserResponse)
async def delete_my_avatar(request: Request, service: AvatarService = Depends(get_avatar_service)) -> UserResponse:
    """Remove the current user's avatar; 200 with ``avatar_url: null`` even if there was none."""
    user = await get_current_user_from_request(request)
    updated = await apply_avatar_removal(service, str(user.id))
    return user_to_response(updated)


# ── Reading an avatar ─────────────────────────────────────────────────────


@router.get("/users/{user_id}/avatar")
async def get_user_avatar(user_id: UUID, request: Request, v: str | None = Query(None)) -> Response:
    """Serve a user's avatar PNG to any logged-in user.

    ``v`` is required and must equal the current key's 32-hex version; a missing, malformed or
    outdated ``v`` is a 404 so an old URL stops working the moment the avatar changes. Responses are
    private (never shared caches), keyed on the cookie, and non-sniffable.
    """
    if getattr(request.state, "user", None) is None:  # AuthMiddleware stamps it; this covers a router mounted without it
        await get_current_user_from_request(request)
    target = await get_local_provider().get_user(str(user_id))
    current_key = target.avatar_url if target is not None else None
    if not current_key or v != avatar_version(current_key):
        raise _avatar_not_found()
    try:
        path = AvatarStore().resolve(str(user_id), current_key)
    except ValueError as exc:  # a key the DB holds but this service would never have written (legacy data, a hand edit)
        logger.warning("avatar key of user %s is malformed; serving 404", user_id)  # the raw value stays out of the log
        raise _avatar_not_found() from exc
    try:
        data = await asyncio.to_thread(path.read_bytes)
    except FileNotFoundError as exc:
        logger.warning("avatar file missing for user %s although the DB references it", user_id)
        raise _avatar_not_found() from exc
    return Response(
        content=data,
        media_type="image/png",
        headers={"Cache-Control": "private, no-cache", "Vary": "Cookie", "X-Content-Type-Options": "nosniff"},
    )
