/**
 * 「模型」页（账号卡片 + 行级操作）的组件测试（model-config easy-setup 批次 2）。
 *
 * harness 同 console-model-config：createRoot + act + happy-dom（仓库没有
 * @testing-library/react），只打桩传输层（`core/console/model-config/api`），
 * react-query、I18nProvider、DialogProvider 都用真的。
 *
 * 覆盖计划 §5 批次 2 的面板侧：空态；卡片渲染（厂商 / 端点 / 密钥末四位 / 探活状态与延迟 /
 * 失败原因；非对话协议族不显示账号级探活）；展开区按能力分组、行徽标与行操作（测试按钮只在
 * `probe_families` 内显示；费用确认；设为默认确认；停用被拒显示后端原话）；账号停用时
 * 「添加模型」置灰；`useChannelProbe` 只取最新一条 `action === "probe"`。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ConsoleModelsPanel } from "@/components/workspace/console/console-models-panel";
import { DialogProvider } from "@/components/workspace/dialog-provider";
// vi.mock 会被提升到 import 之上：这里拿到的是桩模块，错误类也是同一个类
import { ModelConfigApiError } from "@/core/console/model-config/api";
import type {
  ModelConfigAuditRow,
  ModelConfigBinding,
  ModelConfigChannel,
  ModelConfigForms,
  ModelConfigJsonSchema,
  ModelConfigRegistry,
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
// 夹具
// ---------------------------------------------------------------------------

const LLM_SCHEMA: ModelConfigJsonSchema = {
  type: "object",
  additionalProperties: true,
  properties: {
    display_name: { anyOf: [{ type: "string" }, { type: "null" }] },
    modes: {
      type: "array",
      items: { type: "string", enum: ["flash", "standard", "ultra"] },
    },
  },
};

const IMAGE_SCHEMA: ModelConfigJsonSchema = {
  type: "object",
  additionalProperties: true,
  required: ["provider"],
  properties: {
    provider: { type: "string", enum: ["seedream", "gpt-image-2"] },
  },
};

const SEARCH_SCHEMA: ModelConfigJsonSchema = {
  type: "object",
  additionalProperties: true,
  properties: { count: { type: "integer" } },
};

const TTS_SCHEMA: ModelConfigJsonSchema = {
  type: "object",
  additionalProperties: true,
  required: ["gender"],
  properties: { gender: { type: "string", enum: ["female", "male"] } },
};

const FORMS: ModelConfigForms = {
  capabilities: [
    {
      name: "llm",
      label: "对话模型",
      hot: true,
      media_type: null,
      allows_system_default: true,
      notes: [],
    },
    {
      name: "image",
      label: "生图",
      hot: false,
      media_type: "image",
      allows_system_default: false,
      notes: [],
    },
    {
      name: "search",
      label: "搜索",
      hot: true,
      media_type: null,
      allows_system_default: false,
      notes: [],
    },
    {
      name: "tts",
      label: "语音合成",
      hot: true,
      media_type: null,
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
      presets: ["qihu"],
      any_preset: true,
    },
    {
      name: "ark_async_task",
      label: "方舟异步任务",
      notes: [],
      capabilities: ["image"],
      available: true,
      presets: ["ark"],
      any_preset: false,
    },
    {
      name: "json_search",
      label: "JSON 搜索",
      notes: [],
      capabilities: ["search"],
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
    {
      name: "sse_tts",
      label: "SSE 流式 TTS",
      notes: [],
      capabilities: ["tts"],
      available: true,
      presets: ["qihu"],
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
      families: ["openai_chat", "json_search", "sse_tts"],
    },
    {
      name: "ark",
      label: "火山方舟",
      default_base_url: "https://ark.example/api/v3",
      auth_style: "bearer",
      suggested_env_var: "ARK_API_KEY",
      suggested_use: null,
      families: ["ark_async_task"],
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
    {
      capability: "llm",
      protocol_family: "openai_chat",
      preset: null,
      label: "OpenAI 兼容对话",
      notes: [],
      restart_required: false,
      params_schema: LLM_SCHEMA,
      declared_fields: ["display_name", "modes"],
      model_is_label: false,
      unmetered: false,
    },
    {
      capability: "image",
      protocol_family: "ark_async_task",
      preset: "ark",
      label: "方舟生图",
      notes: [],
      restart_required: true,
      params_schema: IMAGE_SCHEMA,
      declared_fields: ["provider"],
      model_is_label: false,
      unmetered: false,
    },
    {
      capability: "search",
      protocol_family: "json_search",
      preset: "qihu",
      label: "360 智搜",
      notes: ["按接口档位计费：上游模型填该账号开通的档位（如 aiso-pro）。"],
      restart_required: false,
      params_schema: SEARCH_SCHEMA,
      declared_fields: ["count"],
      model_is_label: false,
      unmetered: false,
    },
    {
      capability: "search",
      protocol_family: "ddg_search",
      preset: "ddg",
      label: "DuckDuckGo 搜索",
      notes: [],
      restart_required: false,
      params_schema: SEARCH_SCHEMA,
      declared_fields: [],
      model_is_label: true,
      unmetered: true,
    },
    {
      capability: "tts",
      protocol_family: "sse_tts",
      preset: "qihu",
      label: "360 语音合成",
      notes: ["上游模型填音色 id（如 zh_female_vv_uranus_bigtts）。"],
      restart_required: false,
      params_schema: TTS_SCHEMA,
      declared_fields: ["gender"],
      model_is_label: false,
      unmetered: false,
    },
  ],
  auth_styles: ["bearer", "raw", "header", "none"],
  probe_statuses: ["unverified", "pass", "fail"],
  credential_sources: ["env", "encrypted"],
  skill_export_env_names: ["QIHU_API_KEY"],
  channel_probe_families: ["openai_chat"],
  // 方舟异步任务没有探针：行上不渲染「测试」
  probe_families: ["openai_chat", "json_search", "ddg_search", "sse_tts"],
  provider_slots: { image: [], video: [] },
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
  id: string,
  overrides: Partial<ModelConfigBinding> = {},
): ModelConfigBinding {
  return {
    id,
    channel_id: "c1",
    channel_name: "360 对话",
    channel_enabled: true,
    protocol_family: "openai_chat",
    preset: "qihu",
    capability: "llm",
    name: id,
    upstream_model: id,
    params: {},
    priority: 1,
    enabled: true,
    visible_to_users: false,
    is_system_default: false,
    fallback_binding_id: null,
    probe_status: "unverified",
    probe_at: null,
    last_probe_error: null,
    version: 2,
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
    name: "火山生图",
    protocol_family: "ark_async_task",
    preset: "ark",
    base_url: "https://ark.example/api/v3",
    credentials: [
      {
        id: "k2",
        label: "旧的",
        source: "env",
        env_var: "ARK_API_KEY",
        secret_last4: null,
        active: false,
        version: 1,
        created_at: null,
        updated_at: null,
        updated_by: "admin-1",
      },
    ],
  }),
  makeChannel({
    id: "c3",
    name: "360 搜索",
    protocol_family: "json_search",
    credentials: [
      {
        id: "k3",
        label: "",
        source: "env",
        env_var: "QIHU_API_KEY",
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
    id: "c4",
    name: "360 配音",
    protocol_family: "sse_tts",
    credentials: [],
  }),
  makeChannel({
    id: "c5",
    name: "DuckDuckGo",
    protocol_family: "ddg_search",
    preset: "ddg",
    base_url: null,
    auth_style: "none",
    credentials: [],
  }),
];

const BINDINGS: ModelConfigBinding[] = [
  makeBinding("b1", {
    name: "gpt-4o",
    upstream_model: "gpt-4o",
    params: { display_name: "GPT-4o", modes: ["flash", "standard", "ultra"] },
    is_system_default: true,
    probe_status: "pass",
    priority: 1,
  }),
  makeBinding("b2", {
    name: "deepseek-chat",
    upstream_model: "deepseek-chat",
    enabled: false,
    unpriced: true,
    priority: 2,
  }),
  makeBinding("b7", {
    name: "qwen-max",
    upstream_model: "qwen-max",
    probe_status: "fail",
    last_probe_error: "上游返回 404：模型不存在",
    priority: 3,
  }),
  makeBinding("b3", {
    channel_id: "c2",
    channel_name: "火山生图",
    protocol_family: "ark_async_task",
    preset: "ark",
    capability: "image",
    name: "Seedream",
    upstream_model: "doubao-seedream-5-0-pro-260628",
    params: { provider: "seedream" },
    restart_required: true,
    unpriced: true,
    priority: 1,
  }),
  makeBinding("b8", {
    channel_id: "c3",
    channel_name: "360 搜索",
    protocol_family: "json_search",
    capability: "search",
    name: "aiso-pro",
    upstream_model: "aiso-pro",
    probe_status: "pass",
    priority: 1,
  }),
  makeBinding("b9", {
    channel_id: "c3",
    channel_name: "360 搜索",
    protocol_family: "json_search",
    capability: "search",
    name: "aiso-lite",
    upstream_model: "aiso-lite",
    probe_status: "pass",
    priority: 2,
  }),
  makeBinding("b4", {
    channel_id: "c3",
    channel_name: "360 搜索",
    protocol_family: "json_search",
    capability: "search",
    name: "aiso-max",
    upstream_model: "aiso-max",
    priority: 3,
  }),
  makeBinding("b5", {
    channel_id: "c3",
    channel_name: "360 搜索",
    protocol_family: "json_search",
    capability: "search",
    name: "aiso-old",
    upstream_model: "aiso-old",
    enabled: false,
    priority: 4,
  }),
  makeBinding("b6", {
    channel_id: "c4",
    channel_name: "360 配音",
    protocol_family: "sse_tts",
    capability: "tts",
    name: "vv",
    upstream_model: "zh_female_vv_uranus_bigtts",
    params: { gender: "female" },
    visible_to_users: true,
    priority: 1,
  }),
  makeBinding("b10", {
    channel_id: "c5",
    channel_name: "DuckDuckGo",
    protocol_family: "ddg_search",
    preset: "ddg",
    capability: "search",
    name: "DuckDuckGo 搜索",
    upstream_model: "DuckDuckGo 搜索",
    priority: 5,
  }),
];

function makeAudit(
  overrides: Partial<ModelConfigAuditRow> = {},
): ModelConfigAuditRow {
  return {
    id: "a1",
    created_at: "2026-12-10T08:00:00Z",
    actor: "admin-1",
    action: "probe",
    object_type: "channel",
    object_id: "c1",
    channel_id: "c1",
    capability: null,
    endpoint: "https://api.360.cn/v1/models",
    http_status: 200,
    duration_ms: 120,
    estimated_cost: null,
    changes: { probe_status: [null, "pass"] },
    detail: null,
    ...overrides,
  };
}

function makeRegistry(
  overrides: Partial<ModelConfigRegistry> = {},
): ModelConfigRegistry {
  return {
    registry_version: 4,
    seeded: true,
    seed: { warnings: [] },
    counts: { channels: 5, credentials: 3, bindings: BINDINGS.length },
    unpriced_bindings: [],
    registry_source: "db",
    registry_error: null,
    registry_error_code: null,
    media_restart_pending: false,
    materialize_warnings: [],
    probe_limits: { cooldown_seconds: 10, daily_limit: 50 },
    ...overrides,
  };
}

/** 渲染用的 locale（zh-CN）里某个 console key 的文案：精确比对用。 */
function zh(key: keyof (typeof translations)["zh-CN"]["console"]): string {
  const value = translations["zh-CN"].console[key];
  if (typeof value !== "string")
    throw new Error(`not a string key: ${String(key)}`);
  return value;
}

/** 所有语言里某个 console key 的文案：断言「某种语言的文案出现 / 都不出现」，不钉语言。 */
function labels(
  key: keyof (typeof translations)["zh-CN"]["console"],
): string[] {
  return Object.values(translations)
    .map((entry) => entry.console[key])
    .filter((value): value is string => typeof value === "string");
}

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

async function tick(times = 4): Promise<void> {
  for (let index = 0; index < times; index += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

function one<T extends Element>(container: HTMLElement, selector: string): T {
  const found = container.querySelector<T>(selector);
  if (!found) throw new Error(`not found: ${selector}`);
  return found;
}

describe("models panel", () => {
  let container: HTMLDivElement;
  let root: Root;
  let queryClient: QueryClient;
  /** 每渠道的审计流水（`useChannelProbe` 读它）。 */
  let auditByChannel: Record<string, ModelConfigAuditRow[]>;
  let channels: ModelConfigChannel[];
  let bindings: ModelConfigBinding[];

  beforeEach(() => {
    vi.clearAllMocks();
    auditByChannel = {
      c1: [
        // 行级「测试」也写 action === "probe"（object_type = "binding"），而且比账号级探活新：
        // 账号状态只认账号级那条，否则一次行级测试失败会把整个账号标成连不上
        makeAudit({
          id: "a3",
          action: "probe",
          object_type: "binding",
          object_id: "b7",
          capability: "llm",
          detail: "模型不存在",
          duration_ms: 50,
        }),
        makeAudit({ id: "a2", action: "binding.create", detail: null }),
        makeAudit({ id: "a1", action: "probe" }),
      ],
    };
    channels = CHANNELS.map((channel) => ({ ...channel }));
    bindings = BINDINGS.map((binding) => ({ ...binding }));
    mocks.api.fetchModelConfigForms.mockImplementation(async () => FORMS);
    mocks.api.fetchModelConfigRegistry.mockImplementation(async () =>
      makeRegistry(),
    );
    mocks.api.fetchModelChannels.mockImplementation(async () => ({
      channels,
      registry_version: 4,
    }));
    mocks.api.fetchCapabilityBindings.mockImplementation(async () => ({
      bindings,
      registry_version: 4,
    }));
    mocks.api.fetchModelConfigAudit.mockImplementation(
      async (params?: { channelId?: string; limit?: number }) => {
        const items = auditByChannel[params?.channelId ?? ""] ?? [];
        return {
          items,
          limit: params?.limit ?? 50,
          offset: 0,
          total: items.length,
        };
      },
    );
    mocks.api.patchModelChannel.mockImplementation(
      async (channelId: string, body: { version: number }) => ({
        ...channels.find((channel) => channel.id === channelId),
        version: body.version + 1,
      }),
    );
    mocks.api.disableModelChannel.mockImplementation(
      async (channelId: string) =>
        channels.find((channel) => channel.id === channelId),
    );
    mocks.api.addModelChannelCredential.mockResolvedValue({ id: "k9" });
    mocks.api.probeModelChannel.mockResolvedValue({
      ok: true,
      probe_status: "pass",
      http_status: 200,
      duration_ms: 88,
      error: null,
      estimated_cost: null,
      estimated_cost_currency: null,
    });
    mocks.api.patchCapabilityBinding.mockImplementation(
      async (bindingId: string) =>
        bindings.find((binding) => binding.id === bindingId),
    );
    mocks.api.disableCapabilityBinding.mockImplementation(
      async (bindingId: string) =>
        bindings.find((binding) => binding.id === bindingId),
    );
    mocks.api.probeCapabilityBinding.mockResolvedValue({
      ok: true,
      probe_status: "pass",
      http_status: 200,
      duration_ms: 300,
      error: null,
      estimated_cost: 0.01,
      estimated_cost_currency: "CNY",
    });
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

  const render = async (node: ReactNode): Promise<void> => {
    await act(async () => {
      root.render(
        <QueryClientProvider client={queryClient}>
          <I18nProvider initialLocale="zh-CN">
            <DialogProvider>{node}</DialogProvider>
          </I18nProvider>
        </QueryClientProvider>,
      );
    });
    await tick();
  };

  const renderPanel = async (
    props: Partial<React.ComponentProps<typeof ConsoleModelsPanel>> = {},
  ) => {
    await render(<ConsoleModelsPanel enabled={true} {...props} />);
  };

  const click = async (selector: string) => {
    const el = one<HTMLElement>(container, selector);
    await act(async () => {
      el.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true }));
      el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await tick(2);
  };

  /** 点弹层里的按钮：Radix Dialog 渲染在 portal 里，不在 container 下。 */
  const clickGlobal = async (el: HTMLElement) => {
    await act(async () => {
      el.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true }));
      el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await tick(2);
  };

  const buttonWithText = (text: string): HTMLElement | undefined =>
    [...document.querySelectorAll("button")].find(
      (button) => button.textContent === text,
    );

  const textOf = (selector: string): string =>
    one<HTMLElement>(container, selector).textContent ?? "";

  const badgesOf = (selector: string): string[] =>
    [
      ...one<HTMLElement>(container, selector).querySelectorAll(
        '[data-testid="mc-badge"]',
      ),
    ].map((badge) => badge.textContent ?? "");

  const shows = (key: Parameters<typeof labels>[0]): boolean =>
    labels(key).some((label) => container.textContent?.includes(label));

  // ── 空态与数据源 ────────────────────────────────────────────────────────

  it("没有渠道时给引导卡，同一个「添加模型」按钮能打开向导", async () => {
    channels = [];
    await renderPanel();
    expect(
      container.querySelector('[data-testid="models-empty"]'),
    ).not.toBeNull();
    expect(
      container.querySelectorAll('[data-testid^="account-card-"]'),
    ).toHaveLength(0);

    await click('[data-testid="models-empty-add"]');
    expect(
      document.querySelector('[data-testid="add-model-dialog"]'),
    ).not.toBeNull();
  });

  it("读全部能力的绑定（不带 capability），且只在 enabled 时发请求", async () => {
    await renderPanel();
    expect(mocks.api.fetchCapabilityBindings).toHaveBeenCalledWith(undefined);

    mocks.api.fetchCapabilityBindings.mockClear();
    mocks.api.fetchModelChannels.mockClear();
    mocks.api.fetchModelConfigAudit.mockClear();
    await render(<ConsoleModelsPanel enabled={false} />);
    expect(mocks.api.fetchCapabilityBindings).not.toHaveBeenCalled();
    expect(mocks.api.fetchModelChannels).not.toHaveBeenCalled();
    // 缓存里的卡片还在渲染，但账号级探活跟着 enabled 走：非管理员不得触发请求
    expect(mocks.api.fetchModelConfigAudit).not.toHaveBeenCalled();
  });

  it("表单读失败时给错误与重试，不渲染成空态", async () => {
    mocks.api.fetchModelConfigForms.mockRejectedValue(
      new ModelConfigApiError(503, "模型配置需要 SQL 数据库后端。"),
    );
    await renderPanel();
    expect(container.querySelector('[data-testid="models-empty"]')).toBeNull();
    expect(
      container.querySelector('[data-testid="models-load-error"]'),
    ).not.toBeNull();
  });

  // ── 账号卡片 ────────────────────────────────────────────────────────────

  it("卡片渲染：厂商 + 能力 + 端点 + 密钥末四位 + 探活通过与延迟", async () => {
    await renderPanel();
    const title = textOf('[data-testid="account-title-c1"]');
    expect(title).toContain("360");
    expect(title).toContain("对话模型");
    const subtitle = textOf('[data-testid="account-subtitle-c1"]');
    expect(subtitle).toContain("360 对话");
    expect(subtitle).toContain("https://api.360.cn/v1");
    expect(textOf('[data-testid="account-key-c1"]')).toContain("••••abcd");
    // 审计流水按时间倒序：最新一条 action === "probe" 的结论，夹在别的动作之间也要认出来
    expect(textOf('[data-testid="account-probe-c1"]')).toMatch(
      /连接正常 · 120 ms · 2026/,
    );
    expect(
      container.querySelector('[data-testid="account-reprobe-c1"]'),
    ).not.toBeNull();
  });

  it("账号探活失败显示原因（截断，悬停看全文）", async () => {
    const detail = "鉴权失败（HTTP 401）：".concat("x".repeat(200));
    auditByChannel.c1 = [makeAudit({ detail, duration_ms: 900 })];
    await renderPanel();
    const status = one<HTMLElement>(
      container,
      '[data-testid="account-probe-c1"]',
    );
    expect(status.textContent).toContain("鉴权失败（HTTP 401）");
    expect(status.textContent).not.toContain("x".repeat(200));
    expect(status.getAttribute("title")).toBe(detail);
    // 失败结论也带上探活时间：光看「失败」不知道是什么时候失败的
    expect(status.textContent).toMatch(/ · 2026/);
  });

  it("审计窗口里没有账号级探活记录时显示「未验证」（别的动作与行级测试都不算）", async () => {
    auditByChannel.c1 = [
      makeAudit({
        id: "a3",
        action: "probe",
        object_type: "binding",
        object_id: "b7",
        capability: "llm",
        detail: "模型不存在",
        duration_ms: 50,
      }),
      makeAudit({ id: "a2", action: "binding.create", detail: null }),
    ];
    await renderPanel();
    expect(textOf('[data-testid="account-probe-c1"]')).toBe(
      zh("mmProbeUnverified"),
    );
  });

  it("探活记录早于渠道的变更时间时按「未验证」渲染（改端点后旧结论不算数）", async () => {
    channels = channels.map((channel) =>
      channel.id === "c1"
        ? { ...channel, updated_at: "2026-12-10T09:00:00Z" }
        : channel,
    );
    await renderPanel();
    const status = one<HTMLElement>(
      container,
      '[data-testid="account-probe-c1"]',
    );
    expect(status.textContent).toBe(zh("mmProbeUnverified"));
    expect(status.className).toContain("text-muted-foreground");
    expect(status.getAttribute("title")).toBeNull();
  });

  it("探活记录早于生效凭据的变更时间时按「未验证」渲染（换密钥后旧结论不算数）", async () => {
    channels = channels.map((channel) =>
      channel.id === "c1"
        ? {
            ...channel,
            credentials: channel.credentials.map((item) => ({
              ...item,
              updated_at: "2026-12-10T09:00:00Z",
            })),
          }
        : channel,
    );
    await renderPanel();
    expect(textOf('[data-testid="account-probe-c1"]')).toBe(
      zh("mmProbeUnverified"),
    );
  });

  it("渠道与生效凭据的变更都早于探活时仍显示「连接正常」", async () => {
    channels = channels.map((channel) =>
      channel.id === "c1"
        ? {
            ...channel,
            updated_at: "2026-12-10T07:00:00Z",
            credentials: channel.credentials.map((item) => ({
              ...item,
              updated_at: "2026-12-10T07:30:00Z",
            })),
          }
        : channel,
    );
    await renderPanel();
    expect(textOf('[data-testid="account-probe-c1"]')).toMatch(
      /连接正常 · 120 ms · 2026/,
    );
  });

  it("没有生效凭据时旧探活结论按「未验证」渲染（停用 / 删除唯一密钥后不再显示「连接正常」）", async () => {
    channels = channels.map((channel) =>
      channel.id === "c1"
        ? {
            ...channel,
            credentials: channel.credentials.map((item) => ({
              ...item,
              active: false,
            })),
          }
        : channel,
    );
    await renderPanel();
    const status = one<HTMLElement>(
      container,
      '[data-testid="account-probe-c1"]',
    );
    expect(status.textContent).toBe(zh("mmProbeUnverified"));
    expect(status.className).toContain("text-muted-foreground");
    expect(status.getAttribute("title")).toBeNull();
    expect(textOf('[data-testid="account-key-c1"]')).toContain(
      zh("mmKeyMissing"),
    );
  });

  it("鉴权方式 none 的对话账号没有凭据也照常显示探活结论", async () => {
    channels = [
      ...channels,
      makeChannel({
        id: "c6",
        name: "本地网关",
        auth_style: "none",
        credentials: [],
      }),
    ];
    auditByChannel.c6 = [makeAudit({ object_id: "c6", channel_id: "c6" })];
    await renderPanel();
    expect(textOf('[data-testid="account-probe-c6"]')).toMatch(
      /连接正常 · 120 ms · 2026/,
    );
  });

  it("env 凭据显示环境变量名；没有生效凭据显示红色「未配置密钥」；无密钥接入方式不报红", async () => {
    await renderPanel();
    expect(textOf('[data-testid="account-key-c3"]')).toContain("QIHU_API_KEY");
    const missing = one<HTMLElement>(
      container,
      '[data-testid="account-key-c4"]',
    );
    expect(missing.textContent).toContain(zh("mmKeyMissing"));
    expect(missing.className).toContain("text-red");
    // DuckDuckGo：鉴权方式 none，本来就不需要密钥
    expect(textOf('[data-testid="account-key-c5"]')).toContain(
      zh("mmNoKeyNeeded"),
    );
  });

  it("非对话协议族不显示账号级探活，显示「按模型逐条测试」+ 行级汇总", async () => {
    await renderPanel();
    expect(
      container.querySelector('[data-testid="account-reprobe-c3"]'),
    ).toBeNull();
    const status = textOf('[data-testid="account-probe-c3"]');
    expect(status).toContain(zh("mmProbeByModel"));
    // c3 下 4 条搜索绑定：2 条通过、0 条失败（停用与未验证的不计）
    expect(status).toContain("2");
    expect(status).not.toContain(zh("mmProbeUnverified"));
    // 审计请求只给对话账号发
    expect(mocks.api.fetchModelConfigAudit).toHaveBeenCalledWith({
      channelId: "c1",
      limit: 50,
    });
  });

  it("账号停用时「添加模型」置灰，按钮变成「启用账号」", async () => {
    channels = channels.map((channel) =>
      channel.id === "c1" ? { ...channel, enabled: false } : channel,
    );
    bindings = bindings.map((binding) =>
      binding.channel_id === "c1"
        ? { ...binding, channel_enabled: false }
        : binding,
    );
    await renderPanel();
    const add = one<HTMLButtonElement>(
      container,
      '[data-testid="account-add-c1"]',
    );
    expect(add.disabled).toBe(true);
    expect(add.getAttribute("title")).toBe(zh("mmAddDisabledHint"));
    expect(textOf('[data-testid="account-toggle-c1"]')).toBe(
      zh("mmEnableAccount"),
    );
    expect(badgesOf('[data-testid="account-card-c1"]')).toContain(
      zh("mmAccountDisabled"),
    );
  });

  it("重新探活是免费的渠道级探活，通过后提示", async () => {
    await renderPanel();
    await click('[data-testid="account-reprobe-c1"]');
    expect(mocks.api.probeModelChannel).toHaveBeenCalledWith("c1");
    expect(mocks.toast.success).toHaveBeenCalled();
  });

  it("停用账号被拒显示后端原话；撞 fallback_in_use 二次确认后带 confirm_fallback 重发", async () => {
    await renderPanel();
    mocks.api.patchModelChannel.mockRejectedValueOnce(
      new ModelConfigApiError(
        422,
        "绑定 'gpt-4o' 是系统默认模型；请先把系统默认改到其他渠道的绑定，再停用本渠道。",
        "system_default_required",
      ),
    );
    await click('[data-testid="account-toggle-c1"]');
    expect(mocks.api.disableModelChannel).not.toHaveBeenCalled();
    expect(mocks.toast.error).toHaveBeenCalledWith(
      "绑定 'gpt-4o' 是系统默认模型；请先把系统默认改到其他渠道的绑定，再停用本渠道。",
    );

    mocks.api.patchModelChannel.mockRejectedValueOnce(
      new ModelConfigApiError(
        409,
        "该渠道是其他启用绑定的回退目标；确认停用会同时清掉这些回退设置。",
        "fallback_in_use",
      ),
    );
    await click('[data-testid="account-toggle-c1"]');
    const confirmButton = buttonWithText("确定");
    expect(confirmButton, "弹出确认框").toBeTruthy();
    await clickGlobal(confirmButton!);
    expect(mocks.api.disableModelChannel).toHaveBeenCalledWith("c1", 3, true);
  });

  it("换密钥与改端点：走渠道自己的写接口，成功后收起表单", async () => {
    await renderPanel();
    await click('[data-testid="account-key-btn-c1"]');
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="account-key-secret-c1"]',
        ),
        "sk-new-key",
      );
    });
    await click('[data-testid="account-key-save-c1"]');
    expect(mocks.api.addModelChannelCredential).toHaveBeenCalledWith("c1", {
      source: "encrypted",
      secret: "sk-new-key",
      label: "",
      activate: true,
    });
    expect(
      container.querySelector('[data-testid="account-key-form-c1"]'),
    ).toBeNull();
    // 密钥值不留在这个账号的表单里
    expect(container.textContent).not.toContain("sk-new-key");

    await click('[data-testid="account-endpoint-btn-c1"]');
    const input = one<HTMLInputElement>(
      container,
      '[data-testid="account-endpoint-input-c1"]',
    );
    expect(input.value).toBe("https://api.360.cn/v1");
    await act(async () => {
      setValue(input, "https://proxy.example/v1");
    });
    await click('[data-testid="account-endpoint-save-c1"]');
    expect(mocks.api.patchModelChannel).toHaveBeenCalledWith("c1", {
      version: 3,
      base_url: "https://proxy.example/v1",
    });
  });

  it("没有主密钥时「换密钥」默认走环境变量名", async () => {
    mocks.api.fetchModelConfigForms.mockImplementation(async () => ({
      ...FORMS,
      master_key_configured: false,
    }));
    await renderPanel();
    await click('[data-testid="account-key-btn-c1"]');
    expect(
      container.querySelector('[data-testid="account-key-secret-c1"]'),
    ).toBeNull();
    await act(async () => {
      setValue(
        one<HTMLInputElement>(container, '[data-testid="account-key-env-c1"]'),
        "QIHU_API_KEY",
      );
    });
    await click('[data-testid="account-key-save-c1"]');
    expect(mocks.api.addModelChannelCredential).toHaveBeenCalledWith("c1", {
      source: "env",
      env_var: "QIHU_API_KEY",
      label: "",
      activate: true,
    });
  });

  // ── 展开区：行徽标 ──────────────────────────────────────────────────────

  it("展开区按能力分组，行徽标齐全", async () => {
    await renderPanel();
    const card = one<HTMLElement>(container, '[data-testid="account-card-c1"]');
    const groups = [
      ...card.querySelectorAll('[data-testid^="model-group-"]'),
    ].map((group) => group.getAttribute("data-testid"));
    expect(groups).toEqual(["model-group-c1-llm"]);

    // 对话：显示名优先于注册名；系统默认；可见档位
    const b1 = textOf('[data-testid="model-row-b1"]');
    expect(b1).toContain("GPT-4o");
    expect(b1).toContain("gpt-4o");
    expect(badgesOf('[data-testid="model-row-b1"]')).toContain(
      zh("mcSystemDefault"),
    );
    expect(b1).toContain("flash");

    // 停用 + 未验证 + 未定价
    const b2Badges = badgesOf('[data-testid="model-row-b2"]');
    expect(b2Badges).toContain(zh("mmBadgeDisabled"));
    expect(b2Badges).toContain(zh("mmProbeUnverified"));
    expect(b2Badges).toContain(zh("mcUnpriced"));

    // 探活失败带原因
    const b7 = textOf('[data-testid="model-row-b7"]');
    expect(badgesOf('[data-testid="model-row-b7"]')).toContain(
      zh("mcProbeStatusFail"),
    );
    expect(b7).toContain("上游返回 404：模型不存在");

    // 生图：重启后生效 + 未定价
    const b3Badges = badgesOf('[data-testid="model-row-b3"]');
    expect(b3Badges).toContain(zh("mmRestartRequired"));
    expect(b3Badges).toContain(zh("mcUnpriced"));

    // 搜索：第 3 位 + 当前不会被调用；停用的那条不参与名次
    const rank = textOf('[data-testid="model-rank-b4"]');
    expect(rank).toContain("3");
    expect(rank).toContain(zh("mmRankNotCalled"));
    expect(
      container.querySelector('[data-testid="model-rank-b5"]'),
      "停用的绑定不显示名次",
    ).toBeNull();
    expect(textOf('[data-testid="model-rank-b8"]')).toContain("1");

    // 语音合成：已上架
    expect(badgesOf('[data-testid="model-row-b6"]')).toContain(
      zh("mmTtsListed"),
    );
  });

  // ── 展开区：行操作 ──────────────────────────────────────────────────────

  it("行级「测试」：计费组合先弹费用确认，确认后才发真实调用；unmetered 直接发", async () => {
    await renderPanel();
    await click('[data-testid="model-test-b4"]');
    expect(mocks.api.probeCapabilityBinding).not.toHaveBeenCalled();
    const confirmButton = buttonWithText("确定");
    expect(confirmButton, "弹出确认框").toBeTruthy();
    const description = document.querySelector(
      '[data-slot="dialog-description"]',
    );
    expect(description?.textContent).toContain("按接口档位计费");
    await clickGlobal(confirmButton!);
    expect(mocks.api.probeCapabilityBinding).toHaveBeenCalledWith(
      "b4",
      "generate",
    );

    mocks.api.probeCapabilityBinding.mockClear();
    await click('[data-testid="model-test-b10"]');
    expect(mocks.api.probeCapabilityBinding).toHaveBeenCalledWith(
      "b10",
      "generate",
    );
  });

  it("没有探针的组合不渲染「测试」按钮，说明原因", async () => {
    await renderPanel();
    expect(container.querySelector('[data-testid="model-test-b3"]')).toBeNull();
    expect(textOf('[data-testid="model-row-b3"]')).toContain(
      zh("mmTestUnsupported"),
    );
  });

  it("设为默认：仅对话、已启用、非当前默认；先确认旧默认 → 新默认", async () => {
    await renderPanel();
    expect(
      container.querySelector('[data-testid="model-default-b1"]'),
      "当前默认不显示",
    ).toBeNull();
    expect(
      container.querySelector('[data-testid="model-default-b2"]'),
      "停用的不显示",
    ).toBeNull();
    expect(
      container.querySelector('[data-testid="model-default-b3"]'),
      "非对话不显示",
    ).toBeNull();

    await click('[data-testid="model-default-b7"]');
    const description = document.querySelector(
      '[data-slot="dialog-description"]',
    );
    expect(description?.textContent).toContain("gpt-4o");
    expect(description?.textContent).toContain("qwen-max");
    await clickGlobal(buttonWithText("确定")!);
    expect(mocks.api.patchCapabilityBinding).toHaveBeenCalledWith("b7", {
      version: 2,
      is_system_default: true,
    });
  });

  it("停用被拒显示后端原话；撞 fallback_in_use 二次确认后带 confirm_fallback 重发", async () => {
    await renderPanel();
    mocks.api.disableCapabilityBinding.mockRejectedValueOnce(
      new ModelConfigApiError(
        422,
        "该绑定是系统默认模型；请先把系统默认改到另一条对话模型绑定，再停用它。",
        "system_default_required",
      ),
    );
    await click('[data-testid="model-toggle-b1"]');
    expect(mocks.toast.error).toHaveBeenCalledWith(
      "该绑定是系统默认模型；请先把系统默认改到另一条对话模型绑定，再停用它。",
    );

    mocks.api.disableCapabilityBinding.mockRejectedValueOnce(
      new ModelConfigApiError(
        409,
        "该绑定是其他启用绑定的回退目标；确认停用会同时清掉这些回退设置。",
        "fallback_in_use",
      ),
    );
    await click('[data-testid="model-toggle-b7"]');
    await clickGlobal(buttonWithText("确定")!);
    expect(mocks.api.disableCapabilityBinding).toHaveBeenLastCalledWith(
      "b7",
      2,
      true,
    );
  });

  it("启用撞版本冲突：刷新后用新 version 重试一次", async () => {
    await renderPanel();
    mocks.api.patchCapabilityBinding.mockRejectedValueOnce(
      new ModelConfigApiError(
        409,
        "数据已被其他人修改，请刷新后重试。",
        "version_conflict",
      ),
    );
    // 重试前刷到的列表里 b2 的 version 已经是 9
    const refreshed = bindings.map((binding) =>
      binding.id === "b2" ? { ...binding, version: 9 } : binding,
    );
    mocks.api.fetchCapabilityBindings.mockImplementation(async () => ({
      bindings: refreshed,
      registry_version: 5,
    }));

    await click('[data-testid="model-toggle-b2"]');
    expect(mocks.api.patchCapabilityBinding).toHaveBeenNthCalledWith(1, "b2", {
      version: 2,
      enabled: true,
    });
    expect(mocks.api.patchCapabilityBinding).toHaveBeenNthCalledWith(2, "b2", {
      version: 9,
      enabled: true,
    });
  });

  it("语音合成上架 / 下架：PATCH visible_to_users", async () => {
    await renderPanel();
    expect(textOf('[data-testid="model-list-b6"]')).toBe(zh("mmUnlist"));
    await click('[data-testid="model-list-b6"]');
    expect(mocks.api.patchCapabilityBinding).toHaveBeenCalledWith("b6", {
      version: 2,
      visible_to_users: false,
    });
  });

  it("「未定价」与「去调整顺序」把管理员带到高级配置里对应的页签", async () => {
    const onOpenPricing = vi.fn();
    const onOpenCapabilities = vi.fn();
    await renderPanel({ onOpenPricing, onOpenCapabilities });
    await click('[data-testid="model-unpriced-b2"]');
    expect(onOpenPricing).toHaveBeenCalledWith("model");
    await click('[data-testid="model-unpriced-b3"]');
    expect(onOpenPricing).toHaveBeenLastCalledWith("media");
    await click('[data-testid="model-order-b4"]');
    expect(onOpenCapabilities).toHaveBeenCalledWith("search");
    expect(shows("mmGoPricing")).toBe(true);
  });
});
