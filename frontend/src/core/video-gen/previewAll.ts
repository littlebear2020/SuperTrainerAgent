export type FrameLite = {
  index: number;
  visual_url?: string | null;
  preview_error?: string | null;
  preview_state?: string | null;
  /** 预览状态时间戳（服务端时钟，ISO UTC）；旧后端/批量留下的存量终态可能没有。 */
  preview_state_at?: string | null;
  local_visual_path?: string | null;
};

/**
 * 批量重试的旧错误快照（2026-12-04 Task 3 / OCR R3）：单帧的点击时错误文案 + 时间戳。
 * 页面据此在批量进行中持续兜底清错（只清「两条都未变」的旧错误；本轮新写的错误保留）。
 */
export type PreviewErrorSig = { error: string | null; at: string | null };
/** 帧 id → 旧错误快照。`usePreviewAll.onStarted` 传给页面（帧身份计划 PR4：以帧 id 为键——批量在途期间
 *  前面的帧被删，兜底清错仍跟到原来那一帧，不会串到挪过来的邻帧）。 */
export type PreviewErrorSnapshot = Map<string, PreviewErrorSig>;

/**
 * 用户上传/替换的画面（visuals/frame_ 前缀，与后端 frame_has_user_visual 同判据）。
 *
 * 2026-07-29：上传帧的 visual_url 被显式置 None，恰好命中下面三个计数器原本的
 * `!f.visual_url` 条件。后端加守卫后这些帧不再进入批量预览，前端若不同步排除：
 * 计数显示「N 帧待预览」却永远点不动，且 unresolvedPreviewCount 永不归零
 * → 批量永不结案、5 分钟后误报超时。
 *
 * 用前缀而非「有 local_visual_path」——gateway 本地化的 AI 图是 visuals/img_NNNN，
 * 不能被误判成用户素材（否则重新预览对它们永久失效）。
 */
function isUserVisual(f: FrameLite): boolean {
  return (
    !!f.local_visual_path &&
    !f.visual_url &&
    f.local_visual_path.startsWith("visuals/frame_")
  );
}

/**
 * M1-2: 返回尚无 visual_url 的帧 index 列表（供"一键生成全部预览"按钮计数 +
 * 后端 /preview-all 由后端自行筛选 pending，前端只用于 UI 计数）。
 * 有 preview_error 的帧仍计入（点击批量=重试）；用户上传帧排除（见 isUserVisual）。
 */
export function pendingPreviewFrames(frames: FrameLite[]): number[] {
  return frames
    .filter((f) => !f.visual_url && !isUserVisual(f))
    .map((f) => f.index);
}

/**
 * 上次预览失败（有 preview_error 且无图）的帧数——批量按钮附文「失败 N 帧，点击重试」。
 * 有 visual_url 的帧即使曾有 error 也不算失败（图已在，无需重试）。
 * 上传帧同样不算：上传不清 preview_error（后端 upload_frame_visual 只写
 * local_visual_path/visual_type/visual_url），若仍计入，按钮会说「失败 1 帧，点击重试」
 * 而该帧已被批量排除 → 点了没反应的死胡同。
 */
export function failedPreviewCount(frames: FrameLite[]): number {
  return frames.filter(
    (f) => !f.visual_url && f.preview_error && !isUserVisual(f),
  ).length;
}

/**
 * 真正「未结案」的帧数（无 visual_url 且无 preview_error）——批量预览结案判定。
 * 与单帧预览的结案同语义（成功有图 OR 失败有 error 均算结案；单帧的判定在 frameOps 的 decideOpStep）。
 * 批量结案若用 pendingPreviewCount===0（!visual_url），失败帧会被永远计入
 * pending → 批量永不结案、5 分钟后误报超时（2026-07-28 评审修复）。
 */
export function unresolvedPreviewCount(frames: FrameLite[]): number {
  return frames.filter(
    (f) => !f.visual_url && !f.preview_error && !isUserVisual(f),
  ).length;
}

/** 后台预览超时兜底（进程重启等 preview_error 永远写不上的极端情况）。 */
export const PREVIEW_TIMEOUT_MS = 300_000;

export function isPreviewTimedOut(
  startedAt: number,
  now: number,
  timeoutMs: number = PREVIEW_TIMEOUT_MS,
): boolean {
  return now - startedAt > timeoutMs;
}

/**
 * 重试预览时乐观清除缓存中该帧的旧 preview_error（不可变更新）。
 *
 * 不修这个的话：后端只在生成成功后才 pop 旧 preview_error，重试进行中途旧值仍挂在帧上，
 * 帧条会一直显示上一次的错误；track 时同步清掉，新结果随轮询到达再显示。
 * 只为显示：结案判定看帧上的 preview_op_id（frameOps 的 decideOpStep）。
 */
export function clearFramePreviewError<T extends { frames?: FrameLite[] }>(
  data: T | undefined,
  index: number,
): T | undefined {
  if (!data?.frames) return data;
  return {
    ...data,
    frames: data.frames.map((f) =>
      f.index === index ? { ...f, preview_error: null } : f,
    ),
  };
}

/**
 * 重新生成预览时乐观清除缓存中该帧的旧 preview_state（不可变更新，2026-09-07）。
 *
 * 与 clearFramePreviewError 成对（track 双清）：上次尝试留下的 done/error 不清的话，
 * 帧条会一直显示上一次的终态；清掉后由后端 running→终态驱动正常显示。
 * 只为显示：结案判定看帧上的 preview_op_id（frameOps 的 decideOpStep）。
 */
export function clearFramePreviewState<T extends { frames?: FrameLite[] }>(
  data: T | undefined,
  index: number,
): T | undefined {
  if (!data?.frames) return data;
  return {
    ...data,
    frames: data.frames.map((f) =>
      f.index === index ? { ...f, preview_state: null } : f,
    ),
  };
}
