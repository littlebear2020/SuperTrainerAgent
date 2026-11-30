"""Global authentication middleware — fail-closed safety net.

Rejects unauthenticated requests to non-public paths with 401. When a
request passes the cookie check, resolves the JWT payload to a real
``User`` object and stamps it into both ``request.state.user`` and the
``deerflow.runtime.user_context`` contextvar so that repository-layer
owner filtering works automatically via the sentinel pattern.

Fine-grained permission checks remain in authz.py decorators.
"""

from collections.abc import Callable

from fastapi import HTTPException, Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp

from app.gateway.auth.errors import AuthErrorCode, AuthErrorResponse
from app.gateway.authz import _ALL_PERMISSIONS, AuthContext
from app.gateway.internal_auth import INTERNAL_AUTH_HEADER_NAME, INTERNAL_USER_ID_HEADER_NAME, get_internal_user, is_valid_internal_auth_token
from deerflow.runtime.user_context import reset_current_user, set_current_user

# Paths that never require authentication.
_PUBLIC_PATH_PREFIXES: tuple[str, ...] = (
    "/health",
    "/docs",
    "/redoc",
    "/openapi.json",
)

# Exact auth paths that are public (login/register/status check).
# /api/v1/auth/me, /api/v1/auth/change-password etc. are NOT public.
_PUBLIC_EXACT_PATHS: frozenset[str] = frozenset(
    {
        "/api/v1/auth/login/local",
        "/api/v1/auth/register",
        "/api/v1/auth/logout",
        "/api/v1/auth/setup-status",
        "/api/v1/auth/initialize",
        # csrf-token bootstraps the csrf_token cookie on mount BEFORE the session
        # exists (no-auth/dev-bypass mode). If this 401s, no cookie is ever set →
        # every state-changing POST silently 403s. GET is CSRF-exempt so it's safe
        # to expose (429ff184 added the endpoint but missed the public allowlist).
        "/api/v1/auth/csrf-token",
    }
)


def _is_public(path_or_request: str | Request) -> bool:
    if isinstance(path_or_request, Request):
        path = path_or_request.url.path
        method = path_or_request.method
    else:
        path = path_or_request
        method = "GET"

    # Allow public GET access to gallery list and settings
    if method == "GET" and (path.startswith("/api/gallery/cases") or path.startswith("/api/gallery/settings")):
        return True

    # Public read-only writer shares: the share token IS the credential
    # (capability URL). Images are unguessable-uuid capability URLs referenced
    # inside shared docs — they must load for anonymous viewers too (P1-2).
    if method == "GET" and (path.startswith("/api/writer/share/") or path.startswith("/api/writer/assets/images/raw/")):
        return True

    stripped = path.rstrip("/")
    if stripped in _PUBLIC_EXACT_PATHS:
        return True
    return any(path.startswith(prefix) for prefix in _PUBLIC_PATH_PREFIXES)


# What a session that still owes a password change (``must_change_password`` or the legacy
# ``needs_setup``) may call — exact method + path, nothing else. Everything not listed here, including
# routes added later, is refused: deny by default. Logout, login and the other public paths never reach
# this check (``_is_public`` answers first), so a forced user can still sign out.
_FORCED_SESSION_ALLOWED: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/api/v1/auth/me"),
        ("POST", "/api/v1/auth/complete-password-setup"),
    }
)


def _owes_password_change(user: object) -> bool:
    return bool(user.needs_setup or user.must_change_password)  # type: ignore[attr-defined]


def _allowed_while_password_change_pending(request: Request) -> bool:
    return (request.method, request.url.path.rstrip("/")) in _FORCED_SESSION_ALLOWED


class AuthMiddleware(BaseHTTPMiddleware):
    """Strict auth gate: reject requests without a valid session.

    Two-stage check for non-public paths:

    1. Cookie presence — return 401 NOT_AUTHENTICATED if missing
    2. JWT validation via ``get_optional_user_from_request`` — return 401
       TOKEN_INVALID if the token is absent, malformed, expired, or the
       signed user does not exist / is stale

    On success, stamps ``request.state.user`` and the
    ``deerflow.runtime.user_context`` contextvar so that repository-layer
    owner filters work downstream without every route needing a
    ``@require_auth`` decorator. Routes that need per-resource
    authorization (e.g. "user A cannot read user B's thread by guessing
    the URL") should additionally use ``@require_permission(...,
    owner_check=True)`` for explicit enforcement — but authentication
    itself is fully handled here.
    """

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        if _is_public(request):
            return await call_next(request)

        internal_user = None
        if is_valid_internal_auth_token(request.headers.get(INTERNAL_AUTH_HEADER_NAME)):
            internal_user = get_internal_user()
            # User-level IM channels pass a specific user_id for per-user isolation.
            # Validate format: reject empty, path traversal, or oversized values.
            # No DB lookup — internal auth is process-local; this is defense
            # against internal code bugs, not external attack.
            override_uid = request.headers.get(INTERNAL_USER_ID_HEADER_NAME)
            if override_uid:
                override_uid = override_uid.strip()
                if not override_uid or "/" in override_uid or len(override_uid) > 64:
                    override_uid = None  # silent fallback to DEFAULT_USER_ID
                else:
                    from types import SimpleNamespace

                    internal_user = SimpleNamespace(id=override_uid, system_role="internal")

        # Non-public path: require session cookie
        if internal_user is None and not request.cookies.get("access_token"):
            return JSONResponse(
                status_code=401,
                content={
                    "detail": AuthErrorResponse(
                        code=AuthErrorCode.NOT_AUTHENTICATED,
                        message="Authentication required",
                    ).model_dump()
                },
            )

        # Strict JWT validation: reject junk/expired tokens with 401
        # right here instead of silently passing through. This closes
        # the "junk cookie bypass" gap (AUTH_TEST_PLAN test 7.5.8):
        # without this, non-isolation routes like /api/models would
        # accept any cookie-shaped string as authentication.
        #
        # We call the *strict* resolver so that fine-grained error
        # codes (token_expired, token_invalid, user_not_found, …)
        # propagate from AuthErrorCode, not get flattened into one
        # generic code. BaseHTTPMiddleware doesn't let HTTPException
        # bubble up, so we catch and render it as JSONResponse here.
        from app.gateway.deps import get_current_user_from_request

        if internal_user is not None:
            # Same-process channel identity: a ``SimpleNamespace(id, system_role)`` with no password
            # flags, and never a human session — it is exempt from the forced-password check below.
            user = internal_user
        else:
            try:
                user = await get_current_user_from_request(request)
            except HTTPException as exc:
                return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
            # Runs after the token_version check above, so a revoked session is still a plain 401.
            if _owes_password_change(user) and not _allowed_while_password_change_pending(request):
                return JSONResponse(
                    status_code=403,
                    content={
                        "detail": AuthErrorResponse(
                            code=AuthErrorCode.PASSWORD_CHANGE_REQUIRED,
                            message="Password change required: set a new password before using the workspace",
                        ).model_dump()
                    },
                )

        # Stamp both request.state.user (for the contextvar pattern)
        # and request.state.auth (so @require_permission's "auth is
        # None" branch short-circuits instead of running the entire
        # JWT-decode + DB-lookup pipeline a second time per request).
        request.state.user = user
        request.state.auth = AuthContext(user=user, permissions=_ALL_PERMISSIONS)
        token = set_current_user(user)
        try:
            return await call_next(request)
        finally:
            reset_current_user(token)
