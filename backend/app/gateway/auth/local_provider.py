"""Local email/password authentication provider."""

import logging

from app.gateway.auth.models import User
from app.gateway.auth.password import hash_password_async, needs_rehash, verify_password_async
from app.gateway.auth.providers import AuthProvider
from app.gateway.auth.repositories.base import UserRepository

logger = logging.getLogger(__name__)


class LocalAuthProvider(AuthProvider):
    """Email/password authentication provider using local database."""

    def __init__(self, repository: UserRepository):
        """Initialize with a UserRepository.

        Args:
            repository: UserRepository implementation (SQLite)
        """
        self._repo = repository

    async def authenticate(self, credentials: dict) -> User | None:
        """Authenticate with email and password.

        Args:
            credentials: dict with 'email' and 'password' keys

        Returns:
            User if authentication succeeds, None otherwise
        """
        email = credentials.get("email")
        password = credentials.get("password")

        if not email or not password:
            return None

        user = await self._repo.get_user_by_email(email)
        if user is None:
            return None

        if user.password_hash is None:
            # OAuth user without local password
            return None

        if not await verify_password_async(password, user.password_hash):
            return None

        if needs_rehash(user.password_hash):
            # Opportunistic upgrade: a transient DB error — or a reset that replaced the hash while we were
            # hashing — must not stop an otherwise-valid login. The write is conditional on the hash we
            # verified, so it can never overwrite a newer one (and never touches token_version).
            try:
                old_hash = user.password_hash
                new_hash = await hash_password_async(password)
                if await self._repo.rehash_password_hash(str(user.id), old_hash=old_hash, new_hash=new_hash):
                    user.password_hash = new_hash
            except Exception:
                logger.warning("Failed to rehash password for user %s; login will still succeed", user.email, exc_info=True)

        return user

    async def get_user(self, user_id: str) -> User | None:
        """Get user by ID."""
        return await self._repo.get_user_by_id(user_id)

    async def create_user(
        self,
        email: str,
        password: str | None = None,
        system_role: str = "user",
        needs_setup: bool = False,
        *,
        username: str | None = None,
        must_change_password: bool = False,
    ) -> User:
        """Create a new local user.

        Args:
            email: User email address
            password: Plain text password (will be hashed)
            system_role: Role to assign ("admin" or "user")
            needs_setup: If True, user must complete setup on first login
            username: Display name, already validated/NFC-normalized by the caller (``None`` = unset)
            must_change_password: If True, the first login can only complete the forced password change

        Returns:
            Created User instance

        Raises:
            EmailAlreadyExistsError: the email is registered (a ``ValueError``)
            UsernameAlreadyExistsError: the username clashes case-insensitively
        """
        password_hash = await hash_password_async(password) if password else None
        user = User(
            email=email,
            password_hash=password_hash,
            system_role=system_role,
            needs_setup=needs_setup,
            username=username,
            must_change_password=must_change_password,
        )
        return await self._repo.create_user(user)

    async def get_user_by_oauth(self, provider: str, oauth_id: str) -> User | None:
        """Get user by OAuth provider and ID."""
        return await self._repo.get_user_by_oauth(provider, oauth_id)

    async def count_users(self) -> int:
        """Return total number of registered users."""
        return await self._repo.count_users()

    async def count_admin_users(self) -> int:
        """Return number of admin users."""
        return await self._repo.count_admin_users()

    async def update_user(self, user: User) -> User:
        """Update an existing user."""
        return await self._repo.update_user(user)

    async def set_username(self, user_id: str, username: str) -> User:
        """Set a validated display name on one user (see ``UserRepository.set_username``)."""
        return await self._repo.set_username(user_id, username)

    async def set_avatar(self, user_id: str, avatar_key: str | None) -> tuple[User, str | None]:
        """Point a user at a stored avatar key (``None`` clears); returns ``(user, overwritten_key)``."""
        return await self._repo.set_avatar(user_id, avatar_key)

    async def list_users(self, *, q: str, page: int, page_size: int) -> tuple[list[User], int]:
        """Page through users, newest first, optionally filtered by email/username substring."""
        return await self._repo.list_users(q=q, page=page, page_size=page_size)

    async def reset_local_password(self, user_id: str, password_hash: str) -> User:
        """Replace the password hash, revoke every session and force a change (see ``UserRepository.reset_local_password``)."""
        return await self._repo.reset_local_password(user_id, password_hash)

    async def complete_password_setup(self, user_id: str, *, expected_token_version: int, password_hash: str) -> User:
        """Finish a forced password change (see ``UserRepository.complete_password_setup``)."""
        return await self._repo.complete_password_setup(user_id, expected_token_version=expected_token_version, password_hash=password_hash)

    async def change_password(self, user_id: str, *, expected_token_version: int, password_hash: str) -> User:
        """Ordinary password change guarded by the token_version the caller read (see ``UserRepository.change_password``)."""
        return await self._repo.change_password(user_id, expected_token_version=expected_token_version, password_hash=password_hash)

    async def bump_token_version(self, user_id: str) -> int:
        """Revoke every session of one user; returns the new version (see ``UserRepository.bump_token_version``)."""
        return await self._repo.bump_token_version(user_id)

    async def rehash_password_hash(self, user_id: str, *, old_hash: str, new_hash: str) -> bool:
        """Swap a legacy hash for its upgraded form only if it is still the stored one (see ``UserRepository.rehash_password_hash``)."""
        return await self._repo.rehash_password_hash(user_id, old_hash=old_hash, new_hash=new_hash)

    async def get_user_by_email(self, email: str) -> User | None:
        """Get user by email."""
        return await self._repo.get_user_by_email(email)
