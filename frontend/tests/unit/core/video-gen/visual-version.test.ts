import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { expect, test } from "vitest";

import { visualUrlVersion } from "@/core/video-gen/visual-version";

test("same url + tick yields stable version (cache-friendly)", () => {
  expect(visualUrlVersion("https://tos.example.com/a.png", 0)).toBe(
    visualUrlVersion("https://tos.example.com/a.png", 0),
  );
});

test("new preview (new TOS url) changes version → browser refetches", () => {
  // 回归（2026-07-27 预览缓存不刷新）：预览本地化后同名文件被覆盖，
  // 仅靠 state 版本号无法感知；visual_url 每次重生成必变，版本必须跟着变。
  const v1 = visualUrlVersion("https://tos.example.com/img_v1.png?sig=aaa", 0);
  const v2 = visualUrlVersion("https://tos.example.com/img_v2.png?sig=bbb", 0);
  expect(v1).not.toBe(v2);
});

test("upload path (no new url) falls back to tick", () => {
  expect(visualUrlVersion(null, 3)).toBe("tick-3");
  expect(visualUrlVersion(undefined, 4)).toBe("tick-4");
  expect(visualUrlVersion(null, 3)).not.toBe(visualUrlVersion(null, 4));
});

test("same url + different local_visual_path changes version (D3: preview lands a new tagged file)", () => {
  // 2026-12-03 分镜画面隔离：Provider 可能对两次预览返回相同 URL，但本地路径每次预览必变
  // （img_NNNN_<tag>）——版本只看 URL 尾段时浏览器会继续显示旧图；有本地路径时版本并入路径。
  const url = "https://tos.example.com/same.png?sig=aaa";
  const v1 = visualUrlVersion(url, 0, "visuals/img_0000_aaaa.png");
  const v2 = visualUrlVersion(url, 0, "visuals/img_0000_bbbb.png");
  expect(v1).not.toBe(v2);
});

test("same url + same local_visual_path yields stable version", () => {
  const url = "https://tos.example.com/same.png?sig=aaa";
  expect(visualUrlVersion(url, 0, "visuals/img_0000_aaaa.png")).toBe(
    visualUrlVersion(url, 0, "visuals/img_0000_aaaa.png"),
  );
});

test("FrameCard local-frame src uses visualUrlVersion, not raw thumbVersion", () => {
  // 源码级守卫（heartbeat.test.ts / download-url.test.tsx 同款模式）：
  // 防止回退到 state-only 版本号导致同名文件覆盖后不刷新。
  // （局限：字面量匹配可被空格/拆行绕过——与既有守卫同款取舍，知其有限。）
  const src = readFileSync(
    resolve(
      __dirname,
      "../../../..",
      "src/components/workspace/video-gen/video-gen-storyboard.tsx",
    ),
    "utf-8",
  );
  expect(src).toContain("visualUrlVersion(");
  expect(src).not.toContain("?v=${thumbVersion}");
  // 2026-12-03 分镜画面隔离：调用点必须把 frame.local_visual_path 传进去（同 URL 新本地路径也要刷新）。
  // 先抹掉全部空白与折行尾逗号再匹配——prettier 会把长调用折成多行，裸字面量会被折行绕过。
  const compact = src.replace(/\s+/g, "").replace(/,\)/g, ")");
  expect(compact).toContain(
    "visualUrlVersion(frame.visual_url,uploadTick,frame.local_visual_path)",
  );
});
