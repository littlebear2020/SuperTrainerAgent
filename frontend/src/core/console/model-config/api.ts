/**
 * 模型配置的数据访问（管理员专用）。
 *
 * 全部请求走 `core/api/fetcher` 的包装：GET 带 `credentials: "include"`，
 * POST / PATCH / DELETE 由包装自动注入 `X-CSRF-Token`（网关的 CSRFMiddleware 是双提交 Cookie）。
 * 没有任何调用点用裸 `fetch`。
 *
 * 错误契约：业务拒绝的 `detail` 是 `{code, message, details}`，这里拆成
 * `ModelConfigApiError` 的 `code` / `details`，面板据此分支（如 409 `version_conflict` →
 * 刷新数据；422 `probe_unsupported` → 跳过探活直接启用）。
 */

import { fetch } from "@/core/api/fetcher";
import { formatFastApiErrorDetail } from "@/core/api/read-fastapi-error";

import type {
  CapabilityBindingCreateBody,
  CapabilityBindingPatchBody,
  ModelConfigAuditRow,
  ModelConfigBinding,
  ModelConfigCapability,
  ModelConfigChannel,
  ModelConfigChannelModels,
  ModelConfigCredential,
  ModelConfigForms,
  ModelConfigProbeResult,
  ModelConfigProbeTier,
  ModelConfigRegistry,
  ModelChannelCreateBody,
  ModelChannelPatchBody,
  ModelCredentialCreateBody,
  ModelCredentialPatchBody,
} from "./types";

/** 非 2xx 响应；`code` 是网关给出的机器可读拒绝码（校验类 422 没有 code）。 */
export class ModelConfigApiError extends Error {
  readonly status: number;
  readonly code: string | null;
  readonly details: unknown;

  constructor(
    status: number,
    message: string,
    code: string | null = null,
    details: unknown = null,
  ) {
    super(message);
    this.name = "ModelConfigApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

const BASE = "/api/admin";

/** 路径里的 id 一律编码：id 里带 `/` 或 `?` 时不能改写路由。 */
const enc = encodeURIComponent;

async function toError(res: Response): Promise<ModelConfigApiError> {
  const body = (await res.json().catch(() => null)) as {
    detail?: unknown;
  } | null;
  const detail = body?.detail;
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const record = detail as {
      code?: unknown;
      message?: unknown;
      details?: unknown;
    };
    if (typeof record.message === "string") {
      return new ModelConfigApiError(
        res.status,
        record.message,
        typeof record.code === "string" ? record.code : null,
        record.details,
      );
    }
  }
  // FastAPI 校验错误（[{type, loc, msg}]，已脱敏）或纯字符串 detail
  // 状态短语可能为空（undici 的 Response 不带 statusText），此时只报状态码
  const fallback =
    formatFastApiErrorDetail(detail) ??
    (res.statusText
      ? `${res.statusText} (HTTP ${res.status})`
      : `HTTP ${res.status}`);
  return new ModelConfigApiError(res.status, fallback);
}

async function getJson<T>(
  path: string,
  params?: Record<string, string | undefined>,
): Promise<T> {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params ?? {})) {
    if (value !== undefined && value !== "") query.set(key, value);
  }
  const suffix = query.toString();
  const res = await fetch(`${path}${suffix ? `?${suffix}` : ""}`);
  if (!res.ok) throw await toError(res);
  return (await res.json()) as T;
}

/** 返回 JSON 的写请求（业务对象视图）。 */
async function send<T>(
  method: "POST" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
): Promise<T> {
  const res = await fetch(path, {
    method,
    headers:
      body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) throw await toError(res);
  return (await res.json()) as T;
}

/** 没有响应体的写请求（204）。 */
async function sendNoContent(
  method: "POST" | "PATCH" | "DELETE",
  path: string,
): Promise<void> {
  const res = await fetch(path, { method });
  if (!res.ok) throw await toError(res);
}

// ── 元信息 ──────────────────────────────────────────────────────────────────

export function fetchModelConfigForms(): Promise<ModelConfigForms> {
  return getJson<ModelConfigForms>(`${BASE}/model-config/forms`);
}

export function fetchModelConfigRegistry(): Promise<ModelConfigRegistry> {
  return getJson<ModelConfigRegistry>(`${BASE}/model-config/registry`);
}

export function fetchModelConfigAudit(params?: {
  limit?: number;
  offset?: number;
  channelId?: string;
}): Promise<{
  items: ModelConfigAuditRow[];
  limit: number;
  offset: number;
  total: number;
}> {
  return getJson(`${BASE}/model-config/audit`, {
    limit: params?.limit !== undefined ? String(params.limit) : undefined,
    offset: params?.offset !== undefined ? String(params.offset) : undefined,
    channel_id: params?.channelId,
  });
}

// ── 模型渠道 ────────────────────────────────────────────────────────────────

export async function fetchModelChannels(): Promise<{
  channels: ModelConfigChannel[];
  registry_version: number;
}> {
  return getJson(`${BASE}/model-channels`);
}

export function createModelChannel(
  body: ModelChannelCreateBody,
): Promise<ModelConfigChannel> {
  return send("POST", `${BASE}/model-channels`, body);
}

export function patchModelChannel(
  channelId: string,
  body: ModelChannelPatchBody,
): Promise<ModelConfigChannel> {
  return send("PATCH", `${BASE}/model-channels/${enc(channelId)}`, body);
}

/** DELETE 即停用（不提供硬删）；同样受乐观锁约束。 */
export function disableModelChannel(
  channelId: string,
  version: number,
  confirmFallback = false,
): Promise<ModelConfigChannel> {
  const query = new URLSearchParams({
    version: String(version),
    confirm_fallback: String(confirmFallback),
  });
  return send(
    "DELETE",
    `${BASE}/model-channels/${enc(channelId)}?${query.toString()}`,
  );
}

export function addModelChannelCredential(
  channelId: string,
  body: ModelCredentialCreateBody,
): Promise<ModelConfigCredential> {
  return send(
    "POST",
    `${BASE}/model-channels/${enc(channelId)}/credentials`,
    body,
  );
}

export function patchModelChannelCredential(
  channelId: string,
  credentialId: string,
  body: ModelCredentialPatchBody,
): Promise<ModelConfigCredential> {
  return send(
    "PATCH",
    `${BASE}/model-channels/${enc(channelId)}/credentials/${enc(credentialId)}`,
    body,
  );
}

/** 删除是硬删且密钥不回显：同样受乐观锁约束，带读取时的 `version`。 */
export function deleteModelChannelCredential(
  channelId: string,
  credentialId: string,
  version: number,
): Promise<void> {
  return sendNoContent(
    "DELETE",
    `${BASE}/model-channels/${enc(channelId)}/credentials/${enc(credentialId)}?version=${version}`,
  );
}

export function probeModelChannel(
  channelId: string,
): Promise<ModelConfigProbeResult> {
  return send("POST", `${BASE}/model-channels/${enc(channelId)}/probe`);
}

/**
 * 渠道的上游模型列表（只读）：用渠道自己的凭据拉 `GET {base}/models`。
 *
 * 不占探活冷却 / 日额度、不写审计；只对 `openai_chat` 开放，其余协议族回 422
 * `models_list_unsupported`，上游失败回 502 `models_list_failed`。
 */
export function fetchChannelModels(
  channelId: string,
): Promise<ModelConfigChannelModels> {
  return getJson<ModelConfigChannelModels>(
    `${BASE}/model-channels/${enc(channelId)}/models`,
  );
}

// ── 能力绑定 ────────────────────────────────────────────────────────────────

export async function fetchCapabilityBindings(
  capability?: ModelConfigCapability,
): Promise<{ bindings: ModelConfigBinding[]; registry_version: number }> {
  return getJson(`${BASE}/capability-bindings`, { capability });
}

export function createCapabilityBinding(
  body: CapabilityBindingCreateBody,
): Promise<ModelConfigBinding> {
  return send("POST", `${BASE}/capability-bindings`, body);
}

export function patchCapabilityBinding(
  bindingId: string,
  body: CapabilityBindingPatchBody,
): Promise<ModelConfigBinding> {
  return send("PATCH", `${BASE}/capability-bindings/${enc(bindingId)}`, body);
}

export function disableCapabilityBinding(
  bindingId: string,
  version: number,
  confirmFallback = false,
): Promise<ModelConfigBinding> {
  const query = new URLSearchParams({
    version: String(version),
    confirm_fallback: String(confirmFallback),
  });
  return send(
    "DELETE",
    `${BASE}/capability-bindings/${enc(bindingId)}?${query.toString()}`,
  );
}

/** 同能力内整体重排：`orderedIds` 必须恰好包含该能力下的全部绑定。 */
export function reorderCapabilityBindings(
  capability: ModelConfigCapability,
  orderedIds: string[],
): Promise<{ bindings: ModelConfigBinding[] }> {
  return send("POST", `${BASE}/capability-bindings/reorder`, {
    capability,
    ordered_ids: orderedIds,
  });
}

export function probeCapabilityBinding(
  bindingId: string,
  tier: ModelConfigProbeTier = "connect",
): Promise<ModelConfigProbeResult> {
  return send(
    "POST",
    `${BASE}/capability-bindings/${enc(bindingId)}/probe?tier=${tier}`,
  );
}
