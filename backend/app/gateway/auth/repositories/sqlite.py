"""SQLAlchemy-backed UserRepository implementation.

Uses the shared async session factory from
``deerflow.persistence.engine`` — the ``users`` table lives in the
same database as ``threads_meta``, ``runs``, ``run_events``, and
``feedback``.

Constructor takes the session factory directly (same pattern as the
other four repositories in ``deerflow.persistence.*``). Callers
construct this after ``init_engine_from_config()`` has run.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC
from uuid import UUID

from sqlalchemy import Update, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.gateway.auth.models import User
from app.gateway.auth.repositories.base import (
    MAX_LIST_PAGE_SIZE,
    AvatarWriteConflictError,
    EmailAlreadyExistsError,
    PasswordSetupNotRequiredError,
    PasswordStateConflictError,
    UsernameAlreadyExistsError,
    UserNotFoundError,
    UserRepository,
)
from app.gateway.auth.username import username_lookup_key
from deerflow.persistence.user.model import UserRow

# Names of the unique indexes a failed INSERT/UPDATE on ``users`` can hit.
_EMAIL_UNIQUE_INDEX = "ix_users_email"
_USERNAME_UNIQUE_INDEX = "uq_users_username_lower"

# Compare-and-swap attempts for ``set_avatar`` before giving up (human-paced uploads: 3 is plenty).
_AVATAR_CAS_ATTEMPTS = 3


def _classify_unique_violation(exc: IntegrityError) -> str | None:
    """Say which ``users`` unique index an ``IntegrityError`` hit: ``"email"``, ``"username"`` or ``None``.

    Postgres (asyncpg) puts the violated index name on the driver exception as
    ``constraint_name`` (``orig.__cause__``, falling back to ``orig`` itself); when present it is
    authoritative. SQLite has no stable constraint name — an email conflict reads
    ``UNIQUE constraint failed: users.email`` (column only) while the expression index reads
    ``UNIQUE constraint failed: index 'uq_users_username_lower'`` — so SQLite is matched by substring.
    ``None`` (primary key, OAuth identity, ...) means "not one of ours": callers must re-raise it
    unchanged, never report it as a duplicate email.
    """
    orig = exc.orig
    for candidate in (getattr(orig, "__cause__", None), orig):
        name = getattr(candidate, "constraint_name", None)
        if name:
            if name == _EMAIL_UNIQUE_INDEX:
                return "email"
            if name == _USERNAME_UNIQUE_INDEX:
                return "username"
            return None
    message = str(orig)
    if _USERNAME_UNIQUE_INDEX in message:
        return "username"
    if "users.email" in message:
        return "email"
    return None


def _escape_like(term: str) -> str:
    """Escape ``\\``, ``%`` and ``_`` so *term* matches literally in ``LIKE ... ESCAPE '\\'``."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class SQLiteUserRepository(UserRepository):
    """Async user repository backed by the shared SQLAlchemy engine."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    # ── Converters ────────────────────────────────────────────────────

    @staticmethod
    def _row_to_user(row: UserRow) -> User:
        return User(
            id=UUID(row.id),
            email=row.email,
            password_hash=row.password_hash,
            system_role=row.system_role,  # type: ignore[arg-type]
            # SQLite loses tzinfo on read; reattach UTC so downstream
            # code can compare timestamps reliably.
            created_at=row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=UTC),
            oauth_provider=row.oauth_provider,
            oauth_id=row.oauth_id,
            needs_setup=row.needs_setup,
            token_version=row.token_version,
            username=row.username,
            avatar_url=row.avatar_url,
            must_change_password=row.must_change_password,
        )

    @staticmethod
    def _user_to_row(user: User) -> UserRow:
        return UserRow(
            id=str(user.id),
            email=user.email,
            password_hash=user.password_hash,
            system_role=user.system_role,
            created_at=user.created_at,
            oauth_provider=user.oauth_provider,
            oauth_id=user.oauth_id,
            needs_setup=user.needs_setup,
            token_version=user.token_version,
            username=user.username,
            avatar_url=user.avatar_url,
            must_change_password=user.must_change_password,
        )

    # ── CRUD ──────────────────────────────────────────────────────────

    async def create_user(self, user: User) -> User:
        """Insert a new user.

        Raises ``EmailAlreadyExistsError`` (a ``ValueError``) on a duplicate email and
        ``UsernameAlreadyExistsError`` on a case-insensitive username clash; any other
        ``IntegrityError`` propagates unchanged.
        """
        row = self._user_to_row(user)
        async with self._sf() as session:
            session.add(row)
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                violated = _classify_unique_violation(exc)
                if violated == "email":
                    raise EmailAlreadyExistsError(f"Email already registered: {user.email}") from exc
                if violated == "username":
                    raise UsernameAlreadyExistsError(user.username) from exc
                raise
        return user

    async def get_user_by_id(self, user_id: str) -> User | None:
        async with self._sf() as session:
            row = await session.get(UserRow, user_id)
            return self._row_to_user(row) if row is not None else None

    async def get_user_by_email(self, email: str) -> User | None:
        stmt = select(UserRow).where(UserRow.email == email)
        async with self._sf() as session:
            result = await session.execute(stmt)
            row = result.scalar_one_or_none()
            return self._row_to_user(row) if row is not None else None

    async def update_user(self, user: User) -> User:
        async with self._sf() as session:
            row = await session.get(UserRow, str(user.id))
            if row is None:
                # Hard fail on concurrent delete: callers (reset_admin,
                # password change handlers, _ensure_admin_user) all
                # fetched the user just before this call, so a missing
                # row here means the row vanished underneath us. Silent
                # success would let the caller log "password reset" for
                # a row that no longer exists.
                raise UserNotFoundError(f"User {user.id} no longer exists")
            row.email = user.email
            row.password_hash = user.password_hash
            row.system_role = user.system_role
            row.oauth_provider = user.oauth_provider
            row.oauth_id = user.oauth_id
            row.needs_setup = user.needs_setup
            row.token_version = user.token_version
            # username / avatar_url / must_change_password are intentionally NOT written:
            # callers hold a possibly stale ``User``, and those columns only change through
            # the focused methods (set_username, ...), so a write-back can't roll them back.
            await session.commit()
        return user

    async def set_username(self, user_id: str, username: str) -> User:
        key = username_lookup_key(username)
        async with self._sf() as session:
            row = await session.get(UserRow, user_id)
            if row is None:
                raise UserNotFoundError(f"User {user_id} no longer exists")
            # App-level check (excluding self, so a user may change the case of their own
            # name) inside the same transaction; the unique index below settles races.
            taken = await session.scalar(select(UserRow.id).where(func.lower(UserRow.username) == key, UserRow.id != user_id).limit(1))
            if taken is not None:
                raise UsernameAlreadyExistsError(username)
            row.username = username
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                if _classify_unique_violation(exc) == "username":
                    raise UsernameAlreadyExistsError(username) from exc
                raise
            await session.refresh(row)
            return self._row_to_user(row)

    async def set_avatar(self, user_id: str, avatar_key: str | None) -> tuple[User, str | None]:
        for _attempt in range(_AVATAR_CAS_ATTEMPTS):
            async with self._sf() as session:
                row = await session.get(UserRow, user_id)
                if row is None:
                    raise UserNotFoundError(f"User {user_id} no longer exists")
                seen = row.avatar_url
                # Compare-and-swap on the value we just read: it succeeds only if nobody replaced the
                # avatar in between, so ``seen`` is exactly what this write overwrites. (``RETURNING``
                # would hand back the *new* value, not the old one.) ``IS NOT DISTINCT FROM`` also
                # matches NULL = NULL; SQLite renders it as ``IS``.
                result = await session.execute(update(UserRow).where(UserRow.id == user_id, UserRow.avatar_url.is_not_distinct_from(seen)).values(avatar_url=avatar_key).execution_options(synchronize_session=False))
                if result.rowcount == 1:
                    await session.commit()
                    # Nothing awaited after the commit: once the write is durable this call cannot fail,
                    # so the caller never deletes the new file for a write that actually happened.
                    return self._row_to_user(row).model_copy(update={"avatar_url": avatar_key}), seen
                await session.rollback()  # lost the race (or the row vanished): re-read and try again
        raise AvatarWriteConflictError(f"avatar of user {user_id} kept changing; gave up after {_AVATAR_CAS_ATTEMPTS} attempts")

    async def list_users(self, *, q: str, page: int, page_size: int) -> tuple[list[User], int]:
        if page < 1 or not 1 <= page_size <= MAX_LIST_PAGE_SIZE:
            raise ValueError(f"page must be >= 1 and page_size within 1..{MAX_LIST_PAGE_SIZE}, got page={page} page_size={page_size}")
        stmt = select(UserRow)
        count_stmt = select(func.count()).select_from(UserRow)
        needle = q.strip()
        if needle:
            pattern = f"%{_escape_like(needle)}%"
            match = or_(UserRow.email.ilike(pattern, escape="\\"), UserRow.username.ilike(pattern, escape="\\"))
            stmt = stmt.where(match)
            count_stmt = count_stmt.where(match)
        stmt = stmt.order_by(UserRow.created_at.desc(), UserRow.id.desc()).limit(page_size).offset((page - 1) * page_size)
        async with self._sf() as session:
            total = await session.scalar(count_stmt) or 0
            rows = (await session.scalars(stmt)).all()
        return [self._row_to_user(row) for row in rows], total

    # ── Credential writes ─────────────────────────────────────────────
    #
    # Every write to the authentication columns (password_hash, token_version, the two forced-change
    # flags) is one focused UPDATE whose arithmetic and conditions run inside the database. None of
    # them reads a User, edits it in Python and writes it back — that read-modify-write is exactly how
    # a stale copy used to undo a concurrent admin reset (plan Q18).

    async def _update_credentials(self, user_id: str, stmt: Update, *, why_nothing_matched: Callable[[UserRow | None], Exception]) -> User:
        """Run one conditional credential ``UPDATE`` and return the row as it is after it.

        On a miss (no row matched the ``WHERE``) the row is read again and *why_nothing_matched* turns
        what is found — or its absence — into the exception that explains the miss.
        """
        async with self._sf() as session:
            result = await session.execute(stmt)
            if result.rowcount == 1:
                # Read back inside the same transaction: it sees this write, and nobody can change the row before the commit.
                user = self._row_to_user(await session.get(UserRow, user_id))
                await session.commit()
                return user
            await session.rollback()
            raise why_nothing_matched(await session.get(UserRow, user_id))

    async def reset_local_password(self, user_id: str, password_hash: str) -> User:
        stmt = update(UserRow).where(UserRow.id == user_id).values(password_hash=password_hash, token_version=UserRow.token_version + 1, must_change_password=True, needs_setup=False).execution_options(synchronize_session=False)
        return await self._update_credentials(user_id, stmt, why_nothing_matched=lambda _row: UserNotFoundError(f"User {user_id} no longer exists"))

    async def complete_password_setup(self, user_id: str, *, expected_token_version: int, password_hash: str) -> User:
        stmt = (
            update(UserRow)
            .where(UserRow.id == user_id, UserRow.token_version == expected_token_version, or_(UserRow.needs_setup, UserRow.must_change_password))
            .values(password_hash=password_hash, token_version=UserRow.token_version + 1, needs_setup=False, must_change_password=False)
            .execution_options(synchronize_session=False)
        )

        def why(row: UserRow | None) -> Exception:
            if row is None:
                return UserNotFoundError(f"User {user_id} no longer exists")
            if not (row.needs_setup or row.must_change_password):
                return PasswordSetupNotRequiredError(f"User {user_id} has no pending password change")
            return PasswordStateConflictError(f"User {user_id} credentials changed since they were read")

        return await self._update_credentials(user_id, stmt, why_nothing_matched=why)

    async def change_password(self, user_id: str, *, expected_token_version: int, password_hash: str) -> User:
        stmt = update(UserRow).where(UserRow.id == user_id, UserRow.token_version == expected_token_version).values(password_hash=password_hash, token_version=UserRow.token_version + 1).execution_options(synchronize_session=False)

        def why(row: UserRow | None) -> Exception:
            if row is None:
                return UserNotFoundError(f"User {user_id} no longer exists")
            return PasswordStateConflictError(f"User {user_id} credentials changed since they were read")

        return await self._update_credentials(user_id, stmt, why_nothing_matched=why)

    async def bump_token_version(self, user_id: str) -> int:
        stmt = update(UserRow).where(UserRow.id == user_id).values(token_version=UserRow.token_version + 1).execution_options(synchronize_session=False)
        async with self._sf() as session:
            result = await session.execute(stmt)
            if result.rowcount != 1:
                await session.rollback()
                raise UserNotFoundError(f"User {user_id} no longer exists")
            version = await session.scalar(select(UserRow.token_version).where(UserRow.id == user_id))
            await session.commit()
        return version

    async def rehash_password_hash(self, user_id: str, *, old_hash: str, new_hash: str) -> bool:
        stmt = update(UserRow).where(UserRow.id == user_id, UserRow.password_hash == old_hash).values(password_hash=new_hash).execution_options(synchronize_session=False)
        async with self._sf() as session:
            result = await session.execute(stmt)
            await session.commit()
        return result.rowcount == 1

    async def count_users(self) -> int:
        stmt = select(func.count()).select_from(UserRow)
        async with self._sf() as session:
            return await session.scalar(stmt) or 0

    async def count_admin_users(self) -> int:
        stmt = select(func.count()).select_from(UserRow).where(UserRow.system_role == "admin")
        async with self._sf() as session:
            return await session.scalar(stmt) or 0

    async def get_user_by_oauth(self, provider: str, oauth_id: str) -> User | None:
        stmt = select(UserRow).where(UserRow.oauth_provider == provider, UserRow.oauth_id == oauth_id)
        async with self._sf() as session:
            result = await session.execute(stmt)
            row = result.scalar_one_or_none()
            return self._row_to_user(row) if row is not None else None
