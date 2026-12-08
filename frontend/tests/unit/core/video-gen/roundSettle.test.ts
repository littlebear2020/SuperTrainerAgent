/**
 * decideRoundStep——分镜页（预览）与重生页（重生）结案 effect 里单帧判定阶梯的唯一实现（2026-12-07 round-settle）。
 *
 * 每条用例标题里的「现状」指针指向重构前的那段代码，行号以 main `919f240e` 为准（本批之前的最后版本，
 * `git show 919f240e:<path>` 可查）：S = video-gen-storyboard.tsx 的 previewClock effect，D = video-gen-detail.tsx
 * 的 regenClock effect，RT = regenTrack.ts，PA = previewAll.ts。期望值照那些行的条件与先后来，不是照计划散文——
 * 要改这里的期望，先回到那段代码确认「行为本来就要变」，再连 dom 用例一起改。
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { describe, expect, it } from "vitest";

import {
  isPreviewResolved,
  isPreviewTimedOut,
  PREVIEW_TIMEOUT_MS,
} from "@/core/video-gen/previewAll";
import {
  ACCEPT_CONFIRM_MAX_WAIT_MS,
  ACCEPT_CONFIRM_READ_NUDGE_MS,
  ACCEPT_CONFIRM_WINDOW_MS,
  type AcceptGate,
  isRegenResolved,
} from "@/core/video-gen/regenTrack";
import {
  decideRoundStep,
  type RoundFrame,
  type RoundStepInput,
} from "@/core/video-gen/roundSettle";

const T0 = 1_700_000_000_000;
const iso = (ms: number) => new Date(ms).toISOString();

const running = (at: string | null = iso(T0)): RoundFrame => ({
  state: "running",
  at,
});
const done = (at: string | null = iso(T0)): RoundFrame => ({
  state: "done",
  at,
});
const failed = (at: string | null = iso(T0)): RoundFrame => ({
  state: "error",
  at,
});
/** 乐观清空后尚无状态的帧。 */
const blank: RoundFrame = {};

function input(over: Partial<RoundStepInput> = {}): RoundStepInput {
  return {
    frame: blank,
    drifted: false,
    anchor: undefined,
    gate: undefined,
    startedAt: T0,
    awaiting: true,
    readInFlight: false,
    now: T0 + 1000,
    ...over,
  };
}
const decide = (over: Partial<RoundStepInput> = {}) =>
  decideRoundStep(input(over));

/** 点击即武装的闸门（无期限）。 */
const armed = (
  baselineAt: string | null | undefined = iso(T0 - 60_000),
): AcceptGate => ({ baselineAt });
/** POST 非 4xx 失败后带确认期限的闸门，期限自 T0 起算。 */
const withDeadline = (extra: Partial<AcceptGate> = {}): AcceptGate => ({
  baselineAt: iso(T0 - 60_000),
  deadlineFrom: T0,
  deadline: T0 + ACCEPT_CONFIRM_WINDOW_MS,
  ...extra,
});

describe("1a 主表：期望照现状代码的条件与先后", () => {
  it("1 漂移先于其余一切——闸门期内 / 确认窗内 / 旧后端 / 已超时，帧没了都是 drift（S 1099–1105；D 635–641）", () => {
    expect(
      decide({
        frame: running(),
        gate: withDeadline(),
        drifted: true,
        startedAt: T0 - 400_000,
        legacyUpdated: true,
      }),
    ).toEqual({ action: "drift" });
  });

  it("2 闸门在位、帧 running → 受理并继续 → wait；running 但没有时间戳时锚点落空（S 1111–1121 → 1160；D 648–667 → 672）", () => {
    expect(decide({ frame: running(), gate: armed() })).toEqual({
      action: "wait",
      accepted: true,
    });
    expect(decide({ frame: running(null), gate: armed() })).toEqual({
      action: "wait",
      accepted: true,
    });
  });

  it("3 闸门在位、终态且时间戳严格晚于点击基线 → 受理，同一次调用就 resolved，并按这次读到的时间戳结案（S 1111–1121 → 1160；D 648–672）", () => {
    const base = iso(T0 - 60_000);
    expect(decide({ frame: done(iso(T0 - 1)), gate: armed(base) })).toEqual({
      action: "resolved",
      accepted: true,
    });
    // 受理时锚点已被换成帧上的时间戳（S 1120 / D 656）：比它更晚的旧锚点不该拦住结案
    expect(
      decide({
        frame: done(iso(T0 - 1)),
        gate: armed(base),
        anchor: iso(T0 + 60_000),
      }),
    ).toEqual({ action: "resolved", accepted: true });
  });

  it("4 终态时间戳等于点击基线 → 不受理（RT 89：at > base，不是不早于）；闸门在位时不结案（S 1127–1156 的 continue；D 668–672 的 gated）", () => {
    const base = iso(T0 - 60_000);
    expect(decide({ frame: done(base), gate: armed(base) })).toEqual({
      action: "wait",
    });
  });

  it("5 终态早于点击基线 → 不受理，继续等（RT 89）", () => {
    expect(
      decide({ frame: done(iso(T0 - 120_000)), gate: armed(iso(T0 - 60_000)) }),
    ).toEqual({ action: "wait" });
  });

  it("6 基线缺失：带时间戳的终态受理；无时间戳的存量终态不受理（RT 81–83）", () => {
    expect(decide({ frame: done(iso(T0)), gate: armed(null) })).toEqual({
      action: "resolved",
      accepted: true,
    });
    expect(decide({ frame: done(iso(T0)), gate: armed(undefined) })).toEqual({
      action: "resolved",
      accepted: true,
    });
    expect(decide({ frame: done(null), gate: armed(null) })).toEqual({
      action: "wait",
    });
    expect(decide({ frame: done(null), gate: armed() })).toEqual({
      action: "wait",
    });
  });

  it("7 帧无状态（POST 在途、乐观清空后）或帧为 undefined → 不受理（RT 78–80）", () => {
    expect(decide({ gate: armed() })).toEqual({ action: "wait" });
    expect(decide({ frame: undefined, gate: armed() })).toEqual({
      action: "wait",
    });
  });

  it("8 受理时间戳解析失败 → 按已受理，不丢已付费的结果（RT 88）", () => {
    expect(decide({ frame: done("garbage"), gate: armed() })).toEqual({
      action: "resolved",
      accepted: true,
    });
    expect(decide({ frame: done(iso(T0)), gate: armed("garbage") })).toEqual({
      action: "resolved",
      accepted: true,
    });
  });

  it("9 闸门内旧后端指纹变化 → 解除闸门（锚点不动）并继续：有 preview_error 则同次 resolved，否则 legacy-update，且早于 5 分钟超时（S 1122–1126 → 1160 → 1174 → 1184）", () => {
    expect(
      decide({
        gate: armed(),
        legacyUpdated: true,
        frame: { legacyTerminal: true },
      }),
    ).toEqual({ action: "resolved", gateReleased: true });
    expect(
      decide({
        gate: armed(),
        legacyUpdated: true,
        startedAt: T0 - 400_000,
      }),
    ).toEqual({ action: "legacy-update", gateReleased: true });
  });

  it("10 无闸门 + 指纹变化 → legacy-update；帧已按 preview_error 结案时先走结案（S 1160 → 1174 → 1183）", () => {
    expect(decide({ legacyUpdated: true, startedAt: T0 - 400_000 })).toEqual({
      action: "legacy-update",
    });
    expect(
      decide({ legacyUpdated: true, frame: { legacyTerminal: true } }),
    ).toEqual({ action: "resolved" });
  });

  it("11 重生页形态（不传 legacyUpdated）：指纹怎么变都不出 legacy-update、不解除闸门（D 645–750 全段无此分支）", () => {
    expect(decide({ frame: done(null), gate: armed(null) })).toEqual({
      action: "wait",
    });
    expect(decide({ startedAt: T0 - 400_000 })).toEqual({ action: "timeout" });
  });

  it("12 闸门等待：超时先于到期判定——两者同时满足时出 timeout（S 1130–1139 在 1140 之前；D 716 在 735 之前）", () => {
    expect(
      decide({ gate: withDeadline({ readDoneAt: T0 + 1 }), now: T0 + 400_000 }),
    ).toEqual({ action: "timeout" });
    // 对照：没超时的时候，同一笔回读让到期判定成立
    expect(
      decide({ gate: withDeadline({ readDoneAt: T0 + 1 }), now: T0 + 11_000 }),
    ).toEqual({ action: "undelivered" });
  });

  it("13 ⓐ 到期且有起算后的成功回读 → undelivered；起算之前的回读不算数（RT 224–226）", () => {
    expect(
      decide({
        gate: withDeadline({ readDoneAt: T0 }),
        now: T0 + ACCEPT_CONFIRM_WINDOW_MS,
      }),
    ).toEqual({ action: "undelivered" });
    expect(
      decide({
        gate: withDeadline({ readDoneAt: T0 - 1 }),
        now: T0 + ACCEPT_CONFIRM_WINDOW_MS + 1,
      }),
    ).toEqual({ action: "nudge" });
  });

  it("14 ⓑ 有回读在途 → wait，即使距起算已超 30 秒（RT 227 在 228 之前）", () => {
    expect(
      decide({
        gate: withDeadline(),
        readInFlight: true,
        now: T0 + ACCEPT_CONFIRM_MAX_WAIT_MS + 1,
      }),
    ).toEqual({ action: "wait" });
  });

  it("15 ⓒ 无在途回读、距起算超 30 秒 → undelivered；恰好 30 秒不算（RT 228–230）", () => {
    const gate = () => withDeadline({ nudgedAt: T0 + 29_000 });
    expect(
      decide({ gate: gate(), now: T0 + ACCEPT_CONFIRM_MAX_WAIT_MS }),
    ).toEqual({ action: "wait" });
    expect(
      decide({ gate: gate(), now: T0 + ACCEPT_CONFIRM_MAX_WAIT_MS + 1 }),
    ).toEqual({ action: "undelivered" });
  });

  it("16 ⓓ 其余 → nudge；按时钟节拍限频 5 秒（RT 237–258）", () => {
    const now = T0 + ACCEPT_CONFIRM_WINDOW_MS + 1;
    expect(decide({ gate: withDeadline(), now })).toEqual({ action: "nudge" });
    // 限频以起算时刻为基准：期限本身已 10 秒，到期即可触发
    expect(
      decide({
        gate: withDeadline({ nudgedAt: now - ACCEPT_CONFIRM_READ_NUDGE_MS }),
        now,
      }),
    ).toEqual({ action: "nudge" });
    expect(
      decide({
        gate: withDeadline({
          nudgedAt: now - ACCEPT_CONFIRM_READ_NUDGE_MS + 1,
        }),
        now,
      }),
    ).toEqual({ action: "wait" });
  });

  it("17 期限未到 → wait；无期限的闸门不进出期判定，只受 5 分钟超时约束（RT 217–223；S 1140；D 735）", () => {
    const notYet = T0 + ACCEPT_CONFIRM_WINDOW_MS - 1;
    expect(decide({ gate: withDeadline(), now: notYet })).toEqual({
      action: "wait",
    });
    expect(
      decide({ gate: withDeadline(), now: notYet, readInFlight: true }),
    ).toEqual({ action: "wait" });
    expect(
      decide({ gate: armed(), now: T0 + 60_000, readInFlight: true }),
    ).toEqual({
      action: "wait",
    });
    expect(decide({ gate: armed(), now: T0 + 400_000 })).toEqual({
      action: "timeout",
    });
  });

  it("18 按锚点结案：done / error 且时间戳不早于锚点 → resolved，等于也算（PA 80–90；RT 53–60）", () => {
    expect(decide({ frame: done(iso(T0)), anchor: iso(T0) })).toEqual({
      action: "resolved",
    });
    expect(decide({ frame: done(iso(T0 + 1)), anchor: iso(T0) })).toEqual({
      action: "resolved",
    });
    expect(decide({ frame: failed(iso(T0)), anchor: iso(T0) })).toEqual({
      action: "resolved",
    });
  });

  it("19 终态早于锚点 → 不结案，继续等（PA 90；RT 60）", () => {
    expect(decide({ frame: done(iso(T0 - 1)), anchor: iso(T0) })).toEqual({
      action: "wait",
    });
  });

  it("20 无锚点 / 帧无时间戳 → 任一终态即 resolved（PA 86；RT 56）", () => {
    expect(decide({ frame: done(null) })).toEqual({ action: "resolved" });
    expect(decide({ frame: done(iso(T0)), anchor: null })).toEqual({
      action: "resolved",
    });
    expect(decide({ frame: done(null), anchor: iso(T0) })).toEqual({
      action: "resolved",
    });
    expect(decide({ frame: blank })).toEqual({ action: "wait" });
  });

  it("21 legacyTerminal：分镜页把 preview_error 算终态、重生页不算；兜底腿同样要过时间戳比较（PA 80–84 对 RT 53）", () => {
    expect(decide({ frame: { legacyTerminal: true } })).toEqual({
      action: "resolved",
    });
    expect(
      decide({
        frame: { legacyTerminal: true, at: iso(T0 - 1) },
        anchor: iso(T0),
      }),
    ).toEqual({ action: "wait" });
    expect(
      decide({ frame: { legacyTerminal: true, at: iso(T0) }, anchor: iso(T0) }),
    ).toEqual({ action: "resolved" });
    // 重生页形态不传 legacyTerminal：有错误文案、没有状态 → 不是终态
    expect(decide({ frame: {}, startedAt: T0 - 400_000 })).toEqual({
      action: "timeout",
    });
  });

  it("22 结案时间戳解析失败 → 放行结案（PA 89；RT 59）", () => {
    expect(decide({ frame: done("garbage"), anchor: iso(T0) })).toEqual({
      action: "resolved",
    });
    expect(decide({ frame: done(iso(T0)), anchor: "garbage" })).toEqual({
      action: "resolved",
    });
  });

  it("23 awaiting 且已超 5 分钟 → timeout，严格大于；闸门等待中同样出 timeout（S 1184–1188、1130–1139；D 713–732；PA 135–141）", () => {
    expect(decide({ now: T0 + PREVIEW_TIMEOUT_MS + 1 })).toEqual({
      action: "timeout",
    });
    expect(decide({ now: T0 + PREVIEW_TIMEOUT_MS })).toEqual({
      action: "wait",
    });
    expect(decide({ gate: armed(), now: T0 + PREVIEW_TIMEOUT_MS + 1 })).toEqual(
      {
        action: "timeout",
      },
    );
  });
});

describe("1b 单列：最易在搬迁中丢的分支", () => {
  it("24 awaiting=false + 闸门未受理 → wait：不出 timeout、不出 undelivered，哪怕帧非终态、距起算早已超过 5 分钟、到期判定已可判（D 712 的 continue 先于 716 与 735）", () => {
    const stale = {
      frame: blank,
      startedAt: T0 - 400_000,
      now: T0 + ACCEPT_CONFIRM_MAX_WAIT_MS + 1,
    };
    // 对照：仍在等待的帧先超时
    expect(decide({ ...stale, gate: withDeadline() })).toEqual({
      action: "timeout",
    });
    expect(decide({ ...stale, startedAt: T0, gate: withDeadline() })).toEqual({
      action: "undelivered",
    });
    // 已做过本地超时转换的帧：什么都不出
    expect(decide({ ...stale, awaiting: false })).toEqual({ action: "wait" });
    expect(
      decide({
        ...stale,
        startedAt: T0,
        gate: withDeadline(),
        awaiting: false,
      }),
    ).toEqual({ action: "wait" });
  });

  it("25 awaiting=false + 按锚点终态 → resolved，无闸门或闸门刚受理都一样（D 672 先于 712）", () => {
    expect(
      decide({
        frame: done(iso(T0)),
        anchor: iso(T0),
        awaiting: false,
        startedAt: T0 - 400_000,
      }),
    ).toEqual({ action: "resolved" });
    expect(
      decide({
        frame: done(iso(T0 - 30_000)),
        gate: armed(iso(T0 - 60_000)),
        awaiting: false,
        startedAt: T0 - 400_000,
      }),
    ).toEqual({ action: "resolved", accepted: true });
  });

  it("26 awaiting=false + 闸门受理 + running → wait，不重新计时也不出 timeout（D 648–667 → 672 → 712）", () => {
    expect(
      decide({
        frame: running(),
        gate: armed(),
        awaiting: false,
        startedAt: T0 - 400_000,
      }),
    ).toEqual({ action: "wait", accepted: true });
  });

  it("27 frame 为 undefined（分镜页数据未加载）：不漂移、不结案、旧后端腿不成立，但闸门等待分支照跑超时 / 到期判定，无闸门只受 5 分钟超时约束（S 1093–1095）", () => {
    // 无闸门
    expect(decide({ frame: undefined, startedAt: T0 - 400_000 })).toEqual({
      action: "timeout",
    });
    expect(decide({ frame: undefined, startedAt: T0 })).toEqual({
      action: "wait",
    });
    // 闸门等待中：超时、ⓒ、ⓓ 都照常出
    expect(
      decide({
        frame: undefined,
        gate: armed(),
        now: T0 + PREVIEW_TIMEOUT_MS + 1,
      }),
    ).toEqual({ action: "timeout" });
    expect(
      decide({
        frame: undefined,
        gate: withDeadline(),
        now: T0 + ACCEPT_CONFIRM_MAX_WAIT_MS + 1,
      }),
    ).toEqual({ action: "undelivered" });
    expect(
      decide({
        frame: undefined,
        gate: withDeadline(),
        now: T0 + ACCEPT_CONFIRM_WINDOW_MS + 1,
      }),
    ).toEqual({ action: "nudge" });
    expect(decide({ frame: undefined, gate: armed() })).toEqual({
      action: "wait",
    });
  });

  it("28 受理后同一次调用继续往下判：受理 + 终态 → resolved；受理 + running + 已超 5 分钟 → timeout（S 1117、D 667 之后没有 continue）", () => {
    expect(
      decide({ frame: done(iso(T0)), gate: armed(iso(T0 - 60_000)) }),
    ).toEqual({
      action: "resolved",
      accepted: true,
    });
    expect(
      decide({ frame: running(), gate: armed(), startedAt: T0 - 400_000 }),
    ).toEqual({ action: "timeout", accepted: true });
  });
});

describe("1c 合并判据的等价", () => {
  it("29 结案判据与两个既有 helper 逐例一致：重生页形态对 isRegenResolved、分镜页形态（legacyTerminal = preview_error）对 isPreviewResolved（PA 76–91 对 RT 47–61）", () => {
    const states = [undefined, null, "", "running", "done", "error"] as const;
    const times: Array<string | null | undefined> = [
      undefined,
      null,
      iso(T0 - 5),
      iso(T0 - 1),
      iso(T0),
      iso(T0 + 1),
      "garbage",
    ];
    let compared = 0;
    for (const state of states) {
      for (const at of times) {
        for (const anchor of times) {
          const where = `state=${state} at=${at} anchor=${anchor}`;
          const regenShape = decide({ frame: { state, at }, anchor }).action;
          expect(regenShape, `regen ${where}`).toBe(
            isRegenResolved({ regen_state: state, regen_state_at: at }, anchor)
              ? "resolved"
              : "wait",
          );
          for (const previewError of [null, "boom"]) {
            const previewShape = decide({
              frame: { state, at, legacyTerminal: !!previewError },
              anchor,
            }).action;
            expect(previewShape, `preview ${where} err=${previewError}`).toBe(
              isPreviewResolved(
                {
                  index: 0,
                  preview_state: state,
                  preview_state_at: at,
                  preview_error: previewError,
                },
                anchor,
              )
                ? "resolved"
                : "wait",
            );
          }
          compared += 1;
        }
      }
    }
    expect(compared).toBe(6 * 7 * 7);
  });

  it("30 超时阈值与 isPreviewTimedOut 逐例一致：300 秒、严格大于（RT 273–275 对 PA 135–141；原 isRegenTimedOut 的两条断言迁到这里）", () => {
    for (const offset of [
      -1,
      0,
      1,
      1000,
      PREVIEW_TIMEOUT_MS - 1,
      PREVIEW_TIMEOUT_MS,
      PREVIEW_TIMEOUT_MS + 1,
    ]) {
      const action = decide({ startedAt: 1000, now: 1000 + offset }).action;
      expect(action, `offset=${offset}`).toBe(
        isPreviewTimedOut(1000, 1000 + offset) ? "timeout" : "wait",
      );
    }
    expect(
      decide({ startedAt: 1000, now: 1000 + PREVIEW_TIMEOUT_MS + 1 }).action,
    ).toBe("timeout");
    expect(decide({ startedAt: 1000, now: 1000 + 1000 }).action).toBe("wait");
    // 对拍只保证「与 helper 一致」；边界取值在这里直接钉住——恰好 300 秒不算超时（严格大于）。
    // helper 与纯函数共用同一判据，判据被改时两边会一起变，对拍发现不了。
    expect(
      decide({ startedAt: 1000, now: 1000 + PREVIEW_TIMEOUT_MS }).action,
    ).toBe("wait");
  });
});

describe("验收：判定只有一个定义——重生页结案 effect 只 import 输入投影与 decideRoundStep（按「谁负责判定」划线）", () => {
  // 源码级守卫，同 previewAll.test.ts 的 bulk stall watchdog wiring：行为断言验不出「判定写在哪」。
  const DECISION_HELPERS = [
    "isAcceptedAfterBaseline",
    "confirmDeadlineVerdict",
    "shouldNudgeConfirmRead",
    "isPreviewResolved",
    "isRegenResolved",
    "isRegenTimedOut",
    "isTerminalOfRound",
  ];
  const importBlock = (src: string, moduleName: string) => {
    const pattern = new RegExp(
      `import\\s*\\{([^}]*)\\}\\s*from\\s*"@/core/video-gen/${moduleName}"`,
    );
    const m = pattern.exec(src);
    return m ? m[1] : "";
  };
  // 帧身份计划 PR4：分镜页（预览）的判定改用 decideOpStep，对应的验收迁到 frameOps.test.ts；
  // 这里只剩重生页（PR5 把重生页也迁到 decideOpStep 后，本文件随 roundSettle.ts 一起删除）。
  for (const page of ["video-gen-detail.tsx"] as const) {
    it(`${page} 不再 import 判定 helper`, () => {
      const src = readFileSync(
        resolve(
          __dirname,
          "../../../..",
          "src/components/workspace/video-gen",
          page,
        ),
        "utf-8",
      );
      const imported = ["regenTrack", "previewAll", "roundSettle"]
        .map((moduleName) => importBlock(src, moduleName))
        .join(",");
      for (const helper of DECISION_HELPERS) {
        expect(imported, `${page} 仍 import ${helper}`).not.toMatch(
          new RegExp(`\\b${helper}\\b`),
        );
      }
      expect(imported).toMatch(/\bdecideRoundStep\b/);
    });
    // PR #98 AI 评审第 1 轮（low）：RoundAction 是封闭联合类型，两页按 action 分支时都要有编译期穷举检查——
    // decideRoundStep 将来新增动作而某一页没接时，tsc 报错，而不是静默等下一拍。
    it(`${page} 的 action 分支带编译期穷举检查`, () => {
      const src = readFileSync(
        resolve(
          __dirname,
          "../../../..",
          "src/components/workspace/video-gen",
          page,
        ),
        "utf-8",
      );
      expect(src).toMatch(
        /const _exhaustive: never = decision\.action;\s*return _exhaustive;/,
      );
    });
  }
});
