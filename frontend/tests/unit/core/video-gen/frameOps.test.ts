/**
 * 帧身份计划 PR4（2026-12-08，§3.5）：decideOpStep 是「这一次的终态到了没有」的唯一实现——
 * 每一行判定一个用例（表驱动），外加命中顺序（上一行优先于下一行）与边界。
 */

import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { describe, expect, it } from "vitest";

import {
  FRAME_OP_RETRY_DELAYS_MS,
  FRAME_OP_TIMEOUT_MS,
  adoptableRunning,
  decideOpStep,
  frameOpView,
  newFrameOpVars,
  type FrameOpView,
  type OpStep,
  type TrackedOp,
} from "@/core/video-gen/frameOps";
import type { StoryboardFrameData } from "@/core/video-gen/types";

const FID = "a".repeat(32);
const T0 = 1_700_000_000_000;
const OVER = FRAME_OP_TIMEOUT_MS + 1;

function op(over: Partial<TrackedOp> = {}): TrackedOp {
  return {
    frameId: FID,
    opId: "op-1",
    round: 2,
    since: T0,
    awaiting: true,
    ...over,
  };
}

function frame(over: Partial<StoryboardFrameData>): StoryboardFrameData {
  return { index: 0, narration: "", id: FID, ...over };
}

const loadedNow = { loaded: true, now: T0 };
const mine: FrameOpView = { opId: "op-1", round: 2, state: "running" };
/** 上一轮留下的终态（op 不同、轮次更早）。 */
const previousDone: FrameOpView = { opId: "op-0", round: 1, state: "done" };

describe("decideOpStep：§3.5 每行一条（按顺序取第一条命中）", () => {
  // 表里的行内对象字面量要按 FrameOpView 收类型（否则 state 被拓宽成 string）
  const ROWS: {
    row: string;
    op: TrackedOp;
    view: FrameOpView | null;
    ctx: { loaded: boolean; now: number };
    expected: OpStep;
  }[] = [
    {
      row: "数据未加载 + 仍在等待 + 已超 5 分钟",
      op: op(),
      view: null,
      ctx: { loaded: false, now: T0 + OVER },
      expected: { action: "timeout" },
    },
    {
      row: "数据未加载（其余情况）",
      op: op(),
      view: mine,
      ctx: { loaded: false, now: T0 + 1000 },
      expected: { action: "wait" },
    },
    {
      row: "数据未加载 + 已超时但已不再等待（超时提示过）",
      op: op({ awaiting: false }),
      view: null,
      ctx: { loaded: false, now: T0 + OVER },
      expected: { action: "wait" },
    },
    {
      row: "已加载、盘上没有这一帧",
      op: op(),
      view: null,
      ctx: loadedNow,
      expected: { action: "gone" },
    },
    {
      row: "帧上是本轮的 done",
      op: op(),
      view: { ...mine, state: "done" },
      ctx: loadedNow,
      expected: { action: "resolved" },
    },
    {
      row: "帧上是本轮的 error",
      op: op(),
      view: { ...mine, state: "error" },
      ctx: loadedNow,
      expected: { action: "resolved" },
    },
    {
      row: "帧上是本轮的 running、本地还没有轮次号 → 采纳帧上的轮次",
      op: op({ round: null }),
      view: { ...mine, round: 3 },
      ctx: loadedNow,
      expected: { action: "adopt", round: 3 },
    },
    {
      row: "帧上是本轮、状态被清空（放弃重生 / 上传 / 整文件写回）",
      op: op(),
      view: { ...mine, state: null },
      ctx: loadedNow,
      expected: { action: "gone" },
    },
    {
      row: "帧上已是更新的一轮（op 不同、轮次更大）",
      op: op(),
      view: { opId: "op-2", round: 3, state: "running" },
      ctx: loadedNow,
      expected: { action: "superseded" },
    },
    {
      row: "仍在等待 + 已超 5 分钟",
      op: op(),
      view: mine,
      ctx: { loaded: true, now: T0 + OVER },
      expected: { action: "timeout" },
    },
    {
      row: "其余 → 等待（上一轮的终态，op 不同且轮次更早）",
      op: op(),
      view: previousDone,
      ctx: loadedNow,
      expected: { action: "wait" },
    },
  ];

  it.each(ROWS)("$row", ({ op: tracked, view, ctx, expected }) => {
    expect(decideOpStep(tracked, view, ctx)).toEqual(expected);
  });
});

describe("decideOpStep：命中顺序与边界", () => {
  it("刚好 5 分钟不算超时（严格大于）", () => {
    expect(
      decideOpStep(op(), mine, { loaded: true, now: T0 + FRAME_OP_TIMEOUT_MS }),
    ).toEqual({
      action: "wait",
    });
  });

  it("已超时但本轮终态同时到达 → 结案，不报超时", () => {
    const late = { loaded: true, now: T0 + OVER };
    expect(decideOpStep(op(), { ...mine, state: "done" }, late)).toEqual({
      action: "resolved",
    });
    expect(decideOpStep(op(), { ...mine, state: "error" }, late)).toEqual({
      action: "resolved",
    });
  });

  it("已超时但帧已被更新的一轮取代 → 静默收口", () => {
    expect(
      decideOpStep(
        op(),
        { opId: "op-2", round: 3, state: "running" },
        { loaded: true, now: T0 + OVER },
      ),
    ).toEqual({ action: "superseded" });
  });

  it("本轮 running、本地已有轮次号 → 不再采纳，等待", () => {
    expect(decideOpStep(op(), mine, loadedNow)).toEqual({ action: "wait" });
  });

  it("「被取代」只在双方都有轮次号、且帧上轮次更大时成立", () => {
    const newer: FrameOpView = { opId: "op-2", round: 3, state: "done" };
    // 本地没有轮次号（加入批量排队中的那一轮）→ 不判被取代
    expect(decideOpStep(op({ round: null }), newer, loadedNow)).toEqual({
      action: "wait",
    });
    // 帧上没有轮次号 → 不判被取代
    expect(decideOpStep(op(), { ...newer, round: null }, loadedNow)).toEqual({
      action: "wait",
    });
    // 轮次相同或更小 → 不判被取代
    expect(decideOpStep(op(), { ...newer, round: 2 }, loadedNow)).toEqual({
      action: "wait",
    });
    expect(decideOpStep(op(), { ...newer, round: 1 }, loadedNow)).toEqual({
      action: "wait",
    });
  });

  it("超时提示过的条目（不再等待）即使超过 5 分钟也只等终态，不重复超时", () => {
    const late = { loaded: true, now: T0 + OVER };
    expect(decideOpStep(op({ awaiting: false }), mine, late)).toEqual({
      action: "wait",
    });
    expect(
      decideOpStep(op({ awaiting: false }), { ...mine, state: "done" }, late),
    ).toEqual({
      action: "resolved",
    });
  });
});

describe("frameOpView：两个通道各取各的字段", () => {
  it("preview 通道", () => {
    expect(
      frameOpView(
        frame({
          preview_op_id: "p-1",
          preview_round: 4,
          preview_state: "error",
          regen_op_id: "r-1",
          regen_round: 9,
          regen_state: "running",
        }),
        "preview",
      ),
    ).toEqual({ opId: "p-1", round: 4, state: "error" });
  });

  it("regen 通道", () => {
    expect(
      frameOpView(
        frame({
          preview_op_id: "p-1",
          preview_round: 4,
          preview_state: "error",
          regen_op_id: "r-1",
          regen_round: 9,
          regen_state: "running",
        }),
        "regen",
      ),
    ).toEqual({ opId: "r-1", round: 9, state: "running" });
  });

  it("字段缺省 → null（旧数据没有轮次字段）", () => {
    expect(frameOpView(frame({ id: undefined }), "preview")).toEqual({
      opId: null,
      round: null,
      state: null,
    });
  });
});

describe("adoptableRunning：running、带 op_id、未跟踪", () => {
  const running = frame({
    index: 0,
    preview_state: "running",
    preview_op_id: "p-1",
    preview_round: 1,
  });

  it("返回可接回的帧", () => {
    expect(adoptableRunning([running], "preview", new Set())).toEqual([
      running,
    ]);
  });

  it("排除：没有 op_id 的 running（部署前旧后端遗留）", () => {
    const legacy = frame({ index: 0, preview_state: "running" });
    expect(adoptableRunning([legacy], "preview", new Set())).toEqual([]);
  });

  it("排除：已跟踪的帧", () => {
    expect(adoptableRunning([running], "preview", new Set([FID]))).toEqual([]);
  });

  it("排除：不在 running 的帧（带 op_id 的终态）", () => {
    const done = frame({
      index: 0,
      preview_state: "done",
      preview_op_id: "p-1",
      preview_round: 1,
    });
    expect(adoptableRunning([done], "preview", new Set())).toEqual([]);
  });

  it("排除：没有 id 的帧", () => {
    const noId = frame({
      index: 0,
      preview_state: "running",
      preview_op_id: "p-1",
      id: null,
    });
    expect(adoptableRunning([noId], "preview", new Set())).toEqual([]);
  });

  it("只看指定通道：另一通道的 running 不算", () => {
    const regenOnly = frame({
      index: 0,
      regen_state: "running",
      regen_op_id: "r-1",
    });
    expect(adoptableRunning([regenOnly], "preview", new Set())).toEqual([]);
    expect(adoptableRunning([regenOnly], "regen", new Set())).toEqual([
      regenOnly,
    ]);
  });

  it("数据未加载（undefined）→ 空", () => {
    expect(adoptableRunning(undefined, "preview", new Set())).toEqual([]);
  });
});

describe("newFrameOpVars", () => {
  it("帧有 id → 带上 index、帧 id 和一个新生成的 op id", () => {
    const vars = newFrameOpVars({ index: 3, id: FID });
    expect(vars).toMatchObject({ frameIndex: 3, frameId: FID });
    expect(vars?.opId).toMatch(/^[0-9a-f-]{36}$/);
  });

  it("每次点击生成不同的 op id", () => {
    expect(newFrameOpVars({ index: 0, id: FID })?.opId).not.toBe(
      newFrameOpVars({ index: 0, id: FID })?.opId,
    );
  });

  it("帧缺 id（composing 期打开的旧分镜）→ null", () => {
    expect(newFrameOpVars({ index: 0 })).toBeNull();
    expect(newFrameOpVars({ index: 0, id: null })).toBeNull();
    expect(newFrameOpVars({ index: 0, id: "" })).toBeNull();
  });
});

describe("FRAME_OP_RETRY_DELAYS_MS", () => {
  it("1s / 2s / 4s（D9）", () => {
    expect(FRAME_OP_RETRY_DELAYS_MS).toEqual([1000, 2000, 4000]);
  });
});

describe("验收：三个页面的单帧操作判定只来自 decideOpStep（按「谁负责判定」划线）", () => {
  // 源码级守卫：行为断言验不出「判定写在哪」。帧身份计划 PR4 / PR5 把分镜页（预览）、
  // 详情页（重生）、课程分镜页（重生）的判定统一换成 decideOpStep——时间戳 / 基线 / 闸门 /
  // 帧漂移那一套 helper 不得回潮。
  const PAGES = [
    ["分镜页（预览）", "video-gen-storyboard.tsx"],
    ["详情页（重生）", "video-gen-detail.tsx"],
    ["课程分镜页（重生）", "remotion-course-storyboard.tsx"],
  ] as const;
  const LEGACY_DECISION_HELPERS = [
    "decideRoundStep",
    "isAcceptedAfterBaseline",
    "confirmDeadlineVerdict",
    "shouldNudgeConfirmRead",
    "isPreviewResolved",
    "isRegenResolved",
    "isRegenRoundFresh",
    "isRegenTimedOut",
    "isTerminalOfRound",
    "isLegacyBackendPreviewUpdate",
    "frameVisualFingerprint",
    "hasFrameDrifted",
  ];

  for (const [label, file] of PAGES) {
    const src = readFileSync(
      resolve(
        __dirname,
        "../../../..",
        `src/components/workspace/video-gen/${file}`,
      ),
      "utf-8",
    );

    it(`${label}不再 import 旧机制的判定 helper，只 import decideOpStep`, () => {
      const imported = ["regenTrack", "previewAll", "roundSettle", "frameOps"]
        .map((moduleName) => {
          const m = new RegExp(
            String.raw`import\s*\{([^}]*)\}\s*from\s*"@/core/video-gen/${moduleName}"`,
          ).exec(src);
          return m ? m[1] : "";
        })
        .join(",");
      for (const helper of LEGACY_DECISION_HELPERS) {
        expect(imported, `${label}仍 import ${helper}`).not.toMatch(
          new RegExp(`\\b${helper}\\b`),
        );
      }
      expect(imported).toMatch(/\bdecideOpStep\b/);
    });

    it(`${label}的 action 分支带编译期穷举检查`, () => {
      // OpStep 是封闭联合类型：decideOpStep 将来新增 action 而页面没接时 tsc 报错，不会静默等下一拍。
      expect(src).toMatch(
        /const _exhaustive: never = step;\s*return _exhaustive;/,
      );
    });
  }
});
