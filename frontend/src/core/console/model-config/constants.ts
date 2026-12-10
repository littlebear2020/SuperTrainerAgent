import type { ModelConfigForms } from "./types";

/**
 * `GET /model-config/forms` 的兜底形状：网关回残缺 / 异常形状（少字段、回 `{}`）时，读
 * `forms.capabilities` 之类不会炸。`useModelConfigForms` 已在 hook 层与响应合并，各面板
 * 不必各自再写一遍防御合并。
 */
export const EMPTY_FORMS: ModelConfigForms = {
  capabilities: [],
  protocol_families: [],
  presets: [],
  combos: [],
  auth_styles: [],
  probe_statuses: [],
  credential_sources: [],
  skill_export_env_names: [],
  channel_probe_families: [],
  probe_families: [],
  provider_slots: { image: [], video: [] },
  master_key_configured: false,
};
