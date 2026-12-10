/**
 * RemotionCourseStoryboard（remotion_course 独立分镜编辑器）行为测试。
 *
 * 覆盖 AGENTS.md 管线契约关心的行为面：
 * - 素材区门控：图槽版式/VideoClipPage 才渲染素材区；嵌入/上传帧（visuals/embedded/、
 *   visuals/frame_）只替换不重生；AI 本地产物（visuals/img_）保留「重新生成」入口（B2）
 * - 版式切换：LayoutSwitcher → useUpdateFrameLayout（「自动」映射 null）
 * - schema 驱动内容表单：dirty 派生（m14）+ 保存 payload（number 化 m13/空值剔除/全空→null）
 * - 旁白 trim 保存门控；试听 audio URL 携带 updated_at 缓存版本（m12）
 * - draft 重排：↑↓ 发 insert-before 语义（下移 index+2）+ 首尾/组边界禁用（M3）
 * - 渲染确认弹层：「将生成」计数与后端四条件逐字对齐（版式+源+prompt+无素材，m8）+
 *   占位帧警告（决策 16）
 * - 重新解析：选档 + 二次确认 → reparseCourseStoryboard + 限定 key 失效（m12）
 * - 单帧重生（帧身份计划 PR5）：真实 useRegenerateFrame + 只桩网络层——点击即跟踪、同一个 key 重试、
 *   接回他人的 running；页面只把「帧上 op_id 等于本轮」的终态当结案（decideOpStep）
 *
 * 不覆盖（happy-dom 做不到/不值得）：
 * - dnd-kit 拖拽手势本身——无真实指针与布局测量，DndContext/useSortable 全部 stub，
 *   重排逻辑改经 ↑↓ 按钮路径覆盖；
 * - Radix Select 弹层交互——ui/select stub 为原生 <select>（沿用
 *   style-dropdown-engine-filter.test.tsx 口径），测本组件接线而非 Radix 行为。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type * as ReactQueryModule from "@tanstack/react-query";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const h = vi.hoisted(() => ({
  useVideoTask: vi.fn(),
  updateFrameMutate: vi.fn(),
  updateLayoutMutate: vi.fn(),
  deleteFrameMutate: vi.fn(),
  reorderMutate: vi.fn(),
  addFrameMutate: vi.fn(),
  renderMutate: vi.fn(),
  regenOpts: undefined as Record<string, unknown> | undefined,
  /** 每次 POST regenerate 的请求头与请求体（真实 regenerateFrame 构造）。 */
  regenRequests: [] as { headers: Headers; body: unknown }[],
  /** POST regenerate 的应答脚本（beforeEach 设缺省，用例按需覆盖）。 */
  onRegen: undefined as unknown,
  uploadMutate: vi.fn(),
  invalidateQueries: vi.fn(() => Promise.resolve()),
  reparseCourseStoryboard: vi.fn((..._args: unknown[]) =>
    Promise.resolve({ n_frames: 3 }),
  ),
  routerPush: vi.fn(),
  task: { data: undefined as Record<string, unknown> | undefined },
  storyboard: { data: undefined as Record<string, unknown> | undefined },
  // PR3：轮询条件 thunk / 查询缓存读取（分镜页 202 受理后要跟到本轮终态）
  pollArgs: [] as unknown[],
  cache: {} as Record<string, unknown>,
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: h.routerPush }),
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));

// 页面各处的 useQueryClient 仍拿假客户端；useMutation 等其余导出用真实现——真实
// useRegenerateFrame 内部走真的 useMutation（需要 QueryClientProvider，见 renderStoryboard）。
vi.mock("@tanstack/react-query", async (importOriginal) => {
  const actual = await importOriginal<typeof ReactQueryModule>();
  return {
    ...actual,
    useQueryClient: () => ({
      invalidateQueries: h.invalidateQueries,
      getQueryData: (key: unknown[]) => h.cache[JSON.stringify(key)],
    }),
  };
});

vi.mock("@/core/video-gen/hooks", async (importOriginal) => {
  const actual = await importOriginal<typeof VideoGenHooksModule>();
  return {
    STORYBOARD_KEY: "videoStoryboard",
    VIDEO_KEY: "videoTasks",
    useVideoTask: (...args: unknown[]) => h.useVideoTask(...args),
    useStoryboardWithAudioPolling: (...args: unknown[]) => {
      h.pollArgs = args;
      // 真 React Query 在 render 期同步求值 refetchInterval（createResult → updateRefetchInterval），
      // 第 4 参 thunk 因此在本次 render 内就被调用——thunk 引用了声明在轮询之后的 const 会 TDZ 炸页
      // （2026-12-10 e2e 实测：Cannot access 'U' before initialization）。同口径求值，让单测拦得住。
      const pollNow = args[3];
      if (typeof pollNow === "function") (pollNow as () => boolean)();
      return { data: h.storyboard.data };
    },
    useUpdateStoryboardFrame: () => ({
      mutate: h.updateFrameMutate,
      isPending: false,
    }),
    useUpdateFrameLayout: () => ({ mutate: h.updateLayoutMutate }),
    useDeleteFrame: () => ({ mutate: h.deleteFrameMutate }),
    useReorderFrames: () => ({ mutate: h.reorderMutate }),
    useAddFrame: () => ({ mutate: h.addFrameMutate }),
    useRenderFromDraft: () => ({ mutate: h.renderMutate, isPending: false }),
    // 单帧重生用真 hook：重试规则（同一个 key）与 onMutate → 页面「点击即跟踪」在被测路径里
    useRegenerateFrame: (
      taskId: string,
      opts?: Parameters<typeof actual.useRegenerateFrame>[1],
    ) => {
      h.regenOpts = opts as Record<string, unknown> | undefined;
      return actual.useRegenerateFrame(taskId, opts);
    },
    useRegenVars: actual.useRegenVars,
    // PR3：放弃重生 hook——mock 缺它会整体炸
    useDismissFrameRegen: () => ({ mutate: vi.fn(), isPending: false }),
    useUploadFrameVisual: () => ({ mutate: h.uploadMutate, isPending: false }),
    // B3（2026-10-07 遗留批）起 FrameAudioButton 消费此 hook——mock 缺它会整体炸（25/25）
    useGenerateAudio: () => ({ mutate: vi.fn(), isPending: false }),
  };
});

vi.mock("@/core/config", () => ({
  getBackendBaseURL: () => "http://localhost:8001",
}));
// 只桩网络层：POST regenerate 的请求头（X-Frame-Id / Idempotency-Key）由真实 regenerateFrame 构造。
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

vi.mock("@/core/video-gen/api", async (importOriginal) => {
  const actual = await importOriginal<typeof VideoGenApiModule>();
  return {
    ...actual,
    reparseCourseStoryboard: (...args: unknown[]) =>
      h.reparseCourseStoryboard(...args),
    // StillPreview 真发 fetch——单测无后端：start 同步返回、轮询恒 null（既不 ready
    // 也不 failed），setState 全在 effect 同步路径，无 act 警告、无轮询噪音。
    stillPreview: vi.fn(() => ({ cache_key: "k" })),
    fetchStillPreview: vi.fn(() => Promise.resolve(null)),
  };
});

// dnd-kit：拖拽手势在 happy-dom 无真实驱动路径——stub 掉上下文，
// ↑↓ 按钮重排不经过 dnd-kit，照常覆盖。
vi.mock("@dnd-kit/core", () => ({
  DndContext: ({ children }: { children?: ReactNode }) => children ?? null,
  PointerSensor: class {},
  closestCenter: () => null,
  useSensor: () => ({}),
  useSensors: () => [],
}));
vi.mock("@dnd-kit/sortable", () => ({
  SortableContext: ({ children }: { children?: ReactNode }) => children ?? null,
  useSortable: () => ({
    attributes: {},
    listeners: undefined,
    setNodeRef: () => undefined,
    transform: null,
    transition: undefined,
    isDragging: false,
  }),
  verticalListSortingStrategy: () => [],
}));
vi.mock("@dnd-kit/utilities", () => ({
  CSS: { Transform: { toString: () => undefined } },
}));

// Radix Select → 原生 <select>（沿用 style-dropdown-engine-filter.test.tsx 口径，
// 增加 disabled 透传）——SelectItem 收集为 <option>，测 LayoutSwitcher 接线。
vi.mock("@/components/ui/select", async () => {
  const React = await import("react");

  type Opt = { value: string; label: React.ReactNode };

  const SelectItemStub = Object.assign(() => null, { __isSelectItem: true });

  function collect(children: React.ReactNode, out: Opt[]): void {
    React.Children.forEach(children, (child) => {
      if (!React.isValidElement(child)) return;
      const type = child.type as { __isSelectItem?: boolean };
      if (type.__isSelectItem) {
        const props = child.props as {
          value: string;
          children?: React.ReactNode;
        };
        out.push({ value: props.value, label: props.children });
        return;
      }
      const nested = (child.props as { children?: React.ReactNode } | null)
        ?.children;
      if (nested) collect(nested, out);
    });
  }

  function Select({
    value,
    onValueChange,
    disabled,
    children,
  }: {
    value?: string;
    onValueChange?: (v: string) => void;
    disabled?: boolean;
    children?: React.ReactNode;
  }) {
    const opts: Opt[] = [];
    collect(children, opts);
    return React.createElement(
      "select",
      {
        value: value ?? "",
        disabled,
        onChange: (e: React.ChangeEvent<HTMLSelectElement>) =>
          onValueChange?.(e.target.value),
      },
      opts.map((o) =>
        React.createElement(
          "option",
          { key: o.value, value: o.value },
          o.label,
        ),
      ),
    );
  }

  const Null = () => null;

  return {
    Select,
    SelectContent: Null,
    SelectGroup: Null,
    SelectItem: SelectItemStub,
    SelectLabel: Null,
    SelectTrigger: Null,
    SelectValue: Null,
  };
});

import { RemotionCourseStoryboard } from "@/components/workspace/video-gen/remotion-course-storyboard";
import type * as VideoGenApiModule from "@/core/video-gen/api";
import type * as VideoGenHooksModule from "@/core/video-gen/hooks";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

type Frame = Record<string, unknown>;
type Reply = { ok: boolean; status: number; json: () => Promise<unknown> };

function reply(status: number, body: unknown): Reply {
  return { ok: status < 400, status, json: async () => body };
}

async function routeFetch(url: string, init?: RequestInit): Promise<Reply> {
  const method = init?.method ?? "GET";
  if (method === "POST" && /\/frames\/\d+\/regenerate$/.test(url)) {
    h.regenRequests.push({
      headers: new Headers(init?.headers),
      body: JSON.parse((init?.body as string) ?? "{}"),
    });
    return (h.onRegen as (init?: RequestInit) => Promise<Reply>)(init);
  }
  return reply(404, { detail: `Unhandled: ${method} ${url}` });
}

const keyOf = (init: RequestInit | undefined): string =>
  new Headers(init?.headers).get("Idempotency-Key") ?? "";

/** 缺省应答：202 started，op = 请求所带的 key、第 4 轮、画面重生。 */
function defaultRegen(init?: RequestInit): Promise<Reply> {
  return Promise.resolve(
    reply(202, {
      status: "started",
      op_id: keyOf(init),
      round: 4,
      mode: "visual_only",
      started_at: "2026-12-08T06:00:01Z",
    }),
  );
}

/** 帧的稳定 id（32 位十六进制），按位置生成。 */
function fid(index: number): string {
  return (index + 1).toString(16).padStart(32, "0");
}

/** AI 本地产物帧（图槽版式 + visuals/img_）：ready 态渲染「重新生成配图」。 */
const AI_IMG = {
  layout: "ImageTextLeft",
  local_visual_path: "visuals/img_0003.png",
  visual_source: "ai_image",
  image_prompt: "示意图",
};

async function flush() {
  await act(async () => {
    await new Promise<void>((r) => setTimeout(r, 0));
    await new Promise<void>((r) => setTimeout(r, 0));
  });
}

async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
    // 真实 regenerateFrame 的 promise 链靠真宏任务排空（setImmediate 不在假时钟里）
    for (let i = 0; i < 2; i++) {
      await new Promise<void>((r) => setImmediate(r));
    }
  });
}

/** 假时钟段：只假 setTimeout / clearTimeout（重试间隔 1s / 2s / 4s），promise 链照常走微任务。 */
async function withFakeTimers(run: () => Promise<void>) {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  try {
    await run();
  } finally {
    vi.useRealTimers();
  }
}

/** 假时钟段（含 Date 与 setInterval）：本地 5 分钟超时靠 5s 时钟推进才判定。 */
async function withFakeClock(run: () => Promise<void>) {
  vi.useFakeTimers({
    toFake: [
      "setTimeout",
      "clearTimeout",
      "setInterval",
      "clearInterval",
      "Date",
    ],
  });
  try {
    await run();
  } finally {
    vi.useRealTimers();
  }
}

function mkFrame(index: number, extra: Frame = {}): Frame {
  return {
    index,
    narration: `第${index + 1}帧旁白`,
    duration: 3,
    layout: "ConceptPage",
    ...extra,
  };
}

function findButton(scope: ParentNode, text: string): HTMLButtonElement {
  const btn = Array.from(scope.querySelectorAll("button")).find((b) =>
    b.textContent?.includes(text),
  );
  if (!btn) throw new Error(`button not found: ${text}`);
  return btn;
}

/** 帧卡定位：内层卡片容器类名 bg-card，顺序与 frames 一致（平铺/分组均然）。 */
function cardOf(container: HTMLElement, oneBased: number): HTMLElement {
  const card = Array.from(container.querySelectorAll<HTMLElement>(".bg-card"))[
    oneBased - 1
  ];
  if (!card) throw new Error(`帧卡 ${oneBased} 未渲染`);
  return card;
}

/** 图标按钮定位（↑↓/删除无文字）：按 lucide svg 类名匹配。 */
function iconButton(scope: ParentNode, iconCls: string): HTMLButtonElement {
  const btn = Array.from(scope.querySelectorAll("button")).find((b) =>
    b.innerHTML.includes(iconCls),
  );
  if (!btn) throw new Error(`icon button not found: ${iconCls}`);
  return btn;
}

async function click(el: HTMLElement) {
  await act(async () => {
    el.click();
  });
}

function setNativeValue(
  el: HTMLInputElement | HTMLTextAreaElement,
  value: string,
) {
  const proto =
    el instanceof HTMLTextAreaElement ? HTMLTextAreaElement : HTMLInputElement;
  Object.getOwnPropertyDescriptor(proto.prototype, "value")?.set?.call(
    el,
    value,
  );
  el.dispatchEvent(new Event("input", { bubbles: true }));
}

async function changeInput(
  el: HTMLInputElement | HTMLTextAreaElement,
  value: string,
) {
  await act(async () => {
    setNativeValue(el, value);
  });
}

async function changeSelect(sel: HTMLSelectElement, value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(
      window.HTMLSelectElement.prototype,
      "value",
    )?.set?.call(sel, value);
    sel.dispatchEvent(new Event("change", { bubbles: true }));
  });
}

describe("RemotionCourseStoryboard", () => {
  let container: HTMLDivElement;
  let root: Root;
  /** 真实 useMutation 挂的客户端（每条用例新建；页面各处的 useQueryClient 另有假客户端）。 */
  let qc: QueryClient;

  beforeEach(() => {
    vi.clearAllMocks();
    h.regenRequests.length = 0;
    h.onRegen = defaultRegen;
    qc = new QueryClient();
    h.task.data = {
      title: "测试课程",
      status: "draft",
      task_type: "remotion_course",
      updated_at: "v1",
    };
    h.useVideoTask.mockImplementation(() => ({ data: h.task.data }));
    h.storyboard.data = {
      title: "测试课程",
      status: "draft",
      frames: [],
      scene_groups: [],
    };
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
  });

  function setFrames(frames: Frame[], extra: Record<string, unknown> = {}) {
    h.storyboard.data = {
      title: "测试课程",
      status: "draft",
      frames,
      scene_groups: [],
      ...extra,
    };
  }

  function setStatus(status: string) {
    h.task.data = { ...h.task.data, status };
  }

  async function renderStoryboard() {
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <RemotionCourseStoryboard taskId="t1" />
        </QueryClientProvider>,
      );
    });
  }

  // ── 头部与任务拉取 ────────────────────────────────────────────────────

  it("头部：标题/帧数/状态；拿到 task 后停止轮询（M4：enabled 翻 false）", async () => {
    setFrames([mkFrame(0), mkFrame(1)]);
    await renderStoryboard();
    expect(container.textContent).toContain("测试课程");
    expect(container.textContent).toContain("文字动效 · 2 帧 · 状态 draft");
    // M4：resolvedTask 落定后轮询关闭——修前 draft 主态每 2s 永久轮询
    expect(h.useVideoTask).toHaveBeenLastCalledWith("t1", { enabled: false });
  });

  // ── 单帧重生：帧 id + 本轮 op_id（帧身份计划 PR5）────────────────────────
  //
  // 重生走真实 useRegenerateFrame（只桩网络层）：请求头、重试规则、onMutate → 页面
  // 「点击即跟踪」都在被测路径里。页面只把「帧上 op_id 等于本轮」的终态当结案
  //（decideOpStep），提不提示按帧上的 regen_mode。

  /** 带稳定 id 的帧：重生按帧 id 寻址与跟踪（其余用例的夹具帧不带 id，断言保持不变）。 */
  const idFrame = (index: number, extra: Frame = {}): Frame =>
    mkFrame(index, { id: fid(index), ...extra });
  const regenButton = () => findButton(cardOf(container, 1), "重新生成配图");
  const requestKey = (i: number) =>
    h.regenRequests[i]?.headers.get("Idempotency-Key") ?? "";
  const noToast = () => {
    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
    expect(toast.warning).not.toHaveBeenCalled();
  };
  /** 本轮 running（与后端开轮同口径）：op / 轮次 / 模式；视觉轮次把 visual_committed 置 false。 */
  const runningOf = (opId: string, mode = "visual_only", round = 4) => ({
    regen_state: "running",
    regen_state_at: "2026-12-08T06:00:01Z",
    regen_op_id: opId,
    regen_round: round,
    regen_mode: mode,
    visual_committed: mode === "audio_only",
  });
  /** 本轮成功结束：帧上的 op / 轮次 / 模式不动，画面已提交。 */
  const doneOf = (opId: string, mode = "visual_only", round = 4) => ({
    ...runningOf(opId, mode, round),
    regen_state: "done",
    regen_state_at: "2026-12-08T06:00:30Z",
    regen_error: null,
    regen_failed_stage: null,
    visual_committed: true,
  });

  it("轮询条件是读缓存的 thunk：本页在等的重生、或分镜里有帧 running 时为真", async () => {
    setStatus("ready");
    setFrames([idFrame(0, AI_IMG)], { status: "ready" });
    await renderStoryboard();
    const pollNow = () => h.pollArgs[3] as () => boolean;
    const key = JSON.stringify(["videoStoryboard", "t1"]);
    h.cache[key] = { frames: [{ index: 0, regen_state: "running" }] };
    expect(pollNow()()).toBe(true);
    h.cache[key] = { frames: [{ index: 0, regen_state: "done" }] };
    expect(pollNow()()).toBe(false);
    // 点击即跟踪：POST 在途、缓存里帧仍空闲时也轮询
    h.onRegen = () => new Promise<Reply>(() => undefined);
    await click(regenButton());
    expect(pollNow()()).toBe(true);
  });

  it("点击即跟踪：202 后回读到的仍是上一轮的状态（op 不同）→ 按钮保持禁用、不结案；本轮 done 才提示一次", async () => {
    setStatus("ready");
    // 上一轮留下的终态：done、op = prev-0、第 3 轮
    const prevRound = {
      regen_state: "done",
      regen_state_at: "2026-12-08T05:00:00Z",
      regen_op_id: "prev-0",
      regen_round: 3,
      regen_mode: "visual_only",
      visual_committed: true,
    };
    setFrames([idFrame(0, { ...AI_IMG, ...prevRound })], { status: "ready" });
    await renderStoryboard();
    await click(regenButton());
    await flush(); // 202 started：op = 本次点击的 key、第 4 轮
    expect(requestKey(0)).toMatch(/^[A-Za-z0-9-]{1,64}$/);
    // 202 的失效回读落地：帧上还是上一轮的 done（op ≠ 本轮）→ 不结案，继续等
    setFrames([idFrame(0, { ...AI_IMG, ...prevRound })], { status: "ready" });
    await renderStoryboard();
    expect(regenButton().disabled).toBe(true);
    expect(findButton(cardOf(container, 1), "替换").disabled).toBe(true);
    noToast();
    // 本轮 running（op = 本 key）→ 仍在途
    setFrames([idFrame(0, { ...AI_IMG, ...runningOf(requestKey(0)) })], {
      status: "ready",
    });
    await renderStoryboard();
    expect(regenButton().disabled).toBe(true);
    // 本轮 done、画面已提交 → 提示一次并释放
    setFrames([idFrame(0, { ...AI_IMG, ...doneOf(requestKey(0)) })], {
      status: "ready",
    });
    await renderStoryboard();
    expect(toast.success).toHaveBeenCalledTimes(1);
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新");
    expect(regenButton().disabled).toBe(false);
    await renderStoryboard();
    expect(toast.success).toHaveBeenCalledTimes(1);
  });

  it("5xx 时用同一个 key 重试：两次 5xx 后 202 → 三次请求的 Idempotency-Key 相同，「已受理」只提示一次", async () => {
    setStatus("ready");
    setFrames([idFrame(0, AI_IMG)], { status: "ready" });
    await renderStoryboard();
    const answers = [
      reply(500, { detail: "boom" }),
      reply(502, { detail: "bad gateway" }),
    ];
    h.onRegen = (init?: RequestInit) =>
      Promise.resolve(
        answers.shift() ??
          reply(202, {
            status: "started",
            op_id: keyOf(init),
            round: 4,
            mode: "visual_only",
          }),
      );
    // 假时钟须在点击之前装好：第 1 次失败后的重试定时器才会排在假 setTimeout 上
    await withFakeTimers(async () => {
      await click(regenButton());
      await advance(1); // 第 1 次：500，1s 后重试
      await advance(1000); // 第 2 次：502，2s 后重试
      await advance(2000); // 第 3 次：202
      await advance(2);
    });
    await flush();
    expect(h.regenRequests).toHaveLength(3);
    expect(toast.error).not.toHaveBeenCalled();
    expect(toast.info).toHaveBeenCalledTimes(1);
    expect(
      h.regenRequests.map((r) => r.headers.get("Idempotency-Key")),
    ).toEqual([requestKey(0), requestKey(0), requestKey(0)]);
    expect(requestKey(0)).not.toBe("");
    for (const r of h.regenRequests)
      expect(r.headers.get("X-Frame-Id")).toBe(fid(0));
    expect(toast.info).toHaveBeenCalledWith("已受理，正在重新生成画面");
    // 结案盯的是这次点击的 op（= 那个 key）
    setFrames([idFrame(0, { ...AI_IMG, ...doneOf(requestKey(0)) })], {
      status: "ready",
    });
    await renderStoryboard();
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新");
  });

  it("重试用尽（4 次网络失败）→ 提示「网络异常，未能确认是否已提交」并释放；回读到该帧 running（op = 本 key）→ 接回，终态时提示", async () => {
    setStatus("ready");
    setFrames([idFrame(0, AI_IMG)], { status: "ready" });
    await renderStoryboard();
    h.onRegen = () => Promise.reject(new TypeError("Failed to fetch"));
    await withFakeTimers(async () => {
      await click(regenButton());
      await advance(1);
      for (const ms of [1000, 2000, 4000]) await advance(ms);
      await advance(2);
    });
    await flush();
    expect(h.regenRequests).toHaveLength(4);
    expect(toast.error).toHaveBeenCalledWith("网络异常，未能确认是否已提交");
    expect(regenButton().disabled).toBe(false);
    // 服务端其实已受理（代理丢了响应）：回读到 running、op = 本 key → 接回
    setFrames([idFrame(0, { ...AI_IMG, ...runningOf(requestKey(0)) })], {
      status: "ready",
    });
    await renderStoryboard();
    expect(regenButton().disabled).toBe(true);
    setFrames([idFrame(0, { ...AI_IMG, ...doneOf(requestKey(0)) })], {
      status: "ready",
    });
    await renderStoryboard();
    expect(toast.success).toHaveBeenCalledTimes(1);
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新");
  });

  it("同步 4xx（409）→ 不重试，释放并提示「重新生成失败：…」", async () => {
    setStatus("ready");
    setFrames([idFrame(0, AI_IMG)], { status: "ready" });
    await renderStoryboard();
    h.onRegen = () => Promise.resolve(reply(409, { detail: "任务正在渲染中" }));
    await click(regenButton());
    await flush();
    expect(h.regenRequests).toHaveLength(1);
    expect(toast.error).toHaveBeenCalledWith("重新生成失败：任务正在渲染中");
    expect(regenButton().disabled).toBe(false);
  });

  it("帧缺 id（composing 期打开的旧分镜）→ 不发请求，提示「分镜正在更新，请稍后再试」并重新拉取分镜", async () => {
    setStatus("ready");
    setFrames([idFrame(0, { ...AI_IMG, id: null })], { status: "ready" });
    await renderStoryboard();
    await click(regenButton());
    await flush();
    expect(h.regenRequests).toHaveLength(0);
    expect(toast.error).toHaveBeenCalledWith("分镜正在更新，请稍后再试");
    expect(h.invalidateQueries).toHaveBeenCalledWith({
      queryKey: ["videoStoryboard", "t1"],
    });
  });

  it("already_running：改盯他人在途的那一轮（op ≠ 本次点击的 key）→ 该轮画面提交后提示「画面已更新」", async () => {
    setStatus("ready");
    setFrames([idFrame(0, { ...AI_IMG, visual_committed: true })], {
      status: "ready",
    });
    await renderStoryboard();
    h.onRegen = () =>
      Promise.resolve(
        reply(202, {
          status: "already_running",
          op_id: "op-other",
          round: 6,
          mode: "visual_only",
        }),
      );
    await click(regenButton());
    await flush();
    expect(toast.info).toHaveBeenCalledWith("第 1 帧正在重新生成，等待完成");
    setFrames(
      [idFrame(0, { ...AI_IMG, ...runningOf("op-other", "visual_only", 6) })],
      {
        status: "ready",
      },
    );
    await renderStoryboard();
    expect(regenButton().disabled).toBe(true);
    noToast();
    setFrames(
      [idFrame(0, { ...AI_IMG, ...doneOf("op-other", "visual_only", 6) })],
      {
        status: "ready",
      },
    );
    await renderStoryboard();
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新");
    expect(regenButton().disabled).toBe(false);
  });

  it("already_running：他处的 audio_only 轮次 → 按该轮结案，但不提示（不冒「画面已更新」）", async () => {
    setStatus("ready");
    setFrames([idFrame(0, { ...AI_IMG, visual_committed: true })], {
      status: "ready",
    });
    await renderStoryboard();
    h.onRegen = () =>
      Promise.resolve(
        reply(202, {
          status: "already_running",
          op_id: "op-audio",
          round: 6,
          mode: "audio_only",
        }),
      );
    await click(regenButton());
    await flush();
    setFrames(
      [idFrame(0, { ...AI_IMG, ...runningOf("op-audio", "audio_only", 6) })],
      {
        status: "ready",
      },
    );
    await renderStoryboard();
    setFrames(
      [idFrame(0, { ...AI_IMG, ...doneOf("op-audio", "audio_only", 6) })],
      {
        status: "ready",
      },
    );
    await renderStoryboard();
    noToast();
    expect(regenButton().disabled).toBe(false);
  });

  it("对他人的 running 接回：刷新后帧仍在 running（有 op）→ 按帧上的 op 跟踪，本轮 done 提示一次", async () => {
    setStatus("ready");
    setFrames(
      [idFrame(0, { ...AI_IMG, ...runningOf("op-b", "visual_only", 5) })],
      {
        status: "ready",
      },
    );
    await renderStoryboard();
    expect(regenButton().disabled).toBe(true);
    setFrames(
      [idFrame(0, { ...AI_IMG, ...doneOf("op-b", "visual_only", 5) })],
      {
        status: "ready",
      },
    );
    await renderStoryboard();
    expect(toast.success).toHaveBeenCalledTimes(1);
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新");
    expect(regenButton().disabled).toBe(false);
    await renderStoryboard();
    expect(toast.success).toHaveBeenCalledTimes(1);
  });

  it("部署前遗留的 running（没有 op_id）→ 不接回：终态到达不提示", async () => {
    setStatus("ready");
    setFrames(
      [
        idFrame(0, {
          ...AI_IMG,
          regen_state: "running",
          regen_state_at: "2026-12-08T06:00:01Z",
          // 画面轮次：后端写 running 时同次写 false——提交画面后翻成 true
          visual_committed: false,
        }),
      ],
      { status: "ready" },
    );
    await renderStoryboard();
    setFrames(
      [
        idFrame(0, {
          ...AI_IMG,
          regen_state: "done",
          regen_state_at: "2026-12-08T06:00:30Z",
          visual_committed: true,
        }),
      ],
      { status: "ready" },
    );
    await renderStoryboard();
    // 没有 op 可认：不再靠「visual_committed 翻转」推断这一轮更新了画面
    noToast();
  });

  it("接回后帧上已是更新的一轮（round 更大、op 不同）→ 静默收口，不拿别轮的终态提示", async () => {
    setStatus("ready");
    setFrames(
      [idFrame(0, { ...AI_IMG, ...runningOf("op-b", "visual_only", 5) })],
      {
        status: "ready",
      },
    );
    await renderStoryboard();
    // 这一轮之后又开了第 6 轮并结束（画面已提交）
    setFrames(
      [idFrame(0, { ...AI_IMG, ...doneOf("op-c", "visual_only", 6) })],
      {
        status: "ready",
      },
    );
    await renderStoryboard();
    noToast();
    expect(regenButton().disabled).toBe(false);
  });

  it("他处的 audio_only 轮次（regen_mode）：即使 visual_committed 跨轮次残留为 true，也不提示「画面已更新」", async () => {
    setStatus("ready");
    setFrames(
      [idFrame(0, { ...AI_IMG, ...runningOf("op-audio", "audio_only", 5) })],
      {
        status: "ready",
      },
    );
    await renderStoryboard();
    setFrames(
      [idFrame(0, { ...AI_IMG, ...doneOf("op-audio", "audio_only", 5) })],
      {
        status: "ready",
      },
    );
    await renderStoryboard();
    noToast();
  });

  it("帧上没有 regen_mode（部署前开的轮）：done 不冒「画面已更新」", async () => {
    setStatus("ready");
    const noMode = { regen_op_id: "op-old", regen_round: 2 };
    setFrames(
      [
        idFrame(0, {
          ...AI_IMG,
          ...noMode,
          regen_state: "running",
          regen_state_at: "2026-12-08T06:00:01Z",
          visual_committed: false,
        }),
      ],
      { status: "ready" },
    );
    await renderStoryboard();
    setFrames(
      [
        idFrame(0, {
          ...AI_IMG,
          ...noMode,
          regen_state: "done",
          regen_state_at: "2026-12-08T06:00:30Z",
          visual_committed: true,
        }),
      ],
      { status: "ready" },
    );
    await renderStoryboard();
    noToast();
  });

  it("本轮在画面阶段失败（画面未提交）→ 提示失败原因", async () => {
    setStatus("ready");
    setFrames(
      [idFrame(0, { ...AI_IMG, ...runningOf("op-b", "visual_only", 5) })],
      {
        status: "ready",
      },
    );
    await renderStoryboard();
    setFrames(
      [
        idFrame(0, {
          ...AI_IMG,
          ...runningOf("op-b", "visual_only", 5),
          regen_state: "error",
          regen_state_at: "2026-12-08T06:00:30Z",
          regen_error: "第 1 镜画面重生失败：x",
          regen_failed_stage: "visual",
        }),
      ],
      { status: "ready" },
    );
    await renderStoryboard();
    expect(toast.error).toHaveBeenCalledTimes(1);
    expect(toast.error).toHaveBeenCalledWith(
      "帧 1 重新生成失败：第 1 镜画面重生失败：x",
    );
    expect(regenButton().disabled).toBe(false);
  });

  it("本轮画面已提交、后续阶段失败 → warning「画面已更新，但配音/字幕阶段失败：…」", async () => {
    setStatus("ready");
    setFrames([idFrame(0, { ...AI_IMG, ...runningOf("op-b", "all", 5) })], {
      status: "ready",
    });
    await renderStoryboard();
    setFrames(
      [
        idFrame(0, {
          ...AI_IMG,
          ...runningOf("op-b", "all", 5),
          regen_state: "error",
          regen_state_at: "2026-12-08T06:00:30Z",
          regen_error: "配音失败",
          regen_failed_stage: "tts",
          visual_committed: true,
        }),
      ],
      { status: "ready" },
    );
    await renderStoryboard();
    expect(toast.warning).toHaveBeenCalledTimes(1);
    expect(toast.warning).toHaveBeenCalledWith(
      "帧 1 画面已更新，但配音/字幕阶段失败：配音失败",
    );
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("在途期间目标帧被删 → 静默收口", async () => {
    setStatus("ready");
    setFrames(
      [
        idFrame(0, { ...AI_IMG, ...runningOf("op-b", "visual_only", 5) }),
        idFrame(1, AI_IMG),
      ],
      { status: "ready" },
    );
    await renderStoryboard();
    setFrames([idFrame(1, AI_IMG)], { status: "ready" });
    await renderStoryboard();
    noToast();
  });

  it("本轮状态被清空（放弃重生 / 上传）：静默收口；之后别的轮次结束不误弹", async () => {
    setStatus("ready");
    setFrames([idFrame(0, AI_IMG)], { status: "ready" });
    await renderStoryboard();
    await click(regenButton());
    await flush();
    expect(regenButton().disabled).toBe(true);
    // 帧上仍记着本轮的 op，但状态被清空
    setFrames(
      [
        idFrame(0, {
          ...AI_IMG,
          regen_op_id: requestKey(0),
          regen_round: 4,
          regen_mode: "visual_only",
        }),
      ],
      { status: "ready" },
    );
    await renderStoryboard();
    noToast();
    expect(regenButton().disabled).toBe(false);
    // 之后他处对该帧开了一轮画面重生并结束
    setFrames(
      [idFrame(0, { ...AI_IMG, ...doneOf("op-later", "visual_only", 5) })],
      {
        status: "ready",
      },
    );
    await renderStoryboard();
    noToast();
  });

  it("超 5 分钟仍无结论 → 释放（按钮恢复可点），本页不提示；终态到达仍提示一次", async () => {
    setStatus("ready");
    setFrames([idFrame(0, AI_IMG)], { status: "ready" });
    await renderStoryboard();
    // 5s 本地时钟要建在假 setInterval 上：点击也在假时钟段里
    await withFakeClock(async () => {
      await click(regenButton());
      await advance(1); // 202 started
      expect(regenButton().disabled).toBe(true);
      // 服务端一直没把这一轮写到帧上（回读始终空闲）：5 分钟之前仍在跟踪
      await advance(290_000);
      expect(regenButton().disabled).toBe(true);
      noToast();
      await advance(20_000); // 越过 5 分钟（超时由 5s 时钟拍驱动）
    });
    expect(regenButton().disabled).toBe(false);
    noToast();
    setFrames([idFrame(0, { ...AI_IMG, ...runningOf(requestKey(0)) })], {
      status: "ready",
    });
    await renderStoryboard();
    setFrames([idFrame(0, { ...AI_IMG, ...doneOf(requestKey(0)) })], {
      status: "ready",
    });
    await renderStoryboard();
    expect(toast.success).toHaveBeenCalledTimes(1);
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新");
  });

  it("批量重生配音在途（storyboard.audio_regen_running，M9 改读实时字段）：不接回逐帧 running，终态不提示；标志为 false 时照常接回并提示", async () => {
    setStatus("ready");
    // task payload 不带标志：真实页面 task 查询拿到一次即 enabled:false，payload 里的标志被冻结——
    // 批量配音结束后才打开分镜页的话，读 payload 永远是「不在途」
    setFrames(
      [idFrame(0, { ...AI_IMG, ...runningOf("op-b", "visual_only", 5) })],
      {
        status: "ready",
        audio_regen_running: true,
      },
    );
    await renderStoryboard();
    setFrames(
      [idFrame(0, { ...AI_IMG, ...doneOf("op-b", "visual_only", 5) })],
      {
        status: "ready",
        audio_regen_running: true,
      },
    );
    await renderStoryboard();
    noToast();
    // 标志翻 false（批量结束，轮询读到的实时值）：同一段 running → done 照常接回并提示
    setFrames(
      [idFrame(0, { ...AI_IMG, ...runningOf("op-c", "visual_only", 6) })],
      {
        status: "ready",
        audio_regen_running: false,
      },
    );
    await renderStoryboard();
    setFrames(
      [idFrame(0, { ...AI_IMG, ...doneOf("op-c", "visual_only", 6) })],
      {
        status: "ready",
        audio_regen_running: false,
      },
    );
    await renderStoryboard();
    expect(toast.success).toHaveBeenCalledTimes(1);
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新");
  });

  it("批量配音进行中点「重新生成」（排进队列，round 为 null）：该帧轮到并结束后按那一轮结案，纯配音轮次不提示", async () => {
    setStatus("ready");
    setFrames([idFrame(0, AI_IMG)], {
      status: "ready",
      audio_regen_running: true,
    });
    await renderStoryboard();
    h.onRegen = () =>
      Promise.resolve(
        reply(202, {
          status: "already_running",
          op_id: "op-batch",
          round: null,
          mode: "audio_only",
        }),
      );
    await click(regenButton());
    await flush();
    expect(toast.info).toHaveBeenCalledWith("第 1 帧正在重新生成，等待完成");
    // 轮到这一帧：running、op = 批量配音那一轮的 op
    setFrames(
      [idFrame(0, { ...AI_IMG, ...runningOf("op-batch", "audio_only", 7) })],
      {
        status: "ready",
        audio_regen_running: true,
      },
    );
    await renderStoryboard();
    expect(regenButton().disabled).toBe(true);
    setFrames(
      [idFrame(0, { ...AI_IMG, ...doneOf("op-batch", "audio_only", 7) })],
      {
        status: "ready",
        audio_regen_running: true,
      },
    );
    await renderStoryboard();
    noToast();
    expect(regenButton().disabled).toBe(false);
  });

  it("批量配音排队的那一帧本地超时后仍继续轮询：轮到并结束的那一轮照常结案（PR #104 评审第 1 轮）", async () => {
    setStatus("ready");
    setFrames([idFrame(0, AI_IMG)], {
      status: "ready",
      audio_regen_running: true,
    });
    await renderStoryboard();
    const pollNow = () => h.pollArgs[3] as () => boolean;
    // 真 React Query 的缓存里就是最近一次 GET 的原始分镜（select 恒等）；thunk 从缓存读批量配音标志
    h.cache[JSON.stringify(["videoStoryboard", "t1"])] = h.storyboard.data;
    h.onRegen = () =>
      Promise.resolve(
        reply(202, {
          status: "already_running",
          op_id: "op-batch",
          round: null,
          mode: "all",
        }),
      );
    await withFakeClock(async () => {
      await click(regenButton());
      await advance(1); // 202 already_running：排进批量配音的队列
      await advance(310_000); // 排队超过 5 分钟：释放转圈，条目保留
    });
    expect(regenButton().disabled).toBe(false);
    // 缓存里此刻没有 running 帧（上一帧已结束、这一帧还没轮到）：只看 hasRunningRegen 会在这里停轮询，
    // 之后服务端写入的终态就观察不到。批量配音仍在进行、跟踪项还保留 → 继续轮询
    expect(pollNow()()).toBe(true);

    // 轮到这一帧：running → done（画面轮次）
    setFrames([idFrame(0, { ...AI_IMG, ...runningOf("op-batch", "all", 7) })], {
      status: "ready",
      audio_regen_running: true,
    });
    await renderStoryboard();
    setFrames([idFrame(0, { ...AI_IMG, ...doneOf("op-batch", "all", 7) })], {
      status: "ready",
      audio_regen_running: true,
    });
    await renderStoryboard();
    expect(toast.success).toHaveBeenCalledTimes(1);
    expect(toast.success).toHaveBeenCalledWith("帧 1 画面已更新");
    // 结案后跟踪项已删：批量标志仍在（后端还在 concat / LLM 分段 / 写 SRT）→ 继续轮询到标志转 false（N-1）
    expect(pollNow()()).toBe(true);
    h.cache[JSON.stringify(["videoStoryboard", "t1"])] = {
      ...h.storyboard.data!,
      audio_regen_running: false,
    };
    expect(pollNow()()).toBe(false);
  });

  it("N-1 批量配音标志单独维持轮询：无跟踪项、无 running 帧时仍轮询到标志转 false（否则本页 batchAudioRunning 停在 true）", async () => {
    setStatus("ready");
    setFrames([idFrame(0, AI_IMG)], {
      status: "ready",
      audio_regen_running: true,
    });
    await renderStoryboard();
    const pollNow = () => h.pollArgs[3] as () => boolean;
    const key = JSON.stringify(["videoStoryboard", "t1"]);
    // 全帧已结案、本页没有跟踪项：只剩标志在维持轮询（后端清标志前本页读不到 false）
    h.cache[key] = {
      frames: [{ index: 0, regen_state: "done" }],
      audio_regen_running: true,
    };
    expect(pollNow()()).toBe(true);
    h.cache[key] = {
      frames: [{ index: 0, regen_state: "done" }],
      audio_regen_running: false,
    };
    expect(pollNow()()).toBe(false);
  });

  it("「插入帧」→ useAddFrame.mutate({})", async () => {
    setFrames([mkFrame(0)]);
    await renderStoryboard();
    await click(findButton(container, "插入帧"));
    expect(h.addFrameMutate).toHaveBeenCalledWith({});
  });

  it("头部动作门控：非 draft 禁用「重新解析/开始渲染」", async () => {
    setStatus("ready");
    setFrames([mkFrame(0)]);
    await renderStoryboard();
    expect(findButton(container, "重新解析").disabled).toBe(true);
    expect(findButton(container, "开始渲染").disabled).toBe(true);
  });

  // ── 素材区门控（图槽/VideoClipPage）────────────────────────────────────

  it("素材区门控：图槽版式出配图区、VideoClipPage 出视频区、ConceptPage 无素材区；accept 按槽位分流", async () => {
    setStatus("ready");
    setFrames([
      mkFrame(0, { layout: "ImageTextLeft" }),
      mkFrame(1, { layout: "VideoClipPage" }),
      mkFrame(2, { layout: "ConceptPage" }),
    ]);
    await renderStoryboard();

    const imgCard = cardOf(container, 1);
    const videoCard = cardOf(container, 2);
    const conceptCard = cardOf(container, 3);
    expect(imgCard.textContent).toContain("配图素材");
    expect(videoCard.textContent).toContain("视频素材");
    expect(conceptCard.textContent).not.toContain("素材");
    expect(
      imgCard.querySelector("input[type=file]")?.getAttribute("accept"),
    ).toBe("image/jpeg,image/png,image/webp");
    expect(
      videoCard.querySelector("input[type=file]")?.getAttribute("accept"),
    ).toBe("video/mp4,video/webm");
  });

  it("嵌入/上传帧（visuals/embedded/、visuals/frame_）：只提供替换，不提供重新生成（P6/B2）", async () => {
    setStatus("ready");
    setFrames([
      mkFrame(0, {
        layout: "ImageTextLeft",
        local_visual_path: "visuals/embedded/img_1.png",
      }),
      mkFrame(1, {
        layout: "ImageTextLeft",
        local_visual_path: "visuals/frame_0007.png",
      }),
    ]);
    await renderStoryboard();
    for (const n of [1, 2]) {
      const card = cardOf(container, n);
      expect(card.textContent).toContain(
        "嵌入/上传素材：不支持「重新生成」，可替换。",
      );
      expect(
        Array.from(card.querySelectorAll("button")).some((b) =>
          b.textContent?.includes("重新生成配图"),
        ),
      ).toBe(false);
      findButton(card, "替换");
    }
  });

  it("AI 本地产物（visuals/img_）不是用户素材：ready 态保留「重新生成配图」→ visual_only", async () => {
    setStatus("ready");
    setFrames([
      mkFrame(0, {
        id: fid(0),
        layout: "ImageTextLeft",
        local_visual_path: "visuals/img_0003.png",
        visual_source: "ai_image",
        image_prompt: "示意图",
      }),
    ]);
    await renderStoryboard();
    const card = cardOf(container, 1);
    expect(card.textContent).not.toContain("嵌入/上传素材");
    await click(findButton(card, "重新生成配图"));
    await flush();
    // 帧身份计划 PR5：请求带帧 id 与本次点击的 op id，模式固定 visual_only
    expect(h.regenRequests).toHaveLength(1);
    expect(h.regenRequests[0]?.headers.get("X-Frame-Id")).toBe(fid(0));
    expect(h.regenRequests[0]?.headers.get("Idempotency-Key")).toMatch(
      /^[A-Za-z0-9-]{1,64}$/,
    );
    expect(h.regenRequests[0]?.body).toEqual({ mode: "visual_only" });
  });

  it("「重新生成」入口仅 ready/failed：draft 态即使 AI 素材帧也不显示", async () => {
    setFrames([
      mkFrame(0, {
        layout: "ImageTextLeft",
        local_visual_path: "visuals/img_0003.png",
      }),
    ]);
    await renderStoryboard();
    expect(cardOf(container, 1).textContent).not.toContain("重新生成配图");
  });

  it("无素材帧：「生成配图」按 prompt 门控；点击开启 ai_image 源；已开启可取消（清源）", async () => {
    setFrames([
      mkFrame(0, { layout: "ImageTextLeft" }),
      mkFrame(1, { layout: "ImageTextLeft", image_prompt: "架构图" }),
      mkFrame(2, {
        layout: "ImageTextLeft",
        image_prompt: "架构图",
        visual_source: "ai_image",
      }),
    ]);
    await renderStoryboard();

    const gated = findButton(cardOf(container, 1), "生成配图");
    expect(gated.disabled).toBe(true);
    expect(gated.title).toBe("请先填写配图描述");

    await click(findButton(cardOf(container, 2), "生成配图"));
    // 素材区合并批：AI 开启 toast 统一挂 onSuccess（修前 fire-and-forget，
    // 开启失败也误报「已开启」）——调用带第二参 options。
    expect(h.updateFrameMutate).toHaveBeenCalledWith(
      {
        frameIndex: 1,
        updates: { visual_source: "ai_image" },
      },
      expect.objectContaining({ onSuccess: expect.any(Function) }),
    );

    const enabledCard = cardOf(container, 3);
    expect(enabledCard.textContent).toContain("已开启 AI 生成（渲染时生成）");
    await click(findButton(enabledCard, "取消"));
    expect(h.updateFrameMutate).toHaveBeenCalledWith({
      frameIndex: 2,
      updates: { visual_source: null },
    });
  });

  it("VideoClipPage：「AI 生成视频」开启 ai_video 源", async () => {
    setFrames([mkFrame(0, { layout: "VideoClipPage", image_prompt: "运镜" })]);
    await renderStoryboard();
    await click(findButton(cardOf(container, 1), "AI 生成视频"));
    expect(h.updateFrameMutate).toHaveBeenCalledWith(
      {
        frameIndex: 0,
        updates: { visual_source: "ai_video" },
      },
      expect.objectContaining({ onSuccess: expect.any(Function) }),
    );
  });

  it("上传素材：选文件 → useUploadFrameVisual({frameIndex, file})", async () => {
    setFrames([mkFrame(0, { layout: "ImageTextLeft" })]);
    await renderStoryboard();
    const input = cardOf(container, 1).querySelector<HTMLInputElement>(
      "input[type=file]",
    );
    if (!input) throw new Error("file input missing");
    const file = new File([new Uint8Array(8)], "p.png", { type: "image/png" });
    Object.defineProperty(input, "files", {
      value: [file],
      configurable: true,
    });
    await act(async () => {
      input.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(h.uploadMutate).toHaveBeenCalledTimes(1);
    expect(h.uploadMutate.mock.calls[0]?.[0]).toEqual({ frameIndex: 0, file });
  });

  it("配图描述失焦保存（M8：onChange 不逐键发 PUT）", async () => {
    setFrames([mkFrame(0, { layout: "ImageTextLeft", image_prompt: "旧词" })]);
    await renderStoryboard();
    const ta = cardOf(container, 1).querySelector<HTMLTextAreaElement>(
      "textarea[placeholder*='示意图']",
    );
    if (!ta) throw new Error("prompt textarea missing");
    await changeInput(ta, "新词");
    expect(h.updateFrameMutate).not.toHaveBeenCalled();
    await act(async () => {
      ta.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
    });
    expect(h.updateFrameMutate).toHaveBeenCalledWith({
      frameIndex: 0,
      updates: { image_prompt: "新词" },
    });
  });

  // ── 版式切换 ──────────────────────────────────────────────────────────

  it("版式切换：下拉 = 自动 + 19 版式；切换发 useUpdateFrameLayout，「自动」发 null", async () => {
    setFrames([mkFrame(0, { layout: "ConceptPage" })]);
    await renderStoryboard();
    const sel = cardOf(container, 1).querySelector("select");
    if (!sel) throw new Error("layout select missing");
    expect(sel.options).toHaveLength(20);
    expect(sel.value).toBe("ConceptPage");

    await changeSelect(sel, "VideoClipPage");
    expect(h.updateLayoutMutate).toHaveBeenCalledWith({
      frameIndex: 0,
      layout: "VideoClipPage",
    });
    await changeSelect(sel, "__auto__");
    expect(h.updateLayoutMutate).toHaveBeenCalledWith({
      frameIndex: 0,
      layout: null,
    });
  });

  // ── 结构化内容表单（schema 驱动）───────────────────────────────────────

  it("schema 字段渲染 + label 关联（DSN-007）；编辑 → dirty → 保存 payload 剔除空值", async () => {
    setFrames([
      mkFrame(0, {
        layout: "ConceptPage",
        layout_content: { title: "旧标题", bullets: ["要点一", "要点二"] },
      }),
    ]);
    await renderStoryboard();
    const card = cardOf(container, 1);
    expect(
      card.querySelector('label[for="frame-content-title"]')?.textContent,
    ).toBe("标题");
    const title = card.querySelector<HTMLInputElement>("#frame-content-title");
    if (!title) throw new Error("title input missing");
    // m14：dirty 派生——未改时禁存
    expect(findButton(card, "保存画面内容").disabled).toBe(true);

    await changeInput(title, "新标题");
    expect(findButton(card, "保存画面内容").disabled).toBe(false);
    await click(findButton(card, "保存画面内容"));
    expect(h.updateFrameMutate).toHaveBeenCalledWith(
      {
        frameIndex: 0,
        // kicker/lead 未填 → 从 payload 剔除；已填字段整包写回
        updates: {
          layout_content: { title: "新标题", bullets: ["要点一", "要点二"] },
        },
      },
      expect.anything(),
    );
  });

  it("number 档：保存统一 Number 化；清空即「未设置」（m13，不落 NaN）", async () => {
    setFrames([
      mkFrame(0, {
        layout: "OutlinePage",
        layout_content: { title: "大纲", currentChapter: 0 },
      }),
    ]);
    await renderStoryboard();
    const card = cardOf(container, 1);
    const num = card.querySelector<HTMLInputElement>(
      "#frame-content-currentChapter",
    );
    if (!num) throw new Error("number input missing");
    expect(num.type).toBe("number");

    await changeInput(num, "2");
    await click(findButton(card, "保存画面内容"));
    const first = h.updateFrameMutate.mock.calls[0]?.[0] as {
      updates: { layout_content: Record<string, unknown> };
    };
    expect(first.updates.layout_content.currentChapter).toBe(2);

    await changeInput(num, "");
    await click(findButton(card, "保存画面内容"));
    const second = h.updateFrameMutate.mock.calls[1]?.[0] as {
      updates: { layout_content: Record<string, unknown> };
    };
    expect(second.updates.layout_content).toEqual({ title: "大纲" });
  });

  it("全空保存 → layout_content=null（回确定性推导）", async () => {
    setFrames([
      mkFrame(0, { layout: "ConceptPage", layout_content: { title: "x" } }),
    ]);
    await renderStoryboard();
    const card = cardOf(container, 1);
    const title = card.querySelector<HTMLInputElement>("#frame-content-title");
    if (!title) throw new Error("title input missing");
    await changeInput(title, "");
    await click(findButton(card, "保存画面内容"));
    expect(h.updateFrameMutate).toHaveBeenCalledWith(
      { frameIndex: 0, updates: { layout_content: null } },
      expect.anything(),
    );
  });

  it("list 档：每行一条（trim + 滤空行）", async () => {
    setFrames([
      mkFrame(0, {
        layout: "ConceptPage",
        layout_content: { title: "t", bullets: ["甲"] },
      }),
    ]);
    await renderStoryboard();
    const card = cardOf(container, 1);
    const ta = card.querySelector<HTMLTextAreaElement>(
      'textarea[placeholder="每行一个条目"]',
    );
    if (!ta) throw new Error("list textarea missing");
    expect(ta.value).toBe("甲");
    await changeInput(ta, "一\n\n 二 \n三");
    await click(findButton(card, "保存画面内容"));
    const payload = h.updateFrameMutate.mock.calls[0]?.[0] as {
      updates: { layout_content: Record<string, unknown> };
    };
    expect(payload.updates.layout_content.bullets).toEqual(["一", "二", "三"]);
  });

  it("复合行编辑器（options）：删除唯一行后保存，该字段从 payload 剔除", async () => {
    setFrames([
      mkFrame(0, {
        layout: "QuizPage",
        layout_content: {
          question: "Q？",
          options: [{ key: "A", text: "甲" }],
        },
      }),
    ]);
    await renderStoryboard();
    const card = cardOf(container, 1);
    expect(card.querySelector('input[placeholder="选项键"]')).toBeTruthy();
    const delRow = card.querySelector<HTMLButtonElement>(
      'button[aria-label="删除第1行"]',
    );
    if (!delRow) throw new Error("row delete button missing");
    await click(delRow);
    await click(findButton(card, "保存画面内容"));
    expect(h.updateFrameMutate.mock.calls[0]?.[0]).toEqual({
      frameIndex: 0,
      updates: { layout_content: { question: "Q？" } },
    });
  });

  // ── 旁白与试听 ────────────────────────────────────────────────────────

  it("旁白：未改/全空白禁存；保存发 trim 后的 narration", async () => {
    // CoverPage 无 textarea 型内容字段——卡内唯一 textarea 即旁白
    setFrames([mkFrame(0, { layout: "CoverPage", narration: "原始旁白" })]);
    await renderStoryboard();
    const card = cardOf(container, 1);
    const ta = card.querySelector("textarea");
    if (!ta) throw new Error("narration textarea missing");
    expect(findButton(card, "保存旁白").disabled).toBe(true);

    await changeInput(ta, "  新旁白  ");
    expect(findButton(card, "保存旁白").disabled).toBe(false);
    await click(findButton(card, "保存旁白"));
    expect(h.updateFrameMutate).toHaveBeenCalledWith(
      { frameIndex: 0, updates: { narration: "新旁白" } },
      expect.anything(),
    );

    await changeInput(ta, "   ");
    expect(findButton(card, "保存旁白").disabled).toBe(true);
  });

  it("试听按钮：audio URL 携带任务 updated_at 缓存版本（m12 防旧缓冲）", async () => {
    setFrames([mkFrame(0)]);
    await renderStoryboard();
    const audio = cardOf(container, 1).querySelector("audio");
    expect(audio?.getAttribute("src")).toBe(
      "/api/video/tasks/t1/audio?frame=0&v=v1",
    );
  });

  // ── draft 重排（D2/M3）────────────────────────────────────────────────

  it("draft 平铺：↑↓ 发 insert-before 语义（下移 index+2），首尾边界禁用", async () => {
    setFrames([mkFrame(0), mkFrame(1), mkFrame(2)]);
    await renderStoryboard();
    expect(
      container.querySelectorAll('span[title="拖拽调整帧顺序"]'),
    ).toHaveLength(3);
    expect(container.textContent).toContain("草稿态可拖拽");

    const firstCard = cardOf(container, 1);
    expect(iconButton(firstCard, "lucide-chevron-up").disabled).toBe(true);
    await click(iconButton(firstCard, "lucide-chevron-down"));
    // insert-before 语义：下移须发 index+2（发 index+1 会插回原位恒 no-op）
    expect(h.reorderMutate).toHaveBeenCalledWith({ fromIndex: 0, toIndex: 2 });

    await click(iconButton(cardOf(container, 2), "lucide-chevron-up"));
    expect(h.reorderMutate).toHaveBeenCalledWith({ fromIndex: 1, toIndex: 0 });

    expect(
      iconButton(cardOf(container, 3), "lucide-chevron-down").disabled,
    ).toBe(true);
  });

  it("ready 态：无拖拽手柄、无 ↑↓；删除帧仍可用", async () => {
    setStatus("ready");
    setFrames([mkFrame(0), mkFrame(1)]);
    await renderStoryboard();
    expect(
      container.querySelectorAll('span[title="拖拽调整帧顺序"]'),
    ).toHaveLength(0);
    expect(
      Array.from(container.querySelectorAll("button")).some((b) =>
        b.innerHTML.includes("lucide-chevron-up"),
      ),
    ).toBe(false);
    expect(container.textContent).not.toContain("草稿态可拖拽");

    await click(findButton(cardOf(container, 2), "删除帧"));
    expect(h.deleteFrameMutate).toHaveBeenCalledWith({
      frameIndex: 1,
      frameId: undefined,
    });
  });

  it("单帧 draft：不可重排（无手柄/↑↓）", async () => {
    setFrames([mkFrame(0)]);
    await renderStoryboard();
    expect(
      container.querySelectorAll('span[title="拖拽调整帧顺序"]'),
    ).toHaveLength(0);
    expect(
      Array.from(container.querySelectorAll("button")).some((b) =>
        b.innerHTML.includes("lucide-chevron-up"),
      ),
    ).toBe(false);
  });

  it("分组视图：组锚点导航 + 组边界禁用跨组 ↓（M3）+ 折叠组不渲染帧卡", async () => {
    setFrames([mkFrame(0), mkFrame(1), mkFrame(2), mkFrame(3)], {
      scene_groups: [
        { index: 0, title: "第一章", frame_indices: [0, 1] },
        { index: 1, title: "第二章", frame_indices: [2, 3] },
      ],
    });
    await renderStoryboard();

    expect(
      container.querySelector('a[href="#course-group-0"]')?.textContent,
    ).toBe("第一章");
    expect(
      container.querySelector('a[href="#course-group-1"]')?.textContent,
    ).toBe("第二章");
    // 默认只展开第一组
    expect(container.textContent).toContain("帧 1");
    expect(container.textContent).toContain("帧 2");
    expect(container.textContent).not.toContain("帧 3");
    // 分组模式不提供拖拽手柄（sortable 仅平铺 draft）
    expect(
      container.querySelectorAll('span[title="拖拽调整帧顺序"]'),
    ).toHaveLength(0);

    // 组边界：帧 2 的下一帧属第二章 → ↓ 禁用且带原因提示
    const boundaryDown = iconButton(
      cardOf(container, 2),
      "lucide-chevron-down",
    );
    expect(boundaryDown.disabled).toBe(true);
    expect(boundaryDown.title).toContain("下一帧属其他章节");
    // 组内可移：帧 1 ↓ 照常发 insert-before
    await click(iconButton(cardOf(container, 1), "lucide-chevron-down"));
    expect(h.reorderMutate).toHaveBeenCalledWith({ fromIndex: 0, toIndex: 2 });

    // 展开第二组 → 帧 3 渲染
    await click(findButton(container, "第二章"));
    expect(container.textContent).toContain("帧 3");
  });

  // ── 渲染确认弹层（决策 16 + m8 计数口径）───────────────────────────────

  it("渲染确认：「将生成」计数与后端四条件对齐；占位帧明示；确认 → renderFromDraft + 跳详情页", async () => {
    setFrames([
      // 计入配图：图槽 + ai_image + prompt + 无素材
      mkFrame(0, {
        layout: "ImageTextLeft",
        visual_source: "ai_image",
        image_prompt: "图",
      }),
      // 不计入：已有 AI 本地产物
      mkFrame(1, {
        layout: "ImageTextRight",
        visual_source: "ai_image",
        image_prompt: "图",
        local_visual_path: "visuals/img_0001.png",
      }),
      // 配图占位：有 prompt 但未开源 → 渲染不会生成（第 3 帧）
      mkFrame(2, { layout: "QuotePage", image_prompt: "图" }),
      // 计入视频：VideoClipPage + ai_video + prompt + 无素材
      mkFrame(3, {
        layout: "VideoClipPage",
        visual_source: "ai_video",
        image_prompt: "片",
      }),
      // 视频占位：残留 ai_image 源不匹配视频槽（第 5 帧）
      mkFrame(4, {
        layout: "VideoClipPage",
        visual_source: "ai_image",
        image_prompt: "片",
      }),
      // 非槽版式：不进任何统计
      mkFrame(5, { layout: "ConceptPage" }),
    ]);
    await renderStoryboard();

    await click(findButton(container, "开始渲染"));
    expect(h.renderMutate).not.toHaveBeenCalled(); // 确认前零副作用
    const body = document.body.textContent ?? "";
    expect(body).toContain("槽位配图生成（1 张）");
    expect(body).toContain("AI 视频生成（1 段，约 2 分钟）");
    expect(body).toMatch(/1 帧无配图（第\s*3\s*帧）/);
    expect(body).toMatch(/1 帧无视频（第\s*5\s*帧）/);

    h.renderMutate.mockImplementationOnce(
      (_v: unknown, opts?: { onSuccess?: () => void }) => opts?.onSuccess?.(),
    );
    await click(findButton(document.body, "仍要渲染"));
    expect(h.renderMutate).toHaveBeenCalledTimes(1);
    expect(h.routerPush).toHaveBeenCalledWith("/workspace/video-gen/t1");
  });

  // ── 重新解析（决策 15 + m12 定向失效）──────────────────────────────────

  it("重新解析：选档 + 二次确认 → reparseCourseStoryboard(rewrite) + 限定 key 失效", async () => {
    setFrames([mkFrame(0)]);
    await renderStoryboard();

    await click(findButton(container, "重新解析"));
    expect(document.body.textContent).toContain("重新解析课程脚本");
    expect(h.reparseCourseStoryboard).not.toHaveBeenCalled();

    const radios = Array.from(
      document.querySelectorAll<HTMLInputElement>('input[name="reparse-mode"]'),
    );
    expect(radios).toHaveLength(2);
    await click(radios[1]!); // AI 改写
    await click(findButton(document.body, "下一步"));
    expect(document.body.textContent).toContain("将以「改写」档重新解析");

    await click(findButton(document.body, "确认重新解析"));
    expect(h.reparseCourseStoryboard).toHaveBeenCalledWith("t1", "rewrite");
    // m12：限定 query key——无参 invalidateQueries 全量失效的回归护栏
    expect(h.invalidateQueries).toHaveBeenCalledTimes(2);
    expect(h.invalidateQueries).toHaveBeenCalledWith({
      queryKey: ["videoStoryboard", "t1"],
    });
    expect(h.invalidateQueries).toHaveBeenCalledWith({
      queryKey: ["videoTasks", "t1"],
    });
  });
});
