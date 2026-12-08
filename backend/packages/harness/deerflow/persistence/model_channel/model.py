"""模型渠道 / 渠道凭据 / 能力绑定三张业务表，加审计、baseline 与版本戳三张配套表。

管理员端八能力多渠道模型配置（``docs/plans/pending/2026-12-08-model-config-plan.md``）。

落在 harness 持久层而非 ``app/``：``migrations/env.py`` 与 ``bootstrap`` 都整包 import
``deerflow.persistence.models``，表注册只需在那里加一行（计划「模型注册一处必需」）。
表里只放列与约束；能力 / 协议族枚举与写入口校验在 ``app.gateway.model_config``。

约束语义（库层兜底；写入口另有一层可读的 422 / 409）：

- 渠道 ``name`` 唯一；
- 同渠道最多一条 ``active`` 凭据——部分唯一索引，写法照 ``uq_media_pricing_provider_level``；
- 绑定 ``(channel_id, capability, upstream_model)`` 唯一、``(capability, priority)`` 唯一
  （停用的绑定同样占位，所以 priority 只经 ``/reorder`` 的两阶段平移改）；
- 绑定的系统默认同能力至多一条——部分唯一索引；「只允许 LLM」由写入口校验。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from deerflow.persistence.base import Base


def _now() -> datetime:
    return datetime.now(UTC)


class ModelChannelRow(Base):
    """模型渠道 = 一个账号 / 一把 key + 默认 base_url + 协议族。

    ``extra_json`` 放不进列的渠道级配置，目前只有 ``skill_env_exports``
    （把本渠道凭据导出成技能认得的 env 名）。
    ``version`` 是乐观锁计数，每次写入 +1。
    """

    __tablename__ = "model_channels"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    protocol_family: Mapped[str] = mapped_column(String(32), nullable=False)
    base_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    auth_style: Mapped[str] = mapped_column(String(32), nullable=False, default="bearer")
    preset: Mapped[str | None] = mapped_column(String(32), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    extra_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)


class ModelChannelCredentialRow(Base):
    """渠道凭据：``env`` 引用或 AES-GCM 密文；支持多凭据与轮换。

    ``source=env`` 时只存变量名（``env_var``），``secret_enc`` 必须为空；
    ``source=encrypted`` 时 ``secret_enc`` 存密文。``secret_last4`` 是写入时算好的末四位，
    只供展示与审计——读接口永不回读 ``secret_enc``，也不在此解密。
    """

    __tablename__ = "model_channel_credentials"
    __table_args__ = (
        Index(
            "uq_model_channel_credentials_active",
            "channel_id",
            unique=True,
            sqlite_where=text("active"),
            postgresql_where=text("active"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    channel_id: Mapped[str] = mapped_column(String(36), ForeignKey("model_channels.id"), nullable=False)
    label: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    env_var: Mapped[str | None] = mapped_column(String(128), nullable=True)
    secret_enc: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    secret_last4: Mapped[str | None] = mapped_column(String(8), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)


class CapabilityBindingRow(Base):
    """能力绑定 = 渠道 × 能力 × 上游模型 / 端点 + 参数 + 优先级 + 可见性 + 探针态。

    ``name`` 在 LLM 绑定上是名册注册名，其余能力上是显示名（计划「执行前差集核对」的口径决定：
    物化要同时保留注册名与 provider model，两者分开存）。``fallback_binding_id`` 指向同能力的另一条绑定。
    """

    __tablename__ = "capability_bindings"
    __table_args__ = (
        Index("uq_capability_bindings_channel_cap_model", "channel_id", "capability", "upstream_model", unique=True),
        Index("uq_capability_bindings_capability_priority", "capability", "priority", unique=True),
        Index(
            "uq_capability_bindings_system_default",
            "capability",
            unique=True,
            sqlite_where=text("is_system_default"),
            postgresql_where=text("is_system_default"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    channel_id: Mapped[str] = mapped_column(String(36), ForeignKey("model_channels.id"), nullable=False)
    capability: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    upstream_model: Mapped[str] = mapped_column(String(128), nullable=False)
    params_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    visible_to_users: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_system_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    fallback_binding_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("capability_bindings.id", ondelete="SET NULL"), nullable=True)
    probe_status: Mapped[str] = mapped_column(String(16), nullable=False, default="unverified")
    probe_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_probe_error: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)


class ModelConfigAuditRow(Base):
    """模型配置审计：渠道 / 凭据 / 绑定的每次变更，以及探针结论。

    ``changes_json`` 是字段级前后值；密钥字段只进末四位（``model_config.audit`` 在写入前再过一遍）。
    探针**不写** ``external_api_calls`` 成本账本，只写这里 + 应用日志；单渠道每日探针上限按本表
    ``action='probe'`` 的行数计。``estimated_cost`` 是探针的估算花费，只作记录。
    """

    __tablename__ = "model_config_audit"
    __table_args__ = (Index("ix_model_config_audit_channel_created", "channel_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    actor: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    object_type: Mapped[str] = mapped_column(String(16), nullable=False)
    object_id: Mapped[str] = mapped_column(String(36), nullable=False)
    channel_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    capability: Mapped[str | None] = mapped_column(String(16), nullable=True)
    endpoint: Mapped[str | None] = mapped_column(String(255), nullable=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_cost: Mapped[float | None] = mapped_column(Float, nullable=True)
    changes_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    detail: Mapped[str | None] = mapped_column(String(1024), nullable=True)


class ModelRegistryBaselineRow(Base):
    """seed 时对 yaml 名册的快照：每条模型一行 ``entry_json``（未解析的原始条目）。

    ``entry_json`` 里的 ``api_key`` 保持 ``$ENV_NAME`` 引用形态，**绝不**存解析后的值。
    用途：迁移前后名册对比（「迁移零行为变化」），以及管理端展示库名册相对出厂基线的漂移。
    """

    __tablename__ = "model_registry_baseline"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    entry_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)


class ModelRegistryMetaRow(Base):
    """名册元信息的小键值表：``registry_version``（版本戳，每次写入 +1）与 ``seed``（首次 seed 标记）。

    版本戳用整数列而不是 JSON，是为了能用 ``UPDATE … SET int_value = int_value + 1`` 原子自增；
    轮询任务每轮只读这一行，值变了才重建快照。
    """

    __tablename__ = "model_registry_meta"

    key: Mapped[str] = mapped_column(String(32), primary_key=True)
    int_value: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    json_value: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)


REGISTRY_VERSION_KEY = "registry_version"
SEED_MARKER_KEY = "seed"

__all__ = [
    "CapabilityBindingRow",
    "ModelChannelCredentialRow",
    "ModelChannelRow",
    "ModelConfigAuditRow",
    "ModelRegistryBaselineRow",
    "ModelRegistryMetaRow",
    "REGISTRY_VERSION_KEY",
    "SEED_MARKER_KEY",
]
