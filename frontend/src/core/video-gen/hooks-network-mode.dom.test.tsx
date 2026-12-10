/**
 * M8 + N5（2026-12-09 帧身份复核批 PR3 Task 3.2）：付费 mutation 离线照常发，失败可见。
 *
 * 默认 `networkMode: "online"` 时，离线点一下 mutation 会被 TanStack 暂停（mutationFn 一次都不调），
 * 恢复联网后自动补发——用户点完关 Wi-Fi 再打开，会在毫无提示的情况下突然开一轮付费生成。
 * 改成 `networkMode: "always"` 后：离线也当场发出请求，按既有的重试 / 提示链结案，恢复联网不补发。
 *
 * Harness：createRoot + act（仓库刻意未装 @testing-library/react，同 hooks-regen-prompt.dom.test.tsx）；
 * 只桩网络层 fetch（@/core/api/fetcher）与 sonner。时钟造假：帧级两条 mutation 带 D9 重试（1s / 2s / 4s），
 * TanStack 的通知走假 setTimeout(cb, 0)——要推进至少 1ms 才落到组件。
 */

import {
  onlineManager,
  QueryClient,
  QueryClientProvider,
} from "@tanstack/react-query";
import { act, type ComponentType, useEffect } from "react";
import { createRoot, type Root } from "react-dom/client";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { fetch } from "@/core/api/fetcher";
import type { FrameOpVars } from "@/core/video-gen/frameOps";
import {
  useDeleteFrame,
  usePreviewFrame,
  useRegenerateAllAudio,
  useRegenerateFrame,
  useUpdateStoryboardFrame,
} from "@/core/video-gen/hooks";

vi.mock("sonner", () => ({
  toast: { error: vi.fn(), success: vi.fn(), info: vi.fn() },
}));
vi.mock("@/core/api/fetcher", () => ({
  fetch: vi.fn(),
}));
vi.mock("@/core/config", () => ({
  getBackendBaseURL: () => "",
}));

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const mockFetch = vi.mocked(fetch);

const TASK = "vg_1";
const VARS: FrameOpVars = { frameIndex: 0, frameId: "fid-0", opId: "key-1" };
const UNCONFIRMED_TEXT = "网络异常，未能确认是否已提交";

let latestPreview: ReturnType<typeof usePreviewFrame> | null = null;
let latestRegen: ReturnType<typeof useRegenerateFrame> | null = null;
let latestAudio: ReturnType<typeof useRegenerateAllAudio> | null = null;

// 探针：把 hook 结果回写模块级变量——放在 effect 里（react-hooks/globals 不允许渲染期改外部变量；
// mutation 状态每变一次就是新的结果对象，effect 随之重跑）。
function PreviewProbe() {
  const result = usePreviewFrame(TASK);
  useEffect(() => {
    latestPreview = result;
  }, [result]);
  return null;
}

function RegenProbe() {
  const result = useRegenerateFrame(TASK);
  useEffect(() => {
    latestRegen = result;
  }, [result]);
  return null;
}

function AudioProbe() {
  const result = useRegenerateAllAudio(TASK);
  useEffect(() => {
    latestAudio = result;
  }, [result]);
  return null;
}

function current<T>(latest: T | null): T {
  if (!latest) throw new Error("probe not rendered");
  return latest;
}

/** 让已经排队的宏任务跑完（setImmediate 不在假时钟里，是真的宏任务）。 */
function drainMacrotasks(rounds = 3): Promise<void> {
  let p = Promise.resolve();
  for (let i = 0; i < rounds; i++) {
    p = p.then(() => new Promise<void>((resolve) => setImmediate(resolve)));
  }
  return p;
}

describe("付费 mutation 离线照常发（M8 + N5）", () => {
  let container: HTMLDivElement;
  let root: Root;
  let qc: QueryClient;

  beforeEach(() => {
    vi.clearAllMocks();
    latestPreview = null;
    latestRegen = null;
    latestAudio = null;
    vi.useFakeTimers({
      toFake: [
        "setTimeout",
        "clearTimeout",
        "setInterval",
        "clearInterval",
        "Date",
      ],
      now: Date.parse("2026-12-09T06:00:00Z"),
    });
    qc = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    // 先恢复联网：修前被暂停的 mutation 会在此刻补发（用例已断言过「不该补发」），放它跑完再卸载
    onlineManager.setOnline(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
      await drainMacrotasks();
    });
    await act(async () => {
      root.unmount();
    });
    qc.clear();
    container.remove();
    vi.useRealTimers();
  });

  async function renderProbe(ProbeComponent: ComponentType) {
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <ProbeComponent />
        </QueryClientProvider>,
      );
    });
  }

  /** 推进假时钟并让结果落到组件。 */
  async function advance(ms: number) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
      await drainMacrotasks();
    });
  }

  it("usePreviewFrame：离线点击当场发出请求；D9 重试用尽后以网络错误结案并提示；恢复联网不补发", async () => {
    mockFetch.mockRejectedValue(new TypeError("Failed to fetch"));
    await renderProbe(PreviewProbe);

    onlineManager.setOnline(false);
    await act(async () => {
      current(latestPreview).mutate(VARS);
    });

    // 离线不是暂停：首次请求在同一个 tick 内发出（默认 networkMode: "online" 时这里一次都不会发）
    expect(mockFetch).toHaveBeenCalledTimes(1);

    await advance(1); // 通知定时器落定，组件拿到 mutation 状态（第 1 次重试要等 1s）
    expect(current(latestPreview).isPaused).toBe(false); // 不是「等联网」的暂停态
    expect(current(latestPreview).isPending).toBe(true); // D9 重试链在走

    await advance(10_000); // 1s / 2s / 4s 三次重试用尽
    expect(mockFetch).toHaveBeenCalledTimes(4);
    expect(current(latestPreview).isError).toBe(true);
    expect(current(latestPreview).isPending).toBe(false);
    expect(toast.error).toHaveBeenCalledTimes(1);
    expect(toast.error).toHaveBeenCalledWith(UNCONFIRMED_TEXT);

    onlineManager.setOnline(true);
    await advance(10_000);
    expect(mockFetch).toHaveBeenCalledTimes(4);
  });

  it("useRegenerateFrame：离线点击当场发出请求；D9 重试用尽后以网络错误结案并提示；恢复联网不补发", async () => {
    mockFetch.mockRejectedValue(new TypeError("Failed to fetch"));
    await renderProbe(RegenProbe);

    onlineManager.setOnline(false);
    await act(async () => {
      current(latestRegen).mutate({ ...VARS, mode: "visual_only" });
    });

    expect(mockFetch).toHaveBeenCalledTimes(1);

    await advance(1);
    expect(current(latestRegen).isPaused).toBe(false);
    expect(current(latestRegen).isPending).toBe(true);

    await advance(10_000);
    expect(mockFetch).toHaveBeenCalledTimes(4);
    expect(current(latestRegen).isError).toBe(true);
    expect(current(latestRegen).isPending).toBe(false);
    expect(toast.error).toHaveBeenCalledTimes(1);

    onlineManager.setOnline(true);
    await advance(10_000);
    expect(mockFetch).toHaveBeenCalledTimes(4);
  });

  it("useRegenerateAllAudio：无重试——离线点击当场发出请求并以网络错误结案；恢复联网不补发", async () => {
    mockFetch.mockRejectedValue(new TypeError("Failed to fetch"));
    await renderProbe(AudioProbe);

    onlineManager.setOnline(false);
    await act(async () => {
      current(latestAudio).mutate();
    });

    expect(mockFetch).toHaveBeenCalledTimes(1);

    await advance(1); // 只推进 1ms：通知定时器落定即结案（没有重试）
    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(current(latestAudio).isError).toBe(true);
    expect(current(latestAudio).isPending).toBe(false);
    expect(toast.error).toHaveBeenCalledTimes(1);

    onlineManager.setOnline(true);
    await advance(10_000);
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });
});

// ── L-3（2026-12-10 评审复核）：非付费写操作同样离线照常发 ──────────────────────
// 默认 networkMode: "online" 时离线点一下会被暂停（mutationFn 一次都不调），恢复联网后自动补发：
// 非幂等的删除会在用户毫无预期时执行；乐观更新已写进缓存、看起来像已保存。

const STORYBOARD_KEY = "videoStoryboard"; // hooks.ts 的模块私有键（未导出）

let latestDelete: ReturnType<typeof useDeleteFrame> | null = null;
let latestUpdate: ReturnType<typeof useUpdateStoryboardFrame> | null = null;

function DeleteProbe() {
  const result = useDeleteFrame(TASK);
  useEffect(() => {
    latestDelete = result;
  }, [result]);
  return null;
}

function UpdateProbe() {
  const result = useUpdateStoryboardFrame(TASK);
  useEffect(() => {
    latestUpdate = result;
  }, [result]);
  return null;
}

describe("非付费写操作离线照常发（L-3）", () => {
  let container: HTMLDivElement;
  let root: Root;
  let qc: QueryClient;

  beforeEach(() => {
    vi.clearAllMocks();
    latestDelete = null;
    latestUpdate = null;
    vi.useFakeTimers({
      toFake: [
        "setTimeout",
        "clearTimeout",
        "setInterval",
        "clearInterval",
        "Date",
      ],
      now: Date.parse("2026-12-10T06:00:00Z"),
    });
    qc = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    onlineManager.setOnline(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
      await drainMacrotasks();
    });
    await act(async () => {
      root.unmount();
    });
    qc.clear();
    container.remove();
    vi.useRealTimers();
  });

  async function renderProbe(ProbeComponent: ComponentType) {
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <ProbeComponent />
        </QueryClientProvider>,
      );
    });
  }

  async function advance(ms: number) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
      await drainMacrotasks();
    });
  }

  it("useDeleteFrame：离线点击当场发出请求并以网络错误结案、提示；恢复联网不补发（非幂等删除不得静默执行）", async () => {
    mockFetch.mockRejectedValue(new TypeError("Failed to fetch"));
    await renderProbe(DeleteProbe);

    onlineManager.setOnline(false);
    await act(async () => {
      current(latestDelete).mutate({ frameIndex: 0, frameId: "fid-0" });
    });

    // 离线不是暂停：请求在同一个 tick 内发出（默认 networkMode: "online" 时这里一次都不会发）
    expect(mockFetch).toHaveBeenCalledTimes(1);

    await advance(1);
    expect(current(latestDelete).isPaused).toBe(false);
    expect(current(latestDelete).isError).toBe(true);
    expect(toast.error).toHaveBeenCalledTimes(1);

    onlineManager.setOnline(true);
    await advance(10_000);
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });

  it("useUpdateStoryboardFrame：离线的乐观更新当场回滚并提示；恢复联网不补发", async () => {
    const before = { frames: [{ index: 0, narration: "旧旁白" }] };
    qc.setQueryData([STORYBOARD_KEY, TASK], before);
    mockFetch.mockRejectedValue(new TypeError("Failed to fetch"));
    await renderProbe(UpdateProbe);

    onlineManager.setOnline(false);
    await act(async () => {
      current(latestUpdate).mutate({
        frameIndex: 0,
        updates: { narration: "新旁白" },
        frameId: "fid-0",
      });
    });

    expect(mockFetch).toHaveBeenCalledTimes(1);

    await advance(1);
    expect(current(latestUpdate).isPaused).toBe(false);
    expect(current(latestUpdate).isError).toBe(true);
    expect(toast.error).toHaveBeenCalledTimes(1);
    expect(qc.getQueryData([STORYBOARD_KEY, TASK])).toEqual(before); // 回滚，不是「看起来已保存」

    onlineManager.setOnline(true);
    await advance(10_000);
    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(qc.getQueryData([STORYBOARD_KEY, TASK])).toEqual(before);
  });
});
