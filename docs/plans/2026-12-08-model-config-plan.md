# 管理员端「八能力多渠道模型配置」实现计划（model-config）

> **状态**：**已执行**（2026-12-08 定稿，同日四轮外部评审各复审并修订一次，见「复审修订记录」至「四次复审修订记录」；2026-12-08 开工、执行基线 main `3c45d190`，执行前路径差集核对的结论与 allow 增补见「执行前差集核对」；**2026-12-09 五批全部合入 main**——1a PR #105 → `71f46c1b`、1b PR #106 → `6ee147d2`、2 PR #107 → `b8460cab`、3 PR #108 → `75bddef4`、4 PR #109 → `f367632d`，逐批进度见「执行进度」，执行记录见 `docs/changelog/changelog-2026-12-08-model-config.md`）。**没做完的**：验证清单已结清——2026-12-09 付费 live 补跑完成（四个 opt-in 文件都跑过，六种热生效能力各有一条真实调用断言）。仍未实测的一角：豆包搜索 / 网页解析（提供的 Key 被上游在鉴权层拒掉 `700901 invalid api key`、未计费，经用户确认按「未实测」收尾、不换 Key 重跑）与 360 的四个接口（本机没有 360 凭据）；生图 / 生视频的真实生成属部署侧生效验证。两处 allow 缺口（ViMax 任务的前端选择器过滤渠道音色、音色工坊接渠道音色）已按范围豁免——2026-12-09 用户确认 ViMax 任务与声音分身（voice_twin）不在项目范围内，见 `AGENTS.md`「不在范围内」，批次 2 的改动清单已全勾。**基线**：main `5522128e`（定稿时的 HEAD）。
> **TL;DR**：把模型与凭据的来源从 `config.yaml` 迁到数据库，新增「模型渠道 / 凭据 / 能力绑定」三张表与两个仅管理员可见的控制台页签；八种能力（LLM / 生图 / 生视频 / TTS / ASR / OCR / 搜索 / 抓取）各自可配多条渠道并按优先级回退。`config.yaml` 降为出厂基线，首次启动 seed 一次后以库为准；部署侧可用环境变量一键回滚。
> **关键决策**：① 保留 `AppConfig.models` / `get_model_config()` / `mode_defaults` 接口不变，库里的名册物化进内存快照（`create_chat_model` 是同步路径，不能查库）；② 显式「系统默认模型」取代 `models[0]` 的隐式语义；③ 密钥支持 `env` / `encrypted` 两种来源，迁移不复制任何明文；④ 生图 / 生视频沿用启动快照（保存后标「待重启」），其余六种能力改完即热生效；⑤ 「渠道」在代码与界面统一叫「模型渠道」，与既有 IM 通道区分。
> **影响面**：后端新增 `app/gateway/model_config/` 包与三张表（含 alembic 迁移）、`routers/admin_model_config.py`；改 `deerflow/config`（overlay 钩子）、`deerflow/tools`（五种能力的分发工具）；前端控制台加两个页签与对应面板；`config.example.yaml` 增补说明但不改 schema（不递增 `config_version`）。
> **风险定级**：高。动的是全平台模型解析路径与密钥存储；模型名被 10 处配置字段引用，`models[0]` 是约 15 处调用的隐式默认，必须靠行为级断言与迁移前后对比守住。

**执行进度**（执行中回填；每批的验收记录在 `docs/changelog/changelog-2026-12-08-model-config.md` 对应批次节）

| 批次 | 分支 | 进度 |
|---|---|---|
| 1a 底座 | `model-config-1a-foundation` | **已合入**（2026-12-09，PR #105 rebase 合入，合入后 head `71f46c1b`）——本地评审与正式评审第 1–3 轮已处置（三轮合计 15 条成立已修、3 条不改并说明、1 条登记 backlog），推送后的第 4 轮另修 6 条、婉拒 2 条（其中标 `critical` 的迁移一条实证不成立），CI 全绿后合入；记录见 changelog「批次 1a」 |
| 1b 物化层 | `model-config-1b-materialize`（从 1a 分支开出，已 rebase 到 main `71f46c1b`） | **已合入**（2026-12-09，PR #106 rebase 合入，合入后 head `6ee147d2`）——正式评审三轮已处置，上限外的第 4 轮（12 条 low）五条随批次 2 兑现、其余登记 backlog；改动清单 8 项全勾；验证清单里「管理员加一条 LLM → 实际 run」只完成了假上游的端到端，付费 live 未执行（本机无密钥，用例 opt-in）；记录见 changelog「批次 1b」 |
| 2 360 adapter + 音色目录 + 媒体类型 | `model-config-2-adapters`（从 main `6ee147d2` 开出） | **已合入**（2026-12-09，PR #107 rebase 合入，合入后 head `b8460cab`）——正式评审三轮已处置（`high` 1 条、`medium` 5 条成立已改，1 条受 allow 限制婉拒），上限外的第 4–6 轮另修 1 条 `high`（360 合成把字符串成功码当错误）与 5 条 `medium`，一条 low 改后撤回、其余登记 backlog；改动清单 17 项里 15 项全勾、2 项曾因缺 allow 只算部分完成（ViMax 任务的前端下拉过滤、音色工坊那一处消费方）——已按范围豁免结清（2026-12-09 用户确认 ViMax 任务与声音分身（voice_twin）不在项目范围内，见 `AGENTS.md`「不在范围内」）；「音色端到端」的付费 live 未执行（本机没有 360 凭据；opt-in 用例 2026-12-09 补写，同样未执行）；记录见 changelog「批次 2」 |
| 3 DeepSeek adapter | `model-config-3-deepseek`（从批次 2 分支开出，已 rebase 到 main `b8460cab`） | **已合入**（2026-12-09，PR #108 rebase 合入，合入后 head `75bddef4`）——三个 head、三轮评审：约定内的两轮 7 条（`medium` 1 条成立已改，`low` 6 条里 3 条改、3 条不改并说明），上限外的第 3 轮没有 `high`（1 条 `medium` 婉拒）；本地评审（draft 期间）另改 4 条；改动清单 5 项全勾；验证清单「adapter：每个协议族的请求构造与响应解析」DeepSeek 五个协议族已覆盖，「八能力各一条真实调用」的文档识别一项与 DeepSeek 四项在 `httpx.MockTransport` 上断言、opt-in live 用例已写好未执行（本机没有 DeepSeek 凭据）；记录见 changelog「批次 3」 |
| 4 豆包 adapter + 收尾 | `model-config-4-volcengine`（从 main `75bddef4` 开出） | **已合入**（2026-12-09，PR #109 rebase 合入，合入后 head `f367632d`）——11 笔提交逐笔可二分；转正式前的本地评审 4 条 `low`（2 条改、1 条记 backlog、1 条不改并说明）；正式评审第 1 轮 1 条 `low`（注释与行为不一致，留痕后随收尾 PR 改注释），CI 七项全绿后合入；改动清单 8 项全勾；验证清单「adapter」一项三家十二个协议族都已覆盖，「八能力各一条真实调用」的豆包三项在 `httpx.MockTransport` 与打桩的 WebSocket 上断言、opt-in live 用例已写好未执行（本机没有豆包凭据）；执行前核对了官方示例：realtime 识别的 `session.create` 嵌套与文档的平铺写法不同、官方对本地文件也按音频时钟发包，设计据此调整。记录见 changelog「批次 4」 |

**2026-12-09 付费 live 补跑**（分支 `model-config-live`）：上表各批合入时写的「付费 live 未执行」已补上——四个 opt-in 文件都跑过：LLM（360）`1 passed`、DeepSeek 五项 `7 passed`、音色端到端 `1 passed`、豆包实时识别 `3 passed`；豆包搜索 / 网页解析两条因 Key 被上游在鉴权层拒掉（`700901 invalid api key`，未计费）未实测。逐条上游回报与花费见 changelog「付费 live 补跑」与「付费调用记录」。

**Goal**：让管理员在后台自由配置多渠道、按能力绑定模型与端点，后台配置能真实作用到运行时，且可回滚、可审计、可探活。

**Architecture**：

- **现状**。名册只来自 `config.yaml` 的 `models:` 段；`AppConfig.models` / `get_model_config(name)` / `models[0]` 是全部读取的汇合点。生图 / 生视频由 `video_gen/providers/registry.py` 的线性 `if name == ... and config.<x>_api_key` 选类，启动时快照（`build_provider_registry`，`app.py:429`）。TTS 由 `voice_twin` 的启动期单例持有；音色目录是代码静态的 `_shared/voice_catalog.py:CURATED_VOICES`（视频侧经 `video_gen/orchestration/voices.py` 转成 dict）。搜索 / 抓取由 `tools:` 段的 `use:` 路径单选（现为 DDG + Jina，均无密钥）。约 10 个技能在沙箱内直连供应商，密钥靠宿主 env 注入（宿主自动注入白名单只有 `QIHU_API_KEY`、`VOLCENGINE_VOICE_ACCESS_KEY`；技能自身还声明 `ASR_360_API_KEY` / `ASR_360_BASE_URL`）。管理员端只有定价可写库。独立 worker 池（`production-worker` / `remotion-worker`）**不读**名册——`docker/` 下 0 处 `get_app_config` / `create_chat_model`（`backend/` 内命中很多，但那都在 gateway 进程）。

- **目标**。三张表 + 一个物化层 + 八个能力接口：

  ```
  模型渠道 ModelChannel     一个账号 / 一把 key + 默认 base_url + 协议族
  渠道凭据 ChannelCredential env 引用 或 AES-GCM 密文；支持多凭据与轮换
  能力绑定 CapabilityBinding 渠道 × 能力 × 上游模型/端点 + 参数 + 优先级 + 可见性 + 探针态
  ```

  运行时：读侧把库里的 LLM 条目物化进 `AppConfig.models`（保持接口不变），其余能力由分发工具在调用时按绑定解析。

- **数据模型**（字段与约束）

  | 表 | 关键列 | 约束 |
  |---|---|---|
  | `model_channels` | `id`、`name`（唯一）、`protocol_family`、`base_url`、`auth_style`（`bearer` / `raw` / 自定义 header）、`preset`、`enabled`、`extra_json`、`sort_order`、`is_system_default`、`version`、`created_by/at`、`updated_by/at` | `name` 唯一；`version` 用于乐观锁；系统默认不落在渠道上（见下） |
  | `model_channel_credentials` | `id`、`channel_id`（FK）、`label`、`source`（`env` / `encrypted`）、`env_var`、`secret_enc`、`active`、`version`、审计列 | 同渠道最多一条 `active=true`（SQLite 用部分唯一索引，写法照 `uq_media_pricing_provider_level`）；`source=env` 时 `secret_enc` 必须为空 |
  | `capability_bindings` | `id`、`channel_id`（FK）、`capability`（八值枚举）、`upstream_model`、`params_json`、`priority`、`enabled`、`visible_to_users`、`is_system_default`、`fallback_binding_id`、`probe_status`（`unverified` / `pass` / `fail`）、`probe_at`、`last_probe_error`、`version`、审计列 | `(channel_id, capability, upstream_model)` 唯一；`(capability, priority)` 唯一；`is_system_default` 只允许 LLM 能力且同能力至多一条（部分唯一索引） |

  - 迁移：单 head `r1a2b3c4d5e6` 之后追加一个 revision，幂等守卫写法照 `q0d1e2f3a4b5`（先查 `inspect(bind).get_table_names()` 再 `create_table`）。
  - 模型注册**一处必需**：`persistence/models/__init__.py`。`migrations/env.py:24` 已整包 import 它，且 `_env_filters.include_object` 只排除 LangGraph 表、没有白名单（`media_pricing` 同样不在 env.py 的显式清单里却正常）；`deps.py:213-216` 的 importlib 清单只装 `app.gateway.*`，与本表无关。
  - **不**塞进 `_BASELINE_TABLE_NAMES`。

- **运行时物化（关键）**

  - overlay 挂点选在 `get_app_config()` 的**返回路径**，不挂在 mtime 重载上：mtime 只决定 yaml 何时重读，库变更与文件无关。读侧只读进程内**不可变快照**（重建由 lifespan 轮询任务驱动，见下），自身永不触库。
  - `get_app_config()` 现有 4 条提前返回路径，语义逐条钉死（这是本轮评审最有价值的一条）：

    | 路径 | 现状 | 叠加 overlay 后 |
    |---|---|---|
    | `_current_app_config`（`ContextVar`） | 有值直接返回 | **不叠加**：run 内冻结，配置变更不影响在途 run |
    | `_app_config_is_custom` | 有值直接返回 | **叠加**：测试注入的配置仍然应看到库里的模型 |
    | `push_current_app_config` / `peek_current_app_config` | 运行期上下文覆盖 | **不叠加**，与第一行同语义（当前全仓无生产调用方，仅测试用） |
    | `reload_app_config()` | 强制从文件重读 | **叠加**：重读 yaml 后再套一层库 overlay |

  - harness 侧新增 `deerflow/config/registry_overlay.py`：`set_overlay_provider(fn)` / `clear_overlay_provider()` / `apply_overlay(config, version)`。harness 不 import app，符合依赖单向；app 层在 lifespan 注入实现。
  - **禁止向 `ModelConfig` 注入非 provider 字段**。`ModelConfig` 是 `extra="allow"`，任何未进 `create_chat_model` 排除集的字段都会透传到 provider wire。物化条目的 `channel_id` / `binding_id` / `probe_status` 等元数据**不进 `ModelConfig`**，只存在于 side-table 里按 `name` 查；守卫测试：物化后的每条 `model_dump()` 与一条 yaml 条目 `model_dump()` 的键集合相同。
  - **快照读取机制（同步路径不能查库）**：`get_app_config()` 与 `create_chat_model` 都是同步函数，而仓库只有 async session factory（`persistence/engine.py:171`；全仓无 `create_engine`），同步路径查库不可行。故分两半：
    - harness 侧只持有一个**不可变快照对象** + 单调 `registry_version`；`get_app_config()` 的 overlay 步骤只读该对象，永不触库、永不 await。
    - app 侧在 lifespan 起一个 asyncio 轮询任务（照 `checkpoint_prune.start_checkpoint_prune_task` 先例，含对称的 `stop_*`）：周期 ≤3 秒，每轮只查 `registry_version` 单行，值变了才重建快照（纯 SQL + pydantic，毫秒级），重建完成后**原子替换引用**（整体赋值，不原地改）。
    - **首次构建必须在 `yield` 之前 await 完成**：`asyncio.create_task` 只是排进就绪队列，不同步执行；若把首发交给后台任务，lifespan `yield` 后、轮询跑完前的请求拿到的仍是 yaml 基线。故顺序为：`langgraph_runtime` 之后 → **await 建首版库快照**（session factory 此时才就绪）→ 再 `create_task` 起周期轮询 → `yield`。
    - **首发失败不得静默降级**：首版快照构建失败时服务 yaml 基线并**显式进入 degraded 态**（`logger.error` + `/api/models` 响应带 `registry_source: "yaml-degraded"` + 管理页顶部横幅），后续周期继续重试，成功后清除标记。**不选择「启动失败」**：模型配置是管理员要在界面里修的东西，启动即 raise 会让管理员永远登不进去改（自锁）。
    - `MODEL_REGISTRY_SOURCE=yaml` 时不起轮询任务，快照恒为 yaml 基线且**不带** degraded 标记（那是部署方的显式选择，不是故障）。
  - 显式默认模型 + `models[0]` 排序：物化时必须把 `is_system_default=true` 的 LLM 绑定**强制放在 index 0**，优先于 `model_channels.sort_order`；其余条目按 `priority` / `sort_order` 排。理由：`models[0]` 是隐式默认的汇合点（`models/factory.py:104` 的 `name = config.models[0].name`、`tools/tools.py:98`、`lead_agent/agent.py:48`），系统默认若排到第二位就会静默换模型。seed 把当前 yaml 名册第一条写成 `is_system_default=true`，保证迁移零行为变化。实现级断言：即便存在 `sort_order` 更小的条目，「默认模型恒为 `models[0]`」。
  - `mode_defaults` **不入库**：继续在 yaml 里定义，继续由 `AppConfig.validate_mode_defaults` 在加载期校验（`app_config.py:191`）。另加写时守卫：停用/删除某模型前，若它被 `mode_defaults` 或任一引用字段引用，拒绝并要求先改引用。理由：入库要新增第 4 张表并承担"加载期校验失效"的风险，而 `mode_defaults` 只有三行、变更频率极低。
  - 计费别名：物化时同时保留 `name` 与 provider `model`，`console._model_key_aliases` 的碰撞检测照旧（碰撞时该组整体退出别名映射并 warning，见 `console.py:454-505`）。

- **能力与协议族**

  | 能力 | 协议族 | 说明 |
  |---|---|---|
  | LLM | `openai_chat` | 覆盖 360 / Ark / DeepSeek / 任意 OpenAI 兼容网关 |
  | 生图 | `ark_async_task`、`qihu_unified`、`openai_compatible_image` | 映射现有 provider 类，不新增类 |
  | 生视频 | `ark_async_task`、`qihu_unified` | 同上 |
  | TTS | `sse_tts`（360）、`openspeech_tts`（火山） | 音色作为绑定参数 |
  | ASR | `json_asr`（360）、`multipart_asr`（DeepSeek）、`ws_asr`（火山 realtime） | 时间戳能力差异见风险 |
  | OCR | `multipart_ocr`（DeepSeek） | 360 文档智能记 backlog |
  | 搜索 | `json_search`（360 `GET /v2/mwebsearch`、DeepSeek `POST /v1/tools/search`、豆包 `POST open.feedcoopapi.com/search_api/web_search`） | 端点与鉴权形态由绑定覆写 |
  | 抓取 | `json_fetch`（DeepSeek、豆包 `search_api/fetch`）、`reader_fetch`（Jina / InfoQuest）、`chat_browser`（360） | `chat_browser` 有损，默认最低优先级；豆包 Fetch 返回纯文本非 Markdown |

  - 每种「能力 × 协议族」在代码里一份 Pydantic schema，导出 JSON Schema 给前端渲染表单；LLM 额外提供「高级参数 JSON」区（禁止出现 `api_key`）。
  - 每种能力一个 `Protocol`（`search` / `fetch` / `recognize` / `synthesize` / `transcribe`），adapter 只依赖协议，不依赖具体渠道。
  - **`openspeech_tts`（火山）与 `reader_fetch`（Jina / InfoQuest）本期不写新 adapter**：直接沿用现有 `voice_twin/volcengine_client.py` 与 `tools:` 段的 Jina 实现，只把它们登记成「可被绑定引用的既有协议族」。批次 2/3/4 里没有它们的任务项是**有意的**，不是漏项。

- **回退与可见性**

  - LLM：绑定级 `fallback_binding_id`（指向同能力另一条绑定），只在**产生任何输出之前**出错时触发一次；流式中途不切换。
  - 其余能力（TTS 除外）：同能力内按 `priority` 顺序最多尝试 2 条；`429` / `5xx` / 超时降级，`4xx` 不降级（沿用 `video_gen` 口径）。降级写 run 事件 + `external_api_calls`。
  - TTS 豁免回退：音色属于渠道，选了音色即选了渠道；backend AGENTS 的红线文案改为「音色绑定渠道，不跨渠道降级」。
  - 可见性：LLM 沿用 `modes: []`；媒体绑定加 `visible_to_users`，默认 false，显式上架后才进用户侧下拉。

- **密钥**

  - `source=env` 存变量名，运行时从宿主 env 解析；`source=encrypted` 存 AES-GCM 密文，复用 `CREDENTIAL_ENCRYPTION_KEY`。
  - 读接口只回 `last4`、来源、更新时间；密钥字段永不回读明文或密文。
  - 未配置主密钥时禁止新建 `encrypted` 凭据并给出提示；`env` 引用不受影响。
  - 技能通道：新增「把某渠道凭据导出为技能认得的 env 名」的配置项，可注入 `QIHU_API_KEY`、`VOLCENGINE_VOICE_ACCESS_KEY`、`ASR_360_API_KEY`；界面标注「技能内供应商由技能决定」。宿主自动注入白名单目前只有前两个，第三个属于技能 `required-secrets` 通道，`ASR_360_BASE_URL` 这类非密钥变量不注入。
    - **2026-12-09 更正（评审 P2-17）**：「可注入」不成立——这一项只做到了 schema 校验与界面配置。`skill_env_exports` 存在渠道 `extra_json` 里，写入时经 `SkillExports.parse` 校验（`store.py:_clean_extra_json`），前端据此渲染勾选项；运行时没有任何消费方：`materialize.py` 不读 `extra_json`，沙箱宿主注入（`sandbox/tools.py:_ALLOWED_HOST_SKILL_SECRET_NAMES`）取的是**网关进程 env** 里的值，与渠道凭据无关。勾上它不会让技能拿到该渠道的密钥，技能实际读到的是网关进程环境变量。

- **接口与页面**

  - `POST/GET/PATCH/DELETE /api/admin/model-channels`（含 `/:id/credentials`、`/:id/probe`）
  - `GET/POST/PATCH/DELETE /api/admin/capability-bindings`（含 `/:id/probe`、`/reorder`）
  - 全部走 `Depends(require_admin)`，依赖而非体内 check；router 必须挂 `route_class=RedactedValidationRoute`（先例 `auth.py:37`、`auth_admin.py:45`），保证 422 只回 `type`/`loc`/`msg`，不回显 `input` 与 `ctx`。
  - 写接口受 CSRF 中间件约束（前端 `core/api/fetcher.ts` 已自动注入 `X-CSRF-Token`）。
  - `/reorder` 在 `(capability, priority)` 唯一约束下必须单事务两阶段：先整体平移到负数区，再写目标值。
  - 控制台新增两个仅管理员可见页签：「模型渠道」与「能力配置」，紧邻「定价」；非管理员视图不变。

- **成本与打点**

  - 新增媒体类型要同步**四处**，漏一处就分层不一致。本轮新增 `search` / `fetch` / `ocr` / `asr`，方法名 `web_search` / `web_fetch` / `recognize` / `transcribe`：
    1. `_shared/media_constants.py::METHOD_TO_MEDIA_TYPE`（方法 → 类型）；
    2. `routers/media_pricing.py:39-40` 的 `VALID_UNITS` / `VALID_MEDIA_TYPES`（现为 `{"image","video","tts"}` 与四个 `per_*`）——**不扩这里，管理员连价都建不了**，新类型永久 unpriced；需同时补 Q23 定的 `per_page` / `per_request`；
    3. 守卫测试 `tests/test_media_constants.py`：`test_media_types_are_image_video_tts` 是严格相等断言（`== {"image","video","tts"}`），必红须改；同文件 AST 守卫只检查 `generate_`/`synthesize_`/`voice_` 前缀，新方法名**全部漏检**——把守卫从"按前缀挑"改成"按调用点挑"（只收集 `record_external_api_call` / `_track_bridge_call` 调用里的 `method=` 字面量，再全量比对），此后任何前缀都不会再漏；
    4. 前端 `components/workspace/console/console-external-calls-panel.tsx` 的 `TypeTab` 是闭合联合 `"all"|"image"|"video"|"tts"`（`:13`），页签数组字面量在 `:125`，过滤表达式在 `:83`（`p.media_type === activeTab`），单位/标签三元分支在 `:77`；另有两个面板各自的 `media_type === "tts"` 三元分支：`console-composition-panel.tsx:193`、`console-pricing-panel.tsx:771`。
    5. `_shared/media_pricing_resolver.py:195-228` 的单位估算是 **if-链 + 末尾 `return None`**：`per_page` / `per_request` 没有分支就会静默返回 None → 落进 unpriced，配置了价也报不出钱。必须补两个分支（`per_request` 一次调用记一次；`per_page` 取 `metadata.page`，缺失返回 None）。
  - `console.py:1324` 对未登记 method 是 `METHOD_TO_MEDIA_TYPE.get(method, "unknown")`——**静默降级，不是报错**：漏登记不炸，只是成本落进 `unknown` 桶、报表不可信。故补实现级断言：四个新 method 必须能反查回各自媒体类型。
  - `PROVIDER_MODEL_ALIASES` 是**代码契约**，不随管理员新增渠道扩张。避免静默 unpriced 的做法：写时校验——新绑定若在 `model_pricing` / `media_pricing` 都查不到价，保存时显式提示「未定价，成本报表将标黄」，并在 `/api/admin` 返回 `unpriced_bindings` 列表；不修改别名表。
  - 打点路径：新 adapter 在网关进程内直接走 `record_external_api_call`，与 `video_gen` / `voice_twin` 同一条链路；**不走沙箱 ledger**（`runtime/media_usage.py` 的 `MediaUsageKind` 只有 `tts` / `image`，且 image 的 model 必须含 `seedream`，扩它等于再开一套解析）。
  - **探针不打进成本账本**：`external_api_calls` 有四个读者（`routers/console.py:1298`、`_shared/task_cost.py:129` 与 `:239`、`_shared/personal_usage/video.py:73`），任何"单独归组 / 不计入用户成本"的做法都要同时改这四处，且探针行会以 `unknown` 类型落进 `by_type` 聚合。改为：探针**不写** `external_api_calls`，改为写渠道审计表一行（渠道、能力、端点、HTTP 状态、耗时、估算花费）+ app 日志一行；探针结论仍落 `probe_status` / `probe_at` / `last_probe_error`。（顺带记死：将来若有人要把探针写进账本，打点参数是 `extra={"source": "probe"}`，不是 `metadata=`——`llm_usage_sink.py:240` 的签名只有 `extra`，它被 merge 进 `metadata_json`。）
  - 探针限频：10 秒/渠道的冷却放**进程内 dict**（重启即清，可接受）；**单渠道每日上限走审计表计数**（按 `channel_id` + 当日 `action=probe` 行数），跨重启持久，不新开状态表。

**评审决策记录**（grill 2026-12-08，Q1–Q37）

| 主题 | 决策 |
|---|---|
| 真值源（Q1/Q8/Q16/Q35） | 首次启动 seed 一次并打标记，之后以库为准；`MODEL_REGISTRY_SOURCE=db\|yaml` 回滚开关；seed 前快照 yaml 名册进 baseline 表；凭据默认 `env` 引用，不复制明文；seed 内容 = 当前 `config.yaml` 实际生效条目（本地基线为 11 条；以文件为准，不写死数字） |
| 删除与引用（Q2/Q15） | 不提供硬删，只停用；停用前列引用点并要求确认；显式系统默认模型；三档固定 |
| 回退（Q3/Q13/Q14） | 429/5xx/超时降级、4xx 不降级、最多 2 条；TTS 豁免回退；LLM 用绑定级 `fallback_binding_id`，仅在产生输出前触发 |
| 探针与成本（Q4/Q7/Q23/Q24/Q25） | 未过探针默认 disabled、可强制启用；定价选填且未定价标黄；探针分「连通/鉴权」与「真实生成」两档；新增 `asr`/`ocr`/`search`/`fetch` 媒体类型与 `per_page`/`per_request` 单位 |
| 生效与并发（Q5/Q19/Q29/Q34/Q36） | 六种能力热生效（轮询 ≤3s，见「运行时物化」），生图/生视频 restart 并标「待重启」；乐观锁 409；每个 provider 类一期只挂一个账号；保存后置「待重启」不做轮询 |
| 范围（Q6/Q11/Q12/Q17/Q18/Q20/Q21/Q22/Q28/Q30/Q31/Q32/Q33） | 生图/生视频协议族化但不允许在线新增协议族；一期接 360 四项 + DeepSeek 五项 + 豆包三项，360 OCR 记 backlog；技能继续用 env 注入；DDG/Jina 作为无密钥渠道置顶；ASR/OCR 做成内置工具；参数表单由 JSON Schema 驱动；渠道=账号+默认端点，绑定可覆写；360 抓取用 `chat_browser` 并标有损；火山新能力不接需要 IAM AK/SK 签名的形态，豆包搜索/Fetch 的独立 Bearer Key 视同新渠道纳入（Q37）；完成定义=八能力各一条真实调用行为断言；媒体可见性默认关；命名用 `model_channels` / 「模型渠道」；TTS 音色作为绑定参数合并进选择器 |
| 交付（Q26/Q27/Q29） | 不做配置导出导入（backlog）；页签放控制台内；分四批 PR |

**复审修订记录**（2026-12-08，外部评审 20 条逐条核实后）

> 核实口径：每条都对着代码验证过。成立的直接改；诊断成立但修法有偏差的写明偏差；与既有决定冲突的说明理由。

| # | 结论 | 处置 |
|---|---|---|
| 1 overlay 挂点 | **成立**。原文「mtime 重载后调用」不成立：mtime 只影响 yaml 重读，库变更与文件无关。四条提前返回路径已核（`app_config.py:435-470/519-533`） | 改挂返回路径 + 版本戳；补四条路径的叠不叠加语义表；新增「不请求不重启，`/api/models` 可见」验证（当时的 TTL 口径已被二次复审 #1 改为轮询 ≤3s） |
| 2 禁止注入非 provider 字段 | **成立**。`ModelConfig` 是 `extra="allow"`，`create_chat_model` 只排除列举字段 | 元数据不进 `ModelConfig`；加键集合守卫测试 |
| 3 `is_system_default` 落在哪 | **成立**。原文只写「显式默认」没写列 | 落在 `capability_bindings`（仅 LLM，部分唯一索引）；seed 把 yaml 第一条置为默认 |
| 4 `mode_defaults` 是否入库 | **成立**。检查发现它在 pydantic `model_validator` 里校验（`app_config.py:191-199`） | 明确**不入库**，保留加载期校验 + 写时引用守卫；第 4 张表不开 |
| 5 `route_class=RedactedValidationRoute` | **成立**，先例在 `auth.py:37` / `auth_admin.py:45` | 挂上；补 422/日志/审计不含密钥的断言 |
| 6 引用点完整清单 | **成立**。实查 10 处字段：`title.model_name`、`summarization.model_name`、`memory.model_name`、`skill_evolution.moderation_model_name`、`subagents.*.model`、`acp.model`、`agents_config.model`、`mode_defaults`、`video_gen.script_model` / `shot_table_model` / `subtitle_llm_model`、seed agents 的 `model`（6 个当前全为 null） | 作为停用守卫的枚举依据，写进批次 1 |
| 7 版本戳进程覆盖 | **成立**，且原计划说「六种能力热生效」没写进程范围 | 写清单进程内立即一致（读侧只读内存快照）；`GATEWAY_WORKERS>1` 本就不受支持（`.env.example:29` 注明会 Run not found），本计划不为其设计、不做跨进程收敛承诺；worker 池不读名册（`docker/` 下 0 处） |
| 8 媒体类型同步 + 别名表 | **成立**。`METHOD_TO_MEDIA_TYPE` 有 fail-loud 守卫；`PROVIDER_MODEL_ALIASES` 注释明写「代码契约而非运营参数」 | 新增媒体类型；别名表**不扩张**，改用写时校验 + `unpriced_bindings` 显式告警 |
| 9 回滚时非 LLM 七能力行为 | **成立**。原计划只写了 LLM 回滚 | 逐项写明：绑定的 `enabled` 在 `yaml` 模式下全部不生效；搜索/抓取工具回到 `tools:` 段的单选（DDG+Jina）；生图/生视频回到 yaml 的 provider 名；TTS 回到 `voice_clone` 段；ASR/OCR 工具不挂载 |
| 10 音色目录 + 技能 env 名 | **成立**。`CURATED_VOICES` 有两个入口（`_shared/voice_catalog.py` 与 `video_gen/orchestration/voices.py`）；`ASR_360_API_KEY` 存在但 `ASR_VOLC_API_KEY` 只出现在一份 backend 设计文档里，代码与技能均未使用 | 补两处音色目录；白名单补 `ASR_360_API_KEY`；**不补** `ASR_VOLC_API_KEY`（无消费方，加上去是死配置） |
| 11 拆 1a / 1b | **成立**，且 `config*.yaml` 确实在 `CORE_PATH_PATTERNS` 里 | 拆成 1a（三表 + store + admin API，零运行时影响）与 1b（overlay + materialize）；`config.example.yaml` 改动走分支 + PR + OCR |
| 12 八能力 vs 六能力口径 | **成立**，原文混用 | 统一：**八种能力**；热生效的是除生图/生视频外的六种 |
| 12b 付费真调改为逐次授权 | **与用户决定冲突**。用户在 2026-12-08 明确说「如果是有必要的测试，是可以付费的」 | 保留「开发验收允许必要的最小付费真调」，但每次真调仍记入 changelog 的花费记录；其余付费调用另行请示 |
| 13 审计写入 | **成立**。原计划只在决策表提过审计表，改动清单没任务 | 批次 1 加审计表与写入点；断言不含密钥 |
| 14 探针限频 | **成立**，原文没有 | 加限频与每日上限（冷却进程内、日上限走审计表）；原「`source=probe` 打点」方案已被二次复审 #2 作废——探针不写成本账本 |
| 15 `config_version` | **成立**，原文只说「不递增」没给理由 | 不改 yaml schema（`models:` 语义由权威降为基线，字段本身不变），故不递增；在 `config.example.yaml` 注释里说明新来源 |
| 16 打点走哪条链 | **成立**，原文没写 | 网关直写 `record_external_api_call`，不走沙箱 ledger（`MediaUsageKind` 只有 `tts`/`image` 且 image 必须含 `seedream`） |
| 17 `/reorder` 两阶段 | **成立** | 写入接口约束与实现要求 |
| 18 「11 条 LLM」写死 | **成立** | 改为「seed 自当前 `config.yaml` 实际内容」 |
| 19 name/model 跨渠道唯一 | **成立**。别名碰撞会让该组整体退出映射（`console.py:454-505`），表现为静默不计费 | 物化后加写时唯一校验 |
| 20 `vimax_llm_model` 不覆盖 | **成立**，已核实它走 `init_chat_model`（`packages/vimax/`，独立于名册） | 在「明确不做」里声明 |

**二次复审修订记录**（2026-12-08，第二轮 11 条）

| # | 结论 | 处置 |
|---|---|---|
| 1 版本戳读取机制 | **成立**。`get_app_config()` / `create_chat_model` 同步，仓库只有 async session factory（`engine.py:171`，全仓无 `create_engine`）——原计划的「≤5s 热生效」确实落不了地 | 改「harness 存不可变快照 + app 侧 lifespan 轮询（≤3s、原子替换引用）」，照 `checkpoint_prune` 先例；`yaml` 模式不起任务。**「首轮不 sleep」已被三次复审 #2 修正为「yield 前 await 首版快照」** |
| 2 探针成本隔离 | **成立**。`external_api_calls` 有四个读者（`console.py:1298`、`task_cost.py:129`/`:239`、`personal_usage/video.py:73`），「单独归组、不计入用户成本」无论改哪个读者都不完整 | 取第三条路（比给的两个选项更轻）：探针**不写账本**，写审计表 + 日志；把悬空承诺换成可实现的形态 |
| 3a 媒体类型测试严格相等 | **成立**。`test_media_types_are_image_video_tts` 是 `== {"image","video","tts"}` | 批次 2 同步改该测试 |
| 3b AST 守卫只扫三前缀 | **成立**。`generate_`/`synthesize_`/`voice_`，四个新方法名全漏检 | 采纳并加强：改成按调用点收集 + 全量比对，前缀表作废（比"扩前缀"少一个维护点） |
| 3c `unknown` 静默降级 | **成立**。`console.py:1324` 是 `.get(method, "unknown")`，不报错 | 措辞改为「静默落 `unknown` 桶、成本不可信」；补四方法反查断言 |
| 4 `video_gen/service.py` 进 allow | **成立**。计划自述缺口 #2 明确要改它，却既不在 allow 也不在 ban | 加进 allow（**仅** TTS 音色校验与合成分发）；`orchestration/tts.py` 只调 `ensure_voice_id_supported`，本身不用改 |
| 5 六种 vs 八能力 | **成立**。验证清单与决策记录不一致 | 保留「八能力」（用户已定），把生视频真调按 AGENTS.md「重型渲染允许延后为生效验证（部署侧）」显式写出，不留空口径 |
| 6 `models[0]` 排序规则 | **成立**。全仓 9 处，三处真读：`factory.py:104`、`tools.py:98`、`lead_agent/agent.py:48` | 写入「系统默认强制 index 0、优先于 `sort_order`」+ 断言 |
| 7 `GATEWAY_WORKERS>1` 表述 | **成立**。`.env.example:29` 明写「多 worker 破坏会话粘性（Run not found 404），勿调」 | 改为「>1 本就不受支持，本计划不为其设计」；删除「各 worker 靠 5 秒 TTL 收敛」（含风险节那条） |
| 8 打点参数名 | **成立**。签名只有 `extra`（`llm_usage_sink.py:240`），merge 进 `metadata_json` | 已改；探针既已不写账本，这条作为「将来真要写时的正确形态」留在正文备忘 |
| 9 探针限频落点 | **成立**，原文没写 | 10 秒冷却进程内 dict；日上限走审计表按天计数（跨重启持久） |
| 10 worker 措辞 | **成立**。`docker/` 下 0 处，`backend/` 内命中很多 | 限定为「`docker/` 下 worker 池代码 0 处」 |
| 11 三处注册可减为两处 | **成立，且实际一处即够**。`env.py:24` 整包 import `persistence.models`，`_env_filters` 无白名单，`media_pricing` 也不在 env.py 显式清单里却正常 | 改「一处必需」；`deps.py` 不用动；env.py 显式 import 按先例可省 |

**三次复审修订记录**（2026-12-08，第三轮 5 条）

| # | 结论 | 处置 |
|---|---|---|
| 1 音色目录测试 | **部分成立**。三个测试确实是严格计数与闭合键集合：`test_preset_voices.py:25`（`len(CURATED_VOICES)==4`）、`:38`（`len(LEGACY)==4`）、`:40`（`set(voice)` 恰为五键），`test_multilang_tts.py:5`、`test_skill_audio_template_speaker.py:42-45` 也按模块级列表取用 | 但「必红」只在**把库音色并进模块级静态列表**这一种实现下成立。计划改选：静态列表保持「内置音色」语义不动，另加 `list_voices()` 合并视图——三个测试**因此不需要改**，反而正好成为「防错设计」的守卫。已写死形状契约（五键 legacy dict）+ 禁令（禁止并入静态列表）+ 新断言（`list_voices() ⊇ 静态`） |
| 2a 首发不同步 | **成立**。`asyncio.create_task` 只把协程排进就绪队列；原文案「保证首个请求吃到库名册」确实不成立 | 改为 **`yield` 之前 await 建首版快照**，再起周期轮询 |
| 2b 首发失败无「上一版」可留 | **成立**，原文案自相矛盾 | 二选一取「degraded」：服务 yaml 基线 + `logger.error` + `/api/models` 带 `registry_source: "yaml-degraded"` + 管理页横幅，周期重试成功即清标记。**不选启动失败**——模型配置是管理员要在界面里修的东西，raise 会让人永远登不进去（自锁） |
| 2c 验收时序 flaky | **成立** | 行为断言改为「lifespan 完成后首个请求即命中库名册，且无 degraded 标记」，不再依赖轮询首发时序 |
| 3 `dialogue.py` 进 allow | **成立**，且是上轮 `service.py` 漏法的复发。`video_gen/engines/vimax/dialogue.py:298` 确实读 `CURATED_VOICES`；ban 里的 `backend/packages/vimax/**` 是 vendored 那条，两条路径不同 | 补进 allow（仅音色取用改合并视图），并注明它命中 `backend/app/**/video_gen*` 核心路径 → 批次 2 走 PR |
| 4 `_CATALOG_BY_ID` 第五处快照 | **成立**。`voice_catalog.py:70` 是 import 期 dict 推导，`get_catalog_voice()` 靠它查；不刷新则库音色校验不到 | 并入批次 2 音色条目：改函数式或随快照刷新 |
| 5 前端行号校正 | **部分成立**。`:125` 确是页签数组字面量、`:83` 确是过滤表达式（`p.media_type === activeTab`），我原把 `:125` 当成 `=== "tts"` 分支是错的 | 但 `:77` 是真的 `mediaType === "tts"` 三元分支（不在 `:83`）。已改写为「`TypeTab` 联合（`:13`）+ 页签数组（`:125`）+ 过滤（`:83`）+ 三处三元（`:77`、`composition:193`、`pricing:771`）」 |



**四次复审修订记录**（2026-12-08，第四轮 6 条）

| # | 结论 | 处置 |
|---|---|---|
| 1 `routers/models.py` 缺 allow | **成立**。`ModelsListResponse`（`models.py:28-36`）只有 `models` / `mode_defaults` / `token_usage` / `token_budget_warn_tokens`，**没有 `registry_source`**，degraded 态无处落 | 补进 allow 并限定「仅增该字段」。**并采纳你的方法**：实跑了路径差集核对，另查出 5 处漏项（见下），已全部补进 allow；核对本身写成执行前必跑的门 |
| 2a `visible_doubao_voice_ids()` | **成立**。`voices.py:28-34` 读 `_SHARED_CATALOG` + env 白名单，且是 `ensure_voice_id_supported`（`voice_catalog.py:86-90`）的内部依赖——不加渠道分支则渠道音色被判「不在当前目录或白名单内」 | 批次 2 补「准入与默认音色两个函数必须一起改」，并写明漏改的症状 |
| 2b `resolve_default_voice()` | **成立**。`voices.py:36-48` 调上一函数并取 `allowed[0]`，不改则渠道音色永远当不了默认 | 同上，并加「渠道音色可作默认」的行为断言 |
| 3 `edge` 处置 | **成立**，且核实中发现原文把两件事混成一件：`routers/video_gen.py:633-657` 的 `edge` 是 `_cost_resolve_prices` 的**价目兜底桶**（既非 doubao 也非 qihu 时），不是合成分支 | 拆开写：合成侧保持 `is_retired_voice_id` 拒绝（`preset:`/`edge:`/裸 Neural id → `RETIRED_VOICE_ERROR`），重新准入属行为变更、本计划不做；计价侧兜底桶**不得落进任何真实渠道价目**，未知即显式 unpriced |
| 4 `list_voices()` 返回类型 | **成立**。`VoiceProvider = Literal["doubao"]`（`voice_catalog.py:10`）、`CatalogVoice.provider: VoiceProvider` 是闭合类型，渠道音色必然非 doubao | 写死：返回五键 `dict[str, str]`、**不返回 `CatalogVoice`**、**不扩 Literal**；`provider` 允许非 doubao |
| 5 env 白名单语义 | **成立**。`visible_doubao_voice_ids` 按 `f"doubao:{speaker}"` 过滤，渠道音色天然不匹配，会被静默过滤掉 | 写明「渠道音色不受 `DOUBAO_TTS_ENABLED_SPEAKERS` / `DOUBAO_TTS_DEFAULT_SPEAKER` 约束，可见性只由绑定的 `visible_to_users` 决定」 |

**差集核对另查出的 5 处 allow 漏项**（都是「计划正文要改、allow 里没有」）：`backend/app/gateway/app.py`（router 注册 + lifespan 注入）、`backend/packages/harness/deerflow/config/app_config.py`（overlay 钩子）、`backend/packages/harness/deerflow/persistence/models/__init__.py`（加一行 import）、`backend/packages/harness/deerflow/persistence/migrations/versions/**`（新增 revision；原 allow 只覆盖 `model_channel/**`）、`backend/app/gateway/_shared/media_pricing_resolver.py`（新单位的估算分支，`:195-228` 是 if-链 + `return None`，没有分支就静默 unpriced）。

**五次复审修订记录**（2026-12-08，第五轮 4 条）

| # | 结论 | 处置 |
|---|---|---|
| 1 `_tts_concurrency` 漏项 | **成立，是这几轮唯一的功能缺陷**。`video_gen/service.py:203-211`：`startswith(("preset:", "doubao:"))` 才给并发 3，其余落 5。渠道音色（`qihu:` 等）落 5 → 付费云 TTS 限流即系统性 429；TTS 豁免回退、429 不降级只失败 → 配音直接报错无兜底，且本地不模拟限流，测不出、部署后才暴露 | 批次 2 补成第 6 个前缀门控函数，加「渠道音色不落 5」实现级断言；并补前缀口径统一（该函数带冒号，`_cost_resolve_prices` 不带，两处要同时匹配） |
| 2a `_cost_resolve_prices` 行号错约 100 行 | **成立，我方锚点错误**。实读：定义在 `:633`，三分支在 `:643-650`，`resolve_media_price` 调用在 `:653-657`；原锚点落在 `_ch_i2i` / `_ch_degradation` / `_ch_placeholder` 的告警通道段，与 TTS 无关 | 三处锚点全部改正（第一轮缺口 #1、批次 2 条目、四次复审 #3）：诊断不变，只换定位 |
| 2b 合成侧路径漏了 `video_` 前缀 | **成立，是我写错路径**。正确路径 `backend/app/gateway/video_gen/service.py`（原文少写了 `video_`） | 改正 |
| 3 协议族声明了但无批次任务 | **成立**。能力表列了 `openspeech_tts`（火山）与 `reader_fetch`（Jina / InfoQuest），批次 2/3/4 都没有对应 adapter 任务，执行者会误判为漏项 | 在协议族表下与批次 2 各写一句：本期**不写新 adapter**，沿用 `voice_twin/volcengine_client.py` 与 `tools:` 段的 Jina 实现；无任务项是有意的 |
| 附带 `qihu_tts` 混谈 | **成立**。它只在 `_cost_resolve_prices:644-646` 的计价归因分支里，与合成侧有无 client 是两件事 | 未决条目改写：计价归因与合成侧接入分开表述 |

**执行前差集核对**（2026-12-08 开工必跑门；执行者对计划正文每个「要改的文件」与 allow/ban 做差集，差集 6 处非空 → 停工报告 → 用户「按推荐」拍板）

| # | 差集项（计划要改、allow 没有） | 核实结论 | 处置 |
|---|---|---|---|
| 1 | `frontend/src/core/video-gen/voice-filtering.ts` | `filterSupportedVoices` 只保留 `provider` 为空或 `"doubao"` 的音色，建任务弹窗、详情页配音设置、课程项目详情三处选择器共用；单测钉死「只保留 4 个字节目录音色」，夹具 `qihu:custom` 即被滤掉的「未识别旧渠道」。后端并入渠道音色后用户侧仍不可见，行为级验收「用户侧选择器可见」过不了 | 进 allow（**仅**放行已上架渠道音色；`preset:` / `edge:` / 裸 Neural id 仍滤） |
| 2 | `frontend/src/core/voice-twin/voice-filters.ts`、`frontend/src/core/voice-twin/types.ts` | `PresetVoice` 镜像后端 `CatalogVoice` 全键，`groupCatalogVoices` 只保留 doubao 组；五键渠道音色进 `/preset-voices` 后不可见，且启用 scenario / tone 筛选时会因缺键抛错 | 进 allow（**仅**渠道音色的分组与类型） |
| 3 | `frontend/src/core/i18n/locales/types.ts`、`zh-CN.ts`、`en-US.ts` | 控制台面板全部走 `useI18n` + 类型化字典，`providerLabel` 也是映射到 i18n key；两个新页签、两个新面板、4 个新媒体类型页签与 2 个新单位标签按现有写法必须加 key | 进 allow（**仅**新增 key） |
| 4 | `backend/packages/harness/deerflow/models/factory.py` | 「回退与可见性」要求 LLM 的 `fallback_binding_id` 在产生输出前出错时触发一次，但 `create_chat_model` 是唯一的模型实例构造点（35 个调用方），harness 没有模型包裹注入位，app 层构造 agent 时也不传 `custom_middlewares` | 进 allow（**仅** `create_chat_model` 加一行钩子调用）；wrapper 本体落已在 allow 的 `registry_overlay.py`，口径按「回退与可见性」 |
| 5 | `backend/packages/harness/deerflow/sandbox/tools.py` | 复审 #10 处置「白名单补 `ASR_360_API_KEY`」指向 `_ALLOWED_HOST_SKILL_SECRET_NAMES`（`:700`）；唯一消费它的 `skills/public/video-dl` 已回退到 `QIHU_API_KEY`，不补则「导出为 `ASR_360_API_KEY`」是死配置 | 进 allow（**仅**白名单一行） |
| 6 | `backend/docs/BACKEND_MODULE_NOTES.md` | 改动清单写的是 `docs/BACKEND_MODULE_NOTES.md`，实际文件在 `backend/docs/`（`backend/AGENTS.md` 末节口径：路径相对 `backend/`），allow 的 `docs/**` 按字面不含它 | 路径口径澄清，确认在授权内 |

差集内核实后**不需要改**（allow 内有落法，实现细节记 changelog）：

- `/api/admin` 的 `unpriced_bindings`：由新 router 提供，不动 `routers/console.py`。
- 生图 / 生视频绑定进 provider registry：lifespan 里物化进 `VideoGenConfig` 再 `build_provider_registry`，不动 `providers/registry.py`（映射现有 provider 类，不新增类）。
- 内置工具与分发工具定义落 `model_config/`，经 `registry_overlay.py` 的 harness 钩子挂载，`tools.py` 只做挂载点，`deerflow/tools/` 下不新增文件。
- `video_gen/orchestration/tts.py`：`service.py` 经 `_SynthFrameCtx(tts_mod=...)` 注入模块，渠道音色在 service 内换分发对象。
- `.env.example`：计划未列，不改；`MODEL_REGISTRY_SOURCE` 说明落 `config.example.yaml` 注释与文档。
- `deps.py`：「共享基座触达」列了它，但 allow 与二次复审 #11 都是不用动 → 不动。

口径决定（随本次拍板）：

- **vimax 视频本期不支持渠道音色**：`video_gen/engines/vimax/narration_generator.py`（allow 外）只认 `doubao:` / `clone:`；vimax 侧维持只列豆包音色（`dialogue.py` 本就按 `provider == "doubao"` 过滤），渠道音色在标准分镜管线可用，vimax 支持渠道音色记 `findings-backlog`。
- **绑定表增 `name` 列**：LLM 绑定上它是名册注册名，其余能力上是显示名。改动清单的列清单是「关键列」，但「物化时同时保留 `name` 与 provider `model`」要求两者分开存——`upstream_model` 存 provider model id，`name` 存注册名；唯一约束 `(channel_id, capability, upstream_model)` 不变。

行号锚点重定位（定稿基线 `5522128e` → 执行基线 `3c45d190`，+48 commits；触达路径上只有 `routers/video_gen.py` 与 `video_gen/service.py` 有漂移，语义未变）：`_cost_resolve_prices` 定义在 `routers/video_gen.py:669`、三分支 `:681-686`（原 `:633` / `:643-650`）；`/voices` 端点的 `CURATED_VOICES` 取用在 `routers/video_gen.py:1153-1157`（原 `:1011`）；`_tts_concurrency` 仍在 `video_gen/service.py:204-211`；其余锚点未漂移。

顺带核实：`websockets` 16.0 与 `aiohttp` 3.14.3 只作为传递依赖存在于 `uv.lock`，`pyproject.toml` 未声明；DeepSeek TTS 的 WS 流式与豆包 realtime ASR 可直接 import，显式声明依赖一事记 `findings-backlog`（`pyproject.toml` 不在 allow）。



**评审没点到、核实中发现的缺口**

第一轮：

1. `video_gen` 的视频配音实际有 `doubao_tts` / `qihu_tts` / `edge` 三条分支（`routers/video_gen.py:643-650`，函数定义在 `:633`），而 `qihu_tts` 在后端没有对应 client，`edge` 也不是 TTS 渠道。TTS 绑定化时这三个名字必须显式映射，否则「TTS 不跨渠道降级」的红线在视频链上是空的。
2. 视频链的配音不走 `voice_twin` 的单例，而是 `VideoGenService` 自己的合成路径。因此「新增 TTS 渠道的音色进用户选择器」要同时改 `video_gen` 的音色校验与合成分发，不只是 `voice_catalog`。
3. seed agents 的 `model` 字段当前全为 `null`，但字段存在；停用守卫必须覆盖它们，否则将来有人填了名字再停用模型会静默回落。
4. `acp.model` 与 `agents_config.model` 是两个独立的「按 agent 指定模型」入口，评审清单把它们算在 subagents 里，实际是三套。

第二轮（媒体类型与音色目录的连带改动，两轮评审都没数全）：

5. **`routers/media_pricing.py` 是媒体类型的第二道闸**：`VALID_MEDIA_TYPES = {"image","video","tts"}`（`:40`）在写定价时 422 拒绝，`VALID_UNITS`（`:39`）也没有 `per_page` / `per_request`。只扩 `METHOD_TO_MEDIA_TYPE` 的结果是新能力**永远建不了价**。
6. **前端 `TypeTab` 是闭合联合**（`console-external-calls-panel.tsx:13`），另有四处 `media_type === "tts"` 的单位/标签分支（`:77`、`:125`、`console-composition-panel.tsx:193`、`console-pricing-panel.tsx:771`）——新类型在成本详情页既筛不出也显示不对。
7. **`CURATED_VOICES` 有四个消费方直接读模块级列表**（`routers/video_gen.py:1011`、`routers/voice_twin.py:107`、`video_gen/engines/vimax/dialogue.py:298`、`video_gen/orchestration/voices.py:24`）。原计划只说「音色目录两处」指的是定义点；若定义点改成从库里合并，这四处快照式读取仍看不到新渠道音色——必须改成函数式取用（`list_voices()`），或让模块级列表在 import 后由 app 层刷新。

**明确不做**

- 不改 `vimax_llm_model`：它走 `init_chat_model` 的裸 provider id，独立于名册（Q20）。
- 不扩张 `PROVIDER_MODEL_ALIASES`：管理员自建渠道靠写时校验 + 未定价告警，不改代码契约。
- 不做配置导出/导入、不做跨进程广播、不做 TTS 跨渠道降级、不做 360 OCR、不做 `image_search` 多渠道路由。
- 不预授权超出「开发验收最小真调」的付费调用。

**改动清单**

批次 1a：底座（零运行时影响）

- [x] 新增 `packages/harness/deerflow/persistence/model_channel/model.py`（三张表 + 部分唯一索引；绑定表带 `name` 列；另有审计表、baseline 表与版本戳 / seed 标记表）与 `__init__.py`
- [x] 新增 alembic revision（`down_revision = "r1a2b3c4d5e6"`），幂等建表
- [x] 模型注册：`persistence/models/__init__.py`（唯一必需处；`env.py` 整包 import 它，`deps.py` 无需改动）
- [x] `app/gateway/model_config/store.py`：CRUD、版本戳、乐观锁、seed（含 baseline 快照）
- [x] `app/gateway/model_config/secrets.py`：`env` / `encrypted` 两种来源；主密钥缺失时拒绝写入
- [x] `app/gateway/model_config/refs.py`：引用点枚举（10 处字段 + 6 个 seed agent + mode_defaults），供停用守卫使用
- [x] `app/gateway/routers/admin_model_config.py`：CRUD + 探针；`require_admin` + `route_class=RedactedValidationRoute`
- [x] 审计表与写入点（凭据创建/轮换/停用、绑定变更、渠道启停），字段级前后值，密钥只记 last4
- [x] `app.py` 注册 router；lifespan 首启 seed（批次 1a，2026-12-09）
- [x] `app.py` lifespan 注入 overlay provider（随批次 1b 的物化层一起落）（批次 1b，2026-12-09）
- [x] 前端：控制台加两个页签（仅管理员）+ 渠道面板 + 能力配置面板 + API 类型与 hooks
- [x] i18n：`frontend/src/core/i18n/locales/` 三文件新增两个页签与两个面板的 key（差集核对增补）
- [x] `config.example.yaml` 注释说明新来源（不改 schema、不递增 `config_version`；**该文件在核心路径清单内，走分支 + PR + OCR**）

批次 1b：物化层（高危）

- [x] `deerflow/config/registry_overlay.py`：`set/clear/apply_overlay`；四条返回路径的叠不叠加语义（批次 1b，2026-12-09）
- [x] `app/gateway/model_config/materialize.py`：库 → `AppConfig.models`、排序、系统默认、别名保留、跨渠道 name/model 唯一校验（批次 1b，2026-12-09）
- [x] 键集合守卫测试：物化条目 `model_dump()` 的键集合与 yaml 条目一致（批次 1b，2026-12-09）
- [x] `MODEL_REGISTRY_SOURCE` 开关与启动期分支（批次 1b，2026-12-09）
- [x] `app/gateway/model_config/registry_clock.py`：lifespan 内 **`yield` 前 await 建首版快照**，之后起周期轮询（≤3s、原子替换引用、首发失败进 degraded 态、`stop_*` 对称停止），照 `checkpoint_prune` 形态（批次 1b，2026-12-09）
- [x] LLM 绑定级回退：`registry_overlay.py` 内 wrapper（产生输出前出错触发一次、流式中途不切换）+ `models/factory.py` 一行钩子（差集核对增补）（批次 1b，2026-12-09）
- [x] 生图 / 生视频绑定在 lifespan 物化进 `VideoGenConfig` 后再构建 provider registry（重启生效；保存后标「待重启」）（批次 1b，2026-12-09）

批次 2：360 adapter（TTS / ASR / 搜索 / 抓取）

- [x] `model_config/adapters/search_360.py`（`GET /v2/mwebsearch`，裸 key 鉴权）（批次 2，2026-12-09）
- [x] `model_config/adapters/tts_360.py`（SSE 流式，base64 分片，音色参数）（批次 2，2026-12-09）
- [x] `model_config/adapters/asr_360.py`（`POST /v1/audios/generations`，分句与词级时间戳）（批次 2，2026-12-09）
- [x] `model_config/adapters/fetch_360.py`（`chat_browser`，固定提示词，标注有损）（批次 2，2026-12-09）
- [x] 内置工具挂载：`transcribe_audio` / `ocr_document`，按绑定的 `enabled` 条件挂载（批次 2，2026-12-09）
- [x] 前端选择器放行渠道音色：`core/video-gen/voice-filtering.ts`（单测改口径）与 `core/voice-twin/voice-filters.ts`、`types.ts`；vimax 侧只列豆包音色（`narration_generator.py` 不改，记 backlog）（差集核对增补）——**部分完成（2026-12-09）**：标准视频链与音色工坊的选择器已放行；ViMax 任务的前端下拉仍会列出渠道音色（`video-gen-create-dialog.tsx` / `video-gen-detail-audio-settings.tsx` 的调用点不在 allow，后端已在付费前拒绝）——**2026-12-09 按范围决定豁免**：2026-12-09 用户确认 ViMax 任务与声音分身（voice_twin）不在项目范围内，见 `AGENTS.md`「不在范围内」，这一处不补 allow、不改
- [x] 音色目录：**静态 `CURATED_VOICES` 保持"内置音色"语义不变**，新增 `list_voices()`（内置 + 库绑定音色）与其查询入口；四处消费方（`routers/video_gen.py:1011`、`routers/voice_twin.py:107`、`video_gen/engines/vimax/dialogue.py:298`、`orchestration/voices.py:24`）改为取合并视图；`ensure_voice_id_supported` / `get_catalog_voice()`（经 `voice_catalog.py:70` 的 `_CATALOG_BY_ID`，import 期快照）一并改为可查库音色——**部分完成（2026-12-09）**：视频的 `/voices`、默认音色、试听与 ViMax 的 `dialogue.py` 三处消费方已接合并视图；音色工坊那一处（`routers/voice_twin.py:107`）没有接——工坊调用的生产路由 `routers/voice_twin_production.py` 只认 `doubao:` 前缀的云音色、不在 allow 内，PR #107 评审第 1 轮指出列出去也试听 / 合成不了，已撤回——**2026-12-09 按范围决定豁免**：2026-12-09 用户确认 ViMax 任务与声音分身（voice_twin）不在项目范围内，见 `AGENTS.md`「不在范围内」，这一处不补 allow、不改，工坊继续只列豆包音色与克隆音色
- [x] 音色形状契约：`list_voices()` 返回 **五键 `dict[str, str]`**（`id`/`name`/`locale`/`gender`/`provider`），**不返回 `CatalogVoice`**——`voice_catalog.py:10` 的 `VoiceProvider = Literal["doubao"]` 是闭合类型，渠道音色的 `provider` 必然非 doubao。故：`provider` 字段允许非 doubao 值，**不扩这个 Literal**（扩了等于动静态目录的类型语义），渠道归属由 id 前缀与旁表承担。理由：`tests/test_preset_voices.py:40` 是闭合键集合断言，`resolve_default_voice` 等下游按 dict 取值——这条契约让那三个测试继续当守卫（批次 2，2026-12-09）
- [x] 音色测试口径：**禁止把库音色并进模块级静态列表**——那样 `tests/test_preset_voices.py:25`（`len==4`）、`:38`、`:40` 与 `tests/test_multilang_tts.py:5`、`tests/test_skill_audio_template_speaker.py:42-45` 会红。这三个文件不改断言，改设计；另加断言：静态列表恒为 4 条内置豆包音色，`list_voices()` ⊇ 静态列表（批次 2，2026-12-09）
- [x] 音色准入与默认音色两个函数必须一起改（漏一个则渠道音色「可见但不可用 / 可用但不可默认」）：`orchestration/voices.py:28` `visible_doubao_voice_ids()`——它是 `ensure_voice_id_supported`（`voice_catalog.py:86-90`）的内部依赖，不加渠道分支则渠道音色仍被判「不在当前目录或白名单内」；`orchestration/voices.py:36` `resolve_default_voice()`——调上一函数取 `allowed[0]`，不改则渠道音色永远当不了默认（批次 2，2026-12-09）
- [x] `env` 白名单语义写死：`DOUBAO_TTS_ENABLED_SPEAKERS` / `DOUBAO_TTS_DEFAULT_SPEAKER` 只按**豆包 speaker id** 过滤（`f"doubao:{speaker}"`），**渠道音色不受这两个 env 约束**，其可见性只由绑定的 `visible_to_users` 决定。否则管理员配了渠道音色却因 env 不匹配而不可见（批次 2，2026-12-09）
- [x] `edge` 的处置（保持停用，不重新准入）：`voice_catalog.py:77` 的 `is_retired_voice_id` 把 `preset:` / `edge:` 前缀与裸 `xx-XX-…Neural` 判为已停用，`ensure_voice_id_supported` 会抛 `RETIRED_VOICE_ERROR`。**合成分发保持该拒绝**；重新准入属行为变更，不在本计划内（批次 2，2026-12-09）
- [x] 视频链 TTS 归因（这是**计价**问题，不是合成问题）：`routers/video_gen.py` 的 `_cost_resolve_prices`（函数定义 `:669`，三分支 `:681-686`，`resolve_media_price` 调用紧随其后；定稿时的 `:633` / `:643-650` 已因基线漂移位移）把 `doubao_tts` / `qihu_tts` / `edge` 当价目桶，`edge` 是「既非 doubao 也非 qihu」的兜底桶。改为按绑定解析：doubao / qihu 命中映射到对应渠道，**兜底不得落进任何真实渠道的价目**（渠道未知时显式 unpriced，不猜）；合成侧仍由 `video_gen/service.py` 的音色校验与 gather 分发决定，两者不共用一份 if-链（批次 2，2026-12-09）
- [x] 补第 6 个前缀门控函数：`video_gen/service.py:203-211` 的 `_tts_concurrency(voice_id)`——`startswith(("preset:", "doubao:"))` 命中才给并发 3，其余落 5。渠道音色（如 `qihu:`）不匹配 → 落 5；若该渠道是有限流的付费云 TTS，会系统性触发 429，而 TTS 豁免回退、429 不降级只失败，**配音直接报错且无兜底**，且本地不模拟限流、测不出来。渠道音色必须按其渠道限流档位取值（批次 2，2026-12-09）
- [x] 前缀口径统一：`_tts_concurrency` 用带冒号的 `("preset:", "doubao:")`，而 `_cost_resolve_prices`（`routers/video_gen.py:681-683`）用不带冒号的 `startswith("doubao")` / `startswith("qihu")`。补渠道分支时确认 360 渠道音色 id 的前缀能被**两处同时匹配**，别只改一处（批次 2，2026-12-09）
- [x] 协议族澄清（免得执行到批次末尾以为漏项停手）：能力表里的 `openspeech_tts`（火山）与 `reader_fetch`（Jina / InfoQuest）**本期不写新 adapter**，直接沿用现有 `voice_twin/volcengine_client.py` 与 `tools:` 段的 Jina 实现（批次 2，2026-12-09）
- [x] 媒体类型五处同步：`METHOD_TO_MEDIA_TYPE`（`search`/`fetch`/`ocr`/`asr`）、`media_pricing.py:39-40` 的 `VALID_UNITS`（补 `per_page`/`per_request`）与 `VALID_MEDIA_TYPES`、`media_pricing_resolver.py:195-228` 的单位估算分支、`test_media_constants.py`（严格相等断言改为新集合 + AST 守卫改按调用点收集）、前端 `TypeTab` + 页签数组 + 过滤 + 三处三元（批次 2，2026-12-09）

批次 3：DeepSeek adapter（搜索 / 抓取 / OCR / TTS / ASR）

- [x] `search_deepseek.py` / `fetch_deepseek.py`（`/v1/tools/search`、`/v1/tools/fetch`，返回 Markdown）（批次 3，2026-12-09）
- [x] `ocr_deepseek.py`（multipart，`purpose` 两档，保活换行解析）（批次 3，2026-12-09）
- [x] `tts_deepseek.py`（REST + WS 流式，两音色，无语速）（批次 3，2026-12-09——REST 默认、WS 由绑定参数选；WS 没有真连过上游）
- [x] `asr_deepseek.py`（multipart，8 MiB / 120 秒上限，无时间戳）（批次 3，2026-12-09）
- [x] 前端能力面板对「无时间戳 / 无语速 / 120 秒」的显式提示（批次 3，2026-12-09——组合说明由绑定表单逐条显示）

批次 4：豆包新增能力 + 收尾

- [x] `model_config/adapters/search_volcengine.py`（`POST https://open.feedcoopapi.com/search_api/web_search`，`Authorization: Bearer <豆包搜索独立 Key>`；`Query` ≤100 字、`Count` ≤50、10 QPS、0.020 元/次）（批次 4，2026-12-09）——回空列表是空结果、不换绑定；搜索词超 100 字符在发请求之前拦下并交给下一条绑定
- [x] `model_config/adapters/fetch_volcengine.py`（`POST https://open.feedcoopapi.com/search_api/fetch`，同上 Bearer；单 URL、返回 `ContentText` 纯文本 ≤50000 字符、不执行 JS、0.003 元/次）（批次 4，2026-12-09）——接口错误 / 目标网页状态码 / 空正文三种结果分开看
- [x] `model_config/adapters/asr_volcengine.py`（`wss://openspeech.bytedance.com/api/v3/speech-to-text/realtime`，仅 `X-Api-Key`，音频 Base64 分包 20–100ms，段级时间戳）（批次 4，2026-12-09）——分包取上限 100 毫秒；时间戳默认按句，字级是绑定参数且没有实测过；默认按音频时钟发包、上限 15 分钟；没有真连过上游
- [x] **不接**方舟内置联网搜索（复用 Ark Key 但由模型自主决定、额外收工具费），记 backlog（已记 backlog，2026-12-09）
- [x] **不接**录音文件识别 submit/query 异步版（`audio.url` 必须公网可达，本仓文件在工作区），记 backlog（已记 backlog，2026-12-09）
- [x] changelog（含付费真调的花费记录）——批次 4 节已写；付费真调 0 笔（本机没有豆包凭据，live 用例 opt-in、未执行）
- [x] 沙箱宿主密钥白名单补 `ASR_360_API_KEY`（`backend/packages/harness/deerflow/sandbox/tools.py` 的 `_ALLOWED_HOST_SKILL_SECRET_NAMES` 一行；差集核对增补）（批次 4，2026-12-09）
- [x] 文档：`backend/docs/BACKEND_MODULE_NOTES.md`（清单原文写 `docs/…`，实际路径在 `backend/docs/`）补 model_config 模块；`backend/AGENTS.md` 的 TTS 红线文案更新；`docs/findings-backlog.md` 登记越界项（vimax 渠道音色、`websockets` 显式声明依赖等）（批次 4，2026-12-09；`backend/AGENTS.md` 的 TTS 红线文案已在批次 2 更新）

**执行边界**

- **allow**：`backend/app/gateway/model_config/**`、`backend/app/gateway/routers/admin_model_config.py`、`backend/app/gateway/routers/models.py`（**仅** `ModelsListResponse` 增 `registry_source` 字段）、`backend/packages/harness/deerflow/persistence/model_channel/**`、`backend/packages/harness/deerflow/persistence/models/__init__.py`（仅加一行 import）、`backend/packages/harness/deerflow/persistence/migrations/versions/**`（仅新增一个 revision）、`backend/packages/harness/deerflow/config/registry_overlay.py`、`backend/packages/harness/deerflow/config/app_config.py`（仅 overlay 钩子）、`backend/packages/harness/deerflow/tools/tools.py`（仅挂载点）、`backend/app/gateway/app.py`（仅 router 注册与 lifespan 注入）、`backend/app/gateway/voice_twin/**`（音色与校验分支）、`backend/app/gateway/video_gen/service.py`（**仅** TTS 音色校验与合成分发）、`backend/app/gateway/video_gen/orchestration/voices.py`、`backend/app/gateway/video_gen/engines/vimax/dialogue.py`（**仅** CURATED_VOICES 取用改合并视图）、`backend/app/gateway/_shared/voice_catalog.py`、`backend/app/gateway/_shared/media_constants.py`、`backend/app/gateway/_shared/media_pricing_resolver.py`（仅新单位的估算分支）、`backend/app/gateway/routers/video_gen.py`（仅 TTS 计价归因与音色取用）、`backend/app/gateway/routers/voice_twin.py`（仅音色取用）、`backend/app/gateway/routers/media_pricing.py`（仅 `VALID_UNITS` / `VALID_MEDIA_TYPES`）、`frontend/src/core/console/**`、`frontend/src/components/workspace/console/**`、`frontend/src/app/workspace/console/page.tsx`、`backend/tests/**`、`frontend/tests/**`、`docs/**`、`backend/AGENTS.md`（仅 TTS 红线文案）、`config.example.yaml`（走 PR）；**执行前差集核对增补（2026-12-08，用户「按推荐」拍板）**：`frontend/src/core/video-gen/voice-filtering.ts`（**仅** `filterSupportedVoices` 放行已上架渠道音色）、`frontend/src/core/voice-twin/voice-filters.ts` 与 `frontend/src/core/voice-twin/types.ts`（**仅**渠道音色的分组与类型）、`frontend/src/core/i18n/locales/types.ts` / `zh-CN.ts` / `en-US.ts`（**仅**新增 key）、`backend/packages/harness/deerflow/models/factory.py`（**仅** `create_chat_model` 加一行钩子调用）、`backend/packages/harness/deerflow/sandbox/tools.py`（**仅** `_ALLOWED_HOST_SKILL_SECRET_NAMES` 补 `ASR_360_API_KEY`）、`backend/docs/BACKEND_MODULE_NOTES.md`（改动清单所指的模块说明文件，路径口径澄清）
  - **注意**：`app/gateway/routers/video_gen.py`、`app/gateway/video_gen/service.py`、`app/gateway/video_gen/engines/vimax/dialogue.py` 命中 `CORE_PATH_PATTERNS` 的 `backend/app/**/video_gen*`，`backend/AGENTS.md` 与 `config*.yaml` 也在核心路径清单内——批次 2 与收尾文档必须走分支 + PR + OCR，不能按「≤5 文件小修」直推。
  - **执行前必跑一次路径差集核对**：把计划正文里每个「要改的文件」与 allow/ban 做差集。差集非空时先核实「是否真的要改」——确需改且不在 allow 内，**停工报告，由计划侧补 allow**，执行者不自扩权限。前三轮已因漏项返工三次（`video_gen/service.py`、`engines/vimax/dialogue.py`、`routers/models.py`）；本轮核对已兜住 5 处：`app.py`、`app_config.py`、`persistence/models/__init__.py`、`migrations/versions/**`、`media_pricing_resolver.py`。**2026-12-08 执行前已实跑**：差集 6 处，停工报告后由用户拍板全部补进 allow（见「执行前差集核对」）。
- **ban**：`backend/app/gateway/video_gen/providers/**` 的 provider 类内部、`frontend/src/components/ui/**`、`frontend/src/components/ai-elements/**`、`skills/public/ppt-master/**`、`backend/packages/vimax/**`、`.env`、`docker/**`
- **共享基座触达**：`app_config.py`（overlay 钩子）、`tools.py`（工具装配）、`app.py`（router 注册与 lifespan）、`media_constants.py`（媒体类型）——四处必须由同一执行者按批次顺序改，不拆并行；`deps.py`（模型注册清单）列为共享基座备案，**实际不用改**（二次复审 #11）

**验证清单**

实现级：

- [x] 迁移幂等：重复执行不报错；空库 bootstrap 后 `alembic_version` 为单 head
- [x] store：CRUD、乐观锁 409、同能力 `priority` 唯一、凭据 `active` 唯一、系统默认唯一
- [x] materialize：覆盖同名、追加新条目、系统默认强制 index 0、别名保留、跨渠道 name/model 唯一校验（批次 1b，2026-12-09）
- [x] `models[0]` 排序守卫：存在更小 `sort_order` 条目时，系统默认 LLM 绑定仍恒为 `models[0]`（批次 1b，2026-12-09）
- [x] 键集合守卫：物化条目与 yaml 条目的 `model_dump()` 键集合一致（批次 1b，2026-12-09）
- [x] overlay 四条路径：`ContextVar` 冻结、custom 叠加、push 冻结、reload 叠加（批次 1b，2026-12-09）
- [x] secrets：`env` 解析、`encrypted` 往返、主密钥缺失拒绝写入、读接口不回读密文
- [x] 422 只回 `type`/`loc`/`msg`；日志与审计行不含明文或密文
- [x] `/reorder` 在唯一约束下不冲突
- [x] 探针：10 秒冷却生效；日上限按审计表计数；探针**不产生** `external_api_calls` 行
- [x] 媒体类型反查：四个新 method 都能反查到各自类型；`media_pricing` 接受四种新 `VALID_MEDIA_TYPES` 与 `per_page`/`per_request`（批次 2，2026-12-09）
- [x] 新单位估算：`per_request` 一次调用即计价；`per_page` 有 `metadata.page` 才计价、缺失返回 None（不猜）；两者配置价后不落 unpriced（批次 2，2026-12-09）
- [x] `/api/models` 的 `registry_source` 三态可断言：`db` / `yaml`（部署方显式选择，非故障）/ `yaml-degraded`（故障）（批次 1b，2026-12-09）
- [x] 音色：静态目录恒 4 条、`list_voices()` ⊇ 静态、返回值恰为五键且 `provider` 可为非 doubao（批次 2，2026-12-09）
- [x] 音色准入：渠道音色不被 `visible_doubao_voice_ids()` 判为「不在目录」；`preset:` / `edge:` / 裸 Neural id 仍抛 `RETIRED_VOICE_ERROR`（批次 2，2026-12-09）
- [x] 视频链计价归因：doubao / qihu 音色命中对应渠道价目；未知音色显式 unpriced，**不落** `edge` 兜底桶冒充真实渠道（批次 2，2026-12-09）
- [x] `_tts_concurrency`：渠道音色不落 5（按渠道限流档位取值）；带冒号与不带冒号两种前缀写法都能被 `_tts_concurrency` 与 `_cost_resolve_prices` 同时匹配（批次 2，2026-12-09）
- [x] adapter：每个协议族的请求构造与响应解析（mock + 录制的响应样本）——**部分完成（2026-12-09）**：360 的四个协议族已覆盖（`backend/tests/test_model_config_adapters_360.py`）；DeepSeek 的五个协议族已覆盖（`backend/tests/test_model_config_adapters_deepseek.py`，批次 3）；豆包的三个协议族已覆盖（`backend/tests/test_model_config_adapters_volcengine.py`，批次 4；WebSocket 是打桩的，没有真连过上游）
- [x] 前端：面板渲染、表单 schema 驱动、仅管理员可见、CSRF 头

行为级：

- [x] 写库后不发请求、不重启，≤3s 内 `/api/models` 可见新模型（周期轮询生效）（批次 1b，2026-12-09）
- [x] lifespan 完成后**首个请求**即命中库名册，`/api/models` 的 `registry_source` 无 degraded 标记（首发已 await，不依赖轮询时序）（批次 1b，2026-12-09）
- [x] 首发失败路径：故意让首版构建抛错 → 服务仍起、`registry_source="yaml-degraded"`、日志有 error、管理页有横幅；DB 恢复后下个周期自动清除标记（批次 1b，2026-12-09）
- [x] 管理员加一条 LLM → 实际 run 走通（`RUN_LIVE=1`，`live` marker）——**已完成（2026-12-09）**：同一路径的端到端用例已落并默认运行（`backend/tests/test_model_config_run_e2e.py`，上游为进程内假服务：真实管理端 HTTP、真实名册时钟周期、真实 provider 客户端、真实 agent 图）；真实付费调用已执行——`backend/tests/test_model_config_live.py` 对 360 的 `qwen/qwen3.8-flash` 真实跑通（上游回报 input 29 / output 3 tokens）。第一次因该模型默认开思考、16 个输出 token 全花在推理上而回话为空（用例参数问题，不是实现缺陷），用例的绑定参数加 `when_thinking_disabled` 后通过；记录见 changelog「付费 live 补跑」
- [x] 停用被 `summarization.model_name` / `mode_defaults` 引用的模型 → 拒绝并给出引用点
- [x] 音色端到端：新增渠道 + 上架音色后，用户侧选择器可见、可作默认音色、合成走通（`RUN_LIVE=1`，最小 1 帧）——**已完成（2026-12-09）**：进程内桩 adapter 下「写库 → 名册时钟周期 → 选择器可见 → 作默认 → 合成走通」已落并默认运行（`backend/tests/test_model_config_voices.py`）；真实合成已执行——`backend/tests/test_model_config_live_voice.py` 对 DeepSeek 真实跑通（`1 passed`：合并视图 5 条、`deepseek:stella` 设为默认音色、`tts_bridge` 合成「你好」得到 3788 字节 mp3、账本记一行 `char_count=4`）；记录见 changelog「付费 live 补跑」。360 的流式合成仍未打过真实上游（时间戳单位与对齐未实测）
- [x] 两个管理员并发保存 → 第二个 409——**2026-12-09 更正**：本批的用例是先后发两次带同一份旧 `version` 的 PATCH（顺序保存），**真并发当时不成立**（两个事务都读到 `version=N` 时各自通过校验，后写盖先写）；已由 `changelog-2026-12-09-model-config-hardening.md` 的 P0-1 改成条件更新，真并发下也是第二个 409
- [x] 八能力各一条真实调用断言：六种热生效能力（LLM / TTS / ASR / OCR / 搜索 / 抓取）在网关进程内直接断言（`RUN_LIVE=1`，最小付费，记录花费）；生图 / 生视频按 AGENTS.md 允许的形态——保存后断言「待重启」标记与 provider registry 落盘，真实生成调用列为「生效验证（部署侧）」条目，不在本计划内伪装成已验。完成定义维持「八能力」，其中两条以重启生效断言计。——**已完成（2026-12-09）**：六种热生效能力各有一条对真实上游的断言——LLM（360 的 `qwen3.8-flash`，见上一条）、TTS / OCR / 搜索 / 抓取（DeepSeek，`backend/tests/test_model_config_live_deepseek.py` → `7 passed`）、ASR（DeepSeek 两段 + 豆包实时识别 3 笔）；生图 / 生视频按「待重启」标记与 provider registry 落盘断言计，真实生成仍属部署侧生效验证。**没打到真实上游的一角**：豆包搜索 / 网页解析两条 live 失败——备份快照里的 `VOLCENGINE_SEARCH_API_KEY` 被 `open.feedcoopapi.com` 在鉴权层拒掉（`700901 invalid api key`，未计费），经用户确认按「未实测」收尾、不换 Key 重跑，这两个 adapter 仍只在 `httpx.MockTransport` 上验过；360 的四个接口同样没打过真实上游（本机没有 360 凭据）。花费与逐条上游回报见 changelog「付费 live 补跑」与「付费调用记录」
- [x] `MODEL_REGISTRY_SOURCE=yaml` 时：名册 = yaml、搜索/抓取回到 DDG+Jina、ASR/OCR 工具不挂载（批次 2，2026-12-09）

**风险与回滚**

- 静默换模型（高风险）：`models[0]` 语义改为显式默认，迁移前后各跑一次名册快照对比，断言名称序列与默认模型不变。
- 静默不计费（中）：别名碰撞会让整组退出映射；物化后做跨渠道 name/model 唯一校验，上线后抽查三类模型花费非 0。
- video_gen 快照不同步（中）：`svc._config` 与名册冷热差异在管理页标注「待重启」，不做假装热生效。
- 多 worker 收敛延迟（已删）：`GATEWAY_WORKERS>1` 本就不受支持（`.env.example:29`），本计划不为其设计；旧文案中「各 worker 靠 5 秒 TTL 收敛」的承诺一并删除。
- 回滚：`MODEL_REGISTRY_SOURCE=yaml` + 重启；数据库表保留不删，审计保留。

**未决与待探针**

- `mwebsearch` 的响应结构（官方 schema 为空、标注 developing），必须实测后回填解析器。
- 360 TTS / ASR 文档同标 developing，字段可能变更。
- 豆包 ASR 的 Realtime 协议未写词级时间戳（只写段级），需实测确认；未确认前字幕链只用段级。
- 豆包搜索 / 抓取必须用「按量后付费」Key，订阅套餐 Key 调不了 Fetch——部署侧建 Key 时按此口径。
- 语音识别开通：文档只要求「开通对应模型能力后创建 API Key」，未承诺一把 openspeech Key 自动覆盖 ASR，控制台需单独确认开通。
- `qihu_tts` 在后端没有对应 client：它只出现在 `_cost_resolve_prices` 的**计价归因**分支（`:644-646`）里，与合成侧有无 client 是两件事，别混谈。TTS 绑定化要解决的是「计价归因别落错渠道」；合成侧要不要接 qihu TTS 是另一个待定项。
