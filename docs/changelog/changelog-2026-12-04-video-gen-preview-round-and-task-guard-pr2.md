# Video-gen 预览按轮次结案与任务级入口防护（PR2/6）

> **状态**：已执行（2026-12-04；PR 号与合入 commit 见计划 `docs/plans/2026-12-04-video-gen-preview-round-and-task-guard-plan.md` 状态头回填；未部署，未调用付费 API）。计划 Task 2（§3 PR2）；执行基线 commit `2dca6b8c`（PR1 合入后的 main）。
> **TL;DR**：单帧预览的结案不区分终态属于哪一轮——POST 因网络失败没到服务端时，前端立即回读拿到上一轮的 `done` 就结案并弹「画面已更新」（实际没有新图）；另一标签页已完成瞬间再点得到无时间戳的 `already_running`、永远等不到更晚终态；服务端后台丢失时分镜页 5 分钟兜底也不触发。本批：路由返回 202 前同步写 `running` 并返回 `started_at`（= 帧上 `preview_state_at`），前端只认 `preview_state_at ≥ started_at` 的终态；POST 响应丢失走 10 秒受理确认窗；分镜页补预览时钟；重生请求的网络失败同口径不再立刻释放等待。影响面 = `backend/app/gateway/routers/video_gen.py` 预览路由段、`backend/app/gateway/video_gen/service.py` 预览三处写入点、前端 video-gen 数据层与分镜页/详情页（含三个面板组件的一个可选 prop 透传）+ 测试；不改任务级入口段、上传端点、worker、config、模板、`previewAll.ts` 三个计数函数。**部署顺序：先发 Gateway、再发前端**（见下）。

## 根因与修法

- **根因**（计划 §2.1 P1/P2、§2.4 #1/#2/#7）：`running` 由后台任务调度后才写、还要等写锁，路由 202 不带任何时间戳；成功/失败两个终态写入点都不刷新 `preview_state_at`；分镜页结案只看「有没有终态」，且结案 effect 没有时钟依赖。
- **后端受理（D2）**：`preview_frame_visual` 改为重生入口同款的占位形态——`_PreviewStarting`（= `_RegenStarting`）占位登记先于任何 await（检查与登记原子）；之后 `await svc._expire_stale_running_state(...)`（在途帧不再经过这里，与重生入口一致）、`await svc._set_preview_state(..., "running")`（写 `preview_state_at`、清旧 `preview_error`），再派发后台任务；`started` 与 `already_running` 都返回 `started_at`（= 该帧当前 `running` 的 `preview_state_at`；批量占位/读不到时为 null）。并发请求遇到占位时等占位拿真实 `started_at`（沿用重生入口的取消处理）。写 running 失败 → 摘占位、不派发、抛错；派发在 `try` 之外——写盘之后到派发之间没有让出点，任何异常路径都只会在写盘之前介入，不存在「盘面有 running 却没有后台任务跟进」的窗口。`_preview_frame_bg` 不再写 running。批量路径不经过此段（D4）。
- **后端终态**：成功 updater 与 `_write_preview_error` 写终态时同刷 `preview_state_at`（与 `_set_preview_state` 同格式 `datetime.now(UTC).isoformat()`）；`_set_preview_state` 额外返回写入的时间戳（语义不变）。重生侧后端不改（本就如此）。
- **前端判代**：`isPreviewResolved(f, startedAt?)` 沿用 `isRegenResolved` 的 `≥` 判代——终态且 `preview_state_at ≥ startedAt` 才结案；不传 / 为 null（`already_running` 读不到 running 时间戳）/ 帧无 `preview_state_at`（旧后端）→ 旧语义。`usePreviewFrame.onSuccess(accepted, i)` → `onAccepted(i, accepted)`，分镜页把 `started_at` 记为本轮锚点；5 分钟超时兜底仍用本地点击时间作起点（两个时间域从不比较）。
- **受理确认窗（D3）**：非 4xx 失败（网络层 / 5xx）→ `onError` 不释放，toast「网络异常，正在确认预览是否已受理…」，记该帧 10 秒确认期限与点击时的 `preview_state_at` 基线（在乐观清空之前记录）；结案 effect 在每次数据更新与时钟 tick 复核：帧为 `running`、或终态且 `preview_state_at` 严格晚于基线 → 已受理（running 转正常跟踪，已终态则直接结案并提示）；到期仍无变化 → 释放并 toast「分镜 N 预览请求未送达，请重试」。确认窗期间旧后端兼容腿（「无 `preview_state_at` 的终态即结案」）对本帧不生效（批量留下的无时间戳终态不得假成功），但「画面指纹变化且无状态」这条旧后端探测腿仍生效（新图确已写回的证据；点击时图已在的存量终态指纹不会变）；回读本身失败不触发判定（只读轮询落地后的缓存，`refetchQueries` 吞掉的取数失败由到期兜底）。非 4xx 的 toast 按有无 HTTP status 区分「网络异常」与「服务异常（N）」。
- **分镜页时钟（D14）**：结案 effect 加 `previewClock` 依赖（`setInterval` 5 秒 tick，在途预览或批量进行中才跑），数据长期不变时 5 分钟兜底、批量「5 分钟无进展」与确认窗到期也能触发。
- **重生（同口径）**：`regenerateFrame` 改抛 `VideoApiError(detail, status)`（message 不变）；`useRegenerateFrame.onError` 只对 4xx 调 `onSyncError`，非 4xx 交详情页确认窗（复用 `regenClock`）：`regen_state === "running"` 或终态且 `regen_state_at` 严格晚于点击基线 → 已受理；到期无变化 → 释放并提示「帧 N 重新生成请求未送达，请重试」。点击基线只用于确认窗的严格大于，**不**传给 `isRegenResolved`。未接确认窗的调用方（remotion 分镜页）维持旧行为。
- **共用纯函数**：`isAcceptedAfterBaseline(state, at, baselineAt)`（`regenTrack.ts`）——两页的确认窗同一判定：running → 已受理；终态且时间戳严格晚于基线 → 已受理；基线缺失时带时间戳的终态即算本轮、无时间戳的存量终态不算。

## 保证边界与部署注意

- **单进程前提**：受理确认建立在「路由返回 202 前已同步写 running」之上，与既有去重/409 一样只在单 Gateway 进程内成立；`GATEWAY_WORKERS` 调大即失效（部署侧已确认为 1）。
- **时间戳同源**：`started_at` 与终态 `preview_state_at` / `regen_state_at` 都来自同一进程的 `datetime.now(UTC)`；前端判代从不把浏览器 `Date.now()` 与服务端时间比大小（10 秒确认窗与 5 分钟兜底只看本地过了多久）。
- **确认窗 10 秒**：路由同步写 running 把「已启动却看不到 running」压到写锁等待量级；写锁被占超过 10 秒的极端情况下会判未送达而服务端仍出图（图照常落盘、不重复计费，只是页面不再跟踪）——不再加长窗口。
- **旧后端兼容腿只在无确认窗时生效**：202 成功但拿不到 `started_at`（旧后端）→ 退回「任一终态即结案」；但确认窗期间兼容腿不生效。
- **用户可感知的行为变更**：网络失败后先提示「确认中」、10 秒内无变化再提示「未送达」（修前是立刻提示失败但继续空等，或被上一轮终态假结案）；重生请求网络失败后页面继续跟踪而不是立刻停。
- **部署顺序**：**先发 Gateway、再发前端**——新前端的结案锚点依赖 Gateway 的同步受理、`started_at` 与终态时间戳刷新；新 Gateway + 旧前端无问题（`started_at` 是加法字段，旧前端忽略）。本批不部署，顺序供部署时执行。
- **已知窄窗**：终态落盘到在途登记摘除之间（毫秒级）点击的请求会得到 `already_running` 且 `started_at` 读不到 running（帧已终态）→ 退回旧语义、以刚完成的终态结案——与重生入口同款已知边界。

## 执行记录与决策

- **后端测试** `backend/tests/test_preview_round_settle.py`（6 用例，真实路由 + 真实 `VideoGenService` + Event 挂起）：① 路由返回 202 时盘面已是 `running` 且 `started_at` 等于帧上 `preview_state_at`；② 先到请求挂在写 running 期间，第二请求须等占位、拿到真实 `started_at`，running 只写一次；③ 写 running 失败 → 不派发、不留在途登记、上抛；④ 成功与失败两条终态都刷新 `preview_state_at`（严格晚于 running 的时间戳）；对照：同帧画面重生在途仍 409 且不写 running。
- **决策（计划未写明的三处）**：条目 35 的 `_expire_stale_running_state` 从「`already_running` 检查之前」移到「占位登记之后」（保证检查与登记之间无 await；在途帧不再被第二次点击折算，与重生入口一致）；`_set_preview_state` 返回写入的时间戳（只加返回值，不改写入语义）；`_preview_started_at` 读不到 running 时 `already_running` 的 `started_at` 为 null（前端退回旧语义）。
- **既有用例迁移**：`test_video_gen_preview_state.py`「bg 开始即写 running」按计划改为「路由受理即写 running」；响应形状断言加 `started_at`、路由级 `_Svc` 桩补 `_set_preview_state`——涉及 `test_preview_async_endpoint.py`（计划内）与 `test_preview_failed_recovery.py` / `test_video_gen_status_gates.py` / `test_frame_visual_operation_conflicts.py` / `test_task_level_preview_guard.py`（**计划 allow 未列的同模块相邻测试文件**，同一原因的断言迁移，按「allow 外的同模块相邻文件可改、记入 changelog」处理）。
- **前端测试（真实 QueryClient）**：分镜页 dom 用例改为真 `useStoryboardWithAudioPolling`（`useQuery` + 轮询）+ 只桩 `api.getStoryboard`（每次调用返回服务端盘面快照）与 `api.previewFrame`，假 `setInterval` + 假 `Date` 推进 3s 轮询 / 5s 时钟 / 10s 确认窗 / 5 分钟兜底；在途判据用预览按钮的禁用态（pending tracker 驱动），不数 spinner 图标。覆盖计划 ①–⑦ 加「正常 202 + started_at：上一轮 done 不结案」与保留的「409 立即释放」对照。详情页重生确认窗另建 `video-gen-detail-regen-confirm.dom.test.tsx`（计划建议改写既有 release 用例的 harness；`vi.mock` 是文件级的，两种 mock 形态放不进同一文件——既有 release 用例保持原样），面板 mock 内用真实 `useRegenerateFrame` 复刻四路接线，真实面板的透传由源码断言钉住。
- **决策：锚点与超时起点分开存**——计划写「把 `started_at` 记进 `previewStartedAtRef`（5 分钟超时仍用它作起点）」，但 Review Focus 禁止浏览器时间与服务端时间比大小；故 `previewAnchorRef`（服务端 `started_at`，判代）与 `previewStartedAtRef`（本地毫秒，超时起点）分开。
- **决策：确认窗回调的透传面**——重生入口在面板里按任务类型分两条链（AI 管线：`FrameOpsPanel` 自持 `useRegenerateFrame`；remotion：`FrameOpsPanel → RemotionCourseFrameOps → RemotionCourseAssetArea`）。要让详情页的确认窗对两类任务都生效、且 `useRegenerateFrame`「只对 4xx 调 `onSyncError`」的契约在接了确认窗的调用方成立，三个组件各加一个可选 `onRegenUnconfirmed` prop（**计划 allow 未列的同模块相邻组件**）；未传的调用方维持旧行为。透传形态在评审第 2 轮订正为**有条件**：`onUnconfirmed: onRegenUnconfirmed && ((i) => onRegenUnconfirmed(i))`——hook 以 `onUnconfirmed` 是否存在区分「交确认窗」与「维持旧行为」，无条件传包装函数会让未接确认窗的调用方也走进确认窗分支（`onSyncError` 永不触发）。
- **决策：`usePreviewFrame` / `useRegenerateFrame` 未接 `onUnconfirmed` 时非 4xx 退回旧行为**（预览立即 toast 失败但不释放、重生立即释放）——计划只描述接了确认窗的分镜页/详情页，这里保住其余调用方零变化。
- **决策（评审第 3 轮）：批量进度与停滞兜底改用墙钟**——`previewClock` 只在「有预览工作」时每 5s 推进；页面闲置超过 5 分钟后首次 effect 会用陈旧的挂载时刻写 `bulkLastProgressAtRef`，下一拍时钟跳到真实时间即被 5 分钟兜底误杀（误报超时、停轮询）。批量分支的进度起点与超时判定恢复 `Date.now()`（与修前一致），`previewClock` 继续只驱动单帧 5 分钟兜底、确认窗到期与 effect 重跑。

## 验收记录

- `cd backend && uv run pytest tests/test_preview_round_settle.py -q`（旧实现）→ `5 failed, 1 passed`：`KeyError: 'preview_state'`（202 时盘面无 running）、`占位期第二请求须等待`、`DID NOT RAISE OSError`、两条 `终态须刷新 preview_state_at`（时间戳相等）；409 对照绿
- 同命令（修后）→ `6 passed`
- `uv run pytest tests/test_preview_round_settle.py tests/test_video_gen_preview_state.py tests/test_preview_async_endpoint.py tests/test_preview_failed_recovery.py tests/test_preview_accounting_context.py tests/test_frame_preview_writeback_isolation.py tests/test_frame_visual_operation_conflicts.py tests/test_task_level_preview_guard.py tests/test_preview_all_endpoint.py tests/test_video_gen_status_gates.py -q -n auto --dist loadfile` → `83 passed`
- `cd backend && CI=true PYTHONPATH=. uv run pytest tests/ -q -n auto --dist loadfile`（全量，= `make test`，后台 204.56s，`0eb8e990`）→ `11141 passed, 105 skipped, 566 warnings`（PR1 后基线 11135 + 新增 6）
- 前端 RED：`pnpm exec vitest run tests/unit/core/video-gen/previewAll.test.ts tests/unit/core/video-gen/regenTrack.test.ts` → `previewAll` `1 failed`（上一轮终态被当本轮结案）、`regenTrack` `7 failed`（`isAcceptedAfterBaseline is not a function`）；分镜页 dom → `6 failed | 3 passed`（正常 202 / ①②③④⑦ 红；409 对照、⑤⑥ 兼容绿）；详情页 dom → `3 failed | 1 passed`（⑧a ⑧b 与接线断言红；⑧c 4xx 立即释放绿）
- 前端 GREEN：`pnpm exec vitest run tests/unit/core/video-gen/previewAll.test.ts tests/unit/core/video-gen/regenTrack.test.ts tests/unit/components/workspace/video-gen/preview-sync-409-release.dom.test.tsx` → `60 passed`；`… video-gen-detail-regen-confirm.dom.test.tsx video-gen-detail-regen-release.dom.test.tsx preview-sync-409-release.dom.test.tsx` → `19 passed`
- `pnpm exec tsc --noEmit -p tsconfig.json` → 0 errors；`pnpm exec vitest run --project node tests/unit/core/video-gen` → `30 passed (30 files), 303 passed`；`pnpm exec vitest run --project dom tests/unit/components/workspace/video-gen` → `43 passed (43 files), 296 passed`
- `cd frontend && pnpm check`（后台）→ eslint `0 errors, 120 warnings`（均为存量未用 import 等告警，本批文件无新增）+ `All matched files use Prettier code style!`；`pnpm test`（后台）→ `Test Files 327 passed (327)`、`Tests 2618 passed (2618)`
- 变异验证（四点各自 RED、还原后 GREEN、`git status --short` 干净）：M1 路由不写 running → `4 failed`（202 时盘面 running / 占位等待 / 写失败 / 受理即 running）；M2 终态写入不刷新 `preview_state_at` → `3 failed`；M3 `isPreviewResolved` 忽略 `startedAt` → `2 failed`（node 判代 + dom 正常 202）；M4 非 4xx 立即释放（去掉确认窗）→ `4 failed`（①②③④）
- OCR R1 修复：新增 dom 用例 ⑨（旧后端指纹腿）修前 `1 failed | 9 passed` → 修后 `10 passed`；后端定向（round_settle / preview_state / async_endpoint / conflicts）→ `26 passed`；前端定向（node + 分镜页 + 详情页）→ `71 passed`；`tsc --noEmit` 0 errors
- 评审修复后全量门禁重跑（`141441ad`，后台）→ 后端全量 `11141 passed, 105 skipped, 564 warnings`（78.70s）；`pnpm check` → `0 errors, 120 warnings`（存量）+ Prettier 通过；`pnpm test` → `Test Files 327 passed (327)`、`Tests 2619 passed (2619)`
- OCR R2 修复：hook 契约用例 `frame-mutation-error-routing.dom.test.tsx`（7 条）——对「预览未接确认窗即释放」的回归做变异（临时恢复立即释放）→ `1 failed`，还原后 `7 passed`；分镜页 ② 增补「期限处预约 10s 一次性唤醒」断言；定向 dom（契约 + 分镜页 + 详情页）→ `27 passed`；node `tests/unit/core/video-gen` → `303 passed`；video-gen 全部 dom → `49 files, 325 passed`；`tsc --noEmit` 0 errors
- 评审第 2 轮修复后全量门禁重跑（`5e15acd8`，后台）→ 后端全量 `11141 passed, 105 skipped, 564 warnings`（145.37s）；`pnpm check` → `0 errors, 120 warnings`（存量）+ Prettier 通过；`pnpm test` → `Test Files 328 passed (328)`、`Tests 2626 passed (2626)`
- `pre-commit run --files <改动文件>`（本机未装 hooks，手动）→ `ruff lint / ruff format / eslint / prettier / gitleaks 全部 Passed`
- OCR R3 修复：分镜页 dom 新增用例 ⑩（闲置 5 分 10 秒后再开批量）修前 `1 failed`（误报「批量预览超时（5 分钟无进展）」）→ 修后 `11 passed`（该文件）；`regenTrack` 新增「时间戳解析失败按已受理退化」用例修前 `1 failed` → 修后 `21 passed`；定向 `tests/unit/core/video-gen tests/unit/components/workspace/video-gen` → `87 files / 663 passed`；`pnpm exec tsc --noEmit` 0 errors
- OCR R3 变异：M5 批量分支改回读 `previewClock` → 用例 ⑩ `1 failed`，还原后 GREEN；M6 `isAcceptedAfterBaseline` 解析失败改回 `false` → `1 failed`，还原后 `21 passed`；`git status --short` 干净
- OCR R4 修复：后端新增「`_preview_started_at` 按帧 index 定位」用例修前 `1 failed` → 修后 `7 passed`（`test_preview_round_settle.py`）；前端新增 ⑧d「确认窗首个回读已是本轮 done」用例修前 `1 failed` → 修后 `5 passed`（该文件）；定向 `tests/unit/core/video-gen tests/unit/components/workspace/video-gen` → `87 files / 664 passed`；后端预览相关 10 文件 → `84 passed`；`pnpm exec tsc --noEmit` 0 errors
- OCR R4 变异：M7 `_preview_started_at` 改回列表下标 → 后端用例 `1 failed`，还原后 `7 passed`；M8 确认窗已终态路径改回读 `f.visual_committed` → ⑧d `1 failed`，还原后 `5 passed`；`git status --short` 干净
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过`

## AI 评审记录（OCR）

- **第 1 轮（run 47273953864，CI 七项绿）**：9 条，均 low。
  - 已修（`141441ad`）：
    - `video-gen-storyboard.tsx` L1015 bug·low——确认窗内 `continue` 跳过了「画面指纹变化且无状态」的旧后端探测腿，旧后端 + POST 响应丢失时 10 秒后必判「未送达」而图其实已写回。计划 D3 只要求窗内停用「无时间戳终态即结案」那条兼容腿（防批量存量终态假成功），指纹腿是「画面确实换了」的证据、与 ④ 不冲突（点击时图已在，指纹不会变）——窗内启用。新增 dom 用例 ⑨（修前 RED）。
    - `hooks.ts` L499 maintainability·low——非 4xx 分支把 5xx 也说成「网络异常」：按有无 HTTP status 区分「网络异常，正在确认…」与「服务异常（N），正在确认…」。
    - `types.ts` L161 maintainability·low——`StoryboardFrameData.preview_state_at` 与 `FrameLite` / `PreviewAccepted` 的可空口径不一致：统一为 `string | null`。
    - `video-gen-storyboard.tsx` L1011 maintainability·low——到期分支在 `settlePreview` 之前的冗余 `delete`：去掉，结案路径只在 `settlePreview` 一处收口。
    - `routers/video_gen.py` L2706 bug·low——「请求在写 running 与派发之间被取消会留孤儿 running」：**核实为不可达**（`_update_storyboard` 持锁后的读改写没有让出点，取消只能在写盘之前的等锁处送达），仍把派发移到 `try` 之外，让该不变量成为结构性保证。
  - 婉拒：
    - `hooks.ts` L487 maintainability·low（两个 hook 的 `onError` 同构，建议抽公共分发 helper）、`video-gen-storyboard.tsx` L999 / `video-gen-detail.tsx` L515 maintainability·low（确认窗三分支与 ref 清理清单建议抽 helper）——三条都是结构重构，本批约束「只做行为修复，不做结构重构」；同构在修前即存在，本批只是各加了一路分支。
    - `video-gen-storyboard.tsx` L1010 bug·low——到期判「未送达」后若服务端第 11 秒才写 running，页面不再跟踪。计划风险表明示接受的残余（「图照常落盘、不重复计费，只是页面不再跟踪，不再加长窗口」）；且用户按提示重试时拿到的是带 `started_at` 的 202 `already_running`（不是 409）并被正常跟踪到终态，不是死路。分镜页加「首见 running」跟踪属新行为，不在本批。

- **第 2 轮（run 47276035033，CI 七项绿）**：11 条——2 条 medium（内联）+ 9 条 low。
  - medium·已修（`5e15acd8`）：`hooks.ts` L681 bug·medium——`usePreviewFrame`「未接确认窗」兜底写成了立即释放，而它修前对非 4xx 是**不释放**（交轮询/超时兜底）→ 改回；`video-gen-storyboard.tsx` L992 maintainability·medium——结案 effect 的 `now` 取自 `Date.now()`、依赖里的 `previewClock` 未被读取（`exhaustive-deps` 会提示多余依赖，被后人按提示删掉则到期判定永不执行）→ 改以 `previewClock` 为「现在」。
  - low·已修：三个中间组件（`FrameOpsPanel` / `RemotionCourseFrameOps` / `RemotionCourseAssetArea`）曾**无条件**传 `onUnconfirmed: (i) => onRegenUnconfirmed?.(i)`——父组件未接确认窗时（remotion 分镜页）hook 仍走确认窗分支、`onSyncError` 永不触发、toast「确认中」后无人结案（评审标 maintainability，实为回归）→ 改为只在父组件传入时才传，并以 hook 契约用例钉住；确认窗到期只落在 5s tick 上、实际 10~15s 才提示 → 开窗时在期限那一刻预约一次性 `setTimeout` 推进时钟（两页；结案/卸载时清掉）；`trackRegenAccepted` 同步删点击基线；`REGEN_/PREVIEW_CONFIRM_WINDOW_MS` 两个同义常量合并为 `ACCEPT_CONFIRM_WINDOW_MS`；`isAcceptedAfterBaseline` 注释标注「基线缺失 + 他标签页在点击前刚写入、本地缓存未刷新的终态会被当本轮」的已知边界（不为此加「必须先看到 running」前提——轮次在两次轮询间走完的正常受理会被误杀）。
  - low·婉拒：确认窗内帧被删要等 10 秒才以「未送达」释放——计划 Task 3（PR3）就是「结案循环补帧已消失立即收口」，在那批实现并覆盖确认窗内的帧；「后端折算 stale running → error 时不带 `regen_state_at`」与事实不符（POST 入口的 `_expire_stale_running_state` 落盘时写 `_at`，GET 侧 `fold_stale_running_states` 只改响应、保留 running 时的 `_at`），不构成「基线有值而终态无时间戳」的路径；确认窗三分支 / ref 清理清单抽公共 hook 或 helper——结构重构，本批不做（同第 1 轮口径）。

- **第 3 轮（run 47279342924，CI 七项绿；最后一轮）**：9 条——1 条 high（内联）+ 8 条 low。
  - high·已修：`video-gen-storyboard.tsx` L1098 bug·high——批量预览的进度起点被写成 `previewClock`，而该时钟只在有预览工作时每 5s 推进；页面闲置超过 5 分钟后再开批量，首次 effect 用陈旧挂载时刻写入 `bulkLastProgressAtRef`，下一拍即被判「5 分钟无进展」并停轮询（R2 的 `now = previewClock` 修复引入的真实回归）→ 批量分支的进度与超时判定改用 `Date.now()`，单帧兜底/确认窗仍读 `previewClock`；新增 dom 用例 ⑩（修前 RED）。
  - low·已修：`regenTrack.ts` L83 bug·low——`isAcceptedAfterBaseline` 解析失败返回 `false`（fail-closed），与 `isRegenResolved` / `isPreviewResolved` 的 fail-open 不一致，时间戳格式意外变化时会把已受理并计费的结果判成「未送达」→ 改为 fail-open（新增 node 用例，修前 RED）；`video-gen-detail.tsx` L313 与 `video-gen-storyboard.tsx` L854 bug·low——同帧重复 `onUnconfirmed` 直接覆盖 Map 里的定时器句柄、旧期限定时器残留 → 开窗前先 `dropXxxConfirm`（无可达的双触发路径，按防御性清理处理，不新增测试）；`video-gen-detail.tsx` L1227 maintainability·low——4xx 同步释放走 `onRegenSyncError` 不经结案 effect 的清理分支，点击基线残留 → 新增 `releaseRegenSync` 一并清确认窗与基线（同上，防御性清理）。
  - low·婉拒：确认窗整套机制与详情页 regen 版抽 `useAcceptConfirmWindow()` 公共 hook——结构重构，本批不做；三个中间组件的 `onRegenUnconfirmed && ((i) => onRegenUnconfirmed(i))` 建议直接透传——该包装是 R2 为「接/未接确认窗」语义显式化的产物，行为等价、改动无用户可感知差异，同属风格整理；`useRegenerateFrame` / `usePreviewFrame` 两个 `onError` 同构、建议抽公共分发 helper——同第 1/2 轮口径，结构重构不做；`PreviewAccepted` 改为可辨识联合——纯类型整理，运行时零变化，留作后续。

- **第 4 轮（run 47291433622，CI 七项绿）**：9 条——2 条 medium（内联）+ 7 条 low。
  - medium·已修（`76074571`）：`routers/video_gen.py` L2730 bug·medium——`_preview_started_at` 按列表下标取帧，而同模块其它位置（`validate_frame_previewable`、`_preview_all_bg` 的 `frames_by_index`）一律按 `index` 键定位；frames 顺序与 index 不对齐（删/插帧重排、旧数据缺帧）时会把别的镜的 `running` 时间戳当成这一帧的 `started_at`，前端按轮次判终态时认错轮。改为按 `index` 键定位（新增后端用例，修前 RED）。
  - medium·已修（`76074571`）：`video-gen-detail.tsx` L553 bug·medium——确认窗首次回读已是本轮终态（快速轮次在两次轮询间走完）时，`visual_committed` 已被本轮写成 true，拿现值当起点会判不出 false→true 翻转（只提示「重新生成完成」、不破缩略图缓存、新画面要刷新才看到）→ 点击时单独快照 `visual_committed`，仅「已终态」路径使用；running 路径维持首见 running 口径（后端 running 写 false）。新增 ⑧d（修前 RED）。
  - low·已修：详情页路由页对 `taskId` 加 `key` 强制换任务重挂载（同一动态路由在任务间切换时实例不重建，确认窗/基线等按帧 index 存的 ref 会串到新任务同 index 帧、到期误弹「未送达」；该路由文件属 allow 外同模块相邻文件，记入此处）；分镜页补「锚点 null 退回旧语义」注释（`running` + `preview_state_at === null` 时若缓存残留上一轮 `preview_error` 会提前结案，与既有兼容腿同源）。
  - low·婉拒：`regenTrack.ts` / `hooks.ts` 的 `parseServerIso` 双解析与 `isSyncReject` 判据抽公共小工具——结构重构，本批不做（第 1/2/3 轮同口径）；三个中间组件直接透传 `onRegenUnconfirmed`——行为等价、无用户可感知差异；确认窗机制抽 `useAcceptConfirm()` hook——结构重构；`PreviewAccepted` 改可辨识联合——纯类型整理、运行时零变化。

## 未验证边界

- 未部署、未调用付费 API：全部走 Provider 桩、临时目录、真实 QueryClient + `getStoryboard` 桩；计划 §5 部署后真实验收（含断网/代理制造 POST 失败的第 3 项）未执行。
- remotion 分镜页（`remotion-course-storyboard.tsx`）自己的重生跟踪未接确认窗（计划范围外），其非 4xx 失败维持修前行为。
- 索引漂移（删中间镜）未根治（D5），Task 3 补「帧已消失立即收口」。
- 批量预览路径的结案口径不动（D4：批量不写 running），批量重试「秒结案」由 Task 3 修。
- 2026-12-07 订正：本节「索引漂移（删中间镜）未根治，Task 3 补『帧已消失立即收口』」只覆盖 index 消失；删前面的帧导致的 reindex 当时未覆盖，已由加固批 B 以「帧数 + 身份快照」兜底（稳定帧 ID 仍未做）。另：受理确认窗的残余成因是「点击 → 202」在途窗口与回读本身慢两项（原归因不成立，已删除）。见 `docs/plans/2026-12-07-video-gen-preview-round-hardening-plan.md` §1.1。
