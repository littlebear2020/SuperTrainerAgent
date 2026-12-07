import { describe, expect, test } from "vitest";

import {
  ACCEPT_CONFIRM_MAX_WAIT_MS,
  ACCEPT_CONFIRM_READ_NUDGE_MS,
  ACCEPT_CONFIRM_WINDOW_MS,
  canDismissRegen,
  clearFrameRegenState,
  confirmDeadlineVerdict,
  hasRunningRegen,
  isAcceptedAfterBaseline,
  isRegenResolved,
  isRegenTimedOut,
  parseServerIso,
  REGEN_SERVER_FOLD_MS,
  REGEN_TIMEOUT_MS,
  isRegenRoundFresh,
  regenBlockReasonFor,
  regenFailureHint,
  shouldNudgeConfirmRead,
  type AcceptGate,
} from "@/core/video-gen/regenTrack";
import { recomposeActionFor } from "@/core/video-gen/resume-actions";
import type { StoryboardData } from "@/core/video-gen/types";

const sb: StoryboardData = {
  title: "t",
  frames: [
    { index: 0, narration: "a", regen_state: "error", regen_error: "old" },
    { index: 1, narration: "b" },
  ],
} as unknown as StoryboardData;

test("clearFrameRegenState clears only the target frame's regen fields", () => {
  const next = clearFrameRegenState(sb, 0);
  expect(next?.frames[0]?.regen_state).toBeUndefined();
  expect(next?.frames[0]?.regen_error).toBeUndefined();
  expect(next?.frames[1]).toBe(sb.frames[1]); // 其他帧引用不变（structural sharing）
});

test("clearFrameRegenState also drops stage / timestamp / commit flag (dismiss parity)", () => {
  const next = clearFrameRegenState(
    {
      frames: [
        {
          index: 0,
          narration: "a",
          regen_state: "error",
          regen_failed_stage: "visual",
          regen_state_at: "2026-11-29T00:00:00+00:00",
          visual_committed: false,
        },
      ],
    } as unknown as StoryboardData,
    0,
  );
  const f = next?.frames[0];
  expect(f?.regen_failed_stage).toBeUndefined();
  expect(f?.regen_state_at).toBeUndefined();
  expect(f?.visual_committed).toBeUndefined();
});

test("clearFrameRegenState also clears residue of only timestamp / commit flag (no state)", () => {
  // 旧后端 / 中间态：state 已清但仍留着 visual_committed / regen_state_at —— 也得一并清掉
  const next = clearFrameRegenState(
    {
      frames: [
        { index: 0, narration: "a", visual_committed: true },
        {
          index: 1,
          narration: "b",
          regen_state_at: "2026-11-29T00:00:00+00:00",
        },
      ],
    } as unknown as StoryboardData,
    0,
  );
  expect(next?.frames[0]?.visual_committed).toBeUndefined();
  // 非目标帧不动
  expect(next?.frames[1]?.regen_state_at).toBe("2026-11-29T00:00:00+00:00");
});

test("parseServerIso normalizes 6-digit microseconds (Python isoformat) to milliseconds", () => {
  // 后端 datetime.now(UTC).isoformat() 带 6 位小数秒；ES 规范只定义 3 位，不能依赖引擎宽容解析
  expect(parseServerIso("2026-11-29T12:34:56.123456+00:00")).toBe(
    Date.parse("2026-11-29T12:34:56.123Z"),
  );
  expect(parseServerIso("2026-11-29T12:34:56+00:00")).toBe(
    Date.parse("2026-11-29T12:34:56Z"),
  );
  expect(Number.isNaN(parseServerIso("not a date"))).toBe(true);
  // 判代：同一毫秒内的微秒差视为同一时刻（>= 成立），差 1ms 才算更晚
  expect(
    isRegenResolved(
      {
        regen_state: "done",
        regen_state_at: "2026-11-29T12:34:56.123456+00:00",
      },
      "2026-11-29T12:34:56.123999+00:00",
    ),
  ).toBe(true);
  expect(
    isRegenResolved(
      {
        regen_state: "done",
        regen_state_at: "2026-11-29T12:34:56.123456+00:00",
      },
      "2026-11-29T12:34:56.124000+00:00",
    ),
  ).toBe(false);
});

test("isRegenResolved only on terminal states", () => {
  expect(isRegenResolved({ regen_state: "done" })).toBe(true);
  expect(isRegenResolved({ regen_state: "error" })).toBe(true);
  expect(isRegenResolved({ regen_state: "running" })).toBe(false);
  expect(isRegenResolved(undefined)).toBe(false);
  expect(isRegenResolved({})).toBe(false);
});

test("isRegenRoundFresh：202 受理后尚未见 running 的条目只在服务端折算窗口（10min）内保留", () => {
  const now = Date.parse("2026-11-30T10:00:00Z");
  expect(isRegenRoundFresh("2026-11-30T09:55:00Z", now)).toBe(true);
  // 6 位微秒先归一到毫秒：恰好 10min 边界不算新鲜
  expect(isRegenRoundFresh("2026-11-30T09:50:00.000999+00:00", now)).toBe(
    false,
  );
  expect(isRegenRoundFresh("2026-11-30T09:50:01.000999+00:00", now)).toBe(true);
  expect(isRegenRoundFresh(undefined, now)).toBe(false);
  expect(isRegenRoundFresh("garbage", now)).toBe(false);
  expect(REGEN_SERVER_FOLD_MS).toBe(600_000);
});

test("isRegenTimedOut", () => {
  expect(isRegenTimedOut(1000, 1000 + REGEN_TIMEOUT_MS + 1)).toBe(true);
  expect(isRegenTimedOut(1000, 1000 + 1000)).toBe(false);
});

// ── PR3（2026-11-29 单镜重生计划 §7 Task 9）：按服务端 started_at 判代 ─────────────

test("isRegenResolved ignores a late terminal state from the previous round", () => {
  const startedAt = "2026-11-29T10:00:05.000000+00:00";
  expect(
    isRegenResolved(
      {
        regen_state: "done",
        regen_state_at: "2026-11-29T10:00:01.000000+00:00",
      },
      startedAt,
    ),
  ).toBe(false); // 上一轮的 done 迟到 → 忽略
  expect(
    isRegenResolved(
      {
        regen_state: "done",
        regen_state_at: "2026-11-29T10:00:05.000000+00:00",
      },
      startedAt,
    ),
  ).toBe(true); // ≥ started_at 才是本轮
  expect(
    isRegenResolved(
      {
        regen_state: "error",
        regen_state_at: "2026-11-29T10:00:09.000000+00:00",
      },
      startedAt,
    ),
  ).toBe(true);
  // 帧缺 regen_state_at（旧后端）→ 维持旧语义：终态即结案
  expect(isRegenResolved({ regen_state: "done" }, startedAt)).toBe(true);
});

test("hasRunningRegen detects frames still running without local pending", () => {
  expect(
    hasRunningRegen({
      frames: [{ index: 0 }, { index: 1, regen_state: "running" }],
    } as unknown as StoryboardData),
  ).toBe(true);
  expect(
    hasRunningRegen({
      frames: [
        { index: 0, regen_state: "done" },
        { index: 1, regen_state: "error" },
      ],
    } as unknown as StoryboardData),
  ).toBe(false);
  expect(hasRunningRegen(undefined)).toBe(false);
});

test("regenFailureHint：错误块里的下一步按阶段/是否已提交三分（committed 未知不冒「已保存」）", () => {
  expect(
    regenFailureHint({
      regen_failed_stage: "visual",
      visual_committed: false,
    }),
  ).toBe("可重试画面；或放弃本次重生、沿用旧画面后再合成");
  expect(
    regenFailureHint({
      regen_failed_stage: "visual",
      visual_committed: true,
    }),
  ).toBe("新画面已保存，请重试画面");
  // committed 未知（null/缺省）：既不说已保存也不提放弃
  expect(regenFailureHint({ regen_failed_stage: "visual" })).toBe("请重试画面");
  expect(
    regenFailureHint({ regen_failed_stage: "visual", visual_committed: null }),
  ).toBe("请重试画面");
  expect(regenFailureHint({ regen_failed_stage: "tts" })).toBe(
    "画面未受影响，请点「重生配音」重新配音",
  );
  expect(regenFailureHint({ regen_failed_stage: "srt" })).toBe(
    "画面未受影响，请点「重生配音」重新配音",
  );
  // stale 折算（无阶段）
  expect(regenFailureHint({ regen_failed_stage: null })).toBe("请重新生成");
  expect(regenFailureHint({})).toBe("请重新生成");
});

test("regenBlockReasonFor routes by stage (visual → retry/dismiss, tts → re-dub)", () => {
  expect(
    regenBlockReasonFor({
      index: 2,
      regen_state: "error",
      regen_failed_stage: "visual",
      visual_committed: false,
    }),
  ).toBe("第 3 镜画面重生失败未解决：重试画面，或放弃重生、沿用旧画面后再合成");
  expect(
    regenBlockReasonFor({
      index: 0,
      regen_state: "error",
      regen_failed_stage: "visual",
      visual_committed: true,
    }),
  ).toBe("第 1 镜画面重生失败未解决：请重试画面");
  expect(
    regenBlockReasonFor({
      index: 1,
      regen_state: "error",
      regen_failed_stage: "tts",
    }),
  ).toBe("第 2 镜配音失败未解决：请重配配音");
  expect(regenBlockReasonFor({ index: 1, regen_state: "running" })).toBe(
    "第 2 镜正在重新生成，完成后再合成",
  );
  expect(regenBlockReasonFor({ index: 1, regen_state: "done" })).toBeNull();
});

test("canDismissRegen only for visual-stage error with visual_committed === false", () => {
  expect(
    canDismissRegen({
      regen_state: "error",
      regen_failed_stage: "visual",
      visual_committed: false,
    }),
  ).toBe(true);
  expect(
    canDismissRegen({
      regen_state: "error",
      regen_failed_stage: "visual",
      visual_committed: true,
    }),
  ).toBe(false);
  expect(
    canDismissRegen({ regen_state: "error", regen_failed_stage: "visual" }),
  ).toBe(false); // 缺标志 = 不能证明旧画面未动
  expect(
    canDismissRegen({
      regen_state: "error",
      regen_failed_stage: "tts",
      visual_committed: false,
    }),
  ).toBe(false);
  expect(
    canDismissRegen({
      regen_state: "done",
      regen_failed_stage: "visual",
      visual_committed: false,
    }),
  ).toBe(false);
});

test("recomposeActionFor is disabled with a specific next step while a regen error/in-flight exists", () => {
  const task = {
    id: "t",
    status: "ready",
    dirty_frames: [1],
  } as unknown as Parameters<typeof recomposeActionFor>[0];
  const blocked = recomposeActionFor(task, {
    blockedReason: "第 2 镜画面重生失败未解决",
  });
  expect(blocked.disabled).toBe(true);
  expect(blocked.blockedReason).toBe("第 2 镜画面重生失败未解决");
  expect(recomposeActionFor(task, {}).disabled).toBe(false);
});

describe("isAcceptedAfterBaseline（受理确认窗，2026-12-04 D3）", () => {
  const base = "2026-12-04T05:00:00.000000+00:00";

  test("running → 已受理（不论基线）", () => {
    expect(isAcceptedAfterBaseline({ state: "running", at: base }, base)).toBe(
      true,
    );
    expect(isAcceptedAfterBaseline({ state: "running" }, undefined)).toBe(true);
  });

  test("终态且时间戳严格晚于点击时基线 → 已受理", () => {
    expect(
      isAcceptedAfterBaseline(
        { state: "done", at: "2026-12-04T05:00:30.000000+00:00" },
        base,
      ),
    ).toBe(true);
    expect(
      isAcceptedAfterBaseline(
        { state: "error", at: "2026-12-04T05:00:30.000000+00:00" },
        base,
      ),
    ).toBe(true);
  });

  test("终态时间戳等于基线（数据未变，回读到上一轮终态）→ 未受理", () => {
    expect(isAcceptedAfterBaseline({ state: "done", at: base }, base)).toBe(
      false,
    );
  });

  test("终态早于基线 → 未受理", () => {
    expect(
      isAcceptedAfterBaseline(
        { state: "done", at: "2026-12-04T04:00:00.000000+00:00" },
        base,
      ),
    ).toBe(false);
  });

  test("基线缺失（从未预览/重生过的帧）+ 带时间戳的终态 → 已受理", () => {
    expect(
      isAcceptedAfterBaseline(
        { state: "done", at: "2026-12-04T05:00:30.000000+00:00" },
        undefined,
      ),
    ).toBe(true);
    expect(
      isAcceptedAfterBaseline(
        { state: "done", at: "2026-12-04T05:00:30.000000+00:00" },
        null,
      ),
    ).toBe(true);
  });

  test("基线缺失 + 无时间戳的存量终态（批量留下的）→ 未受理（不得假成功）", () => {
    expect(isAcceptedAfterBaseline({ state: "done" }, undefined)).toBe(false);
    expect(isAcceptedAfterBaseline({ state: "error" }, null)).toBe(false);
  });

  test("时间戳解析失败（格式意外变化）→ 按已受理处理，与兄弟判代函数的退化口径一致", () => {
    // 解析失败时无法比较先后；若这里 fail-closed，确认窗会在 10 秒后把「服务端其实已受理并计费」的
    // 结果判成「未送达」并停轮询——正是 D3 要避免的丢结果场景。与 isRegenResolved / isPreviewResolved 同款退化。
    expect(
      isAcceptedAfterBaseline({ state: "done", at: "not-a-date" }, base),
    ).toBe(true);
    expect(
      isAcceptedAfterBaseline(
        { state: "done", at: "2026-12-04T05:00:30.000000+00:00" },
        "not-a-date",
      ),
    ).toBe(true);
  });

  test("无状态 / undefined 帧 → 未受理", () => {
    expect(isAcceptedAfterBaseline({}, base)).toBe(false);
    expect(isAcceptedAfterBaseline(undefined, base)).toBe(false);
  });
});

describe("confirmDeadlineVerdict（受理闸门确认期限到期判定，2026-12-07 加固批 D7）", () => {
  const from = 1_000_000;
  const gate: AcceptGate = {
    baselineAt: null,
    deadlineFrom: from,
    deadline: from + ACCEPT_CONFIRM_WINDOW_MS,
  };
  const due = gate.deadline ?? 0;
  const read = (readDoneAt?: number, readInFlight = false) => ({
    readDoneAt,
    readInFlight,
  });

  test("未到期 → waiting（有无回读都一样：期限只在 POST 非 4xx 失败后起算 10 秒）", () => {
    expect(confirmDeadlineVerdict(gate, from, read(from + 1))).toBe("waiting");
    expect(confirmDeadlineVerdict(gate, due - 1, read())).toBe("waiting");
  });

  test("ⓐ 到期且有起算后的成功回读 → undelivered", () => {
    expect(confirmDeadlineVerdict(gate, due, read(due))).toBe("undelivered");
    expect(confirmDeadlineVerdict(gate, due, read(from))).toBe("undelivered");
  });

  test("起算之前的回读不算数（readDoneAt < deadlineFrom）→ 落到 ⓑ/ⓒ/ⓓ", () => {
    expect(confirmDeadlineVerdict(gate, due, read(from - 1))).toBe("waiting");
  });

  test("ⓑ 到期、无成功回读、有回读在途 → waiting（顺延：回读慢不等于数据没变）", () => {
    expect(confirmDeadlineVerdict(gate, due, read(undefined, true))).toBe(
      "waiting",
    );
    // 距起算已超硬上限，但有回读在途 → 仍顺延
    expect(
      confirmDeadlineVerdict(
        gate,
        from + ACCEPT_CONFIRM_MAX_WAIT_MS + 1,
        read(undefined, true),
      ),
    ).toBe("waiting");
  });

  test("ⓒ 到期、无成功回读、无在途回读、距起算超 30 秒 → undelivered（网络不可用兜底）", () => {
    expect(
      confirmDeadlineVerdict(gate, from + ACCEPT_CONFIRM_MAX_WAIT_MS, read()),
    ).toBe("waiting"); // 恰好 30 秒：严格大于才判
    expect(
      confirmDeadlineVerdict(
        gate,
        from + ACCEPT_CONFIRM_MAX_WAIT_MS + 1,
        read(),
      ),
    ).toBe("undelivered");
  });

  test("ⓓ 到期、无回读、无在途、未到硬上限 → waiting（由调用方触发一次回读）", () => {
    expect(confirmDeadlineVerdict(gate, due, read())).toBe("waiting");
  });

  test("无期限的闸门条目（点击即武装、POST 在途 / already_running + null）→ 恒 waiting，不受时钟推进影响", () => {
    const armed: AcceptGate = {
      baselineAt: "2026-12-07T00:00:00.000000+00:00",
    };
    expect(confirmDeadlineVerdict(armed, from, read())).toBe("waiting");
    expect(
      confirmDeadlineVerdict(
        armed,
        from + ACCEPT_CONFIRM_MAX_WAIT_MS + 1,
        read(),
      ),
    ).toBe("waiting");
    // 只缺 deadlineFrom 同样不判（条目残缺时不得误报「未送达」）
    expect(
      confirmDeadlineVerdict({ baselineAt: null, deadline: due }, from, read()),
    ).toBe("waiting");
  });
});

describe("shouldNudgeConfirmRead（D7 ⓓ：到期后由闸门主动触发回读，按时钟节拍限频）", () => {
  const from = 1_000_000;
  const gate: AcceptGate = {
    baselineAt: null,
    deadlineFrom: from,
    deadline: from + ACCEPT_CONFIRM_WINDOW_MS,
  };
  const due = gate.deadline ?? 0;
  const read = (readDoneAt?: number, readInFlight = false) => ({
    readDoneAt,
    readInFlight,
  });

  test("未到期 → false", () => {
    expect(shouldNudgeConfirmRead(gate, due - 1, read())).toBe(false);
  });

  test("已有起算后的成功回读 → false（不需要再读，交给 verdict 判定）", () => {
    expect(shouldNudgeConfirmRead(gate, due, read(due))).toBe(false);
  });

  test("有回读在途 → false", () => {
    expect(shouldNudgeConfirmRead(gate, due, read(undefined, true))).toBe(
      false,
    );
  });

  test("到期、从未触发过 → true（以起算时刻为限频基准：期限本身已 10 秒）", () => {
    expect(shouldNudgeConfirmRead(gate, due, read())).toBe(true);
  });

  test("限频：距上次触发不足 5 秒 → false；满 5 秒 → true（回读失败时不连成风暴）", () => {
    const nudged = { ...gate, nudgedAt: due };
    expect(
      shouldNudgeConfirmRead(
        nudged,
        due + ACCEPT_CONFIRM_READ_NUDGE_MS - 1,
        read(),
      ),
    ).toBe(false);
    expect(
      shouldNudgeConfirmRead(
        nudged,
        due + ACCEPT_CONFIRM_READ_NUDGE_MS,
        read(),
      ),
    ).toBe(true);
  });

  test("无期限的闸门条目 → false", () => {
    expect(
      shouldNudgeConfirmRead({ baselineAt: null }, from + 999_999, read()),
    ).toBe(false);
  });
});
