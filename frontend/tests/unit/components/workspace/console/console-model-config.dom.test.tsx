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
    },
  ],
  auth_styles: ["bearer", "raw", "header", "none"],
  probe_statuses: ["unverified", "pass", "fail"],
  credential_sources: ["env", "encrypted"],
  skill_export_env_names: ["QIHU_API_KEY"],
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
    mocks.api.fetchModelConfigRegistry.mockResolvedValue({
      registry_version: 4,
      seeded: true,
      seed: { warnings: [] },
      counts: { channels: 1, credentials: 1, bindings: 2 },
      unpriced_bindings: [BINDINGS[1]!],
      registry_source: "yaml",
      probe_limits: { cooldown_seconds: 10, daily_limit: 50 },
    });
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

  // ── 页签 ──────────────────────────────────────────────────────────────

  it("管理员能看到两个模型配置页签，且紧邻「定价」", async () => {
    await render(<ConsolePage />);
    const tabs = [
      ...container.querySelectorAll(
        '[data-testid="console-top-tabs"] > button',
      ),
    ].map((button) => button.getAttribute("data-testid"));
    expect(tabs.slice(-3)).toEqual([
      "console-tab-pricing",
      "console-tab-channels",
      "console-tab-capabilities",
    ]);

    await click('[data-testid="console-tab-channels"]');
    expect(
      container.querySelector('[data-testid="model-channels-panel"]'),
    ).not.toBeNull();
    expect(
      container.querySelector('[data-testid="console-user-picker"]'),
      "模型配置页签不需要用户筛选",
    ).toBeNull();

    await click('[data-testid="console-tab-capabilities"]');
    expect(
      container.querySelector('[data-testid="model-capabilities-panel"]'),
    ).not.toBeNull();
  });

  it("非管理员看不到模型配置页签，也不会触发模型配置请求", async () => {
    mocks.role = "user";
    await render(<ConsolePage />);
    expect(
      container.querySelector('[data-testid="console-tab-channels"]'),
    ).toBeNull();
    expect(
      container.querySelector('[data-testid="console-tab-capabilities"]'),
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

  it("真实调用档探活把估算花费带回来", async () => {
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
      error: null,
    });
    await render(<ConsoleCapabilitiesPanel enabled />);
    await click('[data-testid="mc-binding-generate-b1"]');
    expect(mocks.api.probeCapabilityBinding).toHaveBeenCalledWith(
      "b1",
      "generate",
    );
    expect(String(mocks.toast.success.mock.calls[0]?.[0])).toContain("0.012");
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
});
