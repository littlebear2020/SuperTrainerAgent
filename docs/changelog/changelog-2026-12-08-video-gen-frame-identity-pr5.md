# Video-gen 帧稳定身份 PR5：重生通道迁到轮次协议，旧机制删除

> **状态**：已执行（2026-12-08；执行计划 `docs/plans/pending/2026-12-08-video-gen-frame-op-identity-plan.md` Task 5；分支 `video-gen-frame-identity-pr5` → main，PR 待开；未部署、未调用付费 API、未跑 live）。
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

## 可感知变更

- ① 点「重新生成」遇到网络或 5xx 失败：自动重试 3 次（约 7 秒），全部失败才提示「网络异常，未能确认是否已提交」；两个页面都不再有「正在确认是否已受理 / 请求未送达」的确认窗。
- ② 别处已在重生同一帧时点击：提示「第 N 帧正在重新生成，等待完成」，那一轮结束后按实际内容提示（见 ③）。
- ③ 结束提示按那一轮实际更新了什么：只重生配音 → 「帧 N 配音已更新」，缩略图不刷新；画面模式且画面已提交 → 「帧 N 画面已更新」并刷新缩略图；帧上没有 `regen_mode`（部署前开的轮）→ 「帧 N 重新生成完成」，不刷新缩略图。
- ④ 重生在途时删除前面的帧：结果与提示仍落在原帧（按帧 id），镜号是帧的新位置。
- ⑤ 点击后按钮立即禁用（课程分镜页原先要等回读到 running 才禁用），直到本轮终态或超时。
- ⑥ 部署前就已开跑、帧上没有 op_id 的重生：详情页与课程分镜页都不再接回——按钮照旧禁用到服务端报结束，但不再弹结果提示。

## 未验证边界

- **未部署、未调用付费 API、未跑 live**。组件测试与 E2E 全部 mock 后端。
- **依赖 PR2 的后端**（帧上的 `regen_op_id` / `regen_round` / `regen_mode`、202 的 `op_id` / `round` / `mode`）。部署时后端须先行；只回退前端可以，新前端在线时不能回退后端。
- **批量配音 join（S14）没有 E2E**：mock 只在帧 running 时登记在途，没有「批量配音已登记、帧尚未开轮（round 为 null）」的形态；该路径由 `regen-op-protocol.dom.test.tsx` 与后端测试覆盖。
- **E2E 的 `already_running` 用页面内 `fetch` 模拟「另一个标签页真的发过 POST」**，不是两个真实标签页。
- **E2E mock 没有 `regenerate_prompt` 处理器**（PR4 changelog 的遗留评估项）：没有 spec 依赖，本批不补。
- **`video-gen-frame-visual-isolation.spec.ts:243` 的用例侧偶发**（backlog 2026-12-07 已登记）仍在：计划 Task 5 Step 5 写明这条 spec 不改，本批未动。
