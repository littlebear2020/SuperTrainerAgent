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
 * 真实面板的透传与「详情页 → 面板 → hook」的接线由行为断言钉住（面板自身的契约另见 video-gen-frame-ops-panel-contract.dom.test.tsx）。时钟：假 setInterval + 假 Date（3s 轮询、5s regenClock、10s 确认窗都要时间推进）。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { VideoGenDetailPage } from "@/components/workspace/video-gen/video-gen-detail";
import type * as FrameOpsPanelModule from "@/components/workspace/video-gen/video-gen-frame-ops-panel";
import type { FrameOpsPanelProps } from "@/components/workspace/video-gen/video-gen-frame-ops-panel";
import {
  getStoryboard,
  regenerateFrame,
  VideoApiError,
} from "@/core/video-gen/api";
import type * as VideoGenApi from "@/core/video-gen/api";
import { STORYBOARD_KEY } from "@/core/video-gen/hooks";
import type * as VideoGenHooks from "@/core/video-gen/hooks";
import type { StoryboardData } from "@/core/video-gen/types";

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
  /** 为真时面板 mock 改渲染真实面板（行为级接线用例用）；每条用例结束前复位。 */
  realPanel: false,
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
const T_RUN2 = "2026-12-04T05:20:00.000000+00:00";
const T_END2 = "2026-12-04T05:20:30.123456+00:00";
const CONFIRMING_TEXT = "网络异常，正在确认是否已受理…";
const UNDELIVERED_TEXT = "帧 1 重新生成请求未送达，请重试";
const TIMEOUT_HINT_TEXT = "帧 1 等待超时，可重试";
const CONFLICT_409 = "该镜正在生成预览图，请等待完成后再重新生成画面";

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
// 面板 mock：记录父组件传入的 props，并用真实 useRegenerateFrame 复刻真实面板的四路接线。
// h.realPanel 为真时改渲染真实面板——行为级接线用例用它验证「详情页 → 面板 → hook」整条链。
vi.mock(
  "@/components/workspace/video-gen/video-gen-frame-ops-panel",
  async (importOriginal) => {
    const actual = await importOriginal<typeof FrameOpsPanelModule>();
    const { useRegenerateFrame } = await import("@/core/video-gen/hooks");
    const { createElement } = await import("react");
    const cast = <T,>(v: unknown): T => v as T;
    return {
      FrameOpsPanel: (props: FrameOpsPanelProps) => {
        // 与真实面板同形：父组件回调原样交给 hook（返回值 false = 父组件已不再跟踪，由 hook 读取后跳过 toast）。
        // hook 无条件调用（hooks 顺序）；h.realPanel 为真时这个实例不会被触发，渲染的是真实面板自带的实例
        const mut = useRegenerateFrame(props.taskId, {
          onMutate: props.onRegenStart,
          onSyncError: props.onRegenSyncError,
          onAccepted: props.onRegenAccepted,
          onUnconfirmed: props.onRegenUnconfirmed,
        });
        if (h.realPanel) {
          return createElement(actual.FrameOpsPanel, props);
        }
        h.panelProps = cast<Record<string, unknown>>(props);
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
    // clearAllMocks 不复位实现：上一条用例用 mockImplementation 挂起的回读、或没消费完的 Once 值会漏到下一条
    // （用例因变异提前失败时尤其明显——挂起的回读让后面所有用例连锁假红）
    vi.mocked(getStoryboard).mockReset();
    vi.mocked(getStoryboard).mockImplementation(
      async () => structuredClone(h.board) as StoryboardData,
    );
    vi.mocked(regenerateFrame).mockReset();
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

  // ── 2026-12-07 加固批 Task B：受理闸门自点击生效（重生侧，与预览同一套规则） ───────────

  type Accepted = Awaited<ReturnType<typeof regenerateFrame>>;

  /** 手动可控的 POST：模拟「点击 → 202」在途窗口。 */
  function deferredPost() {
    let resolve!: (v: Accepted) => void;
    let reject!: (e: unknown) => void;
    const promise = new Promise<Accepted>((res, rej) => {
      resolve = res;
      reject = rej;
    });
    return { promise, resolve, reject };
  }

  function thumbVersionKeys(): string[] {
    return Object.keys(
      (h.stripProps?.thumbVersions ?? {}) as Record<string, unknown>,
    );
  }

  it("B②a' 重生 POST 很慢（远超 10 秒）但最终 202：全程不结案、不弹未送达 / 成功，最终按本轮正常结案一次", async () => {
    await renderDetailAndSelectFrame0();
    const post = deferredPost();
    vi.mocked(regenerateFrame).mockReturnValueOnce(post.promise);

    await clickRegen();
    await advance(18_000); // POST 仍在途，期间多次回读到上一轮 done（T_OLD）

    expect(regenPending()).toBe(true);
    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalledWith(UNDELIVERED_TEXT); // 确认期限不得自点击起算
    expect(toast.info).not.toHaveBeenCalled(); // 202 未到，不弹「已受理」

    await act(async () => {
      post.resolve({ status: "started", mode: "all", started_at: T_RUN });
    });
    await flush();
    setServerFrame({
      regen_state: "running",
      regen_state_at: T_RUN,
      visual_committed: false,
    });
    await advance(3000);
    expect(regenPending()).toBe(true);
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
    expect(toast.error).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);
  });

  it("B③' 批量配音在途（该帧已登记、尚未开始，帧上仍是上一轮 done）：点重生 → 202 already_running + started_at=null → 不得按旧终态结案", async () => {
    // 批量配音入口一次性登记全部目标帧，running 由后台逐帧写：没轮到的帧仍带上一轮终态。
    // 此时该帧的 already_running 读不到 running 时间戳（started_at=null）。
    h.taskQuery.data = { ...readyTask, payload: { audio_regen_running: true } };
    await renderDetailAndSelectFrame0();
    vi.mocked(regenerateFrame).mockResolvedValueOnce({
      status: "already_running",
      started_at: null,
    });

    await clickRegen(); // onSuccess 后立即回读：仍是上一轮 done（T_OLD）

    expect(getStoryboard).toHaveBeenCalled();
    expect(regenPending()).toBe(true); // 修前：写 undefined 锚点 → 旧终态即结案
    expect(toast.success).not.toHaveBeenCalled();

    setServerFrame({
      regen_state: "running",
      regen_state_at: T_RUN,
      visual_committed: false,
    }); // 批量轮到这一帧
    await advance(3000);
    expect(regenPending()).toBe(true); // 转正常跟踪

    setServerFrame({
      regen_state: "done",
      regen_state_at: T_END,
      visual_committed: true,
    });
    await advance(3000);
    expect(regenPending()).toBe(false);
    expect(toast.success).toHaveBeenCalledTimes(1);
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新");
    expect(thumbVersionKeys()).toEqual(["0"]); // 画面提交 → 破缩略图缓存
  });

  it("B⑦a 残留锚点不得让下一次点击结在上一轮终态上：超时释放 → 再点撞同步 409 释放 → 上一轮终态落地 → 第三次点击（POST 在途）不结案", async () => {
    // 批量配音在途：关闭「首见 running」自动跟踪——否则它会在释放后把帧重新登记，顺带清掉残留锚点，
    // 构造不出「帧已不在跟踪但锚点还在」的状态。
    h.taskQuery.data = { ...readyTask, payload: { audio_regen_running: true } };
    await renderDetailAndSelectFrame0();

    // 第一轮：202 → 本地 5 分钟超时释放（修前超时路径不清锚点）
    vi.mocked(regenerateFrame).mockResolvedValueOnce({
      status: "started",
      mode: "all",
      started_at: T_RUN,
    });
    setServerFrame({
      regen_state: "running",
      regen_state_at: T_RUN,
      visual_committed: false,
    });
    await clickRegen();
    await advance(310_000); // 越过本地 5 分钟上限（判定为严格大于）
    expect(toast.warning).toHaveBeenCalledWith(TIMEOUT_HINT_TEXT);
    expect(regenPending()).toBe(false);

    // 第二次点击撞上同步 409（如同镜预览在途）：立即释放。修前 4xx 释放路径不清锚点，
    // 且这次点击清掉了 timedOut 跟踪——此后上一轮终态无人消费。
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new VideoApiError(CONFLICT_409, 409),
    );
    await clickRegen();
    expect(regenPending()).toBe(false);

    // 上一轮随后在服务端完成：帧已不在跟踪，终态落地无人结案（修前锚点仍指向第一轮的 running）
    setServerFrame({
      regen_state: "done",
      regen_state_at: T_END,
      visual_committed: true,
    });
    await advance(3000);
    expect(toast.success).not.toHaveBeenCalled();

    // 第三次点击：POST 在途，轮询先返回上一轮 done
    const post = deferredPost();
    vi.mocked(regenerateFrame).mockReturnValueOnce(post.promise);
    await clickRegen();
    await advance(3000);
    expect(regenPending()).toBe(true); // 修前：残留锚点（T_RUN）≤ 上一轮 done（T_END）→ 直接结案
    expect(toast.success).not.toHaveBeenCalled();
    expect(thumbVersionKeys()).toEqual([]);

    // 202 到达 → 读到本轮终态才结案，并刷新缩略图
    await act(async () => {
      post.resolve({ status: "started", mode: "all", started_at: T_RUN2 });
    });
    await flush();
    setServerFrame({
      regen_state: "running",
      regen_state_at: T_RUN2,
      visual_committed: false,
    });
    await advance(3000);
    expect(regenPending()).toBe(true);

    setServerFrame({
      regen_state: "done",
      regen_state_at: T_END2,
      visual_committed: true,
    });
    await advance(3000);
    expect(regenPending()).toBe(false);
    expect(toast.success).toHaveBeenCalledTimes(1);
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新");
    expect(thumbVersionKeys()).toEqual(["0"]);
  });

  it("B⑦b 上一轮（配音）本地超时释放后残留的 committed 起点，不得让下一轮画面重生漏判「画面已更新」", async () => {
    // 帧上的 visual_committed=true 是更早的画面重生留下的；上一轮是 audio_only（running 期间该值原样保留）
    await renderDetailAndSelectFrame0();
    vi.mocked(regenerateFrame).mockResolvedValueOnce({
      status: "started",
      mode: "audio_only",
      started_at: T_RUN,
    });
    setServerFrame({
      regen_state: "running",
      regen_state_at: T_RUN,
      visual_committed: true,
    });
    await clickRegen();
    await advance(3000); // 首见 running：committed 起点 = true
    await advance(310_000); // 本地 5 分钟超时释放（修前 committed 起点残留）
    expect(toast.warning).toHaveBeenCalledWith(TIMEOUT_HINT_TEXT);

    // 他处对该帧发起画面重生（running、committed=false）：本地仍在 timedOut 跟踪，不重记起点
    setServerFrame({
      regen_state: "running",
      regen_state_at: T_RUN2,
      visual_committed: false,
    });
    await advance(3000);

    // 本页点重生加入这一轮：already_running（模式未知）+ started_at
    vi.mocked(regenerateFrame).mockResolvedValueOnce({
      status: "already_running",
      started_at: T_RUN2,
    });
    await clickRegen();
    expect(regenPending()).toBe(true);

    setServerFrame({
      regen_state: "done",
      regen_state_at: T_END2,
      visual_committed: true,
    });
    await advance(3000);
    expect(regenPending()).toBe(false);
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新"); // 修前：残留起点 true → 判「未更新画面」
    expect(toast.success).not.toHaveBeenCalledWith("帧 1 重新生成完成");
    expect(thumbVersionKeys()).toEqual(["0"]);
  });

  it.each([
    ["202 已受理", "resolve"],
    ["同步 4xx", "reject-4xx"],
    ["网络失败", "reject-network"],
  ] as const)(
    "B·契约 父组件已不再跟踪该帧时 hook 跳过该次 toast：帧在 POST 在途期间被删 → 迟到的「%s」不弹任何提示",
    async (_label, outcome) => {
      await renderDetailAndSelectFrame0();
      const post = deferredPost();
      vi.mocked(regenerateFrame).mockReturnValueOnce(post.promise);

      await clickRegen();
      expect(regenPending()).toBe(true);

      h.board = { ...storyboardWith(), frames: [] }; // 目标帧被删：index 消失 → 整体遗忘（静默）
      await advance(3000);
      // 帧列表为空后面板不再渲染（h.panelProps 停在旧值），改用「轮询已停」判断已遗忘
      const settledCalls = vi.mocked(getStoryboard).mock.calls.length;
      await advance(6000);
      expect(vi.mocked(getStoryboard).mock.calls.length).toBe(settledCalls);

      await act(async () => {
        if (outcome === "resolve") {
          post.resolve({ status: "started", mode: "all", started_at: T_RUN });
        } else if (outcome === "reject-4xx") {
          post.reject(new VideoApiError(CONFLICT_409, 409));
        } else {
          post.reject(new TypeError("Failed to fetch"));
        }
      });
      await flush();
      expect(toast.info).not.toHaveBeenCalled(); // 父组件返回 false → hook 不弹「已受理」
      expect(toast.error).not.toHaveBeenCalled(); // …也不弹「重新生成失败」/「正在确认」
      expect(toast.success).not.toHaveBeenCalled();
    },
  );

  it("B⑥a' 期限到期那刻恰有回读在途 → 不判未送达、顺延（拖过 30 秒硬上限仍顺延）；该次回读成功落地后才判定", async () => {
    await renderDetailAndSelectFrame0();
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );
    // 失败之后发起的回读都挂在同一个 promise 上，直到用例放行
    let releaseRead!: (value: unknown) => void;
    const hanging = new Promise<unknown>((res) => {
      releaseRead = res;
    });
    const stale = structuredClone(h.board);
    vi.mocked(getStoryboard).mockImplementation(
      () => hanging as Promise<StoryboardData>,
    );

    await clickRegen();
    expect(toast.error).toHaveBeenCalledWith(CONFIRMING_TEXT);
    await advance(10_000); // 到期：起算后没有任何成功回读，且有一次回读在途

    expect(regenPending()).toBe(true); // 修前：只看到期就判「未送达」
    expect(toast.error).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);

    await advance(25_000); // 距起算 35 秒、回读仍在途：30 秒硬上限只对「无在途回读」生效，继续顺延
    expect(regenPending()).toBe(true);
    expect(toast.error).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);

    await act(async () => {
      releaseRead(stale); // 在途的那次回读成功落地：仍是上一轮 done
    });
    await flush();
    expect(regenPending()).toBe(false);
    expect(toast.error).toHaveBeenCalledWith(UNDELIVERED_TEXT);
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("B⑥c' 起算时那次回读失败、随后网络恢复：普通轮询成功不计入，到期后由闸门再触发一次回读，拿到成功回读即判", async () => {
    await renderDetailAndSelectFrame0();
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );
    let networkDown = true;
    vi.mocked(getStoryboard).mockImplementation(async () => {
      if (networkDown) throw new TypeError("Failed to fetch");
      return structuredClone(h.board) as StoryboardData;
    });

    await clickRegen();
    expect(toast.error).toHaveBeenCalledWith(CONFIRMING_TEXT);
    networkDown = false; // 起算时那次显式回读已失败；之后的普通轮询成功，仍返回上一轮 done

    await advance(9_000); // 到期前：期间几次成功的普通轮询都不是闸门发起的，不计入「成功回读」
    expect(regenPending()).toBe(true);
    expect(toast.error).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);

    await advance(1_000); // 到期：闸门自己再触发一次回读 → 成功 → 判定
    expect(regenPending()).toBe(false);
    expect(toast.error).toHaveBeenCalledWith(UNDELIVERED_TEXT);
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("B⑤' 分镜数据未加载（status=generating 占位被归一为 undefined）时在途重生不得被释放；数据回来后照常结案", async () => {
    await renderDetailAndSelectFrame0();
    vi.mocked(regenerateFrame).mockResolvedValueOnce({
      status: "started",
      mode: "all",
      started_at: T_RUN,
    });
    setServerFrame({
      regen_state: "running",
      regen_state_at: T_RUN,
      visual_committed: false,
    });

    await clickRegen();
    await advance(3000); // 回读到 running，正常跟踪

    h.board = { status: "generating" }; // 占位响应：数据「未加载」，不是「帧已删除」
    await advance(3000);

    h.board = storyboardWith({
      regen_state: "done",
      regen_state_at: T_END,
      visual_committed: true,
    });
    await advance(3000); // 数据回来：本轮终态照常结案
    expect(toast.success).toHaveBeenCalledTimes(1); // 修前：占位期间被当成「帧消失」静默遗忘，终态落地无人结案
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新");
    expect(thumbVersionKeys()).toEqual(["0"]);
  });

  it("B·超时后重试同轮 本地等待超时后手动重试、服务端仍在跑同一轮：already_running（started_at = 点击基线）后下一拍直接 done（没再见到 running）→ 仍按「画面已更新」结案", async () => {
    await renderDetailAndSelectFrame0();
    vi.mocked(regenerateFrame).mockResolvedValueOnce({
      status: "started",
      mode: "all",
      started_at: T_RUN,
    });

    await clickRegen();
    setServerFrame({
      regen_state: "running",
      regen_state_at: T_RUN,
      visual_committed: false,
    });
    await advance(310_000); // 服务端一直 running：越过本地 5 分钟 → 提示一次并释放等待（帧仍在 timedOut 集合里）
    expect(toast.warning).toHaveBeenCalledWith(TIMEOUT_HINT_TEXT);
    expect(regenPending()).toBe(false);
    expect(toast.success).not.toHaveBeenCalled();

    // 手动重试：缓存里这一帧仍是同一轮的 running → 服务端回 already_running（带该轮 started_at）。
    // 202 一到 hook 就 invalidate、立刻回读一次；这一轮恰在此刻跑完——这次回读直接读到 done，
    // 点击之后客户端没再见到 running（同 e2e：终态在点击前就已排队）
    vi.mocked(regenerateFrame).mockResolvedValueOnce({
      status: "already_running",
      started_at: T_RUN,
    });
    setServerFrame({
      regen_state: "done",
      regen_state_at: T_END,
      visual_committed: true,
    });
    await clickRegen();
    expect(toast.info).toHaveBeenCalledWith("第 1 帧正在重新生成，等待完成");

    await advance(3000);
    expect(regenPending()).toBe(false);
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新"); // 修前：起点缺失 → 被判成「画面未更新」
    expect(toast.success).not.toHaveBeenCalledWith("帧 1 重新生成完成");
    expect(toast.warning).toHaveBeenCalledTimes(1); // 重试是新一轮计时：不重复提示超时
    expect(thumbVersionKeys()).toEqual(["0"]);
  });

  it("B·他标签页同帧重试 他标签页刚发起、本地缓存仍是上一轮终态（committed=true）时点重生：already_running 的 started_at ≠ 点击基线 → 不拿点击快照当起点；读到 running（committed=false）→ done → 按首见 running 判「画面已更新」", async () => {
    await renderDetailAndSelectFrame0(); // 缓存：上一轮 done（T_OLD，visual_committed=true）
    vi.mocked(regenerateFrame).mockResolvedValueOnce({
      status: "already_running",
      started_at: T_RUN,
    });

    await clickRegen();
    expect(toast.info).toHaveBeenCalledWith("第 1 帧正在重新生成，等待完成");

    // 读到他标签页发起的这一轮在跑：后端写 running 时同次写 visual_committed=false
    setServerFrame({
      regen_state: "running",
      regen_state_at: T_RUN,
      visual_committed: false,
    });
    await advance(3000);
    expect(regenPending()).toBe(true);

    setServerFrame({
      regen_state: "done",
      regen_state_at: T_END,
      visual_committed: true,
    });
    await advance(3000);
    expect(regenPending()).toBe(false);
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新"); // 起点取首见 running 的 false，不是点击快照的 true
    expect(toast.success).not.toHaveBeenCalledWith("帧 1 重新生成完成");
    expect(thumbVersionKeys()).toEqual(["0"]);
  });

  it("B·迟到202 本地超时释放后 POST 才返回 202（客户端从未看到 running）：帧仍跟到本轮终态并提示", async () => {
    await renderDetailAndSelectFrame0();
    const post = deferredPost();
    vi.mocked(regenerateFrame).mockReturnValueOnce(post.promise);

    await clickRegen();
    await advance(310_000); // POST 挂起超过本地 5 分钟：超时释放（帧仍在 timedOut 集合里跟到服务端终态）
    expect(toast.warning).toHaveBeenCalledWith(TIMEOUT_HINT_TEXT);
    expect(regenPending()).toBe(false);
    expect(toast.success).not.toHaveBeenCalled(); // 修前：超时一释放，下一次 effect 就以缓存里的上一轮 done 结案并弹成功

    // 迟到的 202 回来时这一轮在服务端已跑完：终态与 202 几乎同时可见，客户端从未以 running 看到这一帧
    // （「首见 running」自动跟踪接不住——它只认 running）。
    setServerFrame({
      regen_state: "done",
      regen_state_at: T_END,
      visual_committed: true,
    });
    await act(async () => {
      post.resolve({ status: "started", mode: "all", started_at: T_RUN });
    });
    await flush();
    await advance(3000);
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新"); // 修前：迟到的 202 摘掉 timedOut → 无人跟踪，终态不提示
    expect(thumbVersionKeys()).toEqual(["0"]);
  });

  it("B·超时后旧终态 POST 一直不返回、本地超时释放：缓存里的上一轮终态不得结案；读到服务端本轮终态后照常提示一次", async () => {
    await renderDetailAndSelectFrame0();
    const post = deferredPost();
    vi.mocked(regenerateFrame).mockReturnValueOnce(post.promise);

    await clickRegen();
    await advance(310_000); // 越过本地 5 分钟：超时释放，帧仍在 timedOut 集合里
    expect(toast.warning).toHaveBeenCalledWith(TIMEOUT_HINT_TEXT);
    expect(regenPending()).toBe(false);
    expect(toast.success).not.toHaveBeenCalled(); // 修前：超时一释放，下一次 effect 就以缓存里的上一轮 done 结案并弹成功

    // 超时后不再轮询（pending 已释放、缓存里无 running）；任一触发回读（聚焦 / 其它失效）读到服务端本轮终态
    setServerFrame({
      regen_state: "done",
      regen_state_at: T_END,
      visual_committed: true,
    });
    expect(h.qc).toBeTruthy();
    await act(async () => {
      await h.qc?.invalidateQueries({ queryKey: [STORYBOARD_KEY, "vg_1"] });
    });
    await flush();
    await advance(3000);

    expect(toast.success).toHaveBeenCalledTimes(1);
    expect(toast.success).toHaveBeenCalledWith("帧 1 重新生成完成"); // 无 202、模式未知：不冒「画面已更新」
    expect(thumbVersionKeys()).toEqual([]);
  });

  it("B·超时后网络失败 本地超时释放后 POST 才以网络失败返回：不开确认窗、不弹「正在确认」（帧已不在等待）", async () => {
    await renderDetailAndSelectFrame0();
    const post = deferredPost();
    vi.mocked(regenerateFrame).mockReturnValueOnce(post.promise);

    await clickRegen();
    await advance(310_000); // 本地超时释放
    expect(toast.warning).toHaveBeenCalledWith(TIMEOUT_HINT_TEXT);

    await act(async () => {
      post.reject(new TypeError("Failed to fetch"));
    });
    await flush();
    await advance(10_000);
    expect(toast.error).not.toHaveBeenCalledWith(CONFIRMING_TEXT); // 修前：对已不在等待的帧仍弹「正在确认」
    expect(toast.error).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("B⑥d' 到期前最后一次轮询之后服务端才写 running：开窗那次回读不算数，到期那刻由闸门再读一次 → 不误判未送达", async () => {
    await renderDetailAndSelectFrame0();
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );

    await clickRegen(); // 开窗：立刻回读一次，拿到的仍是上一轮 done
    await advance(9_000); // 3s / 6s / 9s 的轮询都还是上一轮 done
    expect(regenPending()).toBe(true);

    setServerFrame({
      regen_state: "running",
      regen_state_at: T_RUN,
      visual_committed: false,
    }); // 服务端此刻才写 running
    await advance(1_000); // 到期：修前凭「开窗那次回读成功」直接判未送达
    expect(regenPending()).toBe(true); // 修前：已受理的轮次被误判「未送达」并释放
    expect(toast.error).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);

    setServerFrame({
      regen_state: "done",
      regen_state_at: T_END,
      visual_committed: true,
    });
    await advance(3000);
    expect(regenPending()).toBe(false);
    expect(toast.success).toHaveBeenCalledTimes(1);
    expect(toast.error).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);
  });

  it("接线（行为级）：真实面板挂在真实详情页上——POST 网络失败走受理确认窗，而不是立即释放", async () => {
    h.realPanel = true;
    try {
      await renderDetailAndSelectFrame0();
      vi.mocked(regenerateFrame).mockRejectedValueOnce(
        new TypeError("Failed to fetch"),
      );
      const btn = container.querySelector<HTMLButtonElement>(
        '[data-testid="frame-regen-visual"]',
      );
      expect(btn, "选中帧后真实面板应渲染「重生画面」按钮").toBeTruthy();
      expect(btn?.disabled).toBe(false);
      await act(async () => {
        btn?.click();
      });
      await flush();
      // 详情页把 onRegenUnconfirmed 接到了面板 → hook 走「交确认窗」分支。没接时 hook 会走「维持旧行为」分支：
      // 弹「重新生成失败」并立即释放。原「接线」用例靠源码正则钉这一处，现由行为断言接管。
      expect(toast.error).toHaveBeenCalledWith(CONFIRMING_TEXT);
      expect(toast.error).not.toHaveBeenCalledWith(
        "重新生成失败：Failed to fetch",
      );
    } finally {
      h.realPanel = false;
    }
  });
});
