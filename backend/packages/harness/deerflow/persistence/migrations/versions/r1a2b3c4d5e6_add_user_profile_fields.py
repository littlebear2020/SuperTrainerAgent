"""add username / avatar_url / must_change_password to users

Revision ID: r1a2b3c4d5e6
Revises: q0d1e2f3a4b5
Create Date: 2026-11-30 00:00:00.000000

2026-11-30 用户账号系统 PR A（docs/plans/2026-11-28-user-account-system-plan.md Task 1）：
邮箱仍是唯一登录凭证；``username`` 只用于展示，存量用户保持 NULL、不回填；``avatar_url``
只存服务端生成的 ``<32hex>.png``；``must_change_password`` 是独立于 ``needs_setup`` 的强制改密标记。
全局唯一的、大小写不敏感的用户名由 ``lower(username)`` 函数唯一索引兜底（NULL 不冲突）——
SQLite / Postgres 均支持，不需要额外的 normalized 列或 citext。

顺序不可调换（SQLite batch 模式重建表时无法反射表达式索引）：
- upgrade：先加三列、后建索引（建索引在所有 batch 加列之后，索引不会被重建丢掉）；
- downgrade：先删索引、后删列（删列走 batch 重建，此时索引已经不在）。
日后任何对 ``users`` 做 SQLite batch 重建的 revision 都会静默丢掉该索引，须在同一 revision 内重建。

幂等：三列走 ``safe_add_column``（已存在则只做漂移告警），索引走 ``safe_create_index``——后者在 SQLite
下改读 ``sqlite_master``（inspector 会跳过表达式索引）。这是应用回滚后再前滚的前提：回滚时
``alembic_version`` 被改回 ``q0d1e2f3a4b5``，前滚会重跑本 revision，此时三列与索引都已存在。

若存量库里已有仅大小写不同的 username（只可能是手工写入），建索引会失败并中止迁移；这是有意的
——不自动合并、不删数据。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from deerflow.persistence.migrations._helpers import safe_add_column, safe_create_index, safe_drop_column, safe_drop_index

revision: str = "r1a2b3c4d5e6"
down_revision: str | None = "q0d1e2f3a4b5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX_NAME = "uq_users_username_lower"


def upgrade() -> None:
    safe_add_column("users", sa.Column("username", sa.String(32), nullable=True))
    safe_add_column("users", sa.Column("avatar_url", sa.String(64), nullable=True))
    safe_add_column("users", sa.Column("must_change_password", sa.Boolean(), nullable=False, server_default=sa.false()))
    safe_create_index("users", _INDEX_NAME, [sa.text("lower(username)")], unique=True)


def downgrade() -> None:
    safe_drop_index("users", _INDEX_NAME)
    safe_drop_column("users", "must_change_password")
    safe_drop_column("users", "avatar_url")
    safe_drop_column("users", "username")
