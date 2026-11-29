import type { StoryboardData } from "./types";

/** 单帧重生超时兜底（与预览 PREVIEW_TIMEOUT_MS 对齐）：后台任务随进程重启蒸发时防永远转圈。 */
export const REGEN_TIMEOUT_MS = 300_000;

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
      (f.regen_state || f.regen_error || f.regen_failed_stage)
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
  if (frame?.regen_state !== "done" && frame?.regen_state !== "error") {
    return false;
  }
  if (!startedAt || !frame.regen_state_at) return true;
  const terminal = Date.parse(frame.regen_state_at);
  const started = Date.parse(startedAt);
  if (Number.isNaN(terminal) || Number.isNaN(started)) return true;
  return terminal >= started;
}

/** 分镜里是否有帧仍在重生 running（他标签页 / 刷新页面场景：本地 pending 为空也要轮询）。
 *  `exclude` = 本地已等待超时的帧下标——服务端仍 running 也不该再驱动轮询（300s 上限自停）。 */
export function hasRunningRegen(
  storyboard:
    | { frames?: Array<{ index?: number; regen_state?: string | null }> }
    | undefined,
  exclude?: ReadonlySet<number>,
): boolean {
  return Boolean(
    storyboard?.frames?.some(
      (f) =>
        f.regen_state === "running" &&
        !(exclude && f.index !== undefined && exclude.has(f.index)),
    ),
  );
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

export function isRegenTimedOut(startedAt: number, now: number): boolean {
  return now - startedAt > REGEN_TIMEOUT_MS;
}
