# 模型配置「一眼会用」批：账号卡片 + 两步添加向导，8 类能力管理员自助配置

> **状态**：已执行（2026-12-10；分支 `model-config-easy-setup` → PR #120 → main，rebase 合入 `f4ce80b9`；未部署、未调用付费 API、未跑 live；行为验收在本地栈 + 假上游上完成，真实 key 的项记为未验证）
> **TL;DR**：控制台新增「模型」页——一张卡 = 一个账号（厂商 · 端点 · 密钥末四位 · 探活状态与延迟），「添加模型」两步向导（① 账号 ② 模型）覆盖全部 8 类能力，成员在聊天框模型选择器里直接选；现有渠道 / 能力 / 定价 / 审计原样收进「高级配置」。后端只加只读增量：渠道模型列表接口、`forms` 补 `model_is_label` / `unmetered` / `probe_families` / `provider_slots`、订正两处 `model_is_label` 错标、补 4 条 `notes`。
> **关键决策**：不改数据模型（无迁移）、不改成员选择器、不做成员自带密钥；向导按「建 → 探活 → 启用」直接打 api；步骤 ② 默认能力跟随步骤 ①（批次 4 验收时发现并修掉的缺陷，计划未覆盖）；静态走查按向导实际渲染的 25 个厂商选项做（覆盖 21 个组合）；AI 评审第 1 轮的 1 high + 3 medium 在第 6 笔修掉（保存序列卸载保护、在途与待处理时不可关闭、账号找不到时给返回入口、`null` 与 `undefined` 缓存键分离），其余 5 medium + 12 low 登记 backlog；第 2 轮的 3 条 medium bug 在第 7 笔修掉（卸载后不再建剩余条目、`name_taken` 不可重试、渠道侧写入定向失效上游模型名单），1 条 maintainability medium 复提后维持原处置、10 条 low 登记 backlog；第 3 轮 5 条 medium 里成本低的 3 条在第 8 笔修掉（forms 防御合并下沉到 hook 并把三份 `EMPTY_FORMS` 合并进 `core/console/model-config/constants.ts`、关掉上游模型名单的焦点 / 重连重拉、卸载时提示已建但未启用的对话绑定），2 条 medium 与 12 条 low 登记 backlog。
> **影响面**：frontend 25 个文件（`console/{console-page,console-models-panel,console-add-model-dialog,console-model-config-form,console-channels-panel,console-capabilities-panel}.tsx`、`core/console/model-config/{types,api,hooks,constants}.ts`、两份 locale 与 locale 类型、12 个测试文件）；backend 7 个文件（`model_config/{probe,schemas}.py`、`routers/admin_model_config.py` + 4 个测试文件）；`config_version` 未碰；`docker/`、`skills/`、`backend/seed/agents/`、镜像与 worker 一行未动。

## 做法（按 commit）

| commit | 内容 |
|---|---|
| `a45db73e` | 后端只读增量：`GET /api/admin/model-channels/{id}/models`（用渠道自己的 key 请求 `{base}/models`；不占探活冷却 / 日额度、不写审计；非 `openai_chat` 回 422 `models_list_unsupported`）；`forms` 补 `model_is_label` / `unmetered` / `probe_families` / `provider_slots`；订正 360 智搜 / 360 网页分析两处 `model_is_label` 错标；四个组合补 `notes` |
| `1c54c257` | 「模型」页（账号卡片 + 展开区按能力分组 + 行操作 测试 / 设为默认 / 停用 / 上架）与两步添加向导（账号复用、渠道名自动去重、密钥失败可重试、部分失败汇总） |
| `9bf60443` | 渠道 / 能力 / 定价收进「高级配置」二级页签，管理员默认落在「模型」（渲染期推导，不写 effect）；更新受影响的既有测试 |
| `d57993ab` | 计划外的第 5 笔：向导步骤 ② 默认能力跟随步骤 ①（先写失败测试再实现） |
| `73c575d9` | 计划外的第 6 笔：AI 评审第 1 轮修复（先写失败测试再实现）——保存序列加卸载保护、在途 / 待处理时 Esc 与点遮罩关不掉向导、账号不在列表里时给错误与返回入口、pending 态去掉「取消」、`useCapabilityBindings` 的 `null` 与 `undefined` 缓存键分离 |
| `6d4dd60f` | 计划外的第 7 笔：AI 评审第 2 轮修复（先写失败测试再实现）——`createAll` 每轮先看 `unmountedRef`（卸载后不再建剩余条目）、`name_taken` 并入不可重试、渠道侧四个写入成功后定向失效该渠道的上游模型名单 |
| `f4ce80b9` | 计划外的第 8 笔：AI 评审第 3 轮修复（先写失败测试再实现）——`useModelConfigForms` 用 `select` 与 `EMPTY_FORMS` 合并（三个面板的副本合并进 `core/console/model-config/constants.ts`，向导不再直接吃网关原始响应）、`useChannelModels` 关掉焦点 / 重连重拉、保存被父级关掉时提示已建但未启用的对话绑定 |

计划 §0.1 定了四笔 commit，第 4 笔是合入后 main 上的 docs；`d57993ab`（批次 4 行为验收发现的缺陷）、`73c575d9`（AI 评审第 1 轮）、`6d4dd60f`（AI 评审第 2 轮）与 `f4ce80b9`（AI 评审第 3 轮）各自单独成笔（计划未覆盖，按「自行裁定并记进 changelog」处理）。

表里是 rebase 合入后 main 上的 SHA；PR #120 内对应的分支 SHA 依次为 `74ff19da` / `02f1af98` / `adcf0a5f` / `e503088f` / `c1dfea82` / `e8b233a2` / `7f000b30`（PR 的处置评论引用的是后者）。

## 计划外裁定

- **步骤 ② 默认能力**：§4.3 只写了「仅当该账号的协议族支持多个能力时显示能力选择」，没写默认值。实现取步骤 ① 选的能力；从账号卡片直接进向导（没走过步骤 ①）时落到账号的第一个能力。
- **静态走查范围**：§6.2 第 4 条写「21 个组合」，向导在步骤 ① 按预设实际渲染 25 个厂商选项（`preset` 为空的组合按预设展开），按 25 个走。
- **§6.2 第 1 / 2 条用本地假上游**（只实现 `GET /v1/models` 与 `POST /v1/chat/completions`）走通，没有取真实 key（未获授权）。
- **`useCapabilityBindings` 缓存键**：计划 §5 批次 2 的字面写法是 `capability ?? "all"`；AI 评审指出 `null`（不查）会读到 `undefined`（全部能力）的缓存，改为 `capability === null ? null : (capability ?? "all")`。现状没有调用方传 `null`，属防御性修正。
- **pending 态的「取消」**：计划 §4.3 的 pending 态只写了「重试保存密钥 / 停用这个账号」，实现时多给了一个「取消」；AI 评审指出它会留下启用但无凭据的账号，已去掉，并让 Esc / 点遮罩在 pending 态也关不掉向导。
- **渠道侧写入对上游模型名单的失效**（评审第 2 轮）：`useChannelModels` 的缓存键刻意放在 `model-config` 命名空间之外（绑定侧写入不该重拉上游）。修法没有采用评审建议的「键里带 `channel.version`」（凭据增删换不改渠道版本，覆盖不全），而是给 `useWrite` 加可选的 `staleChannelModels`：改渠道、增 / 改 / 删凭据四个写入成功后定向失效 `["console", scope, "channel-models", channelId]`；停用渠道与探活不改上游声明，不失效。
- **推翻第 1 / 2 轮「不合并 `EMPTY_FORMS`」的处置**（评审第 3 轮）：前两轮以「计划口径是现有面板原样复用、不改内部逻辑与 props」为由没合并；第 3 轮评审指出向导本身缺防御合并（网关回残缺形状会白屏），只补向导会变成四处各写一遍，于是改为把 `EMPTY_FORMS` 收进 `core/console/model-config/constants.ts`、合并动作放进 `useModelConfigForms` 的 `select`——面板与向导读到的都是完整 forms，`select` 是纯函数、不改面板 props。`rankOf` / `RANKED_CAPABILITIES` / `isCode` 仍重复（面板与向导各自的行为口径还没对齐），留 backlog。
- **上游模型名单的焦点 / 重连重拉**（评审第 3 轮）：关掉 `refetchOnWindowFocus` / `refetchOnReconnect`，名单只由渠道侧写入的定向失效驱动；`refetchOnMount` 保留默认（管理员重新打开向导时该刷新就刷新）。

## RED 清单

| 改动 | RED | GREEN |
|---|---|---|
| 步骤 ② 默认能力（`d57993ab`） | `43 tests \| 1 failed` — `AssertionError: expected 'image' to be 'video'` | `43 passed` |
| 保存在途不可关闭 + 卸载保护（`73c575d9`） | `5 failed \| 44 passed (49)` — `expected "vi.fn()" to not be called at all, but actually been called 2 times`（Esc 与遮罩各关了一次）；卸载那条 `expected "vi.fn()" to not be called at all, but actually been called 1 times`（`probeModelChannel`） | `49 passed` |
| 账号不在列表里给返回入口（`73c575d9`） | `expected false to be true`（`wizard-account-missing` 不存在） | 同上 |
| pending 态没有「取消」且不可关闭（`73c575d9`） | `expected true to be false`（`wizard-cancel` 仍在） | 同上 |
| `null` 不读「全部能力」缓存（`73c575d9`，新文件 `model-config-hooks.dom.test.tsx`） | `expected '1' to be 'empty'` | `1 passed` |
| 卸载后不再建剩余条目（`6d4dd60f`） | `expected "vi.fn()" to be called 1 times, but got 2 times`（`createCapabilityBinding`） | `56 passed`（两个文件合计） |
| `name_taken` 不可重试（`6d4dd60f`） | `expected 'qwen-max · 失败注册名 \'qwen-max\' 已被另一条对话…' to contain '改不了，请换一个 id'` | 同上 |
| 渠道侧写入失效上游模型名单（`6d4dd60f`） | 四个用例各 `expected "vi.fn()" to be called 2 times, but got 1 times`（`fetchChannelModels`） | 同上 |
| 残缺 forms 仍给完整形状（`f4ce80b9`） | `expected 'missing' to be '0'`（`FormsProbe` 读到 `capabilities` 缺失） | `58 passed`（两个文件合计） |
| 焦点 / 重连不重拉上游模型名单（`f4ce80b9`） | `expected "vi.fn()" to be called 1 times, but got 2 times`（`fetchChannelModels`） | 同上 |
| 卸载时提示已建但未启用的对话绑定（`f4ce80b9`） | `expected "vi.fn()" to be called 1 times, but got 0 times`（`toast.warning`） | 同上 |

批次 1–3 同样按「先写失败测试、看着它红、再实现」执行。

## 用户可感知变更

| 操作 | 修前 | 修后 |
|---|---|---|
| 管理员进控制台 | 首屏是「运营总览」，模型配置散在两个页签 | 首屏是「模型」页：账号卡片 + 「添加模型」 |
| 步骤 ① 选「生视频」+ 360 / 方舟统一通道 | 步骤 ② 落在「生图」，保存出来是生图绑定，界面上没有任何提示 | 步骤 ② 停在「生视频」，保存的是生视频绑定 |
| 没有主密钥的服务器 | — | 步骤 ① 不显示密钥输入，提示改填环境变量名 |
| 保存在途时按 Esc / 点遮罩 | 向导关闭，后台继续探活并逐条启用（管理员以为取消了） | 关不掉；放行后照常保存完 |
| 密钥没存上 | 有「取消」，关掉会留下启用但没有密钥的账号 | 只剩「重试保存密钥」与「停用这个账号」，Esc / 点遮罩也关不掉 |
| 从已被删除的账号卡片进向导 | 永远停在「加载中」 | 红字说明 + 「返回步骤 ① 选账号」 |
| 保存多条时向导被父级关掉（切路由 / 父级卸载） | 已选的几条继续建完（对话条目悄悄留下停用绑定，非对话条目直接就绪） | 只建到关掉那一刻为止，剩下的不再建 |
| 注册名已被另一条对话绑定占用（`name_taken`） | 标成可重试，点「重试失败项」用同一个名字再撞一次 | 标「改不了，请换一个 id」，不出「重试失败项」 |
| 改渠道端点或增删换密钥后 30 秒内打开向导 | 还展示旧上游的模型名单 | 写入成功即失效，重新拉新上游的名单 |
| 网关 `GET /model-config/forms` 回残缺形状（少字段 / `{}`） | 向导读 `forms.capabilities` 直接 TypeError，整页白屏 | 向导与三个面板拿到的都是与兜底形状合并后的完整 forms |
| 拉好上游模型名单后切到别的窗口，30 秒后再回来 | 焦点重拉一次上游；拉失败会把已经选好的列表换成报错态 | 不重拉，名单保持原样，只在渠道侧写入后失效 |
| 保存多条时向导被父级关掉，且已建出的条目里有对话模型 | 静默留下停用状态的对话绑定 | 弹提示「已创建 N 个对话模型但还没启用，请回到「模型」页确认后再启用」 |

## 验收记录

命令 → 实际输出关键行

- 根 `make check`（第 3 轮修复后，`f4ce80b9`）→ `All checks passed!`（ruff）；`✖ 119 problems (0 errors, 119 warnings)`；`All matched files use Prettier code style!`；`i18n key 存活检测通过：1071 个叶子全活。`（第 2 轮修复后是 1070）；`OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`
- `cd backend && make test`（第 3 轮修复后，`f4ce80b9`）→ `12346 passed, 109 skipped, 634 warnings in 110.10s`
  - 第 2 轮修复前的全量在外部高负载下（load average ≈ 32，外部进程占满 CPU）`2 failed, 12344 passed`：`test_model_config_registry_clock.py::test_a_seed_that_keeps_failing_is_retried_on_a_backoff_not_every_cycle`、`test_task_framework_liveness.py::test_with_liveness_ticks_and_stops`；隔离重跑 `2 passed in 4.47s`；两个文件本批未碰；此后两次全量全绿
- `cd frontend && pnpm check`（第 3 轮修复后，`f4ce80b9`）→ `✖ 119 problems (0 errors, 119 warnings)`；`All matched files use Prettier code style!`
- `cd frontend && pnpm test`（第 3 轮修复后，`f4ce80b9`）→ `Test Files 344 passed (344)`；`Tests 2962 passed (2962)`（第 2 轮修复后 `344 / 2960`，第 1 轮修复后 `344 / 2953`，第 1 轮修复前 `343 / 2947`）
- `pnpm vitest run tests/unit/core/console/model-config-hooks.dom.test.tsx tests/unit/components/workspace/console/console-add-model-dialog.dom.test.tsx` → 第 1 轮修前 `5 failed | 44 passed (49)`（四条断言失败 + 一条 hook 用例，见 RED 清单）；修后 `49 passed`。第 2 轮修前 `6 failed | 50 passed (56)`（两个文件合计，见 RED 清单）；修后 `56 passed`。第 3 轮修前 `3 failed | 55 passed (58)`（见 RED 清单）；修后 `58 passed`
- `pnpm vitest run tests/unit/components/workspace/console/{console-add-model-dialog,console-models-panel,console-model-config}.dom.test.tsx tests/unit/core/console/model-config-hooks.dom.test.tsx`（第 3 轮修复后，`EMPTY_FORMS` 改从 core 引入）→ `Test Files 4 passed (4)`；`Tests 151 passed (151)`
- `pnpm vitest run tests/unit/components/workspace/console/console-add-model-dialog.dom.test.tsx`（`d57993ab`）→ 修前 `43 tests | 1 failed`（`expected 'image' to be 'video'`）；修后 `43 passed`
- push 钩子（pre-commit + pre-push）→ `ruff lint` / `ruff format` / `eslint (frontend)` / `prettier (frontend)` / `gitleaks (secret scan)` / `docs convention check` / `backend fast tests (pre-push)` / `frontend tests + typecheck (pre-push)` / `core paths no-direct-push (pre-push)` 全部 `Passed`
- 行为级（本地栈 + 假上游，Playwright 走真实 UI；证据 `temp/2026-12-10-model-config-easy-setup-evidence/`）：
  - `node smoke.mjs main` → `seconds_open_to_saved: 9.51`；`seconds_open_to_member_visible: 10.72`（目标 ≤120 s）；toast `已添加 3 个模型`；卡片 `连接正常 · 14 ms · 2026/12/10 12:14`；成员 `GET /api/models` 由 `[]` 变为 3 条（`modes: ["flash","standard","ultra"]`）
  - `node smoke.mjs fail` → `拉不到模型列表（鉴权失败（HTTP 401）…），请手动填写模型 id。`；结果页 `部分模型没有添加成功 / fake-chat-bad · 已建成但保持停用 / 重试失败项 / 停用这个账号 / 先这样`；停用后卡片 `已停用`、`addDisabled: true`
  - `node smoke.mjs caps` → 8 类能力各建成 1 条绑定（生图 / 生视频行 `重启后生效`；搜索行「测试」弹 `这次会真实调用一次，可能产生费用…继续？`，已点取消、没有调用；语音合成 `before_visible_to_users: false` → `after_visible_to_users: true`；无探针组合 `此接入方式暂不支持测试`；生视频 360 绑定 `bytedance/seedance-2-0` + `params.provider=seedance`）
  - `node smoke.mjs static` → 25 个厂商选项，`form_error` 全为 `null`；必填项只有语音合成 `gender`；10 个 `model_is_label` 组合 `upstream_visible: false`
  - `node smoke.mjs multi` → `已添加 · fake-chat-mini（openai_compatible-llm）`（`disabled: true`）；`这个 id 已被 fake-chat-pro（openai_compatible-llm）占用，不能重复添加。`；toast `已添加 1 个模型`
  - `node smoke.mjs toggle` → 停用后 `addDisabled: true`；重新启用后 `addDisabled: false`
  - `node smoke.mjs dup` → `triple_click_dispatched: true`；`created_count: 1`
  - `node smoke.mjs nokey`（去掉 `CREDENTIAL_ENCRYPTION_KEY` 重启）→ `master_key_configured: false`；`secret_visible: false`；`env_visible: true`；提示 `服务器没有配置加密主密钥（CREDENTIAL_ENCRYPTION_KEY），不能直接保存密钥。请改填环境变量名，或让运维先配置主密钥。`
- PR #120 CI（四轮均全绿）→ 第 4 轮（`f4ce80b9`）：`quick-checks 28s`、`perf-budgets 1m11s`、`lint-frontend 2m7s`、`frontend-unit-tests 2m43s`、`review 3m14s`、`backend-unit-tests 4m37s`、`e2e-tests 12m47s` 全部 pass

## 未验证（如实记录，不算已验证）

- 真实 key 的「探活通过」与「成员可选」：§6.2 第 1 / 2 条验证的是界面与后端流程（假上游），不等于真实厂商可用。
- 部署后验证（§6.3）：生图 / 生视频的真实生成与重启生效；语音合成音色可听；搜索 / 抓取 / 识别 / 文档识别的真实调用与计费；行级「测试」对真实 key 的结果；多副本部署下主密钥一致。
- §9 的存量行核查：主 clone 的本地库 `backend/data/deerflow.db` 只有 `alembic_version` / `writer_doc_shares` / `writer_doc_versions` 三张表，没有模型配置表，本地不存在「360 智搜 / 360 网页分析 的 `upstream_model` 带空白」的行；测试服务器与生产的存量行没有查（不部署、不连服务器）。
- 验收夹具的假 key `sk-fake-valid` / `sk-fake-invalid` 末四位相同（都是 `alid`），卡片上的「密钥 ••••alid」区分不了两把——夹具问题，不是产品缺陷。

## 评审处置

| 轮次 | run | 结果 | 处置 |
|---|---|---|---|
| 1 | `48551113815-1` | 1 high + 9 medium 内联 + 12 low | 修掉 1 high + 3 medium（`73c575d9`）；其余 5 medium + 12 low 登记 backlog |
| 2 | `48556854004-1` | 0 high；4 medium + 10 low | 修掉 3 条 medium bug（`6d4dd60f`）；1 条 maintainability medium 复提、维持原处置；10 low 登记 backlog |
| 3 | `48561813166-1` | 0 high；5 medium + 12 low | 修掉成本低的 3 条 medium（`f4ce80b9`）；2 medium + 12 low 登记 backlog |
| 4 | `48568674363-1` | 0 high、0 medium；17 low | 无代码改动；4 条新登记 backlog，13 条与已登记条目重合 |

逐轮处置评论：<https://github.com/littlebear2020/SuperTrainerAgent/pull/120#issuecomment-7587644809>（第 1 轮）、<https://github.com/littlebear2020/SuperTrainerAgent/pull/120#issuecomment-7588335803>（第 2 轮）、<https://github.com/littlebear2020/SuperTrainerAgent/pull/120#issuecomment-7589343680>（第 3 轮）、<https://github.com/littlebear2020/SuperTrainerAgent/pull/120#issuecomment-7589834264>（第 4 轮）。第 3 轮推翻了第 1 / 2 轮「不合并 `EMPTY_FORMS`」的处置（见「计划外裁定」）。

## 已知遗留（已登记 `docs/findings-backlog.md`）

同一把 key 多能力各贴一次；同一 model id 不能挂两把 key；生图 / 生视频重启才生效、槽位与厂商不匹配后端不校验、同一厂商多账号互相顶掉；非对话组合缺模型 / 音色目录；6 个组合没有探针；账号级探活状态依赖审计窗口；`generate` 探针 `max_tokens=1` 的假阴性（既有条目 200）；停用账号的「回退引用」确认逻辑三处重复（既有条目 202）。逐条见 backlog 2026-12-10 的新增行。
