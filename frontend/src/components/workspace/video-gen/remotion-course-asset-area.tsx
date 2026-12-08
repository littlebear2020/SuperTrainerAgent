"use client";

/**
 * remotion_course 帧素材区（2026-10-06 近重复合并批，单一事实源）。
 *
 * 分镜编辑器（remotion-course-storyboard 的 AssetArea）与详情页
 * （remotion-course-frame-ops）原本各持一份 ~200 行近似实现，规则口径
 * （B2 前缀判定 / m10 isAiMaterial / 重生门控）靠注释互相「对齐」，已三处分叉。
 * 本组件收敛两者，复核确认的差异用 prop 表达：
 * - showMaterialPreview：分镜页内嵌预览；详情页 false（左侧已有 StillPreview）
 * - aiEnablePrompt：详情页模式——需先填描述，且随 visual_source 一并提交
 * - enableAiCancel：分镜页提供「取消 AI 生成」（visual_source 置空）；详情页不提供
 * - canUpload：详情页 ready/draft 才可上传；分镜页恒 true
 * - regenSuccessToast / onVisualRegenerated / onUploaded：文案与刷新回调
 *
 * 关键修复（合并动机）：重生统一走 useRegenerateFrame（自带
 * invalidateQueries + 同步错误 toast）——修前详情页直调 api.regenerateFrame
 * 无失效逻辑，重生完成后页面不自动刷新。
 */

import { ImageIcon, Loader2, RefreshCw, Upload, VideoIcon } from "lucide-react";
import { useReducer, useRef, useState, type ReactNode } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import type { RegenAccepted } from "@/core/video-gen/api";
import {
  type TrackedCallback,
  useRegenerateFrame,
  useUpdateStoryboardFrame,
  useUploadFrameVisual,
} from "@/core/video-gen/hooks";
import {
  hasAssetArea,
  isAiMaterialFrame,
  isEmbeddedOrUploadedPath,
  VIDEO_CLIP_LAYOUT,
} from "@/core/video-gen/layout-content-schema";
import type { StoryboardFrameData } from "@/core/video-gen/types";
import { cn } from "@/lib/utils";

export interface RemotionCourseAssetAreaProps {
  taskId: string;
  frame: StoryboardFrameData;
  /** ready/failed 态才有「重新生成」（后端 _regenerate_frame 状态守卫）。 */
  canRegenerate: boolean;
  /** 上传入口门控（详情页 ready/draft；分镜页默认 true）。 */
  canUpload?: boolean;
  /** 详情页形态（评估回馈#6）：上传按钮整行宽 + 悬浮说明——修前合并丢了 w-full 与 tooltip。 */
  uploadFullWidth?: boolean;
  /** 素材预览块（默认 true；详情页 false——左侧已有 StillPreview）。 */
  showMaterialPreview?: boolean;
  /** 详情页模式（传入即启用）：AI 开启需先填描述（空则禁用），并随 visual_source 一并提交；
   *  显示门随之派生为 non-embedded（分镜页缺省=no-material）——评估回馈#3：原 aiEnableGate
   *  独立 prop 从未被组件体读取，已删，派生口径落注释。 */
  aiEnablePrompt?: string;
  /** 「取消 AI 生成」入口（分镜页 true；详情页不提供）。 */
  enableAiCancel?: boolean;
  /** PR3：重生三件套——onMutate（父组件登记 pending + 乐观清旧状态）、同步失败释放、202 受理回传。
   *  成功文案与预览刷新由父页面在本轮 done 时统一处理。 */
  onRegenStart?: (frameIndex: number) => void;
  /** 以下三个回调原样交给 useRegenerateFrame：返回 `false` = 父组件已不再跟踪该帧 → hook 跳过该次 toast。
   *  本组件有两种父组件：详情页经 RemotionCourseFrameOps 转发（处理器返回 boolean，依赖这个返回值）、
   *  课程分镜页（只传 onRegenAccepted，不返回值）——所以用 TrackedCallback（收 `void`），不收紧成 `=> boolean`。 */
  onRegenSyncError?: TrackedCallback<[frameIndex: number]>;
  onRegenAccepted?: TrackedCallback<
    [frameIndex: number, accepted: RegenAccepted]
  >;
  /** 非 4xx 失败回调（2026-12-04 D3）：父组件开受理确认窗、不释放 pending（在途态由 regenPending 接管）；缺省维持旧行为。 */
  onRegenUnconfirmed?: TrackedCallback<[frameIndex: number]>;
  /** 该帧重生在途（父页面跟踪）：重生按钮禁用、显示在途态。 */
  regenPending?: boolean;
  /** 批量重生配音在途（父页面 payload.audio_regen_running）：上传会被后端 409，按钮同步禁用。 */
  batchAudioRunning?: boolean;
  /** 上传成功回调（详情页 onVisualChanged）。 */
  onUploaded?: () => void;
  /** 预览与操作排之间插入的内容（分镜页的 PromptField）。 */
  children?: ReactNode;
}

/** 上传替换的版本计数，按「任务:帧」隔离（模块级：AssetArea 随卡片重挂不丢；只让被替换的那一帧换 URL）。 */
const uploadSeqByKey = new Map<string, number>();

export function RemotionCourseAssetArea({
  taskId,
  frame,
  canRegenerate,
  canUpload = true,
  uploadFullWidth = false,
  showMaterialPreview = true,
  aiEnablePrompt,
  enableAiCancel = true,
  onRegenStart,
  onRegenSyncError,
  onRegenAccepted,
  onRegenUnconfirmed,
  regenPending = false,
  batchAudioRunning = false,
  onUploaded,
  children,
}: RemotionCourseAssetAreaProps) {
  const updateFrame = useUpdateStoryboardFrame(taskId);
  const uploadVisual = useUploadFrameVisual(taskId);
  // 上传替换后 regen_state_at 不变（后端只清 regen_state/error）：模块级计数器做版本位——
  // 组件重挂（memo 卡片 / 重排 / 轮询）不丢，本地只负责触发重渲
  const [, bumpUpload] = useReducer((c: number) => c + 1, 0);
  const uploadKey = `${taskId}:${frame.index}`;
  const uploadSeq = uploadSeqByKey.get(uploadKey) ?? 0;
  // 重生统一走 useRegenerateFrame——直调 API 无失效逻辑，重生完成不自动刷新
  // （ready/failed 态 storyboard 不轮询）；hook 自带 invalidateQueries + 同步错误 toast。
  // 三个回调同一 hook 实例：缺 onMutate 则父页面不会登记 pending、缓存不清旧状态，
  // 「首见 running」会把 202 刚回传的 mode 覆盖掉。
  const regenMut = useRegenerateFrame(taskId, {
    // 父组件回调原样交给 hook，不包箭头：包装靠「隐式返回」带值，改成块体会静默丢掉返回值而 tsc 不报错
    //（hook 选项类型收 void，这一层没有类型把关）。行为级守卫见 video-gen-frame-ops-panel-contract.dom.test.tsx
    // 的「课程形态」组。
    onMutate: onRegenStart,
    onSyncError: onRegenSyncError,
    onAccepted: onRegenAccepted,
    // 只有父组件接了确认窗才传：hook 以 onUnconfirmed 是否存在区分「交确认窗」与「维持旧行为」
    onUnconfirmed: onRegenUnconfirmed,
  });
  // 点击 → 下一次轮询返回 running 之间的窗口：按钮保持禁用（服务端写 running 后 regenPending 接管；
  // 同步失败 isError 关窗）。以点击时该帧的 regen_state_at 为锚：服务端一写状态它就变
  const [clickedStateAt, setClickedStateAt] = useState<
    string | null | undefined
  >(null);
  const clickWindow =
    clickedStateAt !== null &&
    frame.regen_state_at === clickedStateAt &&
    !regenMut.isError;
  const fileRef = useRef<HTMLInputElement | null>(null);

  if (!hasAssetArea(frame.layout)) return null;
  const isVideoSlot = frame.layout === VIDEO_CLIP_LAYOUT;
  const hasMaterial = !!frame.local_visual_path || !!frame.visual_url;
  // B2（2026-09-11 审查）：按路径前缀区分——AI 本地产物（visuals/img_、shot_）不是
  // 用户素材，修前 `!!local_visual_path` 把首轮渲染后的 AI 帧全判成嵌入/上传，
  // 「重新生成」入口永久消失（后端 P6 守卫只拒 embedded/ 与 frame_ 前缀）。
  const isEmbeddedOrUploaded = isEmbeddedOrUploadedPath(
    frame.local_visual_path,
  );
  // m10：两侧共用同一判定（isAiMaterialFrame）。
  const isAiMaterial = isAiMaterialFrame(frame, isVideoSlot);
  // 2026-11-30 PR3：本地素材 URL 以 regen_state_at 作版本参数——done 到达时时间戳变化，
  // 预览图自动重取（固定 URL 会让 <img> 继续显示缓存的旧图）；分镜页没有 thumbVersion 可依赖
  // 版本 = 素材路径 + regen_state_at + 上传计数：done（时间戳变）/ 上传替换（路径 img_→frame_ 或计数变）
  // 都换 URL；路径参与是为了刷新页面后仍能绕开上传前的缓存
  const materialVersion = encodeURIComponent(
    `${frame.local_visual_path}|${frame.regen_state_at ?? ""}|${uploadSeq}`,
  );
  const materialUrl = frame.local_visual_path
    ? `/api/video/tasks/${taskId}/frames/${frame.index}/visual?v=${materialVersion}`
    : (frame.visual_url ?? null);

  // PR3（2026-11-29）：202 只是受理，不再当成功——成功文案与预览刷新改由本轮 done 驱动
  // （详情页 regen 释放 effect：toast「画面已更新」+ bump thumbVersion；分镜页以 regen_state_at 版本化预览）；
  // 202 的「已受理」提示由 hook 统一发。
  const doRegenerate = () => {
    setClickedStateAt(frame.regen_state_at ?? undefined);
    regenMut.mutate({ frameIndex: frame.index, mode: "visual_only" });
  };

  // AI 开启：详情页模式描述随 visual_source 一并提交；两种模式都按各自描述源门控
  const detailAiMode = aiEnablePrompt !== undefined;
  const showAiEnable = detailAiMode
    ? !isEmbeddedOrUploaded && !isAiMaterial && canUpload
    : !hasMaterial && !isAiMaterial;
  const aiEnableDisabled = detailAiMode
    ? !aiEnablePrompt.trim()
    : !frame.image_prompt?.trim();
  const aiEnableTitle = aiEnableDisabled
    ? detailAiMode
      ? "请先填写素材描述"
      : "请先填写配图描述"
    : undefined;

  const accept = isVideoSlot
    ? "video/mp4,video/webm"
    : "image/jpeg,image/png,image/webp";

  return (
    <div className="bg-muted/20 space-y-2 rounded-md border p-3">
      <div className="flex items-center gap-2 text-xs font-medium">
        {isVideoSlot ? (
          <VideoIcon className="h-3.5 w-3.5" />
        ) : (
          <ImageIcon className="h-3.5 w-3.5" />
        )}
        {isVideoSlot ? "视频素材" : "配图素材"}
      </div>

      {showMaterialPreview &&
        (materialUrl ? (
          <div className="space-y-2">
            {isVideoSlot && frame.visual_type === "video" ? (
              <video
                src={materialUrl}
                controls
                className="w-full rounded border"
              />
            ) : (
              <img
                loading="lazy"
                src={materialUrl}
                alt={`帧 ${frame.index} 素材`}
                className="w-full rounded border object-contain"
              />
            )}
            {isEmbeddedOrUploaded && (
              <p className="text-muted-foreground text-[11px]">
                嵌入/上传素材：不支持「重新生成」，可替换。
              </p>
            )}
            {frame.image_note && (
              <p className="text-muted-foreground text-[11px]">
                📎 {frame.image_note}
              </p>
            )}
          </div>
        ) : (
          <div className="space-y-2">
            <p className="text-muted-foreground rounded border border-dashed p-3 text-center text-xs">
              {isVideoSlot
                ? "当前无视频，成片将渲染播放键占位"
                : "当前无配图，成片将渲染占位画面"}
            </p>
            {frame.image_note && (
              <p className="text-muted-foreground text-[11px]">
                📎 {frame.image_note}
              </p>
            )}
          </div>
        ))}

      {!showMaterialPreview && isEmbeddedOrUploaded && (
        <p className="text-muted-foreground text-[11px]">
          嵌入/上传素材：不支持「重新生成」，可替换。
        </p>
      )}
      {!showMaterialPreview && frame.image_note && (
        <p className="text-muted-foreground text-[11px]">
          📎 {frame.image_note}
        </p>
      )}

      {children}

      <div className="flex flex-wrap items-center gap-2">
        {/* 嵌入/上传帧：只提供替换，不提供重新生成（P6 守卫对齐） */}
        {isAiMaterial && canRegenerate && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-7 text-xs"
            disabled={regenMut.isPending || regenPending || clickWindow}
            onClick={doRegenerate}
          >
            {regenMut.isPending ? (
              <Loader2 className="mr-1 h-3 w-3 animate-spin" />
            ) : (
              <RefreshCw className="mr-1 h-3 w-3" />
            )}
            {isVideoSlot ? "重新生成视频" : "重新生成配图"}
          </Button>
        )}
        {showAiEnable && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-7 text-xs"
            disabled={aiEnableDisabled}
            title={aiEnableTitle}
            onClick={() => {
              updateFrame.mutate(
                {
                  frameIndex: frame.index,
                  frameId: frame.id,
                  updates: {
                    ...(detailAiMode ? { image_prompt: aiEnablePrompt } : {}),
                    visual_source: isVideoSlot ? "ai_video" : "ai_image",
                  },
                },
                {
                  onSuccess: () =>
                    toast.success(
                      isVideoSlot
                        ? `已开启 AI 生成视频，${detailAiMode ? "重新合成后生成" : "渲染时生成"}`
                        : `已开启 AI 生成配图，${detailAiMode ? "重新合成后生成" : "渲染时生成"}`,
                    ),
                },
              );
            }}
          >
            {isVideoSlot
              ? "AI 生成视频"
              : detailAiMode
                ? "AI 生成配图"
                : "生成配图"}
          </Button>
        )}
        {enableAiCancel && !hasMaterial && isAiMaterial && (
          <span className="text-muted-foreground text-xs">
            已开启 AI 生成（渲染时生成）
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="ml-1 h-6 px-2 text-xs"
              onClick={() =>
                updateFrame.mutate({
                  frameIndex: frame.index,
                  frameId: frame.id,
                  updates: { visual_source: null },
                })
              }
            >
              取消
            </Button>
          </span>
        )}
        {canUpload && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className={cn("h-7 text-xs", uploadFullWidth && "w-full")}
            title={
              uploadFullWidth ? "上传本地图片/视频替换该帧素材" : undefined
            }
            disabled={
              uploadVisual.isPending ||
              regenPending ||
              clickWindow ||
              batchAudioRunning
            }
            onClick={() => fileRef.current?.click()}
          >
            <Upload className="mr-1 h-3 w-3" />
            {hasMaterial ? "替换" : isVideoSlot ? "上传视频" : "上传图片"}
          </Button>
        )}
        <input
          ref={fileRef}
          type="file"
          accept={accept}
          className="hidden"
          onChange={(e) => {
            const f = e.target.files?.[0];
            if (f)
              uploadVisual.mutate(
                { frameIndex: frame.index, file: f, frameId: frame.id },
                {
                  onSuccess: () => {
                    uploadSeqByKey.set(uploadKey, uploadSeq + 1);
                    bumpUpload();
                    onUploaded?.();
                  },
                },
              );
            e.target.value = "";
          }}
        />
        {uploadVisual.isPending && <Loader2 className="h-3 w-3 animate-spin" />}
      </div>
    </div>
  );
}
