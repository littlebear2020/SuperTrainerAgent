# model-config 回退静默失效 / 密钥字段误伤修复 changelog

> **状态**：**已执行并合入 main**（PR #114，`gh pr merge --rebase`，合入后 main = `4d493e93`；分支 `model-config-fallback-secret-guard`，基点 `60fd08fc` = origin/main）：4 笔修复 commit + 1 笔 backlog commit + 本 changelog + 本笔收尾。**未部署**；付费调用 0 笔；live 用例仍是 `RUN_LIVE=1` opt-in，本批没有触发。**无数据库迁移、无 `config.yaml` 改动（`config_version` 未动）**。
> **TL;DR**：
> - 做了什么：修两条已确认的遗留缺陷。①回退目标不可用时静默失效——写入口对新挂上 / 改成的回退引用校验目标是否生效（409 `fallback_target_inactive`），物化层对被丢弃的回退出声提醒，前端下拉排除不生效的绑定、当前值保留并标注。②密钥字段名识别把 `authorization_url` 误判成密钥——后端与前端各加一份明确白名单（`authorization_url` / `auth_url` / `authorize_url` / `token_url`）。
> - 关键决策：写入口只在「新挂上 / 改成」时拦，存量脏数据不挡无关编辑；`details.reason` 区分 `binding_disabled` / `channel_disabled`；物化层对「引用者自己没进名册」不重复报；前端渠道状态用列表行自带的 `channel_enabled`，不新增接口；白名单按整键归一化比对，不用「以 url 结尾就放行」这类宽规则。
> - 影响面：`backend/app/gateway/model_config/{store,materialize,secrets}.py` + 三个后端测试文件；前端 `console-capabilities-panel.tsx`、`schema-form.ts`、三份 i18n 与两个测试文件。
> - 验证：每条都有先红后绿的定向证据（见「逐条结论」）；四个门禁全绿——后端全量 `make test` 第一次跑有 1 条与本批无关的墙钟时序用例失败、第二次全绿（见「验收记录」），前端 `pnpm check`、根 `make check`、`check_docs_convention.py` 退出码均为 0。

## 逐条结论

| 条目 | 结论 | commit | 改动（文件:行） | 验证（先红 → 后绿） |
|---|---|---|---|---|
| 任务一·① 写入口不拦「回退目标不生效」 | 成立已修 | `ef8b46af` | `store.py:695-710`（`_validate_binding` 新增守卫）、`:648`（形参 `previous_fallback_binding_id`）、`:835`（`update_binding` 传入库中现值） | 红：`DID NOT RAISE <class 'app.gateway.model_config.errors.Conflict'>`（1 failed / 1 passed）；绿：`test_model_config_store.py` 55 passed，14 个 model-config 测试文件 478 passed |
| 任务一·② 物化层静默丢弃回退 | 成立已修 | `bed09265` | `materialize.py:306-329`（按全部绑定取目标、丢弃时 append 提醒） | 红：3 failed / 3 passed，warnings 分别为 `()` / `('对话模型 m-b 未进运行时名册：所属渠道已停用。',)` / `('对话模型 m-b 未进运行时名册：环境变量 MC_UNSET_KEY 未设置。',)`；绿：`test_model_config_materialize.py` 32 passed，14 个文件 482 passed |
| 任务一·③ 前端下拉不过滤渠道状态 | 成立已修 | `a0b21d82` | `console-capabilities-panel.tsx:489-514`（`fallbackOptionsFor`）、`:726`（表单）、`:967`（行内）；i18n `mcFallbackTargetInactive`（`types.ts:258` / `zh-CN.ts:292` / `en-US.ts:302`） | 红：`expected [ '', 'b1', 'b2', 'b4' ] to deeply equal [ '', 'b1', 'b2' ]`（1 failed / 68 passed）；绿：DOM 套件 69 passed、console 单元 19 文件 237 passed、`check_i18n_keys.mjs` → `950 个叶子全活`、`tsc --noEmit` exit 0 |
| 任务二 密钥字段名识别误伤 `authorization_url` | 成立已修 | `e6720571` | `secrets.py:36-40`（`_NON_SECRET_KEYS`）、`:89-93`（`looks_like_secret_key` 先查白名单）；前端镜像 `schema-form.ts:60-70`、`:109-116` | 红：后端 4 failed / 102 passed（`authorization_url` / `Authorization-Url` / `AUTHORIZATION_URL` 仍为 True，`find_secret_keys` 报出 `oauth.authorization_url`）、前端 2 failed / 93 passed（`authorization_url: expected true to be false`；DOM 报「参数里不能出现密钥字段：authorization_url」）；绿：后端 106 passed、前端 95 passed |

任务一的三处合起来是一条链路：写入口挡住新的空配，物化层对存量空配出声，前端不再提供会落空的选项。`_clear_or_block_fallback`（停用「正被别人当回退目标」的绑定或渠道时 409 `fallback_in_use` / 确认后清空引用）没有改动，既有回归用例 `test_disabling_fallback_target_needs_confirmation` 与 `test_fallback_referrer_under_a_disabled_channel_does_not_block` 仍绿。

## 需要知情的取舍

- **R1 写入口只在「新挂上 / 改成」时拦**：create 恒拦；update 仅当 patch 的 `fallback_binding_id` 与库中现值不同才校验目标是否生效。存量脏数据（引用者当时不生效、目标后来被停用）不挡无关编辑（改名、启停），由物化层提醒与前端「已停用」标注兜底。代价：管理员重新启用一条带脏引用的绑定不会被拦，回退仍不生效但会出声。依据：brief 说「校验 `fallback_binding_id` 时」拦，且既有口径是「渠道停用前就启用的绑定不受牵连，改名这类无关编辑照常放行」。
- **R2 错误码**：409 `Conflict` + `details.reason` = `binding_disabled` / `channel_disabled`（与 `fallback_in_use` / `slot_taken` 同属「与当前库状态冲突」）。目标不存在 / 跨能力 / 指向自身仍是既有的 422 `invalid_fallback`。
- **R3 物化提醒范围**：引用者自己没进名册时不再单独报回退提醒——它自己的「未进运行时名册」提醒已经说明了原因；只在该引用者确实在名册里、而目标不生效时才点名两端。
- **R4 前端「密码框」验收不成立**：`isSecretLikeKey` 只被 `parseExtraJson` 用于拒绝高级参数里的密钥键，参数表单没有「密钥字段渲染成密码框」这条链路（`type="password"` 只出现在渠道凭据的密钥输入框，与字段名识别无关）。按实际行为写断言：白名单键不被判为密钥、不被 `parseExtraJson` 拒绝、能进提交体；上一轮堵上的键仍被判为密钥并被拒绝。没有硬造密码框。
- **白名单只认整键**：`authorization_endpoint` 不在 brief 给的四个名字里，仍按密钥拦；要放行得先定「哪些端点名算普通配置」，本批不扩。

## 未修并登记 backlog

- `docs/findings-backlog.md`：`backend/app/gateway/routers/skills.py:212` 的 `logger.error(f"…", e, exc_info=True)`——f-string 消息又带位置参数，logging 走 `msg % args` 会抛 `TypeError: not all arguments converted`，故障时把真实错误吞掉；本批不改该文件。
- 同一文件：ViMax 成本预估（未知 TTS 价目记 ¥0）与声音分身试听缓存键两条加上「对应功能已弃用、不在项目范围内，不再处理」。
- 同一文件：非对话模型能力的 `fallback_binding_id` 写入口照收，物化层只遍历对话模型（`materialize.py:228` 的 `ordered`），前端也只给对话模型渲染回退下拉——通过 API 给生图等绑定挂回退会被静默接受且永不生效。本批只修对话模型这条链路。
- 同一文件：`tests/test_video_gen_watchdog.py::test_tts_batch_pings` 在 xdist 满载时偶发失败（慢 TTS 窗口只有 `asyncio.sleep(0.12)`，watchdog tick 在窗口内只 touch 1 次）；本批两次全量里第一次失败、第二次通过，单跑 3 次均绿，与本批改动无关。
- 同一文件：P1-7（回退目标不校验是否生效）勾掉并链接本批；AI 评审第 2 轮那条密钥守卫误伤按本批实际进度回填（白名单放行四个名字，`authorization_endpoint` 仍拦）。
- 同一文件：AI 评审第 1 轮（PR #114）的 3 条 low 全部不修——`fallbackOptionsFor` 的嵌套三元、每行渲染全量 filter + flatMap、标签后缀硬编码全角括号；依据见「AI 评审处置」。

## 本地环境说明

- 主 clone 根目录曾有一个**空的、未被 git 跟踪**的目录 `extensions_config.json`（2026-11-27 创建，被 `.gitignore:43` 忽略、0 项），会让 `make test` 出现 45 处 `Failed to load extensions config … Is a directory`。确认是空目录且未跟踪后按 brief 授权 `rmdir` 删除；worktree 里本来就没有这个目录，两次全量日志里该报错命中 0 次。
- `QIHU_API_KEY`：brief 记录主 clone 不设该变量时有 24 处 `ValueError: Environment variable QIHU_API_KEY not found`。在 worktree 里**不导出**该变量跑全量，日志里 `QIHU_API_KEY` 命中 0 次——这 24 处没有在 worktree 复现，成因未查。第二次全量按 brief 的允许在命令前导出占位值 `QIHU_API_KEY=mc-test-placeholder`，用例总数与第一次一致（12263 条）。**没有改 `config.yaml`，也没有造密钥。**

## 验收记录

- `cd backend && make test`（不导出 `QIHU_API_KEY`）→ `1 failed, 12262 passed, 109 skipped, 638 warnings in 191.11s (0:03:11)`，退出码 2；唯一失败 `tests/test_video_gen_watchdog.py::test_tts_batch_pings`（`AssertionError: TTS 批期间 updated_at 须前进（touch ≥2 次），实际 1`）；日志里 `QIHU_API_KEY` / `Environment variable … not found` / `Failed to load extensions config` 命中 0 次。
- `cd backend && make test`（`QIHU_API_KEY=mc-test-placeholder`）→ `12263 passed, 109 skipped, 634 warnings in 114.79s (0:01:54)`，退出码 0。
- `cd backend && .venv/bin/python -m pytest tests/test_video_gen_watchdog.py -q`（连跑 3 次）→ `15 passed` ×3（上面那条失败单跑不复现）。
- `cd frontend && pnpm check` → 退出码 0；eslint `✖ 120 problems (0 errors, 120 warnings)`（全是既有 warning）、`tsc --noEmit` 无输出、`All matched files use Prettier code style!`。
- 根 `make check` → 退出码 0；含 `knip`（1 条配置提示）、`i18n key 存活检测通过：950 个叶子全活。`、`OK 仓库治理约定全过`。
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`，退出码 0。
- `cd frontend && node scripts/check_i18n_keys.mjs` → `i18n key 存活检测通过：950 个叶子全活。`
- 定向测试（先红后绿）→ 见「逐条结论」的验证列。
- pre-commit（每笔 commit）→ 六项全 Passed（`ruff lint` / `ruff format` / `eslint` / `prettier` / `gitleaks` / `docs convention`）。
- `git push -u origin model-config-fallback-secret-guard` → pre-push 九项全 Passed（上面六项 + `backend fast tests` / `frontend tests + typecheck` / `core paths no-direct-push`），退出码 0。
- `gh pr checks 114`（PR 侧 CI）→ 7 项 `pass`：backend-unit-tests 5m34s、e2e-tests 10m16s、frontend-unit-tests 2m6s、lint-frontend 2m11s、perf-budgets 58s、quick-checks 31s、review 1m43s。
- `gh pr merge 114 --rebase` → `state=MERGED mergedAt=2026-12-09T16:01:57Z mergeCommit=4d493e93`；分支上 6 笔 commit 一对一换成 main 上的 `ef8b46af` / `bed09265` / `a0b21d82` / `e6720571` / `86e129a9` / `4d493e93`。

## AI 评审处置

- PR #114 draft → ready 一次转正（零 WIP push），AI 评审只跑了 **1 轮**：3 条发现全是 low（2 条 maintainability、1 条 performance），0 条 high / medium；都因策略路由到汇总评论，没有内联评论。
- 三条 low 按约定不修、批量登记 `docs/findings-backlog.md`：
  - `console-capabilities-panel.tsx:499-503` 嵌套三元——「违反项目禁止嵌套三元的约定」不成立（`AGENTS.md` / `frontend/AGENTS.md` / `backend/AGENTS.md` / `.opencodereview/rule.json` 与前端 eslint 配置里都没有这条规则，上一批 `changelog-2026-12-08-model-config.md` 对同一说法做过同样的核对）；可读性建议成立，但只有两层、每层一个条件。
  - `:495` 每行渲染对 `bindings` 全量 filter + flatMap——绑定是管理员手工维护的十几到几十条，评审自己也写了「数据量通常很小问题不大」。
  - `:508-510` 标签后缀硬编码全角括号、en-US 下中英混排——新代码沿用同文件 `:221` 渠道名后缀的既有写法；建议的 `c.mcNameWithSuffix` 这个 key 不存在，要改得连同 `:221` 一起加带占位的 key 并改三份语言文件，属独立小批。
- 处置留痕：PR 评论 <https://github.com/littlebear2020/SuperTrainerAgent/pull/114#issuecomment-7557246284>。
