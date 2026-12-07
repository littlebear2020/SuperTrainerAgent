/**
 * 2026-12-04 预览按轮次结案与任务级入口防护计划 Task 2（D2 / D3 / D14）：分镜页单帧预览按本轮 started_at 结案、
 * POST 响应丢失走 10 秒受理确认窗、预览时钟让 5 分钟兜底按时触发。兼保留 2026-12-03 分镜画面隔离 Task 3B 的
 * 「POST 同步 409 → pending 立即释放」。
 *
 * 修前：结案只看终态（isPreviewResolved(f)）——POST 网络失败后立即回读拿到上一轮的 done → 立刻结案并弹「画面已更新」；
 * 结案 effect 没有时钟依赖，服务端后台丢失（数据不变）时 5 分钟兜底永不触发。
 *
 * Harness：createRoot + act（仓库刻意未装 @testing-library/react）；**真实 QueryClient + 真实
 * useStoryboardWithAudioPolling**（useQuery + 轮询），只桩 api.getStoryboard（每次调用返回服务端盘面 h.board 的深拷贝——
 * 用例按步骤改盘面模拟轮询读到新状态）与 api.previewFrame；usePreviewFrame / usePreviewTracker 用真实现——
 * toast / invalidate / onSyncError / onAccepted / 确认窗的接线都在真实 hook 与真实页面里被测。
 * 时钟：假 setInterval + 假 Date——页面的 5s 预览时钟、TanStack 3s 轮询、10s 确认窗、5 分钟兜底都要「时间推进」才判定。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ComponentType } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DialogProvider } from "@/components/workspace/dialog-provider";
import {
  VideoApiError,
  getStoryboard,
  previewFrame,
} from "@/core/video-gen/api";
import type * as VideoGenApi from "@/core/video-gen/api";
import type * as VideoGenHooks from "@/core/video-gen/hooks";
import type { StoryboardData } from "@/core/video-gen/types";

const h = vi.hoisted(() => ({
  qc: undefined as QueryClient | undefined,
  toastError: vi.fn(),
  toastSuccess: vi.fn(),
  toastInfo: vi.fn(),
  /** 服务端盘面（真值）：getStoryboard 每次调用返回它的深拷贝；用例按步骤改它来模拟「轮询读到新状态」。 */
  board: undefined as unknown,
}));

const CONFLICT_DETAIL = "该镜正在重新生成画面，请等待完成后再生成预览图";
/** 假时钟起点（浏览器本地时钟域，与服务端时间戳域无关——判代从不比较两者）。 */
const START = Date.parse("2026-12-04T06:00:00Z");
// 服务端时间戳域（datetime.now(UTC).isoformat() 带 6 位微秒）
const T_OLD = "2026-12-04T05:00:00.000000+00:00";
const T_RUN = "2026-12-04T05:10:00.000000+00:00";
const T_END = "2026-12-04T05:10:30.123456+00:00";

const CONFIRMING_TEXT = "网络异常，正在确认预览是否已受理…";
const UNDELIVERED_TEXT = "分镜 1 预览请求未送达，请重试";
const TIMEOUT_TEXT = "分镜 1 预览超时，请重试";

vi.mock("next/navigation", () => ({
  useParams: () => ({ taskId: "vg_1" }),
  useRouter: () => ({ back: vi.fn(), push: vi.fn(), refresh: vi.fn() }),
}));

vi.mock("sonner", () => ({
  toast: { error: h.toastError, success: h.toastSuccess, info: h.toastInfo },
}));

vi.mock("@/core/config", () => ({
  getBackendBaseURL: () => "http://localhost:8001",
}));

vi.mock("@/core/api/fetcher", () => ({ fetch: vi.fn() }));

// 只桩网络层：previewFrame 按用例覆盖；getStoryboard = 服务端盘面快照（真 useQuery 每次轮询都来取）
vi.mock("@/core/video-gen/api", async (importOriginal) => {
  const actual = await importOriginal<typeof VideoGenApi>();
  return {
    ...actual,
    previewFrame: vi.fn(),
    previewAll: vi.fn(),
    getStoryboard: vi.fn(async () => structuredClone(h.board)),
  };
});

const stubMut = () => ({ mutate: vi.fn(), isPending: false });

// useStoryboardWithAudioPolling / usePreviewFrame 保留真实现；其余与 legacy-preview-backend-wiring 同款桩
vi.mock("@/core/video-gen/hooks", async (importOriginal) => {
  const actual = await importOriginal<typeof VideoGenHooks>();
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
    usePreviewAll: (_taskId: string, opts?: { onStarted?: () => void }) => ({
      mutate: () => opts?.onStarted?.(),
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

// 注意：不 mock @/core/video-gen/usePreviewTracker——release 闭环是被测行为。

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

const STORYBOARD_KEY = "videoStoryboard";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

type Frame = {
  index: number;
  narration: string;
  duration: number;
  image_prompt: string;
  visual_url: string | null;
  preview_state?: string | null;
  preview_state_at?: string | null;
  preview_error?: string | null;
};
type Board = {
  status: string;
  config: Record<string, unknown>;
  audio_ready: boolean;
  frames: Frame[];
};

function frame(index: number, patch: Partial<Frame> = {}): Frame {
  return {
    index,
    narration: `第${index + 1}帧`,
    duration: 5,
    image_prompt: `p${index}`,
    visual_url: null,
    ...patch,
  };
}

function board(frames: Frame[]): Board {
  return { status: "draft", config: {}, audio_ready: true, frames };
}

/** 改服务端盘面（下一次轮询/回读才可见——与真实服务端一致）。 */
function setServerFrame(index: number, patch: Partial<Frame>) {
  const b = h.board as Board;
  h.board = {
    ...b,
    frames: b.frames.map((f) => (f.index === index ? { ...f, ...patch } : f)),
  };
}

describe("分镜页单帧预览：按轮次结案 + 受理确认窗 + 预览时钟（2026-12-04 Task 2）", () => {
  let container: HTMLDivElement;
  let root: Root;
  let qc: QueryClient;
  let VideoGenStoryboard: ComponentType<{ taskId: string }>;

  beforeEach(async () => {
    h.toastError.mockClear();
    h.toastSuccess.mockClear();
    h.toastInfo.mockClear();
    vi.useFakeTimers({
      toFake: ["setInterval", "clearInterval", "Date"],
      now: START,
    });
    qc = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    h.qc = qc;
    vi.mocked(previewFrame).mockReset();
    vi.mocked(previewFrame).mockRejectedValue(
      new VideoApiError(CONFLICT_DETAIL, 409),
    );
    // mockClear 不复位实现：上一条用例用 mockImplementation / mockRejectedValue 改过的取数行为会漏到下一条
    vi.mocked(getStoryboard).mockReset();
    vi.mocked(getStoryboard).mockImplementation(
      async () => structuredClone(h.board) as StoryboardData,
    );
    h.board = board([
      frame(0, {
        visual_url: "http://x/old0.png",
        preview_state: "done",
        preview_state_at: T_OLD,
      }),
    ]);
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

  /** TanStack 通知批处理走真 setTimeout(0)：等两拍让 refetch 结果落到组件。 */
  async function flush() {
    await act(async () => {
      await new Promise<void>((r) => setTimeout(r, 0));
      await new Promise<void>((r) => setTimeout(r, 0));
    });
  }

  async function mount() {
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <DialogProvider>
            <VideoGenStoryboard taskId="vg_1" />
          </DialogProvider>
        </QueryClientProvider>,
      );
    });
    await flush();
  }

  /** 推进假时钟：TanStack 3s 轮询与页面 5s 时钟按点触发，再等结果落地。 */
  async function advance(ms: number) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
    await flush();
  }

  /** 草稿页帧卡的预览按钮文案是「重新生成」（onClick → previewMut.mutate(frame.index)），按 DOM 序对应帧序。 */
  function previewButtons(): HTMLButtonElement[] {
    return Array.from(container.querySelectorAll("button")).filter(
      (b) => b.textContent?.trim() === "重新生成",
    );
  }

  /** 该帧是否仍被跟踪（pending tracker 驱动按钮禁用）——比数 spinner 图标稳：无图帧卡自带另一枚转圈图标。 */
  function isTracked(index: number): boolean {
    return previewButtons()[index]?.disabled === true;
  }

  async function clickPreview(index: number) {
    const button = previewButtons()[index];
    expect(button, `帧 ${index} 的预览按钮须存在`).toBeTruthy();
    await act(async () => {
      button?.click();
    });
    await flush();
  }

  it("POST 409 → 目标帧 pending 立即释放、toast 显示后端 detail、storyboard 查询 invalidate、不回写旧 preview 状态", async () => {
    h.board = board([
      frame(0, {
        visual_url: "http://x/old0.png",
        preview_state: "done",
        preview_state_at: T_OLD,
      }),
      frame(1, {
        visual_url: "http://x/old1.png",
        preview_state: "done",
        preview_state_at: T_OLD,
      }),
    ]);
    await mount();
    expect(previewButtons().length).toBe(2);

    await clickPreview(0);

    expect(h.toastError).toHaveBeenCalledWith(
      `预览图生成失败：${CONFLICT_DETAIL}`,
    );
    expect(isTracked(0)).toBe(false);
    expect(previewButtons()[0]?.disabled).toBe(false);
    // 回读服务端真值后旧状态恢复（服务端没改状态）
    const frames =
      qc.getQueryData<{ frames: Frame[] }>([STORYBOARD_KEY, "vg_1"])?.frames ??
      [];
    expect(frames[0]?.preview_state).toBe("done");
    expect(frames[1]?.preview_state).toBe("done");
  });

  it("正常 202（带 started_at）：回读到上一轮 done 不结案；本轮 running → done 才结案并提示", async () => {
    await mount();
    vi.mocked(previewFrame).mockResolvedValueOnce({
      status: "started",
      started_at: T_RUN,
    });

    await clickPreview(0);

    // onMutate 已记 pending + 乐观清状态；回读拿到的仍是上一轮 done（T_OLD < started_at）→ 不得结案
    expect(isTracked(0)).toBe(true);
    expect(h.toastSuccess).not.toHaveBeenCalled();
    expect(getStoryboard).toHaveBeenCalled();

    setServerFrame(0, { preview_state: "running", preview_state_at: T_RUN });
    await advance(3000);
    expect(isTracked(0)).toBe(true);
    expect(h.toastSuccess).not.toHaveBeenCalled();

    setServerFrame(0, {
      preview_state: "done",
      preview_state_at: T_END,
      visual_url: "http://x/new0.png",
    });
    await advance(3000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith("分镜 1 画面已更新");
  });

  it("① POST 网络失败、第一次回读是上一轮 done → 不释放并提示「确认中」；回读到 running → 转正常跟踪；读到本轮 done 后结案", async () => {
    await mount();
    vi.mocked(previewFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );

    await clickPreview(0);

    expect(h.toastError).toHaveBeenCalledWith(CONFIRMING_TEXT);
    expect(h.toastError).not.toHaveBeenCalledWith(
      "预览图生成失败：Failed to fetch",
    );
    expect(h.toastSuccess).not.toHaveBeenCalled();
    expect(isTracked(0)).toBe(true); // 未释放：回读到的上一轮 done 不得当本轮结案
    expect(getStoryboard).toHaveBeenCalled(); // 回读已发生

    setServerFrame(0, { preview_state: "running", preview_state_at: T_RUN }); // 服务端其实已受理
    await advance(3000);
    expect(isTracked(0)).toBe(true); // 转为正常跟踪
    expect(h.toastSuccess).not.toHaveBeenCalled();

    setServerFrame(0, {
      preview_state: "done",
      preview_state_at: T_END,
      visual_url: "http://x/new0.png",
    });
    await advance(3000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith("分镜 1 画面已更新");
  });

  it("② POST 网络失败、10 秒内数据始终不变（上一轮 done）→ 到期释放并提示「未送达」，无成功 toast", async () => {
    await mount();
    vi.mocked(previewFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );
    const setTimeoutSpy = vi.spyOn(globalThis, "setTimeout");

    await clickPreview(0);
    expect(isTracked(0)).toBe(true);
    // 期限那一刻有一次精确唤醒（不靠 5s tick 的相位：否则「未送达」要到 10~15s 之间才提示）
    expect(setTimeoutSpy.mock.calls.some(([, ms]) => ms === 10_000)).toBe(true);
    setTimeoutSpy.mockRestore();

    await advance(5000); // 时钟第一拍：未到期
    expect(isTracked(0)).toBe(true);
    expect(h.toastError).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);

    await advance(5000); // 到期
    expect(isTracked(0)).toBe(false);
    expect(h.toastError).toHaveBeenCalledWith(UNDELIVERED_TEXT);
    expect(h.toastSuccess).not.toHaveBeenCalled();
  });

  it("③ 从未预览过的帧（点击前无状态）同 ②：到期释放并提示「未送达」", async () => {
    h.board = board([frame(0)]); // 无 visual_url、无 preview_state
    await mount();
    vi.mocked(previewFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );

    await clickPreview(0);
    expect(isTracked(0)).toBe(true);

    await advance(10_000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastError).toHaveBeenCalledWith(UNDELIVERED_TEXT);
    expect(h.toastSuccess).not.toHaveBeenCalled();
  });

  it("④ 存量终态无 preview_state_at（批量留下的）同 ②：不得假成功", async () => {
    h.board = board([
      frame(0, { visual_url: "http://x/batch0.png", preview_state: "done" }),
    ]); // 无时间戳
    await mount();
    vi.mocked(previewFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );

    await clickPreview(0);
    expect(isTracked(0)).toBe(true); // 回读到无时间戳的 done 不得结案（确认窗期间兼容腿不生效）

    await advance(10_000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastError).toHaveBeenCalledWith(UNDELIVERED_TEXT);
    expect(h.toastSuccess).not.toHaveBeenCalled();
  });

  it("⑨ 旧后端（无 preview_state 状态机）+ POST 响应丢失 + 10 秒内画面指纹变化 → 按旧后端已写回结案，不判未送达", async () => {
    h.board = board([frame(0, { visual_url: "http://x/old0.png" })]); // 旧后端：从不写 preview_state
    await mount();
    vi.mocked(previewFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );

    await clickPreview(0);
    expect(isTracked(0)).toBe(true);

    setServerFrame(0, { visual_url: "http://x/new0.png" }); // 旧后端直接写回新图（指纹变化、仍无状态）
    await advance(3000);

    expect(isTracked(0)).toBe(false);
    expect(h.toastError).toHaveBeenCalledWith("后端需升级以获得预览状态跟踪");
    expect(h.toastError).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);
  });

  it("⑤ already_running 返回 started_at：读到 preview_state_at ≥ started_at 的终态即结案", async () => {
    h.board = board([
      frame(0, {
        visual_url: "http://x/old0.png",
        preview_state: "running",
        preview_state_at: T_RUN,
      }),
    ]);
    await mount();
    vi.mocked(previewFrame).mockResolvedValueOnce({
      status: "already_running",
      started_at: T_RUN,
    });

    await clickPreview(0);
    expect(isTracked(0)).toBe(true);
    expect(h.toastSuccess).not.toHaveBeenCalled();

    setServerFrame(0, {
      preview_state: "done",
      preview_state_at: T_RUN,
      visual_url: "http://x/new0.png",
    }); // 等于 started_at 也算本轮
    await advance(3000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledWith("分镜 1 画面已更新");
  });

  // 2026-12-07 加固批 D2：202 不带 started_at（旧后端 / already_running 读不到时间戳）不再写 null 锚点——
  // 那等于退回「任一终态即结案」。闸门保留，只认帧 running 或严格晚于点击基线的终态。
  it("⑥ 旧后端 202 无 started_at：闸门保留——回读到无时间戳的上一轮终态不结案（不假成功），由 5 分钟兜底释放", async () => {
    h.board = board([
      frame(0, { visual_url: "http://x/batch0.png", preview_state: "done" }),
    ]); // 无时间戳终态
    await mount();
    vi.mocked(previewFrame).mockResolvedValueOnce({ status: "started" }); // 旧后端：无 started_at

    await clickPreview(0);
    await advance(3000); // 回读到无时间戳的上一轮 done

    expect(isTracked(0)).toBe(true); // 修前：写 null 锚点 → 任一终态即结案并弹「画面已更新」
    expect(h.toastSuccess).not.toHaveBeenCalled();

    await advance(310_000); // 越过 5 分钟兜底（判定为严格大于）
    expect(isTracked(0)).toBe(false);
    expect(h.toastError).toHaveBeenCalledWith(TIMEOUT_TEXT);
    expect(h.toastSuccess).not.toHaveBeenCalled();
  });

  it("⑥' 旧后端（无状态机）202 无 started_at + 旧后端写回新图（指纹变化）→ 按指纹腿结案并提示升级", async () => {
    h.board = board([frame(0, { visual_url: "http://x/old0.png" })]); // 旧后端：从不写 preview_state
    await mount();
    vi.mocked(previewFrame).mockResolvedValueOnce({ status: "started" });

    await clickPreview(0);
    await advance(3000); // 回读：仍是旧图、无状态
    expect(isTracked(0)).toBe(true);
    expect(h.toastSuccess).not.toHaveBeenCalled();

    setServerFrame(0, { visual_url: "http://x/new0.png" }); // 旧后端直接写回新图（指纹变化、仍无状态）
    await advance(3000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastError).toHaveBeenCalledWith("后端需升级以获得预览状态跟踪");
    expect(h.toastSuccess).not.toHaveBeenCalled();
  });

  it("⑦ 服务端后台丢失（数据一直是 running 不变）→ 5 分钟兜底按时触发，不空转", async () => {
    h.board = board([frame(0, { visual_url: "http://x/old0.png" })]);
    await mount();
    vi.mocked(previewFrame).mockResolvedValueOnce({
      status: "started",
      started_at: T_RUN,
    });
    setServerFrame(0, { preview_state: "running", preview_state_at: T_RUN });

    await clickPreview(0);
    await advance(3000); // 回读到 running，正常跟踪
    expect(isTracked(0)).toBe(true);

    await advance(290_000); // 本地 4 分 53 秒：未超时
    expect(isTracked(0)).toBe(true);
    expect(h.toastError).not.toHaveBeenCalledWith(TIMEOUT_TEXT);

    await advance(15_000); // 越过 5 分钟
    expect(isTracked(0)).toBe(false);
    expect(h.toastError).toHaveBeenCalledWith(TIMEOUT_TEXT);
  });

  it("⑩ 页面闲置超过 5 分钟后再启动批量预览：陈旧预览时钟不得把批量误判为「5 分钟无进展」", async () => {
    h.board = board([frame(0), frame(1)]); // 两帧待生成（无图、无状态）
    await mount();
    expect(previewButtons().length).toBe(2);

    // 闲置 5 分 10 秒：没有预览工作 → 5s 预览时钟不推进，previewClock 仍停在挂载时刻
    await advance(310_000);

    const bulkBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      (b.textContent ?? "").includes("生成全部预览"),
    );
    expect(bulkBtn, "应存在批量预览入口").toBeTruthy();
    await act(async () => {
      bulkBtn!.click();
    });
    const confirmBtn = Array.from(document.querySelectorAll("button")).find(
      (b) => (b.textContent ?? "").trim().startsWith("确认生成"),
    );
    expect(confirmBtn, "确认框应有确认按钮").toBeTruthy();
    await act(async () => {
      confirmBtn!.click();
    });
    await flush();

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

  it("⑪ 预览在途时目标帧被删（数据已加载）→ 立即释放等待，不弹成功/失败 toast、不再轮询", async () => {
    h.board = board([
      frame(0, {
        visual_url: "http://x/old0.png",
        preview_state: "done",
        preview_state_at: T_OLD,
      }),
    ]);
    await mount();
    vi.mocked(previewFrame).mockResolvedValueOnce({
      status: "started",
      started_at: T_RUN,
    });
    setServerFrame(0, { preview_state: "running", preview_state_at: T_RUN });

    await clickPreview(0);
    await advance(3000); // 回读到 running，正常跟踪
    expect(isTracked(0)).toBe(true);

    // 在途预览期间该帧被删：结案循环须立即收口（修前会空转到 5 分钟超时）
    h.board = board([]);
    await advance(3000);
    expect(h.toastSuccess).not.toHaveBeenCalled();
    expect(h.toastError).not.toHaveBeenCalledWith(TIMEOUT_TEXT);
    expect(h.toastError).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);

    // 已释放：不再有轮询（数据不变时推进两个轮询周期，取数次数不增加）
    const settledCalls = vi.mocked(getStoryboard).mock.calls.length;
    await advance(6000);
    expect(vi.mocked(getStoryboard).mock.calls.length).toBe(settledCalls);

    // 远超过 5 分钟也不再弹超时（pending 已释放）
    await advance(300_000);
    expect(h.toastError).not.toHaveBeenCalledWith(TIMEOUT_TEXT);
  });

  // ── 2026-12-07 加固批 Task B：受理闸门自点击生效（D2）/ 期限只在 POST 失败后起算（D3）/
  //    帧漂移判据（D4）/ 数据已加载判据（D5）/ 到期判定（D7） ─────────────────────────────

  type Accepted = Awaited<ReturnType<typeof previewFrame>>;

  /** 手动可控的 POST：模拟「点击 → 202」在途窗口（POST 往返 = 入口数据库查询 + 同步写盘 + 网络）。 */
  function deferredPost() {
    let resolve!: (v: Accepted) => void;
    let reject!: (e: unknown) => void;
    const promise = new Promise<Accepted>((res, rej) => {
      resolve = res;
      reject = rej;
    });
    return { promise, resolve, reject };
  }

  async function resolvePost(
    post: ReturnType<typeof deferredPost>,
    value: Accepted,
  ) {
    await act(async () => {
      post.resolve(value);
    });
    await flush();
  }

  const doneFrame = (i: number) =>
    frame(i, {
      visual_url: `http://x/old${i}.png`,
      preview_state: "done",
      preview_state_at: T_OLD,
    });

  it("B① 点击→202 在途：窗口内落地一次旧终态回读 → 不结案、不弹「画面已更新」；202 后按本轮结案一次", async () => {
    await mount(); // 帧 0 = 上一轮 done（T_OLD）
    const post = deferredPost();
    vi.mocked(previewFrame).mockReturnValueOnce(post.promise);

    await clickPreview(0);
    expect(isTracked(0)).toBe(true);

    await advance(3000); // POST 往返期间落地一次轮询：服务端仍是上一轮 done
    expect(isTracked(0)).toBe(true); // 修前：无锚点 → 任一终态即结案
    expect(h.toastSuccess).not.toHaveBeenCalled();
    expect(h.toastError).not.toHaveBeenCalled();

    await resolvePost(post, { status: "started", started_at: T_RUN });
    expect(isTracked(0)).toBe(true);

    setServerFrame(0, {
      preview_state: "done",
      preview_state_at: T_END,
      visual_url: "http://x/new0.png",
    });
    await advance(3000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith("分镜 1 画面已更新");
  });

  it("B②a POST 很慢（远超 10 秒）但最终 202：全程不结案、不弹未送达 / 成功，最终按本轮正常结案一次", async () => {
    await mount();
    const post = deferredPost();
    vi.mocked(previewFrame).mockReturnValueOnce(post.promise);

    await clickPreview(0);
    await advance(18_000); // POST 仍在途，期间多次回读到上一轮 done

    expect(isTracked(0)).toBe(true);
    expect(h.toastSuccess).not.toHaveBeenCalled();
    expect(h.toastError).not.toHaveBeenCalledWith(UNDELIVERED_TEXT); // 期限不得自点击起算

    await resolvePost(post, { status: "started", started_at: T_RUN });
    setServerFrame(0, { preview_state: "running", preview_state_at: T_RUN });
    await advance(3000);
    expect(isTracked(0)).toBe(true);
    expect(h.toastSuccess).not.toHaveBeenCalled();

    setServerFrame(0, {
      preview_state: "done",
      preview_state_at: T_END,
      visual_url: "http://x/new0.png",
    });
    await advance(3000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastError).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);
  });

  it("B③ already_running + started_at=null：回读仍是旧终态（等于点击基线）→ 不得立即结案；晚于基线的 done 落地后结案并弹成功", async () => {
    await mount(); // 帧 0 = 上一轮 done（T_OLD）
    vi.mocked(previewFrame).mockResolvedValueOnce({
      status: "already_running",
      started_at: null,
    });

    await clickPreview(0); // onSuccess 后立即回读：仍是上一轮 done（preview_state_at == 点击基线）

    expect(getStoryboard).toHaveBeenCalled();
    expect(isTracked(0)).toBe(true); // 修前：写 null 锚点 → 旧终态即结案并弹成功
    expect(h.toastSuccess).not.toHaveBeenCalled();

    setServerFrame(0, {
      preview_state: "done",
      preview_state_at: T_END,
      visual_url: "http://x/new0.png",
    });
    await advance(3000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith("分镜 1 画面已更新");
  });

  it.each([
    [
      "旁白",
      { narration: "改过的旁白" },
      { preview_state: "done", preview_error: null },
      "分镜 1 画面已更新",
      "success",
    ],
    [
      "画面描述",
      { image_prompt: "改过的画面描述" },
      {
        preview_state: "error",
        preview_error: "画面描述或生成设置已修改，本次预览未应用",
      },
      "分镜 1 预览失败：画面描述或生成设置已修改，本次预览未应用",
      "error",
    ],
  ] as const)(
    "B④a 在途改%s（帧数不变）→ 不收口；后端终态到达后照常结案并显示后端提示",
    async (_label, edit, terminal, text, kind) => {
      await mount();
      vi.mocked(previewFrame).mockResolvedValueOnce({
        status: "started",
        started_at: T_RUN,
      });
      setServerFrame(0, { preview_state: "running", preview_state_at: T_RUN });

      await clickPreview(0);
      await advance(3000); // 回读到 running，正常跟踪
      expect(isTracked(0)).toBe(true);

      setServerFrame(0, edit); // 帧自身被编辑：帧数不变
      await advance(3000);
      expect(isTracked(0)).toBe(true);
      expect(h.toastSuccess).not.toHaveBeenCalled();
      expect(h.toastError).not.toHaveBeenCalled();

      setServerFrame(0, { ...terminal, preview_state_at: T_END });
      await advance(3000);
      expect(isTracked(0)).toBe(false);
      expect(
        kind === "success" ? h.toastSuccess : h.toastError,
      ).toHaveBeenCalledWith(text);
    },
  );

  it.each([
    ["202 已受理", "resolve"],
    ["同步 4xx", "reject-4xx"],
    ["网络失败", "reject-network"],
  ] as const)(
    "B④b 预览在途（POST 未返回）时目标帧被删（index 消失）→ 静默收口、无 toast；迟到的「%s」也不弹提示（收口本身为守卫：修前已绿）",
    async (_label, outcome) => {
      await mount();
      const post = deferredPost();
      vi.mocked(previewFrame).mockReturnValueOnce(post.promise);

      await clickPreview(0);
      h.board = board([]);
      await advance(3000);

      expect(h.toastSuccess).not.toHaveBeenCalled();
      expect(h.toastError).not.toHaveBeenCalled();
      const settledCalls = vi.mocked(getStoryboard).mock.calls.length;
      await advance(6000);
      expect(vi.mocked(getStoryboard).mock.calls.length).toBe(settledCalls); // 已释放：不再轮询

      // 迟到的响应：帧已不在跟踪——父组件回调返回 false，hook 不弹「生成失败」/「正在确认」
      await act(async () => {
        if (outcome === "resolve") {
          post.resolve({ status: "started", started_at: T_RUN });
        } else if (outcome === "reject-4xx") {
          post.reject(new VideoApiError(CONFLICT_DETAIL, 409));
        } else {
          post.reject(new TypeError("Failed to fetch"));
        }
      });
      await flush();
      expect(h.toastSuccess).not.toHaveBeenCalled();
      expect(h.toastError).not.toHaveBeenCalled(); // 修前：对已不跟踪的帧仍弹「预览图生成失败」/「正在确认」
    },
  );

  it("B④c 删前面的帧（帧数变化、该 index 已是另一帧）→ 静默收口、无 toast", async () => {
    h.board = board([doneFrame(0), doneFrame(1), doneFrame(2), doneFrame(3)]);
    await mount();
    expect(previewButtons().length).toBe(4);
    vi.mocked(previewFrame).mockResolvedValueOnce({
      status: "started",
      started_at: T_RUN,
    });
    setServerFrame(2, { preview_state: "running", preview_state_at: T_RUN });

    await clickPreview(2);
    await advance(3000); // 回读到本轮 running，正常跟踪
    expect(isTracked(2)).toBe(true);

    // 删掉前面的帧 1：后端重排 0..N，原帧 3 变成 index 2——按 index 跟踪会跟到另一帧上
    const before = h.board as Board;
    h.board = board(
      before.frames
        .filter((f) => f.index !== 1)
        .map((f, i) => ({ ...f, index: i })),
    );
    await advance(3000);

    expect(isTracked(2)).toBe(false); // 修前：index 2 仍存在（已是另一帧），继续等一个不属于本轮的终态
    expect(h.toastSuccess).not.toHaveBeenCalled();
    expect(h.toastError).not.toHaveBeenCalled();
  });

  it('B⑤ 回读到 {status:"generating"} 占位（组件层 data 归一为 undefined、isSuccess 仍 true）→ 在途预览不得被释放', async () => {
    await mount();
    vi.mocked(previewFrame).mockResolvedValueOnce({
      status: "started",
      started_at: T_RUN,
    });
    setServerFrame(0, { preview_state: "running", preview_state_at: T_RUN });

    await clickPreview(0);
    await advance(3000); // 回读到 running，正常跟踪
    expect(isTracked(0)).toBe(true);

    h.board = { status: "generating" }; // 占位响应：数据「未加载」，不是「帧已删除」
    await advance(3000);

    h.board = board([doneFrame(0)]);
    setServerFrame(0, { preview_state: "running", preview_state_at: T_RUN });
    await advance(3000); // 数据回来：仍在跟踪
    expect(isTracked(0)).toBe(true); // 修前：把「未加载」当「已删除」静默释放
    expect(h.toastSuccess).not.toHaveBeenCalled();
    expect(h.toastError).not.toHaveBeenCalled();

    setServerFrame(0, {
      preview_state: "done",
      preview_state_at: T_END,
      visual_url: "http://x/new0.png",
    });
    await advance(3000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
  });

  it("B⑥a 期限到期那刻恰有回读在途 → 不判未送达、顺延（拖过 30 秒硬上限仍顺延）；该次回读成功落地后才判定", async () => {
    await mount();
    vi.mocked(previewFrame).mockRejectedValueOnce(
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

    await clickPreview(0);
    await advance(10_000); // 到期：起算后没有任何成功回读，且有一次回读在途

    expect(isTracked(0)).toBe(true); // 修前：只看到期就判「未送达」
    expect(h.toastError).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);

    await advance(25_000); // 距起算 35 秒、回读仍在途：30 秒硬上限只对「无在途回读」生效，继续顺延
    expect(isTracked(0)).toBe(true);
    expect(h.toastError).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);

    await act(async () => {
      releaseRead(stale); // 在途的那次回读成功落地：仍是上一轮 done
    });
    await flush();
    expect(isTracked(0)).toBe(false);
    expect(h.toastError).toHaveBeenCalledWith(UNDELIVERED_TEXT);
    expect(h.toastSuccess).not.toHaveBeenCalled();
  });

  it("B⑥b 起算后回读一直失败（网络不可用）：到期不立刻判，距起算超 30 秒才判未送达", async () => {
    await mount();
    vi.mocked(previewFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );
    vi.mocked(getStoryboard).mockRejectedValue(
      new TypeError("Failed to fetch"),
    );

    await clickPreview(0);
    await advance(10_000); // 到期：无成功回读、无在途回读 → 触发一次回读并等待（不判）
    expect(isTracked(0)).toBe(true);
    expect(h.toastError).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);

    // 兜底：回读一直失败时不得连成「触发 → 失败 → 重跑 → 再触发」的风暴。这 4 秒里只有普通轮询
    // （3 秒一次）。限频逻辑本身（每 5 秒至多一次）由 regenTrack 的 node 用例钉住——本桩同步失败，
    // React 会把「在途 → 失败」合并成一次渲染，风暴在 dom 桩里形不成，这条断言区分不出有无限频。
    const readsAtDeadline = vi.mocked(getStoryboard).mock.calls.length;
    await advance(4_000);
    expect(
      vi.mocked(getStoryboard).mock.calls.length - readsAtDeadline,
    ).toBeLessThanOrEqual(2);

    await advance(11_000); // 距起算 25 秒：仍在等
    expect(isTracked(0)).toBe(true);
    expect(h.toastError).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);

    await advance(10_000); // 距起算 35 秒：网络不可用兜底
    expect(isTracked(0)).toBe(false);
    expect(h.toastError).toHaveBeenCalledWith(UNDELIVERED_TEXT);
    expect(h.toastSuccess).not.toHaveBeenCalled();
  });

  it("B⑥c 起算时那次回读失败、随后网络恢复：普通轮询成功不计入，到期后由闸门再触发一次回读，拿到成功回读即判（不等满 30 秒）", async () => {
    await mount();
    vi.mocked(previewFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );
    let networkDown = true;
    vi.mocked(getStoryboard).mockImplementation(async () => {
      if (networkDown) throw new TypeError("Failed to fetch");
      return structuredClone(h.board) as StoryboardData;
    });

    await clickPreview(0);
    expect(h.toastError).toHaveBeenCalledWith(CONFIRMING_TEXT);
    networkDown = false; // 起算时那次显式回读已失败；之后的普通轮询成功，仍返回上一轮 done

    await advance(9_000); // 到期前：期间几次成功的普通轮询都不是闸门发起的，不计入「成功回读」
    expect(isTracked(0)).toBe(true);
    expect(h.toastError).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);

    await advance(1_000); // 到期：闸门自己再触发一次回读 → 成功 → 判定
    expect(isTracked(0)).toBe(false); // 修前（到期不再触发回读）：只能等满 30 秒硬上限
    expect(h.toastError).toHaveBeenCalledWith(UNDELIVERED_TEXT);
    expect(h.toastSuccess).not.toHaveBeenCalled();
  });

  it("B⑥d 到期前最后一次轮询之后服务端才写 running：开窗那次回读不算数，到期那刻由闸门再读一次 → 不误判未送达", async () => {
    await mount();
    vi.mocked(previewFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );

    await clickPreview(0); // 开窗：立刻回读一次，拿到的仍是上一轮 done
    await advance(9_000); // 3s / 6s / 9s 的轮询都还是上一轮 done
    expect(isTracked(0)).toBe(true);

    setServerFrame(0, { preview_state: "running", preview_state_at: T_RUN }); // 服务端此刻才写 running
    await advance(1_000); // 到期：修前凭「开窗那次回读成功」直接判未送达
    expect(isTracked(0)).toBe(true); // 修前：已受理的轮次被误判「未送达」并释放
    expect(h.toastError).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);

    setServerFrame(0, {
      preview_state: "done",
      preview_state_at: T_END,
      visual_url: "http://x/new0.png",
    });
    await advance(3000);
    expect(isTracked(0)).toBe(false);
    expect(h.toastSuccess).toHaveBeenCalledTimes(1);
    expect(h.toastSuccess).toHaveBeenCalledWith("分镜 1 画面已更新");
    expect(h.toastError).not.toHaveBeenCalledWith(UNDELIVERED_TEXT);
  });
});
