# 模型配置向导输入防呆：空白 id 当场拦、缺密钥回未验证、校验类 4xx 不给重试

> **状态**：已执行（2026-12-11；分支 `fix/model-config-wizard-input-guards`，PR #122 已合入 main `c84a7203`；未部署、未调用付费 API、未跑 live）
> **TL;DR**：PR #121 的复核评审（0 finding）之后留下的三处同类死路一次堵掉：① 向导不再把带空白的上游模型 id 发给后端——对话手动填的 id 当场红字、列表 id 与非对话上游模型保存前拦下，显示名组合跳过；② 没有生效凭据时账号卡片的旧探活结论按「未验证」渲染；③ 校验 / 冲突 / 不存在这类确定性 4xx 不再给注定失败的「重试失败项」，改给通用提示。
> **关键决策**：不可重试按 HTTP 状态码判定（401 / 403 / 408 / 429 之外的 4xx），不逐个维护错误码清单——后端业务拒绝只有 422 / 409 / 404 三种（`model_config/errors.py`），`ModelConfigApiError` 自带 `status`；401 / 403 是会话 / 授权态而不是请求体的问题，仍给重试（PR #122 AI 评审第 1 轮 medium）；问题 4 的「偏宽」判定不收窄（漏判会重新引入旧结论）；结果页仍不加改注册名入口。
> **影响面**：frontend 7 个文件（向导、模型面板、两份 locale + locale 类型、两个测试文件）+ 1 份 changelog；backend 未碰；`config_version` 未碰；无迁移；禁区一行未动。

## 背景

PR #121（`4f541c3c..53cfd847`）的复核评审确认四条修复成立、没有引入新问题，同时指出「同类死路还剩一处」。逐条对代码核实后，那一处实际是两个入口加一个根因，另有 fix #4 没覆盖到的一个残留。

## 核实结论

| 发现 | 结论 | 依据 |
|---|---|---|
| 向导不拦上游模型 id 里的内部空白 | 成立，两个入口 | `console-add-model-dialog.tsx` 的 `addManual` 只 trim、非对话 `capState.upstream` 也只 trim；「上游模型」输入框只在 `!combo.model_is_label` 时渲染，所以能填到的组合全是后端拒空白的；`store.py` `_validate_binding` 对非显示名组合含空白即 422 `invalid_upstream_model` |
| 确定性 4xx 被当成可重试 | 成立 | `createAll` 的 `retryable` 只排除 `model_taken` / `name_taken`；`retry()` 重发同一 `outcome.body` |
| 停用 / 删除唯一生效凭据后仍显示「连接正常」 | 成立 | `probeIsStale` 只比渠道与**生效**凭据的 `updated_at`；`update_credential` 只 touch 凭据行、`delete_credential` 不 touch，渠道 `updated_at` 不抬；探活那行不受 `keyMissing` 门控。「换密钥」不受影响（凭据行 `updated_at` 有 `default=_now`） |

## 做法

| 问题 | 改动 | 回归测试 |
|---|---|---|
| 带空白的上游模型 id 走到后端吃 422 | `console-add-model-dialog.tsx`：新增 `hasInnerSpace`；`addManual` 命中即 `manualInvalid` 红字、不加入选中（输入变化即清除）；`buildItems` 对话路径查 `selected`、非对话路径查 `!model_is_label` 的上游模型，命中 `setFormError(c.mwModelIdSpace)` 并返回 `null`（不发请求）；i18n 三处补 `mwModelIdSpace` | `console-add-model-dialog.dom.test.tsx`：手动 id 含空白 → 红字且不加入、改掉后正常加入；列表带空白 id → 不发请求；非对话上游模型含空白 → 不发请求；既有 `model_is_label` 用例（标签「DuckDuckGo 搜索」带空白照常保存）钉住跳过 |
| 缺密钥时仍显示旧探活结论 | `console-models-panel.tsx`：`stale = record !== null && (keyMissing || probeIsStale(record, channel))` | `console-models-panel.dom.test.tsx`：没有生效凭据 → 未验证（muted、无 title）且密钥行报红；`auth_style: none` 的对话账号没有凭据仍显示结论 |
| 确定性 4xx 给无意义重试 | `console-add-model-dialog.tsx`：新增 `isFinalRejection`（4xx 且非 401 / 403 / 408 / 429）；`retryable: !isFinalRejection(error)`；非撞名的确定性拒绝给 `mwRequestRejected`；i18n 三处补 `mwRequestRejected` | `console-add-model-dialog.dom.test.tsx`：422 `invalid_upstream_model` → 不可重试 + 通用提示 + 无重试按钮；429 / 503 / 网络错误仍可重试；401 / 403 仍可重试 |

一条既有测试的夹具跟着改：自动注册名用例原本用带空白的模型 id `a b` 凑「清洗后撞名」，而这种 id 后端对非显示名组合必 422；换成 `a//b`，断言不变。

## 用户可感知变更

- 手动填的模型 id 带空格：输入框下方立即红字「上游模型 / 音色 id 不能含空白，请去掉空格后再保存。」，不会加入待添加列表。
- 列表里带空白的 id、非对话上游模型带空白：点保存时提示同一句话，不发请求。
- 账号没有生效密钥时，卡片不再同时显示红色「未配置密钥」与绿色「连接正常」，探活状态显示「未验证」。
- 结果页上校验 / 冲突类失败不再出现「重试失败项」，改为提示「改不了，请按上面的原因修正后重开向导」；限流、5xx、网络错误与登录 / 授权态（401 / 403）仍可重试。

## 验收记录

- 定向 RED `cd frontend && pnpm exec vitest run tests/unit/components/workspace/console/console-add-model-dialog.dom.test.tsx tests/unit/components/workspace/console/console-models-panel.dom.test.tsx` → `Test Files 2 failed (2)`；`Tests 5 failed | 81 passed (86)`
- 定向 GREEN 同上 → `Test Files 2 passed (2)`；`Tests 86 passed (86)`
- 评审修复 RED `cd frontend && pnpm exec vitest run tests/unit/components/workspace/console/console-add-model-dialog.dom.test.tsx` → `Test Files 1 failed (1)`；`Tests 1 failed | 60 passed (61)`（新用例「401 / 403 仍可重试」失败在 `wizard-retry-failed` 不存在）
- 评审修复 GREEN `cd frontend && pnpm exec vitest run tests/unit/components/workspace/console/console-add-model-dialog.dom.test.tsx tests/unit/components/workspace/console/console-models-panel.dom.test.tsx` → `Test Files 2 passed (2)`；`Tests 87 passed (87)`
- 根 `make check` → `All checks passed!`；`1457 files already formatted`；`✖ 119 problems (0 errors, 119 warnings)`；`All matched files use Prettier code style!`；`i18n key 存活检测通过：1075 个叶子全活。`；`OK 仓库治理约定全过`
- `cd frontend && pnpm check && pnpm test` → `✖ 119 problems (0 errors, 119 warnings)`；`All matched files use Prettier code style!`；`Test Files 344 passed (344)`；`Tests 2977 passed (2977)`
- `cd backend && make test` → 第三次 `12347 passed, 109 skipped, 634 warnings in 86.28s (0:01:26)`（exit 0）；同一棵树前两次红在两条与本批无关的用例上：`1 failed, 12346 passed, 109 skipped, 634 warnings in 139.64s`（`test_aio_sandbox_local_backend.py::test_empty_environment_does_not_warn`）与 `2 failed, 12345 passed, 109 skipped, 634 warnings in 85.91s`（再加 `test_task_framework_liveness.py::test_with_liveness_ticks_and_stops`）；两条单独跑 `2 passed, 1 warning in 1.03s`。本批是纯前端 diff，没有碰 backend；偶发原因与修法已登记 `docs/findings-backlog.md`（未修）

## AI 评审处置（PR #122）

第 1 轮 3 条（1 条内联 medium + 2 条 low 汇总）：

- **medium · bug（已修）**：`isFinalRejection` 把 401 / 403 也当成确定性拒绝。核实：403 确实会落到这里（网关 CSRF 双提交不匹配、非管理员都是 403），属授权态而非请求体问题，给「改不了」提示会误导；401 实际到不了（`core/api/fetcher` 对 401 直接跳登录页并抛 `Error("Unauthorized")`），仍一并排除，让判定不依赖调用方。先写失败用例再改。
- **low · maintainability（不修）**：`hint` 三层嵌套三元，「违反项目禁止嵌套三元规范」不成立——仓库 `AGENTS.md` / `frontend/AGENTS.md` 里没有这条规则（2026-12-08 与 2026-12-09 两批 changelog 已判定过同样的说法）；既有两层嵌套在 PR #121 已合入，抽函数属可选重构。
- **low · maintainability（不修）**：`addManual` 在空值早退时不重置 `manualInvalid`。核实：`manualInvalid` 为真 ⇒ `manualId` 仍带空白（置真那次早退在 `setManualId("")` 之前，之后只有 onChange 会改 `manualId` 且同时清标记），所以早退分支执行时标记必为假，评审设想的状态不可达。

## 未验证

- 未部署、未调用付费 API、未跑 live。

## 已知遗留

- 结果页没有改注册名的入口（并发建出同名绑定时仍需重开向导）。
- 问题 4 的偏宽判定未收窄：改渠道名、排序、凭据标签这类无关编辑也会让卡片回到「未验证」。
- 后端全量测试有两条与本批无关的偶发失败（沙箱空环境告警依赖 `deerflow` logger 档位、liveness tick 依赖机器负载），本批未修，已登记 backlog。
