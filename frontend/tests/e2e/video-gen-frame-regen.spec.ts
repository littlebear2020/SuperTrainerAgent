/**
 * PR3（2026-11-29 单镜重生计划 §7 Task 11）：单镜重生 / 重合成的真实浏览器行为验收（mock 零付费）。
 *
 * 覆盖：ai_image / ai_video 成功链路、目标镜失败（无假成功）、放弃重生、stage 分流（tts / 新画面已提交）、
 * 迟到上一轮 done 忽略、already_running、运行中刷新、双击、本地等待超时、failed 直开、移动端无横向溢出、
 * 字幕保存 ass_warning。不以 URL/指纹判成功；终态由 mock queueRegenOutcome 在轮询中落到帧上。
 * 不使用 networkidle 充当异步完成条件。
 *
 * 帧身份计划 PR5（2026-12-08）：重生按「帧 id + 本轮 op_id」结案。请求头、replayed、接回（D11）、
 * 文案按帧上的 regen_mode（D12）在这里做真实浏览器验收；mock 的重生路由与后端 regenerate_frame 路由同序（§3.4）。
 */
import { expect, test, type Page } from "@playwright/test";

import {
  mockVideoAPI,
  type MockStoryboard,
  type MockStoryboardFrame,
  type MockVideoAPI,
} from "./utils/mock-video-api";

const TASK_ID = "vg_regen_e2e";
/** 目标镜（0 基下标）；帧条标签与提示文案均为 1 基（FRAME + 1）。 */
const FRAME = 1;
const FRAME_LABEL = FRAME + 1;
const UPDATED = `帧 ${FRAME_LABEL} 画面已更新`;
const ACCEPTED = "已受理，正在重新生成画面";

function frame(
  i: number,
  over: Partial<MockStoryboardFrame> = {},
): MockStoryboardFrame {
  return {
    index: i,
    narration: `第 ${i + 1} 帧旁白`,
    image_prompt: `prompt ${i}`,
    duration: 4,
    visual_source: "ai_image",
    visual_type: "image",
    visual_url: `https://cdn.example/old-${i}.png`,
    local_visual_path: `visuals/img_000${i}.png`,
    ...over,
  };
}

function storyboardFor(
  taskType: string,
  frames: MockStoryboardFrame[],
): MockStoryboard {
  return {
    title: "单镜重生验收",
    config: { video_type: taskType, width: 1080, height: 1920 },
    status: "ready",
    frames,
    total_duration: 8,
    audio_ready: true,
  };
}

function seedReadyTask(
  mock: MockVideoAPI,
  taskType: "ai_image" | "ai_video" = "ai_image",
  extra: { dirty_frames?: number[] } = {},
) {
  mock.seedTask({
    id: TASK_ID,
    status: "ready",
    task_type: taskType,
    title: "regen e2e",
    thumbnail_url: `/api/video/tasks/${TASK_ID}/thumbnail`,
    delivery: {
      file_name: "output.mp4",
      file_size: 1024,
      file_updated_at: "2026-11-29T00:00:00Z",
      media_kind: "video",
      exists: true,
    },
    ...extra,
  });
}

async function openDetail(page: Page) {
  await page.goto(`/workspace/video-gen/${TASK_ID}`);
  await expect(page.getByTestId("storyboard-strip-section")).toBeVisible({
    timeout: 10_000,
  });
}

/** 帧条目标镜条目（按 title 定位：可访问名含徽标文案，且 dnd-kit 不可排序帧带 aria-disabled）。 */
function frameItem(page: Page) {
  return page
    .getByTestId("storyboard-strip-section")
    .locator(`[title^="#${FRAME_LABEL}（"]`)
    .first();
}

async function clickFrame(page: Page) {
  const item = frameItem(page);
  await expect(item).toBeVisible();
  // 等 React 挂载完事件处理器再点（SSR 首屏可点但未 hydrate）
  await item.evaluate(
    (el) =>
      new Promise<void>((resolve) => {
        const hydrated = () =>
          Object.keys(el).some((k) => k.startsWith("__reactProps"));
        if (hydrated()) return resolve();
        const started = Date.now();
        const t = setInterval(() => {
          if (hydrated() || Date.now() - started > 10_000) {
            clearInterval(t);
            resolve();
          }
        }, 50);
      }),
  );
  // aria-disabled 只是 dnd-kit「不可拖拽」标记，不是交互禁用；force 跳过 actionability 等待
  await item.click({ force: true });
  await expect(page.getByTestId("frame-regen-visual")).toBeVisible({
    timeout: 5_000,
  });
}

/** 帧条目标镜的缩略图元素（图 / 视频帧共用 `?v=` 版本号），取 src 观察刷新。 */
function thumb(page: Page) {
  return frameItem(page).locator("img, video").first();
}

function recomposeButton(page: Page) {
  return page
    .getByTestId("storyboard-strip-section")
    .getByRole("button", { name: /^(重新合成|重试合成)$/ });
}

async function mainVideoSrc(page: Page) {
  return page.locator("video[controls]").first().getAttribute("src");
}

/** 播种分镜并返回目标镜的稳定 id（upsertStoryboard 就地按位置补 id，帧身份计划 D1：重生按帧 id 寻址与跟踪）。 */
function seedStoryboard(
  mock: MockVideoAPI,
  taskType: "ai_image" | "ai_video",
  frames: MockStoryboardFrame[],
) {
  mock.upsertStoryboard(TASK_ID, storyboardFor(taskType, frames));
  return frames[FRAME]?.id ?? "";
}

/**
 * 另一个标签页对同一帧发起重生：从页面上下文发一次带它自己 Idempotency-Key 的 POST——
 * 走与本页同一个 mock 路由与在途登记（不带头 = 旧客户端口径，按路径 index 定位）。
 */
async function otherTabRegen(page: Page, opId: string) {
  return page.evaluate(
    async ({ taskId, frameIndex, opId }) => {
      const res = await fetch(
        `/api/video/tasks/${taskId}/frames/${frameIndex}/regenerate`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "Idempotency-Key": opId,
          },
          body: JSON.stringify({ mode: "visual_only" }),
        },
      );
      return (await res.json()) as unknown;
    },
    { taskId: TASK_ID, frameIndex: FRAME, opId },
  );
}

for (const taskType of ["ai_image", "ai_video"] as const) {
  test(`${taskType}: 单镜重生 → done → 帧条刷新 → 重新合成 → 成片按交付时间刷新`, async ({
    page,
  }) => {
    const mock = mockVideoAPI(page);
    const frames =
      taskType === "ai_video"
        ? [
            frame(0),
            frame(1, {
              visual_type: "video",
              visual_url: "https://cdn.example/old-1.mp4",
              local_visual_path: "visuals/shot_0001.mp4",
            }),
          ]
        : [frame(0), frame(1)];
    seedReadyTask(mock, taskType);
    const targetId = seedStoryboard(mock, taskType, frames);
    await openDetail(page);
    const srcBefore = await mainVideoSrc(page);
    await clickFrame(page);
    const oldThumb = await thumb(page).getAttribute("src");
    expect(oldThumb).toBeTruthy();

    await page.getByTestId("frame-regen-visual").click();
    // 202 只提示受理，不提示成功
    await expect(page.getByText(ACCEPTED)).toBeVisible({ timeout: 5_000 });
    await expect(page.getByText(UPDATED)).toHaveCount(0);
    expect(mock.regenerateRequests).toHaveLength(1);
    expect(mock.regenerateRequests[0]?.body).toEqual({ mode: "visual_only" });
    // 帧身份计划 PR5：请求带帧 id 与本次点击的 op id；mock 与真实后端同序开第 1 轮
    expect(mock.frameRegenRequests[0]).toMatchObject({
      method: "POST",
      frameId: targetId,
      mode: "visual_only",
    });
    expect(mock.frameRegenRequests[0]?.opId).toMatch(/^[0-9a-f-]{36}$/);
    expect(mock.frameRegenResponses[0]).toMatchObject({
      status: "started",
      op_id: mock.frameRegenRequests[0]?.opId,
      round: 1,
      mode: "visual_only",
    });
    // 点击即跟踪：本轮终态到达前「重生画面」一直在途
    await expect(page.getByTestId("frame-regen-visual")).toBeDisabled();

    mock.queueRegenOutcome(TASK_ID, FRAME, { state: "done" });
    await expect(page.getByText(UPDATED)).toBeVisible({ timeout: 15_000 });
    await expect
      .poll(async () => (await thumb(page).getAttribute("src")) !== oldThumb, {
        timeout: 10_000,
      })
      .toBe(true);
    await expect(page.getByText("1 处修改待合成")).toBeVisible({
      timeout: 10_000,
    });

    await expect(recomposeButton(page)).toBeEnabled({ timeout: 10_000 });
    await recomposeButton(page).click();
    await page.getByRole("button", { name: "确认合成" }).click();
    // 成片为新产物：主播放器 src 的版本参数变化（交付 file_updated_at 驱动）
    await expect
      .poll(async () => (await mainVideoSrc(page)) !== srcBefore, {
        timeout: 20_000,
      })
      .toBe(true);
    await expect(page.getByText("1 处修改待合成")).toHaveCount(0, {
      timeout: 10_000,
    });
    expect(mock.retryRequests).toHaveLength(1);
  });
}

test("目标镜失败：无假成功 toast、旧镜保留、错误可见、重合成禁用并给出下一步", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [frame(0), frame(1)]),
  );
  await openDetail(page);
  await clickFrame(page);
  const oldThumb = await thumb(page).getAttribute("src");
  await page.getByTestId("frame-regen-visual").click();
  await expect(page.getByText(ACCEPTED)).toBeVisible({ timeout: 5_000 });
  // 受理后再排终态（mock 对新一轮受理会作废该帧旧的排队终态）
  mock.queueRegenOutcome(TASK_ID, FRAME, {
    state: "error",
    regen_error: `第 ${FRAME_LABEL} 镜画面重生失败：image provider down`,
    regen_failed_stage: "visual",
    visual_committed: false,
    afterPolls: 1,
  });
  await expect(
    page.getByText(
      `帧 ${FRAME_LABEL} 重新生成失败：第 ${FRAME_LABEL} 镜画面重生失败：image provider down`,
    ),
  ).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText(UPDATED)).toHaveCount(0);
  expect(await thumb(page).getAttribute("src")).toBe(oldThumb);
  await expect(page.getByTestId("frame-regen-error")).toContainText(
    "放弃本次重生、沿用旧画面",
  );
  await expect(recomposeButton(page)).toBeDisabled();
  await expect(recomposeButton(page)).toHaveAttribute(
    "title",
    new RegExp(`第 ${FRAME_LABEL} 镜画面重生失败未解决`),
  );
  expect(mock.retryRequests).toHaveLength(0);
  // 轮询落下的终态必须是服务端状态（不只是本次响应）：放弃端点按它校验 → 放弃成功、错误块消失
  await page.getByTestId("frame-regen-dismiss").click();
  await page.getByTestId("frame-regen-dismiss-confirm").click();
  await expect(
    page.getByText(`已放弃第 ${FRAME_LABEL} 帧本次重生，沿用旧画面`),
  ).toBeVisible({ timeout: 5_000 });
  await expect(page.getByTestId("frame-regen-error")).toHaveCount(0, {
    timeout: 10_000,
  });
});

test("部分成功：画面已提交但配音失败 → 新镜可见、错误可见、无「画面已更新」", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [frame(0), frame(1)]),
  );
  await openDetail(page);
  await clickFrame(page);
  const oldThumb = await thumb(page).getAttribute("src");
  await page.getByTestId("frame-regen-visual").click();
  await expect(page.getByText(ACCEPTED)).toBeVisible({ timeout: 5_000 });
  mock.queueRegenOutcome(TASK_ID, FRAME, {
    state: "error",
    regen_error: `第 ${FRAME_LABEL} 镜配音失败：doubao down`,
    regen_failed_stage: "tts",
    visual_committed: true,
    afterPolls: 1,
  });
  await expect(
    page.getByText(
      `帧 ${FRAME_LABEL} 重新生成失败：第 ${FRAME_LABEL} 镜配音失败：doubao down`,
    ),
  ).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText(UPDATED)).toHaveCount(0);
  // 新画面已落盘：帧条缩略图必须刷新到新镜（不能停在缓存的旧画面）
  await expect
    .poll(async () => (await thumb(page).getAttribute("src")) !== oldThumb, {
      timeout: 10_000,
    })
    .toBe(true);
  await expect(page.getByTestId("frame-regen-error")).toContainText(
    "请点「重生配音」重新配音",
  );
  await expect(page.getByTestId("frame-regen-dismiss")).toHaveCount(0);
  await expect(recomposeButton(page)).toHaveAttribute(
    "title",
    new RegExp(`第 ${FRAME_LABEL} 镜配音失败未解决`),
  );
});

test("放弃重生：二次确认 → 状态清空 → 重合成按钮可用 → 无「画面已更新」", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock, "ai_image", { dirty_frames: [FRAME] });
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [
      frame(0),
      frame(1, {
        regen_state: "error",
        regen_error: `第 ${FRAME_LABEL} 镜画面重生失败：provider down`,
        regen_failed_stage: "visual",
        visual_committed: false,
        regen_state_at: "2026-11-29T00:00:00Z",
      }),
    ]),
  );
  await openDetail(page);
  await clickFrame(page);
  const oldThumb = await thumb(page).getAttribute("src");
  await expect(recomposeButton(page)).toBeDisabled();
  const dismiss = page.getByTestId("frame-regen-dismiss");
  await dismiss.click();
  await expect(
    page.getByText("确认沿用重生前的画面？（本次未生成新画面）"),
  ).toBeVisible();
  await page.getByTestId("frame-regen-dismiss-confirm").click();
  await expect(
    page.getByText(`已放弃第 ${FRAME_LABEL} 帧本次重生，沿用旧画面`),
  ).toBeVisible({ timeout: 5_000 });
  await expect(page.getByText(UPDATED)).toHaveCount(0);
  expect(mock.dismissRequests).toHaveLength(1);
  await expect(page.getByTestId("frame-regen-error")).toHaveCount(0, {
    timeout: 10_000,
  });
  expect(await thumb(page).getAttribute("src")).toBe(oldThumb);
  await expect(recomposeButton(page)).toBeEnabled({ timeout: 10_000 });
});

test("stage=tts 的 error 帧：不显示放弃、提示重配配音、重合成禁用原因为配音", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock, "ai_image", { dirty_frames: [FRAME] });
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [
      frame(0),
      frame(1, {
        regen_state: "error",
        regen_error: `第 ${FRAME_LABEL} 镜配音失败：doubao down`,
        regen_failed_stage: "tts",
        visual_committed: true,
        regen_state_at: "2026-11-29T00:00:00Z",
      }),
    ]),
  );
  await openDetail(page);
  await clickFrame(page);
  await expect(page.getByTestId("frame-regen-error")).toContainText(
    "请点「重生配音」重新配音",
  );
  await expect(page.getByTestId("frame-regen-dismiss")).toHaveCount(0);
  await expect(recomposeButton(page)).toBeDisabled();
  await expect(recomposeButton(page)).toHaveAttribute(
    "title",
    new RegExp(`第 ${FRAME_LABEL} 镜配音失败未解决`),
  );
});

test("stage=visual 但新画面已提交（visual_committed=true）：不显示放弃", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [
      frame(0),
      frame(1, {
        regen_state: "error",
        regen_error: "x",
        regen_failed_stage: "visual",
        visual_committed: true,
        regen_state_at: "2026-11-29T00:00:00Z",
      }),
    ]),
  );
  await openDetail(page);
  await clickFrame(page);
  await expect(page.getByTestId("frame-regen-error")).toContainText(
    "新画面已保存，请重试画面",
  );
  await expect(page.getByTestId("frame-regen-dismiss")).toHaveCount(0);
});

test("进程重启式 stale running（读出折算 error、无阶段）：错误可见、不可放弃、重试可恢复", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  // 后端 fold_stale_running_states：>10min 的 running → error + 固定文案，阶段保持原值（首发重生无阶段）
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [
      frame(0),
      frame(1, {
        regen_state: "error",
        regen_error: "重新生成中断，请重试",
        regen_failed_stage: null,
        visual_committed: false,
        regen_state_at: "2026-11-29T00:00:00Z",
      }),
    ]),
  );
  await openDetail(page);
  await clickFrame(page);
  const err = page.getByTestId("frame-regen-error");
  await expect(err).toContainText("重新生成中断，请重试");
  await expect(err).toContainText("请重新生成");
  await expect(page.getByTestId("frame-regen-dismiss")).toHaveCount(0);
  await expect(recomposeButton(page)).toBeDisabled();
  await expect(recomposeButton(page)).toHaveAttribute(
    "title",
    new RegExp(`第 ${FRAME_LABEL} 镜重新生成失败未解决：请重试`),
  );
  // 重试 → 受理 → done 结案，重合成恢复可用
  await page.getByTestId("frame-regen-visual").click();
  await expect(page.getByText(ACCEPTED)).toBeVisible({ timeout: 5_000 });
  mock.queueRegenOutcome(TASK_ID, FRAME, { state: "done", afterPolls: 1 });
  await expect(page.getByText(UPDATED)).toBeVisible({ timeout: 15_000 });
  await expect(recomposeButton(page)).toBeEnabled({ timeout: 10_000 });
});

test("刷新后仍在 running 的他处 audio_only 轮次（有 op）：接回 → done 提示「配音已更新」，不冒「画面已更新」、帧条不刷新", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  // 该帧此前成功重生过画面（committed 持久保留），本次是别处发起的 audio_only（画面不动）：
  // 帧 running、带着那一轮的 op——刷新后本页没有点击记录，按帧上的 op 接回
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [
      frame(0),
      frame(1, {
        regen_state: "running",
        regen_state_at: new Date().toISOString(),
        regen_op_id: "elsewhere-audio",
        regen_round: 3,
        regen_mode: "audio_only",
        visual_committed: true,
      }),
    ]),
  );
  await openDetail(page);
  const oldThumb = await thumb(page).getAttribute("src");
  mock.queueRegenOutcome(TASK_ID, FRAME, {
    state: "done",
    visual_committed: false,
    afterPolls: 2,
  });
  await expect(page.getByText(`帧 ${FRAME_LABEL} 配音已更新`)).toBeVisible({
    timeout: 20_000,
  });
  await expect(page.getByText(UPDATED)).toHaveCount(0);
  expect(await thumb(page).getAttribute("src")).toBe(oldThumb);
});

test("帧上没有 regen_mode 的轮次（部署前开的）：接回后 done 只提示「重新生成完成」，不冒「画面已更新」、帧条不刷新", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [
      frame(0),
      frame(1, {
        regen_state: "running",
        regen_state_at: new Date().toISOString(),
        regen_op_id: "legacy-op",
        regen_round: 2,
        visual_committed: false,
      }),
    ]),
  );
  await openDetail(page);
  const oldThumb = await thumb(page).getAttribute("src");
  // done 缺省提交画面并写新路径：页面不知道这一轮是什么模式，不冒「画面已更新」、不换缩略图
  mock.queueRegenOutcome(TASK_ID, FRAME, { state: "done", afterPolls: 2 });
  await expect(page.getByText(`帧 ${FRAME_LABEL} 重新生成完成`)).toBeVisible({
    timeout: 20_000,
  });
  await expect(page.getByText(UPDATED)).toHaveCount(0);
  expect(await thumb(page).getAttribute("src")).toBe(oldThumb);
});

test("部署前遗留的 running（没有 op_id）：不接回、不提示（由服务端折算收口）", async ({
  page,
}) => {
  const toasts = await watchToasts(page);
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [
      frame(0),
      frame(1, {
        regen_state: "running",
        regen_state_at: new Date().toISOString(),
        visual_committed: false,
      }),
    ]),
  );
  await openDetail(page);
  mock.queueRegenOutcome(TASK_ID, FRAME, { state: "done", afterPolls: 2 });
  // 3s 一拍：留足两拍以上的余量让轮询把终态读到页面，期间不出现任何重生提示
  await page.waitForTimeout(10_000);
  expect(await toasts.inserts("画面已更新")).toBe(0);
  expect(await toasts.inserts("配音已更新")).toBe(0);
  expect(await toasts.inserts("重新生成完成")).toBe(0);
});

test("迟到的开轮前画面（上一轮的 done，op 是上一轮的）必须被忽略，只以本轮 done 结案", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  // 上一轮（第 1 轮、op = prev-round）早已结束
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [
      frame(0),
      frame(1, {
        regen_state: "done",
        regen_state_at: "2026-11-28T00:00:00Z",
        regen_op_id: "prev-round",
        regen_round: 1,
        regen_mode: "visual_only",
        visual_committed: true,
      }),
    ]),
  );
  await openDetail(page);
  await clickFrame(page);
  await page.getByTestId("frame-regen-visual").click();
  await expect(page.getByText(ACCEPTED)).toBeVisible({ timeout: 5_000 });
  // 本轮是第 2 轮、op = 本次点击的 key
  expect(mock.frameRegenResponses[0]).toMatchObject({
    status: "started",
    round: 2,
  });
  expect(mock.frameRegenResponses[0]?.op_id).toBe(
    mock.frameRegenRequests[0]?.opId,
  );
  // 本轮受理后，服务端先回一次迟到的开轮前画面（上一轮的 done + 上一轮的 op），再回本轮 done
  mock.queueRegenOutcome(TASK_ID, FRAME, {
    state: "done",
    staleDoneFirst: true,
    afterPolls: 2,
  });
  // 乱序期间不得出现成功提示；最终以本轮 done 结案且成功提示只出现一次
  await expect(page.getByText(UPDATED)).toHaveCount(0, { timeout: 4_000 });
  await expect(page.getByText(UPDATED)).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText(UPDATED)).toHaveCount(1);
});

test("already_running：他标签页已发起 → 盯上在途的那一轮（op 是他人的）→ 该轮 done 后结案", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  const targetId = seedStoryboard(mock, "ai_image", [frame(0), frame(1)]);
  await openDetail(page);
  await clickFrame(page);
  // 他标签页在本页上次轮询之后发起：服务端已 running（第 1 轮、op = 他标签页的 key），本页缓存仍是空闲
  expect(await otherTabRegen(page, "other-tab-op")).toMatchObject({
    status: "started",
    op_id: "other-tab-op",
    round: 1,
    mode: "visual_only",
  });
  await page.getByTestId("frame-regen-visual").click();
  await expect(
    page.getByText(`第 ${FRAME_LABEL} 帧正在重新生成，等待完成`),
  ).toBeVisible({ timeout: 5_000 });
  await expect(page.getByText(ACCEPTED)).toHaveCount(0);
  // 本页这次点击的 key 加入了在途的那一轮：响应里是他人那一轮的 op
  expect(mock.frameRegenRequests.at(-1)).toMatchObject({ frameId: targetId });
  expect(mock.frameRegenRequests.at(-1)?.opId).not.toBe("other-tab-op");
  expect(mock.frameRegenResponses.at(-1)).toMatchObject({
    status: "already_running",
    op_id: "other-tab-op",
    round: 1,
  });
  await expect(recomposeButton(page)).toHaveAttribute(
    "title",
    /正在重新生成，完成后再合成/,
  );
  mock.queueRegenOutcome(TASK_ID, FRAME, { state: "done", afterPolls: 2 });
  await expect(page.getByText(UPDATED)).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("1 处修改待合成")).toBeVisible({
    timeout: 10_000,
  });
});

test("运行中刷新页面后仍到达终态（服务端已 running → 页面重新跟踪）", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [frame(0), frame(1)]),
  );
  await openDetail(page);
  await clickFrame(page);
  await page.getByTestId("frame-regen-visual").click();
  await expect(page.getByText(ACCEPTED)).toBeVisible({ timeout: 5_000 });
  mock.queueRegenOutcome(TASK_ID, FRAME, { state: "done", afterPolls: 3 });
  await page.reload();
  await expect(page.getByTestId("storyboard-strip-section")).toBeVisible({
    timeout: 10_000,
  });
  await expect(page.getByText(UPDATED)).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText(UPDATED)).toHaveCount(1);
});

test("双击重生：只受理一次、只开一轮，成功提示只出现一次", async ({ page }) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [frame(0), frame(1)]),
  );
  await openDetail(page);
  await clickFrame(page);
  await page.getByTestId("frame-regen-visual").dblclick();
  await expect(page.getByText(ACCEPTED)).toBeVisible({ timeout: 5_000 });
  mock.queueRegenOutcome(TASK_ID, FRAME, { state: "done", afterPolls: 2 });
  await expect(page.getByText(UPDATED)).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText(UPDATED)).toHaveCount(1);
  // 点击即跟踪：第一击之后按钮即在途，第二击穿不过前端禁用；即便穿过，服务端也只会 already_running（不重复付费受理）
  const accepted = mock.regenerateRequests.length;
  expect(accepted).toBeGreaterThanOrEqual(1);
  expect(accepted).toBeLessThanOrEqual(2);
  expect(
    mock.frameRegenResponses.filter((r) => r.status === "started"),
  ).toHaveLength(1);
});

test("服务端已受理但响应丢失：自动重试用同一个 key 重发，命中 replayed——只开一轮、只结案一次", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  const targetId = seedStoryboard(mock, "ai_image", [frame(0), frame(1)]);
  // 第一次 POST：mock 照常受理（写 running + 开轮），但响应在代理上丢了
  mock.dropNextRegenResponse();
  await openDetail(page);
  await clickFrame(page);
  await page.getByTestId("frame-regen-visual").click();

  // 约 1 秒后重试：同一个 Idempotency-Key、同一个帧 id
  await expect
    .poll(() => mock.frameRegenRequests.length, { timeout: 10_000 })
    .toBe(2);
  const [first, second] = mock.frameRegenRequests;
  expect(second).toMatchObject({ opId: first?.opId, frameId: targetId });
  // 服务端视角：第一次开轮（started），第二次命中 replayed——没有第二轮
  expect(mock.frameRegenResponses).toHaveLength(2);
  expect(mock.frameRegenResponses[0]).toMatchObject({
    status: "started",
    op_id: first?.opId,
    round: 1,
  });
  expect(mock.frameRegenResponses[1]).toMatchObject({
    status: "replayed",
    op_id: first?.opId,
    round: 1,
  });
  await expect(page.getByText(ACCEPTED)).toBeVisible({ timeout: 5_000 });
  await expect(page.getByText(/未能确认|重新生成失败/)).toHaveCount(0);

  mock.queueRegenOutcome(TASK_ID, FRAME, { state: "done", afterPolls: 1 });
  await expect(page.getByText(UPDATED)).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText(UPDATED)).toHaveCount(1);
  expect(mock.frameRegenRequests).toHaveLength(2);
});

/** 从页面上下文直接调 mock 接口（不经过 UI）：与 otherTabRegen 走同一条 page.route。 */
async function callApi(
  page: Page,
  method: "GET" | "POST" | "PUT",
  path: string,
  init: { headers?: Record<string, string>; body?: unknown } = {},
) {
  return page.evaluate(
    async ({ method, path, headers, body }) => {
      const res = await fetch(path, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      return { status: res.status, json: (await res.json()) as unknown };
    },
    { method, path, headers: init.headers ?? {}, body: init.body },
  );
}

test("mock 自证：排队终态与在途登记只属于它们的那一轮（被拒的 POST、整盘替换之后都不落到新轮次上）", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  // 十几次直接 fetch 的自证：机器负载高时（并发 + 别的会话）留足预算
  test.setTimeout(90_000);
  seedReadyTask(mock);
  const frames = [frame(0), frame(1)];
  seedStoryboard(mock, "ai_image", frames);
  // 任意同源页面即可：直接 fetch 不经过 UI。这里由路由直接回一页空文档——不加载应用（落地页在并发 /
  // 机器负载高时要十几秒，会把用例的 30 秒预算耗光），页面自身的轮询也不参与，轮询次数才可控
  await page.route("**/mock-self-check", (route) =>
    route.fulfill({
      contentType: "text/html",
      body: "<!doctype html><title>mock</title>",
    }),
  );
  await page.goto("/mock-self-check");
  const framesOf = (json: unknown) =>
    (json as { frames: Array<Record<string, unknown>> }).frames;
  const storyboardPath = `/api/video/tasks/${TASK_ID}/storyboard`;

  // 重生：先排一条终态，POST 被 400 拒绝（Idempotency-Key 不合法）——不会再有轮次来消费它
  mock.queueRegenOutcome(TASK_ID, FRAME, { state: "done" });
  const regenPath = `/api/video/tasks/${TASK_ID}/frames/${FRAME}/regenerate`;
  const rejected = await callApi(page, "POST", regenPath, {
    headers: { "Idempotency-Key": "bad key!" },
    body: { mode: "all" },
  });
  expect(rejected.status).toBe(400);
  const accepted = await callApi(page, "POST", regenPath, {
    headers: {
      "X-Frame-Id": frames[FRAME]?.id ?? "",
      "Idempotency-Key": "op-after-reject",
    },
    body: { mode: "all" },
  });
  expect(accepted.status).toBe(202);
  expect(accepted.json).toMatchObject({
    status: "started",
    op_id: "op-after-reject",
  });
  // 之后这一轮只消费它自己的终态：排够旧条目的轮询次数（缺省 2 次），帧仍是 running
  for (let i = 0; i < 3; i += 1) {
    const got = await callApi(page, "GET", storyboardPath);
    expect(framesOf(got.json)[FRAME]).toMatchObject({
      regen_state: "running",
      regen_op_id: "op-after-reject",
    });
  }

  // 预览：同一形态（另一帧，不与上一段的重生轮次互相干扰）
  const previewPath = `/api/video/tasks/${TASK_ID}/frames/0/preview`;
  mock.queuePreviewOutcome(TASK_ID, frames[0]?.id ?? "", { state: "done" });
  const previewRejected = await callApi(page, "POST", previewPath, {
    headers: { "Idempotency-Key": "bad key!" },
  });
  expect(previewRejected.status).toBe(400);
  const previewAccepted = await callApi(page, "POST", previewPath, {
    headers: {
      "X-Frame-Id": frames[0]?.id ?? "",
      "Idempotency-Key": "pv-after-reject",
    },
  });
  expect(previewAccepted.status).toBe(202);
  for (let i = 0; i < 3; i += 1) {
    const got = await callApi(page, "GET", storyboardPath);
    expect(framesOf(got.json)[0]).toMatchObject({
      preview_state: "running",
      preview_op_id: "pv-after-reject",
    });
  }

  // 整盘替换：在途登记跟着盘面走。用例在途期间重写夹具（帧 id 按位置补、还是同一批，状态回到空闲）之后，
  // 同一帧的 POST 必须重新开轮——旧登记留着会把它判成 already_running / replayed，永远不写 running
  const reseeded = [frame(0), frame(1)];
  mock.upsertStoryboard(TASK_ID, storyboardFor("ai_image", reseeded));
  const reopened = await callApi(page, "POST", regenPath, {
    headers: {
      "X-Frame-Id": reseeded[FRAME]?.id ?? "",
      "Idempotency-Key": "op-after-reseed",
    },
    body: { mode: "all" },
  });
  expect(reopened.status).toBe(202);
  expect(reopened.json).toMatchObject({
    status: "started",
    op_id: "op-after-reseed",
    round: 1,
  });
  const previewReopened = await callApi(page, "POST", previewPath, {
    headers: {
      "X-Frame-Id": reseeded[0]?.id ?? "",
      "Idempotency-Key": "pv-after-reseed",
    },
  });
  expect(previewReopened.status).toBe(202);
  expect(previewReopened.json).toMatchObject({
    status: "started",
    op_id: "pv-after-reseed",
    round: 1,
  });
});

/** 记录页面生命周期内插入过的重生提示条目：toast 会自动消失（假时钟下更快），按 sonner
 * `<li data-sonner-toast>` 的 DOM 插入计数才不会漏。条目可能先插入后填文案，故每次 DOM 变动都扫描
 * 未计过的条目，用 WeakSet 去重。须在导航之前调用。 */
async function watchToasts(page: Page) {
  await page.addInitScript(() => {
    const KEYS = [
      "等待超时，可重试",
      "画面已更新",
      "配音已更新",
      "重新生成完成",
    ];
    const w = window as unknown as { toastInserts: Record<string, number> };
    w.toastInserts = {};
    const counted = new WeakSet<Element>();
    document.addEventListener("DOMContentLoaded", () => {
      new MutationObserver(() => {
        for (const li of document.querySelectorAll("li[data-sonner-toast]")) {
          if (counted.has(li)) continue;
          const text = li.textContent ?? "";
          const key = KEYS.find((k) => text.includes(k));
          if (!key) continue;
          counted.add(li);
          w.toastInserts[key] = (w.toastInserts[key] ?? 0) + 1;
        }
      }).observe(document.documentElement, {
        childList: true,
        subtree: true,
        characterData: true,
      });
    });
  });
  const inserts = (key: string) =>
    page.evaluate(
      (k) =>
        (window as unknown as { toastInserts: Record<string, number> })
          .toastInserts[k] ?? 0,
      key,
    );
  return { inserts };
}

/** 假时钟 + 重生提示计数（超时类用例：本地 5 分钟超时靠推进时钟触发）。 */
async function installClock(page: Page) {
  await page.clock.install();
  return watchToasts(page);
}

/** 逐 500ms 推进假时钟直到条件成立（轮询/超时判定都挂在假时钟定时器上）。 */
async function advanceUntil(
  page: Page,
  done: () => Promise<boolean>,
  budgetMs = 12_000,
) {
  for (let waited = 0; waited < budgetMs; waited += 500) {
    await page.clock.runFor(500);
    if (await done()) return true;
  }
  return false;
}

async function startTimedOutRegen(page: Page) {
  const clock = await installClock(page);
  const mock = mockVideoAPI(page);
  let storyboardGets = 0;
  page.on("request", (r) => {
    if (r.method() === "GET" && r.url().endsWith("/storyboard"))
      storyboardGets += 1;
  });
  seedReadyTask(mock);
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [frame(0), frame(1)]),
  );
  await openDetail(page);
  await clickFrame(page);
  await page.getByTestId("frame-regen-visual").click();
  await expect(page.getByText(ACCEPTED)).toBeVisible({ timeout: 5_000 });
  // 服务端一直 running（不排终态、轮询结果深度相同）；把本地时间推过 300s 上限，
  // 假时钟会顺带触发在途期间的本地时钟推进与轮询定时器
  await page.clock.fastForward("05:10");
  await expect(
    page.getByText(`帧 ${FRAME_LABEL} 等待超时，可重试`),
  ).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText(UPDATED)).toHaveCount(0);
  expect(await clock.inserts("等待超时，可重试")).toBe(1);
  return { mock, clock, storyboardGets: () => storyboardGets };
}

test("本地等待超时：提示可重试、不重复提示；轮询继续到服务端终态（done → 画面刷新）", async ({
  page,
}) => {
  const { mock, clock, storyboardGets } = await startTimedOutRegen(page);
  const thumbBefore = await thumb(page).getAttribute("src");
  // 超时后不再重复提示（不被「首见 running」重新计时），但轮询仍跟着服务端真相
  const getsAtTimeout = storyboardGets();
  await advanceUntil(page, async () => storyboardGets() >= getsAtTimeout + 3);
  expect(await clock.inserts("等待超时，可重试")).toBe(1);
  // 服务端稍后完成（ai_video 合法重生可到 ~13.5min）：页面必须学到 done 并刷新画面
  mock.queueRegenOutcome(TASK_ID, FRAME, { state: "done", afterPolls: 2 });
  const arrived = await advanceUntil(
    page,
    async () => (await page.getByText(UPDATED).count()) > 0,
  );
  expect(arrived).toBe(true);
  expect(await clock.inserts("画面已更新")).toBe(1);
  expect(await clock.inserts("等待超时，可重试")).toBe(1);
  await expect
    .poll(async () => (await thumb(page).getAttribute("src")) !== thumbBefore, {
      timeout: 10_000,
    })
    .toBe(true);
});

test("本地等待超时后服务端折算 error（进程重启式）：错误可见、重合成禁用原因为失败", async ({
  page,
}) => {
  const { mock, clock } = await startTimedOutRegen(page);
  mock.queueRegenOutcome(TASK_ID, FRAME, {
    state: "error",
    regen_error: "重新生成中断，请重试",
    regen_failed_stage: null,
    visual_committed: false,
    afterPolls: 1,
  });
  const arrived = await advanceUntil(
    page,
    async () => (await page.getByTestId("frame-regen-error").count()) > 0,
  );
  expect(arrived).toBe(true);
  await expect(page.getByTestId("frame-regen-error")).toContainText(
    "重新生成中断，请重试",
  );
  await expect(
    page.getByText(`帧 ${FRAME_LABEL} 重新生成失败：重新生成中断，请重试`),
  ).toHaveCount(1);
  expect(await clock.inserts("画面已更新")).toBe(0);
  await expect(recomposeButton(page)).toBeDisabled();
  await expect(recomposeButton(page)).toHaveAttribute(
    "title",
    new RegExp(`第 ${FRAME_LABEL} 镜重新生成失败未解决：请重试`),
  );
});

test("本地等待超时后手动重试：服务端仍在跑 → already_running（在途的 op / 轮次）→ done 结案", async ({
  page,
}) => {
  const { mock, clock } = await startTimedOutRegen(page);
  mock.queueRegenOutcome(TASK_ID, FRAME, { state: "done", afterPolls: 1 });
  await page.getByTestId("frame-regen-visual").click();
  await expect(
    page.getByText(`第 ${FRAME_LABEL} 帧正在重新生成，等待完成`),
  ).toBeVisible({ timeout: 5_000 });
  const arrived = await advanceUntil(
    page,
    async () => (await page.getByText(UPDATED).count()) > 0,
  );
  expect(arrived).toBe(true);
  expect(await clock.inserts("画面已更新")).toBe(1);
  expect(await clock.inserts("等待超时，可重试")).toBe(1);
});

test("只重生配音（audio_only）：done 提示「配音已更新」，不冒「画面已更新」、帧条不刷新", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [frame(0), frame(1)]),
  );
  await openDetail(page);
  await clickFrame(page);
  const thumbBefore = await thumb(page).getAttribute("src");
  await page.getByTestId("frame-regen-audio").click();
  await expect(page.getByText("已受理，正在重新生成配音")).toBeVisible({
    timeout: 5_000,
  });
  mock.queueRegenOutcome(TASK_ID, FRAME, {
    state: "done",
    visual_committed: false,
    afterPolls: 1,
  });
  await expect(page.getByText(`帧 ${FRAME_LABEL} 配音已更新`)).toBeVisible({
    timeout: 15_000,
  });
  await expect(page.getByText(UPDATED)).toHaveCount(0);
  expect(await thumb(page).getAttribute("src")).toBe(thumbBefore);
  await expect(page.getByText("1 处修改待合成")).toBeVisible({
    timeout: 10_000,
  });
});

test("批量重生配音进行中（他处发起、audio_regen_running）：逐帧 running→done 不在详情页刷一串「画面已更新」", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  // 批量配音由音频设置区自己的 watcher 负责反馈；task payload 带批量在途标记
  let storyboardGets = 0;
  page.on("request", (r) => {
    if (r.method() === "GET" && r.url().endsWith("/storyboard"))
      storyboardGets += 1;
  });
  mock.seedTask({
    id: TASK_ID,
    status: "ready",
    task_type: "ai_image",
    title: "regen e2e",
    payload: { audio_regen_running: true },
    thumbnail_url: `/api/video/tasks/${TASK_ID}/thumbnail`,
  });
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [
      // 批量配音逐帧开轮：running + 该轮的 op（mode 记 audio_only）
      frame(0, {
        regen_state: "running",
        regen_state_at: new Date().toISOString(),
        regen_op_id: "batch-audio-0",
        regen_round: 2,
        regen_mode: "audio_only",
      }),
      frame(1, {
        regen_state: "running",
        regen_state_at: new Date().toISOString(),
        regen_op_id: "batch-audio-1",
        regen_round: 2,
        regen_mode: "audio_only",
      }),
    ]),
  );
  mock.queueRegenOutcome(TASK_ID, 0, {
    state: "done",
    visual_committed: false,
    afterPolls: 1,
  });
  mock.queueRegenOutcome(TASK_ID, 1, {
    state: "done",
    visual_committed: false,
    afterPolls: 2,
  });
  await openDetail(page);
  // 首拉落第 1 帧 done、第 2 次轮询落第 2 帧 done → 没有帧 running 后轮询自停；
  // 期间详情页不逐帧弹成功提示
  await expect
    .poll(() => storyboardGets, { timeout: 20_000 })
    .toBeGreaterThanOrEqual(2);
  await page.waitForTimeout(4000); // 超过一个 3s 轮询周期
  expect(storyboardGets).toBeLessThanOrEqual(3);
  await expect(page.getByText("画面已更新")).toHaveCount(0);
  await expect(page.getByText("配音已更新")).toHaveCount(0);
  await expect(page.getByText("重新生成完成")).toHaveCount(0);
});

// ── 2026-12-09 帧身份复核批 Task 3.4：mock 与后端同口径（模式不同不得「加入」/ running 也算未解决 / 批量 D8 登记）──

test("批量重生配音在途（/regenerate-audio 登记的 D8 轮次：round 为 null、mode 为 audio_only）：同模式请求 already_running；点「重生画面」→ 409 提示，不出现「配音已更新」", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  const targetId = seedStoryboard(mock, "ai_image", [frame(0), frame(1)]);
  await openDetail(page);
  await clickFrame(page);

  // 他处发起批量重生配音：mock 与后端同口径——全部帧一次性登记，登记时还没开轮
  expect(
    await callApi(page, "POST", `/api/video/tasks/${TASK_ID}/regenerate-audio`),
  ).toEqual({ status: 200, json: { status: "started", frames: [0, 1] } });
  // D8 形状：批量在途时同模式（audio_only）请求 → already_running，带该帧的批量 op_id、round 为 null
  const joined = await callApi(
    page,
    "POST",
    `/api/video/tasks/${TASK_ID}/frames/${FRAME}/regenerate`,
    {
      headers: {
        "Content-Type": "application/json",
        "Idempotency-Key": "join-batch-op",
      },
      body: { mode: "audio_only" },
    },
  );
  expect(joined.status).toBe(202);
  expect(joined.json).toMatchObject({
    status: "already_running",
    round: null,
    started_at: null,
    mode: "audio_only",
  });
  expect(joined.json).not.toMatchObject({ op_id: "join-batch-op" });

  // M2：批量在途时点「重生画面」（visual_only）→ 409，不得「加入」在途那一轮（修前 mock 回 202 already_running）
  await page.getByTestId("frame-regen-visual").click();
  await expect(
    page.getByText(
      "重新生成失败：该镜正在以另一种模式重新生成，请等待完成后再操作",
    ),
  ).toBeVisible({ timeout: 5_000 });
  await expect(
    page.getByText(`第 ${FRAME_LABEL} 帧正在重新生成，等待完成`),
  ).toHaveCount(0);
  await expect(page.getByText("配音已更新")).toHaveCount(0);
  await expect(page.getByText(ACCEPTED)).toHaveCount(0);
  // 同步 409：点击当场释放（不进在途转圈）；服务端没有为这次点击开轮（最后一条 202 仍是上面那次「加入」）
  await expect(page.getByTestId("frame-regen-visual")).toBeEnabled();
  expect(mock.frameRegenRequests.at(-1)).toMatchObject({
    frameId: targetId,
    mode: "visual_only",
  });
  expect(mock.frameRegenResponses.at(-1)).toMatchObject({
    status: "already_running",
    round: null,
  });
});

test("在途帧保留着未覆盖的失败阶段（regen_state 为 running + regen_failed_stage）：不覆盖该阶段的请求 409、不开新轮；覆盖的模式照常开轮", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  // 覆盖操作运行中旧错误原样保留：上一轮画面失败（stage = visual），本轮 visual_only 在途（夹具播种、没有在途登记）
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [
      frame(0),
      frame(1, {
        regen_state: "running",
        regen_state_at: new Date().toISOString(),
        regen_op_id: "elsewhere-visual",
        regen_round: 2,
        regen_mode: "visual_only",
        regen_error: `第 ${FRAME_LABEL} 镜画面重生失败：provider down`,
        regen_failed_stage: "visual",
        visual_committed: false,
      }),
    ]),
  );
  await page.route("**/mock-self-check", (route) =>
    route.fulfill({
      contentType: "text/html",
      body: "<!doctype html><title>mock</title>",
    }),
  );
  await page.goto("/mock-self-check");
  const regenPath = `/api/video/tasks/${TASK_ID}/frames/${FRAME}/regenerate`;
  // audio_only 不覆盖 visual → 409（与后端 frame_unresolved_regen_stage 同口径：running 也算未解决；修前 mock 回 202）
  expect(
    await callApi(page, "POST", regenPath, {
      headers: {
        "Content-Type": "application/json",
        "Idempotency-Key": "audio-only-op",
      },
      body: { mode: "audio_only" },
    }),
  ).toEqual({
    status: 409,
    json: {
      detail: `第 ${FRAME_LABEL} 镜画面重生失败未解决，请先重试画面或放弃重生、沿用旧画面`,
    },
  });
  // 被拒的请求不改服务端状态：帧上仍是那一轮（op / round / mode 原样）
  const afterReject = await callApi(
    page,
    "GET",
    `/api/video/tasks/${TASK_ID}/storyboard`,
  );
  expect(
    (afterReject.json as { frames: Array<Record<string, unknown>> }).frames[
      FRAME
    ],
  ).toMatchObject({
    regen_state: "running",
    regen_op_id: "elsewhere-visual",
    regen_round: 2,
    regen_mode: "visual_only",
  });
  // 覆盖该阶段的模式照常开轮（第 3 轮）
  const covering = await callApi(page, "POST", regenPath, {
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": "cover-visual-op",
    },
    body: { mode: "visual_only" },
  });
  expect(covering.status).toBe(202);
  expect(covering.json).toMatchObject({
    status: "started",
    op_id: "cover-visual-op",
    round: 3,
    mode: "visual_only",
  });
});

test("mock 自证：/preview-all 与 /regenerate-audio 的批量登记（D8）、守卫与 audio_regen_running 合并与后端同口径", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  test.setTimeout(90_000);
  seedReadyTask(mock);
  // 目标任务的帧都没有画面（待生成预览）
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [
      frame(0, { visual_url: null, local_visual_path: null }),
      frame(1, { visual_url: null, local_visual_path: null }),
    ]),
  );
  // 草稿任务（已有画面）与空分镜任务：只用来钉入口守卫
  const DRAFT_ID = "vg_regen_e2e_draft";
  const EMPTY_ID = "vg_regen_e2e_empty";
  mock.seedTask({ id: DRAFT_ID, status: "draft", task_type: "ai_image" });
  mock.upsertStoryboard(DRAFT_ID, storyboardFor("ai_image", [frame(0)]));
  mock.seedTask({ id: EMPTY_ID, status: "ready", task_type: "ai_image" });
  mock.upsertStoryboard(EMPTY_ID, {
    ...storyboardFor("ai_image", []),
    frames: [],
  });
  await page.route("**/mock-self-check", (route) =>
    route.fulfill({
      contentType: "text/html",
      body: "<!doctype html><title>mock</title>",
    }),
  );
  await page.goto("/mock-self-check");
  const taskPath = `/api/video/tasks/${TASK_ID}`;

  // 入口守卫：草稿任务不得批量重生配音；没有待生成帧 → already_done；空分镜 → 400
  expect(
    await callApi(
      page,
      "POST",
      `/api/video/tasks/${DRAFT_ID}/regenerate-audio`,
    ),
  ).toEqual({
    status: 409,
    json: { detail: "仅已完成或失败的任务可批量重生配音（当前状态：draft）" },
  });
  expect(
    await callApi(page, "POST", `/api/video/tasks/${DRAFT_ID}/preview-all`),
  ).toEqual({ status: 200, json: { status: "already_done", count: 0 } });
  expect(
    await callApi(
      page,
      "POST",
      `/api/video/tasks/${EMPTY_ID}/regenerate-audio`,
    ),
  ).toEqual({ status: 400, json: { detail: "无帧可重生配音" } });

  // 单帧画面重生在途 → 批量配音 409；批量预览把该帧列为阻塞镜号（1 基、升序）→ 409
  const started = await callApi(
    page,
    "POST",
    `${taskPath}/frames/0/regenerate`,
    {
      headers: {
        "Content-Type": "application/json",
        "Idempotency-Key": "visual-op-0",
      },
      body: { mode: "visual_only" },
    },
  );
  expect(started.json).toMatchObject({ status: "started", round: 1 });
  expect(await callApi(page, "POST", `${taskPath}/regenerate-audio`)).toEqual({
    status: 409,
    json: { detail: "有帧正在重新生成，请等待完成后再重生配音" },
  });
  expect(await callApi(page, "POST", `${taskPath}/preview-all`)).toEqual({
    status: 409,
    json: {
      detail: "第 1 镜正在重新生成画面，请等待完成后再批量生成预览",
    },
  });

  // 第 1 镜那一轮结案（轮询一次落终态）→ 批量配音放行：全部帧一次性登记，payload 标记置位
  mock.queueRegenOutcome(TASK_ID, 0, { state: "done", afterPolls: 1 });
  await callApi(page, "GET", `${taskPath}/storyboard`);
  expect(await callApi(page, "POST", `${taskPath}/regenerate-audio`)).toEqual({
    status: 200,
    json: { status: "started", frames: [0, 1] },
  });
  // 防重入：批量进行中再发起 → 409。后端同序：先查在途登记（批量已把全部帧登记进在途表），再查
  // payload 标记；GET storyboard 合并 audio_regen_running（M9 后端半）
  expect(await callApi(page, "POST", `${taskPath}/regenerate-audio`)).toEqual({
    status: 409,
    json: { detail: "有帧正在重新生成，请等待完成后再重生配音" },
  });
  const storyboard = await callApi(page, "GET", `${taskPath}/storyboard`);
  expect(storyboard.json).toMatchObject({ audio_regen_running: true });
  // payload 标记单独兜底「上次崩溃残留」：在途表为空、只有标记时 → 409
  const CRASHED_ID = "vg_regen_e2e_crashed";
  mock.seedTask({
    id: CRASHED_ID,
    status: "ready",
    task_type: "ai_image",
    payload: { audio_regen_running: true },
  });
  mock.upsertStoryboard(CRASHED_ID, storyboardFor("ai_image", [frame(0)]));
  expect(
    await callApi(
      page,
      "POST",
      `/api/video/tasks/${CRASHED_ID}/regenerate-audio`,
    ),
  ).toEqual({
    status: 409,
    json: { detail: "配音批量重生进行中，请勿重复发起" },
  });

  // 批量配音在途不阻塞批量预览（只认画面在途集合）：started + count；重复发起 → already_running
  expect(await callApi(page, "POST", `${taskPath}/preview-all`)).toEqual({
    status: 200,
    json: { status: "started", count: 2 },
  });
  expect(await callApi(page, "POST", `${taskPath}/preview-all`)).toEqual({
    status: 200,
    json: { status: "already_running", count: 0 },
  });
  // 逐帧预览撞上批量登记 → already_running、round 为 null（D8）；批量不写 running，帧上仍无预览状态
  const preview = await callApi(
    page,
    "POST",
    `${taskPath}/frames/${FRAME}/preview`,
    { headers: { "Idempotency-Key": "single-preview-op" } },
  );
  expect(preview.status).toBe(202);
  expect(preview.json).toMatchObject({
    status: "already_running",
    round: null,
    started_at: null,
  });
  expect(preview.json).not.toMatchObject({ op_id: "single-preview-op" });
  const afterPreview = await callApi(page, "GET", `${taskPath}/storyboard`);
  expect(
    (afterPreview.json as { frames: Array<Record<string, unknown>> }).frames[
      FRAME
    ],
  ).not.toMatchObject({ preview_state: "running" });
});

test("mock 自证：重排负例与后端同口径（to/from 越界 400；过期 X-Frame-Id 409；带 id 时不查 from_index，按 id 落位）", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  test.setTimeout(90_000);
  seedReadyTask(mock);
  const frames = [frame(0), frame(1), frame(2)];
  seedStoryboard(mock, "ai_image", frames);
  const idOf = (i: number) => frames[i]?.id ?? "";
  await page.route("**/mock-self-check", (route) =>
    route.fulfill({
      contentType: "text/html",
      body: "<!doctype html><title>mock</title>",
    }),
  );
  await page.goto("/mock-self-check");
  const reorder = (
    body: { from_index: number; to_index: number },
    frameId?: string,
  ) =>
    callApi(page, "PUT", `/api/video/tasks/${TASK_ID}/storyboard/reorder`, {
      headers: {
        "Content-Type": "application/json",
        ...(frameId ? { "X-Frame-Id": frameId } : {}),
      },
      body,
    });
  const idsOf = (list: Array<{ id: string }>) => list.map((f) => f.id);
  // 重排响应是 `{ storyboard }`；GET storyboard 直接是分镜本体
  const orderOf = (json: unknown) =>
    idsOf(
      (json as { storyboard: { frames: Array<{ id: string }> } }).storyboard
        .frames,
    );
  const boardOf = (json: unknown) =>
    idsOf((json as { frames: Array<{ id: string }> }).frames);

  // 越界：to > n，或不带头时 from >= n → 400（后端口径 `Index out of range (0-{n})`；to == n 是「移到末尾」，合法）
  expect(await reorder({ from_index: 0, to_index: 4 })).toEqual({
    status: 400,
    json: { detail: "Index out of range (0-3)" },
  });
  expect(await reorder({ from_index: 3, to_index: 0 })).toEqual({
    status: 400,
    json: { detail: "Index out of range (0-3)" },
  });
  // 过期页面：X-Frame-Id 指向已被他处删掉的帧 → 409 固定文案，盘面不动
  expect(
    await reorder({ from_index: 0, to_index: 2 }, "frame-gone-in-other-tab"),
  ).toEqual({
    status: 409,
    json: { detail: "该镜已被删除或位置已变化，请刷新后重试" },
  });
  const before = await callApi(
    page,
    "GET",
    `/api/video/tasks/${TASK_ID}/storyboard`,
  );
  expect(boardOf(before.json)).toEqual([idOf(0), idOf(1), idOf(2)]);
  // 带 id 时不查 from_index：from_index 已过期（他处删过帧）也不 400；移动的是 id 那一帧，
  // 不是 from_index 指着的那一帧
  const moved = await reorder({ from_index: 0, to_index: 1 }, idOf(2));
  expect(moved.status).toBe(200);
  expect(orderOf(moved.json)).toEqual([idOf(0), idOf(2), idOf(1)]);
});

test("对画面阶段失败帧点「重生配音」→ 服务端 409：展示服务端文案，错误块与放弃按钮不丢", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  // 画面此前已被替换过（有待合成变更）→ 放弃后重合成按钮应恢复可用
  seedReadyTask(mock, "ai_image", { dirty_frames: [FRAME] });
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [
      frame(0),
      frame(1, {
        regen_state: "error",
        regen_error: `第 ${FRAME_LABEL} 镜画面重生失败：provider down`,
        regen_failed_stage: "visual",
        visual_committed: false,
        regen_state_at: "2026-11-29T00:00:00Z",
      }),
    ]),
  );
  await openDetail(page);
  await clickFrame(page);
  await expect(page.getByTestId("frame-regen-error")).toBeVisible();
  await page.getByTestId("frame-regen-audio").click();
  await expect(
    page.getByText(
      `重新生成失败：第 ${FRAME_LABEL} 镜画面重生失败未解决，请先重试画面或放弃重生、沿用旧画面`,
    ),
  ).toBeVisible({ timeout: 5_000 });
  expect(mock.regenerateRequests).toHaveLength(1);
  // 同步 409 不改服务端状态：错误块、放弃入口、重合成阻断原因都还在（修前被 onMutate 清空）
  await expect(page.getByTestId("frame-regen-error")).toContainText(
    "放弃本次重生、沿用旧画面",
  );
  await expect(page.getByTestId("frame-regen-dismiss")).toBeVisible({
    timeout: 5_000,
  });
  await expect(recomposeButton(page)).toBeDisabled();
  await expect(recomposeButton(page)).toHaveAttribute(
    "title",
    new RegExp(`第 ${FRAME_LABEL} 镜画面重生失败未解决`),
  );
  // 放弃仍可用 → 重合成恢复
  await page.getByTestId("frame-regen-dismiss").click();
  await page.getByTestId("frame-regen-dismiss-confirm").click();
  await expect(recomposeButton(page)).toBeEnabled({ timeout: 10_000 });
});

test("failed 任务直开页面：分镜条与操作面板仍可用", async ({ page }) => {
  const mock = mockVideoAPI(page);
  mock.seedTask({
    id: TASK_ID,
    status: "failed",
    task_type: "ai_image",
    error_message: "compose failed",
    thumbnail_url: null,
  });
  mock.upsertStoryboard(TASK_ID, {
    ...storyboardFor("ai_image", [frame(0), frame(1)]),
    status: "failed",
  });
  await openDetail(page);
  await clickFrame(page);
  await expect(page.getByTestId("frame-regen-visual")).toBeEnabled();
});

test("移动端无横向溢出（帧条 + 操作面板）", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [frame(0), frame(1), frame(2)]),
  );
  await openDetail(page);
  await clickFrame(page);
  const overflow = await page.evaluate(
    () =>
      document.documentElement.scrollWidth -
      document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);
});

test("字幕编辑器：旧双行数据打开即单行，保存后 ass_warning 不冒纯成功", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [frame(0), frame(1)]),
  );
  // PR2 之前的旧数据：一条 cue 内带换行（两行）
  mock.seedSubtitle(TASK_ID, [
    { start: "00:00:00,000", end: "00:00:02,000", text: "第一行\n第二行" },
  ]);
  await openDetail(page);
  const section = page.getByTestId("subtitle-edit-section");
  await section.getByRole("button", { name: "编辑字幕" }).click();
  const textInput = section.getByLabel("第 1 条字幕文本");
  await expect(textInput).toHaveValue("第一行第二行");
  await textInput.fill("改过的字幕");
  mock.warnNextSubtitleAss(
    "字幕已保存，但字幕样式缓存刷新失败（RuntimeError），重新保存一次即可重试",
  );
  await section.getByRole("button", { name: "保存字幕" }).click();
  await expect(page.getByText(/字幕样式缓存刷新失败/)).toBeVisible({
    timeout: 5_000,
  });
  await expect(
    page.getByText("字幕已保存，点「重新合成」烧入新字幕"),
  ).toHaveCount(0);
  expect(mock.subtitleSaveRequests).toHaveLength(1);
  const saved = mock.subtitleSaveRequests[0]?.body as {
    cues: Array<{ text: string }>;
  };
  expect(saved.cues[0]?.text).toBe("改过的字幕");
  expect(saved.cues.some((c) => c.text.includes("\n"))).toBe(false);
});
