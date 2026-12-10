import { readFileSync } from "node:fs";

import { type Page, type Route } from "@playwright/test";

export type MockVideoTaskStatus =
  | "pending"
  | "processing"
  | "running"
  | "draft"
  | "composing"
  | "qc_repair"
  | "ready"
  | "failed"
  | "cancelled";

export interface MockVideoTask {
  id: string;
  status: MockVideoTaskStatus;
  progress: number;
  task_type?: string;
  title?: string | null;
  created_at?: string;
  updated_at?: string;
  thumbnail_url?: string | null;
  artifact_missing?: boolean;
  delivery?: {
    file_name: string;
    file_size: number | null;
    file_updated_at: string | null;
    media_kind: "video" | "image" | "audio" | "document" | "other";
    exists: boolean;
  } | null;
  error_message?: string | null;
  dirty_frames?: number[];
  course_project_id?: string | null;
  payload?: Record<string, unknown>;
  result?: Record<string, unknown>;
}

export interface MockCourseProject {
  id: string;
  title: string;
  visual_style_preset?: string | null;
  color_palette?: Record<string, string | number | undefined> | null;
  style_anchor_image?: string | null;
  remotion_theme?: string | null;
  font_family?: string | null;
  logo_path?: string | null;
  intro_outro?: {
    intro?: { headline?: string; subtitle?: string };
    outro?: { headline?: string; follow?: string };
  } | null;
  created_at?: string;
  updated_at?: string;
}

export interface MockStoryboardFrame {
  index: number;
  /** 帧稳定身份（2026-12-08 帧身份计划 D1）：32 位十六进制；spec 夹具不带时由 upsertStoryboard 按位置补齐。 */
  id?: string | null;
  narration: string;
  image_prompt?: string | null;
  search_term?: string | null;
  duration?: number;
  visual_url?: string | null;
  local_visual_path?: string | null;
  visual_type?: string | null;
  visual_source?: string | null;
  preview_state?: "running" | "done" | "error";
  preview_error?: string | null;
  regen_state?: "running" | "done" | "error";
  regen_error?: string | null;
  regen_state_at?: string;
  /** PR3（2026-11-29）：失败阶段 / 新视觉是否已提交（后端 PR1 字段）。 */
  regen_failed_stage?: "visual" | "tts" | "srt" | null;
  visual_committed?: boolean | null;
  /** 帧身份计划 PR4（协议 §3.1）：最近一轮预览的身份与时间戳。 */
  preview_state_at?: string | null;
  preview_op_id?: string | null;
  preview_round?: number | null;
  /** 帧身份计划 PR5（协议 §3.1）：最近一轮重生的身份与模式（批量配音逐帧开轮，mode 记 audio_only）。 */
  regen_op_id?: string | null;
  regen_round?: number | null;
  regen_mode?: "all" | "audio_only" | "visual_only" | null;
}

/** 单镜重生脚本化终态（PR3）：由用例排队，mock 在轮询 N 次后落到帧上。 */
export interface MockRegenOutcome {
  state: "done" | "error";
  regen_error?: string | null;
  regen_failed_stage?: "visual" | "tts" | "srt" | null;
  /** done 缺省 true（画面已提交、写新路径）；传 false = 只重生了配音（画面路径/URL 不变）。 */
  visual_committed?: boolean | null;
  /** 落终态前先让 GET storyboard 返回一次「迟到的、本轮开轮之前的画面」：上一轮的 done（带上一轮的 op / round）
   *  或空闲态。前端按帧上的 op 判结案，必须忽略它。 */
  staleDoneFirst?: boolean;
  /** 受理后第几次 storyboard GET 落终态（缺省 2）。 */
  afterPolls?: number;
  /** done 时写入的新本地路径（缺省 visuals/img_000X_<ts>.png）；null = 只有 URL 变化。 */
  newLocalPath?: string | null;
}

/** 单帧预览脚本化终态（帧身份计划 PR4）：由用例按帧 id 排队，mock 在轮询 N 次后落到帧上。 */
export interface MockPreviewOutcome {
  state: "done" | "error";
  preview_error?: string | null;
  /** done 时写的新图 URL（缺省 https://cdn.example/preview-<帧 id 末 4 位>.png）。 */
  visualUrl?: string;
  /** 受理后第几次 storyboard GET 落终态（缺省 2）。 */
  afterPolls?: number;
}

/** mock 的 regenerate 202 响应体（与后端 §3.3 同形：status / op_id / round / started_at / mode）。 */
export interface MockRegenAccepted {
  status: "started" | "already_running" | "replayed";
  op_id: string;
  round: number | null;
  started_at: string | null;
  mode?: string;
}

export interface MockStoryboard {
  title?: string;
  config?: Record<string, unknown>;
  frames?: MockStoryboardFrame[];
  scene_groups?: Array<Record<string, unknown>>;
  total_duration?: number;
  audio_ready?: boolean;
  /** M9（2026-12-09 复核批 PR1）：GET storyboard 由后端从 task payload 合并（恒为 bool）。 */
  audio_regen_running?: boolean;
  status?: string;
  progress?: number;
}

export interface RecordedRequest {
  method: string;
  url: string;
  body: unknown;
}

/** 任务详情 GET 的服务端视角：taskId + 响应时的 status（验证轮询停机用）。 */
export interface RecordedTaskDetailRequest {
  taskId: string;
  status: MockVideoTaskStatus;
}

/** 一次性失败注入的槽位（与各自的 failNext* 一一对应）。 */
type FailureSlot = "recompose" | "frameUpdate" | "bulkDisable";

export interface MockVideoAPI {
  readonly createRequests: RecordedRequest[];
  readonly frameUpdateRequests: RecordedRequest[];
  /** DELETE /tasks/{id}/storyboard/frames/{i}（帧身份计划 D3 起有处理器）：所带的 X-Frame-Id，未带为 null。 */
  readonly frameDeleteRequests: {
    method: string;
    url: string;
    frameId: string | null;
  }[];
  readonly uploadVisualRequests: RecordedRequest[];
  readonly renderRequests: RecordedRequest[];
  readonly downloadRequests: RecordedRequest[];
  readonly retryRequests: RecordedRequest[];
  readonly deleteRequests: RecordedRequest[];
  readonly projectRequests: RecordedRequest[];
  /** POST /tasks/{id}/frames/{i}/regenerate（付费重生——零请求断言用）。 */
  readonly regenerateRequests: RecordedRequest[];
  /** 同一批 regenerate 请求的身份（帧身份计划 PR5）：所带的 X-Frame-Id、Idempotency-Key（= 本次点击的 op id）与模式。 */
  readonly frameRegenRequests: {
    method: string;
    url: string;
    frameId: string | null;
    opId: string | null;
    mode: string;
  }[];
  /** 每次 regenerate 202 响应体里服务端给的那一轮（status / op_id / round / mode）。 */
  readonly frameRegenResponses: MockRegenAccepted[];
  /** GET /tasks/{id}/frames/{i}/visual（缩略图请求记录——非目标零新增请求断言用，2026-12-03 分镜画面隔离）。 */
  readonly visualRequests: RecordedRequest[];
  /** PR3：POST /frames/{i}/regenerate/dismiss（放弃重生）记录。 */
  readonly dismissRequests: RecordedRequest[];
  /** PR3：排队一次重生终态（mock 在轮询中落到帧上，驱动 running→done/error）。按路径 index 找到那一帧后以帧 id 记账，
   *  只落在正在 running 的那一帧上——受理前的轮询不消费；夹具直接播种的 running 帧同样会被消费。 */
  queueRegenOutcome(
    taskId: string,
    frameIndex: number,
    outcome: MockRegenOutcome,
  ): void;
  /** POST /tasks/{id}/frames/{i}/preview 记录（帧身份计划 PR4）：所带的 X-Frame-Id 与 Idempotency-Key。 */
  readonly framePreviewRequests: {
    method: string;
    url: string;
    frameId: string | null;
    opId: string | null;
  }[];
  /** 每次 preview 202 响应体里服务端给的那一轮（status / op_id / round）。 */
  readonly framePreviewResponses: {
    status: string;
    op_id: string;
    round: number | null;
  }[];
  /**
   * 排队一次单帧预览终态（按帧 id：在途期间前面的帧被删也不串）。
   * `frameId` 须是帧上的 `id`（与受理登记、删帧清理用的 `frameOpKey` 同一口径），否则这一期不会被消费。
   */
  queuePreviewOutcome(
    taskId: string,
    frameId: string,
    outcome: MockPreviewOutcome,
  ): void;
  /** 下一次 POST preview：mock 照常受理（写 running + 开轮），但响应在代理上丢了（连接重置）。 */
  dropNextPreviewResponse(): void;
  /** 下一次 POST regenerate：同上——客户端看到网络错误，用同一个 Idempotency-Key 重发。 */
  dropNextRegenResponse(): void;
  /** PR3：字幕夹具（GET /subtitle 返回；PUT 保存后置锁）。 */
  seedSubtitle(
    taskId: string,
    cues: Array<{ start: string; end: string; text: string }>,
  ): void;
  /** PR3：下一次 PUT /subtitle 返回 ass_warning（SRT 已保存但 ASS 派生失败）。 */
  warnNextSubtitleAss(warning: string): void;
  readonly subtitleSaveRequests: RecordedRequest[];
  /** POST /tasks/{id}/storyboard/visual-source/bulk（一键关闭图文镜）。 */
  readonly bulkDisableRequests: RecordedRequest[];
  /** GET /tasks/{id}（任务详情轮询）。 */
  readonly taskDetailRequests: RecordedTaskDetailRequest[];
  readonly createdTaskId: string | undefined;
  seedTask(task: Partial<MockVideoTask> & { id: string }): void;
  clearTasks(): void;
  failNextList(status?: number): void;
  clearListFailure(): void;
  failNextRetry(status: 409): void;
  /** 下一次 PUT /tasks/{id}/storyboard/frames/{i}（保存 / 切来源 / 改版式共用）失败。 */
  failNextFrameUpdate(status?: number, detail?: unknown): void;
  /** 下一次 POST /tasks/{id}/storyboard/visual-source/bulk 失败。 */
  failNextBulkDisableGraphic(status?: number, detail?: unknown): void;
  seedProject(project: MockCourseProject): MockCourseProject;
  project(id: string): MockCourseProject | undefined;
  setTaskStatus(
    taskId: string,
    status: MockVideoTaskStatus,
    options?: { progress?: number; errorMessage?: string | null },
  ): void;
  upsertStoryboard(
    taskId: string,
    storyboard: MockStoryboard | undefined,
  ): void;
  failNextCreate(status: 422 | 503, detail: unknown): void;
  task(taskId: string): MockVideoTask | undefined;
}

const CREATED_TASK_ID = "vg-created-e2e";

const VOICES = [
  {
    id: "doubao:zh_female_vv_uranus_bigtts",
    name: "Vivi2.0",
    locale: "zh-CN",
    gender: "Female",
    provider: "doubao",
  },
  {
    id: "doubao:zh_female_yingyujiaoxue_uranus_bigtts",
    name: "Tina2.0",
    locale: "zh-CN",
    gender: "Female",
    provider: "doubao",
  },
  {
    id: "doubao:zh_male_m191_uranus_bigtts",
    name: "云舟2.0",
    locale: "zh-CN",
    gender: "Male",
    provider: "doubao",
  },
  {
    id: "doubao:zh_male_liufei_uranus_bigtts",
    name: "刘飞2.0",
    locale: "zh-CN",
    gender: "Male",
    provider: "doubao",
  },
];

const BGM = {
  built_in: [
    {
      id: "morning_piano",
      name: "清晨钢琴",
      preview_url: "/api/video/bgm/morning_piano/preview",
      source: "built-in",
      tags: ["钢琴"],
      duration: 179,
    },
  ],
  custom: [],
};

function now(): string {
  return new Date().toISOString();
}

function brief(task: MockVideoTask) {
  return {
    id: task.id,
    user_id: "e2e-user",
    domain: "video_gen",
    task_type: task.task_type ?? "ai_image",
    status: task.status,
    progress: task.progress,
    title: task.title ?? null,
    error_message: task.error_message ?? null,
    retry_count: 0,
    dirty_frames: task.dirty_frames ?? [],
    created_at: task.created_at ?? null,
    updated_at: task.updated_at ?? null,
    thumbnail_url: task.thumbnail_url ?? null,
    artifact_missing: task.artifact_missing ?? false,
    delivery: task.delivery,
    cost: null,
    currency: null,
    course_project_id: task.course_project_id ?? null,
  };
}

function detail(task: MockVideoTask) {
  return {
    ...brief(task),
    payload: task.payload ?? {},
    result: task.result ?? {},
  };
}

function json(route: Route, status: number, body: unknown) {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

/** 后端 D3 的固定 409 文案（routers/video_gen.py `_FRAME_GONE_DETAIL`），逐字。 */
const FRAME_GONE_DETAIL = "该镜已被删除或位置已变化，请刷新后重试";

/** mock 帧 id：32 位十六进制（与线上 uuid4().hex 同形）。 */
function mockFrameId(seq: number): string {
  return seq.toString(16).padStart(32, "0");
}

/**
 * 帧稳定身份（2026-12-08 帧身份计划 D3）：带 `X-Frame-Id` → 按帧 id 定位，盘上没有 → "gone"（调用方回 409
 * 固定文案：过期页面上另一个标签页删过帧）；不带头 → 按路径 index（旧客户端）。
 */
function locateFrame(
  route: Route,
  storyboard: MockStoryboard | undefined,
  frameIndex: number,
): MockStoryboardFrame | "gone" | null {
  const frameId = route.request().headers()["x-frame-id"];
  const frames = storyboard?.frames ?? [];
  if (frameId) {
    return frames.find((frame) => frame.id === frameId) ?? "gone";
  }
  return frames.find((frame) => frame.index === frameIndex) ?? null;
}

function parseBody(route: Route): unknown {
  const text = route.request().postData();
  if (!text) return undefined;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return text;
  }
}

/**
 * 单帧操作（预览 / 重生）的在途登记与排队终态的键：taskId + 帧 id。受理登记、删帧清理、排队终态都经这两个函数——
 * 各写各的键会让条目对不上、留下脏在途登记。
 */
function opKey(taskId: string, frameId: string): string {
  return `${taskId}:${frameId}`;
}

function frameOpKey(taskId: string, frame: MockStoryboardFrame): string {
  // upsertStoryboard 已给每帧补 id；真缺 id 说明绕过了它，直接报错而不是静默落空
  if (!frame.id) throw new Error("mock 帧缺 id：upsertStoryboard 应已补齐");
  return opKey(taskId, frame.id);
}

/** 排队终态（预览 / 重生共用形态）：`round` = 绑定的轮次；尚未绑定 = null。 */
interface QueuedOutcome {
  round: number | null;
}

/**
 * 开新一轮时认领这一帧上尚未绑定的排队终态；已绑在别的轮次上的作废——上一轮没消费完就结束的条目
 * 不得落到新一轮上。两个单帧 handler 的开轮处各调一次。
 */
function claimQueuedOutcome<Q extends QueuedOutcome>(
  queue: Map<string, Q>,
  key: string,
  round: number,
): void {
  const queued = queue.get(key);
  if (!queued) return;
  if (queued.round === null) queued.round = round;
  else if (queued.round !== round) queue.delete(key);
}

/**
 * 受理被拒（非 202）时作废这一帧上尚未绑定的排队终态：这次请求不会有新一轮来消费它，留着会在同帧
 * 下一轮 running 时落到错误的轮次上。已绑定的不动——它属于正在消费它的那一轮。`frameId` 由调用方
 * 解析（X-Frame-Id，或按路径下标在盘面上找）；定不到帧（null）时无从作废。
 */
function abandonUnboundOutcome<Q extends QueuedOutcome>(
  queue: Map<string, Q>,
  taskId: string,
  frameId: string | null,
): void {
  if (frameId === null) return;
  const key = opKey(taskId, frameId);
  const queued = queue.get(key);
  if (queued && queued.round === null) queue.delete(key);
}

/** 与后端入口规则同口径（R-11）：各 mode 覆盖哪些失败阶段（RegenerateFrameRequest.mode 的 Literal 集）。 */
const REGEN_STAGE_COVERS: Record<string, string[]> = {
  all: ["visual", "tts", "srt"],
  visual_only: ["visual"],
  audio_only: ["tts", "srt"],
};

/**
 * 重生终态写到帧上的字段（与后端 `_set_regen_state` 口径一致）：
 * - done：`visual_committed` 缺省 true（画面已提交、写新版本化路径）；false = 只重生了配音，画面不动；
 *   `newLocalPath` 为 null = 只有 Provider URL 变化（同路径覆盖）。
 * - error：带 stage / committed；显式 `regen_failed_stage: null` = stale 折算（无阶段），缺省才是画面阶段；
 *   committed 的 error 模拟部分成功（新画面已落盘、后续阶段失败）。
 */
function regenTerminalPatch(
  idx: number,
  outcome: MockRegenOutcome,
  at: string,
): Partial<MockStoryboardFrame> {
  const stamp = Date.now();
  const pad = String(idx).padStart(4, "0");
  const newPath = outcome.newLocalPath ?? `visuals/img_${pad}_${stamp}.png`;
  const settled = { regen_state_at: at, regen_error: null };
  if (outcome.state === "done") {
    const committed = outcome.visual_committed ?? true;
    if (!committed) {
      return {
        ...settled,
        regen_state: "done",
        regen_failed_stage: null,
        visual_committed: false,
      };
    }
    const media =
      outcome.newLocalPath === null
        ? { visual_url: `https://cdn.example/new-${idx}.png` }
        : { local_visual_path: newPath };
    return {
      ...settled,
      regen_state: "done",
      regen_failed_stage: null,
      visual_committed: true,
      ...media,
    };
  }
  const committed = outcome.visual_committed ?? false;
  return {
    regen_state: "error",
    regen_state_at: at,
    regen_error:
      outcome.regen_error ?? `第 ${idx + 1} 镜画面重生失败：provider down`,
    regen_failed_stage:
      "regen_failed_stage" in outcome ? outcome.regen_failed_stage : "visual",
    visual_committed: committed,
    ...(committed ? { local_visual_path: newPath } : {}),
  };
}

/**
 * 单帧预览终态写到帧上的字段（帧身份计划 PR4；帧上的 preview_op_id / preview_round 不动——终态守卫只认本轮）。
 */
function previewTerminalPatch(
  frameKey: string,
  outcome: MockPreviewOutcome,
): Partial<MockStoryboardFrame> {
  if (outcome.state === "done") {
    return {
      preview_state: "done",
      preview_state_at: now(),
      preview_error: null,
      visual_url:
        outcome.visualUrl ??
        `https://cdn.example/preview-${frameKey.slice(-4)}.png`,
    };
  }
  return {
    preview_state: "error",
    preview_state_at: now(),
    preview_error: outcome.preview_error ?? "预览生成失败：provider down",
  };
}

let _sampleWebp: Buffer | null = null;
/** 样例图字节（进程内缓存一次）：帧画面缩略图 GET 的基底，尾部按帧追加标记。 */
function sampleWebpBytes(): Buffer {
  _sampleWebp ??= readFileSync(
    `${process.cwd()}/public/course-samples/knowledge-card.webp`,
  );
  return _sampleWebp;
}

/**
 * Stateful video-gen API mock. All response shapes mirror the routes listed in
 * docs/plans/2026-10-16-frontend-e2e-main-flows-plan.md §1.3.
 */
export function mockVideoAPI(page: Page): MockVideoAPI {
  const tasks = new Map<string, MockVideoTask>();
  const projects = new Map<string, MockCourseProject>();
  const storyboards = new Map<string, MockStoryboard | undefined>();
  const createRequests: RecordedRequest[] = [];
  const frameUpdateRequests: RecordedRequest[] = [];
  const frameDeleteRequests: {
    method: string;
    url: string;
    frameId: string | null;
  }[] = [];
  const uploadVisualRequests: RecordedRequest[] = [];
  const renderRequests: RecordedRequest[] = [];
  const downloadRequests: RecordedRequest[] = [];
  const retryRequests: RecordedRequest[] = [];
  const deleteRequests: RecordedRequest[] = [];
  const projectRequests: RecordedRequest[] = [];
  const regenerateRequests: RecordedRequest[] = [];
  // 帧身份计划 PR4：单帧预览的在途登记（按 taskId + 帧 id，值 = 那一轮）、请求记录与 202 响应记录
  const previewInflight = new Map<
    string,
    {
      opId: string;
      round: number | null;
      /** 批量预览登记时还没开轮 → null（后端 `_op_response` 的 started_at 同样为 null）。 */
      startedAt: string | null;
      aliases: string[];
    }
  >();
  const framePreviewRequests: {
    method: string;
    url: string;
    frameId: string | null;
    opId: string | null;
  }[] = [];
  const framePreviewResponses: {
    status: string;
    op_id: string;
    round: number | null;
  }[] = [];
  let dropPreviewResponse = false;
  let previewOpSeq = 0;
  const visualRequests: RecordedRequest[] = [];
  const dismissRequests: RecordedRequest[] = [];
  const subtitles = new Map<
    string,
    {
      cues: Array<{ start: string; end: string; text: string }>;
      locked: boolean;
    }
  >();
  let subtitleAssWarning: string | null = null;
  const subtitleSaveRequests: RecordedRequest[] = [];
  // PR3 / 帧身份计划 PR5：排队中的重生终态（键 = taskId + 帧 id，只落在正在 running 的那一帧上），
  // 每次 storyboard GET 递减 afterPolls。`round` = 绑定的轮次（见 claimQueuedOutcome）：用例在 POST 之前
  // 排队时还没有轮次号（null），由之后开始的那一轮认领——一条排队终态只属于一轮。
  const regenQueue = new Map<
    string,
    {
      outcome: MockRegenOutcome;
      pollsLeft: number;
      servedStale: boolean;
      round: number | null;
    }
  >();
  // 帧身份计划 PR5：单帧重生的在途登记（按 taskId + 帧 id，值 = 那一轮）、请求记录与 202 响应记录
  const regenInflight = new Map<
    string,
    {
      opId: string;
      /** 批量配音登记时还没开轮 → null（D8）。 */
      round: number | null;
      startedAt: string | null;
      aliases: string[];
      mode: string;
      /** 本轮开轮之前该帧的重生字段（「迟到的开轮前画面」用它回放；缺的键显式为 undefined）。 */
      beforeRound: Partial<MockStoryboardFrame>;
    }
  >();
  const frameRegenRequests: {
    method: string;
    url: string;
    frameId: string | null;
    opId: string | null;
    mode: string;
  }[] = [];
  const frameRegenResponses: MockRegenAccepted[] = [];
  let dropRegenResponse = false;
  let regenOpSeq = 0;
  // 2026-12-09 复核批 Task 3.4：批量入口的登记（/preview-all 的任务级去重 + 批量 op id 序号）。
  const previewAllRunning = new Set<string>();
  let batchOpSeq = 0;
  // PR3：重新合成脚本化——composing 后第 N 次 task GET 翻 ready 并更新交付时间、清 dirty
  // 按任务记的重合成脚本（composing 后第 N 次 task GET 翻 ready），多任务互不覆盖
  const pendingRecompose = new Map<string, number>();
  const bulkDisableRequests: RecordedRequest[] = [];
  const taskDetailRequests: RecordedTaskDetailRequest[] = [];
  let failCreate: { status: 422 | 503; detail: unknown } | undefined;
  // 帧身份计划 PR4：排队中的单帧预览终态（键 = taskId + 帧 id），每次 storyboard GET 递减 afterPolls；
  // `round` = 绑定的轮次（口径同 regenQueue）
  const previewQueue = new Map<
    string,
    { outcome: MockPreviewOutcome; pollsLeft: number; round: number | null }
  >();
  let failListStatus: number | undefined;
  /** 一次性失败注入，按槽位索引：命中即取出（下一次请求恢复正常）。 */
  const failures: Partial<
    Record<FailureSlot, { status: number; detail: unknown }>
  > = {};

  /** 命中则取出并直接下发错误响应；未注入返回 undefined，调用方继续正常分支。 */
  function consumeFailure(
    route: Route,
    slot: FailureSlot,
  ): Promise<void> | undefined {
    const failure = failures[slot];
    if (!failure) return undefined;
    delete failures[slot];
    return json(route, failure.status, { detail: failure.detail });
  }
  let createdTaskId: string | undefined;
  let projectSequence = 0;

  function seedTask(input: Partial<MockVideoTask> & { id: string }) {
    const seededAt = now();
    const task: MockVideoTask = {
      status: "draft",
      progress: 0,
      task_type: "ai_image",
      error_message: null,
      dirty_frames: [],
      created_at: seededAt,
      updated_at: seededAt,
      ...input,
    };
    tasks.set(task.id, task);
    if (!storyboards.has(task.id)) storyboards.set(task.id, undefined);
    return task;
  }

  function clearTasks() {
    tasks.clear();
    storyboards.clear();
    createdTaskId = undefined;
  }

  function seedProject(input: MockCourseProject) {
    const seededAt = now();
    const project = {
      created_at: seededAt,
      updated_at: seededAt,
      ...input,
    };
    projects.set(project.id, project);
    return project;
  }

  function projectResponse(project: MockCourseProject) {
    return {
      user_id: "e2e-user",
      character_sheets: [],
      prop_assets: [],
      voice_id: "",
      tts_speed: null,
      subtitle_style: "default",
      ...project,
    };
  }

  function setTaskStatus(
    taskId: string,
    status: MockVideoTaskStatus,
    options?: { progress?: number; errorMessage?: string | null },
  ) {
    const task = tasks.get(taskId);
    if (!task) throw new Error(`task fixture must exist: ${taskId}`);
    task.status = status;
    task.progress = options?.progress ?? (status === "ready" ? 100 : 0);
    task.error_message = options?.errorMessage ?? null;
    const storyboard = storyboards.get(taskId);
    if (storyboard?.frames) {
      storyboard.status = status;
      storyboard.progress = task.progress;
    }
  }

  /** 新增帧（POST storyboard/frames）的 id 序号：从 4096 起，不与按位置补的夹具 id 撞。 */
  let addedFrameSeq = 4096;

  function upsertStoryboard(taskId: string, storyboard: MockStoryboard) {
    // 帧身份计划 D1：mock 的帧一律有 id——线上可编辑态 GET 时即已迁移。spec 夹具不带 id 时按位置补（就地改：
    // spec 与 mock 共用同一引用的现状不变），自带的保留。
    storyboard.frames?.forEach((frame, i) => {
      frame.id ??= mockFrameId(i);
    });
    // 在途登记跟着盘面走：替换之后盘上已经找不到、或已不是那一轮 running 的帧，它的在途登记与排队终态
    // 一并作废——用例在途期间重写夹具后，同一帧 id 的 POST 会被旧登记判成 already_running / replayed，
    // 永远不开轮。仍是那一轮 running 的帧（在途期间删了别的帧）原样保留，跟踪不串。
    const framesById = new Map(
      (storyboard.frames ?? []).map((frame) => [frame.id, frame] as const),
    );
    for (const key of regenInflight.keys()) {
      if (!key.startsWith(`${taskId}:`)) continue;
      const frame = framesById.get(key.slice(taskId.length + 1));
      if (
        frame?.regen_state === "running" &&
        frame.regen_op_id === regenInflight.get(key)?.opId
      ) {
        continue;
      }
      regenInflight.delete(key);
      regenQueue.delete(key);
    }
    for (const key of previewInflight.keys()) {
      if (!key.startsWith(`${taskId}:`)) continue;
      const frame = framesById.get(key.slice(taskId.length + 1));
      if (
        frame?.preview_state === "running" &&
        frame.preview_op_id === previewInflight.get(key)?.opId
      ) {
        continue;
      }
      previewInflight.delete(key);
      previewQueue.delete(key);
    }
    storyboards.set(taskId, storyboard);
  }

  seedTask({ id: CREATED_TASK_ID, status: "processing", progress: 10 });
  storyboards.set(CREATED_TASK_ID, { status: "generating", progress: 10 });

  void page.route("**/api/video/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    const method = request.method();

    if (method === "POST" && path === "/api/video/create") {
      const body = parseBody(route);
      createRequests.push({ method, url: path, body });
      if (failCreate) {
        const failure = failCreate;
        failCreate = undefined;
        return json(route, failure.status, { detail: failure.detail });
      }
      const input = body as { video_type?: string; title?: string };
      const task = seedTask({
        id: CREATED_TASK_ID,
        status: "processing",
        progress: 10,
        task_type: input.video_type ?? "ai_image",
        title: input.title ?? null,
        payload: input as Record<string, unknown>,
      });
      storyboards.set(task.id, { status: "generating", progress: 10 });
      createdTaskId = task.id;
      return json(route, 200, [brief(task)]);
    }

    if (path === "/api/video/projects") {
      if (method === "GET") {
        return json(route, 200, [...projects.values()].map(projectResponse));
      }
      if (method === "POST") {
        const body = parseBody(route) as Partial<MockCourseProject>;
        projectRequests.push({ method, url: path, body });
        projectSequence += 1;
        const project = seedProject({
          id: `project-e2e-${projectSequence}`,
          title: body.title ?? "未命名项目",
          visual_style_preset: body.visual_style_preset ?? null,
          color_palette: body.color_palette ?? null,
        });
        return json(route, 200, projectResponse(project));
      }
    }

    const projectMatch = /^\/api\/video\/projects\/([^/]+)(?:\/(.*))?$/.exec(
      path,
    );
    if (projectMatch) {
      const projectId = decodeURIComponent(projectMatch[1] ?? "");
      const suffix = projectMatch[2] ?? "";
      const project = projects.get(projectId);
      if (!project) return json(route, 404, { detail: "Project not found" });
      if (suffix === "style-anchor-image" && method === "GET") {
        if (!project.style_anchor_image) {
          return json(route, 404, { detail: "Anchor image not found" });
        }
        return route.fulfill({
          status: 200,
          path: `${process.cwd()}/public/course-samples/knowledge-card.webp`,
          contentType: "image/webp",
        });
      }
      if (!suffix && method === "GET") {
        return json(route, 200, projectResponse(project));
      }
      if (!suffix && method === "PUT") {
        const body = parseBody(route) as Partial<MockCourseProject>;
        projectRequests.push({ method, url: path, body });
        Object.assign(project, body, { updated_at: now() });
        return json(route, 200, projectResponse(project));
      }
      if (!suffix && method === "DELETE") {
        projectRequests.push({ method, url: path, body: undefined });
        projects.delete(projectId);
        return route.fulfill({ status: 204, body: "" });
      }
    }

    if (method === "GET" && path === "/api/video/tasks") {
      if (failListStatus !== undefined) {
        return json(route, failListStatus, { detail: "Mock list failure" });
      }
      return json(route, 200, [...tasks.values()].map(brief));
    }

    if (method === "GET" && path === "/api/video/voices") {
      return json(route, 200, VOICES);
    }

    if (path.endsWith("/preview") && path.includes("/voices/")) {
      return route.fulfill({
        status: 200,
        contentType: "audio/mpeg",
        body: Buffer.alloc(0),
      });
    }

    if (method === "GET" && path === "/api/video/bgm") {
      return json(route, 200, BGM);
    }

    if (path.endsWith("/preview") && path.includes("/bgm/")) {
      return route.fulfill({
        status: 200,
        contentType: "audio/mpeg",
        body: Buffer.alloc(0),
      });
    }

    if (method === "GET" && path === "/api/video/templates") {
      return json(route, 200, []);
    }

    if (method === "GET" && path === "/api/video/providers") {
      return json(route, 200, { image: [], video: [] });
    }

    const taskMatch = /^\/api\/video\/tasks\/([^/]+)(?:\/(.*))?$/.exec(path);
    if (taskMatch) {
      const taskId = decodeURIComponent(taskMatch[1] ?? "");
      const suffix = taskMatch[2] ?? "";
      const task = tasks.get(taskId);

      if (!task) return json(route, 404, { detail: "Task not found" });

      if (!suffix && method === "GET") {
        taskDetailRequests.push({ taskId, status: task.status });
        const pollsLeft = pendingRecompose.get(taskId);
        if (pollsLeft !== undefined && task.status === "composing") {
          if (pollsLeft - 1 <= 0) {
            pendingRecompose.delete(taskId);
            setTaskStatus(taskId, "ready", { progress: 100 });
            task.dirty_frames = [];
            task.delivery = {
              ...(task.delivery ?? {
                file_name: "output.mp4",
                file_size: 1024,
                media_kind: "video" as const,
                exists: true,
              }),
              file_updated_at: now(),
            };
          } else {
            pendingRecompose.set(taskId, pollsLeft - 1);
          }
        }
        return json(route, 200, detail(task));
      }

      if (!suffix && method === "DELETE") {
        deleteRequests.push({ method, url: path, body: undefined });
        tasks.delete(taskId);
        storyboards.delete(taskId);
        return route.fulfill({ status: 204, body: "" });
      }

      if (suffix === "recompose" && method === "POST") {
        retryRequests.push({ method, url: path, body: parseBody(route) });
        const failure = consumeFailure(route, "recompose");
        if (failure) return failure;
        setTaskStatus(taskId, "composing", { progress: 35 });
        // PR3：脚本化——composing 后第 2 次 task GET 翻 ready、更新交付时间、清 dirty（成片为新产物）
        pendingRecompose.set(taskId, 2);
        return json(route, 200, { task_id: taskId, status: "composing" });
      }

      if (suffix === "storyboard" && method === "GET") {
        const storyboard = storyboards.get(taskId);
        if (!storyboard) {
          return json(route, 404, { detail: "Storyboard not found" });
        }
        // PR3 / 帧身份计划 PR5：排队中的重生终态在轮询中落到帧上（按帧 id：在途期间前面的帧被删也不串），
        // 含「迟到的开轮前画面」乱序序列。只落在正在 running 的那一帧上——POST 到达前的轮询不得把 pollsLeft
        // 耗光；夹具直接播种的 running 帧（他标签页 / 批量配音发起）同样会被消费。终态同时写回 storyboards 里
        // 存的那一份（dismiss 端点与后续 GET 看的都是它），否则下一次 GET 又把该帧报回 running。
        const payload: MockStoryboard = structuredClone(storyboard);
        for (const [key, entry] of regenQueue) {
          if (!key.startsWith(`${taskId}:`)) continue;
          const frameId = key.slice(taskId.length + 1);
          const f = payload.frames?.find((fr) => fr.id === frameId);
          if (!f) {
            // 帧已不存在（用例重写了 storyboard）：过期终态直接丢弃，避免之后被意外消费
            regenQueue.delete(key);
            regenInflight.delete(key);
            continue;
          }
          if (f.regen_state !== "running") continue;
          // 绑定轮次：开轮处认领过的不动；用例在开轮之后才排队的，按第一次被消费时的帧上轮次绑定——
          // 这一轮没消费完就结束的条目不得落到同帧下一轮上（下一轮开轮时作废）
          entry.round ??= f.regen_round ?? null;
          if (entry.round !== null && f.regen_round !== entry.round) {
            regenQueue.delete(key); // 绑定的那一轮已经被别的写盘结束
            continue;
          }
          if (entry.outcome.staleDoneFirst && !entry.servedStale) {
            // 只出现在这一次响应里（payload 是克隆，不回写）：回放本轮开轮之前该帧的重生字段——上一轮的
            // done 带着上一轮的 op / round。夹具播种的 running 帧没有这份快照，退回「不带 op 的旧 done」。
            entry.servedStale = true;
            const base = Date.parse(f.regen_state_at ?? now());
            Object.assign(
              f,
              regenInflight.get(key)?.beforeRound ?? {
                regen_state: "done",
                regen_state_at: new Date(
                  (Number.isNaN(base) ? Date.now() : base) - 60_000,
                ).toISOString(),
                regen_error: null,
                regen_failed_stage: null,
                regen_op_id: null,
                regen_round: null,
                regen_mode: null,
              },
            );
            continue;
          }
          entry.pollsLeft -= 1;
          if (entry.pollsLeft > 0) continue;
          regenQueue.delete(key);
          regenInflight.delete(key);
          // 帧上的 op / round / mode 不动——终态守卫只认本轮
          const patch = regenTerminalPatch(f.index, entry.outcome, now());
          Object.assign(f, patch);
          const stored = storyboard.frames?.find((fr) => fr.id === frameId);
          if (stored) Object.assign(stored, patch);
          if (entry.outcome.state === "done") {
            const task = tasks.get(taskId);
            if (task && !task.dirty_frames?.includes(f.index)) {
              task.dirty_frames = [...(task.dirty_frames ?? []), f.index];
            }
          }
        }
        // 帧身份计划 PR4：排队中的单帧预览终态按帧 id 落到帧上（在途期间前面的帧被删也不串）；
        // 同时写回 storyboards 里存的那份（后续 GET 看的是它）。帧已不存在 → 这一期作废。
        for (const [key, entry] of previewQueue) {
          if (!key.startsWith(`${taskId}:`)) continue;
          const frameKey = key.slice(taskId.length + 1);
          const f = payload.frames?.find((fr) => fr.id === frameKey);
          if (!f) {
            previewQueue.delete(key);
            previewInflight.delete(key);
            continue;
          }
          // 只消费「本轮已受理」的排队终态：POST 到达前的刷新（别的帧在途触发的轮询等）不得把 pollsLeft 耗光——
          // 否则补丁落在帧还没写 op 的时刻，前端按「op_id 等于本轮」判结案会忽略它，而排队条目已被消费，用例只能等到超时
          if (!previewInflight.has(key)) continue;
          // 绑定轮次（口径同 regenQueue）：按当前在途的那一轮绑定；对不上说明绑定的那一轮已经结束
          entry.round ??= previewInflight.get(key)?.round ?? null;
          if (
            entry.round !== null &&
            previewInflight.get(key)?.round !== entry.round
          ) {
            previewQueue.delete(key);
            continue;
          }
          entry.pollsLeft -= 1;
          if (entry.pollsLeft > 0) continue;
          previewQueue.delete(key);
          previewInflight.delete(key);
          // 只回写终态补丁本身：payload 是克隆，上面的 regenQueue 循环可能刚给同一帧打过一次性的 stale 补丁
          //（只该出现在这一次响应里），整帧回写会把它持久化进 storyboards
          const patch = previewTerminalPatch(frameKey, entry.outcome);
          Object.assign(f, patch);
          const stored = storyboard.frames?.find((fr) => fr.id === frameKey);
          if (stored) Object.assign(stored, patch);
        }
        // M9（2026-12-09 复核批 PR1）：与后端同口径——GET storyboard 合并 task payload 的
        // audio_regen_running（恒为 bool；课程分镜页读这个实时字段）
        payload.audio_regen_running =
          task.payload?.audio_regen_running === true;
        return json(route, 200, payload);
      }

      if (suffix === "thumbnail" && method === "GET") {
        if (task.artifact_missing || !task.thumbnail_url) {
          return json(route, 404, { detail: "Thumbnail not found" });
        }
        return route.fulfill({
          status: 200,
          path: `${process.cwd()}/public/course-samples/knowledge-card.webp`,
          contentType: "image/webp",
        });
      }

      if (suffix === "download" && method === "GET") {
        downloadRequests.push({ method, url: path, body: undefined });
        return route.fulfill({
          status: 200,
          path: `${process.cwd()}/public/course-samples/image-motion.mp4`,
          contentType: "video/mp4",
        });
      }

      if (suffix === "events" && method === "GET") {
        return route.fulfill({
          status: 200,
          contentType: "text/event-stream",
          body: "event: done\ndata: {}\n\n",
        });
      }

      if (suffix === "render" && method === "POST") {
        renderRequests.push({ method, url: path, body: parseBody(route) });
        setTaskStatus(taskId, "composing", { progress: 35 });
        return json(route, 200, { ok: true });
      }

      if (suffix.startsWith("storyboard/frames/") && method === "PUT") {
        const updates = parseBody(route) as Record<string, unknown>;
        frameUpdateRequests.push({
          method,
          url: path,
          body: updates,
        });
        const frameFailure = consumeFailure(route, "frameUpdate");
        if (frameFailure) return frameFailure;
        const frameIndex = Number(suffix.split("/").pop());
        const storyboard = storyboards.get(taskId);
        const located = locateFrame(route, storyboard, frameIndex);
        if (located === "gone") {
          return json(route, 409, { detail: FRAME_GONE_DETAIL });
        }
        // 与后端同口径：不带头且 index 越界 → 400（修前回 200 + 原 storyboard，前端的 4xx 处理在 e2e 里成了盲区）
        if (!located) {
          return json(route, 400, {
            detail: `frame_index ${frameIndex} out of range (0-${
              (storyboard?.frames?.length ?? 1) - 1
            })`,
          });
        }
        if (storyboard?.frames) {
          const target = located;
          storyboard.frames = storyboard.frames.map((frame) =>
            frame === target ? { ...frame, ...updates } : frame,
          );
        }
        return json(route, 200, {
          storyboard,
          updated: Object.fromEntries(
            Object.keys(updates).map((key) => [String(located.index), key]),
          ),
        });
      }

      if (suffix.startsWith("storyboard/frames/") && method === "DELETE") {
        // 帧身份计划 D3：带 X-Frame-Id 删的是用户点的那一帧；盘上没有 → 409 固定文案、不删任何帧。
        const frameIndex = Number(suffix.split("/").pop());
        const storyboard = storyboards.get(taskId);
        const located = locateFrame(route, storyboard, frameIndex);
        frameDeleteRequests.push({
          method,
          url: path,
          frameId: route.request().headers()["x-frame-id"] ?? null,
        });
        if (located === "gone") {
          return json(route, 409, { detail: FRAME_GONE_DETAIL });
        }
        // 与后端同口径：不带头且 index 越界 → 400（修前回 200 "deleted" 假成功）
        if (!located) {
          return json(route, 400, { detail: "Invalid frame index" });
        }
        if (storyboard?.frames) {
          const target = located;
          storyboard.frames = storyboard.frames
            .filter((frame) => frame !== target)
            .map((frame, index) => ({ ...frame, index }));
          // 帧在途中被删：它的在途登记与排队终态一并作废（后端同口径：不写任何状态，删除本轮产物）
          previewInflight.delete(frameOpKey(taskId, target));
          previewQueue.delete(frameOpKey(taskId, target));
          regenInflight.delete(frameOpKey(taskId, target));
          regenQueue.delete(frameOpKey(taskId, target));
        }
        return json(route, 200, { status: "deleted" });
      }

      if (suffix === "storyboard/visual-source/bulk" && method === "POST") {
        const body = parseBody(route) as { action?: string } | undefined;
        bulkDisableRequests.push({ method, url: path, body });
        if (body?.action !== "disable_graphic") {
          return json(route, 422, { detail: "Unsupported bulk action" });
        }
        const failure = consumeFailure(route, "bulkDisable");
        if (failure) return failure;
        const storyboard = storyboards.get(taskId);
        if (!storyboard?.frames) {
          return json(route, 404, {
            detail: "Storyboard not found for this task",
          });
        }
        // 与后端一致：graphic → null（=主引擎）；graphic_spec 保留（前端 api.ts 同约定）
        let disabled = 0;
        storyboard.frames = storyboard.frames.map((frame) => {
          if (frame.visual_source !== "graphic") return frame;
          disabled += 1;
          return { ...frame, visual_source: null };
        });
        return json(route, 200, { disabled });
      }

      // 2026-12-09 复核批 Task 3.4：批量入口与后端同口径（routers/video_gen.py 的 regenerate_all_audio /
      // preview_all_frames）。批量登记的帧「还没开轮」——批量期间帧级请求得到 already_running、该帧的批量
      // op_id、round 为 null（D8）。mock 不做逐帧推进：终态仍由用例 queueRegenOutcome / queuePreviewOutcome 排。
      if (suffix === "regenerate-audio" && method === "POST") {
        // 与后端同序：状态门 → 单帧重生在途 → payload 防重入 → storyboard → 无帧
        if (task.status !== "ready" && task.status !== "failed") {
          return json(route, 409, {
            detail: `仅已完成或失败的任务可批量重生配音（当前状态：${task.status}）`,
          });
        }
        if (
          [...regenInflight.keys()].some((key) => key.startsWith(`${taskId}:`))
        ) {
          return json(route, 409, {
            detail: "有帧正在重新生成，请等待完成后再重生配音",
          });
        }
        if (task.payload?.audio_regen_running === true) {
          return json(route, 409, {
            detail: "配音批量重生进行中，请勿重复发起",
          });
        }
        const storyboard = storyboards.get(taskId);
        if (!storyboard?.frames) {
          return json(route, 404, { detail: "Storyboard not found" });
        }
        const frames = storyboard.frames;
        if (frames.length === 0) {
          return json(route, 400, { detail: "无帧可重生配音" });
        }
        // 入口一次性登记全部目标帧（每帧一个 op id、mode = audio_only、round 尚未开）
        for (const frame of frames) {
          regenInflight.set(frameOpKey(taskId, frame), {
            opId: `mock-batch-audio-${(batchOpSeq += 1)}`,
            round: null,
            startedAt: null,
            aliases: [],
            mode: "audio_only",
            beforeRound: {},
          });
        }
        // 后端在后台任务里置 payload 标记（任务详情与 GET storyboard 都读得到）
        task.payload = { ...(task.payload ?? {}), audio_regen_running: true };
        return json(route, 200, {
          status: "started",
          frames: frames.map((frame) => frame.index),
        });
      }

      if (suffix === "preview-all" && method === "POST") {
        // 与后端同序：状态门 → storyboard → 任务级去重 → 待生成帧 → 画面重生在途 → 登记
        if (
          task.status !== "draft" &&
          task.status !== "ready" &&
          task.status !== "failed"
        ) {
          return json(route, 409, {
            detail: "Preview only available for draft, ready, or failed tasks",
          });
        }
        const storyboard = storyboards.get(taskId);
        if (!storyboard?.frames) {
          return json(route, 404, { detail: "Storyboard not found" });
        }
        if (previewAllRunning.has(taskId)) {
          return json(route, 200, { status: "already_running", count: 0 });
        }
        // 待生成帧：无 visual_url 且非用户上传（upload_frame_visual 的命名前缀 visuals/frame_）
        const pending = storyboard.frames.filter(
          (frame) =>
            !frame.visual_url &&
            !frame.local_visual_path?.startsWith("visuals/frame_"),
        );
        if (pending.length === 0) {
          return json(route, 200, { status: "already_done", count: 0 });
        }
        // D8：待生成帧含画面重生在途帧 → 整个请求 409 并列出镜号（1 基、升序）；audio_only 与批量配音在途不触发
        const blocked = pending
          .filter((frame) => {
            const entry = regenInflight.get(frameOpKey(taskId, frame));
            return entry && entry.mode !== "audio_only";
          })
          .map((frame) => frame.index)
          .sort((a, b) => a - b);
        if (blocked.length > 0) {
          return json(route, 409, {
            detail: `第 ${blocked.map((i) => i + 1).join("、")} 镜正在重新生成画面，请等待完成后再批量生成预览`,
          });
        }
        previewAllRunning.add(taskId);
        // 批量不写 running：逐帧登记预览在途（round 尚未开），终态写入时才开轮（后端 _preview_all_bg）
        for (const frame of pending) {
          previewInflight.set(frameOpKey(taskId, frame), {
            opId: `mock-batch-preview-${(batchOpSeq += 1)}`,
            round: null,
            startedAt: null,
            aliases: [],
          });
        }
        return json(route, 200, { status: "started", count: pending.length });
      }

      if (
        suffix.startsWith("frames/") &&
        suffix.endsWith("/regenerate") &&
        method === "POST"
      ) {
        const body = parseBody(route) as { mode?: string } | undefined;
        regenerateRequests.push({ method, url: path, body });
        const headers = route.request().headers();
        const key = headers["idempotency-key"];
        // 受理被拒（非 202）：这一帧上尚未绑定的排队终态作废（见 abandonUnboundOutcome）。被拒的请求
        // 寻址的是哪一帧：带 X-Frame-Id 的按 id；不带头（旧客户端口径）的按路径下标在盘面上找
        const reject = (status: number, responseBody: unknown) => {
          abandonUnboundOutcome(
            regenQueue,
            taskId,
            headers["x-frame-id"] ??
              storyboards
                .get(taskId)
                ?.frames?.find(
                  (fr) => fr.index === Number(suffix.split("/")[1]),
                )?.id ??
              null,
          );
          return json(route, status, responseBody);
        };
        const mode = body?.mode ?? "all";
        frameRegenRequests.push({
          method,
          url: path,
          frameId: headers["x-frame-id"] ?? null,
          opId: key ?? null,
          mode,
        });
        // 与后端 frame regenerate 路由同序（帧身份计划 §3.4）：状态门 → Idempotency-Key → storyboard →
        // 帧（带 X-Frame-Id 按 id 定位）→ 在途登记（replayed / already_running）→ 入口规则 → 开轮写 running + op。
        // 终态（done / error）由用例 queueRegenOutcome 排队，mock 在轮询中落到帧上。
        if (task.status !== "ready" && task.status !== "failed") {
          return reject(409, {
            detail: "Task must be ready or failed to regenerate a frame",
          });
        }
        // 与后端同序：key 不合法 → 400（不读盘、不登记）
        if (key !== undefined && !/^[A-Za-z0-9-]{1,64}$/.test(key)) {
          return reject(400, { detail: "Invalid Idempotency-Key" });
        }
        const storyboard = storyboards.get(taskId);
        if (!storyboard?.frames) {
          return reject(404, {
            detail: "Storyboard not found for this task",
          });
        }
        const frameIndex = Number(suffix.split("/")[1]);
        if (!Number.isInteger(frameIndex) || frameIndex < 0) {
          return reject(422, { detail: "Invalid frame index" });
        }
        const located = locateFrame(route, storyboard, frameIndex);
        if (located === "gone") {
          return reject(409, { detail: FRAME_GONE_DETAIL });
        }
        if (!located) {
          return reject(400, {
            detail: `frame_index ${frameIndex} out of range (0-${
              storyboard.frames.length - 1
            })`,
          });
        }
        const frame = located;
        // 与后端 RegenerateFrameRequest.mode（Literal）同口径：非法 mode 422
        const covers = REGEN_STAGE_COVERS[mode];
        if (!covers) {
          return reject(422, { detail: `Invalid mode: ${mode}` });
        }
        const respond = (response: MockRegenAccepted) => {
          frameRegenResponses.push(response);
          return json(route, 202, response);
        };
        // 与后端入口规则同口径（R-11）：帧有未解决错误阶段时，不覆盖该阶段的操作不得启动——
        // 同步 409、不改状态、不登记在途（文案同 _regen_entry_block_message）。
        // 在途帧按它的快照判，排在重放判定之前（与后端同序）。
        // 未解决 = 阶段 ∈ {visual, tts, srt} 且 regen_state ∈ {error, running}（visual_availability.py 的
        // frame_unresolved_regen_stage；running = 覆盖操作运行中，旧错误按状态模型保留）。
        const unresolved =
          frame.regen_failed_stage &&
          ["visual", "tts", "srt"].includes(frame.regen_failed_stage) &&
          (frame.regen_state === "error" || frame.regen_state === "running")
            ? frame.regen_failed_stage
            : null;
        const blocked = unresolved && !covers.includes(unresolved);
        if (blocked) {
          return reject(409, {
            detail:
              unresolved === "visual"
                ? `第 ${frame.index + 1} 镜画面重生失败未解决，请先重试画面或放弃重生、沿用旧画面`
                : `第 ${frame.index + 1} 镜配音/字幕重生失败未解决，请先重配配音`,
          });
        }
        const inflightKey = frameOpKey(taskId, frame);
        const entry = regenInflight.get(inflightKey);
        if (entry) {
          // 同一个 key（或记进 aliases 的 key）→ replayed，不开新轮；别的 key → 加入在途的那一轮
          //（op_id / round / mode 取自在途条目；批量配音那一轮 round 为 null 的形态见后端 _join_or_replay）
          if (key && (entry.opId === key || entry.aliases.includes(key))) {
            return respond({
              status: "replayed",
              op_id: entry.opId,
              round: entry.round,
              started_at: entry.startedAt,
              mode: entry.mode,
            });
          }
          // M2（2026-12-09 复核批，文案与后端 _join_or_replay 逐字一致）：在途那一轮是另一种模式 → 409，
          // 不得「加入」——加入后调用方按在途那一轮的 mode 判终态，本次要的这一段根本没人做。
          // 同一个 key 的重放不受影响；这里不改任何状态（不用 reject：它会作废这一帧尚未绑定的排队终态，
          // 而那条终态可能正属于在途那一轮）。
          if (entry.mode && entry.mode !== mode) {
            return json(route, 409, {
              detail: "该镜正在以另一种模式重新生成，请等待完成后再操作",
            });
          }
          if (key && !entry.aliases.includes(key)) entry.aliases.push(key);
          return respond({
            status: "already_running",
            op_id: entry.opId,
            round: entry.round,
            started_at: entry.startedAt,
            mode: entry.mode,
          });
        }
        // 没有在途条目，但帧上记着这个 key 的那一轮（已结束）→ replayed。这一帧上的排队终态不会再被消费，作废
        if (key && frame.regen_op_id === key) {
          regenQueue.delete(inflightKey);
          return respond({
            status: "replayed",
            op_id: key,
            round: frame.regen_round ?? null,
            started_at: frame.regen_state_at ?? null,
            ...(frame.regen_mode ? { mode: frame.regen_mode } : {}),
          });
        }
        // 没有在途登记就开新轮，即使帧上是 running（夹具播种 / 网关重启后的遗留——在途登记只在内存里）：
        // 与后端同序（regenerate_frame 没有条目时直接占位登记开轮），不按 regen_state 判 already_running。
        // 开轮：与后端 begin_round 同一落盘——running + op_id + round（旧值 + 1）+ mode；画面模式同次写
        // visual_committed=false（audio_only 不动它）。不清 regen_error / regen_failed_stage（覆盖操作
        // 运行中旧错误原样保留，done 时才清）。
        const round = (frame.regen_round ?? 0) + 1;
        // 本轮认领这一帧上尚未绑定的排队终态；绑在别的轮次上的（上一轮没消费完）作废
        claimQueuedOutcome(regenQueue, inflightKey, round);
        const opId = key ?? `mock-op-${(regenOpSeq += 1)}`;
        const startedAt = now();
        regenInflight.set(inflightKey, {
          opId,
          round,
          startedAt,
          aliases: [],
          mode,
          beforeRound: {
            regen_state: frame.regen_state,
            regen_state_at: frame.regen_state_at,
            regen_error: frame.regen_error,
            regen_failed_stage: frame.regen_failed_stage,
            visual_committed: frame.visual_committed,
            regen_op_id: frame.regen_op_id,
            regen_round: frame.regen_round,
            regen_mode: frame.regen_mode,
          },
        });
        Object.assign(frame, {
          regen_state: "running" as const,
          regen_state_at: startedAt,
          visual_committed:
            mode === "audio_only" ? frame.visual_committed : false,
          regen_op_id: opId,
          regen_round: round,
          regen_mode: mode as "all" | "audio_only" | "visual_only",
        });
        // 受理处不清排队终态：用例可以在 POST 之前就 queueRegenOutcome（消费只认正在 running 的帧，见 GET
        // storyboard）；帧被删时统一作废（见 DELETE 分支）
        const response: MockRegenAccepted = {
          status: "started",
          op_id: opId,
          round,
          started_at: startedAt,
          mode,
        };
        frameRegenResponses.push(response);
        if (dropRegenResponse) {
          // 用例脚本：服务端已受理，但响应在代理上丢了——客户端看到网络错误，用同一个 key 重发
          dropRegenResponse = false;
          return route.abort("connectionreset");
        }
        return json(route, 202, response);
      }

      // 帧身份计划 PR4：单帧预览——与后端 preview_frame_visual 同序的最小实现（协议 §3.3 / §3.4）：
      // 状态门 → storyboard → 帧（带 X-Frame-Id 按 id 定位）→ 在途登记（replayed / already_running）
      // → 开轮写 running + op。终态由用例 queuePreviewOutcome 排队，mock 在轮询中落到帧上。
      if (/^frames\/\d+\/preview$/.test(suffix) && method === "POST") {
        const headers = route.request().headers();
        const key = headers["idempotency-key"];
        // 受理被拒（非 202）：这一帧上尚未绑定的排队终态作废（见 abandonUnboundOutcome）。被拒的请求
        // 寻址的是哪一帧：带 X-Frame-Id 的按 id；不带头（旧客户端口径）的按路径下标在盘面上找
        const reject = (status: number, responseBody: unknown) => {
          abandonUnboundOutcome(
            previewQueue,
            taskId,
            headers["x-frame-id"] ??
              storyboards
                .get(taskId)
                ?.frames?.find(
                  (fr) => fr.index === Number(suffix.split("/")[1]),
                )?.id ??
              null,
          );
          return json(route, status, responseBody);
        };
        framePreviewRequests.push({
          method,
          url: path,
          frameId: headers["x-frame-id"] ?? null,
          opId: key ?? null,
        });
        if (
          task.status !== "draft" &&
          task.status !== "ready" &&
          task.status !== "failed"
        ) {
          return reject(409, {
            detail: "Preview only available for draft, ready, or failed tasks",
          });
        }
        const storyboard = storyboards.get(taskId);
        if (!storyboard?.frames) {
          return reject(404, { detail: "Storyboard file not found" });
        }
        // 与后端同序：key 不合法 → 400（不读盘、不登记）
        if (key !== undefined && !/^[A-Za-z0-9-]{1,64}$/.test(key)) {
          return reject(400, { detail: "Invalid Idempotency-Key" });
        }
        const located = locateFrame(
          route,
          storyboard,
          Number(suffix.split("/")[1]),
        );
        if (located === "gone") {
          return reject(409, { detail: FRAME_GONE_DETAIL });
        }
        const frame = located;
        if (!frame || !(frame.image_prompt ?? "").trim()) {
          return reject(400, { detail: "Frame is not previewable" });
        }
        const inflightKey = frameOpKey(taskId, frame);
        const entry = previewInflight.get(inflightKey);
        if (entry) {
          const accepted = (status: "replayed" | "already_running") => {
            const body = {
              status,
              op_id: entry.opId,
              round: entry.round,
              started_at: entry.startedAt,
            };
            framePreviewResponses.push(body);
            return json(route, 202, body);
          };
          // 同一个 key（或记进 aliases 的 key）→ replayed，不开新轮；别的 key → 加入在途的那一轮
          if (key && (entry.opId === key || entry.aliases.includes(key))) {
            return accepted("replayed");
          }
          if (key && !entry.aliases.includes(key)) entry.aliases.push(key);
          return accepted("already_running");
        }
        // 没有在途条目，但帧上记着这个 key 的那一轮（已结束）→ replayed。这一帧上的排队终态不会再被消费，作废
        if (key && frame.preview_op_id === key) {
          previewQueue.delete(inflightKey);
          const body = {
            status: "replayed" as const,
            op_id: key,
            round: frame.preview_round ?? null,
            started_at: frame.preview_state_at ?? null,
          };
          framePreviewResponses.push(body);
          return json(route, 202, body);
        }
        // 开轮：与后端 begin_round 同一落盘——running + op_id + round（旧值 + 1）
        const round = (frame.preview_round ?? 0) + 1;
        // 本轮认领这一帧上尚未绑定的排队终态；绑在别的轮次上的（上一轮没消费完）作废
        claimQueuedOutcome(previewQueue, inflightKey, round);
        const opId = key ?? `mock-op-${(previewOpSeq += 1)}`;
        const startedAt = now();
        Object.assign(frame, {
          preview_state: "running" as const,
          preview_state_at: startedAt,
          preview_error: null,
          preview_op_id: opId,
          preview_round: round,
        });
        previewInflight.set(inflightKey, {
          opId,
          round,
          startedAt,
          aliases: [],
        });
        // 受理处不清排队终态：用例可以在 POST 之前就 queuePreviewOutcome（消费只认已受理的轮次，见 GET storyboard；
        // 帧被删时统一作废（见 DELETE 分支）
        const body = {
          status: "started" as const,
          op_id: opId,
          round,
          started_at: startedAt,
        };
        framePreviewResponses.push(body);
        if (dropPreviewResponse) {
          // 用例脚本：服务端已受理，但响应在代理上丢了——客户端看到网络错误，用同一个 key 重发
          dropPreviewResponse = false;
          return route.abort("connectionreset");
        }
        return json(route, 202, body);
      }

      // PR3：帧画面缩略图（帧条 / 操作面板共用）——回样例图 / 样例视频（按帧 visual_type），
      // 让 <img>/<video> 真正加载，用例才能观察 src（?v= 版本号）变化；
      // 缺省 404 会让缩略图回落成图标、src 不可观察。
      // 2026-12-03 分镜画面隔离：样例图字节尾部追加「任务:帧号:素材路径」标记——按帧、按代
      // （重生 done 写新 local_visual_path）稳定且互异；浏览器忽略 WebP RIFF 块之后的尾随字节，
      // 仍可正常解码。用例据此断言实际响应体而不只看 ?v=（修前所有图片帧返回同一份字节）。
      if (/^frames\/\d+\/visual$/.test(suffix) && method === "GET") {
        const visualIdx = Number(suffix.split("/")[1]);
        visualRequests.push({ method, url: path, body: null });
        const fr = storyboards
          .get(taskId)
          ?.frames?.find((f) => f.index === visualIdx);
        if (fr?.visual_type === "video") {
          return route.fulfill({
            status: 200,
            path: `${process.cwd()}/public/course-samples/image-motion.mp4`,
            contentType: "video/mp4",
          });
        }
        const material = fr?.local_visual_path ?? fr?.visual_url ?? "none";
        const trailer = Buffer.from(
          `\n<!--vg:${taskId}:${visualIdx}:${material}-->`,
          "utf8",
        );
        return route.fulfill({
          status: 200,
          contentType: "image/webp",
          body: Buffer.concat([sampleWebpBytes(), trailer]),
        });
      }

      // PR3：字幕 GET / PUT（PUT 保存后置锁；可脚本化 ass_warning）
      if (suffix === "subtitle" && method === "GET") {
        const sub = subtitles.get(taskId) ?? { cues: [], locked: false };
        return json(route, 200, { cues: sub.cues, locked: sub.locked });
      }
      if (suffix === "subtitle" && method === "PUT") {
        const body = parseBody(route) as
          | { cues?: Array<{ start: string; end: string; text: string }> }
          | undefined;
        subtitleSaveRequests.push({ method, url: path, body });
        const cues = body?.cues ?? [];
        subtitles.set(taskId, { cues, locked: true });
        const warning = subtitleAssWarning;
        subtitleAssWarning = null;
        return json(route, 200, {
          locked: true,
          cues,
          ...(warning ? { ass_warning: warning } : {}),
        });
      }

      // PR3：放弃重生、沿用旧画面（后端 PR1 端点）——仅 visual 阶段且 visual_committed === false 可放弃
      if (
        suffix.startsWith("frames/") &&
        suffix.endsWith("/regenerate/dismiss") &&
        method === "POST"
      ) {
        dismissRequests.push({ method, url: path, body: undefined });
        // 与后端 dismiss_frame_regen 同序：状态门 → storyboard → 帧下标 → 可放弃判定
        if (task.status !== "ready" && task.status !== "failed") {
          return json(route, 409, {
            detail:
              "Task must be ready or failed to dismiss a frame regeneration",
          });
        }
        const storyboard = storyboards.get(taskId);
        if (!storyboard?.frames) {
          return json(route, 404, {
            detail: "Storyboard not found for this task",
          });
        }
        const frameIndex = Number(suffix.split("/")[1]);
        // 与后端同口径：带 X-Frame-Id → 按帧 id 定位（过期页面上这一帧已不在 → 409 固定文案）；不带头且越界 → 400
        const located = locateFrame(route, storyboard, frameIndex);
        if (located === "gone") {
          return json(route, 409, { detail: FRAME_GONE_DETAIL });
        }
        if (!Number.isInteger(frameIndex) || !located) {
          return json(route, 400, {
            detail: `frame_index ${frameIndex} out of range (0-${storyboard.frames.length - 1})`,
          });
        }
        const frame = located;
        const dismissable =
          frame?.regen_state === "error" &&
          frame.regen_failed_stage === "visual" &&
          frame.visual_committed === false;
        if (!dismissable) {
          return json(route, 409, {
            detail:
              "该镜没有可放弃的画面阶段失败（仅画面阶段失败且新画面未提交时可放弃）",
          });
        }
        // 按定位到的那一帧回写（与 PUT / DELETE 帧同口径）：带 X-Frame-Id 的过期页面上它可能已不在路径序号的位置，
        // 按序号回写会清到挪过来的另一帧
        storyboard.frames = storyboard.frames.map((f) =>
          f === frame
            ? {
                ...f,
                regen_state: undefined,
                regen_error: undefined,
                regen_failed_stage: undefined,
                regen_state_at: undefined,
                visual_committed: undefined,
              }
            : f,
        );
        // 放弃后帧回到干净状态：在途登记与尚未消费的排队终态作废（帧上的 op / round 不动，同后端 dismiss）
        regenInflight.delete(frameOpKey(taskId, frame));
        regenQueue.delete(frameOpKey(taskId, frame));
        return json(route, 200, {
          status: "dismissed",
          frame_index: frame.index,
        });
      }

      if (suffix === "storyboard/frames" && method === "POST") {
        const body = parseBody(route) as { index?: number };
        const storyboard = storyboards.get(taskId);
        if (storyboard?.frames) {
          const index = body.index ?? storyboard.frames.length;
          storyboard.frames.splice(index, 0, {
            index,
            id: mockFrameId(addedFrameSeq++),
            narration: "（新分镜，请编辑旁白）",
          });
          storyboard.frames = storyboard.frames.map((frame, i) => ({
            ...frame,
            index: i,
          }));
        }
        return json(route, 200, { status: "added" });
      }

      if (
        suffix.startsWith("frames/") &&
        suffix.endsWith("/upload-visual") &&
        method === "POST"
      ) {
        uploadVisualRequests.push({
          method,
          url: path,
          body: route.request().postData(),
        });
        const frameIndex = Number(suffix.split("/")[1]);
        const storyboard = storyboards.get(taskId);
        if (!storyboard?.frames) {
          return json(route, 404, {
            detail: "Storyboard not found for this task",
          });
        }
        // 与后端同口径：带 X-Frame-Id → 按帧 id 定位（过期页面上这一帧已不在 → 409 固定文案，不会替换到
        // 挪到这个位置上的别的帧）；不带头且越界 → 404
        const located = locateFrame(route, storyboard, frameIndex);
        if (located === "gone") {
          return json(route, 409, { detail: FRAME_GONE_DETAIL });
        }
        if (!located) {
          return json(route, 404, {
            detail: `Frame ${frameIndex} not found (0-${storyboard.frames.length - 1})`,
          });
        }
        const target = located;
        const storedPath = `visuals/frame_${String(target.index).padStart(3, "0")}.jpg`;
        storyboard.frames = storyboard.frames.map((frame) =>
          frame === target
            ? {
                ...frame,
                visual_url: null,
                local_visual_path: storedPath,
                visual_type: "image",
              }
            : frame,
        );
        return json(route, 200, { ok: true, path: storedPath });
      }

      if (suffix === "storyboard/config" && method === "PUT") {
        const body = parseBody(route) as Record<string, unknown>;
        const storyboard = storyboards.get(taskId);
        if (storyboard) {
          storyboard.config = { ...(storyboard.config ?? {}), ...body };
        }
        return json(route, 200, { ok: true });
      }

      if (suffix === "storyboard/reorder" && method === "PUT") {
        const body = parseBody(route) as {
          from_index: number;
          to_index: number;
        };
        const storyboard = storyboards.get(taskId);
        if (storyboard?.frames) {
          const n = storyboard.frames.length;
          const movedId = route.request().headers()["x-frame-id"];
          // 与后端同口径：to 越界（或不带头时 from 越界）→ 400
          if (body.to_index > n || (!movedId && body.from_index >= n)) {
            return json(route, 400, { detail: `Index out of range (0-${n})` });
          }
          // 带 X-Frame-Id（= 被移动的那一帧）→ 按它当前所在位置移动；盘上没有 → 409 固定文案（过期页面）
          const from = movedId
            ? storyboard.frames.findIndex((frame) => frame.id === movedId)
            : body.from_index;
          if (from < 0) {
            return json(route, 409, { detail: FRAME_GONE_DETAIL });
          }
          const frames = [...storyboard.frames];
          const [moved] = frames.splice(from, 1);
          if (moved) frames.splice(body.to_index, 0, moved);
          storyboard.frames = frames.map((frame, index) => ({
            ...frame,
            index,
          }));
        }
        return json(route, 200, { storyboard });
      }
    }

    return json(route, 404, {
      detail: `Unhandled video API: ${method} ${path}`,
    });
  });

  return {
    createRequests,
    frameUpdateRequests,
    frameDeleteRequests,
    uploadVisualRequests,
    renderRequests,
    downloadRequests,
    retryRequests,
    deleteRequests,
    projectRequests,
    regenerateRequests,
    visualRequests,
    dismissRequests,
    bulkDisableRequests,
    taskDetailRequests,
    frameRegenRequests,
    frameRegenResponses,
    queueRegenOutcome(taskId, frameIndex, outcome) {
      const frame = storyboards
        .get(taskId)
        ?.frames?.find((fr) => fr.index === frameIndex);
      if (!frame?.id) {
        throw new Error(
          `queueRegenOutcome：任务 ${taskId} 的盘面上没有第 ${frameIndex + 1} 镜`,
        );
      }
      regenQueue.set(frameOpKey(taskId, frame), {
        outcome,
        pollsLeft: outcome.afterPolls ?? 2,
        servedStale: false,
        round: null,
      });
    },
    dropNextRegenResponse() {
      dropRegenResponse = true;
    },
    framePreviewRequests,
    framePreviewResponses,
    queuePreviewOutcome(taskId, frameId, outcome) {
      previewQueue.set(opKey(taskId, frameId), {
        outcome,
        pollsLeft: outcome.afterPolls ?? 2,
        round: null,
      });
    },
    dropNextPreviewResponse() {
      dropPreviewResponse = true;
    },
    seedSubtitle(taskId, cues) {
      subtitles.set(taskId, { cues, locked: false });
    },
    warnNextSubtitleAss(warning) {
      subtitleAssWarning = warning;
    },
    subtitleSaveRequests,
    get createdTaskId() {
      return createdTaskId;
    },
    seedTask,
    clearTasks,
    failNextList(status = 500) {
      failListStatus = status;
    },
    clearListFailure() {
      failListStatus = undefined;
    },
    failNextRetry(status: 409) {
      failures.recompose = { status, detail: "Storyboard edit required" };
    },
    failNextFrameUpdate(status = 500, detail = "Mock frame update failure") {
      failures.frameUpdate = { status, detail };
    },
    failNextBulkDisableGraphic(
      status = 409,
      detail = "Mock bulk disable failure",
    ) {
      failures.bulkDisable = { status, detail };
    },
    seedProject,
    project(projectId: string) {
      return projects.get(projectId);
    },
    setTaskStatus,
    upsertStoryboard,
    failNextCreate(status: 422 | 503, detail: unknown) {
      failCreate = { status, detail };
    },
    task(taskId: string) {
      return tasks.get(taskId);
    },
  };
}
