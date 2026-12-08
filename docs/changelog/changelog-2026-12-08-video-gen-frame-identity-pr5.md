# Video-gen 帧稳定身份 PR5：重生通道迁到轮次协议，旧机制删除

> **状态**：已执行（2026-12-08；执行计划 `docs/plans/2026-12-08-video-gen-frame-op-identity-plan.md` Task 5；分支 `video-gen-frame-identity-pr5` → main，PR #104，`gh pr merge --rebase` 于 2026-12-08T13:39:36Z 合入，合入 commit `0a659f07`（分支侧的提交哈希是合入前的）；评审三轮，逐轮处置见「评审处置」；未部署、未调用付费 API、未跑 live）。
> **TL;DR**：重生通道（详情页、课程分镜页）改按「帧 id + 本轮 op_id」结案，与 PR4 的预览通道同一套协议；判定入口统一为 `decideOpStep`。按时间戳判代、受理确认窗与闸门、折算窗口、旧后端探测、帧漂移快照全部删除。另含 PR4 评审第 3 轮的 3 条 mock 修复。
> **关键决策**：重生页本地超时只提示、不删跟踪项（终态到达仍提示一次）；课程分镜页超时静默、不加新文案；「画面是否本轮更新」看帧上的 `regen_mode` + `visual_committed`，不再由前端记账。
> **影响面**：`api.ts` / `hooks.ts` / `regenTrack.ts` / `previewAll.ts`，删除 `roundSettle.ts`；`video-gen-detail.tsx`、`remotion-course-storyboard.tsx` 与三个透传组件；E2E mock 的重生路由重写；删 1 个模块 + 4 个旧测试文件，迁移 / 精简 12 个既有单测文件。后端未动。

## 做法

**`api.ts`**：`regenerateFrame(taskId, vars)` 带 `X-Frame-Id` 与 `Idempotency-Key`，返回 `FrameOpAccepted`；`RegenAccepted` 删除。

**`hooks.ts`**：新增 `useRegenVars(taskId)`——点击时生成 variables（帧 index + 帧 id + 新 op id + 模式），帧缺 id → 提示「分镜正在更新，请稍后再试」并重新拉取、不发请求；三个点击点共用。`useRegenerateFrame` 的 variables 改为 `RegenVars`；非 4xx 失败用同一个 key 重试 3 次（1s / 2s / 4s），用尽才走 `onUnconfirmed`（文案「网络异常，未能确认是否已提交」）；`onMutate` 点击即跟踪、`onAccepted(vars, accepted)` 改盯服务端给的那一轮（`already_running` 提示「第 N 帧正在重新生成，等待完成」）；没接 `onUnconfirmed` 的调用方维持旧行为。

**三个透传组件**（`video-gen-frame-ops-panel.tsx`、`remotion-course-frame-ops.tsx`、`remotion-course-asset-area.tsx`）：四个回调收 mutation variables，原样交给 hook。素材区自己的 `clickWindow`（以 `regen_state_at` 为锚的点击窗口）删除，改由页面的点击即跟踪覆盖。

**`video-gen-detail.tsx`（重生页）**：`regenOpsRef: Map<string, TrackedOp & { frameIndex }>` 取代 `regenStartedAtRef` / `regenGateRef` / `regenClickBaselineRef` / `regenClickCommittedRef` / `regenCommittedStartRef` / `regenFrameSnapRef` / `regenConfirmTimersRef` / `nudgeRegenConfirmRead`，以及确认窗回调、闸门补读、「首见 running」effect。结案 effect 先接回（D11，批量配音期间不接回），再对每个跟踪项跑 `decideOpStep`；文案与缩略图按帧上的 `regen_mode` + `visual_committed`（D12）：`audio_only` → 「帧 N 配音已更新」；视觉模式且已提交 → 「帧 N 画面已更新」并 `bumpThumbVersion`；缺 `regen_mode` → 「帧 N 重新生成完成」、不刷新缩略图；error 且画面已提交 → 错误提示并刷新。超时提示「帧 N 等待超时，可重试」并释放转圈，条目保留（`awaiting = false`）继续跟到终态。顺手补了 draft 态重排缺的 `frameId`（PR3 偏差 ⑤）。

**`remotion-course-storyboard.tsx`（课程分镜页）**：同一套协议。点击即跟踪（`regenTracking` 对象 prop 经帧卡、素材区原样展开）；判定改用 `decideOpStep` / `frameOpView`，模式取帧上的 `regen_mode`（取代 `tracked.mode` / `committedAtStart`）；删除 `isRegenRoundFresh` 分支；轮询条件加 `regenPending.size > 0`，新增 5s 本地时钟（否则 5 分钟超时只在数据变化时才判定）。

**删除旧机制**：`roundSettle.ts`；`regenTrack.ts` 的 `AcceptGate` / `ACCEPT_CONFIRM_*` / `confirmDeadlineVerdict` / `shouldNudgeConfirmRead` / `isAcceptedAfterBaseline` / `isTerminalOfRound` / `isRegenResolved` / `isRegenRoundFresh` / `REGEN_SERVER_FOLD_MS` / `parseServerIso`；`previewAll.ts` 的 `isPreviewResolved` / `hasFrameDrifted` / `snapshotFrame` / `frameIdentity` / `FrameSnapshot` / `FrameIdentityInput` / `isLegacyBackendPreviewUpdate` / `frameVisualFingerprint`。

**E2E mock**：重生路由与后端 `regenerate_frame` 路由同序（状态门 → `Idempotency-Key` 校验 → storyboard → 按 `X-Frame-Id` 定位 → 入口规则 → 在途登记 `replayed` / `already_running` → 开轮写 running + op / round / mode）。排队终态改按帧 id 记账，只落在正在 running 的那一帧上；`staleDoneFirst` 回放的是本轮开轮之前的画面（带上一轮的 op / round）。

## PR4 评审跟进

PR #103（帧身份计划 PR4）的 AI 评审第 3 轮（上限轮）无 `high`、3 条 `medium`，按规则合入，修复放在本 PR 的第一笔 commit：

| commit | 内容 |
|---|---|
| `test(video-gen): E2E mock 的预览排队终态只在本轮受理后消费，dismiss 按定位到的帧回写（PR4 评审跟进）` | GET storyboard 消费排队终态前先看在途登记；受理处不再清排队终态；dismiss 路由按定位到的帧对象回写 |

同一轮的 low 按规则登记 `docs/findings-backlog.md`（收尾批次统一登记）；其中「`queuePreviewOutcome` 手拼键」在重写 mock 时顺手收进了 `opKey` / `frameOpKey`——受理登记、删帧清理、排队终态现在共用这两个函数。

## 与计划的偏差

① **`regenOpsRef` 的值类型**：计划写 `TrackedOp & { timedOut?: boolean }`。`timedOut` 用不到——`TrackedOp.awaiting` 置 `false` 就是「超时过、不再计时」；另加 `frameIndex`，数据未加载时超时提示要用它当镜号。

② **`useRegenVars` 放进 hooks.ts**：计划只写了透传组件的 props 类型随之改。点击时生成 op id 需要 `QueryClient` 与任务 id（帧缺 id 要重新拉取），所以收成 hook。`FRAME_UPDATING_TEXT` 因此有两处定义（这里与 PR4 的 `video-gen-storyboard.tsx`），文案一致。

③ **课程分镜页的三处取舍**（计划只写了「改用 decideOpStep、用 regen_mode 替代 tracked.mode、toast 文案不变」）：超时静默——只释放转圈、条目保留并停止计时，不加新 toast（该页原本没有超时文案）；在途态沿用「服务端报 running 即禁用按钮」的旧口径，页面跟踪补「点击后、回读到 running 之前」；没有 `regen_mode` 的轮次 done 不再提示，`regen_failed_stage === "visual"` 仍提示失败。

④ **多删了一个旧测试文件**：`tests/unit/core/video-gen/frame-mutation-error-routing.dom.test.tsx` 的重生场景（PR4 留下的 3 条）随机制失效，并入 `regen-op-protocol.dom.test.tsx`。

⑤ **`roundSettle.ts` 的删除提前**：它自己的验收测试断言「详情页 import `decideRoundStep`」，Step 1 改写后必然红；该文件注释也写明 PR5 迁完后随之删除。「判定写在哪」的验收迁进 `frameOps.test.ts`，并从分镜页扩到三个页面。

⑥ **12 个既有单测文件随实现迁移**（计划的 Files 只列了契约测试）：

| 文件 | 改动 |
|---|---|
| `video-gen-frame-ops-panel-contract.dom.test.tsx` | variables 形状迁移；整文件假 `setTimeout` |
| `remotion-course-storyboard.dom.test.tsx` | 重生节按 op 重写；重生走真实 `useRegenerateFrame`（真 `QueryClientProvider` + 只桩网络层） |
| 7 个整模块 mock hooks 的文件 | 各补一个 `useRegenVars` 桩（缺它整体炸） |
| `regenTrack.test.ts` / `previewAll.test.ts` | 删掉已删 helper 的用例 |
| `frameOps.test.ts` | 「判定写在哪」的验收从 `roundSettle.test.ts` 迁入 |

⑦ **E2E 的 frame-regen spec 比旧版多 3 条**：「部署前遗留的 running（没有 op_id）不接回、不提示」「没有 `regen_mode` 的轮次只提示『重新生成完成』」「POST 响应丢失 → 同 key 重发命中 replayed」；原「首见 running 且 committed 起始为 true」按 D12 改写为「他处 audio_only 轮次 → 配音已更新」；`already_running` 改用「另一个标签页真的发过 POST」来模拟——mock 与真实后端同序，帧 running 但没有在途登记时会开新轮，不再按 `regen_state` 判 already_running。

## RED 清单（实现前，旧代码）

| 范围 | 旧代码上的结果 |
|---|---|
| `regen-op-protocol.dom.test.tsx`（重生页 + hook） | `Tests 24 failed \| 5 passed (29)`（当时 29 条，后补 2 条迁移用例） |
| `remotion-course-storyboard.dom.test.tsx` 重生节（把页面文件换回 HEAD，其余 src 用新代码） | `Tests 9 failed \| 36 passed (45)`：轮询条件、点击即跟踪、5xx 同 key 重试、重试用尽、遗留 running 不接回、被更新的一轮取代、缺 regen_mode 不冒、状态被清空、超 5 分钟释放 |

课程分镜页有两条用例在旧页面上起初并不红（旧代码空转也能过）：把夹具改成 `visual_committed` 由 false 翻到 true、并在超时前断言「仍在跟踪」之后才红，RED 从 7 条增至 9 条。

证据：`/tmp/pr4-5/`（会话内临时目录，不入库）。

## 变异记录（临时改坏 → 跑红 → 按变异前的字节还原；未进提交）

驱动同 PR4（`/tmp/pr4/mutate2.py`，spec = `/tmp/pr4-5/mut-pr5.json`）；每次变异后源码按字节还原，跑完 `git status` 干净。

| # | 变异 | 结果 |
|---|---|---|
| M1a | 详情页 D12 文案分支去掉 `regen_mode` 条件（`audio_only` 不再单独提示「配音已更新」） | KILLED，2 条：「audio_only → 配音已更新，不刷新缩略图」「S14 批量配音进行中点某帧重生：轮到并结束后文案『配音已更新』」 |
| M1b | 详情页 `visualUpdated` 去掉 `mode !== "audio_only"`（配音轮次残留的 committed 也算画面已更新） | KILLED，1 条：「配音轮次失败 → 错误提示，不刷新缩略图」 |
| M1c | 详情页 `visualUpdated` 不要求帧上有 `regen_mode`（缺 mode 也冒「画面已更新」并刷新缩略图） | KILLED，1 条：「缺 regen_mode → 『重新生成完成』，不刷新缩略图」 |
| M2 | 详情页接回时不跳过没有 op_id 的 running（绕过 `adoptableRunning`，去掉接回处的类型收窄） | KILLED，1 条：「没有 op_id 的 running → 不接回、不提示」。`adoptableRunning` 自身的判定由 `frameOps.test.ts` 守着，所以变异落在页面的接回块上 |
| M3 | `useRegenerateFrame` 去掉自动重试（非 4xx 失败一次就放弃） | KILLED，8 条：hook 级 3 条（重试次数 / 间隔 / 同 key、用尽才 `onUnconfirmed`、未接 `onUnconfirmed` 的旧行为）+ 页面级 5 条（重生页 S3 / S4、真实面板接线、课程分镜页 2 条） |
| M4 | `useRegenVars` 在帧缺 id 时也返回 variables（照常发请求） | KILLED，2 条：契约测试与协议测试的「帧缺 id → 不发请求，提示『分镜正在更新，请稍后再试』」 |
| M6a | 课程分镜页：没有 `regen_mode` 的轮次也按画面轮次提示 | KILLED，1 条：「帧上没有 regen_mode：done 不冒『画面已更新』」 |
| M6b | 课程分镜页：`audio_only` 轮次也按画面轮次提示 | KILLED，3 条：`already_running` 的 audio_only 轮次、`visual_committed` 跨轮残留为 true 的 audio_only 轮次、批量配音排队的那一帧 |

## 验收记录

本批不改后端，backend 套件未受影响（收尾批次在最新 main 上跑终态门禁）。

**第 1 次推送前**

| 命令 | 实际输出关键行 |
|---|---|
| `cd frontend && E2E_PORT=3257 pnpm exec playwright test tests/e2e/video-gen-frame-identity.spec.ts tests/e2e/video-gen-frame-regen.spec.ts tests/e2e/video-gen-frame-visual-isolation.spec.ts`（Task 5 Step 5） | `Running 30 tests using 5 workers` → `30 passed (1.0m)`，`E2E_EXIT=0` |
| `cd frontend && pnpm exec vitest run tests/unit/core/video-gen/frameOps.test.ts tests/unit/components/workspace/video-gen/regen-op-protocol.dom.test.tsx tests/unit/components/workspace/video-gen/remotion-course-storyboard.dom.test.tsx tests/unit/components/workspace/video-gen/video-gen-frame-ops-panel-contract.dom.test.tsx` | `✓ tests/unit/core/video-gen/frameOps.test.ts (37 tests)`、`✓ …/video-gen-frame-ops-panel-contract.dom.test.tsx (18 tests)`、`✓ …/remotion-course-storyboard.dom.test.tsx (45 tests)`、`✓ …/regen-op-protocol.dom.test.tsx (31 tests)` → `Test Files  4 passed (4)`、`Tests  131 passed (131)` |
| `cd frontend && pnpm check` | `✖ 120 problems (0 errors, 120 warnings)` → `All matched files use Prettier code style!`，`CHECK_EXIT=0`（warning 数与改动前相同）。第一遍是 `✖ 124 problems (0 errors, 124 warnings)`：多出的 4 条是本批测试文件引入的（`regen-op-protocol` 一个没用到的类型导入、课程页测试 3 处 `importOriginal<typeof import("…")>`），改成仓库既有的 `import type * as X` 写法后清掉 |
| `cd frontend && pnpm test` | `Test Files  332 passed (332)`、`Tests  2739 passed (2739)`，`TEST_EXIT=0` |
| `make check`（仓库根） | `All checks passed!` → `✖ 120 problems (0 errors, 120 warnings)` → `All matched files use Prettier code style!` → knip 只有存量的 `Configuration hints (1) .css knip.json` → `i18n key 存活检测通过：829 个叶子全活。` → `OK 仓库治理约定全过（…）`，`MAKE_CHECK_EXIT=0`。中间一遍 `MAKE_CHECK_EXIT=2`（清 warning 时类型导入的位置触发了 4 个 `import/order` 错误），调整导入顺序后恢复 |
| `cd frontend && E2E_PORT=3257 pnpm test:e2e` | `Running 259 tests using 5 workers` → `3 skipped`、`256 passed (5.2m)`，`E2E_EXIT=0`（一遍过；比 PR4 多 3 条，就是 ⑦ 新增的 3 条） |
| `python3 scripts/check_docs_convention.py` | `OK 仓库治理约定全过（…）` |

全量 E2E 跑在 `8622e999` 加当时未提交的文档改动上；之后只改过 `tests/unit/` 下两个测试文件和 `frontend/docs/FRONTEND_MODULE_NOTES.md`，都不是 E2E 或构建的输入，所以没有重跑。用例数的变化：PR4 合入后是 335 个文件 / 2806 条，本批删 4 个旧测试文件、新增 1 个，并删掉已删 helper 的用例。

**行为级断言**（本批是行为变更批）：`regen-op-protocol.dom.test.tsx` 的 31 条直接驱动真实 `useRegenerateFrame` 与详情页，断言请求头、重试次数与间隔、toast 的次数与文案、转圈状态；`remotion-course-storyboard.dom.test.tsx` 重生节 19 条驱动课程分镜页（重生走真实 hook，只桩网络层）；E2E `video-gen-frame-regen.spec.ts` 在真实浏览器里走完整链路（响应丢失后同 key 重发命中 `replayed`、另一个标签页的 `already_running`、双击只开一轮）。

**评审第 1 轮修复后（第 2 次推送前）**

| 命令 | 实际输出关键行 |
|---|---|
| `cd frontend && pnpm exec vitest run tests/unit/core/video-gen/frameOps.test.ts tests/unit/components/workspace/video-gen/regen-op-protocol.dom.test.tsx tests/unit/components/workspace/video-gen/remotion-course-storyboard.dom.test.tsx tests/unit/components/workspace/video-gen/video-gen-frame-ops-panel-contract.dom.test.tsx` | `✓ …/frameOps.test.ts (37 tests)`、`✓ …/video-gen-frame-ops-panel-contract.dom.test.tsx (18 tests)`、`✓ …/remotion-course-storyboard.dom.test.tsx (46 tests)`、`✓ …/regen-op-protocol.dom.test.tsx (32 tests)` → `Test Files  4 passed (4)`、`Tests  133 passed (133)`（比第 1 次推送多 2 条：两页各一条「批量配音排队帧超时后仍轮询」） |
| `cd frontend && pnpm check` | `✖ 120 problems (0 errors, 120 warnings)` → `All matched files use Prettier code style!`，`CHECK_EXIT=0` |
| `cd frontend && pnpm test` | `Test Files  332 passed (332)`、`Tests  2741 passed (2741)`，`TEST_EXIT=0` |
| `make check`（仓库根） | `All checks passed!` → `✖ 120 problems (0 errors, 120 warnings)` → `All matched files use Prettier code style!` → knip 只有存量的 `Configuration hints (1) .css knip.json` → `i18n key 存活检测通过：829 个叶子全活。` → `OK 仓库治理约定全过（…）`，`MAKE_CHECK_EXIT=0` |
| `cd frontend && E2E_PORT=3257 pnpm exec playwright test tests/e2e/video-gen-frame-identity.spec.ts tests/e2e/video-gen-frame-regen.spec.ts tests/e2e/video-gen-frame-visual-isolation.spec.ts`（mock 修完后先单跑） | `Running 31 tests using 5 workers` → `31 passed (39.3s)`，`E2E_EXIT=0`（多 1 条 mock 自证） |
| `cd frontend && E2E_PORT=3257 pnpm test:e2e` | `Running 260 tests using 5 workers` → `3 skipped`、`257 passed (2.7m)`，`E2E_EXIT=0`（一遍过） |
| `python3 scripts/check_docs_convention.py` | `OK 仓库治理约定全过（…）` |

第 2 次推送的第一次尝试被 pre-push 钩子拦下：钩子里的全量单测 `Test Files  10 failed | 319 passed (329)`、`Tests  16 failed | 2705 passed (2721)`，耗时 1607 s（平时约 35 s）。16 条全是超时，全在与本批无关的文件上（threads / console / input-box / settings 等）；当时机器 1 分钟负载 27（别的会话在跑，本机 10 核）。没有绕过钩子：等负载回落后（7.5）限并发重推，`frontend tests + typecheck (pre-push)` 通过。

**评审第 2 轮修复后（第 3 次推送前）**

| 命令 | 实际输出关键行 |
|---|---|
| `cd frontend && pnpm exec vitest run tests/unit/core/video-gen/frameOps.test.ts tests/unit/components/workspace/video-gen/regen-op-protocol.dom.test.tsx tests/unit/components/workspace/video-gen/remotion-course-storyboard.dom.test.tsx tests/unit/components/workspace/video-gen/video-gen-frame-ops-panel-contract.dom.test.tsx` | `Test Files  4 passed (4)`、`Tests  133 passed (133)` |
| `cd frontend && pnpm check` | `✖ 120 problems (0 errors, 120 warnings)` → `All matched files use Prettier code style!`，`CHECK_EXIT=0` |
| `cd frontend && pnpm test` | `Test Files  332 passed (332)`、`Tests  2741 passed (2741)`，`TEST_EXIT=0`（这一轮只动了 E2E spec、mock 与一行注释，单测集不变） |
| `make check`（仓库根） | `All checks passed!` → `✖ 120 problems (0 errors, 120 warnings)` → `All matched files use Prettier code style!` → knip 只有存量的 `Configuration hints (1) .css knip.json` → `i18n key 存活检测通过：829 个叶子全活。` → `OK 仓库治理约定全过（…）`，`MAKE_CHECK_EXIT=0`（三遍相同） |
| `cd frontend && E2E_PORT=3257 pnpm exec playwright test tests/e2e/video-gen-frame-identity.spec.ts tests/e2e/video-gen-frame-regen.spec.ts tests/e2e/video-gen-frame-visual-isolation.spec.ts` | `Running 31 tests using 5 workers` → `31 passed`（三遍：39.3s / 49.6s / 59.6s） |
| `… video-gen-frame-identity.spec.ts --workers=1 --repeat-each=2`（夹具修复前） | `2 failed`、`4 passed (25.4s)`：「服务端已受理但响应丢失…命中 replayed」两次重复都断言 `round` 期望 1、实得 2 |
| 同上（夹具修复后） | `6 passed (31.9s)` |
| 全量 E2E 第 1 遍（5 worker） | `1 failed`、`3 skipped`、`256 passed (4.1m)`。失败项是新加的 mock 自证用例：`page.evaluate: Test timeout of 30000ms exceeded`——用例先 `page.goto("/")` 加载落地页，高负载下把 30 秒总预算耗光；改成由路由直接回一页空文档、预算放宽到 90 秒 |
| 全量 E2E 第 2 遍（5 worker） | `2 failed`、`3 skipped`、`255 passed (3.9m)`：`agent-new-chat-guide.spec.ts:464`（视频数量）、`:985`（视口），与本批无关 |
| 全量 E2E 第 3 遍（`--workers=3`） | `1 failed`、`3 skipped`、`256 passed (3.6m)`：`chat-thread-recovery.spec.ts:961`（滚动锚定），与本批无关 |
| 全量 E2E 第 4 遍（`--workers=1`） | `2 failed`、`3 skipped`、`255 passed (8.5m)`：`agent-new-chat-guide.spec.ts:464`（同上）；`video-gen-frame-identity.spec.ts:166`——这条是本批 PR4 遗留的 spec 问题，见下 |
| 全量 E2E 第 5 遍（5 worker） | `2 failed`、`3 skipped`、`255 passed (4.3m)`：`chat-thread-recovery.spec.ts:961`、`:804`（滚动锚定），与本批无关 |
| 全量 E2E 第 6 遍（`--workers=1`） | `1 failed`、`3 skipped`、`256 passed (7.7m)`：`agent-showcase-style-workflow.spec.ts:262`（落地页展示区版式基线），与本批无关 |
| 今天红过的无关用例单独重跑（`--workers=1 --repeat-each=3`，42 条） | `1 failed`、`41 passed (1.1m)`：失败的仍是 `agent-showcase-style-workflow.spec.ts:262`（3 次里 1 次）——与本批无关，在本机上是偶发的 |
| 全量 E2E 第 7 遍（`--workers=1 --retries=2`，CI 同款配置） | `Running 260 tests using 1 worker` → `3 skipped`、`257 passed (8.9m)`，`E2E_EXIT=0`；输出里没有一条 `retry #` / `flaky`——257 条都是首次通过，重试没有用上 |
| `python3 scripts/check_docs_convention.py` | `OK 仓库治理约定全过（…）` |

**第 4 遍里 `video-gen-frame-identity.spec.ts:166` 的失败不是偶发，是 PR4 留下的 spec 问题，已修。** 该 spec 的夹具 `STORYBOARD` 是模块级常量，并且与 mock 共用同一引用：「预览第 3 镜在途时删掉第 1 镜」那条用例经 mock 的 DELETE 处理器把 `STORYBOARD.frames` 原地改写成两帧（被保留的第 3 镜带着第 1 轮的 `preview_round`），同一个 worker 进程里后跑的「响应丢失 → replayed」再取 `frame(1)` 就拿到一个开过一轮的帧，于是 `round` 期望 1、实得 2。单 worker 必现、多 worker 看调度；CI 配了 `retries: 2`，失败后换 worker 重试会过——所以 CI 一直是绿的（CI 日志这次没取到，这一点是按配置推断的）。修法：`test.beforeEach` 重建夹具。另外两个帧 spec 用的是工厂函数，没有这个问题；`video-gen-storyboard-edit.spec.ts` 疑似同款，登记 backlog。

其余几遍的失败都落在本批没碰过的 spec 上（聊天滚动锚定、落地页展示区版式、新聊天引导的视口与视频数量），每遍是不同的一条、单独重跑大多通过；当时机器 1 分钟负载在 7–24 之间（桌面渲染与别的会话），本批相关的 spec 在夹具修完之后的每一遍里都是通过的。

**第 3 次推送的 CI（PR #104，head `6328b58c`）**：六项全过——`e2e-tests` 11m49s / `frontend-unit-tests` 1m56s / `lint-frontend` 1m18s / `perf-budgets` 1m6s / `review` 3m2s / `quick-checks` 24s。推送前本机的 pre-push 钩子（前端全量单测 + typecheck）通过。

**合入后的终态门禁**（帧身份计划 Task 6 Step 1，跑在 `origin/main` = `0a659f07` 上，串行）

| 命令 | 实际输出关键行 |
|---|---|
| `cd backend && make test` | `11241 passed, 108 skipped, 568 warnings in 147.20s (0:02:27)` |
| `cd frontend && pnpm check` | `✖ 120 problems (0 errors, 120 warnings)`（与基线相同）、`All matched files use Prettier code style!` |
| `cd frontend && pnpm test` | `Test Files  332 passed (332)` / `Tests  2741 passed (2741)` |
| `make check`（仓库根） | `All checks passed!` |
| `python3 scripts/check_docs_convention.py` | `OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）` |

## 可感知变更

- ① 点「重新生成」遇到网络或 5xx 失败：自动重试 3 次（约 7 秒），全部失败才提示「网络异常，未能确认是否已提交」；两个页面都不再有「正在确认是否已受理 / 请求未送达」的确认窗。
- ② 别处已在重生同一帧时点击：提示「第 N 帧正在重新生成，等待完成」，那一轮结束后按实际内容提示（见 ③）。
- ③ 结束提示按那一轮实际更新了什么：只重生配音 → 「帧 N 配音已更新」，缩略图不刷新；画面模式且画面已提交 → 「帧 N 画面已更新」并刷新缩略图；帧上没有 `regen_mode`（部署前开的轮）→ 「帧 N 重新生成完成」，不刷新缩略图。
- ④ 重生在途时删除前面的帧：结果与提示仍落在原帧（按帧 id），镜号是帧的新位置。
- ⑤ 点击后按钮立即禁用（课程分镜页原先要等回读到 running 才禁用），直到本轮终态或超时。
- ⑤b 批量配音进行中排在队列里的那一帧，本地 5 分钟超时、转圈释放后仍继续轮询，轮到并结束时照常提示（PR #104 评审第 1 轮修复；修前：逐帧 running 之间的空档会让轮询停掉，之后的终态不再提示）。
- ⑥ 部署前就已开跑、帧上没有 op_id 的重生：详情页与课程分镜页都不再接回——按钮照旧禁用到服务端报结束，但不再弹结果提示。

## 未验证边界

- **未部署、未调用付费 API、未跑 live**。组件测试与 E2E 全部 mock 后端。
- **依赖 PR2 的后端**（帧上的 `regen_op_id` / `regen_round` / `regen_mode`、202 的 `op_id` / `round` / `mode`）。部署时后端须先行；只回退前端可以，新前端在线时不能回退后端。
- **批量配音 join（S14）没有 E2E**：mock 只在帧 running 时登记在途，没有「批量配音已登记、帧尚未开轮（round 为 null）」的形态；该路径由 `regen-op-protocol.dom.test.tsx` 与后端测试覆盖。
- **E2E 的 `already_running` 用页面内 `fetch` 模拟「另一个标签页真的发过 POST」**，不是两个真实标签页。
- **E2E mock 没有 `regenerate_prompt` 处理器**（PR4 changelog 的遗留评估项）：没有 spec 依赖，本批不补。
- **「释放之后继续跟到终态」还有两个没收口的窄边界**（PR #104 评审第 1 轮 medium，登记 backlog）：重试用尽释放后只回读一次，若那一刻请求仍在服务端处理中就接不回；批量配音之外「帧一直没写 running」的超时，释放后轮询会停、条目残留。两条都只丢提示，不改数据；那一轮服务端照常跑完，画面在下次回读时更新。
- **`video-gen-frame-visual-isolation.spec.ts:243` 的用例侧偶发**（backlog 2026-12-07 已登记）仍在：计划 Task 5 Step 5 写明这条 spec 不改，本批未动。

## 评审处置

PR #104（分支 `video-gen-frame-identity-pr5`）。

### 第 1 轮（head `d9eec9b4`）

CI 六项全绿（`e2e-tests` 10m15s / `frontend-unit-tests` 2m52s / `lint-frontend` 1m55s / `perf-budgets` 1m9s / `review` 2m47s / `quick-checks` 18s），PR 状态 CLEAN。`OpenCodeReview` 报 12 条：没有 `high`，5 条 `medium`、7 条 `low`。按合入条件（无 `high` + CI 绿）此刻可以合；5 条 `medium` 里 3 条改起来便宜、随本 PR 引入（2 条在 mock、1 条是计划 D10「超时后继续跟到终态」没有落实到的场景），一次修完再推一轮；另 2 条以证据回复或登记 backlog。

| # | 级别 | 位置 | 发现 | 处置 |
|---|---|---|---|---|
| 1 | medium | `remotion-course-storyboard.tsx` `onRegenUnconfirmed` | 重试用尽释放后只回读一次；若回读早于服务端写 running，D11 接不回、轮询随即停，这一轮既无转圈也无终态提示 | 登记 backlog：评审的前提只对了一半——后端在返回 202 **之前**同步写 running（`routers/video_gen.py` `regenerate_frame`：`_set_regen_state(… "running" …)` 之后才 `create_task` 与返回），不是「派发是异步的」；响应丢失的场景里 running 已在盘上，那一次回读就按 D11 接回（S4 钉住）。剩下的窗口是「请求仍在服务端处理中、客户端已判 4 次失败」。要收口得给「重试用尽后的保留」加时间上界并让轮询谓词读跟踪表，牵动 `TrackedOp` 语义与三个页面，不在本 PR 的范围 |
| 2 | medium | `remotion-course-storyboard.tsx` `timeout` 分支 | 超时后条目保留，但轮询谓词可能为 false（超时最常见的情形是帧上一直没有 running），之后的终态永远观察不到、条目残留 | **已修**（只修有现实路径的那一种）：超时而帧上没有 running，现实里是 S14——排在批量配音队列里，逐帧 running 之间有空档，空档里一次回读就停轮询。两页的轮询谓词加「批量配音进行中且仍有跟踪项」。批量配音之外的「帧一直没写 running」与 #1 同一条 backlog |
| 3 | medium | `mock-video-api.ts` 重生路由 | 旧的「帧 running → already_running」判定被移除，夹具播种的 running 帧被开新轮，称与真实后端不符 | **不改，补注释**：mock 与后端同序——`regenerate_frame` 没有在途条目时直接占位登记、过期重置后开新轮，不按 `regen_state` 判 already_running（在途登记只在内存里，网关重启后遗留的 running 也走这条路径）。这个口径原来只写在 changelog 与 commit message 里，现在写进 mock |
| 4 | medium | `mock-video-api.ts` `regenQueue` | 受理被拒（409 / 422 / 404）时 POST 之前排队的终态永久残留，落到同帧下一轮 running 的帧上 | **已修**：排队终态绑定轮次。POST 之前排队的条目未绑定；受理被拒（非 202）时作废未绑定的条目；重放已结束的轮次时作废；开轮时认领未绑定的、作废绑在别的轮次上的；开轮之后才排队的按第一次被消费时的轮次绑定 |
| 5 | medium | `mock-video-api.ts` `previewQueue` | 「上一轮没消费完就结束」的条目（或 POST 被拒）留到下一次点预览，首个 GET 落到新一轮上 | **已修**：与 #4 同一机制，预览 handler 同款 |
| 6 | low | `remotion-course-storyboard.tsx` 结案 effect 的 `default` | `return _exhaustive` 从整个 effect 返回，将来漏接 action 时静默跳过后续跟踪项 | 登记 backlog |
| 7 | low | `hooks.ts` 两个单帧 hook 的 `retry` / `retryDelay` | 逐字重复；`[2]` 是魔法下标 | 登记 backlog（与 PR #103 第 3 轮的 `retryDelay` 兜底合并；共享配置要放进 `frameOps.ts`，不在本 PR 允许路径） |
| 8 | low | `hooks.ts` 重试用尽的提示 | 5xx 也说「网络异常」 | **不改**：计划 D9 定的文案（PR #103 第 3 轮同一发现，处置不变） |
| 9 | low | `mock-video-api.ts` dismiss 后同 key 重发 | dismiss 不清帧上的 `regen_op_id`，同 key 重发命中 replayed；建议核实后端 | **不改，与后端一致**：`dismiss_frame_regen` 只摘 `regen_state` / `regen_error` / `regen_failed_stage` / `regen_state_at` / `visual_committed`，不动 `regen_op_id` / `regen_round`；没有在途条目而帧上 op 等于 key 时后端同样回 `replayed` |
| 10 | low | `mock-video-api.ts` 重生响应 | 响应形状在三处手写；drop 分支单独记账 | **已修**（顺手）：抽 `MockRegenAccepted`，202 的记录只在一处 push |
| 11 | low | 两页结案 effect 的 `resolved` 文案 | 详情页与课程页基本是复制粘贴 | 登记 backlog：抽成纯函数要动 `frameOps.ts`，不在本 PR 允许路径 |
| 12 | low | `mock-video-api.ts` 两个 handler | key 正则、别名判定、op id 生成各写一份 | 登记 backlog（排队终态的认领 / 作废已抽成两个 handler 共用的 helper，其余三处仍各写一份） |

### 第 1 轮修复的证据

| 改动 | 证据 |
|---|---|
| 两页轮询谓词（#2） | 两条新 dom 用例先在未修的页面上跑红：详情页 `AssertionError: expected 105 to be greater than 105`（超时释放后 storyboard 的 GET 次数不再增加）；课程页 `AssertionError: expected false to be true`（轮询谓词返回 false）。修复后两条通过 |
| mock 排队终态绑定轮次（#4 / #5） | 新 E2E「mock 自证」先在旧 mock 上跑红：被拒前排队的 `done` 在第 2 次 GET 就落到了之后那一轮（`regen_state` 期望 `running`、实际 `done`）。第一版修复后仍红——作废逻辑在帧定位之前只认 `X-Frame-Id`，而自证用例的被拒请求是「不带头 + key 不合法」的老客户端口径；改成「没带头就按路径下标在盘面上找」之后通过，三个帧 spec 回归 `31 passed` |

### 第 2 轮（head `e4b0f06b`）

CI 六项全绿（`e2e-tests` 12m20s / `frontend-unit-tests` 2m57s / `lint-frontend` 2m3s / `perf-budgets` 50s / `review` 3m17s / `quick-checks` 27s），PR 状态 CLEAN。`OpenCodeReview` 报 14 条：没有 `high`，2 条 `medium`、12 条 `low`。按合入条件此刻可以合；一条 `medium` 在 mock 里、是本 PR 的 mock 重写带进来的，修起来便宜，随第 3 轮（上限轮）推送修掉；另一条是第 1 轮 #1 在详情页上的复现，登记 backlog。

| # | 级别 | 位置 | 发现 | 处置 |
|---|---|---|---|---|
| 1 | medium | `mock-video-api.ts` `upsertStoryboard` | 整盘替换时不清理该任务的两张在途表：旧帧 id 的登记残留为孤儿，之后同帧 id 的 POST 被判成 already_running / replayed，永远不写 running | **已修**：在途登记跟着盘面走——替换后盘上已找不到、或已不是那一轮 running 的帧，它的在途登记与排队终态一并作废；仍是那一轮 running 的帧（在途期间删了别的帧，`video-gen-frame-identity.spec.ts` 的删帧用例）原样保留 |
| 2 | medium | `video-gen-detail.tsx` `onRegenUnconfirmed` | 重试用尽后立即删条目，只剩一次回读兜底；批量配音期间 D11 接回整块被跳过，那一轮的终态观察不到 | 登记 backlog：与第 1 轮 #1 同一条（这一轮换到详情页，并补了「批量配音期间接回被跳过」这个角度）。修法要跨三个页面给「释放后的保留」加时间上界，不属于低成本修复 |
| 3 | low | `hooks.ts` `onUnconfirmed` 提示 | 5xx 也说「网络异常」 | **不改**（D9，同第 1 轮 #8） |
| 4 | low | `mock-video-api.ts` 两个 handler 的 `reject` | 逐字重复，key 正则也各写一份 | 登记 backlog（与第 1 轮 #12 合并）；参数名 `body` 遮蔽外层的请求体 → **已改** `responseBody` |
| 5 | low | `MockRegenAccepted` | `status` 是宽泛的 `string`，用例拿不到字面量提示 | **已修**（顺手）：收窄为 `started` / `already_running` / `replayed` |
| 6 | low | `video-gen-detail.tsx` 乐观清空 | 按 `vars.frameIndex` 清缓存帧，重排 / 删帧后可能清到另一帧 | **不改**：与 PR #103 第 2 轮 #6 同一处——清空只作用在页面自己的缓存上、只为显示，判定只比 op id、不读这里。分镜页原有注释，详情页这一轮补上同口径的注释 |
| 7 | low | 两页超时后保留的条目 | 批量标志先翻回 false 时轮询停、条目残留 | 登记 backlog（并入 #2 那条：释放后的保留需要收口规则；残留条目不会误弹，只有帧上出现本轮的 op 才结案） |
| 8 | low | 两页 D11 接回块 | 几乎逐行相同 | 登记 backlog：抽 helper 要动 `frameOps.ts`，不在本 PR 允许路径 |
| 9 | low | `video-gen-detail.tsx` 结案 effect 依赖 | `regenPending` 已不在 effect 体内读取，留着多跑一遍判定 | 登记 backlog |
| 10 | low | `hooks.ts` `retryDelay` 兜底 | 走不到（`retry` 已限制 failureCount） | 登记 backlog（并入重试配置那条） |
| 11 | low | `hooks.ts` `isSyncReject` | 408 / 429 被当成不可重试 | **不改**（D9，同第 1 轮 #8） |

### 第 2 轮修复的证据

| 改动 | 证据 |
|---|---|
| mock 整盘替换时在途登记跟着盘面走（#1） | 自证 E2E 补一段「重写夹具后同一帧的 POST 重新开轮」，先在未修的 mock 上跑红：`status` 期望 `started`、实际 `already_running`，`op_id` 还是上一轮的 `op-after-reject`。修后通过，三个帧 spec 回归 `31 passed`（含「预览在途时删帧、结果落原帧」那条——仍在 running 的那一轮没有被误清） |

### 第 3 轮（head `6328b58c`，评审上限轮）

CI 六项全绿（`e2e-tests` 11m49s / `frontend-unit-tests` 1m56s / `lint-frontend` 1m18s / `perf-budgets` 1m6s / `review` 3m2s / `quick-checks` 24s），PR 状态 CLEAN。`OpenCodeReview` 报 13 条：没有 `high`，1 条 `medium`、10 条 `low`，另有 2 条与前轮重叠被跳过。按评审上限规则以「无 `high` + CI 绿」合入，没有再推：本轮起只有 `high` 必修，`medium` 需要一个新的收口规则与新用例，`low` 多为前两轮的复现。

| # | 级别 | 位置 | 发现 | 处置 |
|---|---|---|---|---|
| 1 | medium | `video-gen-detail.tsx` 结案 effect 的 `timeout` 分支 | 超时后保留的条目里，「请求从未到达服务端」的那一类（`op.round` 一直为 null）在 `decideOpStep` 里永远落到 `wait`：条目累积，批量配音期间轮询条件恒真，`adoptableRunning` 因「已跟踪」跳过该帧 | 登记 backlog：与前两轮的 #1 / #2 是同一条（释放后的保留需要收口规则）。没有按建议改成「超时且 round 为 null 就 forget」——那会把第 1 轮刚修的「批量配音排队帧超时后仍跟到终态」再丢掉（批量期间 D11 接回整块被跳过） |
| 2 | low | `hooks.ts` `retryDelay` 兜底 | 走不到（第 2 轮 #10 复现） | 登记 backlog（同一条） |
| 3 | low | `mock-video-api.ts` 两个 handler 的 `reject`、两个队列的消费逻辑 | 重复（第 2 轮 #4 复现） | 登记 backlog（同一条） |
| 4 | low | `mock-video-api.ts` 重生路由 storyboard 不存在的分支 | 被拒的请求无从定位帧，未绑定的排队终态被保留 | 登记 backlog |
| 5 | low | `mock-video-api.ts` drop 分支 | 记录了客户端从未收到的 202（PR #103 第 1 轮 #5 复现） | 登记 backlog（同一条） |
| 6 | low | `mock-video-api.ts` GET storyboard 的 `entry.round ??= f.regen_round ?? null` | 夹具播种的 running 帧没有 `regen_round` 时，排队终态保持未绑定，与「一条排队终态只属于一轮」的注释不完全一致 | 登记 backlog（与 #4 合并） |
| 7 | low | `hooks.ts` `useRegenVars` | 称在 `frontend/src` 内没有调用点、是死导出 | **不成立**：三个透传组件都在用（`remotion-course-frame-ops.tsx`、`remotion-course-asset-area.tsx`、`video-gen-frame-ops-panel.tsx`），knip 也没有报 |
| 8 | low | `video-gen-detail.tsx` 结案 effect 的依赖数组 | `regenPending` 已不在 effect 体内读取（第 2 轮 #9 复现） | 登记 backlog（同一条） |
| 9 | low | `remotion-course-storyboard.tsx` `f.regen_mode != null` | 称违反项目对 `==` / `!=` 的禁令，且与详情页的显式写法不一 | **不改**：`frontend/AGENTS.md` 与 eslint 配置里没有这条规定。「两页统一写法」记进 backlog |
| 10 | low | 两页结案 effect 的接回与分发脚手架 | 逐行同构（第 2 轮 #8 复现） | 登记 backlog（同一条） |
| 11 | low | 同 #8（评审更正路径后的重复） | — | 同 #8 |

三轮的处置评论：PR #104 的 issue 评论（每轮推送后各一条）。
