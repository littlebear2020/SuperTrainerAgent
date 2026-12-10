/**
 * 帧身份复核批（2026-12-09）PR3 Task 3.1：详情页 FrameOpsPanel 按帧 id 挂载。
 *
 * 修前 key={f.index}：面板开着时帧序变了（他处重排 / 增删帧后轮询刷新），换到该下标的那一帧
 * 复用同一个面板实例——未保存的旁白 / 画面提示词草稿、视觉来源选择都留在上面，「保存修改」
 * 会把甲帧的草稿写到乙帧头上。修后 key={f.id ?? f.index}：换帧必重挂；同一帧刷新不重挂。
 *
 * 仓库无 @testing-library/react：createRoot + act + happy-dom 手写 harness
 * （沿用 detail-draft-audio-polling.dom.test.tsx；面板与帧条用真实组件，只桩 hooks 与无关子组件）。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const h = vi.hoisted(() => ({
  storyboard: undefined as Record<string, unknown> | undefined,
  task: {
    id: "vg_1",
    user_id: "u1",
    task_type: "ai_image",
    status: "ready",
    progress: 100,
    payload: {},
    result: {},
    error_message: null,
    dirty_frames: [],
    course_project_id: null,
    created_at: "2026-12-09T09:00:00Z",
    updated_at: "2026-12-09T09:00:00Z",
  },
}));

vi.mock("next/navigation", () => ({
  useParams: () => ({ taskId: "vg_1" }),
  useRouter: () => ({ back: vi.fn(), push: vi.fn(), refresh: vi.fn() }),
}));
vi.mock("sonner", () => ({
  toast: { error: vi.fn(), success: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));
vi.mock("@/core/video-gen/hooks", () => {
  const stubMut = () => ({
    mutate: vi.fn(),
    reset: vi.fn(),
    isPending: false,
    isError: false,
    data: undefined,
  });
  return {
    useVideoTask: () => ({
      data: h.task,
      isLoading: false,
      isError: false,
    }),
    useStoryboardWithAudioPolling: () => ({
      data: h.storyboard,
      isLoading: false,
    }),
    useCourseProject: () => ({ data: undefined }),
    useRedoVimaxShot: stubMut,
    useRegenerateAllAudio: stubMut,
    useRecomposeTask: stubMut,
    useReRenderTask: stubMut,
    useRenderFromDraft: stubMut,
    useReorderFrames: stubMut,
    useTaskEvents: () => ({ previewFrames: new Map() }),
    useSubtitle: () => ({ data: undefined, isLoading: false }),
    useUpdateSubtitle: stubMut,
    useUpdateStoryboardConfig: stubMut,
    useVideoVoices: () => ({ data: [] }),
    useBGMList: () => ({ data: undefined }),
    getStallWarning: () => null,
    STORYBOARD_KEY: "video-storyboard",
    VIDEO_KEY: "video-task",
    // 面板四件套（FrameOpsPanel 真实渲染）
    useRegenerateFrame: stubMut,
    useRegenVars:
      () => (frame: { index: number; id?: string | null }, mode: string) =>
        frame.id
          ? { frameIndex: frame.index, frameId: frame.id, opId: "op-1", mode }
          : null,
    useDismissFrameRegen: stubMut,
    useUpdateStoryboardFrame: stubMut,
    useUploadFrameVisual: stubMut,
  };
});
vi.mock("@/core/video-gen/usePreviewTracker", () => ({
  usePreviewTracker: () => ({
    pending: new Set<string>(),
    track: vi.fn(),
    release: vi.fn(),
  }),
}));
vi.mock("@/core/video-gen/api", async (importOriginal) => ({
  ...(await importOriginal<typeof VideoGenApiModule>()),
  getFrameVisualUrl: (taskId: string, i: number, v?: number) =>
    `/api/video/tasks/${taskId}/frames/${i}/visual${v ? `?v=${v}` : ""}`,
}));
vi.mock("@/components/workspace/video-gen/audio-preview-bar", () => ({
  AudioPreviewBar: () => null,
}));
vi.mock("@/components/workspace/video-gen/scene-group-progress", () => ({
  SceneGroupProgress: () => null,
}));
vi.mock("@/components/workspace/video-gen/vimax-stage-indicator", () => ({
  VimaxStageIndicator: () => null,
}));
// Radix Select 在 happy-dom 下驱动不了指针开合——被测的是面板的挂载键，不是切换器本身
vi.mock("@/components/workspace/video-gen/visual-source-switcher", () => ({
  VisualSourceSwitcher: () => null,
}));

import { VideoGenDetailPage } from "@/components/workspace/video-gen/video-gen-detail";
import type * as VideoGenApiModule from "@/core/video-gen/api";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const FRAME_A = {
  index: 0,
  id: "a1",
  narration: "甲帧旁白",
  image_prompt: "甲帧提示词",
  visual_source: "ai_image",
  duration: 3,
  visual_url: null,
};
const FRAME_B = {
  index: 1,
  id: "b2",
  narration: "乙帧旁白",
  image_prompt: "乙帧提示词",
  visual_source: "ai_image",
  duration: 4,
  visual_url: null,
};
const DRAFT = "未保存的草稿";

function board(frames: Record<string, unknown>[]) {
  return {
    status: "ready",
    config: { video_type: "ai_image", voice_id: "preset:146", tts_speed: 1.0 },
    audio_ready: true,
    frames,
  };
}

describe("详情页 FrameOpsPanel 按帧 id 挂载（PR3 Task 3.1）", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    h.storyboard = board([FRAME_A, FRAME_B]);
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

  async function renderDetail() {
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <VideoGenDetailPage />
        </QueryClientProvider>,
      );
    });
  }

  /** 面板里的两个文本框：[旁白, 画面提示词]。 */
  function panelTextareas(): HTMLTextAreaElement[] {
    return Array.from(container.querySelectorAll("textarea"));
  }

  async function selectFrame(index: number) {
    const thumb = container.querySelector<HTMLElement>(
      `[title^="#${index + 1}（"]`,
    );
    expect(thumb, `帧条里找不到第 ${index + 1} 镜`).toBeTruthy();
    await act(async () => {
      thumb!.click();
    });
  }

  async function typeInto(ta: HTMLTextAreaElement, value: string) {
    // 原生 setter 写值（绕过 React 的 _valueTracker）再派 input → 触发 onChange
    await act(async () => {
      Object.getOwnPropertyDescriptor(
        HTMLTextAreaElement.prototype,
        "value",
      )?.set?.call(ta, value);
      ta.dispatchEvent(new Event("input", { bubbles: true }));
    });
  }

  it("面板开着时帧序变了：换到该下标的帧不带走上一个帧的草稿", async () => {
    await renderDetail();
    await selectFrame(0);
    expect(panelTextareas().map((t) => t.value)).toEqual([
      "甲帧旁白",
      "甲帧提示词",
    ]);
    await typeInto(panelTextareas()[0]!, DRAFT);
    expect(panelTextareas()[0]!.value).toBe(DRAFT);

    // 轮询刷到重排后的分镜：乙帧换到下标 0、甲帧换到下标 1（选中下标仍是 0）
    h.storyboard = board([
      { ...FRAME_B, index: 0 },
      { ...FRAME_A, index: 1 },
    ]);
    await renderDetail();

    // 修前 key={f.index}：实例复用 → 乙帧的面板里是甲帧的草稿，「保存修改」会写错帧
    expect(
      panelTextareas().map((t) => t.value),
      "换到下标 0 的乙帧带着甲帧的未提交草稿",
    ).toEqual(["乙帧旁白", "乙帧提示词"]);
  });

  it("同一帧的轮询刷新（id 不变）不重挂面板：草稿保留", async () => {
    await renderDetail();
    await selectFrame(0);
    await typeInto(panelTextareas()[0]!, DRAFT);

    // 分镜对象换了身份（轮询每次新对象）、帧 id 不变
    h.storyboard = board([{ ...FRAME_A }, { ...FRAME_B }]);
    await renderDetail();

    expect(panelTextareas()[0]!.value).toBe(DRAFT);
  });

  /** 面板里的「上传替换」按钮。 */
  function uploadButton(): HTMLButtonElement {
    const btn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("上传替换"),
    );
    expect(btn, "面板里找不到「上传替换」").toBeTruthy();
    return btn!;
  }

  it("批量配音标志读 storyboard 实时字段（M9 详情页半）：task payload 冻结 true、storyboard false → 上传替换可点", async () => {
    // ready 任务不轮询 task 查询，批量结束后也没有任何东西再失效它 → payload 冻结在发起那一刻的值。
    h.task = { ...h.task, payload: { audio_regen_running: true } };
    h.storyboard = { ...board([FRAME_A, FRAME_B]), audio_regen_running: false };

    await renderDetail();
    await selectFrame(0);

    expect(uploadButton().disabled).toBe(false);
  });

  it("批量配音在途（storyboard true）→ 上传替换禁用，哪怕 task payload 冻结 false", async () => {
    h.task = { ...h.task, payload: { audio_regen_running: false } };
    h.storyboard = { ...board([FRAME_A, FRAME_B]), audio_regen_running: true };

    await renderDetail();
    await selectFrame(0);

    expect(uploadButton().disabled).toBe(true);
  });
});
