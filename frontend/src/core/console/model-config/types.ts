/**
 * 模型配置（model-config）的 API 类型：模型渠道 / 凭据 / 能力绑定 / 表单 schema / 审计 / 探针。
 *
 * 形状与后端 `backend/app/gateway/routers/admin_model_config.py` 的响应一一对应。
 * 约定：任何读视图都**不含** `secret_enc`——密钥字段只以 `secret_last4` 的形态出现。
 */

export type ModelConfigCapability =
  | "llm"
  | "image"
  | "video"
  | "tts"
  | "asr"
  | "ocr"
  | "search"
  | "fetch";

/** 探针档位：connect = 连通 / 鉴权（不出钱）；generate = 最小一次真实调用。 */
export type ModelConfigProbeTier = "connect" | "generate";

/** 运行时名册来源三态：db / yaml（部署方显式回滚）/ yaml-degraded（库快照构建失败）。 */
export type ModelConfigRegistrySource = "db" | "yaml" | "yaml-degraded";

export type ModelConfigProbeStatus = "unverified" | "pass" | "fail";

export interface ModelConfigCredential {
  id: string;
  label: string;
  source: "env" | "encrypted";
  env_var: string | null;
  /** 掩码后的末四位；env 引用且宿主未设置时为 null。 */
  secret_last4: string | null;
  active: boolean;
  version: number;
  created_at: string | null;
  updated_at: string | null;
  updated_by: string;
}

export interface ModelConfigChannel {
  id: string;
  name: string;
  protocol_family: string;
  base_url: string | null;
  auth_style: string;
  preset: string | null;
  enabled: boolean;
  extra_json: Record<string, unknown>;
  sort_order: number;
  version: number;
  created_at: string | null;
  updated_at: string | null;
  created_by: string;
  updated_by: string;
  credentials: ModelConfigCredential[];
}

export interface ModelConfigBinding {
  id: string;
  channel_id: string;
  channel_name: string | null;
  channel_enabled: boolean | null;
  protocol_family: string | null;
  preset: string | null;
  capability: ModelConfigCapability;
  /** LLM 上是名册注册名（会被 mode_defaults 等引用）；其余能力上是显示名。 */
  name: string;
  /** 上游模型 / 音色 id。 */
  upstream_model: string;
  params: Record<string, unknown>;
  priority: number;
  enabled: boolean;
  visible_to_users: boolean;
  is_system_default: boolean;
  fallback_binding_id: string | null;
  probe_status: ModelConfigProbeStatus;
  probe_at: string | null;
  last_probe_error: string | null;
  version: number;
  created_at: string | null;
  updated_at: string | null;
  updated_by: string;
  /** 生图 / 生视频沿用启动快照：保存后标「待重启」。 */
  restart_required: boolean;
  /** model_pricing / media_pricing 都查不到价：成本报表会标黄。 */
  unpriced: boolean;
}

export interface ModelConfigJsonSchema {
  type?: string;
  properties?: Record<string, ModelConfigJsonSchema>;
  required?: string[];
  /** LLM 的参数模型允许自由扩展（高级参数区）。 */
  additionalProperties?: boolean | ModelConfigJsonSchema;
  [key: string]: unknown;
}

export interface ModelConfigCombo {
  capability: ModelConfigCapability;
  protocol_family: string;
  /** null = 任意预设。 */
  preset: string | null;
  label: string;
  notes: string[];
  restart_required: boolean;
  params_schema: ModelConfigJsonSchema;
  declared_fields: string[];
  /** 上游模型一栏只是显示名（不发给上游）：向导据此不渲染「上游模型 id」输入。 */
  model_is_label: boolean;
  /** 没有计费：行级「测试」不弹费用确认。 */
  unmetered: boolean;
}

/** 生图 / 生视频的 provider 槽位说明（后端只读静态表）。 */
export interface ModelConfigProviderSlot {
  id: string;
  label: string;
  /** 密钥来源厂商：向导按它分组，并按渠道预设置灰不符的槽位。 */
  vendor: string;
  /** 这把密钥在启动快照里写进哪个字段。 */
  credential_field: string;
  /** false = 槽位不用渠道端点（走官方端点）。 */
  uses_endpoint: boolean;
  /** 模型 id 能不能改：false 且 fixed_model 为空 = 槽位不使用模型 id。 */
  model_editable: boolean;
  fixed_model: string | null;
  default_model: string | null;
}

/** `GET /model-channels/{id}/models` 的响应：上游声明的模型 id（去重、排序、截断到 500）。 */
export interface ModelConfigChannelModels {
  models: string[];
  endpoint: string;
  duration_ms: number;
  truncated: boolean;
}

export interface ModelConfigForms {
  capabilities: Array<{
    name: ModelConfigCapability;
    label: string;
    hot: boolean;
    media_type: string | null;
    allows_system_default: boolean;
    notes: string[];
  }>;
  protocol_families: Array<{
    name: string;
    label: string;
    notes: string[];
    capabilities: string[];
    /** 没有任何已登记组合的协议族不可建（adapter 随批次接入）。 */
    available: boolean;
    /** 该协议族下可选的预设（后端按已登记组合算好）。 */
    presets: string[];
    /** 「不限预设」是否合法：取决于有没有任意预设的组合。 */
    any_preset: boolean;
  }>;
  presets: Array<{
    name: string;
    label: string;
    default_base_url: string | null;
    auth_style: string;
    suggested_env_var: string | null;
    suggested_use: string | null;
    /** 这个预设能挂在哪些协议族上。 */
    families: string[];
  }>;
  combos: ModelConfigCombo[];
  auth_styles: string[];
  probe_statuses: string[];
  credential_sources: string[];
  skill_export_env_names: string[];
  /** 能在渠道行上直接「探活」的协议族（渠道级只有连通档）；不在列表里的渠道不渲染按钮。 */
  channel_probe_families: string[];
  /** 登记了探针的全部协议族（含只有「真实调用」一档的）：绑定行「测试」按钮的渲染依据。 */
  probe_families: string[];
  /** 生图 / 生视频的 provider 槽位。 */
  provider_slots: {
    image: ModelConfigProviderSlot[];
    video: ModelConfigProviderSlot[];
  };
  master_key_configured: boolean;
}

export interface ModelConfigRegistry {
  registry_version: number;
  seeded: boolean;
  seed: {
    at?: string;
    actor?: string;
    models?: number;
    channels?: number;
    warnings?: string[];
  } | null;
  counts: { channels: number; credentials: number; bindings: number };
  unpriced_bindings: ModelConfigBinding[];
  registry_source: ModelConfigRegistrySource;
  /** 最近一次名册构建失败的原因与机器码；没有失败过为 null。 */
  registry_error: string | null;
  registry_error_code: string | null;
  /** 生图 / 生视频的改动与进程启动时不一致：沿用启动快照，重启网关才生效。 */
  media_restart_pending: boolean;
  /** 物化名册时跳过了什么（解析不出密钥的绑定、悬空的引用…；不含密钥值）。 */
  materialize_warnings: string[];
  probe_limits: { cooldown_seconds: number; daily_limit: number };
}

export interface ModelConfigAuditRow {
  id: string;
  created_at: string | null;
  actor: string;
  action: string;
  object_type: string;
  object_id: string;
  channel_id: string | null;
  capability: string | null;
  endpoint: string | null;
  http_status: number | null;
  duration_ms: number | null;
  estimated_cost: number | null;
  /** `{field: [before, after]}`；密钥字段只有掩码 + 末四位。 */
  changes: Record<string, [unknown, unknown]> | null;
  detail: string | null;
}

export interface ModelConfigProbeResult {
  binding_id: string | null;
  channel_id: string;
  capability: ModelConfigCapability | null;
  tier: ModelConfigProbeTier;
  ok: boolean;
  probe_status: ModelConfigProbeStatus;
  http_status: number | null;
  duration_ms: number | null;
  estimated_cost: number | null;
  /** 估出 `estimated_cost` 所用的价目币种（跟着价目行走）；没估出花费为 null。 */
  estimated_cost_currency: string | null;
  error: string | null;
  audit: ModelConfigAuditRow;
}

// ── 请求体 ──────────────────────────────────────────────────────────────────

export interface ModelChannelCreateBody {
  name: string;
  protocol_family: string;
  base_url?: string | null;
  auth_style?: string;
  preset?: string | null;
  enabled?: boolean;
  extra_json?: Record<string, unknown> | null;
  sort_order?: number;
}

/** `undefined` = 不改；显式 `null` = 清空。 */
export interface ModelChannelPatchBody {
  version: number;
  confirm_fallback?: boolean;
  name?: string | null;
  protocol_family?: string | null;
  base_url?: string | null;
  auth_style?: string | null;
  preset?: string | null;
  enabled?: boolean | null;
  extra_json?: Record<string, unknown> | null;
  sort_order?: number | null;
}

export interface ModelCredentialCreateBody {
  source: "env" | "encrypted";
  env_var?: string | null;
  secret?: string | null;
  label?: string;
  activate?: boolean;
}

export interface ModelCredentialPatchBody {
  version: number;
  label?: string | null;
  active?: boolean | null;
}

export interface CapabilityBindingCreateBody {
  channel_id: string;
  capability: ModelConfigCapability;
  name: string;
  upstream_model: string;
  params?: Record<string, unknown> | null;
  priority?: number | null;
  enabled?: boolean;
  visible_to_users?: boolean;
  is_system_default?: boolean;
  fallback_binding_id?: string | null;
}

export interface CapabilityBindingPatchBody {
  version: number;
  confirm_fallback?: boolean;
  name?: string | null;
  upstream_model?: string | null;
  params?: Record<string, unknown> | null;
  enabled?: boolean | null;
  visible_to_users?: boolean | null;
  is_system_default?: boolean | null;
  fallback_binding_id?: string | null;
}
