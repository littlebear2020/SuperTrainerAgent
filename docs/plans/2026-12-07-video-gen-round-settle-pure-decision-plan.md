# Video-gen 分镜 / 重生两页的结案判定抽成纯函数（round-settle）

> **状态**：已执行（2026-12-07；用户授权后由 zcode 单执行者执行，worktree `SuperTrainerAgent-round-settle`、分支 `round-settle-pure-decision` → main，PR #98（rebase 合入，main `a3c743c1..c05a9d2b`）；未部署、未调用付费 API、未跑 live）。**changelog**：`docs/changelog/changelog-2026-12-07-video-gen-round-settle-pure-decision.md`。本文件执行前未入库（主 clone 里是未跟踪的 pending 草稿），随本批入库。
> **定稿记录**（r2 定稿时状态头的原文，留作来历）：来源：加固批（`docs/plans/2026-12-07-video-gen-preview-round-hardening-plan.md`）收尾后的评审复核第 3 条——两页闸门逻辑重复已经开始付代价（评审第 1 轮的 high「重生页 D5 失效」就是同一个修法只落到了一页）；该计划 §10.6 当时以「最小改动优先」推迟，批次已收尾，现在提上来。r2 = r1 起草后对照代码逐行自审，加上用户转述的外部评审意见逐条核实后修订（node 用例带现状指针、`awaiting=false` 单列、验收按职责划线、共享 hook 不立项、与 PR #97 串行）。起草基线：main `919f240e`（PR #97 合入后；本计划引用的行号与基线条数都在这个 commit 上核实、实测）。
> **TL;DR**：分镜页（预览）与重生页（重生）的结案 effect 里各有一份近乎逐行的单帧判定阶梯（漂移 → 受理闸门 → 按锚点结案 → 旧后端指纹 → 超时 / 确认期限），只能靠 dom 用例守，每加一个分支都要写一条 dom、改两处。本计划把「这一帧此刻该做什么」抽成一个纯函数 `decideRoundStep(input) → decision`，两页的 effect 只保留副作用（写 ref、弹 toast、触发回读）。
> **关键决策**：① **行为零变化**——既有 dom 用例与 E2E 一行不改、必须原样全绿（直接驱动两页结案 effect 的五份共 58 条，见验收表）；node 用例的期望值**照抄现状代码**，每条带「现状指针」，不照计划散文写。② 页面差异（分镜页的旧后端指纹腿、重生页「超时后继续跟到终态」）用**输入**表达，不做成两套分支。③ **共享 hook 不立项**：第一步合入后两页剩下的重复只有有状态的管道与页面簿记，用实际 diff 评估，默认不做。④ **与 PR #97 串行**：#97 已于 2026-12-07 合入（`919f240e`），串行前提已满足；开工时若 main 又有前进，按 Step 0 重跑漂移复核与基线实测。
> **影响面**：新增 `frontend/src/core/video-gen/roundSettle.ts`（纯函数）+ node 用例；改 `video-gen-storyboard.tsx`、`video-gen-detail.tsx` 两个结案 effect；`regenTrack.ts` / `previewAll.ts` 只做「两个结案 helper 委托到同一内部判据、删冗余超时 helper」。不动 hook 契约、不动后端、不改 config、不部署。
> **风险定级**：中等。动的是两页最核心的结案链路，但属于纯重构：判定的输入输出都能在 node 层列表驱动测试，dom 用例是行为不变的外部证据。

**Goal**：让「这一帧此刻该做什么」只在一处定义、能在 node 层被完整测试，同时保持两页对用户完全一样。

**Architecture**：

- **现状**。分镜页结案 effect（`video-gen-storyboard.tsx` 的 `previewClock` effect，单帧阶梯在其前半段）与重生页结案 effect（`video-gen-detail.tsx` 的 `regenClock` effect）各自内联了同一套阶梯，顺序一致。下文用简称指位置：**S** = 分镜页结案 effect，**D** = 重生页结案 effect，**RT** = `regenTrack.ts`，**PA** = `previewAll.ts`（行号以基线 commit 为准，Step 0 漂移复核时若已位移，按函数名重新定位）。

  | 步 | 分镜页（预览） | 重生页（重生） | 共用 helper |
  |---|---|---|---|
  | 0 | 数据未加载（`frames` 为 undefined）仍逐帧走下面的阶梯，此时帧为 undefined | 数据未加载时整个 effect 不跑（`if (!frames) return;`） | — |
  | 1 | 数据已加载且帧消失 / 漂移 → 静默收口 | 帧消失 / 漂移 → 静默遗忘 | `hasFrameDrifted` |
  | 2 | 闸门在位：受理 → 写锚点、解除闸门；旧后端指纹 → 解除闸门；否则超时 / 到期判定 / 等待 | 闸门在位：受理 → 写锚点、解除闸门、记 committed 起点；否则 gated | `isAcceptedAfterBaseline`、`confirmDeadlineVerdict`、`shouldNudgeConfirmRead` |
  | 3 | 按锚点结案（done / error / `preview_error` 兜底） | 按锚点结案（done / error） | `isPreviewResolved` / `isRegenResolved` |
  | 4 | 旧后端指纹腿 → 结案 + 页面级提示一次 | 无 | `isLegacyBackendPreviewUpdate` |
  | 5 | 5 分钟超时 → 释放并提示 | 5 分钟超时 → 转为 timedOut 跟踪并提示 | `isPreviewTimedOut` / `isRegenTimedOut`（同为 300 秒） |

  两页的差别共五处，全部能用**输入**或留在页面的簿记表达（见下方「页面差异如何进输入」）：分镜页有旧后端指纹腿（步骤 2b 与步骤 4）；重生页超时后不释放、继续跟到服务端终态（所以步骤 5 对它是「转换跟踪状态」而不是「收口」，且已超时转换的帧不再计时）；重生页在受理时额外记画面提交起点；数据未加载时分镜页仍逐帧走阶梯（帧为 undefined）而重生页整个 effect 不跑；本地起算时刻缺值时的回退两页写法不同。其余判据、顺序、超时常量完全一致。

- **目标**。新增纯函数模块 `frontend/src/core/video-gen/roundSettle.ts`：

  ```ts
  /** 一帧在本轮次上的归一视图——由页面从帧字段投影，两页字段名不同但形状相同。 */
  export type RoundFrame = {
    state?: string | null;   // preview_state / regen_state
    at?: string | null;      // preview_state_at / regen_state_at
    legacyTerminal?: boolean; // 仅分镜页：!!preview_error（批量 / 存量兜底终态）
  };

  export type RoundStepInput = {
    frame: RoundFrame | undefined;      // undefined 只在分镜页数据未加载时出现（帧消失 / 漂移由 drifted 表达，两页都不会把「已加载但查不到帧」交给纯函数）
    drifted: boolean;                   // 页面先用 hasFrameDrifted 算好传入（数据未加载时为 false）
    anchor: string | null | undefined;  // 当前锚点（无 = 尚未有本轮服务端时间戳）
    gate: AcceptGate | undefined;       // 受理闸门（点击即武装；202 带时间戳时解除）
    startedAt: number;                  // 本地起算时刻（必填）：页面按各自现状算好传入，回退口径不进纯函数
    awaiting: boolean;                  // 仍在等待中：分镜页恒真；重生页 = 在 pending 里（已超时转换的帧为 false）
    readInFlight: boolean;              // 此刻是否有回读在途
    now: number;                        // 页面时钟
    legacyUpdated?: boolean;            // 仅分镜页：isLegacyBackendPreviewUpdate 的结果；不传 = 没有这条腿
  };

  export type RoundAction =
    | "drift"          // 帧消失 / 漂移 → 静默收口
    | "timeout"        // 5 分钟兜底（分镜页：释放并提示；重生页：转 timedOut 跟踪并提示）
    | "undelivered"    // 确认期限到期判未送达
    | "nudge"          // 触发一次回读（限频判定在纯函数内；gate.nudgedAt 由页面写）
    | "resolved"       // 按锚点结案
    | "legacy-update"  // 旧后端已写回新图（仅分镜页）
    | "wait";

  export type RoundDecision = {
    action: RoundAction;
    failed: boolean;                      // action === "resolved" 时：终态是否失败（分镜页 = preview_state 为 error 或 legacyTerminal；重生页 = regen_state 为 error）
    accepted?: true;                      // 本次判定受理了闸门 → 页面解除闸门、写锚点（分镜页 `preview_state_at ?? null`、重生页 `regen_state_at ?? undefined`；重生页另记 committed 起点）
    gateReleased?: boolean;               // 闸门因旧后端指纹腿解除 → 页面只解除闸门、不改锚点
  };

  export function decideRoundStep(input: RoundStepInput): RoundDecision;
  ```

  判定顺序（与两页现状逐步对应，受理后**在同一次调用里继续往下判**，保持「闸门受理时已是终态则立刻结案」的现有行为）：

  1. `drifted` → `drift`。
  2. 闸门在位：
     - `isAcceptedAfterBaseline(frame, gate.baselineAt)` → 记 `accepted`、把锚点换成 `frame?.at ?? null`，继续第 3 步；
     - 否则 `legacyUpdated` → 记 `gateReleased`，继续第 3 步（锚点不变）；
     - 否则（闸门等待中）：`awaiting` 为假（重生页已做过本地超时转换的帧）→ `wait`；已超 5 分钟 → `timeout`；闸门带期限 → `confirmDeadlineVerdict` 判 `undelivered`，`shouldNudgeConfirmRead` 判 `nudge`；其余 → `wait`。**超时先于到期判定**，与两页现状一致。
  3. 按锚点结案（终态 = done / error / `legacyTerminal`；无锚点或帧无时间戳 → 任一终态）→ `resolved`。
  4. `legacyUpdated` → `legacy-update`。
  5. `awaiting` 且已超 5 分钟 → `timeout`。
  6. `wait`。

  **页面差异如何进输入**（逐项对照现状，保证零行为变化）：

  - `startedAt`：分镜页传 `previewStartedAtRef.get(idx) ?? now`（页面时钟）；重生页传 `regenSeenAtRef.get(idx) ?? Date.now()`（墙钟）。回填 ref 的动作留在组件，且**只对 `awaiting` 为真、本次判定不是 `drift` / `resolved` 的帧**做——现状里它在结案判定之后、`!pending → continue` 之后（D 712–715），已超时转换的帧不会被重新写回 seenAt；提前到调用前无条件回填是行为变化。
  - `nudge`：`gate.nudgedAt = now` 由页面在该分支里写，再调回读函数；纯函数不改任何输入。
  - `legacyUpdated`：分镜页传 `isLegacyBackendPreviewUpdate(previewBaselineRef.get(idx), f)`，重生页不传。它是纯函数，每帧每拍算一次即可（现状在闸门分支与第 4 步各算一次，结果相同）。
  - 数据未加载：重生页 effect 开头的 `if (!frames) return;` **留在组件里**，这种状态下不调用纯函数；分镜页现状不返回，仍以 `frame: undefined` 走完整阶梯——闸门等待分支照跑 5 分钟超时与到期判定（可能提示「超时」/「未送达」），无闸门时只受 5 分钟超时约束。纯函数对 `frame: undefined` 必须复刻这一行为。两页在这点上的口径差异是 backlog 条目（对齐前要先定口径），本批不碰。

- **两页 effect 改成**：投影输入 → `decideRoundStep` → `switch (decision.action)` 执行副作用。留在组件里的东西：ref 的读写、toast 文案、`settlePreview` / `forgetRegen` / `releaseRegen`、重生页受理时的 committed 起点补记与超时转换的簿记、回读触发函数、分镜页 effect 后半段的批量预览逻辑与重生页的「首见 running」自动跟踪 effect（都不在本次抽取范围）。

- **第一步合入后剩余的重复**（合入后评估共享 hook 时看这张表；默认不做）。把结案判定抽走之后，两页还各有一份的东西如下——比「闸门表 + 定时器 + 开窗 / 回读」多几项，且不全是无状态的管道：

  | 类别 | 两页各自的实现 | 性质 |
  |---|---|---|
  | 闸门表、期限定时器表、本地时钟、`dropXxxGate`、5 秒 tick effect、卸载清理 | 分镜页文件 790–807、881–892；重生页文件 268–288、603–614 | 近乎逐行相同的有状态管道 |
  | `nudgeXxxConfirmRead`（回读 + 记 `readDoneAt` + 时钟单调推进） | 分镜页文件 928–941；重生页文件 423–435 | 逐行相同，仅名字不同 |
  | `handleXxxUnconfirmed`（开窗：补 10 秒期限 + 定时器 + 开窗回读） | 分镜页文件 944–966；重生页文件 439–462 | 相同，仅「是否仍跟踪」的判据不同（分镜页看 startedAt 表；重生页还要求在 pending 里） |
  | `trackXxx`（点击登记 + 记点击基线 / 快照 + 武装闸门 + 乐观清空） | 分镜页文件 813–845；重生页文件 295–329 | 形似但清的字段不同 |
  | 结案收口 `settlePreview` / `forgetRegen` | 分镜页文件 848–861；重生页文件 332–346 | 清的 ref 不同 |
  | 202 受理处理器 | 分镜页文件 911–921；重生页文件 351–385 | **含一处两行判定**（`started_at` 非空才写锚点并解除闸门；为空则保留闸门、不写锚点、不设期限）两页各一份；重生页另有 committed 起点簿记。它在结案 effect 之外，本批不覆盖 |

  评估口径：前三行是可以机械搬迁的管道，后三行带页面簿记。抽 hook 的收益 = 少一份前三行的样板；风险 = 定时器清理、两层 ref 的读写时序、`refetch` 稳定引用这些生命周期细节——而两页合计 58 条 dom 用例 + E2E 守着现状。除非再次出现「同一修法只落到一页」的缺陷（届时按缺陷批处理），否则不做预防性重构。

**改动清单**

- [x] **Step 0：开工（串行前提）。** ① 串行前提：PR #97（回调契约）须已合入 main——两者的改动只在测试文件上相邻，等一等省一次 rebase。**已满足**（#97 于 2026-12-07 合入，`919f240e`）。② 从当时的 main 开 worktree；若 main 在起草基线 `919f240e` 之后又有前进，把状态头的起草基线更新为开工时的 commit，并重做 ③④；`make install` 并确认 pre-commit / pre-push 两阶段钩子都在。③ 漂移复核：对照本计划引用的行号与判定顺序重读两页结案 effect（S / D），有变化先回计划侧改计划，不边做边改口径。④ 记录基线条数：两个目录（`tests/unit/core/video-gen` + `tests/unit/components/workspace/video-gen`）的全量文件数 / 用例数，以及五份安全网文件各自的条数，作为 Step 5「一行未改」的对照——#97 改了 `video-gen-detail-regen-confirm.dom.test.tsx` 的接线用例写法（条数不变）并新增了契约用例文件，基线必须按 #97 合入后的 main 实测。起草时已在 `919f240e` 上测过一次：两个目录 90 文件 / 738 条；五份安全网文件 27 / 21 / 6 / 2 / 2（#97 只改了确认窗文件里接线用例的写法，条数不变）。
- [x] **Step 1：先写 node 用例**（列表驱动；此时 `roundSettle.ts` 还不存在 → 红）。**每条用例的期望值照「现状指针」那几行代码的条件与先后来写，不照本计划的散文写**——写的时候打开那段代码核对，评审时按指针逐条打回。dom 用例简称：分镜页 = `preview-sync-409-release.dom.test.tsx`，重生页确认窗 = `video-gen-detail-regen-confirm.dom.test.tsx`，重生页释放 = `video-gen-detail-regen-release.dom.test.tsx`，旧后端 = `legacy-preview-backend-wiring.dom.test.tsx`；「RT node / PA node」= `regenTrack.test.ts` / `previewAll.test.ts`。

  **1a. 主表**

  | # | 期望 | 现状指针 | 已有守卫 |
  |---|---|---|---|
  | 1 | 漂移 → `drift`，先于其余一切（闸门期内 / 确认窗内被删也立即收口） | S 1099–1105；D 635–641 | 分镜 ⑪、B④b / B④c；重生确认窗 B·契约（帧被删） |
  | 2 | 闸门在位、帧 running → `accepted` + 继续 → `wait`（锚点可能为 null） | S 1111–1121 → 1160；D 648–667 → 672 | 分镜 B①、①；重生 ⑧a |
  | 3 | 闸门在位、终态且时间戳严格晚于点击基线 → `accepted` + **同一次调用** `resolved` | S 1111–1121 → 1160；D 648–672 | 分镜 B③；重生 ⑧d |
  | 4 | 终态时间戳等于基线 → 不受理（`at > base`，不是不早于） | RT 89 | 分镜 B③；重生 B③'；RT node「等于基线」 |
  | 5 | 终态早于基线 → 不受理 | RT 89 | RT node「早于基线」 |
  | 6 | 基线缺失：带时间戳的终态受理；无时间戳的存量终态不受理 | RT 81–83 | 分镜 ③④；RT node 338 / 353 |
  | 7 | 帧无状态（POST 在途、乐观清空后）或 `frame` 为 undefined → 不受理 | RT 78–80 | 分镜 B①；RT node 372 |
  | 8 | 受理时间戳解析失败 → 按已受理（不丢已付费结果） | RT 88 | RT node 358 |
  | 9 | 闸门内旧后端指纹变化 → `gateReleased`（锚点不变）+ 继续：有 `preview_error` → 同次 `resolved`；否则 → `legacy-update`（早于 5 分钟超时） | S 1122–1126 → 1160 → 1174 → 1184 | 分镜 ⑨、⑥' |
  | 10 | 无闸门 + 指纹变化 → `legacy-update` | S 1174–1183 | 旧后端接线 182；分镜 ⑥' |
  | 11 | 重生页形态（不传 `legacyUpdated`）下，指纹变化既不出 `legacy-update` 也不解除闸门 | D 645–750 全段无此分支 | 无（现状未钉住；该腿本就不在重生页代码里） |
  | 12 | 闸门等待：**超时先于到期判定**（两者同时满足 → `timeout`） | S 1130–1139 在 1140 之前；D 716 在 735 之前 | 无（现状未钉住） |
  | 13 | ⓐ 到期且有起算后的成功回读 → `undelivered` | RT 224–226 | 分镜 ②③；重生 ⑧b；RT node ⓐ |
  | 14 | ⓑ 有回读在途 → `wait`，即使距起算已超 30 秒 | RT 227 在 228 之前 | 分镜 B⑥a；重生 B⑥a' |
  | 15 | ⓒ 无在途回读、距起算超 30 秒 → `undelivered` | RT 228–230 | 分镜 B⑥b；RT node ⓒ |
  | 16 | ⓓ 其余 → `nudge`；限频 5 秒 | RT 237–258 | 分镜 B⑥c / B⑥d；重生 B⑥c' / B⑥d'；RT node 486 |
  | 17 | 期限未到 → `wait`；无期限的闸门不进出期判定，只受 5 分钟超时约束 | RT 217–223；S 1140 与 D 735 的 `deadline !== undefined` | 分镜 B②a、⑥；重生 B②a'；RT node 391 / 436 |
  | 18 | 按锚点结案：done / error 且时间戳不早于锚点 → `resolved` | PA 80–90；RT 53–60 | PA node「不早于判代」；RT node 113 |
  | 19 | 终态早于锚点 → 不结案 | PA 90；RT 60 | 分镜「正常 202」；重生释放「迟到的上一轮终态不结案」；PA node 318 |
  | 20 | 无锚点 / 帧无时间戳 → 任一终态即 `resolved` | PA 86；RT 56 | 分镜 ⑥；重生 ⑧d；PA node 360 |
  | 21 | `legacyTerminal`：分镜页把 `preview_error` 算终态，重生页不算 | PA 80–84 对 RT 53 | PA node 64；分镜 ④ |
  | 22 | 结案时间戳解析失败 → 放行结案 | PA 89；RT 59 | 无（现状未钉住） |
  | 23 | `awaiting` 且 `now − startedAt > 300_000` → `timeout`（严格大于）；闸门等待中同样出 `timeout` | S 1184–1188、1130–1139；D 713–732；PA 135–141 | 分镜 ⑦、⑥；PA node「超过 300s」 |

  **1b. 单列用例**（最易在搬迁中丢的分支，每条单独成案，不并入上表）

  | # | 期望 | 现状指针 | 已有守卫 |
  |---|---|---|---|
  | 24 | `awaiting=false` + 闸门未受理 → `wait`：不出 `timeout`、不出 `undelivered`，即使帧非终态且距起算早已超过 5 分钟 | D 712 的 `continue` 先于 716 与 735 | 重生 B·超时后旧终态 |
  | 25 | `awaiting=false` + 按锚点终态 → `resolved`（无闸门，或闸门刚受理） | D 672 先于 712 | 重生 B·超时后旧终态、B·迟到202 |
  | 26 | `awaiting=false` + 闸门受理 + running → `wait`（不重新计时） | D 648–667 → 672 → 712 | 重生 B·迟到202 |
  | 27 | `frame: undefined`（分镜页数据未加载）：不漂移、不结案、旧后端腿不成立；闸门等待分支照跑超时 / 到期判定；无闸门只受 5 分钟超时约束——**不是**一律 `wait` | S 1093–1095（`dataLoaded` 为假时不 `continue`，`f` 为 undefined 一路往下） | 分镜 B⑤（只钉了「不释放」） |
  | 28 | 受理后同一次调用继续往下判（中间没有 `continue`） | S 1117、D 667 的注释与其后无 `continue` | 分镜 B③；重生 ⑧d |

  **1c. 合并判据的等价**

  | # | 期望 | 现状指针 | 已有守卫 |
  |---|---|---|---|
  | 29 | 重生页形态下结案判据与 `isRegenResolved` 逐例对拍 | PA 76–91 对 RT 47–61 | 两个 helper 的既有 node 用例原样通过 |
  | 30 | 超时阈值：删 `isRegenTimedOut` 之前，先确认它与 `isPreviewTimedOut` 逐例一致（300_000、严格大于） | RT 273–275 对 PA 135–141 | RT node 134；PA node 76 |

- [x] **Step 2：实现 `decideRoundStep`**，按上面的顺序；超时与到期的判定复用现有 helper（`confirmDeadlineVerdict` / `shouldNudgeConfirmRead` / `isAcceptedAfterBaseline` / `parseServerIso`），不重写判据。两处「两页各一份、判据相同」的 helper 在这里合并，去留先定：① **结案判据**——让 `isPreviewResolved` / `isRegenResolved` 委托到同一个内部判据（是否终态由各自调用方算好传入），纯函数复用它；两个既有 helper 的签名与 node 用例不变、必须原样通过（这是「判据没变」的证据；`isRegenResolved` 仍被课程分镜页使用，不删）。② **超时判据**——`isRegenTimedOut` / `REGEN_TIMEOUT_MS` 抽走后在 src 无调用点（根 `make check` 的 knip 会报未使用导出），删除，其两条 node 断言并入 `roundSettle.test.ts`；`isPreviewTimedOut` / `PREVIEW_TIMEOUT_MS` 保留（分镜页批量预览的停滞兜底仍直接用）。
- [x] **Step 3：先只改分镜页的结案 effect**。只把**判定段**换成 `decideRoundStep` 调用；副作用段（ref 读写、toast、`settlePreview`、回读触发）逐行不动——diff 里这些行零变化，评审按此逐行核。跑该页 dom 用例（27 条 + 批量预览相关既有用例）全绿。
- [x] **Step 4：再改重生页的结案 effect**，同样的规矩（副作用段逐行不动；`startedAt` 的回填条件、受理时的 committed 起点补记、超时转换的簿记都留在原分支）。跑该页 dom 用例全绿。
- [x] **Step 5：既有 dom 用例必须一行未改**——`git diff --stat` 里不得出现既有 dom 测试文件；既有测试文件只允许出现 `tests/unit/core/video-gen/regenTrack.test.ts`（随被删 helper 删用例与 import），新增的 node 用例除外。两个目录的全量计数 = Step 0 记录的基线 − 被删 helper 的用例数 + 新增 node 用例数。
- [x] **Step 6：变异验证**：纯函数每个分支各改坏一次（约 13 点：去掉漂移判定、受理判据换成不早于、旧后端腿误开 / 误关、超时与到期的先后对调、ⓑ 在途不看、30 秒上限去掉、限频去掉、受理后不继续往下判、结案不认 `legacyTerminal`、重生页误认 `legacyTerminal`、`awaiting` 不看、`frame` 为 undefined 时直接返回 `wait`（吞掉分镜页数据未加载期间的超时 / 到期判定））→ node 用例必须红，还原后绿。
- [x] **Step 7：全量门禁与本地全套 E2E**（后台）：根 `make check`（含 knip）、后端全量、`cd frontend && pnpm check && pnpm test`、`python3 scripts/check_docs_convention.py`、`pnpm exec playwright test`。
- [x] **Step 8：changelog + 分支 + PR + 评审流**（动核心链路，必须走 PR；只修第 1 轮，第 2 轮起仅 high 必修）。合入后收尾两件事：① 把 backlog 里「抽公共 hook」条目改写为——判定已收口到 `decideRoundStep`，剩余重复见上面那张表，评估结论与理由（默认不做共享 hook）；② changelog 记下合入后两页剩余重复的实际行数，作为以后重新评估的依据。

**路径边界**

| 栏 | 路径 |
|---|---|
| allow | 新增 `frontend/src/core/video-gen/roundSettle.ts`、`frontend/tests/unit/core/video-gen/roundSettle.test.ts`；改 `frontend/src/components/workspace/video-gen/video-gen-storyboard.tsx`、`video-gen-detail.tsx` 的结案 effect；`frontend/src/core/video-gen/{regenTrack,previewAll}.ts` 仅限两类改动：让两个结案 helper 委托到同一个内部判据、删除合并后冗余的 `isRegenTimedOut` / `REGEN_TIMEOUT_MS`（不改判据、常量值与既有签名）；`tests/unit/core/video-gen/regenTrack.test.ts` 仅限删去被删 helper 的用例与 import；本批 changelog 与 backlog 条目 |
| ban | 后端全部；`frontend/src/components/ui/`、`ai-elements/`；`hooks.ts` 的 hook 契约（选项类型、toast 分支）；`video-gen-frame-ops-panel.tsx` 及课程分镜页 `remotion-course-storyboard.tsx`；两页的点击登记 / 结案收口 / 202 受理 / 开窗 / 回读函数（结案 effect 之外一律不动）；config；任何既有 dom 测试文件；既有 node 测试除 allow 栏列明的一处外不得改动 |
| 共享基座触达 | `regenTrack.ts` / `previewAll.ts`（结案 helper 委托到同一内部判据、删冗余超时 helper；不改判据）；两页结案 effect。单执行者串行，不并行派发 |

**验收**

| 目标 | 通过标准 | 证据 | 层级 |
|---|---|---|---|
| 判定只有一个定义（按**谁负责判定**划线） | 两页结案 effect 里只剩输入投影与副作用：`hasFrameDrifted`（两页）、`isLegacyBackendPreviewUpdate`（分镜页），以及不属于单帧阶梯的分镜页批量预览停滞兜底（`isPreviewTimedOut`、`unresolvedPreviewCount`）。受理 / 到期 / 限频 / 按锚点结案 / 单帧超时这些**判定**只在 `roundSettle.ts` 出现——`isPreviewTimedOut` 同时出现在纯函数（单帧超时）与批量兜底（非单帧阶梯）两处是预期的，不算违反 | import 级断言（两页不得 import 判定 helper，放进 `roundSettle.test.ts`；仓库已有同款源码级接线断言先例：`previewAll.test.ts` 的 bulk stall watchdog wiring）+ 评审 | 实现级 |
| 行为零变化 | 既有 vitest 用例一行未改、全绿，基线按 #97 合入后的 main 实测（Step 0 记录；起草时在 `919f240e` 上实测为两个目录 90 文件 / 738 条）——直接驱动两页结案 effect 的有 `preview-sync-409-release.dom.test.tsx`（27）、`video-gen-detail-regen-confirm.dom.test.tsx`（21）、`video-gen-detail-regen-release.dom.test.tsx`（6）、`storyboard-route-split.dom.test.tsx`（2）、`legacy-preview-backend-wiring.dom.test.tsx`（2）；两个目录全量计数符合 Step 5 的算式；全套 E2E 通过 | vitest / playwright 输出 | 行为级 |
| 判定可被完整测试 | Step 1 的 30 条全部落地，每条能指回现状代码；变异约 13 点全红 | node 用例 + 变异记录 | 实现级 |
| 无回归 | 后端全量 + 前端 `pnpm check && pnpm test` 全绿 + 根 `make check`（含 knip）全绿 | 收尾门禁 | 实现级 |

**风险与缓解**

| 风险 | 缓解 |
|---|---|
| node 用例的期望值写自计划散文而不是现状代码（r1 初稿的「数据未加载一律 wait」就是这样写错的） | Step 1 每条带现状指针，写用例时对着那几行抄条件与先后；评审按指针逐条打回 |
| 重构悄悄改变某一分支的先后（例如「超时先于到期判定」） | 顺序在计划里逐步写明；node 用例逐分支钉住；既有 dom 用例含 B⑥a–B⑥d 等先后敏感的场景 |
| 受理后「同一次调用继续往下判」被写成需要下一次 effect 才结案 | 纯函数内部完成受理后的续判；node 用例钉「受理 + 终态 → 同次 `resolved`」；E2E 的「确认窗首个回读已是终态」场景兜底 |
| 旧后端指纹腿被误带到重生页 | 用输入 `legacyUpdated` 表达，不传即关闭；node 用例钉「重生页形态下指纹变化不出 `legacy-update`」 |
| 重生页超时转换的簿记在搬迁中丢失或走样（保留闸门基线、不摘 timedOut、不回填 seenAt） | 这些簿记留在组件的原分支里逐行不动；单列用例 24–26 钉住纯函数这一侧；B·超时后旧终态 / B·迟到202 两条 dom 用例守着页面这一侧 |
| 分镜页「数据未加载仍走阶梯」被纯函数写成一律等待（悄悄吞掉超时 / 到期判定） | 初稿即写错这一条（对照代码逐行复核时发现，已订正）；单列用例 27 钉住；backlog 里的口径对齐另议，不混进重构 |
| 合并两份同判据 helper 时改动了判据（结案 / 超时） | 两个既有结案 helper 的 node 用例一行不改、原样通过；1c 的两条对拍钉「重生页形态下与 `isRegenResolved` 逐例等价」与超时阈值（300_000、严格大于） |
| 两页超时从此绑定为同一个常量（今后想让两页不同需要加输入） | 现状本就刻意对齐（`REGEN_TIMEOUT_MS` 的注释写明「与预览对齐」）；本批把这个耦合显式化，写在 `roundSettle.ts` 的注释里 |
| 顺手把闸门管道也抽了（共享 hook） | 不立项：剩余重复清单与评估口径写在上面，第一步合入后用实际 diff 再判断，默认不做 |

**评审决策记录**（起草时对照代码逐行自审得出的取舍；执行前请过目，不同意哪条直接改这张表）

| # | 决策 | 备选与否决理由 |
|---|---|---|
| 1 | 数据未加载时的两页差异**原样保留**（重生页整体不跑、分镜页照跑阶梯） | 对齐两页 = 改行为，且要先定口径（backlog 已有条目）；重构批不夹带口径变更 |
| 2 | 页面差异全部走**输入**（`awaiting` / `legacyUpdated` / `startedAt`），纯函数内不出现「这是哪一页」的分支 | 按页面分叉 = 把两套分支搬进同一个文件，重复没消除 |
| 3 | 结案判据让两个既有 helper **委托到同一内部判据**；超时判据**留 `isPreviewTimedOut`、删 `isRegenTimedOut`** | 在纯函数里重写第三份判据 = 三处同义实现；两份都留 = knip 报未使用导出。留下的那份以「仍有其他调用点」为准 |
| 4 | **共享 hook 不立项**：第一步合入后用实际 diff 评估，默认不做 | 预先排进计划的第二步（r1 写法）= 为还没证明需要的重构做承诺；剩余重复以管道与页面簿记为主，收益与生命周期风险不成比例 |
| 5 | 受理后**同一次调用继续往下判** | 拆成两次调用 =「闸门受理时已是终态则立刻结案」要多等一拍，是行为变化 |
| 6 | node 用例的期望值**照抄现状代码**，每条带现状指针；`awaiting=false` 与 `frame: undefined` 单列成案 | 按计划散文写期望 = 用计划当规范；`awaiting` 是纯函数里唯一没有对应 helper、纯靠页面簿记表达的输入，并进大表容易在搬迁中丢 |
| 7 | 验收按「谁负责判定」划线，而不是按「调用点在哪」划线 | `isPreviewTimedOut` 会同时出现在纯函数与批量兜底两处，按调用点写「例外」会自相矛盾 |

**显式不做（不在本批）**

1. 不改任何判定语义：不调 10 秒 / 30 秒 / 5 分钟参数，不改「严格晚于 / 不早于」的分工，不处理 backlog 里的「重生页数据未加载时 5 分钟兜底不跑」「拖拽重排不识别」——它们是口径取舍，另议。
2. 不把分镜页 effect 后半段的批量预览逻辑、重生页的「首见 running」自动跟踪 effect 纳入抽取。
3. 不抽共享 hook；不碰两页的点击登记 / 结案收口 / 202 受理 / 开窗 / 回读函数——它们在结案 effect 之外，列入合入后的评估清单。
4. 不动后端、不部署、不调付费 API。

**部署与回退**：纯前端重构，与后端互不依赖；无 schema 迁移、无 config 变更；回退即重新引入「两页各一份判定」的维护风险，无用户可见差异。

**执行记录（2026-12-07）**

执行者 zcode；单执行者，worktree `SuperTrainerAgent-round-settle`，分支 `round-settle-pure-decision`，基线 = PR #97 合入后的 main `919f240e`（起草基线即开工基线，main 未再前进）。主 clone 的本地 `main` 在开工前已同步到 `919f240e`（保留用户未提交的 6 行 backlog）。

| Step | 结果 | 证据 |
|---|---|---|
| 0 开工 | `make install` 完成、pre-commit / pre-push 两阶段钩子在位；漂移复核：本计划引用的 81 个行号锚点在 `919f240e` 上全部成立；基线实测两个目录 90 文件 / 738 条，五份安全网文件 27 / 21 / 6 / 2 / 2 | 见 changelog「验收记录」 |
| 1 node 用例 | `roundSettle.test.ts` 32 条（主表 23 + 单列 5 + 等价对拍 2 + 两页 import 级断言 2），落笔即 RED（模块不存在） | `Cannot find package '@/core/video-gen/roundSettle'` |
| 2 实现 | 30 条判定用例在实现落地的第一次运行全绿；`regenTrack.test.ts` 33 条、`previewAll.test.ts` 40 条原样通过（仅删去被删 helper 的 1 条）；两条 import 级断言此时仍红 | `Tests 2 failed \| 103 passed (105)` |
| 3 分镜页 | 改写后该页 dom 用例第一次运行全绿（27 / 2 / 2），分镜页 import 级断言转绿；此时重生页 26 条因 `isRegenTimedOut` 已删而红（Step 4 之前预期中的中间态） | `742 passed \| 27 failed` |
| 4 重生页 | 两个目录 `91 files / 769 tests` 全绿 = 基线 738 − 被删 helper 1 条 + 新增 32 条 | 见 changelog |
| 5 一行未改 | 改动的既有文件只有两页、`regenTrack.ts` / `previewAll.ts`、`regenTrack.test.ts`（仅删被删 helper 的用例与 import，7 行删除）；没有任何既有 dom 测试文件被改动 | `git status --short` |
| 6 变异 | 18 点全部被杀（原计划「约 13 点」，实做 18 点） | 见 changelog「变异记录」 |
| 7 门禁 | 全量门禁 + 本地全套 E2E | 见 changelog「验收记录」 |
| 8 收尾 | 计划随本批入库、changelog、backlog「抽公共 hook」条目改写；PR 与评审轮次见 changelog | — |

执行中的三处偏离（均已落进代码或用例）：

1. **`RoundDecision` 不带 `failed`**（目标草图里有）：失败 / 成功文案的分支属于页面副作用段，按「副作用段逐行不动」留在两页原处；放进 decision 只会成为一个没人读的字段。
2. **对拍用例的性质在变异里显形**：改共用判据（`isTerminalOfRound` 的 `>=`、超时的 `>`、受理的 `>`）时，用例 29 / 30 的「与既有 helper 逐例一致」按构造不会红（两边一起变）——判据的取值由用例 4、18、19、23 钉住，变异 M2 / M15 / M17 / M18 均被这些用例与既有 helper 自己的 node 用例杀死。顺带发现用例 30 没有自己钉住超时边界，补了一条「恰好 300 秒不算超时」。
3. **M3 首版是无效变异**（改法造成语法错误，用例没加载）：换成能编译的「闸门未受理一律当作指纹变化」后重跑，14 条红。变异结果解析也修过一处（用例标题里的 `at > base` 被当成层级分隔符）。
4. **本地全套 E2E 没有一遍遍都干净**：同一提交独跑四遍，第 4 遍 `250 passed / 0 failed`，其余三遍的失败项逐条归因为既有偶发。其中 `video-gen-frame-visual-isolation.spec.ts:243` 在本批改动的链路上、失败过一次，所以没有停在「看起来无关」——读了失败现场快照，再把基线与本分支放在同一负载下对照（各重复 48 次：基线 8 败、本分支 4 败，同一形态），确认是测试侧的选帧竞态、不是本批引入。两条偶发用例（连同 `video-assets.spec.ts:437`）已登记 backlog，本批未改；数据与证据的限度见 changelog「本地 E2E 的偶发失败与对照」。
