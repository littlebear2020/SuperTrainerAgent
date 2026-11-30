"""User Pydantic models for authentication."""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, EmailStr, Field


def _utc_now() -> datetime:
    """Return current UTC time (timezone-aware)."""
    return datetime.now(UTC)


class User(BaseModel):
    """Internal user representation."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(default_factory=uuid4, description="Primary key")
    email: EmailStr = Field(..., description="Unique email address")
    password_hash: str | None = Field(None, description="bcrypt hash, nullable for OAuth users")
    system_role: Literal["admin", "user"] = Field(default="user")
    created_at: datetime = Field(default_factory=_utc_now)

    # OAuth linkage (optional)
    oauth_provider: str | None = Field(None, description="e.g. 'github', 'google'")
    oauth_id: str | None = Field(None, description="User ID from OAuth provider")

    # Auth lifecycle
    needs_setup: bool = Field(default=False, description="True for auto-created admin until setup completes")
    token_version: int = Field(default=0, description="Incremented on password change to invalidate old JWTs")

    # Profile (display only; login stays email-based)
    username: str | None = Field(None, description="Display name, NFC-normalised; unique case-insensitively; NULL = never set")
    avatar_url: str | None = Field(None, description="Server-generated '<32hex>.png' key — never a path or external URL")
    must_change_password: bool = Field(default=False, description="Forced password change pending (admin-created or admin-reset account)")


class UserResponse(BaseModel):
    """Response model for user info endpoint.

    Always built through ``serializers.user_to_response`` — never by hand — so the avatar key
    is turned into its versioned, login-protected URL in exactly one place.
    """

    id: str
    email: str
    system_role: Literal["admin", "user"]
    needs_setup: bool = False
    must_change_password: bool = False
    username: str | None = None
    avatar_url: str | None = None


class UsernameUpdateRequest(BaseModel):
    """Body of PATCH /me and of the admin user-update route: just the new display name."""

    model_config = ConfigDict(extra="forbid")

    username: str


class AdminUserResponse(UserResponse):
    """A user as the admin console sees them: the public profile plus bookkeeping.

    ``status`` is a reserved field (there is no disable/delete in this release): it is always
    ``"normal"`` and the UI shows it without branching on it. Never carries a hash, an OAuth id,
    an initial password or a temporary password.
    """

    created_at: datetime
    status: Literal["normal"] = "normal"


class AdminUserListResponse(BaseModel):
    items: list[AdminUserResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


class InviteConfigResponse(BaseModel):
    """Response model for invite code configuration."""

    enabled: bool = False
    code_masked: str = ""
    max_uses: int | None = None
    current_uses: int = 0
    expires_at: datetime | None = None


class InviteConfigUpdateRequest(BaseModel):
    """Request model for updating invite code configuration."""

    enabled: bool = False
    code: str = Field(..., min_length=6, max_length=64)
    max_uses: int | None = Field(None, description="Maximum number of uses, null for unlimited")
    expires_at: datetime | None = Field(None, description="Expiry time, null for never expires")
