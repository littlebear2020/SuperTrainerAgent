/**
 * 帧身份计划 PR3（2026-12-08，D3）：单帧请求带 `X-Frame-Id`。
 *
 * 契约：`frameId` 非空 → 请求头带 `X-Frame-Id: <id>`；为 null / undefined（帧缺 id：composing 期打开的旧分镜、
 * 旧夹具）→ 不带，后端按路径 index 处理（旧客户端行为不变）。覆盖打 D3 八个端点的全部 API 函数——
 * 计划列的 6 个，加上同一个 PUT 帧端点的 `updateFrameLayout` / `updateFrameVisualSource`。
 * 不涉及轮次的接口只有这些；preview / regenerate 的帧身份在 PR4 / PR5 随轮次协议一起迁。
 */

import { beforeEach, describe, expect, test, vi } from "vitest";

import { fetch } from "@/core/api/fetcher";
import {
  FRAME_GONE_MESSAGE,
  VideoApiError,
  deleteFrame,
  dismissFrameRegen,
  isFrameGoneError,
  regenerateFramePrompt,
  reorderFrames,
  updateFrameLayout,
  updateFrameVisualSource,
  updateStoryboardFrame,
  uploadFrameVisual,
} from "@/core/video-gen/api";

vi.mock("@/core/api/fetcher", () => ({
  fetch: vi.fn(),
}));

vi.mock("@/core/config", () => ({
  getBackendBaseURL: () => "http://localhost:8001",
}));

const mockFetch = vi.mocked(fetch);

const T = "vg_frame_id";
const FID = "0123456789abcdef0123456789abcdef";
const FRAME_URL = `http://localhost:8001/api/video/tasks/${T}/storyboard/frames`;

/** Cast a partial mock response to Response for vitest mocks. */
function asRes(obj: Record<string, unknown>): Response {
  return obj as unknown as Response;
}

function callAt(i: number): unknown[] {
  const call = mockFetch.mock.calls[i];
  if (!call) throw new Error(`fetch 第 ${i + 1} 次调用不存在`);
  return call as unknown[];
}

function frameHeaderOf(call: unknown[]): string | null {
  const init = call[1] as RequestInit | undefined;
  return new Headers(init?.headers).get("X-Frame-Id");
}

type Case = {
  name: string;
  /** 以给定帧 id 发一次请求。 */
  call: (frameId: string | null | undefined) => Promise<unknown>;
  /** 该请求打的单帧地址（断言确实发往目标端点，而不是被别的调用顶替）。 */
  url: string;
};

const CASES: Case[] = [
  {
    name: "updateStoryboardFrame（PUT 帧）",
    call: (frameId) =>
      updateStoryboardFrame(T, 2, { narration: "新旁白" }, frameId),
    url: `${FRAME_URL}/2`,
  },
  {
    name: "updateFrameLayout（PUT 帧·版式）",
    call: (frameId) => updateFrameLayout(T, 2, "VideoClipPage", frameId),
    url: `${FRAME_URL}/2`,
  },
  {
    name: "updateFrameVisualSource（PUT 帧·视觉来源）",
    call: (frameId) => updateFrameVisualSource(T, 2, "ai_video", frameId),
    url: `${FRAME_URL}/2`,
  },
  {
    name: "deleteFrame（DELETE 帧）",
    call: (frameId) => deleteFrame(T, 2, frameId),
    url: `${FRAME_URL}/2`,
  },
  {
    name: "reorderFrames（重排，X-Frame-Id = 被移动的那帧）",
    call: (frameId) => reorderFrames(T, 2, 0, frameId),
    url: `http://localhost:8001/api/video/tasks/${T}/storyboard/reorder`,
  },
  {
    name: "uploadFrameVisual（上传替换）",
    call: (frameId) =>
      uploadFrameVisual(
        T,
        2,
        new File(["x"], "a.png", { type: "image/png" }),
        frameId,
      ),
    url: `http://localhost:8001/api/video/tasks/${T}/frames/2/upload-visual`,
  },
  {
    name: "dismissFrameRegen（放弃重生）",
    call: (frameId) => dismissFrameRegen(T, 2, frameId),
    url: `http://localhost:8001/api/video/tasks/${T}/frames/2/regenerate/dismiss`,
  },
  {
    name: "regenerateFramePrompt（重生画面描述）",
    call: (frameId) => regenerateFramePrompt(T, 2, frameId),
    url: `${FRAME_URL}/2/regenerate_prompt`,
  },
];

describe.each(CASES)("$name", ({ call, url }) => {
  beforeEach(() => {
    mockFetch.mockReset();
    mockFetch.mockResolvedValueOnce(
      asRes({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ status: "ok" }),
      }),
    );
  });

  test("带帧 id → 请求头带 X-Frame-Id", async () => {
    await call(FID);

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const request = callAt(0);
    expect(request[0]).toBe(url);
    expect(frameHeaderOf(request)).toBe(FID);
  });

  test("帧 id 为 null → 不带 X-Frame-Id（按路径 index，旧客户端行为）", async () => {
    await call(null);

    expect(frameHeaderOf(callAt(0))).toBeNull();
  });

  test("帧 id 缺省 → 不带 X-Frame-Id", async () => {
    await call(undefined);

    expect(frameHeaderOf(callAt(0))).toBeNull();
  });
});

test("上传替换不替浏览器设 Content-Type（multipart 边界由浏览器生成），只多一个 X-Frame-Id", async () => {
  mockFetch.mockReset();
  mockFetch.mockResolvedValueOnce(
    asRes({
      ok: true,
      status: 200,
      json: () => Promise.resolve({ ok: true, path: "visuals/frame_0002.png" }),
    }),
  );

  await uploadFrameVisual(
    T,
    2,
    new File(["x"], "a.png", { type: "image/png" }),
    FID,
  );

  const headers = new Headers(
    (callAt(0)[1] as RequestInit | undefined)?.headers,
  );
  expect([...headers.keys()]).toEqual(["x-frame-id"]);
});

/** 后端 D3 的固定 409 文案（routers/video_gen.py `_FRAME_GONE_DETAIL`），逐字。 */
const FRAME_GONE = "该镜已被删除或位置已变化，请刷新后重试";

describe.each(CASES)("$name：失败时保留状态码", ({ call }) => {
  test("非 2xx → 抛 VideoApiError（status 与后端 detail 都在）", async () => {
    mockFetch.mockReset();
    mockFetch.mockResolvedValueOnce(
      asRes({
        ok: false,
        status: 409,
        json: () => Promise.resolve({ detail: FRAME_GONE }),
      }),
    );

    const err: unknown = await call(FID).catch((e: unknown) => e);

    expect(err).toBeInstanceOf(VideoApiError);
    expect(err).toMatchObject({ status: 409, message: FRAME_GONE });
  });
});

describe("isFrameGoneError：只认「409 + 固定文案」的 VideoApiError", () => {
  test("409 + 固定文案 → true", () => {
    expect(isFrameGoneError(new VideoApiError(FRAME_GONE_MESSAGE, 409))).toBe(
      true,
    );
  });

  test("不带状态码的普通 Error，即使文案相同 → false", () => {
    expect(isFrameGoneError(new Error(FRAME_GONE_MESSAGE))).toBe(false);
  });

  test("文案相同但不是 409 → false", () => {
    expect(isFrameGoneError(new VideoApiError(FRAME_GONE_MESSAGE, 500))).toBe(
      false,
    );
  });

  test("409 但文案不同（如「任务正在合成中」）→ false", () => {
    expect(
      isFrameGoneError(
        new VideoApiError("任务正在合成中，请等待完成后再操作", 409),
      ),
    ).toBe(false);
  });

  test("非 Error → false", () => {
    expect(isFrameGoneError(null)).toBe(false);
    expect(isFrameGoneError("x")).toBe(false);
  });
});
