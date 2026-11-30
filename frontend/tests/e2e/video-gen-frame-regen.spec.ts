/**
 * PR3（2026-11-29 单镜重生计划 §7 Task 11）：单镜重生 / 重合成的真实浏览器行为验收（mock 零付费）。
 *
 * 覆盖：ai_image / ai_video 成功链路、目标镜失败（无假成功）、放弃重生、stage 分流（tts / 新画面已提交）、
 * 迟到上一轮 done 忽略、already_running、运行中刷新、双击、本地等待超时、failed 直开、移动端无横向溢出、
 * 字幕保存 ass_warning。不以 URL/指纹判成功；终态由 mock queueRegenOutcome 在轮询中落到帧上。
 * 不使用 networkidle 充当异步完成条件。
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
    mock.upsertStoryboard(TASK_ID, storyboardFor(taskType, frames));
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

test("首见 running 且起始 visual_committed=true（跨轮次残留，如他处重生配音）：done 后提示「重新生成完成」、帧条不刷新", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  // 该帧此前成功重生过画面（committed 持久保留），本次是别处发起的 audio_only（画面不动）
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [
      frame(0),
      frame(1, {
        regen_state: "running",
        regen_state_at: new Date().toISOString(),
        visual_committed: true,
      }),
    ]),
  );
  await openDetail(page);
  const oldThumb = await thumb(page).getAttribute("src");
  mock.queueRegenOutcome(TASK_ID, FRAME, { state: "done", afterPolls: 2 });
  await expect(page.getByText(`帧 ${FRAME_LABEL} 重新生成完成`)).toBeVisible({
    timeout: 20_000,
  });
  await expect(page.getByText(UPDATED)).toHaveCount(0);
  expect(await thumb(page).getAttribute("src")).toBe(oldThumb);
});

test("迟到的上一轮 done（regen_state_at < started_at）必须被忽略", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [
      frame(0),
      frame(1, { regen_state: "done", regen_state_at: "2026-11-28T00:00:00Z" }),
    ]),
  );
  await openDetail(page);
  await clickFrame(page);
  await page.getByTestId("frame-regen-visual").click();
  await expect(page.getByText(ACCEPTED)).toBeVisible({ timeout: 5_000 });
  // 本轮受理后，服务端先回一次迟到的上一轮 done，再回本轮 done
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

test("already_running：他标签页已发起 → 按其 started_at 判代 → done 后结案", async ({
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
  // 他标签页在本页上次轮询之后发起：本页缓存仍是空闲，服务端已 running
  const otherStartedAt = new Date().toISOString();
  mock.upsertStoryboard(
    TASK_ID,
    storyboardFor("ai_image", [
      frame(0),
      // 画面轮次：后端写 running 时同次写 visual_committed=false
      frame(1, {
        regen_state: "running",
        regen_state_at: otherStartedAt,
        visual_committed: false,
      }),
    ]),
  );
  await page.getByTestId("frame-regen-visual").click();
  await expect(
    page.getByText(`第 ${FRAME_LABEL} 帧正在重新生成，等待完成`),
  ).toBeVisible({ timeout: 5_000 });
  await expect(page.getByText(ACCEPTED)).toHaveCount(0);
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

test("双击重生：只受理一次，成功提示只出现一次", async ({ page }) => {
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
  // 第二击若穿过前端禁用，服务端也只会 already_running（不重复付费受理）
  const accepted = mock.regenerateRequests.length;
  expect(accepted).toBeGreaterThanOrEqual(1);
  expect(accepted).toBeLessThanOrEqual(2);
});

/** 假时钟下 toast 会自动消失：按 sonner `<li data-sonner-toast>` 条目计数（条目可能先插入后填文案，
 *  故每次 DOM 变动都扫描未计过的条目，用 WeakSet 去重），并记录 storyboard GET 数。 */
async function installClock(page: Page) {
  await page.clock.install();
  await page.addInitScript(() => {
    const KEYS = ["等待超时，可重试", "画面已更新", "配音已更新"];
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

test("本地等待超时后手动重试：服务端仍在跑 → already_running（按其 started_at 判代）→ done 结案", async ({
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
      frame(0, {
        regen_state: "running",
        regen_state_at: new Date().toISOString(),
      }),
      frame(1, {
        regen_state: "running",
        regen_state_at: new Date().toISOString(),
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
