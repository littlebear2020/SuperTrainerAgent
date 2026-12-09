# model-config 遗留缺陷核实与修复（Trae 评审）changelog

> **状态**：**已执行并合入 main**——27 笔改动 commit 经 PR #113 以 rebase 方式合入 main（基点 `71373401` = 合入前的 origin/main，合入后 tip `ce85cc58`）：Trae 评审 22 条逐条处置 21 笔（另 1 笔是 backlog 登记），AI 评审第 1 轮 4 条 3 笔，第 2 轮 7 条修 2 条 2 笔（另 5 条 low 登记 backlog），第 3 轮 5 条修 1 条 1 笔（2 条 medium 核实不成立、2 条 low 登记 backlog），第 4 轮 8 条全 low 登记 backlog，第 5 轮 4 条全 low 登记 backlog。**下文引用的 commit SHA 都是合入后 main 上的 SHA**（rebase 合入会重写 SHA，PR 分支上的旧 SHA 随分支删除后不可达；34 笔的主题行与顺序不变）。评审 brief：Trae「核实并修复 model-config 的遗留缺陷」；被评审的批次见 `changelog-2026-12-08-model-config.md` 与 `docs/plans/2026-12-08-model-config-plan.md`。**未部署**；付费调用 0 笔；live 用例仍是 `RUN_LIVE=1` opt-in，本批没有触发。
> **TL;DR**：
> - 做了什么：逐条核实 22 条评审意见——18 条成立已修（P2-17 只更正文档、无行为变更）、2 条部分成立已修（P2-16 / P2-19）、2 条按用户口径不修（P1-11 触 ViMax、P2-18 触声音分身）。每条独立 commit，先写会红的用例再改实现；另按 brief §5 更正原 changelog 与计划里「并发保存 → 第二个 409」的说法，10 条范围外发现登记 `docs/findings-backlog.md`。
> - 关键决策：乐观锁改成条件更新（原子认领版本，认领不到即 409）；渠道停用保持「其下绑定不生效」的派生语义，不逐条改 `enabled` 位；PATCH 的非空字段在 schema 层拒绝显式 null；200 body 里的限流码与 HTTP 429 共用一份大小写不敏感的标记集合；TTS 并发上限取「告警」而不压到 3；必然 422 的渠道探活按钮隐藏而非禁用；定价面板读失败时有数据就保留表格与未保存的修改、只停用整表保存（AI 评审第 1 轮改掉了最初的「错误优先」）；seed 持续失败时按 30 秒退避重试、版本戳变了立刻试（AI 评审第 2 轮）；SSE 行缓冲改成攒片段、只在新解码的那一块里找换行（AI 评审第 3 轮）。
> - 影响面：`backend/app/gateway/model_config/` 全域（store / dispatch / adapters / probe / refs / registry_clock / schemas / secrets / tts_bridge / bootstrap / router）+ `deerflow/config/registry_overlay.py` + 前端控制台四个面板、类型与 i18n。**无数据库迁移、无 `config.yaml` 改动（`config_version` 未动）**。行为变更集中在：真并发保存、PATCH 传 null、限流降级、渠道停用语义、流式响应上限、探活按钮与花费提示、定价面板错误态。
> - 验证：每条都有先红后绿的定向证据（见「逐条结论」的「验证」列；第 3 轮那条是纯性能改动，红用例断言的是处理时间随块数线性增长）；AI 评审第 1、2、3 轮修完后四个门禁都重跑过，仍全绿——后端全量 `make test` → `12230 passed, 109 skipped`（第 3 轮第一次跑有 1 条与本批无关的顺序依赖用例失败，第二次全绿，见「验收记录」）、前端 `pnpm check` → 退出码 0（eslint 0 error）、根 `make check` → 退出码 0、`check_docs_convention.py` → `OK 仓库治理约定全过`；pre-commit 六项全 Passed。第 4、5 轮没有代码改动，门禁结果沿用第 3 轮；合入前的 PR 侧 CI（第 5 轮）七项全绿。未部署——生图 / 生视频与真实上游行为不在本批验证范围内。

## 逐条结论

| 条目 | 结论 | commit | 改动（文件:行） | 验证（先红 → 后绿） |
|---|---|---|---|---|
| P0-1 乐观锁不是 CAS | 成立已修 | `6f93686c` | `store.py:381` `_claim_version`（`UPDATE … WHERE id=:id AND version=:expected`），四处写入点 `:472` / `:572` / `:603` / `:800` 改调它 | 红：两事务并发 `gather` 都成功（`assert (2 == 1)`）、过期快照四参全 `DID NOT RAISE Conflict`；绿：store / router / probe 146 passed |
| P0-2 回退包裹层让「未实现流式」的模型失去 langchain 兜底 | 成立已修 | `a25612da` | `registry_overlay.py:245-256` 转发 `_streaming_disabled` / `_should_stream` / `_should_use_protocol_streaming` | 红：`NotImplementedError`（`chat_models.py:2245`）；绿：`test_registry_overlay.py` 29 passed |
| P0-3 SSE / WebSocket 流式响应没有字节上限 | 成立已修（WS 墙钟预算原已有，只补字节上限；计数口径在 AI 评审第 1 轮又修两处，行缓冲复杂度在第 3 轮修） | `ce609274`、`45b77d21`、`54009bf2`、`e11127d8` | `adapters/base.py:31` `MAX_STREAM_BYTES`、`:35` `MAX_STREAM_SECONDS`、`:268-336` 两处流式读；`adapters/ws.py:20` 单帧上限、`:30-38` 累计上限；`asr_volcengine.py` / `tts_deepseek.py` 改走带上限的 `frames`。第 1 轮：`ws.py:36` 文本帧改按 UTF-8 字节累计；`base.py` `_read_sse` 改 `aiter_bytes()` 逐块累计原始字节并自行切行。第 3 轮：`base.py:349-366` 行缓冲改成攒片段、只在新解码的那一段里找换行、遇到换行才 join | 红：SSE `DID NOT RAISE`、WS 缺常量与上限；第 1 轮红：4 个中文字符的文本帧在上限 10 字节时不中止、无换行的流读完 1000 块（1 MB）才在 EOF 报错；第 3 轮红：8000 块 × 8 KB 的单行花 8.8 秒（`assert 8.83 < 4.0`）。绿：三个 adapter 测试文件 343 passed；第 1 轮绿：ws + 360 + volcengine + deepseek 410 passed；第 3 轮绿：单行 0.65 秒、四个 adapter 文件 411 passed |
| P0-4 分发层只兜两种异常 | 成立已修 | `9086503e` | `dispatch.py:86-89` 兜 `Exception` 并翻成可降级失败（不吞 `BaseException`）；`asr_360.py` 改抛 `AdapterError` | 红：原始 `ValueError` 穿出 `dispatch.run`（不记账、不降级）、`_int` 三参；绿：dispatch + 360 127 passed。`BaseException` 穿出的两条守卫用例修前修后都绿 |
| P0-5 「保存后探活」链在面板卸载时被静默掐断 | 成立已修 | `cf0ab9c1` | `console-capabilities-panel.tsx:350-431` 整条链改 `await mutateAsync` | 红：新 DOM 用例（切页签卸载面板后放行探活）`patchCapabilityBinding` 0 次调用、零 toast；绿：DOM 套件 61 passed、`tsc` exit 0 |
| P1-6 引用守卫漏 `subagents.custom_agents.*.model` | 成立已修 | `229d4df6` | `refs.py:123-128` | 红：`assert [] == ['subagents.custom_agents.analysis.model']`；绿：refs 21 passed + materialize / store / router / probe 172 passed |
| P1-7 停用渠道不真的停用其下绑定 | 成立已修（保持派生语义） | `3559e1e9` | `store.py:753` / `:807` / `:810` 三处 `channel_disabled` 守卫、`:859` 起回退引用者查询加「启用且渠道启用」；`console-channels-panel.tsx:342` 注释 | 红：slot_taken ×2、默认未拒、fallback_in_use；绿：store + materialize 79 passed、相邻 182 passed |
| P1-8 PATCH 显式 null → 500 或静默改值 | 成立已修 | `6097b862` | `admin_model_config.py:73-79` `_PatchBody` 基类校验、`:99` 渠道、`:149` 绑定 | 红：`sort_order=null` → 500（`TypeError: int() argument … not 'NoneType'`）；`enabled` / `visible_to_users=null` → 200 且被改成 false；绿：router 77 passed + schemas 106 passed |
| P1-9 200-body 限流码一律不可降级且各 adapter 口径不一致 | 成立已修 | `8ec081af` | `adapters/base.py:157-163` `TRANSIENT_ERROR_MARKERS` 一份（code 与 type 都看、忽略大小写）；四个 DeepSeek adapter 与 `asr_volcengine.py` 改用共享口径 | 红：adapter 24 例 `assert False is True`、共享集合 15 例 `AttributeError`、dispatch 3 例（`AdapterError: 搜索接口返回错误 rate_limit_exceeded` 穿出）；绿：三套 342 passed + 360 / tools / probing / probe_and_seed 546 passed。**改了既有断言**：火山 `quota_exceeded` 由 `retryable=False` 翻成 True |
| P1-10 `not_seeded` 被当成数据性失败 | 成立已修（重试退避在 AI 评审第 2 轮补上） | `d2b5c790`、`76ab8729` | `registry_clock.py:39-42` 瞬时码集合、`:184-187` 补种、`:267` 重试条件；`bootstrap.py:42` 日志。第 2 轮：`registry_clock.py:44-46` `_TRANSIENT_RETRY_SECONDS`、`:62-64` 状态字段、`:279-283` 退避与「版本戳变了立刻试」 | 红：seed 持续失败 3 秒不恢复（`registry_error_code == "not_seeded"`）；第 2 轮红：0.15 秒内补种 3 次（`assert 3 <= 2`）。绿：clock + materialize + store + probe_and_seed 119 passed；第 2 轮绿：clock + materialize + probe_and_seed + store 124 passed。代价：seed 持续失败时原先每 3 秒一次写事务 + 一条 exception 日志，现在是每 30 秒一次 |
| P1-11 ViMax 成本预估把未知 TTS 价目吞成 ¥0 | **不修** | — | 触 ViMax，用户口径：跳过 / 只记 backlog | 登记 `docs/findings-backlog.md` |
| P1-12 360 智搜候选列表全为非 dict 时绕过结构守卫 | 成立已修 | `f917bb28` | `search_360.py:103-105` | 红：两条新用例 `DID NOT RAISE`（`{"errno":0,"data":["boom"]}`、`{"data":{"result":["boom",1]}}` 被当成空结果成功返回）；绿：360 + dispatch + tools 158 passed |
| P1-13 前端三处状态门控 | 成立已修 | `d4922b97` | `console-capabilities-panel.tsx:192` `busy`；`console-channels-panel.tsx:182` `formSession`、`:224` `busy`、`:276` / `:285` / `:395` 会话号自增 | 红：5 条新 DOM 用例（重排在探活在途时仍提交、两面板 refetch 在途时行内按钮仍可点、迟到回调关掉新表单）；绿：DOM 套件 66 passed、`tsc` exit 0 |
| P2-14 密钥字段名守卫可绕过 | 成立已修 | `467b3a69` | `secrets.py:29-35` 段集合与末段集合、`:78-84`；前端镜像 `schema-form.ts:44-59` / `:101` | 红：后端 17 例、前端 1 例（`authorization` / `auth` / `bearer` / `accessToken` / `clientSecret` 都判不出是密钥）；绿：后端 276 passed、前端 90 passed、`check_i18n_keys.mjs` → `948 个叶子全活` |
| P2-15 `reorder` 不 `_touch` / `record_probe` 抬 `registry_version` | 成立已修 | `64a742b6` | `store.py:334-343` `_write(bump_version=…)`、`:884-904` 重排逐行 `_touch`、`:940` 起探活落库不抬戳 | 红：重排后旧 version 的 PATCH 未 409、探活触发名册重建；绿：291 passed。**改了既有断言**：`registry_version == version_before + 2` → `== version_before` |
| P2-16 并发上限与注释矛盾 | 部分成立已修 | `fcf8d933` | `schemas.py:232` `MAX_TTS_CONCURRENCY`、`:243` / `:288` 说明；`tts_bridge.py:36` / `:93-97` 钳位与告警 | 红：`test_concurrency_raised_above_the_default_tier_warns_but_is_not_capped`（档位断言全过，`len(messages) == 1` 失败）；绿：voices 30 passed、相邻 335 passed |
| P2-17 `skill_env_exports` 只有 schema 校验、无运行时消费者 | 成立已修（文档更正） | `bc9989c1` | 原 changelog 与计划各加一段 2026-12-09 更正 | 纯文档、无行为变更（brief §5 豁免红用例）；`check_docs_convention.py` → `OK 仓库治理约定全过` |
| P2-18 试听缓存键碰撞 | **不修** | — | 触 voice_twin，用户口径同上 | 登记 `docs/findings-backlog.md` |
| P2-19 迁移测试与约束兜底 | 部分成立已修 | `aa32c61f` | `test_model_channel_migration.py:170` 比上索引与外键；`test_model_config_store.py:339` `integrity_conflict` | 两条新用例改前即绿（纯补覆盖），变异验证会红：摘掉映射 → `sqlite3.IntegrityError: UNIQUE constraint failed: capability_bindings.channel_id, capability_bindings.capability, capability_bindings.upstream_model`；迁移库 `DROP INDEX uq_capability_bindings_capability_priority` → 索引判不同。绿：migration + store + router 142 passed。`deerflow_pg_schema` 死配置记 backlog |
| P2-20a 工具类协议族的渠道「探活」按钮恒 422 | 成立已修 | `6d226d58` | `probe.py:194` `channel_probe_families()`；`admin_model_config.py:242-244` forms 导出；`console-channels-panel.tsx:988` 条件渲染；`types.ts:147` | 红：`AttributeError: module 'app.gateway.model_config.probe' has no attribute 'channel_probe_families'`、`KeyError: 'channel_probe_families'`、DOM `expected <button data-testid="mc-channel-probe-c2"> to be null`；绿：后端 161 passed、前端 91 passed |
| P2-20b 探活花费提示无币种 / 无格式化 | 成立已修 | `b1a660ab` | `probe.py:54-62` / `:148` / `:179`；`adapters/probing.py:160` `_cost`、`:196`；`admin_model_config.py:229`；`console-capabilities-panel.tsx:13` / `:63-69`；`types.ts:203`；三处 i18n | 红：后端 10 例 `KeyError: 'estimated_cost_currency'`；前端 `expected '探活通过 估算花费 0.012' to contain '¥0.0120'`、`'… 1.5' to contain '$1.50'`；绿：后端 163 passed、前端 92 passed |
| P2-20c 定价面板读失败仍渲染旧价目表 | 成立已修（取舍在 AI 评审第 1 轮调整） | `f6c498fb`、`a8a77b6f`、`dfce9cab` | `console-pricing-panel.tsx:495` / `:688` 去掉附加条件（初版：读失败即落错误面板）；第 1 轮改成「有数据时保留表格与未保存的修改 + 行内提示 + 停用整表保存，首次读失败才落错误面板」，模型区与媒体区同一口径，i18n 增 `pricingRefetchError`；第 2 轮把行内提示提到空态分支之前（空列表也是「有数据」），三处共用一个渲染函数 | 红：两条新 DOM 用例（真实 react-query + `refetchQueries()` 触发重读失败）`expected null not to be null`；第 1 轮红 2 条（`2 failed \| 26 passed`）、改后 `28 passed (28)`；第 2 轮红 1 条（`expected null not to be null`）、改后 `29 passed (29)`、相邻 console 套件 167 passed |

## 不修与部分成立的依据

- **P1-11（ViMax）**：`estimate_vimax_cost` 在 `prices.get("tts")` 缺失或 `unit` 为空时把 `breakdown["tts"]` 记 0.0，既不进 `unpriced` 也不标 `partial`，区间里这一项就是 ¥0。按用户口径 ViMax 不在范围内，只登记。
- **P2-18（声音分身）**：试听缓存键 `{voice_id}_{md5(text)[:8]}` 只有 32 位摘要，也不含音色状态；按用户口径 voice_twin 不在范围内，只登记。
- **P2-16**：核实结论是「上限本身没 bug、矛盾在注释」——`schemas.py` 的 `ge=1, le=10` 与 `tts_bridge` 的钳位是同一个数，注释却一边写「可以往下调」、一边写明付费云 TTS 落 5 即系统性 429。取了评审建议的第二项「告警」（生效档位 > 3 时 `logger.warning` + 表单提示写清后果），**没取 `le=3`**：DeepSeek 官方每账号 50 并发，拦掉会挡掉合法档位，且已存 4–10 的绑定会因 PATCH 重新校验参数而改不动（线上库里有没有这样的行，本地无法核实）。
- **P2-19**：`_table_info` 只比列，而约束用例跑在 `create_all` 库上，迁移漏索引 / 外键无人发现；探针实测当前两边索引 / 外键同形（`capability_bindings`：4 索引 2 外键），所以是防回归而非现症——两条新用例改前即绿，用变异验证证明它们会红。`integrity_conflict` 全仓只有一处引用、零用例，补一条。`deerflow_pg_schema` 是死配置（`bootstrap.py` 写进 alembic config，`migrations/env.py` 只读 `sqlalchemy.url`，无调用方传非空值），按 brief 记 backlog。

## AI 评审处置（PR #113）

第 1 轮 4 条（medium ×2、low ×2），逐条核实后全部成立并修，每条独立 commit、先红后绿：

| 严重度 | 位置 | 问题 | 处置 | commit |
|---|---|---|---|---|
| medium | `console-pricing-panel.tsx` 模型区 | 编辑中后台重读失败（react-query 保留旧 data、只置 error）时错误面板替换表单，丢未保存的修改 | 已修 | `a8a77b6f` |
| medium | `console-pricing-panel.tsx` 媒体区 | 同上 | 已修（同笔） | `a8a77b6f` |
| low | `adapters/ws.py:36` | 文本帧按字符累计，中文这类多字节内容被低估 3~4 倍 | 已修：按 UTF-8 字节累计 | `45b77d21` |
| low | `adapters/base.py` `_read_sse` | `aiter_lines()` 要收齐一整行才交出，没有换行的流在行缓冲里无限增长、绕过累计上限 | 已修：`aiter_bytes()` 逐块累计原始字节并自行切行 | `54009bf2` |

两条 medium 合并成一笔 commit：同一处缺陷在两个区块的同一修法，拆开会让中间态只修一半。

第 2 轮 7 条（medium ×1、low ×6）：medium 与 1 条 low 成立并修，另 5 条 low 按 AGENTS.md「low 默认不修、批量记 backlog」登记。

| 严重度 | 位置 | 问题 | 处置 | commit |
|---|---|---|---|---|
| medium | `registry_clock.py:42` | `not_seeded` 归为瞬态后，seed 每次都失败（确定性故障）时每 3 秒跑一遍「物化 + 整个 seed 写事务 + 再物化」，没有退避 | 已修：版本戳没变时按 30 秒退避，版本戳变了立刻试；启动失败后首轮仍立刻重试一次 | `76ab8729` |
| low | `console-pricing-panel.tsx` 媒体区 | 重读失败的行内提示挂在「有行」分支之后，缓存里是空列表时会被空态吞掉 | 已修：提示提到空态分支之前 | `dfce9cab` |
| low | `schema-form.ts:52-53` / `secrets.py:29` | `authorization` 段命中会误伤 `authorization_url` / `authorization_endpoint` | 不修（仓库现有渠道配置里没有这类字段）→ backlog | — |
| low | `adapters/base.py` `_read_sse` | 没有换行的超长流里 `pending += …` + 全文扫行尾是 O(n²) | 不修（被 100 MB 上限兜住，只有坏上游会触发；纯性能改动写不出会红的用例）→ backlog | — |
| low | `console-capabilities-panel.tsx:192-198` | `busy` 含 `bindingsQuery.isFetching`，窗口聚焦触发的后台重取会让行内按钮周期性禁用 | 不修（闪断，代价是 P1-13 要防的「按旧数据发写请求」）→ backlog | — |
| low | `dispatch.py:86-97` | 兜底分支把原始异常一律标成 `retryable=True` | 不修（已知路径已由 P0-4 / P1-9 归一成 `AdapterError`；评审建议的按状态推导依赖 adapter 漏出带状态的原始异常）→ backlog | — |
| low | `store.py:381-396` | `_claim_version` 成功后内存里的 `row.version` 靠调用方紧跟 `_touch(row)` 才跟上 | 不修：评审建议的 `row.version = version + 1` 会与 `_touch` 的 +1 叠加，版本多跳一格、照抄直接 409 → backlog | — |

第 3 轮 5 条（medium ×3、low ×2）：1 条 medium 成立并修，2 条 medium 核实不成立，2 条 low 登记 backlog。第 3 轮已是 AGENTS.md 的轮次上限，medium 取「成本低就顺手修」。

| 严重度 | 位置 | 问题 | 处置 | commit |
|---|---|---|---|---|
| medium | `adapters/base.py:357` | 没有换行的超长流里每来一块就把整段行缓冲复制并重扫一遍（O(n²)），同步 CPU 卡住事件循环（第 2 轮同一问题报 low，当时记 backlog） | 已修：攒片段、只在新解码的那一段里找换行、遇到换行才 join 一次 | `e11127d8` |
| medium | `adapters/base.py:368` | 内层 `except (httpx.TimeoutException, TimeoutError)` 会捕获外层 `asyncio.timeout` 的 `TimeoutError`，整体预算超时被报成单次读超时、外层分支成死代码 | 不成立（依据见下） | — |
| medium | `console-capabilities-panel.tsx:400` | 探活链 `await` 之后才读 `draft.systemDefault`，链在途时表单被另开一张草稿替换，会按另一张草稿的默认位提交 | 不成立（依据见下） | — |
| low | `tts_bridge.py:96-104` | 并发档位高于默认档位时，每次合成调用都打一条 WARNING（一段视频几十个小节就刷几十条） | 不修（评审建议的 `%s` 参数化已是现状）→ backlog | — |
| low | `console-pricing-panel.tsx:104-108`、`:538-551` | 名册错误横幅与 `refetchErrorBanner` 的 JSX 重复，只有文案、testid 不同 | 不修 → backlog | — |

两条 medium 的证伪依据：

- **`base.py:368`**：`asyncio.timeout` 只在它自己的 `__aexit__` 里把 `CancelledError` 转成 `TimeoutError`，而那个 `async with` 在 `_stream_sse`（`:312`）/ `_stream_bytes`（`:272`）里、位于 `_read_sse` / `_read_bytes` 的 try **之外**——预算到点时在 `_read_sse` 里飞的是 `CancelledError`，内层 `except (httpx.TimeoutException, TimeoutError)` 接不到。即使此刻正卡在网络读里也一样：httpcore 的 anyio 后端把读包在 `anyio.fail_after(timeout)` 里，anyio 的 `CancelScope.__exit__` 只吞自己发起的取消（`_cancel_called` 且 `is_anyio_cancellation`），`fail_after` 也只在 `cancelled_caught and now >= deadline` 时才抛 `TimeoutError`，外来取消原样穿过。外层预算分支不是死代码，有现成用例在跑：`test_model_config_adapters_360.py:648`（SSE）与 `test_model_config_adapters_deepseek.py:825`（`_stream_bytes`）都断言消息里的「分钟」与 `(retryable, status_code) == (True, 504)`。另外本栈的传输层超时到不了内层的 `TimeoutError`（httpcore 把 anyio 的内建 `TimeoutError` 映射成 `ConnectTimeout` / `ReadTimeout` / `WriteTimeout`，httpx 再包成 `httpx.TimeoutException` 子类），所以评审建议的「内层只捕获 `httpx.TimeoutException`」在这里没有行为差异，也就没有改。
- **`console-capabilities-panel.tsx:400`**：`draft` 是 `useState` 的值（`:169`），更新一律不可变——`setDraft((prev) => ({ ...prev, ...patch }))`（`:200-201`）或整对象替换（`:229` / `:239`）。`handleSubmit` 闭包捕获的是点击那一刻那次渲染的 `draft` 绑定，两次 `await` 之后读到的仍是同一个对象；另开表单产生的是新一次渲染里的新绑定，够不到在途这条链。所以 `:398` 的 `draft.systemDefault` 与 `:290-303` 的 `editable` 一样是提交时的快照，不存在「按另一张草稿的默认位提交」的路径。

第 4 轮 8 条（全部 low：maintainability ×7、bug ×1），按 AGENTS.md「第 3 轮起仅 `high` 必修；`low` 默认不修、批量记 backlog」全部登记，不改代码。4 条是第 2、3 轮已登记项的复述（在 backlog 条目里标注了再次提出），4 条是新的：

| 严重度 | 位置 | 问题 | 处置 |
|---|---|---|---|
| low | `tts_bridge.py:96-97` | 并发档位告警每次调用都打（第 3 轮已登记） | 不修 → backlog |
| low | `admin_model_config.py:123-128` | `CredentialPatch` 没继承 `_PatchBody`，显式 null 不 422 而是被当成「没传」 | 不修 → backlog |
| low | `dispatch.py:86-87` | 兜底把 `call` 自身的编程错误也翻成可降级（第 2 轮已登记；异常链已由 `exc_info=True` 留在日志里） | 不修 → backlog |
| low | `store.py:392-394` | `_claim_version` 与 `_touch` 的隐式耦合（第 2 轮已登记；建议的 `row.version = version + 1` 会多跳一格版本） | 不修 → backlog |
| low | `console-pricing-panel.tsx:109-111` | 名册错误横幅与 `refetchErrorBanner` 重复（第 3 轮已登记） | 不修 → backlog |
| low | `console-channels-panel.tsx:425-437` | 凭据 `onSuccess` 在会话号不匹配时跳过清空密钥草稿（评审给的改法与现状行为等价） | 不修 → backlog |
| low | `console-channels-panel.tsx:988-990` | 表单元数据未返回时探活按钮先消失（评审说的「读取失败时渠道照常渲染」不成立：失败时整面板走 `mc-forms-error`） | 不修 → backlog（按核实后的口径登记） |
| low | `console-pricing-panel.tsx:104-108` | `refetchErrorBanner` 定义在两组 `useState` 之间 | 不修 → backlog |

第 4 轮时 PR 侧 CI 全绿：quick-checks / perf-budgets / lint-frontend / frontend-unit-tests / backend-unit-tests（4m15s）/ e2e-tests（11m18s）/ review（9m58s）。

第 5 轮 4 条（全部 low：maintainability ×3、bug ×1），已过 3 轮上限，同样全部登记、不改代码。逐条处置见 PR 评论 `#issuecomment-7554179591`；两条复现项在 backlog 条目上标注再次提出，两条新增：

| 严重度 | 位置 | 问题 | 处置 |
|---|---|---|---|
| low | `console-channels-panel.tsx:988-990` | `formsQuery` 失败 / 未加载时探活按钮消失（第 4 轮已登记） | 不修 → backlog（标注再次提出；这轮给的 `(formsQuery.isError || …)` 是空操作——`isError` 时组件在 `:486-504` 提前 return，按钮的渲染条件走不到，未加载窗口里 `isError` 又是 false） |
| low | `console-pricing-panel.tsx:104-108` | 名册错误横幅与 `refetchErrorBanner` 重复（第 3、4 轮已登记） | 不修 → backlog（标注再次提出） |
| low | `console-pricing-panel.tsx:115-122` | 重读失败后的重试按钮在重试在途时仍可点（`error` 保留到下一次成功），连点会触发多次 refetch | 不修 → backlog（新增） |
| low | `console-capabilities-panel.tsx:66-69` | `probePassedMessage` 的 `cost` 形参只是把 `formatCost(...)` 的结果再套进模板，间接层没有意义 | 不修 → backlog（新增） |

第 5 轮无 `high`、无 `medium`，PR 侧 CI 全绿：quick-checks（52s）/ perf-budgets（1m3s）/ lint-frontend（1m36s）/ frontend-unit-tests（2m47s）/ backend-unit-tests（4m39s）/ e2e-tests（12m13s）/ review（3m16s）→ 按 AGENTS.md `gh pr merge --rebase` 合入。

## 文档更正（brief §5）

- 原 changelog「与计划的偏差」与计划验证清单里的「两个管理员并发保存 → 第二个 409」各加一段 2026-12-09 更正（`08d15090`）：本批用例是先后发两次带同一份旧 `version` 的 PATCH，只对顺序保存成立；真并发当时两边都 200，已由 P0-1 修成条件更新。
- `skill_env_exports`：计划与原 changelog 各加一段「只有 schema 校验、运行时无消费方」（`bc9989c1`）。
- P1-7 的语义落点：前端渠道面板注释（`console-channels-panel.tsx:342`）与实现一致；`backend/AGENTS.md` 没有相关表述，无需改。

## 需要知情的取舍

- **P0-3**：墙钟预算同时加到 `_stream_bytes`（评审只点名 SSE 与 WS）。同一个缺陷类只修一半会留下不一致；代价是极端合法的 >30 分钟整段流会被掐（原先无上限），而上游单会话上限就是 30 分钟音频。
- **P1-7**：修法二选一里选「保持派生语义」而非「逐条置 `enabled=False`」。现有用例明确断言「停用渠道不动绑定的 enabled 位」，物化层三处 skip、create / update 的守卫、前端「渠道已停用」徽标都是同一套语义；代价是停用渠道下的绑定行仍是 `enabled=True`，以后新增的「按 enabled 判生效」的逻辑都得记得带上渠道（本次三处已收口）。
- **P2-16**：见上——真把档位调过上游限流的管理员只会拿到一条日志 + 表单提示，不会被 422 拦住。
- **P2-20a**：隐藏而非禁用，且 `channel_probe_families` 设为必填字段。滚动发布期间（新前端 + 旧后端）所有渠道的探活按钮都不渲染，直到后端升级；本地无法验证线上是否已有这类窗口。
- **P2-20b**：按 brief 用 `formatCost` 而非 `formatUsageCost`（后者对 <0.0001 显示 `<¥0.0001`）。代价是单价极低时显示 `¥0.0000`（现有价目 0.12 元 / 千字符 → ¥0.0001，不会触发）；旧后端没给币种时只格式化数字、不加符号。
- **P2-20c**：初版（`f6c498fb`）是错误优先——读失败即用错误面板替换表格。AI 评审第 1 轮指出它在编辑中会丢未保存的修改，改成现在的口径（`a8a77b6f`）：有数据时保留表格与表单、显示行内提示、整表保存停用，重试成功后恢复；只有首次读失败才落错误面板。代价是后台重读失败期间仍显示旧价目——所以整表保存被停用，不让它把可能过期的数据写回去；媒体区的行级 PATCH / DELETE 仍按行提交，没有一并停用。
- **P2-19**：纯补覆盖那笔 commit 用 `test(model-config):` 而非 brief 字面的 `fix(model-config):`——它不改任何实现，按 AGENTS.md 的 type 语义是 test。
- **P1-10 退避**（第 2 轮）：版本戳没变时瞬态失败按 30 秒退避。代价是恢复最多晚 30 秒被发现（库从不可用恢复、seed 不再冲突而版本戳没动）；有人写库抬了版本戳则立刻试。启动失败后首轮仍立刻重试一次，不让「启动时库抖了一下」等 30 秒。
- **第 3 轮 SSE 行缓冲**：纯性能改动、行为不变，所以红用例只能断言复杂度——`test_one_very_long_line_is_buffered_in_linear_time` 用 8000 块 × 8 KB 的单行量墙钟：旧实现 8.5~8.8 秒、新实现 0.65 秒，阈值取 4 秒（两侧各留 2 倍以上余量）。代价是它是墙钟断言，机器极慢或并行负载很重时理论上可能误报；绿态只占 0.65 秒、不做真实等待，没有标 `slow`。

## 范围外发现

24 条已登记 `docs/findings-backlog.md`（`005aea64` 10 条 + AI 评审第 2 轮 5 条 low + 第 3 轮 2 条 low + 第 4 轮 4 条新 low + 第 5 轮 2 条新 low + 本地全量跑测暴露的 1 条测试隔离问题；第 2 轮那条 `_read_sse` O(n²) 已在第 3 轮修掉，条目标了 `[x]`），按 brief 不顺手改：ViMax 成本预估、声音分身试听缓存、`deerflow_pg_schema` 死配置、`skill_env_exports` 的界面文案与沙箱注释、探活审计行缺币种列、其余面板卸载后丢 toast 的写操作、回退目标未校验渠道启用、TTS WebSocket `finish` 限流码、密钥名守卫对 `OAuth` 这类以 auth 结尾的误伤、泛化的 `integrity_conflict`；第 2 轮：`authorization_url` 误伤、`_read_sse` 的 O(n²) 拼接（已修）、行内按钮周期性禁用、分发层兜底一律可降级、`_claim_version` 与 `_touch` 的隐式耦合；第 3 轮：并发档位告警每次合成都打、名册错误横幅 JSX 重复；第 4 轮：`CredentialPatch` 的显式 null、凭据 `onSuccess` 清空草稿、表单元数据未返回时探活按钮消失、helper 夹在 hook 调用之间；第 5 轮：重读失败横幅的重试按钮在途不禁用、`probePassedMessage` 的 `cost` 间接层；测试隔离：`test_empty_environment_does_not_warn` 依赖同进程里先跑过哪些测试（`app/gateway/app.py:58` import 时 `logging.basicConfig(level=INFO)`）。

## 验收记录

- `pre-commit run --files <分支全部改动文件（50 个已提交 + 3 个文档）>` → 六项全 Passed（`ruff lint` / `ruff format` / `eslint (frontend)` / `prettier (frontend)` / `gitleaks (secret scan)` / `docs convention check`）；第 1 轮的 3 笔、第 2 轮的 2 笔、第 3 轮的 1 笔 commit 各自触发同样的钩子并全 Passed
- `cd backend && UV_FROZEN=1 UV_OFFLINE=1 make test` → `12229 passed, 109 skipped, 634 warnings in 92.42s (0:01:32)`，退出码 0（第 2 轮修复后重跑；比首轮多 6 条新用例）
- `cd frontend && pnpm check` → 退出码 0；eslint `✖ 120 problems (0 errors, 120 warnings)`（存量告警）、`tsc --noEmit` 无输出、prettier `All matched files use Prettier code style!`
- 根 `make check`（`UV_FROZEN=1 UV_OFFLINE=1`）→ 退出码 0；`knip` 只给 1 条配置提示（`.css knip.json Compiled extension excluded by project`）、`i18n key 存活检测通过：949 个叶子全活。`、`OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`
- 第 1 轮定向回归：`pytest tests/test_model_config_adapters_{ws,360,volcengine,deepseek}.py` → `410 passed, 1 warning in 13.84s`；`pnpm vitest run tests/unit/components/workspace/console/console-pricing-panel.dom.test.tsx` → `Tests 28 passed (28)`
- 第 2 轮定向回归：`pytest tests/test_model_config_{registry_clock,materialize,probe_and_seed,store}.py` → `124 passed, 1 warning in 7.67s`；`pnpm vitest run tests/unit/components/workspace/console` → `Test Files 11 passed (11)` / `Tests 167 passed (167)`
- 第 3 轮定向回归：`pytest tests/test_model_config_adapters_{360,ws,deepseek,volcengine}.py` → `411 passed, 1 warning in 12.17s`；红 = 把 `base.py` 的实现 stash 掉重跑 `pytest tests/test_model_config_adapters_360.py -k linear_time` → `AssertionError: 8000 块 × 8192 字节的一整行花了 8.82 秒`（`assert 8.83 < 4.0`），退出码 1；绿 = 同一条命令 `1 passed`（0.68 秒）
- `cd backend && UV_FROZEN=1 UV_OFFLINE=1 make test`（第 3 轮）→ 第一次 `1 failed, 12229 passed, 109 skipped, 633 warnings in 92.72s`（失败的是与本批无关的 `test_aio_sandbox_local_backend.py::test_empty_environment_does_not_warn`，顺序依赖，见「范围外发现」），第二次 `12230 passed, 109 skipped, 634 warnings in 148.71s (0:02:28)`，退出码 0
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过（…）`
- 第 3 轮门禁重跑：`cd frontend && pnpm check` → 退出码 0（eslint `✖ 120 problems (0 errors, 120 warnings)`、`tsc --noEmit` 无输出、prettier `All matched files use Prettier code style!`）；根 `make check`（`UV_FROZEN=1 UV_OFFLINE=1`）→ 退出码 0（`knip` 1 条配置提示、`i18n key 存活检测通过：949 个叶子全活。`、`OK 仓库治理约定全过（…）`）；`python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过（…）`
- 每条的红 / 绿定向输出见「逐条结论」表的「验证」列（红 = 修前同一条命令的输出）。
- 工作树用的是独立 venv（`uv sync --frozen --offline`），所以后端命令带 `UV_FROZEN=1 UV_OFFLINE=1` 走离线缓存；被测代码与命令语义不变。
