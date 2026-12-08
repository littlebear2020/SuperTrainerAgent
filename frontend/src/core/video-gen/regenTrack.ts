import type { StoryboardData } from "./types";

/**
 * 点击重生的瞬间乐观清掉缓存中该帧旧 regen_state/regen_error——否则旧错误会一直显示到
 * 回读拿到新状态；清掉后新结果随轮询到达再正常结案（与 clearFramePreviewError 同一理由，b30b026f4）。
 * 只为显示：结案判定看帧上的 op_id（frameOps 的 decideOpStep），帧上记的还是上一轮的 op。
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
