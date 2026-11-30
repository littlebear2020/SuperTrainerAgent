"""ORM model for the users table.

Lives in the harness persistence package so it is picked up by
``Base.metadata.create_all()`` alongside ``threads_meta``, ``runs``,
``run_events``, and ``feedback``. Using the shared engine means:

- One SQLite/Postgres database, one connection pool
- One schema initialisation codepath
- Consistent async sessions across auth and persistence reads
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Index, String, false, func, text
from sqlalchemy.orm import Mapped, mapped_column

from deerflow.persistence.base import Base


class UserRow(Base):
    __tablename__ = "users"

    # UUIDs are stored as 36-char strings for cross-backend portability.
    id: Mapped[str] = mapped_column(String(36), primary_key=True)

    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False, index=True)
    password_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # "admin" | "user" — kept as plain string to avoid ALTER TABLE pain
    # when new roles are introduced.
    system_role: Mapped[str] = mapped_column(String(16), nullable=False, default="user")

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )

    # OAuth linkage (optional). A partial unique index enforces one
    # account per (provider, oauth_id) pair, leaving NULL/NULL rows
    # unconstrained so plain password accounts can coexist.
    oauth_provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    oauth_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # Auth lifecycle flags
    needs_setup: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    token_version: Mapped[int] = mapped_column(nullable=False, default=0)

    # Profile fields (用户账号系统 PR A). ``username`` is display-only (login stays
    # email-based), NFC-normalised and trimmed by the app before it lands here;
    # NULL = never set. ``avatar_url`` holds only a server-generated ``<32hex>.png``
    # key, never a path or external URL. ``must_change_password`` is the forced
    # password-change flag, independent of ``needs_setup`` (legacy CLI/initialize).
    username: Mapped[str | None] = mapped_column(String(32), nullable=True)
    avatar_url: Mapped[str | None] = mapped_column(String(64), nullable=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())

    __table_args__ = (
        Index(
            "idx_users_oauth_identity",
            "oauth_provider",
            "oauth_id",
            unique=True,
            sqlite_where=text("oauth_provider IS NOT NULL AND oauth_id IS NOT NULL"),
        ),
    )


# Case-insensitive username uniqueness. Declared on the finished table (not in
# ``__table_args__``) because the expression needs the bound column. NULLs never
# collide, so existing users without a username coexist. Must stay identical to
# the index in revision ``r1a2b3c4d5e6``.
#
# WARNING: SQLAlchemy cannot reflect expression indexes on SQLite, so a SQLite
# batch rebuild of ``users`` (any later revision that does ``batch_alter_table
# ("users")`` with a drop/alter) silently drops this index. Such a revision must
# recreate it in the same revision; ``test_user_profile_revision_upgrades_previous_head``
# (head-level ``sqlite_master`` assertion) is the regression sentinel.
Index("uq_users_username_lower", func.lower(UserRow.__table__.c.username), unique=True)
