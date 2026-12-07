# Video-gen 重生回调契约改显式透传（面板 props 严格 boolean，源码正则守卫换行为断言）

> **状态**：已执行（2026-12-07；加固批收尾后的评审复核跟进，用户同日授权直接出分支 + PR、不经计划；分支 `video-gen-callback-contract-explicit` → main；未部署，未调用付费 API）。
> **TL;DR**：加固批把 `onSyncError` / `onAccepted` / `onUnconfirmed` 的返回值接进了 `useRegenerateFrame`（返回 `false` = 父组件已不再跟踪该帧 → hook 跳过该次 toast），但面板到 hook 之间是「包装箭头的隐式返回」：`FrameOpsPanel` 的 props 仍声明 `=> void`，靠 `(i) => cb?.(i)` 的隐式返回把 `false` 带下去，tsc 看不见——谁把箭头改成块体，返回值静默变 `undefined`，守卫无声失效。
> **做法**：三处透传改成**原样透传**（链路上不再有可被改坏的箭头）；`FrameOpsPanel` 的三个回调 props 改成严格的 `=> boolean`；原先对面板源码的三条正则断言，换成穿过**真实面板 + 真实 hook** 的 7 条行为断言，另加一条「真实面板挂在真实详情页上」的接线行为断言（取代 `expect(detailSrc).toContain("onRegenUnconfirmed=")`）。
> **为什么不是评审建议的「props 改成 `void | boolean`」**：`void` 可赋给 `void | boolean`，块体箭头照样通过 tsc，漏洞原样留着；只有严格 `boolean` 才报 `TS2322`（对照变异 C7 实测）。
> **影响面**：`video-gen-frame-ops-panel.tsx`、`remotion-course-frame-ops.tsx`、`remotion-course-asset-area.tsx` 各几行 + 两个测试文件。**行为零变化**（纯防御性重构）。

## 根因与修法

- **根因**：`useRegenerateFrame` 的选项类型是 `=> void | boolean`，读返回值用 `!== false`（「返回 undefined 视为仍在跟踪」）。透传层（`FrameOpsPanel` → hook）写的是 `onUnconfirmed: onRegenUnconfirmed && ((i: number) => onRegenUnconfirmed(i))`，而 props 声明为 `=> void`。concise 箭头恰好把返回值带下去了，但这层契约对 TypeScript 不可见：把箭头改成块体 `{ cb(i); }`，或把 props 的实现改成不返回，tsc 都不报错，「父组件已不再跟踪 → 不弹 toast」就无声失效。原守卫是三条针对面板源码的正则（`video-gen-detail-regen-confirm.dom.test.tsx` 的「接线」用例）。
- **修法**：
  1. 三个组件（`FrameOpsPanel`、`RemotionCourseFrameOps`、`RemotionCourseAssetArea`）把父组件回调**原样**交给 `useRegenerateFrame`（`onSyncError: onRegenSyncError` 等），不再包箭头。`onMutate: onRegenStart`、`onUnconfirmed: onRegenUnconfirmed`（未接确认窗时为 `undefined`，hook 据此维持旧行为——与原 `onRegenUnconfirmed && …` 写法等价）。
  2. `FrameOpsPanel` 的 `onRegenSyncError` / `onRegenAccepted` / `onRegenUnconfirmed` 改成严格的 `=> boolean`。详情页的三个处理器本来就声明返回 `boolean`，无需改动。
  3. 守卫换成行为断言：新增 `video-gen-frame-ops-panel-contract.dom.test.tsx`（真实面板 + 真实 hook，7 条：三路回调各一条「返回 false → 不弹」加一条「返回 true → 照常弹」的对照，另加一条「未接确认窗 → 维持旧行为」）；`video-gen-detail-regen-confirm.dom.test.tsx` 的面板 mock 加 `h.realPanel` 开关，新增「真实面板挂在真实详情页上：POST 网络失败走确认窗而不是立即释放」一条，mock 分支的接线同步改为原样透传；原「接线」源码正则用例删除。
- **hook 侧不动**：选项类型保持 `=> void | boolean`——课程分镜页等调用方的回调本就不返回值。因此原评审建议（第 3 轮 low）的「导出命名类型」没有做：那治不了本问题（见上）。

## RED / GREEN 记录

- **新守卫在改动前即绿（守卫非 RED）**：`video-gen-frame-ops-panel-contract.dom.test.tsx` 7 条在实现未动时 `Tests  7 passed (7)`——现状代码的 concise 箭头本来就能把 `false` 带到 hook；本批是行为不变的防御性重构，这 7 条守的是「透传链不再被改坏」，有效性由下面的变异证明。
- **旧正则用例在实现改完后红**：`AssertionError: expected '"use client";…' to match /onUnconfirmed:\s*onRegenUnconfirmed &&/`——它钉的正是被替换掉的写法，随后由行为断言接管并删除。
- **接线行为用例**（真实面板 + 真实详情页）在实现改动后写的，出生即绿；守「详情页把 `onRegenUnconfirmed` 传给面板」，由变异 C5 钉住。

## 变异记录（临时改 → 跑红 → 按字节还原；未进提交）

| # | 变异 | 结果 |
|---|---|---|
| C1 | 面板：`onUnconfirmed` 重新包成块体箭头（返回值静默变 undefined） | `1 failed`：契约·确认窗 POST 网络失败、父组件 onRegenUnconfirmed 返回 false |
| C2 | 面板：`onSyncError` 重新包成块体箭头 | `1 failed`：契约·同步4xx 父组件 onRegenSyncError 返回 false |
| C3 | 面板：`onAccepted` 重新包成块体箭头 | `1 failed`：契约·受理 202、父组件 onRegenAccepted 返回 false |
| C4 | 面板：漏接 `onUnconfirmed`（整行删掉） | `3 failed`：契约·确认窗 ×2、接线（行为级） |
| C5 | 详情页：JSX 漏传 `onRegenUnconfirmed` | `8 failed`：接线（行为级）+ 既有确认窗用例 7 条 |
| C6 | 详情页：`handleRegenUnconfirmed` 不再返回 boolean | `tsc --noEmit` exit 2：`TS2322: Type '(i: number) => true \| undefined' is not assignable to type '(frameIndex: number) => boolean'` |
| C7 | **对照**：面板 props 放宽回 `void | boolean` + C6 | `tsc --noEmit` exit 0（不报错）——即评审建议的写法拦不住这个回归 |

- 6 条「必须红」全红，1 条对照符合预期。驱动脚本先以 `--check` 模式校验全部 7 条锚点各恰好命中一次，再执行。
- 还原后复核：`Tests  28 passed (28)`、`tsc --noEmit` exit 0，工作区与运行前一致。

## 验收记录

- 新守卫（实现未动）`cd frontend && pnpm exec vitest run tests/unit/components/workspace/video-gen/video-gen-frame-ops-panel-contract.dom.test.tsx` → `Tests  7 passed (7)`
- 三份 dom（终态）`pnpm exec vitest run tests/unit/components/workspace/video-gen/video-gen-frame-ops-panel-contract.dom.test.tsx tests/unit/components/workspace/video-gen/video-gen-detail-regen-confirm.dom.test.tsx src/components/workspace/video-gen/remotion-course-options.dom.test.tsx` → `Test Files  3 passed (3)` / `Tests  41 passed (41)`
- 两目录回归 `pnpm exec vitest run tests/unit/core/video-gen tests/unit/components/workspace/video-gen` → `Test Files  90 passed (90)` / `Tests  728 passed (728)`
- `pnpm exec tsc --noEmit -p .` → exit 0；改动文件 `pnpm exec eslint --ext .ts,.tsx <5 个文件>` → 0 problems；`pnpm exec prettier --check <5 个文件>` → `All matched files use Prettier code style!`
- 全量后端 `cd backend && CI=true PYTHONPATH=. uv run pytest tests/ -q -n auto --dist loadfile`（后台）→ `11180 passed, 108 skipped, 571 warnings in 183.18s (0:03:03)`，exit 0（本批无后端改动）
- 前端 `pnpm check`（后台，终态）→ exit 0（eslint `0 errors, 120 warnings`，均为存量；`All matched files use Prettier code style!`）；`pnpm test` → exit 0（`Test Files  331 passed (331)` / `Tests  2693 passed (2693)`；上批终态 330 文件 / 2686 条 + 本批 1 文件 / 7 条）（上批终态 330 文件 / 2686 条 + 本批 1 文件 / 7 条）
- 本地全套 E2E `cd frontend && pnpm exec playwright test`（面板被全部重生 E2E 用例使用）→ exit 0（`250 passed (3.1m)` / `3 skipped` / `0 failed`，无 flaky；其中 video-gen 8 个 spec 共 48 条，`video-gen-frame-regen.spec.ts` 22 条全部经过真实面板）
- `python3 scripts/check_docs_convention.py` → exit 0（`OK 仓库治理约定全过`）

## 未验证边界

- **课程页两个组件的同样修法没有行为级守卫**：`remotion-course-frame-ops.tsx` / `remotion-course-asset-area.tsx` 的父页面（课程分镜页）回调本就不返回值、也没有确认窗，包装箭头丢不丢返回值都无行为差异；既有 `remotion-course-options.dom.test.tsx` 把 `useRegenerateFrame` 整个桩掉，验不到这一层。改它们只为去掉同款易碎写法。
- **hook 选项类型仍容忍 `void`**：若有人绕过 `FrameOpsPanel` 直接给 hook 传一个块体箭头包装，tsc 不拦；`FrameOpsPanel` 这条链上已没有包装，父组件处理器由严格 props 把关（C6）。
- 未部署、未调用付费 API。
