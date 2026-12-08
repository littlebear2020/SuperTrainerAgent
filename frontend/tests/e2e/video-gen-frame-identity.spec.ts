import { expect, test } from "@playwright/test";

import {
  mockVideoAPI,
  type MockStoryboard,
  type MockStoryboardFrame,
} from "./utils/mock-video-api";

const TASK_ID = "vg-frame-identity-e2e";

/** 后端 D3 的固定 409 文案（routers/video_gen.py `_FRAME_GONE_DETAIL`），逐字。 */
const FRAME_GONE = "该镜已被删除或位置已变化，请刷新后重试";

/** 三镜都有图：帧卡的预览入口是「重新生成」。 */
const STORYBOARD: MockStoryboard = {
  title: "帧身份 E2E",
  config: { video_type: "ai_image", width: 1080, height: 1920 },
  status: "draft",
  frames: [0, 1, 2].map(
    (i): MockStoryboardFrame => ({
      index: i,
      narration: `第 ${i + 1} 镜旁白`,
      image_prompt: `prompt ${i}`,
      duration: 4,
      visual_url: `https://example.com/old-${i}.png`,
      local_visual_path: null,
    }),
  ),
  total_duration: 12,
  audio_ready: true,
};

/** 与 video-gen-storyboard-edit.spec.ts 同一份 PNG 夹具（mock 不校验内容）。 */
const PNG = Buffer.from(
  "89504e470d0a1a0a0000000d4948445200000001000000010806000000",
  "hex",
);

/** 夹具里的第 id 镜（同 spec 与 mock 共用同一引用：id 由 upsertStoryboard 就地补齐）。 */
function frame(id: number): MockStoryboardFrame {
  const f = STORYBOARD.frames?.[id];
  if (!f) throw new Error(`夹具缺第 ${id + 1} 镜`);
  return f;
}

test("过期页面上传替换：另一个标签页删过这一帧 → 409 固定文案，不落到别的帧，分镜重新拉取", async ({
  page,
}) => {
  const api = mockVideoAPI(page);
  api.seedTask({ id: TASK_ID, status: "draft", progress: 100 });
  api.upsertStoryboard(TASK_ID, STORYBOARD);
  // upsertStoryboard 就地给帧补 id（32 位十六进制）：第 2 镜的稳定身份
  const goneId = frame(1)?.id;
  expect(goneId).toBeTruthy();

  await page.goto(`/workspace/video-gen/${TASK_ID}/storyboard`);
  await expect(page.getByText("分镜编辑器")).toBeVisible({ timeout: 10_000 });
  await expect(page.locator("#frame-card-2")).toBeVisible();

  // 另一个标签页删掉了第 2 镜：服务端已重排为 [第 1 镜, 第 3 镜]，本页还停在旧数据上
  api.upsertStoryboard(TASK_ID, {
    ...STORYBOARD,
    frames: [frame(0), frame(2)].map((f, i) => ({ ...f, index: i })),
  });

  // 本页在「第 2 镜」的卡片上传替换：请求带的帧 id 在盘上已不存在
  const [request] = await Promise.all([
    page.waitForRequest((r) =>
      r.url().endsWith(`/tasks/${TASK_ID}/frames/1/upload-visual`),
    ),
    page.locator("#frame-card-1").locator('input[type="file"]').setInputFiles({
      name: "replacement.png",
      mimeType: "image/png",
      buffer: PNG,
    }),
  ]);
  expect(request.headers()["x-frame-id"]).toBe(goneId);

  await expect(page.getByText(FRAME_GONE)).toBeVisible({ timeout: 10_000 });
  // 分镜重新拉取：页面跟上盘面现值（两张卡片），第 3 镜没有被改成上传的图
  await expect(page.locator("#frame-card-2")).toHaveCount(0);
  await expect(
    page.locator("#frame-card-1").getByText("第 3 镜旁白"),
  ).toBeVisible();
  await expect(page.locator("#frame-card-1 img")).toHaveAttribute(
    "src",
    "https://example.com/old-2.png",
  );
  expect(api.uploadVisualRequests).toHaveLength(1);
});
