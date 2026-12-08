# 管理员端「八能力多渠道模型配置」（model-config）changelog

> **状态**：执行中（批次 1a 已实现、待 PR 评审；1b / 2 / 3 / 4 未开始。执行计划 `docs/plans/pending/2026-12-08-model-config-plan.md`；未部署、未调用付费 API、未跑 live）。
> **TL;DR**：
> - 做了什么：模型渠道 / 渠道凭据 / 能力绑定三张表（外加审计、baseline、版本戳表）与幂等迁移；store / secrets / 引用点枚举 / 探针 / 首启 seed；管理员 API 19 个端点；控制台「模型渠道」「能力配置」两个管理员页签。
> - 关键决策：不提供硬删（DELETE = 停用）；首条启用的对话模型绑定自动成为系统默认；探针不写成本账本、10 秒冷却挂进程；参数表单由后端导出的 JSON Schema 驱动。
> - 影响面：**零运行时影响**——名册仍读 `config.yaml`，库里的绑定要到批次 1b（物化层）才作用于运行时；面板顶部据 `registry_source` 明示这一点。
> - 验证：后端 205 条 + 前端 53 条定向用例；全量门禁见「验收记录」；本批付费调用 0 笔。

## 批次 1a：底座

### 做法

**持久化**（`packages/harness/deerflow/persistence/model_channel/`、迁移 `s2b3c4d5e6f7`）

- 六张表：`model_channels`、`model_channel_credentials`、`capability_bindings`、`model_config_audit`、`model_registry_baseline`、`model_registry_meta`。
- 约束落成数据库索引而不只是应用层校验：凭据「同渠道至多一条启用中」（部分唯一索引 `WHERE active`）、绑定「同能力优先级唯一」、系统默认「同能力至多一条」（部分唯一索引 `WHERE is_system_default`）。
- 迁移幂等（先查 `get_table_names()` 再建），`downgrade` 按子表 → 父表的顺序删。

**store**（`app/gateway/model_config/store.py`）

- 每次写入在同一事务里给 `model_registry_meta.registry_version` 原子 +1——批次 1b 的轮询任务只看这一行。PATCH / DELETE 带读取时的 `version`，不符 409 `version_conflict`。
- 停用守卫：被 `mode_defaults` 或任一引用字段引用的对话模型拒绝停用，并把引用点列在响应里；系统默认不能被直接停用或摘掉（要换默认就把另一条设为默认）。
- 对话模型的注册名与 provider model id 全库唯一（含停用的绑定）：别名碰撞会让整组退出计费映射。
- 生图 / 生视频绑定按 provider 槽位互斥（启用的绑定里一个槽位只挂一个账号）。
- `/reorder` 单事务两阶段（先整体平移到负数区再写目标值），绕开优先级唯一约束。
- 审计（`audit.py`）：字段级前后值；密钥样的字段名只记「掩码 + 末四位」，嵌套里的密钥键整段丢弃，已知密钥值在字符串里的出现替换成掩码。

**密钥**（`secrets.py`）

- `env` 来源只存变量名；`encrypted` 来源用 AES-GCM（复用 `CREDENTIAL_ENCRYPTION_KEY`）。
- 主密钥未配置时拒绝新建 `encrypted` 凭据（422 `master_key_missing`），`env` 引用不受影响。
- 读视图根本没有 `secret_enc` 这个键；参数 / 渠道配置里出现密钥样的字段名直接拒绝写入。

**管理员 API**（`app/gateway/routers/admin_model_config.py`）

| 资源 | 端点 |
|---|---|
| 模型渠道 | `GET/POST /api/admin/model-channels`、`GET/PATCH/DELETE /{id}`、`POST /{id}/credentials`、`PATCH/DELETE /{id}/credentials/{cred_id}`、`POST /{id}/probe` |
| 能力绑定 | `GET/POST /api/admin/capability-bindings`、`POST /reorder`、`GET/PATCH/DELETE /{id}`、`POST /{id}/probe?tier=` |
| 元信息 | `GET /api/admin/model-config/forms`、`/registry`、`/audit` |

- 管理员闸门是 router 级依赖 `Depends(require_admin)`；route class 建在 `RedactedValidationRoute` 之上：422 只回 `type` / `loc` / `msg`，并把 store 的业务拒绝转成 `{code, message, details}`。
- 请求体 `extra="forbid"`：未知字段 422，不会被静默忽略。PATCH 用 `exclude_unset` 区分「没传」与「显式传 null」。

**探针**（`probe.py`）

- 两档：`connect` 打一个不出钱的只读端点（对话 = `GET {base_url}/models`）；`generate` 发一次最小计费请求（对话 = 一条最短消息 + `max_tokens=1`），并按 `model_pricing` 估一笔花费。
- 结论落绑定的 `probe_status` 与审计表；**不写** `external_api_calls`。
- 限频：10 秒 / 渠道的冷却在进程内 dict；单渠道每日上限 50 次按审计表当日 `action='probe'` 行数计（跨重启持久）。

**首启 seed**（`bootstrap.py`，`app.py` lifespan 调用）

- 首次启动把 `config.yaml` 的名册 seed 进库并打标记，之后以库为准；重复调用是空操作。
- 凭据只建 `env` 引用（变量名取自 yaml 的 `$ENV_NAME`）；直接写明文 key 的模型不复制密钥，记一条 warning，需在管理台补凭据。
- seed 前把每条 yaml 模型的原始条目快照进 baseline 表（密钥字段保持 `$ENV_NAME` 形态，明文换成占位符）。
- yaml 第一条写成 `is_system_default=true`，绑定顺序 = yaml 顺序，保证迁移零行为变化。
- `tools:` 段里的 DDG / Jina / InfoQuest 登记成「既有实现」的渠道。
- seed 失败不阻断启动（标记与数据在同一事务里，失败即回滚、下次启动重试）。

**前端**（`core/console/model-config/`、`components/workspace/console/console-{channels,capabilities}-panel.tsx`）

- 两个页签紧邻「定价」，仅管理员可见；页签清单在 `ConsolePage` 里自己判角色，不依赖外层调用方。
- 渠道面板：渠道 CRUD、凭据新增 / 启用 / 删除、渠道探活；加密凭据表单在主密钥未配置时禁用并说明原因。
- 能力面板：八种能力分页签；绑定表支持上下移（全量 `/reorder`）、两档探活、启停、设为系统默认、回退目标、用户可见性；底部是审计流水。
- 参数表单由后端导出的 JSON Schema 驱动：`anyOf(str|null)` → 文本框、`enum` → 下拉、`list[Literal]` → 多选、`boolean` → 开关、对象 → JSON 编辑框；未声明的键走「高级参数 JSON」区。
- 顶部提醒按 `registry_source` 三态渲染（本批恒为 `yaml`：运行时名册来自 `config.yaml`，这里的改动暂不作用于运行时），并列出未定价绑定与首次导入的 warning。

### 计划未覆盖的实现决定

1. **绑定表增 `name` 列**：对话模型上它是名册注册名（会被 `mode_defaults` 等引用），其余能力上是显示名；`upstream_model` 存 provider model id。（已在计划的「执行前差集核对」里记录。）
2. **首条启用的对话模型绑定自动成为系统默认**，新建与「经 PATCH 启用」两处都补。理由：只要名册里还有启用的对话模型，就必须恰好有一条系统默认（`models[0]` 的显式来源），否则物化时又会回落到隐式的「排最前的那条」。
3. **探针只给 `openai_chat` 登记了实现**；其余协议族显式回 422 `probe_unsupported`，不做「随便 GET 一下 base_url」的通用兜底——不同网关对裸路径的响应形态各异，一个 404 既可能是密钥错也可能是路径不存在，探出红灯比不探更误导。后续 adapter 批次用 `register_prober` 登记。
4. **探针的估算花费复用控制台的 `_build_pricing_map` / `_token_cost`**（同一公式、同一套别名归一）；查不到价或上游没回 usage 时返回 `None`，不猜。
5. **冷却挂在模块上而不是 store 实例上**：路由每个请求都新建一个 store，挂在实例上的话冷却每次请求都归零、永远拦不住（测试先红后修）。
6. **元信息端点挂在 `/api/admin/model-config/*`**（表单 schema、名册状态、审计）；计划只列了两个资源根。
7. **DELETE 是停用**，`version` 与 `confirm_fallback` 走查询串（计划 Q2 / Q15「不提供硬删」）。
8. **审计 diff 不记 `version` / `created_at` / `updated_at`**：审计只回答「哪个业务字段从什么改成了什么」。
9. **「未过探针默认 disabled、可强制启用」落成前端流程**：勾选「保存后探活」时先按停用建出来 → 探活 → 通过才启用；协议族还没接探针时不拦（无法判断就不替管理员做决定），直接按填写的启用状态建。
10. **`openai_chat` 渠道的预设下拉包含 qihu / ark / openai_compatible**：种子渠道带着 `qihu` 预设，而该协议族已登记的组合是「任意预设」，只按组合推导的话下拉里只有「不限预设」，存量预设选不到。后端给 `Preset` 加 `families`，按协议族导出可选预设。
11. **信任边界**：管理员可以把渠道端点配成任意 http(s) URL（含内网地址），不做 SSRF 过滤——内网网关是合法场景，能写端点的人本来就能改部署配置。
12. **`config.example.yaml` 只加注释、不改 schema、不递增 `config_version`**（计划复审 #15）。

### 与计划的偏差

- 计划 1a 清单写「`app.py` 注册 router；lifespan 注入 overlay provider 与 seed」：本批只做 router 注册与 seed，overlay provider 属批次 1b。
- 探针「真实生成」档只对绑定开放；渠道级探针只有 `connect` 档。
- 计划验证清单里本批落实的是：迁移幂等、store 约束、secrets、422 脱敏与日志 / 审计不含密钥、`/reorder`、探针三则、前端四则、「两个管理员并发保存 → 第二个 409」「停用被引用的模型 → 拒绝并给出引用点」的 HTTP 层。其余条目随 1b–4。

### 全量门禁抓到的缺陷：网关在裸解释器里起不来

- **现象**：定向套件全绿，`make test` 报 1 条失败（`11445 passed / 1 failed`）。在裸解释器里复现：`import app.gateway.app` 抛 `ImportError: cannot import name 'SubagentExecutor' from partially initialized module 'deerflow.subagents'`；主干基线同一命令正常。也就是说这个缺陷**部署即启动失败**。
- **根因**：`deerflow.subagents` 与 `deerflow.agents` / `deerflow.tools` 之间本就有环状导入——从 `deerflow.agents` 或 `deerflow.tools` 这头先进能解开，从 `deerflow.subagents` 这头先进必炸。`refs.py` 在模块导入期直接 `from deerflow.subagents.builtins import BUILTIN_SUBAGENTS`，成了环的新入口。
- **为什么定向测试没抓到**：`backend/tests/conftest.py` 用桩替掉了 `deerflow.subagents.executor`，把这条环整个盖住了。
- **修法**：改成调用期延迟导入，并先 `import deerflow.agents`（已验证可解的入口）再取内置子代理。裸解释器里两种导入顺序都验过：先 `app.gateway.app` 再调 refs、直接先 import refs。
- **回归测试**：`tests/test_model_config_refs.py::test_gateway_imports_in_a_bare_interpreter` 在子进程里走真实的生产导入路径（不经 conftest 的桩）。
- 已登记 backlog：环状导入与 conftest 的桩这个结构性问题不在本批范围内收口。

### RED 清单

- 迁移 / schemas / secrets / refs / store / seed / 路由：先写用例、确认红了再实现。路由测试首跑是收集错误（模块尚不存在），实现后转绿（现 67 条）。
- 两处先红后修的回归：冷却跨 store 实例（`DID NOT RAISE ModelConfigError`）、启用唯一绑定时的系统默认（`enabled is True and False is True`）。
- 表单导出的按协议族预设：`KeyError: 'any_preset'` 先红。
- 前端面板测试：21 条里首跑 10 条红，其中两处是真缺陷（新建绑定没按 schema 初始化参数默认值；`openai_chat` 的预设下拉缺存量预设），其余是测试写错（API 是位置参数）与夹具没按能力区分。
- 未能严格先红的：前端 schema-form 逻辑与 API 层的用例和实现是同批写成、同批跑绿；没有留下红的证据。

## 验收记录

定向套件（`cd backend && CI=true PYTHONPATH=. uv run --no-sync pytest <文件> -q -p no:cacheprovider`）：

- `tests/test_model_channel_migration.py` → `12 passed`
- `tests/test_model_config_schemas.py` → `29 passed`
- `tests/test_model_config_secrets.py` → `31 passed`
- `tests/test_model_config_refs.py` → `18 passed`（含一条子进程裸导入的生产导入路径守卫，`slow`）
- `tests/test_model_config_store.py` → `34 passed`
- `tests/test_model_config_probe_and_seed.py` → `15 passed`
- `tests/test_admin_model_config_router.py` → `67 passed`

前端定向（`cd frontend && pnpm exec vitest run <文件>`）：

- `tests/unit/core/console/model-config-schema-form.test.ts` → `20 passed`
- `tests/unit/core/console/model-config-api.test.ts` + `model-config-api.dom.test.ts` → `12 passed`
- `tests/unit/components/workspace/console/console-model-config.dom.test.tsx` → `21 passed`
- 既有控制台套件 `tests/unit/components/workspace/console` + `tests/unit/core/console` → `19 files / 177 passed`
- `node scripts/check_i18n_keys.mjs` → `i18n key 存活检测通过：922 个叶子全活`
- `pnpm check:dead`（knip）→ 无未用导出

前端全量（`cd frontend && pnpm check`）→ `✖ 120 problems (0 errors, 120 warnings)` + `All matched files use Prettier code style!`（warning 均为既有文件的 `import()` 类型注解，不在本批改动内）

文档约定（`python3 scripts/check_docs_convention.py`）→ `OK 仓库治理约定全过`

后端全量（`cd backend && make test`，修复裸解释器导入缺陷之后重跑）→ `11450 passed, 105 skipped, 636 warnings in 79.60s (0:01:19)`，`FAILED / ERROR` 行数 0

修复之前的同一条命令（`-x`，带 conftest 桩）→ `1 failed, 11445 passed, 105 skipped`，即「全量门禁抓到的缺陷」一节的出处

根 `make check`（backend lint + frontend eslint / tsc / prettier / knip / i18n + docs convention）→ 各步通过；refs 修复后复跑 `make -C backend lint` → `All checks passed!` + `1406 files already formatted`

路径审计（`git diff --name-only main...HEAD`）→ 40 个文件全部落在计划的 allow 内；ban 清单与 vendored 区零触碰

付费调用 → 0 笔

## 未验证 / 待部署验证

- **探针没有打过真实上游**：`GET /models` 连通档与 `chat/completions` 最小调用只在 `httpx.MockTransport` 上验过；各家网关（360 / Ark / DeepSeek）对这两个端点的真实响应形态未实测。真实调用排在批次 1b 的行为级清单（管理员加一条对话模型 → 实际 run 走通，`RUN_LIVE=1`）。
- **`generate` 档固定发 `max_tokens=1`**：只认 `max_completion_tokens` 的模型、或思考型模型把这一个 token 全花在推理上的，会被探成「未通过」。属于保守的假阴性，未处理。
- **迁移只在临时 SQLite 上验过**（upgrade / downgrade / 幂等 / create_all 与 revision 同形）；部署库上的首次启动迁移是部署侧生效验证。
- **lifespan seed 是在打桩的 lifespan 下验的**（`langgraph_runtime` 换成只起临时库的桩）：真实启动链路里的 seed 属部署侧生效验证。
- **前端面板只过了 happy-dom 断言**，没有做浏览器端手工验收，也没有加 e2e。
- **日志边界**：INFO 及以上的应用日志不含明文或密文（有用例钉住）；DEBUG 级的 SQL echo 会打印绑定参数（密文）——SQLAlchemy / aiosqlite 的框架行为，对所有表一视同仁。

## 付费调用记录

本批 0 笔（探针全部走 MockTransport）。

## 部署注意项

- 首次启动会 seed：启动日志有 `model-config seeded from config.yaml: N model(s) …`；yaml 里直接写明文 key 的模型会有 `model-config seed: 模型 … 未复制密钥` 的 warning，需在「模型渠道」里补一条凭据。
- 加密凭据依赖 `CREDENTIAL_ENCRYPTION_KEY`；未配置时管理台里「加密」来源是灰的。
- 回滚：本批不改变运行时行为，无需回滚动作；库表与审计保留。
