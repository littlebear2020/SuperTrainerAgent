import type { StoryboardData } from "./types";

/**
 * 点击重生的瞬间乐观清掉缓存中该帧旧 regen_state/regen_error——否则释放 effect 用缓存
 * 旧数据判 isRegenResolved 立即 true → spinner 秒停并弹出上一次陈旧错误 toast；
 * 清掉后新结果随 3s 轮询到达再正常结案（与 clearFramePreviewError 同一理由，b30b026f4）。
 */
export function clearFrameRegenState(
  old: StoryboardData | undefined,
  index: number,
): StoryboardData | undefined {
  if (!old?.frames) return old;
  return {
    ...old,
    frames: old.frames.map((f) =>
      f.index === index &&
      // 条件覆盖全部会被清掉的键：只残留时间戳 / 提交标志（旧后端、中间态）的帧也要清
      (f.regen_state ||
        f.regen_error ||
        f.regen_failed_stage ||
        f.regen_state_at ||
        f.visual_committed !== undefined)
        ? {
            ...f,
            regen_state: undefined,
            regen_error: undefined,
            // 2026-11-29 PR3：与后端「放弃重生」清理的键集一致（阶段 / 时间戳 / 提交标志）
            regen_failed_stage: undefined,
            regen_state_at: undefined,
            visual_committed: undefined,
          }
        : f,
    ),
  };
}

/**
 * 按轮次判代的结案判据——`isRegenResolved` / `isPreviewResolved` / `decideRoundStep` 共用的唯一实现（2026-12-07 round-settle）。
 * 是否终态由调用方按各自的状态字段算好传入；没有锚点、或帧没有时间戳（旧后端）→ 任一终态即属于本轮；
 * 时间戳解析失败（格式意外变化）同样放行，不因为比较不了而永远不结案。两个时间戳都来自服务端时钟。
 */
export function isTerminalOfRound(
  terminal: boolean,
  frameAt: string | null | undefined,
  anchor: string | null | undefined,
): boolean {
  if (!terminal) return false;
  if (!anchor || !frameAt) return true;
  const terminalAt = parseServerIso(frameAt);
  const started = parseServerIso(anchor);
  if (Number.isNaN(terminalAt) || Number.isNaN(started)) return true;
  return terminalAt >= started;
}

/**
 * 释放判定：后端写入终态（done/error）即结案；running/缺失 → 继续等。
 *
 * 2026-11-29（PR3）：传入本轮 `startedAt`（202 响应里的服务端时间戳）时按代际判——
 * 只有 `regen_state_at ≥ started_at` 的终态才属于本轮；迟到的上一轮 done/error 忽略。
 * 帧缺 `regen_state_at`（旧后端）维持旧语义。
 */
export function isRegenResolved(
  frame:
    | { regen_state?: string | null; regen_state_at?: string | null }
    | undefined,
  startedAt?: string | null,
): boolean {
  return isTerminalOfRound(
    frame?.regen_state === "done" || frame?.regen_state === "error",
    frame?.regen_state_at,
    startedAt,
  );
}

/**
 * 受理确认窗（2026-12-04 预览按轮次结案 D3）：POST 响应丢失（网络失败/5xx）后，判断回读到的帧是否已体现
 * 本轮受理。已受理 = 帧 running，或 已终态 且 时间戳**严格晚于**点击时的基线。
 * - 严格大于：回读到与点击时相同的终态 = 数据未变（上一轮结果），不得当本轮；
 * - 基线缺失（点击时该帧没有任何时间戳：从未预览/重生过，或批量留下的无时间戳终态）：带时间戳的终态即算本轮，
 *   无时间戳的存量终态不算（不得假成功）。已知边界：他标签页在点击前刚写完、本地缓存尚未刷新的带时间戳终态也会
 *   被当成本轮——图确实换过（只是未必由本次点击触发），宁可如此也不把已付费的结果判成「未送达」；只读一个时间戳
 *   分不出这两种情况，不为此加「必须先看到 running」的前提（轮次在两次轮询间走完的正常受理会被误杀）。
 * 基线只在这里用，**不得**传给 isRegenResolved / isPreviewResolved（其 ≥ 会把上一轮终态当本轮）。
 * 两个时间戳都来自服务端时钟。
 */
export function isAcceptedAfterBaseline(
  frame: { state?: string | null; at?: string | null } | undefined,
  baselineAt: string | null | undefined,
): boolean {
  if (!frame) return false;
  if (frame.state === "running") return true;
  if (frame.state !== "done" && frame.state !== "error") return false;
  if (!frame.at) return false;
  if (baselineAt === undefined || baselineAt === null) return true;
  const at = parseServerIso(frame.at);
  const base = parseServerIso(baselineAt);
  // 解析失败（格式意外变化）→ 与 isRegenResolved / isPreviewResolved 同款退化：不阻止「已受理」判定。
  // 若这里 fail-closed，确认窗会在 10 秒后把服务端其实已受理并计费的结果判成「未送达」并停轮询——
  // 正是 D3 要避免的丢结果场景；无法比较时宁可多认本轮，也不丢已付费的跟踪。
  if (Number.isNaN(at) || Number.isNaN(base)) return true;
  return at > base;
}

/**
 * 解析服务端 ISO 时间戳：后端 `datetime.now(UTC).isoformat()` 带 **6 位微秒**，超出 ES 规范
 * 定义的 3 位毫秒——先归一到毫秒再 `Date.parse`，不依赖引擎的宽容解析（解析失败会静默退化成
 * 「任一终态即释放」，正是 PR3 要修的迟到终态误判）。无法解析返回 NaN。
 */
export function parseServerIso(value: string | null | undefined): number {
  if (typeof value !== "string" || !value) return Number.NaN;
  return Date.parse(value.replace(/(\.\d{3})\d+/, "$1"));
}

/** 分镜里是否有帧仍在重生 running（他标签页 / 刷新页面场景：本地 pending 为空也要轮询）。 */
export function hasRunningRegen(
  storyboard: { frames?: Array<{ regen_state?: string | null }> } | undefined,
): boolean {
  return Boolean(storyboard?.frames?.some((f) => f.regen_state === "running"));
}

/** 可放弃重生、沿用旧画面：仅画面阶段失败且新视觉从未提交（visual_committed === false）。 */
export function canDismissRegen(frame: {
  regen_state?: string | null;
  regen_failed_stage?: string | null;
  visual_committed?: boolean | null;
}): boolean {
  return (
    frame.regen_state === "error" &&
    frame.regen_failed_stage === "visual" &&
    frame.visual_committed === false
  );
}

/** 重合成被帧重生挡住时的具体下一步（按阶段分流；无阻断返回 null）。 */
export function regenBlockReasonFor(frame: {
  index: number;
  regen_state?: string | null;
  regen_failed_stage?: string | null;
  visual_committed?: boolean | null;
}): string | null {
  const n = frame.index + 1;
  if (frame.regen_state === "running") {
    return `第 ${n} 镜正在重新生成，完成后再合成`;
  }
  if (frame.regen_state !== "error") return null;
  if (frame.regen_failed_stage === "visual") {
    return frame.visual_committed === false
      ? `第 ${n} 镜画面重生失败未解决：重试画面，或放弃重生、沿用旧画面后再合成`
      : `第 ${n} 镜画面重生失败未解决：请重试画面`;
  }
  if (
    frame.regen_failed_stage === "tts" ||
    frame.regen_failed_stage === "srt"
  ) {
    return `第 ${n} 镜配音失败未解决：请重配配音`;
  }
  return `第 ${n} 镜重新生成失败未解决：请重试`;
}

/** 错误块里的「下一步」提示（与 regenBlockReasonFor 同一套阶段规则，面向帧操作面板）：
 *  committed 未知（null/缺省）时既不冒「新画面已保存」也不提放弃。 */
export function regenFailureHint(frame: {
  regen_failed_stage?: string | null;
  visual_committed?: boolean | null;
}): string {
  if (frame.regen_failed_stage === "visual") {
    if (frame.visual_committed === false) {
      return "可重试画面；或放弃本次重生、沿用旧画面后再合成";
    }
    if (frame.visual_committed === true) return "新画面已保存，请重试画面";
    return "请重试画面";
  }
  if (
    frame.regen_failed_stage === "tts" ||
    frame.regen_failed_stage === "srt"
  ) {
    return "画面未受影响，请点「重生配音」重新配音";
  }
  return "请重新生成";
}

/**
 * 受理确认窗时长（2026-12-04 D3）：预览与重生共用同一个语义（都依赖 3s 轮询节奏与 isAcceptedAfterBaseline）——
 * POST 响应丢失后等这么久仍只回读到点击时的旧状态 → 判未受理，释放并提示。两页必须同步，勿分叉成两个常量。
 */
export const ACCEPT_CONFIRM_WINDOW_MS = 10_000;

/**
 * 受理闸门条目（2026-12-07 加固批 D2 / D3 / D7）。预览与重生共用同一套语义。
 * - `baselineAt`：点击时该帧的状态时间戳（服务端时钟）——闸门期内只接受「帧 running」或「严格晚于它的终态」；
 * - `deadline` / `deadlineFrom`：确认期限及其起算时刻（**本地时钟**），只在 POST 非 4xx 失败后才补——期限不自点击
 *   起算，否则「POST 在途超过 10 秒但服务端已受理」会被判未送达；
 * - `readDoneAt`：期限**到期后**由闸门显式发起的回读的成功完成时刻（本地时钟）。开窗那一刻的回读不计入——它的完成
 *   时刻紧挨起算点，计入则到期复核恒走 ⓐ、不再读新数据就判未送达。不能用 `dataUpdatedAt` 代替——
 *   点击乐观清空 / 编辑帧 / 批量兜底清错都会刷它；
 * - `nudgedAt`：最近一次由闸门主动触发回读的本地时刻（D7 ⓓ 的限频）。
 */
export type AcceptGate = {
  baselineAt: string | null | undefined;
  deadline?: number;
  deadlineFrom?: number;
  readDoneAt?: number;
  nudgedAt?: number;
};

/** 确认期限的硬上限（D7 ⓒ）：起算后这么久仍没有任何成功回读 → 判定（网络不可用兜底）。 */
export const ACCEPT_CONFIRM_MAX_WAIT_MS = 30_000;

/** 闸门主动触发回读的最小间隔（= 页面时钟的 5 秒节拍）。 */
export const ACCEPT_CONFIRM_READ_NUDGE_MS = 5_000;

/** 闸门此刻能看到的回读状态：`readDoneAt` = 到期后闸门发起的显式回读成功完成的时刻；`readInFlight` = 此刻是否有回读在途。 */
export type ConfirmReadState = { readDoneAt?: number; readInFlight: boolean };

export type ConfirmVerdict = "waiting" | "undelivered";

/**
 * 确认期限到期判定（D7）——只在 `now >= deadline` 时有意义：
 * - ⓐ 到期且到期后闸门发起的回读已成功完成 → 判定（判定用的就是那一次读到的数据）；
 * - ⓑ 到期、无成功回读、有回读在途 → 顺延（回读本身慢不等于数据没变，不对已受理并计费的结果误报「未送达」）；
 * - ⓒ 到期、无成功回读、无在途回读、距起算超 30 秒 → 判定（网络不可用兜底）；
 * - ⓓ 其余 → 等待，由调用方触发一次回读（见 `shouldNudgeConfirmRead`）。
 */
export function confirmDeadlineVerdict(
  gate: AcceptGate,
  now: number,
  read: ConfirmReadState,
): ConfirmVerdict {
  if (
    gate.deadline === undefined ||
    gate.deadlineFrom === undefined ||
    now < gate.deadline
  ) {
    return "waiting";
  }
  if (read.readDoneAt !== undefined && read.readDoneAt >= gate.deadlineFrom) {
    return "undelivered";
  }
  if (read.readInFlight) return "waiting";
  return now - gate.deadlineFrom > ACCEPT_CONFIRM_MAX_WAIT_MS
    ? "undelivered"
    : "waiting";
}

/**
 * D7 ⓓ：到期、无成功回读、无在途回读、未到硬上限 → 触发一次回读并等待。
 * 按时钟节拍限频：回读失败（网络不可用）时「触发 → 失败 → effect 重跑」会连成风暴。
 */
export function shouldNudgeConfirmRead(
  gate: AcceptGate,
  now: number,
  read: ConfirmReadState,
): boolean {
  if (
    gate.deadline === undefined ||
    gate.deadlineFrom === undefined ||
    now < gate.deadline
  ) {
    return false;
  }
  if (
    (read.readDoneAt !== undefined && read.readDoneAt >= gate.deadlineFrom) ||
    read.readInFlight
  ) {
    return false;
  }
  return (
    now - (gate.nudgedAt ?? gate.deadlineFrom) >= ACCEPT_CONFIRM_READ_NUDGE_MS
  );
}

/** 服务端 GET 侧把 >10min 的 running 折算为 error 的窗口（`fold_stale_running_states`）。 */
export const REGEN_SERVER_FOLD_MS = 600_000;

/** 202 受理后尚未从服务端看到 running 的跟踪条目是否仍「新鲜」：只在服务端折算窗口内保留，
 *  超时仍无状态视为本轮已被清空（放弃 / 取消 / worker 异常），作废以免下一轮终态误判。 */
export function isRegenRoundFresh(
  startedAt: string | null | undefined,
  now: number,
): boolean {
  const started = parseServerIso(startedAt);
  return !Number.isNaN(started) && now - started < REGEN_SERVER_FOLD_MS;
}
