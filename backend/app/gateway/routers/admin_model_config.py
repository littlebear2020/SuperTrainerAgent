"""管理员端模型配置 API：模型渠道 / 凭据 / 能力绑定的 CRUD、reorder、探针与审计（批次 1a）。

- 管理员闸门是 **router 级依赖**（``Depends(require_admin)``），不是体内 check：新加的端点自动受管，
  且在 handler 体内任何宽泛的 ``except`` 之前就拒绝。
- route class 建在 ``RedactedValidationRoute`` 之上：422 只回 ``type`` / ``loc`` / ``msg``（凭据请求体带密钥，
  默认 422 会把整个 body 回显），同时把 store 的 ``ModelConfigError`` 转成带 ``code`` 的 HTTPException。
- 响应永不出现 ``secret_enc``（store 的读视图就没有这个键）；业务拒绝的 detail 形如
  ``{"code": ..., "message": ..., "details": ...}``。
- 请求体模型 ``extra="forbid"``：未知字段直接 422，不会被静默忽略。PATCH 用 ``exclude_unset`` 区分
  「没传」与「显式传 null」：可空字段的显式 null = 清空（如 ``base_url`` / ``fallback_binding_id``），
  其余字段的显式 null 一律 422（见 ``_PatchBody``）。
- DELETE 是停用而不是硬删（计划 Q2 / Q15），同样受乐观锁约束。
"""

from __future__ import annotations

import logging
import time
from typing import Any, ClassVar

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.gateway import deps
from app.gateway._shared.redacted_validation import RedactedValidationRoute
from app.gateway.admin_auth import require_admin
from app.gateway.model_config import probe
from app.gateway.model_config.errors import InvalidInput, ModelConfigError
from app.gateway.model_config.registry_clock import registry_status
from app.gateway.model_config.schemas import OPENAI_CHAT, PROBE_STATUS_FAIL, PROBE_STATUS_PASS, form_schemas
from app.gateway.model_config.secrets import master_key_configured, redact_error
from app.gateway.model_config.store import PROBE_COOLDOWN_SECONDS, PROBE_DAILY_LIMIT, ModelConfigStore
from deerflow.config.app_config import AppConfig
from deerflow.persistence.engine import get_session_factory

logger = logging.getLogger(__name__)


class ModelConfigRoute(RedactedValidationRoute):
    """脱敏 422 之上再包一层：store 的业务拒绝 → 带 ``code`` 的 HTTPException。"""

    def get_route_handler(self):
        redacted = super().get_route_handler()

        async def handler(request: Request) -> Response:
            try:
                return await redacted(request)
            except ModelConfigError as exc:
                raise HTTPException(status_code=exc.status, detail=exc.to_detail()) from exc

        return handler


router = APIRouter(prefix="/api/admin", tags=["admin-model-config"], dependencies=[Depends(require_admin)], route_class=ModelConfigRoute)

_BOOKKEEPING = ("version", "confirm_fallback")

#: provider 槽位的凭据字段 → 厂商（密钥来源）。向导按它分组、按渠道预设置灰不符的槽位
_SLOT_VENDORS = {"ark_api_key": "ark", "qihu_api_key": "qihu", "dashscope_api_key": "dashscope"}


# ── 请求体 ──────────────────────────────────────────────────────────────────


class _PatchBody(BaseModel):
    """PATCH 请求体：``exclude_unset`` 区分「没传」与「显式传 null」，非空字段的显式 null 一律 422。

    没传 = 保持原值；可空字段（``base_url`` / ``preset`` / ``extra_json`` / ``params`` /
    ``fallback_binding_id``）的显式 null = 清空。其余字段声明成 ``X | None`` 只是为了能省略，
    收到 null 会一路落到 store：``bool(None)`` 是 False（静默停用 / 下架），``int(None)`` 直接 TypeError（500）。
    """

    model_config = ConfigDict(extra="forbid")

    #: 显式 null 必须被拒的字段；各子类覆盖
    NON_NULLABLE: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="before")
    @classmethod
    def _reject_explicit_null(cls, data: Any) -> Any:
        if isinstance(data, dict):
            bad = sorted(key for key in cls.NON_NULLABLE if key in data and data[key] is None)
            if bad:
                raise ValueError(f"这些字段不能为 null（不传即保持原值）：{'、'.join(bad)}")
        return data


class ChannelCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    protocol_family: str
    base_url: str | None = None
    auth_style: str = "bearer"
    preset: str | None = None
    enabled: bool = True
    extra_json: dict[str, Any] | None = None
    sort_order: int = 0


class ChannelPatch(_PatchBody):
    NON_NULLABLE = frozenset({"version", "confirm_fallback", "name", "protocol_family", "auth_style", "enabled", "sort_order"})

    version: int
    confirm_fallback: bool = False
    name: str | None = None
    protocol_family: str | None = None
    base_url: str | None = None
    auth_style: str | None = None
    preset: str | None = None
    enabled: bool | None = None
    extra_json: dict[str, Any] | None = None
    sort_order: int | None = None


class CredentialCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str
    env_var: str | None = None
    secret: str | None = Field(default=None, max_length=4096)
    label: str = ""
    activate: bool = True


class CredentialPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int
    label: str | None = Field(default=None, max_length=64)
    active: bool | None = None


class BindingCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel_id: str
    capability: str
    name: str = Field(min_length=1, max_length=64)
    upstream_model: str = Field(min_length=1, max_length=128)
    params: dict[str, Any] | None = None
    priority: int | None = None
    enabled: bool = True
    visible_to_users: bool = False
    is_system_default: bool = False
    fallback_binding_id: str | None = None


class BindingPatch(_PatchBody):
    """``priority`` 在这里是为了把「改优先级」引导到 ``/reorder``（store 回 ``use_reorder``），而不是落进未知字段的通用 422。"""

    NON_NULLABLE = frozenset({"version", "confirm_fallback", "priority", "name", "upstream_model", "enabled", "visible_to_users", "is_system_default"})

    version: int
    confirm_fallback: bool = False
    priority: int | None = None
    name: str | None = None
    upstream_model: str | None = None
    params: dict[str, Any] | None = None
    enabled: bool | None = None
    visible_to_users: bool | None = None
    is_system_default: bool | None = None
    fallback_binding_id: str | None = None


class ReorderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capability: str
    ordered_ids: list[str] = Field(min_length=1)


# ── 共用件 ──────────────────────────────────────────────────────────────────


def _store(request: Request) -> ModelConfigStore:
    session_factory = get_session_factory()
    if session_factory is None:
        raise HTTPException(status_code=503, detail={"code": "no_database", "message": "模型配置需要 SQL 数据库后端。"})
    user = getattr(getattr(request.state, "auth", None), "user", None)
    return ModelConfigStore(session_factory, actor=str(getattr(user, "id", "") or ""))


def _patch(body: ChannelPatch | BindingPatch) -> dict[str, Any]:
    patch = body.model_dump(exclude_unset=True)
    for key in _BOOKKEEPING:
        patch.pop(key, None)
    return patch


async def _run_probe(store: ModelConfigStore, *, channel_id: str | None, binding_id: str | None, tier: str) -> dict[str, Any]:
    """校验 → 冷却 / 日上限 → 打上游 → 落结论。被拒的请求先于冷却校验，不占冷却额度。"""
    binding = await store.get_binding(binding_id) if binding_id else None
    target_channel_id = channel_id or (binding["channel_id"] if binding else "")
    channel = await store.get_channel(target_channel_id)
    secret = await store.resolve_channel_secret(target_channel_id)
    probe.validate(channel, binding, secret, tier)
    await store.check_probe_allowed(target_channel_id)

    known = [secret.value if secret else None]
    started = time.monotonic()
    try:
        outcome = await probe.run(store.session_factory, channel=channel, binding=binding, secret=secret, tier=tier)
    except ModelConfigError:
        # 业务拒绝（输入不合法）要带 code 回给调用方，不能记成一次「探活未通过」
        raise
    except Exception as exc:  # 探针自身出错才算一次失败结论，不给管理员甩 500
        logger.exception("model-config probe crashed")
        outcome = probe.ProbeOutcome(False, None, int((time.monotonic() - started) * 1000), endpoint=channel.get("base_url"), error=f"探针执行失败：{redact_error(exc, known)}")
    row = await store.record_probe(
        channel_id=target_channel_id,
        binding_id=binding_id,
        ok=outcome.ok,
        error=outcome.error,
        endpoint=outcome.endpoint,
        http_status=outcome.http_status,
        duration_ms=outcome.duration_ms,
        estimated_cost=outcome.estimated_cost,
        secrets=known,
    )
    logger.info("model-config probe channel=%s binding=%s tier=%s ok=%s http_status=%s cost=%s", target_channel_id, binding_id, tier, outcome.ok, outcome.http_status, outcome.estimated_cost)
    return {
        "binding_id": binding_id,
        "channel_id": target_channel_id,
        "capability": binding["capability"] if binding else None,
        "tier": tier,
        "ok": outcome.ok,
        "probe_status": PROBE_STATUS_PASS if outcome.ok else PROBE_STATUS_FAIL,
        "http_status": outcome.http_status,
        "duration_ms": outcome.duration_ms,
        "estimated_cost": outcome.estimated_cost,
        "estimated_cost_currency": outcome.estimated_cost_currency,
        "error": outcome.error,
        "audit": row,
    }


# ── 元信息 ──────────────────────────────────────────────────────────────────


@router.get("/model-config/forms", summary="表单枚举与 JSON Schema")
async def get_forms() -> dict[str, Any]:
    """能力 / 协议族 / 预设 / 可建组合及其参数 JSON Schema——前端据此渲染表单，不硬编码枚举。

    ``channel_probe_families`` 是渠道行「探活」按钮的渲染依据：不在里面的协议族渠道级探活必然 422。
    ``probe_families`` 是绑定行「测试」按钮的渲染依据（登记了探针的全部协议族，含只有真实调用一档的）。
    ``provider_slots`` 是生图 / 生视频槽位选择器的数据源：厂商分组、密钥写进哪个字段、模型能不能改。
    """
    return {
        **form_schemas(),
        "channel_probe_families": probe.channel_probe_families(),
        "probe_families": probe.probe_families(),
        "provider_slots": _provider_slots(),
        "master_key_configured": master_key_configured(),
    }


def _provider_slots() -> dict[str, list[dict[str, Any]]]:
    """生图 / 生视频的 provider 槽位说明（只读静态表，不构造 provider）。

    在这里组装而不是 ``schemas``：顶层 import ``materialize`` 会与它 import ``schemas`` 绕成环。
    """
    from app.gateway.model_config import materialize, schemas
    from app.gateway.video_gen.config import VideoGenConfig
    from app.gateway.video_gen.providers.registry import _IMAGE_PROVIDER_LABELS, _VIDEO_PROVIDER_LABELS

    out: dict[str, list[dict[str, Any]]] = {}
    for capability, ids, labels in (("image", schemas.IMAGE_PROVIDER_SLOTS, _IMAGE_PROVIDER_LABELS), ("video", schemas.VIDEO_PROVIDER_SLOTS, _VIDEO_PROVIDER_LABELS)):
        items: list[dict[str, Any]] = []
        for slot in ids:
            credential, endpoint, model = materialize.SLOT_FIELDS[slot]
            fixed = materialize._HARDCODED_MODELS.get(slot)
            editable = model is not None and fixed is None
            items.append(
                {
                    "id": slot,
                    "label": labels[slot],
                    "vendor": _SLOT_VENDORS[credential],
                    "credential_field": credential,
                    # 端点字段不存在 = 这个槽位不用渠道端点（通义万相走官方端点）
                    "uses_endpoint": endpoint is not None,
                    "model_editable": editable,
                    "fixed_model": fixed,
                    # 只读字段默认值、不实例化 VideoGenConfig
                    "default_model": VideoGenConfig.model_fields[model].default if editable else None,
                }
            )
        out[capability] = items
    return out


@router.get("/model-config/registry", summary="名册状态")
async def get_registry(request: Request) -> dict[str, Any]:
    store = _store(request)
    summary = await store.registry_summary()
    # registry_status 带来源三态、最近一次构建失败的原因、待重启与物化提醒
    return {**summary, **registry_status(), "probe_limits": {"cooldown_seconds": PROBE_COOLDOWN_SECONDS, "daily_limit": PROBE_DAILY_LIMIT}}


@router.get("/model-config/audit", summary="审计流水")
async def list_audit(
    request: Request,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    object_id: str | None = None,
    channel_id: str | None = None,
) -> dict[str, Any]:
    store = _store(request)
    items = await store.list_audit(limit=limit, offset=offset, object_id=object_id, channel_id=channel_id)
    return {"items": items, "limit": limit, "offset": offset, "total": await store.count_audit(object_id=object_id, channel_id=channel_id)}


# ── 模型渠道 ────────────────────────────────────────────────────────────────


@router.get("/model-channels", summary="模型渠道列表")
async def list_channels(request: Request) -> dict[str, Any]:
    store = _store(request)
    return {"channels": await store.list_channels(), "registry_version": await store.registry_version()}


@router.post("/model-channels", status_code=201, summary="新建模型渠道")
async def create_channel(request: Request, body: ChannelCreate) -> dict[str, Any]:
    store = _store(request)
    return await store.create_channel(**body.model_dump())


@router.get("/model-channels/{channel_id}", summary="模型渠道详情")
async def get_channel(request: Request, channel_id: str) -> dict[str, Any]:
    return await _store(request).get_channel(channel_id)


@router.patch("/model-channels/{channel_id}", summary="修改模型渠道")
async def update_channel(request: Request, channel_id: str, body: ChannelPatch, config: AppConfig = Depends(deps.get_config)) -> dict[str, Any]:
    store = _store(request)
    return await store.update_channel(channel_id, version=body.version, patch=_patch(body), config=config, confirm_fallback=body.confirm_fallback)


@router.delete("/model-channels/{channel_id}", summary="停用模型渠道")
async def disable_channel(
    request: Request,
    channel_id: str,
    version: int = Query(..., description="读取时的 version（乐观锁）"),
    confirm_fallback: bool = Query(False, description="确认停用并清掉指向其下绑定的回退设置"),
    config: AppConfig = Depends(deps.get_config),
) -> dict[str, Any]:
    store = _store(request)
    return await store.update_channel(channel_id, version=version, patch={"enabled": False}, config=config, confirm_fallback=confirm_fallback)


@router.post("/model-channels/{channel_id}/credentials", status_code=201, summary="新增渠道凭据")
async def add_credential(request: Request, channel_id: str, body: CredentialCreate) -> dict[str, Any]:
    store = _store(request)
    return await store.add_credential(channel_id, **body.model_dump())


@router.patch("/model-channels/{channel_id}/credentials/{credential_id}", summary="修改凭据（备注 / 启停）")
async def update_credential(request: Request, channel_id: str, credential_id: str, body: CredentialPatch) -> dict[str, Any]:
    return await _store(request).update_credential(channel_id, credential_id, version=body.version, label=body.label, active=body.active)


@router.delete("/model-channels/{channel_id}/credentials/{credential_id}", status_code=204, summary="删除凭据")
async def delete_credential(
    request: Request,
    channel_id: str,
    credential_id: str,
    version: int = Query(..., description="读取时的 version（乐观锁）"),
) -> Response:
    await _store(request).delete_credential(channel_id, credential_id, version=version)
    return Response(status_code=204)


@router.post("/model-channels/{channel_id}/probe", summary="渠道探针（连通 / 鉴权）")
async def probe_channel(request: Request, channel_id: str) -> dict[str, Any]:
    return await _run_probe(_store(request), channel_id=channel_id, binding_id=None, tier=probe.TIER_CONNECT)


@router.get("/model-channels/{channel_id}/models", summary="渠道的上游模型列表（只读）")
async def list_channel_models(request: Request, channel_id: str) -> dict[str, Any]:
    """用渠道自己的凭据拉 ``GET {base}/models``，给「添加模型」向导勾选模型 id。

    只对 ``openai_chat`` 开放；不占探活冷却 / 日额度、不写审计（见 ``probe.list_models``）。
    """
    store = _store(request)
    channel = await store.get_channel(channel_id)
    if channel.get("protocol_family") != OPENAI_CHAT:
        raise InvalidInput("models_list_unsupported", "该接入方式没有模型列表接口，请手动填写模型 id。")
    secret = await store.resolve_channel_secret(channel_id)
    probe.validate(channel, None, secret, probe.TIER_CONNECT)
    listed = await probe.list_models(channel, secret)
    logger.info("model-config models list channel=%s count=%s truncated=%s", channel_id, len(listed.models), listed.truncated)
    return {"models": list(listed.models), "endpoint": listed.endpoint, "duration_ms": listed.duration_ms, "truncated": listed.truncated}


# ── 能力绑定 ────────────────────────────────────────────────────────────────


@router.get("/capability-bindings", summary="能力绑定列表")
async def list_bindings(request: Request, capability: str | None = Query(None, description="按能力过滤")) -> dict[str, Any]:
    store = _store(request)
    return {"bindings": await store.list_bindings(capability), "registry_version": await store.registry_version()}


@router.post("/capability-bindings/reorder", summary="同能力内整体重排")
async def reorder_bindings(request: Request, body: ReorderRequest) -> dict[str, Any]:
    store = _store(request)
    return {"bindings": await store.reorder(body.capability, body.ordered_ids)}


@router.post("/capability-bindings", status_code=201, summary="新建能力绑定")
async def create_binding(request: Request, body: BindingCreate) -> dict[str, Any]:
    store = _store(request)
    return await store.create_binding(**body.model_dump())


@router.get("/capability-bindings/{binding_id}", summary="能力绑定详情")
async def get_binding(request: Request, binding_id: str) -> dict[str, Any]:
    return await _store(request).get_binding(binding_id)


@router.patch("/capability-bindings/{binding_id}", summary="修改能力绑定")
async def update_binding(request: Request, binding_id: str, body: BindingPatch, config: AppConfig = Depends(deps.get_config)) -> dict[str, Any]:
    store = _store(request)
    return await store.update_binding(binding_id, version=body.version, patch=_patch(body), config=config, confirm_fallback=body.confirm_fallback)


@router.delete("/capability-bindings/{binding_id}", summary="停用能力绑定")
async def disable_binding(
    request: Request,
    binding_id: str,
    version: int = Query(..., description="读取时的 version（乐观锁）"),
    confirm_fallback: bool = Query(False, description="确认停用并清掉指向本绑定的回退设置"),
    config: AppConfig = Depends(deps.get_config),
) -> dict[str, Any]:
    store = _store(request)
    return await store.update_binding(binding_id, version=version, patch={"enabled": False}, config=config, confirm_fallback=confirm_fallback)


@router.post("/capability-bindings/{binding_id}/probe", summary="绑定探针")
async def probe_binding(request: Request, binding_id: str, tier: str = Query(probe.TIER_CONNECT, description="connect = 连通 / 鉴权（不出钱）；generate = 最小一次真实调用")) -> dict[str, Any]:
    return await _run_probe(_store(request), channel_id=None, binding_id=binding_id, tier=tier)
