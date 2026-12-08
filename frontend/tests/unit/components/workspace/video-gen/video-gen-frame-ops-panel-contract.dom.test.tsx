/**
 * 真实 FrameOpsPanel + 真实 useRegenerateFrame：父组件回调的返回值（false = 父组件已不再跟踪该帧）必须原样到达 hook。
 *
 * 2026-12-07 加固批把 `onSyncError` / `onAccepted` / `onUnconfirmed` 的返回值接进了 hook（false → 跳过该次 toast），
 * 但面板到 hook 之间是「包装箭头的隐式返回」，TypeScript 看不见：谁把箭头改成块体，返回值静默变 undefined、
 * 守卫无声失效。收尾后的跟进批把四处透传改成原样透传（不再有可被改坏的箭头），并把面板 props 改成严格的 boolean。
 * 本文件是行为级守卫，取代原先对面板源码的正则断言：重新引入丢返回值的包装、或漏接某一路回调，这里都会红。
 *
 * 课程形态（videoType="remotion_course"）单列一组：面板把回调继续转发给 RemotionCourseFrameOps（「重生配音」）与
 * RemotionCourseAssetArea（「重新生成配图」），两者各持一个 hook 实例——课程任务的详情页上，会返回 false 的处理器
 * 是穿过这两个组件到达 hook 的（PR #97 评审第 1 轮：这两处的 props 当时仍写着 => void，类型上看不出这条契约）。
 *
 * 帧身份计划 PR5：回调收的是 mutation variables（帧 index + 帧 id + 本次点击的 op id + 模式），「确认窗」随机制删除——
 * POST 网络 / 5xx 失败改为用同一个 Idempotency-Key 自动重试 3 次，全部用尽才走到 onUnconfirmed（文案「未能确认」）。
 * 重试用假时钟走完（间隔 1s / 2s / 4s）；请求头与重试节奏本身由 regen-op-protocol.dom.test.tsx 钉住。
 * 整个文件只假 setTimeout / clearTimeout：假时钟须在点击之前装好——第 1 次失败后的重试定时器才会排在假时钟上；
 * promise 链照常走微任务。
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { RemotionCourseAssetArea } from "@/components/workspace/video-gen/remotion-course-asset-area";
import type { RemotionCourseAssetAreaProps } from "@/components/workspace/video-gen/remotion-course-asset-area";
import { FrameOpsPanel } from "@/components/workspace/video-gen/video-gen-frame-ops-panel";
import type { FrameOpsPanelProps } from "@/components/workspace/video-gen/video-gen-frame-ops-panel";
import type * as VideoGenApi from "@/core/video-gen/api";
import { VideoApiError } from "@/core/video-gen/api";
import { regenerateFrame } from "@/core/video-gen/api";
import type * as VideoGenHooks from "@/core/video-gen/hooks";
import type { StoryboardFrameData } from "@/core/video-gen/types";

const UNCONFIRMED_TEXT = "网络异常，未能确认是否已提交";
const REGEN_FAILED_PREFIX = "重新生成失败：";
/** 夹具帧的稳定 id（32 位十六进制）。 */
const FRAME_ID = "a".repeat(32);
/** 「重生画面」点击发给 hook 的 variables（op id 每次点击新生成，只断言它是非空字符串）。 */
const VISUAL_VARS = expect.objectContaining({
  frameIndex: 0,
  frameId: FRAME_ID,
  opId: expect.stringMatching(/^[A-Za-z0-9-]{1,64}$/),
  mode: "visual_only",
});
const STARTED = expect.objectContaining({
  status: "started",
  mode: "visual_only",
});

vi.mock("sonner", () => ({
  toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn(), info: vi.fn() },
}));
vi.mock("next/navigation", () => ({
  useParams: () => ({ taskId: "vg_1" }),
  useRouter: () => ({ back: vi.fn(), push: vi.fn(), refresh: vi.fn() }),
}));
vi.mock("@/core/config", () => ({
  getBackendBaseURL: () => "http://localhost:8001",
}));
vi.mock("@/core/api/fetcher", () => ({ fetch: vi.fn() }));
vi.mock("@/core/video-gen/api", async (importOriginal) => {
  const actual = await importOriginal<typeof VideoGenApi>();
  return {
    ...actual,
    regenerateFrame: vi.fn(),
    getFrameVisualUrl: vi.fn(() => "/api/video/x/visual"),
  };
});
// useRegenerateFrame 保留真实现（要验的正是它的 toast 分支）；面板用到的其余 mutation 桩掉
vi.mock("@/core/video-gen/hooks", async (importOriginal) => {
  const actual = await importOriginal<typeof VideoGenHooks>();
  const stubMut = () => ({
    mutate: vi.fn(),
    isPending: false,
    reset: vi.fn(),
    data: undefined,
  });
  return {
    ...actual,
    useDismissFrameRegen: () => stubMut(),
    useUploadFrameVisual: () => stubMut(),
    useUpdateStoryboardFrame: () => stubMut(),
    useUpdateFrameLayout: () => stubMut(),
  };
});
// 课程形态里不在本契约链路上的两个子组件桩掉：静帧预览会真发请求，版式切换是 Radix Select
vi.mock("@/components/workspace/video-gen/still-preview", () => ({
  StillPreview: () => null,
}));
vi.mock("@/components/workspace/video-gen/layout-switcher", () => ({
  LayoutSwitcher: () => null,
}));

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;
let qc: QueryClient;

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(regenerateFrame).mockReset();
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  qc = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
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

/** 让 mutation 的结果落到组件：TanStack 的通知定时器是假 setTimeout(cb, 0)，至少推进 1ms。 */
async function flush() {
  for (let i = 0; i < 2; i++) {
    await act(async () => {
      await new Promise<void>((r) => setImmediate(r));
      await vi.advanceTimersByTimeAsync(1);
    });
  }
}

/** 网络失败后的自动重试（同一个 key，间隔 1s / 2s / 4s）：把三次重试走完，重试用尽后的回调才到达。 */
async function exhaustRetries() {
  for (const ms of [1000, 2000, 4000]) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  }
  await flush();
}

async function mountPanel(props: Partial<FrameOpsPanelProps>) {
  await act(async () => {
    root.render(
      <QueryClientProvider client={qc}>
        <FrameOpsPanel
          taskId="vg_1"
          frame={testFrame()}
          taskStatus="ready"
          onClose={() => undefined}
          {...props}
        />
      </QueryClientProvider>,
    );
  });
}

function testFrame(): StoryboardFrameData {
  return {
    index: 0,
    id: FRAME_ID,
    narration: "n0",
    image_prompt: "p0",
    duration: 2,
    visual_url: "http://x/old.png",
  } as unknown as StoryboardFrameData;
}

/** 课程帧：图槽版式 + 已有画面 → 素材区渲染「重新生成配图」。 */
function courseFrame(): StoryboardFrameData {
  return {
    index: 0,
    id: FRAME_ID,
    narration: "n0",
    image_prompt: "p0",
    duration: 2,
    layout: "ImageTextLeft",
    visual_source: "ai_image",
    visual_url: "http://x/old.png",
  } as unknown as StoryboardFrameData;
}

describe("真实面板的回调契约：父组件返回 false（已不再跟踪）必须原样到达 hook", () => {
  async function clickVisualRegen() {
    const btn = container.querySelector<HTMLButtonElement>(
      '[data-testid="frame-regen-visual"]',
    );
    expect(btn, "AI 管线形态应渲染「重生画面」按钮").toBeTruthy();
    expect(btn?.disabled).toBe(false);
    await act(async () => {
      btn?.click();
    });
    await flush();
  }

  it("契约·POST 网络失败、重试用尽后父组件 onRegenUnconfirmed 返回 false → hook 不弹「未能确认」", async () => {
    const onRegenUnconfirmed = vi.fn(() => false);
    vi.mocked(regenerateFrame).mockRejectedValue(
      new TypeError("Failed to fetch"),
    );
    await mountPanel({ onRegenUnconfirmed });
    await clickVisualRegen();
    await exhaustRetries();
    expect(onRegenUnconfirmed).toHaveBeenCalledTimes(1);
    expect(onRegenUnconfirmed).toHaveBeenCalledWith(VISUAL_VARS);
    expect(toast.error).not.toHaveBeenCalledWith(UNCONFIRMED_TEXT);
  });

  it("契约·对照 POST 网络失败、父组件 onRegenUnconfirmed 返回 true → 照常弹「未能确认」", async () => {
    const onRegenUnconfirmed = vi.fn(() => true);
    vi.mocked(regenerateFrame).mockRejectedValue(
      new TypeError("Failed to fetch"),
    );
    await mountPanel({ onRegenUnconfirmed });
    await clickVisualRegen();
    await exhaustRetries();
    expect(toast.error).toHaveBeenCalledWith(UNCONFIRMED_TEXT);
  });

  it("契约·同步4xx 父组件 onRegenSyncError 返回 false → hook 不弹「重新生成失败」", async () => {
    const onRegenSyncError = vi.fn(() => false);
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new VideoApiError("该镜正在生成预览图", 409),
    );
    await mountPanel({ onRegenSyncError });
    await clickVisualRegen();
    expect(onRegenSyncError).toHaveBeenCalledTimes(1);
    expect(onRegenSyncError).toHaveBeenCalledWith(VISUAL_VARS);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("契约·同步4xx对照 父组件 onRegenSyncError 返回 true → 照常弹「重新生成失败」", async () => {
    const onRegenSyncError = vi.fn(() => true);
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new VideoApiError("该镜正在生成预览图", 409),
    );
    await mountPanel({ onRegenSyncError });
    await clickVisualRegen();
    expect(toast.error).toHaveBeenCalledWith(
      `${REGEN_FAILED_PREFIX}该镜正在生成预览图`,
    );
  });

  it("契约·受理 202、父组件 onRegenAccepted 返回 false → hook 不弹「已受理」", async () => {
    const onRegenAccepted = vi.fn(() => false);
    vi.mocked(regenerateFrame).mockResolvedValueOnce({
      status: "started",
      op_id: "op-1",
      round: 1,
      mode: "visual_only",
      started_at: "2026-12-07T00:00:00Z",
    });
    await mountPanel({ onRegenAccepted });
    await clickVisualRegen();
    expect(onRegenAccepted).toHaveBeenCalledTimes(1);
    expect(onRegenAccepted).toHaveBeenCalledWith(VISUAL_VARS, STARTED);
    expect(toast.info).not.toHaveBeenCalled();
  });

  it("契约·受理对照 202、父组件 onRegenAccepted 返回 true → 照常弹「已受理」", async () => {
    const onRegenAccepted = vi.fn(() => true);
    vi.mocked(regenerateFrame).mockResolvedValueOnce({
      status: "started",
      op_id: "op-1",
      round: 1,
      mode: "visual_only",
      started_at: "2026-12-07T00:00:00Z",
    });
    await mountPanel({ onRegenAccepted });
    await clickVisualRegen();
    expect(toast.info).toHaveBeenCalledWith("已受理，正在重新生成画面");
  });

  it("契约·未接 onUnconfirmed 父组件不传 onRegenUnconfirmed → 重试用尽后维持旧行为：交回 onSyncError 并弹「重新生成失败」", async () => {
    const onRegenSyncError = vi.fn(() => true);
    vi.mocked(regenerateFrame).mockRejectedValue(
      new TypeError("Failed to fetch"),
    );
    await mountPanel({ onRegenSyncError });
    await clickVisualRegen();
    await exhaustRetries();
    // hook 以 onUnconfirmed 是否存在区分「交给父页面」与「维持旧行为」——面板没把它接上时不能悄悄走进前一分支
    expect(onRegenSyncError).toHaveBeenCalledTimes(1);
    expect(onRegenSyncError).toHaveBeenCalledWith(VISUAL_VARS);
    expect(toast.error).toHaveBeenCalledWith(
      `${REGEN_FAILED_PREFIX}Failed to fetch`,
    );
    expect(toast.error).not.toHaveBeenCalledWith(UNCONFIRMED_TEXT);
  });
});

/** 课程形态的两个重生入口，各持一个真实的 useRegenerateFrame 实例。 */
const COURSE_ENTRIES: ReadonlyArray<{
  label: string;
  button: string;
  mode: "audio_only" | "visual_only";
  acceptedText: string;
}> = [
  {
    label: "重生配音",
    button: "重生配音",
    mode: "audio_only",
    acceptedText: "已受理，正在重新生成配音",
  },
  {
    label: "素材区重新生成配图",
    button: "重新生成配图",
    mode: "visual_only",
    acceptedText: "已受理，正在重新生成画面",
  },
];

async function clickCourseButton(text: string) {
  const btn = Array.from(
    container.querySelectorAll<HTMLButtonElement>("button"),
  ).find((b) => b.textContent?.trim() === text);
  expect(btn, `课程形态应渲染「${text}」按钮`).toBeTruthy();
  expect(btn?.disabled).toBe(false);
  await act(async () => {
    btn?.click();
  });
  await flush();
}

async function mountCoursePanel(props: Partial<FrameOpsPanelProps>) {
  await mountPanel({
    videoType: "remotion_course",
    frame: courseFrame(),
    ...props,
  });
}

async function mountAssetArea(props: Partial<RemotionCourseAssetAreaProps>) {
  await act(async () => {
    root.render(
      <QueryClientProvider client={qc}>
        <RemotionCourseAssetArea
          taskId="vg_1"
          frame={courseFrame()}
          canRegenerate
          {...props}
        />
      </QueryClientProvider>,
    );
  });
}

for (const { label, button, mode, acceptedText } of COURSE_ENTRIES) {
  describe(`课程形态·${label}（真实面板 → 课程组件 → 真实 hook）`, () => {
    const ENTRY_VARS = expect.objectContaining({
      frameIndex: 0,
      frameId: FRAME_ID,
      opId: expect.stringMatching(/^[A-Za-z0-9-]{1,64}$/),
      mode,
    });

    it("契约·POST 网络失败、重试用尽后父组件 onRegenUnconfirmed 返回 false → hook 不弹「未能确认」", async () => {
      const onRegenUnconfirmed = vi.fn(() => false);
      vi.mocked(regenerateFrame).mockRejectedValue(
        new TypeError("Failed to fetch"),
      );
      await mountCoursePanel({ onRegenUnconfirmed });
      await clickCourseButton(button);
      await exhaustRetries();
      expect(onRegenUnconfirmed).toHaveBeenCalledTimes(1);
      expect(onRegenUnconfirmed).toHaveBeenCalledWith(ENTRY_VARS);
      expect(toast.error).not.toHaveBeenCalledWith(UNCONFIRMED_TEXT);
    });

    it("契约·对照 POST 网络失败、父组件 onRegenUnconfirmed 返回 true → 照常弹「未能确认」", async () => {
      const onRegenUnconfirmed = vi.fn(() => true);
      vi.mocked(regenerateFrame).mockRejectedValue(
        new TypeError("Failed to fetch"),
      );
      await mountCoursePanel({ onRegenUnconfirmed });
      await clickCourseButton(button);
      await exhaustRetries();
      expect(toast.error).toHaveBeenCalledWith(UNCONFIRMED_TEXT);
    });

    it("契约·同步4xx 父组件 onRegenSyncError 返回 false → hook 不弹「重新生成失败」", async () => {
      const onRegenSyncError = vi.fn(() => false);
      vi.mocked(regenerateFrame).mockRejectedValueOnce(
        new VideoApiError("该镜正在生成预览图", 409),
      );
      await mountCoursePanel({ onRegenSyncError });
      await clickCourseButton(button);
      expect(onRegenSyncError).toHaveBeenCalledTimes(1);
      expect(onRegenSyncError).toHaveBeenCalledWith(ENTRY_VARS);
      expect(toast.error).not.toHaveBeenCalled();
    });

    it("契约·受理 202、父组件 onRegenAccepted 返回 false → hook 不弹「已受理」", async () => {
      const onRegenAccepted = vi.fn(() => false);
      vi.mocked(regenerateFrame).mockResolvedValueOnce({
        status: "started",
        op_id: "op-1",
        round: 1,
        mode,
        started_at: "2026-12-07T00:00:00Z",
      });
      await mountCoursePanel({ onRegenAccepted });
      await clickCourseButton(button);
      expect(onRegenAccepted).toHaveBeenCalledTimes(1);
      expect(onRegenAccepted).toHaveBeenCalledWith(
        ENTRY_VARS,
        expect.objectContaining({ status: "started", mode }),
      );
      expect(toast.info).not.toHaveBeenCalledWith(acceptedText);
    });
  });
}

describe("课程形态的另一种父组件：课程分镜页直接渲染素材区，处理器可以不返回值", () => {
  it("回调不返回值 = 仍在跟踪 → 受理后照常提示", async () => {
    const onRegenAccepted = vi.fn();
    vi.mocked(regenerateFrame).mockResolvedValueOnce({
      status: "started",
      op_id: "op-1",
      round: 1,
      mode: "visual_only",
      started_at: "2026-12-07T00:00:00Z",
    });
    await mountAssetArea({ onRegenAccepted });
    await clickCourseButton("重新生成配图");
    expect(onRegenAccepted).toHaveBeenCalledWith(VISUAL_VARS, STARTED);
    expect(toast.info).toHaveBeenCalledWith("已受理，正在重新生成画面");
  });

  it("帧缺 id → 不发请求，提示「分镜正在更新，请稍后再试」", async () => {
    vi.mocked(regenerateFrame).mockResolvedValueOnce({
      status: "started",
      op_id: "op-1",
      round: 1,
      mode: "visual_only",
      started_at: "2026-12-07T00:00:00Z",
    });
    const legacy = { ...courseFrame() };
    delete legacy.id;
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <RemotionCourseAssetArea taskId="vg_1" frame={legacy} canRegenerate />
        </QueryClientProvider>,
      );
    });
    await clickCourseButton("重新生成配图");

    expect(regenerateFrame).not.toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledWith("分镜正在更新，请稍后再试");
  });

  it("未接 onUnconfirmed → 重试用尽后维持旧行为：直接弹「重新生成失败」", async () => {
    vi.mocked(regenerateFrame).mockRejectedValue(
      new TypeError("Failed to fetch"),
    );
    await mountAssetArea({});
    await clickCourseButton("重新生成配图");
    await exhaustRetries();
    expect(toast.error).toHaveBeenCalledWith(
      `${REGEN_FAILED_PREFIX}Failed to fetch`,
    );
    expect(toast.error).not.toHaveBeenCalledWith(UNCONFIRMED_TEXT);
  });
});
