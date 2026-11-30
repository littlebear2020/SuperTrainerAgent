"""Typed error definitions for auth module.

AuthErrorCode: exhaustive enum of all auth failure conditions.
TokenError: exhaustive enum of JWT decode failures.
AuthErrorResponse: structured error payload for HTTP responses.
"""

from enum import StrEnum

from pydantic import BaseModel


class AuthErrorCode(StrEnum):
    """Exhaustive list of auth error conditions."""

    INVALID_CREDENTIALS = "invalid_credentials"
    TOKEN_EXPIRED = "token_expired"
    TOKEN_INVALID = "token_invalid"
    USER_NOT_FOUND = "user_not_found"
    EMAIL_ALREADY_EXISTS = "email_already_exists"
    PROVIDER_NOT_FOUND = "provider_not_found"
    NOT_AUTHENTICATED = "not_authenticated"
    SYSTEM_ALREADY_INITIALIZED = "system_already_initialized"
    SYSTEM_NOT_INITIALIZED = "system_not_initialized"
    INVITE_CODE_INVALID = "invite_code_invalid"
    INVITE_CODE_EXHAUSTED = "invite_code_exhausted"
    INVITE_CODE_EXPIRED = "invite_code_expired"
    # Profile: display name and private avatar (用户账号系统)
    USERNAME_INVALID = "username_invalid"
    USERNAME_TAKEN = "username_taken"
    AVATAR_TOO_LARGE = "avatar_too_large"
    AVATAR_UNSUPPORTED_TYPE = "avatar_unsupported_type"
    AVATAR_INVALID = "avatar_invalid"
    AVATAR_NOT_FOUND = "avatar_not_found"
    # Admin-created accounts and resets (用户账号系统 Task 9)
    EMAIL_REQUIRED = "email_required"
    INITIAL_PASSWORD_INVALID = "initial_password_invalid"
    ADMIN_TARGET_FORBIDDEN = "admin_target_forbidden"
    # Forced password change (用户账号系统 Task 10)
    PASSWORD_CHANGE_REQUIRED = "password_change_required"
    PASSWORD_SETUP_NOT_REQUIRED = "password_setup_not_required"
    PASSWORD_REUSE = "password_reuse"
    PASSWORD_STATE_CONFLICT = "password_state_conflict"


class TokenError(StrEnum):
    """Exhaustive list of JWT decode failure reasons."""

    EXPIRED = "expired"
    INVALID_SIGNATURE = "invalid_signature"
    MALFORMED = "malformed"


class AuthErrorResponse(BaseModel):
    """Structured error response — replaces bare `detail` strings."""

    code: AuthErrorCode
    message: str


def token_error_to_code(err: TokenError) -> AuthErrorCode:
    """Map TokenError to AuthErrorCode — single source of truth."""
    if err == TokenError.EXPIRED:
        return AuthErrorCode.TOKEN_EXPIRED
    return AuthErrorCode.TOKEN_INVALID
