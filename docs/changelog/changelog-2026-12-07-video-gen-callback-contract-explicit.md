# Video-gen 重生回调契约改显式透传（面板 props 严格 boolean，源码正则守卫换行为断言）

> **状态**：已执行（2026-12-07；加固批收尾后的评审复核跟进，用户同日授权直接出分支 + PR、不经计划；分支 `video-gen-callback-contract-explicit` → main，PR #97；未部署，未调用付费 API）。评审第 1 轮：无 `high`，2 条 `medium`（同一问题：课程两组件 props 仍是 `=> void`）已修，见「评审处置」。
> **TL;DR**：加固批把 `onSyncError` / `onAccepted` / `onUnconfirmed` 的返回值接进了 `useRegenerateFrame`（返回 `false` = 父组件已不再跟踪该帧 → hook 跳过该次 toast），但透传层是「包装箭头的隐式返回」：`FrameOpsPanel` 的 props 仍声明 `=> void`，靠 `(i) => cb?.(i)` 的隐式返回把 `false` 带下去，tsc 看不见——谁把箭头改成块体，返回值静默变 `undefined`，守卫无声失效。
> **做法**：透传改成**原样透传**（链路上不再有可被改坏的箭头）；父组件依赖返回值的三层（`FrameOpsPanel`、`RemotionCourseFrameOps`）props 改成严格的 `=> boolean`；父组件两种形态都有的 `RemotionCourseAssetArea` 用新导出的命名类型 `TrackedCallback`（= hook 选项的 `void | boolean`）；原先对面板源码的三条正则断言，换成穿过**真实面板 + 真实 hook** 的行为断言（AI 管线形态 7 条 + 课程形态 10 条），另加一条「真实面板挂在真实详情页上」的接线行为断言。
> **为什么不是一律「props 改成 `void | boolean`」**：`void` 可赋给 `void | boolean`，块体箭头照样通过 tsc，漏洞原样留着；父组件依赖返回值时只有严格 `boolean` 才报 `TS2322`（对照变异 C7 实测）。
> **影响面**：`video-gen-frame-ops-panel.tsx`、`remotion-course-frame-ops.tsx`、`remotion-course-asset-area.tsx`、`hooks.ts`（仅类型：导出 `TrackedCallback` 并用于两个 hook 的选项类型）+ 两个测试文件。**行为零变化**——源码改动全部是透传写法、类型与注释。

## 根因与修法

- **根因**：`useRegenerateFrame` 的选项类型是 `=> void | boolean`，读返回值用 `!== false`（「返回 undefined 视为仍在跟踪」）。透传层写的是 `onUnconfirmed: onRegenUnconfirmed && ((i: number) => onRegenUnconfirmed(i))`，而 props 声明为 `=> void`。concise 箭头恰好把返回值带下去了，但这层契约对 TypeScript 不可见：把箭头改成块体 `{ cb(i); }`，tsc 不报错，「父组件已不再跟踪 → 不弹 toast」就无声失效。原守卫是三条针对面板源码的正则（`video-gen-detail-regen-confirm.dom.test.tsx` 的「接线」用例）。
- **修法**：
  1. 三个组件（`FrameOpsPanel`、`RemotionCourseFrameOps`、`RemotionCourseAssetArea`）把父组件回调**原样**交给 `useRegenerateFrame`（`onSyncError: onRegenSyncError` 等），不再包箭头。`onMutate: onRegenStart`、`onUnconfirmed: onRegenUnconfirmed`（未接确认窗时为 `undefined`，hook 据此维持旧行为——与原 `onRegenUnconfirmed && …` 写法等价）。`usePreviewFrame` 的唯一调用点（分镜页）本就直接传页面自己的处理器，不涉及。
  2. props 类型按**父组件的实际形态**分两档（评审第 1 轮后定稿，见「评审处置」）：
     - 严格 `=> boolean`：`FrameOpsPanel`、`RemotionCourseFrameOps`——父组件依赖返回值（详情页的处理器本就声明返回 `boolean`）。父组件不再返回 boolean 时 `TS2322`（C6 / D7）。
     - `TrackedCallback`（`void | boolean`，自 `hooks.ts` 导出，两个 hook 的选项类型与它同源）：`RemotionCourseAssetArea`——它同时被详情页链路（boolean 处理器）和课程分镜页（只传 `onRegenAccepted`、不返回值）渲染，收紧成 `boolean` 会级联进分镜页。
  3. 守卫换成行为断言：新增 `video-gen-frame-ops-panel-contract.dom.test.tsx`（真实面板 + 真实 hook）。AI 管线形态 7 条：三路回调各一条「返回 false → 不弹」加一条「返回 true → 照常弹」的对照，另加一条「未接确认窗 → 维持旧行为」。课程形态 10 条（评审第 1 轮补）：真实 `FrameOpsPanel(videoType="remotion_course")` → 真实 `RemotionCourseFrameOps` / `RemotionCourseAssetArea` → 各自的真实 hook 实例，「重生配音」与「重新生成配图」两个入口 × 三路回调，另加课程分镜页那种父组件（处理器不返回值、不接确认窗）2 条。`video-gen-detail-regen-confirm.dom.test.tsx` 的面板 mock 加 `h.realPanel` 开关，新增「真实面板挂在真实详情页上：POST 网络失败走确认窗而不是立即释放」一条，mock 分支的接线同步改为原样透传；原「接线」源码正则用例删除。

## RED / GREEN 记录

- **新守卫在改动前即绿（守卫非 RED）**：AI 形态 7 条在实现未动时 `Tests  7 passed (7)`、课程形态 10 条在类型改动前与已有 7 条一起 `17 passed (17)`——现状代码的 concise 箭头本来就能把 `false` 带到 hook；本批是行为不变的防御性重构，这些守卫防的是「透传链以后被改坏」，有效性由变异证明（下两表）。
- **旧正则用例在实现改完后红**：`AssertionError: expected '"use client";…' to match /onUnconfirmed:\s*onRegenUnconfirmed &&/`——它钉的正是被替换掉的写法，随后由行为断言接管并删除。
- **接线行为用例**（真实面板 + 真实详情页）在实现改动后写的，出生即绿；守「详情页把 `onRegenUnconfirmed` 传给面板」，由变异 C5 钉住。
- **类型级没有可 RED 的断言**：`=> void` 与 `=> void | boolean` 的 props 在 TS 里互相可赋值，改类型前后的 tsc 都是绿的；类型的约束力只体现在「父组件不再返回 boolean」（C6 / D7 必须红）。

## 变异记录（临时改 → 跑红 → 按字节还原；未进提交）

首批（C 系列，AI 管线形态）：

| # | 变异 | 结果 |
|---|---|---|
| C1 | 面板：`onUnconfirmed` 重新包成块体箭头（返回值静默变 undefined） | `1 failed`：契约·确认窗 POST 网络失败、父组件 onRegenUnconfirmed 返回 false |
| C2 | 面板：`onSyncError` 重新包成块体箭头 | `1 failed`：契约·同步4xx 父组件 onRegenSyncError 返回 false |
| C3 | 面板：`onAccepted` 重新包成块体箭头 | `1 failed`：契约·受理 202、父组件 onRegenAccepted 返回 false |
| C4 | 面板：漏接 `onUnconfirmed`（整行删掉） | `3 failed`：契约·确认窗 ×2、接线（行为级） |
| C5 | 详情页：JSX 漏传 `onRegenUnconfirmed` | `8 failed`：接线（行为级）+ 既有确认窗用例 7 条 |
| C6 | 详情页：`handleRegenUnconfirmed` 不再返回 boolean | `tsc --noEmit` exit 2：`TS2322: Type '(i: number) => true \| undefined' is not assignable to type '(frameIndex: number) => boolean'` |
| C7 | **对照**：面板 props 放宽回 `void \| boolean` + C6 | `tsc --noEmit` exit 0（不报错）——即评审建议的写法拦不住这个回归 |

评审第 1 轮（D 系列，课程形态；在 17 条守卫上跑）：

| # | 变异 | 结果 |
|---|---|---|
| D1 | `RemotionCourseFrameOps`：`onUnconfirmed` 重新包成块体箭头 | `1 failed`：课程形态·重生配音 · 确认窗 POST 网络失败、父组件 onRegenUnconfirmed 返回 false |
| D2 | `RemotionCourseAssetArea`：`onUnconfirmed` 重新包成块体箭头 | `1 failed`：课程形态·素材区重新生成配图 · 确认窗 POST 网络失败、父组件 onRegenUnconfirmed 返回 false |
| D3 | `RemotionCourseFrameOps`：不再把 `onRegenUnconfirmed` 转发给素材区 | `2 failed`：课程形态·素材区重新生成配图 · 确认窗（返回 false）+ 确认窗对照（素材区的 hook 退回旧行为） |
| D4 | `FrameOpsPanel` 课程分支：漏转发 `onRegenSyncError` | `2 failed`：两个入口 · 同步4xx 父组件 onRegenSyncError 返回 false |
| D5 | `RemotionCourseAssetArea`：`onAccepted` 重新包成块体箭头 | `1 failed`：课程形态·素材区重新生成配图 · 受理 202、父组件 onRegenAccepted 返回 false |
| D6 | `RemotionCourseFrameOps`：`onSyncError` 重新包成块体箭头 | `1 failed`：课程形态·重生配音 · 同步4xx 父组件 onRegenSyncError 返回 false |
| D7 | 类型级：`FrameOpsPanel` 课程分支把回调包成块体箭头再传给 `RemotionCourseFrameOps` | `tsc --noEmit` exit 2：`TS2322: Type '(i: number) => void' is not assignable to type '(frameIndex: number) => boolean'`（`video-gen-frame-ops-panel.tsx(181,9)`） |
| D8 | **对照**：`RemotionCourseFrameOps` 把回调包成块体箭头再传给素材区（props 为 `TrackedCallback`，收 `void`） | `tsc --noEmit` exit 0（不报错）——这一层确实没有类型把关，由 D9 兜 |
| D9 | 同一处（D8 的写法）交给行为级守卫 | `1 failed`：课程形态·素材区重新生成配图 · 同步4xx 父组件 onRegenSyncError 返回 false |

- 两个驱动脚本都先以 `--check` 模式校验全部锚点各恰好命中一次，再执行。
- C 系列还原后复核：`Tests  28 passed (28)`、`tsc --noEmit` exit 0；D 系列还原后复核：`Tests  17 passed (17)`、`tsc --noEmit` exit 0，工作区与运行前一致（只有本轮 4 个文件的改动）。

## 评审处置

**第 1 轮（OpenCodeReview，无 `high`，2 条 `medium`）**——两条行内评论是同一个问题，均**已修**：`remotion-course-frame-ops.tsx:70`、`remotion-course-asset-area.tsx:112`——改成原样透传后 props 仍是 `=> void`，与 `FrameOpsPanel` 的 `=> boolean` 不一致，类型层面看不出「返回值会传给 hook」。

- **`RemotionCourseFrameOps`：采用评审的首选建议（严格 `boolean`）。** 核实调用点：它唯一的父组件就是 `FrameOpsPanel` 的课程分支，转发的是详情页的处理器（严格 `boolean`）——不会级联。
- **`RemotionCourseAssetArea`：采用评审给出的备选（与 hook 一致的 `void | boolean`），落成命名类型 `TrackedCallback`。** 它有两个父组件：上面那条链，以及课程分镜页（只传 `onRegenAccepted`、不返回值）。收紧成 `boolean` 会级联要求分镜页的处理器返回值，而分镜页没有「不再跟踪」的概念，返回值只能是无意义的常量。
- **核实意见时发现本批首版的一处错误表述，一并订正**：首版 changelog 把课程两组件记为「父页面回调本就不返回值、无行为差异，没有行为级守卫」。这只对课程分镜页成立——课程任务的**详情页**上，会返回 `false` 的处理器经 `FrameOpsPanel` → `RemotionCourseFrameOps` → `RemotionCourseAssetArea` 到达各自的 hook 实例，返回值在运行时是有用的。已补 10 条课程形态守卫（D 系列证明有效），并把课程两组件里「守卫见 AI 形态用例」的注释改成属实。
- 未采纳的部分：无。评审没有要求给课程分镜页加返回值，也没有触及 `FrameOpsPanel` 的严格 `boolean`。

## 验收记录

- AI 形态新守卫（实现未动）`cd frontend && pnpm exec vitest run tests/unit/components/workspace/video-gen/video-gen-frame-ops-panel-contract.dom.test.tsx` → `Tests  7 passed (7)`；课程形态 10 条（类型改动前）→ 同文件 `Tests  17 passed (17)`
- 三份 dom（终态）`pnpm exec vitest run tests/unit/components/workspace/video-gen/video-gen-frame-ops-panel-contract.dom.test.tsx tests/unit/components/workspace/video-gen/video-gen-detail-regen-confirm.dom.test.tsx src/components/workspace/video-gen/remotion-course-options.dom.test.tsx` → `Test Files  3 passed (3)` / `Tests  51 passed (51)`
- 两目录回归 `pnpm exec vitest run tests/unit/core/video-gen tests/unit/components/workspace/video-gen` → `Test Files  90 passed (90)` / `Tests  738 passed (738)`
- `pnpm exec tsc --noEmit -p .` → exit 0（课程分镜页一行未改即通过：它不返回值的处理器仍可传给素材区）；改动文件 `pnpm exec eslint --ext .ts,.tsx <文件>` → 0 problems；`pnpm exec prettier --check <文件>` → `All matched files use Prettier code style!`
- 前端 `make check`（eslint + tsc + prettier + knip + i18n 存活检测）→ exit 0（knip 无未使用导出，只有既有的 knip.json 配置提示；`i18n key 存活检测通过：829 个叶子全活`）
- 全量后端 `cd backend && CI=true PYTHONPATH=. uv run pytest tests/ -q -n auto --dist loadfile`（后台）→ `11180 passed, 108 skipped, 564 warnings in 103.62s (0:01:43)`，exit 0（本批无后端改动）
- 前端 `pnpm check`（后台，终态）→ exit 0（eslint `0 errors, 120 warnings`，均为存量；`All matched files use Prettier code style!`）；`pnpm test` → exit 0（`Test Files  331 passed (331)` / `Tests  2703 passed (2703)`；首批终态 2693 条 + 本轮 10 条课程形态守卫）
- 本地全套 E2E `cd frontend && pnpm exec playwright test` → exit 0（`250 passed (3.7m)` / `3 skipped` / `0 failed`，无 flaky）
- `python3 scripts/check_docs_convention.py` → exit 0（`OK 仓库治理约定全过`）
- PR #97 CI（首轮 head `a01a1c9a`）→ 6 项全部 `COMPLETED/SUCCESS`（含 `e2e-tests`）；评审第 1 轮处置后一次推送，CI 结果见 PR。

## 未验证边界

- **课程分镜页那条父组件链路只有素材区直挂的 2 条守卫**（处理器不返回值 → 照常提示；不接确认窗 → 维持旧行为）：分镜页自身的跟踪逻辑不在本批范围，也未做页面级行为断言。
- **`TrackedCallback` 这一层没有类型把关**：素材区的 props 收 `void`，往下再包一层块体箭头 tsc 不报（对照变异 D8）——这是「父组件本就不返回值」的必然代价，由行为级守卫兜（D9）。hook 选项类型同理。
- **详情页在课程任务上的页面级接线没有单独的行为断言**（AI 形态有「真实面板挂在真实详情页上」一条）：课程形态守的是 `FrameOpsPanel` 课程分支 → 课程组件 → hook 这一段，用的是真实面板。
- 未部署、未调用付费 API。
