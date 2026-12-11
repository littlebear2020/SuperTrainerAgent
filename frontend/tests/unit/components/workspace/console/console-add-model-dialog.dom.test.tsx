/**
 * 添加模型向导（① 账号 → ② 模型）的组件测试（model-config easy-setup 批次 2）。
 *
 * harness 同 console-models-panel：createRoot + act + happy-dom（仓库没有
 * @testing-library/react），只打桩传输层（`core/console/model-config/api`），
 * react-query 与 I18nProvider 用真的。向导渲染在 Radix Dialog 的 portal 里，
 * 所以一律在 document.body 下查。
 *
 * 覆盖计划 §5 批次 2 的向导侧：步骤 ① 的校验与建账号序列；步骤 ② 的模型列表 /
 * 槽位 / 必填参数；保存序列（对话先停用再探活启用、非对话直接启用）；部分失败与重试。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  type Mock,
  vi,
} from "vitest";

import {
  ConsoleAddModelDialog,
  PROBE_COOLDOWN_RETRY_MS,
} from "@/components/workspace/console/console-add-model-dialog";
// vi.mock 会被提升到 import 之上：这里拿到的是桩模块，错误类也是同一个类
import { ModelConfigApiError } from "@/core/console/model-config/api";
import type {
  CapabilityBindingCreateBody,
  ModelConfigBinding,
  ModelConfigCapability,
  ModelConfigChannel,
  ModelConfigCombo,
  ModelConfigForms,
  ModelConfigJsonSchema,
  ModelConfigProviderSlot,
} from "@/core/console/model-config/types";
import { I18nProvider } from "@/core/i18n/context";
import { translations } from "@/core/i18n/translations";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const mocks = vi.hoisted(() => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
  api: {
    fetchModelConfigForms: vi.fn(),
    fetchModelConfigRegistry: vi.fn(),
    fetchModelConfigAudit: vi.fn(),
    fetchModelChannels: vi.fn(),
    fetchChannelModels: vi.fn(),
    fetchCapabilityBindings: vi.fn(),
    createModelChannel: vi.fn(),
    patchModelChannel: vi.fn(),
    disableModelChannel: vi.fn(),
    addModelChannelCredential: vi.fn(),
    patchModelChannelCredential: vi.fn(),
    deleteModelChannelCredential: vi.fn(),
    probeModelChannel: vi.fn(),
    createCapabilityBinding: vi.fn(),
    patchCapabilityBinding: vi.fn(),
    disableCapabilityBinding: vi.fn(),
    reorderCapabilityBindings: vi.fn(),
    probeCapabilityBinding: vi.fn(),
  },
}));

vi.mock("@/core/console/model-config/api", () => ({
  ModelConfigApiError: class ModelConfigApiError extends Error {
    status: number;
    code: string | null;
    details: unknown;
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
  },
  ...mocks.api,
}));

vi.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({
    isAdmin: true,
    user: { id: "admin-1", system_role: "admin" },
  }),
}));

vi.mock("sonner", () => ({ toast: mocks.toast }));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), back: vi.fn(), refresh: vi.fn() }),
  usePathname: () => "/workspace/console",
}));

// ---------------------------------------------------------------------------
// 夹具（取值照后端 form_schemas() / _provider_slots() 的真实形状）
// ---------------------------------------------------------------------------

const C = translations["zh-CN"].console;

const LLM_SCHEMA: ModelConfigJsonSchema = {
  type: "object",
  additionalProperties: true,
  properties: {
    use: {
      type: "string",
      default: "deerflow.models.patched_openai:PatchedChatOpenAI",
    },
    display_name: {
      anyOf: [{ type: "string", maxLength: 64 }, { type: "null" }],
      default: null,
    },
    modes: {
      type: "array",
      items: { type: "string", enum: ["flash", "standard", "ultra"] },
    },
    supports_vision: { type: "boolean", default: false },
    base_url: {
      anyOf: [{ type: "string" }, { type: "null" }],
      default: null,
    },
  },
};

const IMAGE_SCHEMA: ModelConfigJsonSchema = {
  type: "object",
  additionalProperties: true,
  required: ["provider"],
  properties: {
    provider: {
      type: "string",
      enum: [
        "seedream",
        "seedream-360",
        "gpt-image-2",
        "dashscope",
        "gpt-image-2.5-flare",
        "gpt-image-2.5-sunburst",
      ],
    },
  },
};

const VIDEO_SCHEMA: ModelConfigJsonSchema = {
  type: "object",
  additionalProperties: true,
  required: ["provider"],
  properties: {
    provider: {
      type: "string",
      enum: ["seedance-ark", "seedance", "seedance-fast", "minimax-h3"],
    },
    resolution: {
      anyOf: [{ type: "string" }, { type: "null" }],
      default: null,
    },
  },
};

const TTS_SCHEMA: ModelConfigJsonSchema = {
  type: "object",
  additionalProperties: true,
  required: ["gender"],
  properties: {
    locale: { type: "string", default: "zh-CN" },
    gender: { type: "string", enum: ["male", "female"] },
    speed_ratio: { type: "number", default: 1 },
    model: { anyOf: [{ type: "string" }, { type: "null" }], default: null },
    concurrency: {
      anyOf: [{ type: "integer" }, { type: "null" }],
      default: null,
    },
  },
};

const EMPTY_SCHEMA: ModelConfigJsonSchema = {
  type: "object",
  additionalProperties: true,
  properties: {},
};

function combo(
  capability: ModelConfigCapability,
  protocol_family: string,
  preset: string | null,
  label: string,
  params_schema: ModelConfigJsonSchema,
  overrides: Partial<ModelConfigCombo> = {},
): ModelConfigCombo {
  return {
    capability,
    protocol_family,
    preset,
    label,
    notes: [],
    restart_required: false,
    params_schema,
    declared_fields: Object.keys(params_schema.properties ?? {}).sort(),
    model_is_label: false,
    unmetered: false,
    ...overrides,
  };
}

function slot(
  id: string,
  label: string,
  vendor: string,
  overrides: Partial<ModelConfigProviderSlot> = {},
): ModelConfigProviderSlot {
  return {
    id,
    label,
    vendor,
    credential_field: `${vendor}_api_key`,
    uses_endpoint: true,
    model_editable: true,
    fixed_model: null,
    default_model: null,
    ...overrides,
  };
}

const FORMS: ModelConfigForms = {
  capabilities: [
    {
      name: "llm",
      label: "对话模型",
      hot: true,
      media_type: null,
      allows_system_default: true,
      notes: ["名册注册名即绑定名；系统默认恒为 models[0]。"],
    },
    {
      name: "image",
      label: "生图",
      hot: false,
      media_type: "image",
      allows_system_default: false,
      notes: [
        "沿用启动快照：保存后需重启才生效。",
        "每个 provider 槽位只挂一个账号。",
      ],
    },
    {
      name: "video",
      label: "生视频",
      hot: false,
      media_type: "video",
      allows_system_default: false,
      notes: [],
    },
    {
      name: "tts",
      label: "语音合成",
      hot: true,
      media_type: "tts",
      allows_system_default: false,
      notes: ["音色绑定渠道，不跨渠道降级。"],
    },
    {
      name: "asr",
      label: "语音识别",
      hot: true,
      media_type: "asr",
      allows_system_default: false,
      notes: [],
    },
    {
      name: "ocr",
      label: "文档识别",
      hot: true,
      media_type: "ocr",
      allows_system_default: false,
      notes: [],
    },
    {
      name: "search",
      label: "搜索",
      hot: true,
      media_type: "search",
      allows_system_default: false,
      notes: [
        "同能力内按优先级最多尝试 2 条；429 / 5xx / 超时降级，4xx 不降级。",
      ],
    },
    {
      name: "fetch",
      label: "抓取",
      hot: true,
      media_type: "fetch",
      allows_system_default: false,
      notes: [],
    },
  ],
  protocol_families: [
    {
      name: "openai_chat",
      label: "OpenAI 兼容对话",
      notes: [],
      capabilities: ["llm"],
      available: true,
      presets: ["ark", "deepseek", "openai_compatible", "qihu"],
      any_preset: true,
    },
    {
      name: "ark_async_task",
      label: "方舟异步任务",
      notes: [],
      capabilities: ["image", "video"],
      available: true,
      presets: ["ark"],
      any_preset: false,
    },
    {
      name: "qihu_unified",
      label: "360 统一网关",
      notes: [],
      capabilities: ["image", "video"],
      available: true,
      presets: ["qihu"],
      any_preset: false,
    },
    {
      name: "openai_compatible_image",
      label: "OpenAI 兼容生图",
      notes: [],
      capabilities: ["image"],
      available: true,
      presets: ["openai_compatible"],
      any_preset: true,
    },
    {
      name: "sse_tts",
      label: "SSE 流式 TTS",
      notes: [],
      capabilities: ["tts"],
      available: true,
      presets: ["qihu"],
      any_preset: false,
    },
    {
      name: "json_search",
      label: "JSON 搜索",
      notes: [],
      capabilities: ["search"],
      available: true,
      presets: ["deepseek", "qihu"],
      any_preset: false,
    },
    {
      name: "reader_fetch",
      label: "Reader 抓取",
      notes: [],
      capabilities: ["fetch"],
      available: true,
      presets: ["infoquest", "jina"],
      any_preset: true,
    },
    {
      name: "chat_browser",
      label: "对话式浏览",
      notes: [],
      capabilities: ["fetch"],
      available: true,
      presets: ["qihu"],
      any_preset: false,
    },
    {
      name: "ddg_search",
      label: "DuckDuckGo 搜索",
      notes: [],
      capabilities: ["search"],
      available: true,
      presets: ["ddg"],
      any_preset: false,
    },
  ],
  presets: [
    {
      name: "qihu",
      label: "360",
      default_base_url: "https://api.360.cn/v1",
      auth_style: "bearer",
      suggested_env_var: "QIHU_API_KEY",
      suggested_use: null,
      families: [
        "openai_chat",
        "qihu_unified",
        "sse_tts",
        "json_search",
        "chat_browser",
      ],
    },
    {
      name: "deepseek",
      label: "DeepSeek",
      default_base_url: "https://api.deepseek.com",
      auth_style: "bearer",
      suggested_env_var: "DEEPSEEK_API_KEY",
      suggested_use: null,
      families: ["openai_chat", "json_search"],
    },
    {
      name: "ark",
      label: "火山方舟",
      default_base_url: "https://ark.cn-beijing.volces.com/api/v3",
      auth_style: "bearer",
      suggested_env_var: "ARK_API_KEY",
      suggested_use: null,
      families: ["openai_chat", "ark_async_task"],
    },
    {
      name: "openai_compatible",
      label: "OpenAI 兼容网关",
      default_base_url: null,
      auth_style: "bearer",
      suggested_env_var: null,
      suggested_use: null,
      families: ["openai_chat", "openai_compatible_image"],
    },
    {
      name: "infoquest",
      label: "InfoQuest",
      default_base_url: null,
      auth_style: "bearer",
      suggested_env_var: "INFOQUEST_API_KEY",
      suggested_use: null,
      families: ["reader_fetch"],
    },
    {
      name: "jina",
      label: "Jina Reader",
      default_base_url: "https://r.jina.ai",
      auth_style: "bearer",
      suggested_env_var: "JINA_API_KEY",
      suggested_use: null,
      families: ["reader_fetch"],
    },
    {
      name: "ddg",
      label: "DuckDuckGo",
      default_base_url: null,
      auth_style: "none",
      suggested_env_var: null,
      suggested_use: null,
      families: ["ddg_search"],
    },
  ],
  combos: [
    combo("llm", "openai_chat", null, "OpenAI 兼容对话", LLM_SCHEMA),
    combo("image", "ark_async_task", "ark", "方舟生图", IMAGE_SCHEMA, {
      restart_required: true,
    }),
    combo("video", "ark_async_task", "ark", "方舟生视频", VIDEO_SCHEMA, {
      restart_required: true,
    }),
    combo("image", "qihu_unified", "qihu", "360 生图", IMAGE_SCHEMA, {
      restart_required: true,
    }),
    combo("video", "qihu_unified", "qihu", "360 生视频", VIDEO_SCHEMA, {
      restart_required: true,
    }),
    combo(
      "image",
      "openai_compatible_image",
      null,
      "OpenAI 兼容生图",
      IMAGE_SCHEMA,
      { restart_required: true },
    ),
    combo("tts", "sse_tts", "qihu", "360 语音合成", TTS_SCHEMA, {
      notes: ["上游模型填音色 id（如 zh_female_vv_uranus_bigtts）。"],
    }),
    combo("search", "ddg_search", "ddg", "DuckDuckGo 搜索", EMPTY_SCHEMA, {
      model_is_label: true,
      unmetered: true,
    }),
    combo("search", "json_search", "qihu", "360 智搜", EMPTY_SCHEMA, {
      notes: ["按接口档位计费：上游模型填该账号开通的档位（如 aiso-pro）。"],
    }),
    combo("fetch", "reader_fetch", null, "Reader 抓取", EMPTY_SCHEMA, {
      model_is_label: true,
      unmetered: true,
    }),
    combo(
      "fetch",
      "chat_browser",
      "qihu",
      "360 网页分析（有损）",
      EMPTY_SCHEMA,
      {
        notes: [
          "有损：只抓静态页面，需要动态加载的页面效果差；新建的绑定排在能力内最后，只在 Reader 抓取之后才轮到它。",
          "上游模型填用来读网页的对话模型 id（如 360gpt-pro）。",
        ],
      },
    ),
  ],
  auth_styles: ["bearer", "raw", "header", "none"],
  probe_statuses: ["unverified", "pass", "fail"],
  credential_sources: ["env", "encrypted"],
  skill_export_env_names: ["QIHU_API_KEY"],
  channel_probe_families: ["openai_chat"],
  probe_families: [
    "chat_browser",
    "ddg_search",
    "json_asr",
    "json_search",
    "multipart_asr",
    "multipart_ocr",
    "openai_chat",
    "reader_fetch",
    "sse_tts",
    "stream_tts",
    "ws_asr",
  ],
  provider_slots: {
    image: [
      slot("seedream", "Seedream 5.0 Pro（字节直连）", "ark", {
        credential_field: "ark_api_key",
        default_model: "doubao-seedream-5-0-pro-260628",
      }),
      slot("seedream-360", "Seedream 5.0 Pro（360 通道）", "qihu", {
        credential_field: "qihu_api_key",
        default_model: "bytedance/doubao-seedream-5.0-pro",
      }),
      slot("gpt-image-2", "GPT Image 2", "qihu", {
        credential_field: "qihu_api_key",
        model_editable: false,
        fixed_model: "openai/gpt-image-2",
      }),
      slot("dashscope", "通义万相", "dashscope", {
        credential_field: "dashscope_api_key",
        uses_endpoint: false,
        model_editable: false,
      }),
      slot("gpt-image-2.5-flare", "GPT Image 2.5 Flare（快速）", "qihu", {
        credential_field: "qihu_api_key",
        model_editable: false,
        fixed_model: "openai/gpt-image-2.5-flare",
      }),
      slot("gpt-image-2.5-sunburst", "GPT Image 2.5 Sunburst（精度）", "qihu", {
        credential_field: "qihu_api_key",
        model_editable: false,
        fixed_model: "openai/gpt-image-2.5-sunburst",
      }),
    ],
    video: [
      slot("seedance-ark", "Seedance 2.0（字节直连）", "ark", {
        credential_field: "ark_api_key",
        default_model: "doubao-seedance-2-0-260128",
      }),
      slot("seedance", "Seedance 2.0（360 通道）", "qihu", {
        credential_field: "qihu_api_key",
        default_model: "bytedance/seedance-2-0",
      }),
      slot("seedance-fast", "Seedance 2.0 Fast（360 通道）", "qihu", {
        credential_field: "qihu_api_key",
        default_model: "bytedance/seedance-2-0-fast",
      }),
      slot("minimax-h3", "MiniMax-H3", "qihu", {
        credential_field: "qihu_api_key",
        default_model: "minimax/MiniMax-H3",
      }),
    ],
  },
  master_key_configured: true,
};

function makeChannel(
  overrides: Partial<ModelConfigChannel> = {},
): ModelConfigChannel {
  return {
    id: "c1",
    name: "360 对话",
    protocol_family: "openai_chat",
    base_url: "https://api.360.cn/v1",
    auth_style: "bearer",
    preset: "qihu",
    enabled: true,
    extra_json: {},
    sort_order: 0,
    version: 3,
    created_at: null,
    updated_at: null,
    created_by: "admin-1",
    updated_by: "admin-1",
    credentials: [
      {
        id: "k1",
        label: "",
        source: "encrypted",
        env_var: null,
        secret_last4: "abcd",
        active: true,
        version: 1,
        created_at: null,
        updated_at: null,
        updated_by: "admin-1",
      },
    ],
    ...overrides,
  };
}

function makeBinding(
  overrides: Partial<ModelConfigBinding> = {},
): ModelConfigBinding {
  return {
    id: "b1",
    channel_id: "c1",
    channel_name: "360 对话",
    channel_enabled: true,
    protocol_family: "openai_chat",
    preset: "qihu",
    capability: "llm",
    name: "gpt-4o",
    upstream_model: "gpt-4o",
    params: { display_name: "GPT-4o", modes: ["flash", "standard", "ultra"] },
    priority: 1,
    enabled: true,
    visible_to_users: false,
    is_system_default: false,
    fallback_binding_id: null,
    probe_status: "pass",
    probe_at: null,
    last_probe_error: null,
    version: 1,
    created_at: null,
    updated_at: null,
    updated_by: "admin-1",
    restart_required: false,
    unpriced: false,
    ...overrides,
  };
}

const CHANNELS: ModelConfigChannel[] = [
  makeChannel(),
  makeChannel({
    id: "c2",
    name: "DeepSeek 对话（停用）",
    preset: "deepseek",
    base_url: "https://api.deepseek.com",
    enabled: false,
    credentials: [
      {
        id: "k2",
        label: "",
        source: "env",
        env_var: "DEEPSEEK_API_KEY",
        secret_last4: null,
        active: true,
        version: 1,
        created_at: null,
        updated_at: null,
        updated_by: "admin-1",
      },
    ],
  }),
  makeChannel({
    id: "c-ark",
    name: "火山生图",
    protocol_family: "ark_async_task",
    preset: "ark",
    base_url: "https://ark.cn-beijing.volces.com/api/v3",
    credentials: [],
  }),
  makeChannel({
    id: "c-qihu-unified",
    name: "360 统一网关",
    protocol_family: "qihu_unified",
    preset: "qihu",
    credentials: [],
  }),
  makeChannel({
    id: "c-oc-image",
    name: "自建生图网关",
    protocol_family: "openai_compatible_image",
    preset: "openai_compatible",
    base_url: "https://img.example/v1",
    credentials: [],
  }),
  makeChannel({
    id: "c-search",
    name: "360 智搜",
    protocol_family: "json_search",
    preset: "qihu",
    credentials: [],
  }),
  makeChannel({
    id: "c-browser",
    name: "360 网页分析",
    protocol_family: "chat_browser",
    preset: "qihu",
    credentials: [],
  }),
  makeChannel({
    id: "c-ddg",
    name: "DuckDuckGo",
    protocol_family: "ddg_search",
    preset: "ddg",
    base_url: null,
    auth_style: "none",
    credentials: [],
  }),
  makeChannel({
    id: "c-tts",
    name: "360 配音",
    protocol_family: "sse_tts",
    preset: "qihu",
    credentials: [],
  }),
  makeChannel({
    id: "c-oc-chat",
    name: "自建对话网关",
    protocol_family: "openai_chat",
    preset: null,
    base_url: "https://llm.example/v1",
    credentials: [],
  }),
];

const BINDINGS: ModelConfigBinding[] = [
  makeBinding(),
  makeBinding({
    id: "b2",
    channel_id: "c2",
    channel_name: "DeepSeek 对话（停用）",
    channel_enabled: false,
    preset: "deepseek",
    name: "deepseek-chat",
    upstream_model: "deepseek-chat",
    enabled: false,
    params: {},
  }),
  makeBinding({
    id: "b3",
    channel_id: "c-ark",
    channel_name: "火山生图",
    protocol_family: "ark_async_task",
    preset: "ark",
    capability: "image",
    name: "Seedream 字节直连",
    upstream_model: "doubao-seedream-5-0-pro-260628",
    params: { provider: "seedream" },
    restart_required: true,
  }),
  makeBinding({
    id: "b4",
    channel_id: "c-search",
    channel_name: "360 智搜",
    protocol_family: "json_search",
    capability: "search",
    name: "aiso-pro",
    upstream_model: "aiso-pro",
    params: {},
  }),
  makeBinding({
    id: "b5",
    channel_id: "c-search",
    channel_name: "360 智搜",
    protocol_family: "json_search",
    capability: "search",
    name: "aiso-lite",
    upstream_model: "aiso-lite",
    params: {},
    priority: 2,
  }),
];

// ---------------------------------------------------------------------------
// DOM harness
// ---------------------------------------------------------------------------

function setValue(
  el: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement,
  value: string,
): void {
  const proto =
    el instanceof HTMLTextAreaElement
      ? HTMLTextAreaElement.prototype
      : el instanceof HTMLSelectElement
        ? HTMLSelectElement.prototype
        : HTMLInputElement.prototype;
  const descriptor = Object.getOwnPropertyDescriptor(proto, "value");
  if (!descriptor?.set) throw new Error("no value setter");
  descriptor.set.call(el, value);
  el.dispatchEvent(
    new Event(el instanceof HTMLSelectElement ? "change" : "input", {
      bubbles: true,
    }),
  );
}

async function tick(times = 6): Promise<void> {
  for (let index = 0; index < times; index += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

/** 不经定时器把微任务排空（fake timers 下 tick 会挂住）。 */
async function flush(times = 40): Promise<void> {
  await act(async () => {
    for (let index = 0; index < times; index += 1) {
      await Promise.resolve();
    }
  });
}

function one<T extends Element>(root: ParentNode, selector: string): T {
  const found = root.querySelector<T>(selector);
  if (!found) throw new Error(`not found: ${selector}`);
  return found;
}

describe("add model wizard", () => {
  let container: HTMLDivElement;
  let root: Root;
  let queryClient: QueryClient;
  let forms: ModelConfigForms;
  let channels: ModelConfigChannel[];
  let bindings: ModelConfigBinding[];
  let onOpenChange: Mock<(open: boolean) => void>;
  let createdCount: number;

  beforeEach(() => {
    vi.clearAllMocks();
    forms = { ...FORMS };
    channels = CHANNELS.map((channel) => ({ ...channel }));
    bindings = BINDINGS.map((binding) => ({ ...binding }));
    onOpenChange = vi.fn<(open: boolean) => void>();
    createdCount = 0;

    mocks.api.fetchModelConfigForms.mockImplementation(async () => forms);
    mocks.api.fetchModelChannels.mockImplementation(async () => ({
      channels,
      registry_version: 7,
    }));
    mocks.api.fetchCapabilityBindings.mockImplementation(async () => ({
      bindings,
      registry_version: 7,
    }));
    mocks.api.fetchChannelModels.mockImplementation(async () => ({
      models: ["gpt-4o", "gpt-4o-mini", "qwen-max", "deepseek-chat", "kimi-k2"],
      endpoint: "https://api.360.cn/v1/models",
      duration_ms: 42,
      truncated: false,
    }));
    mocks.api.createModelChannel.mockImplementation(
      async (body: {
        name: string;
        protocol_family: string;
        base_url?: string | null;
        auth_style?: string;
        preset?: string | null;
        extra_json?: Record<string, unknown> | null;
      }) => {
        const channel = makeChannel({
          id: "c-new",
          name: body.name,
          protocol_family: body.protocol_family,
          base_url: body.base_url ?? null,
          auth_style: body.auth_style ?? "bearer",
          preset: body.preset ?? null,
          extra_json: body.extra_json ?? {},
          version: 1,
          credentials: [],
        });
        channels = [...channels, channel];
        return channel;
      },
    );
    mocks.api.addModelChannelCredential.mockImplementation(
      async (
        channelId: string,
        body: { source: "env" | "encrypted"; env_var?: string | null },
      ) => {
        const channel = channels.find((item) => item.id === channelId);
        const credential = {
          id: "k-new",
          label: "",
          source: body.source,
          env_var: body.env_var ?? null,
          secret_last4: body.source === "encrypted" ? "tkey" : null,
          active: true,
          version: 1,
          created_at: null,
          updated_at: null,
          updated_by: "admin-1",
        };
        if (channel) channel.credentials = [credential];
        return credential;
      },
    );
    mocks.api.createCapabilityBinding.mockImplementation(
      async (body: CapabilityBindingCreateBody) => {
        createdCount += 1;
        const channel = channels.find((item) => item.id === body.channel_id);
        const binding = makeBinding({
          id: `b-new-${createdCount}`,
          channel_id: body.channel_id,
          channel_name: channel?.name ?? null,
          channel_enabled: channel?.enabled ?? true,
          protocol_family: channel?.protocol_family ?? null,
          preset: channel?.preset ?? null,
          capability: body.capability,
          name: body.name,
          upstream_model: body.upstream_model,
          params: body.params ?? {},
          priority: 10 + createdCount,
          enabled: body.enabled ?? true,
          visible_to_users: body.visible_to_users ?? false,
          probe_status: "unverified",
          restart_required:
            body.capability === "image" || body.capability === "video",
        });
        bindings = [...bindings, binding];
        return binding;
      },
    );
    mocks.api.probeModelChannel.mockResolvedValue({
      ok: true,
      probe_status: "pass",
      http_status: 200,
      duration_ms: 90,
      error: null,
      estimated_cost: null,
      estimated_cost_currency: null,
    });
    mocks.api.patchCapabilityBinding.mockImplementation(
      async (bindingId: string, body: { version: number }) => {
        const binding = bindings.find((item) => item.id === bindingId);
        return binding ? { ...binding, version: body.version + 1 } : null;
      },
    );
    mocks.api.disableModelChannel.mockImplementation(
      async (channelId: string) =>
        channels.find((item) => item.id === channelId) ?? null,
    );

    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
    queryClient.clear();
  });

  const wizardTree = (channelId: string | null, open: boolean) => (
    <QueryClientProvider client={queryClient}>
      <I18nProvider initialLocale="zh-CN">
        <ConsoleAddModelDialog
          open={open}
          channelId={channelId}
          onOpenChange={onOpenChange}
        />
      </I18nProvider>
    </QueryClientProvider>
  );

  const renderWizard = async (channelId: string | null = null, open = true) => {
    await act(async () => {
      root.render(wizardTree(channelId, open));
    });
    await tick();
  };

  const dialog = (): HTMLElement => {
    const found = document.querySelector<HTMLElement>(
      '[data-testid="add-model-dialog"]',
    );
    if (!found) throw new Error("wizard dialog not found");
    return found;
  };

  const has = (selector: string): boolean =>
    dialog().querySelector(selector) !== null;

  const text = (selector: string): string =>
    one<HTMLElement>(dialog(), selector).textContent ?? "";

  const value = (selector: string): string =>
    one<HTMLInputElement | HTMLSelectElement>(dialog(), selector).value;

  const checked = (selector: string): boolean =>
    one<HTMLInputElement>(dialog(), selector).checked;

  const click = async (selector: string) => {
    const el = one<HTMLElement>(dialog(), selector);
    await act(async () => {
      el.click();
    });
    await tick();
  };

  const type = async (selector: string, next: string) => {
    const el = one<HTMLInputElement | HTMLSelectElement>(dialog(), selector);
    await act(async () => {
      setValue(el, next);
    });
    await tick(2);
  };

  const activeStep = (): string | null =>
    dialog()
      .querySelector('[data-active="true"]')
      ?.getAttribute("data-testid") ?? null;

  /** 步骤 ①：新建一个 360 对话账号（填好密钥，点「下一步」）。 */
  const newChatAccount = async (vendor = "openai_chat|qihu") => {
    await type('[data-testid="wizard-vendor"]', vendor);
    if (has('[data-testid="wizard-new-account"]'))
      await click('[data-testid="wizard-new-account"]');
    if (has('[data-testid="wizard-secret"]'))
      await type('[data-testid="wizard-secret"]', "sk-test-key");
    await click('[data-testid="wizard-next"]');
  };

  const createdBodies = (): CapabilityBindingCreateBody[] =>
    mocks.api.createCapabilityBinding.mock.calls.map(
      ([body]) => body as CapabilityBindingCreateBody,
    );

  /** Radix Dialog 的两条「点外面关闭」路径（口径同重置密码弹窗的测试）。 */
  const pressEscape = async () => {
    await act(async () => {
      document.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
      );
    });
  };

  const pressOverlay = async () => {
    const overlay = one<HTMLElement>(
      document.body,
      "[data-slot='dialog-overlay']",
    );
    await act(async () => {
      overlay.dispatchEvent(
        new PointerEvent("pointerdown", {
          bubbles: true,
          cancelable: true,
          button: 0,
          pointerType: "mouse",
        }),
      );
    });
  };

  // ── 步骤 ① 账号 ─────────────────────────────────────────────────────────

  it("步骤 ①：默认复用同厂商的已有账号，选「新建一个账号」才要填端点与密钥", async () => {
    await renderWizard();
    expect(activeStep()).toBe("wizard-step-account");
    // 默认能力是「对话模型」，厂商默认选第一个（方舟）；切到 360 才命中已有账号
    await type('[data-testid="wizard-vendor"]', "openai_chat|qihu");
    expect(checked('[data-testid="wizard-reuse-c1"]')).toBe(true);
    expect(has('[data-testid="wizard-secret"]')).toBe(false);
    expect(has('[data-testid="wizard-endpoint"]')).toBe(false);

    await click('[data-testid="wizard-next"]');
    expect(mocks.api.createModelChannel).not.toHaveBeenCalled();
    expect(activeStep()).toBe("wizard-step-models");
    expect(text('[data-testid="wizard-account-summary"]')).toContain(
      "360 对话",
    );
  });

  it("步骤 ①：新建账号时端点预填预设默认值，密钥为空不能建渠道", async () => {
    await renderWizard();
    await type('[data-testid="wizard-vendor"]', "openai_chat|qihu");
    await click('[data-testid="wizard-new-account"]');
    expect(value('[data-testid="wizard-endpoint"]')).toBe(
      "https://api.360.cn/v1",
    );

    await click('[data-testid="wizard-next"]');
    expect(mocks.api.createModelChannel).not.toHaveBeenCalled();
    expect(text('[data-testid="wizard-account-error"]')).toBe(
      C.mwApiKeyRequired,
    );
  });

  it("步骤 ①：建渠道 → 存密钥 → 进步骤 ②；渠道名自动 = 预设-能力，密钥不进 DOM", async () => {
    await renderWizard();
    await newChatAccount();

    expect(mocks.api.createModelChannel).toHaveBeenCalledTimes(1);
    expect(mocks.api.createModelChannel.mock.calls[0]?.[0]).toEqual({
      name: "qihu-llm",
      protocol_family: "openai_chat",
      base_url: "https://api.360.cn/v1",
      auth_style: "bearer",
      preset: "qihu",
      enabled: true,
      extra_json: {},
      sort_order: 0,
    });
    expect(mocks.api.addModelChannelCredential).toHaveBeenCalledWith("c-new", {
      source: "encrypted",
      secret: "sk-test-key",
      label: "",
      activate: true,
    });
    expect(activeStep()).toBe("wizard-step-models");
    expect(document.body.textContent).not.toContain("sk-test-key");
  });

  it("步骤 ①：预设没有默认端点、且该协议族要探活时，端点必填", async () => {
    await renderWizard();
    // 没有同厂商的已有账号可复用 → 不出「复用 / 新建」单选，直接就是新建表单
    await type(
      '[data-testid="wizard-vendor"]',
      "openai_chat|openai_compatible",
    );
    expect(has('[data-testid="wizard-new-account"]')).toBe(false);
    expect(value('[data-testid="wizard-endpoint"]')).toBe("");
    await type('[data-testid="wizard-secret"]', "sk-test-key");

    await click('[data-testid="wizard-next"]');
    expect(mocks.api.createModelChannel).not.toHaveBeenCalled();
    expect(text('[data-testid="wizard-account-error"]')).toBe(
      C.mwEndpointRequired,
    );
  });

  it("步骤 ①：不用端点也不用密钥的接入方式（DuckDuckGo）直接建账号，不存密钥", async () => {
    await renderWizard();
    await type('[data-testid="wizard-capability"]', "search");
    await type('[data-testid="wizard-vendor"]', "ddg_search|ddg");
    await click('[data-testid="wizard-new-account"]');

    expect(has('[data-testid="wizard-secret"]')).toBe(false);
    expect(has('[data-testid="wizard-env"]')).toBe(false);
    expect(dialog().textContent).toContain(C.mwNoKeyNeeded);
    expect(dialog().textContent).toContain(C.mwEndpointOptional);

    await click('[data-testid="wizard-next"]');
    expect(mocks.api.createModelChannel).toHaveBeenCalledWith(
      expect.objectContaining({
        name: "ddg-search",
        protocol_family: "ddg_search",
        base_url: null,
        auth_style: "none",
        preset: "ddg",
      }),
    );
    expect(mocks.api.addModelChannelCredential).not.toHaveBeenCalled();
    expect(activeStep()).toBe("wizard-step-models");
  });

  it("步骤 ①：没有加密主密钥时只给环境变量名输入，并预填预设建议的变量名", async () => {
    forms = { ...forms, master_key_configured: false };
    await renderWizard();
    await type('[data-testid="wizard-vendor"]', "openai_chat|qihu");
    await click('[data-testid="wizard-new-account"]');

    expect(has('[data-testid="wizard-secret"]')).toBe(false);
    expect(value('[data-testid="wizard-env"]')).toBe("QIHU_API_KEY");
    expect(dialog().textContent).toContain(C.mwNoMasterKey);

    await click('[data-testid="wizard-next"]');
    expect(mocks.api.addModelChannelCredential).toHaveBeenCalledWith("c-new", {
      source: "env",
      env_var: "QIHU_API_KEY",
      label: "",
      activate: true,
    });
  });

  it("步骤 ①：渠道名被占用时依次试 -2…-5", async () => {
    mocks.api.createModelChannel.mockImplementation(
      async (body: { name: string }) => {
        if (body.name !== "qihu-llm-3")
          throw new ModelConfigApiError(
            409,
            `渠道名 ${body.name} 已被占用。`,
            "name_taken",
          );
        return makeChannel({ id: "c-new", name: body.name, version: 1 });
      },
    );
    await renderWizard();
    await newChatAccount();

    expect(
      mocks.api.createModelChannel.mock.calls.map(([body]) => body.name),
    ).toEqual(["qihu-llm", "qihu-llm-2", "qihu-llm-3"]);
    expect(activeStep()).toBe("wizard-step-models");
  });

  it("步骤 ①：-2…-5 都冲突时显示后端原话，并把焦点放到「账号名称」", async () => {
    mocks.api.createModelChannel.mockRejectedValue(
      new ModelConfigApiError(
        409,
        "渠道名 'qihu-llm' 已被占用。",
        "name_taken",
      ),
    );
    await renderWizard();
    await newChatAccount();

    expect(text('[data-testid="wizard-account-error"]')).toBe(
      "渠道名 'qihu-llm' 已被占用。",
    );
    expect(mocks.api.addModelChannelCredential).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(
      one(dialog(), '[data-testid="wizard-account-name"]'),
    );
    expect(activeStep()).toBe("wizard-step-account");
  });

  it("步骤 ①：密钥没存上时留在 ①，「重试保存密钥」不会再建渠道", async () => {
    mocks.api.addModelChannelCredential.mockRejectedValueOnce(
      new ModelConfigApiError(422, "缺少加密主密钥。", "credential_missing"),
    );
    await renderWizard();
    await newChatAccount();

    expect(activeStep()).toBe("wizard-step-account");
    expect(text('[data-testid="wizard-key-error"]')).toBe(
      C.mwAccountCreatedKeyFailed("缺少加密主密钥。"),
    );
    expect(mocks.api.createModelChannel).toHaveBeenCalledTimes(1);

    await click('[data-testid="wizard-retry-key"]');
    expect(mocks.api.addModelChannelCredential).toHaveBeenCalledTimes(2);
    expect(mocks.api.createModelChannel).toHaveBeenCalledTimes(1);
    expect(activeStep()).toBe("wizard-step-models");
  });

  it("步骤 ①：密钥没存上时「停用这个账号」会停用刚建的渠道并关闭向导", async () => {
    mocks.api.addModelChannelCredential.mockRejectedValueOnce(
      new ModelConfigApiError(422, "缺少加密主密钥。", "credential_missing"),
    );
    await renderWizard();
    await newChatAccount();
    await click('[data-testid="wizard-disable-account"]');

    expect(mocks.api.disableModelChannel).toHaveBeenCalledWith(
      "c-new",
      1,
      false,
    );
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("步骤 ①：密钥没存上时只剩「重试保存密钥」与「停用这个账号」，Esc 与点遮罩关不掉向导", async () => {
    mocks.api.addModelChannelCredential.mockRejectedValueOnce(
      new ModelConfigApiError(422, "缺少加密主密钥。", "credential_missing"),
    );
    await renderWizard();
    await newChatAccount();

    expect(has('[data-testid="wizard-key-error"]')).toBe(true);
    // 账号已经启用、只是没密钥：直接关掉会留下一个启用着但没有密钥的账号
    expect(has('[data-testid="wizard-cancel"]')).toBe(false);
    await pressEscape();
    await pressOverlay();
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(activeStep()).toBe("wizard-step-account");
  });

  it("步骤 ①：鉴权方式选 header 时必须填鉴权头名，并写进 extra_json", async () => {
    await renderWizard();
    await type('[data-testid="wizard-vendor"]', "openai_chat|qihu");
    await click('[data-testid="wizard-new-account"]');
    await type('[data-testid="wizard-secret"]', "sk-test-key");
    await click('[data-testid="wizard-advanced"]');
    await type('[data-testid="wizard-auth-style"]', "header");

    await click('[data-testid="wizard-next"]');
    expect(mocks.api.createModelChannel).not.toHaveBeenCalled();
    expect(text('[data-testid="wizard-account-error"]')).toBe(
      C.mwAuthHeaderRequired,
    );

    await type('[data-testid="wizard-auth-header"]', "X-Api-Key");
    await click('[data-testid="wizard-next"]');
    expect(mocks.api.createModelChannel).toHaveBeenCalledWith(
      expect.objectContaining({
        auth_style: "header",
        extra_json: { auth_header_name: "X-Api-Key" },
      }),
    );
  });

  it("步骤 ①：能力没有可用接入方式时给出说明并禁用「下一步」", async () => {
    await renderWizard();
    await type('[data-testid="wizard-capability"]', "ocr");

    expect(text('[data-testid="wizard-no-vendor"]')).toBe(C.mwNoVendor);
    expect(
      one<HTMLButtonElement>(dialog(), '[data-testid="wizard-next"]').disabled,
    ).toBe(true);
    expect(mocks.api.createModelChannel).not.toHaveBeenCalled();
  });

  // ── 步骤 ② 入口 ─────────────────────────────────────────────────────────

  it("从账号卡片进来：跳过步骤 ①，直接给这个账号加模型", async () => {
    await renderWizard("c1");
    expect(activeStep()).toBe("wizard-step-models");
    expect(text('[data-testid="wizard-account-summary"]')).toContain(
      "360 对话",
    );
    expect(has('[data-testid="wizard-vendor"]')).toBe(false);
  });

  it("从账号卡片进来但账号已不在列表里：给错误与返回入口，不停在「加载中」", async () => {
    await renderWizard("c-missing");

    expect(has('[data-testid="wizard-account-missing"]')).toBe(true);
    expect(text('[data-testid="wizard-account-missing"]')).toBe(
      C.mwAccountMissing,
    );
    expect(has('[data-testid="wizard-account-summary"]')).toBe(false);

    await click('[data-testid="wizard-back-to-account"]');
    expect(activeStep()).toBe("wizard-step-account");
    expect(has('[data-testid="wizard-vendor"]')).toBe(true);
  });

  it("账号的协议族支持多个能力时显示能力选择；单能力账号不显示", async () => {
    await renderWizard("c-ark");
    const select = one<HTMLSelectElement>(
      dialog(),
      '[data-testid="wizard-capability-2"]',
    );
    expect([...select.options].map((option) => option.textContent)).toEqual([
      "生图",
      "生视频",
    ]);

    await type('[data-testid="wizard-capability-2"]', "video");
    expect(
      [...dialog().querySelectorAll('[data-testid^="wizard-slot-group-"]')].map(
        (el) => el.getAttribute("data-testid"),
      ),
    ).toEqual(["wizard-slot-group-ark", "wizard-slot-group-qihu"]);

    await renderWizard("c1");
    expect(has('[data-testid="wizard-capability-2"]')).toBe(false);
  });

  it("步骤 ②：默认能力 = 步骤 ① 选的能力；选「生视频」不会落到「生图」", async () => {
    await renderWizard();
    await type('[data-testid="wizard-capability"]', "video");
    await type('[data-testid="wizard-vendor"]', "qihu_unified|qihu");
    if (has('[data-testid="wizard-new-account"]'))
      await click('[data-testid="wizard-new-account"]');
    if (has('[data-testid="wizard-secret"]'))
      await type('[data-testid="wizard-secret"]', "sk-test-key");
    await click('[data-testid="wizard-next"]');

    expect(activeStep()).toBe("wizard-step-models");
    expect(mocks.api.createModelChannel.mock.calls[0]?.[0]).toMatchObject({
      name: "qihu-video",
      protocol_family: "qihu_unified",
      preset: "qihu",
    });
    expect(value('[data-testid="wizard-capability-2"]')).toBe("video");

    await click('[data-testid="wizard-slot-seedance"]');
    await click('[data-testid="wizard-save"]');
    expect(createdBodies()).toHaveLength(1);
    expect(createdBodies()[0]).toMatchObject({
      capability: "video",
      channel_id: "c-new",
      upstream_model: "bytedance/seedance-2-0",
      params: { provider: "seedance" },
    });
  });

  // ── 步骤 ② 对话：模型列表 ───────────────────────────────────────────────

  it("步骤 ②（对话）：拉列表 → 多选；全库已占用的 id 标「已添加」并禁选", async () => {
    await renderWizard("c1");
    expect(mocks.api.fetchChannelModels).not.toHaveBeenCalled();
    await click('[data-testid="wizard-fetch-models"]');
    expect(mocks.api.fetchChannelModels).toHaveBeenCalledWith("c1");

    expect(
      one<HTMLInputElement>(
        dialog(),
        '[data-testid="wizard-model-gpt-4o"] input',
      ).disabled,
    ).toBe(true);
    expect(text('[data-testid="wizard-model-gpt-4o"]')).toContain(
      C.mwAlreadyAdded("gpt-4o", "360 对话", false),
    );
    // 占用者在本账号、已停用（绑在停用渠道上）
    expect(
      one<HTMLInputElement>(
        dialog(),
        '[data-testid="wizard-model-deepseek-chat"] input',
      ).disabled,
    ).toBe(true);
    expect(text('[data-testid="wizard-model-deepseek-chat"]')).toContain(
      C.mwAlreadyAdded("deepseek-chat", "DeepSeek 对话（停用）", true),
    );
    expect(
      one<HTMLInputElement>(
        dialog(),
        '[data-testid="wizard-model-qwen-max"] input',
      ).disabled,
    ).toBe(false);

    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-model-kimi-k2"] input');
    expect(
      one<HTMLInputElement>(
        dialog(),
        '[data-testid="wizard-model-qwen-max"] input',
      ).checked,
    ).toBe(true);

    // 搜索只在客户端过滤，不重拉
    await type('[data-testid="wizard-model-search"]', "kimi");
    expect(has('[data-testid="wizard-model-qwen-max"]')).toBe(false);
    expect(has('[data-testid="wizard-model-kimi-k2"]')).toBe(true);
    expect(mocks.api.fetchChannelModels).toHaveBeenCalledTimes(1);
  });

  it("步骤 ②（对话）：列表每次打开向导只拉一次，在途时按钮置灰", async () => {
    let release: ((value: unknown) => void) | undefined;
    mocks.api.fetchChannelModels.mockImplementation(
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    );
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');

    expect(
      one<HTMLButtonElement>(dialog(), '[data-testid="wizard-fetch-models"]')
        .disabled,
    ).toBe(true);
    await act(async () => {
      release?.({
        models: ["m1"],
        endpoint: "https://api.360.cn/v1/models",
        duration_ms: 5,
        truncated: false,
      });
    });
    await tick();

    expect(mocks.api.fetchChannelModels).toHaveBeenCalledTimes(1);
    expect(has('[data-testid="wizard-fetch-models"]')).toBe(false);
    expect(has('[data-testid="wizard-model-m1"]')).toBe(true);
  });

  it("步骤 ②（对话）：拉不到列表时提示原因并只保留手动输入", async () => {
    mocks.api.fetchChannelModels.mockRejectedValue(
      new ModelConfigApiError(502, "上游返回 401", "models_list_failed"),
    );
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');

    expect(text('[data-testid="wizard-fetch-error"]')).toBe(
      C.mwFetchFailed("上游返回 401"),
    );
    expect(has('[data-testid="wizard-models-list"]')).toBe(false);

    await type('[data-testid="wizard-manual-id"]', "my-model");
    await click('[data-testid="wizard-manual-add"]');
    expect(has('[data-testid="wizard-manual-my-model"]')).toBe(true);
    // 没拉到列表就无从比对，不出「不在列表里」的黄字
    expect(has('[data-testid="wizard-manual-not-in-list"]')).toBe(false);
  });

  it("步骤 ②（对话）：手动填的 id 不在列表里 → 黄字提示，仍可保存", async () => {
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await type('[data-testid="wizard-manual-id"]', "my-model");
    await click('[data-testid="wizard-manual-add"]');

    expect(text('[data-testid="wizard-manual-not-in-list"]')).toBe(
      C.mwNotInList,
    );
    await click('[data-testid="wizard-save"]');
    expect(createdBodies().map((body) => body.upstream_model)).toEqual([
      "my-model",
    ]);
  });

  it("步骤 ②（对话）：手动填的 id 已被占用 → 红字，不加入选中", async () => {
    await renderWizard("c1");
    await type('[data-testid="wizard-manual-id"]', "gpt-4o");
    await click('[data-testid="wizard-manual-add"]');

    expect(text('[data-testid="wizard-manual-taken"]')).toBe(
      C.mwManualTaken("gpt-4o", "360 对话"),
    );
    expect(has('[data-testid="wizard-manual-gpt-4o"]')).toBe(false);

    await click('[data-testid="wizard-save"]');
    expect(mocks.api.createCapabilityBinding).not.toHaveBeenCalled();
    expect(text('[data-testid="wizard-form-error"]')).toBe(
      C.mwSelectAtLeastOne,
    );
  });

  it("步骤 ②（对话）：命中「已被占用」后改输入框，红字当场消失", async () => {
    await renderWizard("c1");
    await type('[data-testid="wizard-manual-id"]', "gpt-4o");
    await click('[data-testid="wizard-manual-add"]');
    expect(has('[data-testid="wizard-manual-taken"]')).toBe(true);

    // 红字说的是上一个 id：输入框一改就该失效，不该留到下一次提交
    await type('[data-testid="wizard-manual-id"]', "my-model");
    expect(has('[data-testid="wizard-manual-taken"]')).toBe(false);

    await click('[data-testid="wizard-manual-add"]');
    expect(has('[data-testid="wizard-manual-my-model"]')).toBe(true);
  });

  it("步骤 ②（对话）：手动填的 id 含空白 → 红字，不加入选中；改成不带空白的 id 才加入", async () => {
    await renderWizard("c1");
    await type('[data-testid="wizard-manual-id"]', "gpt 4o");
    await click('[data-testid="wizard-manual-add"]');

    expect(text('[data-testid="wizard-manual-invalid"]')).toBe(
      C.mwModelIdSpace,
    );
    expect(has('[data-testid="wizard-manual-gpt 4o"]')).toBe(false);

    await type('[data-testid="wizard-manual-id"]', "my-model");
    await click('[data-testid="wizard-manual-add"]');
    expect(has('[data-testid="wizard-manual-invalid"]')).toBe(false);
    expect(has('[data-testid="wizard-manual-my-model"]')).toBe(true);
  });

  it("步骤 ②（对话）：列表里带空白的 id 保存前拦下，不发建绑定请求", async () => {
    mocks.api.fetchChannelModels.mockResolvedValue({
      models: ["weird id", "qwen-max"],
      endpoint: "https://api.360.cn/v1/models",
      duration_ms: 42,
      truncated: false,
    });
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-weird id"] input');
    await click('[data-testid="wizard-save"]');

    expect(mocks.api.createCapabilityBinding).not.toHaveBeenCalled();
    expect(text('[data-testid="wizard-form-error"]')).toBe(C.mwModelIdSpace);
  });

  // ── 步骤 ② 非对话 ───────────────────────────────────────────────────────

  it("步骤 ②：`model_is_label` 的组合不显示上游模型输入，名称自动 = 组合标签", async () => {
    await renderWizard("c-ddg");
    expect(has('[data-testid="wizard-upstream-model"]')).toBe(false);

    await click('[data-testid="wizard-save"]');
    expect(mocks.api.createCapabilityBinding).toHaveBeenCalledWith(
      expect.objectContaining({
        channel_id: "c-ddg",
        capability: "search",
        name: "DuckDuckGo 搜索",
        upstream_model: "DuckDuckGo 搜索",
        enabled: true,
        visible_to_users: false,
      }),
    );
  });

  it("步骤 ②：360 智搜 / 360 网页分析显示上游模型 id 输入，提示取组合 notes", async () => {
    await renderWizard("c-search");
    expect(has('[data-testid="wizard-upstream-model"]')).toBe(true);
    expect(dialog().textContent).toContain("按接口档位计费");

    await click('[data-testid="wizard-save"]');
    expect(mocks.api.createCapabilityBinding).not.toHaveBeenCalled();
    expect(text('[data-testid="wizard-form-error"]')).toBe(C.mwModelRequired);

    await type('[data-testid="wizard-upstream-model"]', "aiso-pro-2");
    await click('[data-testid="wizard-save"]');
    expect(mocks.api.createCapabilityBinding).toHaveBeenCalledWith(
      expect.objectContaining({
        name: "aiso-pro-2",
        upstream_model: "aiso-pro-2",
      }),
    );

    await renderWizard("c-browser");
    expect(has('[data-testid="wizard-upstream-model"]')).toBe(true);
    expect(dialog().textContent).toContain("上游模型填用来读网页的对话模型 id");
  });

  it("步骤 ②：上游模型 id 含空白时保存前拦下，不发建绑定请求", async () => {
    await renderWizard("c-search");
    await type('[data-testid="wizard-upstream-model"]', "aiso pro");
    await click('[data-testid="wizard-save"]');

    expect(mocks.api.createCapabilityBinding).not.toHaveBeenCalled();
    expect(text('[data-testid="wizard-form-error"]')).toBe(C.mwModelIdSpace);
  });

  it("步骤 ②（生图）：槽位按厂商分组；已占用的、与账号密钥来源不符的置灰并说明原因", async () => {
    await renderWizard("c-ark");
    expect(
      [...dialog().querySelectorAll('[data-testid^="wizard-slot-group-"]')].map(
        (el) => el.getAttribute("data-testid"),
      ),
    ).toEqual([
      "wizard-slot-group-ark",
      "wizard-slot-group-qihu",
      "wizard-slot-group-dashscope",
    ]);

    expect(
      one<HTMLInputElement>(dialog(), '[data-testid="wizard-slot-seedream"]')
        .disabled,
    ).toBe(true);
    expect(text('[data-testid="wizard-slot-hint-seedream"]')).toContain(
      C.mwSlotOccupied("Seedream 字节直连"),
    );
    expect(
      one<HTMLInputElement>(
        dialog(),
        '[data-testid="wizard-slot-seedream-360"]',
      ).disabled,
    ).toBe(true);
    expect(text('[data-testid="wizard-slot-hint-seedream-360"]')).toContain(
      C.mwSlotVendorMismatch("火山方舟"),
    );
    expect(text('[data-testid="wizard-slot-hint-dashscope"]')).toContain(
      C.mwSlotNoEndpoint,
    );

    // 方舟账号唯一可用的槽位已被占：没得选，保存时拦下
    await click('[data-testid="wizard-save"]');
    expect(mocks.api.createCapabilityBinding).not.toHaveBeenCalled();
    expect(text('[data-testid="wizard-form-error"]')).toBe(C.mwSlotRequired);
  });

  it("步骤 ②（生图）：预设不是 ark / qihu 时不过滤厂商，但写明密钥写进哪个字段", async () => {
    // 槽位占用是全局的（同一能力下启用且账号启用的绑定占了同一个 params.provider），
    // 先把占着 seedream 的那条挪走，否则这个账号上 seedream 本来就该置灰
    bindings = bindings.filter((binding) => binding.id !== "b3");
    await renderWizard("c-oc-image");
    expect(
      one<HTMLInputElement>(dialog(), '[data-testid="wizard-slot-seedream"]')
        .disabled,
    ).toBe(false);
    expect(
      one<HTMLInputElement>(dialog(), '[data-testid="wizard-slot-dashscope"]')
        .disabled,
    ).toBe(false);
    expect(text('[data-testid="wizard-slot-hint-seedream"]')).toContain(
      C.mwSlotCredential("ark_api_key"),
    );
    expect(has('[data-testid="wizard-slot-hint-seedream"]')).toBe(true);
    expect(
      dialog().querySelector('[data-testid="wizard-slot-hint-seedream"]')
        ?.textContent,
    ).not.toContain(C.mwSlotVendorMismatch("OpenAI 兼容网关"));
  });

  it("步骤 ②（生图）：可编辑槽位预填 default_model，可改", async () => {
    bindings = bindings.filter((binding) => binding.id !== "b3");
    await renderWizard("c-ark");
    await click('[data-testid="wizard-slot-seedream"]');

    const input = one<HTMLInputElement>(
      dialog(),
      '[data-testid="wizard-upstream-model"]',
    );
    expect(input.value).toBe("doubao-seedream-5-0-pro-260628");
    expect(input.readOnly).toBe(false);

    await type('[data-testid="wizard-upstream-model"]', "doubao-seedream-x");
    await click('[data-testid="wizard-save"]');
    expect(mocks.api.createCapabilityBinding).toHaveBeenCalledWith(
      expect.objectContaining({
        upstream_model: "doubao-seedream-x",
        params: { provider: "seedream" },
      }),
    );
  });

  it("步骤 ②（生图）：模型写死的槽位输入框只读并预填 fixed_model", async () => {
    await renderWizard("c-qihu-unified");
    await click('[data-testid="wizard-slot-gpt-image-2"]');

    const input = one<HTMLInputElement>(
      dialog(),
      '[data-testid="wizard-upstream-model"]',
    );
    expect(input.value).toBe("openai/gpt-image-2");
    expect(input.readOnly).toBe(true);
    expect(text('[data-testid="wizard-slot-hint-gpt-image-2"]')).toContain(
      C.mwSlotFixedModel,
    );

    await click('[data-testid="wizard-save"]');
    expect(mocks.api.createCapabilityBinding).toHaveBeenCalledWith(
      expect.objectContaining({
        name: "openai/gpt-image-2",
        upstream_model: "openai/gpt-image-2",
        params: { provider: "gpt-image-2" },
      }),
    );
  });

  it("步骤 ②（生图）：通义万相槽位不用渠道端点，模型 id 预填槽位 id 并说明", async () => {
    await renderWizard("c-oc-image");
    await click('[data-testid="wizard-slot-dashscope"]');

    const input = one<HTMLInputElement>(
      dialog(),
      '[data-testid="wizard-upstream-model"]',
    );
    expect(input.value).toBe("dashscope");
    expect(input.readOnly).toBe(true);
    expect(text('[data-testid="wizard-slot-hint-dashscope"]')).toContain(
      C.mwSlotNoEndpoint,
    );
    expect(text('[data-testid="wizard-slot-hint-dashscope"]')).toContain(
      C.mwSlotCredential("dashscope_api_key"),
    );
    expect(dialog().textContent).toContain(C.mwSlotIdHint);
  });

  it("步骤 ②（语音合成）：必填参数用裁剪后的子 schema 渲染；上架开关默认关", async () => {
    await renderWizard("c-tts");
    expect(
      has(
        '[data-testid="wizard-required-params"] [data-testid="mc-param-gender"]',
      ),
    ).toBe(true);
    // 非必填参数只在「高级选项」里
    expect(
      has(
        '[data-testid="wizard-required-params"] [data-testid="mc-param-locale"]',
      ),
    ).toBe(false);
    expect(checked('[data-testid="wizard-tts-visible"]')).toBe(false);

    await type('[data-testid="wizard-upstream-model"]', "zh_female_vv");
    await type(
      '[data-testid="wizard-required-params"] [data-testid="mc-param-gender"] select',
      "female",
    );
    await click('[data-testid="wizard-save"]');

    expect(mocks.api.createCapabilityBinding).toHaveBeenCalledWith({
      channel_id: "c-tts",
      capability: "tts",
      name: "zh_female_vv",
      upstream_model: "zh_female_vv",
      params: { gender: "female" },
      enabled: true,
      visible_to_users: false,
    });
    expect(mocks.api.probeModelChannel).not.toHaveBeenCalled();
    expect(mocks.toast.success).toHaveBeenCalledWith(
      expect.stringContaining(C.mwNoteTts),
    );
  });

  // ── 保存序列 ────────────────────────────────────────────────────────────

  it("保存（对话）：先停用建出 → 渠道探活一次 → 通过才逐条启用", async () => {
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-model-gpt-4o-mini"] input');
    await click('[data-testid="wizard-save"]');

    expect(createdBodies()).toEqual([
      {
        channel_id: "c1",
        capability: "llm",
        name: "qwen-max",
        upstream_model: "qwen-max",
        params: {
          display_name: "qwen-max",
          modes: ["flash", "standard", "ultra"],
        },
        enabled: false,
      },
      {
        channel_id: "c1",
        capability: "llm",
        name: "gpt-4o-mini",
        upstream_model: "gpt-4o-mini",
        params: {
          display_name: "gpt-4o-mini",
          modes: ["flash", "standard", "ultra"],
        },
        enabled: false,
      },
    ]);
    expect(mocks.api.probeModelChannel).toHaveBeenCalledTimes(1);
    expect(mocks.api.probeModelChannel).toHaveBeenCalledWith("c1");
    expect(mocks.api.patchCapabilityBinding.mock.calls).toEqual([
      ["b-new-1", { version: 1, enabled: true }],
      ["b-new-2", { version: 1, enabled: true }],
    ]);
    expect(mocks.toast.success).toHaveBeenCalledWith(
      expect.stringContaining(C.mwAdded(2)),
    );
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("保存（对话）：可见档位默认三档全勾；只选一个时高级选项可改注册名与显示名", async () => {
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-advanced"]');

    expect(checked('[data-testid="wizard-chat-modes-flash"]')).toBe(true);
    expect(checked('[data-testid="wizard-chat-modes-standard"]')).toBe(true);
    expect(checked('[data-testid="wizard-chat-modes-ultra"]')).toBe(true);

    await type('[data-testid="wizard-chat-name"]', "qwen-max-team");
    await type('[data-testid="wizard-chat-display-name"]', "通义千问 Max");
    await click('[data-testid="wizard-save"]');
    expect(createdBodies()).toEqual([
      {
        channel_id: "c1",
        capability: "llm",
        name: "qwen-max-team",
        upstream_model: "qwen-max",
        params: {
          display_name: "通义千问 Max",
          modes: ["flash", "standard", "ultra"],
        },
        enabled: false,
      },
    ]);
  });

  it("保存（对话）：选多个模型时不显示单个注册名 / 显示名", async () => {
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-model-kimi-k2"] input');
    await click('[data-testid="wizard-advanced"]');

    expect(has('[data-testid="wizard-chat-name"]')).toBe(false);
    expect(has('[data-testid="wizard-chat-display-name"]')).toBe(false);
    expect(dialog().textContent).toContain(C.mwChatMultiHint);
  });

  it("保存（对话）：自动注册名把斜杠换成 -，截到 64；重名加 -预设，仍重名加 -2", async () => {
    const long = `m${"x".repeat(80)}`;
    // 上游模型 id 不能带空白（后端 422，见上面的保存前拦截用例）：用连续两个斜杠凑「清洗后撞名」
    const ids = ["a/b", "a//b", "a-b", "a-b-qihu", long];
    mocks.api.fetchChannelModels.mockResolvedValue({
      models: ids,
      endpoint: "https://api.360.cn/v1/models",
      duration_ms: 5,
      truncated: false,
    });
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    for (const id of ids) {
      await click(`[data-testid="wizard-model-${id}"] input`);
    }
    await click('[data-testid="wizard-save"]');

    expect(createdBodies().map((body) => body.name)).toEqual([
      "a-b",
      // 「a//b」与「a/b」撞名 → 追加 -预设
      "a-b-qihu",
      // 「a-b」两条路都撞 → 仍重名加 -2
      "a-b-qihu-2",
      // 「a-b-qihu」撞上别人派生出来的名字 → 自己再追加 -预设
      "a-b-qihu-qihu",
      long.slice(0, 64),
    ]);
  });

  it("保存（对话）：`model_taken` 标成失败且不重试，其余失败项可重试", async () => {
    let miniAttempts = 0;
    mocks.api.createCapabilityBinding.mockImplementation(
      async (body: CapabilityBindingCreateBody) => {
        if (body.upstream_model === "qwen-max")
          throw new ModelConfigApiError(
            409,
            "provider model 'qwen-max' 已被绑定 'qwen-max' 使用；同一 model 不能挂两个注册名。",
            "model_taken",
          );
        miniAttempts += 1;
        if (miniAttempts === 1)
          throw new ModelConfigApiError(500, "数据库超时。");
        createdCount += 1;
        const binding = makeBinding({
          id: `b-new-${createdCount}`,
          name: body.name,
          upstream_model: body.upstream_model,
          enabled: false,
          priority: 10 + createdCount,
        });
        bindings = [...bindings, binding];
        return binding;
      },
    );
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-model-gpt-4o-mini"] input');
    await click('[data-testid="wizard-save"]');

    expect(text('[data-testid="wizard-failed-qwen-max"]')).toContain(
      "已被绑定 'qwen-max' 使用",
    );
    expect(text('[data-testid="wizard-failed-gpt-4o-mini"]')).toContain(
      "数据库超时。",
    );
    expect(mocks.api.probeModelChannel).not.toHaveBeenCalled();
    expect(onOpenChange).not.toHaveBeenCalled();

    await click('[data-testid="wizard-retry-failed"]');
    expect(
      createdBodies().filter((body) => body.upstream_model === "qwen-max"),
    ).toHaveLength(1);
    expect(
      createdBodies().filter((body) => body.upstream_model === "gpt-4o-mini"),
    ).toHaveLength(2);
    // 重试的那条建成并启用；`model_taken` 那条留在结果里等管理员处置
    expect(has('[data-testid="wizard-created-gpt-4o-mini"]')).toBe(true);
    expect(text('[data-testid="wizard-failed-qwen-max"]')).toContain(
      C.mwNotRetryable,
    );
    expect(has('[data-testid="wizard-retry-failed"]')).toBe(false);
    expect(onOpenChange).not.toHaveBeenCalled();
  });

  it("保存（对话）：注册名撞名（`name_taken`）标成失败且不重试——重试只会用同一个名字再撞一次", async () => {
    mocks.api.createCapabilityBinding.mockRejectedValue(
      new ModelConfigApiError(
        409,
        "注册名 'qwen-max' 已被另一条对话模型绑定占用。",
        "name_taken",
      ),
    );
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-save"]');

    expect(text('[data-testid="wizard-failed-qwen-max"]')).toContain(
      "已被另一条对话模型绑定占用",
    );
    // 撞的是注册名：提示换注册名，而不是换 id
    expect(text('[data-testid="wizard-failed-qwen-max"]')).toContain(
      C.mwNameNotRetryable,
    );
    expect(text('[data-testid="wizard-failed-qwen-max"]')).not.toContain(
      C.mwNotRetryable,
    );
    expect(has('[data-testid="wizard-retry-failed"]')).toBe(false);
    expect(mocks.api.probeModelChannel).not.toHaveBeenCalled();
    expect(onOpenChange).not.toHaveBeenCalled();
  });

  it("保存（对话）：422 校验失败标成不可重试并给通用提示——重发同一请求体只会再被拒", async () => {
    mocks.api.createCapabilityBinding.mockRejectedValue(
      new ModelConfigApiError(
        422,
        "上游模型 / 音色 id 不能为空、最长 128 个字符；模型与音色 id 不能含空白。",
        "invalid_upstream_model",
      ),
    );
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-save"]');

    expect(text('[data-testid="wizard-failed-qwen-max"]')).toContain(
      "模型与音色 id 不能含空白",
    );
    expect(text('[data-testid="wizard-failed-qwen-max"]')).toContain(
      C.mwRequestRejected,
    );
    expect(has('[data-testid="wizard-retry-failed"]')).toBe(false);
    expect(mocks.api.probeModelChannel).not.toHaveBeenCalled();
  });

  it("保存（对话）：429 限流、5xx 与网络错误仍可重试（确认不回归）", async () => {
    mocks.api.createCapabilityBinding.mockImplementation(
      async (body: CapabilityBindingCreateBody) => {
        if (body.upstream_model === "qwen-max")
          throw new ModelConfigApiError(429, "操作太频繁，请稍后再试。");
        if (body.upstream_model === "kimi-k2")
          throw new TypeError("Failed to fetch");
        throw new ModelConfigApiError(503, "上游暂时不可用。");
      },
    );
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-model-gpt-4o-mini"] input');
    await click('[data-testid="wizard-model-kimi-k2"] input');
    await click('[data-testid="wizard-save"]');

    expect(text('[data-testid="wizard-failed-qwen-max"]')).toContain(
      "操作太频繁",
    );
    expect(text('[data-testid="wizard-failed-gpt-4o-mini"]')).toContain(
      "上游暂时不可用",
    );
    // 非 API 错误（网络断开）没有后端原话：显示通用保存失败文案
    expect(text('[data-testid="wizard-failed-kimi-k2"]')).toContain(
      C.mcSaveError,
    );
    expect(has('[data-testid="wizard-retry-failed"]')).toBe(true);
    for (const key of ["qwen-max", "gpt-4o-mini", "kimi-k2"]) {
      expect(text(`[data-testid="wizard-failed-${key}"]`)).not.toContain(
        C.mwRequestRejected,
      );
    }
  });

  it("保存（对话）：401 / 403 属会话与授权态，仍可重试——不是请求体的问题", async () => {
    mocks.api.createCapabilityBinding.mockImplementation(
      async (body: CapabilityBindingCreateBody) => {
        if (body.upstream_model === "qwen-max")
          throw new ModelConfigApiError(403, "没有权限执行该操作。");
        throw new ModelConfigApiError(401, "登录已过期，请重新登录。");
      },
    );
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-model-gpt-4o-mini"] input');
    await click('[data-testid="wizard-save"]');

    expect(text('[data-testid="wizard-failed-qwen-max"]')).toContain(
      "没有权限",
    );
    expect(text('[data-testid="wizard-failed-gpt-4o-mini"]')).toContain(
      "登录已过期",
    );
    expect(has('[data-testid="wizard-retry-failed"]')).toBe(true);
    for (const key of ["qwen-max", "gpt-4o-mini"]) {
      expect(text(`[data-testid="wizard-failed-${key}"]`)).not.toContain(
        C.mwRequestRejected,
      );
    }
  });

  it("保存（对话）：手填注册名撞上已有绑定时当场拦下，不发建绑定请求", async () => {
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-advanced"]');
    // 清洗后（空白 → -）与已有绑定的注册名「gpt-4o」相同
    await type('[data-testid="wizard-chat-name"]', "gpt 4o");
    await click('[data-testid="wizard-save"]');

    expect(text('[data-testid="wizard-form-error"]')).toBe(
      C.mwChatNameTaken("gpt-4o"),
    );
    expect(mocks.api.createCapabilityBinding).not.toHaveBeenCalled();
    expect(has('[data-testid="wizard-result"]')).toBe(false);

    // 换一个没被占用的名字就能存
    await type('[data-testid="wizard-chat-name"]', "qwen-max-team");
    await click('[data-testid="wizard-save"]');
    expect(createdBodies().map((body) => body.name)).toEqual(["qwen-max-team"]);
  });

  it("保存（对话）：手填注册名按自动名口径清洗——空白与斜杠换成 -", async () => {
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-advanced"]');
    await type('[data-testid="wizard-chat-name"]', "team a/b");
    await click('[data-testid="wizard-save"]');

    expect(createdBodies().map((body) => body.name)).toEqual(["team-a-b"]);
  });

  it("保存（对话）：手填注册名超长截到 64（后端绑定名上限）", async () => {
    const long = `t${"x".repeat(80)}`;
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-advanced"]');
    await type('[data-testid="wizard-chat-name"]', long);
    await click('[data-testid="wizard-save"]');

    expect(createdBodies().map((body) => body.name)).toEqual([
      long.slice(0, 64),
    ]);
  });

  it("保存（对话）：模型 id 超过 64 字符时默认显示名截到 64（后端 display_name 上限）", async () => {
    const long = `m${"x".repeat(80)}`;
    mocks.api.fetchChannelModels.mockResolvedValue({
      models: [long],
      endpoint: "https://api.360.cn/v1/models",
      duration_ms: 5,
      truncated: false,
    });
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click(`[data-testid="wizard-model-${long}"] input`);
    await click('[data-testid="wizard-save"]');

    const body = createdBodies()[0];
    expect(body?.upstream_model).toBe(long);
    expect(body?.params?.display_name).toBe(long.slice(0, 64));
  });

  it("保存（对话）：显示名输入框限 64 字符，超长输入按 64 截断", async () => {
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-advanced"]');
    expect(
      one<HTMLInputElement>(
        dialog(),
        '[data-testid="wizard-chat-display-name"]',
      ).maxLength,
    ).toBe(64);

    await type('[data-testid="wizard-chat-display-name"]', "显".repeat(70));
    await click('[data-testid="wizard-save"]');
    expect(createdBodies()[0]?.params?.display_name).toBe("显".repeat(64));
  });

  it("保存（对话）：探活未通过时保持停用并给重试；重试时再探活，通过才启用", async () => {
    mocks.api.probeModelChannel.mockResolvedValueOnce({
      ok: false,
      probe_status: "fail",
      http_status: 401,
      duration_ms: 30,
      error: "上游返回 401",
      estimated_cost: null,
      estimated_cost_currency: null,
    });
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-save"]');

    expect(mocks.api.patchCapabilityBinding).not.toHaveBeenCalled();
    expect(text('[data-testid="wizard-disabled-qwen-max"]')).toContain(
      C.mcProbeFailed("上游返回 401"),
    );
    expect(onOpenChange).not.toHaveBeenCalled();

    await click('[data-testid="wizard-retry-failed"]');
    expect(mocks.api.probeModelChannel).toHaveBeenCalledTimes(2);
    expect(mocks.api.patchCapabilityBinding).toHaveBeenCalledWith("b-new-1", {
      version: 1,
      enabled: true,
    });
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("保存（对话）：探活撞冷却时等 10.5 秒自动重试一次", async () => {
    mocks.api.probeModelChannel
      .mockRejectedValueOnce(
        new ModelConfigApiError(
          429,
          "探活太频繁，请 10 秒后再试。",
          "probe_cooldown",
        ),
      )
      .mockResolvedValueOnce({
        ok: true,
        probe_status: "pass",
        http_status: 200,
        duration_ms: 80,
        error: null,
        estimated_cost: null,
        estimated_cost_currency: null,
      });
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');

    vi.useFakeTimers();
    try {
      const save = one<HTMLButtonElement>(
        dialog(),
        '[data-testid="wizard-save"]',
      );
      await act(async () => {
        save.click();
      });
      await flush();
      expect(mocks.api.probeModelChannel).toHaveBeenCalledTimes(1);
      expect(mocks.api.patchCapabilityBinding).not.toHaveBeenCalled();

      await act(async () => {
        await vi.advanceTimersByTimeAsync(PROBE_COOLDOWN_RETRY_MS);
      });
      await flush();
    } finally {
      vi.useRealTimers();
    }
    await tick();

    expect(mocks.api.probeModelChannel).toHaveBeenCalledTimes(2);
    expect(mocks.api.patchCapabilityBinding).toHaveBeenCalledWith("b-new-1", {
      version: 1,
      enabled: true,
    });
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("保存（对话）：冷却后重试仍被拒 → 保持停用并显示后端原话", async () => {
    mocks.api.probeModelChannel.mockRejectedValue(
      new ModelConfigApiError(
        429,
        "探活太频繁，请 10 秒后再试。",
        "probe_cooldown",
      ),
    );
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');

    vi.useFakeTimers();
    try {
      await act(async () => {
        one<HTMLButtonElement>(dialog(), '[data-testid="wizard-save"]').click();
      });
      await flush();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(PROBE_COOLDOWN_RETRY_MS);
      });
      await flush();
    } finally {
      vi.useRealTimers();
    }
    await tick();

    expect(mocks.api.probeModelChannel).toHaveBeenCalledTimes(2);
    expect(mocks.api.patchCapabilityBinding).not.toHaveBeenCalled();
    expect(text('[data-testid="wizard-disabled-qwen-max"]')).toContain(
      "探活太频繁",
    );
  });

  it("保存（对话）：启用时撞版本冲突 → 重新拉绑定，用新 version 再试一次", async () => {
    mocks.api.patchCapabilityBinding.mockImplementationOnce(async () => {
      bindings = bindings.map((binding) =>
        binding.id === "b-new-1" ? { ...binding, version: 5 } : binding,
      );
      throw new ModelConfigApiError(
        409,
        "数据已被其他人修改。",
        "version_conflict",
      );
    });
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-save"]');

    expect(
      mocks.api.patchCapabilityBinding.mock.calls.map(([, body]) => body),
    ).toEqual([
      { version: 1, enabled: true },
      { version: 5, enabled: true },
    ]);
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("保存（生图）：直接启用、不探活，提示重启后生效", async () => {
    bindings = bindings.filter((binding) => binding.id !== "b3");
    await renderWizard("c-ark");
    await click('[data-testid="wizard-slot-seedream"]');
    await click('[data-testid="wizard-save"]');

    expect(mocks.api.createCapabilityBinding).toHaveBeenCalledWith(
      expect.objectContaining({ enabled: true, visible_to_users: false }),
    );
    expect(mocks.api.probeModelChannel).not.toHaveBeenCalled();
    expect(mocks.toast.success).toHaveBeenCalledWith(
      expect.stringContaining(C.mwNoteRestart),
    );
  });

  it("保存（搜索）：提示排第 N 位", async () => {
    await renderWizard("c-search");
    await type('[data-testid="wizard-upstream-model"]', "aiso-pro-2");
    await click('[data-testid="wizard-save"]');

    expect(mocks.toast.success).toHaveBeenCalledWith(
      expect.stringContaining(C.mwNoteRank(3)),
    );
  });

  it("保存：在途时按钮置灰，连点不会重复提交", async () => {
    let release: ((value: unknown) => void) | undefined;
    mocks.api.createCapabilityBinding.mockImplementation(
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    );
    await renderWizard("c-search");
    await type('[data-testid="wizard-upstream-model"]', "aiso-pro-2");

    const save = one<HTMLButtonElement>(
      dialog(),
      '[data-testid="wizard-save"]',
    );
    await act(async () => {
      save.click();
      save.click();
    });
    await flush();

    expect(mocks.api.createCapabilityBinding).toHaveBeenCalledTimes(1);
    expect(save.disabled).toBe(true);

    await act(async () => {
      release?.(
        makeBinding({
          id: "b-new-1",
          capability: "search",
          name: "aiso-pro-2",
          upstream_model: "aiso-pro-2",
          params: {},
          priority: 13,
        }),
      );
    });
    await tick();
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  // ── 保存在途时不可关闭（口径同重置密码弹窗）────────────────────────────
  // 保存序列是「建绑定 → 探活 → 逐条启用」，中途关掉向导，后台还会接着探活并启用——
  // 管理员以为取消了，模型却悄悄上线了。

  it("不忙时 Esc 与点遮罩照常关闭向导（in-flight 用例的对照）", async () => {
    await renderWizard("c-search");

    await pressEscape();
    expect(onOpenChange).toHaveBeenCalledTimes(1);
    await pressOverlay();
    expect(onOpenChange).toHaveBeenCalledTimes(2);
  });

  it("保存在途时 Esc 与点遮罩都关不掉向导；放行后照常保存完", async () => {
    let release: ((value: unknown) => void) | undefined;
    mocks.api.createCapabilityBinding.mockImplementation(
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    );
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-save"]');
    await flush();
    expect(mocks.api.createCapabilityBinding).toHaveBeenCalledTimes(1);

    await pressEscape();
    await pressOverlay();
    expect(onOpenChange).not.toHaveBeenCalled();

    await act(async () => {
      release?.(
        makeBinding({
          id: "b-new-1",
          name: "qwen-max",
          upstream_model: "qwen-max",
          enabled: false,
          priority: 11,
        }),
      );
    });
    await tick();
    expect(mocks.api.probeModelChannel).toHaveBeenCalledTimes(1);
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("保存在途时向导被父级关掉：不再探活、不再启用", async () => {
    let release: ((value: unknown) => void) | undefined;
    mocks.api.createCapabilityBinding.mockImplementation(
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    );
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-save"]');
    await flush();
    expect(mocks.api.createCapabilityBinding).toHaveBeenCalledTimes(1);

    await renderWizard("c1", false);

    await act(async () => {
      release?.(
        makeBinding({
          id: "b-new-1",
          name: "qwen-max",
          upstream_model: "qwen-max",
          enabled: false,
          priority: 11,
        }),
      );
    });
    await tick();

    expect(mocks.api.probeModelChannel).not.toHaveBeenCalled();
    expect(mocks.api.patchCapabilityBinding).not.toHaveBeenCalled();
    expect(mocks.toast.success).not.toHaveBeenCalled();
    expect(onOpenChange).not.toHaveBeenCalled();
  });

  it("保存在途时向导被父级关掉：剩下的条目不再创建", async () => {
    let release: ((value: unknown) => void) | undefined;
    mocks.api.createCapabilityBinding.mockImplementation(
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    );
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-model-gpt-4o-mini"] input');
    await click('[data-testid="wizard-save"]');
    await flush();
    expect(mocks.api.createCapabilityBinding).toHaveBeenCalledTimes(1);

    await renderWizard("c1", false);

    await act(async () => {
      release?.(
        makeBinding({
          id: "b-new-1",
          name: "qwen-max",
          upstream_model: "qwen-max",
          enabled: false,
          priority: 11,
        }),
      );
    });
    await tick();

    expect(mocks.api.createCapabilityBinding).toHaveBeenCalledTimes(1);
    expect(mocks.api.probeModelChannel).not.toHaveBeenCalled();
    expect(onOpenChange).not.toHaveBeenCalled();
    // 建出来的那条对话绑定保持停用留在库里：得让管理员知道有东西没启用。
    expect(mocks.toast.warning).toHaveBeenCalledWith(C.mwCreatedButDisabled(1));
  });

  // ── 部分失败 ────────────────────────────────────────────────────────────

  it("部分失败：列出已建成与每条失败原因（后端原话）；「重试失败项」先重拉绑定去重，只补没建成的", async () => {
    const attempts = new Map<string, number>();
    const persist = (body: CapabilityBindingCreateBody) => {
      createdCount += 1;
      const binding = makeBinding({
        id: `b-new-${createdCount}`,
        name: body.name,
        upstream_model: body.upstream_model,
        enabled: false,
        priority: 10 + createdCount,
      });
      bindings = [...bindings, binding];
      return binding;
    };
    mocks.api.createCapabilityBinding.mockImplementation(
      async (body: CapabilityBindingCreateBody) => {
        const seen = (attempts.get(body.upstream_model) ?? 0) + 1;
        attempts.set(body.upstream_model, seen);
        // kimi-k2：库里有、但响应丢了 → 管理员看到的是失败，重试时不该再建一条
        if (body.upstream_model === "kimi-k2") {
          persist(body);
          throw new ModelConfigApiError(500, "网关超时。");
        }
        // qwen-max：第一次真的没建成，重试才成
        if (body.upstream_model === "qwen-max" && seen === 1)
          throw new ModelConfigApiError(500, "数据库超时。");
        return persist(body);
      },
    );
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-gpt-4o-mini"] input');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-model-kimi-k2"] input');
    await click('[data-testid="wizard-save"]');

    expect(text('[data-testid="wizard-created-gpt-4o-mini"]')).toContain(
      C.mwCreated,
    );
    expect(text('[data-testid="wizard-failed-qwen-max"]')).toContain(
      "数据库超时。",
    );
    expect(text('[data-testid="wizard-failed-kimi-k2"]')).toContain(
      "网关超时。",
    );
    expect(onOpenChange).not.toHaveBeenCalled();

    await click('[data-testid="wizard-retry-failed"]');

    const count = (model: string) =>
      createdBodies().filter((body) => body.upstream_model === model).length;
    expect(count("gpt-4o-mini")).toBe(1);
    expect(count("qwen-max")).toBe(2);
    expect(count("kimi-k2")).toBe(1);
    // 重试那一轮：再探活一次，三条都启用
    expect(mocks.api.probeModelChannel).toHaveBeenCalledTimes(2);
    expect(
      mocks.api.patchCapabilityBinding.mock.calls.map(([id]) => id).sort(),
    ).toEqual(["b-new-1", "b-new-2", "b-new-3"]);
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("部分失败：「停用这个账号」被后端拒绝时显示原话，向导不关", async () => {
    mocks.api.createCapabilityBinding.mockRejectedValue(
      new ModelConfigApiError(500, "数据库超时。"),
    );
    mocks.api.disableModelChannel.mockRejectedValue(
      new ModelConfigApiError(422, "模型名被配置引用。", "model_referenced"),
    );
    await renderWizard();
    await newChatAccount();
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-save"]');

    expect(text('[data-testid="wizard-failed-qwen-max"]')).toContain(
      "数据库超时。",
    );
    await click('[data-testid="wizard-disable-account"]');
    expect(mocks.api.disableModelChannel).toHaveBeenCalledWith(
      "c-new",
      1,
      false,
    );
    expect(text('[data-testid="wizard-disable-error"]')).toBe(
      "模型名被配置引用。",
    );
    expect(onOpenChange).not.toHaveBeenCalled();
  });

  it("部分失败：复用的已有账号不给「停用这个账号」（会连带停用原有模型）", async () => {
    mocks.api.createCapabilityBinding.mockRejectedValue(
      new ModelConfigApiError(500, "数据库超时。"),
    );
    await renderWizard("c1");
    await click('[data-testid="wizard-fetch-models"]');
    await click('[data-testid="wizard-model-qwen-max"] input');
    await click('[data-testid="wizard-save"]');

    expect(has('[data-testid="wizard-failed-qwen-max"]')).toBe(true);
    expect(has('[data-testid="wizard-disable-account"]')).toBe(false);

    await click('[data-testid="wizard-leave"]');
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });
});
