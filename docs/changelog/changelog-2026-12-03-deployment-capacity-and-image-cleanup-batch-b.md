# 部署容量与镜像清理 Batch B：Web recursion_limit 2500→5000 成对提升（2026-12-03）

> **状态**：已执行（随 `feat(run-budget)` PR 合入 main；PR 编号与合入提交在主计划状态头回填）。对应计划 `docs/plans/2026-11-30-deployment-capacity-and-image-cleanup-plan.md` 的 PR 2（T2.1–T2.6）；未部署、未调用付费 API，服务器生效按 R4 由用户执行。
> **TL;DR**：本批把 Web 端单次 run 的步数预算 2500→5000 成对提升——前端下发值、网关兜底常量、schema 默认与 `config.example.yaml` 四处同值，并用成对守卫测试钉住；关键决策 = 服务端钳制仍是总闸（服务器 `config.yaml` 未改前，前端发 5000 也会被钳回 2500），不递增 `config_version`；影响面 = 仅 `hooks.ts` + 网关钳制常量/schema 默认/示例配置/测试/文档注释，无部署动作。

## 改动清单

- [x] T2.1 前端 `frontend/src/core/threads/hooks.ts:920`：`recursion_limit: 2500` → `5000`；`stream-submission-lifecycle.dom.test.tsx` 增加 `stream()` 参数断言 `config.recursion_limit === 5000`（随 `pnpm test` 运行）。
- [x] T2.2 网关钳制与 schema 默认：`backend/app/gateway/services.py` 的 `_DEFAULT_MAX_RECURSION_LIMIT = 5000`；`app_config.py` 的 `max_recursion_limit` 默认 `5000`；客户端不发时的 `_DEFAULT_RECURSION_LIMIT = 100` 不变。
- [x] T2.3 `config.example.yaml`：`max_recursion_limit: 5000`，注释补 2026-11-30 依据并更新「前端发 5000」表述；不递增 `config_version`（仅取值变化）。
- [x] T2.4 测试：两个默认值用例改写为 5000；`:203`、`:215` docstring 去具体数字；新增 `test_web_recursion_limit_is_paired_across_layers`（hooks.ts 字面量 = schema 默认 = 示例配置 = 网关兜底常量）与 `test_build_run_config_accepts_web_default`（schema 默认值原样通过、+1 被钳）。
- [x] T2.5 文档注释：`BACKEND_MODULE_NOTES.md`、`sandbox_circuit_breaker_middleware.py` docstring、`2026-11-18-model-mode-ladder-plan.md` 勘误追加（2026-11-30：上限 2500 → 5000）。
- [x] T2.6 PR 流程：分支 `run-budget-recursion-limit-5000`，门禁见下，PR 标题与正文按计划。

## 验收记录

- `make check` → `make check exit=0`；ruff `All checks passed!`；eslint `✖ 120 problems (0 errors, 120 warnings)`（= 基线）；prettier `All matched files use Prettier code style!`；`i18n key 存活检测通过：807 个叶子全活。`；`OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`
- `cd backend && uv run pytest tests/ -q` → `11076 passed, 108 skipped, 556 warnings in 722.61s (0:12:02)`
- `cd frontend && pnpm check && pnpm test` → exit 0；`pnpm check`：`0 errors, 120 warnings`、`All matched files use Prettier code style!`；`pnpm test`：`Test Files 324 passed (324)`、`Tests 2577 passed (2577)`
- RED（先证测试有效）：前端断言在改 `hooks.ts` 前 → `expected { recursion_limit: 2500 } to match object { recursion_limit: 5000 }`；后端定向 → `3 failed, 172 passed`（两个默认值用例 + 成对守卫；守卫在只有前端侧为 5000 时报 `assert 5000 == 2500`）
- GREEN（定向）：`cd backend && PYTHONPATH=. uv run pytest tests/test_gateway_services.py tests/test_run_worker_recursion_error.py tests/test_stop_reason_stamping.py tests/test_loop_detection_middleware.py -q` → `175 passed, 1 warning in 1.15s`

## PR 评审处置（OCR 第 1 轮）

- low（maintainability，路由到汇总）：建议把 `recursion_limit` 抽为具名常量并注明与后端钳制上限的对齐关系；可选由后端 `/config` 下发。处置：采纳注释——在 `hooks.ts` 的 `recursion_limit: 5000` 处注明与 `AppConfig.max_recursion_limit` 成对维护、服务器 `config.yaml` 是总闸；不抽常量（计划的成对守卫按字面量 `recursion_limit: N` 读取源码，T2.4，抽常量会偏离钉住的形态）；后端下发属扩面设计，不在本批。

## 行为级验证（服务器，R4，用户执行）

- 主计划 R4：`get_app_config().max_recursion_limit` 输出 `5000`；浏览器 Network 中 `runs/stream` 请求体 `config.recursion_limit` 为 5000；`docker logs deer-flow-gateway 2>&1 | grep "clamped recursion_limit"` 不再出现 `-> 2500`。
