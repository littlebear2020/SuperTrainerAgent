/**
 * 帧身份计划（2026-12-08）Task 5 Step 1：详情页（重生页）的单帧重生按「帧 id + 本轮 op_id」结案。
 *
 * 一次点击 = 一个 op：前端生成 op id、经 Idempotency-Key 发出，服务端把它和轮次号写在帧上
 * （regen_op_id / regen_round / regen_mode）；页面只把「帧上 op_id 等于本轮」的终态当结案，
 * 不再靠时间戳锚点、点击基线、受理闸门、确认期限反推。「画面是否本轮更新」看帧上的
 * regen_mode + visual_committed（D12），不再由前端记账。
 *
 * Harness 沿用 preview-op-protocol.dom.test.tsx：只桩网络层（请求头由真实 regenerateFrame 构造，
 * 在被测路径里）；useStoryboardWithAudioPolling / useRegenerateFrame / usePreviewTracker 用真实现。
 * FrameOpsPanel 的 mock 记录父组件传入的 props，并用真实 useRegenerateFrame 复刻真实面板的四路接线
 * （onMutate / onSyncError / onAccepted / onUnconfirmed）；真实面板自身的接线另由「真实面板」组钉住。
 * 时钟：假 setTimeout / setInterval / Date——3s 轮询、5s regenClock、重试间隔 1s/2s/4s、5 分钟超时都靠推进。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { VideoGenDetailPage } from "@/components/workspace/video-gen/video-gen-detail";
import type * as FrameOpsPanelModule from "@/components/workspace/video-gen/video-gen-frame-ops-panel";
import type { FrameOpsPanelProps } from "@/components/workspace/video-gen/video-gen-frame-ops-panel";
import type { RegenMode } from "@/core/video-gen/api";
import type { FrameOpAccepted } from "@/core/video-gen/frameOps";
import { STORYBOARD_KEY } from "@/core/video-gen/hooks";
import * as VideoGenHooks from "@/core/video-gen/hooks";
import type { RegenVars } from "@/core/video-gen/hooks";

type Reply = { ok: boolean; status: number; json: () => Promise<unknown> };
type RegenHandler = (
  init: RequestInit | undefined,
  url: string,
  mode: RegenMode,
) => Promise<Reply>;
type Frame = Record<string, unknown> & { index: number; id?: string | null };
type Board = {
  status?: string;
  config?: unknown;
  audio_ready?: boolean;
  /** 批量重生配音在途（后端 M9 半：GET storyboard 合并的任务级实时字段）。 */
  audio_regen_running?: boolean;
  frames?: Frame[];
};

const h = vi.hoisted(() => ({
  qc: undefined as unknown,
  toastError: vi.fn(),
  toastSuccess: vi.fn(),
  toastInfo: vi.fn(),
  toastWarning: vi.fn(),
  /** 服务端盘面（真值）：GET storyboard 每次返回它的深拷贝；用例按步骤改它来模拟「轮询读到新状态」。 */
  board: undefined as unknown,
  /** POST regenerate 的应答脚本（beforeEach 设缺省，用例按需覆盖）。 */
  onRegen: undefined as unknown,
  /** 每次 POST regenerate 的请求头、模式与（假时钟）时刻。 */
  regenRequests: [] as { headers: Headers; at: number; mode: RegenMode }[],
  storyboardReads: 0,
  panelProps: undefined as Record<string, unknown> | undefined,
  stripProps: undefined as Record<string, unknown> | undefined,
  regenMutate: undefined as ((vars: RegenVars) => void) | undefined,
  /** 为真时面板 mock 改渲染真实面板（行为级接线用例用）；每条用例结束前复位。 */
  realPanel: false,
  taskQuery: {
    data: undefined as Record<string, unknown> | undefined,
    isLoading: false,
    isError: false,
  },
}));

/** 假时钟起点（本地时钟域，只用于 5 分钟超时与重试间隔；与服务端时间戳域无关——判定从不比较两者）。 */
const START = Date.parse("2026-12-08T06:00:00Z");
// 服务端时间戳域（datetime.now(UTC).isoformat() 带 6 位微秒）
const T_OLD = "2026-12-08T05:00:00.000000+00:00";
const T_RUN = "2026-12-08T06:00:01.000000+00:00";
const T_END = "2026-12-08T06:00:30.123456+00:00";

const TASK = "vg_1";
const BASE = "http://localhost:8001/api/video/tasks/vg_1";
const UPDATED_TEXT = "帧 1 画面已更新";
const AUDIO_UPDATED_TEXT = "帧 1 配音已更新";
const GENERIC_DONE_TEXT = "帧 1 重新生成完成";
const UNCONFIRMED_TEXT = "网络异常，未能确认是否已提交";
const TIMEOUT_TEXT = "帧 1 等待超时，可重试";
const UPDATING_TEXT = "分镜正在更新，请稍后再试";
const RUNNING_INFO_TEXT = "第 1 帧正在重新生成，等待完成";

vi.mock("next/navigation", () => ({
  useParams: () => ({ taskId: TASK }),
  useRouter: () => ({ back: vi.fn(), push: vi.fn(), refresh: vi.fn() }),
}));

vi.mock("sonner", () => ({
  toast: {
    error: h.toastError,
    success: h.toastSuccess,
    info: h.toastInfo,
    warning: h.toastWarning,
  },
}));

vi.mock("@/core/config", () => ({
  getBackendBaseURL: () => "http://localhost:8001",
}));

// 只桩网络层：请求头（X-Frame-Id / Idempotency-Key）由真实 regenerateFrame 构造，在被测路径里。
vi.mock("@/core/api/fetcher", () => ({
  fetch: vi.fn((input: RequestInfo | URL, init?: RequestInit) =>
    routeFetch(
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.href
          : input.url,
      init,
    ),
  ),
}));

// useStoryboardWithAudioPolling / useRegenerateFrame / usePreviewTracker 用真实现；其余与
// video-gen-detail-regen-release.dom.test.tsx 同款桩。
vi.mock("@/core/video-gen/hooks", async (importOriginal) => {
  const actual = await importOriginal<typeof VideoGenHooks>();
  const stubMut = () => ({ mutate: vi.fn(), isPending: false });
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
vi.mock("@/components/workspace/video-gen/vimax-stage-indicator", () => ({
  VimaxStageIndicator: () => null,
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
        const mut = useRegenerateFrame(props.taskId, {
          onMutate: props.onRegenStart,
          onSyncError: props.onRegenSyncError,
          onAccepted: props.onRegenAccepted,
          onUnconfirmed: props.onRegenUnconfirmed,
        });
        h.panelProps = cast<Record<string, unknown>>(props);
        if (h.realPanel) {
          return createElement(actual.FrameOpsPanel, props);
        }
        h.regenMutate = (vars) => mut.mutate(vars);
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

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

function reply(status: number, body: unknown): Reply {
  return { ok: status < 400, status, json: async () => body };
}

async function routeFetch(url: string, init?: RequestInit): Promise<Reply> {
  const method = init?.method ?? "GET";
  if (method === "POST" && /\/frames\/\d+\/regenerate$/.test(url)) {
    const body = JSON.parse((init?.body as string) ?? "{}") as {
      mode?: RegenMode;
    };
    const mode = body.mode ?? "all";
    h.regenRequests.push({
      headers: new Headers(init?.headers),
      at: Date.now(),
      mode,
    });
    return (h.onRegen as RegenHandler)(init, url, mode);
  }
  if (method === "GET" && url === `${BASE}/storyboard`) {
    h.storyboardReads += 1;
    return reply(200, structuredClone(h.board));
  }
  return reply(404, { detail: `Unhandled: ${method} ${url}` });
}

// ── 夹具：服务端盘面 ───────────────────────────────────────────────────────

/** 帧的稳定 id（32 位十六进制），按位置生成。 */
function fid(index: number): string {
  return (index + 1).toString(16).padStart(32, "0");
}

function frame(index: number, patch: Record<string, unknown> = {}): Frame {
  return {
    index,
    id: fid(index),
    narration: `第${index + 1}帧`,
    duration: 3,
    image_prompt: `p${index}`,
    visual_url: `http://x/old${index}.png`,
    local_visual_path: `visuals/img_${String(index).padStart(4, "0")}.png`,
    ...patch,
  };
}

/** 上一轮留下的终态：done、op = prev-N、轮次 1（画面重生）、画面已提交。 */
function doneFrame(index: number, patch: Record<string, unknown> = {}): Frame {
  return frame(index, {
    regen_state: "done",
    regen_state_at: T_OLD,
    regen_op_id: `prev-${index}`,
    regen_round: 1,
    regen_mode: "visual_only",
    visual_committed: true,
    ...patch,
  });
}

function board(frames: Frame[]): Board {
  return {
    status: "ready",
    config: { video_type: "ai_image" },
    audio_ready: true,
    frames,
  };
}

/** 改服务端盘面（下一次轮询才可见——与真实服务端一致）。 */
function setServerFrame(
  id: string | null | undefined,
  patch: Record<string, unknown>,
): void {
  const b = h.board as Board;
  h.board = {
    ...b,
    frames: (b.frames ?? []).map((f) => (f.id === id ? { ...f, ...patch } : f)),
  };
}

/** 服务端任务级标志：批量重生配音在途（与帧同源，下一次轮询可见）。 */
function setServerBatchAudio(running: boolean): void {
  (h.board as Board).audio_regen_running = running;
}

const keyOf = (init: RequestInit | undefined): string =>
  new Headers(init?.headers).get("Idempotency-Key") ?? "";
const frameIdOf = (init: RequestInit | undefined): string =>
  new Headers(init?.headers).get("X-Frame-Id") ?? "";

/** 最近一次 POST regenerate 所带的 op id（= 服务端盘面上本轮的 regen_op_id）。 */
function lastKey(): string {
  const last = h.regenRequests.at(-1);
  if (!last) throw new Error("没有发出过 POST regenerate");
  return last.headers.get("Idempotency-Key") ?? "";
}

/**
 * 服务端给帧开一轮（与后端 regenerate 写 running 同口径）：running + op + 轮次（旧值 + 1）+ 模式；
 * 视觉模式把 visual_committed 置 false（开轮时还没提交画面），配音模式原样保留。
 */
function openRound(
  id: string,
  opId: string,
  mode: RegenMode,
  round?: number,
): void {
  const cur = (h.board as Board).frames?.find((f) => f.id === id);
  setServerFrame(id, {
    regen_state: "running",
    regen_state_at: T_RUN,
    regen_op_id: opId,
    regen_round: round ?? ((cur?.regen_round as number | undefined) ?? 0) + 1,
    regen_mode: mode,
    visual_committed:
      mode === "audio_only" ? (cur?.visual_committed ?? null) : false,
  });
}

/**
 * 服务端本轮成功结束：帧上的 op / 轮次 / 模式不动；视觉轮次提交了画面 → visual_committed 写回 true
 *（与后端同口径），配音轮次不动它（跨轮次残留）。
 */
function finishRegen(
  id: string = fid(0),
  patch: Record<string, unknown> = {},
): void {
  const cur = (h.board as Board).frames?.find((f) => f.id === id);
  setServerFrame(id, {
    regen_state: "done",
    regen_state_at: T_END,
    regen_error: null,
    regen_failed_stage: null,
    ...(cur?.regen_mode === "audio_only" ? {} : { visual_committed: true }),
    ...patch,
  });
}

/** 与真实后端同序的缺省应答：先把 running + op 写到请求寻址的那一帧上，再回 202 started。 */
function defaultRegenHandler(
  init: RequestInit | undefined,
  _url: string,
  mode: RegenMode,
): Reply {
  const key = keyOf(init);
  const id = frameIdOf(init);
  openRound(id, key, mode);
  const cur = (h.board as Board).frames?.find((f) => f.id === id);
  return reply(202, {
    status: "started",
    op_id: key,
    round: cur?.regen_round ?? null,
    mode,
    started_at: T_RUN,
  });
}

/** 让已经排队的宏任务跑完（setImmediate 不在假时钟里，是真的宏任务）。 */
function drainMacrotasks(rounds = 3): Promise<void> {
  let p = Promise.resolve();
  for (let i = 0; i < rounds; i++) {
    p = p.then(() => new Promise<void>((resolve) => setImmediate(resolve)));
  }
  return p;
}

/**
 * 让「回读 → 通知 → 渲染 → 结案 effect → setState → 再渲染」整条链落定。fetch 的 promise 链靠真宏任务排空；
 * TanStack 的通知定时器是假 setTimeout(cb, 0)，而 advanceTimersByTimeAsync(0) 不会触发它——要推进至少 1ms。
 */
async function settleAsyncWork(rounds = 3): Promise<void> {
  for (let i = 0; i < rounds; i++) {
    await drainMacrotasks(2);
    await vi.advanceTimersByTimeAsync(1);
  }
  await drainMacrotasks(2);
}

/** 悬挂的请求：由用例决定何时落定（同一 key 的重试共用同一个结果）。 */
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const LOST = (): Promise<never> =>
  Promise.reject(new TypeError("Failed to fetch"));

const readyTask = {
  id: TASK,
  user_id: "u1",
  task_type: "ai_image",
  status: "ready",
  progress: 100,
  payload: {},
  result: {},
  error_message: null,
  dirty_frames: [],
  course_project_id: null,
  created_at: "2026-12-08T05:00:00Z",
  updated_at: "2026-12-08T05:00:00Z",
  delivery: {
    file_name: "output.mp4",
    file_size: 1024,
    file_updated_at: "2026-12-08T05:00:00Z",
    media_kind: "video",
    exists: true,
  },
};

// ── hook 级：useRegenerateFrame 的请求头 / 自动重试 ─────────────────────────

type Mutator = { mutate: (vars: RegenVars) => void };

let latest: Mutator | null = null;

function Probe({ use }: { use: () => Mutator }) {
  latest = use();
  return null;
}

describe("useRegenerateFrame（hook 级）：请求头、自动重试", () => {
  let container: HTMLDivElement;
  let root: Root;
  let qc: QueryClient;

  beforeEach(() => {
    h.toastError.mockClear();
    h.toastSuccess.mockClear();
    h.toastInfo.mockClear();
    h.toastWarning.mockClear();
    h.regenRequests.length = 0;
    h.onRegen = defaultRegenHandler;
    h.board = board([doneFrame(0)]);
    vi.useFakeTimers({
      toFake: [
        "setTimeout",
        "clearTimeout",
        "setInterval",
        "clearInterval",
        "Date",
      ],
      now: START,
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
    await act(async () => {
      root.unmount();
    });
    qc.clear();
    container.remove();
    document.body.innerHTML = "";
    vi.useRealTimers();
  });

  /** 推进假时钟并让结果落到组件（精确毫秒：只 tick + 排空宏任务）。 */
  async function advance(ms: number) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
      await drainMacrotasks();
    });
  }

  async function renderRegenHook(
    opts?: Parameters<typeof VideoGenHooks.useRegenerateFrame>[1],
  ) {
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <Probe use={() => VideoGenHooks.useRegenerateFrame(TASK, opts)} />
        </QueryClientProvider>,
      );
    });
    if (!latest) throw new Error("probe not rendered");
    return latest;
  }

  const VARS: RegenVars = {
    frameIndex: 0,
    frameId: fid(0),
    opId: "key-1",
    mode: "visual_only",
  };

  it("请求带 X-Frame-Id 与 Idempotency-Key（= 本次点击的 op id），mode 仍在请求体里", async () => {
    const regen = await renderRegenHook();
    await act(async () => {
      regen.mutate(VARS);
    });
    await advance(0);

    expect(h.regenRequests).toHaveLength(1);
    const headers = h.regenRequests[0]?.headers;
    expect(headers?.get("X-Frame-Id")).toBe(fid(0));
    expect(headers?.get("Idempotency-Key")).toBe("key-1");
    expect(h.regenRequests[0]?.mode).toBe("visual_only");
    // 202 started →「已受理」提示
    expect(h.toastInfo).toHaveBeenCalledWith("已受理，正在重新生成画面");
  });

  it("网络失败两次后成功：共 3 次请求、间隔 1s / 2s、同一个 key；onAccepted 调用 1 次、不调 onUnconfirmed", async () => {
    let calls = 0;
    h.onRegen = (init) => {
      calls += 1;
      return calls < 3
        ? LOST()
        : Promise.resolve(
            reply(202, {
              status: "replayed",
              op_id: keyOf(init),
              round: 2,
              mode: "visual_only",
              started_at: T_RUN,
            }),
          );
    };
    const onAccepted =
      vi.fn<(vars: RegenVars, accepted: FrameOpAccepted) => boolean>();
    const onUnconfirmed = vi.fn<(vars: RegenVars) => boolean>();
    const onSyncError = vi.fn<(vars: RegenVars) => boolean>();
    const regen = await renderRegenHook({
      onAccepted,
      onUnconfirmed,
      onSyncError,
    });

    await act(async () => {
      regen.mutate(VARS);
    });
    expect(h.regenRequests).toHaveLength(1); // 首次

    await advance(999);
    expect(h.regenRequests).toHaveLength(1); // 1s 间隔未到
    await advance(1);
    expect(h.regenRequests).toHaveLength(2); // 第 1 次重试：+1s
    await advance(1999);
    expect(h.regenRequests).toHaveLength(2); // 2s 间隔未到
    await advance(1);
    expect(h.regenRequests).toHaveLength(3); // 第 2 次重试：+2s
    await advance(10_000);

    expect(h.regenRequests).toHaveLength(3);
    expect(h.regenRequests.map((r) => r.at)).toEqual([
      START,
      START + 1000,
      START + 3000,
    ]);
    expect(
      h.regenRequests.map((r) => r.headers.get("Idempotency-Key")),
    ).toEqual(["key-1", "key-1", "key-1"]);
    expect(onAccepted).toHaveBeenCalledTimes(1);
    expect(onAccepted.mock.calls[0]?.[0]).toEqual(VARS);
    expect(onAccepted.mock.calls[0]?.[1]).toMatchObject({
      status: "replayed",
      op_id: "key-1",
    });
    expect(onUnconfirmed).not.toHaveBeenCalled();
    expect(onSyncError).not.toHaveBeenCalled();
  });

  it("4xx：不重试（只 1 次请求）；onSyncError 调用 1 次、toast 带后端 detail", async () => {
    const detail =
      "第 1 镜画面重生失败未解决，请先重试画面或放弃重生、沿用旧画面";
    h.onRegen = () => Promise.resolve(reply(409, { detail }));
    const onAccepted =
      vi.fn<(vars: RegenVars, accepted: FrameOpAccepted) => boolean>();
    const onUnconfirmed = vi.fn<(vars: RegenVars) => boolean>();
    const onSyncError = vi.fn<(vars: RegenVars) => boolean>(() => true);
    const regen = await renderRegenHook({
      onAccepted,
      onUnconfirmed,
      onSyncError,
    });

    await act(async () => {
      regen.mutate(VARS);
    });
    await advance(10_000);

    expect(h.regenRequests).toHaveLength(1);
    expect(onSyncError).toHaveBeenCalledTimes(1);
    expect(onSyncError.mock.calls[0]?.[0]).toEqual(VARS);
    expect(h.toastError).toHaveBeenCalledTimes(1);
    expect(h.toastError).toHaveBeenCalledWith(`重新生成失败：${detail}`);
    expect(onAccepted).not.toHaveBeenCalled();
    expect(onUnconfirmed).not.toHaveBeenCalled();
  });

  it("非 4xx 连续 4 次失败：同一个 key；onUnconfirmed 只在最后一次之后调用 1 次，提示「网络异常，未能确认是否已提交」", async () => {
    h.onRegen = () => LOST();
    const onAccepted =
      vi.fn<(vars: RegenVars, accepted: FrameOpAccepted) => boolean>();
    const onUnconfirmed = vi.fn<(vars: RegenVars) => boolean>(() => true);
    const onSyncError = vi.fn<(vars: RegenVars) => boolean>();
    const regen = await renderRegenHook({
      onAccepted,
      onUnconfirmed,
      onSyncError,
    });

    await act(async () => {
      regen.mutate(VARS);
    });
    await advance(999);
    expect(onUnconfirmed).not.toHaveBeenCalled(); // 还在重试，不提前下结论
    await advance(1);
    await advance(2000);
    await advance(3999);
    expect(h.regenRequests).toHaveLength(3);
    expect(onUnconfirmed).not.toHaveBeenCalled();
    await advance(1);
    expect(h.regenRequests).toHaveLength(4); // 首次 + 3 次重试
    expect(h.regenRequests.map((r) => r.at)).toEqual([
      START,
      START + 1000,
      START + 3000,
      START + 7000,
    ]);
    expect(onUnconfirmed).toHaveBeenCalledTimes(1);
    expect(onUnconfirmed.mock.calls[0]?.[0]).toEqual(VARS);
    expect(h.toastError).toHaveBeenCalledTimes(1);
    expect(h.toastError).toHaveBeenCalledWith(UNCONFIRMED_TEXT);
    expect(onAccepted).not.toHaveBeenCalled();
    expect(onSyncError).not.toHaveBeenCalled();
  });

  it("already_running：提示「第 N 帧正在重新生成」，受理回调拿到在途那一轮的 op_id / round", async () => {
    h.onRegen = () =>
      Promise.resolve(
        reply(202, {
          status: "already_running",
          op_id: "other-op",
          round: null,
          started_at: null,
        }),
      );
    const onAccepted =
      vi.fn<(vars: RegenVars, accepted: FrameOpAccepted) => boolean>();
    const regen = await renderRegenHook({ onAccepted });

    await act(async () => {
      regen.mutate(VARS);
    });
    await advance(0);

    expect(onAccepted.mock.calls[0]?.[1]).toMatchObject({
      status: "already_running",
      op_id: "other-op",
      round: null,
    });
    expect(h.toastInfo).toHaveBeenCalledWith(RUNNING_INFO_TEXT);
    expect(h.toastInfo).not.toHaveBeenCalledWith("已受理，正在重新生成画面");
  });

  it("未接 onUnconfirmed 的调用方：网络失败重试用尽后维持旧行为——onSyncError 释放并提示失败", async () => {
    h.onRegen = () => LOST();
    const onSyncError = vi.fn<(vars: RegenVars) => boolean>();
    const onAccepted = vi.fn();
    const regen = await renderRegenHook({ onAccepted, onSyncError });

    await act(async () => {
      regen.mutate(VARS);
    });
    await advance(10_000);

    expect(h.regenRequests).toHaveLength(4); // 重试照常（同一个 key）
    expect(onSyncError).toHaveBeenCalledTimes(1);
    expect(onSyncError.mock.calls[0]?.[0]).toEqual(VARS);
    expect(h.toastError).toHaveBeenCalledTimes(1);
    expect(h.toastError).toHaveBeenCalledWith("重新生成失败：Failed to fetch");
    expect(onAccepted).not.toHaveBeenCalled();
  });

  it("onAccepted / onUnconfirmed 返回 false（父组件已不再跟踪）→ 跳过该次 toast", async () => {
    const onAccepted = vi.fn(() => false);
    let regen = await renderRegenHook({ onAccepted });
    await act(async () => {
      regen.mutate(VARS);
    });
    await advance(0);
    expect(onAccepted).toHaveBeenCalledTimes(1);
    expect(h.toastInfo).not.toHaveBeenCalled();

    h.regenRequests.length = 0;
    h.onRegen = () => LOST();
    const onUnconfirmed = vi.fn(() => false);
    regen = await renderRegenHook({ onUnconfirmed });
    await act(async () => {
      regen.mutate({ ...VARS, opId: "key-2" });
    });
    await advance(10_000);
    expect(onUnconfirmed).toHaveBeenCalledTimes(1);
    expect(h.toastError).not.toHaveBeenCalled();
  });
});

// ── 页面级：详情页按帧 id + op 结案 ─────────────────────────────────────────

describe("详情页单帧重生：按帧 id + op 结案（帧身份计划 §3.5 / D8 / D9 / D11 / D12）", () => {
  let container: HTMLDivElement;
  let root: Root;
  let qc: QueryClient;

  beforeEach(() => {
    h.toastError.mockClear();
    h.toastSuccess.mockClear();
    h.toastInfo.mockClear();
    h.toastWarning.mockClear();
    h.regenRequests.length = 0;
    h.storyboardReads = 0;
    h.realPanel = false;
    h.panelProps = undefined;
    h.stripProps = undefined;
    h.onRegen = defaultRegenHandler;
    h.taskQuery.data = readyTask;
    h.board = board([doneFrame(0)]);
    vi.useFakeTimers({
      toFake: [
        "setTimeout",
        "clearTimeout",
        "setInterval",
        "clearInterval",
        "Date",
      ],
      now: START,
    });
    qc = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    h.qc = qc;
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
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

  /** 推进假时钟：TanStack 3s 轮询、页面 5s 时钟、重试间隔按点触发，再等结果落地。 */
  async function advance(ms: number) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
      await settleAsyncWork();
    });
    // 结案 effect 里的 setState（接回 / 释放）让页面再渲染一轮
    await act(async () => {
      await settleAsyncWork(1);
    });
  }

  async function flush() {
    await advance(0);
    await advance(0);
  }

  async function mount() {
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <VideoGenDetailPage />
        </QueryClientProvider>,
      );
    });
    await flush();
  }

  /** 在帧条上选中第 i 帧（面板才渲染）。 */
  async function selectFrame(i: number) {
    const onSelect = h.stripProps?.onSelect as
      | ((idx: number) => void)
      | undefined;
    expect(typeof onSelect).toBe("function");
    await act(async () => {
      onSelect?.(i);
    });
    await flush();
    expect(h.panelProps, `选中帧 ${i} 后面板应渲染`).toBeTruthy();
  }

  /** 本页发起一次重生（经面板 mock 的真实 useRegenerateFrame，与点按钮同一条链）。 */
  async function regen(opId: string, mode: RegenMode = "visual_only", i = 0) {
    expect(
      h.regenMutate,
      "面板 mock 须暴露真实 useRegenerateFrame.mutate",
    ).toBeTruthy();
    await act(async () => {
      h.regenMutate?.({ frameIndex: i, frameId: fid(i), opId, mode });
    });
    await flush();
  }

  /** 该帧是否仍被跟踪（pending tracker 驱动面板的在途态）。 */
  function isTracked(): boolean {
    return h.panelProps?.regenPending === true;
  }

  /** 帧条拿到的缩略图版本映射（只有本轮提交了画面的帧才有键）。 */
  function thumbVersions(): Record<number, number> {
    return (h.stripProps?.thumbVersions ?? {}) as Record<number, number>;
  }

  /** 模拟「切回标签页」触发的一次回读（refetchOnWindowFocus）。 */
  async function refocus() {
    await act(async () => {
      await qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, TASK] });
    });
    await flush();
  }

  function expectNoToast() {
    expect(h.toastSuccess).not.toHaveBeenCalled();
    expect(h.toastError).not.toHaveBeenCalled();
    expect(h.toastInfo).not.toHaveBeenCalled();
    expect(h.toastWarning).not.toHaveBeenCalled();
  }

  const accepted = (
    opId: string,
    round: number,
    mode: RegenMode = "visual_only",
  ) =>
    reply(202, {
      status: "started",
      op_id: opId,
      round,
      mode,
      started_at: T_RUN,
    });

  it("S1 点击后先回读到上一轮的 done（op 不同）→ 不结案、不提示；本轮 done 才结案一次", async () => {
    const post = deferred<Reply>();
    h.onRegen = () => post.promise;
    await mount();
    await selectFrame(0);
    await regen("op-1");
    expect(isTracked()).toBe(true);

    await advance(3000); // 回读：帧上仍是上一轮的 done（op = prev-0）
    expect(isTracked()).toBe(true);
    expectNoToast();

    openRound(fid(0), "op-1", "visual_only"); // 服务端此刻才写 running
    await act(async () => {
      post.resolve(accepted("op-1", 2));
    });
    await advance(3000);
    expect(isTracked()).toBe(true);
    expect(h.toastSuccess).not.toHaveBeenCalled();

    finishRegen();
    await advance(3000);
    expect(isTracked()).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
    expect(h.toastError).not.toHaveBeenCalled();
  });

  it("S2 POST 很慢：202 未到时先读到本轮 done → 结案 1 次；202 稍后到达不再提示", async () => {
    const post = deferred<Reply>();
    h.onRegen = () => post.promise;
    await mount();
    await selectFrame(0);
    await regen("op-1");

    // 服务端已受理并在两次轮询之间跑完，响应还堵在路上
    setServerFrame(fid(0), {
      regen_state: "done",
      regen_state_at: T_END,
      regen_op_id: "op-1",
      regen_round: 2,
      regen_mode: "visual_only",
      visual_committed: true,
    });
    await advance(3000);
    expect(isTracked()).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
    expect(Object.keys(thumbVersions())).toEqual(["0"]); // 快速轮次不丢缩略图刷新

    await act(async () => {
      post.resolve(accepted("op-1", 2));
    });
    await advance(3000);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    // 已收口 → 受理回调返回 false → hook 跳过「已受理」提示
    expect(h.toastInfo).not.toHaveBeenCalled();
  });

  it("S3 两次网络失败后成功（服务端首次已受理）：同一个 key 重发，结案 1 次", async () => {
    h.onRegen = (init) => {
      const key = keyOf(init);
      if (h.regenRequests.length === 1) openRound(fid(0), key, "visual_only"); // 首次：受理了，响应丢在网络上
      return h.regenRequests.length < 3
        ? LOST()
        : Promise.resolve(
            reply(202, {
              status: "replayed",
              op_id: key,
              round: 2,
              mode: "visual_only",
              started_at: T_RUN,
            }),
          );
    };
    await mount();
    await selectFrame(0);
    await regen("op-1");

    await advance(1000);
    await advance(2000);
    expect(h.regenRequests).toHaveLength(3);
    expect(
      h.regenRequests.map((r) => r.headers.get("Idempotency-Key")),
    ).toEqual(["op-1", "op-1", "op-1"]);
    // replayed 之后 hook 立即回读：running、同一 op → 继续跟踪，没有成功提示
    expect(isTracked()).toBe(true);
    expect(h.toastSuccess).not.toHaveBeenCalled();
    expect(h.toastError).not.toHaveBeenCalled();

    finishRegen();
    await advance(3000);
    expect(isTracked()).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
  });

  it("S4 三次重试全部失败 → 释放，提示「网络异常，未能确认是否已提交」；随后回读到该帧 running（op = 本 key）→ 接回，终态时提示", async () => {
    h.onRegen = LOST;
    await mount();
    await selectFrame(0);
    await regen("op-1");
    const key = lastKey();
    await advance(1000);
    await advance(2000);
    await advance(4000);

    expect(h.regenRequests).toHaveLength(4);
    expect(isTracked()).toBe(false);
    expect(h.toastError).toHaveBeenCalledTimes(1);
    expect(h.toastError).toHaveBeenCalledWith(UNCONFIRMED_TEXT);
    expect(h.toastSuccess).not.toHaveBeenCalled();

    // 服务端其实已受理（写盘晚于最后一次回读）：下一次回读（如切回标签页）读到 running
    openRound(fid(0), key, "visual_only");
    await refocus();
    expect(isTracked()).toBe(true);
    expect(h.toastError).toHaveBeenCalledTimes(1);

    finishRegen();
    await advance(3000);
    expect(isTracked()).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
  });

  it("S5 already_running（op 是他人的、轮次未开）→ 改盯他人 op：开轮、终态时结案一次", async () => {
    // 批量配音排队中的占位：已登记、未开轮（round 为 null），帧上仍是上一轮终态
    h.onRegen = () =>
      Promise.resolve(
        reply(202, {
          status: "already_running",
          op_id: "other-op",
          round: null,
          started_at: null,
        }),
      );
    await mount();
    await selectFrame(0);
    await regen("op-1");
    expect(lastKey()).toBe("op-1"); // 发出去的是本次的 key

    await advance(3000);
    expect(isTracked()).toBe(true); // 回读到上一轮终态：不结案
    expect(h.toastInfo).toHaveBeenCalledWith(RUNNING_INFO_TEXT);
    expect(h.toastSuccess).not.toHaveBeenCalled();

    openRound(fid(0), "other-op", "visual_only", 3); // 那一轮轮到本帧：开轮（轮次 3）
    await advance(3000);
    expect(isTracked()).toBe(true);

    finishRegen();
    await advance(3000);
    expect(isTracked()).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
  });

  it("S8 帧上已是更新的一轮（op 不同、轮次更大）→ 静默收口", async () => {
    await mount();
    await selectFrame(0);
    await regen("op-1"); // 缺省应答：running + op-1 + 轮次 2
    await advance(3000);
    expect(isTracked()).toBe(true);

    // 他标签页紧接着又点了一次，并且那一轮已经跑完
    setServerFrame(fid(0), {
      regen_state: "done",
      regen_state_at: T_END,
      regen_op_id: "newer-op",
      regen_round: 3,
      regen_mode: "visual_only",
      visual_committed: true,
    });
    await advance(3000);

    expect(isTracked()).toBe(false);
    expect(h.toastSuccess).not.toHaveBeenCalled();
    expect(h.toastError).not.toHaveBeenCalled();
  });

  describe("S10 文案与缩略图按帧上的 regen_mode + visual_committed（D12）", () => {
    it("audio_only → 「帧 N 配音已更新」，不刷新缩略图", async () => {
      await mount();
      await selectFrame(0);
      await regen("op-1", "audio_only");
      await advance(3000);
      expect(isTracked()).toBe(true);

      // 配音轮次：visual_committed 跨轮次残留为 true，画面没动
      finishRegen();
      await advance(3000);

      expect(isTracked()).toBe(false);
      expect(h.toastSuccess).toHaveBeenCalledTimes(1);
      expect(h.toastSuccess).toHaveBeenCalledWith(AUDIO_UPDATED_TEXT);
      expect(thumbVersions()).toEqual({});
    });

    it("visual_only + visual_committed → 「帧 N 画面已更新」并刷新缩略图", async () => {
      await mount();
      await selectFrame(0);
      await regen("op-1", "visual_only");
      await advance(3000);

      finishRegen(); // visual_committed = true
      await advance(3000);

      expect(h.toastSuccess).toHaveBeenCalledTimes(1);
      expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
      expect(Object.keys(thumbVersions())).toEqual(["0"]);
    });

    it("缺 regen_mode（部署前开的轮）→ 「帧 N 重新生成完成」，不刷新缩略图", async () => {
      h.onRegen = defaultRegenHandler;
      await mount();
      await selectFrame(0);
      await regen("op-1", "visual_only");
      await advance(3000);
      setServerFrame(fid(0), { regen_mode: null });

      finishRegen(); // visual_committed = true，但不知道这一轮是什么模式
      await advance(3000);

      expect(h.toastSuccess).toHaveBeenCalledTimes(1);
      expect(h.toastSuccess).toHaveBeenCalledWith(GENERIC_DONE_TEXT);
      expect(thumbVersions()).toEqual({});
    });

    it("视觉模式已提交画面、后续阶段失败 → 错误提示并刷新缩略图", async () => {
      await mount();
      await selectFrame(0);
      await regen("op-1", "visual_only");
      await advance(3000);

      // 部分成功：画面已落盘，配音阶段失败
      finishRegen(fid(0), {
        regen_state: "error",
        regen_error: "配音失败：TTS 不可用",
        regen_failed_stage: "tts",
      });
      await advance(3000);

      expect(isTracked()).toBe(false);
      expect(h.toastError).toHaveBeenCalledTimes(1);
      expect(h.toastError).toHaveBeenCalledWith(
        "帧 1 重新生成失败：配音失败：TTS 不可用",
      );
      expect(Object.keys(thumbVersions())).toEqual(["0"]);
      expect(h.toastSuccess).not.toHaveBeenCalled();
    });

    it("配音轮次失败 → 错误提示，不刷新缩略图", async () => {
      await mount();
      await selectFrame(0);
      await regen("op-1", "audio_only");
      await advance(3000);

      setServerFrame(fid(0), {
        regen_state: "error",
        regen_error: "配音失败",
        regen_failed_stage: "tts",
      });
      await advance(3000);

      expect(h.toastError).toHaveBeenCalledWith("帧 1 重新生成失败：配音失败");
      expect(thumbVersions()).toEqual({});
    });
  });

  describe("S11 刷新后的接回（D11）", () => {
    it("帧仍在 running（有 op）→ 接回并提示", async () => {
      openRound(fid(0), "op-elsewhere", "visual_only", 4);
      await mount();
      await selectFrame(0);

      expect(isTracked()).toBe(true); // 接回：转圈
      expect(h.regenRequests).toHaveLength(0); // 没有重新发起
      expectNoToast();

      finishRegen();
      await advance(3000);
      expect(isTracked()).toBe(false);
      expect(h.toastSuccess).toHaveBeenCalledTimes(1);
      expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
    });

    it("没有 op_id 的 running（部署前旧后端遗留）→ 不接回、不提示", async () => {
      setServerFrame(fid(0), {
        regen_state: "running",
        regen_state_at: T_RUN,
        regen_op_id: null,
        regen_round: null,
        regen_mode: null,
        visual_committed: false,
      });
      await mount();
      await selectFrame(0);

      expect(isTracked()).toBe(false);

      finishRegen();
      await refocus();
      expect(isTracked()).toBe(false);
      expectNoToast();
    });

    it("批量配音进行中（音频设置区发起）：逐帧 running 不在详情页逐帧接回", async () => {
      // task payload 是批量发起前的冻结快照（ready 任务不轮询 task 查询，批量结束后也没有任何东西
      // 再失效它）；实时标志在 storyboard 上（后端 M9 半合并）。修前读冻结 payload：冻结为 false 时
      // 批量在途的逐帧 running 被逐帧接回、每帧弹一次「配音已更新」。
      h.taskQuery.data = {
        ...readyTask,
        payload: { audio_regen_running: false },
      };
      setServerBatchAudio(true);
      openRound(fid(0), "batch-op", "audio_only");
      await mount();
      await selectFrame(0);

      expect(isTracked()).toBe(false);

      finishRegen();
      await refocus();
      expect(isTracked()).toBe(false);
      expectNoToast();
    });

    it("批量配音已结束（task payload 冻结 true、storyboard 实时 false）：逐帧 running 照常接回并提示", async () => {
      // 冻结为 true 的另一面：接回腿整页失效，直到切窗口触发 focus refetch 或刷新页面。
      h.taskQuery.data = {
        ...readyTask,
        payload: { audio_regen_running: true },
      };
      setServerBatchAudio(false);
      openRound(fid(0), "op-elsewhere", "visual_only", 4);
      await mount();
      await selectFrame(0);

      expect(isTracked()).toBe(true);
      expect(h.regenRequests).toHaveLength(0);

      finishRegen();
      await advance(3000);
      expect(isTracked()).toBe(false);
      expect(h.toastSuccess).toHaveBeenCalledTimes(1);
      expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
    });
  });

  it("S12 超 5 分钟 → 提示「帧 N 等待超时，可重试」并释放；之后不接回同一轮、终态到达仍提示一次", async () => {
    // 服务端已受理（写了 running + op），但 202 一直没回来
    h.onRegen = (init) => {
      openRound(fid(0), keyOf(init), "visual_only");
      // 202 悬挂不回：既不 resolve 也不 reject
      return new Promise<Reply>(() => undefined);
    };
    await mount();
    await selectFrame(0);
    await regen("op-1");
    await advance(3000); // 回读到 running，正常跟踪
    expect(isTracked()).toBe(true);

    await advance(290_000); // 本地 4 分 53 秒：未超时
    expect(isTracked()).toBe(true);
    expect(h.toastWarning).not.toHaveBeenCalled();

    await advance(15_000); // 越过 5 分钟（超时由 5s 时钟拍驱动）
    expect(isTracked()).toBe(false); // 释放：用户可以重试
    expect(h.toastWarning).toHaveBeenCalledTimes(1);
    expect(h.toastWarning).toHaveBeenCalledWith(TIMEOUT_TEXT);

    // 帧上仍是这一轮的 running：再回读也不接回、不再重复提示
    await refocus();
    expect(isTracked()).toBe(false);
    await advance(10_000);
    expect(h.toastWarning).toHaveBeenCalledTimes(1);

    finishRegen(); // 服务端终态到达：仍提示一次
    await advance(3000);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
    expect(h.toastWarning).toHaveBeenCalledTimes(1);
  });

  it("本地超时释放后 202 才返回：仍跟到本轮终态并提示一次", async () => {
    const post = deferred<Reply>();
    h.onRegen = (init) => {
      openRound(fid(0), keyOf(init), "visual_only");
      return post.promise;
    };
    await mount();
    await selectFrame(0);
    await regen("op-1");
    await advance(310_000); // 超时释放（期间一直读到 running）
    expect(isTracked()).toBe(false);
    expect(h.toastWarning).toHaveBeenCalledWith(TIMEOUT_TEXT);

    await act(async () => {
      post.resolve(accepted("op-1", 2));
    });
    await advance(3000);
    // 迟到的 202：条目还在（同一个 op）→ hook 照常提示「已受理」，页面继续跟到终态
    expect(h.toastInfo).toHaveBeenCalledWith("已受理，正在重新生成画面");
    expect(h.toastSuccess).not.toHaveBeenCalled();

    finishRegen();
    await advance(3000);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
    expect(h.toastWarning).toHaveBeenCalledTimes(1);
  });

  it("本地等待超时后手动重试：服务端仍在跑同一轮 → already_running（在途的 op / 轮次）→ 终态结案一次", async () => {
    await mount();
    await selectFrame(0);
    await regen("op-1"); // 缺省应答：running + op-1 + 轮次 2
    await advance(310_000); // 本地超时释放
    expect(isTracked()).toBe(false);
    expect(h.toastWarning).toHaveBeenCalledWith(TIMEOUT_TEXT);

    h.onRegen = () =>
      Promise.resolve(
        reply(202, {
          status: "already_running",
          op_id: "op-1",
          round: 2,
          mode: "visual_only",
          started_at: T_RUN,
        }),
      );
    await regen("op-2"); // 用户重新点：发出去的是新 key，盯上的是仍在跑的那一轮
    expect(lastKey()).toBe("op-2");
    await advance(3000);
    expect(isTracked()).toBe(true);

    finishRegen(); // 帧上记的是 op-1
    await advance(3000);
    expect(isTracked()).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
    expect(h.toastWarning).toHaveBeenCalledTimes(1);
  });

  it("S14 批量配音进行中点某帧重生（已登记、未开轮）：already_running + round 为 null → 该帧轮到并结束后按该轮结案，文案「配音已更新」", async () => {
    h.taskQuery.data = {
      ...readyTask,
      payload: { audio_regen_running: true },
    };
    setServerBatchAudio(true);
    // 该帧已在批量配音的在途表里，但还没轮到：帧上仍是上一轮终态
    h.onRegen = () =>
      Promise.resolve(
        reply(202, {
          status: "already_running",
          op_id: "batch-op",
          round: null,
          started_at: null,
        }),
      );
    await mount();
    await selectFrame(0);
    await regen("op-1", "visual_only");
    await advance(9000); // 3s / 6s / 9s 的回读都还是上一轮 done

    expect(isTracked()).toBe(true); // 不得按上一轮终态结案
    expect(h.toastSuccess).not.toHaveBeenCalled();

    // 轮到本帧：批量以 audio_only 开轮
    openRound(fid(0), "batch-op", "audio_only", 2);
    await advance(3000);
    expect(isTracked()).toBe(true);

    finishRegen(); // 配音轮次结束
    await advance(3000);

    expect(isTracked()).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(AUDIO_UPDATED_TEXT);
    expect(thumbVersions()).toEqual({});
  });

  it("S14 排队超过 5 分钟：本地超时释放后仍继续轮询（批量配音进行中），该帧轮到并结束时照常提示一次", async () => {
    h.taskQuery.data = {
      ...readyTask,
      payload: { audio_regen_running: true },
    };
    setServerBatchAudio(true);
    h.onRegen = () =>
      Promise.resolve(
        reply(202, {
          status: "already_running",
          op_id: "batch-op",
          round: null,
          started_at: null,
        }),
      );
    await mount();
    await selectFrame(0);
    await regen("op-1", "visual_only");
    await advance(310_000); // 一直没轮到：本地超时释放
    expect(isTracked()).toBe(false);
    expect(h.toastWarning).toHaveBeenCalledWith(TIMEOUT_TEXT);

    // 缓存里没有 running 帧（上一帧已结束、这一帧还没轮到）：只看「分镜里有帧 running」会在这里停轮询。
    // 批量配音仍在进行、跟踪项保留 → 继续回读
    const reads = h.storyboardReads;
    await advance(9000);
    expect(h.storyboardReads).toBeGreaterThan(reads);

    openRound(fid(0), "batch-op", "all", 2); // 轮到本帧
    await advance(3000);
    finishRegen();
    await advance(3000);

    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
    expect(h.toastWarning).toHaveBeenCalledTimes(1);
    // 结案后：没有跟踪项、分镜里也没有 running 帧，但批量标志仍为 true（后端还在 concat / LLM 分段 / 写 SRT）
    // → 继续轮询，直到标志转 false（N-1）
    const settled = h.storyboardReads;
    await advance(9000);
    expect(h.storyboardReads).toBeGreaterThan(settled);
    setServerBatchAudio(false);
    await advance(3000);
    const cleared = h.storyboardReads;
    await advance(9000);
    expect(h.storyboardReads).toBe(cleared);
  });

  it("N-1 批量配音在途、全帧已结案（无跟踪项、无 running 帧）：标志未清前继续轮询；标志转 false 后 batchAudioRunning 恢复并停轮询", async () => {
    // 后端把帧的 done 写在循环里，audio_regen_running 要等 concat + LLM 分段 + 写 SRT 跑完才清。
    // 轮询条件若把标志门在「本页有跟踪项」上，最后一次回读必然读到 true，此后没有任何东西再失效分镜
    //（音频设置区发起的 recompose 在 _regen_inflight 释放前必吃 409 → onError 不失效）
    // → 「上传替换」与 D11 接回腿锁死到切窗口 / 刷新。
    h.taskQuery.data = {
      ...readyTask,
      payload: { audio_regen_running: true },
    };
    setServerBatchAudio(true);
    await mount();
    await selectFrame(0);

    expect(h.panelProps?.batchAudioRunning).toBe(true);
    const reads = h.storyboardReads;
    await advance(9000);
    expect(h.storyboardReads).toBeGreaterThan(reads);

    // 后端清标志：下一次轮询读到 false → 恢复，且不再空转
    setServerBatchAudio(false);
    await advance(3000);
    expect(h.panelProps?.batchAudioRunning).toBe(false);
    const settled = h.storyboardReads;
    await advance(9000);
    expect(h.storyboardReads).toBe(settled);
  });

  it("分镜数据未加载（status=generating 占位被归一为 undefined）时在途重生不得被释放；数据回来后照常结案", async () => {
    const post = deferred<Reply>();
    h.onRegen = () => post.promise;
    await mount();
    await selectFrame(0);
    await regen("op-1");
    const saved = h.board;

    h.board = { status: "generating", progress: 10 }; // 任务状态切换：查询停用 / 占位响应
    await advance(3000);
    await advance(10_000);
    expect(isTracked()).toBe(true); // 数据未加载 ≠ 帧已删除

    h.board = saved;
    openRound(fid(0), "op-1", "visual_only");
    await act(async () => {
      post.resolve(accepted("op-1", 2));
    });
    await advance(3000);
    expect(isTracked()).toBe(true);

    finishRegen();
    await advance(3000);
    expect(isTracked()).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
  });

  // ── 2026-12-03 分镜画面隔离 Task 4：缩略图破缓存按目标分镜隔离 ─────────────

  function storyboardThree(frame1: Record<string, unknown>) {
    return board([frame(0), frame(1, frame1), frame(2)]);
  }

  it("目标帧画面提交 done 后：stripProps.thumbVersions 只含目标键（非目标不换 ?v=）", async () => {
    h.board = storyboardThree({});
    await mount();
    await selectFrame(1);
    await regen("op-1", "visual_only", 1);
    await advance(3000);

    finishRegen(fid(1));
    await advance(3000);

    expect(h.toastSuccess).toHaveBeenCalledWith("帧 2 画面已更新");
    expect(thumbVersions()).toEqual({ 1: expect.any(Number) });
    expect(h.stripProps?.defaultThumbVersion).toEqual(expect.any(Number));
  });

  it("上传替换成功：thumbVersions 只含被替换的那一帧", async () => {
    h.board = storyboardThree({});
    await mount();
    await selectFrame(2);
    // 面板以 key={f.index} 挂载，onVisualChanged 闭包绑定的就是被选中的帧 2
    await act(async () => {
      (h.panelProps?.onVisualChanged as (() => void) | undefined)?.();
    });

    expect(thumbVersions()).toEqual({ 2: expect.any(Number) });
  });

  // ── 真实面板：点击点与整条链 ────────────────────────────────────────────

  async function clickRealButton(testid: string) {
    const btn = container.querySelector<HTMLButtonElement>(
      `[data-testid="${testid}"]`,
    );
    expect(btn, `真实面板应渲染 ${testid}`).toBeTruthy();
    expect(btn?.disabled).toBe(false);
    await act(async () => {
      btn?.click();
    });
    await flush();
  }

  it("接线（行为级）：真实面板挂在真实详情页上——点「重生画面」发 POST 带 X-Frame-Id 与 Idempotency-Key，跟到终态提示", async () => {
    h.realPanel = true;
    try {
      await mount();
      await selectFrame(0);
      await clickRealButton("frame-regen-visual");

      expect(h.regenRequests).toHaveLength(1);
      const headers = h.regenRequests[0]?.headers;
      expect(headers?.get("X-Frame-Id")).toBe(fid(0));
      expect(lastKey()).toBeTruthy();
      expect(h.regenRequests[0]?.mode).toBe("visual_only");
      expect(isTracked()).toBe(true);

      finishRegen();
      await advance(3000);
      expect(isTracked()).toBe(false);
      expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
    } finally {
      h.realPanel = false;
    }
  });

  it("接线（行为级）：POST 网络失败 → 自动重试同一个 key，全部失败才释放并提示「未能确认」", async () => {
    h.realPanel = true;
    try {
      h.onRegen = LOST;
      await mount();
      await selectFrame(0);
      const readsBefore = h.storyboardReads;
      await clickRealButton("frame-regen-visual");

      await advance(1000);
      await advance(2000);
      expect(isTracked()).toBe(true); // 还在重试：不释放
      expect(h.toastError).not.toHaveBeenCalled();

      await advance(4000);
      expect(h.regenRequests).toHaveLength(4);
      expect(
        new Set(h.regenRequests.map((r) => r.headers.get("Idempotency-Key")))
          .size,
      ).toBe(1);
      expect(isTracked()).toBe(false);
      expect(h.toastError).toHaveBeenCalledTimes(1);
      expect(h.toastError).toHaveBeenCalledWith(UNCONFIRMED_TEXT);
      expect(h.storyboardReads).toBeGreaterThan(readsBefore); // 回读服务端真值
    } finally {
      h.realPanel = false;
    }
  });

  it("帧缺 id（composing 期打开的旧分镜）→ 不发请求，提示「分镜正在更新，请稍后再试」并重新拉取分镜", async () => {
    const legacy = doneFrame(0);
    delete legacy.id;
    h.board = board([legacy]);
    h.realPanel = true;
    try {
      await mount();
      await selectFrame(0);
      const readsBefore = h.storyboardReads;

      await clickRealButton("frame-regen-visual");

      expect(h.regenRequests).toHaveLength(0);
      expect(h.toastError).toHaveBeenCalledTimes(1);
      expect(h.toastError).toHaveBeenCalledWith(UPDATING_TEXT);
      expect(h.storyboardReads).toBeGreaterThan(readsBefore);
      expect(isTracked()).toBe(false);
    } finally {
      h.realPanel = false;
    }
  });
});
