# Video-gen 预览按轮次结案与任务级入口防护（PR3/6）

> **状态**：已执行（2026-12-04；PR 号与合入 commit 见计划 `docs/plans/2026-12-04-video-gen-preview-round-and-task-guard-plan.md` 状态头回填；未部署，未调用付费 API）。计划 Task 3（§3 PR3）；执行基线 commit `ec56f182`（PR2 合入后的 main）。
> **TL;DR**：批量预览重试「秒结案」——后端重试不清旧 `preview_error`，前端把「有 error」当已结案，点「失败 N 帧，点击重试」后页面立刻认为批量完成、停轮询。本批：后台任务读到快照后**一次**清旧错（不写 running）；前端成功时先乐观清旧错；分镜页结案循环补「帧已消失」分支（预览在途删帧立即收口，确认窗内的帧同样不等 10 秒）。影响面 = `routers/video_gen.py`（`_preview_all_bg` 清错段）+ 前端 `hooks.ts`/分镜页 + 测试；不改 `service.py`、任务级入口、单帧预览入口、上传端点、worker、config、模板、`previewAll.ts` 计数函数。部署：PR3 两端都发才完整，任一顺序都不劣于现状。

## 根因与修法

- **根因**（计划 §2.1 P3/P4、§2.4 #4/#7）：批量路径不写 `preview_state`，前端结案走 `unresolvedPreviewCount`（无图且无 `preview_error` 即未结案）；重试时旧 `preview_error` 仍在盘面与缓存里 → 计数 0 → 批量 banner 消失、轮询停，新图要刷新才出现。分镜页结案循环没有「帧已消失」分支：预览在途删帧后 pending 一直留到 5 分钟超时（确认窗内的帧要等 10 秒判「未送达」）。
- **后端（D4/D12）**：`_preview_all_bg` 成功读到快照之后、创建帧任务之前，经**一次** `svc._update_storyboard` 对全部 `frame_indices` 帧 `pop` 旧 `preview_error`——**不写 `running`**（批量 running 生命周期闭合不了：`_one` 对上传帧 / 重生在途帧 / 已有图提前 return、快照缺失 return 都会让帧滞留 running）。路由「去重检查 → 登记 `_preview_all_running`」保持零 await（写盘只在后台任务里；放路由侧会让两个并发请求都通过去重检查后各启一个循环，后写者覆盖登记）。清错失败（写锁 / IO）记 warning 后继续派发：成功路径本身会清旧错，失败路径会写新错误，前端乐观清错盖住回读窗口。
- **前端乐观清错**：`usePreviewAll.onSuccess` 在 `onStarted` 之前，用 `pendingPreviewFrames`（= 无 `visual_url` 且非用户上传，与后端 `pending` 同一判据）逐帧 `clearFramePreviewError`——回读落地前 `unresolvedPreviewCount` 即 > 0，批量 banner 与轮询保持；回读后以服务端为准。`previewAll.ts` 的三个计数函数不改。
- **删帧收口（D5）**：分镜页结案循环在确认窗分支**之前**补「帧已消失」分支——`f === undefined && storyboardQuery.isSuccess` → 立即 `settlePreview(idx)`、不弹成功/失败 toast；数据未加载时保持等待（`isSuccess` guard，不把「未加载」误判为「已删除」）。`isSuccess` 加入 effect 依赖。
- **失败与跳过语义不变**：`_one` 单帧失败仍写本轮新 `preview_error`；空提示词帧仍写明确跳过态（沿用 `_write_preview_error` 的「类名: 原文」口径，不改文案）；画面重生在途的帧仍跳过且不写错误（走 5 分钟无进展兜底）。

## 保证边界与部署注意

- **批量撞帧仍走 5 分钟兜底**：入口检查之后、派发之前才启动的画面重生由 `_one` 重查跳过，既无图也无 error——前端靠「批量 5 分钟无进展」兜底，本批**不**消除该等待（不得写成「批量撞车不再白等」）。
- **清错写与路由登记分离**：原子性靠「路由零 await」保证，清错写盘在后台任务里；写盘失败不阻塞派发（见上）。
- **部署顺序**：**PR3 两端都发才完整**（前端乐观清错 + 后端清错）；任一顺序都不劣于现状——只发后端时前端靠回读后的新状态结案（旧图/旧错窗口仍在回读前），只发前端时乐观清错后由后端成功路径清旧错。
- 本批不部署、不调付费 API。

## 执行记录与决策

- **决策：清错失败不中止派发**（计划未写明）——`svc._update_storyboard` 抛错（写锁等待超时 / IO）时 warning 后继续创建帧任务；中止会让 202 已返回却没有任何帧被生成。
- **决策：空提示词跳过态沿用既有 `preview_error` 文案**（带 `RuntimeError: ` 前缀）——`_write_preview_error` 的既有口径，本批不改用户可见文案。
- **决策：「数据未加载」腿的覆盖方式**——`isSuccess` guard 保证不误判；初始加载完成前页面上不存在可点的预览按钮，未单独构造 dom 用例（dom 用例覆盖「已加载 + 帧消失」主路径）。
- **测试口径**：后端用例用 `_CountingGateProvider` 的 `entered_all` / `_write_preview_error` 包装的事件等待，不靠 sleep 猜时序；原子性用例人为占住 `svc._sb_write_lock` 后并发两个 `/preview-all`。
- **allow 外相邻文件**：`frontend/src/core/video-gen/previewAll.ts` 仅新增 `PreviewErrorSig` / `PreviewErrorSnapshot` 两个类型别名（OCR R3 low：快照类型去重），**不动**三个计数函数的实现与语义。

## 验收记录

- `cd backend && uv run pytest tests/test_preview_all_retry_settle.py -q`（旧实现 + 测试修正后）→ `1 failed, 2 passed`：清旧错用例在 Provider 挂起期间盘面仍带 `preview_error`（`assert 'preview_error' not in {...}`）；对照（`_one` 不写状态）与原子性用例绿
- 同命令（修后）→ `3 passed`
- 后端定向 `tests/test_preview_all_retry_settle.py tests/test_preview_all_endpoint.py tests/test_preview_async_endpoint.py tests/test_video_gen_preview_concurrency.py tests/test_frame_visual_operation_conflicts.py tests/test_video_gen_preview_state.py -q -n auto --dist loadfile` → `36 passed`
- 前端 RED：`pnpm exec vitest run tests/unit/components/workspace/video-gen/preview-all-retry-settle.dom.test.tsx` → `1 failed`（乐观清错前 `unresolvedPreviewCount` 为 0）；`… preview-sync-409-release.dom.test.tsx -t ⑪` → `1 failed`（帧消失后仍在轮询）
- 前端 GREEN：同两文件 → `2 files / 13 passed`；定向 `pnpm exec vitest run tests/unit/core/video-gen tests/unit/components/workspace/video-gen` → `88 files / 666 passed`；`pnpm exec tsc --noEmit` → 0 errors
- 变异验证（M9/M10 各自 RED、还原后 GREEN、`git status --short` 干净）：M9 去掉 `_preview_all_bg` 的清错写 → 后端 `2 failed`（清旧错 + 对照），还原后 `3 passed`；M10 去掉 `usePreviewAll.onSuccess` 的乐观清错 → 前端 `1 failed`（回读前 `unresolvedPreviewCount` 归 0），还原后 GREEN
- `pre-commit run --files <改动文件>`（本机未装 hooks，手动）→ `ruff lint / ruff format / eslint / prettier / gitleaks 全部 Passed`
- OCR R1 修复：竞态用例（回读抢先返回旧错误）修前 `1 failed`（回读把乐观清错盖回去 → `unresolvedPreviewCount` 归 0）→ 修后 `13 passed`（两文件）；`tsc --noEmit` 0 errors
- OCR R2 修复：后端 `test_preview_all_retry_settle.py` → `3 passed`（新增「重生在途帧保留旧错误」「成对清状态」断言）；前端两文件 → `17 passed`（持续兜底竞态）；定向 88 files / 666 passed；`tsc --noEmit` 0 errors
- OCR R3 修复：后端新增「写盘期间启动重生 → 跳过帧恢复旧错误」确定性用例 → `4 passed`；定向 6 文件 → `37 passed`；前端两文件 → `17 passed`、`tests/unit/core/video-gen + components/workspace/video-gen` → `88 files / 666 passed`；`tsc --noEmit` 0 errors
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过`

## AI 评审记录（OCR）

- **第 1 轮（run 47303567911，CI 七项绿）**：1 条 medium（内联），无 low。
  - medium·已修（`d3b88d9b`）：`hooks.ts` L710 bug·medium——乐观清错后立刻 `invalidateQueries` 存在时序竞争：后端清错在 `_preview_all_bg` 后台任务里，回读若抢在写盘之前落地会用旧 `preview_error` 覆盖乐观值（`unresolvedPreviewCount` 回 0、批量 banner 消失、轮询停，本次缺陷在竞态窗口内复现）。修法：回读落地后只对「仍是点击时那条旧错误（`preview_error` 文案与 `preview_state_at` 均未变）」的帧再清一次；本轮新写的错误（文案/时间戳不同）保留。新增/改写 dom 竞态断言（修前 RED）。

- **第 2 轮（run 47306308997，CI 七项绿）**：1 条 medium（内联）+ 2 条 low（汇总），均已修（`a9d07d80`）。
  - medium（`hooks.ts` L745）：二次清错只跑一次，3s 轮询若再带回同一旧错误就没有清理机会——修法：`usePreviewAll.onStarted` 携带点击时旧错误快照，分镜页在批量进行中**每次数据更新**按快照持续兜底（只清「文案 + `preview_state_at` 都未变」的旧错误）。
  - low（`routers/video_gen.py` L2850）：清错对全量 `frame_indices` 生效而 `_one` 有几条「跳过且不写新终态」的提前 return——清错收窄为「确定会派发」的帧，后端用例补「重生在途帧保留旧错误」断言。
  - low（`routers/video_gen.py` L2854）：只 pop `preview_error` 留 `preview_state=error` 半清理态——改为成对清三个键。

- **第 3 轮（run 47311368253，CI 七项绿）**：2 条 medium（内联）+ 2 条 low（汇总），本轮已修；按用户指示，此后各轮评审只记录处置、不再改代码，CI 绿即合入。
  - medium（`routers/video_gen.py` L2865）：`_will_dispatch` 基于快照判定，而清错写盘是让出点——写盘完成到 `_one` 执行之间并发的单帧预览 / 画面重生可登记在途，帧被清错后 `_one` 却跳过 →「无图无错」悬空。修法：记录被清掉的旧值，`_one` 的两条在途跳过分支原样恢复旧错误（不写新错误）；新增「写盘期间启动重生」的确定性用例（修前 RED）。
  - medium（`video-gen-storyboard.tsx` L1134）：前端兜底清错没有「是否真会派发」判别，会把后端刻意保留的旧错误（重生在途被跳过的帧）长期反复抹掉。修法：兜底清错加 30 秒时间窗（`BULK_STALE_CLEAR_WINDOW_MS`），窗外不再清，服务端保留的旧错误原样生效、批量照常结案；批量结束/超时清空快照。
  - low（`hooks.ts` L714）：`setQueryData` updater 内写外部 Map 属副作用——改为先 `getQueryData` 构建快照，再调用纯 updater。
  - low（`hooks.ts` L694）：旧错误快照类型重复 4 处——`previewAll.ts` 导出 `PreviewErrorSig` / `PreviewErrorSnapshot`，各引用点统一。

## 未验证边界

- 未部署、未调用付费 API：Provider 挂起/放行用桩，真实上游未验证；计划 §5 部署后真实验收未执行。
- 批量撞帧（入口检查之后、派发之前才启动的画面重生）仍走 5 分钟无进展兜底（见「保证边界」）。
- 索引漂移（删中间帧）未根治（D5）：本批只做「帧已消失立即收口」，不保证后续帧的序号稳定。
- 「数据未加载」腿未单独构造 dom 用例（`isSuccess` guard 保证，见「执行记录与决策」）。
- 2026-12-07 订正：上一行「`isSuccess` guard 保证」不成立——`status=generating` 占位经 `select` 归一为 undefined 后 `isSuccess` 仍为 true，在途预览会被当成「帧已删除」静默释放；加固批 B 已改为按有无 frames 判并补 dom 用例。「帧已消失立即收口」同样只覆盖 index 消失，reindex 由加固批 B 兜底。见 `docs/plans/2026-12-07-video-gen-preview-round-hardening-plan.md` §1.1。
