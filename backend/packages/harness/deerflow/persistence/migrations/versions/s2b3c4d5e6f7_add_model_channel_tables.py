"""add model channel tables（管理员端八能力多渠道模型配置，批次 1a）

计划：docs/plans/pending/2026-12-08-model-config-plan.md。

六张表：``model_channels`` / ``model_channel_credentials`` / ``capability_bindings`` 三张业务表，
加 ``model_config_audit``（审计 + 探针记录）、``model_registry_baseline``（seed 时的 yaml 名册快照）、
``model_registry_meta``（版本戳与 seed 标记）。

幂等：先查 ``inspect(bind).get_table_names()`` 再 ``create_table``（写法照 ``q0d1e2f3a4b5``），
索引走 ``safe_create_index``——应用回滚后前滚时版本号被改回旧 head，本 revision 会在六张表
都已存在的库上重跑，必须静默跳过。空库走 ``create_all``，列定义须与 ``model_channel/model.py``
逐列同形（``tests/test_model_channel_migration.py`` 用 ``PRAGMA table_info`` 对比两条路径）。

部分唯一索引的 where 子句写成裸列名（``WHERE active``）：SQLite 存 0/1、Postgres 存
boolean，两种方言都接受。

Revision ID: s2b3c4d5e6f7
Revises: r1a2b3c4d5e6
Create Date: 2026-12-08 00:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from deerflow.persistence.migrations._helpers import safe_create_index, safe_drop_index, safe_drop_table

# revision identifiers, used by Alembic.
revision: str = "s2b3c4d5e6f7"
down_revision: str | None = "r1a2b3c4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_AUDIT_COLUMNS = [
    sa.Column("created_by", sa.String(64), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_by", sa.String(64), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
]


def _version_column() -> sa.Column:
    return sa.Column("version", sa.Integer(), nullable=False)


# 建表顺序即外键依赖顺序（先父后子）。
_TABLES: dict[str, list[sa.Column]] = {
    "model_channels": [
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("protocol_family", sa.String(32), nullable=False),
        sa.Column("base_url", sa.String(255), nullable=True),
        sa.Column("auth_style", sa.String(32), nullable=False),
        sa.Column("preset", sa.String(32), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("extra_json", sa.JSON(), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        _version_column(),
        *_AUDIT_COLUMNS,
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    ],
    "model_channel_credentials": [
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("channel_id", sa.String(36), nullable=False),
        sa.Column("label", sa.String(64), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("env_var", sa.String(128), nullable=True),
        sa.Column("secret_enc", sa.String(1024), nullable=True),
        sa.Column("secret_last4", sa.String(8), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False),
        _version_column(),
        *_AUDIT_COLUMNS,
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["channel_id"], ["model_channels.id"]),
    ],
    "capability_bindings": [
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("channel_id", sa.String(36), nullable=False),
        sa.Column("capability", sa.String(16), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("upstream_model", sa.String(128), nullable=False),
        sa.Column("params_json", sa.JSON(), nullable=True),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("visible_to_users", sa.Boolean(), nullable=False),
        sa.Column("is_system_default", sa.Boolean(), nullable=False),
        sa.Column("fallback_binding_id", sa.String(36), nullable=True),
        sa.Column("probe_status", sa.String(16), nullable=False),
        sa.Column("probe_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_probe_error", sa.String(1024), nullable=True),
        _version_column(),
        *_AUDIT_COLUMNS,
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["channel_id"], ["model_channels.id"]),
        sa.ForeignKeyConstraint(["fallback_binding_id"], ["capability_bindings.id"], ondelete="SET NULL"),
    ],
    "model_config_audit": [
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("object_type", sa.String(16), nullable=False),
        sa.Column("object_id", sa.String(36), nullable=False),
        sa.Column("channel_id", sa.String(36), nullable=True),
        sa.Column("capability", sa.String(16), nullable=True),
        sa.Column("endpoint", sa.String(255), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("estimated_cost", sa.Float(), nullable=True),
        sa.Column("changes_json", sa.JSON(), nullable=True),
        sa.Column("detail", sa.String(1024), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    ],
    "model_registry_baseline": [
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("entry_json", sa.JSON(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("name"),
    ],
    "model_registry_meta": [
        sa.Column("key", sa.String(32), nullable=False),
        sa.Column("int_value", sa.Integer(), nullable=False),
        sa.Column("json_value", sa.JSON(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    ],
}

# (index name, table, columns, create_index 关键字)。与 ORM ``__table_args__`` 逐条对应。
_INDEXES: list[tuple[str, str, list[str], dict]] = [
    ("uq_model_channel_credentials_active", "model_channel_credentials", ["channel_id"], {"unique": True, "sqlite_where": sa.text("active"), "postgresql_where": sa.text("active")}),
    ("uq_capability_bindings_channel_cap_model", "capability_bindings", ["channel_id", "capability", "upstream_model"], {"unique": True}),
    ("uq_capability_bindings_capability_priority", "capability_bindings", ["capability", "priority"], {"unique": True}),
    (
        "uq_capability_bindings_system_default",
        "capability_bindings",
        ["capability"],
        {"unique": True, "sqlite_where": sa.text("is_system_default"), "postgresql_where": sa.text("is_system_default")},
    ),
    ("ix_model_config_audit_channel_created", "model_config_audit", ["channel_id", "created_at"], {}),
]


def upgrade() -> None:
    bind = op.get_bind()
    existing = set(sa.inspect(bind).get_table_names())
    for table, columns in _TABLES.items():
        if table in existing:
            continue
        op.create_table(table, *columns)
    # create_table 不带 __table_args__ 里的索引，逐条建（已存在即跳过）
    for index_name, table, columns, kw in _INDEXES:
        safe_create_index(table, index_name, columns, **kw)


def downgrade() -> None:
    for index_name, table, _columns, _kw in _INDEXES:
        safe_drop_index(table, index_name)
    # 先子后父：capability_bindings 有自引用与指向渠道的外键
    for table in reversed(list(_TABLES)):
        safe_drop_table(table)
