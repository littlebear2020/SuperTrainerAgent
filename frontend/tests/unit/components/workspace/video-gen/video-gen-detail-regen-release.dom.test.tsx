/**
 * PR3 跟进（2026-11-30，Trae 审查发现 1）：详情页「本轮是否提交了画面」的判据。
 *
 * visual_committed 跨轮次残留（audio_only 不重置、done 不清），首见 running / already_running
 * 这类模式未知的轮次，只有「起始不为 true → 终态为 true」才算本轮提交了画面；起始已为 true 的
 * 轮次（他处重生配音、刷新后首见）done 时不得误报「画面已更新」。
 * 修前：regenCommittedStartRef 在释放 effect 里先 delete 再 get → 恒 undefined → 守卫失效。
 *
 * 仓库无 @testing-library/react：沿用 detail-draft-audio-polling 的 createRoot + act 手写 harness；
 * usePreviewTracker 用真实实现（释放 effect 依赖它的 pending 集合）。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const h = vi.hoisted(() => ({
  /** FrameOpsPanel 桩收到的 props（详情页把 trackRegen / trackRegenAccepted 传给它） */
  panelProps: undefined as Record<string, unknown> | undefined,
  stripProps: undefined as Record<string, unknown> | undefined,
  storyboard: { data: undefined as Record<string, unknown> | undefined },
  taskQuery: {
    data: undefined as Record<string, unknown> | undefined,
    isLoading: false,
    isError: false,
  },
}));

vi.mock("next/navigation", () => ({
  useParams: () => ({ taskId: "vg_1" }),
  useRouter: () => ({ back: vi.fn(), push: vi.fn(), refresh: vi.fn() }),
}));

vi.mock("sonner", () => ({
  toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn(), info: vi.fn() },
}));

vi.mock("@/core/video-gen/hooks", () => ({
  useVideoTask: () => h.taskQuery,
  useStoryboardWithAudioPolling: () => ({ data: h.storyboard.data }),
  useCourseProject: () => ({ data: undefined }),
  useRedoVimaxShot: () => ({ mutate: vi.fn(), isPending: false }),
  useRegenerateAllAudio: () => ({ mutate: vi.fn(), isPending: false }),
  useRecomposeTask: () => ({ mutate: vi.fn(), isPending: false }),
  useReRenderTask: () => ({ mutate: vi.fn(), isPending: false }),
  useRenderFromDraft: () => ({ mutate: vi.fn(), isPending: false }),
  useReorderFrames: () => ({ mutate: vi.fn(), isPending: false }),
  useTaskEvents: () => ({ previewFrames: new Map() }),
  useSubtitle: () => ({ data: undefined, isLoading: false }),
  useUpdateSubtitle: () => ({ mutate: vi.fn(), isPending: false }),
  useUpdateStoryboardConfig: () => ({ mutate: vi.fn(), isPending: false }),
  useVideoVoices: () => ({ data: [] }),
  useBGMList: () => ({ data: undefined }),
  getStallWarning: () => null,
  STORYBOARD_KEY: "video-storyboard",
  VIDEO_KEY: "video-task",
}));

vi.mock("@/components/workspace/video-gen/audio-preview-bar", () => ({
  AudioPreviewBar: () => null,
}));
vi.mock("@/components/workspace/video-gen/scene-group-progress", () => ({
  SceneGroupProgress: () => null,
}));
vi.mock("@/components/workspace/video-gen/video-gen-frame-ops-panel", () => ({
  FrameOpsPanel: (props: Record<string, unknown>) => {
    h.panelProps = props;
    return null;
  },
}));
vi.mock("@/components/workspace/video-gen/video-gen-frame-strip", () => ({
  FrameStrip: (props: Record<string, unknown>) => {
    h.stripProps = props;
    return null;
  },
}));
vi.mock("@/components/workspace/video-gen/vimax-stage-indicator", () => ({
  VimaxStageIndicator: () => null,
}));

import { VideoGenDetailPage } from "@/components/workspace/video-gen/video-gen-detail";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const readyTask = {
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
  created_at: "2026-11-29T09:00:00Z",
  updated_at: "2026-11-30T09:00:00Z",
  delivery: {
    file_name: "output.mp4",
    file_size: 1024,
    file_updated_at: "2026-11-29T09:00:00Z",
    media_kind: "video",
    exists: true,
  },
};

function storyboardWith(frame: Record<string, unknown>) {
  return {
    config: {
      video_type: "ai_image",
      voice_id: "preset:146",
      tts_speed: 1.0,
      bgm_volume: 0.15,
    },
    audio_ready: true,
    frames: [
      { index: 0, narration: "n0", image_prompt: "p0", duration: 2, ...frame },
    ],
  };
}

describe("详情页重生释放：模式未知轮次的「画面已更新」判据（Trae 发现 1）", () => {
  let container: HTMLDivElement;
  let root: Root;
  let qc: QueryClient;

  beforeEach(() => {
    vi.clearAllMocks();
    h.taskQuery.data = readyTask;
    h.storyboard.data = undefined;
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    qc = new QueryClient();
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
    document.body.innerHTML = "";
  });

  async function renderDetail() {
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <VideoGenDetailPage />
        </QueryClientProvider>,
      );
    });
  }

  it("首见 running 且起始 visual_committed=true（跨轮次残留）→ done 仍 true：提示「重新生成完成」，不冒「画面已更新」", async () => {
    h.storyboard.data = storyboardWith({
      regen_state: "running",
      regen_state_at: "2026-11-30T09:00:00Z",
      visual_committed: true,
    });
    await renderDetail();
    h.storyboard.data = storyboardWith({
      regen_state: "done",
      regen_state_at: "2026-11-30T09:01:00Z",
      visual_committed: true,
    });
    await renderDetail();
    expect(toast.success).toHaveBeenCalledWith("帧 1 重新生成完成");
    expect(toast.success).not.toHaveBeenCalledWith("帧 1 画面已更新");
  });

  it("首见 running 起始 false → done true（画面重生，刷新后首见）：提示「画面已更新」", async () => {
    h.storyboard.data = storyboardWith({
      regen_state: "running",
      regen_state_at: "2026-11-30T09:00:00Z",
      visual_committed: false,
    });
    await renderDetail();
    h.storyboard.data = storyboardWith({
      regen_state: "done",
      regen_state_at: "2026-11-30T09:01:00Z",
      visual_committed: true,
    });
    await renderDetail();
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新");
  });

  it("already_running（模式未知）且轮次在两次轮询间走完（从未以 running 出现、起始未知）：保守按未更新画面，提示「重新生成完成」", async () => {
    h.storyboard.data = storyboardWith({
      visual_committed: true, // 跨轮次残留
    });
    await renderDetail();
    // 选中帧 0（面板才渲染）→ 本页点击（onMutate → trackRegen 登记 pending）→ 202 already_running（模式未知）
    const onSelect = h.stripProps?.onSelect as
      | ((i: number) => void)
      | undefined;
    expect(typeof onSelect).toBe("function");
    await act(async () => {
      onSelect?.(0);
    });
    const onRegenStart = h.panelProps?.onRegenStart as
      | ((i: number) => void)
      | undefined;
    const onRegenAccepted = h.panelProps?.onRegenAccepted as
      | ((i: number, accepted: unknown) => void)
      | undefined;
    expect(typeof onRegenStart).toBe("function");
    await act(async () => {
      onRegenStart?.(0);
    });
    await act(async () => {
      onRegenAccepted?.(0, {
        status: "already_running",
        started_at: "2026-11-30T09:00:00Z",
      });
    });
    // 下一次轮询直接是 done + committed=true（帧从未以 running 出现）
    h.storyboard.data = storyboardWith({
      regen_state: "done",
      regen_state_at: "2026-11-30T09:01:00Z",
      visual_committed: true,
    });
    await renderDetail();
    expect(toast.success).toHaveBeenCalledWith("帧 1 重新生成完成");
    expect(toast.success).not.toHaveBeenCalledWith("帧 1 画面已更新");
  });

  it("迟到的上一轮终态（早于首见时间）不结案", async () => {
    h.storyboard.data = storyboardWith({
      regen_state: "running",
      regen_state_at: "2026-11-30T09:00:00Z",
      visual_committed: false,
    });
    await renderDetail();
    h.storyboard.data = storyboardWith({
      regen_state: "done",
      regen_state_at: "2026-11-30T08:00:00Z",
      visual_committed: true,
    });
    await renderDetail();
    expect(toast.success).not.toHaveBeenCalled();
  });

  // ── 2026-12-03 分镜画面隔离 Task 4：缩略图破缓存按目标分镜隔离 ─────────────

  function storyboardThree(frame1: Record<string, unknown>) {
    return {
      config: {
        video_type: "ai_image",
        voice_id: "preset:146",
        tts_speed: 1.0,
        bgm_volume: 0.15,
      },
      audio_ready: true,
      frames: [
        { index: 0, narration: "n0", image_prompt: "p0", duration: 2 },
        {
          index: 1,
          narration: "n1",
          image_prompt: "p1",
          duration: 2,
          ...frame1,
        },
        { index: 2, narration: "n2", image_prompt: "p2", duration: 2 },
      ],
    };
  }

  it("目标帧画面提交 done 后：stripProps.thumbVersions 只含目标键（非目标不换 ?v=）", async () => {
    h.storyboard.data = storyboardThree({
      regen_state: "running",
      regen_state_at: "2026-12-03T09:00:00Z",
      visual_committed: false,
    });
    await renderDetail();
    // 选中帧 1 → 本页点击 → 202 started（模式已知：画面重生）
    const onSelect = h.stripProps?.onSelect as
      | ((i: number) => void)
      | undefined;
    await act(async () => {
      onSelect?.(1);
    });
    await act(async () => {
      (h.panelProps?.onRegenStart as ((i: number) => void) | undefined)?.(1);
    });
    await act(async () => {
      (
        h.panelProps?.onRegenAccepted as
          | ((i: number, a: unknown) => void)
          | undefined
      )?.(1, {
        status: "started",
        mode: "visual_only",
        started_at: "2026-12-03T09:00:00Z",
      });
    });
    h.storyboard.data = storyboardThree({
      regen_state: "done",
      regen_state_at: "2026-12-03T09:01:00Z",
      visual_committed: true,
    });
    await renderDetail();
    expect(toast.success).toHaveBeenCalledWith("帧 2 画面已更新");
    expect(h.stripProps?.thumbVersions).toEqual({ 1: expect.any(Number) });
    expect(h.stripProps?.defaultThumbVersion).toEqual(expect.any(Number));
  });

  it("上传替换成功：thumbVersions 只含被替换的那一帧", async () => {
    h.storyboard.data = storyboardThree({});
    await renderDetail();
    const onSelect = h.stripProps?.onSelect as
      | ((i: number) => void)
      | undefined;
    await act(async () => {
      onSelect?.(2);
    });
    // 面板以 key={f.index} 挂载，onVisualChanged 闭包绑定的就是被选中的帧 2
    await act(async () => {
      (h.panelProps?.onVisualChanged as (() => void) | undefined)?.();
    });
    expect(h.stripProps?.thumbVersions).toEqual({ 2: expect.any(Number) });
  });
});
