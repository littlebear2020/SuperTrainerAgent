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
  FrameOpsPanel: () => null,
}));
vi.mock("@/components/workspace/video-gen/video-gen-frame-strip", () => ({
  FrameStrip: () => null,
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

  it("轮次在两次轮询间走完（从未以 running 出现、起始未知）：保守按未更新画面，不冒「画面已更新」", async () => {
    h.storyboard.data = storyboardWith({
      regen_state: "done",
      regen_state_at: "2026-11-30T09:01:00Z",
      visual_committed: true,
    });
    await renderDetail();
    expect(toast.success).not.toHaveBeenCalled();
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
});
