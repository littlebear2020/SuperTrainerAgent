/**
 * 帧身份计划 PR3（2026-12-08，D3）：四个没有 settle 失效的单帧写入口——重排 / 上传替换 / 放弃重生 /
 * 重生画面描述——遇到「帧已不在」的 409 时同样失效分镜查询，页面才不会停在过期数据上
 * （useUpdateStoryboardFrame / useUpdateFrameLayout / useUpdateFrameVisualSource 已有 onSettled 失效；
 * useDeleteFrame 的页面级用例见 tests/unit/components/workspace/video-gen/frame-id-precondition.dom.test.tsx）。
 * 同时钉住：这些入口的请求带 X-Frame-Id、失败不重试（只发 1 次）。
 *
 * 注：仓库未装 @testing-library/react，沿用 hooks-regen-prompt.dom.test.tsx 的手写 renderHook 模式；
 * api 层 fetch 走 @/core/api/fetcher（非全局 fetch），按 api.test.ts 约定 mock。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { fetch } from "@/core/api/fetcher";
import {
  STORYBOARD_KEY,
  useDismissFrameRegen,
  useRegenerateFramePrompt,
  useReorderFrames,
  useUploadFrameVisual,
} from "@/core/video-gen/hooks";

vi.mock("sonner", () => ({ toast: { error: vi.fn(), success: vi.fn() } }));
vi.mock("@/core/api/fetcher", () => ({
  fetch: vi.fn(),
}));
vi.mock("@/core/config", () => ({
  getBackendBaseURL: () => "",
}));

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const mockFetch = vi.mocked(fetch);
const T = "vg_gone";
const FID = "c".repeat(32);
/** 后端 D3 的固定 409 文案（routers/video_gen.py `_FRAME_GONE_DETAIL`），逐字。 */
const FRAME_GONE = "该镜已被删除或位置已变化，请刷新后重试";

type Mutator = { mutate: (vars: never) => void };

let latest: Mutator | null = null;

function Probe({ use }: { use: () => Mutator }) {
  latest = use();
  return null;
}

/** 让 mutation 跑完：TanStack 的通知按宏任务批量送达。 */
async function flush() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

type Case = {
  name: string;
  use: () => Mutator;
  vars: unknown;
  method: string;
};

const CASES: Case[] = [
  {
    name: "useReorderFrames（重排）",
    use: () => useReorderFrames(T),
    vars: { fromIndex: 1, toIndex: 0, frameId: FID },
    method: "PUT",
  },
  {
    name: "useUploadFrameVisual（上传替换）",
    use: () => useUploadFrameVisual(T),
    vars: {
      frameIndex: 1,
      file: new File(["x"], "a.png", { type: "image/png" }),
      frameId: FID,
    },
    method: "POST",
  },
  {
    name: "useDismissFrameRegen（放弃重生）",
    use: () => useDismissFrameRegen(T),
    vars: { frameIndex: 1, frameId: FID },
    method: "POST",
  },
  {
    name: "useRegenerateFramePrompt（重生画面描述）",
    use: () => useRegenerateFramePrompt(T),
    vars: { frameIndex: 1, frameId: FID },
    method: "POST",
  },
];

describe.each(CASES)("$name：帧已不在的 409", ({ use, vars, method }) => {
  let container: HTMLDivElement;
  let root: Root;
  let qc: QueryClient;
  let invalidate: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    vi.clearAllMocks();
    latest = null;
    mockFetch.mockResolvedValue({
      ok: false,
      status: 409,
      json: async () => ({ detail: FRAME_GONE }),
    } as unknown as Response);
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    qc = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    invalidate = vi.spyOn(qc, "invalidateQueries");
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
    qc.clear();
  });

  it("请求带 X-Frame-Id、只发 1 次、分镜查询失效", async () => {
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <Probe use={use} />
        </QueryClientProvider>,
      );
    });
    if (!latest) throw new Error("probe not rendered");

    await act(async () => {
      latest!.mutate(vars as never);
    });
    await flush();

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const call = mockFetch.mock.calls[0];
    if (!call) throw new Error("fetch 未被调用");
    const init = call[1];
    expect(init?.method).toBe(method);
    expect(new Headers(init?.headers).get("X-Frame-Id")).toBe(FID);
    expect(invalidate).toHaveBeenCalledWith({ queryKey: [STORYBOARD_KEY, T] });
  });
});

describe("其他失败不触发重新拉取（只有「帧已不在」的固定文案才算）", () => {
  let container: HTMLDivElement;
  let root: Root;
  let qc: QueryClient;
  let invalidate: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    vi.clearAllMocks();
    latest = null;
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    qc = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });
    invalidate = vi.spyOn(qc, "invalidateQueries");
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
    qc.clear();
  });

  it.each([
    {
      name: "别的 409（任务正在合成中）",
      status: 409,
      detail: "任务正在合成中，请等待完成后再操作",
    },
    { name: "5xx", status: 502, detail: "bad gateway" },
  ])("$name：不失效分镜查询", async ({ status, detail }) => {
    mockFetch.mockResolvedValue({
      ok: false,
      status,
      json: async () => ({ detail }),
    } as unknown as Response);
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <Probe use={() => useDismissFrameRegen(T)} />
        </QueryClientProvider>,
      );
    });
    if (!latest) throw new Error("probe not rendered");

    await act(async () => {
      latest!.mutate({ frameIndex: 1, frameId: FID } as never);
    });
    await flush();

    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(invalidate).not.toHaveBeenCalled();
  });
});
