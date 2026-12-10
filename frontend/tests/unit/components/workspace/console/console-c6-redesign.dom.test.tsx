/**
 * C6/C6b redesign pins（2026-08-27 成本可信化批次）。
 *
 * 页级断言：默认 7 天（A17）、统计卡随 days（A5）、总账卡读 total_cost_all
 * （C3）、四卡瘦身（A7）、用量/花费切换卡、构成区三 tab、一级 tab 角色视图
 * （定价管理仅 admin）、新鲜度条、外部调用面板后端 media_type 过滤 + 过滤后
 * 合计、单价修正分界标注。
 *
 * Harness同 console-honesty.test.tsx：createRoot + act + happy-dom，仅打桩传输层。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ConsolePage } from "@/components/workspace/console/console-page";
import { DialogProvider } from "@/components/workspace/dialog-provider";
import { AuthProvider } from "@/core/auth/AuthProvider";
import type { ConsoleScope } from "@/core/console/types";
import { I18nProvider } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), back: vi.fn(), refresh: vi.fn() }),
  usePathname: () => "/workspace/console",
}));

const scope: ConsoleScope = {
  is_admin: true,
  all_users: true,
  user_id: null,
};

const statsPayload = {
  total_runs: 42,
  active_runs: 1,
  failed_runs: 2,
  total_tokens: 1_500_000,
  total_cost: 12.5, // legacy LLM-only (chat)
  total_cost_all: 30.9, // full chain: LLM 25 + media 5.9
  cost_breakdown: { llm: 25.0, media: 5.9 },
  unpriced_calls: 3,
  currency: "CNY",
  over_threshold_runs: 1,
  scope,
};

const usagePayload = {
  days: [
    {
      date: "2026-08-26",
      total_tokens: 1000,
      chat_tokens: 600,
      llm_tokens: 400,
      runs: 2,
      cost: 1.2,
    },
  ],
  by_model: {
    "vendor/m": {
      runs: 2,
      tokens: 1000,
      input_tokens: 800,
      output_tokens: 200,
      cache_read_tokens: 0,
      cost: 1.2,
    },
  },
  total_tokens: 1000,
  total_runs: 2,
  total_cost: 1.2,
  total_cost_all: 7.1,
  cost_breakdown: { llm: 1.2, media: 5.9 },
  unpriced_calls: 3,
  media_cost_by_provider: { seedance: 5.9 },
  media_cost_by_provider_split: { seedance: { real: 1.0, estimated: 4.9 } },
  currency: "CNY",
  subagent_tokens: 0,
  scope,
};

const externalCallsPayload = {
  total_calls: 30,
  by_provider: [
    {
      provider: "seedance",
      calls: 10,
      cost_real: 1.0,
      cost_estimated: 4.9,
      cost: 5.9,
      priced: true,
      unit: "per_kilo_token",
      media_type: "video",
    },
    {
      provider: "gpt-image-2",
      calls: 20,
      cost_real: null,
      cost_estimated: 0.8,
      cost: 0.8,
      priced: true,
      unit: "per_kilo_token",
      media_type: "image",
    },
  ],
  by_date: [
    { date: "2026-08-26", calls: 30, cost_real: 1.0, cost_estimated: 5.7 },
  ],
  by_type: [
    { media_type: "video", calls: 10, cost: 5.9 },
    { media_type: "image", calls: 20, cost: 0.8 },
  ],
  unpriced_calls: 3,
  scope,
};

const apiFns = vi.hoisted(() => ({
  fetchConsoleStats: vi.fn(),
  fetchConsoleUsage: vi.fn(),
  fetchConsoleRuns: vi.fn(),
  fetchConsoleUsers: vi.fn(),
  fetchConsoleLlmUsage: vi.fn(),
  fetchConsoleExternalCalls: vi.fn(),
  fetchModelPricing: vi.fn(),
  putModelPricing: vi.fn(),
  fetchMediaPricing: vi.fn(),
  putMediaPricing: vi.fn(),
  patchMediaPricing: vi.fn(),
  deleteMediaPricing: vi.fn(),
}));

vi.mock("@/core/console/api", () => ({
  ConsoleApiError: class extends Error {
    readonly status: number;
    constructor(status: number, message: string) {
      super(message);
      this.name = "ConsoleApiError";
      this.status = status;
    }
  },
  ...apiFns,
}));

vi.mock("@/core/models/hooks", () => {
  const stableResult = {
    models: [],
    tokenUsageEnabled: false,
    isLoading: false,
    error: null,
  };
  return { useModels: () => stableResult };
});

describe("C6/C6b console redesign", () => {
  let container: HTMLDivElement;
  let root: Root;
  let queryClient: QueryClient;

  const rendered = enUS;

  beforeEach(() => {
    // review-②（2026-09-14）：无 cookie 新访客默认 zh-CN（DSN-003b 拍板 #6）后，
    // 渲染语言不再由 happy-dom 的 navigator 兜底成 en-US——显式钉 cookie 保持 en 断言。
    document.cookie = "locale=en-US; path=/";
    vi.clearAllMocks();
    apiFns.fetchConsoleStats.mockResolvedValue(statsPayload);
    apiFns.fetchConsoleUsage.mockResolvedValue(usagePayload);
    apiFns.fetchConsoleRuns.mockResolvedValue({
      runs: [],
      has_more: false,
      scope,
    });
    apiFns.fetchConsoleUsers.mockResolvedValue({ users: [] });
    apiFns.fetchConsoleLlmUsage.mockResolvedValue({
      domains: [],
      total_cost: null,
      currency: null,
      scope,
    });
    apiFns.fetchConsoleExternalCalls.mockResolvedValue(externalCallsPayload);
    apiFns.fetchModelPricing.mockResolvedValue({ pricing: {} });
    apiFns.fetchMediaPricing.mockResolvedValue({ pricing: [] });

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

  const renderPage = async (
    systemRole: "user" | "admin" = "admin",
  ): Promise<HTMLElement> => {
    await act(async () => {
      root.render(
        <QueryClientProvider client={queryClient}>
          <I18nProvider initialLocale="en-US">
            <AuthProvider
              initialUser={{
                id: "u-1",
                email: "a@example.com",
                system_role: systemRole,
                needs_setup: false,
              }}
            >
              <DialogProvider>
                <ConsolePage />
              </DialogProvider>
            </AuthProvider>
          </I18nProvider>
        </QueryClientProvider>,
      );
    });
    for (let i = 0; i < 5; i++) {
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    }
    const el = container.firstElementChild as HTMLElement | null;
    if (!el) throw new Error("ConsolePage rendered nothing");
    return el;
  };

  it("defaults to a 7-day window and windows the stats call (A17/A5)", async () => {
    const page = await renderPage();
    await clickTab(page, "overview");
    expect(apiFns.fetchConsoleStats).toHaveBeenCalledWith(undefined, 7);
    expect(apiFns.fetchConsoleUsage).toHaveBeenCalledWith(
      expect.objectContaining({ days: 7 }),
    );
  });

  it("stat cards are the A7 four: full-chain cost / tokens / runs / unpriced", async () => {
    const page = await renderPage();
    await clickTab(page, "overview");
    const cards = page.querySelectorAll('[data-testid^="stat-card-"]');
    expect(cards.length).toBe(4);
    expect(
      page.querySelector<HTMLElement>('[data-testid="stat-card-cost-all"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="stat-card-tokens"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="stat-card-runs"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="stat-card-unpriced"]'),
    ).not.toBeNull();
    // C3: the headline figure is total_cost_all (30.9), not legacy total_cost
    expect(page.textContent).toContain("30.90");
  });

  it("failed/threshold counts moved to the runs panel headline (C6b-2)", async () => {
    const page = await renderPage();
    await clickTab(page, "overview");
    const headline = page.querySelector<HTMLElement>(
      '[data-testid="runs-panel-headline"]',
    );
    expect(headline).not.toBeNull();
    expect(headline!.textContent).toContain("2"); // failed_runs
    expect(headline!.textContent).toContain("1"); // over_threshold_runs
  });

  it("chart card switches between usage and cost with the boundary note (C6)", async () => {
    const page = await renderPage();
    await clickTab(page, "overview");
    // Default tab = usage; cost chart absent, note absent
    expect(
      page.querySelector<HTMLElement>('[data-testid="chart-tab-usage"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-cost-chart"]'),
    ).toBeNull();
    expect(page.textContent).not.toContain(
      rendered.console.priceFixBoundaryNote,
    );

    const costTab = page.querySelector<HTMLElement>(
      '[data-testid="chart-tab-cost"]',
    )!;
    await act(async () => {
      costTab.click();
    });
    for (let i = 0; i < 3; i++) {
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    }
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-cost-chart"]'),
    ).not.toBeNull();
    // 单价修正分界标注在花费 tab 可见
    expect(page.textContent).toContain(rendered.console.priceFixBoundaryNote);
  });

  const clickTab = async (
    page: HTMLElement,
    tab: "models" | "overview" | "runs" | "cost" | "pricing" | "advanced",
  ) => {
    const btn = page.querySelector<HTMLElement>(
      `[data-testid="console-tab-${tab}"]`,
    );
    if (!btn) throw new Error(`missing console-tab-${tab}`);
    await act(async () => {
      btn.click();
    });
    for (let i = 0; i < 5; i++) {
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    }
  };

  it("composition panel exposes model/provider/type tabs (C6b-3)", async () => {
    const page = await renderPage();
    await clickTab(page, "cost");
    expect(
      page.querySelector<HTMLElement>('[data-testid="composition-tab-model"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>(
        '[data-testid="composition-tab-provider"]',
      ),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="composition-tab-type"]'),
    ).not.toBeNull();

    // Provider tab renders the C4 real/estimated split rows
    const providerTab = page.querySelector<HTMLElement>(
      '[data-testid="composition-tab-provider"]',
    )!;
    await act(async () => {
      providerTab.click();
    });
    const providerView = page.querySelector<HTMLElement>(
      '[data-testid="composition-provider"]',
    );
    expect(providerView).not.toBeNull();
    expect(providerView!.textContent).toContain("5.90");
  });

  it("exposes five top-level tabs for admins (models first) with three advanced sub-tabs, and mounts only the active module", async () => {
    const page = await renderPage("admin");
    expect(
      [
        ...page.querySelectorAll('[data-testid="console-top-tabs"] > button'),
      ].map((button) => button.getAttribute("data-testid")),
    ).toEqual([
      "console-tab-models",
      "console-tab-overview",
      "console-tab-runs",
      "console-tab-cost",
      "console-tab-advanced",
    ]);

    // Default = models: no overview content, no pickers, no advanced sub-tabs yet
    expect(
      page.querySelector<HTMLElement>('[data-testid="models-panel"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-advanced-tabs"]'),
    ).toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="stat-card-cost-all"]'),
    ).toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-user-picker"]'),
    ).toBeNull();

    // Switch to overview: stat cards + headline + user picker + window picker + refresh bar
    await clickTab(page, "overview");
    expect(
      page.querySelector<HTMLElement>('[data-testid="stat-card-cost-all"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="runs-panel-headline"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-user-picker"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-window-picker"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-freshness"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-refresh"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="composition-model"]'),
    ).toBeNull();

    // Switch to runs: no window picker, no runs-panel-headline, user picker + refresh bar remain
    await clickTab(page, "runs");
    expect(
      page.querySelector<HTMLElement>('[data-testid="stat-card-cost-all"]'),
    ).toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="runs-panel-headline"]'),
    ).toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-window-picker"]'),
    ).toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-user-picker"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-freshness"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-refresh"]'),
    ).not.toBeNull();

    // Switch to cost: window picker + user picker + refresh bar
    await clickTab(page, "cost");
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-window-picker"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-user-picker"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-freshness"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-refresh"]'),
    ).not.toBeNull();

    // Switch to advanced -> pricing: no user picker, no window picker, no freshness/refresh, no new users fetch
    const usersCallsBeforePricing = apiFns.fetchConsoleUsers.mock.calls.length;
    await clickTab(page, "advanced");
    expect(
      [
        ...page.querySelectorAll(
          '[data-testid="console-advanced-tabs"] > button',
        ),
      ].map((button) => button.getAttribute("data-testid")),
    ).toEqual([
      "console-tab-channels",
      "console-tab-capabilities",
      "console-tab-pricing",
    ]);
    await clickTab(page, "pricing");
    expect(
      page.querySelector<HTMLElement>('[data-testid="pricing-panel"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-user-picker"]'),
    ).toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-window-picker"]'),
    ).toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-freshness"]'),
    ).toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-refresh"]'),
    ).toBeNull();
    expect(apiFns.fetchConsoleUsers.mock.calls.length).toBe(
      usersCallsBeforePricing,
    );
  });

  it("refreshes the active module queries when clicking console-refresh", async () => {
    const page = await renderPage("admin");
    await clickTab(page, "overview");
    const statsBefore = apiFns.fetchConsoleStats.mock.calls.length;
    await act(async () => {
      page
        .querySelector<HTMLElement>('[data-testid="console-refresh"]')!
        .click();
    });
    for (let i = 0; i < 5; i++) {
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    }
    expect(apiFns.fetchConsoleStats.mock.calls.length).toBe(statsBefore + 1);

    await clickTab(page, "runs");
    const runsBefore = apiFns.fetchConsoleRuns.mock.calls.length;
    await act(async () => {
      page
        .querySelector<HTMLElement>('[data-testid="console-refresh"]')!
        .click();
    });
    for (let i = 0; i < 5; i++) {
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    }
    expect(apiFns.fetchConsoleRuns.mock.calls.length).toBe(runsBefore + 1);
  });

  it("derives overview freshness from all overview queries including users without duplicate fetches", async () => {
    let resolveUsers!: (value: { users: [] }) => void;
    apiFns.fetchConsoleUsers.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveUsers = resolve;
        }),
    );
    const nowSpy = vi.spyOn(Date, "now");
    const baseTime = 1_700_000_000_000;
    nowSpy.mockReturnValue(baseTime);

    try {
      const page = await renderPage("admin");
      await clickTab(page, "overview");
      expect(apiFns.fetchConsoleUsers).toHaveBeenCalledTimes(1);

      nowSpy.mockReturnValue(baseTime + 2 * 60_000);
      await act(async () => {
        resolveUsers({ users: [] });
      });
      for (let i = 0; i < 5; i++) {
        await act(async () => {
          await new Promise((resolve) => setTimeout(resolve, 0));
        });
      }
      expect(
        page.querySelector<HTMLElement>('[data-testid="console-freshness"]')
          ?.textContent,
      ).toContain(rendered.console.justNow);
      expect(apiFns.fetchConsoleUsers).toHaveBeenCalledTimes(1);
    } finally {
      nowSpy.mockRestore();
    }
  });

  it("derives cost freshness from all cost queries including llm-usage without duplicate fetches", async () => {
    let resolveLlm!: (value: {
      domains: [];
      total_cost: null;
      currency: null;
      scope: ConsoleScope;
    }) => void;
    apiFns.fetchConsoleLlmUsage.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveLlm = resolve;
        }),
    );
    const nowSpy = vi.spyOn(Date, "now");
    const baseTime = 1_700_000_000_000;
    nowSpy.mockReturnValue(baseTime);

    try {
      const page = await renderPage("admin");
      await clickTab(page, "cost");
      expect(apiFns.fetchConsoleLlmUsage).toHaveBeenCalledTimes(1);

      nowSpy.mockReturnValue(baseTime + 2 * 60_000);
      await act(async () => {
        resolveLlm({
          domains: [],
          total_cost: null,
          currency: null,
          scope,
        });
      });
      for (let i = 0; i < 5; i++) {
        await act(async () => {
          await new Promise((resolve) => setTimeout(resolve, 0));
        });
      }
      expect(
        page.querySelector<HTMLElement>('[data-testid="console-freshness"]')
          ?.textContent,
      ).toContain(rendered.console.justNow);
      expect(apiFns.fetchConsoleLlmUsage).toHaveBeenCalledTimes(1);
    } finally {
      nowSpy.mockRestore();
    }
  });

  it("external-calls filters by backend media_type and syncs totals (C6)", async () => {
    const page = await renderPage();
    await clickTab(page, "cost");
    await act(async () => {
      page
        .querySelector<HTMLElement>('[data-testid="composition-tab-provider"]')!
        .click();
    });
    // Unfiltered: totals = 30 calls
    const panel = page.querySelector<HTMLElement>(
      '[data-testid="external-calls-panel"]',
    )!;
    const tfootCalls = () =>
      panel.querySelector<HTMLElement>("tfoot td:nth-child(3)")!.textContent;

    expect(tfootCalls()).toContain("30");

    const imageTab = page.querySelector<HTMLElement>(
      '[data-testid="external-calls-tab-image"]',
    )!;
    await act(async () => {
      imageTab.click();
    });
    expect(tfootCalls()).toContain("20");

    const videoTab = page.querySelector<HTMLElement>(
      '[data-testid="external-calls-tab-video"]',
    )!;
    await act(async () => {
      videoTab.click();
    });
    expect(tfootCalls()).toContain("10");
  });

  it("search/fetch/OCR/ASR calls get their own tabs, labels and filter (model-config)", async () => {
    // 名册接进来的四种能力也记进 external_api_calls：成本页要筛得出、显示得出
    apiFns.fetchConsoleExternalCalls.mockResolvedValue({
      total_calls: 12,
      by_provider: [
        {
          provider: "ddg",
          calls: 5,
          cost_real: null,
          cost_estimated: 0,
          cost: 0,
          priced: true,
          unit: "per_request",
          media_type: "search",
        },
        {
          provider: "qihu_tts",
          calls: 4,
          cost_real: 0.2,
          cost_estimated: 0,
          cost: 0.2,
          priced: true,
          unit: "per_char",
          media_type: "tts",
        },
        {
          provider: "deepseek",
          calls: 2,
          cost_real: null,
          cost_estimated: 0.1,
          cost: 0.1,
          priced: true,
          unit: "per_request",
          media_type: "ocr",
        },
        {
          provider: "qihu",
          calls: 1,
          cost_real: null,
          cost_estimated: 0.3,
          cost: 0.3,
          priced: true,
          unit: "per_second",
          media_type: "asr",
        },
      ],
      by_date: [],
      by_type: [
        { media_type: "search", calls: 5, cost: 0 },
        { media_type: "fetch", calls: 0, cost: null },
        { media_type: "tts", calls: 4, cost: 0.2 },
        { media_type: "ocr", calls: 2, cost: 0.1 },
        { media_type: "asr", calls: 1, cost: 0.3 },
      ],
      unpriced_calls: 0,
      scope,
    });
    const page = await renderPage();
    await clickTab(page, "cost");

    // 构成区「按类型」
    await act(async () => {
      page
        .querySelector<HTMLElement>('[data-testid="composition-tab-type"]')!
        .click();
    });
    const byType = page.querySelector('[data-testid="composition-type"]');
    for (const label of ["Search", "Fetch", "OCR", "Transcription"]) {
      expect(byType?.textContent).toContain(label);
    }

    // 外部调用面板挂在构成区「按服务」下
    await act(async () => {
      page
        .querySelector<HTMLElement>('[data-testid="composition-tab-provider"]')!
        .click();
    });
    for (const tab of ["search", "fetch", "ocr", "asr"]) {
      expect(
        page.querySelector(`[data-testid="external-calls-tab-${tab}"]`),
        tab,
      ).not.toBeNull();
    }
    const panel = page.querySelector<HTMLElement>(
      '[data-testid="external-calls-panel"]',
    )!;
    await act(async () => {
      page
        .querySelector<HTMLElement>(
          '[data-testid="external-calls-tab-search"]',
        )!
        .click();
    });
    const rows = Array.from(panel.querySelectorAll("tbody tr")).map(
      (tr) => tr.textContent ?? "",
    );
    expect(rows).toHaveLength(1);
    expect(rows[0]).toContain("ddg");
    expect(rows[0], "类型列显示名称，不是裸的 search").toContain("Search");
    expect(
      panel.querySelector<HTMLElement>("tfoot td:nth-child(3)")!.textContent,
    ).toContain("5");
  });

  it("estimated values carry the * marker and the legend names it (C4/C6)", async () => {
    const page = await renderPage();
    await clickTab(page, "cost");
    await act(async () => {
      page
        .querySelector<HTMLElement>('[data-testid="composition-tab-provider"]')!
        .click();
    });
    const panel = page.querySelector<HTMLElement>(
      '[data-testid="external-calls-panel"]',
    )!;
    const markerCells = Array.from(
      panel.querySelectorAll("tbody tr td:nth-child(6)"),
    );
    expect(markerCells.some((td) => td.textContent?.includes("*"))).toBe(true);
    expect(panel.textContent).toContain(rendered.console.providerCostNote);
  });

  it("double-type provider yields per-type rows with correct per-tab totals (B1)", async () => {
    apiFns.fetchConsoleExternalCalls.mockResolvedValue({
      total_calls: 3,
      by_provider: [
        {
          provider: "qihu",
          calls: 2,
          cost_real: 3.0,
          cost_estimated: null,
          cost: 3.0,
          priced: true,
          unit: "per_kilo_token",
          media_type: "video",
        },
        {
          provider: "qihu",
          calls: 1,
          cost_real: 0.5,
          cost_estimated: null,
          cost: 0.5,
          priced: true,
          unit: "per_image",
          media_type: "image",
        },
      ],
      by_date: [
        { date: "2026-08-26", calls: 3, cost_real: 3.5, cost_estimated: 0 },
      ],
      by_type: [
        { media_type: "video", calls: 2, cost: 3.0 },
        { media_type: "image", calls: 1, cost: 0.5 },
      ],
      unpriced_calls: 0,
      scope,
    });
    const page = await renderPage();
    await clickTab(page, "cost");
    await act(async () => {
      page
        .querySelector<HTMLElement>('[data-testid="composition-tab-provider"]')!
        .click();
    });
    const panel = page.querySelector<HTMLElement>(
      '[data-testid="external-calls-panel"]',
    )!;
    const tfootCalls = () =>
      panel.querySelector<HTMLElement>("tfoot td:nth-child(3)")!.textContent;
    const tfootCost = () =>
      panel.querySelector<HTMLElement>("tfoot td:nth-child(6)")!.textContent;

    expect(panel.querySelectorAll("tbody tr").length).toBe(2);
    expect(tfootCalls()).toContain("3");
    expect(tfootCost()).toContain("3.50");

    const videoTab = page.querySelector<HTMLElement>(
      '[data-testid="external-calls-tab-video"]',
    )!;
    await act(async () => {
      videoTab.click();
    });
    expect(panel.querySelectorAll("tbody tr").length).toBe(1);
    expect(tfootCalls()).toContain("2");
    expect(tfootCost()).toContain("3.00");

    const imageTab = page.querySelector<HTMLElement>(
      '[data-testid="external-calls-tab-image"]',
    )!;
    await act(async () => {
      imageTab.click();
    });
    expect(panel.querySelectorAll("tbody tr").length).toBe(1);
    expect(tfootCalls()).toContain("1");
    expect(tfootCost()).toContain("0.50");
  });

  it("renders per-column subtotals, excludes null rows honestly, and distinguishes type-filter empty state", async () => {
    apiFns.fetchConsoleExternalCalls.mockResolvedValue({
      total_calls: 5,
      by_provider: [
        {
          provider: "seedance",
          calls: 2,
          cost_real: 5.0,
          cost_estimated: null,
          cost: 5.0,
          priced: true,
          unit: "per_kilo_token",
          media_type: "video",
        },
        {
          provider: "hailuo",
          calls: 3,
          cost_real: null,
          cost_estimated: null,
          cost: null,
          priced: false,
          unit: "per_video",
          media_type: "video",
        },
      ],
      by_date: [],
      by_type: [{ media_type: "video", calls: 5, cost: 5.0 }],
      unpriced_calls: 3,
      scope,
    });
    const page = await renderPage();
    await clickTab(page, "cost");
    await act(async () => {
      page
        .querySelector<HTMLElement>('[data-testid="composition-tab-provider"]')!
        .click();
    });
    const panel = page.querySelector<HTMLElement>(
      '[data-testid="external-calls-panel"]',
    )!;
    // Row 2 has null cost -> renders "—", never "Unpriced"
    expect(panel.textContent).not.toContain(
      rendered.console.pricingSourceUnpriced,
    );
    // Estimated column subtotal is "—" when all rows are null
    expect(
      panel.querySelector<HTMLElement>("tfoot td:nth-child(5)")!.textContent,
    ).toBe("—");
    // Accounted subtotal is ¥5.00 and notes 1 excluded row
    const costFoot = panel.querySelector<HTMLElement>(
      "tfoot td:nth-child(6)",
    )!.textContent;
    expect(costFoot).toContain("5.00");
    expect(costFoot).toContain("1");

    // Switching to image tab shows emptyTypeNoCalls (not emptyUnpricedOnly)
    await act(async () => {
      page
        .querySelector<HTMLElement>('[data-testid="external-calls-tab-image"]')!
        .click();
    });
    expect(
      page.querySelector<HTMLElement>('[data-testid="external-calls-empty"]')
        ?.textContent,
    ).toBe(rendered.console.emptyTypeNoCalls);
  });

  it("preserves unknown non-chat LLM domain names verbatim and maps 'unknown' to localized label", async () => {
    apiFns.fetchConsoleLlmUsage.mockResolvedValue({
      domains: [
        {
          domain: "new_pipeline",
          calls: 4,
          failed_calls: 0,
          tokens: 1200,
          cost: 0.2,
        },
        {
          domain: "unknown",
          calls: 1,
          failed_calls: 0,
          tokens: 100,
          cost: null,
        },
      ],
      total_cost: 0.2,
      currency: "CNY",
      scope,
    });
    const page = await renderPage();
    await clickTab(page, "cost");
    const llmPanel = page.querySelector<HTMLElement>(
      '[data-testid="llm-usage-panel"]',
    )!;
    expect(llmPanel.textContent).toContain("new_pipeline");
    expect(llmPanel.textContent).toContain(
      rendered.console.llmUsageDomainUnknown,
    );
  });

  it("trend card note follows the chart tab (F1)", async () => {
    // F1（2026-08-27 评审修复）：花费 tab 的口径说明必须是媒体口径
    // （costPanelNote），修前固定显示 usagePanelNote（"不含媒体生成"）与图表相反。
    const page = await renderPage();
    await clickTab(page, "overview");
    const note = page.querySelector<HTMLElement>(
      '[data-testid="chart-panel-note"]',
    )!;
    expect(note.textContent).toBe(rendered.console.usagePanelNote);

    const costTab = page.querySelector<HTMLElement>(
      '[data-testid="chart-tab-cost"]',
    )!;
    await act(async () => {
      costTab.click();
    });
    for (let i = 0; i < 3; i++) {
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    }
    expect(
      page.querySelector<HTMLElement>('[data-testid="chart-panel-note"]')!
        .textContent,
    ).toBe(rendered.console.costPanelNote);
  });

  it("cost-all card breakdown carries the currency symbol (F5)", async () => {
    // F5（2026-08-27 评审修复）：拆分行与主数值同币种——修前传 null 币种，
    // 主值 "¥30.90" 对小字裸数字。
    const page = await renderPage();
    await clickTab(page, "overview");
    const card = page.querySelector<HTMLElement>(
      '[data-testid="stat-card-cost-all"]',
    )!;
    expect(card.textContent).toContain("¥30.90");
    expect(card.textContent).toContain("¥25.00");
    expect(card.textContent).toContain("¥5.90");
  });

  it("overview anomaly actions navigate to all-time runs or pricing media", async () => {
    const page = await renderPage("admin");
    await clickTab(page, "overview");
    const highTokenBtn = page.querySelector<HTMLElement>(
      '[data-testid="overview-action-high-token"]',
    );
    expect(highTokenBtn).not.toBeNull();
    await act(async () => {
      highTokenBtn!.click();
    });
    for (let i = 0; i < 5; i++) {
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    }
    expect(apiFns.fetchConsoleRuns).toHaveBeenLastCalledWith(
      expect.objectContaining({
        offset: 0,
        status: undefined,
        sortBy: "total_tokens",
        sortDir: "desc",
      }),
    );

    // Go back to overview and click failed action: no status preset
    await clickTab(page, "overview");
    const failedBtn = page.querySelector<HTMLElement>(
      '[data-testid="overview-action-failed"]',
    );
    expect(failedBtn).not.toBeNull();
    await act(async () => {
      failedBtn!.click();
    });
    for (let i = 0; i < 5; i++) {
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    }
    expect(apiFns.fetchConsoleRuns).toHaveBeenLastCalledWith(
      expect.objectContaining({
        offset: 0,
        status: undefined,
      }),
    );

    // Go back to overview and click unpriced action -> advanced config's pricing module
    await clickTab(page, "overview");
    const unpricedBtn = page.querySelector<HTMLElement>(
      '[data-testid="overview-action-unpriced"]',
    );
    expect(unpricedBtn).not.toBeNull();
    await act(async () => {
      unpricedBtn!.click();
    });
    for (let i = 0; i < 5; i++) {
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    }
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-advanced-tabs"]'),
    ).not.toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-tab-pricing"]')!
        .className,
    ).toContain("bg-primary");
    expect(
      page.querySelector<HTMLElement>('[data-testid="pricing-view-media"]')!
        .className,
    ).toContain("bg-primary");
    expect(
      page.querySelector<HTMLElement>('[data-testid="console-user-picker"]'),
    ).toBeNull();
  });

  it("renders all-time users table and drill-down clears status and resets offset", async () => {
    apiFns.fetchConsoleUsers.mockResolvedValue({
      users: [
        {
          user_id: "u-2",
          email: "bob@example.com",
          system_role: "user",
          total_runs: 12,
          total_tokens: 450_000,
        },
        {
          user_id: "u-3",
          email: null,
          system_role: "admin",
          total_runs: 0,
          total_tokens: 0,
        },
      ],
    });
    const page = await renderPage("admin");
    await clickTab(page, "overview");
    const usersTable = page.querySelector<HTMLElement>(
      '[data-testid="console-users-table"]',
    );
    expect(usersTable).not.toBeNull();
    expect(usersTable!.textContent).toContain("bob@example.com");
    expect(usersTable!.textContent).toContain("u-3");

    const drillBtn = usersTable!.querySelector<HTMLElement>(
      '[data-testid="console-user-row-u-2"]',
    );
    expect(drillBtn).not.toBeNull();
    await act(async () => {
      drillBtn!.click();
    });
    for (let i = 0; i < 5; i++) {
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    }
    expect(apiFns.fetchConsoleRuns).toHaveBeenLastCalledWith(
      expect.objectContaining({
        offset: 0,
        status: undefined,
        userId: "u-2",
      }),
    );
  });

  it("runs panel stays all-time with no window wording and paginates by offset=20", async () => {
    apiFns.fetchConsoleRuns.mockResolvedValue({
      runs: [],
      has_more: true,
      scope,
    });
    const page = await renderPage("admin");
    await clickTab(page, "runs");

    expect(
      page.querySelector<HTMLElement>('[data-testid="console-window-picker"]'),
    ).toBeNull();
    expect(
      page.querySelector<HTMLElement>('[data-testid="runs-panel-headline"]'),
    ).toBeNull();
    expect(page.textContent).not.toContain("selected window");
    expect(page.textContent).toContain(rendered.console.noRuns);

    const lastCallArg = apiFns.fetchConsoleRuns.mock.calls.at(-1)?.[0] as
      | Record<string, unknown>
      | undefined;
    expect(lastCallArg).toBeDefined();
    expect("days" in (lastCallArg ?? {})).toBe(false);

    const nextBtn = Array.from(page.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === rendered.console.next,
    );
    expect(nextBtn).toBeDefined();
    await act(async () => {
      nextBtn!.click();
    });
    for (let i = 0; i < 5; i++) {
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    }
    expect(apiFns.fetchConsoleRuns).toHaveBeenLastCalledWith(
      expect.objectContaining({ offset: 20 }),
    );
  });

  it("reuses currency from cached stats/usage in runs panel without extra queries", async () => {
    apiFns.fetchConsoleRuns.mockResolvedValue({
      runs: [
        {
          run_id: "run-1",
          thread_id: "thread-1",
          thread_title: "课程脚本",
          assistant_id: "lead",
          user_id: "u-1",
          user_email: "a@example.com",
          status: "success",
          model_name: "deepseek-v3",
          created_at: "2026-12-03T10:00:00Z",
          updated_at: "2026-12-03T10:05:00Z",
          duration_seconds: 300,
          total_tokens: 12000,
          subagent_tokens: 0,
          message_count: 4,
          cost: 1.5,
          error: null,
          stop_reason: null,
          over_threshold: false,
        },
      ],
      has_more: false,
      scope,
    });
    const page = await renderPage("admin");
    await clickTab(page, "overview");
    const statsCallsAfterOverview = apiFns.fetchConsoleStats.mock.calls.length;
    await clickTab(page, "runs");

    const statsCalls = apiFns.fetchConsoleStats.mock.calls.length;
    const usageCalls = apiFns.fetchConsoleUsage.mock.calls.length;
    expect(page.querySelector("table")?.textContent).toContain("¥1.50");
    expect(apiFns.fetchConsoleStats.mock.calls.length).toBe(statsCalls);
    expect(apiFns.fetchConsoleUsage.mock.calls.length).toBe(usageCalls);
    // The currency subscription reuses the overview's windowed stats key
    // (same userId/days) instead of firing an all-time stats request.
    expect(statsCalls).toBe(statsCallsAfterOverview);
    expect(apiFns.fetchConsoleRuns).toHaveBeenLastCalledWith(
      expect.objectContaining({ offset: 0 }),
    );
  });
});
