/**
 * 帧身份计划 PR4（2026-12-08，Task 4 Step 3 / Step 4）：分镜页单帧预览迁到轮次协议。
 *
 * 一次点击 = 一个 op：前端生成 op id、经 Idempotency-Key 发出，服务端把它和轮次号写在帧上（preview_op_id /
 * preview_round）；「这一轮到了没有」只比帧上的 op_id（decideOpStep），不再靠时间戳锚点、点击基线、受理闸门、
 * 确认期限、补读来反推。本文件接替 preview-sync-409-release.dom.test.tsx（按轮次结案 + 受理确认窗）与
 * legacy-preview-backend-wiring.dom.test.tsx（旧后端指纹腿）：其中仍有效的场景按 op 协议重写，随机制失效的
 * （10 秒确认期限 / 30 秒硬上限 / 补读 / started_at 锚点 / 旧后端指纹）不再保留。
 *
 * Harness：createRoot + act（仓库刻意未装 @testing-library/react）；真实 QueryClient + 真实
 * useStoryboardWithAudioPolling + 真实 usePreviewFrame + 真实 previewFrame（请求头在被测路径里）——只桩网络层
 * fetch：GET storyboard 每次返回服务端盘面 h.board 的深拷贝（用例按步骤改盘面模拟轮询读到新状态），POST preview
 * 交给用例的应答脚本（缺省：像真实后端一样先把 running + op 写到盘上，再回 202）。
 * 时钟：setTimeout / setInterval / Date 全部造假——页面的 5s 预览时钟、TanStack 3s 轮询、1s/2s/4s 重试间隔
 * 都要「时间推进」才发生。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ComponentType } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DialogProvider } from "@/components/workspace/dialog-provider";
import type { FrameOpVars } from "@/core/video-gen/frameOps";
import * as VideoGenHooks from "@/core/video-gen/hooks";
import type { StoryboardFrameData } from "@/core/video-gen/types";

type Reply = { ok: boolean; status: number; json: () => Promise<unknown> };
type PreviewHandler = (
  init: RequestInit | undefined,
  url: string,
) => Promise<Reply> | Reply;
type Frame = StoryboardFrameData;
type Board = {
  status: string;
  config: Record<string, unknown>;
  audio_ready: boolean;
  frames: Frame[];
};

const h = vi.hoisted(() => ({
  qc: undefined as unknown,
  toastError: vi.fn(),
  toastSuccess: vi.fn(),
  toastInfo: vi.fn(),
  /** 服务端盘面（真值）：GET storyboard 每次返回它的深拷贝；用例按步骤改它来模拟「轮询读到新状态」。 */
  board: undefined as unknown,
  /** POST preview 的应答脚本（beforeEach 设缺省，用例按需覆盖）。 */
  onPreview: undefined as unknown,
  /** 每次 POST preview 的请求头与（假时钟）时刻。 */
  previewRequests: [] as { headers: Headers; at: number }[],
  storyboardReads: 0,
}));

/** 假时钟起点（本地时钟域，只用于 5 分钟超时与重试间隔；与服务端时间戳域无关——判定从不比较两者）。 */
const START = Date.parse("2026-12-08T06:00:00Z");
// 服务端时间戳域（datetime.now(UTC).isoformat() 带 6 位微秒）
const T_OLD = "2026-12-08T05:00:00.000000+00:00";
const T_RUN = "2026-12-08T06:00:01.000000+00:00";
const T_END = "2026-12-08T06:00:30.123456+00:00";

const TASK = "vg_1";
const BASE = "http://localhost:8001/api/video/tasks/vg_1";
const STORYBOARD_KEY = "videoStoryboard";
const CONFLICT_DETAIL = "该镜正在重新生成画面，请等待完成后再生成预览图";
const UPDATED_TEXT = "分镜 1 画面已更新";
const UNCONFIRMED_TEXT = "网络异常，未能确认是否已提交";
const TIMEOUT_TEXT = "分镜 1 预览超时，请重试";
const UPDATING_TEXT = "分镜正在更新，请稍后再试";

vi.mock("next/navigation", () => ({
  useParams: () => ({ taskId: TASK }),
  useRouter: () => ({ back: vi.fn(), push: vi.fn(), refresh: vi.fn() }),
}));

vi.mock("sonner", () => ({
  toast: { error: h.toastError, success: h.toastSuccess, info: h.toastInfo },
}));

vi.mock("@/core/config", () => ({
  getBackendBaseURL: () => "http://localhost:8001",
}));

// 只桩网络层：请求头（X-Frame-Id / Idempotency-Key）由真实 previewFrame 构造，在被测路径里。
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

// useStoryboardWithAudioPolling / usePreviewFrame / usePreviewTracker 用真实现；其余与 legacy-preview-backend-wiring 同款桩
vi.mock("@/core/video-gen/hooks", async (importOriginal) => {
  const actual = await importOriginal<typeof VideoGenHooks>();
  const stubMut = () => ({ mutate: vi.fn(), isPending: false });
  return {
    ...actual,
    useVideoTask: () => ({ data: undefined, isLoading: false, isError: false }),
    useCostEstimate: () => ({
      data: undefined,
      isLoading: false,
      isError: false,
    }),
    useCourseProject: () => ({ data: undefined }),
    // 批量入口：mutate 触达真页面的 onStarted（批量激活 + 进度起点），其余行为不需要桩
    usePreviewAll: (
      _taskId: string,
      opts?: { onStarted?: (stale: unknown) => void },
    ) => ({
      mutate: () => opts?.onStarted?.(new Map()),
      isPending: false,
    }),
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

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

function reply(status: number, body: unknown): Reply {
  return { ok: status < 400, status, json: async () => body };
}

async function routeFetch(url: string, init?: RequestInit): Promise<Reply> {
  const method = init?.method ?? "GET";
  if (method === "POST" && /\/frames\/\d+\/preview$/.test(url)) {
    h.previewRequests.push({
      headers: new Headers(init?.headers),
      at: Date.now(),
    });
    return (h.onPreview as PreviewHandler)(init, url);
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

function frame(index: number, patch: Partial<Frame> = {}): Frame {
  return {
    index,
    id: fid(index),
    narration: `第${index + 1}帧`,
    duration: 5,
    image_prompt: `p${index}`,
    visual_url: null,
    ...patch,
  };
}

/** 上一轮留下的终态：有图、done、op = prev-N、轮次 1。 */
function doneFrame(index: number, patch: Partial<Frame> = {}): Frame {
  return frame(index, {
    visual_url: `http://x/old${index}.png`,
    preview_state: "done",
    preview_state_at: T_OLD,
    preview_op_id: `prev-${index}`,
    preview_round: 1,
    ...patch,
  });
}

function board(frames: Frame[]): Board {
  return { status: "draft", config: {}, audio_ready: true, frames };
}

/** 改服务端盘面（下一次轮询才可见——与真实服务端一致）。 */
function setServerFrame(
  id: string | null | undefined,
  patch: Partial<Frame>,
): void {
  const b = h.board as Board;
  h.board = {
    ...b,
    frames: b.frames.map((f) => (f.id === id ? { ...f, ...patch } : f)),
  };
}

const keyOf = (init: RequestInit | undefined): string =>
  new Headers(init?.headers).get("Idempotency-Key") ?? "";

/** 最近一次 POST preview 所带的 op id（= 服务端盘面上本轮的 preview_op_id）。 */
function lastKey(): string {
  const last = h.previewRequests.at(-1);
  if (!last) throw new Error("没有发出过 POST preview");
  return last.headers.get("Idempotency-Key") ?? "";
}

/** 服务端给帧 0 开一轮：写 running + op。 */
function accept(opId: string, round = 1): void {
  setServerFrame(fid(0), {
    preview_state: "running",
    preview_state_at: T_RUN,
    preview_op_id: opId,
    preview_round: round,
  });
}

/** 服务端本轮成功结束（帧上的 op 不动）。 */
function finish(id = fid(0)): void {
  setServerFrame(id, {
    preview_state: "done",
    preview_state_at: T_END,
    visual_url: `http://x/new-${id.slice(-2)}.png`,
  });
}

/** 与真实后端同序的缺省应答：先把 running + op 写到盘上，再回 202 started。 */
/** 服务端给这次请求寻址的那一帧开一轮（请求里的帧序号 → 当前盘面上的帧）。返回那一帧的 id。 */
function acceptAt(url: string, opId: string, round = 1): string | null {
  const index = Number(/\/frames\/(\d+)\/preview$/.exec(url)?.[1]);
  const target = (h.board as Board).frames.find((f) => f.index === index);
  if (!target?.id) return null;
  setServerFrame(target.id, {
    preview_state: "running",
    preview_state_at: T_RUN,
    preview_op_id: opId,
    preview_round: round,
  });
  return target.id;
}

/** 与真实后端同序的缺省应答：先把 running + op 写到请求寻址的那一帧上，再回 202 started。 */
function defaultPreviewHandler(
  init: RequestInit | undefined,
  url: string,
): Reply {
  const key = keyOf(init);
  acceptAt(url, key);
  return reply(202, {
    status: "started",
    op_id: key,
    round: 1,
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
 * 每推一次假时钟会多走 1ms——页面级断言对此不敏感；hook 级要断言 1s / 2s / 4s 的精确间隔，不用这个。
 */
async function settleAsyncWork(rounds = 3): Promise<void> {
  for (let i = 0; i < rounds; i++) {
    await drainMacrotasks(2);
    await vi.advanceTimersByTimeAsync(1);
  }
  await drainMacrotasks(2);
}

// ── hook 级：usePreviewFrame 的请求头 / 重试 / 失败分发 ─────────────────────

type Mutator = { mutate: (vars: FrameOpVars) => void };

let latest: Mutator | null = null;

function Probe({ use }: { use: () => Mutator }) {
  latest = use();
  return null;
}

const VARS: FrameOpVars = { frameIndex: 0, frameId: fid(0), opId: "key-1" };
const LOST = (): Promise<never> =>
  Promise.reject(new TypeError("Failed to fetch"));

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

describe("usePreviewFrame（hook 级）：请求头、自动重试、失败分发", () => {
  let container: HTMLDivElement;
  let root: Root;
  let qc: QueryClient;

  beforeEach(() => {
    h.toastError.mockClear();
    h.toastSuccess.mockClear();
    h.toastInfo.mockClear();
    h.previewRequests.length = 0;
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
    vi.useRealTimers();
  });

  /** 推进假时钟并让结果落到组件。 */
  async function advance(ms: number) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
      // fetch 的 promise 链、TanStack 的通知批处理都跨宏任务落定——在 act 作用域内先排空
      await drainMacrotasks();
    });
  }

  async function renderPreviewHook(
    opts?: Parameters<typeof VideoGenHooks.usePreviewFrame>[1],
  ) {
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <Probe use={() => VideoGenHooks.usePreviewFrame(TASK, opts)} />
        </QueryClientProvider>,
      );
    });
    if (!latest) throw new Error("probe not rendered");
    return latest;
  }

  it("请求带 X-Frame-Id 与 Idempotency-Key（= 本次点击的 op id）", async () => {
    h.board = board([doneFrame(0)]);
    h.onPreview = defaultPreviewHandler;
    const preview = await renderPreviewHook();
    await act(async () => {
      preview.mutate(VARS);
    });
    await advance(0);

    expect(h.previewRequests).toHaveLength(1);
    const headers = h.previewRequests[0]?.headers;
    expect(headers?.get("X-Frame-Id")).toBe(fid(0));
    expect(headers?.get("Idempotency-Key")).toBe("key-1");
  });

  it("网络失败两次后成功：共 3 次请求、间隔 1s / 2s、同一个 key；onAccepted 调用 1 次、不调 onUnconfirmed", async () => {
    let calls = 0;
    h.onPreview = () => {
      calls += 1;
      return calls < 3
        ? LOST()
        : reply(202, {
            status: "started",
            op_id: "key-1",
            round: 1,
            started_at: T_RUN,
          });
    };
    const onAccepted = vi.fn();
    const onUnconfirmed = vi.fn();
    const onSyncError = vi.fn();
    const preview = await renderPreviewHook({
      onAccepted,
      onUnconfirmed,
      onSyncError,
    });

    await act(async () => {
      preview.mutate(VARS);
    });
    expect(h.previewRequests).toHaveLength(1); // 首次

    await advance(999);
    expect(h.previewRequests).toHaveLength(1); // 1s 间隔未到
    await advance(1);
    expect(h.previewRequests).toHaveLength(2); // 第 1 次重试：+1s
    await advance(1999);
    expect(h.previewRequests).toHaveLength(2); // 2s 间隔未到
    await advance(1);
    expect(h.previewRequests).toHaveLength(3); // 第 2 次重试：再 +2s

    expect(
      h.previewRequests.map((r) => r.headers.get("Idempotency-Key")),
    ).toEqual(["key-1", "key-1", "key-1"]);
    expect(onAccepted).toHaveBeenCalledTimes(1);
    expect(onAccepted).toHaveBeenCalledWith(VARS, {
      status: "started",
      op_id: "key-1",
      round: 1,
      started_at: T_RUN,
    });
    expect(onUnconfirmed).not.toHaveBeenCalled();
    expect(onSyncError).not.toHaveBeenCalled();
    expect(h.toastError).not.toHaveBeenCalled();
  });

  it("4xx：不重试（只 1 次请求）；onSyncError 调用 1 次、toast 带后端 detail、不调 onUnconfirmed", async () => {
    h.onPreview = () => reply(409, { detail: CONFLICT_DETAIL });
    const onAccepted = vi.fn();
    const onUnconfirmed = vi.fn();
    const onSyncError = vi.fn(() => true);
    const preview = await renderPreviewHook({
      onAccepted,
      onUnconfirmed,
      onSyncError,
    });

    await act(async () => {
      preview.mutate(VARS);
    });
    await advance(10_000);

    expect(h.previewRequests).toHaveLength(1);
    expect(onSyncError).toHaveBeenCalledTimes(1);
    expect(onSyncError).toHaveBeenCalledWith(VARS);
    expect(onUnconfirmed).not.toHaveBeenCalled();
    expect(onAccepted).not.toHaveBeenCalled();
    expect(h.toastError).toHaveBeenCalledTimes(1);
    expect(h.toastError).toHaveBeenCalledWith(
      `预览图生成失败：${CONFLICT_DETAIL}`,
    );
  });

  it("非 4xx 连续 4 次失败（网络 / 5xx 混合）：同一个 key；onUnconfirmed 只在最后一次之后调用 1 次，提示「网络异常，未能确认是否已提交」", async () => {
    h.onPreview = (() => {
      let calls = 0;
      return () => {
        calls += 1;
        return calls % 2 === 0
          ? reply(503, { detail: "Service Unavailable" })
          : LOST();
      };
    })();
    const onUnconfirmed = vi.fn(() => true);
    const onSyncError = vi.fn();
    const preview = await renderPreviewHook({ onUnconfirmed, onSyncError });

    await act(async () => {
      preview.mutate(VARS);
    });
    await advance(1000);
    expect(h.previewRequests).toHaveLength(2);
    expect(onUnconfirmed).not.toHaveBeenCalled(); // 还在重试：不下结论
    await advance(2000);
    expect(h.previewRequests).toHaveLength(3);
    await advance(3999);
    expect(h.previewRequests).toHaveLength(3); // 4s 间隔未到
    await advance(1);
    expect(h.previewRequests).toHaveLength(4); // 第 3 次重试：再 +4s
    await advance(10_000);

    expect(h.previewRequests).toHaveLength(4); // 重试用尽，不再发
    expect(
      new Set(h.previewRequests.map((r) => r.headers.get("Idempotency-Key"))),
    ).toEqual(new Set(["key-1"]));
    expect(onUnconfirmed).toHaveBeenCalledTimes(1);
    expect(onUnconfirmed).toHaveBeenCalledWith(VARS);
    expect(onSyncError).not.toHaveBeenCalled();
    expect(h.toastError).toHaveBeenCalledTimes(1);
    expect(h.toastError).toHaveBeenCalledWith(UNCONFIRMED_TEXT);
  });

  it("onUnconfirmed 返回 false（父组件已不再跟踪）→ 跳过「未能确认」提示", async () => {
    h.onPreview = LOST;
    const preview = await renderPreviewHook({ onUnconfirmed: () => false });

    await act(async () => {
      preview.mutate(VARS);
    });
    await advance(10_000);

    expect(h.previewRequests).toHaveLength(4);
    expect(h.toastError).not.toHaveBeenCalled();
  });
});

// ── 页面级：分镜页按帧上的 op 结案 ─────────────────────────────────────────

describe("分镜页单帧预览：按帧 id + op 结案（帧身份计划 §3.5 / D8 / D9 / D11）", () => {
  let container: HTMLDivElement;
  let root: Root;
  let qc: QueryClient;
  let VideoGenStoryboard: ComponentType<{ taskId: string }>;

  beforeEach(async () => {
    h.toastError.mockClear();
    h.toastSuccess.mockClear();
    h.toastInfo.mockClear();
    h.previewRequests.length = 0;
    h.storyboardReads = 0;
    h.onPreview = defaultPreviewHandler;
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
    h.board = board([doneFrame(0)]);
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
          <DialogProvider>
            <VideoGenStoryboard taskId={TASK} />
          </DialogProvider>
        </QueryClientProvider>,
      );
    });
    await flush();
  }

  /** 有图帧卡的预览按钮文案是「重新生成」，按 DOM 序对应帧序。 */
  function previewButtons(): HTMLButtonElement[] {
    return Array.from(container.querySelectorAll("button")).filter(
      (b) => b.textContent?.trim() === "重新生成",
    );
  }

  /** 该帧是否仍被跟踪（pending tracker 驱动按钮禁用）。 */
  function isTracked(domIndex: number): boolean {
    return previewButtons()[domIndex]?.disabled === true;
  }

  async function clickPreview(domIndex: number) {
    const button = previewButtons()[domIndex];
    expect(button, `帧 ${domIndex} 的预览按钮须存在`).toBeTruthy();
    await act(async () => {
      button?.click();
    });
    await flush();
  }

  /** 模拟「切回标签页」触发的一次回读（refetchOnWindowFocus）。 */
  async function refocus() {
    await act(async () => {
      await qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, TASK] });
    });
    await flush();
  }

  /** 启动批量预览（「生成全部预览」→ 确认框）。 */
  async function startBulk() {
    const bulkBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      (b.textContent ?? "").includes("生成全部预览"),
    );
    expect(bulkBtn, "应存在批量预览入口").toBeTruthy();
    await act(async () => {
      bulkBtn?.click();
    });
    const confirmBtn = Array.from(document.querySelectorAll("button")).find(
      (b) => (b.textContent ?? "").trim().startsWith("确认生成"),
    );
    expect(confirmBtn, "确认框应有确认按钮").toBeTruthy();
    await act(async () => {
      confirmBtn?.click();
    });
    await flush();
  }

  function expectNoToast() {
    expect(h.toastSuccess).not.toHaveBeenCalled();
    expect(h.toastError).not.toHaveBeenCalled();
    expect(h.toastInfo).not.toHaveBeenCalled();
  }

  it("S1 点击后先回读到上一轮的 done（op 不同）→ 不结案、不提示；本轮 done 才结案一次", async () => {
    await mount();
    // 202 已回，但服务端还没把 running 写到盘上（写盘在后台任务里）——回读拿到的是上一轮的 done
    h.onPreview = (init) =>
      reply(202, {
        status: "started",
        op_id: keyOf(init),
        round: 1,
        started_at: T_RUN,
      });

    await clickPreview(0);
    const key = lastKey();
    expect(isTracked(0)).toBe(true);
    expectNoToast();

    accept(key);
    await advance(3000); // 回读到本轮 running
    expect(isTracked(0)).toBe(true);
    expectNoToast();

    finish();
    await advance(3000); // 回读到本轮 done
    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
    expect(h.toastError).not.toHaveBeenCalled();
  });

  it("S2 POST 很慢：202 未到时先读到本轮 done → 结案 1 次；202 稍后到达不再提示", async () => {
    await mount();
    let release!: (r: Reply) => void;
    h.onPreview = () =>
      new Promise<Reply>((resolve) => {
        release = resolve;
      });

    await clickPreview(0);
    const key = lastKey();
    expect(isTracked(0)).toBe(true); // 回读到的是上一轮 done
    expectNoToast();

    accept(key);
    await advance(3000);
    expect(isTracked(0)).toBe(true);
    finish();
    await advance(3000);

    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);

    release(
      reply(202, {
        status: "started",
        op_id: key,
        round: 1,
        started_at: T_RUN,
      }),
    );
    await flush();
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastError).not.toHaveBeenCalled();
  });

  it("S3 两次网络失败后成功（服务端首次已受理）：同一个 key 重发，结案 1 次", async () => {
    await mount();
    let calls = 0;
    h.onPreview = (init, url) => {
      calls += 1;
      const key = keyOf(init);
      if (calls === 1) acceptAt(url, key); // 服务端首次已受理
      if (calls < 3) return LOST(); // 响应在路上丢了 / 没打到服务端
      return reply(202, {
        status: "replayed",
        op_id: key,
        round: 1,
        started_at: T_RUN,
      });
    };

    await clickPreview(0);
    await advance(1000);
    expect(h.previewRequests).toHaveLength(2);
    await advance(2000);
    expect(h.previewRequests).toHaveLength(3);
    expect(
      new Set(h.previewRequests.map((r) => r.headers.get("Idempotency-Key")))
        .size,
    ).toBe(1);
    expect(isTracked(0)).toBe(true);
    expectNoToast();

    finish();
    await advance(3000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
  });

  it("S4 三次重试全部失败 → 释放，提示「网络异常，未能确认是否已提交」；随后回读到该帧 running（op = 本 key）→ 接回，终态时提示", async () => {
    await mount();
    h.onPreview = LOST;

    await clickPreview(0);
    const key = lastKey();
    await advance(1000);
    await advance(2000);
    await advance(4000);

    expect(h.previewRequests).toHaveLength(4);
    expect(isTracked(0)).toBe(false);
    expect(h.toastError).toHaveBeenCalledTimes(1);
    expect(h.toastError).toHaveBeenCalledWith(UNCONFIRMED_TEXT);
    expect(h.toastSuccess).not.toHaveBeenCalled();

    // 服务端其实已受理（写盘晚于最后一次回读）：下一次回读（如切回标签页）读到 running
    accept(key);
    await refocus();
    expect(isTracked(0)).toBe(true);
    expect(h.toastError).toHaveBeenCalledTimes(1);

    finish();
    await advance(3000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
  });

  it("S5 already_running（op 是他人的、轮次未开）→ 改盯他人 op：开轮、终态时结案一次", async () => {
    await mount();
    // 批量预览排队中的占位：已登记、未开轮（round 为 null）
    setServerFrame(fid(0), {
      preview_state: "running",
      preview_state_at: null,
      preview_op_id: "other-op",
      preview_round: null,
    });
    h.onPreview = () =>
      reply(202, {
        status: "already_running",
        op_id: "other-op",
        round: null,
        started_at: null,
      });

    await clickPreview(0);
    expect(lastKey()).not.toBe("other-op"); // 发出去的是本次的 key
    await advance(3000);
    expect(isTracked(0)).toBe(true);
    expectNoToast();

    // 那一轮轮到本帧：开轮（轮次 3）
    setServerFrame(fid(0), { preview_round: 3, preview_state_at: T_RUN });
    await advance(3000);
    expect(isTracked(0)).toBe(true);

    finish();
    await advance(3000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
  });

  it("S6 在途期间删掉前面的帧 → 不收口：结果落在原帧上，提示的镜号是新的，相邻帧无提示", async () => {
    h.board = board([doneFrame(0), doneFrame(1), doneFrame(2)]);
    await mount();
    expect(previewButtons()).toHaveLength(3);

    await clickPreview(2); // 第 3 镜
    const key = lastKey();
    await advance(3000);
    expect(isTracked(2)).toBe(true);

    // 另一个标签页删掉第 1 镜：后端重排 0..N，原第 3 镜变成 index 1
    const before = h.board as Board;
    const moving = before.frames[2];
    h.board = board(
      before.frames
        .filter((f) => f.index !== 0)
        .map((f, i) => ({ ...f, index: i })),
    );
    await advance(3000);

    expect(previewButtons()).toHaveLength(2);
    expect(isTracked(1)).toBe(true); // 仍在跟踪（按帧 id），不是跟到别的帧
    expect((h.board as Board).frames[1]?.id).toBe(moving?.id);
    expectNoToast();

    finish(fid(2));
    await advance(3000);
    expect(isTracked(1)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith("分镜 2 画面已更新");
    expect(h.toastError).not.toHaveBeenCalled();
    expect(key).toBe(lastKey()); // 只发过 1 次请求
    expect(h.previewRequests).toHaveLength(1);
  });

  it("S7 目标帧在途时被删 → 静默收口：无提示、不再轮询", async () => {
    h.board = board([doneFrame(0), doneFrame(1)]);
    await mount();

    await clickPreview(1);
    await advance(3000);
    expect(isTracked(1)).toBe(true);

    const readsBefore = h.storyboardReads;
    h.board = board((h.board as Board).frames.filter((f) => f.index === 0));
    await advance(3000);

    expect(previewButtons()).toHaveLength(1);
    expectNoToast();
    await advance(9000);
    // 收口后不再有待跟踪项 → 轮询停（只有刚才那一次回读）
    expect(h.storyboardReads - readsBefore).toBe(1);
  });

  it("S8 帧上已是更新的一轮（op 不同、轮次更大）→ 静默收口", async () => {
    await mount();
    await clickPreview(0);
    await advance(3000);
    expect(isTracked(0)).toBe(true);

    // 另一处发起的一轮先完成并落了终态：帧上记着更新的 op（轮次 2）——本轮的终态已被它取代
    setServerFrame(fid(0), {
      preview_op_id: "newer-op",
      preview_round: 2,
      preview_state: "done",
      preview_state_at: T_END,
    });
    await advance(3000);

    expect(isTracked(0)).toBe(false);
    expectNoToast();
    expect(h.previewRequests).toHaveLength(1);
  });

  it("S6b 删帧与本轮终态落在同一次回读里 → 仍按本轮结案并提示，不因序号变化而静默收口", async () => {
    h.board = board([doneFrame(0), doneFrame(1), doneFrame(2)]);
    await mount();

    await clickPreview(2); // 第 3 镜
    await advance(3000);
    expect(isTracked(2)).toBe(true);

    // 另一个标签页删掉第 1 镜，同一拍里本轮预览完成：页面下一次回读同时看到「重排」和「终态」
    finish(fid(2));
    h.board = board(
      (h.board as Board).frames
        .filter((f) => f.index !== 0)
        .map((f, i) => ({ ...f, index: i })),
    );
    await advance(3000);

    expect(previewButtons()).toHaveLength(2);
    expect(isTracked(1)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith("分镜 2 画面已更新");
    expect(h.toastError).not.toHaveBeenCalled();
    expect(h.previewRequests).toHaveLength(1);
  });

  it('S9 回读到 {status:"generating"} 占位（数据未加载）→ 不收口；数据回来后仍跟踪', async () => {
    await mount();
    await clickPreview(0);
    await advance(3000);
    expect(isTracked(0)).toBe(true);

    const saved = h.board;
    h.board = { status: "generating" }; // 占位响应：数据「未加载」，不是「帧已删除」
    await advance(3000);

    h.board = saved;
    await advance(3000); // 数据回来：仍在跟踪
    expect(isTracked(0)).toBe(true);
    expectNoToast();

    finish();
    await advance(3000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
  });

  it("S11 刷新后帧仍在 running（有 op）→ 接回并提示", async () => {
    h.board = board([
      doneFrame(0, {
        preview_state: "running",
        preview_state_at: T_RUN,
        preview_op_id: "op-elsewhere",
        preview_round: 4,
      }),
    ]);
    await mount();

    expect(isTracked(0)).toBe(true); // 接回：转圈
    expect(h.previewRequests).toHaveLength(0); // 没有重新发起
    expectNoToast();

    finish();
    await advance(3000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
  });

  it("S11 没有 op_id 的 running（部署前旧后端遗留）→ 不接回、不提示", async () => {
    // doneFrame 夹具自带上一轮的 op id——「没有 op_id」要显式清掉
    h.board = board([
      doneFrame(0, {
        preview_state: "running",
        preview_state_at: T_RUN,
        preview_op_id: null,
        preview_round: null,
      }),
    ]);
    await mount();

    expect(isTracked(0)).toBe(false);

    finish();
    await refocus();
    expect(isTracked(0)).toBe(false);
    expectNoToast();
  });

  it("S11b 页面闲置超过 5 分钟后才接回他处发起的预览：不误报超时，跟到终态并提示", async () => {
    h.board = board([doneFrame(0)]);
    await mount();

    // 闲置 10 分钟：没有预览工作 → 5s 预览时钟不推进，previewClock 仍停在挂载时刻
    await advance(600_000);

    // 他标签页起了预览；本页切回时回读到 running（有 op）
    setServerFrame(fid(0), {
      preview_state: "running",
      preview_state_at: T_RUN,
      preview_op_id: "op-elsewhere",
      preview_round: 4,
    });
    await refocus();
    expect(isTracked(0)).toBe(true); // 接回：转圈
    expectNoToast();

    // 时钟第一拍：起算点若取陈旧的 previewClock（挂载时刻），这一拍就判「已超 5 分钟」→ 误报超时、永不接回
    await advance(5000);
    expect(h.toastError).not.toHaveBeenCalledWith(TIMEOUT_TEXT);
    expect(isTracked(0)).toBe(true);

    finish();
    await advance(3000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
    expect(h.toastError).not.toHaveBeenCalled();
  });

  it("S12 超 5 分钟 → 释放并提示「分镜 N 预览超时，请重试」；之后不接回同一轮、不重复提示", async () => {
    h.board = board([frame(0, { visual_url: "http://x/old0.png" })]);
    await mount();
    await clickPreview(0);
    await advance(3000); // 回读到 running，正常跟踪
    expect(isTracked(0)).toBe(true);

    await advance(290_000); // 本地 4 分 53 秒：未超时
    expect(isTracked(0)).toBe(true);
    expect(h.toastError).not.toHaveBeenCalledWith(TIMEOUT_TEXT);

    await advance(15_000); // 越过 5 分钟
    expect(isTracked(0)).toBe(false);
    expect(h.toastError).toHaveBeenCalledWith(TIMEOUT_TEXT);

    // 帧上仍是这一轮的 running（服务端 10 分钟后才折算）：再回读也不接回、不再提示
    await refocus();
    expect(isTracked(0)).toBe(false);
    await advance(300_000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastError).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).not.toHaveBeenCalled();
  });

  it("旧 op 的迟到失败回调不收口同帧的新 op：超时释放后重新点击，旧请求随后才失败 → 新一轮仍在跟踪、终态提示一次", async () => {
    h.board = board([frame(0, { visual_url: "http://x/old0.png" })]);
    // 每个 key 一个悬挂的请求：用例决定何时落定；同一 key 的重试共用同一个结果
    const pend = new Map<string, ReturnType<typeof deferred<Reply>>>();
    h.onPreview = (init) => {
      const key = keyOf(init);
      let d = pend.get(key);
      if (!d) {
        d = deferred<Reply>();
        pend.set(key, d);
      }
      return d.promise;
    };
    await mount();

    // 第一次点击：请求一直悬挂 → 本地 5 分钟超时释放（超时由 5s 时钟拍驱动，要推过 5 分钟后的下一拍）
    await clickPreview(0);
    const keyA = lastKey();
    await advance(310_000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastError).toHaveBeenCalledWith(TIMEOUT_TEXT);

    // 用户重新点击：新一轮（新 key），请求同样悬挂
    await clickPreview(0);
    const keyB = lastKey();
    expect(keyB).not.toBe(keyA);
    expect(isTracked(0)).toBe(true);

    // 旧请求此刻才以网络失败落定：同一 key 重试 3 次同样失败 → 旧 op 的失败回调迟到
    await act(async () => {
      pend.get(keyA)?.reject(new TypeError("Failed to fetch"));
    });
    await advance(1000);
    await advance(2000);
    await advance(4000);
    expect(h.previewRequests).toHaveLength(5); // 旧 op 4 次 + 新 op 1 次

    // 新一轮不受影响：仍在跟踪，不弹「未能确认」
    expect(isTracked(0)).toBe(true);
    expect(h.toastError).toHaveBeenCalledTimes(1);
    expect(h.toastError).not.toHaveBeenCalledWith(UNCONFIRMED_TEXT);

    // 新一轮正常走完
    accept(keyB);
    await act(async () => {
      pend.get(keyB)?.resolve(
        reply(202, {
          status: "started",
          op_id: keyB,
          round: 1,
          started_at: T_RUN,
        }),
      );
    });
    await advance(3000);
    expect(isTracked(0)).toBe(true);

    finish();
    await advance(3000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith(UPDATED_TEXT);
  });

  it("帧缺 id（composing 期打开的旧分镜）→ 不发请求，提示「分镜正在更新，请稍后再试」并重新拉取分镜", async () => {
    const legacy = doneFrame(0);
    delete legacy.id;
    h.board = board([legacy]);
    await mount();
    const readsBefore = h.storyboardReads;

    await clickPreview(0);

    expect(h.previewRequests).toHaveLength(0);
    expect(h.toastError).toHaveBeenCalledTimes(1);
    expect(h.toastError).toHaveBeenCalledWith(UPDATING_TEXT);
    expect(h.storyboardReads).toBeGreaterThan(readsBefore);
    expect(isTracked(0)).toBe(false);
  });

  it("POST 409 → 立即释放、toast 显示后端 detail、不重试", async () => {
    h.board = board([doneFrame(0), doneFrame(1)]);
    h.onPreview = () => reply(409, { detail: CONFLICT_DETAIL });
    await mount();

    await clickPreview(0);
    await advance(10_000);

    expect(h.previewRequests).toHaveLength(1);
    expect(isTracked(0)).toBe(false);
    expect(h.toastError).toHaveBeenCalledTimes(1);
    expect(h.toastError).toHaveBeenCalledWith(
      `预览图生成失败：${CONFLICT_DETAIL}`,
    );
    // 回读服务端真值后旧状态恢复（服务端没改状态）
    const frames =
      qc.getQueryData<{ frames: Frame[] }>([STORYBOARD_KEY, TASK])?.frames ??
      [];
    expect(frames[0]?.preview_state).toBe("done");
    expect(frames[1]?.preview_state).toBe("done");
  });

  it("本轮 error → 提示「分镜 N 预览失败：<文案>」一次", async () => {
    await mount();
    await clickPreview(0);
    await advance(3000);

    finish(); // 帧上的 op 不动
    setServerFrame(fid(0), { preview_state: "error", preview_error: "boom" });
    await advance(3000);

    expect(isTracked(0)).toBe(false);
    expect(h.toastError).toHaveBeenCalledTimes(1);
    expect(h.toastError).toHaveBeenCalledWith("分镜 1 预览失败：boom");
    expect(h.toastSuccess).not.toHaveBeenCalled();
  });

  it("本轮 error 而没有文案 → 提示「分镜 N 预览失败：未知错误」，不冒「画面已更新」", async () => {
    await mount();
    await clickPreview(0);
    await advance(3000);

    finish(); // 帧上的 op 不动
    setServerFrame(fid(0), { preview_state: "error", preview_error: null });
    await advance(3000);

    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).not.toHaveBeenCalled();
    expect(h.toastError).toHaveBeenCalledTimes(1);
    expect(h.toastError).toHaveBeenCalledWith("分镜 1 预览失败：未知错误");
  });

  it("⑩ 页面闲置超过 5 分钟后再启动批量预览：陈旧预览时钟不得把批量误判为「5 分钟无进展」", async () => {
    h.board = board([frame(0), frame(1)]); // 两帧待生成（无图、无状态）
    await mount();
    expect(previewButtons()).toHaveLength(2);

    // 闲置 5 分 10 秒：没有预览工作 → 5s 预览时钟不推进，previewClock 仍停在挂载时刻
    await advance(310_000);

    await startBulk();

    // 批量已激活（进度起点 = 点击时的真实时间）
    expect(container.textContent ?? "").toContain("批量生成预览中");

    // 时钟第一拍（+5s）：修复前 now 从挂载时刻跳到真实时间，已超 5 分钟 → 误报超时并停轮询
    await advance(5000);
    expect(h.toastError).not.toHaveBeenCalledWith(
      "批量预览超时（5 分钟无进展），请重试",
    );
    expect(container.textContent ?? "").toContain("批量生成预览中");

    // 再过 10 秒仍在正常窗口内（起点是点击时刻，不是挂载时刻）
    await advance(10_000);
    expect(h.toastError).not.toHaveBeenCalledWith(
      "批量预览超时（5 分钟无进展），请重试",
    );
  });

  it("批量预览进行中：帧不带 running（后端批量在终态写入时才开轮）→ 不逐帧接回、终态不弹单帧提示", async () => {
    h.board = board([frame(0), frame(1)]); // 两帧待生成（无图、无状态）
    await mount();
    await startBulk();
    expect(container.textContent ?? "").toContain("批量生成预览中");

    // 批量逐帧出图：帧直接落终态并带上批量那一轮的 op（全程没有 running）
    for (const id of [fid(0), fid(1)]) {
      setServerFrame(id, {
        visual_url: `http://x/bulk-${id.slice(-2)}.png`,
        preview_state: "done",
        preview_state_at: T_END,
        preview_op_id: "bulk-op",
        preview_round: 3,
      });
      await advance(3000);
    }

    // 没有任何一帧被当成单帧 op 结案，也没有发起单帧请求；批量由它自己的分支收口
    expectNoToast();
    expect(h.previewRequests).toHaveLength(0);
    expect(container.textContent ?? "").not.toContain("批量生成预览中");
  });
});
