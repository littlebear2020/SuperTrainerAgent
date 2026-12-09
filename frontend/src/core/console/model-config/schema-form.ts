/**
 * Schema 驱动表单的纯逻辑：把后端导出的参数 JSON Schema 拆成可渲染的字段清单，
 * 并把表单值收敛成请求体里的 `params`。
 *
 * 不依赖 React，便于单测。对应的 UI 在
 * `components/workspace/console/console-model-config-form.tsx`。
 */

import type {
  ModelConfigBinding,
  ModelConfigCapability,
  ModelConfigChannel,
  ModelConfigCombo,
  ModelConfigForms,
  ModelConfigJsonSchema,
} from "./types";

export type FieldKind =
  | "boolean"
  | "enum"
  | "multi-enum"
  | "number"
  | "json"
  | "text";

export interface SchemaField {
  name: string;
  kind: FieldKind;
  description: string | null;
  required: boolean;
  /** enum / multi-enum 的候选值。 */
  options: string[] | null;
  minimum: number | null;
  maximum: number | null;
  /** schema 里声明的默认值；没有 `default` 时为 undefined。 */
  defaultValue: unknown;
}

/**
 * 后端 `secrets._SECRET_SEGMENTS` / `_SECRET_LAST_SEGMENTS` 与切段规则的镜像：段集合、分段规则（下划线、连字符、
 * 驼峰边界）都必须一致，改一处要同步另一处。
 * 前端比后端严，管理员会遇到「表单不让填、后端其实收」；比后端松，则提交后才被 422 拒绝。
 */
const SECRET_SEGMENTS = new Set([
  "key",
  "apikey",
  "secret",
  "password",
  "passwd",
  "credential",
  "credentials",
  "authorization",
  "bearer",
]);
/**
 * 只在作为整键或最后一段时才是密钥的段：`token`（`token_budget` / `max_tokens` 这类预算、计数参数不是）
 * 与 `auth`（`auth_header_name` 是鉴权头名，不是密钥）。
 */
const SECRET_LAST_SEGMENTS = new Set(["token", "auth"]);
/**
 * 后端 `secrets._NON_SECRET_KEYS` 的镜像：OAuth 端点 URL（授权页地址 / 令牌端点地址）是普通配置，
 * 不是凭据。按切段归一化后的整键比对，大小写 / 连字符 / 驼峰写法都落到同一项；不用「以 url 结尾就
 * 放行」这类宽规则——`secret_url` / `api_key_url` 仍是密钥。
 */
const NON_SECRET_KEYS = new Set([
  "authorization_url",
  "auth_url",
  "authorize_url",
  "token_url",
]);

export function isPlainObject(
  value: unknown,
): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** 标量值的字符串形态；对象 / 函数等返回 null（不能用 String() 硬转）。 */
function asScalar(value: unknown): string | null {
  return typeof value === "string" ||
    typeof value === "number" ||
    typeof value === "boolean" ||
    typeof value === "bigint"
    ? String(value)
    : null;
}

export function isEmptyValue(value: unknown): boolean {
  return (
    value === undefined ||
    value === null ||
    value === "" ||
    (Array.isArray(value) && value.length === 0)
  );
}

/** 键名切段：`_` / `-` 与驼峰边界都切（`xApiKey` → x / api / key），与后端 `secrets._segments` 同一套规则。 */
function secretSegments(key: string): string[] {
  return key
    .trim()
    .replace(/([a-z0-9])([A-Z])/g, "$1_$2")
    .replace(/([A-Z]+)([A-Z][a-z])/g, "$1_$2")
    .toLowerCase()
    .split(/[-_]+/)
    .filter(Boolean);
}

/** 参数名看起来是不是密钥（`api_key` / `x-api-key` / `access_token` / `accessToken` / `password` …）。 */
export function isSecretLikeKey(key: string): boolean {
  const segments = secretSegments(key);
  if (NON_SECRET_KEYS.has(segments.join("_"))) return false;
  return (
    segments.some((segment) => SECRET_SEGMENTS.has(segment)) ||
    (segments.length > 0 &&
      SECRET_LAST_SEGMENTS.has(segments[segments.length - 1]!))
  );
}

/**
 * pydantic 对 `str | None` 输出 `anyOf: [{…}, {type: "null"}]`，而 `default` / `description`
 * 放在 anyOf **外层**、分支里只有 `type`：取第一个非 null 分支，并与外层合并。
 */
function unwrap(prop: ModelConfigJsonSchema): ModelConfigJsonSchema {
  const branches = prop.anyOf;
  if (!Array.isArray(branches)) return prop;
  const branch = branches.find(
    (item) => isPlainObject(item) && item.type !== "null",
  );
  if (!isPlainObject(branch)) return prop;
  const rest: ModelConfigJsonSchema = { ...prop };
  delete rest.anyOf;
  return { ...rest, ...branch };
}

export function listSchemaFields(schema: ModelConfigJsonSchema): SchemaField[] {
  const properties: Record<string, ModelConfigJsonSchema> = isPlainObject(
    schema.properties,
  )
    ? schema.properties
    : {};
  const required = new Set(
    Array.isArray(schema.required) ? schema.required : [],
  );
  return Object.entries(properties).map(([name, raw]) => {
    const prop = unwrap(raw);
    // 先把数组收窄到局部变量：kind 是算出来的，TS 不会沿它回头收窄 prop.enum
    const enumValues = Array.isArray(prop.enum) ? prop.enum : null;
    const itemEnumValues =
      isPlainObject(prop.items) && Array.isArray(prop.items.enum)
        ? prop.items.enum
        : null;
    let kind: FieldKind = "json";
    if (prop.type === "boolean") kind = "boolean";
    else if (enumValues) kind = "enum";
    else if (prop.type === "array" && itemEnumValues) kind = "multi-enum";
    else if (prop.type === "number" || prop.type === "integer") {
      kind = "number";
    } else if (prop.type === "string") kind = "text";
    let options: string[] | null = null;
    if (kind === "enum") options = enumValues?.map(String) ?? null;
    else if (kind === "multi-enum") {
      options = itemEnumValues?.map(String) ?? null;
    }
    return {
      name,
      kind,
      description:
        typeof prop.description === "string" ? prop.description : null,
      required: required.has(name),
      options,
      minimum: typeof prop.minimum === "number" ? prop.minimum : null,
      maximum: typeof prop.maximum === "number" ? prop.maximum : null,
      defaultValue: "default" in prop ? prop.default : undefined,
    };
  });
}

/** 表单初值：schema 声明的默认值（数组字段给空数组），叠加已有的 `params`。 */
export function initialParams(
  schema: ModelConfigJsonSchema,
  existing?: Record<string, unknown> | null,
): Record<string, unknown> {
  const values: Record<string, unknown> = {};
  for (const field of listSchemaFields(schema)) {
    let initial: unknown = null;
    if (field.defaultValue !== undefined) {
      // 深拷贝：数组 / 对象型默认值不能与 schema 共用引用
      initial = JSON.parse(JSON.stringify(field.defaultValue));
    } else if (field.kind === "multi-enum") {
      initial = [];
    }
    values[field.name] = initial;
  }
  return { ...values, ...(existing ?? {}) };
}

/** 是否仍是 schema 的默认值。数组 / 对象按引用比较永远不等（初值是默认值的深拷贝），所以比内容。 */
function isDefaultValue(value: unknown, defaultValue: unknown): boolean {
  return (
    value === defaultValue ||
    (defaultValue !== undefined &&
      JSON.stringify(value) === JSON.stringify(defaultValue))
  );
}

/**
 * 表单值 → 请求体的 `params`：等于默认值 / 留空的声明字段不提交
 * （后端按 `exclude_unset` 落库，留空 = 用默认值），高级参数里的空值同样剔除。
 */
export function buildParams(
  schema: ModelConfigJsonSchema,
  values: Record<string, unknown>,
): Record<string, unknown> {
  const fields = new Map(
    listSchemaFields(schema).map((field) => [field.name, field]),
  );
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(values)) {
    const field = fields.get(key);
    if (field) {
      if (isEmptyValue(value) || isDefaultValue(value, field.defaultValue)) {
        continue;
      }
    } else if (isEmptyValue(value)) {
      continue;
    }
    out[key] = value;
  }
  return out;
}

/** 未被 schema 声明的键（高级参数区只编辑这些）。 */
export function extraKeys(
  schema: ModelConfigJsonSchema,
  values: Record<string, unknown>,
): Record<string, unknown> {
  const declared = new Set(Object.keys(schema.properties ?? {}));
  return Object.fromEntries(
    Object.entries(values).filter(([key]) => !declared.has(key)),
  );
}

export function extraKeysText(
  schema: ModelConfigJsonSchema,
  values: Record<string, unknown>,
): string {
  const extra = extraKeys(schema, values);
  return Object.keys(extra).length === 0 ? "" : JSON.stringify(extra, null, 2);
}

export type ExtraJsonResult =
  | { ok: true; extra: Record<string, unknown> }
  | { ok: false; reason: "invalid" | "secret" | "declared"; keys: string[] };

/** 解析高级参数 JSON：必须是对象；密钥样的键、schema 已声明的键都拒绝并说明原因。 */
export function parseExtraJson(
  schema: ModelConfigJsonSchema,
  text: string,
): ExtraJsonResult {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return { ok: false, reason: "invalid", keys: [] };
  }
  if (!isPlainObject(parsed)) return { ok: false, reason: "invalid", keys: [] };
  const declared = Object.keys(schema.properties ?? {});
  const secretKeys = Object.keys(parsed).filter(isSecretLikeKey);
  if (secretKeys.length > 0)
    return { ok: false, reason: "secret", keys: secretKeys };
  const declaredHits = Object.keys(parsed).filter((key) =>
    declared.includes(key),
  );
  if (declaredHits.length > 0) {
    return { ok: false, reason: "declared", keys: declaredHits };
  }
  return { ok: true, extra: parsed };
}

/** 某渠道（协议族 × 预设）下可建的组合。 */
export function combosForChannel(
  forms: ModelConfigForms,
  channel: Pick<ModelConfigChannel, "protocol_family" | "preset">,
): ModelConfigCombo[] {
  return forms.combos.filter(
    (combo) =>
      combo.protocol_family === channel.protocol_family &&
      (combo.preset === null || combo.preset === channel.preset),
  );
}

/** 某能力下可建绑定的渠道。 */
export function channelsForCapability(
  forms: ModelConfigForms,
  channels: ModelConfigChannel[],
  capability: ModelConfigCapability,
): ModelConfigChannel[] {
  return channels.filter((channel) =>
    combosForChannel(forms, channel).some(
      (combo) => combo.capability === capability,
    ),
  );
}

/** 参数在表格里的短摘要：对话模型看可见模式，其余能力看前几个标量参数。 */
export function describeParams(
  binding: Pick<ModelConfigBinding, "capability" | "params">,
): { text: string; hidden: boolean } {
  if (binding.capability === "llm") {
    const modes = Array.isArray(binding.params.modes)
      ? (binding.params.modes as string[])
      : [];
    return { text: modes.join(" / "), hidden: modes.length === 0 };
  }
  const parts = Object.entries(binding.params)
    .filter(([key, value]) => key !== "base_url" && !isEmptyValue(value))
    .map(([key, value]) => {
      const scalar = asScalar(value);
      return scalar === null ? `${key}={…}` : `${key}=${scalar}`;
    });
  return { text: parts.slice(0, 3).join(" · "), hidden: false };
}

/** 把 `index` 行上移 / 下移一位后的完整 id 序列（`/reorder` 要求全量）。 */
export function movedId(
  bindings: Pick<ModelConfigBinding, "id">[],
  index: number,
  direction: -1 | 1,
): string[] | null {
  const target = index + direction;
  if (target < 0 || target >= bindings.length) return null;
  const ids = bindings.map((binding) => binding.id);
  ids[index] = ids[target]!;
  ids[target] = bindings[index]!.id;
  return ids;
}

/** 审计行的字段级变更 → 一行短文案（值已是服务端脱敏后的形态）。 */
export function describeChanges(
  changes: Record<string, [unknown, unknown]> | null,
): string {
  if (!changes) return "";
  const shown = (value: unknown): string => {
    if (value === null || value === undefined) return "—";
    if (Array.isArray(value)) return `[${value.map(String).join(", ")}]`;
    const scalar = asScalar(value);
    if (scalar === null) return "{…}";
    return scalar;
  };
  return Object.entries(changes)
    .slice(0, 4)
    .map(([field, pair]) => `${field}: ${shown(pair[0])} → ${shown(pair[1])}`)
    .join("; ");
}
