"""库 → 运行时名册的物化：把模型渠道 / 凭据 / 能力绑定折成 ``AppConfig.models`` 与 ``VideoGenConfig`` 的字段。

只被 ``registry_clock`` 在 lifespan 里调用（首版构建与周期重建）；读侧（``get_app_config`` 的 overlay）
只消费产出的不可变快照，永不触库。

口径：

- **整体成功或整体拒绝**：任何一处不成立都抛 :class:`RegistryBuildError`，运行时要么用完整的新名册、要么继续用
  上一份，不存在「物化了一半」的名册。被判为不成立的是会让 yaml 加载也失败、或让 ``models[0]`` 语义变样的：
  从没 seed、没有系统默认、注册名重复、``mode_defaults`` 指不到 / 档位不符、系统默认的密钥解析不出来。
- **单条绑定的问题只影响它自己**：解析不出密钥的绑定不进名册并留一条提醒，不拖垮其余模型。
- **管理元数据不进 ``ModelConfig``**：它是 ``extra="allow"``，没被 ``create_chat_model`` 排除的键都会进 provider
  构造函数、上 wire。物化条目只含「声明的字段 + 绑定自己存的参数 + ``api_key`` / ``base_url``」。
- 生图 / 生视频沿用启动快照：这里只产出要叠到 ``VideoGenConfig`` 上的字段，由 lifespan 在构建 provider registry
  之前叠一次。主选 provider（``ai_image_provider`` / ``ai_video_provider``）仍由 yaml 决定。
- **工具类能力走分发段**（TTS / ASR / OCR / 搜索 / 抓取）：不进 ``AppConfig``，折成按优先级排好的
  :class:`DispatchTarget` 放进快照，由分发工具在调用时取用。一条绑定的问题只影响它自己：所属渠道停用、
  调用尚未接入、凭据解析不出来，都是不进分发段并留一条提醒。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.gateway.model_config import adapters
from app.gateway.model_config import secrets as sec
from app.gateway.model_config.refs import referenced_model_names
from app.gateway.model_config.schemas import CAPABILITY_ASR, CAPABILITY_FETCH, CAPABILITY_IMAGE, CAPABILITY_LLM, CAPABILITY_OCR, CAPABILITY_SEARCH, CAPABILITY_TTS, CAPABILITY_VIDEO, LLMParams, combo_pricing_provider, find_combo
from app.gateway.video_gen.config import VideoGenConfig
from deerflow.config.app_config import AppConfig
from deerflow.config.model_config import ModelConfig
from deerflow.config.registry_overlay import fallback_uses_are_compatible
from deerflow.persistence.model_channel.model import (
    REGISTRY_VERSION_KEY,
    SEED_MARKER_KEY,
    CapabilityBindingRow,
    ModelChannelCredentialRow,
    ModelChannelRow,
    ModelRegistryMetaRow,
)

#: 「按名取用」的 provider 槽位 → (凭据字段, 端点字段或 None, 模型字段或 None)，字段名都是 ``VideoGenConfig`` 上的。
#: 必须与 ``video_gen/providers/registry.py`` 各 ``if name == "x" and config.<key>`` 分支读的属性一致（tests 钉死）。
SLOT_FIELDS: dict[str, tuple[str, str | None, str | None]] = {
    "seedream": ("ark_api_key", "ark_base_url", "seedream_image_model"),
    "seedream-360": ("qihu_api_key", "qihu_base_url", "seedream_360_image_model"),
    "gpt-image-2": ("qihu_api_key", "qihu_base_url", None),
    "gpt-image-2.5-flare": ("qihu_api_key", "qihu_base_url", None),
    "gpt-image-2.5-sunburst": ("qihu_api_key", "qihu_base_url", None),
    "dashscope": ("dashscope_api_key", None, None),
    "seedance-ark": ("ark_api_key", "ark_base_url", "seedance_ark_video_model"),
    "seedance": ("qihu_api_key", "qihu_base_url", "seedance_video_model"),
    "seedance-fast": ("qihu_api_key", "qihu_base_url", "seedance_fast_video_model"),
    "minimax-h3": ("qihu_api_key", "qihu_base_url", "minimax_h3_video_model"),
}

#: 模型 id 由 provider 类写死的槽位 → 写死的值。绑定的 ``upstream_model`` 对这些槽位不生效。
_HARDCODED_MODELS: dict[str, str] = {
    "gpt-image-2": "openai/gpt-image-2",
    "gpt-image-2.5-flare": "openai/gpt-image-2.5-flare",
    "gpt-image-2.5-sunburst": "openai/gpt-image-2.5-sunburst",
}

#: ``ModelConfig`` 上端点键的两种写法（现役 yaml 名册里 deepseek 走 ``api_base``，其余走 ``base_url``）
_ENDPOINT_KEYS = ("base_url", "api_base")
_DEFAULT_USE = LLMParams.model_fields["use"].default
#: 同一个凭据字段被多条绑定写入时，按这个顺序先到先得
_MEDIA_ORDER = {CAPABILITY_IMAGE: 0, CAPABILITY_VIDEO: 1}


class RegistryBuildError(Exception):
    """这份快照不成立、整体拒绝。``code`` 给管理页与日志定位用。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


#: 由分发工具在调用时按绑定解析的能力；对话模型走名册，生图 / 生视频走启动快照，都不在这里
DISPATCH_CAPABILITIES: tuple[str, ...] = (CAPABILITY_TTS, CAPABILITY_ASR, CAPABILITY_OCR, CAPABILITY_SEARCH, CAPABILITY_FETCH)
_DISPATCH_LABELS = {CAPABILITY_TTS: "语音合成绑定", CAPABILITY_ASR: "语音识别绑定", CAPABILITY_OCR: "文档识别绑定", CAPABILITY_SEARCH: "搜索绑定", CAPABILITY_FETCH: "抓取绑定"}


def voice_namespace(preset: str | None, channel_id: str) -> str:
    """渠道音色 id 的前缀：预设名（``qihu`` / ``volcengine``）；渠道没填预设时用 ``channel-<id 前 8 位>``。

    与静态目录的 ``doubao:`` 前缀分开：看到前缀就知道这个音色属于哪条渠道，静态目录不因库里的绑定而变。
    """
    return preset or f"channel-{channel_id[:8]}"


def channel_voice_id(namespace: str, speaker: str) -> str:
    """``<前缀>:<音色 id>``；管理员已经连前缀一起填了就不重复加。"""
    return speaker if speaker.startswith(f"{namespace}:") else f"{namespace}:{speaker}"


def resolve_pricing_provider(params: Mapping[str, Any], capability: str, protocol_family: str, preset: str | None) -> str | None:
    """绑定在成本账本里的 provider 键：绑定参数里指定的优先，否则是组合自带的；None = 不进账本（无密钥的免费实现）。

    物化的分发段与探活共用这一个口径——两边各写一遍的话，探活估出的花费会与运行时记账的价目对不上。
    """
    combo_default, _ = combo_pricing_provider(capability, protocol_family, preset)
    return params.get("pricing_provider") or combo_default


@dataclass(frozen=True)
class DispatchTarget:
    """一条启用的工具类能力绑定折成的分发目标。

    **``api_key`` 是解密后的凭据：只供运行时使用，不进日志 / 提醒 / 审计 / 响应，也不进 ``repr``。**
    """

    binding_id: str
    name: str
    capability: str
    channel_id: str
    channel_name: str
    protocol_family: str
    preset: str | None
    base_url: str | None
    api_key: str | None = field(repr=False, default=None)
    upstream_model: str = ""
    params: Mapping[str, Any] = field(default_factory=dict)
    #: 上架与否只决定进不进用户侧选择器；没上架的也物化（管理员可能还在调，随时会上架）
    visible_to_users: bool = False
    #: 成本账本里的 provider 键；None = 这条绑定不进成本账本（无密钥的免费实现）
    pricing_provider: str | None = None
    #: TTS：用户侧的音色 id（``<前缀>:<音色 id>``）；其余能力为 None
    voice_id: str | None = None


@dataclass(frozen=True)
class RegistrySnapshot:
    """进程内的不可变名册快照：读侧只读它，重建由 registry_clock 整体替换引用。"""

    version: int
    #: 已启用的对话模型；系统默认恒在 index 0
    models: tuple[ModelConfig, ...]
    #: 注册名 → 回退目标的注册名（只含两端都启用的）
    fallbacks: Mapping[str, str]
    #: 生图 / 生视频绑定折成的 ``VideoGenConfig`` 字段；启动时叠到 yaml 的 video_gen 段上
    video_gen: Mapping[str, Any]
    #: 「待重启」不在这里算：首版快照建出来时启动值还没落，快照自己算的那份是错的。运行时在
    #: ``registry_clock.media_restart_pending`` 里拿这份 ``video_gen`` 与启动值现比
    #: 物化时跳过了什么（给管理页看；不含密钥值）
    warnings: tuple[str, ...] = ()
    #: 能力 → 按优先级排好的分发目标（只含能用的；没有启用绑定的能力不出现）
    capabilities: Mapping[str, tuple[DispatchTarget, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class _Rows:
    version: int
    seeded: bool
    channels: dict[str, ModelChannelRow]
    #: 渠道 id → 当前 active 的凭据行；没有 active 的渠道不在表里
    credentials: dict[str, ModelChannelCredentialRow]
    bindings: list[CapabilityBindingRow]


async def _load_rows(session_factory: async_sessionmaker[AsyncSession]) -> _Rows:
    """一次会话读齐四张表：版本戳与 seed 标记、渠道、启用中的凭据、全部绑定。"""
    async with session_factory() as session:
        version_row = await session.get(ModelRegistryMetaRow, REGISTRY_VERSION_KEY)
        seeded = await session.get(ModelRegistryMetaRow, SEED_MARKER_KEY) is not None
        channels = (await session.execute(sa.select(ModelChannelRow))).scalars().all()
        credentials = (await session.execute(sa.select(ModelChannelCredentialRow).where(ModelChannelCredentialRow.active.is_(True)).order_by(ModelChannelCredentialRow.created_at))).scalars().all()
        bindings = (await session.execute(sa.select(CapabilityBindingRow).order_by(CapabilityBindingRow.priority, CapabilityBindingRow.created_at, CapabilityBindingRow.id))).scalars().all()
    return _Rows(
        version=int(version_row.int_value) if version_row is not None else 0,
        seeded=seeded,
        channels={channel.id: channel for channel in channels},
        # 同渠道至多一条 active（部分唯一索引）；万一有多条，取最新的一条
        credentials={credential.channel_id: credential for credential in credentials},
        bindings=bindings,
    )


def _resolve_secret(channel: ModelChannelRow, credential: ModelChannelCredentialRow | None) -> tuple[str | None, str | None]:
    """→ (密钥值, 解析不出来的原因)，二者恰有其一。**返回的密钥值不得进日志 / 提醒 / 审计。**"""
    if credential is None:
        return None, "渠道没有启用中的凭据"
    if credential.source == "env":
        value = sec.resolve_env_secret(credential.env_var or "")
        return (value, None) if value else (None, f"环境变量 {credential.env_var} 未设置")
    try:
        return sec.decrypt_secret(credential.secret_enc or ""), None
    except Exception:
        return None, "加密凭据无法解密（主密钥未配置或已更换）"


def _legacy_entries(config: AppConfig) -> dict[str, ModelConfig]:
    """yaml 基线里的名册条目，按注册名取（同名多次出现取第一条，与运行时取法一致）。"""
    legacy: dict[str, ModelConfig] = {}
    for model in config.models:
        legacy.setdefault(model.name, model)
    return legacy


def _binding_endpoint(params: Mapping[str, Any]) -> str | None:
    """绑定参数里的端点覆盖：两种写法都认，``base_url`` 优先。"""
    return params.get("base_url") or params.get("api_base")


def _legacy_endpoint(entry: ModelConfig | None) -> str | None:
    if entry is None:
        return None
    return next((value for value in (getattr(entry, key, None) for key in _ENDPOINT_KEYS) if value), None)


def _video_gen_section(config: AppConfig) -> dict[str, Any]:
    raw = getattr(config, "video_gen", None)
    if raw is None:
        return {}
    if hasattr(raw, "model_dump"):
        return dict(raw.model_dump())
    return dict(raw) if isinstance(raw, dict) else {}


def _build_models(rows: _Rows, config: AppConfig, warnings: list[str]) -> tuple[list[ModelConfig], dict[str, str]]:
    """启用的对话模型绑定 → 名册：系统默认强制 index 0，其余按绑定优先级。"""
    enabled = [binding for binding in rows.bindings if binding.capability == CAPABILITY_LLM and binding.enabled]
    duplicated = sorted({binding.name for binding in enabled if sum(other.name == binding.name for other in enabled) > 1})
    if duplicated:
        raise RegistryBuildError("duplicate_name", f"启用中的对话模型绑定注册名重复：{'、'.join(duplicated)}。")
    defaults = [binding for binding in enabled if binding.is_system_default]
    if enabled and len(defaults) != 1:
        raise RegistryBuildError("system_default_missing", "启用中的对话模型里必须恰好有一条系统默认（它是运行时的 models[0]）。")

    legacy = _legacy_entries(config)
    # ``models[0]`` 是隐式默认的汇合点：系统默认必须排在最前，优先于一切排序
    ordered = [*defaults, *sorted((binding for binding in enabled if not binding.is_system_default), key=lambda binding: (binding.priority, binding.id))]

    models: list[ModelConfig] = []
    skipped: dict[str, str] = {}
    for binding in ordered:
        channel = rows.channels.get(binding.channel_id)
        params = dict(binding.params_json or {})
        if channel is None or not channel.enabled:
            skipped[binding.name] = "所属渠道已停用"
            continue
        if find_combo(CAPABILITY_LLM, channel.protocol_family, channel.preset) is None:
            skipped[binding.name] = "渠道的协议族 × 预设已不支持对话模型"
            continue
        credential = rows.credentials.get(channel.id)
        secret, reason = _resolve_secret(channel, credential)
        yaml_entry = legacy.get(binding.name)
        if secret is None and credential is None and yaml_entry is not None and getattr(yaml_entry, "api_key", None):
            # seed 不复制 yaml 里的明文 key（只记 warning）：这类模型回退到 yaml 值，升级后不至于掉出可用名册。
            # 渠道**有**凭据但解析不出来（env 未设置 / 主密钥换过）是故障，不回落——那会把配错的凭据悄悄换成旧的
            secret, reason = yaml_entry.api_key, None
        if secret is None:
            skipped[binding.name] = reason or "没有可用凭据"
            continue
        # 端点：绑定参数里的覆盖 → 渠道默认端点 → yaml 条目里的端点（存量模型没在渠道上写端点时）。
        # 两种写法都要从参数里取走：留一个 ``api_base`` 在参数里，它会和补进去的 ``base_url`` 一起上 provider 构造函数
        endpoint = _binding_endpoint({key: params.pop(key, None) for key in _ENDPOINT_KEYS}) or channel.base_url or _legacy_endpoint(yaml_entry)
        data: dict[str, Any] = {**params, "name": binding.name, "model": binding.upstream_model, "api_key": secret}
        data.setdefault("use", _DEFAULT_USE)
        if endpoint:
            data["base_url"] = endpoint
        try:
            models.append(ModelConfig.model_validate(data))
        except ValidationError as exc:
            # 不把原始异常链上去：pydantic 的错误连着输入值（里面有 ``api_key``），谁用 ``exc_info`` 记一下就把密钥写进日志。
            # 「哪个字段不合法」写进消息本身——只取字段名与原因，不取输入
            detail = "；".join(f"{'.'.join(str(part) for part in error['loc'])}：{error['msg']}" for error in exc.errors())
            raise RegistryBuildError("invalid_entry", f"对话模型 {binding.name} 物化出的条目不合法（{detail}）。") from None

    for name, reason in skipped.items():
        warnings.append(f"对话模型 {name} 未进运行时名册：{reason}。")
    if defaults and defaults[0].name in skipped:
        raise RegistryBuildError("system_default_unusable", f"系统默认 {defaults[0].name} 的凭据解析不出来（{skipped[defaults[0].name]}），运行时继续用上一份名册。")

    by_name = {model.name: model for model in models}
    # ``validate_mode_defaults`` 在 overlay 路径上不会重跑（model_copy 不校验）：这里补上，与 yaml 加载同口径
    for mode, name in (config.mode_defaults or {}).items():
        model = by_name.get(name)
        if model is None:
            raise RegistryBuildError("mode_default_missing", f"mode_defaults.{mode} 指向的模型 {name!r} 不在运行时名册里（已停用，或密钥解析不出来）。")
        if mode not in model.modes:
            raise RegistryBuildError("mode_default_mode_missing", f"mode_defaults.{mode} 指向 {name!r}，但该模型不属于 {mode} 档。")

    # 其余引用点在 yaml 下也是「加载不拦、用到才报」：保持同样的口径，只提醒
    disabled = {binding.name for binding in rows.bindings if binding.capability == CAPABILITY_LLM and not binding.enabled}
    for name, refs in sorted(referenced_model_names(config).items()):
        if name in by_name:
            continue
        fields = "、".join(ref.field for ref in refs[:5])
        state = f"未进名册（{skipped[name]}）" if name in skipped else ("已停用" if name in disabled else "不在名册里")
        warnings.append(f"配置里引用了运行时名册没有的模型 {name}（{fields}）：该绑定{state}，用到时会报「找不到模型」。")

    # 存量名册里本来就有两个注册名共用一个 model：照常物化，但别名碰撞时这一组会退出计费映射，要提醒
    first_owner: dict[str, str] = {}
    for model in models:
        owner = first_owner.setdefault(model.model, model.name)
        if owner != model.name:
            warnings.append(f"对话模型 {owner} 与 {model.name} 共用同一个 provider model {model.model}：别名碰撞时这一组整体退出计费映射。")

    by_id = {binding.id: binding for binding in rows.bindings}
    fallbacks: dict[str, str] = {}
    for binding in ordered:
        target_id = binding.fallback_binding_id
        if not target_id or binding.name not in by_name:
            # 引用者自己都没进名册（上面已提醒过原因）：它的回退设置本来就无从生效，不再单独报
            continue
        # 目标行一定在库里（fallback_binding_id 是外键，删目标会 SET NULL）；按全部绑定取，停用的目标才叫得出名字
        target = by_id[target_id]
        if target.capability != CAPABILITY_LLM or not target.enabled or target.name not in by_name:
            # 目标不生效时这条回退是空配：管理页仍显示「已配回退」，必须出声，否则管理员以为切得过去
            if target.capability != CAPABILITY_LLM:
                reason = "不是对话模型绑定"
            elif not target.enabled:
                reason = "已停用"
            else:
                reason = skipped.get(target.name, "未进运行时名册")
            warnings.append(f"对话模型 {binding.name} 的回退目标 {target.name} 当前不可用（{reason}），该回退未生效。")
            continue
        if not fallback_uses_are_compatible(by_name[binding.name].use, by_name[target.name].use):
            warnings.append(f"对话模型 {binding.name} 的回退目标 {target.name} 与它的工具调用形态不同，带工具调用时切不过去：这条回退未启用。")
            continue
        fallbacks[binding.name] = target.name
    return models, fallbacks


def _build_video_gen(rows: _Rows, config: AppConfig, warnings: list[str]) -> dict[str, Any]:
    """启用的生图 / 生视频绑定 → ``VideoGenConfig`` 上要覆盖的字段。

    没有启用绑定的槽位沿用 yaml（``VideoGenConfig`` 一个网关只有一组 key / 端点：两条绑定写出不同的值时后到的
    跳过并提醒，不猜谁对）。``video_gen`` 没启用时不产出任何覆盖——没有 provider registry 可折。
    """
    if not _video_gen_section(config).get("enabled"):
        return {}
    overrides: dict[str, Any] = {}
    writers: dict[str, str] = {}
    media = sorted(
        (binding for binding in rows.bindings if binding.capability in _MEDIA_ORDER and binding.enabled),
        key=lambda binding: (_MEDIA_ORDER[binding.capability], binding.priority, binding.id),
    )
    for binding in media:
        channel = rows.channels.get(binding.channel_id)
        params = binding.params_json or {}
        slot = params.get("provider")
        fields = SLOT_FIELDS.get(slot) if isinstance(slot, str) else None
        if channel is None or not channel.enabled or fields is None:
            warnings.append(f"生图 / 生视频绑定 {binding.name} 未生效：所属渠道已停用，或 provider 槽位 {slot!r} 没有登记。")
            continue
        secret, reason = _resolve_secret(channel, rows.credentials.get(channel.id))
        if secret is None:
            warnings.append(f"生图 / 生视频绑定 {binding.name} 未生效：{reason}。")
            continue
        writes: dict[str, Any] = {fields[0]: secret}
        endpoint = _binding_endpoint(params) or channel.base_url
        if fields[1] and endpoint:
            writes[fields[1]] = endpoint
        if fields[2]:
            writes[fields[2]] = binding.upstream_model
        conflicts = sorted(key for key, value in writes.items() if key in overrides and overrides[key] != value)
        if conflicts:
            owner = writers[conflicts[0]]
            warnings.append(f"生图 / 生视频绑定 {binding.name} 未生效：{', '.join(conflicts)} 已由绑定 {owner} 写成另一个值（一个网关在 video_gen 里只有一组 key / 端点）。")
            continue
        for key, value in writes.items():
            if key not in writers:
                overrides[key] = value
                writers[key] = binding.name
        hardcoded = _HARDCODED_MODELS.get(slot)
        if hardcoded and binding.upstream_model != hardcoded:
            warnings.append(f"生图绑定 {binding.name}：槽位 {slot} 的模型 id 由 provider 写死为 {hardcoded}，绑定的 upstream_model {binding.upstream_model} 不生效。")
    return overrides


def _build_capabilities(rows: _Rows, warnings: list[str]) -> dict[str, tuple[DispatchTarget, ...]]:
    """启用的工具类绑定 → 按能力分组、组内按优先级排好的分发目标。"""
    out: dict[str, list[DispatchTarget]] = {}
    #: 音色 id → (先占住它的绑定 id, 显示名)。按 id 判重：显示名在库里不唯一，两条同名绑定会以为是自己而双双放行
    taken_voices: dict[str, tuple[str, str]] = {}
    ordered = sorted((binding for binding in rows.bindings if binding.capability in DISPATCH_CAPABILITIES and binding.enabled), key=lambda binding: (binding.capability, binding.priority, binding.id))
    for binding in ordered:
        label = _DISPATCH_LABELS[binding.capability]
        channel = rows.channels.get(binding.channel_id)
        if channel is None or not channel.enabled:
            warnings.append(f"{label} {binding.name} 未生效：所属渠道已停用。")
            continue
        if find_combo(binding.capability, channel.protocol_family, channel.preset) is None:
            warnings.append(f"{label} {binding.name} 未生效：渠道的协议族 × 预设已不支持这个能力。")
            continue
        adapter = adapters.lookup(channel.protocol_family, channel.preset)
        if adapter is None:
            warnings.append(f"{label} {binding.name} 未生效：协议族 {channel.protocol_family} × 预设 {channel.preset} 的调用尚未接入。")
            continue
        secret, reason = _resolve_secret(channel, rows.credentials.get(channel.id))
        if secret is None and adapter.credential_required:
            warnings.append(f"{label} {binding.name} 未生效：{reason}。")
            continue
        params = dict(binding.params_json or {})
        voice_id = None
        if binding.capability == CAPABILITY_TTS:
            voice_id = channel_voice_id(voice_namespace(channel.preset, channel.id), binding.upstream_model)
            owner = taken_voices.setdefault(voice_id, (binding.id, binding.name))
            if owner[0] != binding.id:
                warnings.append(f"{label} {binding.name} 未生效：音色 id {voice_id} 已被绑定 {owner[1]}（id {owner[0]}）使用。")
                continue
        endpoint = _binding_endpoint(params) or channel.base_url
        # 两种写法都要从参数里取走（与 ``_build_models`` 同一个口径）：留着就是与 ``target.base_url`` 并存的双份配置源
        for key in _ENDPOINT_KEYS:
            params.pop(key, None)
        pricing_provider = resolve_pricing_provider(params, binding.capability, channel.protocol_family, channel.preset)
        out.setdefault(binding.capability, []).append(
            DispatchTarget(
                binding_id=binding.id,
                name=binding.name,
                capability=binding.capability,
                channel_id=channel.id,
                channel_name=channel.name,
                protocol_family=channel.protocol_family,
                preset=channel.preset,
                base_url=endpoint,
                api_key=secret,
                upstream_model=binding.upstream_model,
                params=params,
                visible_to_users=bool(binding.visible_to_users),
                pricing_provider=pricing_provider,
                voice_id=voice_id,
            )
        )
    return {capability: tuple(targets) for capability, targets in out.items()}


def apply_video_gen(video_gen: VideoGenConfig, overrides: Mapping[str, Any]) -> VideoGenConfig:
    """把物化出的生图 / 生视频字段叠到 yaml 的 ``video_gen`` 段上（lifespan 构建 provider registry 之前调用一次）。"""
    return video_gen.model_copy(update=dict(overrides)) if overrides else video_gen


async def build_registry_snapshot(session_factory: async_sessionmaker[AsyncSession], config: AppConfig) -> RegistrySnapshot:
    """读库并物化一份完整快照；任何一处不成立都整体拒绝（抛 :class:`RegistryBuildError`）。

    ``config`` 是 yaml 基线（未叠 overlay 的 ``AppConfig``）。
    """
    rows = await _load_rows(session_factory)
    if not rows.seeded:
        raise RegistryBuildError("not_seeded", "库里的模型名册还没有首次导入（config.yaml seed 未完成），运行时继续用 yaml 基线。")
    warnings: list[str] = []
    models, fallbacks = _build_models(rows, config, warnings)
    video_gen = _build_video_gen(rows, config, warnings)
    capabilities = _build_capabilities(rows, warnings)
    return RegistrySnapshot(
        version=rows.version,
        models=tuple(models),
        fallbacks=fallbacks,
        video_gen=video_gen,
        warnings=tuple(warnings),
        capabilities=capabilities,
    )


__all__ = ["DISPATCH_CAPABILITIES", "SLOT_FIELDS", "DispatchTarget", "RegistryBuildError", "RegistrySnapshot", "apply_video_gen", "build_registry_snapshot", "channel_voice_id", "resolve_pricing_provider", "voice_namespace"]
