# 运营后台真实约束版实施记录

> **对应计划**：`docs/plans/2026-12-03-admin-console-real-constraints-plan.md`（执行日 2026-12-04，分支 `admin-console-real-constraints`）
> **TL;DR**：不改动后端/表/配置/依赖，新增 `/workspace/usage` 个人用量路由并将管理员运营台重组为「运营总览 / Agent 运行 / 用量与成本 / 定价管理」四模块。关键决策 = 按后端真实时间窗与 null 语义对齐（`total_cost_all` / `unpriced_calls` / `cost_breakdown` 三态、媒体行级 null 分量文案、逐列已核算小计、去掉 CNY 兜底、定价双区 `hidden` 保持挂载），页头控件与刷新条按模块收敛。影响面 = 仅 `frontend/` 与 `docs/`，常规前端构建发布即可。

## 主要变更

1. **独立个人用量入口与兼容路由**（`feat(usage)`）：
   - 新增 `/workspace/usage` 承载所有已认证角色的 `PersonalUsagePage`。
   - `nav-routes.ts` 导出 `navItemsForRole(isAdmin)`，侧栏与 ⌘K 同源消费：管理员同时见「我的用量」与「运营后台」，普通用户只见「我的用量」。
   - `ConsoleRolePage` 按 `useAuth()` 三态分流：匿名返回 `null`（交由壳层登录跳转）、普通用户 `useEffect` 内 `router.replace("/workspace/usage")` 且零 console/usage 查询、管理员渲染 `ConsolePage`。
2. **四模块外壳与查询所有权**（`refactor(console)`）：
   - `ConsolePage` 收敛为 admin-only 四模块外壳（`overview` / `runs` / `cost` / `pricing`），同一时刻只挂载当前模块。
   - 页头用户选择器仅在 `overview`/`runs`/`cost` 显示，周期选择器仅在 `overview`/`cost` 显示；定价模块不渲染用户选择器、周期选择器、新鲜度与刷新。
   - 新增 `ConsoleRefreshBar`，各模块基于自身全部查询 `dataUpdatedAt` 渲染新鲜度并触发 `invalidateQueries({ queryKey: ["console"] })`。
3. **真实总览与全时段用户运行概览**（`feat(console)`）：
   - `ConsoleStatCards` 实现 `total_cost_all` 三态（数值 / 显式 null 不可汇总不回退 / 字段缺失切换旧接口卡名）、`unpriced_calls` 与 `cost_breakdown` 缺失不作 0。
   - `ConsoleCostChart` 补齐 loading/error/retry 四态，去掉 `currency ?? "CNY"` 兜底并标注「币种未知」。
   - 新增全时段 `ConsoleUsersTable`（点击邮箱下钻清空 status、复位 offset、切到运行页），`ConsoleUserPicker` 补错误态与重试；总览补失败/高 Token/未计价三处异常入口。
4. **全时段 Agent 运行列表与用量成本口径对齐**（`fix(console)`）：
   - 运行面板移除 `emptyRunsInWindow` 窗口文案，请求失败且无数据时分页栏不误显空态。
   - `ConsoleExternalCallsPanel` 并入 `ConsoleCompositionPanel` 供应商维度，采用六列（供应商/媒体类型/调用次数/真实回传/价目估算/已核算成本）、逐列已核算小计（注明不含行数）、行级 null 分量文案、类型筛选空态三分、去掉 CNY 兜底与底部重复类型汇总；`fetchConsoleLlmUsage` 补传 `tz_offset_minutes`，未映射 domain 原样显示。
5. **非卸载式定价视图收拢**（`refactor(console)`）：
   - `ConsolePricingPanel` 以 `hidden` 属性切换模型与媒体编辑区，双区保持挂载以在视图切换与交叉保存间保留草稿；媒体价目为空时照常挂载并显示空态；拆分模型价目、模型名册与媒体价目各自的错误与重试，三条写路径保持不变。

## 验收记录

- `cd frontend && pnpm test` → 全量前端单元与 DOM 测试通过（exit 0）
- `cd frontend && pnpm check` → ESLint 0 errors、tsc --noEmit 0 errors、Prettier 通过（exit 0）
- `cd frontend && DEER_FLOW_AUTH_DISABLED=1 pnpm exec playwright test tests/e2e/console-real-constraints.spec.ts tests/e2e/console-usage-chart.spec.ts tests/e2e/sidebar.spec.ts` → 默认 mock lane 全部通过（覆盖四模块、90 天 `tz_offset_minutes`、用户下钻、供应商双类型分行、定价无页头控件与 `hidden` 可见性、1440px & 390px 布局无横向溢出）
- `cd frontend && pnpm exec playwright test -c playwright.personal-usage.config.ts` → 个人用量真实鉴权 lane 4/4 passed（含普通用户访问 `/workspace/console` 重定向 `/workspace/usage` 且零 `/api/console/*`、`/api/admin/*` 请求）
- `cd backend && uv run pytest tests/test_console_router.py tests/test_personal_usage_router.py -q` → `95 passed, 1 warning in 18.39s`（未改任何后端代码）
- `make check` → 见合并前 CI 与本地门禁全绿记录
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过`

## 部署注意项

- 无新增/修改后端接口、数据库表/迁移、`config_version` 或生产依赖。
- 部署只需常规 frontend 构建发布即可生效。

## 已知边界（后端既有，本批不改）

- 媒体聚合失败被 `/console/usage` 捕获后置零（`console.py:1091-1098`），前端无法与无数据区分。
- stats / usage 未下发 `cost_status` / `currency_conflict`，`total_cost_all: null` 统一显示「无法汇总完整成本」。
- `/external-calls` 聚合未带币种与混币守卫，前端已去除 `CNY` 兜底并在币种缺失时标注「币种未知」。
- 媒体行级无金额原因（免费/失败/未计价）响应未逐行区分，前端按分量显示「—」。
- 定价模块同区多行草稿在保存单行后随服务端数据引用变化重置，离开定价模块卸载面板静默放弃草稿。
