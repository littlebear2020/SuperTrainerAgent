/**
 * 帧身份复核批（2026-12-09）PR3 Task 3.1：分镜页与帧条的挂载键从「下标」改「帧 id」。
 *
 * 修前 key={frame.index}：增删 / 重排后换到该下标的那一帧复用同一个实例——本地草稿
 * （旁白编辑框里未提交的字）、裂图标记（imgFailed）都留在上面，用户看到的是另一帧的残留。
 * 修后 key={frame.id ?? frame.index}：换帧必重挂；同一帧换下标不重挂（草稿跟着帧走）。
 *
 * 仓库无 @testing-library/react：createRoot + act + happy-dom 手写 harness
 * （沿用 storyboard-insert-frame / video-gen-frame-strip-thumb-version 两份同目录用例）。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DialogProvider } from "@/components/workspace/dialog-provider";
import { FrameStrip } from "@/components/workspace/video-gen/video-gen-frame-strip";
import type * as VideoGenApiModule from "@/core/video-gen/api";
import type { StoryboardFrameData } from "@/core/video-gen/types";

const h = vi.hoisted(() => ({
  storyboardData: undefined as Record<string, unknown> | undefined,
}));

vi.mock("next/navigation", () => ({
  useParams: () => ({ taskId: "vg_1" }),
  useRouter: () => ({ back: vi.fn(), push: vi.fn(), refresh: vi.fn() }),
}));
vi.mock("sonner", () => ({
  toast: { error: vi.fn(), success: vi.fn(), info: vi.fn() },
}));
vi.mock("@/core/video-gen/hooks", () => {
  const stubMut = () => ({ mutate: vi.fn(), isPending: false });
  return {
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
    getStallWarning: () => null,
    STORYBOARD_KEY: "video-storyboard",
    VIDEO_KEY: "video-task",
  };
});
vi.mock("@/core/video-gen/usePreviewTracker", () => ({
  usePreviewTracker: () => ({
    pending: new Set<number>(),
    track: vi.fn(),
    release: vi.fn(),
  }),
}));
vi.mock("@/core/video-gen/api", async (importOriginal) => ({
  ...(await importOriginal<typeof VideoGenApiModule>()),
  // 帧条缩略图 src 按下标取（真实语义）——重排后同一 src 字符串会落到另一帧头上
  getFrameVisualUrl: (taskId: string, i: number, v?: number) =>
    `/api/video/tasks/${taskId}/frames/${i}/visual${v ? `?v=${v}` : ""}`,
}));
vi.mock("@/components/workspace/video-gen/audio-preview-bar", () => ({
  AudioPreviewBar: () => null,
}));
// 分组路径：真实 SceneGroupCard 只负责折叠与进度，这里只复刻「按 frame_indices 渲染帧卡」。
vi.mock("@/components/workspace/video-gen/scene-group-card", () => ({
  SceneGroupCard: (props: {
    group: { frame_indices: number[] };
    frames: { index: number }[];
    renderFrameCard: (f: { index: number }) => React.ReactNode;
  }) => (
    <div data-testid="scene-group">
      {props.frames
        .filter((f) => props.group.frame_indices.includes(f.index))
        .map((f) => props.renderFrameCard(f))}
    </div>
  ),
}));
vi.mock("@/components/workspace/video-gen/scene-group-progress", () => ({
  SceneGroupProgress: () => null,
}));
vi.mock("@/components/workspace/video-gen/visual-source-switcher", () => ({
  VisualSourceSwitcher: () => null,
}));

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const FRAME_A = {
  index: 0,
  id: "a1",
  narration: "甲帧旁白",
  duration: 5,
  visual_url: null,
};
const FRAME_B = {
  index: 1,
  id: "b2",
  narration: "乙帧旁白",
  duration: 5,
  visual_url: null,
};
/** 重排后：乙帧换到下标 0、甲帧换到下标 1（帧 id 不变）。 */
const swappedFrames = [
  { ...FRAME_B, index: 0 },
  { ...FRAME_A, index: 1 },
];
const DRAFT = "未保存的草稿";

describe("分镜页帧卡按帧 id 挂载（PR3 Task 3.1）", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    h.storyboardData = undefined;
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
    document.body.innerHTML = "";
  });

  async function renderStoryboard() {
    const { VideoGenStoryboard } =
      await import("@/components/workspace/video-gen/video-gen-storyboard");
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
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

  function card(index: number): HTMLElement {
    const el = container.querySelector<HTMLElement>(`#frame-card-${index}`);
    expect(el, `找不到第 ${index + 1} 镜的帧卡`).toBeTruthy();
    return el!;
  }

  /** 帧卡里「旁白」标题旁的铅笔（进入编辑态）。 */
  function narrationPencil(el: HTMLElement): HTMLButtonElement {
    const label = Array.from(el.querySelectorAll("span")).find(
      (s) => s.textContent === "旁白",
    );
    const btn = label?.parentElement?.querySelector("button");
    expect(btn, "找不到旁白编辑铅笔").toBeTruthy();
    return btn!;
  }

  async function typeDraft(ta: HTMLTextAreaElement, value: string) {
    // 原生 setter 写值（绕过 React 的 _valueTracker）再派 input → 触发 onChange
    await act(async () => {
      Object.getOwnPropertyDescriptor(
        HTMLTextAreaElement.prototype,
        "value",
      )?.set?.call(ta, value);
      ta.dispatchEvent(new Event("input", { bubbles: true }));
    });
  }

  /** 在甲帧（下标 0）打开旁白编辑器并留下未提交草稿。 */
  async function openDraftOnFrameA() {
    await act(async () => {
      narrationPencil(card(0)).click();
    });
    const ta = card(0).querySelector("textarea")!;
    expect(ta.value).toBe("甲帧旁白");
    await typeDraft(ta, DRAFT);
    expect(ta.value).toBe(DRAFT);
  }

  function assertDraftStaysWithFrameA() {
    // 下标 0 现在是乙帧：不得带着甲帧的草稿（修前 key=index → 复用实例 → 草稿留在下标 0）
    expect(
      card(0).querySelector("textarea"),
      "换到下标 0 的乙帧带着甲帧的未提交草稿",
    ).toBeNull();
    expect(card(0).textContent).toContain("乙帧旁白");
    // 草稿跟着甲帧走（下标 1），没有丢
    expect(card(1).querySelector("textarea")?.value).toBe(DRAFT);
  }

  it("平铺渲染：重排后换到下标 0 的帧不带走上一个帧的旁白草稿", async () => {
    h.storyboardData = {
      status: "draft",
      config: {},
      frames: [FRAME_A, FRAME_B],
    };
    await renderStoryboard();
    await openDraftOnFrameA();

    h.storyboardData = {
      status: "draft",
      config: {},
      frames: swappedFrames,
    };
    await renderStoryboard();

    assertDraftStaysWithFrameA();
  });

  it("分组渲染：重排后换到下标 0 的帧不带走上一个帧的旁白草稿", async () => {
    const sceneGroups = [{ index: 0, title: "第一段", frame_indices: [0, 1] }];
    h.storyboardData = {
      status: "draft",
      config: {},
      scene_groups: sceneGroups,
      frames: [FRAME_A, FRAME_B],
    };
    await renderStoryboard();
    expect(
      container.querySelectorAll('[data-testid="scene-group"]').length,
    ).toBe(1);
    await openDraftOnFrameA();

    h.storyboardData = {
      status: "draft",
      config: {},
      scene_groups: sceneGroups,
      frames: swappedFrames,
    };
    await renderStoryboard();

    assertDraftStaysWithFrameA();
  });
});

describe("帧条缩略图按帧 id 挂载（PR3 Task 3.1）", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    // 选帧滚动 effect 调 container.scrollTo（happy-dom 无实现）——与本用例无关，桩掉
    Element.prototype.scrollTo = vi.fn();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
    document.body.innerHTML = "";
  });

  /** 本地素材帧：缩略图 src 按下标取（getFrameVisualUrl），重排后同一 src 字符串落到另一帧。 */
  function stripFrame(index: number, id: string): StoryboardFrameData {
    return {
      index,
      id,
      narration: `n${id}`,
      image_prompt: `p${id}`,
      duration: 3,
      visual_url: null,
      visual_type: "image",
      local_visual_path: `visuals/img_${id}.png`,
    } as StoryboardFrameData;
  }

  async function renderStrip(frames: StoryboardFrameData[]) {
    await act(async () => {
      root.render(
        <FrameStrip
          frames={frames}
          taskId="vg_1"
          defaultThumbVersion={1000}
          taskType="ai_image"
        />,
      );
    });
  }

  function failurePlaceholders(): Element[] {
    return Array.from(
      container.querySelectorAll(
        '[title="预览已过期或文件缺失--重新生成可恢复"]',
      ),
    );
  }

  it("甲帧裂图后重排：裂图标记不留在换到该下标的乙帧上", async () => {
    await renderStrip([stripFrame(0, "a1"), stripFrame(1, "b2")]);

    const imgA = container.querySelector<HTMLImageElement>('img[alt="帧 1"]')!;
    expect(imgA.getAttribute("src")).toBe(
      "/api/video/tasks/vg_1/frames/0/visual?v=1000",
    );
    await act(async () => {
      imgA.dispatchEvent(new Event("error"));
    });
    expect(failurePlaceholders().length).toBe(1);

    // 重排：乙帧换到下标 0、甲帧换到下标 1
    await renderStrip([stripFrame(0, "b2"), stripFrame(1, "a1")]);

    // 修前 key=index：下标 0 的实例被复用、src 字符串没变 → 乙帧顶着甲帧的裂图标记
    expect(
      failurePlaceholders().length,
      "换到下标 0 的乙帧顶着甲帧的裂图标记",
    ).toBe(0);
    expect(
      container.querySelector('img[alt="帧 1"]')?.getAttribute("src"),
    ).toBe("/api/video/tasks/vg_1/frames/0/visual?v=1000");
    expect(
      container.querySelector('img[alt="帧 2"]')?.getAttribute("src"),
    ).toBe("/api/video/tasks/vg_1/frames/1/visual?v=1000");
  });

  it("同一帧换下标（src 变化）不复用别人的裂图标记，且自身标记按 src 变化复位", async () => {
    await renderStrip([stripFrame(0, "a1"), stripFrame(1, "b2")]);
    const imgB = container.querySelector<HTMLImageElement>('img[alt="帧 2"]')!;
    await act(async () => {
      imgB.dispatchEvent(new Event("error"));
    });
    expect(failurePlaceholders().length).toBe(1);

    // 只把乙帧挪到下标 0：甲帧（下标 1）从未裂图
    await renderStrip([stripFrame(0, "b2"), stripFrame(1, "a1")]);
    expect(failurePlaceholders().length).toBe(0);
  });
});
