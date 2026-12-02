"""CLI tool to reset a user's password (admins in particular — the one place their passwords change).

Usage:
    python -m app.gateway.auth.reset_admin
    python -m app.gateway.auth.reset_admin --email admin@example.com

Writes the new password to ``.deer-flow/admin_initial_credentials.txt``
(mode 0600) instead of printing it, so CI / log aggregators never see
the cleartext secret.

The account's next login can only complete a forced password change (same flow as an admin reset
in the UI); the email is never changed. Both go through ``UserRepository.reset_local_password``.
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import sys

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.gateway.auth.credential_file import write_initial_credentials
from app.gateway.auth.password import hash_password
from app.gateway.auth.repositories.base import UserNotFoundError
from app.gateway.auth.repositories.sqlite import SQLiteUserRepository
from deerflow.persistence.user.model import UserRow


async def reset_password(sf: async_sessionmaker[AsyncSession], email: str | None) -> int:
    """Reset *email*'s password (default: the first admin); returns the process exit code."""
    repo = SQLiteUserRepository(sf)

    if email:
        user = await repo.get_user_by_email(email)
    else:
        # Find first admin via direct SELECT — repository does not
        # expose a "first admin" helper and we do not want to add
        # one just for this CLI.
        async with sf() as session:
            stmt = select(UserRow).where(UserRow.system_role == "admin").limit(1)
            row = (await session.execute(stmt)).scalar_one_or_none()
        user = await repo.get_user_by_id(row.id) if row is not None else None

    if user is None:
        if email:
            print(f"Error: user '{email}' not found.", file=sys.stderr)
        else:
            print("Error: no admin user found.", file=sys.stderr)
        return 1

    new_password = secrets.token_urlsafe(16)
    # The cleartext lives in the file and nowhere else: write it before the stored hash changes, so
    # a failed write (disk full, unwritable directory) leaves the account on its old password instead
    # of one that only ever existed in memory.
    try:
        cred_path = write_initial_credentials(user.email, new_password, label="reset")
    except OSError as exc:
        print(f"Error: could not write the credentials file ({exc.strerror}); password not changed.", file=sys.stderr)
        return 1
    try:
        await repo.reset_local_password(str(user.id), hash_password(new_password))
    except UserNotFoundError:
        cred_path.unlink(missing_ok=True)  # it names a password the account does not have
        print(f"Error: user '{user.email}' disappeared during the reset.", file=sys.stderr)
        return 1
    except Exception:
        cred_path.unlink(missing_ok=True)  # same for a reset that failed for any other reason
        raise

    print(f"Password reset for: {user.email}")
    print(f"Credentials written to: {cred_path} (mode 0600)")
    print("Next login requires a password change; the email is unchanged.")
    return 0


async def _run(email: str | None) -> int:
    from deerflow.config import get_app_config
    from deerflow.persistence.engine import (
        close_engine,
        get_session_factory,
        init_engine_from_config,
    )

    config = get_app_config()
    await init_engine_from_config(config.database)
    try:
        sf = get_session_factory()
        if sf is None:
            print("Error: persistence engine not available (check config.database).", file=sys.stderr)
            return 1
        return await reset_password(sf, email)
    finally:
        await close_engine()


def main() -> None:
    parser = argparse.ArgumentParser(description="Reset admin password")
    parser.add_argument("--email", help="Admin email (default: first admin found)")
    args = parser.parse_args()

    exit_code = asyncio.run(_run(args.email))
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
