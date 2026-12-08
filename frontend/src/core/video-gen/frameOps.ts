/**
 * 单帧操作（预览 / 重生）的轮次协议——帧身份计划（2026-12-08）§3。
 *
 * 一次点击 = 一个 op：客户端生成 op_id，经 Idempotency-Key 发送；服务端把它和轮次号写在帧上
 * （`<通道>_op_id` / `<通道>_round`）。「这一次的终态到了没有」只比帧上的 op_id，不再靠时间戳、
 * 点击基线、闸门、期限反推——判定的唯一实现是下面的 decideOpStep，页面只做投影与副作用。
 */
import { uuid } from "@/core/utils/uuid";

import type { RegenMode } from "./api";
import type { StoryboardFrameData } from "./types";

export type FrameOpChannel = "preview" | "regen";

/** POST preview / regenerate 的 202 响应（§3.3）。`started_at` 只留给旧前端，本模块不读。 */
export type FrameOpAccepted = {
  status: "started" | "already_running" | "replayed";
  op_id: string;
  round: number | null;
  started_at?: string | null;
  mode?: RegenMode;
};

/** 单帧操作的 mutation variables：路径 index（寻址与 toast 文案）+ 帧 id + 本次点击的 op id。 */
export type FrameOpVars = {
  frameIndex: number;
  frameId: string;
  opId: string;
};

/** 点击时调用。帧缺 id（composing 期打开的旧分镜）→ null，调用方提示且不发请求。 */
export function newFrameOpVars(frame: {
  index: number;
  id?: string | null;
}): FrameOpVars | null {
  if (!frame.id) return null;
  return { frameIndex: frame.index, frameId: frame.id, opId: uuid() };
}

/**
 * 页面上正在跟踪的一次操作。
 * `awaiting` = 仍在等这一轮的结论。两页的用法不同：分镜页（预览）超时即释放并删掉跟踪项，所以它的条目恒为 true；
 * 重生页超时只提示、继续跟到服务端终态，提示后把它置 false——此后的条目不再计时、不再判到期，只等终态。
 */
export type TrackedOp = {
  frameId: string;
  opId: string;
  round: number | null;
  since: number;
  awaiting: boolean;
};

/** 帧上某个通道的轮次投影。 */
export type FrameOpView = {
  opId: string | null;
  round: number | null;
  state: "running" | "done" | "error" | null;
};

export function frameOpView(
  frame: StoryboardFrameData,
  channel: FrameOpChannel,
): FrameOpView {
  return channel === "preview"
    ? {
        opId: frame.preview_op_id ?? null,
        round: frame.preview_round ?? null,
        state: frame.preview_state ?? null,
      }
    : {
        opId: frame.regen_op_id ?? null,
        round: frame.regen_round ?? null,
        state: frame.regen_state ?? null,
      };
}

/**
 * 可接回的 running 帧（D11）：帧在 running、带 op_id、本地没有跟踪它——刷新后丢的跟踪、
 * 或「重试全部失败但服务端其实已受理」的那一轮，靠它接回来。没有 op_id 的 running
 * （部署前旧后端遗留）不接回，由服务端 10 分钟折算收口。
 * 批量预览不会被逐帧接回：后端批量不写 running、在终态写入时才开轮（`frame_rounds.py`），
 * 批量期间的帧不带 running，走不到这里。
 */
export function adoptableRunning(
  frames: StoryboardFrameData[] | undefined,
  channel: FrameOpChannel,
  tracked: ReadonlySet<string>,
): StoryboardFrameData[] {
  return (frames ?? []).filter((f) => {
    if (!f.id || tracked.has(f.id)) return false;
    const view = frameOpView(f, channel);
    return view.state === "running" && view.opId !== null;
  });
}

/** 一次操作从起算时刻（点击 / 接回）到「放弃等待」的上限。 */
export const FRAME_OP_TIMEOUT_MS = 300_000;

export type OpStep =
  | { action: "wait" | "resolved" | "gone" | "superseded" | "timeout" }
  | { action: "adopt"; round: number | null };

/**
 * 每次回读后对一个跟踪项的判定（§3.5，按顺序取第一条命中）。
 * `view = null` = 数据已加载、但盘上没有这一帧；`ctx.loaded = false` = 数据未加载（占位响应 / 查询停用）。
 */
export function decideOpStep(
  op: TrackedOp,
  view: FrameOpView | null,
  ctx: { loaded: boolean; now: number },
): OpStep {
  const timedOut = ctx.now - op.since > FRAME_OP_TIMEOUT_MS;
  if (!ctx.loaded) {
    return op.awaiting && timedOut ? { action: "timeout" } : { action: "wait" };
  }
  if (view === null) return { action: "gone" };
  if (view.opId === op.opId) {
    if (view.state === "done" || view.state === "error") {
      return { action: "resolved" };
    }
    if (view.state === "running" && op.round === null) {
      return { action: "adopt", round: view.round };
    }
    // 帧上仍是本轮的 op、状态却被清空（放弃重生 / 上传 / 整文件写回）→ 这一轮已没有终态可等，静默收口。
    // 点击时的乐观清空不会落到这里：那一刻帧上记的还是上一轮的 op（≠ 本轮 opId），进不了这个分支。
    if (view.state === null) return { action: "gone" };
  }
  if (
    view.opId !== op.opId &&
    op.round !== null &&
    view.round !== null &&
    view.round > op.round
  ) {
    return { action: "superseded" };
  }
  if (op.awaiting && timedOut) return { action: "timeout" };
  return { action: "wait" };
}

/** 非 4xx 失败的自动重试间隔（D9）；下标与 TanStack `retry` / `retryDelay` 收到的 failureCount 一一对应。 */
export const FRAME_OP_RETRY_DELAYS_MS = [1000, 2000, 4000] as const;
