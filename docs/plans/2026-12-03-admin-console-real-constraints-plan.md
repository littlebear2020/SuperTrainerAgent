# 运营后台真实约束版实施计划

> **状态**：已执行（2026-12-04，任务 0–7 全部完成；changelog 见 `docs/changelog/changelog-2026-12-04-admin-console-real-constraints.md`）；定稿日 2026-12-03；基准 commit `4a86cfc8`。
> **TL;DR**：不新增后端接口/表/配置/生产依赖，为管理员补回独立「我的用量」，并把运营台重组为「运营总览 / Agent 运行 / 用量与成本 / 定价管理」。关键决策 = 数值语义一律按后端真实时间窗与 null 语义对齐（「指标契约矩阵」），页头控件与查询所有权按模块收敛（定价模块不出现对它无作用的用户筛选 / 刷新 / 新鲜度），并修掉「混币时把对话 LLM 成本显示成全链路成本」的既有缺陷；定价三条写路径保持现状。影响面 = 仅 frontend（console/usage 组件、导航、i18n、测试）+ 执行文档，不动后端与部署。
> **For agentic workers:** REQUIRED SUB-SKILL：使用 `executing-plans`（单执行者、单工作区）或用户明确选择的 `subagent-driven-development` 逐任务实施；每个任务先写失败测试并保留 RED 证据，再最小实现、定向回归、独立提交。未经用户评审本计划，不得开始产品代码修改。

**Goal**：让管理员同时拥有个人用量与平台运营入口，并将现有运营后台重组为四个真实、口径可解释且字段可追踪、无虚构功能的模块。

**Architecture**：新增 `/workspace/usage` 承载所有用户的个人用量，`/workspace/console` 承载管理员运营台；普通用户访问旧 console 深链时重定向到 usage，权限仍由现有 AuthProvider 与 gateway scope 双重约束。运营台页面持有模块、周期、用户范围、运行筛选与定价视图状态；**查询所有权归各模块面板**，页头只保留对当前模块有作用的控件；同一时刻只挂载当前模块；不向生产代码导入 `temp/` Demo。

**Tech Stack**：Next.js 16、React 19、TypeScript 5.8、Tailwind CSS 4、TanStack Query 5、Vitest 4 + happy-dom、Playwright Chromium；后端只读复用 FastAPI 现有接口，不修改 Python 实现。

**Spec / 设计依据**：
- `temp/2026-12-03-admin-console-demo/bundle.html`：已评审的「真实约束版」交互与视觉原型（四模块信息架构、入口形态以它为准；页头的刷新在 Demo 里是 mock 假动作，`src/App.tsx:48-55`，生产以真实查询为准）。
- `temp/2026-12-03-admin-console-demo/src/mock-api.ts`：Mock 所使用的现有 API 响应类型；生产实现只参照其数据边界，不导入该文件。
- `temp/2026-12-03-admin-console-demo/src/cost-panel.tsx`：供应商表的列结构（供应商 / 媒体类型 / 调用次数 / 真实回传 / 价目估算 / 已核算成本）。
- `frontend/src/core/console/types.ts`、`frontend/src/core/usage/types.ts`：生产字段的单一事实源。
- **数值语义的唯一依据是后端**：`backend/app/gateway/routers/console.py`（stats `:706-835` / usage `:942-1135` / users `:1145-1177` / llm-usage `:1187-1270` / external-calls `:1280-1426`）与 `backend/app/gateway/_shared/task_cost.py`（`evaluate_media_call` `:78-105`、`aggregate_media_cost` `:108-176`）。**不以 Demo mock 的汇总公式作为契约证据**——例：`mock-api.ts:241` 把 `/usage.total_cost` 写成 stats 的对话成本，真实接口（`console.py:991`、`:1024-1036`）是对话 + 非对话 LLM 合计。测试夹具按后端响应模型与聚合逻辑推导。
- `docs/plans/2026-11-19-personal-usage-optimization-plan.md`：个人用量已有权限与成本口径；仅作现行约束参照，不修改旧计划。

## 指标契约矩阵

每个展示位只允许读取下表指定的字段；口径说明文案必须与「时间窗」「范围」两列一致。行号指 `backend/app/gateway/routers/console.py`。

| 展示位 | 数据源 | 时间窗 | 范围 / 聚合键 | null · 错误的含义 |
|---|---|---|---|---|
| Agent 运行数 / 进行中 / 失败（含超时） | `stats.total_runs` / `active_runs` / `failed_runs` | 滚动 N×24h（`:722`） | 仅对话 run（`operation_kind=run`） | 恒为数值；请求失败走错误条，不得显示成 0 |
| Agent Token | `stats.total_tokens` | 滚动 N×24h | 对话 run，含子代理 | 同上 |
| 高 Token 运行 | `stats.over_threshold_runs` | 滚动 N×24h | `total_tokens` ≥ 配置阈值 | 同上；界面不写死阈值数值 |
| 全链路已核算成本 | `stats.total_cost_all` + `cost_breakdown` | 滚动 N×24h | 已计价 LLM（对话 + 非对话）+ 媒体；未计价调用不计入 | 见下方「三态」 |
| 未计价调用 | `stats.unpriced_calls`（响应级计数） | 滚动 N×24h | 仅「成功且应计费但无价目行」的调用（`task_cost.py:103-104`） | 数值；字段缺失 = 旧后端，不得当成 0 |
| Token 趋势 | `usage.days[]` | 本地自然日，含今天（`:952-955`） | 对话 run + `llm_bookkeeping` | 当日 `cost` 可为 null |
| 媒体花费趋势 | `external-calls.by_date` | 本地自然日（`:1291-1295`） | 外部媒体调用 | 无 null（缺失日补 0，`:1410-1411`） |
| 模型（LLM）构成 | `usage.by_model` | 本地自然日 | model（对话 + 非对话） | `cost` null = 未计价 |
| 供应商（媒体）构成 | `external-calls.by_provider` | 本地自然日 | `(provider, media_type)` 一行（`:1313`、`:1327`） | 三个分量各自独立：`cost = null` = 本组无已核算金额；`cost_real = null` = 无真实回传金额；`cost_estimated = null` = 无价目估算金额。具体原因（未计价 / 免费方法 / 失败调用 / 金额不可读）在当前响应中不能逐行区分（`task_cost.py:96-104`、`:1371-1379`）。`priced` 只表示存在价目行或出现过真账，不表示本组调用有金额 |
| 类型（媒体）构成 | `external-calls.by_type` | 本地自然日 | `media_type`（不含免费 method，`:1360`） | `cost` null = 无已核算金额（失败调用、未计价或 0 元，`:1415`，后端不区分） |
| 非对话 LLM | `llm-usage.domains[]` | 本地自然日，**须传 `tz_offset_minutes`**（`:1190`） | `metadata.domain` | `cost` null = 未计价 |
| Agent 运行列表 | `runs` | 全时段（无 days 参数） | 分页 limit / offset | 只有 `has_more`，无总数 |
| 用户运行概览 | `users` | 全时段 | 全部用户，无运行者计 0 | 无金额字段，不是成本排行 |
| 模型 / 媒体定价 | `admin/model-pricing`、`admin/media-pricing` | 无时间窗 | 模型整表 PUT；媒体整表 PUT + 单行 PATCH/DELETE | 503 = 无 SQL 数据库 |

- **`total_cost_all` 三态**：数值 = 已计价合计；`null` = 后端明确表示不可汇总（混币守卫 `:803-821`，或 LLM 未计价且媒体为 0）；字段缺失 = 旧后端。响应没有 `cost_status` / `currency_conflict`，前端不得宣称能识别 null 的具体原因。
- **三套时间窗并存是后端现状**：统计卡金额与趋势/构成金额在窗口边界附近可以不相等。本批**不写任何跨接口总额相等的断言**，只保证每个数字旁的口径说明与本矩阵一致。

## Global Constraints

- **本批只改 frontend 与执行文档**：不新增/修改后端接口，不改数据库 schema/迁移，不改 `config*.yaml`、`docker/`、provider/middleware/运行采集链，不新增生产依赖，`config_version` 不变。
- 现有接口固定为 `/api/usage`、`/api/console/{stats,runs,usage,users,llm-usage,external-calls}`、`/api/admin/{model-pricing,media-pricing}`；不得编造新的平台任务、排行、环比、告警、导出或审计接口。
- 四模块名称固定为“运营总览 / Agent 运行 / 用量与成本 / 定价管理”；管理员侧栏同时显示“我的用量”和“运营后台”，普通用户只显示“我的用量”。
- `/workspace/usage` 对所有已认证角色渲染 `PersonalUsagePage`；`/api/usage` 继续只使用当前用户 ID，不增加 `user_id` 参数。普通用户访问旧 `/workspace/console` 时重定向到 usage：`router.replace` 必须在 `useEffect` 内调用（仓内惯例 `src/app/workspace/redirect-to-login.tsx:11-17`，不在渲染期产生副作用），重定向前渲染 `null`，不得挂载任何 console 查询，不重复请求 SSR auth。**匿名必须先挡在重定向之前**：`ConsoleRolePage` 用 `useAuth().isAuthenticated` 判断，未认证直接返回 `null`（`useIsConsoleAdmin()` 只返回布尔，无法区分匿名与 regular，`hooks.ts:37-39`；401 与 logout 都会先 `setUser(null)` 再跳转，`AuthProvider.tsx:79-85`、`:99-114`，此时再发 `replace` 会与登录/首页跳转竞争）。匿名访问者的最终去向由 workspace 壳层既有的登录跳转决定，本组件不负责、测试也不断言其最终 URL。`user` 由服务端守卫经 `initialUser` 首帧给定，不存在首帧加载竞态。
- 运营总览与用量成本支持 **7/14/30/90 天**；Agent 运行列表保持全时段，不展示周期筛选。用户范围在 overview / runs / cost 三模块间共享。
- **页头控件与查询所有权**：查询归各模块面板所有——总览 = stats / usage / external-calls / users（与页头选择器同键去重）；运行 = runs；成本 = usage / external-calls / llm-usage（外部调用面板与非对话 LLM 面板各自带同键查询，去重）；定价 = models / model-pricing / media-pricing。页头只放标题、模块 tab、用户选择器与周期选择器：**用户选择器只在 overview / runs / cost 出现，周期选择器只在 overview / cost 出现，定价模块两者都不出现**（定价是平台全局数据，接口不接受 `user_id`，`api.ts:166-188`；`useConsoleUsers` 的 `enabled` 随选择器显隐）。**新鲜度与刷新由各模块自己渲染**（共用 `ConsoleRefreshBar`，取本模块**全部**查询 `dataUpdatedAt` 的最大值；现状页头固定取 stats/usage 时间戳，`console-page.tsx:136-139`，在其他模块会失真），**定价模块不渲染新鲜度与刷新**——刷新不重取定价却出现在定价页，等于无真实行为的按钮。刷新 = `invalidateQueries({ queryKey: ["console"] })`；定价查询在非定价模块未挂载、不会被重取，不需要 predicate。不触碰 `["personal-usage"]`。
- `stats.total_runs/active_runs/failed_runs/total_tokens/over_threshold_runs` 只描述 Agent 对话运行；Token 趋势可包含对话 + 非对话 LLM，媒体花费趋势只包含媒体，二者不得合并冒充全链路趋势。
- **全链路成本卡必须区分 `total_cost_all` 三态**：`null` → 卡名「全链路已核算成本」，显示「—」+「无法汇总完整成本」，**禁止回退到只含对话的 `total_cost`**，且不渲染 LLM/媒体分项（两个分量币种可能不同，统一币种符号会误导）；数值 → 同卡名，显示金额与分项；字段缺失（旧后端）→ **卡名切换为「对话 LLM 成本（旧接口）」**、值为 `total_cost`（为 null 时显示「—」+「未配置单价」），不在「全链路」卡名下展示对话成本。
- **可选字段缺失不得当成 0**：`stats.unpriced_calls` 缺失时显示「—」+「未计价信息不可用」，只有显式 `0` 才能显示「全部调用已计价」（现状 `?? 0` 会误报，`console-stat-cards.tsx:72`、`:107-110`）；`cost_breakdown` 缺失时分项显示「—」，不得把媒体写成 `0.00`（`:83`）。
- 用户列表沿用 `/console/users` 的全时段 `total_runs/total_tokens`，不得改称“成本排行”；用户名称优先展示接口已有的 email，不虚构显示名。
- 高 Token 使用现有 `over_threshold/over_threshold_runs`，界面不写死 1M；失败 `error` 与超时 `timeout` 保持可分别筛选。
- **异常入口不制造“计数 = 结果集”的错觉**：失败/超时与高 Token 计数属于所选周期，点击进入的是全时段运行列表，文案统一写「前往全时段运行列表」。失败入口不预置 status（`failed_runs` = error + timeout，无法映射单一 status），旁注「进入后可分别筛选 error / timeout」；高 Token 入口预置 `sort_by=total_tokens&sort_dir=desc`（全时段），并注明不携带周期；未计价媒体入口直达定价的媒体视图。**所有切到运行页的入口（含用户下钻）都复位 `offset` 并清空 `status`**——运行筛选状态归页面、跨模块保留，不清空会把上一个筛选条件带进新列表。
- **每个独立数据源各自维护 loading / error（含重试）/ empty / populated 四态**：一个数据源失败或仍在加载时，不得让另一个数据源的维度显示成「暂无数据」或永久「加载中」；请求失败且无旧数据时显示错误与重试，不得伪装成空态；有旧数据时刷新失败继续显示旧数据。带 `error` 入参的组件必须同时带 `onRetry`。后端自己吞掉并置零的失败（`/console/usage` 的媒体聚合，`:1091-1098`）前端无法区分——完成定义只覆盖「接口能表达的 null / error 不被前端误写」。
- **供应商（媒体）维度的数据源固定为 `external-calls.by_provider`**。`usage.media_cost_by_provider_split` 是 provider 单键映射（`console.py:1100`、`types.ts:119-122`），无法满足「同 provider 多 `media_type` 分行」，本批退出界面。两源同表（`ExternalApiCallRow`）同 `evaluate_media_call`（`task_cost.py:129-153`），换源不少报。
- **媒体行级 `cost = null` 不等于未计价**：`evaluate_media_call` 对免费方法与失败调用同样返回无成本（`task_cost.py:96-101`），`/external-calls` 的 `by_provider` 不排除这些行。行级 null 分三种文案：`cost = null` →「本组无已核算金额」；`cost_real = null` →「无真实回传金额」；`cost_estimated = null` →「无价目估算金额」。单元格均显示「—」，不得写「未计价」（现状 `console-external-calls-panel.tsx:190-193`）；只有响应级 `unpriced_calls` 可以解释为未计价调用数。
- **外部调用面板的列、空态与合计按真实原因区分**：金额列固定三列——真实回传（`cost_real`）/ 价目估算（`cost_estimated`）/ 已核算成本（`cost`），与 Demo 一致。空态三分：`by_provider` 为空 = 窗口内无调用；类型筛选后为空 = 当前类型无调用（现状只要筛选后为空就显示「有调用但均未计价」，`:145-157`，是误报）；有调用但全部无金额时照常渲染调用行，不用空态替换表格。合计行改名「已核算小计」：调用数合计所有行；三个金额列各自只累加有金额的行，该列存在无金额行时注明不含的行数，该列全部无金额时显示「—」，不得把 null 当 0 混入（现状 `sum + (p.cost ?? 0)`，`:88-92`、`:200-212`）。
- **部署前提 = 单币种；展示组件不得假设人民币**：后端按单币种部署假设运行（`task_cost.py:15-26`，P3-1 / P3-3 评估维持）。`/external-calls` 聚合不读 `evaluate_media_call` 返回的币种、也没有 stats 那样的混币守卫（`console.py:1334-1357`），混币部署下 `by_provider` / `by_type` / `by_date` 的金额可能已跨币种相加，前端无法从该响应检测——本批不扩后端，只保证前端不加重误导：成本展示组件不得用 `currency ?? "CNY"` 兜底（现有 `console-external-calls-panel.tsx:185`、`:209`、`:228` 与 `console-cost-chart.tsx:26`），币种缺失时金额不带符号（`formatCost` 对空币种本就返回无符号数值）并在面板 / 图例旁标注「币种未知」。定价编辑区的币种默认值（`console-pricing-panel.tsx:276`、`:342`）是录入默认、不是成本展示，不在本条范围。
- **定价三条写路径全部保留**：模型全量 PUT；媒体整表 PUT（`media-pricing-save`）与单行 PATCH/DELETE 并存，主交互优先单行保存。5 倍确认只用于媒体已有数据库键；缓存 `null` 与 0 不可混淆；不得删除整表保存入口。
- **定价草稿生命周期**：草稿只在“本区服务端数据引用变化”时重置（`console-pricing-panel.tsx:83-86`、`:297-299`；TanStack 结构化共享保证服务端数据未变时引用不变——2026-12-03 实测：刷新与交叉保存后另一区草稿保留，服务端数据变化才清空）。定价模块不提供页头刷新；保存一种价目不得清空另一区的草稿；离开定价模块 = 卸载面板、放弃未保存草稿（与现状切一级 tab、与 Demo 一致），本批不加脏状态确认。同区多行草稿的既有边界见文末。
- **ESLint 存量豁免约束**：`react-hooks/set-state-in-effect` 为 error 档（`frontend/eslint.config.js:31`），`console-pricing-panel.tsx` 在 `eslint-suppressions.json` 中被钉为恰好 2 条。(a) 不得在该文件新增第三条 effect 内 setState；(b) 不得把这两段 effect 挪进新文件（新文件无豁免即红）；(c) 状态复位一律走事件处理器（现有 `resetPaging` 模式）或 `key` 重挂载，禁止新增 `useEffect(() => setX(...), [dep])`，也禁止用 effect 把模块内的新鲜度向上同步给页头；(d) 若重构改变该文件命中数，同步执行 `pnpm exec eslint . --ext .ts,.tsx --prune-suppressions`（残留豁免会让 `pnpm check` exit 2）。
- **编辑区隐藏用 `hidden` 属性 + Playwright 可见性断言**：`hidden` 属性即可生效（Tailwind 4.1 preflight 对 `[hidden]` 带 `display: none !important`，压得过 `flex` 类，`node_modules/tailwindcss/preflight.css:391-393`），无需再叠 Tailwind `hidden` 类；DOM 单测只能断言属性，真实可见性由 Playwright 的 `toBeVisible()` / `not.toBeVisible()` 断言。
- 不出现无真实行为的按钮、红点或绿色断言；明确不做六项能力统一平台任务、CSV 导出、运营通知中心、定价修改历史、全局任务搜索、固定阈值文案。
- **i18n 死键门禁**：`make check` 含 `node scripts/check_i18n_keys.mjs`（在 `frontend/` 下执行），任何不再被引用的叶子键直接 exit 1。失去引用的键必须在产生该变更的同一任务内从 `types.ts` + `zh-CN.ts` + `en-US.ts` 三处一并删除；`sidebar.consoleSelf` / `sidebar.consoleAdmin` 继续服务「我的用量」与「运营后台」两个入口，保留不动。新增文案同样三处齐改。
- 不读取 `.env`、真实凭据、运行数据库或真实用户内容；测试全部使用合成响应，不运行 live/付费任务。
- 测试落位：Vitest 只放 `frontend/tests/unit/` 或 `src/**/*.test.*`；Playwright 只放 `frontend/tests/e2e/`。新增 DOM 测试使用 `.dom.test.tsx`；`.dom.test.tsx` 必须用 `--project dom` 运行。
- 执行时使用独立 worktree + 分支 `admin-console-real-constraints`，按任务提交；本批跨多个共享前端文件，必须走分支 + PR + OCR/CI，禁止直推 main。
- 本计划文件允许移动和更新；其他会话已有未提交文件不得修改、删除或 stage，禁止 `git clean -fdx`、`git add -A`、`git commit -am`。

## 评审决策记录（grilling）

| Frontier 问题 | 推荐并写入本计划的答案 | 真实依据 |
|---|---|---|
| 个人页与运营台继续同路由按角色切换吗？ | 否；拆为 `/workspace/usage` 与 `/workspace/console`，旧普通用户深链 replace 到 usage；匿名不重定向、不挂载。 | 当前 `ConsoleRolePage` 二选一正是管理员入口消失原因；后端个人接口已支持管理员本人。 |
| 是否实现统一六项能力平台任务？ | 本批不实现，也不保留入口。 | 当前 `/console/runs` 仅 Agent 运行；统一平台聚合需要另一项后端设计。 |
| 周期筛选是否继续看似全局？ | 否；只在总览和用量成本显示，运行页明确全时段。 | 当前 `/console/runs` 没有 days 参数。 |
| 是否按 Demo 重写定价前端与后端？ | 不重写后端；复用现有 PricingPanel，仅增加模型/媒体视图收拢并保留未保存状态。 | 现有 PUT/PATCH/DELETE、幅度保护和缓存失效已有测试覆盖。 |
| 演示数据中的用户姓名、成本排行、环比是否保留？ | 不保留；使用 email 与全时段运行指标。 | `/console/users` 没有显示名、成本或上一周期字段。 |
| 何时开始执行、采用何种执行方式？ | 待用户评审后选择；默认推荐单执行者串行，因任务共享 ConsolePage 与导航状态，不宜并行派发。 | 任务间接口连续，且本批不是两个可互斥路径的独立计划。 |
| 失败/高 Token 计数条留在运行页还是移到总览？ | 移到运营总览；运行页不显示任何窗口派生数字。 | 计数条形状为「失败任务 N · 近 7 天」，而运行列表是全时段——两者相邻会把窗口口径读成全时段口径。 |
| ⌘K 入口如何测试？ | 从 `nav-routes.ts` 抽出 `navItemsForRole(isAdmin)` 纯函数，侧栏与 ⌘K 共用，断言落在该函数上。 | 仓内无 `command-palette.dom.test.tsx`，cmdk 弹层测试成本远高于收益；单一事实源在 nav-routes。 |
| 旧角色分叉测试（`console-role-transition`）怎么办？ | 退役该文件；角色切换回归由 `console-query-scope` 与任务 1 的重定向断言接管。 | 它钉的是「admin → user 时定价 tab 回落到分析页」，ConsolePage 变 admin-only 后该场景不可能发生。 |
| **供应商维度读 split 映射还是 `by_provider`？** | `external-calls.by_provider`；split 映射退出界面。 | split 是 provider 单键，无法分行；两源同表同计价函数，换源不少报。 |
| **`total_cost_all: null` 怎么显示？** | 「—」+「无法汇总完整成本」，不回退、不渲染分项；字段缺失时卡名切换为「对话 LLM 成本（旧接口）」。 | 现实现 `??` 回退在混币时把对话 LLM 成本标成全链路（实测卡片「¥12.50 · LLM ¥12.50 · 媒体 ¥3.00」自相矛盾）；字段缺失时在「全链路」卡名下显示对话成本同样会被扫读误解。 |
| **媒体行级 `cost = null` 显示什么？** | 三个分量各自文案，单元格均显示「—」；不写「未计价」。 | 真实与估算是两个独立分量；免费方法与失败调用同样返回无成本，响应无法逐行区分原因。 |
| **供应商表用几个金额列？** | 三列：真实回传 / 价目估算 / 已核算成本，小计逐列定义。 | 与 Demo 一致；两列替换会让「已核算成本」的原有列索引与合计语义再次需要猜测。 |
| **媒体整表 PUT 保不保？** | 保留三条写路径，主交互优先单行。 | 整表保存在 `console-pricing-panel.dom.test.tsx` 有 6 处用例点击（`:400`、`:431`、`:505`、`:533`、`:577`、`:840`）；删除 = 改写操作语义，超出本批。 |
| **定价模块的页头放什么？** | 不放用户选择器、周期选择器、新鲜度与刷新。 | 定价接口不接受 `user_id`；不重取定价的刷新按钮是无真实行为的控件。 |
| **新鲜度与刷新放在哪、来源是什么？** | 由各模块自己渲染（共用 `ConsoleRefreshBar`），来源 = 本模块全部查询（含成本模块的 llm-usage、总览的 users）。 | 现状页头固定取 stats/usage 时间戳，在 runs / cost 会失真；查询归模块所有，放在模块内才不需要 effect 向上同步。 |
| **币种缺失时显示什么？** | 不假设人民币：金额不带符号并标注「币种未知」。 | 共享 `formatCost` 对空币种本就返回无符号数值，组件里的 `?? "CNY"` 兜底反而制造了未被告知的假设。 |
| **离开定价模块草稿怎么办？** | 卸载即放弃，写入已知边界；脏状态确认不做。 | 与现状切一级 tab、与 Demo（`App.tsx:96-99` 条件渲染）一致；常驻挂载需推翻「只挂载当前模块」并改写多条查询门控用例。 |
| **运行筛选状态放哪？** | 页面持有 status/sortBy/sortDir/offset，面板只接收值与回调。 | 用户范围在 overview / runs / cost 共享；复位必须在事件处理器里完成（`set-state-in-effect` 为 error 档）。 |
| **高 Token 入口要不要预置排序？** | 预置 Token 降序，文案注明全时段；失败入口不预置 status。 | 排序状态归页面后预置零成本；`failed_runs` 无法映射单一 status。 |
| **未计价入口落到定价哪个视图？** | `onOpenPricing("media")` 直达媒体视图。 | 定价默认 model 视图，不传 section 要多点一次。 |
| **用户下钻要不要清空 status？** | 清空 status、复位 offset、保留当前排序。 | 筛选状态跨模块保留；不清空会把上一个筛选条件带进新用户的列表。 |
| **`ConsoleExternalCallsPanel` 去留？** | 保留并并入用量成本模块，作为「供应商（媒体）」维度的渲染体；删除其底部类型汇总。 | 它已具备 `(provider, media_type)` 分行、类型 tab、估算标记与错误态；底部类型汇总与独立的「类型」维度重复。 |
| **「可对账」怎么落地？** | 改为「口径可解释、字段可追踪」+ 指标契约矩阵。 | stats 滚动窗口 vs usage/external-calls 自然日，窗口边界附近金额天然不等。 |

## Review Focus

1. **角色隔离与旧账号缓存**：regular 打开 `/workspace/console` 必须 replace 且零 console 请求；匿名不 replace、不挂载；admin → user 不得残留平台组件、定价请求或上一范围数据；由任务 1 的 role-page/导航测试与 `console-query-scope` 钉住。
2. **未知金额不得变成数字**：混币（`total_cost_all=null` 且 `total_cost=12.5`）时全链路卡不得出现 `12.50` 作为金额；`unpriced_calls` 缺失不得显示「全部调用已计价」；媒体行级 null 不得写「未计价」；币种缺失不得假设人民币；由任务 3、5 的用例钉住。
3. **筛选范围与口径**：90 天必须传入 stats/usage/external-calls/llm-usage 四个接口，llm-usage 带 `tz_offset_minutes`；运行列表不得携带 days；error 不得混入 timeout；不做跨接口总额相等断言。
4. **页头控件真实可用**：定价模块没有用户选择器 / 刷新 / 新鲜度；其余模块的新鲜度来自本模块全部查询；由任务 2 的 DOM 测试与任务 7 的 E2E 钉住。
5. **定价编辑状态**：模型/媒体视图切换与交叉保存不丢另一区草稿；媒体已有键超过 5 倍才确认；由任务 6 的 DOM 测试覆盖（两个编辑区必须保持挂载）。
6. **异常态隔离**：usage / external-calls / users / models / 模型定价 / 媒体定价各自失败时，只有对应区域显示错误与重试，其余区域照常渲染。
7. **长表与窄屏可达性**：运营台根滚动、表格局部横向滚动、分页按钮和 390px 导航必须可达；由任务 4、7 的布局与 Playwright 行为断言覆盖。

## 文件结构

- `frontend/src/app/workspace/usage/page.tsx`：所有角色的个人用量路由（薄壳，形态同 `src/app/workspace/console/page.tsx`）。
- `frontend/src/components/workspace/console/console-role-page.tsx`：旧 console 深链的管理员渲染、普通用户兼容重定向与匿名守卫。
- `frontend/src/core/workspace/nav-routes.ts`：侧栏与 ⌘K 的双入口及 `navItemsForRole` 单一事实源。
- `frontend/src/core/console/api.ts`：`fetchConsoleLlmUsage` 补 `tz_offset_minutes`。
- `frontend/src/components/workspace/console/console-page.tsx`：admin-only 外壳；持有模块、周期、用户范围、运行筛选与定价视图状态；页头控件按模块显隐。
- `frontend/src/components/workspace/console/console-refresh-bar.tsx`：各模块共用的新鲜度 + 刷新小组件。
- `frontend/src/components/workspace/console/console-overview-panel.tsx`：真实统计、失败/高 Token 计数条、双口径趋势、异常入口、用户运行概览。
- `frontend/src/components/workspace/console/console-users-table.tsx`：全时段用户运行表与下钻。
- `frontend/src/components/workspace/console/console-user-picker.tsx`：用户选择器补错误态与重试。
- `frontend/src/components/workspace/console/console-runs-panel.tsx`：全时段 Agent 运行筛选、排序、表格与分页（值由页面下发）。
- `frontend/src/components/workspace/console/console-cost-panel.tsx`：模型 LLM、媒体供应商/类型及非对话 LLM 的真实构成。
- `frontend/src/components/workspace/console/console-external-calls-panel.tsx`：并入用量成本模块，作为供应商（媒体）维度渲染体。
- `frontend/src/components/workspace/console/console-pricing-panel.tsx`：复用现有定价逻辑，增加不卸载编辑区的模型/媒体视图切换与分区错误态。
- `frontend/src/core/i18n/locales/{types,zh-CN,en-US}.ts`：新模块名称与真实口径文案；同步删除死键。
- `frontend/tests/unit/**`：对应角色、模块、异常与交互测试。
- `frontend/tests/e2e/**`：管理员运营台和个人页路由行为验收。
- `docs/changelog/changelog-<实际执行日>-admin-console-real-constraints.md`：执行证据与部署说明。

---

### 任务 0：建立干净执行基线并恢复计划状态

**Files**：
- Move on execution: `docs/plans/pending/2026-12-03-admin-console-real-constraints-plan.md` → `docs/plans/2026-12-03-admin-console-real-constraints-plan.md`
- Modify on execution: 本计划状态头与任务勾选。

- [x] **Step 1：检查工作区与漂移**。在主 clone 运行 `git status --short --branch`、`git diff ae39eb2b --stat`；核对现有未提交文件均属其他会话（`docs/findings-backlog.md`、`docs/plans/pending/2026-11-24-video-operation-generation-plan.md`、`frontend/src/*/drama-studio*`），若 console/nav/usage/i18n/相关测试已漂移则先修订计划接口与测试。2026-12-03 复核：main 自基准起已多次前进（最近核对至 `0ba5209d`），本计划范围内零漂移。`docs/findings-backlog.md` 中唯一相关的「2026-11-23 用量标题国际化」属六核心批范围，本计划不并入。
- [x] **Step 2：创建独立 worktree**。从评审后的最新 main 建 `../TrainerAI2.0-agent-admin-console-real-constraints` 与分支 `admin-console-real-constraints`；主 clone 不开执行会话、不切分支。
- [x] **Step 3：恢复计划到执行目录**。本计划当前不受版本控制（untracked），新建 worktree 里不存在该文件——必须从主 clone 的 `docs/plans/pending/` **复制**到 worktree 的 `docs/plans/`（再删主 clone 的 pending 副本时须确认无其他会话引用）；状态改为「未执行（实施中）」，记录实际执行日与 re-pin commit；禁止覆盖其他会话文件。
- [x] **Step 4：检查文档门禁**。运行 `python3 scripts/check_docs_convention.py`，只处理本计划产生的违例。

### 任务 1：补齐管理员“我的用量”独立入口与兼容路由

**Files**：
- Create: `frontend/src/app/workspace/usage/page.tsx`
- Modify: `frontend/src/components/workspace/console/console-role-page.tsx`
- Modify: `frontend/src/core/workspace/nav-routes.ts`
- Modify: `frontend/src/components/workspace/workspace-nav-chat-list.tsx`
- Modify: `frontend/src/components/workspace/command-palette.tsx`
- Modify: `frontend/docs/FRONTEND_MODULE_NOTES.md`（§1「workspace 子路由」清单补 `usage`）
- Test Modify: `frontend/tests/unit/components/workspace/console-nav-label.dom.test.tsx`
- Test Modify: `frontend/tests/unit/components/workspace/console/console-role-page.dom.test.tsx`
- Test Modify: `frontend/tests/unit/core/workspace/nav-routes.test.ts`（**已存在**，追加用例，不是新建）
- Test Modify: `frontend/tests/unit/components/workspace/agents-nav-entry.dom.test.tsx`（`:73`、`:106` 精确断言导航恰为三项，新增 usage 后必红）

**Interfaces**：
- `WorkspaceNavItem` 增加 `adminOnly?: boolean`，`labelKey` 增加 `"consoleSelf"`；移除 `labelRole` 角色文案分叉。
- `nav-routes.ts` 导出 `navItemsForRole(isAdmin: boolean): WorkspaceNavItem[]`（过滤 `adminOnly`）；`WORKSPACE_NAV_ITEMS` 与 `PALETTE_NAV_ITEMS` 保持全量导出不变，**禁止在模块顶层按角色过滤**（模块求值时不知道调用者角色）。
- 导航两项固定：`/workspace/usage`（`labelKey: "consoleSelf"`，所有角色，`includeInPalette: true`）与 `/workspace/console`（`labelKey: "consoleAdmin"`，`adminOnly: true`，`includeInPalette: true`）；两项的 href 与 labelKey 不随角色互换。
- 侧栏与 ⌘K 都改用 `navItemsForRole(isAdmin)`（⌘K 再按 `includeInPalette` 过滤），两者因此不可能分叉；两个组件已各自持有 `useIsConsoleAdmin()`。
- `/workspace/usage` 默认导出所有角色共用的 `PersonalUsagePage`。
- `ConsoleRolePage` 改用 `useAuth()`：`!isAuthenticated` → 返回 `null`（匿名不在本组件处理，交给壳层既有登录跳转）；已认证的 admin 渲染 `ConsolePage`；已认证的 regular 渲染一个只在 `useEffect` 内调用 `router.replace("/workspace/usage")` 并返回 `null` 的小组件。

- [x] **Step 1：先写角色与入口失败测试**。`nav-routes.test.ts` 断言 `navItemsForRole(false)` 含 `/workspace/usage`、不含 `/workspace/console`，`navItemsForRole(true)` 两项都有，且 usage / console 两项的 href 与 `labelKey` 固定不随角色互换。`agents-nav-entry.dom.test.tsx` 的夹具是 **regular 用户**（`initialUser.system_role: "user"`，`:55-60`）：两处全量数组（`WORKSPACE_NAV_ITEMS`、`PALETTE_NAV_ITEMS`）改为四项；DOM 断言改为 works / assets / usage 三个链接存在，`/workspace/console` 链接**不存在**（现状 `:78-86` 断言它存在，必须翻转，不能把三个可见链接机械改成四个）。`console-role-page.dom.test.tsx` 改为 mock `useAuth`（`{ isAuthenticated, isAdmin }`）并补 `vi.mock("next/navigation")`，三条用例：regular 旧深链调用 `router.replace("/workspace/usage")`、未调用任何 console 或 usage hook、不渲染内容；admin 挂载运营台且不调用 `replace`；**匿名（`isAuthenticated: false`）不调用 `replace`、不调用任何 console 或 usage hook、渲染为空**（只断言组件行为，不断言匿名访问的最终 URL）。`console-nav-label.dom.test.tsx` 按新入口改写（regular 见「我的用量」指向 `/workspace/usage`，admin 见两项）。
- [x] **Step 2：运行并确认 RED**。`cd frontend && pnpm exec vitest run tests/unit/core/workspace/nav-routes.test.ts && pnpm exec vitest run --project dom tests/unit/components/workspace/agents-nav-entry.dom.test.tsx tests/unit/components/workspace/console-nav-label.dom.test.tsx tests/unit/components/workspace/console/console-role-page.dom.test.tsx`；预期因 `navItemsForRole`、`/workspace/usage` 入口、匿名守卫或 replace 不存在而失败。
- [x] **Step 3：实现最小路由与导航改造**。新增 usage page；导出 `navItemsForRole` 并让侧栏与 ⌘K 都走它；`ConsoleRolePage` 按匿名 / admin / regular 三态分流；保留现有 `consoleSelf/consoleAdmin` i18n key；更新模块笔记与旧行为注释，不新增 auth 请求。
- [x] **Step 4：运行定向与角色回归**。复跑 Step 2，并运行 `pnpm exec vitest run tests/unit/core/workspace tests/unit/core/usage/api.test.ts tests/unit/core/usage/routes.test.ts && pnpm exec vitest run --project dom tests/unit/core/console/console-query-scope.dom.test.tsx tests/unit/core/usage/hooks.dom.test.tsx tests/unit/components/workspace/usage/personal-usage-page.dom.test.tsx`；再跑 `node scripts/check_i18n_keys.mjs`，预期全部通过。
- [x] **Step 5：提交**。`feat(usage): 为管理员补齐独立个人用量入口`，只 stage 本任务文件及已恢复计划。

### 任务 2：建立四模块外壳并迁移现有内容

**Files**：
- Modify: `frontend/src/components/workspace/console/console-page.tsx`
- Create: `frontend/src/components/workspace/console/console-refresh-bar.tsx`
- Create: `frontend/src/components/workspace/console/console-overview-panel.tsx`
- Create: `frontend/src/components/workspace/console/console-runs-panel.tsx`
- Create: `frontend/src/components/workspace/console/console-cost-panel.tsx`
- Modify: `frontend/src/core/i18n/locales/types.ts`
- Modify: `frontend/src/core/i18n/locales/zh-CN.ts`
- Modify: `frontend/src/core/i18n/locales/en-US.ts`
- Test Modify: `frontend/tests/unit/components/workspace/console/console-c6-redesign.dom.test.tsx`
- Test Modify: `frontend/tests/unit/components/workspace/console/console-page-scroll.dom.test.tsx`
- Test Modify: `frontend/tests/unit/components/workspace/console/console-honesty.dom.test.tsx`（删 D1 角色标题用例）
- Test Modify: `frontend/tests/unit/components/workspace/console/console-error-states.dom.test.tsx`
- Test Modify: `frontend/tests/unit/components/workspace/console/console-admin-gating.dom.test.tsx`
- Test Modify: `frontend/tests/unit/components/workspace/console/console-role-page.dom.test.tsx`（子组件 mock 路径随新面板更新）
- Delete: `frontend/tests/unit/components/workspace/console/console-role-transition.dom.test.tsx`

**Interfaces**：
- `ConsolePage` 只被 admin 渲染（路由层已由任务 1 保证），本组件内不再按角色分支；`useIsConsoleAdmin` 从本文件移除。
- `ConsolePage` 持有：`activeTab: "overview" | "runs" | "cost" | "pricing"`、`selectedUser`、`days`、运行筛选 `status / sortBy / sortDir / offset`、`pricingSection: "model" | "media"`；默认 `overview / 全部用户 / 7 天`。运行筛选状态留在页面（与现状 `console-page.tsx:85-88` 一致），**不下放到运行面板**。
- 页头控件按模块显隐（见 Global Constraints「页头控件与查询所有权」）：用户选择器 `enabled={activeTab !== "pricing"}`；周期选择器只在 overview / cost；页头不再渲染新鲜度与刷新。
- `ConsoleRefreshBar({ queries }: { queries: Array<{ dataUpdatedAt: number }> })`：渲染 `console-freshness`（取全部入参 `dataUpdatedAt` 的最大值）与 `console-refresh`（`invalidateQueries({ queryKey: ["console"] })`）；由 overview / runs / cost 各自在内容首行渲染，pricing 不渲染。入参必须是该模块的**全部**查询：overview = stats / usage / external-calls / users，runs = runs，cost = usage / external-calls / llm-usage。
- 查询所有权随组件迁移：`ConsoleOverviewPanel` 调用 stats / usage / external-calls 与 users（与页头选择器同键去重，供新鲜度与任务 3 的用户表）；`ConsoleRunsPanel` 调用 runs；`ConsoleCostPanel` 调用 usage / external-calls（供构成面板的模型 / 类型维度）与 llm-usage（仅供新鲜度；`ConsoleLlmUsagePanel` 继续自带同键查询，不必为此重拆）；`ConsoleExternalCallsPanel` 继续自带查询；`ConsolePricingPanel` 调用 models / model-pricing / media-pricing。同键调用由 TanStack 去重，不产生第二条请求。
- `ConsoleOverviewPanel({ days, userId, onOpenRuns, onOpenPricing, onSelectUser })`；`onOpenRuns(preset?: { sortBy: ConsoleRunSortKey; sortDir: SortDirection })`、`onOpenPricing(section?: "model" | "media")`（本任务先定义类型，预置与直达行为分别在任务 3、任务 6 落地）。
- `ConsoleRunsPanel({ userId, status, sortBy, sortDir, offset, onStatusChange, onSort, onPageChange })`：只接收值与回调；用户变更的 offset 复位由页面在用户选择器的 `onChange` 事件里完成（沿用现有 `resetPaging`）。
- `ConsoleCostPanel({ days, userId, onOpenPricing })`。
- 同一时刻只挂载当前模块；离开定价模块即卸载定价面板（放弃草稿，见 Global Constraints）。
- 失败/高 Token 计数条移入 overview，文案去掉「近 N 天」后缀（`runsPanelWindowSuffix` 删除）；运行页不再有窗口派生数字。
- 本任务同批删除失去引用的 i18n 键（`titleSelf`、`subtitleSelf`、`tabUsageAnalysis`、`tabPricingAdmin`、`runsPanelWindowSuffix`；`emptyRunsInWindow` 随任务 4 一起删），三份 locale 文件同步。

- [x] **Step 1：写四模块失败测试**。模块入口 testid 为 `console-tab-overview|runs|cost|pricing`。断言：四个一级入口、默认总览、点击后只挂载目标模块、定价入口存在；周期选择器只在 overview / cost 出现；用户选择器只在 overview / runs / cost 出现；`console-freshness` 与 `console-refresh` 在 overview / runs / cost 出现、pricing 不出现；进入 pricing 后不发送 `fetchConsoleUsers`；`runs-panel-headline` 只在 overview 出现；页面根仍拥有 `overflow-y-auto`。刷新：overview 点击刷新后 `fetchConsoleStats` 调用数 +1，runs 点击刷新后 `fetchConsoleRuns` 调用数 +1。新鲜度来源：在 cost 模块用可控 Promise 让 `fetchConsoleLlmUsage` 最后返回，并在其解析前把系统时间推进 ≥ 1 分钟，断言 `console-freshness` 文案对应 llm-usage 的时间；overview 同理以 `fetchConsoleUsers` 验证；同时断言同键调用没有产生第二条 llm-usage / users 请求。同时把 `console-page-scroll`、`console-error-states`、`console-c6-redesign`、`console-honesty` 的渲染夹具从 `system_role: "user"` 改为 `"admin"`；删掉 `console-c6-redesign` 的「regular user never sees the pricing tab」用例与 `console-honesty` 整个 `describe("D1: the page names itself for its audience")` 块（D1 三条用例都建立在 `titleSelf`/`subtitleSelf` 与角色分叉上，随死键一起删除；角色差异改由任务 1 的 role-page/导航测试钉住）；删掉 `console-admin-gating` 的「renders NO user picker for a regular user」（`ConsolePage` 已 admin-only，该保证迁到 role-page 测试），owner 列三条用例直接渲染 `ConsoleRunsTable`，保持不动。
- [x] **Step 2：运行并确认 RED**。`cd frontend && pnpm exec vitest run --project dom tests/unit/components/workspace/console/console-c6-redesign.dom.test.tsx tests/unit/components/workspace/console/console-page-scroll.dom.test.tsx tests/unit/components/workspace/console/console-honesty.dom.test.tsx`；预期因四模块结构不存在而失败。
- [x] **Step 3：迁移现有组件，不引入新数据语义**。统计卡、趋势区、失败计数条移入 overview；运行区移入 runs；`ConsoleCompositionPanel`、`ConsoleExternalCallsPanel`、`ConsoleLlmUsagePanel` 移入 cost；现有 PricingPanel 放到 pricing；共享 `userId` 使用原有 `user_id` 查询参数；页头新鲜度与刷新迁入 `ConsoleRefreshBar`；删除本文件的角色分支。同步删除死 i18n 键并补四个模块名。
- [x] **Step 4：运行迁移回归**。`pnpm exec vitest run --project dom tests/unit/components/workspace/console/ tests/unit/components/workspace/console-nav-label.dom.test.tsx tests/unit/core/console/console-query-scope.dom.test.tsx` 与 `node scripts/check_i18n_keys.mjs`，预期全绿；同步清理描述旧“用量分析”结构的注释。
- [x] **Step 5：提交**。`refactor(console): 重组为四个真实功能模块`（含删除 `console-role-transition` 与死 i18n 键）。

### 任务 3：实现真实总览与全时段用户运行概览

**Files**：
- Modify: `frontend/src/components/workspace/console/console-overview-panel.tsx`
- Create: `frontend/src/components/workspace/console/console-users-table.tsx`
- Modify: `frontend/src/components/workspace/console/console-user-picker.tsx`（补错误态与重试）
- Modify: `frontend/src/components/workspace/console/console-stat-cards.tsx`
- Modify: `frontend/src/components/workspace/console/console-cost-chart.tsx`（补 `isLoading` / `error` / `onRetry`；去掉 `currency ?? "CNY"` 兜底）
- Modify: `frontend/src/components/workspace/console/console-page.tsx`（处理 `onOpenRuns` 预置与下钻清空 status；趋势查询状态由总览面板自理，不经页面下发）
- Modify: 三份 console i18n 文件。
- Test: `frontend/tests/unit/components/workspace/console/console-c6-redesign.dom.test.tsx`
- Test: `frontend/tests/unit/components/workspace/console/console-honesty.dom.test.tsx`
- Test: `frontend/tests/unit/components/workspace/console/console-error-states.dom.test.tsx`

**Interfaces**：
- `ConsoleUsersTable({ users, isLoading, error, onRetry, onSelectUser })`；每行只展示 email、system_role、全时段 total_runs、total_tokens。`ConsoleUser.email` 可空，渲染回落 `user_id`（现有 `ConsoleUserPicker` 同口径），不得显示空白行。
- `ConsoleUserPicker` 读取 `useConsoleUsers` 的 `error`（现状只取 `data, isLoading`，`console-user-picker.tsx:38`）：失败且无数据时在触发器旁渲染内联错误文案与重试按钮（testid `console-user-picker-error` / `console-user-picker-retry`）；下拉里不得只剩「全部用户」而装作正常。用户表未挂载的 runs / cost 模块同样靠它暴露失败。
- `onSelectUser(userId)` 由 ConsolePage 同时设置 `selectedUser`、清空 `status`、复位 `offset`、保留当前 `sortBy / sortDir`、切到 runs；不得把该动作包装成不存在的成本下钻。
- 三个异常入口：失败/超时 → `onOpenRuns()`（不预置 status）；高 Token → `onOpenRuns({ sortBy: "total_tokens", sortDir: "desc" })`；未计价媒体 → `onOpenPricing("media")`（本任务只传参，媒体视图直达在任务 6 生效）。两个运行入口都会复位 `offset` 并清空 `status`。文案统一「前往全时段运行列表」。
- 趋势区保留现有「Token / 媒体花费」卡位切换（`chart-tab-usage` / `chart-tab-cost` 与 `chart-panel-note` 的 testid 不变），媒体图仍读 `external-calls.by_date`；`ConsoleCostChart` 增加 `isLoading` / `error` / `onRetry`，与 `ConsoleUsageChart` 同形，`tests/e2e/console-usage-chart.spec.ts` 的 `usage-bar-*` 断言不需要改结构。`ConsoleCostChart` 的币种来自 stats / usage 的 `currency`：缺失时 tooltip 不带符号，并在图例旁标注「币种未知」（新文案键 `currencyUnknown`），不得再兜底成 `"CNY"`。
- `ConsoleStatCards` 成本卡按「`total_cost_all` 三态」实现：`stats.total_cost_all !== undefined` 为判断依据（JSON `null` 不等于 `undefined`）；新增文案键 `costAllUnavailable`（null）与 `totalCostLegacy`（字段缺失时的卡名「对话 LLM 成本（旧接口）」）；`totalCostAll` 改为「全链路已核算成本」/ “Full-chain accounted cost”。
- `ConsoleStatCards` 未计价卡三态：`unpriced_calls === undefined` → 「—」+ 新文案键 `unpricedCardUnknown`（「未计价信息不可用」）；`=== 0` → `unpricedCardZero`；`> 0` → `unpricedCardHint`。`cost_breakdown` 缺失时分项显示「—」。

- [x] **Step 1：写真实指标失败测试**。断言：卡名为「Agent 运行数 / Agent Token」且失败/高 Token 计数条只在总览，计数条旁注明周期与「前往全时段运行列表」；Token 图注明对话 + 非对话 LLM，媒体图注明仅媒体；用户区标注全时段且不是成本排行；高 Token 不出现固定 1M；点击高 Token 入口后运行请求带 `sort_by=total_tokens&sort_dir=desc` 且不带 status、不带 days；点击失败入口后运行请求不带 status、不带 days；点击未计价入口后 `onOpenPricing` 收到 `"media"`；**下钻前先在 runs 选 `error`、回到 overview 点击邮箱**，运行请求为 `offset=0`、不带 `status`、只带该 `user_id`。诚实性：混币（`total_cost_all: null`、`total_cost: 12.5`、`cost_breakdown: { llm: 12.5, media: 3 }`）时 `stat-card-cost-all` 的数值节点为「—」且卡片 `textContent` 不含 `12.50` / `3.00`、含「无法汇总完整成本」；字段缺失时卡名为「对话 LLM 成本（旧接口）」且显示 `12.50`（扩写现有 D2 第三条）；字段为数值时显示金额与分项；`unpriced_calls` 缺失时未计价卡显示「—」与「未计价信息不可用」，显式 `0` 才显示「全部调用已计价」；`cost_breakdown` 缺失时分项为「—」、不出现 `0.00`。异常态：external-calls 返回 500 时花费 tab 显示内联错误与重试，不显示 `cost-chart-empty`；users 返回 500 时用户表显示错误与重试、页头选择器旁出现 `console-user-picker-error`，点击重试后恢复；stats 与 usage 的 `currency` 都为 null 时花费图 tooltip 不出现 `¥` 且图例旁出现「币种未知」。
- [x] **Step 2：运行并确认 RED**。`cd frontend && pnpm exec vitest run --project dom tests/unit/components/workspace/console/console-c6-redesign.dom.test.tsx tests/unit/components/workspace/console/console-honesty.dom.test.tsx tests/unit/components/workspace/console/console-error-states.dom.test.tsx`；预期因新口径、三态或用户表不存在而失败。
- [x] **Step 3：实现总览组件**。复用 `ConsoleUsageChart`、`ConsoleCostChart`、现有 stats/users hooks；保留未知金额、空态、错误重试和新鲜度，用户表不被当前 days 改写；`unpriced_calls` 的周期口径与统计卡一致（滚动窗口）。
- [x] **Step 4：运行诚实性与异常回归**。复跑 Step 2 与 `console-query-scope`、`console-admin-gating`（选择器用例）、`console-cost-chart`，并跑 `node scripts/check_i18n_keys.mjs`，预期全绿。
- [x] **Step 5：提交**。`feat(console): 增加真实总览与用户运行下钻`。

### 任务 4：收拢全时段 Agent 运行列表

**Files**：
- Modify: `frontend/src/components/workspace/console/console-runs-panel.tsx`
- Modify: `frontend/src/components/workspace/console/console-runs-table.tsx`（仅在现有列/提示需要适配时）
- Modify: 三份 console i18n 文件。
- Test: `frontend/tests/unit/components/workspace/console/console-admin-gating.dom.test.tsx`
- Test: `frontend/tests/unit/components/workspace/console/console-page-scroll.dom.test.tsx`
- Test: `frontend/tests/unit/components/workspace/console/console-c6-redesign.dom.test.tsx`

**Interfaces**：
- 面板状态由页面下发（见任务 2 Interfaces）；本文件不持有 `status / sortBy / sortDir / offset`，也不新增任何 effect 复位。
- 继续使用 `useConsoleRuns({ limit: 20, offset, status, sortBy, sortDir, userId })`；请求类型中不得新增 days。
- 状态选项固定为 all/success/error/timeout/running/pending/interrupted；排序只开放 created_at/updated_at/total_tokens/status。
- 运行面板不渲染任何窗口派生数字；底部仍只显示「第 from–to 条」与 `has_more`。

- [x] **Step 1：写传输与交互失败测试**。断言运行页没有周期控件也没有 `runs-panel-headline`；切换 error 只发送 `status=error` 且不发送 days；切换 timeout 单独发送 timeout；变更用户（页头选择器）/ 状态 / 排序后 `offset` 回到 0 且请求为 `offset=0`；下一页发送 `offset=20`；界面只显示“本页 N 条”和 has_more，不显示虚构总数。
- [x] **Step 2：运行并确认 RED**。`cd frontend && pnpm exec vitest run --project dom tests/unit/components/workspace/console/console-c6-redesign.dom.test.tsx tests/unit/components/workspace/console/console-admin-gating.dom.test.tsx tests/unit/components/workspace/console/console-page-scroll.dom.test.tsx`；预期因状态归属或新断言而失败。
- [x] **Step 3：实现运行面板**。复用 `ConsoleRunsTable`（`isAdmin` 恒为 true）；保留管理员 owner 列、紧凑 Token、子代理 title、耗时、error/stop_reason 与局部横向滚动；删除 `emptyRunsInWindow` 一类的窗口文案分支，空态改为「当前筛选下没有运行记录」，并同步删除 `emptyRunsInWindow` 键。
- [x] **Step 4：运行分页、错误与查询范围回归**。复跑 Step 2 及 `console-error-states`、`console-query-scope`，并跑 `node scripts/check_i18n_keys.mjs`，预期全绿。
- [x] **Step 5：提交**。`fix(console): 明确 Agent 运行列表的全时段边界`。

### 任务 5：按真实 LLM 与媒体口径整理用量成本

**Files**：
- Modify: `frontend/src/components/workspace/console/console-cost-panel.tsx`
- Modify: `frontend/src/components/workspace/console/console-composition-panel.tsx`
- Modify: `frontend/src/components/workspace/console/console-external-calls-panel.tsx`
- Modify: `frontend/src/components/workspace/console/console-llm-usage-panel.tsx`
- Modify: `frontend/src/core/console/api.ts`
- Modify: 三份 console i18n 文件。
- Create: `frontend/tests/unit/core/console/api.test.ts`（node project）
- Test: `frontend/tests/unit/components/workspace/console/console-c6-redesign.dom.test.tsx`
- Test: `frontend/tests/unit/components/workspace/console/console-honesty.dom.test.tsx`
- Test: `frontend/tests/unit/components/workspace/console/console-error-states.dom.test.tsx`

**Interfaces**：
- 用量成本模块结构：`ConsoleCostPanel` 包含 `ConsoleCompositionPanel`（维度“模型（LLM）/ 供应商（媒体）/ 类型（媒体）”）与 `ConsoleLlmUsagePanel`（非对话 LLM 调用）。
- 模型维度使用 `ConsoleUsage.by_model`；**供应商维度渲染 `ConsoleExternalCallsPanel`**（数据源 `external-calls.by_provider`，天然按 `(provider, media_type)` 分行）；类型维度使用 `external-calls.by_type`。`media_cost_by_provider_split` 不再被任何组件读取。
- `ConsoleExternalCallsPanel` 金额列固定三列：真实回传（`cost_real`）/ 价目估算（`cost_estimated`）/ 已核算成本（`cost`）。单元格为 null 时显示「—」，title 分别为「无真实回传金额」/「无价目估算金额」/「本组无已核算金额」（新文案键 `mediaRealNone` / `mediaEstimatedNone` / `mediaCostNone`），不写「未计价」；保留 `*` 估算标记与 `providerCostNote` 图例、类型 tab。错误区补重试按钮（现状 `:41-61` 只有文案）；删除底部类型汇总（`:222-232`，与独立的「类型」维度重复）。
- 空态三分：`by_provider` 为空 → `emptyNoData`；类型筛选后为空 → 新文案键 `emptyTypeNoCalls`（「当前类型无调用」）；有调用但全部无金额 → 照常渲染调用行。`emptyUnpricedOnly` 随之失去引用，同任务删除。
- 合计行改名「已核算小计」（新键 `externalCallsSubtotal`）：调用数合计所有行；三个金额列各自只累加有金额的行，该列存在无金额行时注明不含的行数（新键 `subtotalExcludesRows`，「不含 {n} 行无金额调用」），该列全部无金额时显示「—」。
- 币种：删除三处 `currency ?? "CNY"` 兜底（`:185`、`:209`、`:228`），`currency` 缺失时金额不带符号并在面板标题旁标注「币种未知」（`currencyUnknown`，与任务 3 共用）。
- `ConsoleCompositionPanel` 入参改为按数据源拆分：`usage` / `usageLoading` / `usageError` / `onRetryUsage` 与 `externalCalls` / `externalLoading` / `externalError` / `onRetryExternal`；**删除整面板的单一 `isLoading` 与提前 return**（现状 `console-composition-panel.tsx:20-24`、`:45`）：模型维度只看 usage 的状态，类型维度只看 external-calls 的状态，供应商维度完全交给 `ConsoleExternalCallsPanel` 自带查询负责（它自己渲染 loading / error / retry，构成面板在该维度不再渲染任何状态层——同一维度只允许一层错误）。类型维度的数据来自 `ConsoleCostPanel` 下发的同一 `useConsoleExternalCalls` 查询。
- “AI 写作消耗”改为“非对话 LLM 调用”；domain 名称以 `/console/llm-usage` 返回的 `domain` 为准：五个已知映射保留，后端保留字 `"unknown"`（`console.py:1217` 的默认值）继续显示既有「未知」文案，其余未映射 domain 原样显示、不新造映射。
- `fetchConsoleLlmUsage` 补传 `tz_offset_minutes: localTzOffsetMinutes()`（后端已支持，`console.py:1190`；与 `fetchConsoleUsage` / `fetchConsoleExternalCalls` 对齐），query key 不变。
- 各维度四态互不串联：usage 失败只影响模型维度，external-calls 失败只影响供应商 / 类型维度；错误且无数据时显示错误与重试，不得显示「暂无数据」。

- [x] **Step 1：写维度与口径失败测试**。(a) 供应商分行：`by_provider` 给出 `qihu/image` 与 `qihu/video` 两行，断言供应商维度渲染两行、各带类型与三个金额列，三列的已核算小计分别等于对应列之和、不重复计入；(b) 分量与小计：一行 `cost_real` 有值而 `cost_estimated` 为 null（如 `{ cost: 5, cost_real: 5, cost_estimated: null }`）时，该行已核算成本显示金额、估算列显示「—」且 title 为「无价目估算金额」、真实回传小计等于该值、估算小计显示「—」；反向（仅有估算）同理；一行已计价、一行 `cost = null` 时，已核算成本小计注明「不含 1 行」且不把 null 当 0 相加；(c) 模型维度不出现 `realRatio` 之类 LLM 来源占比；(d) 类型维度读 `by_type`，且面板底部不再出现第二份类型汇总；(e) 状态拆分：usage 加载中而 external-calls 已就绪时，供应商 / 类型维度不显示骨架；external-calls 加载中而 usage 已就绪时，模型维度不显示「暂无数据」；usage 返回 500 时模型维度显示错误与重试、供应商维度照常；external-calls 返回 500 时供应商维度出现 `external-calls-error` 且带重试按钮（重试后恢复）、类型维度显示错误、模型维度照常；(f) 空态三分：`by_provider` 为空 → 「窗口内无调用」；只有 video 行、点击 image tab → 「当前类型无调用」；有调用但全部无金额 → 调用行照常渲染、三列小计均为「—」，不出现「未定价」；(g) `currency` 缺失时金额不带 `¥` 且出现「币种未知」；(h) `api.test.ts` 断言 `fetchConsoleLlmUsage` 请求 URL 含 `tz_offset_minutes=<localTzOffsetMinutes()>` 与 `days`；(i) 未映射 domain（如 `new_pipeline`）原样显示，`"unknown"` 显示「未知」。既有 B1（`:395-466`）、C6（`:354-382`）、C4（`:383-393`）三条用例改为先点击 `composition-tab-provider` 再断言，列索引按三金额列更新，断言语义不变；既有 `CompositionPanel empty state`、`LlmUsagePanel error state`、`ExternalCallsPanel error state` 三条用例改为进入 cost 模块（后者再切到供应商维度）后断言。
- [x] **Step 2：运行并确认 RED**。`cd frontend && pnpm exec vitest run tests/unit/core/console/api.test.ts && pnpm exec vitest run --project dom tests/unit/components/workspace/console/console-c6-redesign.dom.test.tsx tests/unit/components/workspace/console/console-honesty.dom.test.tsx tests/unit/components/workspace/console/console-error-states.dom.test.tsx`。
- [x] **Step 3：实现最小文案与组件整理**。不重写聚合算法、不新增维度、不重复渲染第二份相同构成；删除旧「按供应商」split 映射条形列表与外部调用面板的底部类型汇总；修正旧面板标题与说明（模型维度注明对话 + 非对话 LLM；媒体维度注明仅外部媒体调用）。
- [x] **Step 4：运行成本回归**。复跑 Step 2、`console-cost-chart`、`console-usage-chart-b2`、`console-query-scope`，并跑 `node scripts/check_i18n_keys.mjs`，预期全绿。
- [x] **Step 5：提交**。`fix(console): 对齐用量成本面板的真实统计口径`。

### 任务 6：收拢模型与媒体定价视图且不改写操作语义

**Files**：
- Modify: `frontend/src/components/workspace/console/console-pricing-panel.tsx`
- Modify: `frontend/src/components/workspace/console/console-page.tsx`（下发 `section` / `onSectionChange`，未计价入口直达媒体视图）
- Modify: 三份 console i18n 文件。
- Test: `frontend/tests/unit/components/workspace/console/console-pricing-panel.dom.test.tsx`

**Interfaces**：
- 视图状态归页面：`ConsolePage` 持有 `pricingSection: "model" | "media"`（默认 `"model"`），`ConsolePricingPanel({ enabled, section, onSectionChange })`。定价模块页头无用户选择器 / 周期选择器 / 新鲜度 / 刷新（任务 2 已定）。
- 两个现有编辑区均保持挂载，非活动区加 `hidden` 属性与 `aria-hidden`，仅切换可见性；不得用条件卸载清空草稿，不得新增定价 API。**这一条是硬约束**：现有 `console-pricing-panel.dom.test.tsx` 的媒体用例不点任何视图切换就直接用 `querySelector` 查询媒体区 testid（`media-pricing-*`、`media-row-*`），`hidden` 节点仍在 DOM 中不受影响，条件渲染会让 20+ 条既有用例同时变红。新增的「只显示目标编辑区」断言检查 `hidden` 属性，不能用「节点存在」代替。
- 媒体编辑区不得再以 `mediaEntries.length > 0` 为渲染条件（现状 `console-pricing-panel.tsx:582`）：媒体价目为空时区域照常挂载并显示空态（新文案键 `mediaPricingEmpty`），保证视图切换与四态在空数据下成立；模型区不受影响。
- 模型保存仍调用 `putModelPricing`；媒体整表保存、单行保存/删除仍分别调用 `putMediaPricing` / `patchMediaPricing` / `deleteMediaPricing`；5 倍确认仍由现有媒体流程处理。
- 分区状态互不串联，且模型区必须同时看两个数据源：模型行 = 配置模型名册 ∪ 价目键（`console-pricing-panel.tsx:267-270`），名册来自 `useModels`（`:64`，现状只消费 `models`，`models/hooks.ts:5-21` 已暴露 `isLoading` / `error` / `refetch`）。模型区状态：价目或名册加载中 → 骨架（名册未到齐时渲染会让未定价的新模型整行消失）；价目 503 → `pricingNoDatabase`；价目其他错误 → 错误 + 重试；名册错误 → 价目键的行照常渲染，并在模型区顶部显示「模型名册加载失败，未定价模型可能未显示」+ 重试（新文案键 `pricingModelsRosterError`）。媒体区按 `useMediaPricing` 自身状态渲染（错误 → 错误 + 重试，不得显示成“没有媒体行”）。一个区不得因另一区的状态提前 return 整个面板。
- 两段 effect 重置（`:83-86`、`:297-299`）留在本文件原位不动（见 Global Constraints 的 ESLint 豁免约束）。

- [x] **Step 1：写视图、草稿与异常态失败测试**。断言：默认模型视图；切到媒体后媒体区无 `hidden`、模型区有 `hidden`；修改模型输入后切走再切回，值保留；媒体草稿同理；**交叉保存**——修改媒体单价后点击 `pricing-save` 保存模型，媒体输入值不变（反向同理）；`fetchMediaPricing` 返回 `{ pricing: [] }` 时媒体区仍挂载、切到媒体后可见并显示空态，模型区行数不变（现状整块媒体区直接消失）；价目查询 500 时模型区显示错误与重试、媒体区仍渲染行（现实现为整面板「加载中…」且媒体行数为 0）；名册查询 500 时模型区显示名册错误与重试、价目键的行仍渲染（现实现为静默只剩价目键）；媒体查询 500 时媒体区显示错误与重试、模型区照常；`section="media"` 初始即激活媒体视图。现有整表保存、行级保存、删除、幅度确认和错误路径用例全部保持不变。
- [x] **Step 2：运行并确认 RED**。`cd frontend && pnpm exec vitest run --project dom tests/unit/components/workspace/console/console-pricing-panel.dom.test.tsx`；预期因视图切换不存在而失败。
- [x] **Step 3：实现非卸载式视图切换与分区状态**。只调整现有 JSX 与文案，不改 mutation payload、价格校验、缓存 null/0、更新人/时间或审计语义；不新增 effect。
- [x] **Step 4：运行完整定价回归与 lint**。复跑 Step 2 与 `console-c6-redesign`、`console-role-page`；跑 `pnpm exec eslint . --ext .ts,.tsx`，确认 `console-pricing-panel.tsx` 命中数仍为 2（变了就按 Global Constraints 执行 `--prune-suppressions`）；跑 `node scripts/check_i18n_keys.mjs`，预期全部通过。
- [x] **Step 5：提交**。`refactor(console): 收拢模型与媒体定价视图`。

### 任务 7：真实行为验收、全量门禁与 PR 交付

**Files**：
- Create: `frontend/tests/e2e/console-real-constraints.spec.ts`
- Modify: `frontend/tests/e2e/personal-usage.e2e.ts`（canonical usage 路由及旧深链兼容）
- Modify: `frontend/tests/e2e/sidebar.spec.ts`（admin 侧栏断言补 `/workspace/usage` 入口）
- Modify: `frontend/tests/e2e/live/l2-features.spec.ts`（只更新个人页选择器所需路径；不运行 live）
- Create: `docs/changelog/changelog-<实际执行日>-admin-console-real-constraints.md`
- Modify: 本计划状态头与所有任务勾选。

**Interfaces**：
- E2E 继续使用现有 mock gateway 和 `page.route()`，不得连接真实数据库、部署账号或付费供应商。
- 两个 Playwright 配置的 webServer 都执行 `pnpm build` 且没有独立 `distDir`，**两条 lane 共用同一个 `.next`：必须串行，前一条结束后再启动下一条**，不扩 scope 改构建系统。
- changelog 必须含 TL;DR、`## 验收记录`、部署注意项、已知边界；每行记录“命令 → 实际关键输出”。

- [x] **Step 1：先写管理员行为 E2E 并做反向验证**（默认 mock lane，合成 admin）。覆盖：四模块切换；90 天时 stats / usage / external-calls / **llm-usage（同时断言 `days=90` 与 `tz_offset_minutes` 精确等于页面内 `-new Date().getTimezoneOffset()` 的值，不只断言非空）** 四个请求的查询参数；用户下钻；Token/媒体趋势；Agent error/timeout 独立筛选；`offset=20` 分页；成本三维度且供应商维度对同 ID 双类型出两行；**定价模块不存在 `console-user-picker` / `console-refresh` / `console-freshness`，且停留在定价模块期间零 `/api/console/users` 请求**；定价视图切换后 `not.toBeVisible()` / `toBeVisible()` 成立且切换后输入值仍在；断言页面不存在导出、通知红点、定价历史、固定 1M 和统一六能力文案。临时破坏一个模块入口，确认 E2E 变红后立即恢复。
- [x] **Step 2：补个人页路由行为**（`playwright.personal-usage.config.ts` lane，真实鉴权）。`openPersonalUsage` 改为打开 `/workspace/usage`；regular 打开旧 `/workspace/console` 后 `page.url()` 最终落在 `/workspace/usage`，且**网络层零 `/api/console/*`、零 `/api/admin/*` 请求**；把该 lane 的 `/api/v1/auth/me` mock 换成 `system_role: "admin"` 后打开 `/workspace/usage`，只看到本人 `/api/usage` 且不发送 console/admin 查询；普通用户导航没有运营后台链接。保留既有筛选、分页、删除作品历史费用等回归。
- [x] **Step 3：串行运行 E2E**。先运行默认 mock lane 的 `console-real-constraints`、`console-usage-chart`、`sidebar`，待其完全退出后再运行 `pnpm exec playwright test -c playwright.personal-usage.config.ts`；不并行共享 `.next`。
- [x] **Step 4：运行全量前端门禁**。执行 `cd frontend && pnpm test`、`pnpm check`，随后根目录 `make check`；另跑 `git diff --check`。所有测试与检查必须全绿，不能用定向绿代替全量绿。
- [x] **Step 5：证明未改后端契约**。`cd backend && uv run pytest tests/test_console_router.py tests/test_personal_usage_router.py -q`；本批无 Python diff，不运行 live。若出现失败先核对漂移，不得修改无关后端行为凑绿。
- [x] **Step 6：行为级视觉验收**。用浏览器分别验证 1440px 与 390px：四模块可达、表格可横向滚动、分页可操作、导航双入口正确、无页面级横向溢出；保存实际结果供 changelog 引用。
- [x] **Step 7：完成执行文档**。将本计划状态改为已执行并链接 changelog；changelog 写明无新后端接口/表/config_version/生产依赖，部署只需常规 frontend 构建发布，并把「已知边界与范围外发现」如实带入；若届时 `docs/findings-backlog.md` 没有其他会话的未提交改动，将范围外发现逐条登记进去（格式 `- [ ] YYYY-MM-DD 一句话 + 指针`）；运行 `python3 scripts/check_docs_convention.py`。
- [x] **Step 8：检查交付目录与在途任务**。`git status --short --branch`，删除本次测试产生的临时日志/截图产物中无需保留部分，不删除既有或陌生文件；确认无后台任务。
- [x] **Step 9：走 PR 评审流**。push `admin-console-real-constraints`，`gh` 设置 `GH_REPO` 后创建带计划/changelog 链接的 PR；等待 OCR 与 CI，Critical/Important 修复后重推，全部通过后 `gh pr merge --rebase`，不得直推 main。

## 完成定义

- 管理员在侧栏和 ⌘K 同时拥有“我的用量”和“运营后台”，个人页只看本人；普通用户只有「我的用量」，打开旧 `/workspace/console` 最终 URL 为 `/workspace/usage` 且期间零 console 请求；匿名访问旧深链时 `ConsoleRolePage` 不发起指向 `/workspace/usage` 的 `replace`、不挂载 console / usage 查询，workspace 壳层既有登录跳转保持不变。
- 四模块与真实约束版 Demo 的信息架构一致；所有数字、筛选、按钮均能映射到「指标契约矩阵」列出的现有 API 字段或纯前端布局行为；定价模块没有对它无作用的页头控件，其余模块的新鲜度来自本模块全部查询。
- **口径可解释、字段可追踪**：滚动窗口（统计卡）、本地自然日（趋势与构成）、全时段（运行列表、用户表）三套口径在界面上各自标明、不混称；每个展示位的数据源与矩阵一致，不做跨接口总额相等的断言。
- 接口能表达的 null / error 不被前端误写：混币时全链路成本显示未知而非对话成本；`unpriced_calls` 缺失不宣称全部已计价；媒体行级无金额按三个分量各自表述、不写成「未计价」；类型筛选空态不误报；合计行是逐列的「已核算小计」且注明不含的行数；币种缺失不假设人民币；各数据源失败只影响自己的区域并带重试。
- Agent 全时段列表与周期统计明确分离：失败/高 Token 计数条只在总览，运行页无周期控件、无窗口派生数字；所有切到运行页的入口都清空 status 并复位 offset。
- 定价三条写路径与既有用例不变；模型/媒体视图切换与交叉保存不丢另一区草稿；媒体价目为空时编辑区仍挂载并显示空态；名册或价目加载失败有各自的错误与重试；失去引用的 i18n 键已随改动删除，`check_i18n_keys.mjs` 通过。
- 全量前端测试、`pnpm check`、根 `make check`、定向后端契约测试、两条 E2E lane、文档门禁和 `git diff --check` 全部通过。
- PR 的 OCR/CI 无未解决 Critical/Important，使用 rebase merge 合入；执行计划与 changelog 链接完整。

## 已知边界与范围外发现

以下均为后端或产品层面的既有问题，本批不改（Global Constraints 禁止改后端），执行时登记 `docs/findings-backlog.md`：

- **媒体聚合失败被置零**：`/console/usage` 捕获 `aggregate_media_cost` 异常后返回默认零值（`console.py:1091-1098`），`unpriced_calls` 同时归 0；前端无法区分「没有媒体花费」与「聚合失败」。可评估改为显式状态字段或直接报错。
- **混币原因不可识别**：stats / usage 响应没有 `cost_status` / `currency_conflict`，`total_cost_all: null` 的具体原因只能靠日志；前端只能统一显示「无法汇总完整成本」。
- **外部调用响应无币种、无混币守卫**：`/external-calls` 聚合不读 `evaluate_media_call` 返回的币种，也没有 stats 那样的混币守卫（`console.py:1334-1357`）；多媒体币种部署下 `by_provider` / `by_type` / `by_date` 的金额可能已跨币种相加，前端无法从该响应检测。后端整体按单币种部署假设运行（`task_cost.py:15-26`）；真正支持混币汇总需后端补币种分项或混币状态。本批只去掉前端的 `"CNY"` 兜底。
- **媒体行级无金额原因不可区分**：`/external-calls` 的 `by_provider` / `by_type` 不下发「免费 / 失败 / 未计价」的分项计数，前端只能按分量统一显示「—」；要逐行标注需后端补字段。
- **`cost_breakdown` 无币种**：两个分量各自币种未下发，混币时任何统一币种符号的分项展示都不可信——本批在 null 时直接不渲染分项。
- **`by_type.cost` 的 0 与未知不分**：`console.py:1415` 把 0 与「无计价」都写成 null。
- **同区多行草稿会被整体清空**：保存一个媒体行后本区服务端数据变化，现有 effect 重置的是整区草稿，其他未保存行的输入一并丢失（`console-pricing-panel.tsx:83-86`）；窗口聚焦重取若服务端有变同样清空。本批保持现状。
- **离开定价模块静默丢草稿**：与现状一致，未做脏状态确认；可评估常驻挂载或离开前确认。
- **定价无手动刷新**：定价数据只在保存成功后的失效与分区错误重试时重取；如需手动刷新，必须同时定义有草稿时的确认行为。

## 评审核实记录（三轮合并，2026-12-03）

三轮 Kimi 评审的反馈均已逐条对照源码核实（静态走读前后端、测试与 Demo 源码；第二轮另用一次性探针在真实组件上实测草稿重置、混币回退与假加载，探针已删除、未入库）。下表只保留最终决策与落点，历史表述以 Global Constraints 与任务清单为准。

| 反馈要点 | 最终决策 | 落点 |
|---|---|---|
| 供应商维度数据源与「同 provider 多类型分行」冲突 | 改读 `external-calls.by_provider`；provider 单键的 split 映射退出界面 | 矩阵、任务 5 |
| `??` 回退在混币时把对话 LLM 成本显示成全链路 | `total_cost_all` 三态：null 不回退、不渲染分项；字段缺失时卡名切换为「对话 LLM 成本（旧接口）」 | 约束、任务 3 |
| `unpriced_calls` / `cost_breakdown` 可选字段缺失被当成 0 | 缺失显示「—」与「未计价信息不可用」，只有显式 0 才显示「全部调用已计价」 | 约束、任务 3 |
| 媒体整表 PUT 保不保口径不一 | PUT + PATCH + DELETE 三条写路径全保留，主交互优先单行 | 约束、任务 6 |
| 刷新与交叉保存必然清空另一区定价草稿 | **部分证伪**：服务端数据未变时草稿保留（结构化共享，探针实测）；定价模块不提供页头刷新；草稿生命周期与同区多行边界已写明 | 约束、已知边界 |
| `hidden` 属性会被 `.flex` 覆盖 | **前提不成立**：Tailwind 4.1 preflight 对 `[hidden]` 带 `!important`（`preflight.css:391-393`）；仍采纳 Playwright 可见性断言 | 约束、任务 6/7 |
| 运行面板接口不足以支持用户切换与分页复位 | 运行筛选状态归页面，复位走事件处理器（`set-state-in-effect` 为 error 档） | 任务 2/4 |
| 「可对账」未覆盖时间窗差异；llm-usage 未传时区 | 改为「口径可解释、字段可追踪」+ 矩阵；不做跨接口对平；补 `tz_offset_minutes`，E2E 断言精确值 | 矩阵、任务 5/7 |
| 迁移继承假空态与假加载 | 每个数据源独立的四态，带 `error` 必带 `onRetry`；名册失败不静默吞掉未定价模型 | 约束、任务 3/5/6 |
| 异常入口制造「计数 = 结果集」错觉 | 文案统一「全时段」；高 Token 预置排序；未计价直达媒体视图；所有运行入口（含下钻）清空 status | 约束、任务 3/6 |
| 定价模块页头出现无作用控件 | 定价不放用户选择器 / 周期 / 新鲜度 / 刷新；新鲜度由各模块按自身全部查询渲染 | 约束、任务 2 |
| 成本模块新鲜度漏 llm-usage、总览漏 users | 纳入 `ConsoleRefreshBar`（同键去重），并补新鲜度来源测试 | 任务 2 |
| 媒体行级 `cost=null` 被概括成「无已核算金额」 | `cost` / `cost_real` / `cost_estimated` 三个分量各自文案；不写「未计价」 | 矩阵、任务 5 |
| 类型筛选空态误报、部分 null 合计冒充总计 | 空态三分；三个金额列各自的「已核算小计」并注明不含行数 | 任务 5 |
| 外部调用响应无币种、无混币守卫 | 写明单币种部署前提；去掉 `?? "CNY"` 兜底，币种缺失标注「币种未知」 | 约束、任务 3/5、已知边界 |
| 匿名访问与 `useIsConsoleAdmin()` 矛盾 | `isAuthenticated` 先挡；完成定义只约束组件行为，不断言匿名最终 URL | 约束、任务 1 |
| 用户下钻未清空 status | 下钻清空 status、复位 offset、保留排序 | 任务 3 |
| 文件与测试清单遗漏 | `nav-routes.test.ts` 已存在；`agents-nav-entry` 夹具为 regular、console 链接断言翻转；媒体价目空态保持挂载；E2E lane 串行共用 `.next` | 任务 1/6/7 |
| Demo mock 不能当数值契约 | 夹具按后端响应模型推导 | Spec 依据 |
