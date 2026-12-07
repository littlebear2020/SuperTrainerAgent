# Video-gen 两页结案判定抽成纯函数 decideRoundStep（行为零变化）

> **状态**：已执行（2026-12-07；执行计划 `docs/plans/2026-12-07-video-gen-round-settle-pure-decision-plan.md`（r2，用户授权后由 zcode 单执行者执行）；分支 `round-settle-pure-decision` → main，PR #98（rebase 合入，main `a3c743c1..c05a9d2b`）；未部署，未调用付费 API，未跑 live）。评审轮次与处置见「评审处置」。
> **TL;DR**：分镜页（预览）与重生页（重生）的结案 effect 里各有一份近乎逐行的单帧判定阶梯（漂移 → 受理闸门 → 按锚点结案 → 旧后端指纹 → 超时），只能靠 dom 用例守、每加一个分支要改两处——加固批评审的 `high`「重生页 D5 失效」就是同一个修法只落到一页。本批把「这一帧此刻该做什么」抽成纯函数 `decideRoundStep(input) → decision`（新文件 `frontend/src/core/video-gen/roundSettle.ts`），两页 effect 只剩输入投影与副作用。
> **关键决策**：① **行为零变化**：既有 dom 用例与 E2E 一行不改——dom 用例原样全绿；本地全套 E2E 独跑四遍里第 4 遍全绿，其余三遍的失败项都已归因为既有偶发并与基线对照（见「本地 E2E 的偶发失败与对照」）。node 用例 30 条的期望值照抄现状代码，每条带现状指针。② 页面差异（旧后端指纹腿、超时后继续跟到终态、`awaiting=false`、帧数据缺席）全部走**输入**，纯函数里没有「这是哪一页」的分支。③ 两个结案 helper（`isPreviewResolved` / `isRegenResolved`）委托到同一个内部判据 `isTerminalOfRound`；删掉与 `PREVIEW_TIMEOUT_MS` 重复的 `REGEN_TIMEOUT_MS` / `isRegenTimedOut`。④ **共享 hook 不做**：第一步合入后剩下的重复是有状态管道，评估见「剩余重复与共享 hook 的评估」。
> **影响面**：新增 `roundSettle.ts` + `roundSettle.test.ts`；改 `video-gen-storyboard.tsx`、`video-gen-detail.tsx` 各一个结案 effect 的单帧段；`regenTrack.ts` / `previewAll.ts` 仅委托与删除；`regenTrack.test.ts` 仅删被删 helper 的 1 条用例。不动 hook 契约、后端、config，不改任何既有 dom 测试文件。

## 做法

**纯函数**（`frontend/src/core/video-gen/roundSettle.ts`）。输入 `RoundStepInput`：帧的归一视图（`state` / `at` / 仅分镜页传的 `legacyTerminal`）、`drifted`（页面先用 `hasFrameDrifted` 算好）、`anchor`、`gate`、`startedAt`、`awaiting`、`readInFlight`、`now`、仅分镜页传的 `legacyUpdated`。输出 `RoundDecision`：`action`（`drift` / `timeout` / `undelivered` / `nudge` / `resolved` / `legacy-update` / `wait`）+ 两个可选标记（`accepted` = 本次受理了闸门 → 页面写锚点、解除闸门；`gateReleased` = 闸门因旧后端指纹腿解除 → 页面只解除闸门）。判定顺序即行为，函数头的注释逐条列了六步。

**两页怎么接**。两页结案 effect 的单帧段都换成「投影输入 → `decideRoundStep` → 按 `action` 分支执行副作用」。副作用的每一行（写 ref、弹 toast、推进时钟、`settlePreview` / `forgetRegen` 的调用）原样保留，只是从「条件成立就执行」改成「`case` 到就执行」。页面差异的落点：

| 差异 | 落点 |
|---|---|
| 分镜页有旧后端指纹腿 | 传 `legacyUpdated = isLegacyBackendPreviewUpdate(...)`、`frame.legacyTerminal = !!preview_error`；重生页不传 |
| 重生页超时后继续跟到终态（已超时转换的帧不再计时、不再判到期） | 传 `awaiting = regenPending.has(idx)`；分镜页恒传 `true` |
| 分镜页数据未加载时仍逐帧走阶梯（帧为 undefined） | 传 `frame: undefined`、`drifted = dataLoaded && hasFrameDrifted(...)`；重生页 `drifted = !f \|\| hasFrameDrifted(...)` |
| 本地起算时刻缺值时的回退写法不同 | 回退留在页面：分镜页回退到页面时钟，重生页回退到墙钟并在仍等待时回填 ref |
| 受理时的页面簿记不同（重生页另记 committed 起点） | 靠 `decision.accepted` 标记，由各页在副作用段执行 |

**helper 合并**（`regenTrack.ts` / `previewAll.ts`）。新增并导出 `isTerminalOfRound(terminal, frameAt, anchor)`：`terminal` 为假 → 不结案；无锚点或帧无时间戳 → 任一终态即结案；否则 `terminalAt >= anchor`。`isPreviewResolved` 与 `isRegenResolved` 改为委托（签名不变，各自的 node 用例 40 / 33 条原样通过）。`REGEN_TIMEOUT_MS` 与 `isRegenTimedOut` 删除——两者与 `PREVIEW_TIMEOUT_MS` / `isPreviewTimedOut` 取值相同（300 秒）、比较符相同，纯函数里只留一份。

## RED / GREEN 记录

| 步 | 命令 | 结果 |
|---|---|---|
| 1 node 用例先落 | `pnpm exec vitest run tests/unit/core/video-gen/roundSettle.test.ts` | RED：`Cannot find package '@/core/video-gen/roundSettle'` |
| 2 纯函数落地 | 三个 node 文件一起跑 | `Tests 2 failed \| 103 passed (105)`——30 条判定用例首跑全绿；红的两条是「两页只经 `decideRoundStep` 判定」的 import 级断言（页面此时还没改，预期中） |
| 3 分镜页改写 | `pnpm exec vitest run tests/unit/core/video-gen tests/unit/components/workspace/video-gen` | `742 passed \| 27 failed`——分镜页 dom 27 / 2 / 2 与分镜页 import 级断言全绿；重生页 26 条因 `isRegenTimedOut is not a function` 红 + 重生页 import 级断言 1 条红（Step 4 之前预期中的中间态） |
| 4 重生页改写 | 同上 | `Test Files 91 passed (91)` / `Tests 769 passed (769)` = 基线 90 文件 / 738 条 − 被删 helper 的 1 条 + 新增 32 条 |

「首跑全绿」对纯重构是预期结果：期望值照抄的是现状代码，实现是现状代码的逐行搬运。守卫的效力不靠首跑红，靠下面的变异。

## 变异记录（临时改坏 → 跑红 → 按字节还原；未进提交）

驱动脚本对每个变异点先校验锚点唯一，改完跑 `roundSettle` / `regenTrack` / `previewAll` 三个 node 文件，再按字节还原。首跑 13 点直接杀死；5 点首跑结论是 PARTIAL（M2 / M3 / M15 / M17 / M18），订正后全部重跑——见本节末。

| 变异 | 改坏什么 | 最终结果 |
|---|---|---|
| M1 | 去掉漂移判定 | KILLED，1 条红 |
| M2 | 受理判据 `at > base` 改成 `>=` | KILLED，2 条红（判定用例「终态时间戳等于点击基线」+ `regenTrack` 自己的用例） |
| M3 | 闸门未受理一律当作旧后端指纹变化、解除闸门 | KILLED，14 条红 |
| M4 | 闸门内不再因指纹变化解除 | KILLED，1 条红 |
| M5 | 超时与到期的先后对调 | KILLED，2 条红 |
| M6 | 到期判定 ⓑ「有回读在途 → 继续等」去掉 | KILLED，1 条红 |
| M7 | 30 秒硬上限去掉 | KILLED，3 条红 |
| M8 | 回读限频去掉 | KILLED，2 条红 |
| M9 | 受理后不继续往下判（受理完直接 `wait`） | KILLED，5 条红 |
| M10 | 受理后不把锚点换成这次读到的时间戳 | KILLED，1 条红 |
| M11 | 结案不认 `legacyTerminal` | KILLED，4 条红 |
| M12 | 重生页误认 `legacyTerminal`（缺省当真） | KILLED，13 条红 |
| M13 | `awaiting` 不看（闸门等待里与第 5 步都不看） | KILLED，2 条红 |
| M14 | `frame` 为 undefined 时直接返回 `wait` | KILLED，1 条红 |
| M15 | 结案比较 `>=` 改成 `>` | KILLED，10 条红（判定用例 7 + 两个既有 helper 自己的用例 3） |
| M16 | 旧后端指纹腿挪到按锚点结案之前 | KILLED，2 条红 |
| M17 | 超时 `>` 改成 `>=`（恰好 300 秒也算超时） | KILLED，2 条红 |
| M18 | 结案不看锚点（任一终态即结案） | KILLED，5 条红（判定用例 2 + 两个既有 helper 自己的用例 3） |

重跑与订正的来历：

- **M3 首版是无效变异**（改法造成语法错误，用例根本没加载，显示 `no tests`）——换成能编译的写法后 14 条红。
- **M2 / M15 / M18 首跑「未红」的是对拍用例**（「结案判据与两个既有 helper 逐例一致」）：它们改的是三个 helper 共用的判据，对拍两边一起变，按构造不会红。这类取值由直接断言钉住——M2 由用例 4、M15 由用例 3 / 6 / 8 / 18 / 21 / 25 / 28、M18 由用例 19 / 21 杀死，另有两个既有 helper 自己的 node 用例。
- **M17 暴露了用例 30 的一个缺口**：它与 `isPreviewTimedOut` 对拍 + 显式断言，但没有自己钉住边界取值，改共用判据时不红。补了一条「恰好 300 秒不算超时」后重跑，用例 23 + 30 两条红。

还原后核对：`git diff --stat` 与变异前一致，两个目录 `769 / 769` 全绿。

评审第 1 轮后追加 **M19（穷举检查）**，见「评审处置」。

## 剩余重复与共享 hook 的评估

本批只收「判定」。两页仍各有一份的是**有状态的管道**（行号为本批提交后的文件，两页归一化名字后比较）：

| 重复项 | 分镜页 `video-gen-storyboard.tsx` | 重生页 `video-gen-detail.tsx` | 差异 |
|---|---|---|---|
| `dropXxxGate` | 800–804 | 280–284 | 仅名字 |
| 5 秒 tick + 卸载清理 | 877–889 | 598–609 | 仅「活跃条件」（`previewPending.size > 0 \|\| bulkPreviewActive` vs `regenPending.size > 0`） |
| `nudgeXxxConfirmRead` | 925–938 | 419–431 | 仅名字与形参名（代码行归一化后逐行相同） |
| `handleXxxUnconfirmed` | 941–963 | 435–458 | 仅「是否仍跟踪」一句（`previewStartedAtRef.has(i)` vs `isRegenTracked(i) && regenPending.has(i)`） |
| 202 受理处理器里「`started_at` 非空才写锚点并解除闸门」 | 908–918 | 347–381 | 重生页处理器另有 committed 起点等页面簿记；这两行判定各一份 |

前四段可机械搬迁的管道分镜页 55 行、重生页 54 行（含注释）。另有 `trackXxx`（810–842 / 291–325）、结案收口 `settlePreview` / `forgetRegen`（845–858 / 328–342）形似但清的字段不同，不算逐行重复。

**评估结论：默认不做共享 hook。** 理由：

1. **收益小**：抽成 `useAcceptGate({ refetch, active, isTracked, … })` 估算净省不足 40 行（两页各删约 55 行，hook 本体约 60 行，两处调用约 12 行）。
2. **代价落在只有 dom 用例和 E2E 守着的地方**：要共享就得把闸门表 / 定时器表 / 时钟的所有权搬进 hook，牵动点击登记、结案收口、202 受理、开窗、回读——正是本批 ban 掉的那一圈。
3. **本批要解决的问题已经解决**：「同一修法只落到一页」出在判定顺序上（D5），现在判定只有一份定义、能在 node 层列表驱动地测；剩下的重复是形状相同的状态接线，两页各自的 dom 用例（27 + 21 条）钉着接线行为。
4. **触发条件**：再出现「同一修法只落到一页」的管道缺陷，或出现第三个需要同款受理闸门的页面（如课程分镜页接入预览）时再立项。

已按此改写 `docs/findings-backlog.md` 的对应条目。

## 执行中做的裁决

- **`RoundDecision` 不带 `failed`**（计划的目标草图里有）：失败 / 成功文案的分支属于页面副作用段，按「副作用段逐行不动」留在两页原处；放进 decision 只会成为一个没人读的字段。
- **变异 18 点而非计划的「约 13 点」**：实现时把闸门内的三个返回点（等待 / 超时 / 到期）与两个受理后行为拆成了独立变异点。
- **backlog 改写放在本 PR 内**，不是计划写的「第一步合入后」：本批只有一步，合入时剩余重复已经定型，同批落账更不易蒸发。
- **主 clone 本地 `main` 的同步放在合入之后做**：沿用上一批的办法（不 stash，先备份，核对与用户未提交文件的交集）。

## 本地 E2E 的偶发失败与对照

同一提交上的本地全套 E2E 一共跑了五遍，如实记录：

| 遍 | 条件 | 结果 | 失败项 |
|---|---|---|---|
| 1 | 单套（与前端单测 / `make check` / 后端全量并行） | 249 过 / 3 跳过 / 1 败 | `video-assets.spec.ts:437` |
| 2 | 单套 | 246 过 / 3 跳过 / 4 败 | `agent-new-chat-guide.spec.ts:361 / :1236 / :1327`（backlog 已登记的偶发）+ `video-gen-frame-visual-isolation.spec.ts:243` |
| 3 | 单套 | 248 过 / 3 跳过 / 2 败 | `agent-new-chat-guide.spec.ts:361`、`agent-showcase-style-workflow.spec.ts:262`（均已登记的偶发） |
| 4 | 单套 | 250 过 / 3 跳过 / 0 败，exit 0 | — |
| 5 | 与基线那套同时跑（机器过载，各 14.5 分钟） | 229 过 / 3 跳过 / 21 败 | 全部是 30 秒测试超时 / 页面被关 / 5 秒导航超时一类（mock 网关报 `ECONNRESET`）；同条件下基线 232 过 / 18 败，失败集合随机错开、类型相同，`video-gen-frame-regen.spec.ts:135` 两边同样失败 |

**`video-assets.spec.ts:437`——既有竞态，非本批引入。** 签名是收到 `["POST","PUT"]`、缺 `DELETE`，基线那套以同一签名复现。成因：删除按钮是 `AlertDialogAction`，点击即关闭弹窗，「已保存项目」随之离开 DOM，`toHaveCount(0)` 在 DELETE 请求到达 mock 服务端之前就能成立，紧接着的同步断言读到尚未追加的 `api.projectRequests`。该用例只访问列表路由，不挂载本批改的两个页面。隔离重跑 `pnpm exec playwright test tests/e2e/video-assets.spec.ts:437 --repeat-each=5` → `5 passed (30.6s)`。已登记 backlog，未改。

**`video-gen-frame-visual-isolation.spec.ts:243`——在本批改动的链路上，单独查过。**

- **现象**：等「帧 N 画面已更新」15 秒未到。本分支两次失败的现场快照（Playwright `error-context`）是同一形态——第 2 遍整套的第二轮等「帧 13」时，面板停在「帧 10」并提示「该镜正在重新生成」；定向重复的第三轮等「帧 15」时，面板停在「帧 13」。帧条上已完成的帧带「已修改，待重新合成」标记，目标帧没有任何在途标记。即**上一轮的结案正常完成（提示 + 标记都在），出问题的是「点帧条选新帧 → 点重生画面」这一步：选帧没有生效，重生发给了上一帧**（其后 48 次重复里的 4 次也是这个形态，见下面的现场对照）。
- **与结案判定的关系**：选中帧由帧条的 `onClick → onSelect → setSelectedFrame` 写，重生请求按面板的选中帧发，这两处本批都没碰。
- **测试侧的两处竞态**（都能造成这种现场或同类超时）：① `clickFrame` 用 `item.click({ force: true })` 点帧条，之后只等「重生画面」可见，不确认面板已切到目标帧；② 等「已受理」用 `getByText(ACCEPTED).first()`，上一轮的同款提示还在时立即通过，终态可能先于本轮 POST 入队、被 mock 的 POST 处理清掉。
- **基线对照**（基线 = `919f240e` 的 `frontend/` 经 `git archive` 导出到 `/tmp`，`E2E_PORT=3207`，与本分支同时跑、负载条件相同）：

  | 对照（两 lane 同时跑，负载条件相同） | 基线 `919f240e` | 本分支 `213ce1c8` |
  |---|---|---|
  | 整套 1 遍（机器过载，各 14.5 分钟） | 232 过 / 18 败，本用例通过 | 229 过 / 21 败，本用例通过 |
  | 本用例定向重复 12 次 | 11 过 / 1 败（败因是该 lane 首个用例的页面加载 10 秒超时，不是本形态） | 11 过 / 1 败（本形态） |
  | 本用例定向重复 48 次 | 40 过 / 8 败，8 次全是本形态 | 43 过 / 5 败，4 次本形态 + 1 次等「已受理」5 秒未到 |
  | 本形态累计 | 8 / 61 次 | 6 / 65 次 |

  命令：`pnpm exec playwright test tests/e2e/video-gen-frame-visual-isolation.spec.ts:243 --repeat-each=12 --workers=4` 与 `--repeat-each=48 --workers=4 --trace retain-on-failure`（本分支）→ `11 passed (2.5m)` / `1 failed` 与 `43 passed (9.3m)` / `5 failed`；基线同命令（`E2E_PORT=3207`）→ `11 passed (2.5m)` / `1 failed` 与 `40 passed (9.5m)` / `8 failed`。

- **现场对照**（失败现场快照里面板停在哪一帧、哪一帧在「正在重新生成」）：

  | 现场 | 基线（8 次） | 本分支（4 次） |
  |---|---|---|
  | 停在**上一帧**（点击没有生效） | 5（等帧 13 时停在帧 10、等帧 15 时停在帧 13） | 4（同左） |
  | 停在**相邻帧**（点帧 13 落到帧 12、点帧 20 落到帧 19） | 2 | 0 |
  | 停在**分组首帧**（点帧 15 落到上方的分组彩条，选中帧 9） | 1 | 0 |

- **结论**：同一失败形态在基线上的出现率不低于本分支（8 / 61 对 6 / 65），而且基线现场里「点击落点错了」的变体更齐全（相邻帧、分组彩条都出现过）——这是既有的测试侧竞态，不是本批引入。本批没有改这条用例，已登记 backlog。本分支另有 1 次是第 1 轮等「已受理」5 秒未到（帧 10 已在重新生成，提示的可见性超时），同属提示时序类偶发。
- **证据的限度**：`--trace retain-on-failure` 留下的 `trace.zip` 没有收尾（缺中央目录，两个 lane 并发时浏览器上下文的 trace 没有落盘），没能从中读出失败那一次点击的坐标与 POST 请求体；「重生发给了哪一帧」依据的是失败现场快照里面板的标题与「该镜正在重新生成」提示。

## 评审处置

规则：只修第 1 轮；第 2 轮起仅 `high` 必修，`medium` 顺手修或登记 backlog，`low` 批量登记；处置全部留痕。

**第 1 轮**（head `93716b65`，CI 六项全部 SUCCESS：AI Code Review / Lint Check / Frontend Unit Tests / Quick Checks / E2E Tests / perf-budgets）：`OpenCodeReview found 1 issue(s)`，无 `high` / `medium`，1 条 `low`（maintainability）——**已修**。

- **发现**：重生页的 `switch (decision.action)` 以 `default: break` 收尾；`RoundAction` 是封闭联合类型，将来 `decideRoundStep` 新增动作而页面没接时会被静默吞掉（等下一拍、难排查）。建议改成由编译器保证的穷举，两页统一。
- **处置**：两页统一加 `never` 穷举检查（`default: { const _exhaustive: never = decision.action; return _exhaustive; }`）。重生页把到得了 `switch` 且这一拍不做事的动作显式列出（`legacy-update` / `wait`），`default` 只承接穷举检查；分镜页原本已列全七个 case（各自 `continue`），只追加带穷举检查的 `default`。运行时行为不变。
- **守卫钉进 node 用例**：`roundSettle.test.ts` 的「验收」块新增两条源码级断言（两页各一条），先红（`Tests 2 failed | 32 passed (34)`）后绿。
- **变异验证（M19）**：给 `RoundAction` 临时加一个新动作 → `pnpm exec tsc --noEmit` 两页各报一条 `TS2322: Type '"zzz-new-action"' is not assignable to type 'never'`（detail 754 / storyboard 1177）；按字节还原后 tsc exit 0。
- 第 1 轮没有婉拒项、没有登记 backlog 的评审项。

**第 2 轮**（head `6464cfec`，CI 六项再次全部 SUCCESS）：仍是 1 条 `low`（maintainability），无 `high` / `medium`——**不修，登记 backlog**（第 2 轮起仅 `high` 必修）。

- **发现**：「何为终态（`done` / `error`）」的投影在 `isRegenResolved`、`isPreviewResolved`、`decideRoundStep` 各写一份；本批统一的是「判代」（`isTerminalOfRound`），终态判定没有统一。后端若新增终态（如 cancelled）要同时改三处，容易漏。建议抽 `isTerminalState(state)`，或让 `isTerminalOfRound` 直接收 state。
- **不修的理由**：等级为 `low`，且三处投影并不等价——分镜页多一条 `preview_error` 兜底腿（页面投影成 `legacyTerminal` 传给纯函数），要合并成一个判据得先把这条差异理清，不是机械替换。已登记 `docs/findings-backlog.md`，并在 PR #98 留处置评论。

## 验收记录

- 基线（开工前，`919f240e`）`pnpm exec vitest run tests/unit/core/video-gen tests/unit/components/workspace/video-gen` → `90 文件 / 738 条`；直接驱动两页结案 effect 的五份安全网文件 27 / 21 / 6 / 2 / 2 条
- node 终态 `pnpm exec vitest run tests/unit/core/video-gen/roundSettle.test.ts tests/unit/core/video-gen/regenTrack.test.ts tests/unit/core/video-gen/previewAll.test.ts` → `105 passed`（32 / 33 / 40）；评审第 1 轮后 → `107 passed`（34 / 33 / 40）
- 两目录终态 `pnpm exec vitest run tests/unit/core/video-gen tests/unit/components/workspace/video-gen` → `Test Files 91 passed (91)` / `Tests 769 passed (769)`
- 既有 dom 测试文件一行未改 `git diff --stat 919f240e HEAD -- 'frontend/src/**/*.dom.test.tsx' 'frontend/tests/**/*.dom.test.tsx'` → 空输出；全部测试文件的改动 `git diff --stat 919f240e HEAD -- frontend/tests frontend/src | grep -E 'test\.(ts|tsx)'` → 只有 `regenTrack.test.ts \| 7 -` 与新增的 `roundSettle.test.ts`
- 变异 18 点 → 全部 KILLED（见「变异记录」）；还原后 `769 / 769`
- 类型检查走 `pnpm check` 里的 `tsc --noEmit` → exit 0；改动文件 `pnpm exec eslint --ext .ts,.tsx <7 个改动文件>` → `✖ 26 problems (0 errors, 26 warnings)`，exit 0（warning 全是两页存量的未用 import）；`pnpm exec prettier --check <同 7 个文件>` → `All matched files use Prettier code style!`
- 后端 `cd backend && make lint`（后台）→ `All checks passed!` / `1380 files already formatted`，exit 0
- 后端全量 `cd backend && CI=true PYTHONPATH=. uv run pytest tests/ -q -n auto --dist loadfile`（后台，即 `make test` 的命令）→ `11180 passed, 108 skipped, 571 warnings in 262.35s (0:04:22)`，exit 0（本批无后端改动）
- 前端 `pnpm check`（后台）→ exit 0（eslint `✖ 120 problems (0 errors, 120 warnings)`，均为存量；`All matched files use Prettier code style!`）
- 前端 `pnpm test`（后台）→ `Test Files 332 passed (332)` / `Tests 2734 passed (2734)`（基线 331 / 2703 + 本批 1 文件 / 净 31 条）
- 前端 `make check`（后台）→ exit 0（knip 只有既有的 `Configuration hints (1)`、无未使用导出；`i18n key 存活检测通过：829 个叶子全活。`）
- 本地全套 E2E（同一提交，后台）`cd frontend && pnpm exec playwright test`，单套独跑四遍 → 第 1 遍 `249 passed (4.8m)` / `1 failed`；第 2 遍 `246 passed (5.1m)` / `4 failed`；第 3 遍 `248 passed (4.5m)` / `2 failed`；第 4 遍 `250 passed (3.9m)` / `3 skipped` / `0 failed`，exit 0。失败项、归因与基线对照见「本地 E2E 的偶发失败与对照」
- 双 lane 过载对照（基线 `919f240e` 与本分支同时各跑一套）→ 本分支 `229 passed` / `21 failed`；基线 `232 passed` / `18 failed`（全部是超时类）
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过（…）`，exit 0
- 根 `make check`（后台）→ exit 0（ruff `All checks passed!` / `1380 files already formatted`；eslint `✖ 120 problems (0 errors, 120 warnings)`，均为存量；`All matched files use Prettier code style!`；knip 只有既有的 `Configuration hints (1)`；`i18n key 存活检测通过：829 个叶子全活。`）
- PR #98 CI，首次推送（head `93716b65`）→ 6 项全部 `COMPLETED/SUCCESS`（`review` / `e2e-tests` / `frontend-unit-tests` / `lint-frontend` / `quick-checks` / `perf-budgets`）
- 评审第 1 轮修复后（本地）`pnpm exec vitest run tests/unit/core/video-gen tests/unit/components/workspace/video-gen` → `Test Files 91 passed (91)` / `Tests 771 passed (771)`（769 + 两条穷举守卫断言）；`pnpm exec tsc --noEmit` → exit 0；变异 M19 → 两页各 1 条 `TS2322`，KILLED
- 评审第 1 轮修复后的前端门禁（后台）`pnpm check` → exit 0（eslint `✖ 120 problems (0 errors, 120 warnings)`，均为存量）；`pnpm test` → `Test Files 332 passed (332)` / `Tests 2736 passed (2736)`（2734 + 两条穷举守卫断言）；`make check` → exit 0（knip 只有既有的 `Configuration hints (1)`；`i18n key 存活检测通过：829 个叶子全活。`）
- PR #98 CI，评审处置后的一次推送（head `6464cfec`）→ 6 项全部 `COMPLETED/SUCCESS`（`review` / `e2e-tests` / `frontend-unit-tests` / `lint-frontend` / `quick-checks` / `perf-budgets`）；合入后 main 的树与该 head 完全一致（`git rev-parse 6464cfec^{tree}` = `git rev-parse origin/main^{tree}`）

## 未验证边界

- **未部署、未调用付费 API、未跑 live**。「行为零变化」的证据 = 既有 dom 用例（58 条，直接驱动两页结案 effect）原样全绿 + 变异 18 点 + 本地全套 E2E（独跑四遍：第 4 遍 `250 passed / 0 failed`，其余三遍的失败项逐条归因为既有偶发，其中在改动链路上的 `video-gen-frame-visual-isolation.spec.ts:243` 与基线做过同负载对照）；没有在真实后端上手工点过。
- **本地 E2E 有两条既有偶发用例，本批未改**（`video-assets.spec.ts:437`、`video-gen-frame-visual-isolation.spec.ts:243`，都是测试侧竞态，已登记 backlog）：它们在并发负载下才明显触发，PR 的 CI 是单 worker + 重试 2 次。
- **两页「分镜数据未加载」时的口径差异没有对齐**（分镜页仍走阶梯、重生页整个 effect 不跑）：本批用输入如实表达，不改行为；对齐前要先定口径，见 backlog 对应条目。
- **202 受理处理器里的两行判定没有并入纯函数**（在结案 effect 之外，属于 POST 响应处理）：两页各一份，已在 backlog 的剩余重复表里登记。
- **对拍用例不守共用判据的取值**（见「变异记录」）：`isTerminalOfRound` / 超时 / 受理三个比较符的取值由直接断言钉住，今后给对拍用例加断言时要同时有直接断言。
- **页面接线里 `gate.nudgedAt = now` 的限频没有 dom 用例**（上一批已登记 backlog，本批未动）。
