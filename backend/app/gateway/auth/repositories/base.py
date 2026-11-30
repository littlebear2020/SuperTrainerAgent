"""User repository interface for abstracting database operations."""

from abc import ABC, abstractmethod

from app.gateway.auth.models import User


class UserNotFoundError(LookupError):
    """Raised when a user repository operation targets a non-existent row.

    Subclass of :class:`LookupError` so callers that already catch
    ``LookupError`` for "missing entity" can keep working unchanged,
    while specific call sites can pin to this class to distinguish
    "concurrent delete during update" from other lookups.
    """


class EmailAlreadyExistsError(ValueError):
    """Raised by ``create_user`` when the email is already registered.

    A ``ValueError`` on purpose: self-registration already wraps ``create_user`` in
    ``except ValueError`` for the duplicate-email case and must keep working.
    """


class UsernameAlreadyExistsError(Exception):
    """Another user already holds this username (compared case-insensitively).

    Deliberately *not* a ``ValueError``: a broad ``except ValueError`` around
    ``create_user`` must never turn a username clash into "email already registered".
    """


# Upper bound of ``list_users(page_size=...)``; the admin route validates the same limit.
MAX_LIST_PAGE_SIZE = 100


class AvatarWriteConflictError(RuntimeError):
    """``set_avatar`` lost its compare-and-swap on every attempt (the avatar kept changing underneath it)."""


class PasswordSetupNotRequiredError(Exception):
    """``complete_password_setup`` targeted a user with no pending forced password change."""


class PasswordStateConflictError(Exception):
    """A conditional password write found the user's ``token_version`` moved on.

    A concurrent admin reset or logout changed the credentials after this request read them, so
    writing now would silently undo that change. The caller reports 409 and asks for a fresh login.
    """


class UserRepository(ABC):
    """Abstract interface for user data storage.

    Implement this interface to support different storage backends
    (SQLite)
    """

    @abstractmethod
    async def create_user(self, user: User) -> User:
        """Create a new user.

        Args:
            user: User object to create

        Returns:
            Created User with ID assigned

        Raises:
            EmailAlreadyExistsError: If the email already exists (a ``ValueError``)
            UsernameAlreadyExistsError: If ``user.username`` clashes case-insensitively
        """
        raise NotImplementedError

    @abstractmethod
    async def get_user_by_id(self, user_id: str) -> User | None:
        """Get user by ID.

        Args:
            user_id: User UUID as string

        Returns:
            User if found, None otherwise
        """
        raise NotImplementedError

    @abstractmethod
    async def get_user_by_email(self, email: str) -> User | None:
        """Get user by email.

        Args:
            email: User email address

        Returns:
            User if found, None otherwise
        """
        raise NotImplementedError

    @abstractmethod
    async def update_user(self, user: User) -> User:
        """Update an existing user.

        Whole-row writer for the *auth lifecycle* columns only (email, password_hash,
        system_role, oauth_*, needs_setup, token_version). It never writes ``username``,
        ``avatar_url`` or ``must_change_password`` — those change only through the focused
        methods below, so a stale ``User`` object can't roll them back.

        Args:
            user: User object with updated fields

        Returns:
            Updated User

        Raises:
            UserNotFoundError: If no row exists for ``user.id``. This is
                a hard failure (not a no-op) so callers cannot mistake a
                concurrent-delete race for a successful update.
        """
        raise NotImplementedError

    @abstractmethod
    async def set_username(self, user_id: str, username: str) -> User:
        """Set the display name on one user; *username* must already be validated/NFC-normalized.

        Checks ``lower(username)`` uniqueness against every *other* user inside the
        transaction (a user may change the case of their own name), and relies on the
        ``uq_users_username_lower`` unique index to settle races.

        Raises:
            UsernameAlreadyExistsError: another user holds the name (including a lost race)
            UserNotFoundError: the target row does not exist
        """
        raise NotImplementedError

    @abstractmethod
    async def set_avatar(self, user_id: str, avatar_key: str | None) -> tuple[User, str | None]:
        """Point the user at *avatar_key* (``None`` clears it); return ``(user, overwritten_key)``.

        ``overwritten_key`` is the value this very write replaced — taken with a compare-and-swap
        (``UPDATE ... WHERE avatar_url IS NOT DISTINCT FROM :seen``, re-read and retried up to 3
        times on a lost race), so the caller deletes exactly the file that became unreferenced.
        ``UPDATE ... RETURNING`` cannot give this: it returns the *new* value.

        Raises:
            UserNotFoundError: the target row does not exist
            AvatarWriteConflictError: every CAS attempt lost to a concurrent change
        """
        raise NotImplementedError

    @abstractmethod
    async def list_users(self, *, q: str, page: int, page_size: int) -> tuple[list[User], int]:
        """Page through users, newest first (``created_at DESC, id DESC``).

        *q* is trimmed; a non-empty value filters by case-insensitive substring of the email
        or username (``%``, ``_`` and ``\\`` are literal). Returns ``(items, total)`` where
        *total* counts all matches; a page past the end yields an empty list, not an error.

        Raises:
            ValueError: ``page < 1`` or ``page_size`` outside ``1..MAX_LIST_PAGE_SIZE``
        """
        raise NotImplementedError

    @abstractmethod
    async def reset_local_password(self, user_id: str, password_hash: str) -> User:
        """Overwrite a user's password with *password_hash* and force a change at the next login.

        One ``UPDATE`` that sets ``password_hash``, ``token_version = token_version + 1`` (computed in
        the database, so no stale ``User`` can roll it back), ``must_change_password = true`` and
        ``needs_setup = false``. Shared by the admin reset route and the ``reset_admin`` CLI; it
        never sees or returns a plaintext password.

        Raises:
            UserNotFoundError: the target row does not exist
        """
        raise NotImplementedError

    @abstractmethod
    async def complete_password_setup(self, user_id: str, *, expected_token_version: int, password_hash: str) -> User:
        """Finish a forced password change: store *password_hash*, bump the version, clear both flags.

        A single conditional ``UPDATE ... WHERE token_version = :expected AND (needs_setup OR
        must_change_password)``. On a miss the row is re-read to say why.

        Raises:
            UserNotFoundError: the row does not exist
            PasswordSetupNotRequiredError: the user has no pending forced change
            PasswordStateConflictError: the token_version moved on (a concurrent reset or logout)
        """
        raise NotImplementedError

    @abstractmethod
    async def change_password(self, user_id: str, *, expected_token_version: int, password_hash: str) -> User:
        """Ordinary password change: store *password_hash* and bump the version, if the version is still *expected*.

        Leaves ``needs_setup`` / ``must_change_password`` alone — only ``complete_password_setup`` clears them.

        Raises:
            UserNotFoundError: the row does not exist
            PasswordStateConflictError: the token_version moved on (a concurrent reset or logout)
        """
        raise NotImplementedError

    @abstractmethod
    async def bump_token_version(self, user_id: str) -> int:
        """Revoke every session of one user: ``token_version = token_version + 1`` in the database; returns the new version.

        Carries no stale field, so a logout can never roll back a concurrent password reset.

        Raises:
            UserNotFoundError: the row does not exist
        """
        raise NotImplementedError

    @abstractmethod
    async def rehash_password_hash(self, user_id: str, *, old_hash: str, new_hash: str) -> bool:
        """Opportunistic login-time upgrade of a legacy hash: ``UPDATE ... WHERE password_hash = :old``.

        Returns whether it applied. A reset that replaced the hash in the meantime makes it a no-op —
        it never overwrites the new hash and never touches ``token_version``.
        """
        raise NotImplementedError

    @abstractmethod
    async def count_users(self) -> int:
        """Return total number of registered users."""
        raise NotImplementedError

    @abstractmethod
    async def count_admin_users(self) -> int:
        """Return number of users with system_role == 'admin'."""
        raise NotImplementedError

    @abstractmethod
    async def get_user_by_oauth(self, provider: str, oauth_id: str) -> User | None:
        """Get user by OAuth provider and ID.

        Args:
            provider: OAuth provider name (e.g. 'github', 'google')
            oauth_id: User ID from the OAuth provider

        Returns:
            User if found, None otherwise
        """
        raise NotImplementedError
