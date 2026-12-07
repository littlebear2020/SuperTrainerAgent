/**
 * 2026-12-07 加固批 Task B（P0-3）：分镜路由分流层按 taskId 复位 + 路由页 key={taskId}。
 *
 * 修前：`StoryboardRouteSplit` 的 resolvedType 一旦落定就 enabled=false 且不随 taskId 重置；分镜路由页也没有
 * key={taskId}——同一动态路由在任务间切换时实例不重建：① 换任务后不再请求新任务的类型，按**上一个任务**的
 * 类型分流（remotion_course → AI 任务会渲染错编辑器）；② 编辑器组件（含按帧 index 存的确认窗 / 基线 ref）跨任务复用。
 *
 * Harness：createRoot + act（仓库刻意未装 @testing-library/react）；**真实 QueryClient + 真实 useVideoTask + 真实
 * StoryboardRouteSplit**（只桩 api.getVideoTask），两个编辑器换成挂载计数桩。
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import StoryboardPage from "@/app/workspace/video-gen/[taskId]/storyboard/page";
import { RemotionCourseStoryboard } from "@/components/workspace/video-gen/remotion-course-storyboard";
import { StoryboardRouteSplit } from "@/components/workspace/video-gen/storyboard-route-split";
import { VideoGenStoryboard } from "@/components/workspace/video-gen/video-gen-storyboard";
import { getVideoTask } from "@/core/video-gen/api";
import type * as VideoGenApi from "@/core/video-gen/api";

const h = vi.hoisted(() => ({
  /** 各编辑器的挂载记录（按挂载顺序记 taskId）。 */
  mounts: { course: [] as string[], default: [] as string[] },
}));

vi.mock("@/core/config", () => ({
  getBackendBaseURL: () => "http://localhost:8001",
}));

vi.mock("@/core/api/fetcher", () => ({ fetch: vi.fn() }));

// 只桩网络层：任务类型按 id 约定（vg_course* = remotion_course，其余 = ai_image）。useVideoTask 保留真实现。
vi.mock("@/core/video-gen/api", async (importOriginal) => {
  const actual = await importOriginal<typeof VideoGenApi>();
  return {
    ...actual,
    getVideoTask: vi.fn(async (taskId: string) => ({
      id: taskId,
      task_type: taskId.startsWith("vg_course")
        ? "remotion_course"
        : "ai_image",
      status: "draft",
    })),
  };
});

vi.mock("@/components/workspace/video-gen/video-gen-storyboard", async () => {
  const { useEffect, useRef } = await import("react");
  return {
    VideoGenStoryboard: ({ taskId }: { taskId: string }) => {
      // 只记挂载、不记重渲染：依赖数组带 taskId 只为满足 exhaustive-deps，复用实例换 props 不重复计数
      const counted = useRef(false);
      useEffect(() => {
        if (counted.current) return;
        counted.current = true;
        h.mounts.default.push(taskId);
      }, [taskId]);
      return null;
    },
  };
});

vi.mock(
  "@/components/workspace/video-gen/remotion-course-storyboard",
  async () => {
    const { useEffect, useRef } = await import("react");
    return {
      RemotionCourseStoryboard: ({ taskId }: { taskId: string }) => {
        const counted = useRef(false);
        useEffect(() => {
          if (counted.current) return;
          counted.current = true;
          h.mounts.course.push(taskId);
        }, [taskId]);
        return null;
      },
    };
  },
);

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

describe("分镜路由分流：按 taskId 复位 + 路由页 key（2026-12-07 加固批 P0-3）", () => {
  let container: HTMLDivElement;
  let root: Root;
  let qc: QueryClient;

  beforeEach(() => {
    h.mounts.course.length = 0;
    h.mounts.default.length = 0;
    vi.mocked(getVideoTask).mockClear();
    qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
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
  });

  /** TanStack 通知批处理走 setTimeout(0)：多等几拍让请求结果与 use(params) 的挂起恢复都落地。 */
  async function settle() {
    for (let i = 0; i < 4; i++) {
      await act(async () => {
        await new Promise<void>((r) => setTimeout(r, 0));
      });
    }
  }

  async function renderSplit(taskId: string) {
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <StoryboardRouteSplit
            taskId={taskId}
            renderCourse={(id) => <RemotionCourseStoryboard taskId={id} />}
            renderDefault={(id) => <VideoGenStoryboard taskId={id} />}
          />
        </QueryClientProvider>,
      );
    });
    await settle();
  }

  async function renderPage(taskId: string) {
    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <StoryboardPage params={Promise.resolve({ taskId })} />
        </QueryClientProvider>,
      );
    });
    await settle();
  }

  it("B⑧a 同一实例换 taskId：useVideoTask 重新请求（enabled 复位）、按新任务类型分流", async () => {
    await renderSplit("vg_ai");
    expect(getVideoTask).toHaveBeenCalledWith("vg_ai");
    expect(h.mounts.default).toEqual(["vg_ai"]);
    expect(h.mounts.course).toEqual([]);

    await renderSplit("vg_course"); // 换成 remotion_course 任务
    expect(getVideoTask).toHaveBeenCalledWith("vg_course"); // 修前：resolvedType 已落定 → enabled=false，不再请求
    expect(h.mounts.course).toEqual(["vg_course"]);
    expect(h.mounts.default).toEqual(["vg_ai"]); // 不得对课程任务渲染默认编辑器

    await renderSplit("vg_ai_2");
    expect(getVideoTask).toHaveBeenCalledWith("vg_ai_2");
    expect(h.mounts.default).toEqual(["vg_ai", "vg_ai_2"]);
  });

  it("B⑧b 页面级 key：换 taskId 后编辑器重新挂载——含回访类型已缓存的任务（此时没有骨架屏过渡，只有 key 能保证重挂载）", async () => {
    await renderPage("vg_ai");
    expect(h.mounts.default).toEqual(["vg_ai"]);

    await renderPage("vg_ai_2");
    expect(h.mounts.default).toEqual(["vg_ai", "vg_ai_2"]);

    await renderPage("vg_course");
    expect(h.mounts.course).toEqual(["vg_course"]);
    expect(h.mounts.default).toEqual(["vg_ai", "vg_ai_2"]); // 不得对课程任务渲染默认编辑器

    // 回访**类型已缓存**的任务：useVideoTask 直接命中缓存，分流层同帧渲染编辑器、不经过骨架屏——
    // 修前（无 key）复用上一条任务的编辑器实例，按帧 index 存的受理闸门 / 基线 ref 原样带到新任务同 index 帧上。
    await renderPage("vg_ai");
    expect(h.mounts.default).toEqual(["vg_ai", "vg_ai_2", "vg_ai"]);

    await renderPage("vg_ai_2");
    expect(h.mounts.default).toEqual(["vg_ai", "vg_ai_2", "vg_ai", "vg_ai_2"]);
    expect(h.mounts.course).toEqual(["vg_course"]);
  });
});
