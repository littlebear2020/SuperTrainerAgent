/**
 * `useCapabilityBindings` 的缓存键（model-config easy-setup 批次，AI 评审第 1 轮）。
 *
 * `undefined` = 全部能力；`null` = 「不查」（调用方还没决定查哪个能力）。两者不能落在
 * 同一个缓存键上，否则不查的那一侧会读到「全部能力」的缓存，把别的能力的绑定当成自己的。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { fetchCapabilityBindings } from "@/core/console/model-config/api";
import { useCapabilityBindings } from "@/core/console/model-config/hooks";
import type { ModelConfigBinding } from "@/core/console/model-config/types";

vi.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ isAdmin: true, user: { id: "admin-1" } }),
}));

vi.mock("@/core/console/model-config/api", async () => {
  const actual = await vi.importActual<Record<string, unknown>>(
    "@/core/console/model-config/api",
  );
  return { ...actual, fetchCapabilityBindings: vi.fn() };
});

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

function Probe() {
  const all = useCapabilityBindings(undefined, true);
  const none = useCapabilityBindings(null, true);
  return (
    <>
      <output data-testid="all">{all.data?.bindings.length ?? "empty"}</output>
      <output data-testid="none">
        {none.data?.bindings.length ?? "empty"}
      </output>
    </>
  );
}

describe("useCapabilityBindings", () => {
  let container: HTMLDivElement;
  let root: Root;
  let queryClient: QueryClient;

  beforeEach(() => {
    vi.mocked(fetchCapabilityBindings).mockReset();
    vi.mocked(fetchCapabilityBindings).mockResolvedValue({
      bindings: [{ id: "b1" }] as ModelConfigBinding[],
      registry_version: 7,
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

  it("capability=null（不查）不读 capability=undefined（全部能力）的缓存", async () => {
    await act(async () => {
      root.render(
        <QueryClientProvider client={queryClient}>
          <Probe />
        </QueryClientProvider>,
      );
    });
    for (let index = 0; index < 6; index += 1) {
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    }

    const value = (testId: string): string | null | undefined =>
      container.querySelector(`[data-testid="${testId}"]`)?.textContent;
    expect(value("all")).toBe("1");
    expect(value("none")).toBe("empty");
    // 只有「全部能力」那一侧发请求
    expect(fetchCapabilityBindings).toHaveBeenCalledTimes(1);
    expect(fetchCapabilityBindings).toHaveBeenCalledWith(undefined);
  });
});
