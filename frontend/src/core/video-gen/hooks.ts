/**
 * Video generation React Query hooks.
 *
 * 离线语义（2026-12-10 评审复核 L-3）：本文件**每个** mutation 都是 `networkMode: "always"`——
 * 离线当场发、失败走各 hook 的 onError 提示、恢复联网不补发。默认 `"online"` 会让写操作离线静默暂停、
 * 恢复联网后自动补发：非幂等的增删帧会在用户毫无预期时执行，乐观更新看起来像已保存。
 * 新增 mutation 照写这一行；`tests/unit/core/video-gen/mutation-network-mode.test.ts` 会拦住遗漏。
 */

import {
  type QueryClient,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { createElement, useCallback, useEffect, useState } from "react";
import { toast } from "sonner";

import { fetch } from "@/core/api/fetcher";
import { formatFastApiErrorDetail } from "@/core/api/read-fastapi-error";
import { getBackendBaseURL } from "@/core/config";

import {
  updateFrameLayout,
  createCourseProject,
  deleteVideoTask,
  deleteCourseProject,
  extractScript,
  fetchDefaultVoice,
  generateDraftAudio,
  getCourseProject,
  getCostEstimate,
  getStoryboard,
  getSubtitle,
  getVideoTask,
  listBGM,
  listProviders,
  listCourseProjects,
  listVideoTasks,
  listVideoVoices,
  previewFrame,
  previewAll,
  addFrame,
  deleteFrame,
  regenerateFrame,
  regenerateFramePrompt,
  dismissFrameRegen,
  isFrameGoneError,
  type RegenMode,
  regenerateAllAudio,
  recomposeTask,
  reRenderTask,
  VideoApiError,
  renderFromDraft,
  updateStory,
  reorderFrames,
  submitVideo,
  deleteStyleAnchorImage,
  generateStyleAnchorImage,
  setStyleAnchorImage,
  clearStyleAnchorCandidate,
  updateCourseProject,
  updateFrameVisualSource,
  bulkDisableGraphic,
  updateStoryboardConfig,
  updateStoryboardFrame,
  updateSubtitle,
  uploadBGM,
  uploadFrameVisual,
} from "./api";
import {
  FRAME_OP_RETRY_DELAYS_MS,
  type FrameOpAccepted,
  type FrameOpVars,
  newFrameOpVars,
} from "./frameOps";
import {
  clearFramePreviewError,
  pendingPreviewFrames,
  type PreviewErrorSnapshot,
} from "./previewAll";
import { clearFrameRegenState, hasRunningRegen } from "./regenTrack";
import { MAX_SSE_RETRIES, nextBackoffMs } from "./sse-backoff";
import type {
  CourseProjectInput,
  CreateVideoRequest,
  PreviewFrame,
  StoryboardData,
  VideoTaskBrief,
} from "./types";

// ── Query keys ───────────────────────────────────────────────────────────

const VIDEO_KEY = "videoTasks";
const COST_ESTIMATE_KEY = "videoCostEstimate";

// ── Stall detection ──────────────────────────────────────────────────────

/** E8: pending/running/composing 超过此时长无更新 → 提示"处理时间过长"。 */
const STALL_THRESHOLD_MS = 5 * 60_000;

// T-C2（R14）：qc_repair 纳入停滞检测（watcher 重生卡死超阈值同样须提示）
const STALLABLE_STATUSES = new Set([
  "pending",
  "running",
  "composing",
  "qc_repair",
]);

/**
 * E8: 判断任务是否"卡死"（pending/running/composing 长时间无更新）。
 *
 * 优先用 updated_at（最接近"上次进展"时刻，最准）；缺失时用 created_at 粗代理
 * （注意：created_at 是提交时间，排队久的任务会过度报警，仅作兜底）。返回降级提示文案，
 * 未超阈值或已终态返回 null。纯函数（now 可注入）便于测试。**不停轮询**，仅加 UI 提示。
 */
export function getStallWarning(
  task: Pick<VideoTaskBrief, "status" | "updated_at" | "created_at">,
  now: number = Date.now(),
): string | null {
  if (!STALLABLE_STATUSES.has(task.status)) return null;
  const ts = task.updated_at ?? task.created_at;
  if (!ts) return null;
  const elapsed = now - new Date(ts).getTime();
  if (elapsed <= STALL_THRESHOLD_MS) return null;
  const mins = Math.round(elapsed / 60_000);
  return `处理时间过长（已 ${mins} 分钟无进展），可能异常。可重试或联系管理员。`;
}

// ── List tasks ───────────────────────────────────────────────────────────

export function useVideoTasks(options?: { enabled?: boolean }) {
  return useQuery({
    queryKey: [VIDEO_KEY],
    queryFn: listVideoTasks,
    enabled: options?.enabled ?? true,
    refetchInterval: (query) => {
      const tasks = query.state.data;
      if (!tasks) return false;
      // Only poll when there are actively processing tasks.
      // "draft" is excluded — it's a persistent state and polling it
      // would cause an unbounded QPS explosion as users accumulate drafts.
      const hasActive = tasks.some(
        (t) =>
          t.status === "running" ||
          t.status === "pending" ||
          t.status === "composing" || // E16: composing 时列表须继续轮询（recompose 完成自动刷新）
          t.status === "qc_repair", // T-C2（R14）：质检修复态继续轮询（重生→ready 跳变）
      );
      return hasActive ? 5000 : false;
    },
  });
}

// ── Single task (with polling) ───────────────────────────────────────────

/**
 * useVideoTask 轮询决策（纯函数，便于单测）。
 * ready/failed 停轮询——除非 pollWhile() 为真（recompose 宽限期：派发后 status
 * 要等拿到渲染信号量才翻 composing，停轮询会错过 composing→ready 跳变，
 * 视频不刷新、dirty 徽标不清——M8）。
 * cancelled 是无条件终态：没有 recompose 宽限语义，pollWhile 为真也不继续轮询
 * （否则取消后的任务详情页每 2s 永久轮询——E4）。
 */
export function videoTaskRefetchInterval(
  status: string | undefined,
  pollWhile?: () => boolean,
): number | false {
  if (status === "cancelled") return false;
  if (status === "ready" || status === "failed") {
    return pollWhile?.() ? 2000 : false;
  }
  return 2000;
}

export function useVideoTask(
  taskId: string | undefined,
  options?: { enabled?: boolean; pollWhile?: () => boolean },
) {
  return useQuery({
    queryKey: [VIDEO_KEY, taskId],
    queryFn: () => getVideoTask(taskId!),
    // B1：默认 true（detail.tsx / confirm-card.tsx 既有调用不变）；
    // 分镜页传 { enabled: !storyboardLoaded } 在 storyboard 加载后立即停，
    // 否则 draft 持久态会每 2s 永久轮询（同 useVideoTasks 的 QPS 坑）。
    enabled: !!taskId && (options?.enabled ?? true),
    refetchInterval: (query) =>
      videoTaskRefetchInterval(query.state.data?.status, options?.pollWhile),
  });
}

/**
 * 2026-10-20 Task 7：确认渲染弹窗专用费用预估——只在弹窗打开时请求，
 * 失败静默降级（不阻塞确认渲染）；staleTime 0，每次弹窗打开都重新请求。
 */
export function useCostEstimate(
  taskId: string | undefined,
  options?: { enabled?: boolean },
) {
  return useQuery({
    queryKey: [COST_ESTIMATE_KEY, taskId],
    queryFn: () => getCostEstimate(taskId!),
    enabled: !!taskId && (options?.enabled ?? true),
    // 弹窗打开即 refetch（分镜编辑/花费变化后不能展示 60s 旧值）。
    staleTime: 0,
    retry: false,
  });
}

// ── Submit tasks ─────────────────────────────────────────────────────────

export function useSubmitVideo() {
  const qc = useQueryClient();
  return useMutation({
    // M8/N5：离线也照常发，失败按既有重试/提示；默认 networkMode: "online" 会让 mutation
    // 离线暂停、恢复联网后自动补发——用户点完关 Wi-Fi 再打开会在毫无提示的情况下突然开轮。
    networkMode: "always",
    mutationFn: (req: CreateVideoRequest) => submitVideo(req),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [VIDEO_KEY] });
    },
    // FP1-3: 创建主流程失败必发声（修前 403/422/500/网络错误全静默，
    // 用户无法区分没点上/参数错/服务器挂）。
    onError: (err) => {
      toast.error(
        err instanceof Error ? err.message : "创建视频任务失败，请重试",
      );
    },
  });
}

// ── Delete task ──────────────────────────────────────────────────────────

export function useDeleteVideoTask() {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: (id: string) => deleteVideoTask(id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [VIDEO_KEY] });
    },
    onError: (err) => {
      // 修前删除失败完全无提示：任务还在列表里，用户以为没点上又点一次。
      toast.error(
        `删除失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
  });
}

// ── Voices ───────────────────────────────────────────────────────────────

const VOICE_KEY = "videoVoices";

export function useVideoVoices(lang?: string) {
  return useQuery({
    queryKey: [VOICE_KEY, lang],
    queryFn: () => listVideoVoices(lang),
    staleTime: 1000 * 60 * 30, // 30 min — voices rarely change
  });
}

/** 后端解析的字节默认音色与成品一致；接口失败时调用方使用目录内静态默认值。 */
export function useDefaultVoice(lang: string, taskType?: string) {
  return useQuery({
    // Plan B（2026-10-19）：query key 含 taskType——vimax 与缺省默认不共用缓存
    queryKey: ["video-gen-default-voice", lang, taskType ?? null],
    queryFn: () => fetchDefaultVoice(lang, taskType),
    staleTime: 5 * 60 * 1000,
  });
}

// ── Storyboard ───────────────────────────────────────────────────────

const STORYBOARD_KEY = "videoStoryboard";

export { STORYBOARD_KEY, VIDEO_KEY };

/**
 * E1 占位响应判别：草稿生成期后端返 200 {status:"generating"}（storyboard.json
 * 尚未落盘，语义「正在生成≠不存在」）。真实 storyboard 的 status 由后端注入
 * task.status（draft/ready/composing/...），永不为 "generating"，不会误伤。
 */
export function isStoryboardGenerating(d: StoryboardData | undefined): boolean {
  return !!d && (d as { status?: string }).status === "generating";
}

/**
 * E1: 占位响应在组件层归一化为 undefined——消费方的 storyboard && 守卫恢复
 * 设计语义（修前裸 {status:"generating"} 入缓存，detail 页读 .frames.length 崩）。
 * select 只作用于渲染层；query.state.data 保持原始响应，下方 2s 轮询不受影响。
 */
const storyboardSelect = (d: StoryboardData): StoryboardData | undefined =>
  isStoryboardGenerating(d) ? undefined : d;

export function useStoryboard(taskId: string | undefined) {
  return useQuery({
    queryKey: [STORYBOARD_KEY, taskId],
    queryFn: () => getStoryboard(taskId!),
    enabled: !!taskId,
    // M3-3a: composing 期后端已改 200 返回磁盘 storyboard（不再 409）；此项为兜底，
    // 防止 confirm-card 挂载时对偶发 409 走 RQ 默认 3 重试→4× 突发。
    retry: false,
    select: storyboardSelect,
  });
}

/**
 * 决定分镜轮询间隔（纯函数，便于单测）。
 *
 * 边界 B2：taskFailed 时返回 false——task 已死，storyboard 永不落盘，不能无限轮询 404。
 * - storyboard.json 未落盘（getStoryboard 抛 404 → query.error）、未失败 → 每 2s 轮询
 *   （T1 创建后 10-30s 生成窗口，即使 pollAudioReady=false）。
 * - audio_ready → 停止（data 比触发信号新，就绪即停）。
 * - pollAudioReady（再生成中）→ 每 3s——**必须先于 audio_error 早退**（2026-10-07
 *   B3 复审 F2③）：重试/帧卡 action 触发再生成时，data 仍挂上一轮 audio_error
 *   （后端 run 结束才覆写 payload），修前 error 早退把轮询判停、生成完成后 UI 无感知。
 * - audio_error（非再生成态）→ 停止。
 * - 否则（数据已加载、非 audio 轮询）→ 停止。
 */
export function storyboardRefetchInterval(
  query: { state: { data: StoryboardData | undefined; error: Error | null } },
  pollAudioReady: boolean,
  taskFailed: boolean,
  hasPendingPreview = false,
): number | false {
  // B2：失败任务不轮询 storyboard（404 永不落盘）；2026-11-30 PR3：failed 也显示分镜条，
  // 有在途重生（本地 pending 或分镜里帧仍 running——他标签页/刷新页面）时仍要跟到终态
  if (taskFailed) {
    // 分镜拉不到（404 未落盘 / 409 渲染中）：有在途重生（本地 pending 或缓存里仍有帧 running——
    // 后台 refetch 失败时保留上次成功数据）才退避 10s 继续，否则按 B2 停轮询
    if (query.state.error)
      return hasPendingPreview || hasRunningRegen(query.state.data)
        ? 10000
        : false;
    return hasPendingPreview || hasRunningRegen(query.state.data)
      ? 3000
      : false;
  }
  const d = query.state.data;
  if (d?.audio_ready) return hasPendingPreview ? 3000 : false;
  if (pollAudioReady) return 3000; // F2③：先于 error 早退（见上）
  if (d?.audio_error) return hasPendingPreview ? 3000 : false;
  // E1: 草稿生成期后端返 200 {status:generating}（非 404）→ 继续每 2s 轮询至落盘。
  // 读的是 query.state.data（select 归一化前的原始响应），占位信号仍在。
  if (isStoryboardGenerating(d)) return 2000;
  // E1: 409=渲染期（storyboard 中变更不可读）/其它错误 → 退避 10s，不 2s 刷屏
  if (query.state.error) return 10000;
  if (pollAudioReady) return 3000;
  // 预览异步化（2026-07-21）：有在途预览时 3s 轮询取 visual_url/preview_error
  if (hasPendingPreview) return 3000;
  return false;
}

/**
 * Storyboard query with optional audio-ready polling.
 *
 * When `pollAudioReady` is true and the current data shows `audio_ready`
 * is still false, this query will refetch every 3 seconds until the
 * backend reports audio generation complete. Draft-generating period returns
 * 200 {status:generating} (not 404) — polled every 2s until storyboard.json
 * lands. 409 (rendering) backs off to 10s (no 2s spam).
 *
 * The {status:generating} placeholder is normalized to `undefined` at the
 * component layer via `select` (raw cache keeps it for the 2s branch above),
 * so consumers' `storyboard &&` guards behave as designed.
 */
export function useStoryboardWithAudioPolling(
  taskId: string | undefined,
  pollAudioReady: boolean,
  taskFailed = false, // B2：分镜页传入；detail.tsx 既有调用用默认值不受影响
  // 预览异步化：有在途预览时保持 3s 轮询。2026-11-29 PR3：可传 thunk——调用方需要读 ref 时
  // 在 refetchInterval 回调里惰性求值，而不是在 render 期间读 ref（react-hooks/refs）
  hasPendingPreview: boolean | (() => boolean) = false,
) {
  const pendingNow = () =>
    typeof hasPendingPreview === "function"
      ? hasPendingPreview()
      : hasPendingPreview;
  return useQuery({
    queryKey: [STORYBOARD_KEY, taskId],
    queryFn: () => getStoryboard(taskId!),
    enabled: !!taskId,
    // 404 是暂态（生成中），不要烧 react-query 重试；交给 refetchInterval 轮询。
    retry: false,
    select: storyboardSelect,
    refetchInterval: (query) =>
      storyboardRefetchInterval(
        query,
        pollAudioReady,
        taskFailed,
        pendingNow(),
      ),
  });
}

export function useUpdateStoryboardFrame(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: ({
      frameIndex,
      updates,
      frameId,
    }: {
      frameIndex: number;
      updates: {
        narration?: string;
        image_prompt?: string;
        search_term?: string;
        layout_content?: Record<string, unknown> | null;
        visual_source?: string | null;
      };
      /** 帧稳定身份（帧身份计划 D3）：调用点传 frame.id，请求经 X-Frame-Id 定位。 */
      frameId?: string | null;
    }) => updateStoryboardFrame(taskId, frameIndex, updates, frameId),
    onMutate: async ({ frameIndex, updates }) => {
      await qc.cancelQueries({ queryKey: [STORYBOARD_KEY, taskId] });
      const prev = qc.getQueryData<StoryboardData>([STORYBOARD_KEY, taskId]);
      if (prev) {
        qc.setQueryData<StoryboardData>([STORYBOARD_KEY, taskId], {
          ...prev,
          frames: prev.frames.map((f) =>
            f.index === frameIndex ? { ...f, ...updates } : f,
          ),
        });
      }
      return { prev };
    },
    onError: (err, _vars, ctx) => {
      if (ctx?.prev) {
        qc.setQueryData([STORYBOARD_KEY, taskId], ctx.prev);
      }
      // M8: 此前静默回滚——用户文本被悄悄还原无任何提示。
      toast.error(
        `保存失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
    },
  });
}

export function useRenderFromDraft(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    // M8/N5：离线也照常发，失败按既有重试/提示；默认 networkMode: "online" 会让 mutation
    // 离线暂停、恢复联网后自动补发——用户点完关 Wi-Fi 再打开会在毫无提示的情况下突然开轮。
    networkMode: "always",
    mutationFn: (params?: {
      frameEdits?: Record<string, Record<string, string>>;
      quality?: "draft" | "standard" | "high" | "preview";
    }) => renderFromDraft(taskId, params?.frameEdits, params?.quality),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [VIDEO_KEY] });
      void qc.invalidateQueries({ queryKey: [VIDEO_KEY, taskId] });
    },
    // 乐观跳转后（分镜页 onMutate 即跳详情页）失败仍可见
    onError: (err) => {
      toast.error(
        `渲染启动失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
  });
}

export function useUpdateStory(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: (story: string) => updateStory(taskId, story),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [VIDEO_KEY, taskId] });
    },
    onError: (err) => {
      // 故事确认卡只显示 isPending，失败后按钮恢复常态，编辑内容看起来已保存。
      toast.error(
        `故事保存失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
  });
}

/**
 * 「父组件可能已不再跟踪该帧」的回调（2026-12-07 加固批）：返回 `false` = 已不再跟踪 → hook 跳过该次 toast；
 * 返回其余值或不返回 = 仍在跟踪。
 * 这类回调往下透传时（面板 → hook）必须原样交给 hook，不要包箭头：包装靠「隐式返回」带值，改成块体会静默丢掉
 * 返回值，而本类型收 `void`，tsc 不会报（PR #97 对照变异实测）。所以往下透传的中间层按它的父组件二选一：
 * 父组件依赖这个返回值（详情页 → FrameOpsPanel / RemotionCourseFrameOps）就把 props 收紧成 `=> boolean`，由 tsc 把关；
 * 父组件两种形态都有（详情页与课程分镜页共用 → RemotionCourseAssetArea）用本类型，如实说明「可以返回 false」，
 * 透传本身由 dom 用例守（video-gen-frame-ops-panel-contract.dom.test.tsx）。
 */
export type TrackedCallback<Args extends unknown[]> = (
  ...args: Args
) => void | boolean;

/** 单帧重生的 mutation variables：帧身份（路径 index + 帧 id + 本次点击的 op id）+ 模式。 */
export type RegenVars = FrameOpVars & { mode: RegenMode };

/** 分镜正在补帧 id（composing 期打开了旧分镜）时，点单帧操作按钮的提示。 */
const FRAME_UPDATING_TEXT = "分镜正在更新，请稍后再试";

/**
 * 单帧重生的点击入口：生成这次操作的 variables（帧 id + 新 op id）。帧缺 id → 提示并重新拉取分镜、返回 null，
 * 调用方不发请求。三个点击点（AI 管线面板的「重生画面」/「重生配音」、课程形态的素材区与操作排）共用。
 */
export function useRegenVars(taskId: string) {
  const qc = useQueryClient();
  return useCallback(
    (
      frame: { index: number; id?: string | null },
      mode: RegenMode,
    ): RegenVars | null => {
      const vars = newFrameOpVars(frame);
      if (!vars) {
        toast.error(FRAME_UPDATING_TEXT);
        void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
      }
      return vars && { ...vars, mode };
    },
    [qc, taskId],
  );
}

export function useRegenerateFrame(
  taskId: string,
  opts?: {
    /** POST 发出之前（点击即跟踪）：父组件登记本次 op、转圈、乐观清掉旧状态。 */
    onMutate?: (vars: RegenVars) => void;
    /** 同步校验错误（400/404/409/422）：立即释放——不会有 storyboard 变化到来。
     *  三个回调（onSyncError / onAccepted / onUnconfirmed）都可返回 `false` 表示「父组件已不再跟踪该帧」
     *  （如帧在 POST 在途期间被删、或已被更新的一轮取代）→ hook 跳过该次 toast，invalidate 照常。 */
    onSyncError?: TrackedCallback<[vars: RegenVars]>;
    /** 202 受理回调：accepted.op_id / round 是要盯的那一轮（already_running 时是他人在途的 op，D8），父组件改盯它。
     *  返回 `false` = 父组件已不再跟踪 → hook 跳过「已受理」提示。 */
    onAccepted?: TrackedCallback<[vars: RegenVars, accepted: FrameOpAccepted]>;
    /** 非 4xx 失败且自动重试（D9）全部用尽。服务端可能已受理、也可能没有——「是否已受理」由服务端按
     *  Idempotency-Key 去重回答，前端不再猜（原先的受理确认窗随机制删除）：父组件在这里释放；
     *  服务端其实已受理时，下一次回读看到该帧 running 会按 D11 接回。返回 false = 已不再跟踪 → 跳过提示。 */
    onUnconfirmed?: TrackedCallback<[vars: RegenVars]>;
  },
) {
  const qc = useQueryClient();
  return useMutation({
    // M8/N5：离线也照常发，失败按既有重试/提示；默认 networkMode: "online" 会让 mutation
    // 离线暂停、恢复联网后自动补发——用户点完关 Wi-Fi 再打开会在毫无提示的情况下突然开轮。
    networkMode: "always",
    mutationFn: (vars: RegenVars) => regenerateFrame(taskId, vars),
    // D9：与 usePreviewFrame 同一条重试规则——非 4xx 失败用同一个 Idempotency-Key 重发（服务端命中 replayed：
    // 不开新轮、不重复派发）。TanStack 的 retry 收到的 failureCount 从 0 起、在递增之前判定
    // （query-core 5.90.20 `retryer.js:87-93`）→ `n < 3` = 首次 + 3 次重试；间隔 1s / 2s / 4s。
    retry: (failureCount, err) =>
      !isSyncReject(err) && failureCount < FRAME_OP_RETRY_DELAYS_MS.length,
    retryDelay: (failureCount) =>
      FRAME_OP_RETRY_DELAYS_MS[failureCount] ?? FRAME_OP_RETRY_DELAYS_MS[2],
    onMutate: (vars) => opts?.onMutate?.(vars),
    onSuccess: (accepted, vars) => {
      // 202 只是受理：成功 / 失败只由本轮 done / error 触发。这里做轻量失效触发第一次轮询，不标 dirty。
      // already_running 加入的是他人（或批量配音）在途的那一轮——提示与「自己发起的」区分开。
      if (opts?.onAccepted?.(vars, accepted) !== false) {
        if (accepted.status === "already_running") {
          toast.info(`第 ${vars.frameIndex + 1} 帧正在重新生成，等待完成`);
        } else {
          // replayed 是本 key 的那一轮，提示与 started 相同；模式以服务端给的为准
          toast.info(REGEN_ACCEPTED_TEXT[accepted.mode ?? vars.mode]);
        }
      }
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
    },
    // onError 只在重试用尽之后到达一次：同步 4xx 不重试；非 4xx 重试 3 次仍失败才到这里。
    onError: (err, vars) => {
      if (isSyncReject(err)) {
        if (opts?.onSyncError?.(vars) !== false) {
          toast.error(
            `重新生成失败：${err instanceof Error ? err.message : "未知错误"}`,
          );
        }
      } else if (opts?.onUnconfirmed) {
        if (opts.onUnconfirmed(vars) !== false) {
          toast.error("网络异常，未能确认是否已提交");
        }
      } else {
        // 未接 onUnconfirmed 的调用方：维持旧行为（立即释放）
        opts?.onSyncError?.(vars);
        toast.error(
          `重新生成失败：${err instanceof Error ? err.message : "未知错误"}`,
        );
      }
      // 回读服务端真值：同步错误时恢复被乐观清掉的状态（onMutate 清过 regen_state / regen_error）；
      // 非 4xx 时服务端若已受理，回读看到 running 即接回（D11）
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
    },
  });
}

export function useUpdateStoryboardConfig(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: (patch: {
      // F4（2026-09-28）：三分态——未动=键不发；「默认/跟随项目」=显式 null；选定=值
      voice_id?: string | null;
      tts_speed?: number;
      bgm_volume?: number;
      subtitle_style?: string;
    }) => updateStoryboardConfig(taskId, patch),
    onSuccess: (data) => {
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
      void qc.invalidateQueries({ queryKey: [VIDEO_KEY, taskId] });
      // 2026-11-29 PR3：样式已保存但 ASS 派生失败——分开描述，不冒纯成功
      if (data?.ass_warning) toast.warning(data.ass_warning);
    },
    onError: (err) => {
      // 显式 toast——写 mutation 缺 onError 会吞错（记忆 csrf_cookie_only_on_auth_post）
      toast.error(
        `音频设置保存失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
  });
}

// B4（2026-09-28 edits 修复批）：批量重生全部配音
export function useRegenerateAllAudio(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    // M8/N5：离线也照常发，失败按既有重试/提示；默认 networkMode: "online" 会让 mutation
    // 离线暂停、恢复联网后自动补发——用户点完关 Wi-Fi 再打开会在毫无提示的情况下突然开轮。
    networkMode: "always",
    mutationFn: () => regenerateAllAudio(taskId),
    onSuccess: () => {
      // 帧级 regen_state running 起步——立即失效让调用方轮询看到
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
      void qc.invalidateQueries({ queryKey: [VIDEO_KEY, taskId] });
    },
    onError: (err) => {
      toast.error(
        `批量重生配音失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
  });
}

// ── Subtitle editing（2026-07-27 T15） ─────────────────────────────────────

const SUBTITLE_KEY = "videoSubtitle";

export function useSubtitle(taskId: string, enabled: boolean) {
  return useQuery({
    queryKey: [SUBTITLE_KEY, taskId],
    queryFn: () => getSubtitle(taskId),
    enabled,
  });
}

export function useUpdateSubtitle(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: (cues: Array<{ start: string; end: string; text: string }>) =>
      updateSubtitle(taskId, cues),
    onSuccess: (data) => {
      void qc.invalidateQueries({ queryKey: [SUBTITLE_KEY, taskId] });
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
      // 2026-07-29：该任务原设「无字幕」，手改字幕已自动恢复字幕显示
      // （修前 subtitle_style="none" 让 worker 永不烧录，改了也白改）
      // 2026-11-29 PR3：SRT 已保存与 ASS 待重试分开描述——ass_warning 不冒纯成功
      if (data?.ass_warning) {
        toast.warning(data.ass_warning);
      } else if (data?.subtitle_style_restored) {
        toast.success(
          "字幕已保存，并已自动恢复字幕显示（该任务原设为「无字幕」），点「重新合成」烧入新字幕",
        );
      } else {
        toast.success("字幕已保存，点「重新合成」烧入新字幕");
      }
    },
    onError: (err) => {
      toast.error(
        `字幕保存失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
  });
}

const REGEN_ACCEPTED_TEXT = {
  all: "已受理，正在重新生成画面与配音",
  visual_only: "已受理，正在重新生成画面",
  audio_only: "已受理，正在重新生成配音",
} as const;

// 2026-11-29 PR3：放弃本次重生、沿用旧画面（仅画面阶段失败且新视觉未提交的帧）
export function useDismissFrameRegen(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: ({
      frameIndex,
      frameId,
    }: {
      frameIndex: number;
      /** 帧稳定身份（帧身份计划 D3）：调用点传 frame.id，请求经 X-Frame-Id 定位。 */
      frameId?: string | null;
    }) => dismissFrameRegen(taskId, frameIndex, frameId),
    onSuccess: (_data, { frameIndex }) => {
      // 清缓存里该帧的 regen 字段（与后端动作一致），帧条继续显示旧镜，不弹「画面已更新」
      qc.setQueryData<StoryboardData>([STORYBOARD_KEY, taskId], (old) =>
        clearFrameRegenState(old, frameIndex),
      );
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
      void qc.invalidateQueries({ queryKey: [VIDEO_KEY, taskId] });
      toast.success(`已放弃第 ${frameIndex + 1} 帧本次重生，沿用旧画面`);
    },
    onError: (err) => {
      invalidateOnFrameGone(qc, taskId, err);
      toast.error(
        `放弃重生失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
  });
}

/** 同步校验错误（4xx）：服务端明确拒绝、没有启动——不重试、调用方立即释放。 */
function isSyncReject(err: unknown): boolean {
  return err instanceof VideoApiError && err.status >= 400 && err.status < 500;
}

export function usePreviewFrame(
  taskId: string,
  opts?: {
    /** POST 发出之前（点击即跟踪）：父组件登记本次 op、转圈、乐观清掉旧状态。 */
    onMutate?: (vars: FrameOpVars) => void;
    /** 同步校验错误（400/404/409）：立即释放——不会有 storyboard 变化到来（2026-12-03 分镜画面隔离；与
     *  useRegenerateFrame.onSyncError 同构）。onSyncError / onUnconfirmed 可返回 `false` 表示「父组件已不再跟踪
     *  该帧」→ hook 跳过该次 toast，invalidate 照常（2026-12-07 加固批）。 */
    onSyncError?: TrackedCallback<[vars: FrameOpVars]>;
    /** 202 受理回调：accepted.op_id / round 是要盯的那一轮（already_running 时是他人在途的 op，D8），父组件改盯它。
     *  返回值仅为与 useRegenerateFrame 对称而允许 boolean——预览的 202 本就不弹提示，hook 不读它。 */
    onAccepted?: TrackedCallback<
      [vars: FrameOpVars, accepted: FrameOpAccepted]
    >;
    /** 非 4xx 失败且自动重试（D9）全部用尽。服务端可能已受理、也可能没有——「是否已受理」由服务端按
     *  Idempotency-Key 去重回答，前端不再猜（原先的受理确认窗随机制删除）：父组件在这里释放；
     *  服务端其实已受理时，下一次回读看到该帧 running 会按 D11 接回。返回 false = 父组件已不再跟踪 → 跳过提示。 */
    onUnconfirmed?: TrackedCallback<[vars: FrameOpVars]>;
  },
) {
  const qc = useQueryClient();
  return useMutation({
    // M8/N5：离线也照常发，失败按既有重试/提示；默认 networkMode: "online" 会让 mutation
    // 离线暂停、恢复联网后自动补发——用户点完关 Wi-Fi 再打开会在毫无提示的情况下突然开轮。
    networkMode: "always",
    mutationFn: (vars: FrameOpVars) => previewFrame(taskId, vars),
    // D9：非 4xx 失败用同一个 Idempotency-Key 重发（服务端命中 replayed：不开新轮、不重复派发）。
    // TanStack 的 retry 收到的 failureCount 从 0 起、在递增之前判定——query-core 5.90.20 `retryer.js:87-93`
    // 先调 retryDelay / retry，之后才 `failureCount++` → `n < 3` = 首次 + 3 次重试；
    // retryDelay 的 n 与 FRAME_OP_RETRY_DELAYS_MS 的下标一一对应（1s / 2s / 4s）。
    // 顺序与间隔由 preview-op-protocol.dom.test.tsx 的 hook 级用例按假时钟逐毫秒钉住（4 次请求、1s / 2s / 4s）。
    retry: (failureCount, err) =>
      !isSyncReject(err) && failureCount < FRAME_OP_RETRY_DELAYS_MS.length,
    retryDelay: (failureCount) =>
      FRAME_OP_RETRY_DELAYS_MS[failureCount] ?? FRAME_OP_RETRY_DELAYS_MS[2],
    onMutate: (vars) => opts?.onMutate?.(vars),
    onSuccess: (accepted, vars) => {
      opts?.onAccepted?.(vars, accepted);
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
    },
    // 异步化后此处只剩入口校验错误与网络层失败（生成失败走帧上 preview_error 字段）。
    // onError 只在重试用尽之后到达一次：同步 4xx 不重试；非 4xx 重试 3 次仍失败才到这里。
    onError: (err, vars) => {
      if (isSyncReject(err)) {
        if (opts?.onSyncError?.(vars) !== false) {
          toast.error(
            `预览图生成失败：${err instanceof Error ? err.message : "未知错误"}`,
          );
        }
      } else if (opts?.onUnconfirmed?.(vars) !== false) {
        toast.error("网络异常，未能确认是否已提交");
      }
      // 回读服务端真值：同步错误时恢复被乐观清掉的状态；非 4xx 时服务端若已受理，回读看到 running 即接回（D11）
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
    },
  });
}

/** M1-2: bulk-generate previews for all frames lacking visual_url. */
export function usePreviewAll(
  taskId: string,
  opts?: {
    /** 批量受理回调：携带点击时各待生成帧的旧错误快照（error + preview_state_at），页面在批量进行中
     *  按它持续兜底清错（回读可能抢在后端后台任务清错之前把旧错误带回来）。 */
    onStarted?: (staleErrors: PreviewErrorSnapshot) => void;
  },
) {
  const qc = useQueryClient();
  return useMutation({
    // M8/N5：离线也照常发，失败按既有重试/提示；默认 networkMode: "online" 会让 mutation
    // 离线暂停、恢复联网后自动补发——用户点完关 Wi-Fi 再打开会在毫无提示的情况下突然开轮。
    networkMode: "always",
    mutationFn: () => previewAll(taskId),
    onSuccess: () => {
      // 2026-12-04 Task 3（D4）：重试先乐观清旧 preview_error——修前后端重试不清旧错、前端把
      // 「有 preview_error」当已结案（unresolvedPreviewCount=0），点「失败 N 帧，点击重试」后
      // 批量 banner 立刻消失、轮询停，新图要刷新才出现。只清「无 visual_url 且非用户上传」的帧
      // （与 pendingPreviewFrames 同一判据）。
      // 竞态（OCR R1/R2）：后端清错在后台任务里，回读可能在写盘前落地并把旧错误带回来——点击时快照
      // 交给页面，在批量进行中的每次数据更新上持续兜底（只清「文案 + preview_state_at 都未变」的旧错误；
      // 本轮新写的错误/新时间戳、有图、帧消失即从快照移除）。
      // OCR R3：快照在 updater 之外构建——setQueryData 的 updater 应为纯函数，不依赖其调用次数。
      const current = qc.getQueryData<StoryboardData>([STORYBOARD_KEY, taskId]);
      const stale: PreviewErrorSnapshot = new Map();
      if (current?.frames) {
        // 帧身份计划 PR4：快照以帧 id 为键——批量在途期间前面的帧被删，兜底清错仍跟到原来那一帧
        for (const idx of pendingPreviewFrames(current.frames)) {
          const f = current.frames.find((fr) => fr.index === idx);
          if (f?.id) {
            stale.set(f.id, {
              error: f.preview_error ?? null,
              at: f.preview_state_at ?? null,
            });
          }
        }
      }
      qc.setQueryData<StoryboardData>([STORYBOARD_KEY, taskId], (old) => {
        if (!old?.frames) return old;
        let next = old;
        for (const idx of pendingPreviewFrames(old.frames)) {
          next = clearFramePreviewError(next, idx) ?? next;
        }
        return next;
      });
      opts?.onStarted?.(stale);
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
    },
    onError: (err) => {
      toast.error(
        `批量预览启动失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
  });
}

/** P3-3/BUG-006：增删帧失败 toast 文案——后端 detail（VideoApiError）自足直显；
 * 仅网络层 fallback（无 message）用通用中文。防「模块前缀+后端主因句」式拼接
 * 这类「模块前缀+后端主因句」语义重复的中英混杂形态（BUG-006）。 */
function _frameEditErrorMessage(err: unknown): string {
  const msg = err instanceof Error ? err.message : "";
  return msg || "操作失败，请重试";
}

/**
 * 帧身份计划 PR3（2026-12-08，D3）：带 X-Frame-Id 的请求被「帧已不在」409 拒绝——过期页面上另一个标签页
 * 删过帧，本页的 index 已指向别的帧。失效分镜查询让页面跟上盘面现值，用户不必照文案自己去刷新。
 */
function invalidateOnFrameGone(
  qc: QueryClient,
  taskId: string | undefined,
  err: unknown,
) {
  if (taskId && isFrameGoneError(err)) {
    void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
  }
}

/** M-UX: add a storyboard frame (append or insert). */
export function useAddFrame(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: (body: {
      narration?: string;
      image_prompt?: string;
      index?: number;
    }) => addFrame(taskId, body),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
    },
    onError: (err) => {
      // P3-3/BUG-006（2026-09-14）：后端 detail 文案自足（含出路指引），不再拼
      // 模块前缀（修前中英混杂 + 与后端主因句语义重复）；仅 fallback 用通用文案。
      toast.error(_frameEditErrorMessage(err));
    },
  });
}

/** D3（2026-08-19）：用 LLM 重新生成单帧画面描述（regenerate_prompt）。
 * onInvalidate 参数便于测试注入，默认失效 storyboard 缓存。 */
export function useRegenerateFramePrompt(
  taskId: string | undefined,
  onInvalidate?: () => void,
) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      frameIndex,
      frameId,
    }: {
      frameIndex: number;
      /** 帧稳定身份（帧身份计划 D3）：调用点传 frame.id，请求经 X-Frame-Id 定位。 */
      frameId?: string | null;
    }) => regenerateFramePrompt(taskId!, frameIndex, frameId),
    // M8/N5：离线也照常发，失败按既有重试/提示；默认 networkMode: "online" 会让 mutation
    // 离线暂停、恢复联网后自动补发——用户点完关 Wi-Fi 再打开会在毫无提示的情况下突然开轮。
    networkMode: "always",
    onSuccess: () => {
      (
        onInvalidate ??
        (() =>
          void qc.invalidateQueries({
            queryKey: [STORYBOARD_KEY, taskId],
          }))
      )();
    },
    onError: (err) => {
      invalidateOnFrameGone(qc, taskId, err);
      toast.error(
        `生成画面描述失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
  });
}

/** M-UX: delete a storyboard frame. */
export function useDeleteFrame(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: ({
      frameIndex,
      frameId,
    }: {
      frameIndex: number;
      /** 帧稳定身份（帧身份计划 D3）：调用点传 frame.id，请求经 X-Frame-Id 定位。 */
      frameId?: string | null;
    }) => deleteFrame(taskId, frameIndex, frameId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
    },
    onError: (err) => {
      invalidateOnFrameGone(qc, taskId, err);
      // P3-3/BUG-006：同 useAddFrame——detail 自足，前缀去重。
      toast.error(_frameEditErrorMessage(err));
    },
  });
}

export function useReorderFrames(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: ({
      fromIndex,
      toIndex,
      frameId,
    }: {
      fromIndex: number;
      toIndex: number;
      /** 被移动的那一帧的帧 id（帧身份计划 D3）：过期页面上 fromIndex 可能已指向别的帧。 */
      frameId?: string | null;
    }) => reorderFrames(taskId, fromIndex, toIndex, frameId),
    onMutate: async ({ fromIndex, toIndex }) => {
      await qc.cancelQueries({ queryKey: [STORYBOARD_KEY, taskId] });
      const prevSb = qc.getQueryData<StoryboardData>([STORYBOARD_KEY, taskId]);
      if (prevSb) {
        const frames = [...prevSb.frames];
        const [moved] = frames.splice(fromIndex, 1);
        if (!moved) return {};
        const insertPos = toIndex < fromIndex ? toIndex : toIndex - 1;
        frames.splice(Math.max(insertPos, 0), 0, moved);
        // Re-index immutably: build new frame objects so the cached prevSb.frames
        // objects are not mutated in place (React Query structural sharing + the
        // onError rollback both rely on prevSb staying pristine).
        const reindexed = frames.map((f, i) => ({ ...f, index: i }));
        qc.setQueryData<StoryboardData>([STORYBOARD_KEY, taskId], {
          ...prevSb,
          frames: reindexed,
        });
      }
      return { prevSb };
    },
    onError: (err, _vars, ctx) => {
      if (ctx?.prevSb) {
        qc.setQueryData([STORYBOARD_KEY, taskId], ctx.prevSb);
      }
      invalidateOnFrameGone(qc, taskId, err);
      // M8: 此前拖拽顺序静默弹回。
      toast.error(
        `重排失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
    },
  });
}

// ── Providers（生成模型，Task 6） ─────────────────────────────────────────

const PROVIDERS_KEY = "videoProviders";

/**
 * 可选生成模型。可用性只取决于后端 key 配置，不会变动，故缓存较久
 * （staleTime 长一点，避免每次开对话框都打一次）。
 */
export function useProviders() {
  return useQuery({
    queryKey: [PROVIDERS_KEY],
    queryFn: listProviders,
    staleTime: 5 * 60_000,
  });
}

// ── BGM ──────────────────────────────────────────────────────────────────

const BGM_KEY = "videoBGM";

export function useBGMList() {
  return useQuery({
    queryKey: [BGM_KEY],
    queryFn: listBGM,
  });
}

export function useBGMUpload() {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: (file: File) => uploadBGM(file),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [BGM_KEY] });
    },
    onError: (err) => {
      // 修前失败只体现在按钮变红 + title 悬浮提示（鼠标不悬停完全看不到）。
      toast.error(
        `背景音乐上传失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
  });
}

// ── Script extraction (fixed mode doc upload) ─────────────────────────────

export function useExtractScript() {
  return useMutation({
    // T6（2026-09-10 独立管线计划）：withImages=true 时 docx 走原位图片提取
    // （返回 extract_id/expires_at/ignored_images + 【图片N】 标记文本）。
    mutationFn: ({ file, withImages }: { file: File; withImages?: boolean }) =>
      extractScript(file, withImages ?? false),
    // M8/N5：离线也照常发，失败按既有重试/提示；默认 networkMode: "online" 会让 mutation
    // 离线暂停、恢复联网后自动补发——用户点完关 Wi-Fi 再打开会在毫无提示的情况下突然开轮。
    networkMode: "always",
    onError: (err) => {
      toast.error(
        `文档解析失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
  });
}

// ── Frame visual upload ──────────────────────────────────────────────────

export function useUploadFrameVisual(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: ({
      frameIndex,
      file,
      frameId,
    }: {
      frameIndex: number;
      file: File;
      /** 帧稳定身份（帧身份计划 D3）：调用点传 frame.id，请求经 X-Frame-Id 定位。 */
      frameId?: string | null;
    }) => uploadFrameVisual(taskId, frameIndex, file, frameId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
      void qc.invalidateQueries({ queryKey: [VIDEO_KEY, taskId] });
    },
    // M8: 此前完全静默——failed 态 409、50MB/类型 400 用户毫无感知。
    onError: (err) => {
      invalidateOnFrameGone(qc, taskId, err);
      toast.error(
        `上传替换失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
  });
}

// ── Recompose (batch re-render) ───────────────────────────────────────

/** P2-4：recompose/re-render 失败引导的导航回调（hooks 层不直接引 router）。 */
export interface RecomposeNavOptions {
  /** 409 引导 action「去编辑分镜」的导航回调（通常 router.push 分镜页）。 */
  onEditStoryboard?: () => void;
}

function toastAction409(
  err: unknown,
  prefix: string,
  actionLabel: string,
  opts?: RecomposeNavOptions,
) {
  // P2-4/BUG-007（2026-09-14）：唯一 toast 出口收敛到这里——409 时带具体原因 +
  // 出路指引 action（8s 可读完），其他错误维持通用 toast。组件层（detail 页
  // handleRecomposeError）只保留帧高亮，不发 toast（防双 toast）。
  if (err instanceof VideoApiError && err.status === 409) {
    toast.error(`${prefix}：${err.message}`, {
      duration: 8000,
      action: opts?.onEditStoryboard
        ? createElement(
            "button",
            {
              onClick: opts.onEditStoryboard,
              className:
                "rounded bg-[var(--primary)] px-2 py-1 text-xs text-white",
            },
            actionLabel,
          )
        : undefined,
    });
    return;
  }
  toast.error(`${prefix}：${err instanceof Error ? err.message : "未知错误"}`);
}

export function useRecomposeTask(taskId: string, opts?: RecomposeNavOptions) {
  const qc = useQueryClient();
  return useMutation({
    // M8/N5：离线也照常发，失败按既有重试/提示；默认 networkMode: "online" 会让 mutation
    // 离线暂停、恢复联网后自动补发——用户点完关 Wi-Fi 再打开会在毫无提示的情况下突然开轮。
    networkMode: "always",
    mutationFn: () => recomposeTask(taskId),
    // F4: don't invalidate video src here — new mp4 doesn't exist yet (async).
    // useVideoTask will poll composing → ready; the useEffect in detail page
    // handles the src refresh on status transition.
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [VIDEO_KEY, taskId] });
      // F7（2026-09-28 edits 修复批）：补失效——storyboard（字幕产物/pending 徽标随
      // recompose 刷新）与裸列表键（TanStack 前缀匹配下 [VIDEO_KEY, taskId] 不覆盖
      // 列表 [VIDEO_KEY]，列表徽标/时长陈旧）。
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
      void qc.invalidateQueries({ queryKey: [VIDEO_KEY] });
    },
    onError: (err) => {
      toastAction409(err, "重新渲染失败", "去编辑分镜", opts);
    },
  });
}

// Task 20c: 项目已更新 → 重新生成视觉（force 刷新项目角色/风格）
export function useReRenderTask(taskId: string, opts?: RecomposeNavOptions) {
  const qc = useQueryClient();
  return useMutation({
    // M8/N5：离线也照常发，失败按既有重试/提示；默认 networkMode: "online" 会让 mutation
    // 离线暂停、恢复联网后自动补发——用户点完关 Wi-Fi 再打开会在毫无提示的情况下突然开轮。
    networkMode: "always",
    mutationFn: () => reRenderTask(taskId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [VIDEO_KEY, taskId] });
      // M3: re-render 经 on_frame_done 把新 visual_url/local_visual_path 写回 storyboard——
      // 不失效的话 FrameStrip/面板在任务回 ready 后仍显示旧分镜图。
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
      // F7 增补（2026-09-28）：同 useRecomposeTask——裸列表键 [VIDEO_KEY] 缺失效。
      void qc.invalidateQueries({ queryKey: [VIDEO_KEY] });
    },
    onError: (err) => {
      toastAction409(err, "重新生成失败", "去检查帧素材", opts);
    },
  });
}

// ── Course Projects ────────────────────────────────────────────────────────

const PROJECT_KEY = "courseProjects";

export function useCourseProjects() {
  return useQuery({
    queryKey: [PROJECT_KEY],
    queryFn: listCourseProjects,
    staleTime: 1000 * 60,
  });
}

// Task 20b: 单个项目（取 character_sheets[0].front_url 作帧预览旁的角色参考缩略图）
export function useCourseProject(projectId: string | null | undefined) {
  return useQuery({
    queryKey: [PROJECT_KEY, projectId],
    queryFn: () => getCourseProject(projectId!),
    enabled: !!projectId,
    staleTime: 1000 * 60,
  });
}

export function useCreateCourseProject() {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: (input: CourseProjectInput) => createCourseProject(input),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [PROJECT_KEY] });
    },
    onError: (err) => {
      toast.error(err instanceof Error ? err.message : "项目操作失败，请重试");
    },
  });
}

export function useUpdateCourseProject() {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: ({
      id,
      input,
    }: {
      id: string;
      input: Partial<CourseProjectInput>;
    }) => updateCourseProject(id, input),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [PROJECT_KEY] });
    },
    onError: (err) => {
      toast.error(err instanceof Error ? err.message : "项目操作失败，请重试");
    },
  });
}

export function useDeleteCourseProject() {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: (id: string) => deleteCourseProject(id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [PROJECT_KEY] });
    },
    onError: (err) => {
      toast.error(err instanceof Error ? err.message : "项目操作失败，请重试");
    },
  });
}

// ── C6（决策 4）：风格锚图管理 mutations ────────────────────────────────────

/** AI 生成风格样图（不写项目字段；预览满意后 set 固化）。 */
export function useGenerateStyleAnchor(projectId: string) {
  return useMutation({
    mutationFn: (vars: { prompt: string; includePeople: boolean }) =>
      generateStyleAnchorImage(projectId, vars.prompt, vars.includePeople),
    // M8/N5：离线也照常发，失败按既有重试/提示；默认 networkMode: "online" 会让 mutation
    // 离线暂停、恢复联网后自动补发——用户点完关 Wi-Fi 再打开会在毫无提示的情况下突然开轮。
    networkMode: "always",
    onError: (err) => {
      toast.error(
        err instanceof Error ? err.message : "风格图生成失败，请重试",
      );
    },
  });
}

/** 固化候选 / 上传图片 → 写项目锚图（后端替换时删除旧文件）。
 * T5：body 可为恢复态文件名 `{candidate}`（挂载恢复后的固化路径）。 */
export function useSetStyleAnchor(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: (
      body: { candidate_path: string } | { candidate: string } | { file: File },
    ) => setStyleAnchorImage(projectId, body),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [PROJECT_KEY] });
    },
    onError: (err) => {
      toast.error(err instanceof Error ? err.message : "设置风格锚图失败");
    },
  });
}

/** T5（2026-08-31 候选持久化）：弃用未固化候选（「换一张」）——后端清字段+删文件。 */
export function useClearStyleAnchorCandidate(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: () => clearStyleAnchorCandidate(projectId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [PROJECT_KEY] });
    },
    onError: () => {
      // 弃用失败不阻塞 UI（本地候选已清）；后端字段残留最多导致下次挂载多恢复
      // 一次可再弃的候选，不构成数据损坏——降级为静默。
    },
  });
}

/** 删除锚图（清字段 + 删文件）。 */
export function useDeleteStyleAnchor(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: () => deleteStyleAnchorImage(projectId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [PROJECT_KEY] });
    },
    onError: (err) => {
      toast.error(err instanceof Error ? err.message : "删除风格锚图失败");
    },
  });
}

// ── M6（决策 12/15/16/18）：道具资产 mutations（仅手动上传，无 AI 生成入口）──

/** 上传道具（multipart：name/description/main_image/extra_images[]）。 */
export function useUploadPropAsset(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: async (fd: FormData) => {
      const res = await fetch(
        `${getBackendBaseURL()}/api/video/projects/${encodeURIComponent(projectId)}/props/upload`,
        { method: "POST", body: fd, credentials: "include" },
      );
      if (!res.ok) {
        const body = (await res.json().catch(() => null)) as {
          detail?: unknown;
        } | null;
        const detail = formatFastApiErrorDetail(body?.detail);
        throw new Error(detail ? `上传道具失败：${detail}` : "上传道具失败");
      }
      return res.json();
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [PROJECT_KEY] });
    },
    onError: (err) => {
      toast.error(err instanceof Error ? err.message : "上传道具失败");
    },
  });
}

/** 删除道具（字段 + 磁盘目录同步清理）。 */
export function useDeletePropAsset(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: async (propId: string) => {
      const res = await fetch(
        `${getBackendBaseURL()}/api/video/projects/${encodeURIComponent(projectId)}/props/${encodeURIComponent(propId)}`,
        { method: "DELETE", credentials: "include" },
      );
      if (!res.ok) throw new Error("删除道具失败");
      return res.json();
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [PROJECT_KEY] });
    },
    onError: () => {
      toast.error("删除道具失败");
    },
  });
}

// Task 10/11: 角色三视图生成/上传
export function useGenerateCharacterSheet(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    // M8/N5：离线也照常发，失败按既有重试/提示；默认 networkMode: "online" 会让 mutation
    // 离线暂停、恢复联网后自动补发——用户点完关 Wi-Fi 再打开会在毫无提示的情况下突然开轮。
    networkMode: "always",
    mutationFn: async (body: {
      name: string;
      description: string;
      features: string;
      replace_id?: string; // M1: 重新生成时传原 sheet 稳定 id → 后端原子替换（下标寻址退役）
    }) => {
      const res = await fetch(
        `${getBackendBaseURL()}/api/video/projects/${encodeURIComponent(projectId)}/character-sheets/generate`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
          credentials: "include",
        },
      );
      if (!res.ok) {
        // FP1-8: 透出服务端 detail（配额/审查/超时），不再泛化
        const body = (await res.json().catch(() => null)) as {
          detail?: unknown;
        } | null;
        const detail = formatFastApiErrorDetail(body?.detail);
        throw new Error(
          detail ? `生成角色三视图失败：${detail}` : "生成角色三视图失败",
        );
      }
      return res.json();
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [PROJECT_KEY] });
    },
    onError: (err) => {
      toast.error(err instanceof Error ? err.message : "生成角色三视图失败");
    },
  });
}

export function useUploadCharacterSheet(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: async (fd: FormData) => {
      const res = await fetch(
        `${getBackendBaseURL()}/api/video/projects/${encodeURIComponent(projectId)}/character-sheets/upload`,
        { method: "POST", body: fd, credentials: "include" },
      );
      if (!res.ok) {
        // FP1-8: 透出服务端 detail（配额/审查/超时），不再泛化
        const body = (await res.json().catch(() => null)) as {
          detail?: unknown;
        } | null;
        const detail = formatFastApiErrorDetail(body?.detail);
        throw new Error(
          detail ? `上传角色三视图失败：${detail}` : "上传角色三视图失败",
        );
      }
      return res.json();
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [PROJECT_KEY] });
    },
    onError: (err) => {
      toast.error(err instanceof Error ? err.message : "上传角色三视图失败");
    },
  });
}

export function useDeleteCharacterSheet(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: async (sheetId: string) => {
      const res = await fetch(
        `${getBackendBaseURL()}/api/video/projects/${encodeURIComponent(projectId)}/character-sheets/${encodeURIComponent(sheetId)}`,
        { method: "DELETE", credentials: "include" },
      );
      if (!res.ok) throw new Error("删除角色参考图失败");
      return res.json();
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [PROJECT_KEY] });
    },
    onError: () => {
      toast.error("删除角色参考图失败");
    },
  });
}

export function useReorderCharacterSheets(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    // M1: body 传完整 id 数组（新顺序即数组顺序；首个 = 主角色）
    mutationFn: async (body: { ids: string[] }) => {
      const res = await fetch(
        `${getBackendBaseURL()}/api/video/projects/${encodeURIComponent(projectId)}/character-sheets/reorder`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
          credentials: "include",
        },
      );
      if (!res.ok) throw new Error("排序角色参考图失败");
      return res.json();
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [PROJECT_KEY] });
    },
    onError: () => {
      toast.error("排序角色参考图失败");
    },
  });
}

// Task 16/17: ViMax 生成后逐镜重做
export function useRedoVimaxShot(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    // M8/N5：离线也照常发，失败按既有重试/提示；默认 networkMode: "online" 会让 mutation
    // 离线暂停、恢复联网后自动补发——用户点完关 Wi-Fi 再打开会在毫无提示的情况下突然开轮。
    networkMode: "always",
    mutationFn: async (shotId: number) => {
      const res = await fetch(
        `${getBackendBaseURL()}/api/video/tasks/${encodeURIComponent(taskId)}/vimax-shots/${shotId}/redo`,
        { method: "POST", credentials: "include" },
      );
      if (!res.ok) throw new Error("重做镜头失败");
      return res.json();
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [VIDEO_KEY] });
    },
    onError: (err) => {
      // 重做镜头失败时按钮只是恢复可点，用户无法区分「没点上」与「服务器拒绝」。
      toast.error(
        `重做镜头失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
  });
}

// ── Draft Audio ────────────────────────────────────────────────────────────

export function useGenerateAudio(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    // M8/N5：离线也照常发，失败按既有重试/提示；默认 networkMode: "online" 会让 mutation
    // 离线暂停、恢复联网后自动补发——用户点完关 Wi-Fi 再打开会在毫无提示的情况下突然开轮。
    networkMode: "always",
    mutationFn: () => generateDraftAudio(taskId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
      void qc.invalidateQueries({ queryKey: [VIDEO_KEY, taskId] });
    },
    onError: (err) => {
      // audio-preview-bar 会就地显示错误文案，但该条只在音频区可见；
      // 用户可能已滚到别处，故同时给一次全局提示（2026-07-29）。
      toast.error(
        `音频生成失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
  });
}

// ── Frame Visual Source ──────────────────────────────────────────────────

export function useUpdateFrameVisualSource(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: ({
      frameIndex,
      visualSource,
      frameId,
    }: {
      frameIndex: number;
      visualSource: string;
      /** 帧稳定身份（帧身份计划 D3）：调用点传 frame.id，请求经 X-Frame-Id 定位。 */
      frameId?: string | null;
    }) => updateFrameVisualSource(taskId, frameIndex, visualSource, frameId),
    onMutate: async ({ frameIndex, visualSource }) => {
      await qc.cancelQueries({ queryKey: [STORYBOARD_KEY, taskId] });
      const prev = qc.getQueryData<StoryboardData>([STORYBOARD_KEY, taskId]);
      if (prev) {
        qc.setQueryData<StoryboardData>([STORYBOARD_KEY, taskId], {
          ...prev,
          frames: prev.frames.map((f) =>
            f.index === frameIndex ? { ...f, visual_source: visualSource } : f,
          ),
        });
      }
      return { prev };
    },
    onError: (err, _vars, ctx) => {
      if (ctx?.prev) {
        qc.setQueryData([STORYBOARD_KEY, taskId], ctx.prev);
      }
      // E7：此前静默回滚——切换器弹回原值，用户不知道为什么没生效。
      toast.error(
        `切换视觉来源失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
    },
  });
}

export function useUpdateFrameLayout(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: ({
      frameIndex,
      layout,
      frameId,
    }: {
      frameIndex: number;
      layout: string | null;
      /** 帧稳定身份（帧身份计划 D3）：调用点传 frame.id，请求经 X-Frame-Id 定位。 */
      frameId?: string | null;
    }) => updateFrameLayout(taskId, frameIndex, layout, frameId),
    onMutate: async ({ frameIndex, layout }) => {
      await qc.cancelQueries({ queryKey: [STORYBOARD_KEY, taskId] });
      const prev = qc.getQueryData<StoryboardData>([STORYBOARD_KEY, taskId]);
      if (prev) {
        qc.setQueryData<StoryboardData>([STORYBOARD_KEY, taskId], {
          ...prev,
          frames: prev.frames.map((f) =>
            f.index === frameIndex ? { ...f, layout } : f,
          ),
        });
      }
      return { prev };
    },
    onError: (err, _vars, ctx) => {
      if (ctx?.prev) {
        qc.setQueryData([STORYBOARD_KEY, taskId], ctx.prev);
      }
      // E7：此前静默回滚——版式弹回原值，用户不知道为什么没生效。
      toast.error(
        `版式保存失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
    },
  });
}

export function useBulkDisableGraphic(taskId: string) {
  const qc = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: () => bulkDisableGraphic(taskId),
    onMutate: async () => {
      await qc.cancelQueries({ queryKey: [STORYBOARD_KEY, taskId] });
      const prev = qc.getQueryData<StoryboardData>([STORYBOARD_KEY, taskId]);
      if (prev) {
        // 乐观翻转：graphic → null（=主引擎）；graphic_spec 保留由后端负责
        qc.setQueryData<StoryboardData>([STORYBOARD_KEY, taskId], {
          ...prev,
          frames: prev.frames.map((f) =>
            f.visual_source === "graphic" ? { ...f, visual_source: null } : f,
          ),
        });
      }
      return { prev };
    },
    onError: (err, _vars, ctx) => {
      if (ctx?.prev) {
        qc.setQueryData([STORYBOARD_KEY, taskId], ctx.prev);
      }
      // E7：此前静默回滚——批量禁用弹回原值，用户不知道为什么没生效。
      toast.error(
        `停用图形镜失败：${err instanceof Error ? err.message : "未知错误"}`,
      );
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: [STORYBOARD_KEY, taskId] });
    },
  });
}

// ── SSE Progressive Preview ──────────────────────────────────────────────────

/**
 * Subscribe to SSE frame preview events for a running task.
 *
 * Returns a map of frame_index → PreviewFrame that updates in real-time
 * as the backend generates visuals. Automatically closes when the task
 * completes or the component unmounts.
 */
export function useTaskEvents(taskId: string | undefined) {
  const [previewFrames, setPreviewFrames] = useState<Map<number, PreviewFrame>>(
    new Map(),
  );
  const [done, setDone] = useState(false);

  useEffect(() => {
    if (!taskId) return;
    setPreviewFrames(new Map());
    setDone(false);

    let es: EventSource | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;
    let attempts = 0;
    let finished = false;

    const connect = () => {
      if (finished) return;
      es = new EventSource(
        `${getBackendBaseURL()}/api/video/tasks/${encodeURIComponent(taskId)}/events`,
      );

      es.addEventListener("frame", (e) => {
        try {
          const data = JSON.parse(e.data) as PreviewFrame;
          setPreviewFrames((prev) => {
            const next = new Map(prev);
            next.set(data.frame_index, data);
            return next;
          });
        } catch {
          // Ignore malformed events
        }
      });

      es.addEventListener("done", () => {
        finished = true;
        setDone(true);
        es?.close();
      });

      es.onerror = () => {
        // 手动退避重连（替代原生 3s 无退避重连 —— 故障期连接风暴）
        es?.close();
        es = null;
        if (finished) return;
        if (attempts >= MAX_SSE_RETRIES) return; // 放弃：状态轮询仍兜底最终态
        retryTimer = setTimeout(connect, nextBackoffMs(attempts));
        attempts += 1;
      };
    };

    connect();

    return () => {
      finished = true;
      if (retryTimer) clearTimeout(retryTimer);
      es?.close();
    };
  }, [taskId]);

  return { previewFrames, done };
}
