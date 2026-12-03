/**
 * 2026-12-03 分镜画面隔离计划 Task 5B：连续分镜重生保持画面独立的真实浏览器行为验收（mock 零付费）。
 *
 * 用户序列：20 帧 ai_image 任务，9/19 共享旧 local_visual_path；依次重生 10、13、15、20（1 基）。
 * 断言的是实际响应体（mock 在样例图尾部追加「任务:帧号:素材路径」标记）而不只看 ?v=：
 * 9 与 19 字节互异、9 保持第一轮结果、19 为第四轮新字节、非目标 <img src> 不变且预热后零新增
 * visual GET、无新增 regenerate POST。
 *
 * 证据边界：走 mock，验证前端不串帧、不误刷以及 mock 契约；后端隔离由 Task 1 的真实 service 测试证明。
 * 帧条缩略图是 loading="lazy"：选帧滚动会让画面外的图首次加载——先预热再记基线。不使用 networkidle。
 * 静帧请求不在本用例断言（ai_image 任务不发静帧；Task 5A 已裁掉）。
 */
import { expect, test, type Page } from "@playwright/test";

import {
  mockVideoAPI,
  type MockStoryboard,
  type MockStoryboardFrame,
  type MockVideoAPI,
} from "./utils/mock-video-api";

const TASK_ID = "vg_iso_e2e";
const N = 20;
/** 用户依次重生的镜（0 基下标；界面文案 1 基 = 10、13、15、20）。 */
const SEQ = [9, 12, 14, 19];
/** 共享旧 local_visual_path 的源帧（9）与子帧（19）。 */
const SHARED_SRC = 9;
const SHARED_CHILD = 19;
const ACCEPTED = "已受理，正在重新生成画面";

function frame(
  i: number,
  over: Partial<MockStoryboardFrame> = {},
): MockStoryboardFrame {
  return {
    index: i,
    narration: `第 ${i + 1} 帧旁白`,
    image_prompt: `prompt ${i}`,
    duration: 3,
    visual_source: "ai_image",
    visual_type: "image",
    visual_url: `https://cdn.example/old-${i}.png`,
    local_visual_path: `visuals/img_${String(i).padStart(4, "0")}.png`,
    ...over,
  };
}

function storyboardFor(frames: MockStoryboardFrame[]): MockStoryboard {
  return {
    title: "分镜画面隔离验收",
    config: { video_type: "ai_image", width: 1080, height: 1920 },
    status: "ready",
    frames,
    total_duration: frames.length * 3,
    audio_ready: true,
  };
}

function seedReadyTask(mock: MockVideoAPI) {
  mock.seedTask({
    id: TASK_ID,
    status: "ready",
    task_type: "ai_image",
    title: "visual isolation e2e",
    thumbnail_url: `/api/video/tasks/${TASK_ID}/thumbnail`,
    delivery: {
      file_name: "output.mp4",
      file_size: 1024,
      file_updated_at: "2026-12-03T00:00:00Z",
      media_kind: "video",
      exists: true,
    },
  });
}

async function openDetail(page: Page) {
  await page.goto(`/workspace/video-gen/${TASK_ID}`);
  await expect(page.getByTestId("storyboard-strip-section")).toBeVisible({
    timeout: 10_000,
  });
}

/** 帧条第 i 帧（0 基）的条目（按 title 定位：`#N（…`）。 */
function frameItem(page: Page, i: number) {
  return page
    .getByTestId("storyboard-strip-section")
    .locator(`[title^="#${i + 1}（"]`)
    .first();
}

/** 帧条缩略图 src（?v= 版本号随之变化）。 */
async function thumbSrc(page: Page, i: number) {
  const src = await frameItem(page, i)
    .locator("img, video")
    .first()
    .getAttribute("src");
  expect(src).toBeTruthy();
  return src!;
}

/** 经浏览器 fetch 取 visual 响应体指纹：字节长度 + 尾部标记（走 page.route 拦截，与 <img> 同一 mock）。 */
async function bodyMark(page: Page, src: string) {
  return page.evaluate(async (s: string) => {
    const res = await fetch(s);
    const buf = new Uint8Array(await res.arrayBuffer());
    const tail = new TextDecoder().decode(
      buf.subarray(Math.max(0, buf.length - 160)),
    );
    return `${res.status}:${buf.length}:${tail}`;
  }, src);
}

async function fetchFrame(
  page: Page,
  i: number,
): Promise<MockStoryboardFrame | null> {
  return page.evaluate(
    async ([id, idx]) => {
      const res = await fetch(`/api/video/tasks/${id}/storyboard`);
      const sb = (await res.json()) as MockStoryboard;
      return (sb.frames ?? []).find((f) => f.index === idx) ?? null;
    },
    [TASK_ID, i] as const,
  );
}

async function clickFrame(page: Page, i: number) {
  const item = frameItem(page, i);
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
  // aria-disabled 只是 dnd-kit「不可拖拽」标记；force 跳过 actionability 等待
  await item.click({ force: true });
  await expect(page.getByTestId("frame-regen-visual")).toBeVisible({
    timeout: 5_000,
  });
}

/** 预热：把帧条全部懒加载图置为 eager，等 expected 张图全部加载完成且可解码（也证明尾随标记不破坏 WebP 解码）。 */
async function warmup(page: Page, expected: number) {
  await page.evaluate(() => {
    document
      .querySelectorAll<HTMLImageElement>(
        '[data-testid="storyboard-strip-section"] img[loading="lazy"]',
      )
      .forEach((img) => {
        img.loading = "eager";
      });
  });
  await expect
    .poll(
      () =>
        page.evaluate(() => {
          const imgs = Array.from(
            document.querySelectorAll<HTMLImageElement>(
              '[data-testid="storyboard-strip-section"] img',
            ),
          );
          return imgs.length;
        }),
      { timeout: 15_000 },
    )
    .toBeGreaterThanOrEqual(expected);
  await expect
    .poll(
      () =>
        page.evaluate(() => {
          const imgs = Array.from(
            document.querySelectorAll<HTMLImageElement>(
              '[data-testid="storyboard-strip-section"] img',
            ),
          );
          return imgs.every((img) => img.complete && img.naturalWidth > 0);
        }),
      { timeout: 15_000 },
    )
    .toBe(true);
}

/** 按帧号统计 visual GET 次数。 */
function visualCounts(mock: MockVideoAPI): Record<number, number> {
  const out: Record<number, number> = {};
  for (const r of mock.visualRequests) {
    const m = /frames\/(\d+)\/visual/.exec(r.url);
    if (m) out[Number(m[1])] = (out[Number(m[1])] ?? 0) + 1;
  }
  return out;
}

test("mock 自证：不同帧 / 不同代响应体互异、deferred 终态经轮询落地、非目标字段不被改写", async ({
  page,
}) => {
  const mock = mockVideoAPI(page);
  seedReadyTask(mock);
  mock.upsertStoryboard(TASK_ID, storyboardFor([frame(0), frame(1)]));
  await openDetail(page);
  await warmup(page, 2);

  const body0 = await bodyMark(page, await thumbSrc(page, 0));
  const body1 = await bodyMark(page, await thumbSrc(page, 1));
  expect(body0).not.toBe(body1); // 不同帧字节互异
  const frame1Before = await fetchFrame(page, 1);

  // 重生帧 0：终态排队到下一次 storyboard GET（afterPolls: 1），经 UI 轮询落地——deferred 可控
  await clickFrame(page, 0);
  await page.getByTestId("frame-regen-visual").click();
  // 受理提示可能同时存在两个 sonner 节点（动画/堆叠渲染），只断言出现；真实契约是恰一次 POST
  await expect(page.getByText(ACCEPTED).first()).toBeVisible({
    timeout: 5_000,
  });
  expect(mock.regenerateRequests).toHaveLength(1);
  mock.queueRegenOutcome(TASK_ID, 0, { state: "done", afterPolls: 1 });
  await expect(page.getByText("帧 1 画面已更新")).toBeVisible({
    timeout: 15_000,
  });
  const newSrc0 = await thumbSrc(page, 0);
  const frame0After = await fetchFrame(page, 0);
  expect(frame0After?.local_visual_path).toMatch(
    /^visuals\/img_0000_\d+\.png$/,
  );
  const body0After = await bodyMark(page, newSrc0);
  expect(body0After).not.toBe(body0); // 不同代字节互异
  // 非目标帧字段不被 mock 改写
  expect(JSON.stringify(await fetchFrame(page, 1))).toBe(
    JSON.stringify(frame1Before),
  );
});

test("连续重生 10→13→15→20：各镜保持自己的结果，9/19 不再同图，非目标零刷新零请求", async ({
  page,
}) => {
  // 四轮「受理 → 终态 → 缩略图换 src」+ 20 帧预热，CI 慢 runner 上超过 30s 默认超时（PR #83 首跑）；
  // 每轮等待的都是真实终态，不是固定等待——放宽上限不改变判据
  test.setTimeout(120_000);
  const mock = mockVideoAPI(page);
  const frames = Array.from({ length: N }, (_, i) => frame(i));
  frames[SHARED_CHILD] = frame(SHARED_CHILD, {
    local_visual_path: frames[SHARED_SRC]!.local_visual_path ?? undefined,
  });
  seedReadyTask(mock);
  mock.upsertStoryboard(TASK_ID, storyboardFor(frames));
  await openDetail(page);
  await warmup(page, N);

  // 基线：每帧 <img src> 与 visual GET 计数
  const baseSrc: string[] = [];
  for (let i = 0; i < N; i++) baseSrc.push(await thumbSrc(page, i));
  const baseCounts = visualCounts(mock);
  const body19Before = await bodyMark(page, baseSrc[SHARED_CHILD]!);

  let body9Round1 = "";
  for (const [round, idx] of SEQ.entries()) {
    await clickFrame(page, idx);
    await page.getByTestId("frame-regen-visual").click();
    await expect(page.getByText(ACCEPTED).first()).toBeVisible({
      timeout: 5_000,
    });
    mock.queueRegenOutcome(TASK_ID, idx, { state: "done", afterPolls: 1 });
    await expect(page.getByText(`帧 ${idx + 1} 画面已更新`)).toBeVisible({
      timeout: 15_000,
    });
    // 本轮真实终态：目标帧缩略图换 src（?v= bump + 新路径）
    await expect
      .poll(async () => (await thumbSrc(page, idx)) !== baseSrc[idx], {
        timeout: 10_000,
      })
      .toBe(true);
    if (round === 0)
      body9Round1 = await bodyMark(page, await thumbSrc(page, SHARED_SRC));
  }

  // 9 与 19：路径不同、字节不同；9 保持第一轮结果；19 为第四轮新字节
  const src9 = await thumbSrc(page, SHARED_SRC);
  const src19 = await thumbSrc(page, SHARED_CHILD);
  expect(src9).not.toBe(src19);
  const body9 = await bodyMark(page, src9);
  const body19 = await bodyMark(page, src19);
  expect(body9).not.toBe(body19);
  expect(body9).toBe(body9Round1);
  expect(body19).not.toBe(body19Before);

  // 非目标：<img src> 字符串不变、预热后无新增 visual GET；全程 regenerate POST 恰 4 次
  const endCounts = visualCounts(mock);
  for (let i = 0; i < N; i++) {
    if (SEQ.includes(i)) continue;
    expect(await thumbSrc(page, i), `帧 ${i + 1} src`).toBe(baseSrc[i]);
    expect(endCounts[i] ?? 0, `帧 ${i + 1} visual GET`).toBe(
      baseCounts[i] ?? 0,
    );
  }
  expect(mock.regenerateRequests).toHaveLength(4);
  expect(mock.regenerateRequests.map((r) => r.body)).toEqual(
    SEQ.map(() => ({ mode: "visual_only" })),
  );
});
