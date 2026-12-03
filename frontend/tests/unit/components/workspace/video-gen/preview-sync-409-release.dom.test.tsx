/**
 * 2026-12-03 分镜画面隔离计划 Task 3B：预览 POST 同步 409 → 目标帧 pending 立即释放。
 *
 * 修前 usePreviewFrame 只有 onMutate + toast、无 onSyncError：trackPreview 已把帧记进 pending 并乐观
 * 清掉 preview_state，409 后不会有任何 storyboard 变化到来 → spinner 挂到 5 分钟超时兜底。
 *
 * Harness 沿用同目录 legacy-preview-backend-wiring.dom.test.tsx（createRoot + act，仓库刻意未装
 * @testing-library/react；storyboard mock 读真实 QueryClient 缓存）。关键差异：usePreviewFrame 用
 * **真实现**、api.previewFrame 桩为 409 detail 拒绝——toast / invalidate / onSyncError 的接线都在真实
 * hook 里被测，不在 harness 里重演。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ComponentType } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DialogProvider } from "@/components/workspace/dialog-provider";
import { VideoApiError, previewFrame } from "@/core/video-gen/api";
import type * as VideoGenApi from "@/core/video-gen/api";
import type * as VideoGenHooks from "@/core/video-gen/hooks";

const h = vi.hoisted(() => ({
  qc: undefined as QueryClient | undefined,
  toastError: vi.fn(),
  toastSuccess: vi.fn(),
}));

const CONFLICT_DETAIL = "该镜正在重新生成画面，请等待完成后再生成预览图";

vi.mock("next/navigation", () => ({
  useParams: () => ({ taskId: "vg_1" }),
  useRouter: () => ({ back: vi.fn(), push: vi.fn(), refresh: vi.fn() }),
}));

vi.mock("sonner", () => ({
  toast: { error: h.toastError, success: h.toastSuccess, info: vi.fn() },
}));

vi.mock("@/core/config", () => ({
  getBackendBaseURL: () => "http://localhost:8001",
}));

vi.mock("@/core/api/fetcher", () => ({ fetch: vi.fn() }));

// 只桩 previewFrame：默认 POST 同步 409（VideoApiError 带 status），用例可按次覆盖为网络层失败
vi.mock("@/core/video-gen/api", async (importOriginal) => {
  const actual = await importOriginal<typeof VideoGenApi>();
  return {
    ...actual,
    previewFrame: vi.fn(),
  };
});

const stubMut = () => ({ mutate: vi.fn(), isPending: false });

// usePreviewFrame 保留真实现；其余与 legacy-preview-backend-wiring 同款桩
vi.mock("@/core/video-gen/hooks", async (importOriginal) => {
  const actual = await importOriginal<typeof VideoGenHooks>();
  return {
    ...actual,
    // 缓存同源：effect 消费的数据 = trackPreview 乐观双清写入的缓存
    useStoryboardWithAudioPolling: (taskId: string) => ({
      data: h.qc?.getQueryData([actual.STORYBOARD_KEY, taskId]),
      isLoading: false,
    }),
    useVideoTask: () => ({ data: undefined, isLoading: false, isError: false }),
    useCostEstimate: () => ({
      data: undefined,
      isLoading: false,
      isError: false,
    }),
    useCourseProject: () => ({ data: undefined }),
    usePreviewAll: () => ({ mutate: vi.fn(), isPending: false }),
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

// 注意：不 mock @/core/video-gen/usePreviewTracker——release 闭环是被测行为。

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

// 真实 hooks 模块的 query key（先例 harness 整模块 mock 时自造的是 "video-storyboard"，这里必须用真值）
const STORYBOARD_KEY = "videoStoryboard";
const QUERY_KEY: readonly unknown[] = [STORYBOARD_KEY, "vg_1"];

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

type Frame = {
  index: number;
  narration: string;
  duration: number;
  image_prompt: string;
  visual_url: string | null;
  preview_state?: string | null;
  preview_error?: string | null;
};
type Board = {
  status: string;
  config: Record<string, unknown>;
  frames: Frame[];
};

function board(frames: Frame[]): Board {
  return { status: "draft", config: {}, frames };
}

describe("预览同步 409：pending 立即释放（2026-12-03 分镜画面隔离 Task 3B）", () => {
  let container: HTMLDivElement;
  let root: Root;
  let qc: QueryClient;
  let VideoGenStoryboard: ComponentType<{ taskId: string }>;

  beforeEach(async () => {
    h.toastError.mockClear();
    h.toastSuccess.mockClear();
    qc = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    h.qc = qc;
    vi.mocked(previewFrame).mockReset();
    vi.mocked(previewFrame).mockRejectedValue(
      new VideoApiError(CONFLICT_DETAIL, 409),
    );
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
  });

  async function rerender() {
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <DialogProvider>
            <VideoGenStoryboard taskId="vg_1" />
          </DialogProvider>
        </QueryClientProvider>,
      );
    });
  }

  /** 草稿页帧卡的预览按钮文案是「重新生成」（onClick → previewMut.mutate(frame.index)），按 DOM 序对应帧序。 */
  function previewButtons(): HTMLButtonElement[] {
    return Array.from(container.querySelectorAll("button")).filter(
      (b) => b.textContent?.trim() === "重新生成",
    );
  }

  function seedTwoFrames() {
    qc.setQueryData<Board>(QUERY_KEY, () =>
      board([
        {
          index: 0,
          narration: "第一帧",
          duration: 5,
          image_prompt: "p0",
          visual_url: "http://x/old0.png",
          preview_state: "done",
        },
        {
          index: 1,
          narration: "第二帧",
          duration: 5,
          image_prompt: "p1",
          visual_url: "http://x/old1.png",
          preview_state: "done",
        },
      ]),
    );
  }

  it("POST 409 → 目标帧 pending 立即释放、toast 显示后端 detail、storyboard 查询 invalidate、不回写旧 preview 状态", async () => {
    seedTwoFrames();
    await rerender();
    const buttons = previewButtons();
    expect(buttons.length).toBe(2);

    // 帧 0 点「重新生成」（预览）：onMutate 记 pending + 乐观双清 → POST → 409 → onError
    await act(async () => {
      buttons[0]?.click();
    });
    await vi.waitFor(() => {
      expect(h.toastError).toHaveBeenCalledWith(
        `预览图生成失败：${CONFLICT_DETAIL}`,
      );
    });
    await rerender();

    // pending 已释放：帧 0 预览按钮回到可点态，不再有 spinner
    expect(container.querySelectorAll("svg.animate-spin").length).toBe(0);
    const after = previewButtons();
    expect(after[0]?.disabled).toBe(false);
    // onMutate 乐观清掉的 preview_state 不在本地回写（服务端没改状态，交给 invalidate 回读恢复）
    const frames = qc.getQueryData<Board>(QUERY_KEY)?.frames ?? [];
    expect(frames[0]?.preview_state).toBeNull();
    expect(qc.getQueryState(QUERY_KEY)?.isInvalidated).toBe(true);
    // 帧 1 从未被跟踪
    expect(frames[1]?.preview_state).toBe("done");
  });

  it("网络层失败（非 4xx）→ pending 保留、不停轮询：服务端可能已启动预览，交给数据驱动结案 / 5 分钟兜底", async () => {
    seedTwoFrames();
    await rerender();
    vi.mocked(previewFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );
    const buttons = previewButtons();
    expect(buttons.length).toBe(2);

    await act(async () => {
      buttons[0]?.click();
    });
    await vi.waitFor(() => {
      expect(h.toastError).toHaveBeenCalledWith(
        "预览图生成失败：Failed to fetch",
      );
    });
    await rerender();

    // pending 保留：帧 0 仍转圈、按钮仍禁用（不释放——真实出图要靠后续轮询结案）
    expect(container.querySelectorAll("svg.animate-spin").length).toBe(1);
    expect(previewButtons()[0]?.disabled).toBe(true);
  });
});
