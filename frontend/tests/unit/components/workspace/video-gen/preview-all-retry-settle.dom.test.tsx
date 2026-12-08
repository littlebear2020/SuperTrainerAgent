/**
 * 2026-12-04 预览按轮次结案与任务级入口防护计划 Task 3（D4/D12，前端）：批量预览重试必须真正等到结果。
 *
 * 修前：后端重试不清旧 preview_error，前端把「有 preview_error」当已结案（unresolvedPreviewCount）——
 * 点「失败 N 帧，点击重试」后 unresolved 立即为 0，立刻认为批量完成、停轮询，新图要刷新才出现。
 * 现在：usePreviewAll.onSuccess 在 onStarted 之前对「无 visual_url 且非用户上传」的帧乐观清旧 preview_error，
 * 结案计数在回读落地前也 > 0，页面持续轮询到本轮结果。
 *
 * Harness：createRoot + act；真实 QueryClient + 真实 useStoryboardWithAudioPolling + 真实 usePreviewAll，
 * 只桩 api.getStoryboard（返回服务端盘面快照）与 api.previewAll；时钟：假 setInterval + 假 Date。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ComponentType } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DialogProvider } from "@/components/workspace/dialog-provider";
import { getStoryboard, previewAll } from "@/core/video-gen/api";
import type * as VideoGenApi from "@/core/video-gen/api";
import type * as VideoGenHooks from "@/core/video-gen/hooks";
import { unresolvedPreviewCount } from "@/core/video-gen/previewAll";

const h = vi.hoisted(() => ({
  qc: undefined as QueryClient | undefined,
  board: undefined as unknown,
  /** 回读闸：非空时 getStoryboard 挂起，模拟「乐观清错先于服务端盘面回读落地」的窗口。 */
  gate: null as Promise<void> | null,
  releaseGate: null as (() => void) | null,
}));

const START = Date.parse("2026-12-04T06:00:00Z");

vi.mock("next/navigation", () => ({
  useParams: () => ({ taskId: "vg_1" }),
  useRouter: () => ({ back: vi.fn(), push: vi.fn(), refresh: vi.fn() }),
}));

vi.mock("sonner", () => ({
  toast: { error: vi.fn(), success: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));

vi.mock("@/core/config", () => ({
  getBackendBaseURL: () => "http://localhost:8001",
}));

vi.mock("@/core/api/fetcher", () => ({ fetch: vi.fn() }));

vi.mock("@/core/video-gen/api", async (importOriginal) => {
  const actual = await importOriginal<typeof VideoGenApi>();
  return {
    ...actual,
    previewAll: vi.fn(async () => ({ status: "started", count: 3 })),
    getStoryboard: vi.fn(async () => {
      const g = h.gate;
      if (g) await g;
      return structuredClone(h.board);
    }),
  };
});

const stubMut = () => ({ mutate: vi.fn(), isPending: false });

// useStoryboardWithAudioPolling / usePreviewAll / usePreviewFrame 保留真实现
vi.mock("@/core/video-gen/hooks", async (importOriginal) => {
  const actual = await importOriginal<typeof VideoGenHooks>();
  return {
    ...actual,
    useVideoTask: () => ({ data: undefined, isLoading: false, isError: false }),
    useCostEstimate: () => ({
      data: undefined,
      isLoading: false,
      isError: false,
    }),
    useCourseProject: () => ({ data: undefined }),
    useAddFrame: stubMut,
    useDeleteFrame: stubMut,
    useRenderFromDraft: stubMut,
    useReRenderTask: stubMut,
    useRecomposeTask: stubMut,
    useBulkDisableGraphic: stubMut,
    useUpdateFrameVisualSource: stubMut,
    useUpdateFrameLayout: stubMut,
    useUpdateStoryboardFrame: stubMut,
    useRegenerateFramePrompt: stubMut,
    useUploadFrameVisual: stubMut,
  };
});

vi.mock("@/components/workspace/video-gen/audio-preview-bar", () => ({
  AudioPreviewBar: () => null,
}));
vi.mock("@/components/workspace/video-gen/scene-group-card", () => ({
  SceneGroupCard: () => null,
}));
vi.mock("@/components/workspace/video-gen/scene-group-progress", () => ({
  SceneGroupProgress: () => null,
}));
vi.mock("@/components/workspace/video-gen/visual-source-switcher", () => ({
  VisualSourceSwitcher: () => null,
}));

const STORYBOARD_KEY = "videoStoryboard";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

type Frame = {
  index: number;
  id?: string | null;
  narration: string;
  duration: number;
  image_prompt: string;
  visual_url: string | null;
  preview_error?: string | null;
};
type Board = {
  status: string;
  config: Record<string, unknown>;
  audio_ready: boolean;
  frames: Frame[];
};

function frame(index: number, patch: Partial<Frame> = {}): Frame {
  return {
    index,
    // 帧身份计划 PR4：批量旧错误快照以帧 id 为键——夹具帧也要有 id
    id: (index + 1).toString(16).padStart(32, "0"),
    narration: `第${index + 1}帧`,
    duration: 5,
    image_prompt: `p${index}`,
    visual_url: null,
    ...patch,
  };
}

function board(frames: Frame[]): Board {
  return { status: "draft", config: {}, audio_ready: true, frames };
}

describe("批量预览重试：乐观清旧错、轮询到本轮结果（2026-12-04 Task 3）", () => {
  let container: HTMLDivElement;
  let root: Root;
  let qc: QueryClient;
  let VideoGenStoryboard: ComponentType<{ taskId: string }>;

  beforeEach(async () => {
    vi.useFakeTimers({
      toFake: ["setInterval", "clearInterval", "Date"],
      now: START,
    });
    qc = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    h.qc = qc;
    vi.mocked(previewAll).mockClear();
    vi.mocked(getStoryboard).mockClear();
    h.board = board([
      frame(0, { preview_error: "上一轮失败" }),
      frame(1, { preview_error: "上一轮失败" }),
      frame(2, { preview_error: "上一轮失败" }),
    ]);
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    ({ VideoGenStoryboard } =
      await import("@/components/workspace/video-gen/video-gen-storyboard"));
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    qc.clear();
    container.remove();
    document.body.innerHTML = "";
    vi.useRealTimers();
  });

  async function flush() {
    await act(async () => {
      await new Promise<void>((r) => setTimeout(r, 0));
      await new Promise<void>((r) => setTimeout(r, 0));
    });
  }

  async function advance(ms: number) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
    await flush();
  }

  async function mount() {
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <DialogProvider>
            <VideoGenStoryboard taskId="vg_1" />
          </DialogProvider>
        </QueryClientProvider>,
      );
    });
    await flush();
  }

  function cachedFrames(): Frame[] {
    return (
      qc.getQueryData<{ frames: Frame[] }>([STORYBOARD_KEY, "vg_1"])?.frames ??
      []
    );
  }

  async function startBulkRetry() {
    const bulkBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      (b.textContent ?? "").includes("生成全部预览"),
    );
    expect(bulkBtn, "应存在批量预览入口").toBeTruthy();
    await act(async () => {
      bulkBtn!.click();
    });
    const confirmBtn = Array.from(document.querySelectorAll("button")).find(
      (b) => (b.textContent ?? "").trim().startsWith("确认生成"),
    );
    expect(confirmBtn, "确认框应有确认按钮").toBeTruthy();
    await act(async () => {
      confirmBtn!.click();
    });
    await flush();
  }

  it("重试发起后立即乐观清旧错（unresolvedPreviewCount > 0），轮询到结果才结案", async () => {
    await mount();
    expect(unresolvedPreviewCount(cachedFrames())).toBe(0); // 修前口径：三帧都有旧错误 = 已结案

    // 挂起回读：模拟「乐观清错先于服务端盘面回读落地」的窗口（否则回读会把旧错误带回来）
    h.gate = new Promise<void>((r) => {
      h.releaseGate = r;
    });
    await startBulkRetry();

    expect(previewAll).toHaveBeenCalledTimes(1);
    // 乐观清错：回读落地前，三帧即从未结案（否则批量 banner 立刻消失、轮询停）
    expect(unresolvedPreviewCount(cachedFrames())).toBe(3);
    expect(container.textContent ?? "").toContain("批量生成预览中");

    // 竞态窗口：回读抢先落地时后端后台任务**尚未**清错（盘面仍是旧错误）——不得把乐观清错盖回去
    h.releaseGate?.();
    h.gate = null;
    await flush();
    expect(unresolvedPreviewCount(cachedFrames())).toBe(3);

    // 后台任务清旧错落盘 → 下一轮轮询仍未出图，保持未结案
    h.board = board([frame(0), frame(1), frame(2)]);
    await advance(3000);
    expect(unresolvedPreviewCount(cachedFrames())).toBe(3);

    // 轮询继续：结果到达后 unresolved 归零、批量结束
    const callsBefore = vi.mocked(getStoryboard).mock.calls.length;
    h.board = board([
      frame(0, { visual_url: "http://x/new0.png" }),
      frame(1, { visual_url: "http://x/new1.png" }),
      frame(2, { visual_url: "http://x/new2.png" }),
    ]);
    await advance(3000);
    expect(vi.mocked(getStoryboard).mock.calls.length).toBeGreaterThan(
      callsBefore,
    );
    expect(unresolvedPreviewCount(cachedFrames())).toBe(0);
    expect(container.textContent ?? "").not.toContain("批量生成预览中");

    // 结案后停轮询
    const settledCalls = vi.mocked(getStoryboard).mock.calls.length;
    await advance(6000);
    expect(vi.mocked(getStoryboard).mock.calls.length).toBe(settledCalls);
  });
});
