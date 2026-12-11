# 模型配置「一眼会用」评审修复批：4 条 minor 核实后逐条修

> **状态**：已执行（2026-12-11；分支 `fix/model-config-easy-setup-review`，PR #121 已合入 main `53cfd847`；未部署、未调用付费 API、未跑 live）
> **TL;DR**：核实 PR #120 评审转来的 4 条 minor，4 条全部成立并逐条修复：① 360 智搜 / 360 网页分析存量带空白的 `upstream_model` 不再被无关 PATCH 锁死；② 向导手填注册名先清洗再查重、撞名当场拦下，`name_taken` 与 `model_taken` 的提示分开；③ 默认显示名截到 64、显示名输入框限 64；④ 探活记录早于渠道 / 生效凭据的变更时间时按「未验证」渲染，失败态带上探活时间。每条都先写失败测试再改实现（backend 1 条、frontend 8 条新增 + 2 条更新）。
> **关键决策**：问题 1 的存量核查（只读 SQL）在本机做不了（生产 / 测试库不可达），直接做存量豁免——无存量时零影响，新建恒校验、改成带空白的新值仍 422；问题 4 按最简口径实现，接受「改渠道名 / 排序 / 凭据标签这类无关编辑也会显示未验证」的已知偏宽；结果页不加改注册名入口（不在建议内，并发撞名仍需重开向导）。
> **影响面**：backend 2 个文件（`model_config/store.py` + 1 个测试）；frontend 7 个文件（向导、模型面板、两份 locale + locale 类型、两个测试文件）；`config_version` 未碰；无迁移；禁区一行未动。

## 核实结论

| # | 结论 | 依据 |
|---|---|---|
| 1 | 成立（机制属实；存量无法在本机核查） | `backend/app/gateway/model_config/schemas.py:367`、`:369-377` 两条 360 组合已无 `model_is_label=True`（`12f6dfca..f4ce80b9` 的 diff 确认是本批去掉的）；`store.py:666-670` 非显示名组合含空白即 422；`store.py:828-835` 每次 PATCH 都用合并后的值重校验；`adapters/search_360.py:84`、`adapters/fetch_360.py:36` 运行时原样发给上游 |
| 2 | 成立 | `console-add-model-dialog.tsx:1313-1326` `reserved` 只供自动名去重、手填名原样透传；`:1489-1491` 两种撞名都标不可重试；`:1660-1735` 结果页没有改注册名的入口；`zh-CN.ts:471` 文案指向 id |
| 3 | 成立 | `console-add-model-dialog.tsx:1329` `display_name` 默认取 id、不截断；`:2032-2058` 显示名输入框只在单选时渲染、无 `maxLength`；`schemas.py:194` `display_name` 上限 64、`routers/admin_model_config.py:140` `upstream_model` 上限 128 |
| 4 | 成立 | `core/console/model-config/hooks.ts:142-157` 只取最新一条账号级 `probe`、不与渠道 / 凭据变更比较；`console-models-panel.tsx:594-617` 失败态不带时间；`store.py:490` 渠道编辑会抬 `updated_at`、`:556-559` 换密钥写 `credential.create/rotate`、`:986-1001` 只有探活写 `probe` 行 |

## 做法

| 问题 | 改动 | 回归测试 |
|---|---|---|
| 1 存量带空白的 `upstream_model` 被无关编辑锁死 | `store.py` `_validate_binding`：`upstream_model` 与 `previous_model` 相同（去首尾空白后）时跳过「不能含空白」这一条；空值与 128 长度照常校验，写法同已有的 `model_taken` 存量例外 | `backend/tests/test_model_config_store.py::test_a_legacy_whitespace_upstream_model_stays_editable`（未改该字段的停用 / 改参数放行；改成带空白的新值 422；新建仍 422） |
| 2 手填注册名撞名后是死路 | `console-add-model-dialog.tsx`：抽出 `sanitizeChatName`（trim → 空白与 `/` `\` 换 `-` → 截 64），自动名与手填名共用；`buildItems` 先查 `reserved`，命中就 `setFormError` 并返回 `null`（不发请求）；`Outcome` 增 `hint`，`name_taken` → `mwNameNotRetryable`、`model_taken` → `mwNotRetryable`；注册名输入框加 `maxLength`；i18n 三处补 `mwChatNameTaken` / `mwNameNotRetryable` | `console-add-model-dialog.dom.test.tsx`：手填名撞已有绑定当场拦下（`createCapabilityBinding` 未被调用）、手填名清洗、手填名截到 64；`name_taken` 用例改为断言 `mwNameNotRetryable` 且不含 `mwNotRetryable` |
| 3 默认显示名未截断 | `console-add-model-dialog.tsx`：`display_name` 统一 `.slice(0, DISPLAY_NAME_MAX)`；显示名输入框加 `maxLength` 并在 `onChange` 截断 | `console-add-model-dialog.dom.test.tsx`：id 超 64 字符时 `display_name` 截到 64；显示名输入框 `maxLength=64`、超长输入按 64 截断 |
| 4 换密钥 / 改端点后仍显示旧探活结论 | `console-models-panel.tsx`：新增 `epoch` / `probeIsStale`，探活 `created_at` 早于渠道 `updated_at` 或任一**生效**凭据 `updated_at` 时按「未验证」渲染（色调 muted、不挂旧失败详情的 title）；失败态文案补上探活时间 | `console-models-panel.dom.test.tsx`：早于渠道变更 → 未验证、早于生效凭据变更 → 未验证、都早于探活 → 仍「连接正常」；失败用例补断言带时间 |

问题 4 的时间比较对不带时区后缀的串按 UTC 解析（后端 `_now()` 写的就是 UTC，SQLite 读回来会丢后缀），不依赖浏览器时区。

## 用户可感知变更

- 360 智搜 / 360 网页分析若存有带空白的旧「上游模型」值，管理员仍能停用、改参数；改成新的带空白值会被拒并提示。
- 向导里手填的注册名与自动名走同一套清洗；撞上已有注册名时当场提示「注册名 X 已被占用，请换一个」，不再走到不可重试的结果页。
- 结果页上撞注册名的提示从「换一个 id」改为「换一个注册名」。
- 模型 id 或手填显示名超过 64 字符时按 64 截断，不再吃后端 422。
- 换密钥、改端点后，账号卡片的探活状态回到「未验证」，直到重新探活；探活失败时显示失败时间。

## 验收记录

- 定向 RED（backend）`cd backend && CI=true PYTHONPATH=. uv run pytest tests/test_model_config_store.py -q -k "legacy_whitespace or label_but_model"` → `1 failed, 1 passed`（`InvalidInput: 上游模型 / 音色 id 不能为空、最长 128 个字符；模型与音色 id 不能含空白。`，`store.py:670`）
- 定向 GREEN（backend）`cd backend && CI=true PYTHONPATH=. uv run pytest tests/test_model_config_store.py -q` → `56 passed, 1 warning in 3.67s`
- 定向 RED（frontend）`pnpm vitest run tests/unit/components/workspace/console/console-add-model-dialog.dom.test.tsx tests/unit/components/workspace/console/console-models-panel.dom.test.tsx` → `Test Files 2 failed (2)`；`Tests 9 failed | 70 passed (79)`
- 定向 GREEN（frontend）同上 → `Test Files 2 passed (2)`；`Tests 79 passed (79)`
- `pre-commit run --files <9 个改动文件>` → `ruff lint` / `ruff format` / `eslint (frontend)` / `prettier (frontend)` / `gitleaks (secret scan)` 全部 `Passed`
- `cd backend && make test` → `12347 passed, 109 skipped, 635 warnings in 145.91s (0:02:25)`
- `cd frontend && pnpm check` → `✖ 119 problems (0 errors, 119 warnings)`；`All matched files use Prettier code style!`（第一次跑红在 tsc：`console-models-panel.tsx(106,40) error TS2345`、`(107,10) error TS18047`——新写的 `reduce` 没给泛型被推断成 `number | null`；补 `reduce<number>` 后绿）
- `cd frontend && pnpm test` → `Test Files 344 passed (344)`；`Tests 2970 passed (2970)`（本批前 2962，净增 8 条）
- 根 `make check`（含本 changelog）→ backend lint `All checks passed!`、`1457 files already formatted`；frontend `✖ 119 problems (0 errors, 119 warnings)`、`All matched files use Prettier code style!`；`i18n key 存活检测通过：1073 个叶子全活。`；`OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`

## 未验证（如实记录，不算已验证）

- 问题 1 的存量行核查：生产 / 测试服务器上 360 智搜 / 360 网页分析是否有带空白的 `upstream_model` 旧行，没有查（不部署、不连服务器）；本机 `backend/data/deerflow.db` 没有模型配置表。豁免对无存量的库零影响。
- 真实 key 的探活与真实上游：未跑；问题 4 的「未验证」渲染只用单元测试验证。
- 未部署。

## 已知遗留（已登记 `docs/findings-backlog.md`，主 clone 工作区未提交）

- SQLite 后端时间戳不带时区后缀，`formatDateTime` 按本地时区解析，控制台审计 / 探活时间在 UTC+8 环境显示早 8 小时。
- 向导里非对话能力的「绑定名」输入框没有 `maxLength`（后端上限 64）。
- 向导结果页没有改注册名的入口：并发建出同名绑定时仍需重开向导。
