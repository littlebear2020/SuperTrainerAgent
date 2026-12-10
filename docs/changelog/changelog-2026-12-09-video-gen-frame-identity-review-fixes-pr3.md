# Video-gen 帧身份复核修复 PR3：前端

> **状态**：已执行（2026-12-10；执行计划 `docs/plans/2026-12-09-video-gen-frame-identity-review-fixes-plan.md` §4 Task 3.1–3.5；分支 `frame-review-fixes-pr3` → PR #117 → main（rebase 合入 `bc6ef5fa`）；未部署、未调用付费 API、未跑 live）。
> **TL;DR**：四处列表挂载键从帧下标改成帧 id（增删 / 重排后换到该下标的另一帧不再复用同一个实例）；14 个付费 / 写操作 mutation 显式 `networkMode: "always"`（断网点点击当场发出并可见失败，不再静默暂停、恢复联网后突然补发）；课程分镜页的批量配音在途标志改读随分镜轮询的实时字段；E2E mock 补齐两条批量路由、模式不同 409、在途未解决阶段 409、GET storyboard 合并 `audio_regen_running`。另订正 A3。
> **关键决策**：挂载键用 `frame.id ?? frame.index`（旧分镜无 id 时退回下标；选帧语义不变，`selectedFrame` 仍是下标）；批量标志在轮询条件里从查询缓存读（React Query 在 render 期同步求值 `refetchInterval`，thunk 读声明在轮询之后的 const 会 TDZ 炸页）；模式不同 409 在 mock 里用 `json` 不用 `reject`（后者会作废在途那一轮尚未绑定的排队终态，后端在改任何状态之前就抛 409）。
> **影响面**：`frontend/src/components/workspace/video-gen/{video-gen-detail,video-gen-frame-strip,video-gen-storyboard,remotion-course-storyboard}.tsx`、`frontend/src/core/video-gen/{hooks,types}.ts`、`frontend/tests/e2e/utils/mock-video-api.ts`、`frontend/tests/e2e/video-gen-frame-regen.spec.ts`、4 个单测文件（3 个新增）；`docs/plans/2026-12-08-video-gen-frame-op-identity-plan.md`（A3）；`config_version` 未碰；backend、worker、镜像一行未动。

## 做法

**Task 3.1 M6+N4 挂载键**

- `video-gen-detail.tsx` 的 `FrameOpsPanel`、`video-gen-frame-strip.tsx` 的 `ThumbClip`、`video-gen-storyboard.tsx` 的 `FrameCard`（分组视图与平铺视图各一处）：`key={frame.index}` → `key={frame.id ?? frame.index}`。修前：增删 / 重排后换到该下标的那一帧复用同一个实例，旁白草稿、裂图标记、进行中的上传闭包都留在另一帧上；同一帧换了下标反而整体重挂。修后：换帧必重挂，同一帧换下标不重挂。
- 新增 `detail-frame-panel-key.dom.test.tsx`、`storyboard-frame-key.dom.test.tsx`。

**Task 3.2 M8+N5 离线照常发**

- `hooks.ts` 14 个 mutation hook 各加 `networkMode: "always"` 与一行注释：`useSubmitVideo`、`useRenderFromDraft`、`useRegenerateFrame`、`useRegenerateAllAudio`、`usePreviewFrame`、`usePreviewAll`、`useRegenerateFramePrompt`、`useExtractScript`、`useRecomposeTask`、`useReRenderTask`、`useGenerateStyleAnchor`、`useGenerateCharacterSheet`、`useRedoVimaxShot`、`useGenerateAudio`。修前默认 `online`：断网时 mutation 被 React Query 静默暂停（界面没有失败提示），恢复联网后突然补发——付费调用可能已不是用户本意。
- 新增 `hooks-network-mode.dom.test.tsx`（3 条）。

**Task 3.3 M9 前端半**

- `types.ts`：`StoryboardData.audio_regen_running?: boolean`。
- `remotion-course-storyboard.tsx`：`batchAudioRunning` 从 `task?.payload?.audio_regen_running`（task 查询拿到一次即 `enabled:false`，标志被冻结）改读 `storyboard?.audio_regen_running`（PR1 后端已在 GET storyboard 合并）。
- 轮询条件 `pollWhileTrackedRegen` 从查询缓存读批量标志（见「与计划的偏差 ③」）。

**Task 3.4 E2E mock 与后端同口径**

- `mock-video-api.ts`：帧级重生入口在 `replayed` 判定之后、写 `aliases` 之前加模式不同 409（文案与 PR1 Task 1.2 逐字一致）；未解决阶段判定改成与 `backend/app/gateway/video_gen/visual_availability.py:185-197` 同口径（`regen_state` 为 `error` **或** `running`）；新增 `/regenerate-audio` 与 `/preview-all` 两条路由（守卫顺序与文案逐字对齐后端）；GET storyboard 合并 `audio_regen_running`（恒为 bool）。
- `video-gen-frame-regen.spec.ts` 新增 4 条：批量配音在途的 D8 轮次（帧级同模式请求 `already_running`、`round: null`；点「重生画面」→ 409 提示，不出现「配音已更新」）；在途帧保留未覆盖的失败阶段（不覆盖该阶段的请求 409、不开新轮；覆盖的模式照常开轮）；mock 自证（批量登记、守卫顺序、`audio_regen_running` 合并）；mock 自证（重排负例：越界 400、过期 `X-Frame-Id` 409、带 id 时不查 `from_index`）。

## 与计划的偏差

① **模式不同 409 用 `json(route, 409, …)` 不用计划写的 `reject(409, …)`**：`reject` 带「作废这一帧尚未绑定的排队终态」副作用，而后端 `_join_or_replay` 在改任何状态之前就抛 409——在途那一轮自己的排队终态不能被这次被拒的请求清掉。

② **计划写「两条 mock 路由返回 D8 形状」**：后端批量响应实际是 `/regenerate-audio` → `{status:"started", frames:[…]}`、`/preview-all` → `{status, count}`；D8 形状（`round: null`、`started_at: null`、`mode: "audio_only"`）体现在批量期间**帧级**请求的 `already_running` 上。mock 按后端实际形状实现，D8 覆盖走帧级请求。

③ **M9 前端半的 TDZ 回归（首版按计划落地后整页崩溃）**：计划要求 `batchAudioRunning` 声明在轮询 hook 之后（storyboard 来自它）。首版单测与 lint 全绿，但本批首轮 e2e 里课程分镜页一渲染就抛 `Cannot access 'U' before initialization`（`video-assets.spec.ts:644` 与 `video-gen-edit-safety.spec.ts:275` 双双失败）——React Query 在 render 期同步求值 `refetchInterval`，thunk 读到了尚未初始化的 `batchAudioRunning`。改为：thunk 从查询缓存读同一字段（`qc.getQueryData<StoryboardData>([STORYBOARD_KEY, taskId])?.audio_regen_running`，与 `hasRunningRegen` 同一个缓存对象；`select` 是恒等映射，缓存恒为最近一次 GET 的原始分镜），render 期的 `batchAudioRunning` 只留给 effect。同时把 dom 单测的轮询 hook 桩改成在 render 期同步求值第 4 参（与真 React Query 同口径），让这一类 TDZ 在单测层就拦得住。

④ **用例层面的三处订正**：
- M9 计划「加一条」用例与既有用例同构 → 把既有用例升级成 storyboard 级标志的 true/false 一对（条数不增，46 条）。
- 批量进行中再次发起 `/regenerate-audio`：后端先查在途登记（批量已把全部帧登记进在途表）再查 payload 标记，所以批量期间第二次必得 `有帧正在重新生成，请等待完成后再重生配音`；payload 标记只兜「上次崩溃残留」（在途表为空、只有标记）——用例改为两条各断言一次。
- 重排负例自证：`to_index == n` 是合法的「移到末尾」（后端只拒 `to > n_frames`），越界用 `to_index: n + 1`。

⑤ **`useRedoVimaxShot` 在计划的 14 个 hook 清单里**，照计划加了 `networkMode`；ViMax 其余一律不动。

## RED 清单

| 任务 | 命令 | RED | GREEN |
|---|---|---|---|
| 3.1 | `pnpm exec vitest run tests/unit/components/workspace/video-gen/detail-frame-panel-key.dom.test.tsx tests/unit/components/workspace/video-gen/storyboard-frame-key.dom.test.tsx` | `5 failed / 1 passed` | `6 passed`；相关 93 个测试文件 `784 passed` |
| 3.2 | `pnpm exec vitest run src/core/video-gen/hooks-network-mode.dom.test.tsx` | `3 failed`（`expected 1 times, got 0 times`） | `3 passed`；与 D9 重试用例合跑 8 文件 `56 passed` |
| 3.3 | `pnpm exec vitest run tests/unit/components/workspace/video-gen/remotion-course-storyboard.dom.test.tsx` | `1 failed / 45 passed` | `46 passed` |
| 3.3 TDZ 回归 | 同上 | `46 failed`（`Cannot access 'batchAudioRunning' before initialization`） | `46 passed` |
| 3.4 | `pnpm exec playwright test video-gen-frame-regen.spec.ts --reporter=line` | `3 failed`（两条批量路由 `404 Unhandled video API`；未解决阶段用例拿到 202 `started` round 3） | 三条受影响 spec `51 passed`；全量 `pnpm exec playwright test video --reporter=line` `73 passed (51.9s)`（中途两轮各错一条用例期望，见「与计划的偏差 ④」；一轮里 `video-gen-frame-visual-isolation.spec.ts:243` 偶发超时，见「已知遗留」） |

## 用户可感知变更

| 操作 | 修前 | 修后 |
|---|---|---|
| 增删 / 重排帧后，被换到同一位置的另一帧 | 复用同一个组件实例：旁白草稿、裂图标记、进行中的上传留在另一帧上 | 换帧必重挂（key 用帧 id）；同一帧换下标不重挂 |
| 断网时点「重生画面 / 重生配音 / 预览 / 渲染 / 提交」等付费或写操作 | 请求被静默暂停，界面无失败提示；恢复联网后突然补发 | 当场发出，失败可见（帧级两条按 D9 自动重试 3 次后提示） |
| 课程分镜页：批量重生配音在途 | 标志读 task payload（页面打开时取一次即冻结）：批量结束后仍显示在途 / 批量开始后仍显示不在途 | 读随分镜轮询的实时字段 |
| 某镜在以 `audio_only` 重生时点「重生画面」（E2E） | mock 回 202，生产 409 | mock 与后端同口径（409 + 同一文案） |

## 验收记录

| 命令 | 实际输出关键行 |
|---|---|
| `cd backend && make test`（跑在 `774e64dc`；此后只改 2 个前端测试文件与本文件，backend 一行未动） | 第 1 轮 `1 failed, 12318 passed, 109 skipped, 633 warnings in 95.01s`——失败的是 `tests/test_aio_sandbox_local_backend.py::test_empty_environment_does_not_warn`（PR2 changelog 已记的顺序相关偶发，与本批无关）；同码重跑 `12319 passed, 109 skipped, 634 warnings in 88.45s`（exit=0） |
| `cd frontend && pnpm check`（最终树） | `✖ 119 problems (0 errors, 119 warnings)` + `All matched files use Prettier code style!`（exit=0；本批开始前 120 条告警，净 −1） |
| `cd frontend && pnpm test`（最终树） | `Test Files  340 passed (340)` / `Tests  2869 passed (2869)`（exit=0） |
| `pnpm exec eslint` + `pnpm exec prettier --check`（两个新增单测文件） | 两条均 exit=0（0 error / 0 warning） |
| `pnpm exec vitest run`（两个新增单测文件） | `Test Files  2 passed (2)` / `Tests  6 passed (6)` |
| `pnpm exec playwright test video --reporter=line`（全量） | `73 passed (51.9s)`（exit=0；RED → GREEN 过程见「RED 清单」） |
| `pre-commit run --files <本批 3 个最后改动的文件>` | `eslint (frontend)…Passed` / `prettier (frontend)…Passed` / `gitleaks…Passed` / `docs convention check…Passed` |
| 根 `make check` | `ruff check .` → `All checks passed!`；`ruff format --check .` → `1456 files already formatted`；eslint `✖ 119 problems (0 errors, 119 warnings)`；`All matched files use Prettier code style!`；knip 只有 1 条配置提示；`i18n key 存活检测通过：950 个叶子全活。`；`OK 仓库治理约定全过（…）`（exit=0） |
| `python3 scripts/check_docs_convention.py` | `OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`（exit=0；追加本表这两行后复跑一次，仍 OK） |

## 未验证边界

- **未部署、未调用任何付费 / live API**（`RUN_LIVE` 未开）；E2E 全程走 `mock-video-api.ts`，不是后端实测。
- **断网行为只在单测里验证**（假时钟 + mock fetch）；真浏览器断网未实测。
- **详情页的批量配音标志仍读冻结的 task payload**（计划只要求课程分镜页）：批量在途时打开详情页，「上传替换」会一直禁用到刷新。
- **多进程未实测**（后端项，本 PR 未动）。

## 已知遗留

- mock 的帧级重生入口没有后端 D4 的「画面模式与同帧画面预览互斥 → 409 该镜正在生成预览图」守卫（既有缺口）。
- mock 的重排正例仍是 PR2 M1 之前的口径（移除后 `splice(to_index, 0, …)`），`to > cur` 且 `to < n` 时落点与后端差一位；也缺后端的 draft-only 409 与 `_structural_edit_blocked` 409。当前没有任何 e2e spec 走重排（`grep -rln reorder frontend/tests/e2e/*.spec.ts` 为空），今天既不会假绿也不会假红；未改（计划第 5 项只列负例）。
- mock 的批量登记没有逐帧推进 / 结束出口（用例要「批次结束后」的行为时用 `upsertStoryboard` 重写盘面并自行清 payload 标志）。
- `video-gen-frame-visual-isolation.spec.ts:243`（连续重生 10→13→15→20）在全量 e2e 的一轮里等「帧 13 画面已更新」超时（15s）：同一份代码单跑该 spec `2 passed (12.1s)`、下一轮全量 `73 passed`，本批改动不涉及该 spec 的路径（详情页帧重生 + mock 的排队终态）——按偶发记录，未改。

## AI 评审处置（PR #117 第 1 轮）

OpenCodeReview（run `48479412321-1`）报 6 条（3 medium + 3 low），无 high；PR 侧 CI 6 项全绿（`review` / `e2e-tests` / `frontend-unit-tests` / `lint-frontend` / `perf-budgets` / `quick-checks`）。本轮不推修复轮，处置：

| 严重度 | 发现 | 处置 |
|---|---|---|
| medium | `mock-video-api.ts:1191` 批量配音只写 `regenInflight`，不把帧置 running、不写 `regen_op_id` / `regen_mode` → `queueRegenOutcome` 排的终态不会被 GET storyboard 的消费循环落盘 | **不修**（测试替身的完整性，非产品行为；见「已知遗留」第 3 条——本轮评审之前已登记）。修它要动共享 harness 的十来个摘除点 + 改批量登记时的帧状态 + 补用例 + 全量 e2e 复跑，属计划 Task 3.4 四项之外，不算「成本低」；现有 4 条新用例只断言批量**在途**行为，不会假绿 |
| medium | `mock-video-api.ts:1194` `task.payload.audio_regen_running` 置 true 后没有清除路径（后端在 finally 里 pop） | **不修**，同上 |
| medium | `mock-video-api.ts:1241` `previewAllRunning` 只 add 不 delete（后端在 finally 里清） | **不修**，同上。评审指出的「注释与行为自相矛盾」成立，留到给 mock 加结束 helper 时一并改 |
| low | `hooks.ts` L210 另 6 个写操作 mutation（上传素材 / 删任务 / 加帧等）未跟进 `networkMode`；建议改 QueryClient `defaultOptions.mutations.networkMode` 统一兜底 | **不修**：计划 Task 3.2 逐个列出 14 个 hook，并写明「不改 `query-client-provider.tsx`」「不改任何非付费 mutation」；改全站默认值超出本批授权 |
| low | `hooks.ts` L210 同一段注释 + `networkMode` 逐字重复 14 次，建议收敛为单一来源 | **不修**：同上一条（收敛到 QueryClient 默认值是计划明确不做的备选） |
| low | `hooks.ts` L540 离线时 fetch 立即失败仍走 D9 重试 3 次 + 「未确认」跟踪，建议先判 `onlineManager.isOnline()` | **不修**：「请求根本没出设备、不存在已受理歧义」成立，但 D9 的重试 / 未确认跟踪是既有协议（本批只加 `networkMode`），识别离线属于新行为 |

处置评论：https://github.com/littlebear2020/SuperTrainerAgent/pull/117#issuecomment-7576341102 。`docs/findings-backlog.md` 的追加行数由计划 §6 固定为 8 条，本轮 6 条未塞进去（与 PR2 同口径）。

## 文档订正（附录 A）

- **A3**：`docs/plans/2026-12-08-video-gen-frame-op-identity-plan.md:320` 生效验证②——「自动重试 3 次后提示」后补「（依赖前端帧级 mutation 的 `networkMode: "always"`；修前默认 `online` 会静默暂停、恢复联网后突然补发）」。本 PR 落地后才成立。
- A1 / A2 / A5 / A6 在 PR1、A7 在 PR2、A4 在 PR4（三批全合入后写）。
