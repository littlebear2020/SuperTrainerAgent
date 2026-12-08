/**
 * 帧身份计划 PR3（2026-12-08，D3 / 可感知变更 ④）：过期页面上删除一帧。
 *
 * 场景：另一个标签页删过帧，本页的 index 已指向别的帧。前端把用户点的那一帧的 id 放进 `X-Frame-Id`，
 * 后端找不到 → 409 固定文案、不删任何帧。
 * 契约：DELETE 请求带该帧的 `X-Frame-Id` 且只发 1 次（不重试）；toast 文案等于固定文案；分镜重新拉取
 * （页面跟上盘面现值，用户不必自己刷新）。帧缺 id（composing 期打开的旧分镜）→ 不带头，按 index。
 *
 * harness 沿用 storyboard-delete-frame-confirm.dom.test.tsx；区别在于 `useDeleteFrame` 用**真实现**
 * （只有数据类 hook 与本用例无关的 mutation hook 是桩），fetch 打桩。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DialogProvider } from "@/components/workspace/dialog-provider";
import * as VideoGenHooks from "@/core/video-gen/hooks";

const h = vi.hoisted(() => ({
  storyboardData: undefined as Record<string, unknown> | undefined,
  fetchMock: vi.fn(),
  toastError: vi.fn(),
}));

const TASK = "vg_precond";
const FID = ["a".repeat(32), "b".repeat(32)];
/** 后端 D3 的固定 409 文案（routers/video_gen.py `_FRAME_GONE_DETAIL`），逐字。 */
const FRAME_GONE = "该镜已被删除或位置已变化，请刷新后重试";

vi.mock("next/navigation", () => ({
  useParams: () => ({ taskId: TASK }),
  useRouter: () => ({ back: vi.fn(), push: vi.fn(), refresh: vi.fn() }),
}));
vi.mock("sonner", () => ({
  toast: { error: h.toastError, success: vi.fn(), info: vi.fn() },
}));
vi.mock("@/core/api/fetcher", () => ({
  fetch: (...args: unknown[]) => h.fetchMock(...args),
}));
vi.mock("@/core/config", async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  getBackendBaseURL: () => "http://localhost:8001",
}));
vi.mock("@/core/video-gen/hooks", async (importOriginal) => {
  const actual = await importOriginal<typeof VideoGenHooks>();
  const stubMut = () => ({ mutate: vi.fn(), isPending: false });
  return {
    ...actual,
    useStoryboardWithAudioPolling: () => ({
      data: h.storyboardData,
      isLoading: false,
    }),
    useVideoTask: () => ({ data: undefined, isLoading: false, isError: false }),
    useCostEstimate: () => ({
      data: undefined,
      isLoading: false,
      isError: false,
    }),
    useCourseProject: () => ({ data: undefined }),
    usePreviewAll: stubMut,
    usePreviewFrame: stubMut,
    useAddFrame: stubMut,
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
vi.mock("@/core/video-gen/usePreviewTracker", () => ({
  usePreviewTracker: () => ({
    pending: new Set<number>(),
    track: vi.fn(),
    release: vi.fn(),
  }),
}));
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

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

function storyboard(withIds: boolean) {
  return {
    status: "draft",
    config: { video_type: "ai_video" },
    frames: [
      {
        index: 0,
        narration: "第一帧",
        duration: 5,
        visual_url: null,
        image_prompt: "p0",
        ...(withIds ? { id: FID[0] } : {}),
      },
      {
        index: 1,
        narration: "第二帧",
        duration: 5,
        visual_url: null,
        image_prompt: "p1",
        ...(withIds ? { id: FID[1] } : {}),
      },
    ],
  };
}

function jsonResponse(status: number, body: Record<string, unknown>) {
  return { ok: status < 400, status, json: async () => body };
}

/** 让 mutation 跑完：TanStack 的通知按宏任务批量送达。 */
async function flush() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

describe("过期页面上删除帧（X-Frame-Id 前置条件）", () => {
  let container: HTMLDivElement;
  let root: Root;
  let qc: QueryClient;
  let invalidate: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    h.storyboardData = undefined;
    h.fetchMock.mockReset();
    h.toastError.mockClear();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    qc = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    invalidate = vi.spyOn(qc, "invalidateQueries");
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
    document.body.innerHTML = "";
    qc.clear();
  });

  async function renderStoryboard() {
    const { VideoGenStoryboard } =
      await import("@/components/workspace/video-gen/video-gen-storyboard");
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <DialogProvider>
            <VideoGenStoryboard taskId={TASK} />
          </DialogProvider>
        </QueryClientProvider>,
      );
    });
  }

  /** 帧卡内删除按钮是 Trash2 图标按钮——按 lucide svg class 定位。 */
  function trashButtonInCard(cardIndex: number): HTMLButtonElement | undefined {
    const card = container.querySelector(`#frame-card-${cardIndex}`);
    return Array.from(card?.querySelectorAll("button") ?? []).find((b) =>
      b.innerHTML.includes("trash2"),
    );
  }

  function buttonsWithText(text: string): HTMLButtonElement[] {
    return Array.from(document.querySelectorAll("button")).filter(
      (b) => b.textContent?.trim() === text,
    );
  }

  async function clickRadix(el: HTMLElement) {
    await act(async () => {
      el.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true }));
      el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
  }

  /** 本用例只应发出一次 DELETE；返回那一次调用的 (url, init)。 */
  function soleDelete(): unknown[] {
    const deletes = h.fetchMock.mock.calls.filter(
      (call) => (call[1] as RequestInit | undefined)?.method === "DELETE",
    );
    expect(deletes).toHaveLength(1);
    const [call] = deletes;
    if (!call) throw new Error("DELETE 未发出");
    return call as unknown[];
  }

  function headerOf(call: unknown[]): string | null {
    return new Headers((call[1] as RequestInit | undefined)?.headers).get(
      "X-Frame-Id",
    );
  }

  it("另一标签页删过帧：DELETE 带该帧的 X-Frame-Id，409 → toast 固定文案、分镜重新拉取、只发 1 次", async () => {
    h.storyboardData = storyboard(true);
    h.fetchMock.mockResolvedValue(jsonResponse(409, { detail: FRAME_GONE }));
    await renderStoryboard();

    await clickRadix(trashButtonInCard(1)!);
    await clickRadix(buttonsWithText("确定")[0]!);
    await flush();

    const call = soleDelete();
    expect(call[0]).toBe(
      `http://localhost:8001/api/video/tasks/${TASK}/storyboard/frames/1`,
    );
    expect(headerOf(call)).toBe(FID[1]);
    expect(h.toastError).toHaveBeenCalledTimes(1);
    expect(h.toastError).toHaveBeenCalledWith(FRAME_GONE);
    expect(invalidate).toHaveBeenCalledWith({
      queryKey: [VideoGenHooks.STORYBOARD_KEY, TASK],
    });
  });

  it("帧缺 id（composing 期打开的旧分镜）：DELETE 不带 X-Frame-Id，按 index", async () => {
    h.storyboardData = storyboard(false);
    h.fetchMock.mockResolvedValue(jsonResponse(200, { status: "deleted" }));
    await renderStoryboard();

    await clickRadix(trashButtonInCard(0)!);
    await clickRadix(buttonsWithText("确定")[0]!);
    await flush();

    expect(headerOf(soleDelete())).toBeNull();
    expect(h.toastError).not.toHaveBeenCalled();
  });
});
