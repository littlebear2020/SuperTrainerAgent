# Video-gen 预览按轮次结案批遗留缺陷加固（B：前端受理闸门 / 帧漂移 / 分镜路由）

> **状态**：已执行（2026-12-07；PR 号与合入 commit 见计划 `docs/plans/2026-12-07-video-gen-preview-round-hardening-plan.md` 状态头回填；未部署，未调用付费 API）。计划 Task B（§6）；执行基线 commit `2f3eca11`（A2 合入后的 main）。
> **TL;DR**：把前端「只认本轮终态」补成从**点击那一刻**起成立。① **受理闸门**点击即武装、无期限——修前「点击 → 202」在途窗口没有锚点，一次落地的旧终态回读就结案并弹成功；② 10 秒确认期限只在 POST 非 4xx 失败后起算，到期**先由闸门再读一次**、只认这次读到的数据（在途顺延、30 秒兜底）；③ 帧漂移按「帧数 + 身份」判、「数据已加载」按有无 frames 判；④ 分镜路由按 taskId 复位并重挂载。预览与重生两页同一套规则；影响面 = `frontend/src/core/video-gen/{hooks,regenTrack,previewAll}.ts` + 两页 + 分流层 + 路由页共 7 个前端文件，后端零改动。
> **用户可感知变更**：切任务时编辑器重建、不再复用上一条任务的组件状态（含已展开分组等本地 UI 状态）；闸门期内不再对上一轮的旧终态弹「画面已更新 / 重新生成完成」；`already_running` 且无时间戳时不再退回「任一终态即结案」。正常路径无新增可见状态。
> **提交**：`5bafeaf0`（帧漂移 + 路由）→ `a6894b76`（受理闸门 + 期限）→ `64036832`（评审第 1 轮修复）→ `74387086`（评审第 2 轮修复）→ `4f100029`（E2E 回归修复）。闸门代码依赖帧快照 helper，故帧漂移批先落——与计划 Step 5 的编号顺序相反。

## 各条做了什么

- **受理闸门 D2（`video-gen-storyboard.tsx` / `video-gen-detail.tsx` 同修）**：原「受理确认窗」升级为闸门条目（`AcceptGate { baselineAt; deadline?; deadlineFrom?; readDoneAt?; nudgedAt? }`）。
  - 点击（`trackPreview` / `trackRegen`）：清上一轮锚点（重生页本批补清 `regenStartedAtRef` / `regenCommittedStartRef`，P0-2b + P3-2）、记点击基线与帧快照、**武装闸门（无期限）**，再乐观清状态。
  - 202 受理（`handlePreviewAccepted` / `trackRegenAccepted`，改为返回 boolean）：帧已不在跟踪 → `false`（hook 跳过该次提示）；`started_at` 非空 → 写锚点、解除闸门；为 null → **保留闸门、不写锚点、不设期限**。
  - 结案 effect：帧消失 / 漂移 → 静默收口；闸门在位 → 只认 `isAcceptedAfterBaseline`（running 或严格晚于点击基线的终态），命中即落回常规按锚点结案；旧后端指纹腿保留；其余等待（只受 5 分钟兜底约束）。
- **确认期限 D3 + 到期判定 D7**：`handlePreviewUnconfirmed` / `handleRegenUnconfirmed`（返回 boolean）在闸门条目上补 `deadlineFrom = now`、`deadline = now + 10s`、预约精确唤醒，并**立即显式 `refetch()` 一次**。结案 effect 的到期分支调 `confirmDeadlineVerdict`：ⓐ 到期后闸门发起的回读已成功完成 → 判「未送达」；ⓑ 回读在途 → 顺延；ⓒ 距起算超 30 秒且无成功回读、无在途 → 判（网络不可用兜底）；ⓓ 其余由 `shouldNudgeConfirmRead` 触发一次回读（每 5 秒至多一次）。
  - 「成功回读」= **到期后**闸门显式发起的那次 `refetch()` 成功落定（`gate.readDoneAt`；开窗那次回读不计入，见「各条做了什么」第 6 条），**不用 `dataUpdatedAt`**（点击乐观清空 / 编辑帧 / 批量兜底清错都会刷它）。hook 紧接着的 `invalidateQueries` 可能静默取消这次 refetch：TanStack v5 被静默取消的 promise 链到取代它的新请求上，仍在「新请求完成」时落定（`queryObserver.fetch` / `query.ts` 的 `error.silent` 分支）。
- **帧漂移 D4 / 数据已加载 D5**：`previewAll.ts` 新增导出 `frameIdentity` / `snapshotFrame` / `hasFrameDrifted`（三个计数函数未动）。点击时记帧数与目标帧身份（`narration` + `image_prompt`，不含 `duration`、不含 `index`）；帧数不变 → 不判漂移；帧数变化且该 index 身份不符 → 静默收口；index 消失 → 静默收口；`frames` 未加载（`{status:"generating"}` 占位经 `select` 归一）→ 不判，「数据已加载」从 `isSuccess` 改为 `frames !== undefined`。
- **分镜路由 P0-3**：`StoryboardRouteSplit` 的落定结果与 taskId 一起记（换任务即视为未落定、`useVideoTask` 重新 `enabled`）；`storyboard/page.tsx` 加 `key={taskId}`。
- **hook 契约（`hooks.ts`）**：`onSyncError` / `onAccepted` / `onUnconfirmed` 可返回 `false` = 父组件已不再跟踪该帧 → hook 跳过该次 toast，`invalidate` 照常。预览的 202 本就不弹提示，`usePreviewFrame.onAccepted` 的返回值仅为契约对称而允许 boolean。透传组件（`video-gen-frame-ops-panel`，ban 路径）未改：箭头函数 `(i) => onRegenSyncError?.(i)` 本就把返回值带回 hook，由源码正则钉住。
- **回归、变异与评审额外拦下的七处**（本批新代码 / 新测试里的缺陷，或既有行为的同族缺陷）：
  1. `hasFrameDrifted` 初版在「点击时查询缓存里没有分镜」时把快照记成 `{count: 0, identity: null}`，真实帧数据一到就被判成漂移、在途轮次被静默丢弃——既有用例 `video-gen-detail-regen-release.dom.test.tsx`「already_running 且轮次在两次轮询间走完」拦下。修：快照 `identity` 为 null = 无依据，不判（只靠 index 消失）。
  2. 闸门回读完成后 `setPreviewClock(Date.now())` 在「回读于时钟刚 tick 完的同一毫秒内发起并完成」时与当前 state 同值，React bail out、结案 effect 不复核，判定被拖到下一拍（新用例 B⑥c 在假时钟下拦下；生产上对应「响应快于 1 毫秒」的小概率情形）。修：回读完成时时钟单调递增。
  3. B⑧b 初版钉不住页面级 `key`：换到**未缓存**的任务时分流层先出骨架屏、编辑器本来就卸载重挂（变异 M7「去掉 key」存活）。修：补「回访已缓存任务」断言。
  4. **重生页 D5 失效**（评审第 1 轮 high）：结案 effect 的 `frames = storyboard?.frames ?? []` + `!f ||` 短路，让数据未加载时（任务状态离开 ready/draft/composing/failed 时分镜查询停用，或 `status=generating` 占位被 `select` 归一）每个在途帧都被当成「帧消失」静默遗忘。修：`frames` 未加载即返回（与分镜页同口径）。
  5. **超时路径上的两处同族缺陷**（顺着评审第 1 轮 low 查出）：① 5 分钟超时分支把闸门整个摘掉，而 202 未到时没有锚点——超时释放后下一次 effect 就以缓存里点击时就在的**上一轮终态**结案并弹成功（「等待超时，可重试」刚弹完紧接一个假成功；修前行为同族）。修：只作废确认期限、保留闸门的点击基线，超时后只认 running 或更晚的终态。② 本地超时释放后才到的 202 会摘掉 timedOut 跟踪，此后无人跟踪、终态不提示；修：`trackRegenAccepted` 不摘 timedOut。另：已超时释放的帧不再开确认窗（期限判定只对等待中的帧跑）。
  6. **到期判定不再读新数据**（评审第 2 轮 medium，两页同修）：开窗时那次回读的完成时刻紧挨起算点，计入 `readDoneAt` 后到期复核恒走 ⓐ——服务端在到期前最后一次轮询（第 9 秒）之后才写 running 时，第 10 秒仍凭开窗那次读到的旧状态判「未送达」并释放。修：`nudgeConfirmRead` / `nudgeRegenConfirmRead` 加 `forVerdict` 参数，只有到期后闸门触发的那次回读计入；用例 B⑥d / B⑥d'（修复前红）、变异 M25 / M25b / M26 / M26b。
  7. **E2E 回归：本地等待超时后手动重试漏报「画面已更新」**（CI 的 E2E 拦下，`tests/e2e/video-gen-frame-regen.spec.ts:689`）：本批给重生页点击补的「清上一轮 committed 起点」（P3-2，见上面受理闸门条目）没给「`already_running` 接管点击时服务端已在跑的同一轮」这条路径留起点来源——202 一到 hook 立即回读，这一轮恰在此刻跑完时客户端没再见到 running，起点缺失 → 本轮提交的画面被判成「未更新」（提示「重新生成完成」、不刷缩略图）。main 上没暴露，是因为旧代码靠上一轮残留的起点（恰好是 false）蒙对。修：`trackRegenAccepted` 在「`already_running` 且 `started_at` = 点击基线」时补记点击瞬间的快照；基线不等于 `started_at`（他标签页刚发起、缓存还是上一轮终态）→ 起点未知，维持保守口径。用例 B·超时后重试同轮（修复前红）、B·他标签页同帧重试（钉限定条件）；变异 M27 / M28。

## RED 记录

**实现未动时**（三份 dom 文件共 34 条）：**14 红 / 20 绿**，逐条核对如下。

| 用例 | 计划口径（§6 Step 2） | 实现前 | 说明 |
|---|---|---|---|
| B① 点击→202 在途（分镜页） | 必须红 | **红** | 窗口内一次旧终态回读即结案并弹成功 |
| B②a POST 很慢但最终 202 | 必须红 | **红** | 同上 |
| B③ already_running + null（分镜页） | 必须红 | **红** | 修前写 null 锚点 → 旧终态即结案 |
| B③' already_running + null（重生页，批量配音） | 必须红 | **红** | 修前写 undefined 锚点 → 旧终态即结案 |
| B④c 删前面的帧 | 必须红 | **红** | index 仍在，继续等一个不属于本轮的终态 |
| B⑤ `{status:"generating"}` 占位 | 必须红 | **红** | `isSuccess` 仍 true → 在途预览被静默释放 |
| B⑦a 重生残留锚点 | 必须红 | **红** | 场景为三步（见偏差 3） |
| B⑧a 同一实例换 taskId | 必须红 | **红** | 不再请求新任务的类型 |
| B⑧b 页面级 key | 必须红 | **红** | 按上一个任务的类型分流 |
| B⑥a / B⑥b 到期 vs 在途回读 | 守卫非 RED | **意外红** | 旧代码到期即判：不看回读在途、不等 30 秒兜底 |
| B④a ×2 在途改旁白 / 改画面描述 | 守卫非 RED | 绿 | 帧数不变本就不收口 |
| B④b 帧自身被删 | 守卫非 RED | 绿 | 既有 ⑪ 已覆盖 |
| ②b POST 失败且未受理（既有用例） | 守卫非 RED | 绿 | 10 秒提示未送达本就成立 |
| ⑥ 旧后端 202 无 started_at（既有用例，已改写） | — | 红 | 旧断言「终态即结案」正是本批要改掉的语义（见偏差 2） |
| ⑥' 旧后端指纹腿（新增） | — | 绿 | 守卫：闸门期内仍认「指纹确实变了」 |
| B⑦b committed 起点残留（新增） | — | 红 | P3-2 |
| B·契约 父组件不再跟踪时跳过 toast（新增） | — | 红 | 修前对已删帧的迟到 202 仍弹「已受理」 |

**实现后补的用例**（由变异验证驱动，出生时实现已在；下表的「旧实现」列来自事后把 7 个实现文件换回 `origin/main` 跑最终测试集——4 个 dom 文件 **26 红 / 30 绿（共 56 条；E2E 回归修复后重跑）**，上表逐条一致，评审修复的 6 条在旧实现下也全红；E2E 回归的两条守卫在旧实现下为绿——它们守的是本批自己不引入回归）：

| 用例 | 旧实现 | 由哪条变异驱动 | 守的是什么 |
|---|---|---|---|
| B②a' 重生 POST 很慢但最终 202 | 红 | M2b | D3 在重生页同样成立（期限不自点击起算） |
| B⑥a 加强：在途回读拖过 30 秒硬上限 | 红 | M11 | D7 ⓑ：硬上限只对「无在途回读」生效 |
| B⑥a' 重生页 ⓑ | 红 | M17 | 重生页把 `isFetching` 接进到期判定 |
| B⑥c / B⑥c' 起算时回读失败、之后恢复 | **绿** | M13 / M16 | **守卫非 RED**：旧代码到期即判，本就会在 10 秒判掉。守的是新设计内部的 ⓓ（到期后再触发一次回读）与「回读完成立即复核」 |
| B④b 的「同步 4xx / 网络失败」两档 | 红 | M18 / M21 | 预览 hook 的 `onSyncError` / `onUnconfirmed` 契约 |
| B·契约 的「同步 4xx / 网络失败」两档 | 红 | M19 / M20 | 重生 hook 同上 |
| B⑧b 加强：回访已缓存任务 | 红 | M7 | 页面级 `key`（首访靠分流层复位也会重挂载） |
| B⑥b 的 4 秒调用计数兜底 | 红 | — | 回读失败不得连成风暴；**区分不出有无限频**（见偏差 9） |
| B⑤' 重生：数据未加载不释放 | 红 | 评审第 1 轮 high | D5 在重生页同样成立（修复前红：`toast.success` 0 次） |
| B·超时后旧终态：202 未到、本地超时释放 | 红 | 评审修复时查出 | 超时后缓存里的上一轮终态不得结案；读到本轮终态后提示一次 |
| B·迟到202：超时后 POST 才返回 202 | 红 | 评审第 1 轮 low | 迟到的 202 不摘 timedOut 跟踪（客户端从未看到 running，自动跟踪接不住） |
| B·超时后网络失败：超时后 POST 才网络失败 | 红 | M24 | 不在等待中的帧不开确认窗（修复之后才写，出生即绿） |
| B⑥d / B⑥d' 到期前最后一次轮询之后才写 running | 红 | 评审第 2 轮 medium（M25 / M25b） | 到期先由闸门再读一次，不对已受理的轮次误判「未送达」 |
| B·超时后重试同轮 本地超时 → 手动重试 → `already_running` 同一轮 → 下一拍直接 done | 绿 | CI E2E（M27） | 接管同一轮时以点击快照为起点，不漏报「画面已更新」 |
| B·他标签页同帧重试 缓存是上一轮终态时点重生 → `already_running`（`started_at` ≠ 点击基线） | 绿 | M28 | **守卫非 RED**：限定条件——不拿旧终态的快照当起点，起点取首见 running |

**node 用例**（新增导出的单测）：`regenTrack.test.ts` +13（`confirmDeadlineVerdict` ⓐ–ⓓ 与无期限条目、`shouldNudgeConfirmRead` 限频）、`previewAll.test.ts` +9（帧身份 / 快照 / 漂移判定的全部分支）。helper 先于 dom RED 写入，故出生即绿；「撤回即红」由 M8–M13、M15 证明。

## 与计划的偏差（按事实执行）

1. **提交顺序与数量**：计划 Step 5 先列闸门、后列帧漂移；闸门代码（`trackPreview` / `trackRegen`）要用帧快照 helper，按依赖只能帧漂移先落。两笔 fix 各自单独验证为绿（第一笔的中间状态：tsc 0、两目录 682 条全绿）。另加一笔 changelog docs 提交，B 共 3 个 commit——与 A1 / A2「fix + docs」同形，超出计划「各 ≤2 个 commit」一个纯 docs 提交。
2. **既有用例 ⑥ 改写**：原断言「旧后端 202 无 started_at → 终态即结案」与新设计冲突（D2：不写 null 锚点），按计划 §6 Interfaces 改写为「闸门保留、5 分钟兜底释放」，并加 ⑥' 保住旧后端指纹腿。
3. **⑦ 的场景**：计划的两步（超时释放 → 再点）构造不出误结案——超时后帧仍在 timedOut 集合被跟踪，上一轮终态一落地就被消费并清锚点。可达路径是三步（超时释放 → 同步 409 释放 → 上一轮终态落地 → 第三次点击 POST 在途），B⑦a 按此写。计划给 ⑦ 的变异「点击不清 `regenStartedAtRef`」在闸门优先的结构下**不可观测**（闸门在位时锚点不被读；变异 M4 存活）——清锚点属纵深防御，保留。可观测的是同处的 `regenCommittedStartRef`（M4b → B⑦b 红）。
4. **D7「成功回读」的实现机制**按计划字面落：期限起算时显式 `refetch()` 并在其 promise 成功落定时记 `readDoneAt`，依赖 TanStack 静默取消后的 promise 链接；另加时钟单调递增（见上「各条做了什么」末节第 2 条）。**评审第 2 轮修订**：开窗那次回读不再计入 `readDoneAt`，见偏差 12。
5. **计划的 ⑥「守卫非 RED」实为意外红**（B⑥a / B⑥b）：旧代码到期即判，既不看回读在途也不等 30 秒兜底。如实记录，不计入必须红。
6. **重生页的「数据已加载」判定先偏离、后按评审判定改回**：实现时我有意让重生页保持 `!f`（index 消失即遗忘）、不加「数据已加载」前提，理由是担心收窄后在途重生会改走 5 分钟超时提示——这个顾虑不成立（数据未加载时整段循环都不跑，到不了超时判定），而且计划 §6 Interfaces 明写重生页「与预览第 1–5 步逐条对应」。评审第 1 轮以 high 指出后改为 `frames` 未加载即返回，用例 B⑤' 钉住。
7. **计划外的测试加固与实现补丁**：变异验证暴露了 4 处测试缺口（M2b、M7、M11、M13 存活或只红 node 用例）和 1 处实现时序缺口（M16：回读完成后的同值 `setState` 被 React bail out）。对应补了上表 8 处测试、修了 2 处实现（`hasFrameDrifted` 无依据不判、时钟单调递增）。均落在 D2 / D3 / D7 的既定语义内，未扩大功能面。另有 2 条存活属不可观测（M4、M15 的页面级），如实记录、不补凑数断言。
8. **ESLint 依赖写法**：`nudgeConfirmRead` 以 `storyboardQuery.refetch` 成员表达式作依赖不被 `exhaustive-deps` 认可，改为解构出稳定的 `refetch`（TanStack 构造时 bind）。`eslint-suppressions.json` 未动：`video-gen-storyboard.tsx` refs 13 / set-state-in-effect 4、`video-gen-detail.tsx` set-state-in-effect 1、`storyboard-route-split.tsx` set-state-in-effect 1，计数与修前一致。
9. **限频的页面级接线没有 dom 用例**：`getStoryboard` 同步失败时 React 把「在途 → 失败」合并成一次渲染、effect 不会在失败后重跑，风暴在 dom 桩里形不成；改成异步失败后有无「限频」也只差 1 次调用，阈值过窄易抖动。限频逻辑由 node 用例钉住（M15 → node「限频」红），`gate.nudgedAt = now` 的页面接线未钉。
10. **变异条数订正**：首版 changelog 写「24 条」，逐条清点实为 27 条（合并单元格的表格行少计了 M1b / M2b / M3b / M4b / M16b / M17b 等）；加上评审修复的 4 条（M5b / M22 / M23 / M24）共 **31 条**；评审第 2 轮修复再加 4 条（M25 / M25b / M26 / M26b），终态共 **35 条**。
11. **评审第 1 轮的处置**（详见「AI 评审记录」）：high 与一条 low 已修、medium 同根随 high 处理、两条 low 登 backlog；修复引出 4 条新用例与 4 条新变异。另修了重生页测试夹具（`beforeEach` 只 `clearAllMocks` 不复位实现，用例因变异提前失败时挂起的回读会漏给后面所有用例，造成连锁假红——首轮变异明细里的「M11 → 8 红」有 5 条是连锁）。
12. **评审第 2 轮的处置**（无 high，详见「AI 评审记录」）：两条 medium 同题、**已修**——D7 口径细化，偏离计划 §6 D7「起算时显式发起一次 `refetch()` 并记录其完成时刻」的字面：开窗那次回读只用于尽快刷新数据，不计入 ⓐ 的成功回读，ⓐ 只认到期后闸门触发的那次。依据是计划 D7 的本意（不对已受理并计费的结果误报未送达）；代价是每次确认期限到期多一次 GET（只发生在 POST 非 4xx 失败之后）。三条 low：`trackRegen` 同一份查询缓存读两次——顺手修（两行）；重生页 `frames` 未加载时整体返回、跳过期限判定（与分镜页口径不一）与两页逻辑重复未抽公共 hook——未修，登 backlog（前者只在「确认窗开着的同时分镜数据被卸载」时可达，此时时间轴不展示、用户看不到该帧）。
13. **E2E 回归与核实疏漏**：PR #96 前三次推送的 CI 里 `E2E Tests` 都是红的（`c7060b8e` / `be14d11e` / `7c668c5b`），我当时只核对了评审与其余检查，把 E2E 的 pending 与监视脚本异常当成网络问题，没有读失败日志就继续做评审处置——第三次推送后才发现。本地门禁（`pnpm check` + `pnpm test`）不含 Playwright，这类回归只有 CI 的 E2E 能拦。回归本身见「各条做了什么」第 7 条。

## 验收记录

- 实现前 RED（实现未动，三份 dom）`cd frontend && pnpm exec vitest run tests/unit/components/workspace/video-gen/preview-sync-409-release.dom.test.tsx tests/unit/components/workspace/video-gen/video-gen-detail-regen-confirm.dom.test.tsx tests/unit/components/workspace/video-gen/storyboard-route-split.dom.test.tsx` → **14 红 / 20 绿**（共 34 条；必须红的 9 点全红，逐条见「RED 记录」）
- 评审第 1 轮修复的 RED（修复前，同一文件）→ `B⑤'`（`expected … to be called 1 times, but got 0 times`）、`B·超时后旧终态`、`B·迟到202`（弹的是「重新生成完成」）三条红；`B·超时后网络失败` 在修复之后才写，由变异 M24 钉住
- 事后复核「旧实现 × 最终测试集」（把 7 个实现文件临时换回 `origin/main` 再跑 4 个 dom 文件）→ 首版 `24 failed | 28 passed (52)`；评审第 2 轮修复后重跑 → `26 failed | 28 passed (54)`（新增两条在旧实现下也红）；E2E 回归修复后重跑 → `26 failed | 30 passed (56)`（两条 E2E 守卫在旧实现下为绿）；跑完工作区逐字节还原（`IDENTICAL`）
- 评审第 2 轮修复的 RED（修复前，同一文件）→ `2 failed | 44 passed (46)`：`B⑥d`、`B⑥d'`（`expected false to be true`——到期即被释放）
- **E2E（CI 拦下）**：PR #96 前三次推送 `E2E Tests` 均 `completed/failure`——`1 failed / 2 flaky / 247 passed (8.7m)`，失败项 `video-gen-frame-regen.spec.ts:689`「本地等待超时后手动重试：服务端仍在跑 → already_running → done 结案」（三次重试全红，`expect(arrived).toBe(true)`）。main 上同一工作流为绿（`24d6f7d7`）
- E2E 本地复现（修复前）`cd frontend && pnpm exec playwright test tests/e2e/video-gen-frame-regen.spec.ts -g "本地等待超时后手动重试"` → `1 failed`（同断言 `:702`）；修复后整份 `pnpm exec playwright test tests/e2e/video-gen-frame-regen.spec.ts` → `22 passed (32.0s)`
- E2E 回归修复的 RED（修复前，重生页 dom 文件）→ `1 failed | 19 passed (20)`：`B·超时后重试同轮`（弹的不是「画面已更新」）。初版 dom 复现是绿的——我把服务端终态改在点击之后，而 202 一到 hook 就回读、读到的是 running；改成与 e2e 一致（终态先排队、再点击）才红
- 四份 dom（最终状态）`pnpm exec vitest run <四份 dom>` → `Tests  56 passed (56)`
- 本地全套 E2E（修复后）`cd frontend && pnpm exec playwright test` → `1 failed / 3 skipped / 249 passed (2.8m)`：唯一失败 `chat-thread-recovery.spec.ts:961`（聊天滚动锚定，与 video-gen 无关；本地多 worker 并行、无重试）单独重跑 ×3 → `3 passed (7.1s)`，PR 的 CI 上该用例为绿
- 两条 flaky（`agent-new-chat-guide.spec.ts:464`、`agent-showcase-style-workflow.spec.ts:262`，Agent 展示页布局用例，重试即过）与本批无关，登 backlog
- 实现后定向（最终状态）`cd frontend && pnpm exec vitest run <同上三份 dom>` → `Test Files  3 passed (3)` / `Tests  50 passed (50)`（分镜页 27、重生页 21、路由 2）
- 两目录回归 `cd frontend && pnpm exec vitest run tests/unit/core/video-gen tests/unit/components/workspace/video-gen` → `Test Files  89 passed (89)` / `Tests  721 passed (721)`
- 第一笔提交的中间状态（帧漂移 + 路由；闸门专属 4 个文件不在场）单独验证：`pnpm exec tsc --noEmit -p .` → exit 0；两目录 → `Test Files  89 passed (89)` / `Tests  682 passed (682)`
- `pnpm exec tsc --noEmit -p .` → exit 0；改动文件 `pnpm exec eslint --ext .ts,.tsx <12 个文件>` → `0 errors`（warnings 均为存量 `no-unused-vars`）；`pnpm exec prettier --check <12 个文件>` → `All matched files use Prettier code style!`
- 变异还原后 `git status --short` → 与运行前一致（实现代码零残留）
- 全量后端 `cd backend && CI=true PYTHONPATH=. uv run pytest tests/ -q -n auto --dist loadfile`（后台）→ `11180 passed, 108 skipped, 562 warnings in 81.52s (0:01:21)`，exit 0；评审第 2 轮修复后重跑 → `11180 passed, 108 skipped, 564 warnings in 101.54s (0:01:41)`，exit 0；E2E 回归修复后重跑（终态）→ `11180 passed, 108 skipped, 564 warnings in 91.99s (0:01:31)`，exit 0（与 A2 后基线条数一致：本批无后端改动）
- 前端 `pnpm check`（后台，最终状态）→ exit 0（`0 errors, 120 warnings`，均为存量；`All matched files use Prettier code style!`）；`pnpm test` → `Test Files  330 passed (330)` / `Tests  2682 passed (2682)`（A2 后基线 329 文件 / 2631 条 + 本批 1 文件 / 51 条）。评审第 2 轮修复后重跑（终态）：`pnpm check` → `exit 0（`0 errors, 120 warnings`，均为存量；`All matched files use Prettier code style!`）`；`pnpm test` → ``Test Files  330 passed (330)` / `Tests  2684 passed (2684)``（本批 1 文件 / 53 条）。E2E 回归修复后重跑（终态）：`pnpm check` → `exit 0（`0 errors, 120 warnings`，均为存量；`All matched files use Prettier code style!`）`；`pnpm test` → ``Test Files  330 passed (330)` / `Tests  2686 passed (2686)``（本批 1 文件 / 55 条）
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`

## 变异记录（实现代码临时改动 → 跑红 → 还原；未进提交）

对最终状态跑，共 **37 条**（首版 27 条 + 评审第 1 轮修复 4 条 + 评审第 2 轮修复 4 条 + E2E 回归修复 2 条），每条跑 6 个测试文件（3 份 dom + 回归文件 `video-gen-detail-regen-release` + 2 份 node，共 130 条）：

| # | 变异（实现代码） | 结果 |
|---|---|---|
| M1 | 分镜页点击不武装闸门（`trackPreview` 不写闸门条目） | `4 failed`：B①、B②a、B③、改写的 ⑥ |
| M1b | 重生页点击不武装闸门（`trackRegen` 不写闸门条目） | `6 failed`：B②a'、B③'、B⑦a、B·迟到202、B·超时后旧终态、B·超时后网络失败 |
| M2 | 分镜页期限改回点击起算 | `2 failed`：B②a、⑥ |
| M2b | 重生页期限改回点击起算 | `4 failed`：B②a'、B·迟到202、B·超时后旧终态、B·超时后网络失败 |
| M3 | 分镜页 `started_at` 为 null 时写回 null 锚点 | `2 failed`：B③、⑥ |
| M3b | 重生页 `started_at` 为 null 时写回 undefined 锚点 | `1 failed`：B③' |
| M4 | 重生页点击不清 `regenStartedAtRef` | **存活**（不可观测，偏差 3） |
| M4b | 重生页点击不清 `regenCommittedStartRef` | `1 failed`：B⑦b |
| M5 | 分镜页「数据已加载」改回 `isSuccess`（连同 `frames ?? []` 一并还原） | `1 failed`：B⑤ |
| M5b | 重生页去掉「数据未加载不收口」（折回空数组） | `1 failed`：B⑤' |
| M6 | 去掉分流层按 taskId 复位 | `1 failed`：B⑧a |
| M7 | 去掉路由页 `key={taskId}` | `1 failed`：B⑧b（回访已缓存任务那步） |
| M8 | 去掉「帧数不变不判漂移」 | `3 failed`：B④a ×2、node「帧数不变」 |
| M9 | 去掉帧漂移判定（不比对快照） | `2 failed`：B④c、node「帧数变化且身份不符」 |
| M10 | 去掉「点击时读不到帧身份不判」 | `2 failed`：既有用例「already_running 且轮次在两次轮询间走完」、node「点击时查询缓存里没有分镜」 |
| M11 | 去掉「回读在途顺延」 | `3 failed`：B⑥a、B⑥a'、node ⓑ |
| M12 | 去掉 30 秒硬上限（到期无成功回读即判） | `6 failed`：B⑥b、B⑥d、B⑥d'、node ⓒ / ⓓ /「起算之前的回读」 |
| M13 | 到期后不再触发回读（`shouldNudgeConfirmRead` 恒 false） | `8 failed`：B⑥c、B⑥c'、②、③、④、⑧b、node「到期、从未触发过」「限频」 |
| M14 | 重生 hook：`onAccepted` 返回 false 仍弹 toast | `1 failed`：B·契约[202 已受理] |
| M15 | 去掉闸门回读的限频 | `1 failed`：node「限频」（页面级不可观测，偏差 9） |
| M16 / M16b | 分镜页 / 重生页：闸门回读完成时原样写 `Date.now()` | `4 failed`：B⑥c、②、③、④ / `2 failed`：B⑥c'、⑧b |
| M17 / M17b | 重生页 / 分镜页：到期判定不看回读是否在途 | `1 failed`：B⑥a' / `1 failed`：B⑥a |
| M18 / M21 | 预览 hook：`onSyncError` / `onUnconfirmed` 返回 false 仍弹提示 | 各 `1 failed`：B④b[同步 4xx] / B④b[网络失败] |
| M19 / M20 | 重生 hook：`onSyncError` / `onUnconfirmed` 返回 false 仍弹提示 | `1 failed`：B·契约[同步 4xx] / `2 failed`：B·契约[网络失败]、B·超时后网络失败 |
| M22 | 重生页超时分支整个摘掉闸门（修前行为） | `3 failed`：B·超时后旧终态、B·迟到202、B·超时后网络失败 |
| M23 | 重生页迟到的 202 摘掉 timedOut 跟踪（修前行为） | `1 failed`：B·迟到202 |
| M24 | 重生页已超时释放的帧仍开确认窗 | `1 failed`：B·超时后网络失败 |
| M25 / M25b | 分镜页 / 重生页：开窗那次回读计入 `readDoneAt`（评审第 2 轮 medium 的修前行为） | 各 `1 failed`：B⑥d / B⑥d' |
| M26 / M26b | 分镜页 / 重生页：到期后闸门发起的回读不计入 `readDoneAt`（到期不再按 ⓐ 判） | `4 failed`：②、③、④、B⑥c / `2 failed`：⑧b、B⑥c' |
| M27 | 重生页：去掉 `already_running` 接管同一轮时补记点击快照（E2E 回归的修前行为） | `1 failed`：B·超时后重试同轮 |
| M28 | 重生页：补记点击快照不看「点击基线 = `started_at`」 | `1 failed`：B·他标签页同帧重试 |

- 36 条杀掉；M4 存活 = 不可观测（偏差 3）；M15 只红 node 用例（偏差 9）。评审第 2 轮修复后，「到期 → 闸门再读一次 → 判定」成了每次确认期限到期的必经路径（此前只在开窗那次回读失败时才走 ⓓ），ⓓ 相关变异的杀伤面随之变大：M13 4 → 8 红、M16 1 → 4 红、M16b 1 → 2 红、M12 4 → 6 红（新增红的是 ② / ③ / ④ / ⑧b / B⑥d / B⑥d'）。M26b 的期望红初写为「⑧b + B⑥a'」，后者未红：该场景把在途回读拖过 30 秒，硬上限 ⓒ 本就会判，与这条变异无关——订正期望后单独重跑，`⑧b`、`B⑥c'` 红。
- 驱动脚本与夹具自身的三处问题已修并重跑：① 初版把变异进程放在脱离跟踪的子 shell 里（结果只拿到一半）；② 改成「逐处从原始内容起手」后，同一文件两处改动的 M5 被第二处覆盖成半截变异而假存活——改为按文件累积后 M5 → B⑤ 红；③ 重生页测试夹具不复位 mock 实现，用例因变异提前失败时挂起的回读漏给后面所有用例——首轮明细里「M11 → 8 红」「M17 → 6 红」各有 5 条连锁假红，夹具修正后为 3 红 / 1 红。B⑥a / B⑧b 的初版断言也属同类假绿（见「各条做了什么」第 3 条与上表）。④ E2E 回归修复改了 `trackRegenAccepted`，旧变异 M3b / M23 的锚点随之失配——驱动在断言处中止两次（中止前未写盘、已写入的由 `finally` 按字节还原，事后核对工作区与运行前一致）；更新两条锚点并给驱动加 `--check` 模式（先把全部锚点校验一遍）后整套重跑，上表为终态。

## AI 评审记录（OCR）

- PR #96（`video-gen-accept-gate-frame-drift` → main）。**第 1 轮**（run 47779092604）：`Review complete: 5 finding(s) across 7 selected item(s).`——1 high / 1 medium / 3 low。
  - **high**（重生页 D5 失效：`frames = storyboard?.frames ?? []` + `!f ||` 让数据未加载时在途帧被静默遗忘）：**已修**——`frames` 未加载即返回，与分镜页同口径；用例 B⑤'（修复前红）、变异 M5b。见偏差 6。
  - **medium**（`!f ||` 与 `hasFrameDrifted` 重复，建议删 `!f ||`）：同根，随 high 处理，未按建议删——`!f` 是 TS 收窄所需，也是无快照条目「index 消失」的显式判定；D5 的守卫集中在 effect 开头一处（`hasFrameDrifted` 自身的空值保护留给逐帧循环、不提前返回的分镜页）。
  - **low**（超时后迟到的 202 留下孤儿锚点，建议在超时分支删快照与锚点）：**已修，但未按建议改**——孤儿来自 `trackRegenAccepted` 摘掉 timedOut，在超时分支删锚点治不了根，还会让超时后的终态失去代际保护。改为不摘 timedOut；用例 B·迟到202、变异 M23。顺这条路径查出并修掉同族缺陷「超时后以缓存里的上一轮终态立即结案」（用例 B·超时后旧终态、变异 M22）。
  - **low**（卸载后回读回调缺 mounted 守卫）：未修 → backlog。React 18+ 对已卸载组件的 `setState` 是无告警的空操作，无行为影响。
  - **low**（两页闸门逻辑重复，建议抽 `useAcceptGate`）：未修 → backlog。计划 §10.6 显式推迟。
  - 处置评论已留在 PR #96。
- **第 2 轮**（run 47783681305，推送评审第 1 轮修复之后）：`Review complete: 5 finding(s) across 7 selected item(s).`——2 medium / 3 low、无 high。
  - **medium ×2**（分镜页 / 重生页各一条，同一问题）：开窗时立即发起的那次回读把 `readDoneAt` 记在紧挨 `deadlineFrom` 的位置，到期复核时 ⓐ 恒成立、ⓓ「到期后再读一次」永不执行；服务端若在到期前最后一次轮询之后才写 running，已受理的轮次会被判「未送达」。**已修**：`nudgeConfirmRead` / `nudgeRegenConfirmRead` 加 `forVerdict` 参数，开窗那次传 `false` 不记 `readDoneAt`，只有到期后由 `shouldNudgeConfirmRead` 触发的那次才记；用例 B⑥d / B⑥d'（修复前红）、变异 M25 / M25b / M26 / M26b。这是对计划 D7 字面的细化，见偏差 12。
  - **low**（`trackRegen` 同一份查询缓存读两次）：**已修**，合并为一次读取。
  - **low**（重生页结案 effect 在 `frames` 未加载时整体返回，跳过所有在途帧的期限判定与硬上限，与分镜页口径不一）：未修 → backlog。只在「确认窗开着的同时分镜数据被卸载」时可达，此时时间轴不展示、用户看不到该帧。
  - **low**（两页闸门逻辑重复，建议抽共享 hook）：未修 → backlog（第 1 轮已登记，计划 §10.6 显式推迟）。
  - 处置评论已留在 PR #96。
  - **评审之外的发现**：本轮修复推送后 CI 的 `E2E Tests` 为红——本分支前三次推送其实均已红而未被核实。回归修复 `4f100029`，见偏差 13 与「各条做了什么」第 7 条；处置另见 PR 评论。
- **第 3 轮**（run 47793253615，推送 E2E 回归修复之后）：`Review complete: 7 finding(s) across 7 selected item(s).`——2 medium / 5 low、无 high。按「第 3 轮起仅 high 必修」执行：全部未修，处置评论已留在 PR #96。
  - **medium**（`hasFrameDrifted` 不识别「帧数不变的拖拽重排」，重排后跟踪会串到别的帧）：未修 → backlog。既有边界（跟踪按 index 存早于本批），本批的帧身份快照按计划 D4 只覆盖「帧数变化」；可达性有限——AI 分镜页没接重排，重生页只在 `task.status === "draft"` 时允许拖拽，而帧重生入口要求任务 ready / failed；能碰到的只有 draft 任务上批量配音的「首见 running」自动跟踪。根治须按重排映射迁移跟踪条目或改用帧 ID（计划 §10.1 / §10.12）。
  - **medium**（重生页数据未加载时整体返回，5 分钟兜底也不跑，与分镜页不一致；第 2 轮同题 low 的延伸）：未修 → backlog。只在「在途期间分镜数据被卸载」时可达，此时时间轴不展示；数据一回来，5 分钟超时按原 seenAt 立即生效，不会永久挂起。按建议改须让 effect 在无帧数据时继续跑期限判定，而占位响应里没有帧状态、拿它判「未送达」有误报风险——与分镜页对齐前要先定口径。
  - **low ×2**（判定用的回读会复用在途请求，可能读到到期前的数据；两页各一条）：**婉拒，前提不成立**——① 闸门只在「无在途回读」时才触发回读（`shouldNudgeConfirmRead` 对 `readInFlight` 返回 false，B⑥a / B⑥a' 钉住）；② TanStack Query v5.90 的 `refetch()` 默认 `cancelRefetch: true`，有缓存数据时会取消在途请求并新发一次，不会链到旧请求。
  - **low**（两页闸门逻辑重复，建议抽共享 hook）：未修 → backlog（第 1、2 轮已登记，计划 §10.6）。
  - **low**（回调签名 `void | boolean` 建议导出命名类型）：未修 → backlog；语义已写在回调 JSDoc，并由契约用例与变异 M14 / M18–M21 钉住。
  - **low**（路由页 `key={taskId}` 与分流层按 taskId 复位互为冗余）：**婉拒，有意为之**——两处是计划 P0-3 同时要求的，覆盖的入口不同（B⑧a / M6 与 B⑧b / M7），各自撤回都会红。
  - 合入：PR 侧 CI 六项全绿（含 E2E `249 passed / 2 flaky / 2 skipped`，flaky 为无关的 Agent 展示页布局与 Gallery 自动发送用例），`gh pr merge --rebase` 合入；rebase 后 10 个提交落在 main `6306a4b3..354cd671`（`6306a4b3` 帧漂移 + 路由 → `ff2923e3` 受理闸门 + 期限 → `051bc313` / `4a1521ca` / `4204a915` / `6685d49e` / `354cd671` changelog → `6b2ef877` / `0444dc39` / `b941c9c1` 评审与回归修复）。

## 未验证边界

- 未部署、未调用付费 API；全部为 jsdom + 真实 React / TanStack Query + 桩网络层。**「点击 → 202」在途窗口在实际部署里的命中率未实测**（取决于 POST 往返与轮询相位，计划 §1 P0-2a 同样标注未实测）；计划 §5 的部署后验收未执行。
- **单进程前提**：`already_running + null` 不退回旧语义的后端前提（`_update_storyboard` 临界区内无 await、占位登记在进程内）与上批同口径，只在单 Gateway 进程内成立；`GATEWAY_WORKERS` 调大即失效（部署侧已确认为 1）。
- 本地全套 E2E 为多 worker 并行跑（CI 为单 worker + 2 次重试），两侧的抖动项不同：本地抖 `chat-thread-recovery.spec.ts:961`，CI 抖两条 Agent 展示页布局用例；均与 video-gen 无关。全套以 PR 的 CI 结论为准。
- 既有退化路径未动（计划 D2 明示）：running 但帧上无时间戳时锚点写成 null → 退回「任一终态即结案」；「他标签页在点击前刚写完、本地缓存尚未刷新」的带时间戳终态会被当成本轮（`isAcceptedAfterBaseline` 的既有边界，宁可多认也不丢已付费结果）。
- 帧身份是兜底不是根治：只判「帧数变化 + 该 index 身份不符」。本地增删帧后的重映射、稳定帧 ID 未做（backlog）；点击时查询缓存里没有分镜的帧不判漂移，只靠 index 消失。
- `already_running + null` 的闸门无期限，只受 5 分钟兜底约束——到期提示的是「超时」而非「未送达」。其后端前提（`_update_storyboard` 临界区内无 await）一旦被打破，须加占位等待上限并把该情形纳入确认期限（backlog）。
- 课程分镜页（`remotion-course-storyboard.tsx`，ban 路径）仍从 202 才开始跟踪，没有点击闸门与确认窗（backlog）。
- **范围外发现**（已记入 backlog）：`_localize_image` 的 data-uri 分支对非法 base64 字符静默丢弃，可能写出 0 字节文件并返回成功（A2 已记）；`tests/test_frame_visual_operation_conflicts.py` 的夹具与 `_visual()` 对 `_regen_visual_inflight` 用同款 `getattr(…, set())` 兜底（A2 已记）；`_update_storyboard` 写盘失败会在任务目录留下 `storyboard.json.tmp`（A2 已记）。
- 评审第 1 轮两条 low 未修、已登记 backlog：卸载后回读回调的 `setState` 空操作（无 mounted 守卫）；两页闸门 / 确认期限逻辑重复未抽公共 hook（计划 §10.6）。
- 评审第 2 轮两条 low 未修、已登记 backlog：重生页 `frames` 未加载时整体返回、跳过期限判定（与分镜页口径不一）；两页逻辑重复未抽公共 hook（同上，第 1 轮已登记）。
- 评审第 3 轮未修项已登记 backlog：拖拽重排（帧数不变）不被识别为漂移（medium）、重生页数据未加载时 5 分钟兜底不跑（medium）、两页逻辑重复未抽公共 hook、回调签名未导出命名类型；另两条婉拒（「判定用回读复用在途请求」的前提不成立、路由 `key` 与分流层复位是有意的双保险），详见「AI 评审记录」。
- 2026-12-07 订正：本节首条「计划 §5 的部署后验收未执行」指代有误——本计划没有部署后验收条目（§11 明示本批不部署、不调付费 API、不跑 live），准确说法是「部署后的生效验证未做」。
- **到期判定的残余窗口**（评审第 2 轮修复之后）：判「未送达」凭的是到期后闸门触发的那次回读，服务端若在**这次读之后**才落盘 running，仍会被判未送达——窗口从「最后一次轮询 → 到期」收窄为「这次回读 → 之后」，未实测；回读一直失败时最长拖到距起算 30 秒（硬上限）。
