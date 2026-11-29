# Video-gen 前端单镜重生终态、镜头回显与全链路行为验收（PR3/3）

> **状态**：已执行（2026-11-30；PR #73 https://github.com/littlebear2020/SuperTrainerAgent/pull/73；未部署，未调用付费 API）。计划：`docs/plans/2026-11-29-video-gen-frame-regeneration-subtitle-repair-plan.md` §7（Task 9–11）+ §8 前端/行为门禁；执行基线 commit `03a95501`（PR2 合入）。
> **TL;DR**：前端此前把 202 受理当成功、用本地点击时间判代、重生失败只弹一个 toast、缩略图 URL 固定导致旧图。本批：重生身份改为服务端 `started_at`（202 响应 / 帧 `regen_state_at`），只有本轮 `done/error` 才释放并提示；失败按阶段分流（画面阶段可重试或「放弃重生、沿用旧画面」二次确认，配音阶段指向重配配音，不显示放弃）；重合成按钮在途/失败时禁用并给出具体下一步；202 只提示「已受理」；`ass_warning` 不冒纯成功；轮询条件 = 本地 pending 或任一帧 running，本地 300s 超时自停并提示可重试；帧条/面板图片视频补加载失败态；作品缩略图与成片按 `delivery.file_updated_at` 破缓存。新增 21 条 Playwright 行为验收（mock 零付费，含乱序/部分成功/stale running/超时/409/批量配音），验收过程暴露并修复 3 个实现缺陷，整分支评审再修复 7 项（超时后继续跟到服务端终态、按 mode 定成功文案、409 不丢错误块、failed 任务不永久轮询、样式保存 ass_warning 不叠加成功、Remotion 分镜页跟到终态、查看器媒体随交付时间更新）。影响面 = `frontend/src/core/video-gen/{regenTrack,api,types,hooks,resume-actions}.ts`、`frontend/src/components/workspace/video-gen/{video-gen-detail,video-gen-frame-ops-panel,remotion-course-asset-area,remotion-course-frame-ops,video-gen-frame-strip,work-media}.tsx`、对应 unit/e2e/mock；不动 backend/worker/全局 QueryClient/registry 组件；不改数据库、Provider 配置、部署。

## Task 9：单镜状态与媒体回显

- `regenerateFrame` 返回真实 202 判别联合 `RegenAccepted = {status:"started", mode, started_at} | {status:"already_running", started_at}`；`types.ts` 只新增 `regen_failed_stage`、`visual_committed`（`regen_state_at` 已有）。
- 本轮身份 = `started_at`（`regenStartedAtRef`），三种来源：202 响应、`already_running` 响应、页面刷新后首见 `running` 取该帧当时 `regen_state_at`。`isRegenResolved(frame, startedAt)`：终态 **且** `regen_state_at ≥ started_at`（缺任一侧或不可解析时按终态处理）才释放；迟到的上一轮 done/error 忽略（e2e：先回旧 done 再回本轮 done，成功提示只在后者出现且只一次）。「done 但指纹未变 = 契约违例」判定已删除；成功不以 URL/路径变化为判据。
- `showTimeline` 纳入 `failed`：失败任务刷新后仍可查看分镜与重试（帧条上多出「重试合成」入口，既有 e2e 断言同步）。
- 轮询条件 = `regenPending.size > 0 || hasRunningRegen(storyboardCache)`；failed 任务只在有在途重生时轮询（`storyboardRefetchInterval(taskFailed)` 改为 `hasPendingPreview ? 3000 : false`，否则分镜未落盘的 404 会每 10s 永久轮询）。本地 300s 超时：释放 pending、toast「帧 N 等待超时，可重试」、该帧不再重复计时/提示，但**轮询继续跟到服务端终态**（服务端 10min 折算保证会停；done/error 到达照常结案刷新），用户对该帧再次发起重生时清除重新计时。超时判定依赖在途期间每 5s 推进的本地时钟 `regenClock`（见「执行记录」缺陷 2/3）。
- done 的反馈按本轮实际更新了什么：`regenModeRef` 记 202 的 mode——`audio_only` → 「帧 N 配音已更新」不刷画面；其余看 `visual_committed===true` → 「帧 N 画面已更新」+ 刷帧条；模式未知（`already_running`/刷新后首见）且画面未提交 → 中性的「帧 N 重新生成完成」。批量重生配音在途（`task.payload.audio_regen_running`）的帧不由详情页逐帧跟踪（音频设置区自己的 watcher 负责反馈，否则每帧弹一次、帧条反复刷新）。
- 媒体：帧条 `<video>` 与面板 `<img>/<video>` 补 `onError` 失败态（`frame-media-failed`，不静默停在空白播放器）；`done` 或「error 且 `visual_committed===true`」都 bump `thumbVersion`（`?v=` 版本参数 + 既有 `Cache-Control: no-cache`）；Remotion 素材区 `materialUrl` 以 `regen_state_at` 作版本参数；作品缩略图 URL `withVersionParam(url, delivery.file_updated_at)`；作品查看器媒体 `src` 带 `?v=<modifiedAt>`、`key` 含交付时间（同名成片已是新产物时重挂）；详情页主成片在 `composing→ready` 之外，`delivery.file_updated_at` 变化也刷新（快速终态/直接 ready）。backlog 2026-11-28「缩略图 URL 缓存失效未处理」已勾掉。

## Task 10：受理与终态反馈

- `useRegenerateFrame(taskId, {onMutate, onSyncError, onAccepted})`：202 只发「已受理，正在重新生成画面与配音 / 画面 / 配音」（按 mode）；`already_running` 发「第 N 帧正在重新生成，等待完成」；同步 4xx/409 直接展示服务端文案，并回读 storyboard（`onMutate` 乐观清掉的帧状态在服务端未改时——如非覆盖操作 409——立即恢复，错误块/放弃入口/重合成阻断原因不丢）；最终成功/失败只由释放 effect 发。Remotion 素材区删除 `regenSuccessToast`/`onVisualRegenerated`（不再把 202 当成功）；Remotion 分镜页 202 后按「分镜里有帧 running」轮询，首见/终态跟踪给 toast，预览按 `regen_state_at` 换图。
- 重合成按钮：`recomposeActionFor(task, {subtitleLocked, blockedReason})`，`regenBlockReasonFor(frame)` 按 running / visual+未提交 / visual+已提交 / tts|srt / 无阶段（stale 折算）给出具体下一步文案，`title` 可见；不绕开服务端保护。
- 「放弃重生、沿用旧画面」：仅 `error + stage=visual + visual_committed===false` 显示，二次确认「确认沿用重生前的画面？（本次未生成新画面）」；成功后 `clearFrameRegenState` 清 `regen_state/regen_error/regen_failed_stage/regen_state_at/visual_committed`、toast「已放弃第 N 帧本次重生，沿用旧画面」、不弹「画面已更新」、帧条仍显示旧镜。
- `ass_warning`：`updateStoryboardConfig`/`updateSubtitle` 返回类型补字段；字幕保存与音频/样式保存的成功回调都改为 warning 优先（样式保存返回 `ass_warning` 时组件层不再叠加「已保存，点重新合成烧入」）。保留既有确认弹层与手动重合成，不新增自动收费操作。

## Task 11：真实浏览器行为验收（mock 零付费）

- `tests/e2e/utils/mock-video-api.ts`：regenerate 返回 202 判别联合并同步写 `running + regen_state_at + visual_committed`（audio_only 保留原值）；`queueRegenOutcome` 在 storyboard 轮询中落终态（`afterPolls` 控制到达轮次，`staleDoneFirst` 先回 60s 前的旧 done，done 写新 `local_visual_path` 并 push `dirty_frames`，error 带 stage/committed，committed 的 error 同时写新路径模拟部分成功）；dismiss 端点与后端同口径 409；重合成脚本化（composing 后第 2 次 task GET 翻 ready、`file_updated_at` 更新、清 dirty）；字幕 GET/PUT + `warnNextSubtitleAss`；帧画面路由按 `visual_type` 回样例图/视频（否则 `<img>/<video>` 走 onError 回落、src 不可观察）。
- `tests/e2e/video-gen-frame-regen.spec.ts`（21 条）：ai_image / ai_video 成功链路（202 只受理 → done → 帧条缩略图 `?v=` 变化 → 「1 处修改待合成」→ 重新合成确认 → 成片 src 变化、待合成清零、1 次 recompose 请求）；目标镜失败（无假成功、旧镜 src 不变、错误块、重合成禁用 + title 原因、0 次重试请求）；部分成功（新镜可见 + 错误可见 + 无「画面已更新」+ 不显示放弃 + 配音原因）；放弃重生全流程；stage=tts / visual_committed=true 不显示放弃；stale running 折算（error + 无阶段 → 「请重新生成」、重试恢复、重合成恢复可用）；迟到上一轮 done 忽略；already_running（他标签页发起 → 按 `started_at` 判代 → done）；运行中刷新页面到达终态且只弹一次；双击只受理一次；本地 300s 超时三则（`page.clock`：超时提示只弹一次且轮询继续到 done → 画面刷新；超时后服务端折算 error → 错误块可见、重合成禁用原因为失败；超时后手动重试 → already_running → done）；只重生配音（`audio_only` → 「配音已更新」、不冒「画面已更新」、帧条不变）；批量重生配音在途（`audio_regen_running`）逐帧 running→done 不刷一串成功提示；对画面阶段失败帧点「重生配音」→ 服务端 409 文案可见且错误块/放弃入口/阻断原因不丢；failed 直开；移动端 390px 无横向溢出；字幕旧双行数据打开即单行、保存后 `ass_warning` 不冒纯成功。
- 夹具可控性证明：乱序序列（旧 done → 本轮 done）、`afterPolls`、dismiss 409 规则均由用例显式排队并在断言中体现；终态只由 mock 落到帧上，页面不以 URL 变化判成功。
- 既有 e2e 同步：`video-gen-error-states.spec.ts`（failed 任务多出帧条「重试合成」，两入口都断言）、`works-delivery.spec.ts`（缩略图 404 路由 glob 覆盖 `?v=` 查询串）。

## 执行记录与决策（相对计划的偏差）

- 计划 Task 11 要求「重合成延迟/失败」脚本化：mock 实现了延迟（`pendingRecompose` 两轮翻 ready）；重合成**失败**未新增 e2e 用例——既有 `video-gen-error-states`/`recompose` 用例与 `consumeFailure(route, "recompose")` 机制已覆盖失败分支，本批未改该路径。Ruling：不重复造用例 — cost if wrong：重合成失败与重生失败叠加的 UI 组合无 e2e。
- 验收暴露并修复的 3 个实现缺陷（均先 RED 后 GREEN）：
  1. 部分成功（error + `visual_committed=true`）不 bump `thumbVersion`，帧条/面板停在缓存的旧画面 → 释放 effect 的 error 分支在 committed 时同样刷新。
  2. 本地 300s 超时永不触发：服务端一直 running 时轮询结果深度相同、`storyboard` 引用不变（structural sharing），释放 effect 不重跑 → 在途期间每 5s 推进 `regenClock`，超时判定以它为准（e2e 用 `page.clock` 推 310s 复现：时钟推进、6 次 storyboard GET、无提示）。
  3. 超时释放后「首见 running」effect 立即重新跟踪该帧 → 每 5 分钟循环一次「超时→重跟→再超时」提示 → `regenTimedOutRef`（首见跳过、不再重复计时；点击/202 受理时清除）；轮询不停止（整分支评审 I1：停止会让页面与服务端真相脱节、done 后画面不刷新、「可重试」变成二次付费陷阱），终态到达照常结案；`useStoryboardWithAudioPolling` 的 `hasPendingPreview` 接受 thunk（ref/缓存只在 `refetchInterval` 回调里读，不在 render 期间读，`react-hooks/refs`）。
- 整分支独立评审（fresh reviewer）0 Critical + 7 Important，全部成立并在同一修复轮 RED→GREEN：I1 本地超时后页面脱节/重试可二次付费（见缺陷 3 终态）；I2 `audio_only` 与批量重生配音的 done 都提示「画面已更新」并逐帧刷帧条（N 条提示、N² 图片请求）→ 按本轮 mode / `visual_committed` 定文案，批量在途帧不逐帧跟踪；I3 非覆盖操作的同步 409 会把错误块/放弃入口清空到窗口聚焦才回来 → `onError` 回读 storyboard；I4 分镜未落盘的 failed 任务 `/storyboard` 404 每 10s 永久轮询 → `taskFailed` 时只在有在途重生才轮询；I5 样式保存返回 `ass_warning` 仍叠加纯成功 toast → 组件层跳过；I6 Remotion 分镜页 202 后沉默（不轮询、预览不换图、无终态提示）→ running 感知轮询 + 终态跟踪 toast + `materialUrl` 按 `regen_state_at` 版本化；I7 计划 Task 9「查看器媒体 key/URL 随交付时间更新」原只做了详情页播放器 → 作品查看器 `src` 带 `?v=<modifiedAt>`、`key` 含交付时间。顺手采纳两条 minor：`already_running.started_at` 类型改 `string | null`（后端不可读时为 null，前端按任一终态释放）；首见 running 缺 `regen_state_at` 时不再用客户端时钟补（交给终态兜底）。
- 本地超时的 e2e 用 `page.clock.fastForward/runFor`；sonner 自动消失也走假时钟，故「只弹一次」用 DOM 插入计数（`<li>` 条目）而非当前可见数。

## 评审轮次（CI OCR + 整分支独立评审）

- 整分支独立评审（fresh reviewer，opus，范围 `03a95501..2dd5ef60`）：0 Critical、7 Important（全部修复，见「执行记录」）、若干 minor。minor 中采纳 2 条（`started_at` 可空类型、首见 running 不用客户端时钟补）；婉拒并登记 8 条（remotion 分镜页「重生配音」路径未接 `onAccepted`、素材区重生按钮只在 POST 期间禁用、`confirmDismiss` 不随 `regen_state_at` 复位、`stage=visual` 且 `committed` 未知时的提示应三分支、任务列表缩略图仍固定 URL、帧条无 running/error 徽标、移动端溢出断言在 workspace 壳内恒真、failed 任务顶部「重试合成/重渲染」入口未按 `blockedReason` 禁用——服务端 409 兜底）。
- OCR：待 PR 开启后记录。

## 验收记录

- 单测：`npx vitest run tests/unit/core/video-gen tests/unit/components/workspace/video-gen src/core/video-gen src/components/workspace/video-gen`（6f903e99）→ `Test Files 92 passed (92)`、`Tests 651 passed (651)`。评审修复批次 RED 证据：`storyboardRefetchInterval` taskFailed+pending `10000`≠`3000`、音频设置 ass_warning 仍 `toast.success`、查看器 `src` 无版本参数、Remotion 分镜页 4 参非 thunk / 无终态 toast（7 failed → GREEN）。
- `cd frontend && pnpm check && pnpm test`（d258744c）→ eslint `0 errors, 120 warnings`（均为存量）、`All matched files use Prettier code style!`、vitest `Test Files 307 passed (307)`、`Tests 2206 passed (2206)`；2dd5ef60 → `Test Files 307 passed (307)`、`Tests 2207 passed (2207)`；评审修复后终态 35258810 → eslint `0 errors, 119 warnings`、`Test Files 307 passed (307)`、`Tests 2212 passed (2212)`（6f903e99 上 `pnpm check` 曾因 eslint bulk suppressions 「已不再命中」退出码 2 → `--prune-suppressions` 收尾，video-gen-detail 的 set-state-in-effect 存量 2→1）。首次全量曾 5 failed：`remotion-course-options.dom.test.tsx` 的 hooks 桩缺 `useDismissFrameRegen` → 补桩后 13/13。
- Playwright（复用 `.next` 构建 + 手工起 gateway/next，临时配置 `webServer: []`、单 worker，不使用 `networkidle`）：`video-gen-frame-regen.spec.ts` 首轮 3/12（帧条定位/字幕编辑需先点「编辑字幕」/缩略图 mock 404 三处夹具问题）→ 12/15（RED：部分成功缩略图不刷新、本地超时不出提示；ai_video 缩略图 mock 回图给 `<video>`）→ 修复后 15/15 → `--repeat-each=3` `45 passed`；补 stale running / 旧双行字幕后 16/16；评审修复后再加 5 条（超时三则 / audio_only / 批量配音 / 409），终态 `--repeat-each=3` `63 passed (2.9m)`（21 条 × 3）。
- 其他共用 mock 的 8 个 spec：首跑 `72 passed, 2 failed`（均为本批行为变更连带：failed 任务多出帧条「重试合成」按钮；缩略图 URL 带 `?v=`）→ 调整后 `25 passed`；终态（mock 补入口规则 409 后）全量 `74 passed`。
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过`。
