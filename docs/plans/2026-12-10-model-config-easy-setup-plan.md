# 模型配置「一眼会用」改造计划（管理员配一次密钥，团队都能用）

> **状态**：已执行（2026-12-10；基准 commit `5eb52cd7`；分支 `model-config-easy-setup` → PR #120 → rebase 合入 main `f4ce80b9`；计划外增 4 笔评审修复 commit `d57993ab` / `73c575d9` / `6d4dd60f` / `f4ce80b9`；门禁全绿、CI 四轮全绿、AI 评审 4 轮且无未处理的 high；未部署、未调用付费 API；`docs/findings-backlog.md` 的登记按用户要求只追加在工作区、不提交；changelog：`docs/changelog/changelog-2026-12-10-model-config-easy-setup.md`）
> **TL;DR**：新增控制台「模型」页——一张卡 = 一个账号（厂商 + 端点 + 密钥末四位 + 探活状态与延迟），「添加模型」两步向导（① 账号 ② 模型）覆盖全部 8 类能力，成员在聊天框模型选择器里直接选。
> 关键决策：前端为主 + 后端只读增量（拉上游模型列表接口；`forms` 补 `model_is_label` / `unmetered` / `probe_families` / `provider_slots`、订正两处错标、补几条提示）；不改数据模型、不动成员选择器、不做成员自带密钥；现有「模型渠道 / 能力配置 / 定价管理」原样收进「高级配置」。
> 影响面：`frontend/src/components/workspace/console/**`、`frontend/src/core/console/model-config/**`、两份 i18n locale、8 个既有测试文件；后端只改 `model_config/{probe,schemas}.py` 与 `routers/admin_model_config.py`（只读增量），`materialize.py` 与 `video_gen/providers/registry.py` 只被读取、不改；不碰核心路径清单里的文件。
> 部署前置：主密钥 `CREDENTIAL_ENCRYPTION_KEY` 决定「直接输入密钥」能不能用——公司生产随首次安装已带、测试服务器按运维记录未配（既有行为，本计划不改，见 §7）。

**For agentic workers：** 本计划只授权实现 §5 改动清单里的内容，按 §0 的分支 / PR / 门禁执行。不部署、不跑付费调用（免费探活 `GET {base}/models` 不算付费）、不改 §8 列的「明确不做」、不扩权。计划没覆盖的实现细节自行裁定并记进 changelog；需要超出本计划范围的后端 / 数据模型改动时停手，回规划侧。§10 的裁定 2 / 5 / 11 / 12 / 13 已由用户确认（2026-12-10），其余条目未否决即按此执行；每条的实际做法回写 changelog。

---

## 0. 执行约定

### 0.1 工作区、分支与合入顺序

- 主 clone 恒停在 main，**不在主 clone 上执行**。`git worktree add ../SuperTrainerAgent-model-config-easy-setup -b model-config-easy-setup`（基点 main）。
- 本批跨 backend / frontend 两层且 >5 文件 → 走「分支 + PR + AI 评审」，**单分支单 PR**：先 `gh pr create --draft`（WIP 期间零 CI 成本），本地全绿后 `gh pr ready` 一次性触发矩阵。所有 `gh` 调用必须设 `GH_REPO`（防解析到 upstream）。评审上限 3 轮，处置留痕（PR 评论或 backlog）。
- commit 顺序与主题（每笔结尾带 `Co-Authored-By: Claude Code <noreply@anthropic.com>`）：
  1. `feat(model-config): 渠道模型列表只读接口，forms 补只读字段并订正 model_is_label 错标`
  2. `feat(console): 新增「模型」页——账号卡片 + 两步添加向导`
  3. `feat(console): 渠道/能力/定价收进「高级配置」，管理员默认落在「模型」`
  4. `docs(model-config): easy-setup 批次 changelog`
- 合入后收尾（main 上直推 docs）：changelog `docs/changelog/changelog-2026-12-10-model-config-easy-setup.md`、本计划状态回填、backlog 登记。`git worktree remove` 前先清点被 git 忽略的证据目录（验收记录 / 截图要留的先归档或改名）。

### 0.2 执行前漂移检查

- `git fetch` 后看 `git diff 5eb52cd7..origin/main --stat` 与本计划触及路径的交集；有交集先读差异再动手，代码与本计划冲突时以代码为准并在本计划里订正。
- 主 clone 有用户未提交改动（`docs/findings-backlog.md`、`docs/plans/pending/**` 等）：**不得** stash / reset / clean / checkout 覆盖，也不动未跟踪文件。

### 0.3 门禁（推送前全绿，不豁免）

- TDD：每个改动先写失败测试、看着它红，再实现（backend pytest / frontend vitest）。
- backend：`cd backend && make test`（xdist 并行约 2 分钟，>120s 一律后台跑）；定向 `PYTHONPATH=. uv run pytest tests/test_model_config_models_list.py -q`。
- frontend：`cd frontend && pnpm check` + `pnpm test`（含 §5 批次 3 列的既有测试）；动 Next 代码前按 `frontend/AGENTS.md` 读 `node_modules/next/dist/docs/` 对应指南。
- 根 `make check`；新建 / 移动文档后跑 `python3 scripts/check_docs_convention.py`。
- 钩子未装时手动 `pre-commit run --files <改动文件>`；**不用** `--no-verify`。

### 0.4 红线

- 禁区不碰：`frontend/src/components/ui/**`（只引用、不手改）、`frontend/src/components/ai-elements/**`、`skills/public/ppt-master/**`、`backend/packages/vimax/**`、`docker/sandbox/cache/**`、`video-templates/course-standard/.baseline-m0/**`、`.env`。
- 后端只做 §4.4 的只读增量（含订正两处 `model_is_label` 错标），不改其他校验语义；不改数据模型（无迁移）、不改成员模型选择器、不做成员自带密钥、不部署、不跑付费调用。
- ViMax 与声音分身（voice_twin 产品功能）不在范围。本计划里的「语音合成」能力 = 既有的渠道音色绑定（视频链在线配音基座），不涉及音色工坊。
- 密钥：验收需要真实 key 时，只从备份快照把**单个变量**取到当前 shell 环境变量；不 cat / echo、不写进文件 / 日志 / 测试夹具 / 回复；不 source 整个 `.env`。
- 范围外发现登记 `docs/findings-backlog.md`，不顺手改。

---

## 1. 背景与目标

现状：模型配置 = 渠道（协议族 × 预设 × 端点 × 凭据）+ 能力绑定（上游模型 / 参数 / 优先级 / 启用 / 可见 / 系统默认 / 回退）+ 探活，分散在「模型渠道」「能力配置」两个页签，管理员要自己拼这些概念。用户 2026-12-10 的结论是「设计的太差了，不知道怎么用」。

目标（验收口径）：

- **a.** 新管理员不看文档，2 分钟内接好一个新厂商，成员马上能在聊天框选到新模型。
- **b.** 成员零配置：不做任何操作就能用管理员配好的模型。
- **c.** 管理员一眼看出：哪个用途在用哪个模型、哪个 key 失效。已知边界：免费探活只覆盖对话账号（`GET {base}/models`）；其他能力要点一次行上的「测试」（真实调用）才能知道 key 是否可用。
- **d.**（用户 2026-12-10 补充的核心诉求）8 类能力都能由管理员在界面上自己配置——填端点、填密钥、选模型——不需要开发端或运维端代劳。哪一类能力若仍要改代码或改配置文件才能接上，就不算完成。已知边界：生图 / 生视频保存后要重启网关才生效（后端沿用启动快照，本批不改），界面给指引并登记 backlog。

口径边界（验收时不要意外）：① 账号停用后不能在其下新建 / 启用模型或设默认（后端 422 `channel_disabled`），向导入口置灰；② 语音合成的「上架」只控制音色是否出现在视频配音的音色列表里，不涉及音色工坊；③ 「未定价」只做标记并跳到定价管理，不自动补价；④ 生图 / 生视频保存后要重启网关才生效（见目标 d）；⑤ 搜索 / 抓取 / 语音识别 / 文档识别每次只调用优先级最高的 2 条。

参照物：cc-switch 的「选预设 → 填 key → 启用；每家一张卡；延迟测速」；OpenMAIC 的「预设自带默认端点；UI 只渲染能改变结果的控件；key 只写不回显」。两者都不要求使用者理解「协议族 / 绑定 / 优先级」。

---

## 2. 评审决策记录（grilling Q1–Q17，已全部由用户确认）

| # | 决策 | 影响 |
|---|---|---|
| Q1 | 只有管理员填 key，团队共用；成员只选模型，永远看不到 key | 不做成员自带密钥 |
| Q2 | 改造深度：只改前端 | 后端只允许 §4.4 的只读增量 |
| Q3 | 现有能力全部保留，只是要管理员能自己配置、更好用、直接输 URL 和密钥 | 现有两个面板原样保留 |
| Q4 | 「像 cc-switch」= 一个表单搞定（选厂商 → 填 key → 选模型 → 保存）＋ 多家 key 并存 ＋ 自带厂商清单 ＋ 探活/测速一眼可见 | 向导 + 账号卡片；**多家 key 并存只对不同 model id 成立**（同一 model id 全库只能挂一条对话绑定，见 §3.1） |
| Q5 | 成员在聊天框模型选择器里自己选，列表 = 管理员配好的全部模型 | 成员侧不改 |
| Q6 | 验收标准 a / b / c（见 §1） | §6.2 行为级断言 |
| Q7 | 全部 8 类能力都走这个表单（顶部「能力」选择，参数沿用现有 schema 驱动表单） | 向导覆盖 8 类 |
| Q8 | 厂商清单只用现有预设，不新增前端自造厂商 | 用户 2026-12-10 确认：对话四家之外，其他能力列出各自已有的接入方式（§10 裁定 2） |
| Q9 | 加一个只读接口：用渠道自己的 key 请求 `{URL}/models` 拉列表勾选，拉不到就手填 | §4.4 |
| Q10 | 新增「模型」页作为控制台默认入口；现有渠道 / 能力绑定 / 定价 / 审计原样保留，收进「高级配置」 | §4.1 |
| Q11 | 表单默认「直接输入密钥」（加密入库）；服务器没配主密钥时明确提示并引导改用环境变量名 | §4.3 步骤 ① |
| Q12 | 保存后自动跑免费探活，卡片显示状态与延迟；付费的真实调用保留为手动按钮 | §4.2 / §4.3；**免费探活只覆盖对话账号**，其他能力靠行上「测试」 |
| Q13 | 必填参数放主路径（生图 / 生视频选 provider 槽位、语音合成选音色性别），其余收进「高级选项」；工具类能力的「模型」只是显示名，自动填好收进高级；对话注册名按模型 id 自动生成，可在高级改 | §4.3 步骤 ②（哪些组合的「模型」只是显示名以订正后的 `model_is_label` 为准） |
| Q14 | 新模型对成员可见默认三档（flash / standard / ultra）全勾，高级里可改 | §4.3 步骤 ②；对话要探活通过并启用后才出现在成员列表 |
| Q15 | 一张卡 = 一个账号（渠道）：厂商、URL、密钥末四位、探活状态；展开是该账号下的模型列表（按能力分组），行操作 测试 / 设为默认（仅对话）/ 停用；卡片操作 添加模型 / 换密钥 / 改 URL / 停用账号 | §4.2（另加语音合成「上架」与两个跳转） |
| Q16 | 中途失败保留已建成的部分，说明建到了哪一步和原因，给「重试」和「停用这个账号」 | §4.3 |
| Q17 | 成员选择器不动，只保证新模型出现在列表里 | §8 |

---

## 3. 现状事实（已核对，执行前按文件复核）

### 3.1 后端（`backend/app/gateway/model_config/`、`backend/app/gateway/routers/admin_model_config.py`）

- **能力 8 类**：`llm, image, video, tts, asr, ocr, search, fetch`（`schemas.CAPABILITY_SPECS`）。`image` / `video` 的 `hot=False` → 保存后需重启网关才生效（沿用启动快照；网关没有重启接口）；`llm` 允许系统默认。`search` / `fetch` 的能力说明写明「同能力内按优先级最多尝试 2 条」。
- **渠道** = `name`（1–64 字符，全局唯一，冲突 409 `name_taken`）+ `protocol_family` + `preset` + `base_url` + `auth_style`（`bearer` / `raw` / `header` / `none`）+ 凭据列表。**渠道按协议族分**：同一厂商的不同能力若走不同协议族，就是不同渠道（同一把 key 要各贴一次）。
- **凭据**：`source` ∈ `env`（只存环境变量名）/ `encrypted`（AES-GCM，需 `CREDENTIAL_ENCRYPTION_KEY`；未配置时后端回 `master_key_missing`）。`activate=True` 时后端自动停用旧凭据（审计动作 `credential.rotate`）。列表只回 `secret_last4` / `env_var`，**读不回明文**。
- **绑定** = `channel_id` + `capability` + `name` + `upstream_model` + `params` + `priority` + `enabled` + `visible_to_users` + `is_system_default` + `fallback_binding_id`。校验（`store._validate_binding`）：
  - `name`：非空、≤64；对话注册名不能含空白、`/`、`\`（`_LLM_NAME_RE`），且在**全部对话绑定**里唯一（含停用）→ 409 `name_taken`；非对话绑定名不查重。
  - `upstream_model`：非空、≤128；除 `model_is_label` 的组合外不能含空白（`invalid_upstream_model`）；对话绑定的 `upstream_model` 在**全部对话绑定**里唯一（含停用、跨账号）→ 409 `model_taken`（只拦「新挂上 / 改成」）。**停用旧绑定不释放 model id。**
  - 生图 / 生视频：启用且所属渠道启用的绑定里，同一个 `params.provider` 槽位只能有一条 → 409 `slot_taken`。
  - `priority`：`null` = 该能力现有最大值 + 1（含停用绑定）；显式给值且已被占用 → 409 `priority_taken`。
  - 渠道停用时：不能在其下建启用绑定 / 启用绑定 / 设为默认 → 422 `channel_disabled`（建停用绑定可以）。
- **停用守卫**（PATCH / DELETE 都必须带 `version`，冲突 409 `version_conflict`）：
  - 停用绑定：当前默认 → 422 `system_default_required`；被别的「启用且账号启用」的绑定当回退目标 → 409 `fallback_in_use`（`details.used_by`），带 `confirm_fallback=true` 才放行并清掉对方的回退设置。
  - 停用渠道：对其下每条启用绑定过同一套守卫，另加 422 `model_referenced`（对话绑定名被 `config.yaml` / agent 配置引用，`details.references`）。
  - 改名 / 改 `upstream_model` / 拿掉 `modes` 里的档位也有守卫（`model_referenced` / `mode_default_required`），新面板不改这三样，只显示后端原话。
- **系统默认**：只有对话能设（`system_default_not_allowed`）；必须是一条启用的绑定（创建时 `is_system_default=true` + `enabled=false` → 422 `system_default_disabled`）；系统里没有默认时，**创建或启用**一条对话绑定会自动把它补成默认；设默认会自动摘掉旧默认（`_clear_other_defaults`）；不能直接摘默认、也不能停用当前默认（`system_default_required`，先把默认改到别处）。
- **可见性**：对话模型对成员是否可见由 `params.modes` 决定（`flash` / `standard` / `ultra`，留空 = 不可见）；语音合成的 `visible_to_users` = 音色是否上架（`video_gen/orchestration/voices.py` 只列启用且上架的渠道音色）；其余能力没有面向成员的入口。`visible_to_users` 默认 `false`。
- **探活**（`probe.py`）分三组：
  - `openai_chat`（对话）：渠道级免费 `connect`（`GET {base}/models`，10 秒）+ 绑定级 `generate`（`POST {base}/chat/completions`，`max_tokens: 1`，30 秒）。
  - 11 个工具类协议族（搜索 / 抓取 / 识别 / 合成，`adapters/probing.PROBED_FAMILIES`）：只有绑定级 `generate`；渠道级 `connect` 被拒（`probe_unsupported`），不带绑定的 `generate` 也被拒（`tier_needs_binding`）。
  - 4 个协议族**没有探针**（方舟异步任务、360 统一网关、OpenAI 兼容生图、火山 openspeech TTS = 6 个组合：方舟生图 / 生视频、360 生图 / 生视频、OpenAI 兼容生图、火山 openspeech TTS）：两档都回 `probe_unsupported`。`forms` 目前只导出 `channel_probe_families`（= `openai_chat`），前端无法知道哪些组合有探针。
  - 限频：同渠道 10 秒冷却（进程内）+ 每日 50 次（按审计表当日 `action='probe'` 行数，UTC 日界），超限 429 `probe_cooldown` / `probe_daily_limit`。
  - 落库：绑定级写 `probe_status` / `probe_at` / `last_probe_error` + 审计；**渠道级只落审计**（`record_probe(binding_id=None)`），不写任何绑定。`record_probe` 不抬绑定 `version`（创建响应的 version 在探活后仍然有效）。
  - `connect` 只验「端点 + key」，**不验模型 id**。
- **分发与生效**：
  - 搜索 / 抓取 / 语音识别 / 文档识别走 `dispatch.run`：`capability_targets(capability)[:2]`——**每次只尝试优先级最高的 2 条**，第 3 条起不会被调用（429 / 5xx / 超时才降级，4xx 不降级）。`config.yaml` 的 tools 段里有 DDG 搜索 / Jina 抓取 / InfoQuest 抓取时会 seed 成绑定，新建的抓取绑定因此可能排到第 3 位。
  - 语音合成不走分发（音色属于渠道，不跨渠道降级）。
  - 生图 / 生视频不走分发：启用的绑定物化进 `VideoGenConfig`（启动快照），见下条。
- **生图 / 生视频槽位**（`materialize.SLOT_FIELDS` / `_HARDCODED_MODELS`）：
  - 槽位决定写哪组字段：方舟（`seedream`、`seedance-ark`）、360（`seedream-360`、`gpt-image-2`、`gpt-image-2.5-flare`、`gpt-image-2.5-sunburst`、`seedance`、`seedance-fast`、`minimax-h3`）、通义万相（`dashscope`）。凭据 / 端点 / 模型字段都写在 `VideoGenConfig` 上，一个网关每组只有一份。
  - `upstream_model` 覆盖槽位的模型字段（6 个槽位）；`gpt-image-2` / `gpt-image-2.5-flare` / `gpt-image-2.5-sunburst` 的模型由 provider 写死，填了不生效（物化时告警）；`dashscope` 没有模型字段也没有端点字段，填的模型 id 与渠道 `base_url` 都静默不生效（走通义万相官方端点）。
  - 6 个有模型字段的槽位在 `VideoGenConfig` 上都有默认模型 id（`doubao-seedream-5-0-pro-260628`、`bytedance/doubao-seedream-5.0-pro`、`doubao-seedance-2-0-260128`、`bytedance/seedance-2-0`、`bytedance/seedance-2-0-fast`、`minimax/MiniMax-H3`；`config.yaml` 可覆盖），`forms` 没有导出。
  - 渠道的 `preset` 可以为空（`validate_channel_shape` 允许 `None`）：协议族只要有「不限预设」的组合就行，`openai_compatible_image` 就是这种——它能挂在任意预设下。
  - 后端**不校验槽位与渠道厂商是否匹配**（方舟账号选 360 槽位会把方舟 key 写进 `qihu_api_key`）；两组绑定往同一组字段写不同值时，后到的那条被跳过并告警。
  - `video_gen/providers/registry.py` 已有人类可读的槽位标签（`_IMAGE_PROVIDER_LABELS` / `_VIDEO_PROVIDER_LABELS`，如「Seedream 5.0 Pro（360 通道）」），`forms` 没有导出。
- **审计行**（`GET /model-config/audit?limit&offset&object_id&channel_id`，`limit` 1–500）：按 `created_at` 倒序；`action`、`object_type`（`channel` / `binding`）、`channel_id`、`http_status`、`duration_ms`、`detail`（已脱敏）、`created_at`。**没有 action 过滤**，探活行要客户端筛 `action == "probe"`。
- **接口**（全部 `Depends(require_admin)`，前缀 `/api/admin`）：
  - `GET /model-config/forms` → `capabilities[]`、`protocol_families[{name,label,notes,capabilities,available,presets,any_preset}]`、`presets[{name,label,default_base_url,auth_style,suggested_env_var,suggested_use,families}]`、`combos[{capability,protocol_family,preset,label,notes,restart_required,params_schema,declared_fields}]`、`auth_styles`、`probe_statuses`、`credential_sources`、`channel_probe_families`、`master_key_configured`。
  - `GET /model-config/registry`（含 `probe_limits`）、`GET /model-config/audit`。
  - 渠道：`GET/POST /model-channels`、`GET/PATCH/DELETE /model-channels/{id}`（DELETE = 停用，query 带 `version` 与 `confirm_fallback`）、`POST /model-channels/{id}/credentials`、`PATCH/DELETE /model-channels/{id}/credentials/{credential_id}`、`POST /model-channels/{id}/probe`。
  - 绑定：`GET/POST /capability-bindings`、`PATCH/DELETE /capability-bindings/{id}`（PATCH 必须带 `version`）、`POST /capability-bindings/reorder`、`POST /capability-bindings/{id}/probe`（**query** 带 `tier`）。
  - **没有任何接口返回上游模型列表**（本计划新增，见 §4.4）。
- **组合表**（`schemas.COMBOS`，21 条；`preset=None` 表示该协议族不限预设）：

  | 能力 | 组合（`label`） |
  |---|---|
  | llm | OpenAI 兼容对话（任意预设；`openai_chat` 的预设 = 360 / DeepSeek / 火山方舟 / OpenAI 兼容网关） |
  | image | 方舟生图、360 生图、OpenAI 兼容生图（任意预设） |
  | video | 方舟生视频、360 生视频 |
  | tts | 火山 openspeech TTS、360 语音合成、DeepSeek 语音合成 |
  | asr | 360 语音识别、DeepSeek 语音识别、豆包实时语音识别 |
  | ocr | DeepSeek 文档识别 |
  | search | DuckDuckGo 搜索、360 智搜、DeepSeek 网页搜索、豆包网页搜索 |
  | fetch | Reader 抓取（任意预设：Jina / InfoQuest）、360 网页分析（有损）、DeepSeek 网页抓取、豆包网页解析 |

  - `model_is_label`（「模型」一栏只是显示名，可以带空白）：DuckDuckGo 搜索、Reader 抓取、DeepSeek 网页搜索 / 网页抓取 / 文档识别 / 语音识别、豆包网页搜索 / 网页解析 / 实时语音识别（9 条）。
  - 其余 12 条要填真实 id：对话、生图 ×3、生视频 ×2、语音合成 ×3、360 语音识别、**360 智搜**（接口档位 `ref_prom`，如 `aiso-pro`）、**360 网页分析**（读网页的对话模型，如 `360gpt-pro`）。后两条在代码里被标成了 `model_is_label=True`，与 adapter 实际行为相反（`search_360.py` 把 `upstream_model` 当 `ref_prom` 发出去，`fetch_360.py` 当 `model` 发出去）——本计划订正（§10 裁定 5）。
  - `unmetered`（不进成本账本）：DuckDuckGo 搜索、Reader 抓取。
  - 提示现状：真实 id 的组合里只有 360 智搜与 DeepSeek 语音合成在 `notes` 里写了填什么；360 语音识别 / 360 语音合成 / 360 网页分析 / 火山 openspeech TTS / 生图 / 生视频没有任何提示（adapter docstring 里有例子）。
  - `model_is_label` / `unmetered` 目前前端拿不到，本计划加进 `forms`（§4.4）。
- **参数必填项**：生图 `provider`（6 选 1）、生视频 `provider`（4 选 1）、语音合成 `gender`；DeepSeek 语音合成另有可选的 `transport`（默认 `rest`）。对话 `LLMParams` 的 `modes` 留空 = 不对用户可见。
- **绑定视图**（`_binding_view`）已带 `restart_required`、`unpriced`、`probe_status`、`probe_at`、`last_probe_error`、`channel_enabled`、`version`；`unpriced` = 查不到价（对话按注册名查 `model_pricing` 或 `params.pricing`；媒体按 provider / 模型查价；`unmetered` 的组合不算未定价）。

### 3.2 前端

- 控制台页 `frontend/src/components/workspace/console/console-page.tsx`：`ConsoleTab = overview | runs | cost | pricing | channels | capabilities`，`useState("overview")`；`useIsConsoleAdmin()` 直接返回 `useAuth().isAdmin`（布尔）；模型配置页签（`channels` / `capabilities`）隐藏用户选择器与时间窗选择器，并关掉 `useConsoleStats` 订阅；页签按钮 `data-testid="console-tab-${key}"`；`handleOpenPricing(section?)` → `setActiveTab("pricing")`；`onOpenCapabilities` → `setActiveTab("capabilities")`；停在不可见页签时回落总览（`modelConfigTabHidden`）。`ConsoleRolePage` 未登录渲染 `null`、非管理员重定向 `/workspace/usage`，`AuthProvider` 的 `initialUser` 来自服务端守卫 → `ConsolePage` 挂载时身份已定。
- 现有面板：`console-channels-panel.tsx`、`console-capabilities-panel.tsx`（审计流水挂在能力面板里，**不是**独立页签）、`console-pricing-panel.tsx`。能力面板的保存流程对**所有能力**都是「先按停用建出来 → 探活（对话 `connect`，其他 `generate`）→ 通过才启用」（`probe_unsupported` 时照常启用）；启用 PATCH 带创建响应的 `version`；`visible_to_users` 默认关且对话固定传 `false`；系统默认开关对当前默认锁定；行按钮 `mc-binding-probe-${id}`（`connect`，仅对话）与 `mc-binding-generate-${id}`（所有行）。
- 可复用件（`console-model-config-form.tsx`）：`McBadge`、`McField`、`McSelect`、`McToggle`、`ParamEditor({ schema, value, onChange })`（按 JSON Schema 渲染全部声明字段 + 高级参数 JSON）、`modelConfigErrorDetail`、`reportModelConfigError`、`McLoadError`、`ModelConfigNotices`。
- API / hooks（`frontend/src/core/console/model-config/`）：`api.ts` 已有全部写接口的封装（`createModelChannel`、`addModelChannelCredential`、`patchModelChannelCredential`、`patchModelChannel`、`disableModelChannel(channelId, version, confirmFallback)`、`probeModelChannel`、`createCapabilityBinding`、`patchCapabilityBinding`、`disableCapabilityBinding`、`probeCapabilityBinding(bindingId, tier)` → `?tier=`、`fetchCapabilityBindings(capability?)`、`fetchModelConfigAudit({limit, offset, channelId})`——**没有 `objectId`**）；`CapabilityBindingPatchBody.version` 必填；错误类型 `ModelConfigApiError { status, code, details }`。`hooks.ts`：`useCapabilityBindings(capability: ModelConfigCapability | null, enabled)`（`null` = 不查；query key 是 `["console", scope, ROOT, "bindings", capability]`，`undefined` 与 `null` 在 key 里同形）；`useModelConfigAudit(enabled, limit = 20)`（不透传 channelId，`staleTime: 0`）；所有写 hook 成功后失效 `["console", scope, ROOT]` 前缀。
- lint：`react-hooks/set-state-in-effect` 是 error 档（存量收编在 `frontend/eslint-suppressions.json`）→ 默认页签用渲染期推导，不写 effect。
- 成员侧：`frontend/src/core/models/api.ts` 的 `loadModels()` → `GET /api/models`；`modes.ts` 的 `modelsForMode` 按 `model.modes` 过滤（全部模型都没 `modes` 时不过滤）。
- `components/ui/` **没有** `checkbox` / `label`；有 `dialog`、`collapsible`、`input`、`select`、`badge`、`button`、`textarea`、`switch`、`toggle`、`alert`、`tooltip`。多选与档位勾选用原生 `<input type="checkbox">` + 现有 primitive，不新增 registry 组件。
- i18n：`frontend/src/core/i18n/locales/{zh-CN,en-US}.ts` 的 `console` 命名空间（现有关键字 `tabOverview` / `tabRuns` / `tabCost` / `tabPricing` / `tabChannels` / `tabCapabilities` / `mc*`）。
- 既有测试里引用页签 / 渲染 `ConsolePage` 的：单测 `console-model-config` / `console-role-page` / `console-c6-redesign` / `console-error-states` / `console-honesty` / `console-page-scroll`；e2e `console-real-constraints` / `console-usage-chart`。多数以管理员身份渲染并假设首屏是总览。

---

## 4. 设计

### 4.1 页面结构（Q10）

管理员看到的页签：`模型` | `运营总览` | `Agent 运行` | `用量与成本` | `高级配置`；`高级配置` 下二级页签：`模型渠道` | `能力配置` | `定价管理`。

- 默认落点用**渲染期推导**，不写 effect：`const [picked, setPicked] = useState<ConsoleTab | null>(null)`，`activeTab = picked 且对当前身份可见 ? picked : isAdmin ? "models" : "overview"`。`ConsolePage` 只在已登录时挂载、`initialUser` 来自服务端守卫，所以首帧 `isAdmin` 已定，不会先闪一下总览；身份中途变化（管理员 → 普通用户）时推导值自动回落到总览（沿用现有 `modelConfigTabHidden` 的兜底口径）。
- 非管理员：`ConsoleRolePage` 会把非管理员重定向到 `/workspace/usage`，所以这一支只是防御性的（单测直接渲染 `ConsolePage` 时会走到）：保持现状——总览 / 运行 / 成本 / 定价，不出现「模型」与「高级配置」。
- 三个现有面板组件原样复用，不改内部逻辑与 props；审计流水仍在「能力配置」面板里，不动。
- 跨面板跳转：现有 `handleOpenPricing(section?)` / `onOpenCapabilities` 改为——管理员 → 切到「高级配置」并选中对应二级页签（定价还要设 `pricingSection`）；非管理员 → 保持原行为。「模型」页上的「去调整顺序」（→ 能力配置 + 选中该能力）「去定价」（→ 定价管理 + 对应 section）走同一套。
- testid：二级页签保留 `console-tab-channels` / `console-tab-capabilities` / `console-tab-pricing`，但只在「高级配置」激活时渲染、放在 `data-testid="console-advanced-tabs"` 容器里（不再是 `console-top-tabs` 的子节点）；新增 `console-tab-models` / `console-tab-advanced`。
- 「模型」「高级配置」与现有模型配置页签一样：隐藏用户选择器与时间窗选择器，关掉 `useConsoleStats` 订阅。

### 4.2 「模型」页（新文件 `console-models-panel.tsx`）

数据：`useModelConfigForms(true)`、`useModelChannels(true)`、`useCapabilityBindings(undefined, true)`（全部能力）、每渠道一条 `useChannelProbe(channelId)`（`fetchModelConfigAudit({channelId, limit: 50})`，客户端取最新一条 `action === "probe"`；后端审计没有 action 过滤，所以要留窗口再筛）。

- 顶部：标题「模型」+ 一句说明（「给团队配模型：填一次密钥，所有成员都能在聊天框里选到。」）+ 主按钮「添加模型」。
- 空态（没有任何渠道）：引导卡 + 同一个「添加模型」按钮。
- **账号卡片**（每渠道一张，后端已按 `sort_order, created_at, name` 排序）：
  - 标题 `{preset.label} · {能力标签}`；`channel.preset` 为空时回退到 `forms.protocol_families[].label`（`forms.presets` 里没有空预设项，不能直接查）。能力 = 该渠道下绑定涉及的能力去重；无绑定时取该协议族可建的能力。副标题 `{channel.name} · {base_url}`（端点为空显示「未填端点」）。
  - 密钥行：当前生效凭据 → 加密凭据显示「密钥 ••••{secret_last4}」，env 凭据显示「环境变量 {env_var}」；没有生效凭据显示红色「未配置密钥」。
  - 状态行：账号启用 / 停用徽标。探活状态只对 `forms.channel_probe_families` 里的协议族（对话）显示：审计有记录 → 通过「连接正常 · {duration_ms} ms · {时间}」/ 失败「{detail}」（截断，悬停看全文）/ 无记录「未验证」。其余协议族没有免费探活，显示「按模型逐条测试」+ 行级汇总（如「3 条通过 · 1 条失败」）。
  - 卡片操作：添加模型（账号停用时置灰，提示「账号已停用，先启用账号」——后端会回 `channel_disabled`）、换密钥、改端点、重新探活（仅 `channel_probe_families` 含该协议族时显示；免费）、停用账号（已停用时为「启用账号」）。停用被后端拒绝时显示后端原话：422 `system_default_required`（其下有系统默认，先把默认改到别处）、422 `model_referenced`（模型名被配置引用）、409 `fallback_in_use`（被别的启用绑定当回退目标）→ 二次确认后带 `confirm_fallback=true` 重发（`disableModelChannel(channelId, version, confirmFallback)`，照现有渠道面板的写法，不重构）。
  - 展开区：该账号下的模型按能力分组。每行：名称（对话显示 `params.display_name ?? name`，其余显示 `name`）、上游模型 / 显示名、徽标——启用 / 停用；绑定级探活（`probe_status` + `last_probe_error`）；`restart_required` → 「重启后生效」；`unpriced` → 「未定价」（点进 高级配置 → 定价管理）；对话可见档位（`params.modes`）；系统默认；语音合成「已上架 / 未上架」；搜索 / 抓取 / 语音识别 / 文档识别显示「第 N 位」（N = 在该能力启用且账号启用的绑定里按 `priority` 的名次），N > 2 时标黄「当前不会被调用」。
  - 行操作：测试（仅 `forms.probe_families` 含该协议族时显示；无探针的组合显示「此接入方式暂不支持测试」）、设为默认（仅对话、已启用、非当前默认；确认「会把系统默认从 {旧} 换成 {新}」）、停用 / 启用（`disableCapabilityBinding` 带 `version`；后端原话：停用时 422 `system_default_required` / 409 `fallback_in_use`（二次确认后带 `confirm_fallback=true` 重发），启用时 422 `channel_disabled`，乐观锁冲突 409 `version_conflict` → 刷新后重试）、语音合成「上架 / 下架」（PATCH `{version, visible_to_users}`）。
- **测试按钮的语义**（Q12）：账号级「重新探活」= 免费 `connect`（只验端点 + key，不验模型 id）；行级「测试」= `generate` 真实最小调用（验「这把 key + 这个端点 + 这个模型 id」）→ 点击先弹确认「这次会真实调用一次，可能产生费用（{combo.notes 里的计费说明}）。继续？」（`unmetered` 的组合不弹）。账号探活通过后，行上仍可能显示「未验证」——那是模型 id 还没逐个验过。

### 4.3 添加模型向导（新文件 `console-add-model-dialog.tsx`，容器用 `@/components/ui/dialog`）

步骤条：① 账号 → ② 模型。从卡片点「添加模型」时跳过 ①，直接进 ②（账号摘要只读显示）。账号已停用时进不了向导（见 §4.2）。

**步骤 ① 账号**

1. 能力：8 选 1（`forms.capabilities[].label`，默认「对话」）。
2. 厂商 / 接入方式：由 `forms` 推导，不硬编码——取该能力的 `combos`；`combo.preset` 有值的每条是一个选项（显示 `combo.label`）；`combo.preset` 为空的，把该协议族 `presets` 逐个展开成选项（显示 `{preset.label} · {combo.label}`）。选中后显示 `combo.notes` 与能力 `notes`。
3. 已有账号复用：若存在同 `(protocol_family, preset)` 的启用渠道，顶部给单选「用已有账号 {标题}（密钥 ••••abcd）」/「新建一个账号」，默认前者（优先精确匹配所选厂商的那张卡；两侧 `preset` 都为空也算同一种）；选前者直接进 ②。
4. 端点 URL：预填 `preset.default_base_url`，可改；为空则必填。
5. API Key：密码框。`forms.master_key_configured === false` 时显示提示「服务器没有配置加密主密钥（CREDENTIAL_ENCRYPTION_KEY），不能直接保存密钥。请改填环境变量名，或让运维先配置主密钥。」并把输入换成「环境变量名」（预填 `preset.suggested_env_var`）。有主密钥时，「高级选项」里也可改用环境变量名。
6. 高级选项（折叠）：账号名称（默认自动）、密钥方式（直接输入 / 环境变量名）、`auth_style`（默认取预设）。
7. 「下一步」：建渠道（`createModelChannel`）→ 存密钥（`addModelChannelCredential({source, secret | env_var, activate: true})`）。
   - 渠道名自动 = `{preset}-{capability}`（如 `qihu-llm`、`ark-image`）；409 `name_taken` 时依次试 `-2`…`-5`，仍冲突显示后端原话并把焦点放到「账号名称」。
   - 渠道建成、密钥没存上：留在 ①，显示「账号已创建，但密钥没保存：{原因}」，给「重试保存密钥」「停用这个账号」。

**步骤 ② 模型**

- 能力选择：仅当该账号的协议族支持多个能力时显示（如 360 生图 / 生视频共用 `qihu_unified`）。
- 对话（`openai_chat`）：
  - 「获取模型列表」→ §4.4 接口；按钮在途置灰，每次打开向导只拉一次（`useChannelModels` 按 `channelId` 缓存，不随输入重拉；接口不限频，避免连点把上游打成 429）。列表带搜索 + 多选（原生 checkbox）；下方「手动添加模型 id」。任何失败 → 提示「拉不到模型列表（{原因}），请手动填写模型 id」并只保留手动输入。
  - 「已添加」的范围是**全库对话绑定**（任何账号、含停用）：`upstream_model` 相同的 id 标「已添加 · {绑定名}（{账号名}，已停用）」并禁选；手动输入命中同一规则时给红字。注册名撞车（`name_taken`）另算，可自动加后缀。
  - 列表拉到了、但手动填的 id 不在列表里 → 黄字提示「这个 id 不在账号返回的列表里，可能不可用；可以保存，保存后用『测试』验证」。
- 非对话：
  - `model_is_label` 的组合（订正后 9 条）→ 不显示该输入，显示名自动 = `combo.label`。
  - 其余组合显示「上游模型 id / 音色 id」输入（必填），提示取 `combo.notes`。生图 / 生视频按 `provider_slots` 里所选槽位的 `model_editable` / `fixed_model` / `default_model` 处理：可编辑的槽位预填 `default_model`（提示「代码内置默认值，`config.yaml` 可覆盖」），可改；模型写死的槽位预填 `fixed_model` 并置为只读；通义万相槽位预填槽位 id 并提示「该槽位不使用模型 id 与渠道端点，后端仍要求模型 id 非空」。
  - 主路径必填参数：`combo.params_schema.required` 里的字段（生图 / 生视频的 `provider`、语音合成的 `gender`），用裁剪后的子 schema 交给 `ParamEditor` 渲染。语音合成在主路径多一个「上架给成员（音色出现在视频配音的音色列表里）」开关，默认关。
  - 生图 / 生视频的槽位选择器：已被占用的槽位（该能力下启用且账号启用的绑定用了同一个 `params.provider`）置灰并写明占用者；后端仍回 `slot_taken` 时显示原话。按裁定 13：槽位按 `vendor` 分组，置灰判据是**渠道的 `preset`（密钥来源）而不是协议族**——`openai_compatible_image` 族允许任意预设，按族判会误放行；`preset` 为 `ark` / `qihu` 时把其他厂商组的槽位置灰，其他预设（含 `openai_compatible` 与空）不过滤，但选项里写明「密钥会写进 `{credential_field}`」；`uses_endpoint` 为假的槽位（通义万相）提示「不使用渠道端点」；模型写死的槽位标「模型写死」。
- 高级选项（折叠）：完整 `ParamEditor`；对话的注册名 / 显示名 / 可见档位（默认三档全勾）；非对话的绑定名（默认 = 上游模型 / 音色 id，截到 64；显示名类用 `combo.label`）。**不放「设为系统默认」**（§10 裁定 8）。
- 「保存」：
  1. 请求在途时按钮置灰（防重复提交）；向导记下本次已建成的绑定 id。
  2. 逐条 `createCapabilityBinding`。对话：`enabled: false`、`params.modes = ["flash","standard","ultra"]`、`params.display_name` 默认 = 模型 id；**不传** `is_system_default`、不传 `visible_to_users`（对话可见性只看 `modes`）。非对话：`enabled: true`、`visible_to_users` = 上架开关（默认 `false`）。
  3. 名称规则：对话注册名 = 模型 id 把空白与 `/` `\` 换成 `-`（后端只禁这三类）、截到 64；与已有对话绑定或本次其他选中项重名 → 追加 `-{preset}`，仍重名 → `-2`、`-3`…；后端仍报 `name_taken` → 显示原话。`model_taken` → 该 id 已被别的绑定占用，**改名没用**，标成失败并说明占用者。
  4. 对话：全部建完后调一次 `probeModelChannel(channelId)`（免费 `connect`，覆盖该账号下全部新模型）→ 通过才逐条 `patchCapabilityBinding({version: created.version, enabled: true})`（探活不抬版本；撞版本冲突就重新拉绑定、用新 version 再试一次）；命中 `probe_cooldown` 时等 10.5 秒自动重试一次；失败 / 超限 → 保持停用。后端在启用时自动补系统默认（系统里没有默认时）。
  5. 非对话不做自动探活，行上标「未验证」。
  6. 结果：全部成功 → 关闭向导、刷新卡片、提示「已添加 {n} 个模型」，并按能力追加：生图 / 生视频「重启网关后生效」；搜索 / 抓取 / 语音识别 / 文档识别「排第 N 位，每次只尝试前 2 条」；语音合成「音色未上架给成员，需要时在行上打开『上架』」。部分成功 → 留在 ②，列出已建成的与每条失败原因（后端原话），给「重试失败项」（先重新拉绑定，按 `(channel_id, capability, upstream_model)`（对话）/ `(channel_id, capability, name)`（非对话）去重，只补没建成的）「停用这个账号」「先这样」。「停用这个账号」被后端拒绝时（§3.1 的停用守卫）显示原话，向导不关。

### 4.4 后端只读增量

1. **`GET /api/admin/model-channels/{channel_id}/models`**（`routers/admin_model_config.py`，沿用 router 的 `require_admin` 与错误信封）：
   - 渠道不存在 → 现有 404 语义。
   - `protocol_family != "openai_chat"` → 422 `models_list_unsupported`（`InvalidInput`）：「该接入方式没有模型列表接口，请手动填写模型 id。」
   - 其余前置校验复用 `probe.validate(channel, None, secret, TIER_CONNECT)`（凭据缺失 `credential_missing`、端点缺失 `missing_base_url` 等原样报错）。
   - 调上游：`GET {base}/models`，头由 `probe.auth_headers` 生成，超时 `probe.CONNECT_TIMEOUT_SECONDS`（10 秒）。解析 `{"data": [{"id": …}]}`：只收非空字符串 id，去重、排序、最多返回 500 个（超出时 `truncated: true`）；缺 `data` 数组或响应不是 JSON → 502 `models_list_failed`，message 用固定文案，**不回显响应体**。
   - 非 2xx / 超时 / 连接失败 → 502 `models_list_failed`（`ModelConfigError(502, …)`），message 用 `probe._call` 返回的 `outcome.error`（已脱敏、≤200 字）。
   - **不调** `check_probe_allowed`、**不调** `record_probe`：不占探活冷却与日额度、不写审计（否则「拉列表 → 保存 → 自动探活」会撞 10 秒冷却）。不加独立限频（管理员专用，上游自带限流）。
   - 响应：`{"models": ["…"], "endpoint": "https://…/models", "duration_ms": 123, "truncated": false}`。
   - 实现落点：`probe.py` 新增 `list_models(channel, secret)`，复用 `_call` / `auth_headers` / `_llm_base_url`；router 只做取渠道、取密钥、判协议族、调用、把失败映射成 502。
2. **`forms` 补只读字段**：
   - `form_schemas()["combos"]` 每项新增 `model_is_label`、`unmetered`（`schemas.py`，纯新增），并订正 360 智搜 / 360 网页分析两处错标（§10 裁定 5）。没有它们前端无法判断「模型」一栏是 id 还是显示名、测试是否计费。
   - `get_forms()` 新增 `probe_families`：`probe.py` 加 `probe_families()`（函数内 `from app.gateway.model_config.adapters import probing` 后的 `sorted(PROBERS)`，= 12 个协议族；那个 import 就是工具类探针的登记动作，写法照 `channel_probe_families()`），`channel_probe_families()` 口径不变（§10 裁定 12）。
   - 四个组合各补一条 `notes`（§10 裁定 11）。
   - `get_forms()` 新增 `provider_slots`（形状与取值见 §10 裁定 13）。

### 4.5 文案与 i18n

新页面全部文案进 `console` 命名空间（`zh-CN` / `en-US` 同步），组件里不硬编码中文。厂商 / 能力 / 组合 / 参数标签与说明一律取后端 `forms`，不在前端另立一套。

---

## 5. 改动清单

### 批次 1 —— 后端只读增量（commit 1）

- [x] `backend/tests/test_model_config_models_list.py`（新）：先写失败测试——① `openai_chat` 渠道 + MockTransport 返回 `{"data":[{"id":"b"},{"id":"a"}]}` → 200 且 `models == ["a","b"]`；② 非 `openai_chat` 渠道 → **422** `models_list_unsupported`；③ 未知渠道 → 404；④ 上游 401 → 502 `models_list_failed`，响应体与日志里没有密钥明文；⑤ 无凭据 → `credential_missing`；⑥ 调完列表后立刻 `POST /model-channels/{id}/probe` 不撞冷却、审计表没有多出 `action='probe'` 行；⑦ 非管理员 → 403；⑧ 响应不是 JSON 或缺 `data` 数组 → 502 `models_list_failed`；`data` 里有条目缺 `id` / `id` 非字符串 → 跳过该条、其余正常返回；全部被跳过 → 200 + `models: []`（不 500、不当失败）；⑨ 超过 500 个 id → `truncated: true`。夹具与 `probe._transport` 注入方式照 `backend/tests/test_admin_model_config_router.py` / `test_model_config_probe_and_seed.py` 的现成写法。
- [x] `backend/tests/test_model_config_schemas.py` 补断言：`form_schemas()["combos"]` 每项都有 `model_is_label` / `unmetered`，且与 `COMBOS` 一致。
- [x] `backend/tests/test_model_config_capabilities.py`：在现有 `test_tools_without_an_upstream_model_treat_it_as_a_display_label` 里补两条——360 智搜、360 网页分析 `model_is_label is False`（adapter 把 `upstream_model` 发给上游）；其余 label 组合的断言不变。
- [x] forms 响应相关测试（`test_admin_model_config_router.py` 或现有 forms 测试）：`GET /model-config/forms` 含 `probe_families`（= 登记了探针的 12 个协议族），`channel_probe_families` 仍只有 `openai_chat`；含 `provider_slots`——`image` 6 个 / `video` 4 个槽位，`id` 与 `schemas.IMAGE_PROVIDER_SLOTS` / `VIDEO_PROVIDER_SLOTS` 一致，`label` 与 registry 标签表一致，`vendor` / `credential_field` / `uses_endpoint` 与 `SLOT_FIELDS` 一致（`dashscope` 的 `uses_endpoint is False`），3 个 gpt-image 槽位 `model_editable is False` 且 `fixed_model` 非空，`dashscope` 的 `model_editable is False`，6 个可编辑槽位的 `default_model` 等于 `VideoGenConfig` 对应字段的默认值。既有 `test_model_config_materialize.py::test_slot_fields_match_the_provider_registry_key_map` 已钉住凭据字段与 registry 的一致性，先读它，别重复或误改。
- [x] `probe.py` 加 `list_models` / `probe_families`；`routers/admin_model_config.py` 加端点、`probe_families` 与 `get_forms()` 里的 `provider_slots`；`schemas.py` 导出两个布尔、订正错标、补 notes。定向测试转绿。
- [x] 跑 `backend/tests/test_model_config_*.py` 与 `test_admin_model_config_router.py` 全绿。

### 批次 2 —— 「模型」页与向导（commit 2）

- [x] `frontend/tests/unit/core/console/model-config-api.test.ts` 补 `fetchChannelModels`（URL、方法、错误映射）；`fetchModelConfigAudit({channelId})` 的断言已有（`/model-config/audit?limit=20&channel_id=c1`），只确认不回归；`useChannelProbe` 的筛选（取最新一条 `action === "probe"`）在卡片用例里覆盖。
- [x] `frontend/src/core/console/model-config/{types,api,hooks}.ts`：`ModelConfigChannelModels` 类型（含 `truncated`）、`fetchChannelModels(channelId)`、`useChannelModels(channelId, enabled)`、`useChannelProbe(channelId)`（`limit: 50` + 客户端筛 `action === "probe"`）；`useCapabilityBindings` 的 `capability` 放宽为 `ModelConfigCapability | null | undefined`（`undefined` = 查全部，key 用 `capability ?? "all"`；`null` 维持「不查」，`enabled: enabled && capability !== null`），现有调用方行为不变。
- [x] `frontend/tests/unit/components/workspace/console/console-models-panel.dom.test.tsx`（新）：空态；卡片渲染（厂商 / 端点 / 密钥末四位 / 探活状态与延迟 / 失败原因；非对话协议族不显示账号级探活）；展开区按能力分组、行徽标（未验证 / 重启后生效 / 未定价 / 第 N 位 / 已上架）与行操作（测试按钮只在 `probe_families` 内显示；费用确认；设为默认确认；停用被拒显示后端原话）；账号停用时「添加模型」置灰。
- [x] `console-models-panel.tsx`（新）实现 §4.2。
- [x] `frontend/tests/unit/components/workspace/console/console-add-model-dialog.dom.test.tsx`（新）：步骤 ① 校验（端点必填、密钥必填、无主密钥时切到环境变量名、渠道名冲突自动加后缀、密钥保存失败后的「重试 / 停用这个账号」）；步骤 ②（拉列表成功 → 多选；已占用的 id 标「已添加」并禁选；手动 id 不在列表的黄字；`model_is_label` 不显示模型输入而 360 智搜 / 360 网页分析显示；生图 / 生视频必填 `provider`、已占用槽位置灰、槽位按厂商分组且与账号预设不符的置灰、写死模型的槽位输入框只读、可编辑槽位预填 `default_model`、通义万相槽位提示端点不生效；语音合成上架开关默认关；对话默认三档全勾）；保存序列（对话：停用建出 → 渠道探活 → 通过才启用；`model_taken` 标失败不重试；探活失败保持停用并给重试；冷却自动重试一次；非对话：直接启用 + 「未验证」+「重启后生效」/「第 N 位」提示）；在途置灰防重复；部分失败汇总与「重试失败项」去重。
- [x] `console-add-model-dialog.tsx`（新）实现 §4.3。
- [x] 两份 locale 补 `console` 新键；`pnpm check` + `pnpm test` 绿。

### 批次 3 —— 控制台页签（commit 3）

- [x] `console-page.tsx`：`ConsoleTab` 增加 `models` / `advanced`；默认落点按 §4.1 渲染期推导；`高级配置` 二级页签；`handleOpenPricing` / `onOpenCapabilities` 按身份映射到二级页签；模型配置类页签的「隐藏选择器 / 关订阅」判断覆盖新页签。
- [x] 更新受影响的既有测试——先 `grep -rl 'console-tab-\|console-top-tabs\|/workspace/console' frontend/tests` 清点（2026-12-10 清点：单测 `console-model-config` / `console-role-page` / `console-c6-redesign` / `console-error-states` / `console-honesty` / `console-page-scroll`；e2e `console-real-constraints` / `console-usage-chart`）：凡以管理员身份渲染 / 访问控制台并假设首屏是总览的断言，先点 `console-tab-overview`；点 `console-tab-pricing` / `-channels` / `-capabilities` 的先点 `console-tab-advanced`；页签清单断言改成「顶层五项 + 高级配置内三项」；身份中途变化用例改成停在「模型」/「高级配置」时退回总览。

### 批次 4 —— 验收与收尾

- [x] 在 worktree 起本地栈（gateway + 前端 + nginx；本地起栈口径见根 AGENTS.md「服务器与部署」与 `docs/personal-server-deployment-guide.md`；**不部署**），按 §6.2 实走并计时。
- [x] `make check`；`cd backend && make test`；`cd frontend && pnpm check && pnpm test` 全绿。
- [x] `gh pr create --draft` → 自查 → `gh pr ready` → 等 AI 评审与 CI（后台通知驱动，不轮询）→ 按 3 轮上限处置 → `gh pr merge --rebase`。
- [x] 收尾 docs：changelog（含「验收记录」）、本计划状态回填、`docs/findings-backlog.md` 登记（§9 的遗留项 + 更新既有条目 200 / 202；按用户要求 backlog 只追加在工作区、不提交）。

---

## 6. 验证清单

### 6.1 实现级（进 pytest / vitest，拦回归）

见 §5 各批次的测试项。要点：新接口的 9 条断言；`forms` 的新字段与订正；卡片与向导的渲染 / 校验 / 保存序列；页签结构、默认落点与跳转映射。

### 6.2 行为级（本批是行为变更，必须 ≥1 条）

在隔离 worktree 的本地栈上实走（Playwright 走真实 UI 或 API 级脚本）：

1. **主路径计时**（对话）：管理员登录 → 「模型」页 → 添加模型 → 对话 + 厂商 + 端点 + 密钥 → 获取模型列表 → 勾选 → 保存 → 卡片显示探活通过与延迟。**从打开控制台到成员侧 `GET /api/models` 出现新模型**（且三档都在）为止计时，记录实际秒数；目标 ≤ 120 秒。**没有真实 key 时**：在 worktree 里起一个本地假上游（只实现 `GET /v1/models` 与 `POST /v1/chat/completions`，返回固定模型列表与 1 token 回复），把向导的端点指向它跑通整条主路径——这验证的是界面与后端流程，不等于真实厂商可用；真实 key 的「探活通过」与「成员可选」记为未验证。
2. **成员零配置**：用成员账号登录，不做任何配置，聊天框模型选择器里能选到上一步的模型。
3. **失败路径**：用一把无效 key 重复主路径 → 账号与模型建成但保持停用，卡片显示失败原因，向导给「重试 / 停用这个账号」；点「停用这个账号」后卡片变为停用。
4. **非对话能力**（覆盖目标 d）：8 类能力各建一条绑定（假 key 即可，不触发上游调用），全部在界面上完成，不碰代码与配置文件：生图 / 生视频 → 保存后显示「重启后生效」；搜索 → 行上「测试」先弹费用确认；语音合成 → 默认未上架、行上可上架；360 智搜 / 360 网页分析 → 显示「上游模型 id」输入并带提示；方舟生图等无探针的组合 → 不显示「测试」；生图 / 生视频 → 槽位下拉按厂商分组、与账号预设不符的置灰、写死模型的槽位输入框只读、可编辑槽位预填默认模型 id、通义万相槽位提示端点不生效。另对 21 个组合做一遍**静态走查**（只看 `forms` + 向导渲染，不建绑定）：必填项、提示来源（`notes` / 通用提示 / 无）、`model_is_label` 的组合不显示输入。
5. **多家 key 与占用**：同一厂商第二个账号 → 已占用的 model id 标「已添加」并禁选；选一个未占用的 id 能建成；手动填已占用的 id 给红字。
6. **停用账号**：停用账号后「添加模型」置灰；重新启用后恢复。
7. **防重复**：保存请求在途时连点「保存」，只建成一份。
8. **无主密钥形态**（把本地 `CREDENTIAL_ENCRYPTION_KEY` 置空重启）：步骤 ① 出现明确提示并可改用环境变量名。

需要真实 key 才能验证 1 / 2 的「探活通过」与「成员可选」；执行时从备份快照取单个变量到当前 shell。若届时未获授权用真实 key，就按第 1 条的假上游或假 key 走通，并如实记录为未验证，**不写成已验证**。

### 6.3 部署后验证（不在本地做，不写进「已验证」）

- 生图 / 生视频的真实生成与重启生效。
- 语音合成音色可听、搜索 / 抓取 / 识别 / 文档识别的真实调用与计费；行级「测试」对真实 key 的结果。
- 多副本部署下主密钥一致、`CREDENTIAL_ENCRYPTION_KEY` 已配。

---

## 7. 部署前置

`CREDENTIAL_ENCRYPTION_KEY` 决定向导的「直接输入密钥」能不能用（既有行为，本计划不改后端；加密走 `app.gateway.auth.crypto.CredentialEncryption`，取的就是这个变量的 32 字节十六进制值）。2026-12-10 的核查结论（核对过程与命令在仓库外的运维记录里）：

- **公司生产**：随 2026-11-12 的首次安装包带上——包内 `.env` 的这一行有值、格式是 64 位十六进制；安装脚本只改部署路径，升级脚本从不替换 `.env`。所以公司服务器自首次安装起就带着可用的主密钥，除非有人手工删改过这一行。这一条是按安装包推断的，部署前在服务器上数一次确认。
- **测试服务器**：运维记录逐条登记 `.env` 改动，从未出现这个变量，按记录推断未配置 → 那里的「直接输入密钥」不可用，只能填环境变量名。
- 用到这段代码的模型配置台 2026-12-09 才进 main，更早的部署包里有没有这个变量不影响结论。

部署前动作（不在本计划里代配、不改 `.env`、不改 `docker/`）：

- [ ] 公司服务器与测试服务器各数一次（只看计数，不打印值）：`grep -c '^CREDENTIAL_ENCRYPTION_KEY=' <部署目录>/.env`。
- [ ] 未配置时由用户决定：补一行 32 字节十六进制主密钥（生成方法写在 `.env.example` 里）后重建 gateway，或继续用环境变量名。

注意：主密钥一旦用来加密过凭据就不能换——密钥是直接用的，换了之后已存的加密凭据解不开。

---

## 8. 明确不做

- 不改数据模型（无迁移）、不改探活限频、不改后端校验语义（例外：§10 裁定 5 订正两处 `model_is_label` 错标）。
- 不改成员模型选择器、不做成员自带密钥（BYOK）、不做普通用户的「我的渠道 / 凭据」入口（backlog 既有条目）。
- 不删任何现有能力、组合或页面；现有两个面板与定价页原样保留。
- 不部署、不跑付费调用；生图 / 生视频等真实生成属部署后验证。
- 不碰 ViMax、不碰声音分身（音色工坊）。
- 不做「一键从旧配置迁移到新页面」：旧渠道 / 绑定在新页面上照常显示与管理。
- 不补模型 / 音色目录（只按裁定 11 补几条提示）；不做生图 / 生视频热生效；不放松 `model_taken` / `slot_taken`。

---

## 9. 风险与回退

| 风险 | 缓解 |
|---|---|
| 向导把「渠道 / 绑定 / 探活 / 启用」四步藏起来，出错时管理员不知道卡在哪 | 每步失败都说明建到了哪一步 + 后端原话 + 「重试 / 停用这个账号」（Q16） |
| 账号级探活状态靠审计流水（后端没有 action 过滤） | 每渠道单独查 50 行、客户端取最新一条 `action == "probe"`；窗口内没有就显示「未验证」而不是「通过」；行级状态用绑定上的 `probe_status`（精确）。升级路径：后端渠道列表补 `last_probe` 字段（计划外，须回规划侧） |
| 同一 model id 全库只能挂一条对话绑定（`model_taken`），停用旧绑定也不释放 | 列表里标「已添加 · 占用者」并禁选；手动输入给红字；Q4 的「多家 key 并存」只对不同 model id 成立。放松约束是后端计费口径问题，本批不做，登记 backlog |
| 生图 / 生视频：槽位与账号厂商不匹配后端不校验、同一厂商多账号会互相顶掉、3 个槽位模型写死、`dashscope` 的模型 id 与端点静默不生效 | 按裁定 13 导出 `provider_slots`：向导按厂商分组、按渠道预设置灰不符的槽位、标出写死槽位、显示密钥写入的字段；后端仍不校验（`openai_compatible` 与空预设不过滤），登记 backlog |
| 生图 / 生视频保存后要重启网关才生效 | 行上与保存结果里明说；目标 d 的边界写明；热生效登记 backlog |
| 6 个组合没有探针 | 行上不显示「测试」，显示「此接入方式暂不支持测试」；补探针登记 backlog |
| 订正 `model_is_label` 后，存量 360 智搜 / 360 网页分析 绑定若 `upstream_model` 带空白（原先当显示名填的），再编辑会撞 422 `invalid_upstream_model` | 不做数据迁移；报错里提示改成真实 id（这类绑定发到上游本来就不对，上游要的是接口档位 / 对话模型 id）。执行时在本地库查一次有没有这种行，有则告知用户 |
| 自动探活撞 10 秒冷却 / 每日 50 次 | 列表接口不占额度；冷却自动重试一次；超限保持停用并显示原因，行上可手动「启用」 |
| 名称自动生成撞车 | 前端本地去重 + 后端 `name_taken` 原话兜底；`model_taken` 不重试（改名无效） |
| 默认落点改「模型」牵动既有测试 | 批次 3 先清点全部受影响测试（单测 6 个文件 + e2e 2 个 spec），逐个更新后再推 |
| 改动面大、评审轮次多 | 单 PR、draft→ready、一轮一推；评审发现按 3 轮上限分流 |
| 回退 | 整批在单一分支，回退 = 不合入；已合入则 revert 三笔 feat commit，现有页面未改语义（只换了页签位置） |

遗留登记（收尾时写进 `docs/findings-backlog.md`）：同一把 key 多能力各贴一次；同一 model id 不能挂两把 key；生图 / 生视频重启才生效、槽位与厂商不匹配不校验、同一厂商多账号互相顶掉；非对话组合缺模型 / 音色目录；6 个组合没有探针；账号级探活状态依赖审计窗口；停用账号的「回退引用」确认逻辑现有三处重复（更新既有条目 202）；`generate` 探针 `max_tokens=1` 的假阴性（既有条目 200）。

---

## 10. 裁定记录（2 / 5 / 11 / 12 / 13 已由用户 2026-12-10 确认；其余条目未否决即按此执行）

1. **默认落点**：管理员进控制台默认落在「模型」页（Q10 已含「默认入口」）；实现上用渲染期推导，不写 effect（§4.1）。
2. **已确认（用户 2026-12-10）——厂商选项由后端 `forms` 决定，不硬编码四家**：对话能力下正好是 360 / DeepSeek / 火山方舟 / OpenAI 兼容网关；其他能力列出各自已有的接入方式（火山 openspeech、豆包搜索、DuckDuckGo、Jina、InfoQuest）。用户确认：核心诉求是各种能力都能由管理员在界面上自己配置、填 API，不需要开发端或运维端代劳（已写成目标 d）。
3. **绑定创建顺序**：对话先按停用建出 → 渠道级免费探活一次 → 通过才启用；非对话直接启用并标「未验证」（现有面板对非对话也先探活再启用，本计划不做自动付费探活）。
4. **模型列表接口不占探活冷却 / 日额度、不写审计**，且只对 `openai_chat` 开放。
5. **已确认（用户 2026-12-10）——`/model-config/forms` 的 `combos` 增导 `model_is_label` / `unmetered`，并订正 360 智搜、360 网页分析两处错标**（改为 `False`）：依据是 adapter 实际把 `upstream_model` 发给上游（`search_360.py` 的 `ref_prom`、`fetch_360.py` 的 `model`）。这是整批唯一改后端校验语义的地方；存量行再编辑时的副作用见 §9。
6. **账号级探活状态取每渠道审计查询**（`channel_id` + `limit=50`，客户端取最新一条 `action='probe'`），不新增后端字段。
7. **同一把 key 在不同能力下要各贴一次**：后端按协议族分渠道，且前端读不回旧 key。第一版只在卡片标题上写清「厂商 · 能力」，不做跨渠道复用。
8. **向导里不放「设为系统默认」**：创建时永不传 `is_system_default`（传 `true` + 停用会被后端 422 `system_default_disabled`）；系统里没有默认时后端在启用那一步自动补位；要换默认在模型行上点「设为默认」（确认会顶掉当前默认）。
9. **页面级「添加模型」时若已有同厂商同协议的账号，默认选「用已有账号」**，可改「新建一个账号」（多家 key 并存仍然支持，但同一 model id 只能挂一条，见 §9）。
10. **「换密钥」= 新增一条凭据并激活**（后端自动停用旧的），失败保留旧的；**「停用」沿用后端语义**（不物理删除），被引用时显示后端理由。
11. **已确认（用户 2026-12-10）——四个「要填真实 id 但没有提示」的组合各补一条 `notes`**：360 语音识别「上游模型填识别模型 id（如 volcengine/asr-turbo）。」、360 语音合成「上游模型填音色 id（如 zh_female_vv_uranus_bigtts）。」、360 网页分析「上游模型填用来读网页的对话模型 id（如 360gpt-pro）。」、火山 openspeech TTS「上游模型填火山语音控制台里的音色 id（speaker）。」——内容取自各自 adapter 的 docstring，不新增字段。
12. **已确认（用户 2026-12-10）——`forms` 增导 `probe_families`**（登记了探针的全部协议族）：行级「测试」只对有探针的组合显示，无探针的 6 个组合显示「此接入方式暂不支持测试」。
13. **已确认（用户 2026-12-10）——`forms` 增导 `provider_slots`**：在 `get_forms()` 里组装（`schemas` 顶层 import `materialize` 会循环依赖），形状 `{"image": [...], "video": [...]}`，每项 `{"id", "label", "vendor", "credential_field", "uses_endpoint", "model_editable", "fixed_model", "default_model"}`：
    - 分组与 `id` 取自 `schemas.IMAGE_PROVIDER_SLOTS` / `VIDEO_PROVIDER_SLOTS`（`SLOT_FIELDS` 的键不带能力信息，只提供字段映射）；
    - `vendor` / `credential_field` / `uses_endpoint` 取自 `materialize.SLOT_FIELDS`：`ark_api_key` → `ark`、`qihu_api_key` → `qihu`、`dashscope_api_key` → `dashscope`；`uses_endpoint` = 端点字段存在（只有通义万相为假，它不用渠道端点）；
    - `label` 取自 `video_gen/providers/registry.py` 的 `_IMAGE_PROVIDER_LABELS` / `_VIDEO_PROVIDER_LABELS`（只 import 静态表，不构造 provider）；
    - `model_editable` = 槽位有模型字段且不在 `_HARDCODED_MODELS` 里；`fixed_model` = `_HARDCODED_MODELS.get(id)`（3 个 gpt-image 槽位）；`default_model` = `VideoGenConfig.model_fields[模型字段].default`（只读字段默认值、不实例化，6 个可编辑槽位都有）。
    - 向导的槽位选择器按 `vendor` 分组，标出「模型写死」的槽位，可编辑槽位预填 `default_model`。置灰判据是**渠道的 `preset`（密钥来源），不是协议族**——`openai_compatible_image` 族允许任意预设，按族判会误放行；`ark` / `qihu` 预设下把其他厂商组的槽位置灰，其他预设（`openai_compatible` 等）与空预设不过滤，但选项里写明「密钥会写进 `{credential_field}`」。后端仍不校验槽位与厂商是否匹配，登记 backlog。
