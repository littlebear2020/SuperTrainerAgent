"""Single place that turns a ``User`` into its API response shape."""

from __future__ import annotations

from uuid import UUID

from app.gateway.auth.avatar import avatar_version
from app.gateway.auth.models import AdminUserResponse, User, UserResponse


def avatar_url_for(user_id: UUID | str, avatar_key: str | None) -> str | None:
    """Versioned, login-protected URL of a stored avatar, or ``None`` when there is none.

    ``v`` is the key's own random hex, so every upload/removal produces a different URL and the
    old one stops working (the GET route accepts only the *current* version).
    """
    if not avatar_key:
        return None
    return f"/api/v1/auth/users/{user_id}/avatar?v={avatar_version(avatar_key)}"


def user_to_response(user: User) -> UserResponse:
    return UserResponse(
        id=str(user.id),
        email=user.email,
        system_role=user.system_role,
        needs_setup=user.needs_setup,
        must_change_password=user.must_change_password,
        username=user.username,
        avatar_url=avatar_url_for(user.id, user.avatar_url),
    )


def user_to_admin_response(user: User) -> AdminUserResponse:
    return AdminUserResponse(**user_to_response(user).model_dump(), created_at=user.created_at)
