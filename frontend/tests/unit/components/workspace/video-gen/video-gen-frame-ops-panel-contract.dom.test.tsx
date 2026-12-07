/**
 * 真实 FrameOpsPanel + 真实 useRegenerateFrame：父组件回调的返回值（false = 父组件已不再跟踪该帧）必须原样到达 hook。
 *
 * 2026-12-07 加固批把 `onSyncError` / `onAccepted` / `onUnconfirmed` 的返回值接进了 hook（false → 跳过该次 toast），
 * 但面板到 hook 之间是「包装箭头的隐式返回」，TypeScript 看不见：谁把箭头改成块体，返回值静默变 undefined、
 * 守卫无声失效。收尾后的跟进批把三处透传改成原样透传（不再有可被改坏的箭头），并把面板 props 改成严格的 boolean。
 * 本文件是行为级守卫，取代原先对面板源码的正则断言：重新引入丢返回值的包装、或漏接某一路回调，这里都会红。
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FrameOpsPanel } from "@/components/workspace/video-gen/video-gen-frame-ops-panel";
import type { FrameOpsPanelProps } from "@/components/workspace/video-gen/video-gen-frame-ops-panel";
import type * as VideoGenApi from "@/core/video-gen/api";
import { VideoApiError } from "@/core/video-gen/api";
import { regenerateFrame } from "@/core/video-gen/api";
import type * as VideoGenHooks from "@/core/video-gen/hooks";
import type { StoryboardFrameData } from "@/core/video-gen/types";

const CONFIRMING_TEXT = "网络异常，正在确认是否已受理…";
const REGEN_FAILED_PREFIX = "重新生成失败：";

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

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

function testFrame(): StoryboardFrameData {
  return {
    index: 0,
    narration: "n0",
    image_prompt: "p0",
    duration: 2,
    visual_url: "http://x/old.png",
  } as unknown as StoryboardFrameData;
}

describe("真实面板的回调契约：父组件返回 false（已不再跟踪）必须原样到达 hook", () => {
  let container: HTMLDivElement;
  let root: Root;
  let qc: QueryClient;

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(regenerateFrame).mockReset();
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
  });

  async function flush() {
    await act(async () => {
      await new Promise<void>((r) => setTimeout(r, 0));
      await new Promise<void>((r) => setTimeout(r, 0));
    });
  }

  async function mount(props: Partial<FrameOpsPanelProps>) {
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

  it("契约·确认窗 POST 网络失败、父组件 onRegenUnconfirmed 返回 false → hook 不弹「正在确认」", async () => {
    const onRegenUnconfirmed = vi.fn(() => false);
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );
    await mount({ onRegenUnconfirmed });
    await clickVisualRegen();
    expect(onRegenUnconfirmed).toHaveBeenCalledTimes(1);
    expect(onRegenUnconfirmed).toHaveBeenCalledWith(0);
    expect(toast.error).not.toHaveBeenCalledWith(CONFIRMING_TEXT);
  });

  it("契约·确认窗对照 POST 网络失败、父组件 onRegenUnconfirmed 返回 true → 照常弹「正在确认」", async () => {
    const onRegenUnconfirmed = vi.fn(() => true);
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );
    await mount({ onRegenUnconfirmed });
    await clickVisualRegen();
    expect(toast.error).toHaveBeenCalledWith(CONFIRMING_TEXT);
  });

  it("契约·同步4xx 父组件 onRegenSyncError 返回 false → hook 不弹「重新生成失败」", async () => {
    const onRegenSyncError = vi.fn(() => false);
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new VideoApiError("该镜正在生成预览图", 409),
    );
    await mount({ onRegenSyncError });
    await clickVisualRegen();
    expect(onRegenSyncError).toHaveBeenCalledTimes(1);
    expect(onRegenSyncError).toHaveBeenCalledWith(0);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("契约·同步4xx对照 父组件 onRegenSyncError 返回 true → 照常弹「重新生成失败」", async () => {
    const onRegenSyncError = vi.fn(() => true);
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new VideoApiError("该镜正在生成预览图", 409),
    );
    await mount({ onRegenSyncError });
    await clickVisualRegen();
    expect(toast.error).toHaveBeenCalledWith(
      `${REGEN_FAILED_PREFIX}该镜正在生成预览图`,
    );
  });

  it("契约·受理 202、父组件 onRegenAccepted 返回 false → hook 不弹「已受理」", async () => {
    const onRegenAccepted = vi.fn(() => false);
    vi.mocked(regenerateFrame).mockResolvedValueOnce({
      status: "started",
      mode: "visual_only",
      started_at: "2026-12-07T00:00:00Z",
    });
    await mount({ onRegenAccepted });
    await clickVisualRegen();
    expect(onRegenAccepted).toHaveBeenCalledTimes(1);
    expect(onRegenAccepted).toHaveBeenCalledWith(
      0,
      expect.objectContaining({ status: "started" }),
    );
    expect(toast.info).not.toHaveBeenCalled();
  });

  it("契约·受理对照 202、父组件 onRegenAccepted 返回 true → 照常弹「已受理」", async () => {
    const onRegenAccepted = vi.fn(() => true);
    vi.mocked(regenerateFrame).mockResolvedValueOnce({
      status: "started",
      mode: "visual_only",
      started_at: "2026-12-07T00:00:00Z",
    });
    await mount({ onRegenAccepted });
    await clickVisualRegen();
    expect(toast.info).toHaveBeenCalledWith("已受理，正在重新生成画面");
  });

  it("契约·未接确认窗 父组件不传 onRegenUnconfirmed → 维持旧行为：立即交回 onSyncError 并弹「重新生成失败」", async () => {
    const onRegenSyncError = vi.fn(() => true);
    vi.mocked(regenerateFrame).mockRejectedValueOnce(
      new TypeError("Failed to fetch"),
    );
    await mount({ onRegenSyncError });
    await clickVisualRegen();
    // hook 以 onUnconfirmed 是否存在区分「交确认窗」与「维持旧行为」——面板没把它接上时不能悄悄走进确认窗分支
    expect(onRegenSyncError).toHaveBeenCalledWith(0);
    expect(toast.error).toHaveBeenCalledWith(
      `${REGEN_FAILED_PREFIX}Failed to fetch`,
    );
    expect(toast.error).not.toHaveBeenCalledWith(CONFIRMING_TEXT);
  });
});
