import { isPreviewTimedOut } from "./previewAll";
import {
  confirmDeadlineVerdict,
  isAcceptedAfterBaseline,
  isTerminalOfRound,
  shouldNudgeConfirmRead,
  type AcceptGate,
} from "./regenTrack";

/**
 * 结案判定（2026-12-07 round-settle）：分镜页（预览）与重生页（重生）的结案 effect 每拍对每个在途帧问的
 * 「这一帧此刻该做什么」只在这里回答一次。两页只负责把帧字段投影成输入、再按动作执行副作用（写 ref、弹 toast、
 * 触发回读）；页面之间的差异全部用输入表达，这里没有「这是哪一页」的分支。
 */

/** 一帧在本轮次上的归一视图——由页面从帧字段投影，两页字段名不同但形状相同。 */
export type RoundFrame = {
  /** preview_state / regen_state */
  state?: string | null;
  /** preview_state_at / regen_state_at */
  at?: string | null;
  /** 仅分镜页：`!!preview_error`（批量 / 存量留下的兜底终态）。重生页不传。 */
  legacyTerminal?: boolean;
};

export type RoundStepInput = {
  /** undefined 只在分镜页数据未加载时出现（帧消失 / 漂移由 `drifted` 表达）。 */
  frame: RoundFrame | undefined;
  /** 页面先用 `hasFrameDrifted` 算好传入（数据未加载时为 false）。 */
  drifted: boolean;
  /** 当前锚点（无 = 尚未有本轮服务端时间戳）。 */
  anchor: string | null | undefined;
  /** 受理闸门（点击即武装；202 带时间戳时解除）。 */
  gate: AcceptGate | undefined;
  /**
   * 本地起算时刻（必填）：两页缺值时的回退写法不同（分镜页回退到页面时钟、重生页回退到墙钟并回填 ref），
   * 回退留在页面，不进这里。
   */
  startedAt: number;
  /** 仍在等待中：分镜页恒真；重生页 = 还在 pending 里（本地已超时转换的帧为 false——不再计时、不再判到期）。 */
  awaiting: boolean;
  /** 此刻是否有回读在途。 */
  readInFlight: boolean;
  /** 页面时钟。 */
  now: number;
  /** 仅分镜页：`isLegacyBackendPreviewUpdate` 的结果；不传 = 没有这条腿。 */
  legacyUpdated?: boolean;
};

export type RoundAction =
  /** 帧消失 / 漂移 → 静默收口。 */
  | "drift"
  /** 5 分钟兜底（分镜页：释放并提示；重生页：转为 timedOut 跟踪并提示）。 */
  | "timeout"
  /** 确认期限到期判未送达。 */
  | "undelivered"
  /** 触发一次回读（限频已在这里判过；`gate.nudgedAt` 由页面写）。 */
  | "nudge"
  /** 按锚点结案。 */
  | "resolved"
  /** 旧后端已写回新图（仅分镜页）。 */
  | "legacy-update"
  /** 这一拍什么都不做。 */
  | "wait";

export type RoundDecision = {
  action: RoundAction;
  /** 本次判定受理了闸门 → 页面解除闸门、写锚点（重生页另记 committed 起点）。 */
  accepted?: true;
  /** 闸门因旧后端指纹腿解除 → 页面只解除闸门、不改锚点。 */
  gateReleased?: boolean;
};

/**
 * 单帧超时：两页共用 `PREVIEW_TIMEOUT_MS`（原重生页的 `REGEN_TIMEOUT_MS` 与它刻意对齐、同为 300 秒，本批合并成
 * 一个常量）。今后要让两页的超时不同，给 `RoundStepInput` 加输入，不要在页面里另写一份判定。
 */
function isTimedOut(input: RoundStepInput): boolean {
  return isPreviewTimedOut(input.startedAt, input.now);
}

/**
 * 这一帧此刻该做什么。顺序即行为，两页的既有 dom 用例按它钉着——改顺序前先读 `roundSettle.test.ts`：
 * 1. 漂移先于其余一切（闸门期内 / 确认窗内帧被删也立即收口，不白等 10 秒判「未送达」）；
 * 2. 闸门在位：只认 running 或严格晚于点击基线的终态（受理）；否则旧后端指纹腿可解除闸门；否则等待——
 *    已超时转换的帧不再计时，超时先于到期判定，到期按 ⓐ–ⓓ；
 * 3. 按锚点结案（受理后锚点已换成这次读到的时间戳，同一次调用继续往下判：闸门受理时已是终态则立刻结案）；
 * 4. 旧后端指纹腿结案（早于 5 分钟超时）；
 * 5. 仍在等待且已超 5 分钟 → 超时；
 * 6. 等待。
 */
export function decideRoundStep(input: RoundStepInput): RoundDecision {
  const { frame, gate } = input;
  if (input.drifted) return { action: "drift" };

  let anchor = input.anchor;
  let accepted: true | undefined;
  let gateReleased: boolean | undefined;
  if (gate) {
    if (isAcceptedAfterBaseline(frame, gate.baselineAt)) {
      accepted = true;
      anchor = frame?.at ?? null;
    } else if (input.legacyUpdated) {
      gateReleased = true;
    } else {
      // 闸门等待中
      if (!input.awaiting) return { action: "wait" };
      if (isTimedOut(input)) return { action: "timeout" };
      if (gate.deadline !== undefined) {
        const read = {
          readDoneAt: gate.readDoneAt,
          readInFlight: input.readInFlight,
        };
        if (confirmDeadlineVerdict(gate, input.now, read) === "undelivered") {
          return { action: "undelivered" };
        }
        if (shouldNudgeConfirmRead(gate, input.now, read)) {
          return { action: "nudge" };
        }
      }
      return { action: "wait" };
    }
  }

  const settled = (action: RoundAction): RoundDecision => {
    const decision: RoundDecision = { action };
    if (accepted) decision.accepted = true;
    if (gateReleased) decision.gateReleased = true;
    return decision;
  };
  // 终态 = done / error / preview_error 兜底腿；无锚点或帧无时间戳 → 任一终态即结案
  if (
    isTerminalOfRound(
      frame?.state === "done" ||
        frame?.state === "error" ||
        frame?.legacyTerminal === true,
      frame?.at,
      anchor,
    )
  ) {
    return settled("resolved");
  }
  if (input.legacyUpdated) return settled("legacy-update");
  if (input.awaiting && isTimedOut(input)) return settled("timeout");
  return settled("wait");
}
