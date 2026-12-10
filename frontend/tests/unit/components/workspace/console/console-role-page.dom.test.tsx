import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const h = vi.hoisted(() => ({
  isAuthenticated: true,
  isAdmin: false,
  pricingMounts: 0,
  replace: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: h.replace }),
}));
vi.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({
    isAuthenticated: h.isAuthenticated,
    isAdmin: h.isAdmin,
  }),
}));

vi.mock("@/core/console/hooks", () => ({
  useIsConsoleAdmin: () => h.isAdmin,
  useConsoleStats: vi.fn(() => ({
    data: undefined,
    isLoading: false,
    dataUpdatedAt: 0,
    refetch: vi.fn(),
  })),
  useConsoleUsage: vi.fn(() => ({
    data: undefined,
    isLoading: false,
    dataUpdatedAt: 0,
    refetch: vi.fn(),
  })),
  useConsoleExternalCalls: vi.fn(() => ({
    data: { by_date: [] },
    isLoading: false,
    refetch: vi.fn(),
  })),
  useConsoleRuns: vi.fn(() => ({
    data: { runs: [], has_more: false },
    isLoading: false,
    refetch: vi.fn(),
  })),
  useModelPricing: vi.fn(),
  useMediaPricing: vi.fn(),
}));
vi.mock("@/core/usage/hooks", () => ({
  usePersonalUsage: vi.fn(() => ({
    data: {
      window: { days: 7, start_date: "2026-11-15", end_date: "2026-11-21" },
      summary: {
        cost: 1.5,
        currency: "CNY",
        cost_source: "real",
        total_tokens: 100,
      },
      tasks: [],
      total_tasks: 0,
      has_more: false,
    },
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  })),
}));
vi.mock("@/components/workspace/console/console-pricing-panel", () => ({
  ConsolePricingPanel: () => {
    h.pricingMounts += 1;
    return <div data-testid="pricing-panel">定价管理</div>;
  },
}));
vi.mock("@/components/workspace/console/console-overview-panel", () => ({
  ConsoleOverviewPanel: () => (
    <div data-testid="admin-analysis">管理员运营台</div>
  ),
}));
vi.mock("@/components/workspace/console/console-runs-panel", () => ({
  ALL_STATUS_VALUE: "__all__",
  ConsoleRunsPanel: () => null,
}));
vi.mock("@/components/workspace/console/console-cost-panel", () => ({
  ConsoleCostPanel: () => null,
}));
vi.mock("@/components/workspace/console/console-user-picker", () => ({
  ALL_USERS_VALUE: "all",
  ConsoleUserPicker: () => null,
}));
// 本文件没有 QueryClientProvider：模型配置三个面板都打桩，只看页签与角色门控
vi.mock("@/components/workspace/console/console-models-panel", () => ({
  ConsoleModelsPanel: () => <div data-testid="models-panel" />,
}));
vi.mock("@/components/workspace/console/console-channels-panel", () => ({
  ConsoleChannelsPanel: () => <div data-testid="channels-panel" />,
}));
vi.mock("@/components/workspace/console/console-capabilities-panel", () => ({
  ConsoleCapabilitiesPanel: () => <div data-testid="capabilities-panel" />,
}));

import { ConsoleRolePage } from "@/components/workspace/console/console-role-page";
import {
  useConsoleExternalCalls,
  useConsoleRuns,
  useConsoleStats,
  useConsoleUsage,
  useMediaPricing,
  useModelPricing,
} from "@/core/console/hooks";
import { I18nProvider } from "@/core/i18n/context";
import { usePersonalUsage } from "@/core/usage/hooks";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

describe("ConsoleRolePage", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    document.cookie = "locale=en-US; path=/";
    h.isAuthenticated = true;
    h.isAdmin = false;
    h.pricingMounts = 0;
    h.replace.mockReset();
    vi.clearAllMocks();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
  });

  async function renderPage() {
    await act(async () => {
      root.render(
        <I18nProvider initialLocale="en-US">
          <ConsoleRolePage />
        </I18nProvider>,
      );
    });
  }

  it("redirects regular users to /workspace/usage without mounting console or usage queries", async () => {
    await renderPage();

    expect(h.replace).toHaveBeenCalledTimes(1);
    expect(h.replace).toHaveBeenCalledWith("/workspace/usage");
    expect(container.innerHTML).toBe("");
    expect(usePersonalUsage).not.toHaveBeenCalled();
    expect(useConsoleStats).not.toHaveBeenCalled();
    expect(useConsoleUsage).not.toHaveBeenCalled();
    expect(useConsoleExternalCalls).not.toHaveBeenCalled();
    expect(useConsoleRuns).not.toHaveBeenCalled();
    expect(useModelPricing).not.toHaveBeenCalled();
    expect(useMediaPricing).not.toHaveBeenCalled();
  });

  it("renders nothing and does not redirect when unauthenticated", async () => {
    h.isAuthenticated = false;
    h.isAdmin = false;
    await renderPage();

    expect(h.replace).not.toHaveBeenCalled();
    expect(container.innerHTML).toBe("");
    expect(usePersonalUsage).not.toHaveBeenCalled();
    expect(useConsoleStats).not.toHaveBeenCalled();
    expect(useConsoleUsage).not.toHaveBeenCalled();
    expect(useConsoleExternalCalls).not.toHaveBeenCalled();
    expect(useConsoleRuns).not.toHaveBeenCalled();
    expect(useModelPricing).not.toHaveBeenCalled();
    expect(useMediaPricing).not.toHaveBeenCalled();
  });

  it("mounts admin console on the models tab, keeps pricing under advanced, and redirects on admin-to-user", async () => {
    h.isAdmin = true;
    await renderPage();
    expect(h.replace).not.toHaveBeenCalled();
    // 管理员默认落在「模型」页，总览要点了才出来
    expect(
      container.querySelector("[data-testid='models-panel']"),
    ).not.toBeNull();
    expect(
      container.querySelector("[data-testid='admin-analysis']"),
    ).toBeNull();
    expect(usePersonalUsage).not.toHaveBeenCalled();

    const click = async (testId: string) => {
      await act(async () => {
        container
          .querySelector(`[data-testid='${testId}']`)!
          .dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });
    };
    await click("console-tab-overview");
    expect(
      container.querySelector("[data-testid='admin-analysis']"),
    ).not.toBeNull();

    // 定价管理收在「高级配置」的二级页签里
    await click("console-tab-advanced");
    await click("console-tab-pricing");
    expect(
      container.querySelector("[data-testid='pricing-panel']"),
    ).not.toBeNull();
    expect(h.pricingMounts).toBe(1);

    h.isAdmin = false;
    await renderPage();

    expect(h.replace).toHaveBeenCalledTimes(1);
    expect(h.replace).toHaveBeenCalledWith("/workspace/usage");
    expect(container.querySelector("[data-testid='pricing-panel']")).toBeNull();
    expect(
      container.querySelector("[data-testid='admin-analysis']"),
    ).toBeNull();
    expect(h.pricingMounts).toBe(1);
    expect(usePersonalUsage).not.toHaveBeenCalled();
  });
});
