/**
 * 2026-12-04 预览按轮次结案与任务级入口防护计划 Task 2（D3，重生侧）：详情页重生 POST 响应丢失 → 10 秒受理确认窗。
 *
 * 修前 useRegenerateFrame.onError 对所有错误调 onSyncError：网络抖动时页面以为没开始、立即释放等待，服务端其实已在
 * 重生，结果要刷新才看到（预览已修、重生没修）。现在：非 4xx 失败不释放，提示「确认中」，10 秒内回读到 running、或
 * 终态且 regen_state_at 严格晚于点击时基线 → 已受理转入正常跟踪（已终态则直接结案）；到期无变化 → 释放并提示失败。
 * 点击基线只用于确认窗的严格大于，**不**传给 isRegenResolved（其 ≥ 会把上一轮终态当本轮）。4xx 仍立即释放。
 *
 * Harness 沿用 video-gen-detail-regen-release.dom.test.tsx（createRoot + act + 面板/分镜条 mock），差异：真实 QueryClient +
 * 真实 useStoryboardWithAudioPolling（只桩 api.getStoryboard = 服务端盘面快照、api.regenerateFrame）；FrameOpsPanel 的 mock
 * 内用**真实** useRegenerateFrame 复刻真实面板的接线（onMutate / onSyncError / onAccepted / onUnconfirmed 四路透传），
 * 真实面板的透传由源码断言钉住。时钟：假 setInterval + 假 Date（3s 轮询、5s regenClock、10s 确认窗都要时间推进）。
 */

import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { VideoGenDetailPage } from "@/components/workspace/video-gen/video-gen-detail";
import {
  getStoryboard,
  regenerateFrame,
  VideoApiError,
} from "@/core/video-gen/api";
import type * as VideoGenApi from "@/core/video-gen/api";
import type * as VideoGenHooks from "@/core/video-gen/hooks";

type RegenArgs = {
  frameIndex: number;
  mode: "all" | "audio_only" | "visual_only";
};

const h = vi.hoisted(() => ({
  qc: undefined as QueryClient | undefined,
  /** 服务端盘面（真值）：getStoryboard 每次调用返回它的深拷贝。 */
  board: undefined as unknown,
  panelProps: undefined as Record<string, unknown> | undefined,
  stripProps: undefined as Record<string, unknown> | undefined,
  regenMutate: undefined as ((args: RegenArgs) => void) | undefined,
  taskQuery: {
    data: undefined as Record<string, unknown> | undefined,
    isLoading: false,
    isError: false,
  },
}));

const START = Date.parse("2026-12-04T06:00:00Z");
const T_OLD = "2026-12-04T05:00:00.000000+00:00";
const T_RUN = "2026-12-04T05:10:00.000000+00:00";
const T_END = "2026-12-04T05:10:30.123456+00:00";
const CONFIRMING_TEXT = "网络异常，正在确认是否已受理…";
const UNDELIVERED_TEXT = "帧 1 重新生成请求未送达，请重试";

vi.mock("next/navigation", () => ({
  useParams: () => ({ taskId: "vg_1" }),
  useRouter: () => ({ back: vi.fn(), push: vi.fn(), refresh: vi.fn() }),
}));

vi.mock("sonner", () => ({
  toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn(), info: vi.fn() },
}));

vi.mock("@/core/config", () => ({
  getBackendBaseURL: () => "http://localhost:8001",
}));

vi.mock("@/core/api/fetcher", () => ({ fetch: vi.fn() }));

vi.mock("@/core/video-gen/api", async (importOriginal) => {
  const actual = await importOriginal<typeof VideoGenApi>();
  return {
    ...actual,
    getStoryboard: vi.fn(async () => structuredClone(h.board)),
    regenerateFrame: vi.fn(),
  };
});

const stubMut = () => ({ mutate: vi.fn(), isPending: false });

// useStoryboardWithAudioPolling / useRegenerateFrame 保留真实现；其余与 detail-regen-release 同款桩
vi.mock("@/core/video-gen/hooks", async (importOriginal) => {
  const actual = await importOriginal<typeof VideoGenHooks>();
  return {
    ...actual,
    useVideoTask: () => h.taskQuery,
    useCourseProject: () => ({ data: undefined }),
    useRedoVimaxShot: () => stubMut(),
    useRegenerateAllAudio: () => stubMut(),
    useRecomposeTask: () => stubMut(),
    useReRenderTask: () => stubMut(),
    useRenderFromDraft: () => stubMut(),
    useReorderFrames: () => stubMut(),
    useTaskEvents: () => ({ previewFrames: new Map() }),
    useSubtitle: () => ({ data: undefined, isLoading: false }),
    useUpdateSubtitle: () => stubMut(),
    useUpdateStoryboardConfig: () => stubMut(),
    useVideoVoices: () => ({ data: [] }),
    useBGMList: () => ({ data: undefined }),
    getStallWarning: () => null,
  };
});

vi.mock("@/components/workspace/video-gen/audio-preview-bar", () => ({
  AudioPreviewBar: () => null,
}));
vi.mock("@/components/workspace/video-gen/scene-group-progress", () => ({
  SceneGroupProgress: () => null,
}));
// 面板 mock：记录父组件传入的 props，并用真实 useRegenerateFrame 复刻真实面板的四路接线
vi.mock(
  "@/components/workspace/video-gen/video-gen-frame-ops-panel",
  async () => {
    const { useRegenerateFrame } = await import("@/core/video-gen/hooks");
    const cast = <T,>(v: unknown): T => v as T;
    return {
      FrameOpsPanel: (props: Record<string, unknown>) => {
        h.panelProps = props;
        const mut = useRegenerateFrame(cast<string>(props.taskId), {
          onMutate: (i) =>
            cast<((i: number) => void) | undefined>(props.onRegenStart)?.(i),
          onSyncError: (i) =>
            cast<((i: number) => void) | undefined>(props.onRegenSyncError)?.(
              i,
            ),
          onAccepted: (i, a) =>
            cast<((i: number, a: unknown) => void) | undefined>(
              props.onRegenAccepted,
            )?.(i, a),
          onUnconfirmed: (i) =>
            cast<((i: number) => void) | undefined>(props.onRegenUnconfirmed)?.(
              i,
            ),
        });
        h.regenMutate = (args) => mut.mutate(args);
        return null;
      },
    };
  },
);
vi.mock("@/components/workspace/video-gen/video-gen-frame-strip", () => ({
  FrameStrip: (props: Record<string, unknown>) => {
    h.stripProps = props;
    return null;
  },
}));
vi.mock("@/components/workspace/video-gen/vimax-stage-indicator", () => ({
  VimaxStageIndicator: () => null,
}));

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
  created_at: "2026-12-04T05:00:00Z",
  updated_at: "2026-12-04T05:00:00Z",
  delivery: {
    file_name: "output.mp4",
    file_size: 1024,
    file_updated_at: "2026-12-04T05:00:00Z",
    media_kind: "video",
    exists: true,
  },
};

type FrameState = Record<string, unknown>;

function storyboardWith(frame: FrameState = {}) {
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

/** 改服务端盘面（下一次轮询才可见）。 */
function setServerFrame(patch: FrameState) {
  h.board = storyboardWith({
    ...(h.board as { frames: FrameState[] }).frames[0],
    ...patch,
  });
}

describe("详情页重生：POST 响应丢失的受理确认窗（2026-12-04 Task 2 D3）", () => {
  let container: HTMLDivElement;
  let root: Root;
  let qc: QueryClient;

  beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers({
      toFake: ["setInterval", "clearInterval", "Date"],
      now: START,
    });
    h.taskQuery.data = readyTask;
    h.board = storyboardWith({
      visual_url: "http://x/old.png",
      regen_state: "done",
      regen_state_at: T_OLD,
      visual_committed: true,
    });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    qc = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    h.qc = qc;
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

  async function renderDetailAndSelectFrame0() {
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <VideoGenDetailPage />
        </QueryClientProvider>,
      );
    });
    await flush();
    const onSelect = h.stripProps?.onSelect as
      | ((i: number) => void)
      | undefined;
    expect(typeof onSelect).toBe("function");
    await act(async () => {
      onSelect?.(0);
    });
    await flush();
    expect(h.panelProps, "选中帧后面板渲染").toBeTruthy();
  }

  async function clickRegen() {
    expect(
      h.regenMutate,
      "面板 mock 须暴露真实 useRegenerateFrame.mutate",
    ).toBeTruthy();
    await act(async () => {
      h.regenMutate?.({ frameIndex: 0, mode: "all" });
    });
    await flush();
  }

  function regenPending(): boolean {
    return h.panelProps?.regenPending === true;
  }

  it("⑧a 网络失败后第一次轮询返回上一轮 done → 不结案；随后 running → 读到本轮终态才结案并提示", async () => {
    await renderDetailAndSelectFrame0();
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );

    await clickRegen();

    expect(toast.error).toHaveBeenCalledWith(CONFIRMING_TEXT);
    expect(toast.error).not.toHaveBeenCalledWith(
      "重新生成失败：Failed to fetch",
    );
    expect(regenPending()).toBe(true); // 不释放：回读到的上一轮 done 不得当本轮结案
    expect(toast.success).not.toHaveBeenCalled();
    expect(getStoryboard).toHaveBeenCalled();

    setServerFrame({
      regen_state: "running",
      regen_state_at: T_RUN,
      visual_committed: false,
    }); // 服务端其实已受理
    await advance(3000);
    expect(regenPending()).toBe(true); // 转为正常跟踪
    expect(toast.success).not.toHaveBeenCalled();

    setServerFrame({
      regen_state: "done",
      regen_state_at: T_END,
      visual_committed: true,
    });
    await advance(3000);
    expect(regenPending()).toBe(false);
    expect(toast.success).toHaveBeenCalledTimes(1);
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新");
  });

  it("⑧b 到期无变化 → 释放并提示失败，无成功 toast", async () => {
    await renderDetailAndSelectFrame0();
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );

    await clickRegen();
    await advance(5000); // 时钟第一拍：未到期
    expect(regenPending()).toBe(true);
    expect(toast.error).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);

    await advance(5000); // 到期
    expect(regenPending()).toBe(false);
    expect(toast.error).toHaveBeenCalledWith(UNDELIVERED_TEXT);
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("⑧c 4xx 仍直接立即释放（不会有 storyboard 变化到来）", async () => {
    await renderDetailAndSelectFrame0();
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new VideoApiError("该镜没有未解决的重生失败，无需放弃", 409),
    );

    await clickRegen();

    expect(regenPending()).toBe(false);
    expect(toast.error).toHaveBeenCalledWith(
      "重新生成失败：该镜没有未解决的重生失败，无需放弃",
    );
    expect(toast.error).not.toHaveBeenCalledWith(CONFIRMING_TEXT);
  });

  it("⑧d 确认窗首个回读已是本轮 done（快速轮次）→ 仍按「画面已更新」结案，不丢缩略图刷新", async () => {
    // 点击前该帧是上一轮完成态（visual_committed=false 的旧画面不算本轮提交）；POST 响应丢失后
    // 服务端在本轮已跑完，第一次回读直接是晚于基线的 done——不能拿终态里的 visual_committed=true
    // 当「本轮起点」（那会让 false→true 翻转永远判不出来：只提示「重新生成完成」且不破缩略图缓存）。
    h.board = storyboardWith({
      visual_url: "http://x/old.png",
      regen_state: "done",
      regen_state_at: T_OLD,
      visual_committed: false,
    });
    await renderDetailAndSelectFrame0();
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );

    await clickRegen();
    expect(regenPending()).toBe(true);

    setServerFrame({
      regen_state: "done",
      regen_state_at: T_END,
      visual_committed: true,
    });
    await advance(3000);

    expect(regenPending()).toBe(false);
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新");
    expect(toast.success).not.toHaveBeenCalledWith("帧 1 重新生成完成");
  });

  it("接线：真实面板把 onRegenUnconfirmed 透传给 useRegenerateFrame，详情页把确认窗回调传给面板", () => {
    const panelSrc = readFileSync(
      resolve(
        process.cwd(),
        "src/components/workspace/video-gen/video-gen-frame-ops-panel.tsx",
      ),
      "utf8",
    );
    // 只有父组件传了 onRegenUnconfirmed 才把 onUnconfirmed 交给 hook（hook 以它是否存在区分「交确认窗」与「维持旧行为」）
    expect(panelSrc).toMatch(/onUnconfirmed:\s*onRegenUnconfirmed &&/);
    const detailSrc = readFileSync(
      resolve(
        process.cwd(),
        "src/components/workspace/video-gen/video-gen-detail.tsx",
      ),
      "utf8",
    );
    expect(detailSrc).toContain("onRegenUnconfirmed=");
  });
});
