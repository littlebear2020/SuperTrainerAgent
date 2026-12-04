/**
 * 2026-12-04 预览按轮次结案计划 Task 2（D3）：usePreviewFrame / useRegenerateFrame 的 onError 分发契约。
 *
 * - 同步 4xx：服务端确未启动 → onSyncError（立即释放），不碰确认窗。
 * - 非 4xx（网络层 / 5xx）：接了确认窗（传了 onUnconfirmed）→ onUnconfirmed、不调 onSyncError；toast 按有无
 *   HTTP status 区分「网络异常」与「服务异常（N）」。
 * - 未接确认窗：维持各 hook **修前**的行为——预览非 4xx **不释放**（交后续轮询结案 / 5 分钟超时兜底）；重生立即释放。
 *   （OCR 第 2 轮：三个中间组件曾无条件传包装函数，父组件未接确认窗时也会走确认窗分支、onSyncError 永不触发——
 *   这里把「未传 onUnconfirmed 即旧行为」钉成 hook 契约。）
 *
 * 仓库未装 @testing-library/react：沿用 project-mutations-error.dom.test.tsx 的 createRoot + act 手写 renderHook。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  VideoApiError,
  previewFrame,
  regenerateFrame,
} from "@/core/video-gen/api";
import { usePreviewFrame, useRegenerateFrame } from "@/core/video-gen/hooks";

vi.mock("sonner", () => ({
  toast: { error: vi.fn(), success: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));
vi.mock("@/core/config", () => ({
  getBackendBaseURL: () => "http://localhost:8001",
}));
vi.mock("@/core/api/fetcher", () => ({ fetch: vi.fn() }));
vi.mock("@/core/video-gen/api", async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, previewFrame: vi.fn(), regenerateFrame: vi.fn() };
});

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

let cleanups: Array<() => Promise<void>> = [];

async function renderHook<T>(useHook: () => T): Promise<() => T> {
  let latest: T | null = null;
  function Probe() {
    latest = useHook();
    return null;
  }
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root: Root = createRoot(container);
  const qc = new QueryClient({
    defaultOptions: { mutations: { retry: false } },
  });
  await act(async () => {
    root.render(
      <QueryClientProvider client={qc}>
        <Probe />
      </QueryClientProvider>,
    );
  });
  cleanups.push(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
  });
  return () => {
    if (latest === null) throw new Error("probe not rendered");
    return latest;
  };
}

async function runMutation(fn: () => void) {
  await act(async () => {
    fn();
    await new Promise((r) => setTimeout(r, 0));
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  cleanups = [];
});

afterEach(async () => {
  for (const cleanup of cleanups) await cleanup();
});

describe("usePreviewFrame 的 onError 分发", () => {
  it("同步 4xx → onSyncError，不碰确认窗，toast 带后端 detail", async () => {
    vi.mocked(previewFrame).mockRejectedValueOnce(
      new VideoApiError("该镜正在重新生成画面，请等待完成后再生成预览图", 409),
    );
    const onSyncError = vi.fn();
    const onUnconfirmed = vi.fn();
    const mut = await renderHook(() =>
      usePreviewFrame("vg_1", { onSyncError, onUnconfirmed }),
    );

    await runMutation(() => mut().mutate(0));

    expect(onSyncError).toHaveBeenCalledWith(0);
    expect(onUnconfirmed).not.toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledWith(
      "预览图生成失败：该镜正在重新生成画面，请等待完成后再生成预览图",
    );
  });

  it("网络层失败 + 接了确认窗 → onUnconfirmed、不调 onSyncError，toast「网络异常…确认中」", async () => {
    vi.mocked(previewFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );
    const onSyncError = vi.fn();
    const onUnconfirmed = vi.fn();
    const mut = await renderHook(() =>
      usePreviewFrame("vg_1", { onSyncError, onUnconfirmed }),
    );

    await runMutation(() => mut().mutate(3));

    expect(onUnconfirmed).toHaveBeenCalledWith(3);
    expect(onSyncError).not.toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledWith(
      "网络异常，正在确认预览是否已受理…",
    );
  });

  it("5xx + 接了确认窗 → toast「服务异常（N）…确认中」而不是「网络异常」", async () => {
    vi.mocked(previewFrame).mockRejectedValueOnce(
      new VideoApiError("Bad Gateway", 502),
    );
    const mut = await renderHook(() =>
      usePreviewFrame("vg_1", { onSyncError: vi.fn(), onUnconfirmed: vi.fn() }),
    );

    await runMutation(() => mut().mutate(0));

    expect(toast.error).toHaveBeenCalledWith(
      "服务异常（502），正在确认预览是否已受理…",
    );
  });

  it("网络层失败 + 未接确认窗 → 维持修前行为：不调 onSyncError（pending 交轮询 / 超时兜底），toast 旧文案", async () => {
    vi.mocked(previewFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );
    const onSyncError = vi.fn();
    const mut = await renderHook(() =>
      usePreviewFrame("vg_1", { onSyncError }),
    );

    await runMutation(() => mut().mutate(0));

    expect(onSyncError).not.toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledWith("预览图生成失败：Failed to fetch");
  });
});

describe("useRegenerateFrame 的 onError 分发", () => {
  it("同步 4xx → onSyncError，不碰确认窗", async () => {
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new VideoApiError("仅 ready/failed 可重生", 409),
    );
    const onSyncError = vi.fn();
    const onUnconfirmed = vi.fn();
    const mut = await renderHook(() =>
      useRegenerateFrame("vg_1", { onSyncError, onUnconfirmed }),
    );

    await runMutation(() => mut().mutate({ frameIndex: 0, mode: "all" }));

    expect(onSyncError).toHaveBeenCalledWith(0);
    expect(onUnconfirmed).not.toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledWith(
      "重新生成失败：仅 ready/failed 可重生",
    );
  });

  it("网络层失败 + 接了确认窗 → onUnconfirmed、不调 onSyncError", async () => {
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );
    const onSyncError = vi.fn();
    const onUnconfirmed = vi.fn();
    const mut = await renderHook(() =>
      useRegenerateFrame("vg_1", { onSyncError, onUnconfirmed }),
    );

    await runMutation(() =>
      mut().mutate({ frameIndex: 1, mode: "visual_only" }),
    );

    expect(onUnconfirmed).toHaveBeenCalledWith(1);
    expect(onSyncError).not.toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledWith("网络异常，正在确认是否已受理…");
  });

  it("网络层失败 + 未接确认窗 → 维持修前行为：立即 onSyncError 释放", async () => {
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );
    const onSyncError = vi.fn();
    const mut = await renderHook(() =>
      useRegenerateFrame("vg_1", { onSyncError }),
    );

    await runMutation(() => mut().mutate({ frameIndex: 0, mode: "all" }));

    expect(onSyncError).toHaveBeenCalledWith(0);
    expect(toast.error).toHaveBeenCalledWith("重新生成失败：Failed to fetch");
  });
});
