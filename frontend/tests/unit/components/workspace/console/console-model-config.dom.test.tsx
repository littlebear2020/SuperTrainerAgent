/**
 * 模型渠道 / 能力配置两个面板的组件测试（model-config 批次 1a）。
 *
 * 同 console-admin-gating 的 harness：createRoot + act + happy-dom（仓库没有
 * @testing-library/react），只打桩传输层（`core/console/model-config/api`），
 * react-query、I18nProvider、DialogProvider 都用真的。
 *
 * 覆盖计划验证清单「前端：面板渲染、表单 schema 驱动、仅管理员可见、CSRF 头」
 * 的面板侧：① 页签仅管理员可见且紧邻「定价」② 渠道 / 凭据表单 ③ 参数表单由
 * 后端 JSON Schema 驱动 ④「保存后探活，未通过则保持停用」⑤ 重排全量提交
 * ⑥ 密钥保存后不出现在 DOM 里。（CSRF 头在 model-config-api.dom.test.ts。）
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ConsoleCapabilitiesPanel } from "@/components/workspace/console/console-capabilities-panel";
import { ConsoleChannelsPanel } from "@/components/workspace/console/console-channels-panel";
import { ConsolePage } from "@/components/workspace/console/console-page";
import { DialogProvider } from "@/components/workspace/dialog-provider";
// vi.mock 会被提升到 import 之上：这里拿到的是桩模块，错误类也是同一个类
import { ModelConfigApiError } from "@/core/console/model-config/api";
import type {
  ModelConfigBinding,
  ModelConfigChannel,
  ModelConfigForms,
  ModelConfigJsonSchema,
  ModelConfigProbeResult,
  ModelConfigRegistry,
} from "@/core/console/model-config/types";
import { I18nProvider } from "@/core/i18n/context";
import { translations } from "@/core/i18n/translations";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const mocks = vi.hoisted(() => ({
  role: "admin" as "admin" | "user",
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
  api: {
    fetchModelConfigForms: vi.fn(),
    fetchModelConfigRegistry: vi.fn(),
    fetchModelConfigAudit: vi.fn(),
    fetchModelChannels: vi.fn(),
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
    isAdmin: mocks.role === "admin",
    user: { id: "admin-1", system_role: mocks.role },
  }),
}));

vi.mock("sonner", () => ({ toast: mocks.toast }));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), back: vi.fn(), refresh: vi.fn() }),
  usePathname: () => "/workspace/console",
}));

// 页签跳转只看页面把哪一节交给定价面板：真实面板要读 console api + models hooks，
// 本文件只桩 model-config 的传输层，不桩那两处。
vi.mock("@/components/workspace/console/console-pricing-panel", () => ({
  ConsolePricingPanel: ({ section }: { section?: "model" | "media" }) => (
    <div data-testid="pricing-panel" data-section={section ?? "model"} />
  ),
}));

// ---------------------------------------------------------------------------
// 夹具
// ---------------------------------------------------------------------------

const LLM_SCHEMA: ModelConfigJsonSchema = {
  type: "object",
  additionalProperties: true,
  properties: {
    use: {
      type: "string",
      default: "deerflow.models.patched_openai:PatchedChatOpenAI",
    },
    display_name: {
      anyOf: [{ type: "string" }, { type: "null" }],
      default: null,
    },
    modes: {
      type: "array",
      items: { type: "string", enum: ["flash", "standard", "ultra"] },
    },
    supports_vision: { type: "boolean", default: false },
    when_thinking_enabled: {
      anyOf: [{ type: "object" }, { type: "null" }],
      default: null,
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
      notes: ["沿用启动快照：保存后需重启才生效。"],
    },
  ],
  protocol_families: [
    {
      name: "openai_chat",
      label: "OpenAI 兼容对话",
      notes: [],
      capabilities: ["llm"],
      available: true,
      presets: ["qihu", "ark", "openai_compatible"],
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
      name: "sse_tts",
      label: "SSE 流式 TTS",
      notes: [],
      capabilities: [],
      available: false,
      presets: [],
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
      families: ["openai_chat"],
    },
    {
      name: "ark",
      label: "火山方舟",
      default_base_url: "https://ark.example/api/v3",
      auth_style: "raw",
      suggested_env_var: "ARK_API_KEY",
      suggested_use: null,
      families: ["openai_chat", "ark_async_task"],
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
      declared_fields: ["use", "modes"],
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
  ],
  auth_styles: ["bearer", "raw", "header", "none"],
  probe_statuses: ["unverified", "pass", "fail"],
  credential_sources: ["env", "encrypted"],
  skill_export_env_names: ["QIHU_API_KEY"],
  channel_probe_families: ["openai_chat"],
  probe_families: ["openai_chat"],
  provider_slots: { image: [], video: [] },
  master_key_configured: true,
};

function makeChannel(
  overrides: Partial<ModelConfigChannel> = {},
): ModelConfigChannel {
  return {
    id: "c1",
    name: "360",
    protocol_family: "openai_chat",
    base_url: "https://api.360.cn/v1",
    auth_style: "bearer",
    preset: "qihu",
    enabled: true,
    extra_json: { seeded_from: "config.yaml" },
    sort_order: 0,
    version: 3,
    created_at: null,
    updated_at: null,
    created_by: "seed",
    updated_by: "seed",
    credentials: [
      {
        id: "k1",
        label: "config.yaml",
        source: "env",
        env_var: "QIHU_API_KEY",
        secret_last4: null,
        active: true,
        version: 1,
        created_at: null,
        updated_at: null,
        updated_by: "seed",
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
    channel_name: "360",
    channel_enabled: true,
    protocol_family: "openai_chat",
    preset: "qihu",
    capability: "llm",
    name: `m-${id}`,
    upstream_model: `up-${id}`,
    params: { modes: ["flash"] },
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
    unpriced: true,
    ...overrides,
  };
}

const BINDINGS = [
  makeBinding("b1", { priority: 1, is_system_default: true, params: {} }),
  makeBinding("b2", {
    priority: 2,
    params: { modes: ["flash", "ultra"], max_tokens: 4096 },
  }),
];

const CHANNEL = makeChannel();

function makeRegistry(
  overrides: Partial<ModelConfigRegistry> = {},
): ModelConfigRegistry {
  return {
    registry_version: 4,
    seeded: true,
    seed: { warnings: [] },
    counts: { channels: 1, credentials: 1, bindings: 2 },
    unpriced_bindings: [BINDINGS[1]!],
    registry_source: "yaml",
    registry_error: null,
    registry_error_code: null,
    media_restart_pending: false,
    materialize_warnings: [],
    probe_limits: { cooldown_seconds: 10, daily_limit: 50 },
    ...overrides,
  };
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

describe("model-config panels", () => {
  let container: HTMLDivElement;
  let root: Root;
  let queryClient: QueryClient;

  beforeEach(() => {
    vi.clearAllMocks();
    mocks.role = "admin";
    mocks.api.fetchModelConfigForms.mockResolvedValue(FORMS);
    mocks.api.fetchModelConfigRegistry.mockResolvedValue(makeRegistry());
    mocks.api.fetchModelChannels.mockResolvedValue({
      channels: [CHANNEL],
      registry_version: 4,
    });
    // 只有对话模型有绑定：按能力区分，才测得出「该能力下没有绑定 / 没有可用渠道」的空态
    mocks.api.fetchCapabilityBindings.mockImplementation(
      async (capability: string) =>
        capability === "llm"
          ? { bindings: BINDINGS, registry_version: 4 }
          : { bindings: [], registry_version: 4 },
    );
    mocks.api.fetchModelConfigAudit.mockResolvedValue({
      items: [],
      limit: 20,
      offset: 0,
      total: 0,
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("{}", { status: 200 })),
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
    vi.unstubAllGlobals();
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

  const click = async (selector: string) => {
    const el = one<HTMLElement>(container, selector);
    await act(async () => {
      el.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true }));
      el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await tick(2);
  };

  const shows = (key: Parameters<typeof labels>[0]): boolean =>
    labels(key).some((label) => container.textContent?.includes(label));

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

  // ── 页签 ──────────────────────────────────────────────────────────────

  it("管理员顶层是「模型 / 总览 / 运行 / 成本 / 高级配置」，默认落在「模型」", async () => {
    await render(<ConsolePage />);
    const tabs = [
      ...container.querySelectorAll(
        '[data-testid="console-top-tabs"] > button',
      ),
    ].map((button) => button.getAttribute("data-testid"));
    expect(tabs).toEqual([
      "console-tab-models",
      "console-tab-overview",
      "console-tab-runs",
      "console-tab-cost",
      "console-tab-advanced",
    ]);

    // 首帧就是「模型」页：没有总览内容，二级页签也还不存在
    expect(
      container.querySelector('[data-testid="models-panel"]'),
    ).not.toBeNull();
    expect(
      container.querySelector('[data-testid="console-advanced-tabs"]'),
    ).toBeNull();
    expect(
      container.querySelector('[data-testid="console-user-picker"]'),
      "模型页不需要用户筛选",
    ).toBeNull();
    expect(
      container.querySelector('[data-testid="console-window-picker"]'),
    ).toBeNull();
    expect(
      container.querySelector('[data-testid="stat-card-cost-all"]'),
    ).toBeNull();
  });

  it("「高级配置」里是模型渠道 / 能力配置 / 定价管理三个二级页签", async () => {
    await render(<ConsolePage />);
    await click('[data-testid="console-tab-advanced"]');
    const subTabs = [
      ...container.querySelectorAll(
        '[data-testid="console-advanced-tabs"] > button',
      ),
    ].map((button) => button.getAttribute("data-testid"));
    expect(subTabs).toEqual([
      "console-tab-channels",
      "console-tab-capabilities",
      "console-tab-pricing",
    ]);
    expect(
      container.querySelector('[data-testid="model-channels-panel"]'),
      "默认停在模型渠道",
    ).not.toBeNull();
    expect(
      container.querySelector('[data-testid="console-user-picker"]'),
      "模型配置页签不需要用户筛选",
    ).toBeNull();

    await click('[data-testid="console-tab-capabilities"]');
    expect(
      container.querySelector('[data-testid="model-capabilities-panel"]'),
    ).not.toBeNull();

    await click('[data-testid="console-tab-pricing"]');
    expect(
      container.querySelector('[data-testid="pricing-panel"]'),
    ).not.toBeNull();
  });

  it("「模型」页的「去调整顺序 / 去定价」跳到高级配置里对应的二级页签", async () => {
    mocks.api.fetchCapabilityBindings.mockResolvedValue({
      bindings: [
        makeBinding("s1", {
          capability: "search",
          name: "search-1",
          priority: 1,
          unpriced: false,
        }),
        makeBinding("s2", {
          capability: "search",
          name: "search-2",
          priority: 2,
          unpriced: false,
        }),
        makeBinding("s3", {
          capability: "search",
          name: "search-3",
          priority: 3,
        }),
      ],
      registry_version: 4,
    });
    await render(<ConsolePage />);

    // 名次 3 超过运行时只尝试的前 2 条 → 行上给「去调整顺序」
    await click('[data-testid="model-order-s3"]');
    expect(
      container.querySelector('[data-testid="console-advanced-tabs"]'),
    ).not.toBeNull();
    expect(
      one<HTMLElement>(container, '[data-testid="console-tab-capabilities"]')
        .className,
    ).toContain("bg-primary");
    expect(mocks.api.fetchCapabilityBindings).toHaveBeenLastCalledWith(
      "search",
    );

    // 回到「模型」页点未定价徽标 → 定价管理 + 媒体价目（非对话能力）
    await click('[data-testid="console-tab-models"]');
    await click('[data-testid="model-unpriced-s3"]');
    expect(
      one<HTMLElement>(container, '[data-testid="console-tab-pricing"]')
        .className,
    ).toContain("bg-primary");
    expect(
      one<HTMLElement>(container, '[data-testid="pricing-panel"]').getAttribute(
        "data-section",
      ),
    ).toBe("media");
  });

  it("非管理员没有「模型」与「高级配置」，定价仍在顶层，也不会触发模型配置请求", async () => {
    mocks.role = "user";
    await render(<ConsolePage />);
    const tabs = [
      ...container.querySelectorAll(
        '[data-testid="console-top-tabs"] > button',
      ),
    ].map((button) => button.getAttribute("data-testid"));
    expect(tabs).toEqual([
      "console-tab-overview",
      "console-tab-runs",
      "console-tab-cost",
      "console-tab-pricing",
    ]);
    expect(container.querySelector('[data-testid="models-panel"]')).toBeNull();
    expect(
      container.querySelector('[data-testid="console-advanced-tabs"]'),
    ).toBeNull();
    expect(mocks.api.fetchModelChannels).not.toHaveBeenCalled();
    expect(mocks.api.fetchCapabilityBindings).not.toHaveBeenCalled();
  });

  it("enabled=false 的面板不发请求", async () => {
    await render(
      <>
        <ConsoleChannelsPanel enabled={false} />
        <ConsoleCapabilitiesPanel enabled={false} />
      </>,
    );
    for (const name of Object.keys(mocks.api) as Array<
      keyof typeof mocks.api
    >) {
      expect(mocks.api[name], name).not.toHaveBeenCalled();
    }
  });

  it("管理员身份中途变化：停在「模型」/「高级配置」的视图退回总览，不留一个没有对应页签的面板", async () => {
    await render(<ConsolePage />);
    expect(
      container.querySelector('[data-testid="models-panel"]'),
    ).not.toBeNull();

    mocks.role = "user";
    await render(<ConsolePage />);
    expect(container.querySelector('[data-testid="models-panel"]')).toBeNull();
    expect(
      one<HTMLElement>(container, '[data-testid="console-tab-overview"]')
        .className,
      "页签高亮回到总览",
    ).toContain("bg-primary");

    mocks.role = "admin";
    await render(<ConsolePage />);
    await click('[data-testid="console-tab-advanced"]');
    expect(
      container.querySelector('[data-testid="model-channels-panel"]'),
    ).not.toBeNull();

    mocks.role = "user";
    await render(<ConsolePage />);
    expect(
      container.querySelector('[data-testid="model-channels-panel"]'),
    ).toBeNull();
    expect(
      container.querySelector('[data-testid="console-advanced-tabs"]'),
    ).toBeNull();
    expect(
      one<HTMLElement>(container, '[data-testid="console-tab-overview"]')
        .className,
      "页签高亮回到总览",
    ).toContain("bg-primary");
  });

  // ── 模型渠道 ──────────────────────────────────────────────────────────

  it("渲染渠道行、运行时来源提示与未定价提醒", async () => {
    await render(<ConsoleChannelsPanel enabled />);
    const row = one(container, '[data-testid="mc-channel-row-c1"]');
    expect(row.textContent).toContain("360");
    expect(row.textContent).toContain("https://api.360.cn/v1");
    expect(row.textContent).toContain("QIHU_API_KEY");
    expect(
      container.querySelector('[data-testid="mc-notice-yaml"]'),
      "批次 1a 运行时仍读 yaml",
    ).not.toBeNull();
    expect(
      one(container, '[data-testid="mc-notice-unpriced"]').textContent,
    ).toContain("1");
  });

  it("新建渠道：选预设后带出默认端点与鉴权方式，提交体与表单一致", async () => {
    mocks.api.createModelChannel.mockResolvedValue(
      makeChannel({ id: "c2", name: "DeepSeek" }),
    );
    await render(<ConsoleChannelsPanel enabled />);
    await click('[data-testid="mc-channel-new"]');

    await act(async () => {
      setValue(
        one<HTMLSelectElement>(
          container,
          '[data-testid="mc-field-family"] select',
        ),
        "openai_chat",
      );
    });
    // openai_chat 有「任意预设」的组合 → 默认不限预设，端点不预填
    expect(
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-channel-base-url-input"]',
      ).value,
    ).toBe("");

    await act(async () => {
      setValue(
        one<HTMLSelectElement>(
          container,
          '[data-testid="mc-field-preset"] select',
        ),
        "qihu",
      );
    });
    expect(
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-channel-base-url-input"]',
      ).value,
    ).toBe("https://api.360.cn/v1");

    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-channel-name-input"]',
        ),
        "DeepSeek",
      );
    });
    await click('[data-testid="mc-channel-save"]');

    expect(mocks.api.createModelChannel).toHaveBeenCalledTimes(1);
    expect(mocks.api.createModelChannel).toHaveBeenCalledWith({
      name: "DeepSeek",
      protocol_family: "openai_chat",
      base_url: "https://api.360.cn/v1",
      auth_style: "bearer",
      preset: "qihu",
      enabled: true,
      extra_json: {},
      sort_order: 0,
    });
  });

  it("切换预设时端点跟着换：上一个预设带出的默认端点不残留，手填过的端点不动", async () => {
    await render(<ConsoleChannelsPanel enabled />);
    await click('[data-testid="mc-channel-new"]');
    const baseUrl = () =>
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-channel-base-url-input"]',
      ).value;
    const authStyle = () =>
      one<HTMLSelectElement>(
        container,
        '[data-testid="mc-field-auth-style"] select',
      ).value;
    const pickPreset = (preset: string) =>
      act(async () => {
        setValue(
          one<HTMLSelectElement>(
            container,
            '[data-testid="mc-field-preset"] select',
          ),
          preset,
        );
      });

    await pickPreset("qihu");
    expect(baseUrl()).toBe("https://api.360.cn/v1");

    // qihu → ark：端点与鉴权方式一起换，不留「360 的端点 + 方舟的鉴权」这种错配
    await pickPreset("ark");
    expect(baseUrl()).toBe("https://ark.example/api/v3");
    expect(authStyle()).toBe("raw");

    // ark → 不限预设：预设带出来的端点清空，等管理员自己填
    await pickPreset("");
    expect(baseUrl()).toBe("");

    // 管理员手填的端点：之后切预设也不覆盖
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-channel-base-url-input"]',
        ),
        "https://mine.example/v1",
      );
    });
    await pickPreset("qihu");
    expect(baseUrl()).toBe("https://mine.example/v1");
  });
  it("新建渠道：协议族下拉默认显示的那一项就是提交值，不是空串", async () => {
    await render(<ConsoleChannelsPanel enabled />);
    await click('[data-testid="mc-channel-new"]');
    const select = one<HTMLSelectElement>(
      container,
      '[data-testid="mc-field-family"] select',
    );
    expect(select.value).toBe("openai_chat");

    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-channel-name-input"]',
        ),
        "gw",
      );
    });
    await click('[data-testid="mc-channel-save"]');

    expect(mocks.api.createModelChannel.mock.calls[0]?.[0]).toMatchObject({
      name: "gw",
      protocol_family: "openai_chat",
    });
  });

  it("env 凭据只提交变量名；加密凭据提交后密钥不留在家 DOM 里", async () => {
    const secret = "fake-" + "abcdefghijklmnop";
    mocks.api.addModelChannelCredential.mockResolvedValue({
      id: "k2",
      label: "生产",
      source: "encrypted",
      env_var: null,
      secret_last4: "mnop",
      active: true,
      version: 1,
      created_at: null,
      updated_at: null,
      updated_by: "admin-1",
    });
    await render(<ConsoleChannelsPanel enabled />);
    await click('[data-testid="mc-channel-credential-c1"]');

    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-credential-env-input"]',
        ),
        "MY_NEW_KEY",
      );
    });
    await click('[data-testid="mc-credential-save"]');
    expect(mocks.api.addModelChannelCredential).toHaveBeenLastCalledWith("c1", {
      source: "env",
      env_var: "MY_NEW_KEY",
      label: "",
      activate: true,
    });

    await click('[data-testid="mc-channel-credential-c1"]');
    await act(async () => {
      setValue(
        one<HTMLSelectElement>(
          container,
          '[data-testid="mc-field-credential-source"] select',
        ),
        "encrypted",
      );
    });
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-credential-secret-input"]',
        ),
        secret,
      );
    });
    await click('[data-testid="mc-credential-save"]');

    expect(mocks.api.addModelChannelCredential).toHaveBeenLastCalledWith("c1", {
      source: "encrypted",
      secret,
      label: "",
      activate: true,
    });
    await tick(4);
    expect(
      container.querySelector('[data-testid="mc-credential-form"]'),
      "保存后表单关闭",
    ).toBeNull();
    expect(container.textContent).not.toContain(secret);
    expect(container.innerHTML).not.toContain(secret);
  });

  it("未配置主密钥时禁用加密来源并说明原因", async () => {
    mocks.api.fetchModelConfigForms.mockResolvedValue({
      ...FORMS,
      master_key_configured: false,
    });
    await render(<ConsoleChannelsPanel enabled />);
    await click('[data-testid="mc-channel-credential-c1"]');
    const option = one<HTMLOptionElement>(
      container,
      '[data-testid="mc-field-credential-source"] option[value="encrypted"]',
    );
    expect(option.disabled).toBe(true);
    expect(shows("mcMasterKeyMissing")).toBe(true);
  });

  it("渠道探活未通过时把网关的结论带回来", async () => {
    mocks.api.probeModelChannel.mockResolvedValue({
      ok: false,
      probe_status: "fail",
      http_status: 401,
      error: "鉴权失败（HTTP 401）",
      estimated_cost: null,
    });
    await render(<ConsoleChannelsPanel enabled />);
    await click('[data-testid="mc-channel-probe-c1"]');
    expect(mocks.api.probeModelChannel).toHaveBeenCalledWith("c1");
    expect(mocks.toast.error).toHaveBeenCalledTimes(1);
    expect(String(mocks.toast.error.mock.calls[0]?.[0])).toContain(
      "鉴权失败（HTTP 401）",
    );
  });

  it("工具类协议族的渠道行不渲染「探活」：渠道级探活对它们必然 422", async () => {
    mocks.api.fetchModelChannels.mockResolvedValue({
      channels: [
        makeChannel({
          id: "c1",
          name: "对话渠道",
          protocol_family: "openai_chat",
        }),
        makeChannel({
          id: "c2",
          name: "360 语音合成",
          protocol_family: "sse_tts",
        }),
        makeChannel({
          id: "c3",
          name: "火山语音合成",
          protocol_family: "openspeech_tts",
          preset: "volcengine",
        }),
      ],
      registry_version: 4,
    });
    await render(<ConsoleChannelsPanel enabled />);
    expect(
      container.querySelector('[data-testid="mc-channel-probe-c1"]'),
    ).not.toBeNull();
    expect(
      container.querySelector('[data-testid="mc-channel-probe-c2"]'),
    ).toBeNull();
    expect(
      container.querySelector('[data-testid="mc-channel-probe-c3"]'),
    ).toBeNull();
    expect(mocks.api.probeModelChannel).not.toHaveBeenCalled();
  });

  it("启停渠道走乐观锁：带上读取时的 version", async () => {
    mocks.api.patchModelChannel.mockResolvedValue(
      makeChannel({ enabled: false, version: 4 }),
    );
    await render(<ConsoleChannelsPanel enabled />);
    await act(async () => {
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-channel-enabled-c1"]',
      ).click();
    });
    await tick(3);
    expect(mocks.api.patchModelChannel).toHaveBeenCalledWith("c1", {
      version: 3,
      enabled: false,
    });
  });

  it("版本冲突时提示刷新而不是报一堆原始错误", async () => {
    mocks.api.patchModelChannel.mockRejectedValue(
      new ModelConfigApiError(
        409,
        "数据已被其他人修改，请刷新后重试。",
        "version_conflict",
      ),
    );
    await render(<ConsoleChannelsPanel enabled />);
    await act(async () => {
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-channel-enabled-c1"]',
      ).click();
    });
    await tick(3);
    expect(labels("mcVersionConflict")).toContain(
      String(mocks.toast.error.mock.calls[0]?.[0]),
    );
  });

  it("版本冲突后自动刷新渠道列表：否则列表里还是旧 version，再点一次还是 409", async () => {
    mocks.api.patchModelChannel.mockRejectedValue(
      new ModelConfigApiError(409, "已被他人修改", "version_conflict"),
    );
    await render(<ConsoleChannelsPanel enabled />);
    const before = mocks.api.fetchModelChannels.mock.calls.length;
    await act(async () => {
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-channel-enabled-c1"]',
      ).click();
    });
    await tick(3);
    expect(mocks.api.fetchModelChannels.mock.calls.length).toBeGreaterThan(
      before,
    );
  });

  it("删除凭据先确认，确认后带读取时的 version 发 DELETE", async () => {
    mocks.api.deleteModelChannelCredential.mockResolvedValue(undefined);
    await render(<ConsoleChannelsPanel enabled />);
    await click('[data-testid="mc-credential-delete-k1"]');
    expect(
      mocks.api.deleteModelChannelCredential,
      "加密凭据不回显，删掉找不回，必须先确认",
    ).not.toHaveBeenCalled();

    const confirmButton = buttonWithText("确定");
    expect(confirmButton, "弹出确认框").toBeTruthy();
    await clickGlobal(confirmButton!);
    expect(mocks.api.deleteModelChannelCredential).toHaveBeenCalledWith(
      "c1",
      "k1",
      1,
    );
  });

  it("取消删除凭据不发请求", async () => {
    await render(<ConsoleChannelsPanel enabled />);
    await click('[data-testid="mc-credential-delete-k1"]');
    const cancelButton = buttonWithText("取消");
    expect(cancelButton).toBeTruthy();
    await clickGlobal(cancelButton!);
    expect(mocks.api.deleteModelChannelCredential).not.toHaveBeenCalled();
  });

  it("名册状态读取失败：显示可重试的错误，来源 / 降级提醒不静默消失", async () => {
    mocks.api.fetchModelConfigRegistry.mockRejectedValue(
      new Error("gateway down"),
    );
    await render(<ConsoleChannelsPanel enabled />);
    const notice = container.querySelector('[data-testid="mc-notice-error"]');
    expect(notice, "读取失败要有可见提示").not.toBeNull();
    expect(shows("mcRegistryError")).toBe(true);
  });

  it("降级横幅带原因：管理员要知道名册为什么没从库里读出来", async () => {
    mocks.api.fetchModelConfigRegistry.mockResolvedValue(
      makeRegistry({
        registry_source: "yaml-degraded",
        registry_error: "系统默认 m-a 的凭据解析不出来（渠道没有启用中的凭据）",
        registry_error_code: "system_default_unusable",
      }),
    );
    await render(<ConsoleChannelsPanel enabled />);

    expect(
      one(container, '[data-testid="mc-notice-degraded"]').textContent,
    ).toContain("凭据解析不出来");
    expect(
      container.querySelector('[data-testid="mc-notice-live"]'),
    ).toBeNull();
  });

  it("读库正常但最近一次重建失败：说明运行时仍在用上一份名册，并带原因", async () => {
    mocks.api.fetchModelConfigRegistry.mockResolvedValue(
      makeRegistry({
        registry_source: "db",
        registry_error: "mode_defaults.flash 指不到名册里的模型",
        registry_error_code: "mode_default_missing",
      }),
    );
    await render(<ConsoleChannelsPanel enabled />);

    expect(
      container.querySelector('[data-testid="mc-notice-live"]'),
      "上一份快照还在服务，读库状态照常显示",
    ).not.toBeNull();
    expect(
      one(container, '[data-testid="mc-notice-stale"]').textContent,
    ).toContain("mode_defaults.flash");
  });

  it("生图 / 生视频待重启、物化时有绑定被跳过：都摆在面板顶部", async () => {
    mocks.api.fetchModelConfigRegistry.mockResolvedValue(
      makeRegistry({
        registry_source: "db",
        media_restart_pending: true,
        materialize_warnings: [
          "对话模型 m-bare 未进运行时名册：渠道没有启用中的凭据。",
        ],
      }),
    );
    await render(<ConsoleChannelsPanel enabled />);

    expect(shows("mcMediaRestartPending")).toBe(true);
    expect(
      one(container, '[data-testid="mc-notice-materialize"]').textContent,
    ).toContain("m-bare");
  });

  it("名册状态刷新失败：只留错误条，不拿上一次读到的旧状态继续提示「待重启 / 有绑定被跳过」", async () => {
    mocks.api.fetchModelConfigRegistry.mockResolvedValue(
      makeRegistry({
        registry_source: "db",
        media_restart_pending: true,
        materialize_warnings: [
          "对话模型 m-bare 未进运行时名册：渠道没有启用中的凭据。",
        ],
      }),
    );
    await render(<ConsoleChannelsPanel enabled />);
    expect(
      container.querySelector('[data-testid="mc-notice-restart"]'),
    ).not.toBeNull();

    // React Query 失败时保留上一次的 data：此刻 isError=true，而 data 还是旧快照。
    // 「读不到」与「读到了的旧状态」不能并排出现——只留错误条
    mocks.api.fetchModelConfigRegistry.mockRejectedValue(
      new Error("gateway down"),
    );
    await act(async () => {
      await queryClient.invalidateQueries();
    });
    await tick();

    expect(shows("mcRegistryError")).toBe(true);
    for (const testid of [
      "mc-notice-restart",
      "mc-notice-materialize",
      "mc-notice-stale",
      "mc-notice-degraded",
      "mc-notice-live",
    ]) {
      expect(
        container.querySelector(`[data-testid="${testid}"]`),
        testid,
      ).toBeNull();
    }
  });

  it("表单 schema 读取失败：显示错误与重试，不渲染成「还没有渠道」的空态", async () => {
    mocks.api.fetchModelConfigForms.mockRejectedValue(
      new Error("gateway down"),
    );
    mocks.api.fetchModelChannels.mockResolvedValue({
      channels: [],
      registry_version: 4,
    });
    await render(<ConsoleChannelsPanel enabled />);
    expect(
      container.querySelector('[data-testid="mc-forms-error"]'),
    ).not.toBeNull();
    expect(
      container.querySelector('[data-testid="mc-channels-empty"]'),
      "请求失败不是空数据",
    ).toBeNull();
  });

  it("探活进行中：行内启停与探活按钮一并禁用，避免并发写互相覆盖", async () => {
    let releaseProbe!: (value: unknown) => void;
    mocks.api.probeModelChannel.mockImplementation(
      () =>
        new Promise((resolve) => {
          releaseProbe = resolve;
        }),
    );
    await render(<ConsoleChannelsPanel enabled />);
    await click('[data-testid="mc-channel-probe-c1"]');

    const toggle = () =>
      one<HTMLInputElement>(container, '[data-testid="mc-channel-enabled-c1"]');
    expect(toggle().disabled).toBe(true);
    expect(
      one<HTMLButtonElement>(container, '[data-testid="mc-channel-probe-c1"]')
        .disabled,
    ).toBe(true);

    releaseProbe({
      ok: true,
      probe_status: "pass",
      http_status: 200,
      duration_ms: 1,
      estimated_cost: null,
      error: null,
    });
    await tick(4);
    expect(toggle().disabled).toBe(false);
  });

  it("删除凭据的请求进行中：启停复选框禁用", async () => {
    let releaseDelete!: () => void;
    mocks.api.deleteModelChannelCredential.mockImplementation(
      () =>
        new Promise<void>((resolve) => {
          releaseDelete = resolve;
        }),
    );
    await render(<ConsoleChannelsPanel enabled />);
    await click('[data-testid="mc-credential-delete-k1"]');
    await clickGlobal(buttonWithText("确定")!);

    const toggle = () =>
      one<HTMLInputElement>(container, '[data-testid="mc-channel-enabled-c1"]');
    expect(toggle().disabled).toBe(true);

    releaseDelete();
    await tick(4);
    expect(toggle().disabled).toBe(false);
  });

  it("写成功后渠道列表重取在途：行内写按钮禁用（否则带的是旧 version，再点一次还是 409）", async () => {
    let listCalls = 0;
    let releaseRefetch!: (value: unknown) => void;
    mocks.api.fetchModelChannels.mockImplementation(async () => {
      listCalls += 1;
      if (listCalls === 1) return { channels: [CHANNEL], registry_version: 4 };
      return new Promise((resolve) => {
        releaseRefetch = resolve;
      });
    });
    mocks.api.patchModelChannel.mockResolvedValue(
      makeChannel({ enabled: false, version: 4 }),
    );
    await render(<ConsoleChannelsPanel enabled />);
    await act(async () => {
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-channel-enabled-c1"]',
      ).click();
    });
    await tick(4);
    expect(mocks.api.patchModelChannel).toHaveBeenCalledTimes(1);
    expect(listCalls, "写成功后列表在重取").toBe(2);

    const toggle = () =>
      one<HTMLInputElement>(container, '[data-testid="mc-channel-enabled-c1"]');
    expect(toggle().disabled).toBe(true);
    expect(
      one<HTMLButtonElement>(container, '[data-testid="mc-channel-probe-c1"]')
        .disabled,
    ).toBe(true);
    expect(
      one<HTMLButtonElement>(
        container,
        '[data-testid="mc-credential-delete-k1"]',
      ).disabled,
    ).toBe(true);

    releaseRefetch({
      channels: [makeChannel({ enabled: false, version: 4 })],
      registry_version: 4,
    });
    await tick(4);
    expect(toggle().disabled, "新列表回来后恢复").toBe(false);
  });

  it("渠道保存还在途时另开一张表单：迟到的回调不关掉新表单、不丢已填内容", async () => {
    mocks.api.fetchModelChannels.mockResolvedValue({
      channels: [CHANNEL, makeChannel({ id: "c2", name: "DeepSeek" })],
      registry_version: 4,
    });
    let releaseSave!: (value: unknown) => void;
    mocks.api.patchModelChannel.mockImplementation(
      () =>
        new Promise((resolve) => {
          releaseSave = resolve;
        }),
    );
    await render(<ConsoleChannelsPanel enabled />);
    await click('[data-testid="mc-channel-edit-c1"]');
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-channel-name-input"]',
        ),
        "360 改名",
      );
    });
    await click('[data-testid="mc-channel-save"]');
    expect(mocks.api.patchModelChannel).toHaveBeenCalledTimes(1);

    // 保存还在途：管理员改主意，开了另一条渠道的表单并填了内容
    await click('[data-testid="mc-channel-edit-c2"]');
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-channel-name-input"]',
        ),
        "DeepSeek 改名",
      );
    });

    releaseSave(makeChannel({ name: "360 改名", version: 4 }));
    await tick(4);

    expect(mocks.toast.success).toHaveBeenCalled();
    expect(
      container.querySelector('[data-testid="mc-channel-form"]'),
      "c1 的保存回调不能把 c2 的表单关掉",
    ).not.toBeNull();
    expect(
      one<HTMLInputElement>(container, '[data-testid="mc-channel-name-input"]')
        .value,
      "新表单里已填的内容不能丢",
    ).toBe("DeepSeek 改名");
  });

  it("添加凭据还在途时另开一张凭据表单：迟到的回调不清掉新表单里的密钥", async () => {
    const firstSecret = "fake-" + "first-secret-0001";
    const secondSecret = "fake-" + "second-secret-0002";
    mocks.api.fetchModelChannels.mockResolvedValue({
      channels: [
        CHANNEL,
        makeChannel({ id: "c2", name: "DeepSeek", credentials: [] }),
      ],
      registry_version: 4,
    });
    let releaseAdd!: (value: unknown) => void;
    mocks.api.addModelChannelCredential.mockImplementation(
      () =>
        new Promise((resolve) => {
          releaseAdd = resolve;
        }),
    );
    const fillSecret = async (secret: string) => {
      await act(async () => {
        setValue(
          one<HTMLSelectElement>(
            container,
            '[data-testid="mc-field-credential-source"] select',
          ),
          "encrypted",
        );
      });
      await act(async () => {
        setValue(
          one<HTMLInputElement>(
            container,
            '[data-testid="mc-credential-secret-input"]',
          ),
          secret,
        );
      });
    };

    await render(<ConsoleChannelsPanel enabled />);
    await click('[data-testid="mc-channel-credential-c1"]');
    await fillSecret(firstSecret);
    await click('[data-testid="mc-credential-save"]');
    expect(mocks.api.addModelChannelCredential).toHaveBeenLastCalledWith("c1", {
      source: "encrypted",
      secret: firstSecret,
      label: "",
      activate: true,
    });

    // 还在途：管理员另开了一条渠道的凭据表单并填了密钥
    await click('[data-testid="mc-channel-credential-c2"]');
    await fillSecret(secondSecret);

    releaseAdd({
      id: "k2",
      label: "",
      source: "encrypted",
      env_var: null,
      secret_last4: "0001",
      active: true,
      version: 1,
      created_at: null,
      updated_at: null,
      updated_by: "admin-1",
    });
    await tick(4);

    expect(
      container.querySelector('[data-testid="mc-credential-form"]'),
      "c1 的保存回调不能把 c2 的凭据表单关掉",
    ).not.toBeNull();
    expect(
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-credential-secret-input"]',
      ).value,
      "新表单里已填的密钥不能被清掉",
    ).toBe(secondSecret);
  });

  it("编辑协议族已不可用的存量渠道：下拉保留它并标注，不显示成另一项", async () => {
    mocks.api.fetchModelChannels.mockResolvedValue({
      channels: [makeChannel({ protocol_family: "sse_tts", preset: null })],
      registry_version: 4,
    });
    await render(<ConsoleChannelsPanel enabled />);
    await click('[data-testid="mc-channel-edit-c1"]');
    const select = one<HTMLSelectElement>(
      container,
      '[data-testid="mc-field-family"] select',
    );
    expect(select.value).toBe("sse_tts");
    expect(
      [...select.options].find((option) => option.value === "sse_tts")
        ?.textContent,
    ).toContain("已不可用");
  });

  it("编辑中的渠道已从列表消失：关掉表单，不拿 version=0 去撞乐观锁", async () => {
    await render(<ConsoleChannelsPanel enabled />);
    await click('[data-testid="mc-channel-edit-c1"]');
    expect(
      container.querySelector('[data-testid="mc-channel-form"]'),
    ).not.toBeNull();

    // 另一位管理员改动后列表重取，这条渠道不在了
    mocks.api.fetchModelChannels.mockResolvedValue({
      channels: [],
      registry_version: 5,
    });
    await act(async () => {
      await queryClient.invalidateQueries();
    });
    await tick(4);
    expect(
      container.querySelector('[data-testid="mc-channel-form"]'),
      "渠道没了表单跟着关",
    ).toBeNull();
    expect(mocks.api.patchModelChannel).not.toHaveBeenCalled();
  });

  // ── 能力配置 ──────────────────────────────────────────────────────────

  it("渲染绑定表：默认 / 未定价 / 回退，参数摘要", async () => {
    await render(<ConsoleCapabilitiesPanel enabled />);
    const first = one(container, '[data-testid="mc-binding-row-b1"]');
    expect(first.textContent).toContain("m-b1");
    expect(
      labels("mcSystemDefault").some((label) =>
        first.textContent?.includes(label),
      ),
      "默认绑定带「系统默认」标",
    ).toBe(true);
    const second = one(container, '[data-testid="mc-binding-row-b2"]');
    expect(second.textContent).toContain("flash / ultra");
    expect(
      labels("mcUnpriced").some((label) => second.textContent?.includes(label)),
      "未定价绑定带标",
    ).toBe(true);
    expect(
      one(container, '[data-testid="mc-capability-notes"]').textContent,
    ).toContain("系统默认");
    // 回退下拉的候选 = 同能力下其他启用的绑定
    const options = [
      ...one(
        container,
        '[data-testid="mc-binding-row-b1"] select',
      ).querySelectorAll("option"),
    ].map((option) => option.value);
    expect(options).toEqual(["", "b2"]);
  });

  it("回退下拉只列生效中的绑定：停用 / 渠道已停用的不出现；当前值被排除时保留并标注", async () => {
    // b4 挂在一条已停用的渠道下：绑定行自带 channel_enabled，列表里已有，不用新增接口
    mocks.api.fetchModelChannels.mockResolvedValue({
      channels: [
        CHANNEL,
        makeChannel({ id: "c2", name: "备用", enabled: false }),
      ],
      registry_version: 4,
    });
    mocks.api.fetchCapabilityBindings.mockResolvedValue({
      bindings: [
        makeBinding("b1", {
          priority: 1,
          is_system_default: true,
          params: {},
          fallback_binding_id: "b3",
        }),
        makeBinding("b2", { priority: 2, fallback_binding_id: "b4" }),
        makeBinding("b3", { priority: 3, enabled: false }),
        makeBinding("b4", {
          priority: 4,
          channel_id: "c2",
          channel_name: "备用",
          channel_enabled: false,
        }),
      ],
      registry_version: 4,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);

    const valuesIn = (rowId: string) =>
      [
        ...one(
          container,
          `[data-testid="mc-binding-row-${rowId}"] select`,
        ).querySelectorAll("option"),
      ].map((option) => option.value);
    const optionIn = (rowId: string, value: string): HTMLOptionElement => {
      const option = [
        ...one(
          container,
          `[data-testid="mc-binding-row-${rowId}"] select`,
        ).querySelectorAll("option"),
      ].find((item) => item.value === value);
      if (!option) throw new Error(`row ${rowId} has no option ${value}`);
      return option;
    };

    // 不生效的绑定（自身停用 b3、渠道停用 b4）不进任何一行的候选：挂上去也不会生效
    expect(valuesIn("b3")).toEqual(["", "b1", "b2"]);
    expect(valuesIn("b4")).toEqual(["", "b1", "b2"]);

    // 但它们仍是别人的当前值：留着、不可选、标出原因，而不是凭空消失
    const keptDisabled = optionIn("b1", "b3");
    expect(keptDisabled.disabled, "停用的当前值不可选").toBe(true);
    expect(keptDisabled.textContent).toContain("m-b3");
    expect(
      labels("mcFallbackTargetInactive").some((label) =>
        keptDisabled.textContent?.includes(label),
      ),
      "停用的回退目标标「已停用」",
    ).toBe(true);
    const keptChannelOff = optionIn("b2", "b4");
    expect(keptChannelOff.disabled, "渠道停用的当前值不可选").toBe(true);
    expect(keptChannelOff.textContent).toContain("m-b4");
    expect(
      labels("mcChannelDisabled").some((label) =>
        keptChannelOff.textContent?.includes(label),
      ),
      "渠道停用的回退目标标「渠道已停用」",
    ).toBe(true);

    // 表单同口径：新建时不列不生效的；编辑时保留当前值
    const formSelect = () =>
      one<HTMLSelectElement>(
        container,
        '[data-testid="mc-field-binding-fallback"] select',
      );
    await click('[data-testid="mc-binding-new"]');
    expect([...formSelect().options].map((option) => option.value)).toEqual([
      "",
      "b1",
      "b2",
    ]);
    await click('[data-testid="mc-binding-edit-b1"]');
    expect(formSelect().value).toBe("b3");
    expect([...formSelect().options].map((option) => option.value)).toEqual([
      "",
      "b2",
      "b3",
    ]);
    expect(
      formSelect().querySelector<HTMLOptionElement>('option[value="b3"]')
        ?.disabled,
      "表单里保留的停用当前值同样不可选",
    ).toBe(true);
  });

  it("参数表单由后端 JSON Schema 驱动，提交时丢掉等于默认值的字段", async () => {
    mocks.api.createCapabilityBinding.mockResolvedValue(
      makeBinding("b3", { priority: 3 }),
    );
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-new"]');

    // 声明字段逐个渲染：文本框 / 多选 / 开关 / JSON 区，外加高级参数区
    expect(
      one<HTMLInputElement>(container, '[data-testid="mc-param-use"] input')
        .value,
    ).toBe("deerflow.models.patched_openai:PatchedChatOpenAI");
    for (const mode of ["flash", "standard", "ultra"]) {
      expect(
        container.querySelector(`[data-testid="mc-param-modes-${mode}"]`),
        mode,
      ).not.toBeNull();
    }
    expect(
      one(
        container,
        '[data-testid="mc-param-supports_vision"] input[type="checkbox"]',
      ),
    ).not.toBeNull();
    expect(
      one(
        container,
        '[data-testid="mc-param-when_thinking_enabled"] [data-testid="mc-json-input"]',
      ),
    ).not.toBeNull();
    expect(
      one(
        container,
        '[data-testid="mc-param-extra"] [data-testid="mc-param-extra-input"]',
      ),
    ).not.toBeNull();

    await act(async () => {
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-param-modes-flash"]',
      ).click();
    });
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-name-input"]',
        ),
        "m-new",
      );
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-model-input"]',
        ),
        "up-new",
      );
    });
    // 关掉「保存后探活」：这条用例只验提交体
    await act(async () => {
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-binding-probe-first"]',
      ).click();
    });
    await click('[data-testid="mc-binding-save"]');

    expect(mocks.api.createCapabilityBinding).toHaveBeenCalledTimes(1);
    expect(mocks.api.createCapabilityBinding).toHaveBeenCalledWith({
      channel_id: "c1",
      capability: "llm",
      name: "m-new",
      upstream_model: "up-new",
      params: { modes: ["flash"] },
      visible_to_users: false,
      is_system_default: false,
      fallback_binding_id: null,
      enabled: true,
    });
  });

  it("高级参数里写密钥字段：当场拦下，不进提交体", async () => {
    mocks.api.createCapabilityBinding.mockResolvedValue(
      makeBinding("b3", { priority: 3 }),
    );
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-new"]');
    await act(async () => {
      setValue(
        one<HTMLTextAreaElement>(
          container,
          '[data-testid="mc-param-extra-input"]',
        ),
        '{"api_key": "fake-secret-value", "max_tokens": 10}',
      );
    });
    await tick();
    expect(
      container.querySelector('[data-testid="mc-param-extra-error"]'),
      "密钥样的键要报错",
    ).not.toBeNull();

    await act(async () => {
      setValue(
        one<HTMLTextAreaElement>(
          container,
          '[data-testid="mc-param-extra-input"]',
        ),
        '{"max_tokens": 10}',
      );
    });
    await tick();
    expect(
      container.querySelector('[data-testid="mc-param-extra-error"]'),
    ).toBeNull();

    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-name-input"]',
        ),
        "m-new",
      );
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-model-input"]',
        ),
        "up-new",
      );
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-binding-probe-first"]',
      ).click();
    });
    await click('[data-testid="mc-binding-save"]');
    expect(mocks.api.createCapabilityBinding.mock.calls[0]?.[0]).toMatchObject({
      params: { max_tokens: 10 },
    });
  });

  it("OAuth 端点 URL 是普通参数：authorization_url 等进提交体，不再被当成密钥", async () => {
    mocks.api.createCapabilityBinding.mockResolvedValue(
      makeBinding("b3", { priority: 3 }),
    );
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-new"]');
    await act(async () => {
      setValue(
        one<HTMLTextAreaElement>(
          container,
          '[data-testid="mc-param-extra-input"]',
        ),
        '{"authorization_url": "https://idp.example/authorize", "token_url": "https://idp.example/token"}',
      );
    });
    await tick();
    expect(
      container.querySelector('[data-testid="mc-param-extra-error"]'),
      "OAuth 端点 URL 不该被当成密钥",
    ).toBeNull();

    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-name-input"]',
        ),
        "m-new",
      );
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-model-input"]',
        ),
        "up-new",
      );
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-binding-probe-first"]',
      ).click();
    });
    await click('[data-testid="mc-binding-save"]');
    expect(mocks.api.createCapabilityBinding.mock.calls[0]?.[0]).toMatchObject({
      params: {
        authorization_url: "https://idp.example/authorize",
        token_url: "https://idp.example/token",
      },
    });
  });

  it("「保存后探活」：先停用建出来，探活通过才启用", async () => {
    const created = makeBinding("b3", {
      priority: 3,
      enabled: false,
      version: 1,
      params: {},
    });
    mocks.api.createCapabilityBinding.mockResolvedValue(created);
    mocks.api.probeCapabilityBinding.mockResolvedValue({
      binding_id: "b3",
      channel_id: "c1",
      capability: "llm",
      tier: "connect",
      ok: true,
      probe_status: "pass",
      http_status: 200,
      duration_ms: 5,
      estimated_cost: null,
      error: null,
    });
    mocks.api.patchCapabilityBinding.mockResolvedValue({
      ...created,
      enabled: true,
      version: 2,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-new"]');
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-name-input"]',
        ),
        "m-new",
      );
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-model-input"]',
        ),
        "up-new",
      );
    });
    await click('[data-testid="mc-binding-save"]');
    await tick(6);

    expect(mocks.api.createCapabilityBinding.mock.calls[0]?.[0]).toMatchObject({
      enabled: false,
    });
    expect(mocks.api.probeCapabilityBinding).toHaveBeenCalledWith(
      "b3",
      "connect",
    );
    expect(mocks.api.patchCapabilityBinding).toHaveBeenCalledWith("b3", {
      version: 1,
      enabled: true,
    });
  });

  it("探活未通过：绑定保持停用，不发启用请求", async () => {
    const created = makeBinding("b3", {
      priority: 3,
      enabled: false,
      version: 1,
      params: {},
    });
    mocks.api.createCapabilityBinding.mockResolvedValue(created);
    mocks.api.probeCapabilityBinding.mockResolvedValue({
      binding_id: "b3",
      channel_id: "c1",
      capability: "llm",
      tier: "connect",
      ok: false,
      probe_status: "fail",
      http_status: 401,
      duration_ms: 5,
      estimated_cost: null,
      error: "鉴权失败（HTTP 401）",
    });
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-new"]');
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-name-input"]',
        ),
        "m-new",
      );
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-model-input"]',
        ),
        "up-new",
      );
    });
    await click('[data-testid="mc-binding-save"]');
    await tick(6);

    expect(mocks.api.patchCapabilityBinding).not.toHaveBeenCalled();
    expect(String(mocks.toast.warning.mock.calls[0]?.[0])).toContain(
      "鉴权失败（HTTP 401）",
    );
    expect(
      container.querySelector('[data-testid="mc-binding-form"]'),
    ).toBeNull();
  });

  it("协议族还没接探针时不拦：无法判断就不替管理员做决定，照常启用", async () => {
    const created = makeBinding("b3", {
      priority: 3,
      enabled: false,
      version: 1,
      params: {},
    });
    mocks.api.createCapabilityBinding.mockResolvedValue(created);
    mocks.api.probeCapabilityBinding.mockRejectedValue(
      new ModelConfigApiError(
        422,
        "协议族 'openai_chat' 的探针尚未接入。",
        "probe_unsupported",
      ),
    );
    mocks.api.patchCapabilityBinding.mockResolvedValue({
      ...created,
      enabled: true,
      version: 2,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-new"]');
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-name-input"]',
        ),
        "m-new",
      );
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-model-input"]',
        ),
        "up-new",
      );
    });
    await click('[data-testid="mc-binding-save"]');
    await tick(6);
    expect(mocks.api.patchCapabilityBinding).toHaveBeenCalledWith("b3", {
      version: 1,
      enabled: true,
    });
  });

  it("协议族没接探针、照常启用之后也提示已保存：不能只关表单不吭声", async () => {
    const created = makeBinding("b3", {
      priority: 3,
      enabled: false,
      version: 1,
      params: {},
    });
    mocks.api.createCapabilityBinding.mockResolvedValue(created);
    mocks.api.probeCapabilityBinding.mockRejectedValue(
      new ModelConfigApiError(
        422,
        "协议族 'openai_chat' 的探针尚未接入。",
        "probe_unsupported",
      ),
    );
    mocks.api.patchCapabilityBinding.mockResolvedValue({
      ...created,
      enabled: true,
      version: 2,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-new"]');
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-name-input"]',
        ),
        "m-new",
      );
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-model-input"]',
        ),
        "up-new",
      );
    });
    await click('[data-testid="mc-binding-save"]');
    await tick(6);

    expect(mocks.toast.success).toHaveBeenCalled();
    expect(
      container.querySelector('[data-testid="mc-binding-form"]'),
    ).toBeNull();
  });

  it("探活通过但启用失败：关表单，并说明绑定已创建但保持停用", async () => {
    const created = makeBinding("b3", {
      priority: 3,
      enabled: false,
      version: 1,
      params: {},
    });
    mocks.api.createCapabilityBinding.mockResolvedValue(created);
    mocks.api.probeCapabilityBinding.mockResolvedValue({
      binding_id: "b3",
      channel_id: "c1",
      capability: "llm",
      tier: "connect",
      ok: true,
      probe_status: "pass",
      http_status: 200,
      duration_ms: 5,
      estimated_cost: null,
      error: null,
    });
    mocks.api.patchCapabilityBinding.mockRejectedValue(
      new ModelConfigApiError(409, "已被他人修改", "version_conflict"),
    );
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-new"]');
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-name-input"]',
        ),
        "m-new",
      );
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-model-input"]',
        ),
        "up-new",
      );
    });
    await click('[data-testid="mc-binding-save"]');
    await tick(6);

    expect(
      container.querySelector('[data-testid="mc-binding-form"]'),
      "绑定已经建出来了，表单不该还开着让人以为没保存",
    ).toBeNull();
    expect(
      mocks.toast.warning.mock.calls
        .map((call) => String(call[0]))
        .some((text) => text.includes("保持停用")),
    ).toBe(true);
  });

  it("探活链路走到一半时切到别的能力并开了新表单：迟到的回调不关别人的表单", async () => {
    const created = makeBinding("b3", {
      priority: 3,
      enabled: false,
      version: 1,
      params: {},
    });
    mocks.api.createCapabilityBinding.mockResolvedValue(created);
    let releaseProbe!: (value: unknown) => void;
    mocks.api.probeCapabilityBinding.mockImplementation(
      () =>
        new Promise((resolve) => {
          releaseProbe = resolve;
        }),
    );
    mocks.api.patchCapabilityBinding.mockResolvedValue({
      ...created,
      enabled: true,
      version: 2,
    });
    mocks.api.fetchModelChannels.mockResolvedValue({
      channels: [
        CHANNEL,
        makeChannel({
          id: "c2",
          name: "ark",
          protocol_family: "ark_async_task",
          preset: "ark",
          base_url: "https://ark.example/api/v3",
          auth_style: "raw",
          credentials: [],
        }),
      ],
      registry_version: 4,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-new"]');
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-name-input"]',
        ),
        "m-new",
      );
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-model-input"]',
        ),
        "up-new",
      );
    });
    await click('[data-testid="mc-binding-save"]');
    await tick(3);
    expect(mocks.api.probeCapabilityBinding).toHaveBeenCalledTimes(1);

    await click('[data-testid="mc-capability-tab-image"]');
    await click('[data-testid="mc-binding-new"]');
    expect(
      container.querySelector('[data-testid="mc-binding-form"]'),
    ).not.toBeNull();

    releaseProbe({
      binding_id: "b3",
      channel_id: "c1",
      capability: "llm",
      tier: "connect",
      ok: true,
      probe_status: "pass",
      http_status: 200,
      duration_ms: 5,
      estimated_cost: null,
      error: null,
    });
    await tick(6);

    expect(
      mocks.api.patchCapabilityBinding,
      "启用照常发出：绑定不该因为管理员切了页签就停在停用",
    ).toHaveBeenCalledWith("b3", {
      version: 1,
      enabled: true,
    });
    expect(
      container.querySelector('[data-testid="mc-binding-form"]'),
      "别的能力上新开的表单不能被迟到的回调关掉",
    ).not.toBeNull();
  });

  it("保存后探活在途时切走页签（面板被卸载）：链路照常走完，绑定最终启用并给出提示", async () => {
    const created = makeBinding("b3", {
      priority: 3,
      enabled: false,
      version: 1,
      params: {},
    });
    mocks.api.createCapabilityBinding.mockResolvedValue(created);
    let releaseProbe!: (value: unknown) => void;
    mocks.api.probeCapabilityBinding.mockImplementation(
      () =>
        new Promise((resolve) => {
          releaseProbe = resolve;
        }),
    );
    mocks.api.patchCapabilityBinding.mockResolvedValue({
      ...created,
      enabled: true,
      version: 2,
    });

    await render(<ConsolePage />);
    await click('[data-testid="console-tab-advanced"]');
    await click('[data-testid="console-tab-capabilities"]');
    await click('[data-testid="mc-binding-new"]');
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-name-input"]',
        ),
        "m-new",
      );
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-model-input"]',
        ),
        "up-new",
      );
    });
    await click('[data-testid="mc-binding-save"]');
    await tick(3);
    expect(mocks.api.probeCapabilityBinding).toHaveBeenCalledTimes(1);

    // 切到别的页签：console-page 只在选中该页签时渲染能力面板 → 面板被卸载
    await click('[data-testid="console-tab-models"]');
    expect(
      container.querySelector('[data-testid="model-capabilities-panel"]'),
      "前提：切页签确实把能力面板卸载了",
    ).toBeNull();

    releaseProbe({
      binding_id: "b3",
      channel_id: "c1",
      capability: "llm",
      tier: "connect",
      ok: true,
      probe_status: "pass",
      http_status: 200,
      duration_ms: 5,
      estimated_cost: null,
      error: null,
    });
    await tick(6);

    expect(
      mocks.api.patchCapabilityBinding,
      "面板卸载不能把链路掐掉：探活通过后仍要启用",
    ).toHaveBeenCalledWith("b3", { version: 1, enabled: true });
    expect(
      mocks.toast.success,
      "不能出现「探活通过、绑定却仍停用、还零提示」",
    ).toHaveBeenCalled();
  });

  it("停用的绑定不提供「设为系统默认」：后端会拒绝一条停用的默认", async () => {
    mocks.api.fetchCapabilityBindings.mockResolvedValue({
      bindings: [BINDINGS[0], makeBinding("b2", { enabled: false })],
      registry_version: 4,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);

    expect(
      one<HTMLButtonElement>(container, '[data-testid="mc-binding-default-b2"]')
        .disabled,
    ).toBe(true);
  });

  it("编辑中的绑定从列表消失：关掉表单，不留一个保存了没反应的表单", async () => {
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-edit-b2"]');
    expect(
      container.querySelector('[data-testid="mc-binding-form"]'),
    ).not.toBeNull();

    mocks.api.fetchCapabilityBindings.mockResolvedValue({
      bindings: [BINDINGS[0]],
      registry_version: 5,
    });
    await act(async () => {
      await queryClient.invalidateQueries();
    });
    await tick(4);

    expect(
      container.querySelector('[data-testid="mc-binding-form"]'),
    ).toBeNull();
  });

  it("重排提交该能力下的完整 id 序列", async () => {
    mocks.api.reorderCapabilityBindings.mockResolvedValue({
      bindings: [...BINDINGS].reverse(),
    });
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-down-b1"]');
    expect(mocks.api.reorderCapabilityBindings).toHaveBeenCalledWith("llm", [
      "b2",
      "b1",
    ]);
    expect(
      one<HTMLButtonElement>(container, '[data-testid="mc-binding-up-b1"]')
        .disabled,
      "首位不能再上移",
    ).toBe(true);
  });

  it("别的写在途时重排按钮禁用：否则按旧列表提交缺项序列（后端 422）", async () => {
    let releaseProbe!: (value: unknown) => void;
    mocks.api.probeCapabilityBinding.mockImplementation(
      () =>
        new Promise((resolve) => {
          releaseProbe = resolve;
        }),
    );
    mocks.api.reorderCapabilityBindings.mockResolvedValue({
      bindings: [...BINDINGS].reverse(),
    });
    await render(<ConsoleCapabilitiesPanel enabled />);

    await click('[data-testid="mc-binding-generate-b1"]');
    expect(mocks.api.probeCapabilityBinding).toHaveBeenCalledTimes(1);

    await click('[data-testid="mc-binding-down-b1"]');
    expect(
      mocks.api.reorderCapabilityBindings,
      "探活在途时点重排：不能按此刻的旧列表提交序列",
    ).not.toHaveBeenCalled();
    expect(
      one<HTMLButtonElement>(container, '[data-testid="mc-binding-down-b1"]')
        .disabled,
    ).toBe(true);
    expect(
      one<HTMLButtonElement>(container, '[data-testid="mc-binding-up-b2"]')
        .disabled,
    ).toBe(true);

    releaseProbe({
      binding_id: "b1",
      channel_id: "c1",
      capability: "llm",
      tier: "generate",
      ok: true,
      probe_status: "pass",
      http_status: 200,
      duration_ms: 5,
      estimated_cost: null,
      error: null,
    });
    await tick(4);
    expect(
      one<HTMLButtonElement>(container, '[data-testid="mc-binding-down-b1"]')
        .disabled,
      "在途的写结束后恢复",
    ).toBe(false);
  });

  it("写成功后绑定列表重取在途：行内写按钮与重排一并禁用（否则带的是旧 version / 旧列表）", async () => {
    let listCalls = 0;
    let releaseRefetch!: (value: unknown) => void;
    mocks.api.fetchCapabilityBindings.mockImplementation(async () => {
      listCalls += 1;
      if (listCalls === 1) return { bindings: BINDINGS, registry_version: 4 };
      return new Promise((resolve) => {
        releaseRefetch = resolve;
      });
    });
    mocks.api.patchCapabilityBinding.mockResolvedValue({
      ...BINDINGS[1],
      is_system_default: true,
      version: 3,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-default-b2"]');
    await tick(4);
    expect(mocks.api.patchCapabilityBinding).toHaveBeenCalledTimes(1);
    expect(listCalls, "写成功后列表在重取").toBe(2);

    const toggle = () =>
      one<HTMLInputElement>(container, '[data-testid="mc-binding-enabled-b1"]');
    expect(toggle().disabled).toBe(true);
    expect(
      one<HTMLButtonElement>(container, '[data-testid="mc-binding-probe-b1"]')
        .disabled,
    ).toBe(true);
    expect(
      one<HTMLButtonElement>(container, '[data-testid="mc-binding-down-b1"]')
        .disabled,
    ).toBe(true);

    releaseRefetch({ bindings: BINDINGS, registry_version: 4 });
    await tick(4);
    expect(toggle().disabled, "新列表回来后恢复").toBe(false);
    expect(
      one<HTMLButtonElement>(container, '[data-testid="mc-binding-down-b1"]')
        .disabled,
    ).toBe(false);
  });

  it("设为系统默认走乐观锁 PATCH", async () => {
    mocks.api.patchCapabilityBinding.mockResolvedValue({
      ...BINDINGS[1],
      is_system_default: true,
      version: 3,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-default-b2"]');
    expect(mocks.api.patchCapabilityBinding).toHaveBeenCalledWith("b2", {
      version: 2,
      is_system_default: true,
    });
    expect(
      container.querySelector('[data-testid="mc-binding-default-b1"]'),
      "已是默认的不给「设为默认」",
    ).toBeNull();
  });

  it("编辑已有绑定：PATCH 体只带可修改字段（后端 extra=forbid，带 channel_id / capability 会 422）", async () => {
    mocks.api.patchCapabilityBinding.mockResolvedValue({
      ...BINDINGS[1],
      version: 3,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-edit-b2"]');
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-name-input"]',
        ),
        "m-renamed",
      );
    });
    await click('[data-testid="mc-binding-save"]');

    expect(mocks.api.patchCapabilityBinding).toHaveBeenCalledTimes(1);
    const [id, body] = mocks.api.patchCapabilityBinding.mock.calls[0] as [
      string,
      Record<string, unknown>,
    ];
    expect(id).toBe("b2");
    expect(body).toEqual({
      version: 2,
      name: "m-renamed",
      upstream_model: "up-b2",
      params: { modes: ["flash", "ultra"], max_tokens: 4096 },
      visible_to_users: false,
      is_system_default: false,
      fallback_binding_id: null,
      enabled: true,
    });
  });

  it("版本冲突后自动刷新绑定列表：否则列表里还是旧 version，再点一次还是 409", async () => {
    mocks.api.patchCapabilityBinding.mockRejectedValue(
      new ModelConfigApiError(409, "已被他人修改", "version_conflict"),
    );
    await render(<ConsoleCapabilitiesPanel enabled />);
    const before = mocks.api.fetchCapabilityBindings.mock.calls.length;
    await click('[data-testid="mc-binding-default-b2"]');
    expect(mocks.toast.error).toHaveBeenCalledTimes(1);
    expect(mocks.api.fetchCapabilityBindings.mock.calls.length).toBeGreaterThan(
      before,
    );
  });

  it("绑定的能力 × 协议族组合已不可用：保存按钮禁用并说明原因，不是点了没反应", async () => {
    mocks.api.fetchModelChannels.mockResolvedValue({
      channels: [
        CHANNEL,
        makeChannel({
          id: "c9",
          name: "旧渠道",
          protocol_family: "sse_tts",
          preset: null,
        }),
      ],
      registry_version: 4,
    });
    mocks.api.fetchCapabilityBindings.mockImplementation(
      async (capability: string) =>
        capability === "llm"
          ? {
              bindings: [
                BINDINGS[0]!,
                makeBinding("b9", {
                  channel_id: "c9",
                  channel_name: "旧渠道",
                  protocol_family: "sse_tts",
                  preset: null,
                  priority: 9,
                }),
              ],
              registry_version: 4,
            }
          : { bindings: [], registry_version: 4 },
    );
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-edit-b9"]');
    expect(shows("mcComboUnavailable")).toBe(true);
    expect(
      one<HTMLButtonElement>(container, '[data-testid="mc-binding-save"]')
        .disabled,
    ).toBe(true);
  });

  it("高级参数 JSON 刚敲到合法时不被重排成多行（否则光标跳位，第二个键没法接着写）", async () => {
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-new"]');
    const editor = () =>
      one<HTMLTextAreaElement>(
        container,
        '[data-testid="mc-param-extra-input"]',
      );
    const text = '{"max_tokens":10,"temperature":0.5}';
    for (let end = 1; end <= text.length; end += 1) {
      await act(async () => {
        setValue(editor(), text.slice(0, end));
      });
    }
    expect(editor().value).toBe(text);

    // 来源值被外部改写（换成编辑另一条绑定）时草稿仍要跟着重置
    await click('[data-testid="mc-binding-cancel"]');
    await click('[data-testid="mc-binding-edit-b2"]');
    expect(editor().value).toBe(JSON.stringify({ max_tokens: 4096 }, null, 2));
  });

  it("对象型字段的手写 JSON 同样不在刚合法时被重排", async () => {
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-new"]');
    const editor = () =>
      one<HTMLTextAreaElement>(
        container,
        '[data-testid="mc-param-when_thinking_enabled"] [data-testid="mc-json-input"]',
      );
    const text = '{"type":"enabled"}';
    for (let end = 1; end <= text.length; end += 1) {
      await act(async () => {
        setValue(editor(), text.slice(0, end));
      });
    }
    expect(editor().value).toBe(text);
  });

  it("「保存后探活」勾了系统默认：建的时候不带默认位，探活通过后在同一次保存里「启用 + 设为默认」", async () => {
    const created = makeBinding("b3", {
      priority: 3,
      enabled: false,
      version: 1,
      params: {},
    });
    mocks.api.createCapabilityBinding.mockResolvedValue(created);
    mocks.api.probeCapabilityBinding.mockResolvedValue({
      binding_id: "b3",
      channel_id: "c1",
      capability: "llm",
      tier: "connect",
      ok: true,
      probe_status: "pass",
      http_status: 200,
      duration_ms: 5,
      estimated_cost: null,
      error: null,
    });
    mocks.api.patchCapabilityBinding.mockResolvedValue({
      ...created,
      enabled: true,
      is_system_default: true,
      version: 2,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-new"]');
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-name-input"]',
        ),
        "m-new",
      );
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-model-input"]',
        ),
        "up-new",
      );
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-binding-default-input"]',
      ).click();
    });
    await click('[data-testid="mc-binding-save"]');
    await tick(6);

    // 后端拒绝「停用的系统默认」：默认位要等启用时才落
    expect(mocks.api.createCapabilityBinding.mock.calls[0]?.[0]).toMatchObject({
      enabled: false,
      is_system_default: false,
    });
    expect(mocks.api.patchCapabilityBinding).toHaveBeenCalledWith("b3", {
      version: 1,
      enabled: true,
      is_system_default: true,
    });
  });

  it("编辑已有绑定：表单里的「启用」开关随保存一起提交，不被静默丢弃", async () => {
    mocks.api.patchCapabilityBinding.mockResolvedValue({
      ...BINDINGS[1],
      enabled: false,
      version: 3,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-edit-b2"]');
    await act(async () => {
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-binding-enabled-input"]',
      ).click();
    });
    await click('[data-testid="mc-binding-save"]');
    expect(mocks.api.patchCapabilityBinding.mock.calls[0]?.[1]).toMatchObject({
      version: 2,
      enabled: false,
    });
  });

  it("新建时关掉「启用」：系统默认开关一并禁用，提交体不带默认位（后端拒绝停用的系统默认）", async () => {
    mocks.api.createCapabilityBinding.mockResolvedValue(
      makeBinding("b3", { priority: 3, enabled: false, version: 1 }),
    );
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-new"]');
    await act(async () => {
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-binding-default-input"]',
      ).click();
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-binding-enabled-input"]',
      ).click();
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-name-input"]',
        ),
        "m-new",
      );
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-model-input"]',
        ),
        "up-new",
      );
    });
    expect(
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-binding-default-input"]',
      ).disabled,
      "停用的绑定不能当系统默认，开关随之禁用",
    ).toBe(true);

    await click('[data-testid="mc-binding-save"]');

    expect(mocks.api.createCapabilityBinding.mock.calls[0]?.[0]).toMatchObject({
      enabled: false,
      is_system_default: false,
    });
  });

  it("编辑当前系统默认绑定时「系统默认」开关锁死：后端不允许直接摘掉默认，提交体恒为 true", async () => {
    mocks.api.patchCapabilityBinding.mockResolvedValue({
      ...BINDINGS[0]!,
      name: "m-renamed",
      version: 2,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-edit-b1"]');
    const toggle = one<HTMLInputElement>(
      container,
      '[data-testid="mc-binding-default-input"]',
    );
    expect(
      toggle.disabled,
      "摘掉默认要先在另一条启用的绑定上「设为默认」，这里改了后端也只会拒绝整次保存",
    ).toBe(true);
    expect(toggle.checked).toBe(true);

    // 开关锁死不影响同一张表单里的其他修改
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-name-input"]',
        ),
        "m-renamed",
      );
    });
    await click('[data-testid="mc-binding-save"]');
    expect(mocks.api.patchCapabilityBinding.mock.calls[0]?.[1]).toMatchObject({
      version: BINDINGS[0]!.version,
      name: "m-renamed",
      is_system_default: true,
    });
  });

  it("「保存后探活」的探活请求本身出错：明确告知绑定已创建但保持停用", async () => {
    mocks.api.createCapabilityBinding.mockResolvedValue(
      makeBinding("b3", { priority: 3, enabled: false, version: 1 }),
    );
    mocks.api.probeCapabilityBinding.mockRejectedValue(
      new ModelConfigApiError(503, "凭据无法解密", "secret_unavailable"),
    );
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-new"]');
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-name-input"]',
        ),
        "m-new",
      );
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-model-input"]',
        ),
        "up-new",
      );
    });
    await click('[data-testid="mc-binding-save"]');
    await tick(6);

    expect(mocks.api.patchCapabilityBinding).not.toHaveBeenCalled();
    const warnings = mocks.toast.warning.mock.calls.map((call) =>
      String(call[0]),
    );
    expect(
      warnings.some(
        (text) => text.includes("保持停用") && text.includes("凭据无法解密"),
      ),
      "要说明绑定已经建出来了、只是保持停用",
    ).toBe(true);
    expect(
      container.querySelector('[data-testid="mc-binding-form"]'),
    ).toBeNull();
  });

  it("强制停用的请求进行中：行内启停禁用", async () => {
    let releaseDisable!: (value: unknown) => void;
    mocks.api.patchCapabilityBinding.mockRejectedValue(
      new ModelConfigApiError(409, "是别人的回退目标", "fallback_in_use"),
    );
    mocks.api.disableCapabilityBinding.mockImplementation(
      () =>
        new Promise((resolve) => {
          releaseDisable = resolve;
        }),
    );
    await render(<ConsoleCapabilitiesPanel enabled />);
    await act(async () => {
      one<HTMLInputElement>(
        container,
        '[data-testid="mc-binding-enabled-b2"]',
      ).click();
    });
    await clickGlobal(buttonWithText("确定")!);

    const toggle = () =>
      one<HTMLInputElement>(container, '[data-testid="mc-binding-enabled-b2"]');
    expect(toggle().disabled).toBe(true);

    releaseDisable({ ...BINDINGS[1], enabled: false, version: 3 });
    await tick(4);
    expect(toggle().disabled).toBe(false);
  });

  it("表单 schema 读取失败：显示错误与重试，不是「没有渠道」的空态", async () => {
    mocks.api.fetchModelConfigForms.mockRejectedValue(
      new Error("gateway down"),
    );
    await render(<ConsoleCapabilitiesPanel enabled />);
    expect(
      container.querySelector('[data-testid="mc-forms-error"]'),
    ).not.toBeNull();
    expect(
      container.querySelector('[data-testid="mc-bindings-empty"]'),
      "请求失败不是空数据",
    ).toBeNull();
    expect(
      container.querySelector('[data-testid="mc-capability-tabs"]'),
      "没有 schema 就不渲染能力页签",
    ).toBeNull();
  });

  it("审计读取失败：显示错误与重试，不是「还没有审计记录」", async () => {
    mocks.api.fetchModelConfigAudit.mockRejectedValue(
      new Error("gateway down"),
    );
    await render(<ConsoleCapabilitiesPanel enabled />);
    expect(
      container.querySelector('[data-testid="mc-audit-error"]'),
    ).not.toBeNull();
    expect(shows("mcAuditEmpty")).toBe(false);
  });

  it("真实调用档探活把估算花费按币种格式化后带回来", async () => {
    mocks.api.probeCapabilityBinding.mockResolvedValue({
      binding_id: "b1",
      channel_id: "c1",
      capability: "llm",
      tier: "generate",
      ok: true,
      probe_status: "pass",
      http_status: 200,
      duration_ms: 300,
      estimated_cost: 0.012,
      estimated_cost_currency: "CNY",
      error: null,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-generate-b1"]');
    expect(mocks.api.probeCapabilityBinding).toHaveBeenCalledWith(
      "b1",
      "generate",
    );
    expect(String(mocks.toast.success.mock.calls[0]?.[0])).toContain("¥0.0120");
  });

  it("估算花费的币种符号跟着网关给的币种走", async () => {
    mocks.api.probeCapabilityBinding.mockResolvedValue({
      binding_id: "b1",
      channel_id: "c1",
      capability: "llm",
      tier: "generate",
      ok: true,
      probe_status: "pass",
      http_status: 200,
      duration_ms: 300,
      estimated_cost: 1.5,
      estimated_cost_currency: "USD",
      error: null,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-generate-b1"]');
    expect(String(mocks.toast.success.mock.calls[0]?.[0])).toContain("$1.50");
  });

  it("审计流水按字段级变更渲染", async () => {
    mocks.api.fetchModelConfigAudit.mockResolvedValue({
      items: [
        {
          id: "a1",
          created_at: "2026-12-09T00:00:00Z",
          actor: "admin-1",
          action: "channel.update",
          object_type: "channel",
          object_id: "c1",
          channel_id: "c1",
          capability: null,
          endpoint: null,
          http_status: null,
          duration_ms: null,
          estimated_cost: null,
          changes: { sort_order: [0, 5] },
          detail: null,
        },
      ],
      limit: 20,
      offset: 0,
      total: 1,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);
    const row = one(container, '[data-testid="mc-audit-a1"]');
    expect(row.textContent).toContain("channel.update");
    expect(row.textContent).toContain("sort_order: 0 → 5");
  });

  it("没有可用渠道的能力不提供「新建绑定」", async () => {
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-capability-tab-image"]');
    // 夹具里只有一个 openai_chat 渠道，撑不住生图
    expect(
      container.querySelector('[data-testid="mc-binding-new"]'),
    ).toBeNull();
    expect(shows("mcCapabilityUnavailable")).toBe(true);
  });

  // ── 批次 2：工具类能力的探活 ────────────────────────────────────────────

  /** 搜索能力 + 360 智搜协议族。搜索 / 抓取 / 识别 / 合成都没有「不出钱的只读端点」。 */
  const SEARCH_FORMS: ModelConfigForms = {
    ...FORMS,
    capabilities: [
      ...FORMS.capabilities,
      {
        name: "search",
        label: "搜索",
        hot: true,
        media_type: "search",
        allows_system_default: false,
        notes: [],
      },
    ],
    protocol_families: [
      ...FORMS.protocol_families,
      {
        name: "json_search",
        label: "360 智搜",
        notes: [],
        capabilities: ["search"],
        available: true,
        presets: ["qihu"],
        any_preset: false,
      },
    ],
    presets: [
      { ...FORMS.presets[0]!, families: ["openai_chat", "json_search"] },
      ...FORMS.presets.slice(1),
    ],
    combos: [
      ...FORMS.combos,
      {
        capability: "search",
        protocol_family: "json_search",
        preset: "qihu",
        label: "360 智搜",
        notes: [],
        restart_required: false,
        params_schema: {
          type: "object",
          additionalProperties: true,
          properties: {},
        },
        declared_fields: [],
        model_is_label: false,
        unmetered: false,
      },
    ],
  };
  const SEARCH_CHANNEL = makeChannel({
    id: "c2",
    name: "360 搜索",
    protocol_family: "json_search",
  });
  const SEARCH_BINDING = (
    id: string,
    overrides: Partial<ModelConfigBinding> = {},
  ) =>
    makeBinding(id, {
      channel_id: "c2",
      channel_name: "360 搜索",
      protocol_family: "json_search",
      capability: "search",
      name: `search-${id}`,
      upstream_model: "aiso-pro",
      params: {},
      priority: 1,
      ...overrides,
    });
  const probeResult = (
    overrides: Partial<ModelConfigProbeResult> = {},
  ): ModelConfigProbeResult => ({
    binding_id: "b3",
    channel_id: "c2",
    capability: "search",
    tier: "generate",
    ok: true,
    probe_status: "pass",
    http_status: 200,
    duration_ms: 180,
    estimated_cost: 0.02,
    estimated_cost_currency: "CNY",
    error: null,
    audit: {
      id: "a-probe",
      created_at: "2026-12-09T00:00:00Z",
      actor: "admin-1",
      action: "probe",
      object_type: "binding",
      object_id: "b3",
      channel_id: "c2",
      capability: "search",
      endpoint: "https://api.360.example/v2/mwebsearch",
      http_status: 200,
      duration_ms: 180,
      estimated_cost: 0.02,
      changes: null,
      detail: null,
    },
    ...overrides,
  });
  const mockSearchCapability = () => {
    mocks.api.fetchModelConfigForms.mockResolvedValue(SEARCH_FORMS);
    mocks.api.fetchModelChannels.mockResolvedValue({
      channels: [CHANNEL, SEARCH_CHANNEL],
      registry_version: 4,
    });
  };
  const fillBindingForm = async (name: string, model: string) => {
    await act(async () => {
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-name-input"]',
        ),
        name,
      );
      setValue(
        one<HTMLInputElement>(
          container,
          '[data-testid="mc-binding-model-input"]',
        ),
        model,
      );
    });
  };

  it("工具类能力的「保存后探活」走真实调用档：这些协议没有不出钱的只读端点", async () => {
    mockSearchCapability();
    const created = SEARCH_BINDING("b3", { enabled: false, version: 1 });
    mocks.api.createCapabilityBinding.mockResolvedValue(created);
    mocks.api.probeCapabilityBinding.mockResolvedValue(probeResult());
    mocks.api.patchCapabilityBinding.mockResolvedValue({
      ...created,
      enabled: true,
      version: 2,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-capability-tab-search"]');
    await click('[data-testid="mc-binding-new"]');
    await fillBindingForm("search-new", "aiso-pro");
    await click('[data-testid="mc-binding-save"]');
    await tick(6);

    expect(mocks.api.createCapabilityBinding.mock.calls[0]?.[0]).toMatchObject({
      enabled: false,
    });
    expect(mocks.api.probeCapabilityBinding).toHaveBeenCalledWith(
      "b3",
      "generate",
    );
    expect(mocks.api.patchCapabilityBinding).toHaveBeenCalledWith("b3", {
      version: 1,
      enabled: true,
    });
    // 这一次是真花钱的：把估算花费带回来，不只是一句「探活通过」
    expect(String(mocks.toast.success.mock.calls[0]?.[0])).toContain("0.02");
  });

  it("对话模型的「保存后探活」仍然先走不出钱的连通档", async () => {
    const created = makeBinding("b3", {
      enabled: false,
      version: 1,
      params: {},
    });
    mocks.api.createCapabilityBinding.mockResolvedValue(created);
    mocks.api.probeCapabilityBinding.mockResolvedValue(
      probeResult({ capability: "llm", tier: "connect", estimated_cost: null }),
    );
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-new"]');
    await fillBindingForm("m-new", "up-new");
    await click('[data-testid="mc-binding-save"]');
    await tick(6);

    expect(mocks.api.probeCapabilityBinding).toHaveBeenCalledWith(
      "b3",
      "connect",
    );
  });

  it("工具类能力的探活是一次真实调用：勾选框旁边说明会产生费用", async () => {
    mockSearchCapability();
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-capability-tab-search"]');
    await click('[data-testid="mc-binding-new"]');
    expect(shows("mcProbeFirstPaid")).toBe(true);

    await click('[data-testid="mc-capability-tab-llm"]');
    await click('[data-testid="mc-binding-new"]');
    expect(
      labels("mcProbeFirstPaid").some((label) =>
        container.textContent?.includes(label),
      ),
      "对话模型的连通档不出钱：不带这句话",
    ).toBe(false);
  });

  it("工具类能力只提供「真实调用一次」：没有免费的只读端点，就不摆一个必然被拒的按钮", async () => {
    mockSearchCapability();
    mocks.api.fetchCapabilityBindings.mockImplementation(
      async (capability: string) =>
        capability === "search"
          ? { bindings: [SEARCH_BINDING("b9")], registry_version: 4 }
          : { bindings: BINDINGS, registry_version: 4 },
    );
    mocks.api.probeCapabilityBinding.mockResolvedValue(
      probeResult({ binding_id: "b9" }),
    );
    await render(<ConsoleCapabilitiesPanel enabled />);
    // 对照：对话模型两个档都在
    expect(
      container.querySelector('[data-testid="mc-binding-probe-b1"]'),
    ).not.toBeNull();

    await click('[data-testid="mc-capability-tab-search"]');
    expect(
      container.querySelector('[data-testid="mc-binding-probe-b9"]'),
      "连通 / 鉴权档对这些协议恒被网关拒绝",
    ).toBeNull();
    await click('[data-testid="mc-binding-generate-b9"]');
    expect(mocks.api.probeCapabilityBinding).toHaveBeenCalledWith(
      "b9",
      "generate",
    );
  });
  // ── 批次 3：组合说明 ────────────────────────────────────────────────────

  /** 语音识别 + DeepSeek 的 multipart 协议族：这个组合带着几条用户必须知道的限制。 */
  const ASR_NOTES = [
    "整段上传：单段最长 120 秒、最大 8 MiB，超长录音请先切段。",
    "不返回时间戳：只有整段文字，没有分句。",
  ];
  const ASR_FORMS: ModelConfigForms = {
    ...FORMS,
    capabilities: [
      ...FORMS.capabilities,
      {
        name: "asr",
        label: "语音识别",
        hot: true,
        media_type: "asr",
        allows_system_default: false,
        notes: [],
      },
    ],
    protocol_families: [
      ...FORMS.protocol_families,
      {
        name: "multipart_asr",
        label: "multipart 语音识别",
        notes: [],
        capabilities: ["asr"],
        available: true,
        presets: ["deepseek"],
        any_preset: false,
      },
    ],
    presets: [
      ...FORMS.presets,
      {
        name: "deepseek",
        label: "DeepSeek",
        default_base_url: "https://api.deepseek.com",
        auth_style: "bearer",
        suggested_env_var: "DEEPSEEK_API_KEY",
        suggested_use: null,
        families: ["multipart_asr"],
      },
    ],
    combos: [
      ...FORMS.combos,
      {
        capability: "asr",
        protocol_family: "multipart_asr",
        preset: "deepseek",
        label: "DeepSeek 语音识别",
        notes: ASR_NOTES,
        restart_required: false,
        params_schema: {
          type: "object",
          additionalProperties: true,
          properties: {},
        },
        declared_fields: [],
        model_is_label: false,
        unmetered: false,
      },
    ],
  };

  it("绑定表单把所选组合的说明逐条列出来：无时间戳 / 无语速 / 120 秒这类限制要显式可见", async () => {
    mocks.api.fetchModelConfigForms.mockResolvedValue(ASR_FORMS);
    mocks.api.fetchModelChannels.mockResolvedValue({
      channels: [
        CHANNEL,
        makeChannel({
          id: "c-ds",
          name: "DeepSeek",
          protocol_family: "multipart_asr",
          preset: "deepseek",
          credentials: [],
        }),
      ],
      registry_version: 4,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);

    await click('[data-testid="mc-capability-tab-asr"]');
    await click('[data-testid="mc-binding-new"]');

    expect(
      [...container.querySelectorAll('[data-testid="mc-combo-notes"] li')].map(
        (item) => item.textContent,
      ),
    ).toEqual(ASR_NOTES);

    // 没有说明的组合不渲染这个块
    await click('[data-testid="mc-binding-cancel"]');
    await click('[data-testid="mc-capability-tab-llm"]');
    await click('[data-testid="mc-binding-new"]');
    expect(
      container.querySelector('[data-testid="mc-combo-notes"]'),
    ).toBeNull();
  });
});
