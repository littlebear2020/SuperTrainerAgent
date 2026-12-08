import { expect, test, type Page } from "@playwright/test";

import {
  mockVideoAPI,
  type MockStoryboard,
  type MockStoryboardFrame,
} from "./utils/mock-video-api";

const TASK_ID = "vg-frame-identity-e2e";

/** 后端 D3 的固定 409 文案（routers/video_gen.py `_FRAME_GONE_DETAIL`），逐字。 */
const FRAME_GONE = "该镜已被删除或位置已变化，请刷新后重试";

/** 三镜的原始夹具（每次调用都是新对象）。 */
function makeFrames(): MockStoryboardFrame[] {
  return [0, 1, 2].map((i) => ({
    index: i,
    narration: `第 ${i + 1} 镜旁白`,
    image_prompt: `prompt ${i}`,
    duration: 4,
    visual_url: `https://example.com/old-${i}.png`,
    local_visual_path: null,
  }));
}

/** 三镜都有图：帧卡的预览入口是「重新生成」。 */
const STORYBOARD: MockStoryboard = {
  title: "帧身份 E2E",
  config: { video_type: "ai_image", width: 1080, height: 1920 },
  status: "draft",
  frames: makeFrames(),
  total_duration: 12,
  audio_ready: true,
};

// 夹具与 mock 共用同一引用（id 由 upsertStoryboard 就地补齐），mock 的删帧会原地改写 `frames`：同一个 worker
// 进程里后跑的用例会继承前一条留下的帧表与轮次字段（「响应丢失 → replayed」因此断言 round: 1、实得 2——
// 单 worker 必现，多 worker 看调度，CI 靠 retries: 2 换 worker 重试才过）。每条用例开始前重建。
test.beforeEach(() => {
  STORYBOARD.frames = makeFrames();
});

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

/** 有图帧卡的预览入口是「重新生成」。 */
function regen(page: Page, domIndex: number) {
  return page
    .locator(`#frame-card-${domIndex}`)
    .getByRole("button", { name: "重新生成" });
}

test("预览第 3 镜在途时删掉第 1 镜：结果落在原帧上（「分镜 2 画面已更新」+ 卡片显示新图），相邻帧无错误提示", async ({
  page,
}) => {
  const api = mockVideoAPI(page);
  api.seedTask({ id: TASK_ID, status: "draft", progress: 100 });
  api.upsertStoryboard(TASK_ID, STORYBOARD);
  // 第 3 镜的稳定身份：删帧重排后不变
  const movingId = frame(2).id;
  expect(movingId).toBeTruthy();

  await page.goto(`/workspace/video-gen/${TASK_ID}/storyboard`);
  await expect(page.getByText("分镜编辑器")).toBeVisible({ timeout: 10_000 });

  // 第 3 镜点「重新生成」：请求带帧 id（X-Frame-Id）与本次点击的 op id（Idempotency-Key）；
  // mock 与真实后端同序——同步写 running、开第 1 轮
  await regen(page, 2).click();
  await expect
    .poll(() => api.framePreviewRequests.length, { timeout: 5_000 })
    .toBe(1);
  expect(api.framePreviewRequests[0]).toMatchObject({
    method: "POST",
    url: `/api/video/tasks/${TASK_ID}/frames/2/preview`,
    frameId: movingId,
  });
  expect(api.framePreviewRequests[0]?.opId).toMatch(/^[0-9a-f-]{36}$/);
  expect(api.framePreviewResponses[0]).toMatchObject({
    status: "started",
    op_id: api.framePreviewRequests[0]?.opId,
    round: 1,
  });
  await expect(regen(page, 2)).toBeDisabled(); // 在途：转圈

  // 删掉第 1 镜（本页的删除入口；效果等同另一个标签页）
  await page.locator("#frame-card-0").getByTitle("删除该分镜").click();
  await page.getByRole("button", { name: "确定" }).click();

  // 后端重排 0..N：原第 3 镜现在是第 2 镜，仍在途——按帧 id 跟踪，没有被静默收口
  const moved = page.locator("#frame-card-1");
  await expect(moved.getByText("第 3 镜旁白")).toBeVisible({ timeout: 10_000 });
  await expect(regen(page, 1)).toBeDisabled();
  await expect(page.locator("#frame-card-2")).toHaveCount(0);
  await expect(page.getByText(/预览失败|预览超时|未能确认/)).toHaveCount(0);

  // 服务端本轮结束：终态带着本轮的 op 落回原来那一帧
  api.queuePreviewOutcome(TASK_ID, movingId ?? "", {
    state: "done",
    visualUrl: `https://example.com/new-${movingId}.png`,
    afterPolls: 1,
  });
  await expect(page.getByText("分镜 2 画面已更新")).toBeVisible({
    timeout: 10_000,
  });
  await expect(moved.getByRole("img", { name: "分镜 2" })).toHaveAttribute(
    "src",
    `https://example.com/new-${movingId}.png`,
  );
  await expect(regen(page, 1)).toBeEnabled();

  // 相邻帧没被改、没有任何错误提示；全程只发过一次请求
  await expect(page.getByRole("img", { name: "分镜 1" })).toHaveAttribute(
    "src",
    "https://example.com/old-1.png",
  );
  await expect(page.getByText("画面已更新")).toHaveCount(1);
  expect(api.framePreviewRequests).toHaveLength(1);
});

test("服务端已受理但响应丢失：自动重试用同一个 key 重发，命中 replayed——只开一轮、只提示一次", async ({
  page,
}) => {
  const api = mockVideoAPI(page);
  api.seedTask({ id: TASK_ID, status: "draft", progress: 100 });
  api.upsertStoryboard(TASK_ID, STORYBOARD);
  const targetId = frame(1).id ?? "";
  // 第一次 POST：mock 照常受理（写 running + 开轮），但响应在代理上丢了
  api.dropNextPreviewResponse();

  await page.goto(`/workspace/video-gen/${TASK_ID}/storyboard`);
  await expect(page.getByText("分镜编辑器")).toBeVisible({ timeout: 10_000 });
  await regen(page, 1).click();

  // 约 1 秒后重试：同一个 Idempotency-Key、同一个帧 id
  await expect
    .poll(() => api.framePreviewRequests.length, { timeout: 10_000 })
    .toBe(2);
  const [first, second] = api.framePreviewRequests;
  expect(second).toMatchObject({ opId: first?.opId, frameId: targetId });

  // 服务端视角：第一次开轮（started），第二次命中 replayed——没有第二轮
  expect(api.framePreviewResponses).toHaveLength(2);
  expect(api.framePreviewResponses[0]).toMatchObject({
    status: "started",
    op_id: first?.opId,
    round: 1,
  });
  expect(api.framePreviewResponses[1]).toMatchObject({
    status: "replayed",
    op_id: first?.opId,
    round: 1,
  });
  await expect(page.getByText(/未能确认|预览失败|预览超时/)).toHaveCount(0);

  api.queuePreviewOutcome(TASK_ID, targetId, {
    state: "done",
    visualUrl: "https://example.com/new-1.png",
    afterPolls: 1,
  });
  await expect(page.getByText("分镜 2 画面已更新")).toBeVisible({
    timeout: 10_000,
  });
  await expect(page.getByText("画面已更新")).toHaveCount(1);
  await expect(regen(page, 1)).toBeEnabled();
  expect(api.framePreviewRequests).toHaveLength(2);
});
