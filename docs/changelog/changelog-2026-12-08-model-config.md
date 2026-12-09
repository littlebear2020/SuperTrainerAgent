# 管理员端「八能力多渠道模型配置」（model-config）changelog

> **状态**：**已执行**——五批全部合入 main（2026-12-09：批次 1a PR #105 → `71f46c1b`；批次 1b PR #106 → `6ee147d2`；批次 2 PR #107 → `b8460cab`；批次 3 PR #108 → `75bddef4`；批次 4 PR #109 → `f367632d`）。执行计划 `docs/plans/2026-12-08-model-config-plan.md`。**未部署**；付费 live 已于 2026-12-09 补跑（四个 opt-in 文件，估算约 ¥0.035）——没验证到的与要等部署才能验的见文末「收尾：三栏清单」。
> **TL;DR**：
> - 做了什么：①（1a）模型渠道 / 渠道凭据 / 能力绑定三张表（外加审计、baseline、版本戳表）与幂等迁移；store / secrets / 引用点枚举 / 探针 / 首启 seed；管理员 API 19 个端点；控制台「模型渠道」「能力配置」两个管理员页签。②（1b）harness 侧名册 overlay 与绑定级回退、库 → 运行时名册的物化层、名册时钟（首版快照在 lifespan `yield` 之前 await，之后每 3 秒对一次版本戳）、`/api/models` 的 `registry_source` 三态。③（2）360 四个 adapter（智搜 / 网页分析 / 流式语音合成 / 录音识别）与能力分发、按 adapter 探活、搜索 / 抓取 / 识别挂成 agent 工具；搜索 / 抓取 / 文档识别 / 语音识别四种媒体类型贯穿计价与成本页；音色目录出合并视图，渠道音色经 `tts_bridge` 合成并记账。④（3）DeepSeek 五个 adapter（网页搜索 / 网页抓取 / 文档识别 / 语音合成 / 语音识别）与本地媒体处理（WAV 头解析、ffmpeg 管道归一与转码）；四个协议族接上探活；成本页补齐 provider 显示名；绑定表单显示所选组合的说明。⑤（4）豆包三个 adapter（网页搜索 / 网页解析 / WebSocket 实时语音识别）与 WebSocket 公共件；能力表里声明的协议族至此全部登记了组合；沙箱宿主密钥白名单补 `ASR_360_API_KEY`。
> - 关键决策：不提供硬删（DELETE = 停用）；系统默认强制 `models[0]`；快照整体成功或整体拒绝，首发失败显式降级（`yaml-degraded`）而不是启动失败；`MODEL_REGISTRY_SOURCE=yaml` 是回滚开关不是故障；探针不写成本账本；参数表单由后端导出的 JSON Schema 驱动；TTS 不走分发（音色属于渠道，不跨渠道降级）；渠道音色不并进静态目录；工具类协议的探活只有「真实调用」一档、不写成本账本；名册取自库时才接管搜索 / 抓取；计价归因认不出就显式 unpriced。
> - 影响面：1a 零运行时影响；**1b 之后运行时名册从「只读 yaml」变成「读库」**（首启 seed 的名册与 yaml 同序同键），合入并部署后默认生效；生图 / 生视频改完要重启。**批次 2 在没有任何工具类绑定时行为与原来一致**；配了之后——名册取自库时 agent 的搜索 / 抓取改走名册、识别工具挂载，上架的渠道音色进视频任务的选择器（音色工坊本期不接，见批次 2 的「与计划的偏差」）。
> - 验证：后端 model-config 十一套 303 条 + 端到端 1 条（行为级 6 条，含真实 lifespan、真实轮询周期、真实 provider 客户端）、前端控制台 212 条；全量门禁与各轮评审处置见「验收记录」与对应小节；付费调用 0 笔（合入时）——live 用例已写好、opt-in，**2026-12-09 已补跑**，见「验收记录」的「付费 live 补跑」。批次 2：后端相关 44 个文件 927 条（行为级含真实名册时钟周期下停用绑定 → 工具卸载 / 音色消失 / 合成失败），变异 60 处全部被杀；**360 的真实上游至今一次都没打**（本机没有 360 凭据）。批次 3：后端相关 12 个文件 549 条（行为级含真跑 ffmpeg 的转码与归一、经 HTTP 路由的探活），变异 97 处全部被杀；**DeepSeek 的真实上游 2026-12-09 已打过**（`7 passed`）。批次 4：后端相关 17 个文件 740 条（行为级含真跑 ffmpeg 的归一化、经路由的探活、按真实时钟断言的发包节奏），变异 112 处全部被杀；**豆包的真实上游只打过实时识别**（3 笔；搜索 / 网页解析的 Key 被上游拒，未实测）。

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
13. **系统默认必须是一条启用的对话模型绑定**：创建与 PATCH 都拒绝「停用 + 设为默认」。理由同第 2 条——停用的默认会让名册里出现「有启用的对话模型却没有启用的默认」。「保存后探活」的流程相应改为：创建时不带默认位，探活通过后在同一次保存里「启用 + 设为默认」。
14. **渠道停用期间不能在其下新建启用的绑定，也不能把绑定重新启用**：停用渠道 = 停用其下全部绑定，留一个「启用但永远不生效」的口子只会给物化层制造矛盾数据。只拦「重新启用」这一下——渠道停用前就启用的绑定，改名之类的无关编辑照常放行。
15. **删除凭据受乐观锁约束、前端先确认**：它是唯一带硬删的写入口，而加密凭据不回显、删掉找不回；凭据端点同时按路径上的渠道限定（凭据不属于该渠道 → 404）。
16. **seed 的标记检查在写事务里再做一次**：多实例同时首启时，外层检查与写事务之间可能已被别的实例抢先落库；落败的一方整体放弃，不写重任何一行、不抬版本戳。
17. **存量例外：yaml 里本来就有多个注册名共用一个 `model`**（同一模型分「思考开 / 关」两条、或多个预设）。seed 把同 model 的第二、第三…个注册名各分到一个独立渠道（`360-2`、`360-3`，沿用同一把凭据与同一个端点）——绑定表上 `(channel_id, capability, upstream_model)` 是唯一索引，挤在一个渠道里整批回滚。相应地 `_validate_binding` 的 `model_taken` 只拦「新挂上或改成」一个已被占用的 model：这几条存量绑定改名、改参数照常放行。新绑定仍然全库唯一。
18. **seed 对重复出现的注册名只导入第一条**并留 warning（运行时按名字取模型本来也只取到第一条）。
19. **表单里的「启用」开关是可改字段**：新建与编辑都随保存提交（编辑时不提交 = 关掉再保存「提示已保存、实际没停」）。关掉「启用」时「系统默认」开关一并禁用，默认位不随保存提交（决定 13）。
20. **任何写请求在途时，面板锁住行内的其余写**（启停 / 强制停用 / 探活 / 凭据增删 / 重排）：两个写各带各的 `version`，后到的要么撞乐观锁、要么把先到的结果盖掉。
21. **「保存后探活」的探活请求本身出错时**（网络 / 5xx，不是「协议族没接探针」），明确提示「绑定已创建但保持停用」并关表单——只转述探活的错，会让人以为没保存、再去建一条。
22. **协议族已不可用的存量渠道**（未登记，或已没有任何能力组合）在编辑表单的下拉里保留原值并标注「已不可用」；少了这一项，受控下拉会显示成第一项，一保存就把存量值悄悄改掉。预设下拉此前已同样处理。
23. **探针每日上限按 UTC 日界计**：审计行的 `created_at` 按 UTC 墙钟落库；日界取本地零点的话，SQLite 下比较用的墙钟会错出一个时区（Postgres 下又是另一个答案）。「今天」在管理台里没有承诺本地日，统一 UTC 最简单，两种后端等价。
24. **能力面板的表单带会话号**：「保存后探活」是建 → 探 → 启用的异步链，回调回来时管理员可能已切到别的能力、开了另一张表单。每次打开 / 关闭表单会话号 +1，回调只关自己那张表单，请求本身照常走完（绑定不会因为切了页签停在停用）。渠道面板没有异步链（一步一个请求），未做同样处理，登记 backlog。
25. **端点缺失是输入错误，不是探活失败**：渠道与绑定都没填 `base_url` 时探针回 422 `missing_base_url`，在冷却校验之前拒绝——不占冷却额度、不落探活结论。`ModelConfigError` 一律不在探针入口被兜底吞掉。
26. **探活落结论不抬绑定的乐观锁版本戳**：探活写的是它自己的三列（`probe_status` / `probe_at` / `last_probe_error`），是系统写入而不是管理员的编辑。「保存后探活 → 通过才启用」拿的是创建时返回的 `version`，探活若 +1，这条三步都成功的流程合起来必然 409（评审第 3 轮抓到的真缺陷）。管理员的 PATCH 不碰探活列，两边互不覆盖。
27. **渠道名是显示名，允许中间带空白**（「OpenAI 兼容网关」「Jina Reader」），首尾空白自动去掉；`search` / `fetch` 的 `upstream_model` 同样按显示标签放行空白——这两类工具没有模型要发给上游，seed 写进去的就是渠道名。要发给上游的模型与音色 id 仍然禁止空白。起因是评审第 4 轮：seed 不走写入口校验，落库的「Jina Reader」过不了之后任何一次 PATCH 的校验，这些渠道与工具绑定导入后连切启停都 422。没有选择「让 seed 改写不含空白的名字」：那救不了已经 seed 过的库（seed 只跑一次），也会让管理员连「OpenAI 兼容网关」这种最自然的名字都填不进去。
28. **`token` 只在作为字段名的最后一段时才算密钥**（`token` / `access_token` / `refresh_token` / `auth-token` 命中，`token_budget` / `max_tokens` / `num_tokens` 不命中），另加 `apikey` 段；分段同时按下划线与连字符（`x-api-key`）。直接把 `token` 放进段集合会误伤预算、计数参数——这两类普通参数在 1a 就有用例钉着。前端 `SECRET_SEGMENTS` 逐项镜像。
29. **不足四位的密钥，末四位固定掩码**：`secret_last4` 是普通列，会回给前端、进审计；短密钥的「末四位」就是整个值。没有按意见加「过短直接 422」：真实密钥没有这么短的，拒绝规则只会挡住测试里的占位串，不解决泄露。
30. **探活限流先占冷却、再查日计数，不加锁**：冷却时间戳原先要等查完日计数（一次 await）才落，同一渠道的并发请求都读到「没探过」而双双放行。现在占位在任何 await 之前同步写入，并发的请求在这一步就被冷却挡住；被拒（日上限、查库出错）时把占位还回去，不让人白等 10 秒。没用 `asyncio.Lock`：效果等价，还省掉锁跨事件循环的绑定问题。在途探活的审计行要等探完才落，日上限仍可能被「不同渠道同时在途」超出极少量——上限是按渠道各算各的，实际影响可忽略。
31. **编辑当前系统默认的绑定时「系统默认」开关锁死**：后端不允许直接摘掉默认（要先把默认改到另一条启用的绑定），表单里能取消勾选的话，取消再保存会让整次保存连同其他修改一起被拒。开关禁用、提交恒为 `true`，与行内「设为默认」按钮的口径一致。
32. **切换渠道预设时端点跟着走**：端点仍是「上一个预设带出来的默认值」时换成新预设的默认值（切到「不限预设」则清空），管理员手填过的不动。鉴权方式照旧跟随预设，不再出现「A 的端点 + B 的鉴权方式」。

### 与计划的偏差

- 计划 1a 清单写「`app.py` 注册 router；lifespan 注入 overlay provider 与 seed」：本批只做 router 注册与 seed，overlay provider 属批次 1b。
- 探针「真实生成」档只对绑定开放；渠道级探针只有 `connect` 档。
- 计划验证清单里本批落实的是：迁移幂等、store 约束、secrets、422 脱敏与日志 / 审计不含密钥、`/reorder`、探针三则、前端四则、「两个管理员并发保存 → 第二个 409」「停用被引用的模型 → 拒绝并给出引用点」的 HTTP 层。其余条目随 1b–4。
- **2026-12-09 更正**：上面那句「两个管理员并发保存 → 第二个 409」当时只对**顺序**保存成立——用例是先后发两次带同一份旧 `version` 的 PATCH，第二次 409。**真并发当时不成立**：两个事务都先读到 `version=N` 时各自通过 Python 侧的比较，后写的把先写的盖掉，两边都拿到 200。已由 `changelog-2026-12-09-model-config-hardening.md` 的 P0-1 改成条件更新（`UPDATE … WHERE id=:id AND version=:expected`，认领不到即 409），更正后这条在真并发下也成立。

### 全量门禁抓到的缺陷：网关在裸解释器里起不来

- **现象**：定向套件全绿，`make test` 报 1 条失败（`11445 passed / 1 failed`）。在裸解释器里复现：`import app.gateway.app` 抛 `ImportError: cannot import name 'SubagentExecutor' from partially initialized module 'deerflow.subagents'`；主干基线同一命令正常。也就是说这个缺陷**部署即启动失败**。
- **根因**：`deerflow.subagents` 与 `deerflow.agents` / `deerflow.tools` 之间本就有环状导入——从 `deerflow.agents` 或 `deerflow.tools` 这头先进能解开，从 `deerflow.subagents` 这头先进必炸。`refs.py` 在模块导入期直接 `from deerflow.subagents.builtins import BUILTIN_SUBAGENTS`，成了环的新入口。
- **为什么定向测试没抓到**：`backend/tests/conftest.py` 用桩替掉了 `deerflow.subagents.executor`，把这条环整个盖住了。
- **修法**：改成调用期延迟导入，并先 `import deerflow.agents`（已验证可解的入口）再取内置子代理。裸解释器里两种导入顺序都验过：先 `app.gateway.app` 再调 refs、直接先 import refs。
- **回归测试**：`tests/test_model_config_refs.py::test_gateway_imports_in_a_bare_interpreter` 在子进程里走真实的生产导入路径（不经 conftest 的桩）。
- 已登记 backlog：环状导入与 conftest 的桩这个结构性问题不在本批范围内收口。

### 本地评审处置（draft PR 期间，2026-12-09）

PR 开成 draft 后，先用本地评审工具对整条分支跑了一轮（31 条：2 high / 9 medium / 20 low），按「先写红测试、再改」处置后再转正式评审——draft 期间每次 push 零 CI 成本，正式评审少一轮就省约一小时墙钟。逐条对着代码核实，结论如下。

**核实成立并修掉的（后端 7 条用例、前端 18 条用例，全部先红后绿）**

| # | 问题 | 处置 |
|---|---|---|
| 1 | **编辑已有绑定必被 422**（high）：编辑时把 `channel_id` / `capability` 一并铺进 PATCH 体，而后端 `BindingPatch` 是 `extra="forbid"`——任何一次编辑保存都会被拒。此前的 DOM 测试没有「编辑」路径，属漏测 | 编辑只送可修改字段并显式标注 `CapabilityBindingPatchBody`；补「编辑绑定」DOM 用例钉住请求体 |
| 2 | 探针「先截断后脱敏」：上游回显的密钥恰好跨在截断点上时，剩下的半截替换不到（实测漏出 `fake-` + 7 位）。raw 鉴权下没有 Bearer 前缀，token 形态的正则也兜不住 | 先脱敏再截断；用例把密钥摆在截断点后 12 字符处 |
| 3 | 停用的绑定可以被设为系统默认 | 写入口拒绝 `system_default_disabled`（决定 13） |
| 4 | 渠道停用后仍可在其下新建 / 启用绑定 | 写入口拒绝 `channel_disabled`（决定 14） |
| 5 | 凭据端点不看路径上的渠道（可跨渠道操作），删除凭据没有乐观锁 | 按渠道限定 + `version` 必填（决定 15） |
| 6 | seed 标记检查在写事务外（TOCTOU） | 检查挪进写事务；用例在写事务入口前插入一次完整的「被抢先」 |
| 7 | seed agent 配置读不出来（权限 / 编码）或不是对象时，停用守卫整体 500 | 只跳过读不出来的那一个 |
| 8 | 高级参数 JSON 刚敲到合法就被重排成多行（光标跳位，第二个键没法接着写） | 草稿文本框改成「自己刚冒泡上去的值不算外部改写」；两个 JSON 编辑框合并成一个 `useDraftText` |
| 9 | 409 版本冲突后不刷新，列表里还是旧 version，再点一次还是 409 | 冲突后自动重取列表 |
| 10 | 表单 schema / 审计 / 名册状态的请求失败被渲染成空态；名册状态失败时连「降级中」的红条也一起消失 | 三个查询都给错误 + 重试 |
| 11 | 删除凭据没有确认步骤 | 走确认弹层（决定 15） |
| 12 | 绑定的组合已不可用时点保存没有任何反馈 | 保存按钮禁用并说明原因 |
| 13 | 管理员身份中途变化时，停在模型配置页签的视图留一个没有对应页签的面板 | 退回总览 |
| 14 | 编辑中的渠道从列表消失后拿 `version=0` 去撞乐观锁 | 表单跟着关 |
| 15 | 其余低优先级顺手修：`useWrite` 返回类型透传（去掉断言）、路径 id 做 URL 编码、204 不再伪装成 `T`、数组 / 对象型默认值按内容比较、嵌套三元拆开、seed 提醒的 key、探活徽章颜色与文案一处定义、`_infer_preset` 对空端点的显式守卫 | — |

**核实后不成立**

- **`_infer_preset` 在端点为 None 时崩溃（high）**：`urlparse(None)` 实测返回空结果、不抛错；「yaml 模型不写端点」本来就有用例（`test_seed_migrates_yaml_roster_once…` 的 `m-c`、`test_infer_preset(None, None)`）。只加了一行显式守卫，不依赖这个冷僻行为。
- **seed 竞态会写重 baseline**：整批写入在同一个事务里，撞上渠道名 / 标记主键即整体回滚，不会写重；真实的表现是落败方收到一个莫名其妙的「唯一键被占用」。第 6 条修的是这个。

**未修、登记 backlog**：探针估价跨模块引用控制台路由的私有符号；两个面板的停用确认逻辑重复；管理员把凭据写进 `base_url` 查询串时的暴露面（与渠道视图同一闸门）。

### 正式评审第 1 轮处置（PR #105，2026-12-09）

转正式 PR 后 CI 全绿，AI 评审留了 7 条行内意见（1 high / 6 medium）。逐条对着代码核实：6 条成立并修掉，1 条不成立。成立的前端 5 条 + 后端 1 条都是先写红测试再改；红的时候断言失败的原因与意见描述一致（见「RED 清单」）。

| 意见 | 位置 | 核实 | 处置 |
|---|---|---|---|
| seed 绕过 `_validate_binding`：同一把 key + 同一网关下两个注册名共用一个 `model` 时撞唯一索引，整批回滚、标记不落、每次启动都失败 | `store.py` seed | 成立（复现：`UNIQUE constraint failed: capability_bindings.channel_id, capability_bindings.upstream_model`） | 修。没有采纳「只 seed 第一条、其余记 warning」的建议——那会让「思考开 / 关」的另一条从名册里消失。改为各分一个独立渠道，并把用例扩到三个注册名（决定 17） |
| 新建时 `enabled=false` 且勾了「系统默认」→ 提交体必然被网关拒绝 | `console-capabilities-panel.tsx` | 成立 | 修：关掉「启用」时「系统默认」开关禁用，默认位不随保存提交（决定 19） |
| **编辑路径丢失「启用」字段**（high）：开关是可改的，编辑保存时被静丢弃并提示「已保存」 | `console-capabilities-panel.tsx` | 成立 | 修：编辑体带上 `enabled`（决定 19） |
| 探活请求本身失败（网络 / 5xx）时只关表单 + 报错，刚建出来的停用绑定没有任何说明 | `console-capabilities-panel.tsx` | 成立 | 修：提示「绑定已创建但保持停用」（决定 21）。「探活不通过」分支原文案已写明「绑定已保存为停用」 |
| `busy` 与行内「启用」复选框只看 `patchMutation`，没含强制停用 / 删除凭据 / 探活 | `console-channels-panel.tsx`（能力面板同类） | 成立 | 修：两个面板的 `busy` 并入全部写请求，行内启停 / 探活 / 凭据启用与删除 / 回退下拉 / 设为默认都看 `busy`（决定 20） |
| 编辑存量渠道时协议族已不可用：受控下拉显示成第一项 | `console-channels-panel.tsx` | 成立（复现：`expected 'openai_chat' to be 'sse_tts'`） | 修：补进 options 并标注「已不可用」（决定 22） |
| `buildParams` 剔除空值，PATCH 无法清空已设置的声明字段 | `schema-form.ts` | **不成立** | 不改。绑定的 `params` 在 PATCH 时是**整体替换**（`store.update_binding`：`patch["params"] if "params" in patch else row.params_json`），`exclude_unset` 作用在 PATCH 体这一层（`params` 这个键在不在），不是逐个参数键——清空的键不在提交体里就等于清掉。意见里引用的「显式 `null` = 清空」是渠道字段（如 `base_url`）的约定，渠道表单本来就是 `trim() || null`。前后端各补一条用例钉住整体替换，避免以后有人把 `params` 改成逐键合并 |

这一轮顺手多修的（意见没提，改 seed 时自己撞到）：三个及以上注册名共用一个 `model` 时「只看一层」的分渠道仍然会撞唯一索引，改成循环找空位。

对应提交：`d1206b3b`（后端 seed）、`bd7b5036`（前端五处 + 钉住整体替换的单测）。

### 正式评审第 2 轮处置（PR #105，2026-12-09）

第 1 轮的修复推送后 CI 全绿（含 `review` 与 `e2e-tests`）。AI 评审对全量 diff 重审，又留了 7 条行内意见：6 条成立并修掉（都是小改），1 条不成立。同样先写红测试再改。

| 意见 | 位置 | 核实 | 处置 |
|---|---|---|---|
| 探针每日上限的日界取本地零点，与按 UTC 落库的 `created_at` 不一致 | `store.py` | 成立。本机是 UTC+8：把既有用例的日界改成 UTC 之后立刻变红（`DID NOT RAISE`）——原用例两边都用本地墙钟、互相自洽，把口径问题盖住了 | 日界改 UTC 日；用例固定 `TZ=Asia/Shanghai` 钉住（决定 23） |
| 探针入口的 `except Exception` 把业务拒绝（`missing_base_url`）吞成一次「探活未通过」：200 + FAIL + 审计行，还占掉冷却 | `admin_model_config.py` | 成立（复现：返回 200，`error` 为 `探针执行失败：InvalidInput: 渠道没有默认端点…`） | `ModelConfigError` 原样抛出；端点缺失挪进 `probe.validate`（冷却校验之前）（决定 25） |
| 编辑中的绑定从列表消失后，保存静默返回、表单不关 | `console-capabilities-panel.tsx` | 成立 | 派生 `editingId`（与渠道面板同一处理），列表里没有就关表单 |
| 探活通过后的启用没有反馈：`probe_unsupported` 分支不提示；启用失败时表单不关；链式回调会关掉别的能力上新开的表单 | 同上 | 成立（复现：切到生图页签新开表单后放行探活，表单被关掉） | 表单会话号（决定 24）；启用失败关表单并提示「绑定已创建并保持停用」；照常启用后提示已保存 |
| 回退可互相指回（A→B、B→A），下拉不过滤、后端不查环 | 同上 | **不成立** | 不改。回退只触发一跳，回退模型自身不再包裹（批次 1b 的 `registry_overlay.py`，`_building_fallback` 上下文标记 + 用例钉住）；A↔B 不会成环调用，是两条互为备援的合法配置 |
| 停用的绑定仍显示「设为系统默认」，点了必然 422 | 同上 | 成立 | 停用的绑定上按钮禁用 |
| `unwrap` 丢了 anyOf 外层的 `default` / `description` | `schema-form.ts` | 成立。受影响的都是 `default: null` 的可选字段，实际缺的是字段说明 | 取非 null 分支并与外层合并 |

**未修、登记 backlog**：渠道面板没有异步链，但单步保存在途时切到另一张表单，迟到的成功回调同样会关掉新表单（窗口只有一次请求，未做会话号）。

对应提交：`292e9441`（后端两条）、`516cd15b`（前端五处）。

### 正式评审第 3 轮处置（PR #105，2026-12-09）

第 3 轮是评审轮次上限：按约定只有 `high` 必修，其余便宜的顺手修、否则登记 backlog 并留处置评论。这一轮 5 条意见里有 1 条真缺陷、2 条便宜的小改、2 条不改。

| 意见 | 位置 | 核实 | 处置 |
|---|---|---|---|
| **「保存后探活 → 启用」必然 409**：探活落库时 `_touch` 把绑定版本 +1，前端拿创建时返回的 version 去启用一定撞乐观锁——探活通过的绑定反而永远停在停用 | `store.py` `record_probe` | **成立，真缺陷**。复现：HTTP 级走完「建（停用）→ 探活通过 → 用创建时的 version 启用」，回 `409 version_conflict, current_version: 2`。既有的 `record_probe` 用例还把「探活 +1 版本」钉成了预期行为；DOM 测试打桩了 API、路由测试逐端点测，都没有覆盖这条跨请求的流程 | 探活结论不再抬版本戳（决定 26）；补一条 HTTP 级的三步流程用例 |
| 新建渠道时 `protocol_family` 初值是空串，受控下拉显示的是第一项：不动下拉直接保存会被 422 拒绝 | `console-channels-panel.tsx` | 成立（复现：提交体 `protocol_family: ""`） | 新建时把协议族初始化为第一个可用项（走同一套「单预设自动选中」逻辑） |
| 前端密钥段集合与后端 `_SECRET_SEGMENTS` 不一致：少 `private_key`，多按 `-` 分段 | `schema-form.ts` | 成立：`private_key` 前端放行、后端 422；`access-key` 前端拦、后端放 | 段集合与分段规则（只按 `_`）与后端对齐，注释标明两端同步 |
| `refs._builtin_subagents` 的延迟导入没有像 `list_custom_agents` 那样兜底：导入失败会让停用操作 500 | `refs.py` | 现象成立，**不建议按意见改** | 不改。这是引用守卫：导入失败时静默跳过「内置子代理」这一个引用面，等于放行一次有害的停用，比 500 更糟。导入顺序本身有子进程裸导入的守卫用例（`test_gateway_imports_in_a_bare_interpreter`）钉着；`list_custom_agents` 的兜底针对的是 agents 目录缺失 / 配置损坏这类环境问题，与代码里的环状导入不是一回事 |
| `sort_order` 非法输入被 `Number(...) || 0` 静默归零 | `console-channels-panel.tsx` | 成立，低优先级 | 未修，登记 backlog |

**这一轮暴露的测试盲区**：面板的 DOM 测试把 API 整个打桩，路由测试逐端点断言，二者之间「前端拿着上一步的返回值走下一步」的契约没人守。这条流程改用 HTTP 级的三步用例守住；其余跨请求流程（探活不通过 → 手动启用、改名 → 重排）没有同类风险：它们每一步都从列表重取 version。

对应提交：`1b5b7ed9`（后端探活版本戳）、`3520c836`（前端两条）。

### 第 4 轮处置（PR #105 推送后的自动评审，2026-12-09）

第 3 轮的修复推送后评审自动重跑了一轮，8 条意见：1 条标 `critical`、7 条标 `medium`。按「第 3 轮起只修 high」的口径，这一轮本可以只核实、不改；实际处置是 **1 条婉拒、6 条修、1 条婉拒**——修的那 6 条都在底座层、成本都低，而且其中一条比评审描述的更严重。

| 意见 | 位置 | 核实 | 处置 |
|---|---|---|---|
| 迁移把同一批 `sa.Column` 实例传给三次 `create_table`：第二张表会抛 `Column object already assigned to Table`，迁移中断、库停在半迁移状态（标 `critical`） | `s2b3c4d5e6f7_add_model_channel_tables.py` | **不成立**。SQLAlchemy 2.0.49 全包没有这条检查（`grep` 不到这个报错字符串）；用同一批 Column 实例连建三张表的临时复现成功；真实迁移的 12 条用例（上一 head → 本 revision、幂等、两条建表路径逐列对比）全绿 | 不改，PR 上带证据回复 |
| **seed 出来的渠道改不了**：渠道名含空白，而 `_validate_channel` 禁止空白，之后任何一次 PATCH 都被 422 拒 | `store.py` seed / `_validate_channel` | **成立，且比描述的更深**。带空白的只有「Jina Reader」这一条（「火山方舟」「自定义网关」本身不含空白），但它同时是工具绑定的 `upstream_model`，`_validate_binding` 也禁止空白——渠道和绑定两边都改不了，连切启停都 422 | 渠道名与 `search` / `fetch` 的 `upstream_model` 按显示名放行空白（决定 27）；补 store 与 seed 两层用例 |
| `token` 不在密钥段集合里，`access_token` 这类字段被当普通参数放行，明文能写进绑定参数 | `secrets.py` `_SECRET_SEGMENTS` | 成立。但不能照建议直接把 `token` 加进集合：`token_budget` 这类预算参数在 1a 就有用例钉着必须是普通参数 | `token` 只在末段才算密钥，补 `apikey` 段与连字符分段；前端镜像同步（决定 28） |
| `secret_last4` 对不足四位的密钥回显整个值 | `secrets.py` `last4` | 成立（既有用例还把 `last4("ab") == "ab"` 钉成了预期） | 固定掩码（决定 29） |
| 探活限流是先查后写：并发的多个请求都能在冷却时间戳落下之前通过校验 | `store.py` `check_probe_allowed` | 成立（复现：同一渠道并发 4 个请求放行 4 个） | 先占位再查库（决定 30） |
| 编辑系统默认的绑定时取消勾选「系统默认」，后端恒抛 `system_default_required`，整次保存失败 | `console-capabilities-panel.tsx` | 成立 | 开关锁死（决定 31） |
| 行内回退下拉没有阻止 A→B→A 的回退环，运行时回退可能死循环 | `console-capabilities-panel.tsx` | 现象成立，**后果不成立**：批次 1b 的回退包裹层只走一跳——经回退用到的模型不再看它自己的回退（`test_mutual_fallback_is_one_hop_not_a_loop` 钉着），互指不会成环 | 不改，PR 上说明；后端加环校验登记 backlog |
| 切换预设时端点只在为空时才带出新预设的默认值，鉴权方式却无条件覆盖，留下「A 的端点 + B 的鉴权方式」 | `console-channels-panel.tsx` | 成立 | 端点跟着预设走，手填过的不动（决定 32） |

**这一轮暴露的测试盲区**：seed 的用例只断言「落库形态」，没有一条在 seed 之后走写入口。seed 是绕过校验直接落库的唯一入口，它写出的每一个值都应当过得了之后 PATCH 的校验——新增的 `test_seeded_tool_channel_and_binding_stay_editable` 就是这条不变式的守卫。

对应提交：`1fa3c970`（名字规则）、`6cbc01f9`（密钥段与末四位）、`1fd9e78e`（探活限流）、`5e390d43`（系统默认开关）、`2bad504d`（切预设）。

**合入**：第 4 轮的修复推送后，自动评审没有再提意见；CI 全绿（首轮 `frontend-unit-tests` 红在一条不在本 PR diff 里的时序抖动用例，重跑通过，已登记 backlog）。2026-12-09 PR #105 以 rebase 方式合入 main，合入后 head 为 `71f46c1b`；远程与本地分支已删。

### RED 清单

- 迁移 / schemas / secrets / refs / store / seed / 路由：先写用例、确认红了再实现。路由测试首跑是收集错误（模块尚不存在），实现后转绿（现 67 条）。
- 两处先红后修的回归：冷却跨 store 实例（`DID NOT RAISE ModelConfigError`）、启用唯一绑定时的系统默认（`enabled is True and False is True`）。
- 表单导出的按协议族预设：`KeyError: 'any_preset'` 先红。
- 前端面板测试：21 条里首跑 10 条红，其中两处是真缺陷（新建绑定没按 schema 初始化参数默认值；`openai_chat` 的预设下拉缺存量预设），其余是测试写错（API 是位置参数）与夹具没按能力区分。
- 本地评审处置：后端新增 7 条、前端新增 18 条用例，首跑全部红（`7 failed` / `17 failed`，另一条「取消删除」是修完后补的）；其中探针半截密钥那条红的时候实测出现了 `fake-4b88f52`，seed 竞态那条红的时候抛的是 `UNIQUE constraint failed: model_channels.name`。
- 未能严格先红的：前端 schema-form 逻辑与 API 层的用例和实现是同批写成、同批跑绿；没有留下红的证据。
- 正式评审第 1 轮：后端新增 4 条、前端新增 8 条用例。seed 两条红的时候分别抛 `UNIQUE constraint failed: model_registry_baseline.name` 与 `UNIQUE constraint failed: capability_bindings.channel_id, capability_bindings.upstream_model`；把分渠道扩到三个注册名后又红了一次（同一个唯一索引，`if` 只够两个）；前端 7 条 DOM 用例首跑全红，断言失败原因逐条对得上意见（`expected false to be true` ×4、`expected 'openai_chat' to be 'sse_tts'`、PATCH 体缺 `enabled: false`）。「PATCH 清空参数」那条前端单测是钉现状的守卫，本来就把绿（对应的整体替换行为早有后端用例）。
- 正式评审第 2 轮：后端新增 4 条、前端新增 6 条用例，首跑全红。后端 `DID NOT RAISE` ×3 + `assert (200 == 422)`（响应体里是 `探针执行失败：InvalidInput: 渠道没有默认端点…`）；其中日上限那条是在 `TZ=Asia/Shanghai` 下红的，印证了时区分析。前端 6 条的断言失败逐条对得上意见（`toast.success` 未调用、表单没关、别的能力的表单被关、按钮未禁用、`description` 丢失）。
- 正式评审第 3 轮：后端新增 1 条、前端新增 2 条用例，首跑全红。三步流程那条红的时候回的是 `409 version_conflict`（`current_version: 2`）；新建渠道那条提交体里是 `protocol_family: ""`；密钥段那条红在 `access-key: expected true to be false`。
- 第 4 轮：后端新增 7 个测试函数（其中 2 个是参数化的，共 15 个新用例），另有 2 条既有用例改了口径（`last4("ab")` 与 `find_secret_keys` 的路径清单），首跑 `16 failed`：密钥段 12 条全是 `assert False is True`（其中短密钥那条是 `assert 'ab' == '***'`），渠道名与工具标签两条抛 `渠道名不能为空、不能含空白` / `上游模型 / 音色 id 不能为空、不能含空白`，并发探活那条是 `只应放行一个，实际放行 4 个`；「seed 之后还能改」那条第一次红在夹具（没设 `JINA_TEST_KEY`），补上夹具后红在 `update_channel` 的 `invalid_name`。前端新增 2 条 DOM 用例，首跑 `2 failed`：预设那条 `expected 'https://api.360.cn/v1' to be 'https://ark.example/api/v3'`，默认开关那条 `expected false to be true`（`disabled`）；schema-form 那条是改口径（`x-api-key` 由「不命中」改为「命中」）。

## 批次 1b：物化层

> **状态**：已合入 main（PR #106，2026-12-09，`gh pr merge --rebase`，合入后 head `6ee147d2`）；合入前已 rebase 到批次 1a 之后的 main。处置见本节末「第 4 轮处置」与「合入」。
> **TL;DR**：
> - 做了什么：harness 侧的名册 overlay 挂点与对话模型的绑定级回退包裹层；库 → 运行时名册的物化层；名册时钟（lifespan 里 `yield` 之前 await 首版快照，之后每 3 秒对一次版本戳）；`/api/models` 与管理端名册状态带 `registry_source` 三态与失败原因；两条写入口守卫；管理页顶部摆出时钟状态。
> - 关键决策：快照整体成功或整体拒绝；首发构建失败显式降级（`yaml-degraded`）而不是启动失败；`MODEL_REGISTRY_SOURCE=yaml` 是回滚开关、不算故障；生图 / 生视频只在启动时物化，改完要重启。
> - 影响面：运行时名册从「只读 yaml」变成「读库」。合入并部署后默认生效；风险定级高。
> - 验证：行为级 6 条——真实 lifespan 下首个请求即命中库名册、写库后按真实 3 秒周期可见、首发失败自愈、读库后重建失败沿用上一份、`registry_source` 三态经 HTTP 可断言、「加一条对话模型 → 实际 run」端到端（进程内假上游）。付费 live 用例已写、**未执行**。

### 做法

**harness 挂点**（`packages/harness/deerflow/config/registry_overlay.py`、`config/app_config.py`、`models/factory.py`）

- 读侧唯一的入口是 `apply_overlay`，挂在 `get_app_config()` 的四条提前返回路径上；没注入 provider 时原样返回。harness 不 import app：实现由 app 层在 lifespan 里注入，停机时摘掉。
- 叠不叠加：`ContextVar`（`push_current_app_config`）**不叠加**——run 内冻结，在途 run 不受名册变更影响；测试注入的 custom 配置、文件重载路径、显式 `reload_app_config()` **叠加**。
- 读侧只读进程内的不可变快照，永不触库、永不 await；同一份（基线, 快照）只覆一次，返回同一个对象。
- 对话模型的绑定级回退是 `create_chat_model` 末尾的一行钩子（`wrap_with_fallback`）：这条绑定配了回退才包一层，否则原样返回。回退只在主模型还没吐出任何输出时触发、只走一跳（经回退用到的模型不再看它自己的回退，A→B→A 不成环）；已经开始输出的流不切换；取消不被吞掉；回退也失败时原样抛出。回退模型建不起来（目标停用、类路径失效）记 error，主模型照常运行；两端的工具线上形态不同（OpenAI chat 家族 ↔ 其它）时也不包装——带工具调用的参数转不过去（决定 44）。

**物化层**（`app/gateway/model_config/materialize.py`）

- `build_registry_snapshot` 把渠道 / 凭据 / 绑定折成不可变的 `RegistrySnapshot`（`version`、`models`、`fallbacks`、`video_gen`、`media_restart_pending`、`warnings`）。
- 对话模型名册：系统默认强制在 index 0（`models[0]` 是隐式默认的汇合点），其余按绑定优先级；渠道的 `sort_order` 不参与。条目 = 声明的字段 + 绑定自己存的参数 + `api_key` / `base_url`——`ModelConfig` 是 `extra="allow"`，没被 `create_chat_model` 排除的键都会上 wire，所以管理元数据一律不进条目（键集合守卫钉死）。
- 端点取值顺序：绑定参数里的 `base_url` → 渠道默认端点 → yaml 条目里的端点。
- 密钥取渠道启用中的凭据（env 引用解析 / 密文解密）；渠道一条凭据都没有时才回落到 yaml 条目的 key。
- 整体拒绝的（会让 yaml 加载也失败、或让 `models[0]` 语义变样）：从没 seed、没有系统默认、注册名重复、`mode_defaults` 指不到名册里的模型或档位不符、系统默认的密钥解析不出来。只影响自己那条的：其余绑定解析不出密钥 → 不进名册 + 一条提醒。其余引用点（`summarization.model_name` 等）沿用 yaml 下的口径：加载不拦、只提醒。
- 生图 / 生视频：折成 `VideoGenConfig` 上的字段（`SLOT_FIELDS` 与 provider registry 各分支读的属性逐项对齐，用例钉死）；`video_gen` 没启用时什么都不产出；同一个凭据字段被两条绑定写不同值时先到先得、后到的跳过并提醒；模型 id 由 provider 类写死的槽位，绑定的 `upstream_model` 不生效（不一致时提醒）。

**名册时钟**（`registry_clock.py`，`app.py` lifespan 接线）

- `start_registry_clock` 在 `yield` 之前 await：注入 overlay 与回退解析器 → await 首版快照 → 起轮询任务。lifespan 返回后第一个请求拿到的就是库名册，不依赖轮询时序。
- 之后每 3 秒只读一行 `model_registry_meta.registry_version`，变了才重建；重建成功原子替换引用，读侧要么看到整份旧的、要么看到整份新的。
- 构建失败不抛，**不选择「启动失败」**：从没成功过 → 显式进入 `yaml-degraded`、服务 yaml 基线；已有上一份 → 继续服务上一份。两种情况都把原因摆到管理页（`registry_error` / `registry_error_code`）。
- 失败分两类：基础设施抖动（库不可用）同一个版本戳下也接着试，直到恢复；数据性的失败同一版本戳下重试也是一样的结果，等下一次写再试。启动期的 seed 失败过（当时库不可用）由时钟补种。
- `MODEL_REGISTRY_SOURCE=yaml`：不起轮询、不叠 overlay，名册恒为 yaml 基线、不带 degraded 标记。没接 SQL 后端同理。不认识的值按 `db` 处理并告警。
- 生图 / 生视频沿用启动快照：lifespan 在构建 provider registry 之前叠一次 `video_gen_overrides()`；之后库里的相关改动与启动快照不一致时 `media_restart_pending=true`，管理页提示「待重启」，不做假装热生效。
- `stop_registry_clock` 对称停止：取消任务、清状态、摘掉 overlay 与回退解析器。

**写入口守卫**（`store.py`，批次 1a 之上的两条）

- 被引用的对话模型**改名**也拒绝（1a 只拦停用）：注册名是引用键，改名等于把引用点悬空。
- `mode_defaults` 把某模型设为某档默认时，不能把这一档从它的可选模式里拿掉。

**前端**

- 管理页顶部按名册状态渲染：读库中（约 3 秒生效）；读 yaml（回滚开关或没接数据库——文案从 1a 的「暂不作用于运行时」改为说明这一点）；降级红条带原因；读库正常但最近一次重建失败单独一条并带原因；生图 / 生视频待重启；物化时跳过了哪些绑定。
- 降级文案改成「修好下面的问题后保存一次即恢复；临时故障自动重试」——数据性的失败在同一版本戳下不会自动重试，原文案「后续会自动重试」对它不成立。

**配置说明**（`config.example.yaml`：只加注释，不改 schema，不递增 `config_version`）

- `models:` 上方的说明改成 1b 生效后的口径：本段降为出厂基线 + 兜底、运行时读库的节奏、运行时读 yaml 的四种情形（回滚开关 / 没接 SQL / 还没 seed / 首份构建失败）、生图 / 生视频待重启。

### 计划未覆盖的实现决定

33. **任何构建失败整份快照弃用**：不存在「物化了一半」的名册——运行时要么用完整的新名册、要么继续用上一份。
34. **首发构建失败显式降级，不选择「启动失败」**：模型配置是管理员要在界面里修的东西，启动即 raise 会把管理员锁在外面。
35. **失败分两类**：基础设施抖动（`build_failed` / `db_unavailable`）同一版本戳下接着试；数据性的失败（没有系统默认、引用悬空…）等下一次写再试，不反复刷同一条错误日志。
36. **`MODEL_REGISTRY_SOURCE=yaml` 与「没接 SQL 后端」都报 `yaml`、不报 `yaml-degraded`**：前者是部署方的显式回滚，后者是管理台本身不可用的部署形态，都不是故障。
37. **对话模型的顺序 = 系统默认在前，其余按绑定优先级；渠道的 `sort_order` 不参与**。渠道排序是给渠道列表看的；名册的顺序决定「隐式默认之后的备选次序」，跟着绑定走才与管理台里能力面板的上下移一致。
38. **yaml 条目的 `api_key` 只在渠道一条凭据都没有时回落**。渠道有凭据但解析不出来（env 未设置、主密钥换过）是故障，这时回落等于把配错的凭据悄悄换成旧的；seed 不复制 yaml 明文 key，这类模型升级后才不至于掉出可用名册。
39. **生图 / 生视频只在启动时物化**：`VideoGenConfig` 是一个网关一组 key / 端点，provider registry 在启动时折好；库里的相关改动之后只标记「待重启」，不做热生效。
40. **回退只走一跳、只在没吐出输出前触发**：与 LLM 错误处理中间件的口径一致（半截输出之后换模型，用户会看到拼接的答案）；互指不会成环。「吐出输出」按「是否已经向下游交出过带内容的东西」判：正文、工具调用片段、推理内容、**用量**任一出现之后出错就不切换。只有 role、没有正文的首帧不算——OpenAI 兼容接口的首帧几乎都是这样，用户什么都没看到，之后出错照样换回退模型（PR #106 评审第 3 轮改；此前按「任何分片」判，等于首帧一出回退就失效）。用量算输出的理由是账：Anthropic 系的首帧就带输入 token，切过去会把两边的用量并进同一条消息、多算一遍。判不了的分片按「已输出」处理（保守：宁可让既有的错误处理兜底，也不冒险拼接）。带工具调用时回退沿用主模型类转换后的工具形态，所以两端必须是同一种工具线上形态（决定 44）。
41. **overlay 的缓存按对象身份**（基线配置与快照都是 `is` 比较）：快照是不可变的、每次重建都是新对象，身份相同即内容相同，省掉逐条比对。
42. **「实际 run」的口径**：run 路径上的模型解析（`make_lead_agent` 读 overlay 之后的 `get_app_config()`）+ 真实 provider 客户端的真实 HTTP 调用 + 真实的 agent 图；工具与中间件打桩——它们与「名册从哪来」无关。
44. **回退两端的工具线上形态要一致**（PR #106 评审第 1 轮）：带工具调用的回退是把主模型 `bind_tools` 转好的参数**原样**交给回退模型，形态不同时回退侧解析不了工具。按「是否同属 OpenAI chat 家族（`BaseChatOpenAI` 的子类）」判，而不是按类相同判——360（`PatchedChatOpenAI`）回退到 DeepSeek（`PatchedChatDeepSeek`）是最常见的组合，两个类不同但形态相同。形态不同的回退：物化时不进快照、管理页点名提醒是哪两条；包裹层再用模型实例判一次兜底（类路径解析不出来时不拦——判不了就不替管理员下结论）。
45. **拿不到密钥时用进程内假上游守住同一条路径**：本机没有 `.env`、shell 里没有任何模型 API key、`config.yaml` 的 `$QIHU_API_KEY` 在本机解析不出来，付费 live 无法执行；不去翻密钥文件，改为写一条默认运行的端到端用例（只把上游换成假的），live 用例写好、opt-in。

### 与计划的偏差

- 计划写「其余条目按 `priority` / `sort_order` 排」：实现只按绑定优先级排，渠道的 `sort_order` 不参与名册顺序（决定 37）。
- 计划把「管理员加一条 LLM → 实际 run 走通」列为付费 live（`RUN_LIVE=1`）：用例已按此写（`tests/test_model_config_live.py`），合入时**没有执行**——本机没有任何被允许获取的密钥；同一路径另有假上游的端到端用例默认运行（决定 43）。**2026-12-09 已补跑**（第一次因思考型模型回话为空，改用例参数后通过），见「验收记录」的「付费 live 补跑」。
- 计划的「实际 run」没有界定范围：这里覆盖到「模型解析 + 真实客户端调用 + agent 图」，不经过线程 / 消息流的 HTTP 入口与完整中间件链（决定 42）。

### RED 清单（批次 1b）

- 物化层：首跑 3 红，其中 2 条是产品缺口——被跳过的绑定没有提醒；渠道有凭据但解不出来时错误地回落到 yaml 的 key——改完转绿；另 1 条是夹具没给凭据（用例改）。
- 名册时钟：用例与实现是同批写成、同批跑绿，没有留下逐条先红的证据。之后做变异检查发现一处用例缺口——「基础设施抖动盖住定论性错误」没人守——补的用例先红后修。
- 行为级三条（lifespan 下首个请求命中库名册 / 写库后可见 / 首发失败自愈）：首跑红在夹具——yaml 没带 `api_key`，系统默认解析不出凭据；引用了 `bootstrap.registry_status`（实际在 `registry_clock`）；测试 app 没挂 `/api/models` 路由——修夹具后转绿，没有红在产品行为上。
- 端到端用例（1b-⑥）：第一次红也是测试自己的问题——覆盖了 `deps.get_config`，路由读到的是没叠 overlay 的配置（6.02 秒内 `/api/models` 不见新模型）；去掉覆盖后转绿。随后做变异检查：把 run 改成要 seed 的那条模型，红在鉴权头（`Bearer seed-…` ≠ `Bearer sk-fake-…`）。

### 正式评审第 1 轮处置（PR #106，2026-12-09）

2 条意见，都是 `medium`，都成立、都改。

| 意见 | 位置 | 核实 | 处置 |
|---|---|---|---|
| 回退借主模型的 `bind_tools` 把工具参数转好再交给回退模型；回退目标只校验「同能力」，跨 provider（OpenAI 绑定回退到 Anthropic 系绑定）时回退侧解析不了工具 | `registry_overlay.py` `wrap_with_fallback` | 成立。这正是决定 40 里记为「不保证可用」的那条，当时只记了局限、没有拦 | 两端工具线上形态要一致（决定 44）：物化时不进快照并提醒，包裹层兜底。没有按意见限制「同渠道 / 同类」——360 回退到 DeepSeek 是最常见的组合，按类判会把它误杀 |
| 名册来源提示处在四层嵌套三元链里，这次又在链中间插了 JSX 子节点 | `console-model-config-form.tsx` `ModelConfigNotices` | 可读性成立；「违反项目不允许嵌套三元规则」不成立——仓库文档里没有这条规则 | 抽成 `SourceNotice`，四种状态各走一个提前返回；行为不变，该文件的 54 条 DOM 用例原样通过（第 1 轮处置表初稿误写成 52） |

**这一轮暴露的盲区**：决定 40 把「跨形态回退在带工具时不保证可用」当成已知局限记下了事，没有把它变成一条守卫。已知局限如果会让管理员配置 silently 失效，应当要么拦、要么在管理页说出来。

对应提交：`d0dbebc8`（回退的工具线上形态守卫）、`1088f2e1`（名册来源提示抽取）。

### 正式评审第 2 轮处置（PR #106，2026-12-09）

5 条意见：1 条 `medium` 行内、4 条 `low` 汇总到摘要。`medium` 改；`low` 里三条成本低的顺手改，一条记 backlog——本轮改动一次推完。

| 意见 | 位置 | 核实 | 处置 |
|---|---|---|---|
| 传给回退模型构建的 `kwargs` 是被主模型构建流程改过的字典（按主模型的能力摘掉了 `reasoning_effort` 等），回退侧静默丢掉调用方显式给的参数（`medium`） | `models/factory.py` `create_chat_model` | 成立 | 函数入口先留一份调用方的原始参数，回退用这一份：回退支不支持什么由回退自己决定。allow 给 `factory.py` 的口径是「一行钩子调用」，这里多了一行 `original_kwargs = dict(kwargs)`——钩子要的就是未改动的参数，属同一挂点，不动其余逻辑 |
| `functools.cache` 把解析失败的 `None` 永久缓存：类路径一时解析不出来（循环导入、模块暂时不可导入）就永远按「兼容」放行 | `registry_overlay.py` `_tool_wire_family_of_use` | 成立 | 只缓存解析成功的结果 |
| React Query 失败时保留上一次的 data：错误条与按旧快照渲染的「待重启 / 物化提醒」并排出现 | `console-model-config-form.tsx` `ModelConfigNotices` | 成立（DOM 用例复现了） | 读失败时不再采用旧快照，只留错误条 |
| `registry_error` 把基础设施异常的原文透给管理端点，可能带 SQL 片段与库地址 | `routers/admin_model_config.py`、`registry_clock.py` | 成立（仅管理员可见，定级 low 合理） | 管理页只回首行、截到 200 字；原文仍进日志。没有改成「只回 `error_code`」——管理员要靠这条原因在界面里修配置 |
| `materialize_warnings` 是后端拼好的中文句子，绕过 i18n | `console-model-config-form.tsx` | 成立，但不是本批能改的 | 与本控制台其余「网关返回的说明」同一取舍，代码里注明；改成结构化 `code + params` 记 `findings-backlog` |

### 正式评审第 3 轮处置（PR #106，2026-12-09）

7 条意见：3 条 `medium` 行内、4 条 `low` 汇总到摘要。`medium` 都成立、都改；`low` 按「第 3 轮起默认不修」批量记 backlog。

| 意见 | 位置 | 核实 | 处置 |
|---|---|---|---|
| 流式路径把「产出过分片」当成已输出：很多 provider 的首帧只有 role、没有正文，主模型随后出错就不切换了（同步 / 异步各一条） | `registry_overlay.py` `FallbackChatModel._stream` / `_astream` | 成立，且推翻的是决定 40 里有意做的保守取舍——当时只想到「不冒险拼接」，没算到 OpenAI 兼容接口的首帧几乎都是空正文 | 「已输出」改成看分片里有没有正文 / 工具调用片段 / 推理内容 / 用量；只有 role 的首帧不算。比建议多认了用量：Anthropic 系的首帧带输入 token，切过去会把两边用量并进同一条消息、多算一遍。判不了的分片按已输出处理。决定 40 已改写 |
| 数据性的构建失败后 `attempted_version` 记成当前版本戳，但基线取的是 yaml 热重载后的配置：管理员改 `config.yaml`（如把 `mode_defaults` 指回存在的模型）不会让版本戳变化，名册一直停在失败态，直到库里发生任意一次写入 | `registry_clock.py` `refresh_if_stale` | 成立 | 记下上一次构建对着哪一份生效配置；失败态下配置对象换了人（yaml 改过）就重建。只在失败态比较——健康时 yaml 热重载由 overlay 自己吸收，不必重建 |
| 「修好后再保存一次即恢复」的文案对基础设施抖动不成立；`registry_error_code` 在前端没有消费方 | `console-model-config-form.tsx`、`types.ts` | 成立 | 本 PR 不改，记 backlog：按 `registry_error_code` 区分「自动重试」与「要人工修」两种文案 |
| 主模型异常只记了类型名；回退也失败时主模型的 traceback 丢失 | `registry_overlay.py` `_switched` | 成立 | 记 backlog（`exc_info` 会把每次切换都变成一条带栈的 WARNING，要配采样再上） |
| 物化提醒与首次导入提醒两个渲染块结构重复 | `console-model-config-form.tsx` | 成立 | 记 backlog（抽 `WarningList`） |

**这一轮的教训**：决定 40 把「首帧只有 role」当成了要防的风险，其实它是常态。保守取舍也要对着真实接口的帧形态过一遍，不能只凭「保守总没错」。

对应提交：`7dd3c5c9`（首帧判定）、`30c1029e`（基线重试）。

### 第 4 轮处置（PR #106 推送后的自动重跑，2026-12-09）

第 3 轮的修复推送后评审自动重跑了一轮：12 条意见（1 条行内 + 11 条汇总），**全部是 `low`**。按「上限 3 轮、第 3 轮起只修 `high`、`low` 默认不修」的口径，这一轮不单独再推修复；五条标「随批次 2 修」的已在批次 2 兑现，其余记 `findings-backlog`。处置在 PR 上留了评论。

| 意见 | 核实 | 处置 |
|---|---|---|
| 绑定参数里的 `api_base` 没和 `base_url` 一起取出来，物化后两个端点键并存 | 成立：`LLMParams` 允许自由扩展，只拦 `name` / `model` / `api_key` | 批次 2 已修（`39d85a66`）：与 `base_url` 同等对待 |
| `RegistryBuildError` 把 pydantic 的 `ValidationError` 链在 `__cause__` 上，回显里带输入值 | 成立，目前是潜在隐患（没有调用点用 `exc_info` 记它） | 批次 2 已修（`39d85a66`）：断开异常链，消息里只有字段名与原因 |
| 回退模型先构建、后判工具形态兼容，还带着永不触发的 tracing 回调 | 成立 | 批次 2 已修（`48de97be`）：先判兼容再构建，回退不挂 tracing |
| `RegistrySnapshot.media_restart_pending` 运行时没人读，与 `registry_clock` 里的现算重复 | 成立 | 批次 2 已去掉（`39d85a66`） |
| `_carries_output` 对「每一帧都带 usage」的网关会判成已输出 | 成立为已知假设（命中下降，不误判） | 批次 2 已把假设写进注释（`48de97be`） |
| LLM 绑定的档位守卫对每一次更新都执行：既有不一致时这条绑定的任何编辑都被拦 | 成立 | 记 backlog |
| `materialize_warnings` 列表不截断 | 成立 | 记 backlog |
| `registry_error` 是后端拼的中文句子，混进英文 locale | 成立，与第 3 轮已记的同源 | 并入同一条 backlog |
| `registryQuery.isError` 与入参 `failed` 两种写法；四块横幅外壳重复 | 成立 | 并入「抽 `WarningList`」那条 backlog |
| `except (asyncio.CancelledError, Exception)` 等价裸 except | 成立 | 记 backlog |
| `_switched` 不带堆栈（行内） | 与第 3 轮汇总里的是同一个问题 | 已在那一轮回复并记 backlog |

### 合入（PR #106，2026-12-09）

CI 7 项全绿（`review / e2e-tests / frontend-unit-tests / lint-frontend / quick-checks / backend-unit-tests / perf-budgets`）后 `gh pr merge 106 --rebase`，合入后 main head `6ee147d2`；远程与本地分支 `model-config-1b-materialize` 已删。批次 2 的分支随后 rebase 到这个 head。

## 批次 2：360 adapter + 音色目录 + 媒体类型

> **状态**：已合入 main（PR #107，2026-12-09，rebase 合入，合入后 head `b8460cab`）；分支 `model-config-2-adapters` 从 main `6ee147d2` 开出。处置见本节各轮评审与「合入」。
> **TL;DR**：
> - 做了什么：360 四个 adapter（智搜 / 网页分析 / 流式语音合成 / 录音识别）与既有实现的包裹；能力分发（按优先级试两条）与按 adapter 探活；搜索 / 抓取 / 识别挂成 agent 工具；搜索 / 抓取 / 文档识别 / 语音识别四种媒体类型贯穿计价、成本页；音色目录出合并视图，渠道音色经 `tts_bridge` 合成并记账；兑现 PR #106 第 4 轮标「随批次 2 修」的五条。
> - 关键决策：TTS 不走分发（音色属于渠道，不跨渠道降级）；渠道音色不并进静态目录；工具类协议的探活只有「真实调用」一档、不写成本账本；名册取自库时才接管搜索 / 抓取；计价归因认不出就显式 unpriced。
> - 影响面：**没有配任何工具类绑定时行为与原来一致**；配了之后——名册取自库时 agent 的搜索 / 抓取改走名册（`tools:` 段的同名工具让位），识别工具挂载，上架的渠道音色进视频任务的选择器（音色工坊本期不接，见批次 2 的「与计划的偏差」）。
> - 验证：行为级——真实名册时钟周期下停用绑定后工具卸载 / 音色消失 / 再合成即失败；`httpx.MockTransport` 上逐协议断言请求构造与响应解析；变异 60 处全部被杀。**360 的真实上游一次都没打**（本机没有任何 360 凭据）。

### 做法

**adapter**（`model_config/adapters/`）

- `Adapter` 基类定五种能力的协议：`search` / `fetch` / `recognize` / `synthesize` / `transcribe`；每个 adapter 只依赖协议、不依赖渠道，按（协议族, 预设）登记（`registry.py`）。公共设施：超时、`_request` / `_stream_sse`、错误统一成 `AdapterError`（带 `status_code` 与 `retryable`）、`EmptyResult`（信封完整、输入里确实没有内容）。
- 360 四个：智搜 `GET /v2/mwebsearch`（裸 key + UA，`ref_prom` = 绑定的上游模型档位）；网页分析 `chat/completions` + browser 工具（固定提示词，读不到正文按失败交给下一条绑定——有损）；流式语音合成 `POST /v1/audio/stream_speech`（SSE、base64 分片、字级时间戳）；录音识别 `POST /v1/audios/generations`（本地文件走 `data:` URL——文档未写，待实测）。
- 既有实现包成 adapter（`legacy.py`）：DuckDuckGo 搜索、Jina / InfoQuest 抓取、火山 openspeech TTS——seed 出来的无密钥绑定走它们；openspeech 包裹用的仍是静态目录那一个客户端（它自己写账本，桥不再记一遍）。
- **智搜的响应信封官方没给 schema**：解析器容错地找「第一条像搜索结果的列表」；找不到结果列表、或条目里没有链接字段时按失败处理（502、可换下一条绑定）——不把「结构不认识」当成「没有结果」。实测后回填。

**能力分发**（`dispatch.py`、`materialize.py` 的分发段）

- 名册快照带能力分发段：启用的工具类绑定折成按优先级排好的 `DispatchTarget`（凭据是解密后的，不进 `repr`）；TTS 绑定的音色 id 在这一段就带出来。
- `dispatch.run(capability, call)`：同能力内最多试 2 条；`429` / `5xx` / 超时换下一条，其余 4xx 直接抛；每次尝试各写一行 `external_api_calls`（成功与失败都记，`method` 是字面量，量随能力记：搜索条数 / 页数 / 时长）；没有价目键的绑定不进账本。降级另发一条 `capability_fallback` run 事件（不在 run 上下文里时静默跳过）。
- **TTS 不走分发**：音色属于渠道，选了音色即选了渠道——合成在 `tts_bridge` 里只打那一条绑定，重试用尽即失败。

**探活**（`adapters/probing.py`、`probe.py`）

- 工具类协议族没有「不出钱的只读端点」可打：只登记「真实调用」一档，用绑定自己的凭据发一次最小调用（搜索 1 条、读一页、合成 1 个字、识别送一段 200ms 静音）。结论只进审计表与日志，**不写** `external_api_calls`；`connect` 档与渠道级（不带绑定）的探活显式拒绝（`probe_unsupported` / `tier_needs_binding`），不拿「连通 / 鉴权」的名义发计费请求。
- `openspeech_tts` 不登记探针：它包裹的火山客户端自己会写账本，探活不该在成本页留一行。
- 识别探针遇到 `EmptyResult`（信封完整、没识别出东西）算通过；估算花费按绑定的价目与这次最小调用的用量算，绑定不进账本就是 None（不猜）。
- 前端：保存后探活对非 LLM 能力固定走真实调用档并提示「会产生少量费用」，不再给「连通」按钮。

**工具挂载**（`model_config/tools.py`、`registry_overlay.py` 的 `registry_tools` 钩子、`deerflow/tools/tools.py`）

- 只有分发目标存在时才挂（即名册取自库且有启用的绑定）：yaml 模式（回滚）、名册 degraded、时钟没起，`tools:` 段照旧——搜索 / 抓取回到 DuckDuckGo + Jina，识别工具不挂载。
- 搜索 / 抓取沿用 yaml 时代那两个工具的名字与说明（提示词里的工具说明不变）；`tools:` 段里同名的工具在加载前让位，别的照常。「web 组却没有任何 web 工具」的兜底把名册供上的也算数。
- `transcribe_audio` / `ocr_document` 是内置工具（不随组过滤），只读工作区 / 上传 / 产物目录下的文件（先过目录清单，再过沙箱路径校验，然后查格式与大小），字节交给 adapter；每次调用经分发记一行账本。

**音色**（`orchestration/voices.py`、`_shared/voice_catalog.py`、`tts_bridge.py` 与消费方）

- 静态 `CURATED_VOICES` 仍是 4 条内置豆包音色（条数与键集合由既有用例钉着，**库音色不并进去**）；新增 `list_voices()` 给五键合并视图（`id` / `name` / `locale` / `gender` / `provider`），渠道音色的 `provider` 是 id 的前缀。
- 六个函数一起改：`visible_doubao_voice_ids()`（仍只管豆包那一段——`DOUBAO_TTS_ENABLED_SPEAKERS` / `DOUBAO_TTS_DEFAULT_SPEAKER` 不约束渠道音色）、`resolve_default_voice()`（豆包优先；豆包没配 key 且调用方带了开关时落到该语种优先级最高的上架渠道音色）、`ensure_voice_id_supported()`（渠道音色要绑定启用且上架；形状像渠道音色却查不到 = 绑定被停用，当场报清楚；完全陌生的 id 照旧不拦）、`get_catalog_voice()`、`_tts_concurrency()`（按绑定的 `concurrency` 参数，留空 3）、`list_voices()`。
- `edge` 与 `preset:` 保持停用，`ensure_voice_id_supported` 照旧抛 `RETIRED_VOICE_ERROR`。
- `tts_bridge.synthesize` 与 `orchestration.tts.synthesize` 同签名、同结果类型：渠道音色按音色 id 找到绑定的 adapter 发一次合成（429 / 5xx / 超时最多试 3 次，每次各记一行 `synthesize_sse`，provider 是绑定的价目键）；豆包与克隆原样转发。视频链三处合成入口由 `orchestration.tts` 换成桥。
- 计价归因（`routers/video_gen.py` `_cost_resolve_prices`）按绑定解析：渠道音色用它那条绑定的价目键与音色的上游 id，内置豆包是 `doubao_tts`，其余显式 unpriced——不再兜底进 `edge`。
- **ViMax 本期不支持渠道音色**（它的旁白合成 `narration_generator.py` 不在 allow、只认 `doubao:` / `clone:`）：试听、新建、改盘面、生成音频四个入口与 service 的两处门在付费前拒绝；`dialogue.py` 的音色池仍只取豆包，`/voices/default` 的 ViMax 分支不变。
- **音色工坊本期不接渠道音色**：工坊调用的生产路由（`routers/voice_twin_production.py`）用 `doubao:` 前缀判断云音色，试听的缓存路径与任务入口会把渠道音色当克隆音色去查库（404）；那个文件不在 allow 内。在它补上之前 `/preset-voices` 不列渠道音色（有用例钉着），工坊的选择器与两个 service 保持原样。

**媒体类型**

- `METHOD_TO_MEDIA_TYPE` 加 `web_search` → `search`、`web_fetch` → `fetch`、`recognize` → `ocr`、`transcribe` → `asr`；`media_pricing.py` 的 `VALID_UNITS` 补 `per_page` / `per_request`、`VALID_MEDIA_TYPES` 补四种类型；`media_pricing_resolver` 补两个单位分支；`test_media_constants.py` 的严格相等断言改新集合，AST 守卫从「按前缀挑」改成「按调用点收集」。
- 前端：三个成本面板的类型显示名收拢到 `core/console/media-types.ts`，外部调用面板补四个页签。单位在前端原样显示（没有单位标签表），不需要加 key。

**兑现 PR #106 第 4 轮「随批次 2 修」的五条**（`39d85a66`、`48de97be`）：绑定参数里的 `api_base` 与 `base_url` 同等对待；`RegistryBuildError` 不再链 pydantic 的 `ValidationError`（消息里只有字段名与原因）；回退先判工具形态兼容再构建、回退模型不挂 tracing；去掉没人读的 `RegistrySnapshot.media_restart_pending`；`_carries_output` 对「用量只在首尾帧」的假设写进注释。

提交：`1044ec3c`（快照能力分发段）、`856cd20a`（360 四个 adapter）、`741e2761`（分发 + 媒体类型）、`43e588ad` / `4cac65fe`（探活与前端探活档位）、`39d85a66` / `48de97be`（兑现第 4 轮五条）、`daef6ea7`（工具挂载）、`affce186` / `e526828b`（音色目录 / 桥 / 消费方）、`1a89ad9a` / `b4a8b287`（前端选择器）、`1c88ace6`（成本页媒体类型）、`60107cb7`（TTS 红线）、`ff1bb624`（识别工具守卫用例）、`21f784e8` / `a0c7d578`（全量门禁抓到的缺陷及其用例）、`6f621511`（changelog / plan / backlog）；评审第 1 轮：`a965036a`（adapter 三处）、`e28a2f8c`（工具让位不告警）、`9a18aa06`（死参数）、`814a17ae`（撤回工坊侧的渠道音色）、`cdf9eca0`（过滤条件内联）。

### 计划未覆盖的实现决定

46. **`upstream_model` 在工具类绑定上是「档位 / 音色 id」，不是模型名**：智搜的档位、TTS 的音色都写在这一列上，同一个账号可以按档位各建一条绑定、按档位建模型级的价。
47. **既有实现没有计量的组合不进账本**：seed 出来的 DuckDuckGo / Reader 绑定价目键为 None——它们的工具不回报用量，按次估一个数就是编的。
48. **渠道音色的 id 前缀 = 预设名**（渠道没填预设时用 `channel-<id 前 8 位>`）：与静态目录的 `doubao:` 前缀分开，看到前缀就知道音色属于哪条渠道；`provider` 字段允许非 doubao 值，但 `voice_catalog.py` 的 `VoiceProvider` Literal 不扩。
49. **`DispatchTarget` 不进 `repr` 的只有凭据**：其余字段照常，排障时能打印目标。
50. **探活只有「真实调用」一档，渠道级与 `connect` 档显式拒绝**：没有免费端点时不拿「连通 / 鉴权」的名义发计费请求；`openspeech_tts` 不登记探针。
51. **工具挂载规则**：分发目标只存在于取自库的快照里，所以「挂不挂」只看有没有目标——不另查 `registry_source()`；同名配置工具在加载前让位。
52. **豆包没配 key 时默认音色可以落到上架的渠道音色，但要调用方带开关**：`resolve_default_voice(lang, include_channel_voices=True)`——ViMax 那条路不带开关，它的旁白合成还不认渠道音色。
53. **形状像渠道音色却查不到的 id 在准入处就报**（`tts_bridge.looks_like_channel_voice`）：前缀是某个预设名或 `channel-`、又不是内置 / 克隆 / 退役的那几种 = 绑定被停用了，不等到了合成才报「不支持的音色」；完全陌生的 id 与原来一致。
54. **渠道音色只在视频链接入，音色工坊不列**（PR #107 评审第 1 轮改）：工坊的生产路由不在 allow 内、且只认 `doubao:` 前缀的云音色——列出来也试听不了、合成不了，不如不列。当初把「service 层能合成」当成了「工坊接上了」：用例只调到 service，没过 HTTP 路由。等 allow 补上生产路由再接（记 backlog）。
55. **成本页类型页签固定七个**（不按数据里出现过的类型动态出）：与原来的四个页签同一口径，只多不少。
56. **空结果是「调通了、没有内容」，不是上游故障**（PR #107 评审第 4 轮改）：`EmptyResult` 照样换下一条绑定（下一条绑定可能听得出、读得到），但分发层给它记一行 `success` + `empty: true`、不挂错误文案，计费用量（`pages` / `duration_ms`）随异常带出来照记——成本估算只认成功行，记成 error 会漏算这次真实计费的调用。试过的绑定**都**是空结果时，工具回的是空结果本身（搜索是 yaml 时代那句 `No results found`），不是「服务不可用」；混着真正的失败照旧报原因。
57. **DuckDuckGo 的「No results found」按空结果处理，不按空 `SearchResult` 返回**：既有工具把网络失败也吞成同一句话（`ddgs` 没装、搜索抛异常都回它），直连不通是常态——直接回空结果等于把「上游挂了」包装成「没有结果」，后面的绑定永远轮不到。

### 与计划的偏差

- 计划写「四处消费方改为取合并视图」：`orchestration/voices.py` 的 `CURATED_VOICES` 本身就是 `list_voices()` 的数据来源，保持不动；视频的 `/voices`、默认音色、试听与 ViMax 的 `dialogue.py` 三处已接；**音色工坊的 `/preset-voices` 没有接**——见下一条。
- **音色工坊的渠道音色缺 allow**：`routers/voice_twin_production.py` 的 `preview_voice`（试听缓存路径的归属校验）与 `_verify_voice`（脚本转音频、PPT 转视频的任务入口）都用 `is_doubao_voice_id` 判断云音色，渠道音色会被当成克隆音色去查库。初次提交时 `/preset-voices` 列了渠道音色、工坊侧的 service 也能合成，评审第 1 轮指出这条链在 HTTP 入口走不通；该文件不在 allow 内，故撤回工坊侧的改动，待补 allow 后再接。已报计划侧。**2026-12-09 结案**：用户确认声音分身 / 音色工坊不在项目范围内，这一处按范围豁免、不再接。
- 计划把「音色端到端：新增渠道 + 上架音色后，用户侧选择器可见、可作默认音色、合成走通（`RUN_LIVE=1`，最小 1 帧）」列为付费 live：合入时**没有执行**（本机没有 360 凭据）；同一路径的行为由进程内桩 adapter 的用例守住（真实管理端写库、真实名册时钟周期、真实路由与 service 分支），见「验收记录」。**2026-12-09 已用 DeepSeek 补跑**（`1 passed`），见「付费 live 补跑」。
- 计划的「2 个新单位标签」在前端没有落点：成本页对单位是原样显示 `per_*`（`per_request` / `per_page` 自然显示），没有单位标签表，故 i18n 只加了 4 个类型页签的 key。
- **「vimax 侧只列豆包音色」在前端没有做全**：后端的拒绝已经齐了，但 `video-gen-create-dialog.tsx` / `video-gen-detail-audio-settings.tsx` 调 `filterSupportedVoices` 时不带任务类型，这两个文件不在 allow 里——ViMax 任务的下拉里仍会列出渠道音色，选中后在试听 / 提交时被后端 422 拒绝并说明原因。已报给计划侧、待补 allow；登记 `findings-backlog`。**2026-12-09 结案**：用户确认 ViMax 任务不在项目范围内，这一处按范围豁免、不改。

### 全量门禁抓到的缺陷：桥转发时多带了调用方没传的参数

定向合跑全绿，全量 `make test` 红了 12 条（分布在 5 个文件：单帧重生、重生模式、任务级预览守卫、画面操作冲突、路由鉴权）。根因是桥给豆包 / 克隆转发时固定带上 `section_id=None` / `emotion=None`——视频链的大量既有用例与 conftest 的 `hermetic_tts` 都用**窄签名**的桩打在 `orchestration.tts.synthesize` 上，多一个关键字参数就 `TypeError`；有的表现为「配音在途」用例超时（桩没被调到，在途状态 never 出现）。service 的调用点早就按条件 kwargs 写（「None 不传——窄签名桩零变化」），桥没有照着做。

教训与 1b 那次同类：**「既有用例照常生效」这种兼容性承诺，只能靠全量来证**；按文件名筛出来的「相关套件」会漏掉所有间接打桩的用例。

处置：桥改成没传的可选参数不往下传（`21f784e8`，先补一条窄签名桩的用例复现红）；另一条是鉴权用例的任务替身缺 `task_type`，替身补齐（`a0c7d578`）。

### RED 清单（批次 2）

- 音色：用例与实现是同批写成、同批跑绿，第一次合跑 `5 failed, 21 passed`——其中 1 条是产品缺口（桥没有把 `section_id` / `emotion` 透传给 adapter，视频链按节并发的键就丢了），改完转绿；4 条是用例自己的问题（优先级 0 不合法、替身没把 payload 的音色传下去、停用后的断言写成了「准入抛错」而实现当时对查不到的 id 不拦）。最后那条断言反过来推着实现收紧：形状像渠道音色却查不到的 id 现在在准入处就报。
- 探活：`connect` 档的用例先红在 `probe_unsupported`（渠道级探活被拒）——设计就是如此，用例改成「渠道级拒绝 + 单元级真实调用档要绑定」。
- 工具挂载：变异核查有两处存活（挂载条件里多查了一次 `registry_source()`、停机用例没把 `capability_targets` 打桩）——去掉冗余判断、加强用例。
- 识别工具的两道前置守卫（目录清单、大小上限）：变异存活后补的用例——撤回任一处都转红。
- 桥转发多带参数：补的窄签名桩用例先红在 `TypeError: …narrow() got an unexpected keyword argument 'section_id'`，改完转绿；那 5 个文件 97 条合跑全过。

### 正式评审第 1 轮处置（PR #107，2026-12-09）

11 条意见（4 条行内 + 7 条汇总），全部 `low`。逐条核实：10 条成立并改，其中一条是功能缺口；1 条随工坊侧的撤回一并消失。

| 意见 | 位置 | 核实 | 处置 |
|---|---|---|---|
| SSE 的 `data` 不是合法 base64 时 `binascii.Error` 以原始形态穿出 HTTP 处理链，没有降级也没有统一错误信封 | `adapters/tts_360.py` | 成立 | 包成 `AdapterError(retryable=True)`（`a965036a`） |
| 渠道音色列进了音色工坊的选择器，但生产路由的试听缓存路径与任务入口只把 `doubao:` 当云音色，渠道音色 404——列出去的是用户选不了、也试听不了的音色 | `routers/voice_twin.py`、`voice_twin/production_service.py` | **成立，功能缺口**。缓存未命中时第一次试听能出声，第二次起 404；工坊自己的合成路由也先查库。当初的用例只调到 service 层 | 那个路由文件不在 allow 内：撤回工坊侧的渠道音色（`814a17ae`），记 backlog 并报计划侧 |
| 渠道音色在 `production_service` 里提前 return，绕过了 `_tts_semaphore` | `voice_twin/production_service.py` | 成立 | 随上一条撤回；接入工坊时按绑定的并发档位限流（已写进 backlog 条目） |
| `VoiceCloneService.synthesize` 的渠道分支是死代码（路由先 `repo.get_by_id`） | `voice_twin/service.py` | 成立 | 随撤回去掉 |
| Reader 的失败判定放宽成了 `startswith("Error")`，正文以 Error 开头的技术文档会被误判为失败 | `adapters/legacy.py` | 成立 | 与上游一致用 `"Error:"`（`a965036a`） |
| `adapters.build` 在 try 之外，没登记 adapter 时异常直接穿出探针 | `adapters/probing.py` | 成立（管理路由另有一层兜底，HTTP 上不是 500；函数级契约确实破了） | `build` 移进 try，回失败结论（`a965036a`） |
| 名册工具排在去重链最前，接管同名的内置 / MCP / ACP 工具时会刷「Duplicate tool name … check your config.yaml」的告警 | `deerflow/tools/tools.py` | 成立 | 让位不告警，注释改成与实际优先级一致（`e28a2f8c`） |
| `wrap_with_fallback` 的 `attach_tracing` 成了死参数 | `registry_overlay.py`、`models/factory.py` | 成立 | 删掉形参与 `factory` 那一行里的实参（`9a18aa06`） |
| `VOICE_PROVIDER_LABELS` 的 Proxy 兜底会把原型方法也变成字符串 | `core/voice-twin/types.ts` | 成立 | 随工坊侧的撤回一并移除；接入工坊时用普通对象 + 显式函数 |
| `isChannelVoice` 里再排除 doubao 是冗余条件 | `core/video-gen/voice-filtering.ts` | 成立 | 判断内联、去掉该导出（`cdf9eca0`） |

**这一轮的教训**：把「service 层的方法能处理」当成了「这条用户路径通了」。渠道音色在视频链是过了 HTTP 路由验的，在工坊只验了 service——差别就是这三条 404。以后凡是「某个入口开始接受新的 id 形态」，用例要从路由打进去。

### 正式评审第 2 轮处置（PR #107，2026-12-09）

6 条意见（1 条行内 `high` + 5 条汇总 `low`）。逐条核实：4 条成立并改，2 条婉拒并留痕。这一轮的 CI 七项全绿——`high` 是评审质量层抓到的，CI 拦不住。

| 意见 | 位置 | 核实 | 处置 |
|---|---|---|---|
| **[high]** 重试环只兜 `AdapterError`，火山 openspeech 走的 legacy adapter 不翻译客户端异常：`volcengine:` 渠道音色 429 / 5xx / 超时不重试，错误也不被包成 `TTSChannelError` | `adapters/legacy.py`、`tts_bridge.py` | **成立**。目录外的 speaker 以渠道音色上架后走桥，而 `DoubaoTTSHTTPError` / `RuntimeError` / 传输层异常原样穿出；原豆包路径有 tenacity 3 次（`_is_retryable_doubao_error`），这条路径一次都没有 | 在 legacy adapter 里翻成 `AdapterError`，重试口径与原路径一致：429 / 5xx / 传输层 / 超时值得再试，其余 4xx 与上游在 SSE 里报的错不试；客户端冒出来的其余异常也归一。先补 11 条翻译用例与 1 条桥层用例（`volcengine:` 音色 429 → 超时 → 成功，共 3 次）复现红（`6b9c77ec`） |
| `mediaTypeLabel` 每次调用重建 labels 对象，列表逐行渲染时反复分配 | `core/console/media-types.ts` | 成立 | 改成 `switch` 按需取值（`f81ad935`） |
| `data_url` 在字节与 URL 都为空时生成一个空音频的 `data:` URL 发给上游 | `adapters/base.py` | 成立 | 空输入当场抛 `AdapterError`，不发请求（先补用例，`f81ad935`） |
| `tts_360` 的 `speed=0.0` 被当成默认值静默丢弃 | `adapters/tts_360.py` | 成立（入口的 `tts_speed` 已限 0.5–2.0，HTTP 进不来；adapter 自己的契约上仍是坑） | 只有 `None` / 1.0 不下发，其余原样交给上游报参数错误（先补 4 条参数化用例，`f81ad935`） |
| 桥经模块属性访问 `orchestration.tts` 的私有成员 `_get_audio_duration` / `_words_to_srt` | `tts_bridge.py` | 成立；但 `video_gen/orchestration/tts.py` 不在本计划的 allow 内，不能在那边公开 | **婉拒**：记 backlog（把这两个函数公开），allow 外不顺手改 |
| `channel_voice_as_dict` 的 gender 对未知值默认 Female | `tts_bridge.py` | 不成立：性别取自绑定参数，写入时由 `TTSVoiceParams.gender: Literal["male", "female"]` 校验，未知值进不了库；渠道音色是本计划新增的形态，没有校验之前的存量 | **婉拒**（加中性值要连带改选择器的分组契约） |

**这一轮的教训**：包一个「既有客户端」的 adapter 也要守「adapter 只抛 `AdapterError`」——只验证了成功路径的参数透传，没验证它的失败形态能不能被上层的重试环接住。以后给既有实现写包裹层，失败路径按「上游的每一种异常类型各一条」补齐。

### 正式评审第 3 轮处置（PR #107，2026-12-09）

15 条意见（6 条行内 `medium` + 9 条汇总 `low`），没有 `high`。按约定第 3 轮起只有 `high` 必修；`medium` 逐条核实：5 条成立、成本低，当场修；1 条受 allow 限制婉拒。`low` 里 2 条顺手改、1 条不成立婉拒，其余 4 条记 backlog。

| 意见 | 位置 | 核实 | 处置 |
|---|---|---|---|
| **[medium]** 网页分析读不到正文抛 `AdapterError(502, retryable)`：账本里记一条并不存在的上游 502；探活把「模型回无正文」误判成失败 | `adapters/fetch_360.py` | 成立。补的探活用例先红在 `(200, False, 'fail')` | 改用 `EmptyResult`：上游调用是成功的、只是没有内容，仍交给下一条绑定（`4889ff92`） |
| **[medium]** DuckDuckGo 的 `ainvoke` 没有异常包裹，既有工具没吞干净的异常以原始形态穿出分发层：不记账、不降级 | `adapters/legacy.py` | 成立（模块文档承诺「adapter 只抛 `AdapterError`」，第 2 轮只补了火山那一条） | 包一层 `_invoke`：意外异常翻成可降级的 `AdapterError`（`be345d6a`） |
| **[medium]** Reader（Jina / InfoQuest）同上 | `adapters/legacy.py` | 成立（含延迟 import 失败） | 同上（`be345d6a`） |
| **[medium]** 没登记 adapter 的绑定会进分发目标（`reader_fetch` 是不限预设的组合），而 `dispatch.run` 的 `build()` 在 try 之外：不降级、不记账、原始异常穿出 | `dispatch.py` | 成立：`reader_fetch × qihu` 能建、能启用 | `build` 失败按「这一条绑定不可用」处理——换下一条、发降级事件、记 warning；只有这一条时能力不可用并带上原因（`be345d6a`） |
| **[medium]** `b64decode` 不加 `validate=True`，杂字符被静默丢弃、解成乱码拼进音频 | `adapters/tts_360.py` | 成立（`MP3A!` 现状直接解出字节） | 先去掉空白（有的上游折行）再严格校验（`4889ff92`） |
| **[medium]** `filterSupportedVoices` 不分任务类型，渠道音色出现在 ViMax 的下拉里，选中后才被后端拒 | `core/video-gen/voice-filtering.ts` | 成立；但两个 ViMax 调用点（`video-gen-create-dialog.tsx`、`video-gen-detail-audio-settings.tsx`）不在计划的 allow 内，只改这个函数没有人传参 | **婉拒**：已在 backlog，等计划侧决定是否扩 allow |
| `base.py` 的 `_EXCERPT = 300` 声明后从未生效（截断长度实际跟着 `probe._excerpt` 走） | `adapters/base.py` | 成立 | 删掉（`4889ff92`） |
| 360 识别的 `data: URL` 在事件循环里同步做 base64 与 JSON 序列化（工具允许 50MB 音频） | `adapters/asr_360.py` | 成立 | 记 backlog |
| 360 识别 / 智搜 / 网页分析只认 dict 形态的 `error`，字符串等形态会落进「结构不符」分支 | `adapters/asr_360.py`、`search_360.py`、`fetch_360.py` | 成立（容错面） | 记 backlog |
| `get_catalog_voice` 返回没上架的渠道音色 | `_shared/voice_catalog.py` | 成立；生产代码没有调用方 | 记 backlog |
| `_int` / `_float` 对 `nan` / `inf` 会抛裸异常 | `adapters/asr_360.py` | 成立 | 记 backlog |
| 智搜绑定参数里的 `count` 是非数值时抛裸 `ValueError` | `adapters/search_360.py` | 不成立：`Search360Params.count: int` 在写入时校验，非数值进不了库 | **婉拒** |
| `filterSupportedVoices` 的「上架与否由后端保证」前提没写明 | `core/video-gen/voice-filtering.ts` | 成立 | 注释写明前提，以及「列表拿到之后绑定被停用」的窗口（`4889ff92`） |

### 正式评审第 4 轮处置（PR #107，2026-12-09）

12 条意见（4 条行内：1 条 `high` + 3 条 `medium`；8 条汇总 `low`）。上一轮推送后的 CI 七项全绿——`high` 同样是评审质量层抓到的。逐条核实：`high` 与 3 条 `medium` 全部成立并改；`low` 里 3 条成立、成本低、当场改，2 条不成立婉拒，3 条记 backlog（其中 1 条当场改过、被既有用例拦下后撤回）。

| 意见 | 位置 | 核实 | 处置 |
|---|---|---|---|
| **[high]** SSE 的 `code` 按数字严格比较：360 网关会把成功码下发成 `"0"` 或空串，成功事件落进「语音合成返回错误」且不可重试——整条绑定恒定不可用 | `adapters/tts_360.py` | **成立**。补的 5 条成功形态用例先红在 `语音合成返回错误 0：OK` / `错误 ：OK` / `错误 20000000：OK` | 与豆包客户端同一套归一化：去空白后 `None` / `""` / `"0"` / `"20000000"` 算成功，其余照旧报错并把码带出来（`1bc38eff`） |
| **[medium]** DuckDuckGo「确实没有结果」也回 `{"error": "No results found"}`，被一律抛成可重试失败：工具的空结果分支走不到、正常空结果被当故障、没有下一条绑定时用户看到「服务不可用」 | `adapters/legacy.py`、`tools.py` | 成立。但**没有采纳「返回空 `SearchResult`」的写法**：既有工具把网络失败也吞成同一句话（`ddgs` 没装、`DDGS.text` 抛异常都回它），DDG 直连不通是常态——直接回空结果，后面的 360 智搜永远轮不到 | 「No results found」抛 `EmptyResult`：仍是「调通了、没有内容」，照样换下一条绑定。试过的绑定**都**是空结果时，四个工具分别回「No results found」（yaml 时代同一句、同一形状）/ 页面没读到正文 / 没有识别出任何内容 / 没有识别出任何文字，不再说「服务不可用」；混着真正的失败照旧报原因（`e5720b5d`） |
| **[medium]** `EmptyResult` 是 `AdapterError` 的子类：成功且计费的调用（静音识别、没读到正文）在账本里落成 `status="error"` + 错误文案，与探针「算调通」的口径不一致，这次调用的用量也没记 | `dispatch.py` | 成立。成本估算只认成功行（`evaluate_media_call`），记成 error 还会漏算这次的花费 | 分发层单独接 `EmptyResult`：记一行 `success` + `empty: true`，不挂错误文案；`EmptyResult` 带上 `pages` / `duration_ms`，账本按它记用量；仍换下一条绑定、降级事件照发。**没有用建议的 `status="empty"`**：成本层不认这个状态，等于继续漏算，而改共享的成本层不在本计划范围（`e5720b5d`） |
| **[medium]** `_dispatch_target` 对 `upstream_model` 一处 `.get()`、一处直接下标，TTS 绑定缺该字段时 `KeyError` 穿出探针 | `adapters/probing.py` | 成立（路由层建不出缺字段的绑定；函数级契约确实破了） | 改成 `binding.get("upstream_model") or ""`（`e5720b5d`） |
| `asr_360` 的 `request.model_name: bigmodel` 疑似从智谱适配器复制残留 | `adapters/asr_360.py` | 不成立：360 官方 OpenAPI「字节语音识别」示例原样如此（核对过存档文档） | 注释写明出处与「作用、是否必填待实测」（`6e21075a`） |
| `doubao_ready=bool(_visible_doubao_voice_ids())` 在白名单非空但没配 key 时把合成不了的豆包音色列为可用 | `routers/video_gen.py` | 不成立：`_visible_doubao_voice_ids()` 没配 key 直接返回空集 | **婉拒** |
| `ensure_vimax_allows_voice` 的 `if task_type == "vimax"` 包裹分散在各入口 | `routers/video_gen.py`、`video_gen/service.py` | 成立（维持性） | 记 backlog |
| env 指定 speaker 命中可见目录时不看 key，与下面那个分支的口径不一致 | `video_gen/orchestration/voices.py` | 成立；但现行为被 4 条既有用例钉着（含 `/voices/default` 端点用例），改它是行为变更 | 当场改过一版，全量测试抓到 4 条既有用例转红——**撤回**、记 backlog |
| 管理页对 image / video / `openspeech_tts` 也提示「探活是真实调用、会产生费用」，而这几类没有登记探针 | `console-capabilities-panel.tsx` | 成立 | 记 backlog（应由后端在表单元信息里下发「该族登记了探针」，不在前端硬编码名单） |
| 分发段的端点键（`base_url` / `api_base`）留在 `DispatchTarget.params` 里 | `materialize.py` | 成立（现在无害；与对话模型那条路径口径不一致） | 与对话模型同口径从参数里取走；探针的 `_dispatch_target` 一并对齐（`5eaa2e68`） |
| 免费绑定显式填了价目键时，管理页按「免费」直接算已定价 | `store.py` | 成立 | 没显式填价目键才走「不进账本」的短路（`6e21075a`） |
| `tts_bridge` 的 `adapters.build` 在 try 之外 | `tts_bridge.py` | 成立（物化层已滤掉没登记 adapter 的绑定，实际走不到；契约上该一致） | 翻成 `TTSChannelError`，不记账（`6e21075a`） |

**这一轮的两点记录**：

- 「评审给的做法」与「要解决的问题」要分开看。DDG 那条评审建议直接返回空结果，按它改能消掉降级事件与一次下一条绑定的调用，但 DDG 在国内直连不通时既有工具回的也是同一句「No results found」——那样改等于把「上游挂了」包装成「没有结果」，后面的绑定永远轮不到。改抛 `EmptyResult` 保住了回退，再用工具层的「试过的都是空结果」消掉「服务不可用」这句误导。账本那条同理：评审建议的 `status="empty"` 在共享的成本层里不是成功状态，这次真实计费的调用仍会被漏算。
- 一条 `low` 改了又撤回：「env 指定的 speaker 不看 key」确实与下一个分支不一致，定向用例也写绿了，但全量测试有 4 条既有用例（含端点用例）钉着现行为。被钉住的行为不改——口径要连用例一起定，先记 backlog。

本轮 RED（24 条新用例；其中 18 条先红后绿，6 条是守卫——改前改后都绿，钉住不该变的行为）：

- 成功码 5 条：先红在 `语音合成返回错误 0：OK`（`"0"`、`""`、空白、`20000000`）。另 3 条失败码用例是守卫（字符串形态的 `"500"` 改前改后都照常报错）
- DDG 2 条：先红在抛的是 `AdapterError: 搜索失败：No results found` 而不是 `EmptyResult`。「其它错误文案仍是可降级失败」那条是守卫
- 工具层 4 条：先红在 `JSONDecodeError`（「服务不可用」那句不是 JSON）、`Error: 抓取服务不可用：…`、`EmptyResult.__init__() got an unexpected keyword argument`（静音与空白文档两条）。「空结果之后换下一条、下一条真失败照旧报原因」那条是守卫
- 分发 4 条：先红在同一个 `TypeError`；修掉构造参数后有一条红在事件断言——用例自己把四元组写成了三元组
- 探针 1 条：先红在 `KeyError: 'upstream_model'`
- low 的 3 条：先红在端点键留在参数里（`params` 多出 `base_url` / `api_base`）、`AdapterError: … 调用尚未接入。` 以原始形态穿出合成入口、免费绑定 + 显式价目键被算成已定价（这条第一版红在自己的 `UNIQUE constraint failed`——同一渠道下 `upstream_model` 重复，用例自己的错）

### 正式评审第 5 轮处置（PR #107，2026-12-09）

上一轮推送后的 CI 七项全绿、可合并；评审又报 7 条（2 条行内 `medium` + 5 条汇总 `low`），没有 `high`。按约定这一轮起只有 `high` 必修。两条 `medium` 都成立、各是两行的改动，当场修掉再合——不带着已知缺陷合入。`low` 里 1 条写明口径，其余 4 条记 backlog。

| 意见 | 位置 | 核实 | 处置 |
|---|---|---|---|
| **[medium]** 探活的 `EmptyResult` 分支对所有能力一律回填「200 毫秒静音」：网页分析的价目是 `per_page`，只读 `page` 键，估不出花费；而 `EmptyResult` 已经带着 `pages` / `duration_ms` | `adapters/probing.py` | 成立。第 4 轮给 `EmptyResult` 加了计费用量，探针没跟着取。补的用例先红在 `assert None == 0.01` | 用量取异常带出来的：有 `pages` 按页，否则按 `duration_ms`（没有才退回静音时长）（c30bc390） |
| **[medium]** 音色 id 冲突检测以绑定的显示名作键，而显示名在库里不唯一：两条同名绑定（两个渠道、同一个预设、同一个音色）会以为是自己而双双进分发段，`channel_voice_target` 只能命中其中一条，另一条被静默吞掉 | `materialize.py` | 成立。补的同名用例先红在两条都进了分发目标 | 改按绑定 id 判重，提醒里仍点名并带上先占住那条的 id（872cf35f） |
| 360 智搜回空列表直接当成功，不换下一条绑定，与 DuckDuckGo 的空结果语义不一致 | `adapters/search_360.py` | 成立，是有意的：一家真搜索引擎回了空列表就是没有结果；DuckDuckGo 那句里混着网络失败才要换 | 模块文档写明差异（0b05c966） |
| 付费探活提示没和「保存后探活」开关联动 | `console-capabilities-panel.tsx` | 成立 | 记 backlog（与第 4 轮那条同源） |
| 页签类型用类型断言收窄 | `console-external-calls-panel.tsx` | 成立（维持性） | 记 backlog |
| `EmptyResult` 分支无条件换绑定，靠的是构造函数把 `retryable` 置真 | `dispatch.py` | 成立（维持性） | 记 backlog |
| 不可重试的 `AdapterError` 直接抛，前面积累的 `failures` 丢了 | `dispatch.py` | 成立（维持性） | 记 backlog |

本轮 RED（2 条新用例）：同名绑定那条先红在 `assert [两条绑定 id] == [一条]`；网页分析回「无正文」的探活估花费先红在 `assert None == 0.01`。第三处是 `search_360` 的文档说明，不需要用例。

### 合入（PR #107，2026-12-09）

六个 head、六轮评审后合入。约定内的三轮共 32 条意见：1 条 `high` 与 5 条 `medium` 成立并改、1 条 `medium` 受 allow 限制婉拒；`low` 15 条当场改、3 条不成立婉拒、其余登记 backlog。上限外的第 4–6 轮只有 `high` 必修：第 4 轮的 1 条 `high`（360 合成把字符串形态的成功码当成了错误）与 3 条 `medium` 当场改，1 条 `low` 改了又被既有用例拦下、撤回记 backlog；第 5 轮的 2 条 `medium` 当场改；第 6 轮没有 `high`，那条 `medium` 与第 4 轮撤回的是同一处，维持撤回，7 条 `low` 登记在后续批次的 backlog 里。最后一个 head `ac41d061` 的 CI 七项全绿（`review / e2e-tests / frontend-unit-tests / lint-frontend / quick-checks / backend-unit-tests / perf-budgets`），`gh pr merge 107 --rebase`，合入后 main head `b8460cab`（与分支 head 的树一致）；远程与本地分支 `model-config-2-adapters` 已删。批次 3 的分支随后 rebase 到这个 head。

## 批次 3：DeepSeek adapter（搜索 / 抓取 / 文档识别 / 语音合成 / 语音识别）

> 分支 `model-config-3-deepseek`（从批次 2 分支开出；批次 2 合入后 rebase 到 main `b8460cab`）。已合入——PR #108，合入后 main head `75bddef4`。

### 做法

- **协议族与组合**：新增协议族 `stream_tts`（流式音频 TTS）与预设 `deepseek`（Bearer，与对话模型同一把 key，建议 env `DEEPSEEK_API_KEY`）；五个组合各带自己的价目键（`deepseek_search` / `deepseek_fetch` / `deepseek_ocr` / `deepseek_asr` / `deepseek_tts`）和给管理员看的说明（「无时间戳 / 无语速 / 单段 120 秒」就写在这里，由绑定表单显示）。
- **参数 schema**：`SearchDeepSeekParams`（条数上限、是否要页面正文）、`OcrDeepSeekParams`（识别模式两档）、`TTSDeepSeekVoiceParams`（语种 / 性别 / 并发 / 传输）。
- **公共底座**（`adapters/base.py`）：`_request` 支持 multipart；`_stream_bytes` 读整段流式响应体；`_error_object`（HTTP 200 的 body 里的错误对象）；`retryable_status`（408 也算值得再试）；`Speech.billable_chars`。
- **本地媒体处理**（`adapters/media.py`，新）：WAV 头解析（流式文件的占位长度按实际字节算）、PCM 包成 WAV、经 ffmpeg 管道归一与换容器——输入输出都走管道不落盘，跑在专用线程池；归一输出封顶 125 秒；格式名只认 `[a-z0-9]{2,8}`（它会成为 ffmpeg 的一个参数）。
- **五个 adapter**：
  - `search_deepseek.py`：`POST /v1/tools/search`。`upstream_model` 只是显示名；条目内容取 `summary`，没有再退 `snippet`；绑定参数 `need_content` 打开才要正文；没有链接的条目丢掉；查询词超 128 字符在发请求之前拒——这是这条渠道的上限，值得换下一条绑定（各搜索渠道的上限并不相同）。HTTP 200 之后 body 里的错误对象按临时故障标记决定换不换绑定（与抓取 / 文档识别 / 语音识别同一份标记，第 2 轮评审后补齐）。
  - `fetch_deepseek.py`：`POST /v1/tools/fetch`。标题以一级标题放在正文前面（正文自己以标题开头时不重复加）；与 Reader 系同一个 4096 字符上限；**404 算「这个实现没拿到可用内容」**，交给下一条绑定；200 却没有正文是空结果（按一页记账），同样交给下一条绑定。
  - `ocr_deepseek.py`：multipart——`purpose` 两档必填，`file` 带文件名，后缀 → MIME 写死在表里（不交给 `mimetypes` 按平台猜）。版面模式的引用标记只去壳、留下被引用的字，坐标标记整段去掉；`finish_reason == "length"` 的页尾注明被截断；HTTP 200 之后的失败在 body 的 `error` 对象里，超时类的才换绑定。
  - `tts_deepseek.py`：`POST /v1/tools/tts`（REST，默认）或 WebSocket（绑定参数 `transport: ws`）。按上游口径的计费字符数超过 10000 在发请求之前拒；没有语速参数、不返回时间戳；只出 wav / pcm，要 mp3 时在网关里转码。REST 的截断判定按「滤掉 markdown 之后的音节数对不对得上时长」算（上游默认先滤再读）。
  - `asr_deepseek.py`：multipart 整段上传。本来就是 16 位 PCM WAV（8000–48000 Hz，单 / 双声道）的原样上传，别的（mp3 / m4a / 视频 / 非 PCM 的 WAV）先归一成 16 kHz 单声道 PCM WAV；超 120 秒 / 8 MiB 按「这条渠道的上限」抛出（值得换下一条绑定）；空文字是 `EmptyResult`，带上时长——信封里的，没有就用送出去那段音频自己的（上传前量过）。
- **探活**：四个协议族（`json_fetch` / `multipart_ocr` / `multipart_asr` / `stream_tts`）登记探针；文档识别送一张现渲染的小图；TTS 探针按上游的计费字符估花费；上游回空结果时，按这个能力最小调用自带的那一份用量估（静音 200 毫秒、一张图、一页）。
- **工具**：`ocr_document` 的后缀清单补上 Word / PPT / GIF（这家渠道收的格式），说明文字同步。
- **账本**：渠道音色的 `char_count` 取 `Speech.billable_chars`——上游有自己的计费口径就用它的。
- **前端**：成本页的 provider 显示名补齐（DeepSeek 五个键；顺带补上批次 2 漏掉的 `qihu_search` / `qihu_fetch` / `qihu_asr`）；绑定表单把所选组合的说明逐条列出来。
- **opt-in live 用例**：`tests/test_model_config_live_deepseek.py`（`RUN_LIVE=1` + `MC_LIVE_DEEPSEEK_API_KEY`，七个用例）——2026-12-09 已执行（`7 passed`），实际约 ¥0.032（合成是 4 段，不是估的 3 段），见「验收记录」的「付费 live 补跑」。

### 计划未覆盖的实现决定

58. **协议族命名 `stream_tts`**：计划的能力表没有给 DeepSeek TTS 列协议族，只有清单里一句「REST + WS 流式」；它与 360 的 `sse_tts`（SSE + base64 分片）是两种线上形态，各立一族。
59. **REST 默认、WS 可选**：WS 只在两种场景有价值——要显式的结束事件（REST 没有，流被掐断只能靠时长推断），或经代理出网时 HTTP 流式响应被中途截断。它多一个依赖（`websockets` 目前只是 `uv.lock` 里的传递依赖），所以不设为默认。
60. **REST 的截断检测是启发式**：上游文档写明「合成中途失败表现为响应提前结束」且没有错误帧。这里粗估文字的音节数（汉字一个一拍、假名半拍、拉丁字母三个折一拍），每秒超过 8 拍视为不可能——只拦「明显不够长」的截断（100 个字的音频只有 0.3 秒这种），拦不住小半段的丢失。宁可漏判，不把好音频判坏。音节数按**滤掉 markdown 之后**的文字估：上游默认先滤再读，链接里的地址不会被读出来，按原文估会把带几十条链接的完整音频判坏（本地评审抓到，见下）。
61. **「上游模型是不是显示名」从按能力改成按组合**（`Combo.model_is_label`）：360 的识别绑定要按模型 id 查价，DeepSeek 的识别绑定没有模型档位——同一个能力下两种口径。
62. **fetch 的 404 算可换绑定**：这条上游的 404 语义是「没拿到可用内容」，换 Reader 可能就读得到；403（安全策略）不绕。
63. **归一化输出封顶 125 秒**：几小时的录音不会把整段 PCM 灌进内存；封顶值比最严的上限略大，超限的录音转码后仍然超限，时长校验照样拦得住。
64. **成本账本记上游实际计费的字符数**：DeepSeek 中文一个字算两个计费字符，按原文长度记会少记一半；没有单独口径的渠道照旧按原文长度。
65. **`TTSDeepSeekVoiceParams` 不复用 `TTSVoiceParams`**：后者的 `speed_ratio` / `model` 在这条上游上不生效，摆在表单里会让人以为能调。
66. **空结果带上计费用量**（随批次 2 第 4 轮的 `EmptyResult` 口径，rebase 之后补齐）：抓取拿到 200 却没有正文、文档识别出的每一页都没有文字、识别回空文字，都是「上游调用成功、也计费，只是没有内容」——照样换下一条绑定，账本记一行成功并标 `empty`，用量分别是 1 页、处理过的页数（`page_count` 可读就用它）、信封里的时长（没有就用送出去那段音频自己的时长——上传前量过，不是猜的）。探活不读异常上的用量：每个能力的最小调用自带一份（与探针送出去的一致），空结果按它估。
67. **DeepSeek 搜索回空列表是确定性答复，直接回空结果，不换下一条绑定**：与 DuckDuckGo 的「No results found」不同——那句里混着网络失败，分不开只能往下换；一家真搜索引擎回了空列表就是没有结果。再往下换只会多等一次下一条绑定的超时（DDG 是 30 秒），答案还是「No results found」。

### 与计划的偏差

- 清单 325 写的是「REST + WS 流式」：两种都实现了，但 WS 不是默认，而且**没有真连过上游**（只有打桩测试），见「未验证」。
- DeepSeek TTS 没有语速参数：任务上的语速对它不生效。按计划做的是「前端显式提示」，没有做变速补偿（`ffmpeg atempo` 可补，未做）。
- 标签型组合的「上游模型」一栏在表单里仍是必填：管理员要自己填一个显示名（组合说明里写了），没有做默认值。

### RED 清单（批次 3）

- 五个 adapter 的用例先红在 `ModuleNotFoundError`（模块尚不存在）。
- **测试抓到两个真缺陷**：OCR 的引用标记把被引用的文字一起删掉了（期望 `第一页\n图 1`，实际 `第一页\n\n`）；转码参数 `-f mp3` 排在输出地址之后——一条没打算走真 ffmpeg 的用例默认要 mp3，意外当了探针，真 ffmpeg 直接报 `At least one output file must be specified`。
- 真 ffmpeg 的行为级用例反过来校准了实现：管道输出的 WAV 头里长度是占位值（`RIFF\xff\xff\xff\xff`）、`fmt ` 与 `data ` 之间有 `LIST` 块、mp3 往返多出约 80 毫秒的编码器垫片——WAV 头解析按这些事实写。
- 探活的四个协议族先红在 `probe_unsupported: 协议族 'json_fetch' 的探针尚未接入`；文档后缀先红在 `Unsupported file format: .pptx`；计费字符先红在 `assert [7, 7] == [14, 7]`。
- 前端两条先红：标签原样显示（`expected 'qihu_search' not to be 'qihu_search'`）、说明块不存在（`expected [] to deeply equal [...]`）。
- 写用例时自己的两处错（实现没错，改的是用例）：以为 `need_content: "yes"` 会被拒（pydantic 宽松模式接受）、以为多余的 `speed_ratio` 会被拒（参数 schema 有意允许自由扩展）。
- **全量测试抓到一条陈旧断言**：`test_admin_model_config_router.py::test_forms_export_schema_and_enums` 拿 `multipart_ocr` 当「没登记 adapter 的协议族」的例子（批次 2 时是对的），批次 3 给它接上了 adapter——例子换成还没接的 `ws_asr`（批次 4 接上时再换）。定向套件全绿、全量才红：这条断言所在的文件不在批次 3 的定向清单里。
- **rebase 到批次 2 第 4 轮处置之后**（`EmptyResult` 多了 `pages` / `duration_ms`，分发层把空结果记成成功）：DeepSeek 抓取的空页面先红在抛的是 `AdapterError: 网页抓取没有返回正文。`；空白文档的三条先红在 `assert None == 1`（`.pages`）；静音先红在 `assert None == 200`（`.duration_ms`）；探针那条一开始写错了方向——让上游回一个与送出去的音频不符的 150 毫秒、要求估花费跟着它走。探针送出去的就是 200 毫秒静音，真实上游回的时长只会与它相同，那段「优先取异常带出来的用量」实际走不到：撤掉代码，换成「信封里没带时长也按送出去的 200 毫秒估」这条用例（它钉的是空结果的估花费不依赖异常上带没带用量）。「信封里没有时长就不猜」那条是适配器层的守卫。rebase 本身冲突两处：工具层用例（批次 2 把识别用例抽成了 `_only_ocr`，批次 3 又加了 `_ocr_target` 与全格式用例）两份都留；changelog 与 backlog 两边各自追加的内容也都留。
- **本地评审处置**（见下）：7 条断言先红——链接那条红在 `语音合成的音频流提前结束（只有 13000 毫秒，这段文字至少要读 220 秒）。`；原始 PCM 三条分别红在 `语音合成返回的不是 WAV 音频：…`、`ffmpeg 转码失败：quested output format 'pcm' is not known.` 与错误体的提示语；WS 时长那条红在 `assert 600.0 >= (30 * 60)`；识别两条红在 `assert None == 200`。「信封里没有时长就不猜」「不可用的时长留空」两条旧用例随口径一起改写（不是实现退步）。

### 本地评审处置（draft PR 期间，PR #108，2026-12-09）

PR 先开 draft，转正式之前请一个只读的评审方按接口契约、计费 / 探活语义与安全面过了一遍 diff：7 条发现，4 条成立已改、3 条不改并说明。都先红后绿，记在上面的 RED 清单里。

- **成立已改**
  1. **截断判定把完整的音频判坏**：REST 的截断检测按原文估音节数，而上游默认先滤掉 markdown 再朗读——一段带几十条链接的文字被判成「至少要读 220 秒」，13 秒的完整音频被当成被掐断。这是可换绑定的失败：桥会重试三次、每次都计费，最后整段配音失败。改成按滤掉链接 / 图片之后的文字估（整条去掉，按「读出来的最少」算），与决定 60 的目标一致。
  2. **要原始 PCM 时会跑出一句难排查的报错**：`convert_audio(wav, "pcm")` 把 `pcm` 当 ffmpeg 的封装格式名，而那里叫 `s16le`。这条上游自己就能出原始 PCM：改成直接向它要，不过 ffmpeg；200 里回了 JSON / 文本不当成音频交出去；WS 那边调用方要 pcm 就原样给、不包 WAV 头。当前没有调用方会要 pcm（视频链落盘是 mp3），属于潜伏缺陷。
  3. **识别信封没带时长时这一笔估不出花费**：空结果的用量留空，账本那一行只有 `empty`。计费按音频时长，而送出去那段音频的时长上传前就量过：改成信封里的时长缺了或不可用时用它（决定 66 相应改写）。
  4. **WS 总时长上限比上游短**：600 秒，上游单次 / 单会话允许 30 分钟音频——最长的那段合法文本在 WS 上必然超时。改成 1800 秒。
- **不改并说明**
  5. 文档识别 / 语音识别在 HTTP 200 的 body 里回的 `gateway_timeout_error` 被标成可换绑定，官方文档把它列在「不可重试」里。——「不可重试」说的是别对同一家重发。分发层每条绑定只试一次，`retryable` 在这里的含义是「换下一条绑定」，与计划的「超时降级」一致（HTTP 504 同样换绑定）。不改。
  6. 抓取的 HTTP 404 可换绑定：原决定 62，维持。
  7. `billable_chars` 对非中英文字符的近似口径：上游对韩文 / emoji 怎么计费文档没写，维持近似，实测后回填。

### 正式评审第 1 轮处置（PR #108，2026-12-09）

第 1 个 head `7e4df6a6` 的评审给了两条意见：

- **`bug · medium` 成立已改**：语音合成 WS 传输里 `from websockets.exceptions import …` 写在 `try` 外面——`websockets` 只是 `uv.lock` 里的传递依赖，网关里没装时这里是 `ImportError`，以原始形态穿出桥的重试环。把 import 挪进 `try`，单独归一成不可换绑定的 `AdapterError`（「网关里没有安装 websockets」：环境缺依赖，重试、换绑定都不会好；REST 传输不受影响）。
- **`documentation · low` 改一半**：成本页英文标签 `DeepSeek Fetch` 与中文「DeepSeek 网页抓取」语义不完全一致，改成 `DeepSeek Web Fetch`。评审同时点到的 `360 Web Reader`（中文「360 网页分析」）不改：360 这一项是对话模型读页面的 reader 形态，英文按形态命名是有意的。

随这一轮一并改的（处置时自己发现，不在评审意见里）：

- **DeepSeek 搜索词超长从「不可换绑定」改成「值得换下一条绑定」**：原先的理由是「换一条同样上限的绑定也不会好」，但各搜索渠道的上限并不相同（DeepSeek 128、豆包 100、DuckDuckGo 没有上限）——按原口径，一条 129 个字符的搜索词会让整个搜索失败，而排在后面的绑定本可以搜得成。空搜索词照旧不可换绑定。

### 正式评审第 2 轮处置（PR #108，2026-12-09）

第二个 head `f4c528dd`：CI 七项全过，评审给了 5 条意见，都是 `low`。按约定 `low` 默认不修；这里两条成本低、补的是真实缺口，顺手改了，三条不改并说明。

- **顺手改的两条**
  1. DeepSeek 搜索在 HTTP 200 的 body 里回的错误对象没带临时故障标记：同一上游的超时、服务端临时故障被判成「换一条绑定也不会好」——抓取 / 文档识别 / 语音识别三个 adapter 都带了，只漏了搜索。补上同一份标记。
  2. 整段流式响应体没有大小上限：上游异常（停不下来的流）会把它整段读进内存。加上限 100 MB（上游单会话最长 30 分钟的 24 kHz、16 位、单声道音频约 86 MB），超了中止读取、按可换绑定的失败处理。「列表 + join 的双份拷贝」没改：`response.aread()` 内部同样是拼接。
- **不改的三条**
  3. 绑定表单 `editingCombo.notes.length` 建议加 `?? []`：`notes` 在后端导出的类型里必有（组合表里是元组，序列化后恒为数组），不为例外响应加防御。
  4. WS 路径在 `finish` 成功后建议再按音节数校验时长：WebSocket 走 TCP，帧不丢也不乱序，流被掐断的表现是收不到 `finish`（已按失败处理）。`finish` 成功就是完整性保证，再套一层启发式只会多出误判。
  5. `ImageFont.load_default(size=…)` 依赖 Pillow ≥ 10.1：`pyproject.toml` 钉的是 `pillow>=12.3.0`。

### 正式评审第 3 轮处置（PR #108，2026-12-09）

第三个 head `57a530e6`：评审给了 3 条意见，没有 `high`。按上限，从这一轮起只有 `high` 必修——三条都不改代码，处置留在 PR 评论里。

- **`bug · medium` 不改**：评审认为 DeepSeek 搜索在 200 且结果为空时应当抛 `EmptyResult`、回退到下一条搜索绑定。这是决定 67 的有意口径（与 360 智搜一致）：一家搜索引擎回了空的结果列表，就是「没有结果」的确定性答复；DuckDuckGo 的「No results found」要换绑定，是因为那句话里混着网络失败、分不开。抓取 / 识别的空结果换绑定是另一回事——同一个 URL、同一段音频换一家可能就有内容。
- **`maintainability · low` 不改**：WS 会话的 `except Exception` 范围是有意的——这条路径只有桥的重试环兜着，第三方库冒出来的任何异常都不能以原始形态穿出；收窄范围等于赌 `websockets` 的异常类型是个闭集。
- **`bug · low` 随批次 4 兑现**：`base_url` 不带 scheme 时 `ws_url` 会静默产出非法的 ws 地址。批次 4 抽 WebSocket 公共件时在拼地址处校验（语音合成的 WS 与豆包实时识别共用）。

### 合入（PR #108，2026-12-09）

三个 head、三轮评审后合入。约定内的两轮共 7 条意见：`medium` 1 条成立已改；`low` 6 条里 2 条顺手改、1 条改一半、3 条不改并说明；另随第 1 轮改了一处自己发现的（搜索词超长可换绑定）。上限外的第 3 轮没有 `high`：1 条 `medium` 婉拒，2 条 `low` 一条不改、一条随批次 4 兑现。转正式之前另做了一轮本地评审（7 条发现，4 条成立已改、3 条不改并说明）。最后一个 head `57a530e6` 的 CI：`backend-unit-tests` 第一次红了 1 条与本次改动无关的并发用例，重跑后七项全绿；`gh pr merge 108 --rebase`，合入后 main head `75bddef4`（与分支 head 的树一致）；远程与本地分支 `model-config-3-deepseek` 已删。

**CI 上偶发的并发用例**：`tests/test_lead_agent_prompt.py::test_clear_cache_does_not_spawn_parallel_refresh_workers`（`assert 2 == 1`，其余 `11941 passed`）。它测的是 lead agent 技能缓存的刷新线程，与 model-config 没有交集；同 PR 前两个 head 与本地多次全量都过。读了一遍刷新逻辑（`deerflow/agents/lead_agent/prompt.py`）：刷新线程在缓存失效后会循环续命，上一个用例留下的线程可能和本用例撞在一起——记进 backlog。

## 批次 4：豆包 adapter（网页搜索 / 网页解析 / 实时语音识别）+ 收尾

> 分支 `model-config-4-volcengine`（从 main `75bddef4` 开出）。已合入——PR #109，合入后 main head `f367632d`。

### 做法

- **协议族与组合**：豆包实时识别落在能力表里已有的 `ws_asr`（WebSocket realtime 语音识别）下，预设沿用 `volcengine`（语音控制台那把 API Key，握手头 `X-Api-Key`，主机与 openspeech TTS 相同）——同一条火山渠道上既能建音色绑定也能建识别绑定。网页搜索与网页解析用新预设 `volcengine_search`（豆包搜索控制台的 Bearer Key，建议 env `VOLCENGINE_SEARCH_API_KEY`），挂在已有的 `json_search` / `json_fetch` 两个协议族下。三个组合各带价目键（`doubao_search` / `doubao_fetch` / `doubao_asr`），都是标签型（`model_is_label=True`：没有模型档位，「上游模型」一栏只是显示名）。至此能力表里声明的协议族全部登记了组合，没有「选得到却建不了」的协议族。
- **参数 schema**：`SearchVolcengineParams`（条数上限、只要带正文的条目、内容格式、站点过滤、查询改写）、`ASRVolcengineParams`（发包节奏、延迟档、字词时间戳开关、断句静音时长）。站点过滤是一个逗号分隔的字符串而不是数组——控制台的参数表单只认标量与枚举。
- **公共底座**：
  - `adapters/ws.py`（新）：WebSocket 传输共用的连接（按需 import `websockets`）、拼地址、文本帧里的 JSON 对象、把库里的异常翻成 `AdapterError`。DeepSeek 语音合成的 WS 传输改用它（行为不变，少一份重复的异常归一）；拼地址处校验 scheme，PR #108 第 3 轮那条 `low` 在这里兑现。
  - `adapters/volcengine_base.py`（新）：搜索 / 解析共用的 Bearer 头与 `ResponseMetadata.Error` 信封（业务错误走 HTTP 200）。
  - `adapters/media.py`：`pcm16_mono`（按 WAV 头里的实际偏移取出原始 PCM 与采样率）、`to_pcm16_wav(max_seconds=…)`（归一输出的封顶跟着渠道的上限走）。
- **三个 adapter**：
  - `search_volcengine.py`：`POST /search_api/web_search`。`Query` 1–100 字符（超了在发请求之前拦下、交给下一条绑定——各搜索渠道的上限并不相同）；`Count` = 调用方要的条数与绑定上的上限取小、再夹进 1–50；强制 `Filter.NeedUrl`（滤掉没有落地页的卡片）；条目内容取 `Summary`（上游注明推荐给大模型场景），没有再退 `Snippet`；`content_format` 要 markdown 时取正文。回空列表是空结果、不换绑定（与 360 智搜、DeepSeek 同口径，决定 67）。
  - `fetch_volcengine.py`：`POST /search_api/fetch`。只解析静态内容、不执行 JavaScript；正文是纯文本（不是 Markdown），标题以一级标题放在前面，4096 字符上限。三种结果分开看：接口错误（`ResponseMetadata.Error`）、目标网页异常（`Data.StatusCode` ≥ 400：404 / 429 / 5xx 交给下一条绑定，403 / 401 / 410 不换）、访问成功却没有正文（`EmptyResult`，按一页记账，交给下一条绑定）。
  - `asr_volcengine.py`：`wss://openspeech.bytedance.com/api/v3/speech-to-text/realtime`。整段录音当成一路实时音频推给上游：建会话 → 100 毫秒一包发 base64 的原始 PCM → 关会话，收到 `session.closed` 才算完。本来就是单声道 16 位 PCM WAV（8000–48000 Hz 的七个档）的原样发，别的（mp3 / 视频 / 立体声 / 不在表里的采样率）先归一成 16 kHz。按音频时长计费（`usage.audio_duration_ms`），上游没报就按送出去那段音频的时长。时间戳默认按句（`speech_started` / `speech_stopped` 给的音频位置）。
- **探活**：`ws_asr` 登记探针，送的也是 200 毫秒静音——会话正常收尾就算调通，按 200 毫秒估花费；审计里记的是真正连的 ws 地址。至此除了自己写账本的 `openspeech_tts`，每个 adapter 家族都有探针（有用例守着这条完整性）。
- **沙箱宿主密钥白名单**补 `ASR_360_API_KEY`（计划「差集核对增补」的一行）：video-dl 技能声明了这个 required secret，渠道凭据可以导出成它；白名单里没有它时这项导出是死配置。
  - **2026-12-09 更正（评审 P2-17）**：「渠道凭据可以导出成它」不成立。`skill_env_exports` 只有写入时的 schema 校验（`store.py:_clean_extra_json` → `SkillExports.parse`）和前端勾选项，运行时没有消费方：沙箱宿主注入取的是网关进程 env 里的值，与渠道凭据无关。勾上它不改变技能能读到的密钥；白名单补不补 `ASR_360_API_KEY` 只影响网关进程已有该变量时 video-dl 能否拿到它。
- **前端**：成本页的 provider 显示名补三个键（豆包搜索 / 豆包网页解析 / 豆包实时识别）。表单是 schema 驱动的，新预设、新组合、新参数不用改前端代码。
- **opt-in live 用例**：`tests/test_model_config_live_volcengine.py`（`RUN_LIVE=1` + 两把 Key 的 env 名）——2026-12-09 已执行：实时识别 3 条 `passed`；搜索 / 网页解析 2 条因 Key 被上游在鉴权层拒掉（`700901 invalid api key`）未实测，见「验收记录」的「付费 live 补跑」。
- **文档**：`backend/docs/BACKEND_MODULE_NOTES.md` 补 model_config 模块（计划清单原文写 `docs/…`，实际路径在 `backend/docs/`）。

### 计划未覆盖的实现决定

68. **实时识别挂在既有预设 `volcengine` 下，不另立预设**：同一类 API Key（握手头 `X-Api-Key`）、同一个主机。豆包搜索是另一个控制台、另一把 Bearer Key，另立预设 `volcengine_search`，两把 Key 不通用（渠道表单里的建议 env 名各自指向正确的那个）。
69. **默认按音频时钟发包（`send_mode: realtime`），连发是可选项**：上游文档建议按实时节奏连续发送，官方的本地文件示例也是按音频时钟发包。代价是一段录音要等满它的全长：超过 15 分钟的录音在发请求之前按「这条渠道的上限」抛出（413，交给下一条绑定）。`fast` 受连接背压约束地连发，上限放到 60 分钟，但**连发有没有被上游完整处理没有实测过**——不设为默认。
70. **任何 `error` 事件都让这次调用失败**：上游说 error 之后会话还能继续（官方示例也继续），但被拒的那一包音频就丢了——不带着缺口交转写。`server_error` 类可换绑定，其余（参数、额度）不换。
71. **只有 `session.closed` 才算成功**：定稿文字到了不算——音频发完后等上游收尾（60 秒）；连接先断、上游提前关会话、出现认不出的帧（不是 JSON 对象的文本帧、二进制帧）都按「转写不完整」失败。
72. **时间戳默认按句**：计划风险项写「未写词级时间戳」；现行文档有 `show_words_timestamps`，做成绑定参数（默认关），**没有实测过**，上游没给时回落到句级。
73. **整个会话有一份时间预算**：建会话 30 秒 + 收尾 60 秒 + 音频时长（连发模式按四分之一）+ 10 秒余量。单次发包没有独立超时——卡死的发送只能靠这份预算兜住。
74. **搜索 / 解析的业务错误走 HTTP 200，按错误码决定换不换绑定**：10500 内部错误、10502 抓取失败、700429 并发超限可换；参数、权限、额度、套餐类不换。目标网页自己的状态码（`Data.StatusCode`）与接口错误分开看：404 交给下一条绑定（换 Reader 可能就读得到），403 是目标站拒绝访问，不绕。
75. **站点过滤是逗号分隔的一个字符串**：控制台的参数表单只认标量与枚举（数组只支持带枚举的多选），字符串数组只能当裸 JSON 编辑。
76. **归一化的封顶跟着渠道的上限走**：`to_pcm16_wav` 原先固定封顶 125 秒（DeepSeek 识别的上限）；豆包连发模式是一小时，不放宽的话长录音会被悄悄截掉一截。到了封顶值的录音原样比它长——时长校验用的是「≥ 上限也拦」，正好接得住。

### 与计划的偏差

- 计划清单写实时识别「音频 Base64 分包 20–100ms，段级时间戳」：分包取上限 100 毫秒；时间戳默认按句，字级是绑定参数（且没有实测过）。
- 网页解析的标题处理（以一级标题放在正文前面）计划没写——与 DeepSeek 抓取同一个形状，给模型读的时候有个标题。
- 方舟内置联网搜索、录音文件识别异步版都没有接，按计划记 backlog。

### RED 清单（批次 4）

- adapter 用例首跑在收集期就红（模块尚不存在）；登记层的用例先红在 `ImportError: cannot import name 'ASRVolcengineParams'`（`-x` 停在第一个失败，其余文件的红由变异测试逐条验证）；前端先红在 `AssertionError: doubao_search: expected 'doubao_search' not to be 'doubao_search'`。
- **测试抓到两个真缺陷**（都在 `asr_volcengine.py` 的地址拼接上）：① 管理员照文档把带路径的完整地址填成端点时，`https://…/realtime` 被原样返回、没有升成 `wss://`；② 填的是完整的 `wss://` 地址时反而被当成配置错误。改成主机与路径分开处理：带路径的先去掉路径再升 scheme，已经是 `ws://` / `wss://` 的原样用。
- **设计变异点时抓到 5 处测试观察不到的行为**，先补断言再跑变异：分包节奏只量了总时长（逐包去掉按音频时钟的等待之后总时长不变——现在断言第 N 包在录音里第 N×100 毫秒的位置才发、最后一包的时长走完才请求收尾）；乱帧只断言了「502 可换绑定」（把不是 JSON 的帧当成空事件之后结果一样——现在断言具体原因）；接收侧提前结束时没有断言「不再往上发音频」；`pcm16_mono` 的数据偏移（真 ffmpeg 的用例只断言了长度，按固定 44 字节切长度不变——现在用一份带 `LIST` 块的样本断言取出的就是原始 PCM）；归一化的 `-t` 参数（原先只有打桩的用例——现在断言封顶值进了 ffmpeg 的参数）。
- 写用例时自己的几处错（实现没错，改的是用例）：静音的会话没包 `EmptyResult`（三处）、strip 之后的搜索词数错了长度、把「绑定上限 500、调用方要 5 条」写成了期望 50 条（条数是两者取小）、把 `"show_words_timestamps": "yes"` 当成会被拒（pydantic 宽松模式接受）、`LIST` 块样本的声明长度写错（10，实际 14）、base64 解了两遍。
- 陈旧断言两条：`test_forms_export_schema_and_enums` 拿 `ws_asr` 当「未登记 adapter 的协议族」的例子、`test_family_availability_follows_registered_combos` 断言 `ws_asr` 对前端不可建——批次 4 把能力表里最后一个协议族接上了，两条都改成「没有选得到却建不了的协议族」。
- **变异测试首轮 107 处里 7 处存活**，逐条看过都是测试缺口，补了 6 条用例后复跑全杀：网页解析「正文自己以标题开头时不重复加标题」；二进制帧里装着合法 JSON 也要按「认不出的帧」处理（`json.loads` 本身收 bytes，不带类型判断就会把二进制帧当事件）；上游在建会话的确认之前就回 `session.failed`（要报上游给的原因，不是「等了 30 秒没确认」）；发包途中上游回 `error`（要当场停发，不能把整段录音的时长干等完）；`completed` 事件的 `transcript` 为空（不塞空行）；截断的 WAV 只按实际在的字节算时长；豆包抓取进成本账本。
- 随「发包途中出错」那条用例做了一处实现调整：「接收侧是否已结束」的检查原先在等音频时钟**之前**，等完还会再多发一包——挪到每一包发出之前。
- **本地评审处置**（见下）：结果列表那四条先红在 `DID NOT RAISE … AdapterError` 与 `TypeError: 'int' object is not iterable`（原始异常穿出，比评审说的更重一点）；预算那条先红在 `AttributeError: … has no attribute '_budget'`。清理与中途取消两条钉的是既有的正确行为，写出来就是绿的——它们咬不咬得住由变异验证：删掉清理之后两条都红。

### 本地评审处置（draft PR 之前，2026-12-09）

转正式之前请一个只读的评审方按上游契约、异常边界、密钥泄漏、计费 / 探活语义、`tts_deepseek` 的回归对照过了一遍 diff：没有 `high` / `medium`，4 条 `low`——两条成立已改、两条不改并说明。

- **成立已改**
  1. **搜索的结果列表不是数组时被当成空结果**：缺 `Result` 的信封已经拦成失败，`WebResults` 却只跳过不是对象的条目——上游回字符串或对象时被当成「没搜到」的成功答复记进账本（`results=0`），不换绑定。补用例时发现比评审说的更重一点：回数字或布尔时漏出的是原始 `TypeError`（分发层只接 `AdapterError`）。改成结构不符就是 502、可换绑定。
  2. **监听任务的清理与会话预算没有断言**：删掉会话结束时对监听任务的取消与回收、或从预算里拿掉收尾等待 / 余量，原有用例全绿。补三条：预算超时后连接已关、不留挂起的任务；调用方中途取消时取消原样穿出、任务收干净（客户端断开就是这条路径）；预算 = 建会话 30 秒 + 收尾 60 秒 + 音频时长（连发按四分之一）+ 余量 10 秒。预算的算术抽成 `_budget()`，行为不变。
- **不改并说明**
  3. 搜索 adapter 对绑定参数的 `int()` 取用没有兜底：落库的参数经 pydantic 校验，现实路径到不了非数值；360 与 DeepSeek 的搜索 adapter 在 main 上就是同一写法，只改新的反而不一致。记 backlog，统一收口。
  4. 连发模式（`send_mode: fast`）的时间预算没有给上传本身留时长：慢上行 + 上游慢处理时会先撞预算（504，可换绑定），失败有界、不挂死。这个模式本身没有实测过，等 live 数据再定，不凭推测调参。

### 正式评审第 1 轮处置（PR #109，2026-12-09）

head `df4146a7`：CI 七项全过，评审给了 1 条意见。

- **`maintainability · low` 成立，注释随后续收尾 PR 改**：`asr_volcengine.py` 的 `_transcript` 里注释写「字词时间戳比句的边界细：句的起止以它为准」，代码却只在句级边界缺失时才用字级戳补位。行为是有意的——句的起止以 VAD 的 `speech_started` / `speech_stopped` 为准，字词时间戳（`show_words_timestamps`）没有实测过，上游没给或给得不可靠时不能让它顶掉句级边界；要改的是注释。按约定 `low` 默认不在评审轮次里修：改一行注释要再推一次、多买一轮全矩阵与一轮评审。处置留在 PR 评论里，注释在收尾 PR（本来就要动一批过期注释）里改。

### 合入（PR #109，2026-12-09）

一个 head、一轮评审后合入：1 条 `low` 成立、留痕后随收尾 PR 改；转正式之前另做了一轮本地评审（4 条 `low`：2 条改、1 条记 backlog、1 条不改并说明）。head `df4146a7` 的 PR 侧 CI 七项全 pass（`e2e-tests` / `perf-budgets` / `quick-checks` / `lint-frontend` / `frontend-unit-tests` / `review` / `backend-unit-tests`）；`gh pr merge 109 --rebase`，合入后 main head `f367632d`（与分支 head 的树一致）；远程与本地分支 `model-config-4-volcengine` 已删。

## 验收记录

定向套件（`cd backend && CI=true PYTHONPATH=. uv run --no-sync pytest <文件> -q -p no:cacheprovider`）：

- `tests/test_model_channel_migration.py` → `12 passed`
- `tests/test_model_config_schemas.py` → `29 passed`
- `tests/test_model_config_secrets.py` → `31 passed`
- `tests/test_model_config_refs.py` → `19 passed`（含一条子进程裸导入的生产导入路径守卫，`slow`）
- `tests/test_model_config_store.py` → `36 passed`
- `tests/test_model_config_probe_and_seed.py` → `16 passed`
- `tests/test_admin_model_config_router.py` → `70 passed`

前端定向（`cd frontend && pnpm exec vitest run <文件>`）：

- `tests/unit/core/console/model-config-schema-form.test.ts` → `21 passed`
- `tests/unit/core/console/model-config-api.test.ts` + `model-config-api.dom.test.ts` → `13 passed`
- `tests/unit/components/workspace/console/console-model-config.dom.test.tsx` → `36 passed`
- 既有控制台套件 `tests/unit/core/console` + `tests/unit/components/workspace/console` → `17 files / 190 passed`
- `node scripts/check_i18n_keys.mjs` → `i18n key 存活检测通过：925 个叶子全活`
- `pnpm check:dead`（knip）→ 无未用导出

前端全量（`cd frontend && pnpm check`）→ `✖ 120 problems (0 errors, 120 warnings)` + `All matched files use Prettier code style!`（warning 均为既有文件的 `import()` 类型注解，不在本批改动内）

文档约定（`python3 scripts/check_docs_convention.py`）→ `OK 仓库治理约定全过`

后端全量（`cd backend && make test`，修复裸解释器导入缺陷之后重跑）→ `11450 passed, 105 skipped, 636 warnings in 79.60s (0:01:19)`，`FAILED / ERROR` 行数 0

同一条命令在本地评审处置之后再跑（新增 7 条用例）→ `11457 passed, 105 skipped, 633 warnings in 77.98s (0:01:17)`，`FAILED / ERROR` 行数 0

修复之前的同一条命令（`-x`，带 conftest 桩）→ `1 failed, 11445 passed, 105 skipped`，即「全量门禁抓到的缺陷」一节的出处

根 `make check`（backend lint + frontend eslint / tsc / prettier / knip / i18n + docs convention）→ 各步通过；refs 修复后复跑 `make -C backend lint` → `All checks passed!` + `1406 files already formatted`；本地评审处置之后再跑一遍 → `make check` 退出码 0（eslint `0 errors, 120 pre-existing warnings`、prettier clean、knip 无未用导出）

路径审计（`git diff --name-only main...HEAD`）→ 42 个文件全部落在计划的 allow 内；ban 清单与 vendored 区零触碰（本地评审处置只改既有文件，文件数不变）

**正式评审第 1 轮处置之后重跑**（2026-12-09）

- 后端定向 store + seed + 路由三套合跑 → `126 passed, 1 warning in 6.12s`（store 38、probe_and_seed 18、router 70）
- 把分渠道扩到三个注册名的那一步：先红 `1 failed, 17 deselected`（`UNIQUE constraint failed: capability_bindings.channel_id, capability_bindings.upstream_model`），改完转绿
- 前端定向 `console-model-config.dom.test.tsx` + `model-config-schema-form.test.ts` → `Test Files 2 passed (2)` / `Tests 65 passed (65)`（DOM 43、schema-form 22）
- 既有控制台套件 `tests/unit/core/console` + `tests/unit/components/workspace/console` → `Test Files 17 passed (17)` / `Tests 198 passed (198)`
- 前端全量 `cd frontend && pnpm exec vitest run` → `Test Files 336 passed (336)` / `Tests 2819 passed (2819)`
- 后端全量 `cd backend && make test` → `11461 passed, 105 skipped, 636 warnings in 76.77s (0:01:16)`，退出码 0
- 根 `make check` → 退出码 0：eslint `✖ 120 problems (0 errors, 120 warnings)`（warning 数与处置前相同，均为既有文件）、`All matched files use Prettier code style!`、knip 无未用导出、`i18n key 存活检测通过：927 个叶子全活。`（+2：`mcProbeErrorKeptDisabled`、`mcUnavailable`）、`OK 仓库治理约定全过`
**正式评审第 2 轮处置之后重跑**（2026-12-09）

- 后端定向七套合跑（migration / schemas / secrets / refs / store / probe_and_seed / router）→ `220 passed`（store 38、probe_and_seed 20、router 71）
- 后端全量 `cd backend && make test` → `11464 passed, 105 skipped, 636 warnings in 81.29s (0:01:21)`，退出码 0
- 前端定向 `console-model-config.dom.test.tsx` + `model-config-schema-form.test.ts` → `Test Files 2 passed (2)` / `Tests 71 passed (71)`（DOM 48、schema-form 23）
- 既有控制台套件 `tests/unit/core/console` + `tests/unit/components/workspace/console` → `Test Files 17 passed (17)` / `Tests 204 passed (204)`
- 前端全量 `cd frontend && pnpm exec vitest run` → `Test Files 336 passed (336)` / `Tests 2825 passed (2825)`
- 根 `make check` → 退出码 0：eslint `✖ 120 problems (0 errors, 120 warnings)`（warning 数与处置前相同）、`All matched files use Prettier code style!`、knip 无未用导出、`i18n key 存活检测通过：928 个叶子全活。`（+1：`mcEnableFailedKeptDisabled`）、`OK 仓库治理约定全过`。第一次跑是退出码 2：新写的测试里三处 `expect(…), "说明"` 是逗号表达式（`no-unused-expressions`），解构丢弃 `anyOf` 多了一条 warning——都已改掉
**正式评审第 3 轮处置之后重跑**（2026-12-09）

- 后端定向 router + store + probe_and_seed + refs 四套合跑 → `149 passed`（router 72）
- 后端全量 `cd backend && make test` → `11465 passed, 105 skipped, 636 warnings in 76.11s (0:01:16)`，退出码 0
- 前端定向 `console-model-config.dom.test.tsx` + `model-config-schema-form.test.ts` → `Tests 72 passed (72)`（DOM 49、schema-form 23）
- 既有控制台套件 `tests/unit/core/console` + `tests/unit/components/workspace/console` → `Test Files 17 passed (17)` / `Tests 205 passed (205)`
- 前端全量 `cd frontend && pnpm exec vitest run` → `Test Files 336 passed (336)` / `Tests 2826 passed (2826)`
- 根 `make check` → 退出码 0：eslint `✖ 120 problems (0 errors, 120 warnings)`（warning 数不变）、prettier clean、knip 无未用导出、`i18n key 存活检测通过：928 个叶子全活。`、`OK 仓库治理约定全过`
**第 4 轮处置之后重跑**（2026-12-09）

- 标 `critical` 的迁移那条的实证：`grep -r "already assigned to Table" .venv/lib/python3.12/site-packages/sqlalchemy/` → 无结果；最小复现（alembic `Operations.create_table`，同一批 Column 实例连建三张表）→ `NO ERROR`，版本 `alembic 1.18.4 sqlalchemy 2.0.49`；迁移套件 `tests/test_model_channel_migration.py` → `12 passed`（未改动）
- 后端定向逐文件 → secrets `46 passed`、store `40 passed`、probe_and_seed `23 passed`、router `72 passed`
- 逐笔检出各自验证（临时 worktree，保证每一笔提交自洽）：`1fa3c970` → 四套合跑 `164 passed`；`6cbc01f9` → `179 passed`；`1fd9e78e` → `181 passed`；`5e390d43` → 前端 DOM + schema-form `Tests 73 passed (73)`
- 后端全量 `cd backend && make test` → `11485 passed, 105 skipped, 636 warnings in 145.57s (0:02:25)`，退出码 0
- 前端定向 `console-model-config.dom.test.tsx` + `model-config-schema-form.test.ts` → `Tests 74 passed (74)`（DOM 51、schema-form 23）
- 既有控制台套件 `tests/unit/core/console` + `tests/unit/components/workspace/console` → `Test Files 18 passed (18)` / `Tests 209 passed (209)`
- 前端全量 `cd frontend && pnpm exec vitest run` → `Test Files 336 passed (336)` / `Tests 2828 passed (2828)`
- 根 `make check` → 退出码 0：eslint `✖ 120 problems (0 errors, 120 warnings)`（warning 数不变）、`All matched files use Prettier code style!`、knip 无未用导出、`i18n key 存活检测通过：928 个叶子全活。`（本轮没有新增 key）、`OK 仓库治理约定全过`
**批次 1b**（在 rebase 到 main `71f46c1b` 之后跑，2026-12-09）

- 后端定向（`cd backend && CI=true PYTHONPATH=. uv run --no-sync pytest <文件> -q -p no:cacheprovider`）
  - model-config 十一套合跑（1a 的七套 + `test_model_config_materialize.py` + `test_model_config_registry_clock.py` + `test_registry_overlay.py`）→ `303 passed`（materialize 24、registry_clock 14、registry_overlay 17、router 75 = 1a 的 72 + 3 条 lifespan 行为级）
  - `tests/test_model_config_run_e2e.py` → `1 passed in 3.86s`（不改 `POLL_SECONDS`：写库后一个真实轮询周期内 `/api/models` 可见）
  - `tests/test_model_config_live.py` → `1 skipped`（未设 `RUN_LIVE=1`）；只设 `RUN_LIVE=1`、缺 `MC_LIVE_*` → `SKIPPED [1] … are not all set`；按 `test-fast` 的选择条件（`-m "not slow and not e2e and not live"`）→ `1 skipped, 1 deselected`
  - 变异检查：把 run 改成要 seed 的那条模型 → `AssertionError: 用的是管理员存进库里的那条加密凭据`（红在鉴权头），还原后 `1 passed`
- 前端定向 `tests/unit/components/workspace/console` + `tests/unit/core/console` → `Test Files 18 passed (18)` / `Tests 212 passed (212)`
- 后端全量 `cd backend && make test` → `11546 passed, 106 skipped, 636 warnings in 77.63s (0:01:17)`，退出码 0（比 1a 多 61 passed、多 1 skipped——那 1 个 skipped 就是 opt-in 的 live 用例）
- 前端全量 `cd frontend && pnpm exec vitest run` → `Test Files 336 passed (336)` / `Tests 2831 passed (2831)`
- 根 `make check` → 退出码 0：eslint `✖ 120 problems (0 errors, 120 warnings)`（warning 数不变）、`All matched files use Prettier code style!`、knip 无未用导出、`i18n key 存活检测通过：932 个叶子全活。`（+4：`mcRegistryErrorDetail`、`mcRegistryStale`、`mcMaterializeWarnings`、`mcMediaRestartPending`）、`OK 仓库治理约定全过`
- 路径审计（`git diff --name-only origin/main...HEAD`）→ 29 个文件全部落在计划的 allow 内；ban 清单与 vendored 区零触碰
**PR #106 正式评审第 1 轮处置之后重跑**（2026-12-09）

- 后端定向 registry_overlay + materialize + registry_clock + router 四套合跑 → `133 passed`（registry_overlay 19 = 17 + 2、materialize 25 = 24 + 1）
- 第 1 轮新增的 3 条用例先红：包裹层那条红在 `AssertionError: 工具线上形态不同：不包装`（实际包了），物化层那条红在 `assert {'m-a': 'm-b'} == {}`；「OpenAI 家族跨类仍包装」那条本来就把绿（钉现状的守卫）
- 前端 `pnpm exec tsc --noEmit` 退出码 0；控制台 DOM 套件 `tests/unit/components/workspace/console` → `Test Files 11 passed (11)` / `Tests 147 passed (147)`
- 后端全量 `cd backend && make test` → `11549 passed, 106 skipped, 636 warnings in 77.79s (0:01:17)`，退出码 0
- 前端全量 `cd frontend && pnpm exec vitest run` → `Test Files 336 passed (336)` / `Tests 2831 passed (2831)`
- 根 `make check` → 退出码 0：eslint `✖ 120 problems (0 errors, 120 warnings)`（warning 数不变）、`All matched files use Prettier code style!`、knip 无未用导出、`i18n key 存活检测通过：932 个叶子全活。`、`OK 仓库治理约定全过`
**PR #106 正式评审第 2 轮处置之后重跑**（2026-12-09）

- 第 2 轮新增的 4 条用例先红：回退参数那条红在 `assert None == 'high'`（回退没拿到调用方的 `reasoning_effort`）；缓存那条红在 `assert True is False`（解析失败被永久记成兼容）；管理页原因那条红在把 `[SQL: …` 一并返回；DOM 那条红在错误条下面仍渲染着「待重启」
- 后端定向 registry_overlay + registry_clock + router + 端到端四套合跑 → `112 passed`（registry_overlay 21 = 19 + 2、registry_clock 15 = 14 + 1）
- 控制台 DOM 套件 `console-model-config.dom.test.tsx` → `Tests 55 passed (55)`（54 + 1）
- 后端全量 `cd backend && make test` → `11552 passed, 106 skipped, 636 warnings in 112.68s (0:01:52)`，退出码 0
- 前端全量 `cd frontend && pnpm exec vitest run` → `Test Files 336 passed (336)` / `Tests 2832 passed (2832)`
- 根 `make check` → 退出码 0：eslint `✖ 120 problems (0 errors, 120 warnings)`（warning 数不变）、`All matched files use Prettier code style!`、knip 无未用导出、`i18n key 存活检测通过：932 个叶子全活。`、`OK 仓库治理约定全过`
**PR #106 正式评审第 3 轮处置之后重跑**（2026-12-09）

- 第 3 轮新增的用例先红（把两处实现临时撤回到上一轮的版本后复跑）：只有 role 的首帧那条红在 `RuntimeError: up-primary unavailable`（主模型出错后没被切换，`tests/test_registry_overlay.py:108`）；基线重试那条红在 `AssertionError: 基线变了就该重试`（`assert False is True`，`tests/test_model_config_registry_clock.py:265`）。合跑结果 `2 failed, 3 passed`——那 3 条是「首帧已经带了东西」的参数化用例，旧实现把每一片都算已输出，它们在旧实现下本来就绿：守的是新规则不被放宽，靠下面的变异检查验证
- 变异检查（改一处 → 跑 overlay + clock 两套 → 还原）：`_carries_output` 改回「出了任何分片就算」→ `test_a_role_only_first_chunk_does_not_count_as_output - RuntimeError: up-primary unavailable`；去掉用量判定 → `…counts_as_output[usage] - Failed: DID NOT RAISE <class 'RuntimeError'>`；`refresh_if_stale` 不再比较基线 → `test_fixing_the_yaml_baseline_retries_a_data_related_build_failure - AssertionError: 基线变了就该重试`。三处还原后两套合跑 `41 passed`
- 后端定向 registry_overlay + registry_clock + router + 端到端 + materialize 五套合跑 → `142 passed, 1 warning in 9.82s`（registry_overlay 25 = 21 + 2 个测试函数、其一参数化为 3 例；registry_clock 16 = 15 + 1）
- 本轮没有前端改动：`make check` 里的 eslint / tsc / prettier / knip / i18n 原样过。推送时 pre-push 的前端测试 + typecheck 一段**被跳过**（没有前端文件，钩子输出 `Skipped`）——本条此前写成「再跑一遍」，不实，2026-12-09 更正
- 后端全量 `cd backend && make test` → `11557 passed, 106 skipped, 634 warnings in 84.82s (0:01:24)`，退出码 0
- 根 `make check` → 退出码 0：eslint `✖ 120 problems (0 errors, 120 warnings)`（warning 数不变）、`All matched files use Prettier code style!`、knip 无未用导出、`i18n key 存活检测通过：932 个叶子全活。`、`OK 仓库治理约定全过`

**批次 2**（分支 `model-config-2-adapters`，基于 main `6ee147d2`，2026-12-09）

- 后端定向逐文件（`cd backend && CI=true PYTHONPATH=. uv run --no-sync pytest tests/<文件> -q -p no:cacheprovider`）→ `test_model_config_adapters_360.py` `51 passed`、`test_model_config_dispatch.py` `21 passed`、`test_model_config_probing.py` `33 passed`、`test_model_config_media_types.py` `7 passed`、`test_model_config_tools.py` `19 passed`、`test_model_config_voices.py` `27 passed`、`test_media_constants.py` `7 passed`、`test_model_config_materialize.py` `26 passed`、`test_registry_overlay.py` `28 passed`
- 后端相关 44 个文件合跑（model-config 全部 + 媒体计价 / 音色 / TTS / ViMax 音色策略 / 成本估算 / 音色工坊）→ `927 passed, 1 skipped in 30.75s`（skipped = opt-in 的 live 用例）
- 变异核查（改一处 → 只跑对应用例 → 还原；脚本一次性，结果逐条留档）：音色 33 处全部被杀（合并视图 4、准入与查目录 3、并发与价目键 2、桥 9、路由 8、音色工坊 4、ViMax 音色池 1 等；工坊侧那几处随后随撤回一并移除），其余切片 27 处里 25 处首跑被杀、2 处存活（识别工具的目录清单守卫、大小上限守卫）——补用例后复跑被杀；合计 `60 / 60`
- 首跑存活的证据：`SURVIVED T4 workspace root check dropped (18 passed)`、`SURVIVED T5 file size cap dropped (18 passed)`；补 `ff1bb624` 后 `KILLED … <- ['test_recognition_tools_refuse_outside_paths_and_oversized_files_before_reading']` × 2
- 前端定向 `tests/unit/core` + `tests/unit/components/workspace/console` + `tests/unit/components/workspace/voice-twin` → `Test Files 170 passed (170)` / `Tests 1681 passed (1681)`
- 路径审计（`git diff --name-only 6ee147d2...HEAD`）→ 代码 61 个文件 + 文档 3 个，全部落在计划的 allow 内；ban 清单、vendored 区与 allow 外的相关文件（`orchestration/tts.py`、`narration_generator.py`、`voice-selector.tsx`、`core/threads/hooks.ts` 等）零触碰；限定范围的文件逐个核过（i18n 三文件 0 行删除、`media_pricing_resolver.py` 只多两个单位分支、`backend/AGENTS.md` 只动一行）
- **全量门禁第一次** `cd backend && make test` → `12 failed, 11728 passed, 106 skipped, 634 warnings in 80.79s`，退出码 2——即「全量门禁抓到的缺陷」一节的出处；相关 44 个文件的定向合跑在这之前是绿的（那 5 个文件不在筛选模式里）
- 修复之后重跑 `cd backend && make test` → `11741 passed, 106 skipped, 634 warnings in 79.70s (0:01:19)`，退出码 0，`FAILED / ERROR` 行数 0（比第一次多 1 条 passed = 新增的窄签名桩用例）
- `cd frontend && pnpm check` → `✖ 120 problems (0 errors, 120 warnings)`（warning 数与 1b 相同）+ `All matched files use Prettier code style!`
- 前端全量 `cd frontend && pnpm exec vitest run` → `Test Files 337 passed (337)` / `Tests 2847 passed (2847)`
- 根 `make check` → 退出码 0：`All checks passed!` + `1434 files already formatted`、eslint `✖ 120 problems (0 errors, 120 warnings)`、prettier clean、knip 无未用导出（只有既有的 1 条 `.css knip.json` 配置提示）、`i18n key 存活检测通过：937 个叶子全活。`（+5：`mcProbeFirstPaid`、`externalCallsTabSearch` / `Fetch` / `Ocr` / `Asr`）、`OK 仓库治理约定全过`
- 文档三件提交前 `pre-commit run --files <三件>` → `gitleaks (secret scan) … Passed`、`docs convention check … Passed`
**PR #107 正式评审第 1 轮处置之后重跑**（2026-12-09）

- 第 1 轮新增的 4 条用例先红：base64 那条红在 `binascii.Error: Incorrect padding`；Reader 那条红在 `AdapterError: 抓取失败：Error handling in Python`；探针那条红在 `AdapterError: 协议族 sse_tts × 预设 qihu 的调用尚未接入。`；工具让位那条红在「有意接管不是重复注册」（断言里带着那条 `Duplicate tool name` 的告警记录）。改完四条转绿
- 后端定向逐文件 → `test_model_config_adapters_360.py` `53 passed`、`test_model_config_probing.py` `34 passed`、`test_model_config_tools.py` `20 passed`、`test_model_config_voices.py` `26 passed`（工坊那两条换成「工坊暂不列渠道音色」的守卫）、`test_registry_overlay.py` `28 passed`
- 后端相关 50 个文件合跑（原 44 个 + factory + 全量门禁抓到的那 5 个）→ `1046 passed, 2 skipped in 34.64s`
- 后端全量 `cd backend && make test` → `11744 passed, 106 skipped, 633 warnings in 80.50s (0:01:20)`，退出码 0，`FAILED / ERROR` 行数 0
- `cd frontend && pnpm check` → `✖ 120 problems (0 errors, 120 warnings)` + `All matched files use Prettier code style!`
- 前端全量 `cd frontend && pnpm exec vitest run` → `Test Files 336 passed (336)` / `Tests 2840 passed (2840)`
- 根 `make check` → 退出码 0：`All checks passed!` + `1434 files already formatted`、`i18n key 存活检测通过：937 个叶子全活。`、`OK 仓库治理约定全过`；`pnpm check:dead` 无未用导出
- 首个 head `6f621511` 的 PR 侧 CI（处置前）→ `backend-unit-tests / e2e-tests / frontend-unit-tests / lint-frontend / perf-budgets / review` 六项 pass（`quick-checks` skipping）——这些是评审质量层的发现，CI 拦不住
- 路径审计 → 58 个文件全部在 allow 内（工坊侧三个后端文件与两个前端文件还原到 main 的版本后退出 diff）
- 顺序相关的一条失败（与本批无关）：100 个相关文件合跑时 `tests/test_aio_sandbox_local_backend.py::test_empty_environment_does_not_warn` 失败 1 次（`1 failed, 1905 passed, 3 skipped`）——Apple Container 探测的 warning 懒触发、落进了那条用例的 caplog 窗口；单跑 36 条全过，main `6ee147d2` 上单跑同样全过。记 backlog
- 第二个 head `fe1773d9` 的 PR 侧 CI（第 2 轮处置前）→ `review / quick-checks / perf-budgets / e2e-tests / frontend-unit-tests / lint-frontend / backend-unit-tests` 七项全 pass——下面这一轮的 `high` 同样是评审质量层的发现

**PR #107 正式评审第 2 轮处置之后重跑**（2026-12-09）

- 第 2 轮新增的 17 条用例先红：翻译那 11 条各自红在原始异常穿出（`DoubaoTTSHTTPError: doubao TTS HTTP 429: rate limited`、`httpx.ReadTimeout: slow`、`TimeoutError`、`RuntimeError: doubao TTS session failed …`）；桥层那条红在 `TTSChannelError: 语音合成失败：连接超时`（当时的桩脚本排了 3 次失败，超出 3 次的预算——用例自己的错，改成 2 次）；空输入那条红在 `Failed: 不该发请求`；语速那条红在 `assert None == 0.0`。改完转绿
- 后端定向 → `test_model_config_adapters_360.py` `69 passed`、`test_model_config_voices.py` `27 passed`；连分发 / 探活 / 工具五个文件合跑 `171 passed`
- 后端全量 `cd backend && make test` → `11761 passed, 106 skipped, 633 warnings in 80.88s`，退出码 0（比第 1 轮多 17 条 passed = 本轮新增的用例数）
- `cd frontend && pnpm check` → `✖ 120 problems (0 errors, 120 warnings)` + `All matched files use Prettier code style!`
- 前端全量 `cd frontend && pnpm exec vitest run` → `Test Files 336 passed (336)` / `Tests 2840 passed (2840)`
- `node scripts/check_i18n_keys.mjs` → `i18n key 存活检测通过：937 个叶子全活。`；`pnpm check:dead`（knip）→ 无未用导出（只有既有的 1 条 `.css knip.json` 配置提示）
- 根 `make check` → 退出码 0：`All checks passed!` + `1434 files already formatted`、eslint `✖ 120 problems (0 errors, 120 warnings)`、prettier clean、knip 无未用导出、`i18n key 存活检测通过：937 个叶子全活。`、`OK 仓库治理约定全过`
- 第三个 head `91cabf72` 的 PR 侧 CI（第 3 轮处置前）→ 七项全 pass——这一轮没有 `high`，6 条 `medium` 同样是评审质量层的发现

**PR #107 正式评审第 3 轮处置之后重跑**（2026-12-09）

- 第 3 轮新增的 12 条用例先红：网页分析那条红在抛的是 `AdapterError` 而不是 `EmptyResult`，探活那条红在 `assert (200, False, 'fail') == (200, True, 'pass')`；base64 那四条红在 `DID NOT RAISE`（`MP3A!` 现状直接解出字节）；既有工具那四条红在原始异常穿出（`RuntimeError: readability exploded`、`ModuleNotFoundError`）；分发那两条红在 `AdapterError: 协议族 reader_fetch × 预设 qihu 的调用尚未接入。`。改完转绿
- 后端定向 → `test_model_config_adapters_360.py` `78 passed`、`test_model_config_dispatch.py` `23 passed`、`test_model_config_probing.py` `35 passed`、`test_model_config_voices.py` `27 passed`、`test_model_config_tools.py` `20 passed`（五个文件合跑 `183 passed`）
- 后端全量 `cd backend && make test` → `11773 passed, 106 skipped, 634 warnings in 89.93s`，退出码 0（比第 2 轮多 12 条 passed = 本轮新增的用例数）
- `cd frontend && pnpm check` → `✖ 120 problems (0 errors, 120 warnings)` + `All matched files use Prettier code style!`
- 前端全量 `cd frontend && pnpm exec vitest run` → `Test Files 336 passed (336)` / `Tests 2840 passed (2840)`
- `node scripts/check_i18n_keys.mjs` → `i18n key 存活检测通过：937 个叶子全活。`；`pnpm check:dead`（knip）→ 无未用导出（只有既有的 1 条 `.css knip.json` 配置提示）
- 根 `make check` → 退出码 0：`All checks passed!` + `1434 files already formatted`、eslint `✖ 120 problems (0 errors, 120 warnings)`、prettier clean、knip 无未用导出、`i18n key 存活检测通过：937 个叶子全活。`、`OK 仓库治理约定全过`
- 第四个 head `ef8e879b` 的 PR 侧 CI（第 4 轮处置前）→ 七项全 pass——这一轮的 `high` 同样是评审质量层的发现

**PR #107 正式评审第 4 轮处置之后重跑**（2026-12-09）

- 后端定向 → `test_model_config_adapters_360.py` `89 passed`、`test_model_config_dispatch.py` `27 passed`、`test_model_config_tools.py` `25 passed`、`test_model_config_probing.py` `36 passed`、`test_model_config_capabilities.py` `21 passed`、`test_model_config_store.py` `43 passed`、`test_model_config_voices.py` `28 passed`
- 后端全量 `cd backend && make test` → 第一次是与根 `make check` 并发跑的：`6 failed, 11792 passed, 106 skipped`，退出码 2。4 条是上面撤回的那条 low（`test_tts_single_channel.py` / `test_vimax_voice_policy.py` / `test_multilang_tts.py` / `test_voice_default_endpoint.py`，都断言「没配 key 也认 env speaker」）；另 2 条在 `test_core_media_usage_e2e.py`（`assert None == 0.002…`，媒体成本没算出来）。撤回那条 low 后单独重跑 → `11797 passed, 106 skipped, 634 warnings in 295.68s`，退出码 0（比第 3 轮多 24 条 passed = 本轮新增的用例数）。`test_core_media_usage_e2e.py` 那 2 条没有复现：单独跑、与改动过的测试文件串行同进程跑（`303 passed`）、全量重跑都过；判断为并发负载下的偶发，记 backlog
- 根 `make check` → 退出码 0：`All checks passed!` + `1434 files already formatted`、eslint `✖ 120 problems (0 errors, 120 warnings)`、prettier clean、knip 无未用导出（只有既有的 1 条 `.css knip.json` 配置提示）、`i18n key 存活检测通过：937 个叶子全活。`、`OK 仓库治理约定全过`
- 前端本轮零改动（`git diff ef8e879b HEAD -- frontend` 为空），没有重跑前端套件；推送时 pre-push 钩子照常跑了前端测试与 typecheck

**PR #107 正式评审第 5 轮处置之后重跑**（2026-12-09）

- 后端定向 → `test_model_config_probing.py` `37 passed`、`test_model_config_capabilities.py` `22 passed`；连分发 / 工具 / 360 adapter / 音色 / 物化 / 名册时钟八个文件合跑 `270 passed`
- 后端全量 `cd backend && make test` → `11799 passed, 106 skipped, 634 warnings in 212.48s`，退出码 0（比第 4 轮多 2 条 passed = 本轮新增的用例数）
- 根 `make check` → 退出码 0：`All checks passed!` + `1434 files already formatted`、eslint `✖ 120 problems (0 errors, 120 warnings)`、prettier clean、knip 无未用导出、`i18n key 存活检测通过：937 个叶子全活。`、`OK 仓库治理约定全过`。前端本轮同样零改动
- 第五个 head `a191d5ce` 的 PR 侧 CI（第 5 轮处置前）→ 七项全 pass、可合并

**批次 3**（分支 `model-config-3-deepseek`，rebase 到 main `b8460cab` 之后跑，2026-12-09）

- 后端定向（12 个文件合跑）→ `538 passed, 1 warning in 43.73s`：`test_model_config_adapters_deepseek.py` 104、`test_model_config_adapters_360.py` 91、`test_admin_model_config_router.py` 75、`test_model_config_probing.py` 49、`test_model_config_store.py` 43、`test_model_config_capabilities.py` 32、`test_model_config_schemas.py` 29、`test_model_config_voices.py` 29、`test_model_config_dispatch.py` 27、`test_model_config_materialize.py` 26、`test_model_config_tools.py` 26、`test_model_config_media_types.py` 7（那 1 条 warning 是 langgraph 既有的弃用提示）
- 行为级 → 两条真跑本机 ffmpeg 的用例（`test_wav_from_the_channel_becomes_an_mp3_the_video_pipeline_can_use`、`test_a_recording_in_another_container_reaches_the_channel_as_16khz_pcm_wav`）在上面的 104 条里；探活用例经真实路由 `POST /api/admin/capability-bindings/{id}/probe`，上游是 `httpx.MockTransport`
- 变异核查（`/tmp/mc-b3/mutate2.py`：逐处改坏实现后跑定向用例，跑完还原）→ `86 killed, 0 survived`
- 后端全量 `cd backend && make test` → `11929 passed, 107 skipped, 634 warnings in 260.95s (0:04:20)`，退出码 0。上一次跑是 `1 failed, 11928 passed, 107 skipped`——那 1 条就是 RED 清单里的陈旧断言；比批次 2 合入时多 130 条 passed、1 条 skipped（新 live 文件的模块级跳过）
- `cd frontend && pnpm check` → `✖ 120 problems (0 errors, 120 warnings)` + `All matched files use Prettier code style!`（tsc 无输出）
- 前端全量 `cd frontend && pnpm exec vitest run` → `Test Files 337 passed (337)` / `Tests 2844 passed (2844)`
- `node scripts/check_i18n_keys.mjs` → `i18n key 存活检测通过：945 个叶子全活。`；`pnpm check:dead`（knip）→ 无未用导出（只有既有的 1 条 `.css knip.json` 配置提示）
- 根 `make check` → 退出码 0：`All checks passed!` + `1443 files already formatted`、eslint `✖ 120 problems (0 errors, 120 warnings)`、prettier clean、knip 无未用导出（只有既有的 1 条 `.css knip.json` 配置提示）、`i18n key 存活检测通过：945 个叶子全活。`、`OK 仓库治理约定全过`
- 逐笔可二分：在途的 8 个 WIP 提交重整为 5 笔（底座 / 接入 adapter 与探活 / 前端 / live 用例 / 文档）后，逐个检出跑 `tests/test_model_config_*.py` + `test_admin_model_config_router.py`——底座那笔 `515 passed, 1 skipped`、接入 adapter 那笔 `643 passed, 1 skipped`；其后一笔只加前端、一笔只加模块级跳过的 live 用例、一笔只动文档。重整后的终态树与跑全量的树相比只差验收记录与计划进度这两处文档

**批次 3 本地评审处置之后重跑**（2026-12-09）

- 先红后绿：新写的与改写的 7 条断言先红在 RED 清单「本地评审处置」一行里，改完转绿
- 后端定向（12 个文件合跑）→ `543 passed, 1 warning in 30.21s`：`test_model_config_adapters_deepseek.py` 109（多出 5 条：链接不抬高截断判定、原始 PCM 不过 ffmpeg、200 里的 JSON 不当音频 ×2、WS 的原始 PCM 原样给），其余 11 个文件的条数不变
- 变异核查（`/tmp/mc-b3/mutate3.py`）→ `92 killed, 0 survived`：原 86 处 + 新分支 6 处（滤 markdown、向渠道要 pcm、PCM 时长公式、错误体不当音频、WS 的 pcm 不包头、识别时长的回退）；另有 3 处旧变异的匹配串随代码改写
- 后端全量 `cd backend && make test` → `11934 passed, 107 skipped, 632 warnings in 159.88s (0:02:39)`，退出码 0（比处置前多 5 条 passed = 新增的用例数）
- 根 `make check` → 退出码 0：`All checks passed!` + `1443 files already formatted`、eslint `✖ 120 problems (0 errors, 120 warnings)`、prettier clean、knip 无未用导出（只有既有的 1 条 `.css knip.json` 配置提示）、`i18n key 存活检测通过：945 个叶子全活。`、`OK 仓库治理约定全过`
- 前端本轮零改动，没有重跑前端套件；推送时 pre-push 钩子照常跑了前端测试与 typecheck

**批次 3 正式评审第 1 轮处置之后重跑**（2026-12-09）

- 先红后绿：缺 `websockets` 那条先红在 `ModuleNotFoundError: import of websockets.exceptions halted; None in sys.modules`（原始异常穿出，评审说的就是它）；搜索词超长那条先红在 `assert False is True`（`retryable` 原为 False）
- 后端定向（12 个文件合跑）→ `544 passed, 1 warning in 16.97s`：`test_model_config_adapters_deepseek.py` 110（多出 1 条：网关没装 `websockets`），其余 11 个文件的条数不变
- 变异核查（`/tmp/mc-b3/mutate4.py`）→ `95 killed, 0 survived`：上一轮 92 处 + 3 处 = 95——原先的 S1 随代码拆成「空搜索词不拦」与「超长不拦」两处，另加「超长不可换绑定」与「缺 websockets 当成可换绑定」
- 后端全量 `cd backend && make test` → `11935 passed, 107 skipped, 634 warnings in 88.86s (0:01:28)`，退出码 0（比上一轮多 1 条 passed = 新增的用例数）
- 根 `make check` → 退出码 0：`All checks passed!` + `1443 files already formatted`、eslint `✖ 120 problems (0 errors, 120 warnings)`、prettier clean、knip 无未用导出（只有既有的 1 条 `.css knip.json` 配置提示）、`i18n key 存活检测通过：945 个叶子全活。`、`OK 仓库治理约定全过`
- 前端只改了一个英文标签：`pnpm exec vitest run tests/unit/core/console tests/unit/components/workspace/console` → `Test Files 19 passed (19)` / `Tests 223 passed (223)`；`pnpm check` → `✖ 120 problems (0 errors, 120 warnings)` + `All matched files use Prettier code style!`；`node scripts/check_i18n_keys.mjs` → `i18n key 存活检测通过：945 个叶子全活。`
- 第一个 head `7e4df6a6` 的 PR 侧 CI（第 1 轮处置前）→ 七项全 pass（`lint-frontend / review / e2e-tests / frontend-unit-tests / quick-checks / backend-unit-tests / perf-budgets`）

**批次 3 正式评审第 2 轮处置之后重跑**（2026-12-09）

- 先红后绿：搜索那两条先红在 `assert False is True`（`gateway_timeout_error` / `server_error` 的 `retryable` 原为 False）；流式上限那条先红在 `AttributeError: … has no attribute 'MAX_STREAM_BYTES'`
- 后端定向（12 个文件合跑）→ `549 passed, 1 warning in 17.13s`：`test_model_config_adapters_deepseek.py` 115（多出 5 条：搜索 200-body 里的错误对象 4 个参数、流式上限 1 条），其余 11 个文件的条数不变
- 变异核查（`/tmp/mc-b3/mutate5.py`）→ `97 killed, 0 survived`：上一轮 95 处 + 2 处（搜索 200-body 里的临时错误不可换绑定、流式上限去掉）
- 后端全量 `cd backend && make test` → `11940 passed, 107 skipped, 634 warnings in 101.60s (0:01:41)`，退出码 0（比上一轮多 5 条 passed = 新增的用例数）
- 根 `make check` → 退出码 0：`All checks passed!` + `1443 files already formatted`、eslint `✖ 120 problems (0 errors, 120 warnings)`、prettier clean、knip 无未用导出（只有既有的 1 条 `.css knip.json` 配置提示）、`i18n key 存活检测通过：945 个叶子全活。`、`OK 仓库治理约定全过`
- 前端本轮零改动
- 第二个 head `f4c528dd` 的 PR 侧 CI（第 2 轮处置前）→ 七项全 pass、可合并
- 第三个 head `57a530e6` 的 PR 侧 CI（第 3 轮处置前）→ `backend-unit-tests` 第一次 `1 failed, 11941 passed, 105 skipped`：红的是 `tests/test_lead_agent_prompt.py::test_clear_cache_does_not_spawn_parallel_refresh_workers`（`assert 2 == 1`），与本次改动无关；`gh run rerun --failed` 后七项全 pass、可合并

**批次 4**（分支 `model-config-4-volcengine`，从 main `75bddef4` 开出，2026-12-09）

- 后端定向（17 个文件合跑）→ `731 passed, 1 skipped, 1 warning`：`test_model_config_adapters_volcengine.py` 121、`test_model_config_adapters_deepseek.py` 116、`test_model_config_adapters_360.py` 91、`test_admin_model_config_router.py` 75、`test_model_config_probing.py` 59、`test_model_config_store.py` 43、`test_model_config_capabilities.py` 40、`test_model_config_schemas.py` 29、`test_model_config_voices.py` 29、`test_model_config_dispatch.py` 27、`test_model_config_materialize.py` 26、`test_model_config_tools.py` 26、`test_bash_secret_injection.py` 25、`test_model_config_registry_clock.py` 16、`test_model_config_media_types.py` 7、`test_model_config_run_e2e.py` 1；那 1 条 skipped 是 live 用例文件的模块级跳过（warning 是 langgraph 既有的弃用提示）
- 行为级 → 真跑本机 ffmpeg 的归一化用例（`test_other_containers_are_normalised_to_16khz_pcm_first`：mp3 → 16 kHz 单声道 PCM → 分包）；探活用例经真实路由 `POST /api/admin/capability-bindings/{id}/probe`，上游是 `httpx.MockTransport`（实时识别那两条的 WebSocket 是打桩的）；发包节奏用例按真实时钟断言（0.4 秒的录音：第 N 包在录音里第 N×100 毫秒的位置才发、最后一包的时长走完才请求收尾）
- 变异核查（`/tmp/mc-b4/mutate6.py`）→ 首轮 `100 killed, 7 survived`；7 处存活都是测试缺口，补 6 条用例并做一处实现调整后复跑（7 处 + 相邻 6 处）`13 killed, 0 survived`——合计 107 处全部被杀
- 逐笔可二分：六个提交各自单独检出跑 model-config 相关套件——`51ed4500`（WS 公共件，用通配选当时存在的 19 个文件）`679 passed, 2 skipped`、`5dbd398b`（三个 adapter）`712 passed`、`6b785271`（登记与探活）`730 passed`、`ea0e5757`（沙箱白名单）`731 passed`、`35bc6423`（前端）`731 passed`、`690e9ae1`（live 用例）`731 passed`
- 后端全量 `cd backend && make test` → `12081 passed, 108 skipped, 635 warnings in 85.73s (0:01:25)`，退出码 0（比批次 3 合入时多 141 条 passed、1 条 skipped）
- 根 `make check` → 退出码 0：`All checks passed!` + `1450 files already formatted`、eslint `✖ 120 problems (0 errors, 120 warnings)`、prettier clean、knip 无未用导出（只有既有的 1 条 `.css knip.json` 配置提示）、`i18n key 存活检测通过：948 个叶子全活。`、`OK 仓库治理约定全过`
- `cd frontend && pnpm check` → `✖ 120 problems (0 errors, 120 warnings)` + `All matched files use Prettier code style!`（tsc 无输出）
- 前端全量 `cd frontend && pnpm exec vitest run` → `Test Files 337 passed (337)` / `Tests 2844 passed (2844)`

**批次 4 本地评审处置之后重跑**（2026-12-09）

- 先红后绿：结果列表那四条先红在 `DID NOT RAISE … AdapterError` / `TypeError: 'int' object is not iterable`，预算那条先红在 `AttributeError: … has no attribute '_budget'`
- 后端定向（17 个文件合跑）→ `740 passed, 1 skipped, 1 warning in 30.37s`：`test_model_config_adapters_volcengine.py` 130（多出 9 条：结果列表不是数组 ×4、调用方中途取消、预算 ×4），其余 15 个文件的条数不变
- 变异核查（`/tmp/mc-b4/mutate6.py`）→ 新增 5 处全部被杀（结果列表的类型校验、预算拿掉收尾 / 余量 / 连发折算、监听任务的清理），累计 112 处全部被杀
- 逐笔可二分：`c9512518`（搜索修复）`535 passed`、`9445b3ab`（预算与清理的用例）`540 passed`——各自单独检出跑 7 个相关文件，后一笔比前一笔多 5 条（另 4 条在第一笔里）
- 后端全量 `cd backend && make test` → `12090 passed, 108 skipped, 634 warnings in 83.44s (0:01:23)`，退出码 0（比处置前多 9 条 passed = 新增的用例数）
- 根 `make check` → 退出码 0：`All checks passed!` + `1450 files already formatted`、eslint `✖ 120 problems (0 errors, 120 warnings)`、prettier clean、knip 无未用导出（只有既有的 1 条 `.css knip.json` 配置提示）、`i18n key 存活检测通过：948 个叶子全活。`、`OK 仓库治理约定全过`
- 前端本轮零改动，没有重跑前端套件；推送时 pre-push 钩子照常跑了前端测试与 typecheck
- head `df4146a7` 的 PR 侧 CI（正式评审第 1 轮处置前）→ 七项全 pass：`e2e-tests` / `perf-budgets` / `quick-checks` / `lint-frontend` / `frontend-unit-tests` / `review` / `backend-unit-tests`

**收尾**（分支 `model-config-wrap`，从 main `f367632d` 开出，2026-12-09）——只动文档、注释与 docstring：计划移出 `pending/`、指向旧路径的 10 处注释改成新路径、PR #109 评审第 1 轮那条注释、changelog 定稿与三栏清单。

- 后端全量 `cd backend && make test` → `12090 passed, 108 skipped, 634 warnings in 82.65s (0:01:22)`，退出码 0（与批次 4 本地评审处置之后相同——没有逻辑改动）
- 根 `make check` → 退出码 0：`All checks passed!` + `1450 files already formatted`、eslint `✖ 120 problems (0 errors, 120 warnings)`、prettier clean、`i18n key 存活检测通过：948 个叶子全活。`、`OK 仓库治理约定全过`
- `python3 scripts/archive_docs.py`（dry-run）→ `归档：无上月及更早的 dated 文件/目录，无操作`
- 前端零改动，没有重跑前端套件

**补：音色端到端的 opt-in live 用例**（分支 `model-config-live-voice`，从 main `29fa978b` 开出，2026-12-09）——只加一个默认跳过的测试文件与文档，没有逻辑改动。

- 默认运行 `cd backend && pytest tests/test_model_config_live_voice.py -q` → `1 skipped, 1 warning`（模块级跳过）
- **离线验接线**（不入库的一次性检查：用一个 pytest 插件把 adapter 的 HTTP 传输换成 `httpx.MockTransport`，回半秒的 WAV；`RUN_LIVE=1` + 占位 Key）→ `FAKE_UPSTREAM_REQUESTS=1 [('POST', '/v1/tools/tts')]` / `1 passed, 1 warning`：管理端写库 → 真实名册时钟的第一份快照 → 合并视图（静态 4 条 + `deepseek:stella`）→ 准入与默认音色 → 真 adapter → 本机 ffmpeg 转成 mp3（3284 字节、`ID3` 头）→ 账本一行 `('deepseek_tts', 'success', {… 'voice_id': 'deepseek:stella', 'char_count': 4})`。一个请求都没有出网；真实上游没有打
- 后端全量 `cd backend && make test` → `12090 passed, 109 skipped, 640 warnings in 141.21s (0:02:21)`，退出码 0（比收尾时多 1 条 skipped = 这个文件的模块级跳过）
- 根 `make check` → 退出码 0：`All checks passed!` + `1451 files already formatted`、eslint `✖ 120 problems (0 errors, 120 warnings)`、prettier clean、`i18n key 存活检测通过：948 个叶子全活。`、`OK 仓库治理约定全过`。第一次在新工作树里红在 `sh: eslint: command not found`——那里没有 `node_modules`，与改动无关（本轮前端零改动）；链上依赖后重跑全过

付费调用 → 0 笔（1a、1b、2、3、4 都是；补写的 live 用例也只用假上游验过接线）

**付费 live 补跑**（分支 `model-config-live`，从 main `dc6c20da` 开出，2026-12-09）——只跑 opt-in 的 live 用例并回填文档。密钥取自用户授权的备份快照 `.env`：按变量名逐个取、只进当前 shell 的环境变量（不进 argv、不 `source` 整个文件）；每次跑完都核对过命令输出与 JUnit XML 里不含密钥。

- `tests/test_model_config_live.py`（计划第 377 行）：`RUN_LIVE=1 MC_LIVE_BASE_URL=https://api.360.cn/v1 MC_LIVE_MODEL=qwen/qwen3.8-flash MC_LIVE_API_KEY=<key> cd backend && PYTHONPATH=. uv run --no-sync pytest tests/test_model_config_live.py -q -p no:cacheprovider --junitxml=/tmp/llm-live.xml`（改完参数后的第二次用 `--junitxml=/tmp/llm-live-rerun.xml`）——**第一次失败，改用例参数后第二次通过**：
  - 第一次：上游用项目默认的 360（`MC_LIVE_BASE_URL=https://api.360.cn/v1`、`MC_LIVE_MODEL=qwen/qwen3.8-flash`）→ `1 failed in 4.64s`：`AssertionError: 真实上游要有回话`，`assert (True and '')`。run 走完，`/api/models` 的名册是 `['m-seed', 'm-live']`，解析出的模型是 `(qwen/qwen3.8-flash, https://api.360.cn/v1)`，但最后一条消息的 `content` 是空串。
  - 原因：360 的 `qwen3.8-flash` 默认开思考，16 个输出 token 全花在推理上（生产 `config.yaml` 给这个模型配了 `when_thinking_disabled: extra_body.thinking.type=disabled` 才关思考，而用例只传了 `max_tokens=16`）。**是用例参数的问题，不是实现缺陷**——管理端加的模型经名册物化、真实 provider 客户端、agent 图都按预期工作。
  - 修法：用例的绑定参数加 `when_thinking_disabled`（`LLMParams` 里已声明的字段，管理员在控制台的「高级参数」里本来就能配），`max_tokens` 仍为 16。
  - 第二次（用户批准重跑）→ `1 passed, 2 warnings in 4.52s`；JUnit 属性 `live_usage = {'input_tokens': 29, 'output_tokens': 3, 'total_tokens': 32, 'input_token_details': {'audio': 0, 'cache_read': 0}, 'output_token_details': {'audio': 0, 'reasoning': 0}}`、`live_reply = {'chars': 7, 'finish_reason': 'stop', 'has_reasoning_content': False}`。
- `tests/test_model_config_live_volcengine.py`（计划第 381 行的豆包部分；只配了语音 Key，搜索 / 网页解析两条按设计跳过）：`RUN_LIVE=1 MC_LIVE_DOUBAO_EXTRA=1 MC_LIVE_DOUBAO_SPEECH_API_KEY=<语音 Key> cd backend && PYTHONPATH=. uv run --no-sync pytest tests/test_model_config_live_volcengine.py -q -p no:cacheprovider --junitxml=/tmp/doubao-live.xml` → `3 passed, 2 skipped, 6 warnings in 8.74s`（退出码 0）。上游回报（JUnit 属性）：
  - 语音：文本 `今天上海的天气怎么样？`（带标点）、句级时间戳 `[(0, 2162, '今天上海的天气怎么样？', 0)]`、已处理时长 2164 ms——按官方示例的嵌套 `session.create` 真实建会话成功，默认不给字词时间戳。
  - 两秒静音：`EmptyResult: 没有识别出任何内容。 (duration_ms=2000)`——正常收尾、不报错。
  - 连发 + 字词时间戳：文本 `明天北京的天气怎么样？`（整句都在）、10 个字各带起止毫秒（`('明', 80, 280)` … `('样', 1840, 1960)`）。
- `tests/test_model_config_live_deepseek.py`（计划第 381 行的 DeepSeek 部分）：`RUN_LIVE=1 MC_LIVE_DEEPSEEK_API_KEY=<key> cd backend && PYTHONPATH=. uv run --no-sync pytest tests/test_model_config_live_deepseek.py -q -p no:cacheprovider --junitxml=/tmp/deepseek-live.xml` → `7 passed, 8 warnings in 13.76s`（退出码 0）。五个协议族加 WebSocket 传输全部对上真实上游，**没有发现适配器缺陷**。上游回报（JUnit 属性）：
  - 搜索：3 条结果，链接 `https://api-docs.deepseek.com/zh-cn/news/news250115/…`、`https://api-docs.deepseek.com/zh-cn/api/create-response/`、`https://api-docs.deepseek.com/zh-cn/updates.md#1`，条目带摘要。
  - 抓取：`https://example.com` 读出 934 字符，含 `Example Domain`，`pages == 1`。
  - 文档识别：自渲染的 PNG 读出 `Hello SuperTrainer 20`（图上写的是 `Hello SuperTrainer 2026`，字号 32、画布宽 320，文字墨迹要延伸到 x=369、末两位出画布——读出的与可见内容一致，不是识别缺陷；断言只要求含 `SuperTrainer`），`pages == 1`。
  - 语音合成（REST，两种容器各一次）：mp3 10220 字节（`ID3` 头）、wav 115244 字节（16 位 PCM，2400 ms），计费字符 18（`你好，语音识别测试` 9 个字 × 2——是 adapter 的近似口径，上游不回这个数）。
  - 语音合成（WebSocket，音色 `tide`）：握手带 `Authorization` 头**真连成功**，收二进制音频帧到 `finish`，得到 96044 字节的 16 位 PCM WAV——WS 传输第一次连真实上游。
  - 语音识别（先合成再识别）：文本 `今天上海的天气怎么样？`（带标点），无时间戳（`utterances == ()`）；mp3 先在网关里归一成 PCM WAV 再上传。
  - 静音：两秒静音回 `EmptyResult: 没有识别出任何内容。`——与豆包实时识别同一口径。
- `tests/test_model_config_live_voice.py`（计划第 379 行「音色端到端」）：`RUN_LIVE=1 MC_LIVE_DEEPSEEK_API_KEY=<key> cd backend && PYTHONPATH=. uv run --no-sync pytest tests/test_model_config_live_voice.py -q -p no:cacheprovider --junitxml=/tmp/voice-live.xml` → `1 passed, 2 warnings in 2.38s`（退出码 0）。上游回报（JUnit 属性）：合并视图 5 条（静态 4 条豆包 + `deepseek:stella`）→ 准入并设为默认音色 → `tts_bridge` 真合成「你好」得到 3788 字节（`494433` = `ID3` 头）、时长 0.93 秒 → 成本账本记一行 `('deepseek_tts', 'success', {'model': 'stella', 'voice_id': 'deepseek:stella', 'binding': 'DeepSeek 女声', 'char_count': 4})`。DeepSeek 音色没有字级时间戳，SRT 字符数 0。
- `tests/test_model_config_live_volcengine.py` 的搜索 / 网页解析两条（计划第 381 行的豆包部分；只配搜索 Key，识别三条按设计跳过、不再付费）：`RUN_LIVE=1 MC_LIVE_DOUBAO_SEARCH_API_KEY=<key> cd backend && PYTHONPATH=. uv run --no-sync pytest tests/test_model_config_live_volcengine.py -q -p no:cacheprovider --junitxml=/tmp/doubao-search-live.xml` → `2 failed, 3 skipped, 6 warnings in 2.04s`（退出码 1）：
  - 搜索：`AdapterError: 搜索接口返回错误 700901：invalid api key`
  - 网页解析：`AdapterError: 网页解析接口返回错误 700901：invalid api key`
  - 两条都在鉴权层被拒、**未计费**。上游回的是 HTTP 200 + `ResponseMetadata.Error`（`CodeN=700901`），适配器按文档发 `Authorization: Bearer <key>`——请求形态没问题，是这把 Key 不被 `open.feedcoopapi.com` 认。经用户确认按「未实测」收尾，不换 Key 重跑。

## 未验证 / 待部署验证

- **探针没有打过真实上游**：`GET /models` 连通档与 `chat/completions` 最小调用只在 `httpx.MockTransport` 上验过；各家网关（360 / Ark / DeepSeek）对这两个端点的真实响应形态未实测（360 的 `chat/completions` 已由批次 1b 的 live 用例经 run 路径真实打过，见「付费 live 补跑」；探针自己发的请求形态仍未实测）。
- **`generate` 档固定发 `max_tokens=1`**：只认 `max_completion_tokens` 的模型、或思考型模型把这一个 token 全花在推理上的，会被探成「未通过」。属于保守的假阴性，未处理。
- **迁移只在临时 SQLite 上验过**（upgrade / downgrade / 幂等 / create_all 与 revision 同形）；部署库上的首次启动迁移是部署侧生效验证。
- **lifespan seed 是在打桩的 lifespan 下验的**（`langgraph_runtime` 换成只起临时库的桩）：真实启动链路里的 seed 属部署侧生效验证。
- **前端面板只过了 happy-dom 断言**，没有做浏览器端手工验收，也没有加 e2e。
- **日志边界**：INFO 及以上的应用日志不含明文或密文（有用例钉住）；DEBUG 级的 SQL echo 会打印绑定参数（密文）——SQLAlchemy / aiosqlite 的框架行为，对所有表一视同仁。

**批次 1b**

- **付费 live 已执行**（「管理员加一条 LLM → 实际 run 走通」的真实上游版本，2026-12-09）：对 360 的 `qwen/qwen3.8-flash` 真实跑通，命令与输出见「验收记录」的「付费 live 补跑」。实测到的上游行为：**360 的 `qwen3.8-flash` 默认开思考**，`max_tokens=16` 时回话是空串（推理内容不进 `content`），要按生产 `config.yaml` 的口径在绑定参数里配 `when_thinking_disabled` 才关掉；用例已按此改参数（`max_tokens` 仍是 16）。
- **真实上游只打了 360 一家**：真实 provider 客户端带库里的 env 引用凭据发请求这一段已对 360 验过；Ark / DeepSeek 的真实响应形态仍未实测。`source=encrypted` 的加密凭据走真实上游仍未验（这次用的渠道凭据是 env 引用）。
- **生图 / 生视频的「待重启」**只在构造出的 `VideoGenConfig` 与管理端状态上断言过，没有在真实进程里重启验证 provider registry 换值。
- **运行时名册切换的迁移前后对比**（风险项「静默换模型」）：只在临时 SQLite 上用样例名册验过「seed 的名册物化回来同序同键」；真实部署的名册快照对比是部署侧生效验证。
- **前端新增的四个状态提示只过了 happy-dom 断言**，没有做浏览器端手工验收。

**批次 2**

- **360 的四个接口都没打过真实上游**：请求构造与响应解析只在 `httpx.MockTransport` 上按文档与样例响应验过。智搜的响应信封官方没给 schema，解析器是按常见形态写的，**实测后要回填**；录音识别的本地文件输入（`data:` URL）文档未写，待实测。
- **探活没有真发过**：识别探针送的是 200ms 静音，真实上游对静音回「空结果」还是「报错」未实测——回报错的话探活会把一条好绑定判成未通过。
- **网页分析（browser 工具）的「有损」没在真实页面上量过**：读不到正文时按空结果交给下一条绑定（账本记成功并标 `empty`），这一条分支只在桩上验过。
- **360 流式合成的成功码形态没有实测**：第 4 轮评审指出网关会把成功码下发成 `"0"` 或空串（出处是豆包客户端的一次审计），adapter 据此做了归一化；360 网关真实下发的是哪种形态、`SessionFinish` 的 `20000000` 会不会透传，都只在用例里按这些形态验过。
- **渠道音色已真实出过声（DeepSeek，2026-12-09）**：合成 → 落盘 → 时长 → 账本的链路对真实上游走通了（见「验收记录」的「付费 live 补跑」）；**360 流式合成真实回报的时间戳单位与对齐仍未实测**（真实出声用的是 DeepSeek，它没有字级时间戳，SRT 字符数 0）。
- **ViMax 任务的前端选择器仍会列出渠道音色**（后端在试听 / 提交时拒绝并说明原因），见「与计划的偏差」。
- **音色工坊没有接渠道音色**（生产路由不在 allow 内，只认 `doubao:` 前缀）：工坊的选择器里看不到渠道音色，这是有意的，见「与计划的偏差」。
- **「音色端到端」的付费 live 已执行**（计划验证清单行为级第 5 条，2026-12-09）：`backend/tests/test_model_config_live_voice.py` → `1 passed`——真实渠道音色「新增渠道 + 上架音色 → 选择器可见 → 可作默认音色 → 真合成一次 → 成本账本记一行」，只合成「你好」两个字（DeepSeek 语音合成，4 个计费字符，约 ¥0.0012），重试关掉、不管成败只打一次上游。命令与上游回报见「验收记录」的「付费 live 补跑」。

**批次 3**

- **五个 adapter 已对真实上游验过**（2026-12-09，`7 passed`；命令与逐条上游回报见「验收记录」的「付费 live 补跑」）：搜索信封、抓取的正文、文档识别、语音合成的两种容器与 WAV 头、语音识别（含静音）都与实现一致，**没有发现适配器缺陷**。
- **WebSocket 传输已真连**（2026-12-09）：握手带 `Authorization` 头、`text` / `finish_text` 两帧、二进制音频帧到 `finish`——真实上游收下 96044 字节的 16 位 PCM WAV。
- **截断检测的阈值仍没有真实语速校准**：每秒 8 个音节是保守估计。它依赖上游 `filter_markdown` 的实际行为（整条链接去掉还是只去地址）——文档没写，这里按「读出来的最少」估，只会漏判、不会把好音频判坏；live 用例没有覆盖这一段。
- **网关镜像里的 mp3 编解码没在镜像里实测**：转码用例真跑了本机 ffmpeg；镜像里的 ffmpeg 来自发行版软件包（`backend/Dockerfile` 的 `apt-get install ffmpeg`），部署后跑一次渠道音色试听确认。
- **计费字符是近似口径**（CJK 及其后的字符算 2、其余算 1）：实测 `你好，语音识别测试` 9 个字算 18（含全角逗号）——上游不回这个数，全角标点怎么算以账单为准。

**批次 4**

- **实时识别已对真实上游验过**（2026-12-09，3 笔，见「验收记录」的「付费 live 补跑」）；**搜索 / 网页解析仍未实测**：2026-12-09 拿备份快照里的 `VOLCENGINE_SEARCH_API_KEY` 真调过一次，两条都在鉴权层被上游拒掉（`700901 invalid api key`，未计费）——适配器按文档发 `Authorization: Bearer <key>`（`adapters/volcengine_base.py`），请求形态没问题，是这把 Key 不被 `open.feedcoopapi.com` 认（语音那把 36 字符、UUID 形态的 Key 能调通实时识别；这把 46 字符）。所以这两个 adapter 仍只在 `httpx.MockTransport` 上验过（照官方文档与官方的本地文件示例写的，文档 2026-12-09 下载），信封与真实上游的出入仍未验。经用户确认按「未实测」收尾，不换 Key 重跑。
- **`session.create` 的嵌套照官方示例写，实测通过**：文档的请求说明把 `transcription` / `turn_detection` 写成与 `format` 平铺，官方示例嵌在 `session.audio.input` 下面——按示例实现，真实上游建会话成功并正常识别（文本带标点、句级起止来自 `speech_started` / `speech_stopped`）。
- **静音时上游的行为（实测）**：两秒静音回 `EmptyResult`（带 `duration_ms=2000`）并正常收尾，不报错。探活送的 200 毫秒静音走的正是这条路，`adapters/probing.py` 把 `EmptyResult` 判为通过——这个假设成立。
- **字词时间戳与连发实测通过**：连发模式下整句都被处理（文本完整），`show_words_timestamps` 打开时每个字带起止毫秒。**长音频（十几分钟）在默认节奏下的表现仍未实测**；连发模式的时间预算没有给上传本身留时长（慢上行会先撞预算）这一点也没有实测。
- **同一把 openspeech Key 能调实时识别（实测）**：备份快照里的 `VOLCENGINE_VOICE_ACCESS_KEY` 直接调通了实时识别，说明这把 Key 所在的账号已开通；别的账号仍要在语音控制台确认开通。
- 归一化用例真跑了本机 ffmpeg；网关镜像里的那一份见批次 3 的说明。
- 拿到有效的「按量后付费」Key 后，搜索 / 网页解析两条的补跑命令（合计约 ¥0.023；识别三条已跑，不再需要语音 Key）：

  ```sh
  RUN_LIVE=1 MC_LIVE_DOUBAO_SEARCH_API_KEY=<key> \
    cd backend && PYTHONPATH=. uv run pytest tests/test_model_config_live_volcengine.py -q --junitxml=/tmp/doubao-live.xml
  ```

## 付费调用记录

批次 1a：0 笔（探针全部走 MockTransport）。

批次 1b：2 笔（2026-12-09，360 `qwen/qwen3.8-flash` 的 `chat/completions`，各 `max_tokens=16`）——第一次回话为空（推理吃掉了输出预算），第二次关思考后回话 7 字符；第二次上游回报 input 29 / output 3 tokens（第一次的用量没落进 JUnit——断言在记录之前就失败了）。360 的牌价未查，两次合计几十个 token 的量级远低于 ¥0.001，实际以账单为准。

批次 2：1 笔（2026-12-09，DeepSeek 语音合成「你好」，音色 `stella`，4 个计费字符，按 ¥3 / 万约 ¥0.0012）——「音色端到端」的 live 用例。四个 360 adapter 与探活仍是 0 笔（本机没有 360 凭据，全部走 `httpx.MockTransport`）。

批次 3：9 笔（2026-12-09，DeepSeek 开放平台）：搜索 1 次（¥0.005）、抓取 1 次（¥0.005）、文档识别 1 页（¥0.0015）、语音合成 4 次（两种容器各 1 次 + WebSocket 1 次 + 识别用例里先合成 1 次，计费字符 18 + 18 + 10 + 20 = 66，按 ¥3 / 万约 ¥0.0198）、语音识别 2 次（合成的音频约 2–3 秒 + 两秒静音，时长没落 JUnit，按 ¥0.78 / 小时约 ¥0.001）。合计约 ¥0.032，按官方牌价估算、实际以账单为准——用例 docstring 写的「合计不到 ¥0.02」是按 3 段合成估的，实际是 4 段。

批次 4：3 笔（2026-12-09，豆包实时识别）：语音 2.16 秒、两秒静音、连发 2.1 秒，合计约 6.3 秒音频，按 ¥1 / 小时约 ¥0.0018。搜索 / 网页解析各真调过 1 次，但都在鉴权层被上游拒掉（`700901 invalid api key`），**未计费**。

2026-12-09 补跑合计：约 ¥0.035（估算，实际以账单为准）。

## 部署注意项

- 首次启动会 seed：启动日志有 `model-config seeded from config.yaml: N model(s) …`；yaml 里直接写明文 key 的模型会有 `model-config seed: 模型 … 未复制密钥` 的 warning，需在「模型渠道」里补一条凭据。
- 加密凭据依赖 `CREDENTIAL_ENCRYPTION_KEY`；未配置时管理台里「加密」来源是灰的。
- 回滚：本批不改变运行时行为，无需回滚动作；库表与审计保留。

**批次 1b**

- 升级并重启后运行时默认读库：首次启动 seed（日志 `model-config seeded from config.yaml: …`），随后 `model-config registry: 运行时名册取自数据库（N 个对话模型，version=…）`。之后管理员在两个页签里的改动约 3 秒内生效，无需重启。
- 思考型模型要在绑定的「高级参数」里配 `when_thinking_disabled`（如 360 的 `qwen3.8-flash`：`{"extra_body": {"thinking": {"type": "disabled"}}, "reasoning_effort": "minimal"}`，与生产 `config.yaml` 里这个模型的写法一致）——2026-12-09 实测该模型默认开思考，输出预算小的时候回话是空串。
- 回滚开关：环境变量 `MODEL_REGISTRY_SOURCE=yaml` + 重启——名册回到 `config.yaml`，库表与审计保留；管理页顶部会显示「运行时名册当前读 config.yaml」。
- 启动日志出现 `model-config registry: 库快照构建失败（…），运行时先服务 config.yaml 基线：…` 时服务照常起，运行时用 yaml 基线，管理页顶部有红条与原因；按原因修好后在管理台保存一次即恢复读库。
- `CREDENTIAL_ENCRYPTION_KEY` 换过或缺失：加密凭据解不出来——普通对话模型绑定不进名册（管理页有提醒），系统默认解不出来则整份名册不换（沿用上一份或降级）。
- 生图 / 生视频的渠道与模型改完**要重启网关**才生效，管理页会提示「待重启」。
- 冷却与名册时钟都是进程内的：只支持单 worker 网关（`GATEWAY_WORKERS>1` 本就不受支持）。

**批次 2**

- 库里没有任何工具类绑定时行为与原来一致。管理员加了绑定并启用后：名册取自库时 agent 的搜索 / 抓取改走名册（约 3 秒生效），`config.yaml` 的 `tools:` 段里同名的 DDG / Jina 让位；回滚用 `MODEL_REGISTRY_SOURCE=yaml` + 重启，搜索 / 抓取回到 `tools:` 段。
- 工具类协议的探活是**一次最小的真实调用**（会出钱、有 10 秒冷却与每日上限），管理台的保存后探活会提示；结论不进成本页。
- 上架 TTS 绑定后渠道音色进视频任务的选择器（音色工坊本期不列）；要先给它配价（360 是 `qihu_tts`，按字；火山 openspeech 走 `doubao_tts`），否则成本页标 unpriced。渠道音色的并发默认 3，可在绑定参数 `concurrency` 里调。
- ViMax 任务不支持渠道音色：试听 / 新建 / 改盘面 / 生成音频都报「ViMax 视频暂不支持渠道音色，请改选豆包音色或克隆音色」；ViMax 的默认音色仍是豆包。
- 豆包没配 `VOLCENGINE_VOICE_ACCESS_KEY` 时，标准视频链的默认音色会落到该语种优先级最高的上架渠道音色（此前是直接失败）。
- 成本页「素材生成调用」面板现在含搜索 / 抓取 / 识别的调用（标题文案未改）。

**批次 3**

- DeepSeek 的渠道用 Bearer 凭据，建议 env 名 `DEEPSEEK_API_KEY`（与对话模型同一把 key）；渠道 = 账号 + 端点 + 协议族，五个工具类协议族各建一条渠道。
- 配价：搜索 / 抓取 / 文档识别 / 语音识别没有模型档位，用**渠道级价目行**（`model_id` 留空）——按「上游模型」一栏的显示名去建模型级价目行是查不到的。官方牌价（2026-12）：搜索 / 抓取 ¥5 / 千次、文档识别 ¥1.5 / 千页、语音识别 ¥0.78 / 小时（限时 5 折）、语音合成 ¥3 / 万计费字符（限时 5 折）；语音合成按音色 id（`stella` / `tide`）建模型级的 `per_kilo_char` 价目。
- 网关镜像里要有 ffmpeg（视频链本就依赖）：mp3 落盘、mp3 / 视频录音送识别前的归一都靠它，并且要带 mp3 编码器。
- 语音识别单段最长 120 秒、最大 8 MiB：更长的录音要先切段，工具层没有自动切。
- DeepSeek 的音色没有字级时间戳（字幕回落到句级）、任务语速对它不生效——管理台的绑定表单里有这些说明；默认传输是 REST，经代理出网时流式响应被掐断的话把绑定参数 `transport` 改成 `ws`。
- `websockets` 目前只是 `uv.lock` 里的传递依赖：批次 3 的 WS 传输（默认不用）与批次 4 的豆包 realtime 识别都靠它，显式声明一事记在 backlog（`pyproject.toml` 不在本计划 allow 内）。

**批次 4**

- 豆包的搜索 / 网页解析用「豆包搜索」控制台的 Bearer Key（建议 env `VOLCENGINE_SEARCH_API_KEY`），搜索与解析各建一条渠道（同一个预设、不同的协议族）。实时识别用语音控制台那把 API Key（`VOLCENGINE_VOICE_ACCESS_KEY`，握手头 `X-Api-Key`），与 openspeech TTS 同在 `volcengine` 预设下——**同一条火山渠道上就能建识别绑定**，不必另建渠道。两把 Key 分属两个控制台，不通用。
- 配价：三个都没有模型档位，用**渠道级价目行**（`model_id` 留空）。官方牌价（2026-12-09 查）：搜索 ¥0.020 / 次（每账号每月 500 次免费额度，与网页解析共用）、网页解析 ¥0.003 / 次、实时识别 ¥1 / 小时（价目表按秒填：`1 / 3600 ≈ 0.000278`）。
- 网页解析**只有「按量后付费」的 Key 能调**：订阅套餐的 Key 调不了这个接口（绑定照常能建，调用时报接口错误、不换绑定）。
- 实时识别默认按音频时钟发包：识别一段 5 分钟的录音就要等 5 分钟，期间这条调用一直占着；超过 15 分钟的录音不在这条渠道上识别——排了别的识别绑定就交给它，没有就报错。
- 实时识别要在语音控制台**开通**并按音频时长计费：同一把 openspeech Key 没开通时，探活会按上游回的错误判未通过。
- 沙箱宿主注入现在放开 `ASR_360_API_KEY`：宿主环境里配了这个变量、且当前 Agent 的白名单里有 video-dl 时，bash 工具会把它注进去（回显打码）。没配这个变量的部署行为不变。

## 收尾：三栏清单

五批全部合入后的盘点（2026-12-09）。逐批的细节在上面各节；这里只回答三个问题——做成了什么、哪些只是「在桩上验过」、哪些要等部署之后才能验。

### 已实现

- **数据与写入口**（批次 1a）：模型渠道 / 渠道凭据 / 能力绑定三张表（外加审计、baseline、版本戳表）与幂等迁移；store（乐观锁、停用守卫、不提供硬删、系统默认强制 `models[0]`）；凭据只存 env 变量名或 AES-GCM 密文；管理员 API 19 个端点；两档探针（结论只进审计表，不写成本账本）；首启 seed；控制台「模型渠道」「能力配置」两个管理员页签。
- **运行时物化**（批次 1b）：harness 侧名册 overlay 与绑定级回退；库 → 运行时名册的物化层；名册时钟（第一份快照在 lifespan `yield` 之前 await，之后每 3 秒对一次版本戳；构建失败显式降级到 yaml 基线）；`/api/models` 的 `registry_source` 三态；`MODEL_REGISTRY_SOURCE=yaml` 回滚开关。
- **十二个工具类 adapter**：360 四个（智搜 / 网页分析 / 流式语音合成 / 录音识别，批次 2）、DeepSeek 五个（网页搜索 / 网页抓取 / 文档识别 / 语音合成 / 语音识别，批次 3）、豆包三个（网页搜索 / 网页解析 / WebSocket 实时语音识别，批次 4）。能力表里声明的协议族全部登记了组合，没有「选得到却建不了」的。
- **能力分发与工具**：按绑定优先级最多试 2 条，按错误语义决定换不换绑定，每次尝试记一行账本；搜索 / 抓取 / 语音识别 / 文档识别挂成 agent 工具（名册取自库时）。
- **探活**：每个 adapter 家族都有探针（除了自己写账本的 `openspeech_tts`）；工具类协议只有「真实调用」一档。
- **计价**：搜索 / 抓取 / 文档识别 / 语音识别四种媒体类型贯穿计价与成本页；成本页的 provider 显示名齐了。
- **音色**：`list_voices()` 合并视图；渠道音色进视频任务的选择器，经 `tts_bridge` 合成并记账；`_tts_concurrency` 按渠道限流档位。
- **收尾**：沙箱宿主密钥白名单补 `ASR_360_API_KEY`；`backend/docs/BACKEND_MODULE_NOTES.md` 有 model_config 模块一节；`backend/AGENTS.md` 的 TTS 红线文案已更新。

### 未验证（只在桩上验过，或根本没验）

- **付费 live 已补跑**（2026-12-09，估算合计约 ¥0.035）：四个 opt-in 文件都跑过——LLM（360）`1 passed`（第一次因思考型模型回话为空，改用例参数后通过）、DeepSeek 五项 `7 passed`、音色端到端 `1 passed`、豆包实时识别 `3 passed`；**豆包搜索 / 网页解析两条失败**（`700901 invalid api key`，未计费），经用户确认按「未实测」收尾、不换 Key 重跑。六种热生效能力（LLM / TTS / ASR / OCR / 搜索 / 抓取）现在各有一条真实调用断言。
- **十二个 adapter 里还有五个没打过真实上游**：360 的四个（智搜的响应信封、识别的本地文件输入、流式合成的成功码形态、网页分析的「有损」分支）与豆包的搜索 / 网页解析（Key 被上游拒）。DeepSeek 五个与豆包实时识别已对真实上游验过，没有发现适配器缺陷。
- **两条 WebSocket 路径都已真连**（2026-12-09）：DeepSeek 语音合成的 `transport: ws`（96044 字节 WAV 收到 `finish`）与豆包实时识别（建会话、识别、静音收尾、连发 + 字词时间戳）。
- **探针没有打过真实上游**；`generate` 档固定发 `max_tokens=1`，只认 `max_completion_tokens` 的模型或思考型模型会被探成未通过（保守的假阴性，未处理）。
- **豆包两把 Key 的前提只验了一半**：语音那把（`VOLCENGINE_VOICE_ACCESS_KEY`）实测能调通实时识别；搜索那把（`VOLCENGINE_SEARCH_API_KEY`）被 `open.feedcoopapi.com` 拒掉，所以「网页解析只有按量后付费的 Key 能调」这一条仍未验。
- **前端面板只过了 happy-dom 断言**：没有浏览器端手工验收，也没有 e2e。
- **沙箱宿主注入 `ASR_360_API_KEY`** 只在单测里验过。
- **两处已知的不完整**（allow 缺口，**2026-12-09 经用户确认按范围豁免**——ViMax 任务与声音分身不在项目范围内，见 `AGENTS.md`「不在范围内」）：ViMax 任务的前端音色下拉仍会列出渠道音色（后端在付费前拒绝）；音色工坊没有接渠道音色。

### 待部署验证（部署之后才能验）

- 部署库上的首次迁移与首启 seed（真实启动链路；启动日志 `model-config seeded from config.yaml: …`）。
- 运行时名册从「只读 yaml」切到「读库」前后的名册快照对比（真实部署的名册；风险项「静默换模型」）。
- 生图 / 生视频改完「待重启」之后，真实进程重启后 provider registry 换值。
- 网关镜像里的 ffmpeg（转码与归一）：镜像里的来自发行版软件包，要带 mp3 编码器——本地的转码用例用的是本机安装的那一份。
- `websockets` 在网关镜像里装没装（它只是 `uv.lock` 里的传递依赖）：没装时两条 WS 路径报「网关里没有安装 websockets」，其余不受影响。
- 部署侧若拿到有效的豆包搜索 Key（「按量后付费」），补跑 `test_model_config_live_volcengine.py` 的搜索 / 网页解析两条并回填本文件；其余 live 已在本地补跑完（2026-12-09）。
- 上线后抽查三类模型的花费非 0（风险项「静默不计费」）。
