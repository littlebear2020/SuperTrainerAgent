# Video-gen 帧稳定身份 PR4：分镜页单帧预览迁到轮次协议

> **状态**：已执行（2026-12-08；执行计划 `docs/plans/pending/2026-12-08-video-gen-frame-op-identity-plan.md` Task 4；分支 `video-gen-frame-identity-pr4` → main，PR #103，`gh pr merge --rebase` 于 2026-12-08T09:15:04Z 合入，合入 commit `2ac2f9c5`；评审三轮，逐轮处置见「评审处置」；未部署、未调用付费 API、未跑 live）。
> **TL;DR**：分镜页的单帧预览改按「帧 id + 本轮 op_id」结案——点击时前端生成 op id、经 `Idempotency-Key` 发出，服务端把它和轮次号写在帧上，页面只把「帧上 op_id 等于本轮」的终态当结案。网络 / 5xx 失败用同一个 key 自动重试 3 次；刷新后仍在生成的预览会被接回。原先的时间戳锚点、点击基线、受理闸门、10 秒确认期限、补读、帧漂移快照、旧后端指纹腿全部删除。
> **关键决策**：`awaiting` 沿用旧语义「仍在等这一轮的结论」（已受理但卡住的预览 5 分钟后照样超时）；超时收口过的 op 不再接回；数据未加载时只等、不收口。
> **影响面**：新建 `frameOps.ts`（判定纯函数，PR5 复用）；`api.ts` / `hooks.ts` / `usePreviewTracker.ts` / `previewAll.ts`；`video-gen-storyboard.tsx`；E2E mock 加单帧预览路由；删 2 个旧测试文件、迁移 3 个既有文件的用例。另含 PR3 评审跟进两笔 commit。重生页、课程页、后端未动。

## 做法

**`frameOps.ts`（新建）**：`FrameOpAccepted` / `FrameOpVars` / `TrackedOp` / `FrameOpView` 四个类型，`newFrameOpVars`（帧缺 id → `null`）、`frameOpView`（帧 → 两个通道的轮次投影）、`adoptableRunning`（running、带 op_id、未跟踪的帧）、`decideOpStep`（§3.5 的九行判定，按顺序取第一条命中，返回 `wait` / `adopt` / `resolved` / `gone` / `superseded` / `timeout`），以及 `FRAME_OP_TIMEOUT_MS`（5 分钟）和 `FRAME_OP_RETRY_DELAYS_MS`（1s / 2s / 4s）。

**`api.ts`**：`previewFrame(taskId, vars)` 带两个头——`X-Frame-Id`（按帧寻址）与 `Idempotency-Key`（= 本次点击的 op id），返回 `FrameOpAccepted`。`PreviewAccepted` 类型随之删除。

**`hooks.ts`**：`usePreviewFrame` 的 variables 改为 `FrameOpVars`；非 4xx 失败用同一个 key 重试（`retry: (n, e) => !isSyncReject(e) && n < 3`，间隔取 `FRAME_OP_RETRY_DELAYS_MS`）；`onAccepted(vars, accepted)` 把要盯的那一轮交给页面（`already_running` 时是他人的 op）；`onUnconfirmed` 只在重试用尽后到达一次，文案「网络异常，未能确认是否已提交」。`usePreviewAll` 的旧错误快照改以帧 id 为键。

**`usePreviewTracker.ts`**：改成泛型 `usePreviewTracker<K extends string | number = number>()`；分镜页用帧 id 做键，重生页在 PR5 之前仍用帧序号。

**`video-gen-storyboard.tsx`**：`previewOpsRef: Map<string, TrackedOp>` 取代锚点 / 闸门 / 基线 / 帧快照 / 确认定时器 / 补读 / 旧后端指纹腿共 10 个跟踪 ref。点击即登记（`onMutate`），202 到达后改盯服务端给的那一轮；同步 4xx 与重试用尽只收口发出该请求的那一轮（先比 op id）；结案 effect 先接回（D11，起算点用墙钟）、再对每个跟踪项跑 `decideOpStep`；轮询条件改为 thunk（在途 / 批量 / 有可接回的 running 帧）。帧缺 id 时提示「分镜正在更新，请稍后再试」并重新拉取分镜，不发请求。帧卡的两个预览入口改为调父级的 `onPreview(frame)`，pending 以帧 id 判断。5 秒预览时钟与批量的墙钟停滞兜底原样保留。

**E2E mock**：加单帧预览路由（与后端 `preview_frame_visual` 同序的最小实现：状态门 → key 校验 → 按帧 id 定位 → 在途登记 `replayed` / `already_running` → 开轮写 running + op），终态由用例按帧 id 排队、轮询时落到帧上。

## PR3 评审跟进

PR #102（帧身份计划 PR3）的 AI 评审第 1 轮有 4 条 `medium`、无 `high`。PR3 以「无 high + CI 绿」合入，修复放在本 PR 开头的两笔 commit 里（涉及的两个文件都在本 PR 的允许路径内，且本 PR 本来就要改它们）。

| commit | 内容 |
|---|---|
| `fix(video-gen): 单帧写接口失败时抛 VideoApiError 保留状态码，「帧已不在」只认 409 + 固定文案（PR3 评审跟进）` | `updateStoryboardFrame` / `updateFrameVisualSource` / `updateFrameLayout` / `uploadFrameVisual` / `regenerateFramePrompt` / `reorderFrames` / `dismissFrameRegen` 失败时抛 `VideoApiError(detail, status)`（评审列了 5 个，后两个同样丢了 status，一并改）；`isFrameGoneError` 收紧为「`VideoApiError` 且 409 且文案等于固定文案」，不再对不带状态码的普通 `Error` 放行 |
| `test(video-gen): E2E mock 的单帧端点与后端寻址口径对齐——按 X-Frame-Id 定位、index 越界回 400（PR3 评审跟进）` | PUT / DELETE 帧：不带头且 index 越界回 400（修前回 200 假成功）；`reorder` / `upload-visual` / `dismiss` 带 `X-Frame-Id` 时按帧 id 定位，盘上没有回 409 固定文案；新增「过期页面上传替换」E2E |

评审建议的「后端在响应里带稳定错误码」没有采纳：计划 D3 与 Global Constraints 把 409 固定文案定为契约，后端不在前端批次的范围内。4 条 `low` 批量登记 backlog（收尾批次）。处置评论见 PR #102。

## 与计划的偏差

① **`TrackedOp.awaiting` 的语义**：计划只给了字段名。这里沿用旧 `RoundStepInput.awaiting` 的含义——「仍在等这一轮的结论」。另一种读法是「尚未拿到 202」，但那样已受理却卡在 running 的预览永远不会超时（转圈从 5 分钟变成 10 分钟，等服务端折算），S12 与「5 分钟超时照常计」都无法成立。分镜页的条目恒为 `true`；PR5 的重生页在超时提示后置 `false`。

② **多一个 `previewAbandonedRef`**：记录超时收口过的 op（帧 id + op id），接回时排除。不加的话「5 分钟释放」会被紧随其后的接回立刻撤销——帧上仍是这一轮的 running——变成每 5 分钟一次的超时提示。

③ **数据未加载时超时，提示不带镜号**：§3.5 第一行的 `timeout` 发生在数据未加载时，拿不到帧的当前序号，文案为「分镜预览超时，请重试」。

④ **S8 的场景取「更新的一轮已经结束」**：帧上记着更新的 op 且那一轮已落终态 → 静默收口。若更新的那一轮仍在 running，本 op 同样静默收口，但页面会按 D11 把那一轮接回来继续跟踪（与刷新后接回 running 帧一致）。

⑤ **帧卡的预览入口改为父级回调**：计划的写法是 `FrameCard` 的 `previewPending.has(frame.id)`。帧缺 id 的提示与重新拉取需要 `QueryClient` 与任务 id，所以把 `previewMut` 换成 `onPreview(frame)`，由父级判断。

⑥ **多删了 `frame-mutation-error-routing.dom.test.tsx` 里的 4 条旧用例**：它们钉的是 `usePreviewFrame` 旧的「确认窗」分发（10 秒期限、`服务异常（N）…确认中` 文案、未接确认窗时的旧退路），随机制失效；同类契约在本批的新文件里按新协议重写（hook 级 5 条）。该文件里 `useRegenerateFrame` 的 3 条留到 PR5。

⑦ **三个既有测试文件随实现迁移**（计划的 Files 没列，受本批改动影响）：

| 文件 | 改动 |
|---|---|
| `roundSettle.test.ts` | 末尾的「判定只有一个定义」验收原本同时覆盖两页，分镜页那一半迁到 `frameOps.test.ts`（断言分镜页只 import `decideOpStep`、不再 import 旧机制的任何判定 helper、action 分支带编译期穷举检查）；这里只剩重生页 |
| `preview-all-retry-settle.dom.test.tsx` | 夹具帧补 id（批量旧错误快照改以帧 id 为键，没有 id 就对不上） |
| `frame-mutation-error-routing.dom.test.tsx` | 见 ⑥ |

⑧ **E2E 写了 3 条**（计划 1 条）：计划要求的「预览第 3 镜在途时删掉第 1 镜」；「服务端已受理但响应丢失 → 同 key 重发命中 replayed」（Review Focus 3 的页面级验证）；「过期页面上传替换 → 409 固定文案」（PR3 评审跟进 ③ 的钉子）。mock 相应多了 `queuePreviewOutcome` / `dropNextPreviewResponse` / `framePreviewResponses`。

⑨ **`retryDelay` 多一个兜底**：`FRAME_OP_RETRY_DELAYS_MS[failureCount] ?? FRAME_OP_RETRY_DELAYS_MS[2]`——`noUncheckedIndexedAccess` 下按 `number` 下标读只读元组会带 `undefined`。`retry` 已把下标限制在 0–2，兜底不可达。

⑩ **变异 7 点**（计划 3 点）：计划的三点照做，另加四点钉本批自己引入的判定（超时后不接回、接回时排除无 op_id 的 running、帧缺 id 不发请求、按序号找帧）。计划的「pending 改回以 index 为键 → S6 红」拆成两条：只改 pending 的键 → 原来的 S6（现为 S6a）红；结案查找改回按序号 → 新增的 S6b 红。

⑪ **S6 拆成两条**：变异跑出一条盲区——「按序号找帧」导致的误收口会被紧随其后的接回（D11）补上，原 S6（转圈不丢、终态提示镜号是新的）察觉不到。新增 S6b：删帧与本轮终态落在同一次回读里，仍按本轮结案并提示。

## RED 清单

| 步骤 | 命令 | 基准上的表现 |
|---|---|---|
| Step 1 | `pnpm exec vitest run tests/unit/core/video-gen/frameOps.test.ts` | `Error: Cannot find package '@/core/video-gen/frameOps'` → `Test Files 1 failed (1)`、`Tests no tests` |
| Step 3（hook 级） | `pnpm exec vitest run tests/unit/components/workspace/video-gen/preview-op-protocol.dom.test.tsx -t "usePreviewFrame（hook 级）"` | `Tests 5 failed \| 16 skipped (21)`：旧 hook 把 variables 对象当成帧序号拼进 URL，请求一个都没打到预览端点（`expected [] to have a length of 1`） |
| Step 4（页面级） | 同一文件 `-t "分镜页单帧预览"`，分镜页临时换回 HEAD（PR3 版） | `Tests 14 failed \| 2 passed \| 5 skipped (21)`。通过的两条是不依赖本次改写的回归守卫：「没有 op_id 的 running 不接回」与「页面闲置后启动批量不被误判」 |
| PR3 评审跟进（API） | `pnpm exec vitest run tests/unit/core/video-gen/api-frame-id.test.ts` | `Tests 8 failed \| 30 passed (38)`：7 个函数抛的是不带状态码的 `Error`（`expected Error: 该镜已被删除… to be an instance of VideoApiError`），外加「普通 Error 仅凭文案通过」那一条 |
| PR3 评审跟进（E2E） | `E2E_PORT=3257 pnpm exec playwright test tests/e2e/video-gen-frame-identity.spec.ts` | `1 failed`：未对齐的 mock 上，上传落到了挪过来的另一帧并回 200，固定文案的提示不出现（`getByText('该镜已被删除或位置已变化，请刷新后重试')` 10 秒内不可见） |

## GREEN

| 范围 | 命令 | 结果 |
|---|---|---|
| Step 2 | `pnpm exec vitest run tests/unit/core/video-gen/frameOps.test.ts` | `Tests 31 passed (31)`（验收 2 条迁入后 33 条） |
| Step 3–4 | `pnpm exec vitest run tests/unit/components/workspace/video-gen/preview-op-protocol.dom.test.tsx` | `Tests 26 passed (26)`：hook 级 5 条 + 页面级 21 条（评审第 1、2 轮修复时各新增 2 条，首推时是 22 条） |
| 两个受影响目录 | `pnpm exec vitest run tests/unit/core/video-gen tests/unit/components/workspace/video-gen` | `Test Files 94 passed (94)` / `Tests 841 passed (841)` |
| Step 5 | `E2E_PORT=3257 pnpm exec playwright test tests/e2e/video-gen-frame-identity.spec.ts` | `3 passed (15.1s)` |
| 全量 vitest | `cd frontend && pnpm test` | `Test Files  335 passed (335)` / `Tests  2806 passed (2806)` |
| 静态门禁 | `cd frontend && pnpm check` | exit 0：`✖ 120 problems (0 errors, 120 warnings)`（与改动前相同）、`All matched files use Prettier code style!` |
| E2E 全量 | `E2E_PORT=3257 pnpm test:e2e` | 第 1 遍 `252 passed` / `3 skipped` / `1 failed (3.2m)`，失败的是 backlog 已登记的用例侧偶发（见「验收记录」）；第 2 遍 `253 passed` / `3 skipped (2.4m)`；评审第 1 轮修复后第 3 遍 `253 passed` / `3 skipped (2.1m)`；评审第 2 轮修复后第 4 遍 `252 passed` / `1 failed`（同一条偶发）/ `3 skipped (2.6m)`、第 5 遍 `253 passed` / `3 skipped (3.0m)` |
| 根门禁 | `make check` | exit 0：ruff、eslint / tsc / prettier、knip、i18n、docs convention 全过 |

## 既有用例迁移

见「与计划的偏差」⑦。三处都只改夹具或断言对象，不删 `useRegenerateFrame` 与批量预览的用例。

## 变异记录（临时改坏 → 跑红 → 按变异前的字节还原；未进提交）

`python3 /tmp/pr4/mutate2.py /tmp/pr4/mut-pr4.json`，每步断言锚点唯一：

| # | 变异 | 结果 |
|---|---|---|
| M1 | `decideOpStep` 不比 op_id：帧上只要有 op（无论是谁的）且已终态就结案 | KILLED，7 条：S1（点击后回读到上一轮的 done 就结案了）、S2、S4、S8、「POST 409」、单测「其余 → 等待」「『被取代』只在双方都有轮次号时成立」 |
| M2 | 去掉自动重试：非 4xx 失败一次就放弃 | KILLED，5 条：hook 级「两次网络失败后成功」「连续 4 次失败」「onUnconfirmed 返回 false」，页面级 S3、S4 |
| M3 | pending 改回以帧序号为键（登记 / 释放 / 帧卡判定按点击时的帧序号；结案查找仍按帧 id） | KILLED，1 条：S6（删掉前面的帧后，原第 3 镜的转圈丢了） |
| M7 | 结案 effect 改回按点击时的帧序号找帧（pending 仍按帧 id） | KILLED，1 条：S6b（删帧与终态同一次回读时被静默收口） |
| M4 | 超时收口后不排除该 op：下一次回读把它接回来 | KILLED，1 条：S12 的「之后不接回同一轮」 |
| M5 | 接回时不排除「没有 op_id 的 running」 | KILLED，1 条：单测「排除：没有 op_id 的 running」 |
| M6 | `newFrameOpVars` 在帧缺 id 时也返回变量 | KILLED，2 条：单测「帧缺 id → null」、页面级「帧缺 id → 不发请求」 |

第一遍跑出的 M3 / M4「KILLED」没有采用：M3 注入的代码在接回路径上漏了序号映射，陷入死循环把 worker 撑爆（OOM）；M4 的替换文本留了语法错误。两者都是非断言失败，驱动当时把它们算成了 KILLED。驱动改成「语法错误 / 未处理异常 / 进程崩溃 → INVALID、解析不到失败用例 → INVALID」之后重跑，并把 M3 重写成自洽的形态，才有上表。

变异还跑出一条测试盲区：结案 effect「按序号找帧」的误收口，会被紧随其后的接回（D11）补上——原 S6（转圈不丢、终态提示的镜号是新的）对此不敏感，M7 一度存活。新增 S6b 后杀掉。

## 验收记录

本批不改后端，backend 套件未受影响（收尾批次在最新 main 上跑终态门禁）。

**第 1 次推送前（head `8b0995eb`）**

| 命令 | 实际输出关键行 |
|---|---|
| `cd frontend && pnpm exec vitest run tests/unit/core/video-gen/frameOps.test.ts tests/unit/components/workspace/video-gen/preview-op-protocol.dom.test.tsx` | `✓ tests/unit/core/video-gen/frameOps.test.ts (33 tests)`、`✓ …/preview-op-protocol.dom.test.tsx (22 tests)` → `Test Files  2 passed (2)`、`Tests  55 passed (55)` |
| `cd frontend && pnpm exec vitest run tests/unit/core/video-gen tests/unit/components/workspace/video-gen` | `Test Files  94 passed (94)`、`Tests  837 passed (837)` |
| `cd frontend && pnpm check` | `✖ 120 problems (0 errors, 120 warnings)` → `All matched files use Prettier code style!`，`CHECK_EXIT=0` |
| `cd frontend && pnpm test` | `Test Files  335 passed (335)`、`Tests  2802 passed (2802)`，`TEST_EXIT=0` |
| `E2E_PORT=3257 pnpm exec playwright test tests/e2e/video-gen-frame-identity.spec.ts` | `3 passed (15.1s)` |
| `cd frontend && E2E_PORT=3257 pnpm test:e2e`（第 1 遍） | `1 failed`、`3 skipped`、`252 passed (3.2m)`。失败项：`video-gen-frame-visual-isolation.spec.ts:243 › 连续重生 10→13→15→20…`，`expect(page.getByText('帧 15 画面已更新')).toBeVisible` 15 秒内不可见 |
| 同一条 spec 独跑：`pnpm exec playwright test tests/e2e/video-gen-frame-visual-isolation.spec.ts --repeat-each=3` | `1 failed`、`5 passed (28.3s)`，同一条、同一断言 |
| `cd frontend && E2E_PORT=3257 pnpm test:e2e`（第 2 遍） | `3 skipped`、`253 passed (2.4m)`，`E2E2_EXIT=0` |
| `make check`（仓库根） | `All checks passed!`（ruff）→ `✖ 120 problems (0 errors, 120 warnings)` → `All matched files use Prettier code style!` → knip 只有存量的 `Configuration hints (1) .css knip.json` → `i18n key 存活检测通过：829 个叶子全活。` → `OK 仓库治理约定全过（…）`，`MAKE_CHECK_EXIT=0` |
| `python3 scripts/check_docs_convention.py` | `OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）` |

**第 1 遍的那条失败不是本批引入的。** 它是 `docs/findings-backlog.md` 里 2026-12-07 已登记的用例侧偶发：`clickFrame` 用 `item.click({ force: true })` 点帧条后只等「重生画面」可见，不确认面板已切到目标帧；负载下点击落点被布局 / 滚动错开，重生发给了别的帧，随后等目标帧的「画面已更新」15 秒超时。这次的失败现场与登记的签名一致——快照里操作面板停在上一轮的「帧 13」、并显示「该镜正在重新生成」，而不是本轮点的第 15 镜。本批没有动重生页、这条 spec 和 mock 的重生路由；计划 Task 5 Step 5 也写明这条 spec「不改」，所以这里不修，修法留在 backlog 原条目里。PR 的 CI 是单 worker + 重试 2 次，这条在那里很少触发。

**行为级断言**（本批是行为变更批）：`preview-op-protocol.dom.test.tsx` 的页面级 21 条直接驱动分镜页，断言 toast 的次数与文案、转圈状态；E2E `video-gen-frame-identity.spec.ts` 3 条在真实浏览器里走完整链路（删帧后结果落原帧并提示、响应丢失后同 key 重发命中 `replayed`、过期页面上传替换回 409 固定文案）。

**评审第 1 轮修复后（第 2 次推送前）**

| 命令 | 实际输出关键行 |
|---|---|
| `cd frontend && pnpm exec vitest run tests/unit/core/video-gen/frameOps.test.ts tests/unit/components/workspace/video-gen/preview-op-protocol.dom.test.tsx` | `✓ tests/unit/core/video-gen/frameOps.test.ts (33 tests)`、`✓ …/preview-op-protocol.dom.test.tsx (24 tests)` → `Test Files  2 passed (2)`、`Tests  57 passed (57)` |
| `cd frontend && pnpm exec vitest run tests/unit/core/video-gen tests/unit/components/workspace/video-gen` | `Test Files  94 passed (94)`、`Tests  839 passed (839)` |
| `cd frontend && pnpm check` | `✖ 120 problems (0 errors, 120 warnings)` → `All matched files use Prettier code style!`，`CHECK_EXIT=0` |
| `cd frontend && pnpm test` | `Test Files  335 passed (335)`、`Tests  2804 passed (2804)`，`TEST_EXIT=0` |
| `make check`（仓库根） | `All checks passed!` → `✖ 120 problems (0 errors, 120 warnings)` → `All matched files use Prettier code style!` → knip 只有存量的 `Configuration hints (1) .css knip.json` → `i18n key 存活检测通过：829 个叶子全活。` → `OK 仓库治理约定全过（…）`，`MAKE_CHECK_EXIT=0` |
| `cd frontend && E2E_PORT=3257 pnpm test:e2e`（第 3 遍） | `3 skipped`、`253 passed (2.1m)`，`E2E_EXIT=0` |
| `python3 scripts/check_docs_convention.py` | `OK 仓库治理约定全过（…）` || `python3 scripts/check_docs_convention.py` | `OK 仓库治理约定全过（…）` |

**评审第 2 轮修复后（第 3 次推送前）**

| 命令 | 实际输出关键行 |
|---|---|
| `cd frontend && pnpm exec vitest run tests/unit/core/video-gen/frameOps.test.ts tests/unit/components/workspace/video-gen/preview-op-protocol.dom.test.tsx` | `✓ tests/unit/core/video-gen/frameOps.test.ts (33 tests)`、`✓ …/preview-op-protocol.dom.test.tsx (26 tests)` → `Test Files  2 passed (2)`、`Tests  59 passed (59)` |
| `cd frontend && pnpm exec vitest run tests/unit/core/video-gen tests/unit/components/workspace/video-gen` | `Test Files  94 passed (94)`、`Tests  841 passed (841)` |
| `cd frontend && pnpm check` | 第一遍 `✖ 121 problems (1 error, 120 warnings)`、`CHECK_EXIT=1`（本批自己引入：失败文案的兜底写成 `\|\|`，eslint `prefer-nullish-coalescing`）；改成 `??` 后 `✖ 120 problems (0 errors, 120 warnings)` → `All matched files use Prettier code style!`，`CHECK_EXIT=0` |
| `cd frontend && pnpm test` | `Test Files  335 passed (335)`、`Tests  2806 passed (2806)`，`TEST_EXIT=0`（两遍相同） |
| `make check`（仓库根） | 第一遍 `MAKE_CHECK_EXIT=2`（同一个 lint 错误）；修后 `All checks passed!` → `✖ 120 problems (0 errors, 120 warnings)` → `All matched files use Prettier code style!` → knip 只有存量的 `Configuration hints (1) .css knip.json` → `i18n key 存活检测通过：829 个叶子全活。` → `OK 仓库治理约定全过（…）`，`MAKE_CHECK_EXIT=0` |
| `cd frontend && E2E_PORT=3257 pnpm test:e2e`（第 4 遍） | `1 failed`、`3 skipped`、`252 passed (2.6m)`，`E2E_EXIT=1`。失败项仍是 `video-gen-frame-visual-isolation.spec.ts:243`（上面归因过的那条用例侧偶发，本批两次修复都没有碰重生页与这条 spec） |
| `cd frontend && E2E_PORT=3257 pnpm test:e2e`（第 5 遍） | `3 skipped`、`253 passed (3.0m)`，`E2E_EXIT=0` |
| `python3 scripts/check_docs_convention.py` | `OK 仓库治理约定全过（…）` |

## 可感知变更

计划的 ①②③（④ 已随 PR3 交付）：

- ① 预览在途时删除其他帧，结果仍落到原帧并正常提示，镜号是帧的新位置（修前：前端静默停止跟踪，结果落地后没有任何提示）。
- ② 刷新分镜页后，仍在生成的预览会被接回（转圈），完成时提示（修前只有重生页这么做）。
- ③ 网络或 5xx 失败时自动重试 3 次（约 7 秒），全部失败才提示，文案改为「网络异常，未能确认是否已提交」；不再有「正在确认是否已受理」与「请求未送达」两段提示。

## 未验证边界

- **未部署、未调用付费 API、未跑 live**。组件测试与 E2E 全部 mock 后端。
- **新前端依赖 PR2 的后端**（`Idempotency-Key`、202 的 `op_id` / `round`、帧上的 `preview_op_id` / `preview_round`）。部署时后端须先行；只回退前端可以，新前端在线时不能回退后端。
- **单 Gateway 进程前提不变**：在途登记在进程内。
- **重生页、课程分镜页仍走旧机制**（时间戳锚点 / 受理闸门），PR5 迁移；本批不动它们。
- **D7 的已知边界**：加入他人 in-flight 轮次的请求响应丢失，且那一轮在重试到达前已结束 → 当作新请求开新轮。
- **E2E mock 的重生路由仍按旧协议**（`started_at`、按帧序号排队终态），PR5 随重生通道一并按 §3.4 改写。
- **E2E mock 没有 `regenerate_prompt` 处理器**（原本就没有，落到 404）；是否补在 PR5 一并评估。

## 评审处置

PR #103（分支 `video-gen-frame-identity-pr4`）。

### 第 1 轮（head `8b0995eb`）

CI 六项全绿（`e2e-tests` 10m5s / `frontend-unit-tests` 1m55s / `lint-frontend` 2m14s / `perf-budgets` 1m3s / `quick-checks` 30s / `review` 3m42s），PR 状态 CLEAN。`OpenCodeReview` 报 13 条：1 条 `high`、2 条 `medium`、10 条 `low`。有 `high` 不能合，三条非 low 的全部在本批修掉（一次推送），10 条 `low` 登记 backlog（收尾批次）。

| # | 级别 | 位置 | 发现 | 处置 |
|---|---|---|---|---|
| 1 | high | `video-gen-storyboard.tsx` 结案 effect 的接回 | 接回时 `since` 取 `previewClock`（state）。该时钟只在「有在途预览 / 批量进行中」时每 5 秒推进，而接回恰恰发生在本地没有在途预览的时候——页面闲置 10 分钟后切回标签页读到他人起的 running 帧，`since` 是挂载时刻，下一拍时钟跳到真实时间就判「已超 5 分钟」：误报超时、这一轮被记进 `previewAbandonedRef` 永不接回、转圈停掉 | **已修**：起算点改用墙钟 `Date.now()`（与点击路径一致）。新增 S11b（闲置 10 分钟后接回 → 不误报、跟到终态并提示） |
| 2 | medium | `video-gen-storyboard.tsx` `settleTrackedVars` | 只按帧 id 收口、不比 op id。旧 op 的失败回调可能晚于「超时收口 → 用户重新点击」才到达，会把同帧新一轮的跟踪项一并删掉 | **已修**：先比 `opId`，不是同一轮就返回 `false`（不收口、不弹提示）。新增用例「旧 op 的迟到失败回调不收口同帧的新 op」 |
| 3 | medium | `mock-video-api.ts` 单帧预览的在途键 | 三处键生成口径不一（受理处回退 `idx:${frame.index}`、删帧清理处回退 `idx:${URL frameIndex}`、`queuePreviewOutcome` 由用例传入） | **已修**：抽 `previewOpKey(taskId, frame)`，受理登记、删帧清理共用；`queuePreviewOutcome` 的 JSDoc 写明 `frameId` 须是帧上的 `id`。mock 的帧经 `upsertStoryboard` 一律有 id，原先的 `idx:` 回退是死分支，改成缺 id 直接抛错 |
| 4 | low | `mock-video-api.ts` reorder | 只校验 `to_index > n`，未校验整数与非负，与后端 Pydantic `int` + `ge=0` 不一致 | 登记 backlog（收尾批次） |
| 5 | low | `mock-video-api.ts` preview 路由的 drop 分支 | 响应被丢弃前已把 202 push 进 `framePreviewResponses`，留一条客户端从未收到的记录 | 登记 backlog（收尾批次） |
| 6 | low | `mock-video-api.ts` preview 路由 | 注释「key 不合法 → 400（不读盘、不登记）」与实际顺序（先登记请求、先读 storyboard）矛盾 | 登记 backlog（收尾批次） |
| 7 | low | `mock-video-api.ts` GET storyboard | `regenQueue` 与 `previewQueue` 两段「clone → 找帧 → 递减 → 写回」几乎逐行重复 | 登记 backlog（收尾批次）；PR5 改重生路由时一并评估 |
| 8 | low | `frameOps.ts` `TrackedOp.awaiting` | 分镜页里只被写成 `true`，`decideOpStep` 的 `op.awaiting &&` 恒真，字段与注释不符 | **不改**：PR5 的重生页在超时提示后把它置 `false`（继续跟到终态、不再重复超时），判定靠它区分两页；分镜页恒 `true` 是有意的（超时即释放） |
| 9 | low | `video-gen-storyboard.tsx` adopt 分支 | 原地改 `op.round`，与登记 / 接回 / 受理的整体替换风格不一 | 登记 backlog（收尾批次） |
| 10 | low | `video-gen-storyboard.tsx` `previewAbandonedRef` | 只增不删，同帧反复超时或帧被删后条目留在 Set 里 | 登记 backlog（收尾批次）；条目只在页面存活期间累积、量级 = 超时次数，不影响判定 |
| 11 | low | `mock-video-api.ts` PUT 帧 | `!located` 同时覆盖「storyboard 不存在」，回 400 `out of range (0-0)`，与后端的 404 两条路径不同 | 登记 backlog（收尾批次） |
| 12 | low | `mock-video-api.ts` preview 路由 | `!frame` 是死分支；不带头且 index 越界时回「Frame is not previewable」而不是 400 `out of range` | 登记 backlog（收尾批次） |
| 13 | low | `mock-video-api.ts` 已结束轮次的 `replayed` | 返回的 `started_at` 是 `preview_state_at`，落终态时已被覆写成完成时间 | 登记 backlog（收尾批次）；新前端的判定不读 `started_at` |

### 第 1 轮修复的证据

两条新用例先在未修的页面上跑红（把 `video-gen-storyboard.tsx` 临时还原到 `8b0995eb` 再跑），再恢复修复跑绿：

| 用例 | 未修（head `8b0995eb` 的页面） | 修复后 |
|---|---|---|
| S11b 页面闲置超过 5 分钟后才接回他处发起的预览 | `AssertionError: expected "vi.fn()" to not be called with arguments: [ '分镜 1 预览超时，请重试' ]` | 通过 |
| 旧 op 的迟到失败回调不收口同帧的新 op | `AssertionError: expected false to be true`（旧 op 的失败回调到达后，新一轮的转圈没了） | 通过 |

第一遍写这条用例时只推进了 301 秒，没到 5 分钟之后的下一个 5 秒时钟拍，超时根本没触发——它在未修的代码上也红，但红在错误的地方。修正推进量（310 秒）后，未修时的失败才落到「新一轮被收口」这条断言上。

### 第 2 轮（head `8e218a4e`）

CI 六项全绿（`e2e-tests` 11m48s / `frontend-unit-tests` 2m52s / `lint-frontend` 2m3s / `perf-budgets` 1m18s / `review` 4m18s / `quick-checks` 22s），PR 状态 CLEAN。`OpenCodeReview` 报 13 条：没有 `high`，3 条 `medium`、10 条 `low`。按合入条件（无 `high` + CI 绿）此刻可以合；三条 `medium` 里两条改起来很便宜、一条需要用证据回复，所以再推一轮（第 3 轮是上限轮，此后只有 `high` 必修）。

| # | 级别 | 位置 | 发现 | 处置 |
|---|---|---|---|---|
| 1 | medium | `video-gen-storyboard.tsx` `adoptablePreviews` | D11 接回没有排除「批量预览在途」：若后端 preview-all 也写 running + `preview_op_id`，批量期间每个 running 帧都会被接回成单帧 op，与批量分支形成双轨 | **前提不成立**：后端批量预览不写 running、在终态写入时才开轮（`backend/app/gateway/video_gen/frame_rounds.py` 模块注释；`service.py` 的 `open_round_on_terminal=True`），批量期间的帧不带 running，进不了接回筛选。采纳评审给的另一个选项：注释写明这个前提，并新增 dom 用例锁定契约（批量出图带 op、不带 running → 不逐帧接回、不弹单帧提示） |
| 2 | medium | `hooks.ts` `usePreviewFrame` 的 `retry` | 称 TanStack v5 的 `failureCount` 从 1 起，现写法只重试 2 次、间隔是 2s / 4s | **婉拒**：已装的 query-core 5.90.20 `build/modern/retryer.js:87–93` 先调 `retryDelay(failureCount)` 与 `retry(failureCount)`，之后才 `failureCount++`——从 0 起。hook 级用例按假时钟钉住「连续失败共 4 次请求、间隔 1s / 2s / 4s」；按评审的改法会变成 3 次请求、间隔 2s / 4s，用例直接红。注释补上源码行号与用例指针 |
| 3 | medium | `mock-video-api.ts` GET storyboard 的 previewQueue 循环 | `Object.assign(stored, f)` 整帧回写；payload 是克隆，regenQueue 循环可能刚给同一帧打过一次性的 `staleDoneFirst` 补丁，会被持久化 | **已修**：只回写终态补丁本身 |
| 4 | low | `video-gen-storyboard.tsx` `resolved` 分支 | 只看 `preview_error` 判成败：error 终态而文案为空的一轮会弹「画面已更新」 | **已修**（成本低）：按帧上的终态分流，文案缺省给「未知错误」。新增用例 |
| 5 | low | `frameOps.ts` `decideOpStep`「同 op 且状态为空 → gone」 | 没有注释，担心与乐观清空形成「收口 → 接回」抖动 | **已补注释**：点击时的乐观清空进不了这个分支（那一刻帧上记的还是上一轮的 op） |
| 6 | low | `video-gen-storyboard.tsx` `trackPreview` | 跟踪按帧 id，乐观清空却按 `frameIndex` 寻址 | **已补注释**：清空只作用在页面自己的缓存上、只为显示；别的标签页删帧后的新序号要等回读才进缓存，判定不读这里 |
| 7 | low | `frameOps.ts` `TrackedOp.awaiting` | 在分镜页恒为 `true`（第 1 轮 #8 复现） | **不改**；注释改成写明两页用法不同（分镜页超时即释放，重生页超时后置 `false`） |
| 8 | low | `mock-video-api.ts` preview 路由 | key 校验排在读 storyboard 之后，与后端顺序不同 | 登记 backlog（收尾批次；第 1 轮 #6 同一处） |
| 9 | low | `mock-video-api.ts` PUT 帧等 | storyboard 缺失并进 400、`out of range (0-0)` | 登记 backlog（收尾批次；第 1 轮 #11 同一处） |
| 10 | low | `mock-video-api.ts` reorder | 负数下标未拦、`if (moved)` 恒真 | 登记 backlog（收尾批次；第 1 轮 #4 同一处） |
| 11 | low | `mock-video-api.ts` drop 分支 | 幽灵 202 记录 | 登记 backlog（收尾批次；第 1 轮 #5 同一处） |
| 12 | low | `video-gen-storyboard.tsx` `previewAbandonedRef` | 只增不减 | 登记 backlog（收尾批次；第 1 轮 #10 同一处） |
| 13 | low | `mock-video-api.ts` GET storyboard | 两段队列循环重复 | 登记 backlog（收尾批次；第 1 轮 #7 同一处） |

### 第 2 轮修复的证据

| 改动 | 证据 |
|---|---|
| `resolved` 分支按终态分流 | 新用例「本轮 error 而没有文案 → 提示『分镜 N 预览失败：未知错误』」：把分支临时换回只看 `preview_error` → `AssertionError: expected "vi.fn()" to not be called at all, but actually been called 1 times`（弹了成功）；恢复修复 → 通过。第一遍兜底写的是 `\|\|`，被 eslint `prefer-nullish-coalescing` 拦下（仓库惯例是 `??`），改掉后重跑门禁 |
| 批量期间不逐帧接回（契约锁定） | 新用例「批量预览进行中：帧不带 running → 不逐帧接回、终态不弹单帧提示」。把 `adoptableRunning` 临时放宽到终态帧 → worker 崩溃（接回 → 结案 → 再接回的死循环），不是断言失败，不计 KILLED；它钉的是「批量帧以终态 + op 到达、全程无 running」这个契约 |
| mock 只回写终态补丁 | 无单测（mock 只在 E2E 里跑）；全量 E2E 复跑验证 |

### 第 3 轮（head `8d0858c6`，评审上限轮）

CI 六项全绿（`e2e-tests` 9m50s / `frontend-unit-tests` 2m52s / `lint-frontend` 2m4s / `perf-budgets` 1m10s / `review` 3m30s / `quick-checks` 18s），PR 状态 CLEAN。`OpenCodeReview` 报 11 条：没有 `high`，3 条 `medium`、8 条 `low`。按评审上限规则以「无 `high` + CI 绿」合入，没有再推一轮：三条 `medium` 都在 E2E mock 里（测试桩的健壮性，不涉及产品代码），随 PR5 的第一笔 commit 修；`low` 登记 backlog（收尾批次）。

| # | 级别 | 位置 | 发现 | 处置 |
|---|---|---|---|---|
| 1 | medium | `mock-video-api.ts` GET storyboard 消费 previewQueue | 不校验本轮是否已受理：POST 到达前的刷新会把 `pollsLeft` 耗光，补丁落在帧还没写 op 的时刻，排队条目却已被消费 | 随 PR5 修：只消费在途登记里有的轮次 |
| 2 | medium | `mock-video-api.ts` preview 路由开轮处 | 无条件清掉排队终态：用例在 POST 之前排队的终态会丢 | 随 PR5 修（与上一条一起改）：受理处不再删队列 |
| 3 | medium | `mock-video-api.ts` dismiss 路由 | 已按 `locateFrame` 定位，回写却仍按路径序号——带头的过期页面上会清到挪过来的另一帧 | 随 PR5 修：按定位到的帧对象回写 |
| 4 | low | `mock-video-api.ts` `queuePreviewOutcome` | 手拼 `${taskId}:${frameId}`，与 `previewOpKey` 是第二份实现 | 登记 backlog（收尾批次） |
| 5 | low | `mock-video-api.ts` reorder | 负数 / 非整数下标未拦；`if (moved)` 恒真 | 登记 backlog（收尾批次；与第 1 轮 #4 合并） |
| 6 | low | `video-gen-storyboard.tsx` `previewAbandonedRef` | 只增不减 | 登记 backlog（收尾批次；第 1 轮 #10 复现） |
| 7 | low | `mock-video-api.ts` 已结束轮次的 `replayed` | `started_at` 是完成时间 | 登记 backlog（收尾批次；第 1 轮 #13 复现） |
| 8 | low | `hooks.ts` 重试用尽的提示 | 5xx 也说「网络异常」 | **不改**：计划 D9 把文案定为「网络异常，未能确认是否已提交」，对用户来说两种情况的下一步相同（结果以轮询为准） |
| 9 | low | `hooks.ts` `isSyncReject` | 408 / 429 被当成不可重试的 4xx | **不改**：计划 D9 写明「非 4xx 失败重试」；后端没有会返回 408 / 429 的限流中间件，出现时按同步拒绝释放、提示失败，与现状一致 |
| 10 | low | `hooks.ts` `retryDelay` 兜底 | 硬编码下标 `[2]` 与数组长度耦合 | 登记 backlog（收尾批次） |
| 11 | low | `video-gen-storyboard.tsx` abandoned 键 | 两处手拼 `${frameId}:${opId}` | 登记 backlog（收尾批次） |
