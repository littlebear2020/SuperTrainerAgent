/**
 * 2026-12-03 分镜画面隔离计划 Task 4：帧条缩略图破缓存按目标分镜隔离。
 *
 * 修前 FrameStrip 收任务级单值 thumbVersion——任一帧重生/上传成功 bump 后，所有本地帧的 <img src>
 * 同时换 ?v=，制造「其他镜也在重生」的观感并无谓重取全部缩略图。现改为按帧版本映射 + 默认版本。
 *
 * 仓库无 @testing-library/react：createRoot + act 手写 harness（同目录 dom 测试同款）；
 * getFrameVisualUrl 桩成可观察的相对路径（BASE 走 env，直接断言 src 字符串）。
 */

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FrameStrip } from "@/components/workspace/video-gen/video-gen-frame-strip";
import type { StoryboardFrameData } from "@/core/video-gen/types";

// vi.mock 被提升到 import 之前，放在 import 组之后不影响桩生效
vi.mock("@/core/video-gen/api", () => ({
  getFrameVisualUrl: (taskId: string, i: number, v?: number) =>
    `/api/video/tasks/${taskId}/frames/${i}/visual${v ? `?v=${v}` : ""}`,
}));

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

function fr(i: number): StoryboardFrameData {
  return {
    index: i,
    narration: `n${i}`,
    image_prompt: `p${i}`,
    duration: 3,
    visual_url: `http://x/${i}.png`,
    visual_type: "image",
    local_visual_path: `visuals/img_000${i}.png`,
  } as StoryboardFrameData;
}

describe("帧条缩略图版本按帧隔离（2026-12-03 分镜画面隔离 Task 4）", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    // 选帧滚动 effect 调 container.scrollTo（happy-dom 无实现）——与本用例无关，桩掉
    Element.prototype.scrollTo = vi.fn();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
    document.body.innerHTML = "";
  });

  /** 帧 N 的缩略图 <img src>（alt=「帧 N」，1 基）→ src 字符串。 */
  function thumbSrcs(): Record<string, string> {
    const out: Record<string, string> = {};
    for (const img of Array.from(container.querySelectorAll("img"))) {
      if (img.alt.startsWith("帧 "))
        out[img.alt] = img.getAttribute("src") ?? "";
    }
    return out;
  }

  it("给定两键映射：只有这两帧的 <img src> 带 bump 版本，其余帧仍是默认版本", async () => {
    await act(async () => {
      root.render(
        <FrameStrip
          frames={[fr(0), fr(1), fr(2), fr(3)]}
          taskId="vg_1"
          thumbVersions={{ 1: 111, 2: 222 }}
          defaultThumbVersion={1000}
          taskType="ai_image"
        />,
      );
    });
    expect(thumbSrcs()).toEqual({
      "帧 1": "/api/video/tasks/vg_1/frames/0/visual?v=1000",
      "帧 2": "/api/video/tasks/vg_1/frames/1/visual?v=111",
      "帧 3": "/api/video/tasks/vg_1/frames/2/visual?v=222",
      "帧 4": "/api/video/tasks/vg_1/frames/3/visual?v=1000",
    });
  });

  it("不给映射：全部帧用默认版本（兼容旧调用方）", async () => {
    await act(async () => {
      root.render(
        <FrameStrip
          frames={[fr(0), fr(1)]}
          taskId="vg_1"
          defaultThumbVersion={1000}
          taskType="ai_image"
        />,
      );
    });
    expect(thumbSrcs()).toEqual({
      "帧 1": "/api/video/tasks/vg_1/frames/0/visual?v=1000",
      "帧 2": "/api/video/tasks/vg_1/frames/1/visual?v=1000",
    });
  });
});
