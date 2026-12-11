"""model-config store：模型渠道 / 凭据 / 能力绑定的读写层。

每次写入都在同一事务里给版本戳（``model_registry_meta.registry_version``）+1——轮询任务只看这一行。
PATCH 带 ``version`` 做乐观锁，版本不符 409。写入口的业务校验都在这里，router 只负责 HTTP 形态。

几个刻意的取舍：

- **不提供硬删**：渠道与绑定只有停用（DELETE 端点也是停用）。停用对话模型绑定前过引用守卫
  （``refs.find_model_references``）：被配置引用的拒绝并给出引用点，不提供「强行停用」的口子。
- **系统默认不能被直接停用或摘掉**：要换默认，就把另一条绑定设为默认。
- **LLM 的注册名与 provider model id 全库唯一**（含停用的绑定）：``console._model_key_aliases``
  的碰撞会让整组退出别名映射，表现为静默不计费。
- **探针不写成本账本**，只写审计表；冷却在进程内，日上限按审计表当日行数计。
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import sqlalchemy as sa
import yaml
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.gateway._shared.media_constants import PROVIDER_MODEL_ALIASES
from app.gateway.model_config import audit
from app.gateway.model_config import secrets as sec
from app.gateway.model_config.errors import Conflict, InvalidInput, Missing, ModelConfigError
from app.gateway.model_config.refs import ModelReference, describe_references, find_model_references
from app.gateway.model_config.schemas import (
    AUTH_STYLES,
    CAPABILITIES,
    CAPABILITY_LLM,
    CAPABILITY_SPECS,
    CREDENTIAL_SOURCES,
    DDG_SEARCH,
    OPENAI_CHAT,
    PRESETS,
    PROBE_STATUS_FAIL,
    PROBE_STATUS_PASS,
    READER_FETCH,
    SkillExports,
    combo_pricing_provider,
    default_pricing_provider,
    find_combo,
    validate_channel_shape,
    validate_params,
)
from deerflow.config.app_config import AppConfig
from deerflow.config.model_config import ModelConfig
from deerflow.persistence.media_pricing.model import MediaPricingRow
from deerflow.persistence.model_channel.model import (
    REGISTRY_VERSION_KEY,
    SEED_MARKER_KEY,
    CapabilityBindingRow,
    ModelChannelCredentialRow,
    ModelChannelRow,
    ModelConfigAuditRow,
    ModelRegistryBaselineRow,
    ModelRegistryMetaRow,
)
from deerflow.persistence.model_pricing.model import ModelPricingRow

logger = logging.getLogger(__name__)

#: 单渠道探针冷却（进程内 dict，重启即清）
PROBE_COOLDOWN_SECONDS = 10.0
#: 单渠道每日探针上限（按审计表当日 ``action='probe'`` 行数计，跨重启持久）
PROBE_DAILY_LIMIT = 50
PROBE_ACTION = "probe"
SEED_ACTOR = "seed"

#: 上次探活的单调时钟读数，按渠道 id 记。**挂在模块上而不是 store 实例上**：router 每个请求都新建一个
#: store，挂在实例上的话冷却每次请求都归零，永远拦不住。进程重启才清。
_PROBE_LAST: dict[str, float] = {}


class _NoCooldown:
    """占位前这个渠道没有冷却读数的标记（``None`` 不能用：读数本身可能是 0.0）。"""


_NO_COOLDOWN = _NoCooldown()


def _restore_cooldown(channel_id: str, reserved: float | _NoCooldown) -> None:
    if isinstance(reserved, _NoCooldown):
        _PROBE_LAST.pop(channel_id, None)
    else:
        _PROBE_LAST[channel_id] = reserved


def reset_probe_cooldowns() -> None:
    """清空进程内冷却（等价于重启；测试用）。"""
    _PROBE_LAST.clear()


_LLM_NAME_RE = re.compile(r"^[^\s/\\]{1,64}$")
_ENV_VAR_RE = re.compile(r"^[A-Z_][A-Z0-9_]{0,127}$")
#: ``ModelConfig`` 的端点有两种写法（现役名册里 deepseek 走 ``api_base``，其余走 ``base_url``）
_ENDPOINT_KEYS = ("base_url", "api_base")
_LLM_COLUMN_KEYS = frozenset({"name", "model", "api_key", *_ENDPOINT_KEYS})

_CHANNEL_FIELDS = frozenset({"name", "protocol_family", "base_url", "auth_style", "preset", "enabled", "extra_json", "sort_order"})
#: 走 _validate_channel 的字段（enabled / sort_order 是开关与排序，不参与形态校验）
_CHANNEL_VALIDATED_FIELDS = ("name", "protocol_family", "base_url", "auth_style", "preset", "extra_json")
_BINDING_FIELDS = frozenset({"channel_id", "capability", "name", "upstream_model", "params", "priority", "enabled", "visible_to_users", "is_system_default", "fallback_binding_id"})
_BINDING_PATCH_FIELDS = _BINDING_FIELDS - {"channel_id", "capability", "priority"}

#: seed 时按 ``tools`` 段的 ``use`` 前缀登记成「无密钥 / 既有实现」渠道：(use 前缀, 渠道属性, 能力, 绑定显示名)
_TOOL_SEEDS: tuple[tuple[str, dict[str, Any], str, str], ...] = (
    ("deerflow.community.ddg_search.tools", {"name": "DuckDuckGo", "protocol_family": DDG_SEARCH, "preset": "ddg", "auth_style": "none"}, "search", "DuckDuckGo 搜索"),
    ("deerflow.community.jina_ai.tools", {"name": "Jina Reader", "protocol_family": READER_FETCH, "preset": "jina", "auth_style": "bearer", "base_url": "https://r.jina.ai"}, "fetch", "Jina 抓取"),
    ("deerflow.community.infoquest.tools", {"name": "InfoQuest", "protocol_family": READER_FETCH, "preset": "infoquest", "auth_style": "bearer"}, "fetch", "InfoQuest 抓取"),
)


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _new_id() -> str:
    return str(uuid.uuid4())


class _AlreadySeeded(Exception):
    """写事务里发现 seed 标记已被别的实例抢先落下：本事务还没写任何行，整体放弃即可（只在 :meth:`ModelConfigStore.seed_if_needed` 内部流转）。"""


@dataclass(frozen=True)
class ResolvedSecret:
    """解析后的渠道密钥。只供运行时使用，禁止进日志 / 审计 / 响应。"""

    value: str
    source: str
    credential_id: str
    ref: str | None = None


@dataclass(frozen=True)
class SeedReport:
    seeded: bool
    models: int = 0
    channels: int = 0
    bindings: int = 0
    warnings: list[str] = field(default_factory=list)


def _credential_view(row: ModelChannelCredentialRow) -> dict[str, Any]:
    """凭据的读视图：只有来源、env 名、末四位与时间，**永不**带 ``secret_enc``。"""
    return {
        "id": row.id,
        "label": row.label,
        "source": row.source,
        "env_var": row.env_var,
        "secret_last4": row.secret_last4,
        "active": row.active,
        "version": row.version,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
        "updated_by": row.updated_by,
    }


def _channel_view(row: ModelChannelRow, credentials: Iterable[ModelChannelCredentialRow]) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "protocol_family": row.protocol_family,
        "base_url": row.base_url,
        "auth_style": row.auth_style,
        "preset": row.preset,
        "enabled": row.enabled,
        "extra_json": row.extra_json or {},
        "sort_order": row.sort_order,
        "version": row.version,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
        "created_by": row.created_by,
        "updated_by": row.updated_by,
        "credentials": [_credential_view(cred) for cred in sorted(credentials, key=lambda c: (not c.active, c.created_at))],
    }


def _binding_view(row: CapabilityBindingRow, channel: ModelChannelRow | None, *, unpriced: bool) -> dict[str, Any]:
    spec = CAPABILITY_SPECS.get(row.capability)
    return {
        "id": row.id,
        "channel_id": row.channel_id,
        "channel_name": channel.name if channel else None,
        "channel_enabled": channel.enabled if channel else None,
        "protocol_family": channel.protocol_family if channel else None,
        "preset": channel.preset if channel else None,
        "capability": row.capability,
        "name": row.name,
        "upstream_model": row.upstream_model,
        "params": row.params_json or {},
        "priority": row.priority,
        "enabled": row.enabled,
        "visible_to_users": row.visible_to_users,
        "is_system_default": row.is_system_default,
        "fallback_binding_id": row.fallback_binding_id,
        "probe_status": row.probe_status,
        "probe_at": _iso(row.probe_at),
        "last_probe_error": row.last_probe_error,
        "version": row.version,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
        "updated_by": row.updated_by,
        "restart_required": spec is not None and not spec.hot,
        "unpriced": unpriced,
    }


def _clean_extra_json(extra_json: dict | None) -> dict | None:
    if extra_json is None:
        return None
    if not isinstance(extra_json, dict):
        raise InvalidInput("invalid_extra_json", "extra_json 必须是对象。")
    sec.assert_no_secret_keys(extra_json, what="渠道配置")
    SkillExports.parse(extra_json)
    return extra_json


def _validate_base_url(base_url: str | None) -> str | None:
    if base_url is None or not str(base_url).strip():
        return None
    value = str(base_url).strip()
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise InvalidInput("invalid_base_url", "端点必须是 http(s) URL。")
    return value


def _is_priced(capability: str, name: str, upstream_model: str, params: dict | None, priced: _PricedKeys, *, protocol_family: str | None = None, preset: str | None = None) -> bool:
    """定价选填；查不到价不是错误，只是落 ``unpriced``（成本报表标黄）。

    不进成本账本的实现（无密钥的免费搜索 / 抓取）没有价可查，不算未定价。
    """
    params = params or {}
    if capability == CAPABILITY_LLM:
        return name in priced.llm_names or bool(params.get("pricing"))
    provider = params.get("pricing_provider")
    if provider is None and protocol_family is not None and combo_pricing_provider(capability, protocol_family, preset)[1]:
        # 不进账本的组合没有价可查——除非管理员给它显式填了价目键（运行时按那个键记账，这里就跟着查它有没有价）
        return True
    provider = provider or default_pricing_provider(capability, params, protocol_family=protocol_family, preset=preset)
    media_type = CAPABILITY_SPECS[capability].media_type if capability in CAPABILITY_SPECS else None
    if not provider or not media_type:
        return False
    # 与 ``media_pricing_resolver.resolve_media_price`` 同口径：模型级（别名规范化）→ provider 级
    canon = PROVIDER_MODEL_ALIASES.get(upstream_model) if upstream_model else None
    if canon is not None and (canon[0], canon[1], media_type) in priced.media_models:
        return True
    if (provider, upstream_model, media_type) in priced.media_models:
        return True
    if canon is not None and (canon[0], media_type) in priced.media_providers:
        return True
    return (provider, media_type) in priced.media_providers


@dataclass(frozen=True)
class _PricedKeys:
    llm_names: frozenset[str]
    media_providers: frozenset[tuple[str, str]]
    media_models: frozenset[tuple[str, str, str]]


async def _load_priced_keys(session: AsyncSession) -> _PricedKeys:
    llm_names = frozenset((await session.execute(sa.select(ModelPricingRow.model_name))).scalars().all())
    media_rows = (await session.execute(sa.select(MediaPricingRow))).scalars().all()
    return _PricedKeys(
        llm_names=llm_names,
        media_providers=frozenset((row.provider, row.media_type) for row in media_rows if row.model_id is None),
        media_models=frozenset((row.provider, row.model_id, row.media_type) for row in media_rows if row.model_id is not None),
    )


def _drop_secret_keys(value: Any) -> Any:
    """递归丢掉「看起来是密钥」的键（seed 时清理 yaml 条目里的非 api_key 密钥字段）。"""
    if isinstance(value, dict):
        return {str(key): _drop_secret_keys(inner) for key, inner in value.items() if not sec.looks_like_secret_key(str(key))}
    if isinstance(value, (list, tuple)):
        return [_drop_secret_keys(inner) for inner in value]
    return value


def _baseline_entry(value: Any) -> Any:
    """baseline 快照里的原始条目：密钥字段只保留 ``$ENV_NAME`` 引用形态，直接写明文的一律换成占位符。"""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, inner in value.items():
            if sec.looks_like_secret_key(str(key)):
                out[str(key)] = inner if isinstance(inner, str) and inner.startswith("$") else "<redacted>"
            else:
                out[str(key)] = _baseline_entry(inner)
        return out
    if isinstance(value, (list, tuple)):
        return [_baseline_entry(inner) for inner in value]
    return value


def load_raw_yaml(path: str | None = None) -> dict[str, Any]:
    """读未解析 env 引用的原始 yaml（``$ENV_NAME`` 保持原样）。seed 靠它拿到凭据的 env 名。"""
    resolved = AppConfig.resolve_config_path(path)
    with open(resolved, encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


class ModelConfigStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession], *, actor: str = "") -> None:
        self._sf = session_factory
        self.actor = actor or ""

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        return self._sf

    # ── 事务骨架 ────────────────────────────────────────────────────────────

    @asynccontextmanager
    async def _write(self, *, bump_version: bool = True):
        """写事务：正常结束才给版本戳 +1 并提交；任何异常都回滚。

        ``bump_version=False`` 只提交、不抬版本戳：给「写了库、但运行时名册不变」的写入用（探活结论）。
        """
        async with self._sf() as session:
            try:
                yield session
                if bump_version:
                    await self._bump_version(session)
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                logger.warning("model-config write hit a database constraint: %s", exc.orig)
                raise Conflict("integrity_conflict", "与现有数据冲突（唯一键被占用），请刷新后重试。") from exc
            except Exception:
                await session.rollback()
                raise

    async def _bump_version(self, session: AsyncSession) -> None:
        """``UPDATE … SET int_value = int_value + 1`` 原子自增；首行缺失时补一行再自增。"""
        stmt = sa.update(ModelRegistryMetaRow).where(ModelRegistryMetaRow.key == REGISTRY_VERSION_KEY).values(int_value=ModelRegistryMetaRow.int_value + 1, updated_at=_now())
        result = await session.execute(stmt)
        if result.rowcount:
            return
        try:
            async with session.begin_nested():
                session.add(ModelRegistryMetaRow(key=REGISTRY_VERSION_KEY, int_value=1, updated_at=_now()))
            return
        except IntegrityError:
            # 另一个写入者刚插入首行：重试自增
            await session.execute(stmt)

    @staticmethod
    async def _channel(session: AsyncSession, channel_id: str) -> ModelChannelRow:
        row = await session.get(ModelChannelRow, channel_id)
        if row is None:
            raise Missing("channel_not_found", "模型渠道不存在。")
        return row

    @staticmethod
    async def _binding(session: AsyncSession, binding_id: str) -> CapabilityBindingRow:
        row = await session.get(CapabilityBindingRow, binding_id)
        if row is None:
            raise Missing("binding_not_found", "能力绑定不存在。")
        return row

    async def _claim_version(self, session: AsyncSession, row: ModelChannelRow | CapabilityBindingRow | ModelChannelCredentialRow, version: int | None) -> None:
        """原子地认领这一行：``UPDATE … SET version = version + 1 WHERE id = :id AND version = :expected``。

        只在 Python 里比 ``row.version`` 不是 CAS：两个事务都读到旧版本时各自通过校验，后写的把先写的盖掉
        （丢更新，且两边都拿到成功）。条件更新把「校验 + 加一」放进同一条语句——谁先到谁把版本抬走，后到的
        ``rowcount`` 为 0 → 409；行锁一直持有到本事务提交，认领之后的字段写入不会被别人插队。
        探活不走这里：它只写自己的三列、故意不抬版本。
        """
        if version is None:
            raise InvalidInput("version_required", "修改必须带上读取时的 version（乐观锁）。")
        model = type(row)
        claimed = await session.execute(sa.update(model).where(model.id == row.id, model.version == version).values(version=version + 1).execution_options(synchronize_session=False))
        if claimed.rowcount == 1:
            return
        current = await session.scalar(sa.select(model.version).where(model.id == row.id))
        raise Conflict("version_conflict", "数据已被其他人修改，请刷新后重试。", details={"current_version": current})

    @staticmethod
    async def _channels_map(session: AsyncSession) -> dict[str, ModelChannelRow]:
        return {row.id: row for row in (await session.execute(sa.select(ModelChannelRow))).scalars().all()}

    async def _binding_views(self, session: AsyncSession, rows: Iterable[CapabilityBindingRow], *, capability: str | None = None) -> list[dict[str, Any]]:
        rows = list(rows)
        if not rows:
            return []
        channels = await self._channels_map(session)
        priced = await _load_priced_keys(session)

        # 调用方按 priority 排序；非 LLM 能力的 priority 是能力内的位次
        def _view(row: CapabilityBindingRow) -> dict[str, Any]:
            channel = channels.get(row.channel_id)
            family, preset = (channel.protocol_family, channel.preset) if channel is not None else (None, None)
            return _binding_view(row, channel, unpriced=not _is_priced(row.capability, row.name, row.upstream_model, row.params_json, priced, protocol_family=family, preset=preset))

        return [_view(row) for row in rows]

    # ── 渠道 ────────────────────────────────────────────────────────────────

    def _validate_channel(self, *, name: str, protocol_family: str, base_url: str | None, auth_style: str, preset: str | None, extra_json: dict | None) -> dict[str, Any]:
        # 渠道名是显示名：中间可以带空白（「OpenAI 兼容网关」「Jina Reader」），首尾的去掉
        clean_name = (name or "").strip()
        if not clean_name or len(clean_name) > 64 or clean_name.startswith("."):
            raise InvalidInput("invalid_name", "渠道名不能为空、最长 64 个字符。")
        if auth_style not in AUTH_STYLES:
            raise InvalidInput("invalid_auth_style", "未知的鉴权方式。", details={"auth_styles": list(AUTH_STYLES)})
        clean_extra = _clean_extra_json(extra_json)
        if auth_style == "header" and not (clean_extra or {}).get("auth_header_name"):
            raise InvalidInput("missing_auth_header", "auth_style=header 时必须在 extra_json.auth_header_name 给出鉴权头名。")
        validate_channel_shape(protocol_family, preset)
        return {"name": clean_name, "protocol_family": protocol_family, "base_url": _validate_base_url(base_url), "auth_style": auth_style, "preset": preset or None, "extra_json": clean_extra}

    async def list_channels(self) -> list[dict[str, Any]]:
        async with self._sf() as session:
            channels = (await session.execute(sa.select(ModelChannelRow).order_by(ModelChannelRow.sort_order, ModelChannelRow.created_at, ModelChannelRow.name))).scalars().all()
            creds: dict[str, list[ModelChannelCredentialRow]] = {}
            for cred in (await session.execute(sa.select(ModelChannelCredentialRow))).scalars().all():
                creds.setdefault(cred.channel_id, []).append(cred)
            return [_channel_view(row, creds.get(row.id, ())) for row in channels]

    async def get_channel(self, channel_id: str) -> dict[str, Any]:
        async with self._sf() as session:
            row = await self._channel(session, channel_id)
            creds = (await session.execute(sa.select(ModelChannelCredentialRow).where(ModelChannelCredentialRow.channel_id == row.id))).scalars().all()
            return _channel_view(row, creds)

    async def create_channel(
        self, *, name: str, protocol_family: str, base_url: str | None = None, auth_style: str = "bearer", preset: str | None = None, enabled: bool = True, extra_json: dict | None = None, sort_order: int = 0
    ) -> dict[str, Any]:
        clean = self._validate_channel(name=name, protocol_family=protocol_family, base_url=base_url, auth_style=auth_style, preset=preset, extra_json=extra_json)
        async with self._write() as session:
            await self._ensure_channel_name_free(session, clean["name"])
            row = ModelChannelRow(id=_new_id(), created_by=self.actor, updated_by=self.actor, enabled=bool(enabled), sort_order=int(sort_order or 0), **clean)
            session.add(row)
            await session.flush()
            audit.append(session, actor=self.actor, action="channel.create", object_type="channel", object_id=row.id, channel_id=row.id, changes=audit.diff(None, {**clean, "enabled": row.enabled}))
            return _channel_view(row, ())

    @staticmethod
    async def _ensure_channel_name_free(session: AsyncSession, name: str, *, exclude_id: str | None = None) -> None:
        stmt = sa.select(ModelChannelRow.id).where(ModelChannelRow.name == name)
        if exclude_id:
            stmt = stmt.where(ModelChannelRow.id != exclude_id)
        if (await session.execute(stmt)).first() is not None:
            raise Conflict("name_taken", f"渠道名 {name!r} 已被占用。")

    async def update_channel(self, channel_id: str, *, version: int | None, patch: dict[str, Any], config: AppConfig | None = None, confirm_fallback: bool = False) -> dict[str, Any]:
        unknown = sorted(set(patch) - _CHANNEL_FIELDS)
        if unknown:
            raise InvalidInput("unknown_field", "渠道不支持修改这些字段。", details={"fields": unknown})
        async with self._write() as session:
            row = await self._channel(session, channel_id)
            await self._claim_version(session, row, version)
            merged = {key: patch.get(key, getattr(row, key)) for key in _CHANNEL_FIELDS}
            bindings = (await session.execute(sa.select(CapabilityBindingRow).where(CapabilityBindingRow.channel_id == row.id))).scalars().all()
            if bindings and (merged["protocol_family"] != row.protocol_family or merged.get("preset") != row.preset):
                # 绑定是按「能力 × 协议族 × 预设」校验过的：改了之后每条既有绑定都必须仍能找到组合
                unsupported = [binding.name for binding in bindings if find_combo(binding.capability, merged["protocol_family"], merged.get("preset")) is None]
                if unsupported:
                    raise InvalidInput("protocol_family_in_use", "改后的协议族 × 预设撑不住该渠道下已有的能力绑定；请新建渠道。", details={"bindings": unsupported})
            clean = self._validate_channel(**{key: merged[key] for key in _CHANNEL_VALIDATED_FIELDS})
            await self._ensure_channel_name_free(session, clean["name"], exclude_id=row.id)
            creds = (await session.execute(sa.select(ModelChannelCredentialRow).where(ModelChannelCredentialRow.channel_id == row.id))).scalars().all()
            before = _channel_view(row, creds)  # 前后视图带同一份凭据，diff 才不会把凭据列表记成一次变更
            if row.enabled and "enabled" in patch and not patch["enabled"]:
                await self._guard_channel_disable(session, row, bindings=bindings, config=config, confirm_fallback=confirm_fallback)
            for key, value in clean.items():
                setattr(row, key, value)
            row.enabled = bool(merged["enabled"])
            row.sort_order = int(merged["sort_order"])
            self._touch(row)
            await session.flush()
            after = _channel_view(row, creds)
            action = "channel.disable" if before["enabled"] and not row.enabled else "channel.update"
            audit.append(session, actor=self.actor, action=action, object_type="channel", object_id=row.id, channel_id=row.id, changes=audit.diff(before, after))
            return after

    async def _guard_channel_disable(self, session: AsyncSession, channel: ModelChannelRow, *, bindings: list[CapabilityBindingRow], config: AppConfig | None, confirm_fallback: bool) -> None:
        """停用渠道 = 其下全部绑定不再生效（绑定行保持启用，物化时跳过），所以逐条过绑定级的停用守卫。"""
        refs: list[ModelReference] = []
        for binding in bindings:
            if not binding.enabled:
                continue
            if binding.capability == CAPABILITY_LLM:
                if binding.is_system_default:
                    raise InvalidInput("system_default_required", f"绑定 {binding.name!r} 是系统默认模型；请先把系统默认改到其他渠道的绑定，再停用本渠道。")
                refs.extend(find_model_references(binding.name, config))
            await self._clear_or_block_fallback(session, binding, confirm=confirm_fallback)
        if refs:
            raise InvalidInput("model_referenced", describe_references(refs), details={"references": [reference.as_dict() for reference in refs]})

    def _touch(self, row: ModelChannelRow | CapabilityBindingRow | ModelChannelCredentialRow) -> None:
        row.version = (row.version or 0) + 1
        row.updated_by = self.actor
        row.updated_at = _now()

    # ── 凭据 ────────────────────────────────────────────────────────────────

    async def add_credential(self, channel_id: str, *, source: str, env_var: str | None = None, secret: str | None = None, label: str = "", activate: bool = True) -> dict[str, Any]:
        if source not in CREDENTIAL_SOURCES:
            raise InvalidInput("invalid_source", "凭据来源只能是 env 或 encrypted。", details={"sources": list(CREDENTIAL_SOURCES)})
        secret_value: str | None = None
        if source == "env":
            env_var = (env_var or "").strip()
            if not _ENV_VAR_RE.fullmatch(env_var):
                raise InvalidInput("invalid_env_var", "环境变量名只能由大写字母、数字和下划线组成。")
            if secret:
                raise InvalidInput("env_credential_has_secret", "env 引用只存变量名，不要同时提交密钥值。")
            secret_enc = None
            shown_last4 = sec.last4(sec.resolve_env_secret(env_var))
        else:
            secret_value = (secret or "").strip()
            if not secret_value:
                raise InvalidInput("empty_secret", "密钥不能为空。")
            if env_var:
                raise InvalidInput("encrypted_credential_has_env", "加密凭据不要再填 env_var。")
            env_var = None
            secret_enc = sec.encrypt_secret(secret_value)  # 主密钥缺失 → 422 master_key_missing
            shown_last4 = sec.last4(secret_value)
        async with self._write() as session:
            channel = await self._channel(session, channel_id)
            siblings = (await session.execute(sa.select(ModelChannelCredentialRow).where(ModelChannelCredentialRow.channel_id == channel.id))).scalars().all()
            active_before = [cred for cred in siblings if cred.active]
            make_active = bool(activate) or not active_before
            rotated: ModelChannelCredentialRow | None = None
            if make_active:
                for cred in active_before:
                    cred.active = False
                    self._touch(cred)
                    rotated = rotated or cred
                await session.flush()  # 旧凭据的 active=0 先落库，再插新的 active 行
            row = ModelChannelCredentialRow(
                id=_new_id(), channel_id=channel.id, label=(label or "").strip()[:64], source=source, env_var=env_var, secret_enc=secret_enc, secret_last4=shown_last4, active=make_active, created_by=self.actor, updated_by=self.actor
            )
            session.add(row)
            await session.flush()
            changes = {"label": [None, row.label], "source": [None, source], "env_var": [None, env_var], "secret_last4": [None, shown_last4], "active": [None, make_active]}
            if rotated is not None:
                changes["replaced_credential"] = [rotated.id, None]
            audit.append(session, actor=self.actor, action="credential.rotate" if rotated is not None else "credential.create", object_type="credential", object_id=row.id, channel_id=channel.id, changes=changes, secrets=[secret_value])
            return _credential_view(row)

    async def _credential_of(self, session: AsyncSession, channel_id: str, credential_id: str) -> ModelChannelCredentialRow:
        """凭据必须属于路径上的渠道：端点是 ``/model-channels/{渠道}/credentials/{凭据}``，不能跨渠道操作。"""
        row = await session.get(ModelChannelCredentialRow, credential_id)
        if row is None or row.channel_id != channel_id:
            raise Missing("credential_not_found", "凭据不存在。")
        return row

    async def update_credential(self, channel_id: str, credential_id: str, *, version: int | None, label: str | None = None, active: bool | None = None) -> dict[str, Any]:
        async with self._write() as session:
            row = await self._credential_of(session, channel_id, credential_id)
            await self._claim_version(session, row, version)
            before = _credential_view(row)
            if label is not None:
                row.label = label.strip()[:64]
            if active is not None and row.active != bool(active):
                if active:
                    for cred in (
                        (await session.execute(sa.select(ModelChannelCredentialRow).where(ModelChannelCredentialRow.channel_id == row.channel_id, ModelChannelCredentialRow.id != row.id, ModelChannelCredentialRow.active.is_(True))))
                        .scalars()
                        .all()
                    ):
                        cred.active = False
                        self._touch(cred)
                    # 先让同渠道其他凭据的 active=0 落库，再激活本条：同一批 UPDATE 里反着来会撞 active 的部分唯一索引
                    await session.flush()
                row.active = bool(active)
            self._touch(row)
            await session.flush()
            changes = audit.diff(before, _credential_view(row))
            action = "credential.update"
            if before["active"] and not row.active:
                action = "credential.deactivate"
            elif not before["active"] and row.active:
                action = "credential.activate"
            audit.append(session, actor=self.actor, action=action, object_type="credential", object_id=row.id, channel_id=row.channel_id, changes=changes)
            return _credential_view(row)

    async def delete_credential(self, channel_id: str, credential_id: str, *, version: int | None) -> None:
        """删除是硬删且密钥不回显，所以同样受乐观锁约束：带着读取时的 ``version`` 才删得掉。"""
        async with self._write() as session:
            row = await self._credential_of(session, channel_id, credential_id)
            await self._claim_version(session, row, version)
            before = _credential_view(row)
            await session.delete(row)
            audit.append(
                session,
                actor=self.actor,
                action="credential.delete",
                object_type="credential",
                object_id=credential_id,
                channel_id=row.channel_id,
                changes={key: [value, None] for key, value in before.items() if key in ("label", "source", "env_var", "secret_last4", "active")},
            )
            return None

    async def resolve_channel_secret(self, channel_id: str) -> ResolvedSecret | None:
        """取渠道当前 active 的凭据并解析；没有可用凭据返回 None。调用方不得把返回值写进日志。"""
        async with self._sf() as session:
            row = (await session.execute(sa.select(ModelChannelCredentialRow).where(ModelChannelCredentialRow.channel_id == channel_id, ModelChannelCredentialRow.active.is_(True)))).scalars().first()
            if row is None:
                return None
            if row.source == "env":
                value = sec.resolve_env_secret(row.env_var or "")
                return ResolvedSecret(value, "env", row.id, ref=row.env_var) if value else None
            try:
                value = sec.decrypt_secret(row.secret_enc or "")
            except Exception as exc:
                raise ModelConfigError(503, "secret_unavailable", "渠道凭据无法解密：主密钥未配置或已更换。") from exc
            return ResolvedSecret(value, "encrypted", row.id)

    # ── 绑定 ────────────────────────────────────────────────────────────────

    async def _validate_binding(
        self,
        session: AsyncSession,
        channel: ModelChannelRow,
        *,
        exclude_id: str | None,
        capability: str,
        name: str,
        upstream_model: str,
        params: dict | None,
        is_system_default: bool,
        fallback_binding_id: str | None,
        enabled: bool,
        previous_model: str | None = None,
        previous_fallback_binding_id: str | None = None,
    ) -> dict[str, Any]:
        if capability not in CAPABILITIES:
            raise InvalidInput("unknown_capability", "未知能力。", details={"capabilities": list(CAPABILITIES)})
        if is_system_default and capability != CAPABILITY_LLM:
            raise InvalidInput("system_default_not_allowed", "只有对话模型能设为系统默认。")
        if is_system_default and not enabled:
            # 停用的默认会让名册里出现「有启用的对话模型却没有启用的默认」，物化时又回落到隐式的「排最前的那条」。
            # 「保存后探活」的流程要等探活通过后，把「启用 + 设为默认」放在同一次保存里
            raise InvalidInput("system_default_disabled", "系统默认必须是一条启用的对话模型；请先启用它，或等探活通过后再设为默认。")
        combo = find_combo(capability, channel.protocol_family, channel.preset)
        if combo is None:
            raise InvalidInput("unknown_combo", "该渠道的协议族 × 预设不支持这个能力。", details={"capability": capability, "protocol_family": channel.protocol_family, "preset": channel.preset})
        clean_params = validate_params(capability, channel.protocol_family, channel.preset, params)
        clean_name = (name or "").strip()
        if not clean_name or len(clean_name) > 64 or (capability == CAPABILITY_LLM and not _LLM_NAME_RE.fullmatch(clean_name)):
            # LLM 的绑定名是名册注册名（会被 mode_defaults 等引用），不允许空白与斜杠；其余能力只是显示名
            raise InvalidInput("invalid_name", "绑定名不能为空、最长 64 个字符；对话模型的注册名还不能含空白或斜杠。")
        clean_model = (upstream_model or "").strip()
        # 这类工具没有「模型」要发给上游，upstream_model 只是显示标签（seed 写的就是渠道名），可以带空白
        is_label = combo.model_is_label
        # 存量例外：360 智搜 / 360 网页分析曾把上游模型当显示标签，库里可能已有带空白的旧行；订正成「必须是真实 id」之后，
        # 这些行不能被无关编辑（停用 / 改参数）锁死——只拦「改成」新的带空白值（``previous_model`` 是这条绑定原来的 model）
        model_unchanged = previous_model is not None and clean_model == previous_model.strip()
        if not clean_model or len(clean_model) > 128 or (not is_label and not model_unchanged and any(ch.isspace() for ch in clean_model)):
            raise InvalidInput("invalid_upstream_model", "上游模型 / 音色 id 不能为空、最长 128 个字符；模型与音色 id 不能含空白。")
        siblings = (await session.execute(sa.select(CapabilityBindingRow))).scalars().all()
        if capability == CAPABILITY_LLM:
            # 注册名与 provider model id 全库唯一（含停用的绑定）：别名碰撞会让整组退出计费映射。
            # 存量例外：yaml 里本来就有两个注册名共用一个 model 时，seed 后这两条改名 / 改参数照常放行——
            # 只拦「新挂上」或「改成」一个已被占用的 model（``previous_model`` 是这条绑定原来的 model）
            for other in siblings:
                if other.id == exclude_id or other.capability != CAPABILITY_LLM:
                    continue
                if other.name == clean_name:
                    raise Conflict("name_taken", f"注册名 {clean_name!r} 已被另一条对话模型绑定占用。")
                if other.upstream_model == clean_model and clean_model != previous_model:
                    raise Conflict("model_taken", f"provider model {clean_model!r} 已被绑定 {other.name!r} 使用；同一 model 不能挂两个注册名。")
        if enabled and capability in ("image", "video"):
            # 每个 provider 槽位只挂一个账号（启动快照里一个槽位只有一组端点 / 密钥 / 模型字段）。
            # 渠道已停用的绑定不生效（物化时跳过、不写 video_gen），所以不占槽位：健康渠道可以接手同一槽位
            live_channels = set((await session.execute(sa.select(ModelChannelRow.id).where(ModelChannelRow.enabled.is_(True)))).scalars().all())
            slot = clean_params.get("provider")
            for other in siblings:
                if other.id != exclude_id and other.enabled and other.channel_id in live_channels and other.capability == capability and (other.params_json or {}).get("provider") == slot:
                    raise Conflict("slot_taken", f"provider 槽位 {slot!r} 已被绑定 {other.name!r} 占用；每个 provider 槽位只能挂一个账号。")
        if fallback_binding_id:
            target = await session.get(CapabilityBindingRow, fallback_binding_id)
            if target is None or target.id == exclude_id or target.capability != capability:
                raise InvalidInput("invalid_fallback", "回退目标必须是同能力的另一条绑定。")
            if fallback_binding_id != previous_fallback_binding_id:
                # 只拦「新挂上 / 改成」：目标不生效（自身停用 / 渠道停用）时这条回退不会生效，管理页却会显示「已配回退」。
                # 存量脏数据（引用者当时不生效、目标后来被停用）不挡无关编辑：物化层会出声提醒，前端把这类选项标成「已停用」。
                if not target.enabled:
                    raise Conflict(
                        "fallback_target_inactive",
                        "回退目标已停用：停用的绑定不进运行时名册，这条回退不会生效。请先启用目标绑定，或换一个启用中的回退目标。",
                        details={"fallback_binding_id": fallback_binding_id, "reason": "binding_disabled"},
                    )
                target_channel = await session.get(ModelChannelRow, target.channel_id)
                if target_channel is None or not target_channel.enabled:
                    raise Conflict(
                        "fallback_target_inactive",
                        "回退目标所属渠道已停用：渠道停用期间其下的绑定不生效，这条回退不会生效。请先启用该渠道，或换一个启用中的回退目标。",
                        details={"fallback_binding_id": fallback_binding_id, "reason": "channel_disabled"},
                    )
        return {"capability": capability, "name": clean_name, "upstream_model": clean_model, "params_json": clean_params or None, "is_system_default": bool(is_system_default), "fallback_binding_id": fallback_binding_id or None}

    async def _resolve_priority(self, session: AsyncSession, capability: str, priority: int | None) -> int:
        if priority is None:
            current = await session.scalar(sa.select(sa.func.max(CapabilityBindingRow.priority)).where(CapabilityBindingRow.capability == capability))
            return int(current or 0) + 1
        if not isinstance(priority, int) or isinstance(priority, bool) or priority < 1:
            raise InvalidInput("invalid_priority", "优先级必须是 ≥1 的整数。")
        taken = await session.scalar(sa.select(CapabilityBindingRow.id).where(CapabilityBindingRow.capability == capability, CapabilityBindingRow.priority == priority))
        if taken:
            raise Conflict("priority_taken", f"优先级 {priority} 在该能力下已被占用。")
        return priority

    @staticmethod
    async def _has_default(session: AsyncSession, *, exclude_id: str | None) -> bool:
        stmt = sa.select(CapabilityBindingRow.id).where(CapabilityBindingRow.capability == CAPABILITY_LLM, CapabilityBindingRow.is_system_default.is_(True))
        if exclude_id:
            stmt = stmt.where(CapabilityBindingRow.id != exclude_id)
        return (await session.execute(stmt)).first() is not None

    async def _clear_other_defaults(self, session: AsyncSession, capability: str, keep_id: str) -> None:
        for other in (await session.execute(sa.select(CapabilityBindingRow).where(CapabilityBindingRow.capability == capability, CapabilityBindingRow.is_system_default.is_(True), CapabilityBindingRow.id != keep_id))).scalars().all():
            other.is_system_default = False
            self._touch(other)
            audit.append(session, actor=self.actor, action="binding.update", object_type="binding", object_id=other.id, channel_id=other.channel_id, capability=capability, changes={"is_system_default": [True, False]})

    async def list_bindings(self, capability: str | None = None) -> list[dict[str, Any]]:
        async with self._sf() as session:
            stmt = sa.select(CapabilityBindingRow)
            if capability:
                if capability not in CAPABILITIES:
                    raise InvalidInput("unknown_capability", "未知能力。", details={"capabilities": list(CAPABILITIES)})
                stmt = stmt.where(CapabilityBindingRow.capability == capability)
            rows = (await session.execute(stmt.order_by(CapabilityBindingRow.priority, CapabilityBindingRow.created_at))).scalars().all()
            return await self._binding_views(session, rows)

    async def get_binding(self, binding_id: str) -> dict[str, Any]:
        async with self._sf() as session:
            row = await self._binding(session, binding_id)
            return (await self._binding_views(session, [row]))[0]

    async def create_binding(
        self,
        *,
        channel_id: str,
        capability: str,
        name: str,
        upstream_model: str,
        params: dict | None = None,
        priority: int | None = None,
        enabled: bool = True,
        visible_to_users: bool = False,
        is_system_default: bool = False,
        fallback_binding_id: str | None = None,
    ) -> dict[str, Any]:
        async with self._write() as session:
            channel = await self._channel(session, channel_id)
            if enabled and not channel.enabled:
                # 停用渠道 = 停用其下全部绑定：渠道停用期间不能在其下建出「启用」的绑定
                raise InvalidInput("channel_disabled", "渠道已停用：请先重新启用渠道，再在其下新建或启用绑定。")
            clean = await self._validate_binding(
                session, channel, exclude_id=None, capability=capability, name=name, upstream_model=upstream_model, params=params, is_system_default=is_system_default, fallback_binding_id=fallback_binding_id, enabled=bool(enabled)
            )
            resolved_priority = await self._resolve_priority(session, capability, priority)
            row = CapabilityBindingRow(id=_new_id(), channel_id=channel.id, priority=resolved_priority, enabled=bool(enabled), visible_to_users=bool(visible_to_users), created_by=self.actor, updated_by=self.actor, **clean)
            if row.capability == CAPABILITY_LLM and row.enabled and not await self._has_default(session, exclude_id=None):
                # 名册里只要还有启用的对话模型，就必须恰好有一条系统默认（``models[0]`` 的显式来源）：
                # 没有默认时第一条启用的绑定自动顶上，物化时才不会回落到隐式的「排最前的那条」
                row.is_system_default = True
            if row.is_system_default:
                # 先摘掉旧默认并落库，再插新默认：系统默认是同能力至多一条的部分唯一索引
                await self._clear_other_defaults(session, capability, row.id)
                await session.flush()
            session.add(row)
            await session.flush()
            audit.append(
                session,
                actor=self.actor,
                action="binding.create",
                object_type="binding",
                object_id=row.id,
                channel_id=channel.id,
                capability=capability,
                changes=audit.diff(
                    None,
                    {
                        "name": row.name,
                        "upstream_model": row.upstream_model,
                        "priority": row.priority,
                        "enabled": row.enabled,
                        "visible_to_users": row.visible_to_users,
                        "is_system_default": row.is_system_default,
                        "params": row.params_json or {},
                    },
                ),
            )
            return (await self._binding_views(session, [row]))[0]

    async def update_binding(self, binding_id: str, *, version: int | None, patch: dict[str, Any], config: AppConfig | None = None, confirm_fallback: bool = False) -> dict[str, Any]:
        if "priority" in patch:
            raise InvalidInput("use_reorder", "优先级只能经 /reorder 修改。")
        unknown = sorted(set(patch) - _BINDING_PATCH_FIELDS)
        if unknown:
            raise InvalidInput("unknown_field", "绑定不支持修改这些字段。", details={"fields": unknown})
        async with self._write() as session:
            row = await self._binding(session, binding_id)
            await self._claim_version(session, row, version)
            channel = await self._channel(session, row.channel_id)
            enabled = bool(patch.get("enabled", row.enabled))
            if row.enabled and not enabled and row.is_system_default:
                raise InvalidInput("system_default_required", "该绑定是系统默认模型；请先把系统默认改到另一条对话模型绑定，再停用它。")
            if "enabled" in patch and enabled and not row.enabled and not channel.enabled:
                # 只拦「重新启用」这一下：渠道停用前就启用的绑定不受牵连，改名之类的无关编辑照常放行
                raise InvalidInput("channel_disabled", "渠道已停用：请先重新启用渠道，再启用其下的绑定。")
            if bool(patch.get("is_system_default", row.is_system_default)) and not row.is_system_default and not channel.enabled:
                # 停用渠道下的绑定不进运行时名册：设为默认只会把旧默认摘掉，物化时整份拒绝（system_default_unusable）
                raise InvalidInput("channel_disabled", "渠道已停用：其下的绑定不会进运行时名册，不能设为系统默认。请先启用渠道。")
            merged = {
                "name": patch.get("name", row.name),
                "upstream_model": patch.get("upstream_model", row.upstream_model),
                "params": patch["params"] if "params" in patch else (row.params_json or {}),
                "is_system_default": bool(patch.get("is_system_default", row.is_system_default)),
                "fallback_binding_id": patch.get("fallback_binding_id", row.fallback_binding_id),
            }
            clean = await self._validate_binding(session, channel, exclude_id=row.id, capability=row.capability, enabled=enabled, previous_model=row.upstream_model, previous_fallback_binding_id=row.fallback_binding_id, **merged)
            before = (await self._binding_views(session, [row]))[0]
            if row.enabled and not enabled:
                if row.capability == CAPABILITY_LLM:
                    refs = find_model_references(row.name, config)
                    if refs:
                        raise InvalidInput("model_referenced", describe_references(refs), details={"references": [reference.as_dict() for reference in refs]})
                await self._clear_or_block_fallback(session, row, confirm=confirm_fallback)
            if row.capability == CAPABILITY_LLM:
                # 改名与「拿掉被档位默认引用的模式」同样会让引用悬空（停用的守卫在下面）：写入口一并拦住，
                # 否则名册物化后 mode_defaults / title.model_name 指向一个不存在的注册名
                if clean["name"] != row.name:
                    refs = find_model_references(row.name, config)
                    if refs:
                        raise InvalidInput("model_referenced", describe_references(refs, action="改名"), details={"references": [reference.as_dict() for reference in refs]})
                defaults = (config.mode_defaults or {}) if config is not None else {}
                for mode, default_name in defaults.items():
                    if default_name == row.name and mode not in ((clean.get("params_json") or {}).get("modes") or []):
                        raise InvalidInput("mode_default_required", f"mode_defaults.{mode} 把本模型设为该档默认，不能把 {mode} 从可选模式里拿掉；请先把该档默认改到其他模型。")
            if row.capability == CAPABILITY_LLM and enabled and not row.is_system_default and not await self._has_default(session, exclude_id=row.id):
                # 「保存后探活」是把绑定按停用建出来、通过后再启用：启用这一步同样要补上系统默认，
                # 否则名册里会出现「有启用的对话模型却没有默认」，物化时又回落到隐式的「排最前的那条」
                clean["is_system_default"] = True
            if row.is_system_default and not clean["is_system_default"]:
                raise InvalidInput("system_default_required", "系统默认不能直接摘掉；请把另一条启用的对话模型绑定设为系统默认。")
            if clean["is_system_default"] and not row.is_system_default:
                # 先摘旧默认并落库，再把本条设为默认（同能力至多一条的部分唯一索引）
                await self._clear_other_defaults(session, row.capability, row.id)
                await session.flush()
            for key, value in clean.items():
                setattr(row, key, value)
            row.enabled = enabled
            if "visible_to_users" in patch:
                row.visible_to_users = bool(patch["visible_to_users"])
            self._touch(row)
            await session.flush()
            after = (await self._binding_views(session, [row]))[0]
            action = "binding.disable" if before["enabled"] and not row.enabled else "binding.update"
            audit.append(session, actor=self.actor, action=action, object_type="binding", object_id=row.id, channel_id=channel.id, capability=row.capability, changes=audit.diff(before, after))
            return after

    async def _clear_or_block_fallback(self, session: AsyncSession, row: CapabilityBindingRow, *, confirm: bool) -> None:
        """被别的生效绑定当作回退目标时：未确认 → 409；确认 → 清掉对方的回退设置并留审计。

        「生效」= 启用且所属渠道也启用：渠道已停用的引用者不进运行时名册，它的回退设置本来就不起作用，
        不该把目标绑定的停用拦成 409，也不该被顺手清掉（渠道恢复后原样可用）。"""
        referrers = (
            (
                await session.execute(
                    sa.select(CapabilityBindingRow)
                    .join(ModelChannelRow, ModelChannelRow.id == CapabilityBindingRow.channel_id)
                    .where(CapabilityBindingRow.fallback_binding_id == row.id, CapabilityBindingRow.id != row.id, CapabilityBindingRow.enabled.is_(True), ModelChannelRow.enabled.is_(True))
                )
            )
            .scalars()
            .all()
        )
        if not referrers:
            return
        if not confirm:
            raise Conflict("fallback_in_use", "该绑定是其他启用绑定的回退目标；确认停用会同时清掉这些回退设置。", details={"used_by": [referrer.id for referrer in referrers]})
        for referrer in referrers:
            referrer.fallback_binding_id = None
            self._touch(referrer)
            audit.append(session, actor=self.actor, action="binding.update", object_type="binding", object_id=referrer.id, channel_id=referrer.channel_id, capability=referrer.capability, changes={"fallback_binding_id": [row.id, None]})

    async def reorder(self, capability: str, ordered_ids: list[str]) -> list[dict[str, Any]]:
        """同能力内整体重排： ``(capability, priority)`` 有唯一约束，所以单事务两阶段——先整体平移到负数区，再写目标值。"""
        if capability not in CAPABILITIES:
            raise InvalidInput("unknown_capability", "未知能力。", details={"capabilities": list(CAPABILITIES)})
        if len(set(ordered_ids)) != len(ordered_ids):
            raise InvalidInput("reorder_set_mismatch", "重排清单里有重复的绑定。")
        async with self._write() as session:
            rows = (await session.execute(sa.select(CapabilityBindingRow).where(CapabilityBindingRow.capability == capability))).scalars().all()
            if sorted(row.id for row in rows) != sorted(ordered_ids):
                raise InvalidInput("reorder_set_mismatch", "重排清单必须恰好包含该能力下的全部绑定。")
            before_order = [row.id for row in sorted(rows, key=lambda item: item.priority)]
            for row in rows:
                row.priority = -row.priority
            await session.flush()
            by_id = {row.id: row for row in rows}
            for index, binding_id in enumerate(ordered_ids, start=1):
                row = by_id[binding_id]
                row.priority = index
                # 重排是写：整份顺序被重写了，每一行的乐观锁版本戳都要跟着走。否则拿着重排前快照的 PATCH
                # 认不出「这行已经被别人动过」，会按旧顺序的心智模型静默改掉
                self._touch(row)
            await session.flush()
            audit.append(session, actor=self.actor, action="binding.reorder", object_type="capability", object_id=capability, capability=capability, changes={"order": [before_order, list(ordered_ids)]})
            return await self._binding_views(session, [by_id[binding_id] for binding_id in ordered_ids])

    async def unpriced_bindings(self) -> list[dict[str, Any]]:
        return [binding for binding in await self.list_bindings() if binding["unpriced"]]

    # ── 探针 ────────────────────────────────────────────────────────────────

    async def check_probe_allowed(self, channel_id: str, *, now: float | None = None, clock: datetime | None = None) -> None:
        """探针限频：10 秒 / 渠道的冷却在进程内，单渠道每日上限按审计表当日行数计。超限抛 429。

        冷却按渠道计、跨 store 实例共享；日上限按**审计表**当日行数计（跨重启持久）。"""
        moment = time.monotonic() if now is None else now
        last = _PROBE_LAST.get(channel_id)
        if last is not None and moment - last < PROBE_COOLDOWN_SECONDS:
            raise ModelConfigError(429, "probe_cooldown", f"该渠道 {PROBE_COOLDOWN_SECONDS:g} 秒内已探活过，请稍后再试。")
        # 先占位再查日计数：查库要 await，事件循环会切走，并发的请求都在「时间戳还没落」的时候读到「没探过」。
        # 占位在任何 await 之前落下去，同一渠道的并发请求在这里就被冷却挡住。被拒（日上限 / 查库出错）时还回去。
        reserved = _PROBE_LAST.get(channel_id, _NO_COOLDOWN)
        _PROBE_LAST[channel_id] = moment
        try:
            # 日界取 UTC：审计行的 created_at 是按 UTC 墙钟落库的，取本地零点会让比较的墙钟错出一个时区
            day_start = (clock or datetime.now(UTC)).replace(hour=0, minute=0, second=0, microsecond=0)
            async with self._sf() as session:
                count = await session.scalar(
                    sa.select(sa.func.count()).select_from(ModelConfigAuditRow).where(ModelConfigAuditRow.action == PROBE_ACTION, ModelConfigAuditRow.channel_id == channel_id, ModelConfigAuditRow.created_at >= day_start)
                )
        except BaseException:
            _restore_cooldown(channel_id, reserved)
            raise
        if (count or 0) >= PROBE_DAILY_LIMIT:
            _restore_cooldown(channel_id, reserved)
            raise ModelConfigError(429, "probe_daily_limit", f"该渠道今日探活已达上限（{PROBE_DAILY_LIMIT} 次）。")

    async def record_probe(
        self,
        *,
        channel_id: str,
        binding_id: str | None = None,
        capability: str | None = None,
        ok: bool,
        error: str | None = None,
        endpoint: str | None = None,
        http_status: int | None = None,
        duration_ms: int | None = None,
        estimated_cost: float | None = None,
        secrets: Iterable[str | None] = (),
    ) -> dict[str, Any]:
        """探针结论落绑定 + 审计表；**不写** ``external_api_calls``，也不抬名册版本戳（运行时名册里没有探活列，
        抬了只会让名册时钟为一次探活整份重建）。"""
        async with self._write(bump_version=False) as session:
            binding: CapabilityBindingRow | None = None
            if binding_id:
                binding = await self._binding(session, binding_id)
                channel_id = binding.channel_id
                capability = binding.capability
            if binding is not None:
                binding.probe_status = PROBE_STATUS_PASS if ok else PROBE_STATUS_FAIL
                binding.probe_at = _now()
                binding.last_probe_error = sec.scrub(error, secrets)[:1024] if error else None
                # 不走 _touch：探活结论是系统写入，不是管理员的编辑。「保存后探活 → 通过才启用」拿的是创建时
                # 返回的 version，这里若 +1，那条流程每步都成功、合起来必然 409；别的页签里一次无关的编辑也会
                # 被探活撞成版本冲突。探活只写自己这三列，管理员的 PATCH 不碰它们，两边互不覆盖
            row = audit.append(
                session,
                actor=self.actor,
                action=PROBE_ACTION,
                object_type="binding" if binding is not None else "channel",
                object_id=binding_id or channel_id,
                channel_id=channel_id,
                capability=capability,
                endpoint=endpoint,
                http_status=http_status,
                duration_ms=duration_ms,
                estimated_cost=estimated_cost,
                changes={"probe_status": [None, PROBE_STATUS_PASS if ok else PROBE_STATUS_FAIL]},
                detail=error,
                secrets=secrets,
            )
            await session.flush()
            return audit.view(row)

    # ── 名册状态与审计 ──────────────────────────────────────────────────────

    async def registry_version(self) -> int:
        async with self._sf() as session:
            row = await session.get(ModelRegistryMetaRow, REGISTRY_VERSION_KEY)
            return int(row.int_value) if row is not None else 0

    async def registry_summary(self) -> dict[str, Any]:
        async with self._sf() as session:
            version_row = await session.get(ModelRegistryMetaRow, REGISTRY_VERSION_KEY)
            seed_row = await session.get(ModelRegistryMetaRow, SEED_MARKER_KEY)
            channels = (await session.execute(sa.select(sa.func.count()).select_from(ModelChannelRow))).scalar_one()
            creds = (await session.execute(sa.select(sa.func.count()).select_from(ModelChannelCredentialRow))).scalar_one()
            bindings = (await session.execute(sa.select(CapabilityBindingRow).order_by(CapabilityBindingRow.priority, CapabilityBindingRow.created_at))).scalars().all()
            views = await self._binding_views(session, bindings)
        return {
            "registry_version": int(version_row.int_value) if version_row is not None else 0,
            "seeded": seed_row is not None,
            "seed": (seed_row.json_value if seed_row is not None else None),
            "counts": {"channels": int(channels), "credentials": int(creds), "bindings": len(bindings)},
            "unpriced_bindings": [view for view in views if view["unpriced"]],
        }

    @staticmethod
    def _audit_filter(object_id: str | None, channel_id: str | None) -> list[Any]:
        conditions = []
        if object_id:
            conditions.append(ModelConfigAuditRow.object_id == object_id)
        if channel_id:
            conditions.append(ModelConfigAuditRow.channel_id == channel_id)
        return conditions

    async def list_audit(self, *, limit: int = 50, offset: int = 0, object_id: str | None = None, channel_id: str | None = None) -> list[dict[str, Any]]:
        stmt = sa.select(ModelConfigAuditRow).where(*self._audit_filter(object_id, channel_id))
        stmt = stmt.order_by(ModelConfigAuditRow.created_at.desc(), ModelConfigAuditRow.id).limit(max(1, min(int(limit), 500))).offset(max(0, int(offset)))
        async with self._sf() as session:
            return [audit.view(row) for row in (await session.execute(stmt)).scalars().all()]

    async def count_audit(self, *, object_id: str | None = None, channel_id: str | None = None) -> int:
        """同一过滤条件下的总行数（分页用）。"""
        async with self._sf() as session:
            return int(await session.scalar(sa.select(sa.func.count()).select_from(ModelConfigAuditRow).where(*self._audit_filter(object_id, channel_id))) or 0)

    # ── seed ────────────────────────────────────────────────────────────────

    async def seed_if_needed(self, *, config: AppConfig, raw_yaml: dict[str, Any] | None = None) -> SeedReport:
        """首次启动把当前 yaml 名册 seed 进库并打标记，之后以库为准；重复调用是空操作。

        - 凭据只建 ``env`` 引用（变量名取自 yaml 的 ``$ENV_NAME``）。yaml 里直接写明文 key 的模型**不复制**
          密钥：渠道不建凭据、记一条 warning，运行时物化回退到 yaml 值。
        - seed 前把每条 yaml 模型的**原始条目**（保持 ``$ENV_NAME`` 形态）快照进 baseline 表。
        - yaml 第一条写成 ``is_system_default=true``，绑定顺序 = yaml 顺序，保证迁移零行为变化。
        - ``tools`` 段里的 DDG / Jina / InfoQuest 登记成无密钥渠道置顶（沿用现有实现）。
        """
        async with self._sf() as session:
            if await session.get(ModelRegistryMetaRow, SEED_MARKER_KEY) is not None:
                return SeedReport(seeded=False)
        raw_yaml = load_raw_yaml() if raw_yaml is None else raw_yaml
        raw_models = [item for item in (raw_yaml.get("models") or []) if isinstance(item, dict) and item.get("name")]
        warnings: list[str] = []
        resolved: dict[str, ModelConfig] = {}
        for model in config.models:
            # 同名多次出现时取第一条：运行时 ``get_model_config(name)`` 取到的也是第一条
            resolved.setdefault(model.name, model)
        try:
            async with self._write() as session:
                # 标记检查也在写事务里再做一次：多实例同时首启时，外层检查与这里之间可能已被别的实例抢先落库。
                # 本事务此时还没写任何一行，直接放弃即可（真在提交时撞上标记主键，整批也会回滚，不会写重）
                if await session.get(ModelRegistryMetaRow, SEED_MARKER_KEY) is not None:
                    raise _AlreadySeeded
                # baseline 的 name 是唯一键：重复出现的注册名只留第一条原始条目
                first_seen: set[str] = set()
                unique_models: list[dict[str, Any]] = []
                for raw in raw_models:
                    if raw["name"] in first_seen:
                        warnings.append(f"注册名 {raw['name']!r} 在 config.yaml 里出现多次，只导入第一条")
                        continue
                    first_seen.add(raw["name"])
                    unique_models.append(raw)
                for raw in unique_models:
                    session.add(ModelRegistryBaselineRow(name=raw["name"], entry_json=_baseline_entry(raw)))
                # 渠道按（凭据引用, 端点）分组：同一把 key + 同一网关的模型共用一个渠道
                groups: dict[tuple[Any, ...], tuple[str, ModelChannelRow | None]] = {}
                # 渠道 id → 该渠道下已挂的上游模型
                group_models: dict[str, set[str]] = {}
                channels: list[ModelChannelRow] = []
                bindings: list[CapabilityBindingRow] = []
                names_taken: set[str] = set()
                for index, raw in enumerate(unique_models):
                    name = raw["name"]
                    model_cfg = resolved.get(name)
                    if model_cfg is None:
                        warnings.append(f"模型 {name!r} 在已加载的配置里不存在，跳过")
                        continue
                    key_ref = raw.get("api_key")
                    env_var = key_ref[1:] if isinstance(key_ref, str) and key_ref.startswith("$") and key_ref[1:] else None
                    if key_ref and env_var is None:
                        warnings.append(f"模型 {name!r} 的 api_key 不是 env 引用，未复制密钥：请在模型渠道里为它补一条凭据")
                    endpoint = next((value for value in (getattr(model_cfg, key, None) for key in _ENDPOINT_KEYS) if value), None)
                    upstream_model = getattr(model_cfg, "model", None) or raw.get("model") or name
                    group_key: tuple[Any, ...] = (env_var or ("__none__" if not key_ref else "__literal__"), endpoint or "")
                    # 绑定表上 (channel_id, capability, upstream_model) 是唯一索引：同一渠道下同 model 的第二个、
                    # 第三个注册名（如「思考开 / 关」、同一模型的多个预设）要各落到另一个渠道，否则整批回滚、
                    # 标记不落，每次启动都 seed 失败
                    while group_key in groups and upstream_model in group_models[groups[group_key][0]]:
                        group_key = (*group_key, upstream_model)
                    if group_key not in groups:
                        preset, label = _infer_preset(env_var, endpoint)
                        channel_name = label
                        serial = 2
                        while channel_name in names_taken:
                            channel_name = f"{label}-{serial}"
                            serial += 1
                        names_taken.add(channel_name)
                        channel = ModelChannelRow(
                            id=_new_id(),
                            name=channel_name,
                            protocol_family=OPENAI_CHAT,
                            base_url=endpoint,
                            auth_style="bearer",
                            preset=preset,
                            enabled=True,
                            extra_json={"seeded_from": "config.yaml"},
                            sort_order=len(channels),
                            created_by=SEED_ACTOR,
                            updated_by=SEED_ACTOR,
                        )
                        channels.append(channel)
                        credential = None
                        if env_var:
                            credential = ModelChannelCredentialRow(
                                id=_new_id(),
                                channel_id=channel.id,
                                label="config.yaml",
                                source="env",
                                env_var=env_var,
                                active=True,
                                secret_last4=sec.last4(sec.resolve_env_secret(env_var)),
                                created_by=SEED_ACTOR,
                                updated_by=SEED_ACTOR,
                            )
                        # 这些表之间没有 ORM relationship，单元工作不知道插入顺序：渠道 → 凭据 → 绑定逐级落库
                        session.add(channel)
                        await session.flush()
                        if credential is not None:
                            session.add(credential)
                            await session.flush()
                        groups[group_key] = (channel.id, channel)
                        group_models[channel.id] = set()
                    channel_id, channel = groups[group_key]
                    group_models[channel_id].add(upstream_model)
                    params = _drop_secret_keys({key: value for key, value in model_cfg.model_dump(exclude_unset=True).items() if key not in _LLM_COLUMN_KEYS})
                    binding = CapabilityBindingRow(
                        id=_new_id(),
                        channel_id=channel_id,
                        capability=CAPABILITY_LLM,
                        name=name,
                        upstream_model=upstream_model,
                        params_json=params or None,
                        priority=index + 1,
                        enabled=True,
                        visible_to_users=bool(getattr(model_cfg, "modes", None)),
                        is_system_default=not bindings,
                        created_by=SEED_ACTOR,
                        updated_by=SEED_ACTOR,
                    )
                    session.add(binding)
                    bindings.append(binding)
                llm_count = len(bindings)
                tool_channels = await self._seed_tool_channels(session, config=config, raw_yaml=raw_yaml)
                channels += [channel for channel, _ in tool_channels]
                bindings += [binding for _, binding in tool_channels]
                await session.flush()
                session.add(ModelRegistryMetaRow(key=SEED_MARKER_KEY, int_value=1, json_value={"at": _iso(_now()), "actor": SEED_ACTOR, "models": llm_count, "channels": len(channels), "warnings": warnings}))
                audit.append(
                    session,
                    actor=SEED_ACTOR,
                    action="seed",
                    object_type="registry",
                    object_id="seed",
                    changes={"channels": [0, len(channels)], "bindings": [0, len(bindings)], "baseline": [0, len(raw_models)]},
                    detail="; ".join(warnings) or None,
                )
                return SeedReport(seeded=True, models=len(raw_models), channels=len(channels), bindings=len(bindings), warnings=warnings)
        except _AlreadySeeded:
            return SeedReport(seeded=False)

    async def _seed_tool_channels(self, session: AsyncSession, *, config: AppConfig, raw_yaml: dict[str, Any]) -> list[tuple[ModelChannelRow, CapabilityBindingRow]]:
        """把 ``tools`` 段里的 DDG / Jina / InfoQuest 登记成渠道 + 绑定（能力内按出现顺序置顶）。

        工具条目里的 ``api_key: $VAR`` 变成渠道的 env 凭据；其余参数原样进绑定。同一个工具只登记一次。
        """
        raw_by_use: dict[str, dict[str, Any]] = {}
        for item in raw_yaml.get("tools") or []:
            if isinstance(item, dict) and item.get("use"):
                raw_by_use.setdefault(item["use"], item)
        out: list[tuple[ModelChannelRow, CapabilityBindingRow]] = []
        seen_channels: set[str] = set()
        next_priority: dict[str, int] = {}
        for tool in config.tools:
            for prefix, channel_attrs, capability, label in _TOOL_SEEDS:
                if not tool.use.startswith(prefix):
                    continue
                name = channel_attrs["name"]
                if name in seen_channels or await session.scalar(sa.select(ModelChannelRow.id).where(ModelChannelRow.name == name)) is not None:
                    continue
                seen_channels.add(name)
                raw = raw_by_use.get(tool.use, {})
                env_ref = raw.get("api_key")
                env_var = env_ref[1:] if isinstance(env_ref, str) and env_ref.startswith("$") and env_ref[1:] else None
                channel = ModelChannelRow(
                    id=_new_id(),
                    name=name,
                    protocol_family=channel_attrs["protocol_family"],
                    base_url=channel_attrs.get("base_url"),
                    auth_style=channel_attrs["auth_style"],
                    preset=channel_attrs["preset"],
                    enabled=True,
                    extra_json={"seeded_from": "config.yaml tools 段"},
                    sort_order=0,
                    created_by=SEED_ACTOR,
                    updated_by=SEED_ACTOR,
                )
                session.add(channel)
                await session.flush()
                if env_var:
                    session.add(
                        ModelChannelCredentialRow(
                            id=_new_id(), channel_id=channel.id, label="config.yaml", source="env", env_var=env_var, active=True, secret_last4=sec.last4(sec.resolve_env_secret(env_var)), created_by=SEED_ACTOR, updated_by=SEED_ACTOR
                        )
                    )
                params = _drop_secret_keys(tool.model_dump(exclude={"name", "group", "use"}, exclude_unset=True))
                next_priority[capability] = next_priority.get(capability, 0) + 1
                binding = CapabilityBindingRow(
                    id=_new_id(),
                    channel_id=channel.id,
                    capability=capability,
                    name=label,
                    upstream_model=name,
                    params_json=params or None,
                    priority=next_priority[capability],
                    enabled=True,
                    visible_to_users=False,
                    created_by=SEED_ACTOR,
                    updated_by=SEED_ACTOR,
                )
                session.add(binding)
                out.append((channel, binding))
        return out


def _infer_preset(env_var: str | None, endpoint: str | None) -> tuple[str | None, str]:
    """按 env 名 / 端点域名猜预设；认不出来就当通用 OpenAI 兼容网关。"""
    # 不写端点的模型（直连官方 API 的条目）endpoint 是 None，别把它喂给 urlparse
    host = (urlparse(endpoint).netloc or "").lower() if endpoint else ""
    upper = (env_var or "").upper()
    if "360" in host or upper.startswith(("QIHU", "360")):
        return "qihu", PRESETS["qihu"].label
    if host.endswith("volces.com") or upper.startswith("ARK"):
        return "ark", PRESETS["ark"].label
    return "openai_compatible", host or "自定义网关"


__all__ = [
    "PROBE_COOLDOWN_SECONDS",
    "PROBE_DAILY_LIMIT",
    "ModelConfigStore",
    "ResolvedSecret",
    "reset_probe_cooldowns",
    "SeedReport",
    "load_raw_yaml",
]
