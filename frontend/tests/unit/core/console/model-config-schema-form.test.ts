/**
 * Schema 驱动表单的纯逻辑（model-config 批次 1a）。
 *
 * 后端用 pydantic `model_json_schema()` 导出参数 schema：`str | None` 输出成
 * `anyOf: [{…}, {type: "null"}]`，`Literal` 输出成 `enum`，`list[Literal]` 输出成
 * `items.enum`。这里的夹具照这个形态手写，钉住前端对它的解读。
 */

import { describe, expect, it } from "vitest";

import {
  buildParams,
  channelsForCapability,
  combosForChannel,
  describeChanges,
  describeParams,
  extraKeysText,
  initialParams,
  isSecretLikeKey,
  listSchemaFields,
  movedId,
  parseExtraJson,
} from "@/core/console/model-config/schema-form";
import type { SchemaField } from "@/core/console/model-config/schema-form";
import type {
  ModelConfigChannel,
  ModelConfigForms,
  ModelConfigJsonSchema,
} from "@/core/console/model-config/types";

/** 按名字取字段；schema 里没有就抛，避免把「字段被改名」漏成 undefined 上的空断言。 */
function field(schema: ModelConfigJsonSchema, name: string): SchemaField {
  const found = listSchemaFields(schema).find((item) => item.name === name);
  if (!found) throw new Error(`schema has no field ${name}`);
  return found;
}

const LLM_SCHEMA: ModelConfigJsonSchema = {
  type: "object",
  additionalProperties: true,
  required: [],
  properties: {
    use: {
      type: "string",
      default: "deerflow.models.patched_openai:PatchedChatOpenAI",
      minLength: 1,
    },
    display_name: {
      anyOf: [{ type: "string", maxLength: 64 }, { type: "null" }],
      default: null,
      description: "用户侧显示名",
    },
    modes: {
      type: "array",
      items: { type: "string", enum: ["flash", "standard", "ultra"] },
    },
    supports_vision: { type: "boolean", default: false },
    when_thinking_enabled: {
      anyOf: [{ type: "object", additionalProperties: true }, { type: "null" }],
      default: null,
    },
    pricing: {
      anyOf: [{ type: "object", additionalProperties: true }, { type: "null" }],
      default: null,
    },
    base_url: { anyOf: [{ type: "string" }, { type: "null" }], default: null },
  },
};

const TTS_SCHEMA: ModelConfigJsonSchema = {
  type: "object",
  additionalProperties: true,
  required: ["gender"],
  properties: {
    locale: { type: "string", default: "zh-CN" },
    gender: { type: "string", enum: ["male", "female"] },
    speed_ratio: { type: "number", default: 1.0, minimum: 0.5, maximum: 2.0 },
  },
};

describe("listSchemaFields: pydantic JSON Schema → 可渲染字段", () => {
  it("把 anyOf(str|null) 解成文本框、Literal 解成下拉、list[Literal] 解成多选", () => {
    const use = field(LLM_SCHEMA, "use");
    expect(use.kind).toBe("text");
    expect(use.defaultValue).toBe(
      "deerflow.models.patched_openai:PatchedChatOpenAI",
    );
    expect(field(LLM_SCHEMA, "display_name").kind).toBe("text");
    expect(field(LLM_SCHEMA, "modes")).toMatchObject({
      kind: "multi-enum",
      options: ["flash", "standard", "ultra"],
    });
    expect(field(LLM_SCHEMA, "supports_vision").kind).toBe("boolean");
    expect(field(LLM_SCHEMA, "when_thinking_enabled").kind).toBe("json");
    expect(field(LLM_SCHEMA, "pricing").kind).toBe("json");
  });

  it("anyOf(str|null) 的字段：anyOf 外层的 default / description 不丢（pydantic 就把它们放在外层）", () => {
    expect(field(LLM_SCHEMA, "display_name")).toMatchObject({
      kind: "text",
      description: "用户侧显示名",
      defaultValue: null,
    });
  });

  it("读出 enum / 数字边界 / required", () => {
    expect(field(TTS_SCHEMA, "locale").kind).toBe("text");
    expect(field(TTS_SCHEMA, "gender")).toMatchObject({
      kind: "enum",
      required: true,
      options: ["male", "female"],
    });
    const speed = field(TTS_SCHEMA, "speed_ratio");
    expect(speed).toMatchObject({
      kind: "number",
      minimum: 0.5,
      maximum: 2,
      defaultValue: 1,
    });
  });

  it("没有 properties 的 schema 得到空清单而不是报错", () => {
    expect(listSchemaFields({ type: "object" })).toEqual([]);
  });
});

describe("表单值 → params", () => {
  it("初值取 schema 默认值，多选字段给空数组，再叠加已有 params", () => {
    const values = initialParams(LLM_SCHEMA, {
      modes: ["flash"],
      supports_vision: true,
    });
    expect(values.use).toBe("deerflow.models.patched_openai:PatchedChatOpenAI");
    expect(values.modes).toEqual(["flash"]);
    expect(values.supports_vision).toBe(true);
    expect(values.display_name).toBeNull();
    expect(initialParams(TTS_SCHEMA).speed_ratio).toBe(1);
  });

  it("等于默认值或留空的声明字段不提交（后端 exclude_unset）", () => {
    const values = initialParams(LLM_SCHEMA, {
      modes: ["flash"],
      display_name: "快速",
    });
    expect(buildParams(LLM_SCHEMA, values)).toEqual({
      modes: ["flash"],
      display_name: "快速",
    });
  });

  it("显式改成非默认值、false、0 都保留", () => {
    const values = {
      ...initialParams(LLM_SCHEMA),
      supports_vision: true,
      use_responses_api: false,
      max_tokens: 0,
    };
    expect(buildParams(LLM_SCHEMA, values)).toEqual({
      supports_vision: true,
      use_responses_api: false,
      max_tokens: 0,
    });
  });

  it("已设置的声明字段清空后不进提交体：绑定的 params 在 PATCH 时整体替换，缺键即清掉", () => {
    const saved = {
      ...initialParams(LLM_SCHEMA),
      display_name: "快速",
      base_url: "https://example.test/v1",
      supports_vision: true,
    };
    expect(buildParams(LLM_SCHEMA, saved)).toEqual({
      display_name: "快速",
      base_url: "https://example.test/v1",
      supports_vision: true,
    });
    // 文本框清空 = ""、多选清空 = []、开关拨回 = false：三种「清空」在提交体里都是缺键
    const cleared = {
      ...saved,
      display_name: "",
      base_url: "",
      supports_vision: false,
    };
    expect(buildParams(LLM_SCHEMA, cleared)).toEqual({});
  });

  it("数组 / 对象型默认值未改动时不提交（按引用比较对它们永远不等）", () => {
    const schema: ModelConfigJsonSchema = {
      ...LLM_SCHEMA,
      properties: {
        ...LLM_SCHEMA.properties,
        modes: {
          type: "array",
          items: { type: "string", enum: ["flash", "standard"] },
          default: ["flash"],
        },
        extra_body: { type: "object", default: { thinking: { type: "on" } } },
      },
    };
    expect(buildParams(schema, initialParams(schema))).toEqual({});
    expect(
      buildParams(schema, {
        ...initialParams(schema),
        modes: ["flash", "standard"],
      }),
    ).toEqual({ modes: ["flash", "standard"] });
  });

  it("高级参数里的空值剔除，非空值原样进 params", () => {
    const values = {
      ...initialParams(TTS_SCHEMA, null),
      temperature: 0.3,
      note: "",
      extra_body: { a: 1 },
    };
    expect(buildParams(TTS_SCHEMA, values)).toEqual({
      temperature: 0.3,
      extra_body: { a: 1 },
    });
  });
});

describe("高级参数 JSON 区", () => {
  it("只展示 schema 未声明的键", () => {
    const text = extraKeysText(LLM_SCHEMA, {
      ...initialParams(LLM_SCHEMA),
      max_tokens: 10,
      use: "x",
    });
    expect(JSON.parse(text)).toEqual({ max_tokens: 10 });
    expect(extraKeysText(LLM_SCHEMA, initialParams(LLM_SCHEMA))).toBe("");
  });

  it("合法对象通过", () => {
    expect(parseExtraJson(LLM_SCHEMA, '{"max_tokens": 4096}')).toEqual({
      ok: true,
      extra: { max_tokens: 4096 },
    });
  });

  it("不是对象 / 不是 JSON → invalid", () => {
    expect(parseExtraJson(LLM_SCHEMA, "[1, 2]")).toMatchObject({
      ok: false,
      reason: "invalid",
    });
    expect(parseExtraJson(LLM_SCHEMA, "{oops")).toMatchObject({
      ok: false,
      reason: "invalid",
    });
    expect(parseExtraJson(LLM_SCHEMA, "")).toMatchObject({
      ok: false,
      reason: "invalid",
    });
  });

  it("密钥样的键在提交前就被拦下，并点名", () => {
    const result = parseExtraJson(
      LLM_SCHEMA,
      '{"api_key": "x", "access_key": "y", "top_p": 0.9}',
    );
    expect(result).toEqual({
      ok: false,
      reason: "secret",
      keys: ["api_key", "access_key"],
    });
  });

  it("schema 已声明的键引导回表单字段", () => {
    expect(parseExtraJson(LLM_SCHEMA, '{"modes": ["ultra"]}')).toEqual({
      ok: false,
      reason: "declared",
      keys: ["modes"],
    });
  });

  it("isSecretLikeKey 与后端 secrets 同口径：下划线或连字符分段、token 只在末段才算", () => {
    for (const key of [
      "api_key",
      "OPENAI_API_KEY",
      "password",
      "client_secret",
      "signing_private_key",
      "token",
      "access_token",
      "refresh_token",
      "auth-token",
      "apikey",
      "x-api-key",
      "X-Api-Key",
    ]) {
      expect(isSecretLikeKey(key), key).toBe(true);
    }
    // 预算、计数类参数不是密钥：后端放行，前端若拦，管理员会遇到「表单不让填、后端其实收」的分叉
    for (const key of [
      "max_tokens",
      "num_tokens",
      "token_budget",
      "top_p",
      "monkey",
      "keyframe",
      "temperature",
    ]) {
      expect(isSecretLikeKey(key), key).toBe(false);
    }
  });

  it("isSecretLikeKey 与后端 secrets 同口径：鉴权头名当键名也算密钥、驼峰写法按段切", () => {
    for (const key of [
      "authorization",
      "Authorization",
      "x_authorization",
      "proxy-authorization",
      "bearer",
      "bearer_token",
      "auth",
      "x_auth",
      "basic_auth",
      "proxy_auth",
      "accessToken",
      "refreshToken",
      "authToken",
      "apiKey",
      "xApiKey",
      "APIKey",
      "clientSecret",
      "privateKey",
      "signingPrivateKey",
    ]) {
      expect(isSecretLikeKey(key), key).toBe(true);
    }
    // 驼峰切段不改变预算 / 计数类参数的判定；auth_header_name 是鉴权头名（渠道配置里的合法键），不是密钥
    for (const key of [
      "maxTokens",
      "topP",
      "inputTokens",
      "tokenBudget",
      "displayName",
      "baseUrl",
      "monkey",
      "keyframe",
      "hotKeyboard",
      "auth_header_name",
      "auth_style",
      "authHeaderName",
      "",
    ]) {
      expect(isSecretLikeKey(key), key).toBe(false);
    }
  });

  it("OAuth 端点 URL 走明确白名单放行，带密钥段的 URL 字段仍按密钥拦", () => {
    // 白名单四个名字：下划线 / 连字符 / 驼峰 / 大写写法都归一到同一项
    for (const key of [
      "authorization_url",
      "auth_url",
      "authorize_url",
      "token_url",
      "Authorization-Url",
      "authUrl",
      "authorizeURL",
      "TokenUrl",
      "AUTHORIZATION_URL",
    ]) {
      expect(isSecretLikeKey(key), key).toBe(false);
    }
    // 不用「以 url 结尾就放行」这类宽规则：带密钥段的 URL 字段仍按密钥拦
    for (const key of [
      "secret_url",
      "api_key_url",
      "access_key_url",
      "password_url",
      "bearer_url",
      "client_secret_url",
      "private_key_url",
      "credential_url",
      "authorization_token_url",
    ]) {
      expect(isSecretLikeKey(key), key).toBe(true);
    }
    // 高级参数区：白名单字段能过，密钥字段仍被拦并点名
    expect(
      parseExtraJson(
        LLM_SCHEMA,
        '{"authorization_url": "https://x/authorize"}',
      ),
    ).toEqual({
      ok: true,
      extra: { authorization_url: "https://x/authorize" },
    });
    expect(
      parseExtraJson(
        LLM_SCHEMA,
        '{"token_url": "https://x/token", "api_key": "fake"}',
      ),
    ).toEqual({ ok: false, reason: "secret", keys: ["api_key"] });
  });
});

const FORMS: ModelConfigForms = {
  capabilities: [],
  protocol_families: [],
  presets: [],
  auth_styles: ["bearer", "raw", "header", "none"],
  probe_statuses: ["unverified", "pass", "fail"],
  credential_sources: ["env", "encrypted"],
  skill_export_env_names: ["QIHU_API_KEY"],
  channel_probe_families: ["openai_chat"],
  probe_families: ["openai_chat"],
  provider_slots: { image: [], video: [] },
  master_key_configured: true,
  combos: [
    {
      capability: "llm",
      protocol_family: "openai_chat",
      preset: null,
      label: "对话",
      notes: [],
      restart_required: false,
      params_schema: LLM_SCHEMA,
      declared_fields: [],
      model_is_label: false,
      unmetered: false,
    },
    {
      capability: "tts",
      protocol_family: "openspeech_tts",
      preset: "volcengine",
      label: "火山 TTS",
      notes: [],
      restart_required: false,
      params_schema: TTS_SCHEMA,
      declared_fields: [],
      model_is_label: false,
      unmetered: false,
    },
  ],
};

const channel = (
  id: string,
  protocol_family: string,
  preset: string | null,
): ModelConfigChannel => ({
  id,
  name: id,
  protocol_family,
  preset,
  base_url: null,
  auth_style: "bearer",
  enabled: true,
  extra_json: {},
  sort_order: 0,
  version: 1,
  created_at: null,
  updated_at: null,
  created_by: "",
  updated_by: "",
  credentials: [],
});

describe("能力 × 渠道的可建组合", () => {
  it("任意预设的组合对同协议族的所有渠道开放", () => {
    expect(
      combosForChannel(FORMS, channel("a", "openai_chat", "qihu")).map(
        (combo) => combo.capability,
      ),
    ).toEqual(["llm"]);
  });

  it("绑定预设的组合只对同预设的渠道开放", () => {
    expect(
      combosForChannel(FORMS, channel("a", "openspeech_tts", "volcengine")).map(
        (combo) => combo.capability,
      ),
    ).toEqual(["tts"]);
    expect(
      combosForChannel(FORMS, channel("b", "openspeech_tts", null)),
    ).toEqual([]);
    expect(combosForChannel(FORMS, channel("c", "sse_tts", null))).toEqual([]);
  });

  it("某能力下只列出撑得住它的渠道", () => {
    const channels = [
      channel("chat", "openai_chat", null),
      channel("tts", "openspeech_tts", "volcengine"),
      channel("other", "openspeech_tts", "jina"),
    ];
    expect(
      channelsForCapability(FORMS, channels, "tts").map((item) => item.id),
    ).toEqual(["tts"]);
    expect(channelsForCapability(FORMS, channels, "search")).toEqual([]);
  });
});

describe("表格摘要与重排", () => {
  it("对话模型摘要看可见模式，留空即不对用户可见", () => {
    expect(
      describeParams({
        capability: "llm",
        params: { modes: ["flash", "ultra"] },
      }),
    ).toEqual({
      text: "flash / ultra",
      hidden: false,
    });
    expect(describeParams({ capability: "llm", params: {} })).toEqual({
      text: "",
      hidden: true,
    });
  });

  it("其他能力的摘要看前三个标量参数，跳过 base_url", () => {
    const summary = describeParams({
      capability: "tts",
      params: {
        locale: "zh-CN",
        gender: "female",
        speed_ratio: 1.2,
        base_url: "https://x",
        extra: { a: 1 },
      },
    });
    expect(summary.text).toBe("locale=zh-CN · gender=female · speed_ratio=1.2");
    expect(summary.hidden).toBe(false);
  });

  it("movedId 返回交换后的完整序列，越界返回 null", () => {
    const bindings = [{ id: "a" }, { id: "b" }, { id: "c" }];
    expect(movedId(bindings, 1, -1)).toEqual(["b", "a", "c"]);
    expect(movedId(bindings, 1, 1)).toEqual(["a", "c", "b"]);
    expect(movedId(bindings, 0, -1)).toBeNull();
    expect(movedId(bindings, 2, 1)).toBeNull();
  });

  it("审计变更压成一行，null 显示为 —", () => {
    expect(
      describeChanges({
        sort_order: [0, 5],
        name: [null, "360"],
        order: [
          ["a", "b"],
          ["b", "a"],
        ],
      }),
    ).toBe("sort_order: 0 → 5; name: — → 360; order: [a, b] → [b, a]");
    expect(describeChanges(null)).toBe("");
  });
});
