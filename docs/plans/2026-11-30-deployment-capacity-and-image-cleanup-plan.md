# 部署容量与镜像清理实施计划（沙箱内存/暖池 · legacy 服务门控 · recursion_limit）

> **状态**：仓库侧已执行（两个 PR 已合入 main）、服务器 runbook 待用户执行（定稿 2026-11-30；调研基准 commit `08393158`；两个串行 PR + 四份服务器 runbook（R0–R2、R4）；2026-12-03 服务器取证后六个决策门全部回填——部署走 deploy compose（Compose v2.6.0）、沙箱实际 3g、线上无 remotion 任务、撞步数墙的 run 约 1.3% 且续作后都能完成、PPT 备用服务 7 天零请求、worker 槽位不饱和；因此 worker 扩容不在本批执行，已拆出到 `docs/plans/pending/2026-12-03-production-worker-scale-out-plan.md`；2026-12-03 用户拍板：先做 PR 2、再做 PR 1，loop 检测公式不改，PR 开发由 agent 执行、服务器部署与操作由用户执行——计划已确认，可以开工；2026-12-03 执行进展：PR 2（recursion_limit 5000）已合入 main（PR #79，`99f06433`）；PR 1（legacy 服务门控）已合入 main（PR #80，`9f5b2d38`，OCR 四轮处置见 changelog batch-a）；两份 changelog 已入库；服务器侧 R4（recursion 生效）、R2（legacy 下线）、R1（沙箱 6g / 暖池 6）待用户按 runbook 执行，操作卡已交付；2026-12-04 runbook 订正（评审核实四条均属实）：R2 第二条预检补两个 `:?` 变量、停 remotion 后显式重启网关清 60s 探测缓存再验 503、R1/R4 及回滚的网关重启统一 `up -d --force-recreate --no-deps gateway`、PPT 回滚改条件性表述——PR #85，见 `docs/changelog/changelog-2026-12-04-deployment-runbook-corrections.md`，R2 操作卡已按订正重新交付；本计划不含部署动作，部署由用户按 runbook 另行下达）。
> **TL;DR**：本批做三件事——沙箱 `mem_limit: 6g` / `replicas: 6`（服务器 config + 示例/文档）、`ppt-converter` 与 `remotion-worker` 改 `profiles: [legacy]` 默认不构建不启动（定义与镜像全保留；remotion 一条命令回滚，ppt 回滚以网关创建时已带同一密钥为前提，否则先 recreate 网关——2026-12-04 订正）、Web 端 `recursion_limit` 2500→5000（前后端成对）。关键决策 = legacy 服务门控而非删除；`:?` 硬校验必须连同 legacy 服务**自身**一起摘除（实证：未激活 profile 的服务照样参与插值）；remotion 可干净下线（用户确认线上无存量任务；若日后重新启用该池，须先补上非 create 入口的池探测，否则存量作品点「重新合成」会永久卡死——未认领的 composing 行**永不收尸**）；recursion 提升已由取证证实（被截断的 run 续作后都能完成，是正常长任务）；worker 扩容经取证不触发（约 3 天仅 5 个合成任务），已拆出到 `docs/plans/pending/2026-12-03-production-worker-scale-out-plan.md`。影响面 = PR 1 零业务代码（`docker/`、`scripts/`、`.env.example`、`config.example.yaml`、`backend/tests/`、部署文档、根 `AGENTS.md`），PR 2 是唯一业务代码改动（`frontend/src/core/threads/hooks.ts` + 网关钳制常量/schema 默认）；不递增 `config_version`（仅值变化，无 schema 字段增减）。

**Goal:** 在不动业务链路的前提下完成四项部署形态调整，并为每项给出可审计的验证与回滚路径：① 沙箱容器内存上限 6g、暖池软上限 6；② 默认部署不再构建/启动 `ppt-converter` 与 `remotion-worker`，功能保留（PPT 走网关本地 LibreOffice；remotion 池可一条命令拉回）；③ worker 扩容——取证后判定不触发，拆出为 pending 计划（保留编号以便与任务书对照）；④ Web 端单次 run 的步数预算提升到 5000。

**背景（已逐条对代码复核）:** `production-worker`（ffmpeg 池）是图片动效 / AI 视频 / PPT 转视频成片合成的必需执行器，不认领 `vimax` 与 `remotion_*`，**不能删**；`ppt-converter` 全仓唯一消费方是 `backend/app/gateway/voice_twin/ppt_extract.py:497-509` 的 `convert_pptx_to_images_auto`（本地 LibreOffice 优先，失败/超时 120s 才走 sidecar），而网关镜像自带同一套 LibreOffice + 字体回退（`backend/Dockerfile:96-116`）；`remotion-worker` 只服务 `remotion_course` / `remotion_still`，而首页「文字动效」走的是 `course-video` Agent（沙箱内 `/opt/remotion-template` + `npx remotion render`），与该池无关；沙箱 `replicas` 是暖池**软上限**（只驱逐已释放的暖容器，活跃容器不动，`warm_pool_lifecycle.py:39-56`、`aio_sandbox_provider.py:791-796`），配置在网关启动时加载一次；`recursion_limit` 由前端下发、网关按 `AppConfig.max_recursion_limit` 钳制。

**grill 前置豁免:** 本批为配置/运维批 + 常量调整，不新增功能或产品面，按根 `AGENTS.md`「文档治理」豁免；决策树以本文「评审决策记录」Q1–Q15 内嵌。

---

## 〇、差异与订正（与任务书事实不一致处，先读）

| # | 任务书口径 | 复核结果 | 对计划的影响 |
|---|---|---|---|
| D1 | 「池不在时返回 503 明确报错，不会悬死」 | 只对 `POST /create` 成立（`routers/video_gen.py:897-906`）。`/recompose`（重新合成）、`/render`（草稿渲染）、`/still-preview`（静帧预览）以及帧重生后的自动重合成**都没有**池探测保护。更关键：未被认领（lease 为 NULL）的 composing 行，网关兜底明确「不收」（`_shared/task_framework/service.py:715-731`），超 30 分钟只写一句「排队时间较长」告警 | remotion 下线后，存量作品点「重新合成」= **永久停在合成中**，且原 ready 状态被覆盖。决策门 G2 的判据从「有无 draft」扩大到「有无任何仍可见的 remotion_course 任务」——已回填：线上无存量，本批不受影响；该缺陷保留为第七节登记项，日后重新启用 remotion 池前必须先修 |
| D2 | 「服务删了但 gateway env 还在，compose 会拒绝启动」 | 范围更大。实证（Compose v5.0.2）：**未激活 profile 的服务同样参与变量插值**，只给 `ppt-converter` 加 `profiles` 而保留它自己的 `PPT_CONVERTER_SECRET:?`，则 `config --services` 乃至显式 `--profile legacy` 全部 exit 1 | `:?` 必须两处都摘：网关 env **和** legacy 服务自身 env（三个 compose 共 6 处 + 两个脚本的密钥生成逻辑） |
| D3 | 「服务器用 deploy compose 还是 deploy.sh 的 quickstart compose」二选一 | 仓库里是两条完整通路：A = `docker/docker-compose-deploy.yaml`（离线镜像、多副本、项目名 `deerflow-deploy`）；B = `scripts/local-deploy.sh` 上传到 `/opt/trainer-ai` → 远程 `scripts/deploy.sh` → quickstart compose（项目名 `deer-flow`，现场构建，各服务单副本）。B 的 worker 带 `container_name`（无法直接扩多副本）、未设 `MAX_CONCURRENT_TASKS`（默认 2 槽）、`mem_limit: 4g` | 「3×3=9 槽」只对 A 成立。新增决策门 G0；若为 B，改动 3 前提不成立 |
| D4 | （未提及） | 同步新 compose 后跑 `up -d`，**已在跑的 legacy 容器不会被停掉**（带不带 `--remove-orphans` 都一样）；不带 profile 的 `down` 也不清它们 | 「默认不启动」≠「自动下线」。runbook 必须有显式 `--profile legacy stop/rm` 步骤 |
| D5 | recursion 风险 = run 更长、成本更高、沙箱占用更久 | 还有一条联动：loop 检测的「每类工具频次硬上限」= `rec // 2`（`loop_detection_middleware.py:383-420`），2500→5000 会把它从 1250 翻倍到 2500 | 纳入改动 4 的风险与回滚（服务端钳制是总闸） |
| D6 | 「`test_gateway_services.py` 等硬编码 2500 的断言」 | 该文件多数用例 patch 了 `_resolve_max_recursion_limit`，是算术用例，**不需要改**；只需改 `:247-258` 两个默认值用例。`test_run_worker_recursion_error.py:88-99`、`test_stop_reason_stamping.py:324-326` 是自包含 fixture，**不需要改**。真正必红的是 `test_metrics.py:433-436`（全文子串匹配 `"replicas: 3"`），且 ppt 段若保留 `replicas: 4`，改成全文匹配会假绿 | 精确列出需改的测试；`replicas` 断言改为「production-worker 段内」 |
| D7 | 「同步 `config.example.yaml` 的 sandbox 段」 | 生效段是 `LocalSandboxProvider`，AIO 示例整段是注释；注释示例里 `mem_limit: 6g` **已经是 6g**，只有 `replicas: 3` 要改，且其说明（Maximum number of concurrent … LRU evicted）与软上限实现不符 | 改动 1 仓库侧 = 改注释示例的 `replicas` + 订正语义说明 |
| D8 | 清理网关的 `REMOTION_WORKER_HEALTH_URL` 默认依赖 | 部署 compose 的网关**从未**设置过该变量（只有 quickstart compose 有）；代码默认值就是 `http://remotion-worker:8040`（`worker_probe.py:33-46`） | 只涉及 quickstart compose 一行，纯清理 |
| D9 | 涉及文档清单 | `docs/production-server-ops-manual.md`、`docs/company-server-deployment-guide.md` **不在仓库内**（部署指南里是悬空引用，对应手册在仓库外） | 本计划只改仓库内文档；仓库外手册由运维自行同步 |
| D10 | 「服务端 `config.yaml` 有 `max_recursion_limit: 2500`」 | `config.yaml` 是 gitignore 的（`.gitignore:41`），不入库；PR 只能改 `config.example.yaml` | 服务器 `config.yaml` 的两处值变更（沙箱、recursion）只能走 runbook 手改 |
| D11 | （未提及） | `scripts/deploy.sh:235` 与 `scripts/docker.sh:168` 的 `up` 只点名 `frontend gateway nginx`，**从不启动任何 worker**；脚本里生成 PPT 密钥只是为了让 compose 能解析文件 | `:?` 摘除后，两个脚本的密钥块成为死代码，可整体删除 |

其余事实（worker 认领类型与交棒谓词、registry、`ensure_remotion_pool_available` 的 503、`ppt_extract.py` 本地优先、Dockerfile 行号、沙箱 791-796 行与 env 优先级、`hooks.ts:920`、常量与 schema 默认、`test_worker_probe_url.py`、grace 公式、受保护路径、`token_budget.enabled=false`）均与任务书一致。

---

## 一、决策门（执行前由用户在服务器取证并回填）

> 取证命令全部只读，见「四、Runbook R0」。每个门回填结论后，在对应 checkbox 打勾。

| 门 | 问题 | 判据 | 分支 |
|---|---|---|---|
| G0 | 服务器实际走哪条通路 | 容器名 `deerflow-deploy-production-worker-1..3`、`deerflow-deploy-ppt-converter-1..4` = A；`deer-flow-production-worker`（单个）= B | **已回填 A（2026-12-03）→ 按本计划执行。** compose 项目 `deerflow-deploy`，部署目录 `/root/deerflow-deploy`，11 个容器与 deploy compose 一一对应；机器 48 核 / 188G。两个附带事实：① **服务器 Compose 是 v2.6.0**，远旧于本机实证用的 v5.0.2（见附录 A 的适用范围说明）；② 部署目录在 `/root` 下，普通账号 `cd` 即 Permission denied——**所有 runbook 必须以 root 执行**。原备选留档：B → 改动 3 不做（1 副本 × 2 槽，且 `container_name` 挡住扩容） |
| G1 | 沙箱现状与覆盖来源 | 在跑沙箱容器 `HostConfig.Memory`：`6442450944` = 已是 6g；`3221225472` = 3g。`.env` 是否含 `SANDBOX_MEM_LIMIT` / `SANDBOX_SHM_SIZE` | **已回填（2026-12-03）：当前实际 3g**（3 个在跑沙箱均为 `3221225472`，shm 2g，无 CPU 上限）；服务器 `config.yaml` 的 `sandbox:` 段只有 `container_prefix` 与 `idle_timeout: 7200`，未设 `mem_limit` / `shm_size` / `replicas`，即全部走内置默认。结论：不存在 6g 覆盖，改 `config.yaml` 即可生效。遗留一点：部署目录的 `.env` 当次没查到（普通账号无权进入），R1 动手前以 root 做一次定向 `grep` 复核 |
| G2 | 线上 `unified_tasks` 是否有 remotion_course 任务 | `task_type IN ('remotion_course','remotion_still')` 按状态分组计数（表无软删列，查出来的就是仍存在的） | **已回填 a（2026-11-30 用户确认：没有存量；2026-12-03 服务器 SQL 复核：两种类型均无记录，排队中未认领的合成任务也为 0）→ 干净下线。** 执行 R2 当天用同一条 SQL 复核仍为 0（期间经 API 仍可能创建）。原备选留档：b) >0 且仍需重新渲染 → 不下线 remotion；c) >0 且接受只读 → 必须先给非 create 入口补池探测，否则存量作品永久卡死 |
| G3 | worker 槽位是否饱和 | 高峰期多次采样 3 副本 `/health` 的 `active_tasks`，持续等于 3（合计 = 9）且有排队 | **已回填：不饱和（2026-12-03）→ 改动 3 不在本批执行，已拆出到 `docs/plans/pending/2026-12-03-production-worker-scale-out-plan.md`。** 证据：三个副本自 2026-11-30T08:43Z 启动以来约 3 天只完成 5 个合成任务（`ai_image` 4、`ai_video` 1、`voice_production` 0），合计忙 748 秒，槽位利用率约 0.03%（按 9 个槽计）；两次快照均为 `0 / 3`；排队中未认领的合成任务为 0。网关全局在飞闸的代码默认是 20（`video_gen/config.py:182`，服务器 `config.yaml` 未设），在这两道限额里 worker 的 9 槽先到顶，而它远未被占满。何时再做：见拆出计划的触发条件（出现排队，或槽位利用率超过 20%） |
| G4 | 是否真的撞过 2500 | `runs` 表 `stop_reason='recursion_limit'` 的数量与占比（日志只覆盖当前容器生命周期，以 DB 为准） | **已回填 → 执行 PR 2。** 2026-12-03 服务器取证：撞线的 run 共 7 条（约占全部 run 的 1.3%，分布在 2026-11-12 至 12-03，约三天一次），被截断时各用了 173–198 次模型调用；对照成功 run：p99 = 125、最大 158——被截断的 run 比任何一条成功 run 都长。**性质已查明：是正常长任务，不是失控循环**——前 6 条在同一线程都有一条续作 run，且全部 success（第 7 条是取证当天才出现的，还没有续作）。把截断部分与续作部分相加，这些任务实际需要 209–323 次模型调用；按各 run 的步数/调用比换算，5000 对应约 346–396 次，**6 条全部放得下**，余量 10%–43%，最长的一条会用掉约 90%。也就是说提到 5000 之后，比历史最长任务再长一成的任务仍会撞线，那同样可能是正常长任务——判定规则见 R4 |
| G5 | PPT sidecar 历史使用量 | `docker logs deer-flow-gateway 2>&1 \| grep -c "trying sidecar"` | **已回填 0（2026-12-03）：sidecar 是纯死重，T1.8 不做。** 两条独立证据：网关本次启动以来（22 小时）回退日志 0 条；4 个 ppt-converter 容器连续运行 7 天，`POST /convert` 请求各 0 次（Flask 默认记录每个请求，0 是可信的）。原备选留档：>0 且存在本地 120s 超时后才靠 sidecar 成功的案例 → 先放宽本地超时再下线 |

- [x] G0 回填：A——deploy compose，部署目录 `/root/deerflow-deploy`，Compose v2.6.0（2026-12-03 服务器取证）
- [x] G1 回填：当前实际 3g，走内置默认；`config.yaml` 未设 `mem_limit` / `shm_size` / `replicas`（2026-12-03）
- [x] G2 回填：a——线上没有存量 remotion_course 任务（用户确认 2026-11-30；SQL 复核 2026-12-03）；R2 执行当天再复核
- [x] G3 回填：不饱和——约 3 天 5 个任务、忙 748 秒、槽位利用率约 0.03%（2026-12-03）→ 改动 3 拆出为 pending 计划
- [x] G4 回填：7 条 run 撞步数墙，前 6 条续作后均成功 = 正常长任务（2026-12-03 取证）→ 执行 PR 2
- [x] G5 回填：0——备用转换服务 7 天零请求（2026-12-03）→ T1.8 不做

---

## 二、总体方案与批次

| 批次 | 性质 | 内容 | 依赖 | 部署动作 |
|---|---|---|---|---|
| **PR 2** `feat(run-budget)`（**先做**） | 仓库业务代码（唯一） | recursion_limit 2500→5000 成对修改（改动 4） | 无（G4 已回填）；从最新 main 开分支 | Runbook R4 |
| **PR 1** `chore(deploy)`（第二个做） | 仓库配置与文档（零业务代码） | legacy 服务门控 + 网关 env 清理 + 脚本/示例/测试同步 + worker 容量注释订正 + 沙箱示例与说明（改动 1/2；改动 3 已拆出） | 无（G0/G2/G3/G5 均已回填）；在 PR 2 合入后开工并 rebase（两 PR 共享 `config.example.yaml`） | Runbook R2 |
| **Runbook R0–R2、R4** | 服务器运维操作 | 取证、沙箱、legacy 下线、recursion 生效（R3 随扩容拆出） | 用户另行下达 | 仓库外执行与记录 |

**执行顺序与分工（2026-12-03 用户拍板）**

- 顺序：**PR 2 → R4 → PR 1 → R2 → R1**。前一组解决撞步数墙，不等任何服务器前提；后一组在 PR 2 合入后开工。R0 已完成。
- **PR 开发（agent）：** 在独立 worktree 按「三、仓库改动」实现与测试，门禁全绿后 commit → push → 开 PR → 等 OCR 与 PR 侧 CI → 无 Critical/Important 且 CI 绿则 `gh pr merge --rebase`；有发现则修复后重推。**agent 不登录服务器、不执行任何 runbook。**
- **服务器部署与操作（用户）：** 按「四」的 runbook 以 root 执行，每一步把输出贴回给 agent 核对。agent 在对应 PR 合入后给出该 runbook 的「操作卡」（按当时 main 的实际内容整理成的逐条命令），并据回贴的输出勾选验证项。
- 两个 PR **串行**合入，不并行派发；执行侧按根 `AGENTS.md`「多 Agent 并行研发」的 worktree 卫生在独立 worktree 开工，主 clone 停在 main。

**changelog 约定（每个实际执行的 PR 一份，放 `docs/changelog/`，日期 = 执行日；批次字母沿用本计划的编号）**

- [x] PR 2 → `changelog-<执行日>-deployment-capacity-and-image-cleanup-batch-b.md`（2026-12-03）
- [x] PR 1 → `changelog-<执行日>-deployment-capacity-and-image-cleanup-batch-a.md`（2026-12-03）

每份都要有：状态头之后的 TL;DR（≤5 行）、改动清单的勾选、以及「验收记录」节（每行 = `命令 → 实际输出关键行`，只贴关键行）；新增后跑 `python3 scripts/check_docs_convention.py`。PR 的执行结果回填到本计划对应任务的勾选与状态头（改原行，不新增状态行）。
- 命中核心路径（`docker/`、`config*.yaml`、`AGENTS.md`、`**/middleware*`），**两个 PR 一律走分支 + PR + OCR，不得直推 main**。
- `docker/` 与 `scripts/check_main_push_paths.py` 的匹配语义是「任一祖先前缀命中即算」，因此 `deerflow/agents/middlewares/` 整棵子树（含 T2.5 只改 docstring 的 `sandbox_circuit_breaker_middleware.py`）都在核心路径内。

---

## 三、仓库改动

> **执行顺序：先做 PR 2，再做 PR 1。** 下文按计划编号排列（PR 1 在前），不是执行顺序。

### PR 1 — legacy 服务门控（改动 1 仓库侧 / 2；改动 3 已拆出，此处只订正注释）

**允许路径（allow）:** `docker/docker-compose-deploy.yaml`、`docker/docker-compose.yaml`、`docker/docker-compose-dev.yaml`、`scripts/deploy.sh`、`scripts/docker.sh`、`.env.example`、`config.example.yaml`、`backend/tests/test_metrics.py`、`docs/personal-server-deployment-guide.md`、`docs/architecture-overview.md`、`docs/remotion-course-pipeline.md`、`docs/task-pipeline.md`、`AGENTS.md`（Remotion 节）、本计划与对应 changelog。
**禁改路径（ban）:** `backend/app/gateway/video_gen/**`、`backend/app/gateway/routers/video_gen.py`、`docker/production-worker/**`（含 `Dockerfile.remotion`）、`docker/ppt-converter/**`、`video-templates/**`、`docker/sandbox/**`、`skills/**`、`backend/packages/vimax/**`、`frontend/**`、`config.yaml`（不入库）、`backend/tests/test_worker_probe_url.py`。
**共享基座触达:** 否。

**T1.1 三个 compose：legacy 服务门控 + 网关 env 清理**
- [x] `docker/docker-compose-deploy.yaml`
  - `ppt-converter`（`:41-53`）与 `remotion-worker`（`:230-264`）各加一行 `profiles: ["legacy"]`；两段的其余定义（镜像、`mem_limit`、`replicas`、`stop_grace_period`、`shm_size`、`init`）**原样保留**。`ppt-converter` 自身的 `PPT_CONVERTER_SECRET=${PPT_CONVERTER_SECRET:?…}` 改为 `${PPT_CONVERTER_SECRET:-}`（实证 D2；空值时转换服务自身 fail-closed 返回 401）。
  - 网关 env（`:142-143`）删除 `PPT_CONVERTER_URL=http://ppt-converter:8030` 与 `PPT_CONVERTER_SECRET=${PPT_CONVERTER_SECRET:?…}` 两行，原位留注释：sidecar 已转 legacy profile，代码默认 URL 仍为 `http://ppt-converter:8030`，回滚只需 `--profile legacy` + `.env` 里的密钥。（2026-12-04 订正：注释的「回滚只需」已改为条件性表述——网关经 `env_file` 只在容器创建时读密钥，密钥晚于网关创建的须先 recreate 网关。）
  - 文件头服务清单（`:24-30`）改为「默认四服务 + 两个 legacy profile 服务」。
- [x] `docker/docker-compose.yaml`（quickstart）
  - `ppt-converter`（`:142-159`）与 `remotion-worker`（`:197-230`）同样加 `profiles`；网关 env（`:123-125`）删除 `REMOTION_WORKER_HEALTH_URL`、`PPT_CONVERTER_URL`、`PPT_CONVERTER_SECRET:?` 三行（代码默认值与被删值完全相同，行为不变）；文件头 `:2-3`、`:13` 的服务计数与密钥说明同步。
- [x] `docker/docker-compose-dev.yaml`
  - `ppt-converter`（`:67-82`）与 `remotion-worker`（`:253-295`）加 `profiles`、`:?` 改 `:-`；网关 env（`:195-196`）删除两行；`:63-66` 注释订正，并写明本地联调 remotion 池的命令 `docker compose -f docker-compose-dev.yaml --profile legacy up -d remotion-worker`。
- 测试命令：`env -u PPT_CONVERTER_SECRET DEER_FLOW_HOST_BASE_DIR=/tmp/x/.deer-flow DEER_FLOW_HOST_SKILLS_PATH=/tmp/x/skills docker compose -f docker/docker-compose-deploy.yaml config --services`（期望 exit 0，恰好 `gateway`/`frontend`/`nginx`/`production-worker` 四行）；同法对 quickstart（`-p deer-flow`）与 dev（`-p deer-flow-dev`，另设 `DEER_FLOW_ROOT=/tmp/x`）各跑一次。
- 验证：实现级 = T1.3 的新测试；行为级 = 上面的 `config --services` 三文件 exit 0（当前基线：三文件在无密钥时全部 exit 1，已实测），加 `docker compose --profile legacy config --services` 输出含两个 legacy 服务。
- 回滚：`git revert`；服务器侧见 R2。
- 风险：**中**。摘不干净 `:?` = 全部 compose 命令失败（有测试守卫）；执行当天若出现存量 remotion 任务而没有停手 = 作品卡死（见 D1，R2 设了停手点）。

**T1.2 脚本与 env 示例**
- [x] `scripts/deploy.sh:123-143`：整体删除 `PPT_CONVERTER_SECRET` 生成/读取块，留两行注释说明历史（SEC-H5）与现状（legacy profile；重新启用时在 `.env` 手工提供密钥）。
- [x] `scripts/docker.sh:188-205`：同上。
- [x] `.env.example:9-16`：删除 `PPT_CONVERTER_SECRET` 三行；`REMOTION_WORKER_HEALTH_URL` 注释改为「仅 `--profile legacy` 启用 remotion 池时相关」；补一段注释说明 `SANDBOX_MEM_LIMIT` / `SANDBOX_SHM_SIZE` 会压过 `config.yaml`（D10，可选但建议）。
- 测试命令：`cd backend && PYTHONPATH=. uv run pytest tests/test_gateway_runtime_cleanup.py tests/test_local_deploy_package_index.py -q`（这两个文件对脚本内容有断言）。
- 验证：实现级 = 上述测试绿；行为级 = 本机 `./scripts/docker.sh start` 在没有 `PPT_CONVERTER_SECRET` 的环境下能走到 `up`（不再打印密钥生成行）。
- 回滚：`git revert`。
- 风险：低。遗留的 `docker/.ppt-converter-secret`、`$DEER_FLOW_HOME/.ppt-converter-secret` 文件不再被读取，已在 `.gitignore:107`，无需清理。

**T1.3 测试同步（`backend/tests/test_metrics.py`）**
- [x] `test_docker_compose_has_replicas`（`:433-436`）**本批不改**：worker 仍是 `replicas: 3`，现有断言继续成立。改成段内断言随扩容一起放进拆出计划（届时 ppt-converter 段保留的 `replicas: 4` 会让全文子串匹配假绿）。
- [x] `test_docker_compose_ppt_converter_replicas`（`:438-446`）替换为两个参数化用例，覆盖三个 compose 文件：① `test_legacy_services_are_profile_gated`——`ppt-converter` 与 `remotion-worker` 段内含 `profiles:` 与 `legacy`；② `test_no_required_converter_secret`——全文不含 `PPT_CONVERTER_SECRET:?`（D2 的回归守卫）。原用例的 `content.index("ppt-converter:")` 实际先命中的是文件头注释 `:28`，本身已脆弱。
- [x] `test_docker_compose_grace_covers_drain_budget`（`:483-495`）**不改**（3 槽 × 120 + 60 = 420s 仍成立），列入回归。
- 测试命令：`cd backend && PYTHONPATH=. uv run pytest tests/test_metrics.py tests/test_worker_probe_url.py -q`
- 验证：实现级 = 上述测试绿；变异验证——临时把任一 compose 的 `profiles` 行删掉、或把 `:-` 改回 `:?`，对应用例必须红。
- 回滚：随 PR revert。
- 风险：低。

**T1.4 worker 容量注释订正（扩容本身未触发，已拆出）**

G3 已回填「不饱和」，`deploy.replicas`、`MAX_CONCURRENT_TASKS`、`mem_limit`、`stop_grace_period` 本批一律不动；扩到 4 副本 × 3 槽的做法与服务器步骤整体搬到 `docs/plans/pending/2026-12-03-production-worker-scale-out-plan.md`，触发条件写在那边。
- [x] 仅订正 `docker/docker-compose-deploy.yaml` 的容量注释块（`:175-184`）：按取证的实际机器（48 核 / 188G）与下线后的拓扑重写——compose 上限账 = worker 3×8g + 网关 20g = 44g（下线前 66g）；沙箱每个 6g 硬顶且不是预留，`shm` 用量计入同一 cgroup；注明「扩容触发条件见拆出计划」。
- 测试命令：同 T1.3（现有 `replicas: 3` 断言保持绿）。
- 验证：实现级 = `test_metrics.py` 不变且绿；行为级 = 不适用（纯注释）。
- 回滚：随 PR revert。
- 风险：低。

**T1.5 沙箱示例与说明（`config.example.yaml`，改动 1 仓库侧）**
- [x] AIO 注释示例（`:959-976`）：`mem_limit: 6g` 保持；`replicas: 3` → `6`；把「Maximum number of concurrent sandbox containers … least-recently-used sandbox is evicted」改写为软上限语义——总数（活跃 + 暖）达到该值时只驱逐最老的**暖**容器，活跃容器不会被强制停止，超过时仅打印告警并照常创建；补一句「改后须重启网关，旧容器保留旧上限，需重建」。
- 测试命令：`make check`（含 `config.example.yaml` 的形态检查）。
- 验证：实现级 = `make check` 过；行为级 = 服务器 `docker inspect` 新建沙箱 `Memory=6442450944`（R1）。
- 回滚：`git revert`。
- 风险：低（注释示例，未启用）。

**T1.6 文档**
- [x] `docs/personal-server-deployment-guide.md`：`:4`、`:15`、`:81-94`（服务拓扑表：两个 legacy 服务单列，默认副本标「0（legacy profile）」；worker 保持 3，扩容计划执行后才改 4）、`:105-125`（构建/导出清单：两个 legacy 镜像标「可选，回滚依赖，勿删」）、`:153-161`（`.env` 必填项移除 `PPT_CONVERTER_SECRET`，改列「legacy 可选」）、`:221`（`docker compose ps` 期望输出）、`:275-276`（排障条目）；新增小节「沙箱内存与暖池调整」（步骤 = 改 `config.yaml` → 重启网关 → 旧沙箱容器重建 → env 覆盖优先级 → 探针命令）；写明「legacy 容器不会被 `up -d` 自动停掉，需显式 stop/rm」（D4）。
- [x] `docs/architecture-overview.md:41`：补一句 remotion 池默认不随部署启动（`profiles: [legacy]`）。
- [x] `docs/remotion-course-pipeline.md`（`:8-15` 及 `:107` 附近）：补「部署形态」小节——默认不启动、启用命令，以及「重新启用前必须先给非 create 入口补池探测」（D1）。
- [x] `docs/task-pipeline.md:74`：日志表行注明「legacy profile，默认不启动」。
- [x] `AGENTS.md`「Remotion 课程视频管线」节：加一条「默认部署不启动 remotion-worker（`profiles: [legacy]`），启用与下线口径见本计划」。
- 测试命令：`python3 scripts/check_docs_convention.py`。
- 验证：实现级 = 门禁过；行为级 = 不适用（纯文档）。
- 回滚：随 PR revert。
- 风险：低。`AGENTS.md` 是核心路径，注释性改动也走 PR。

**T1.7 PR 流程**
- [x] 前置：PR 2 已合入 main（两 PR 共享 `config.example.yaml`）。从最新 main 开分支 `deploy-legacy-services-gating`；提交粒度：`chore(deploy): …`（compose）、`chore(scripts): …`（脚本与 env 示例）、`test(metrics): …`、`docs(deploy): …`。
- [x] 月度归档：2026-12-03 复核，11 月的 dated 文档已归档，`check_docs_convention.py` 全过，PR 1 无需再处理。
- [x] 推送前门禁：`make check`、`cd backend && uv run pytest tests/ -q` 全绿。（2026-12-03：`make check exit=0`；`11081 passed, 108 skipped`）
- [x] `gh pr create`（`GH_REPO=littlebear2020/SuperTrainerAgent`），标题 `chore(deploy): ppt-converter/remotion-worker 改 legacy profile 默认不启动`，正文带本计划链接、G3/G5 的回填结论、changelog 链接，并写明「合并不等于下线：legacy 容器需按 R2 显式停止」。（2026-12-03：PR #80）
- [x] 等 OCR 与 PR 侧 CI（完成通知驱动）；无 Critical/Important 且 CI 绿 → `gh pr merge --rebase`；有发现 → 修复后重推。（2026-12-03：四轮 OCR、medium 均已处置或按计划既定决策婉拒，处置见 changelog batch-a；CI 绿后 rebase 合入 `9f5b2d38`）

**T1.8 —— 未触发（原「可选，仅 G5>0：sidecar 不可达时的中文报错」，`backend/app/gateway/voice_twin/ppt_extract.py`）**

G5 已回填 0（备用转换服务 7 天零请求），本批**不做**。留档做法：`convert_pptx_to_images_via_sidecar`（`:438-479`）把 `requests.post` 包进 `try/except requests.RequestException`，改抛带用户向文案的 `RuntimeError`，并补一个 mock `ConnectionError` 的用例。评估结论不变：sidecar 缺席时现状是 `ConnectionError` 原样上抛、任务以通用错误失败；Docker 内置 DNS 对不存在的服务名快速返回 NXDOMAIN，不会悬挂。

### PR 2 — recursion_limit 2500 → 5000（改动 4；G4 已回填，执行）

**允许路径（allow）:** `frontend/src/core/threads/hooks.ts`、`backend/app/gateway/services.py`、`backend/packages/harness/deerflow/config/app_config.py`、`config.example.yaml`、`backend/tests/test_gateway_services.py`（及同目录新增测试文件）、`backend/docs/BACKEND_MODULE_NOTES.md`、`backend/packages/harness/deerflow/agents/middlewares/sandbox_circuit_breaker_middleware.py`（仅 docstring）、`docs/plans/2026-11-18-model-mode-ladder-plan.md`（仅勘误行）、`frontend/tests/**`（如需）、本计划与对应 changelog。
**禁改路径（ban）:** `loop_detection_middleware.py`（见 Q6，公式不动）、`backend/app/channels/**`（IM 通道默认 100 不变）、`deerflow/client.py`（CLI 默认 100 不变）、`docker/**`、`config.yaml`。
**共享基座触达:** 否。

**T2.1 前端**
- [x] `frontend/src/core/threads/hooks.ts:920`：`recursion_limit: 2500` → `5000`。
- [x] 前端行为级断言：`frontend/tests/unit/core/threads/stream-submission-lifecycle.dom.test.tsx:396` 已经在检查真实 SDK `useStream` 发出的 `stream()` 调用参数（`h.stream.mock.calls[0]?.[2]?.context`），在旁边加一条 `expect(h.stream.mock.calls[0]?.[2]?.config).toMatchObject({ recursion_limit: 5000 })`。它随 `pnpm test` 运行，落在默认门禁内；不另写 Playwright 用例（`pnpm test` 只跑 Vitest，Playwright 要单独 `pnpm test:e2e`，写进去也不会被门禁执行）。
- 测试命令：`cd frontend && pnpm check && pnpm test`。

**T2.2 网关钳制与 schema 默认**
- [x] `backend/app/gateway/services.py:170`：`_DEFAULT_MAX_RECURSION_LIMIT = 5000`。
- [x] `backend/packages/harness/deerflow/config/app_config.py:185`：`default=5000`。`_DEFAULT_RECURSION_LIMIT = 100`（客户端不下发时的默认）不变。

**T2.3 配置示例**
- [x] `config.example.yaml:26` 改 `5000`，`:20-25` 注释追加一行「2026-11-30：2500 → 5000（依据 G4 取证）」并更新「前端发 2500」的表述。**不递增 `config_version`**：没有字段增减或语义变化，只有取值；服务器 `config.yaml` 不入库，由 R4 手改。

**T2.4 测试（`backend/tests/test_gateway_services.py`）**
- [x] `:247-252`、`:255-258` 两个默认值用例改名改值（5000）。
- [x] `:203`、`:215` docstring 里的具体数字改为「上限」措辞；其余 patch 了 `return_value=2500` 的算术用例不动（D6）。
- [x] 新增成对守卫 `test_web_recursion_limit_is_paired_across_layers`：读 `hooks.ts` 源码里的 `recursion_limit: N`，断言等于 `AppConfig.model_fields["max_recursion_limit"].default`、等于 `config.example.yaml` 的值、等于 `_DEFAULT_MAX_RECURSION_LIMIT`（只改一侧即红）。
- [x] 新增 `test_build_run_config_accepts_web_default`：patch `app.gateway.services._resolve_max_recursion_limit`，让它返回 `AppConfig.model_fields["max_recursion_limit"].default`（不写字面量；也不要走真实的 `get_app_config()`——测试环境里它可能读到开发者本机的 `config.yaml`，换台机器就变），断言 5000 原样通过、5001 被钳到 5000。
- 测试命令：`cd backend && PYTHONPATH=. uv run pytest tests/test_gateway_services.py tests/test_run_worker_recursion_error.py tests/test_stop_reason_stamping.py tests/test_loop_detection_middleware.py -q`
- 验证：实现级 = 上述绿 + 成对守卫；行为级 = ① 前端：T2.1 的 Vitest 断言（随 `pnpm test` 运行）；② 部署侧（R4）：`get_app_config().max_recursion_limit` 输出 5000，浏览器 Network 里请求体为 5000，日志里 `clamped recursion_limit` 不再出现 `-> 2500`。
- 回滚：三级，从软到硬——① 服务器 `config.yaml` 改回 2500 + 重建网关（`docker compose up -d --force-recreate --no-deps gateway` + `restart nginx`，命令与理由见 R1；单文件挂载下不用 `restart`）（前端即使仍发 5000 也会被钳回，**服务端钳制是总闸，立即止血**）；② 回退 frontend 镜像；③ revert PR 2。
- 风险：**中高**。(1) loop 检测频次硬上限 1250→2500（D5），而 `token_budget.enabled=false` 没有硬成本闸——失控循环的最坏成本翻倍——基数很小，服务器上撞线的 run 约 1.3%（7 条，2026-12-03 快照），放大的是这约 1%；Layer 1（相同调用哈希、窗口 20）与频次告警（60 次）不受影响。(2) 单 run 更长：沙箱占用更久、网关内存中的 run 状态更久。(3) 成对漏改：只改服务端 = 前端仍发 2500 无效；只改前端 = 被钳回 2500；服务器 `config.yaml` 仍是 2500 则前两处都白改——由成对守卫 + R4 的三处核对兜住。

**T2.5 文档与注释**
- [x] `backend/docs/BACKEND_MODULE_NOTES.md:124`；`sandbox_circuit_breaker_middleware.py:4` docstring 里的 `recursion_limit=2500`；`docs/plans/2026-11-18-model-mode-ladder-plan.md:21` 在既有勘误后追加「2026-11-30：上限 2500 → 5000，三档仍同受该上限」（追加而非改写）。`docs/plans/2026-11-26-usage-ultra-todos-glm-remediation-plan.md` 与对应 changelog 是历史记录，不改。

**T2.6 PR 流程**
- [x] **先做**：从最新 main 开分支 `run-budget-recursion-limit-5000`；门禁 `make check`、后端全量、`cd frontend && pnpm check && pnpm test`；PR 标题 `feat(run-budget): Web 端 recursion_limit 2500→5000 成对提升（前端/网关钳制/schema 默认/配置示例/测试）`；正文写明 G4 结论、loop 联动风险、回滚总闸是服务器 `config.yaml`。

### PR 3 —— 未触发（原「条件 PR：remotion 池不可用时提交前快速失败」）

G2 已回填 a（线上无存量 remotion_course 任务），本批**不做**这个 PR，`remotion_course` 业务代码保持不动。池下线后 `/create` 即返回 503，也不会产生新的 remotion 任务。它对应的缺陷仍然真实存在，范围与「重新启用前必须先修」的口径记在评审决策记录 Q10，登记项见第七节。

---

## 四、服务器运维 Runbook（由用户以 root 执行；agent 不登录服务器）

> 约定：① 部署目录 `/root/deerflow-deploy`（G0 已回填），**所有命令以 root 执行**——普通账号连 `cd` 都是 Permission denied（2026-12-03 实测）；② 服务器 compose **以仓库为准**（同步 `docker/docker-compose-deploy.yaml` 覆盖部署目录的 `docker-compose.yaml`，不在服务器手改）；③ 真实主机、账号、密钥不进仓库，执行记录放仓库外；④ **不读取、不打印 `.env`**——只用定向 `grep` 取指定的非机密键；⑤ 任何 `docker compose` 命令若报 `required variable … is missing`，先核对 compose 是否已是 PR 1 之后的版本。

### R0 取证（只读）
- [x] `docker compose version && docker compose ls && docker ps --format '{{.Names}}' | grep -E 'worker|converter|gateway'` → G0（2026-12-03 已取证：Compose v2.6.0；项目 `deerflow-deploy` running(11)；compose 文件 `/root/deerflow-deploy/docker-compose.yaml`）
- [x] `nproc; free -g | head -2`（容量账本的真实基数）（2026-12-03 已取证：48 核 / 188G）
- [x] G1：`grep -n 'container_prefix' config.yaml`（缺省 `deer-flow-sandbox`）→ `docker ps --filter "name=<prefix>-" --format '{{.Names}}'` → `docker inspect --format '{{.Name}} {{.HostConfig.Memory}} {{.HostConfig.ShmSize}}' <沙箱容器>`；`grep -nE '^(SANDBOX_MEM_LIMIT|SANDBOX_SHM_SIZE)=' .env`（2026-12-03 已取证：在跑沙箱 3 个，内存 3221225472、shm 2147483648；`config.yaml` 的 `sandbox:` 段未设 `mem_limit` / `shm_size` / `replicas`。**末尾那句 `.env` 定向 grep 当次没查到**——普通账号进不了部署目录，留到 R1 以 root 补）
- [x] G2：`sqlite3 -readonly .deer-flow/data/deerflow.db "SELECT task_type, status, COUNT(*) FROM unified_tasks WHERE task_type IN ('remotion_course','remotion_still') GROUP BY 1,2;"`（宿主无 `sqlite3` 或库为 WAL 只读打不开时，用 `docker exec` 进网关容器以 `file:…?mode=ro` URI 只读打开；库文件在容器内的路径以 `docker inspect` 的挂载为准；若配置的是 Postgres 则用等价 SQL）（2026-12-03 已取证：从 worker 容器内只读打开 `/app/data/deerflow.db` 查询，两种类型均无记录）
- [x] G3：高峰期多次 `docker exec deerflow-deploy-production-worker-N python -c "import urllib.request,json;print(json.load(urllib.request.urlopen('http://localhost:8040/health'))['active_tasks'])"`（N=1..3）；另记 `grep -n 'max_concurrent_tasks' config.yaml`（网关全局在飞闸的实际值，未配置则为代码默认）（2026-12-03 已取证：两次快照均 0/3；累计指标与结论见决策门 G3；`max_concurrent_tasks` 未配置，走代码默认 20）
- [x] G4：`sqlite3 -readonly .deer-flow/data/deerflow.db "SELECT stop_reason, COUNT(*) FROM runs GROUP BY 1;"` 与 `"SELECT substr(created_at,1,10), status, llm_call_count, total_tokens FROM runs WHERE stop_reason='recursion_limit' ORDER BY created_at DESC LIMIT 20;"`；`docker logs deer-flow-gateway 2>&1 | grep -c "hit GraphRecursionError"`；`grep -n '^token_budget:' -A1 config.yaml`（2026-12-03 已取证：`recursion_limit` 7 条；网关本次启动以来日志 1 条；`token_budget.enabled: false`）
- [x] G5：`docker logs deer-flow-gateway 2>&1 | grep -c "trying sidecar"`（2026-12-03 已取证：网关 0 条；4 个 ppt-converter 容器连续 7 天各 0 次 `POST /convert`）
- [ ] 静默窗口检查（R1–R4 每次动网关之前都要重跑）：`sqlite3 -readonly .deer-flow/data/deerflow.db "SELECT status, COUNT(*) FROM runs WHERE status IN ('pending','running') GROUP BY 1;"` → 无输出行（即为 0）。`runs` 与 `unified_tasks` 同在 `deerflow.db`（`config/database_config.py:8,49`）。
- 回滚：无（只读）。风险：`docker logs` 只覆盖当前容器生命周期；WAL 库只读打开在极端情况下可能失败，改用容器内只读 URI。

### R1 沙箱内存 6g / 暖池 6（改动 1）
- [ ] 前置：G1 已回填；PR 1 已合入（保证示例与线上口径一致，技术上不强依赖）；低峰窗口且无在跑 run。
- [ ] `cp config.yaml config.yaml.bak-$(date +%Y%m%d-%H%M)`
- [ ] 以 root 定向复核部署目录的 `.env`：`grep -nE '^(SANDBOX_MEM_LIMIT|SANDBOX_SHM_SIZE)=' /root/deerflow-deploy/.env || echo 无覆盖`——有则删除或对齐，保证 `config.yaml` 是唯一事实源（G1 取证时普通账号无权进入该目录，这一步没查到；在跑容器实际是 3g，说明至少没有 6g 覆盖）。
- [ ] 编辑 `config.yaml` 生效的 `sandbox:` 段（AioSandboxProvider 那段，不是注释示例）：设 `mem_limit: 6g`、`replicas: 6`；`shm_size` 保持默认 2g。`replicas` 不改变端口分配方式（从 8080 起找空闲端口，`local_backend.py:540`），只是并存容器更多，先确认 `ss -ltnp | grep -E ':808[0-9]|:809[0-9]'` 没有被其它服务占用。
- [ ] `docker compose up -d --force-recreate --no-deps gateway`（**不用 `restart gateway`**：沙箱 `mem_limit` / `replicas` 是网关启动时加载一次的 restart-required 配置，要让网关重新起进程；`config.yaml` 又是单文件只读挂载，编辑器保存会换 inode——统一用 recreate 保证重新挂载，与部署指南「沙箱内存与暖池调整」同口径。`restart` 在本机 Docker 29.2.0 实测也会重新解析挂载源，但服务器 Docker 版本未实测，不依赖它；重建同样会让在飞对话 run 变 error，见风险）；就绪探测（子 shell，失败时 `$?`=1、不关当前 shell）：`( for i in $(seq 1 60); do [ "$(docker inspect --format '{{.State.Health.Status}}' deer-flow-gateway)" = healthy ] && { echo READY; exit 0; }; sleep 2; done; echo "NOT READY" >&2; exit 1 )`
- [ ] `docker compose restart nginx`——nginx 的 upstream 在启动时解析网关 IP（`docker/nginx/nginx.conf:27`），网关容器重启或重建后 IP 可能变化，不重启 nginx 会 502。之后浏览器打开首页确认可访问，`docker logs --tail 20 deer-flow-nginx 2>&1 | grep -c "connect() failed"` 为 0。
- [ ] 重建旧沙箱容器（旧容器保留旧 `--memory`，且会被网关重新发现并复用；取证时服务器上有 3 个在跑沙箱，前缀为 `sta-aio-local-acceptance`，下文 `<prefix>` 即它）：重启后执行 `docker ps -aq --filter "name=<prefix>-" | xargs -r docker inspect --format '{{.Id}} {{.HostConfig.Memory}}' | awk '$2==3221225472{print $1}' | xargs -r docker rm -f`——只删内存上限还是旧值 3 GiB 的容器，重启后新建的 6 GiB 沙箱不会被误删，所以不必抢在「任何新 run 之前」。线程数据在宿主 bind mount 上不会丢；容器内未落盘的进程态会丢，所以必须在无活跃 run 的窗口做。**做法已定（2026-12-03）：强制重建。** 另一种做法是等暖容器在 `idle_timeout`（默认 7200s）后自然回收，但 2 小时内回到同一线程的用户会继续用旧上限，不采用。
- [ ] 验证（行为级）：发起一次对话后 `docker ps --filter "name=<prefix>-" -q | head -1 | xargs -r docker inspect --format '{{.Name}} {{.HostConfig.Memory}}'` → `6442450944`；网关日志出现 `Created sandbox …`，`docker inspect` 其启动命令含 `--memory 6g --memory-swap 6g`。
- 回滚：恢复 `config.yaml.bak-*` → `docker compose up -d --force-recreate --no-deps gateway`（口径同上，就绪探测与 `restart nginx` 同上；不必区分恢复文件时有没有换 inode）→（可选）重建沙箱容器。
- 风险：网关重启会中断在飞的对话 run——重启后它们被标为 `error`，**不会自动续跑**（`runtime/runs/manager.py:519-554`；检查点保留，用户回复后可续）；任务类 run 由 `recover_stale_tasks` 接管重试。所以必须在 R0 静默窗口检查为 0 的时点做。`replicas` 是软上限，10 人同时活跃时可达 10 个以上容器，按 6g 硬顶计最坏 60g+，192G 机器可承受，但 6g 是硬顶不是预留。

### R2 legacy 服务下线（改动 2）
- [ ] 前置：PR 1 已合入并同步到服务器；G5 已回填；复核 G2 仍成立——执行当天重跑 R0 的 G2 查询，计数仍为 0。
- [ ] `cp docker-compose.yaml docker-compose.yaml.bak-$(date +%Y%m%d-%H%M)`；用 main 上的 `docker/docker-compose-deploy.yaml` 覆盖 `docker-compose.yaml`。
- [ ] 预检（不启动任何东西）：先 `: > /tmp/zc-empty.env`，再 `DEER_FLOW_HOST_BASE_DIR="$PWD/.deer-flow" DEER_FLOW_HOST_SKILLS_PATH="$PWD/skills" docker compose --env-file /tmp/zc-empty.env config --services` → 四行、exit 0；`DEER_FLOW_HOST_BASE_DIR="$PWD/.deer-flow" DEER_FLOW_HOST_SKILLS_PATH="$PWD/skills" docker compose --profile legacy --env-file /tmp/zc-empty.env config --services` → 六行、exit 0；用完 `rm -f /tmp/zc-empty.env`。**两条都必须带这两个变量**（网关 env 对它们是 `:?`）：空 `--env-file` 下 shell 里也没有，第二条会报 `required variable DEER_FLOW_HOST_BASE_DIR is missing a value`、exit 1（2026-12-04 本机复现；此前第二条漏带）。必须用 `--env-file` 指向空文件：compose 总会从部署目录的 `.env` 取值，只在命令前 `env -u` 摘不掉它，残留的 `:?` 会被 `.env` 里的密钥掩盖、预检假绿。服务器是 v2.6.0（G0 已确认），预检若对 `profiles` 报 `Additional property … is not allowed`，按附录 A 的适用范围说明处理，不要绕过预检。
- [ ] 静默窗口（R0 检查为 0）执行 `docker compose up -d`。**注意：网关的 env 变了，`up -d` 会重建网关容器**，在飞的对话 run 会被标为 error（见 R1 风险）；worker 的定义没变，不会被重建。此步**不会**停掉已在跑的 legacy 容器。网关重建后 `docker compose restart nginx`（理由见 R1），再确认首页可访问。
- [ ] 显式下线 ppt-converter：`docker compose --profile legacy stop ppt-converter && docker compose --profile legacy rm -f ppt-converter`
- [ ] remotion（G2=a，无存量）：`docker compose --profile legacy stop remotion-worker && docker compose --profile legacy rm -f remotion-worker`。**停手点：执行本步之前立刻**重跑 R0 的 G2 查询（不要用当天早些时候的结果——从复核到停池之间仍可能经 API 新建任务）；计数不为 0 就不要执行本步，先回到决策门 G2 重新判定（保留该池，或先给非 create 入口补池探测）。
- [ ] 清网关的池探测缓存，再验 503（**停池不等于立刻 503**）：网关对 remotion 池的探测结果缓存 60 秒，成功与失败都缓存（`worker_probe.py:55-72`；create 入口 `routers/video_gen.py:903-912` 据此放行）。停池前 60 秒内若有过一次成功探测，create 仍会被放行、留下一条无人认领的任务。「静默窗口执行 `up -d`」那一步重建网关时已清过一次，但从那一步到停池之间隔了几分钟，期间仍可能有成功探测，所以这里显式再清一次：先重跑 R0 静默窗口检查，`docker compose restart gateway`（只重启进程清内存缓存、不涉及配置文件，这里用 `restart` 即可）→ 就绪探测（子 shell，同 R1）→ `docker compose restart nginx`。然后 ① `POST /api/video/create` 传 `video_type=remotion_course` → 503 与中文提示（请求体 `{"video_type":"remotion_course"}` 即可，503 发生在 `svc.submit` 之前，不会建任务；该 POST 要登录态 + CSRF 头，最省事是在已登录的浏览器 DevTools Console 里发同源 fetch，`X-CSRF-Token` 取 `csrf_token` cookie 的值）；② 重跑 R0 的 G2 查询，`remotion_course` / `remotion_still` 仍为 0。**若 create 被受理（返回任务对象而不是 503）：停在这里**，记下 task id，不要继续后面的验证——先查网关是否真的重启过（`docker inspect --format '{{.State.StartedAt}}' deer-flow-gateway`）与池是否真的停了（`docker ps --filter name=remotion-worker` 为空），不得宣称验证通过。
- [ ] 确认回滚开关可用（只数行数，不打印值）：`grep -cE '^PPT_CONVERTER_SECRET=.+' /root/deerflow-deploy/.env` → 1。`.env` 里的 `PPT_CONVERTER_SECRET` **保留不删**：回滚后靠它的是网关与 ppt-converter（转换服务经 compose 插值取，网关经 `env_file` 在**容器创建时**取）；remotion-worker 不使用它。没有它，回滚后的转换会 401。
- [ ] 验证（行为级）：`docker compose ps` = nginx/frontend/gateway + 3×production-worker，无 legacy 容器；PPT 转视频全流程（上传小 PPTX → 配音 → 生产工作室 → PPT 转视频 → 出片）成功，且 `grep -c "trying sidecar"` 增量为 0；remotion 的 503 与 G2 复核见上一步（清缓存之后做，不在这里重复）。
- 回滚：ppt — `docker compose --profile legacy up -d ppt-converter`（4 副本回来，网关代码默认 URL 不需改。**前提**：网关容器创建时 `.env` 里已是同一个密钥——本 runbook 的 `up -d` 刚重建过网关、之后 `.env` 未再改动即成立；否则先 `docker compose up -d --force-recreate --no-deps gateway` + `restart nginx`，再 `docker compose --profile legacy up -d --force-recreate ppt-converter`，判别方法见部署指南「legacy 服务启用 / 下线」）；remotion — `docker compose --profile legacy up -d remotion-worker`，最长 60s 后恢复受理，`restart gateway` 可立即清探测缓存；整体 — 恢复 `docker-compose.yaml.bak-*` 后 `up -d`。镜像 `deerflow-ppt-converter`、`deerflow-remotion-worker` **留在服务器上不要 `docker rmi`**。**remotion 的「重新启用」分两种口径：**紧急恢复（线上马上需要这个能力）允许直接执行上面这条命令把池拉回来，不必等任何代码；但 Q10 的缺陷仍在——池再次不可用时，已有的 remotion 任务走「重新合成 / 草稿渲染」会永久卡在合成中。所以紧急拉回之后只有两条路：保持池在线并尽快补上 Q10 的池探测，或者等存量任务处理完后再次下线。长期重新启用必须先修 Q10。
- 风险：**中**。G2=a 下不存在「存量作品卡死」。剩余三点：本地 LibreOffice 转换超过 120s 的 PPT 将直接失败（原先可由 sidecar 兜底，见 G5）；执行当天复核若发现新增了 remotion 任务，必须停在停手点；紧急回滚把 remotion 池拉回后，要么尽快补 Q10 的池探测，要么处理完存量后再下线（见回滚）。

### R3 production-worker 扩容 —— 本批不执行

G3 判定不饱和，扩容及其服务器步骤整体随 `docs/plans/pending/2026-12-03-production-worker-scale-out-plan.md` 走；本批不碰 worker 的定义。

### R4 recursion_limit 生效（改动 4；G4 已回填，执行）
- [ ] 前置：PR 2 已合入。
- [ ] 构建并导入新的 frontend 镜像（`hooks.ts` 编译进前端包）；网关镜像建议随下次常规发布重建（代码默认值只是兜底，真正生效的是 `config.yaml` 的值）。
- [ ] `cp config.yaml config.yaml.bak-…`；`max_recursion_limit: 2500` → `5000`。
- [ ] 静默窗口（R0 检查为 0）`docker compose up -d`（重建 frontend；若镜像 tag 没变导致没触发重建，用 `docker compose up -d --force-recreate frontend`），然后 `docker compose up -d --force-recreate --no-deps gateway`（**不用 `restart gateway`**，理由同 R1：`max_recursion_limit` 要网关重新起进程，`config.yaml` 又是单文件只读挂载，统一 recreate 保证读到新文件；重建同样会让在飞对话 run 变 error），就绪探测（子 shell，同 R1），最后 `docker compose restart nginx`（frontend 与网关都被动过，理由见 R1）。
- [ ] 验证（行为级）：`docker exec -w /app/backend -e PYTHONPATH=. deer-flow-gateway uv run --no-sync python -c "from deerflow.config import get_app_config; print(get_app_config().max_recursion_limit)"` → `5000`；浏览器 Network 中 `runs/stream` 请求体 `config.recursion_limit` 为 5000；`docker logs deer-flow-gateway 2>&1 | grep "clamped recursion_limit" | tail -3` 不再出现 `-> 2500`。
- [ ] 观察一个计费周期：按周统计 `runs` 表 `stop_reason='recursion_limit'` 的占比、单 run `total_tokens` 的最大值、成本环比。
- [ ] 判定规则（取证后的口径）：历史上撞线的 run 都是正常长任务，而 5000 对历史最长的一条只有约 10% 余量，所以 5000 之下仍撞线**不能**直接当成失控循环。先查这条 run 之后同一线程的续作：续作 success = 更长的正常任务（保留 5000，要不要再提另议）；续作再次撞线，或同一线程反复撞线且 token 持续堆积 = 疑似循环，治循环，**不靠继续加上限解决**。把总闸改回 2500 的判据（可判定）：按周统计，撞线 run 占比高于历史基线 1.3%，或出现单 run `total_tokens` 超过 5000 万（历史最长任务连截断带续作约 2700 万，5000 万意味着比正常长任务多出近一倍）。
- 回滚：见 T2.4 的三级回滚（总闸 = 服务器 `config.yaml` 改回 2500 + 重建网关，命令与理由见 R1）。
- 风险：中高（见 T2.4）。

**执行顺序（已定）:** PR 2 → R4 → PR 1 → R2 → R1。R0 已于 2026-12-03 完成；R2 执行当天复核 G2；每次动网关前重跑 R0 的静默窗口检查。

---

## 五、验证清单汇总

**实现级（进 pytest，拦回归）**
- [x] `test_metrics.py`：legacy 服务 `profiles` 断言（三文件 × 两服务）；全文无 `PPT_CONVERTER_SECRET:?`（三文件）；现有 `replicas: 3` 与 grace 公式断言保持绿。
- [x] `test_worker_probe_url.py`：不改且保持绿（网关 `WORKER_HEALTH_URL` 行未动）。（2026-12-03：随 T1.3 定向运行 63 passed）
- [x] `test_gateway_services.py`：两个默认值用例改 5000；成对守卫（前端字面量 = schema 默认 = 示例配置 = 网关兜底常量）；上限为 schema 默认值时 5000 通过、5001 被钳。

**行为级（用户/运维可感知）**
- [x] `docker compose -f docker/docker-compose-deploy.yaml config --services` 在无 `PPT_CONVERTER_SECRET` 环境下 exit 0 且只有四个服务。（2026-12-03 本机 Compose v5.0.2 实测：三文件 exit 0；quickstart 4 行、dev 5 行——provisioner 在 dev 里本就无门控）
- [ ] 服务器 `docker compose ps`：3 个 production-worker（定义未变）；无 legacy 容器。
- [ ] `docker inspect` 新建沙箱 `Memory=6442450944`。
- [ ] PPT 转视频全流程出片，且无 sidecar 回退日志。
- [ ] `POST /api/video/create`（`remotion_course`）→ 503 中文提示。
- [ ] `get_app_config().max_recursion_limit` = 5000；`runs/stream` 请求体为 5000；钳制日志不再出现 `-> 2500`。
- [x] 前端：Vitest 断言 `stream()` 调用参数的 `config.recursion_limit === 5000`（随 `pnpm test` 运行）。

---

## 六、评审决策记录

- **Q1 legacy 服务：门控还是物理删除？** 门控。定义、`docker/ppt-converter/`、`docker/production-worker/Dockerfile.remotion`、`video-templates/course-standard/`（含受保护的 `.baseline-m0/`）全部保留，回滚 = 一条命令。物理删除不在本计划内；若日后要做，应在稳定运行一段时间后另立 `docs/plans/pending/` 计划（届时还要处理 `ppt_extract.py` 的 sidecar 分支、`compose_remotion.py` 管线注册与整条 `remotion_course` 业务链路）。
- **Q2 `:?` 怎么摘？** 网关 env 与 legacy 服务自身都摘（D2 实证）。legacy 服务自身用 `${PPT_CONVERTER_SECRET:-}`，由转换服务 fail-closed 兜底。
- **Q3 单一 `legacy` profile 还是拆两个？** 按任务书用单一 profile。G2 已回填 a，两个 legacy 服务同批下线，不存在「留一个、停一个」的长期共存；若日后出现，用点名服务的命令区分，或再考虑拆分。
- **Q4 remotion 下线判据。** 从「有无 draft」扩大到「任何仍存在的 remotion_course 任务」（D1）。已回填 a（无存量），干净下线；R2 执行当天复核一次。
- **Q5 worker 扩容与 CPU。** 已由取证决定：不饱和，本批不扩，拆出为 pending 计划并写明触发条件。顺带确认服务器 Compose v2.6.0 接受 CPU 配额的两种写法（顶层 `cpus: 8` 与 `deploy.resources.limits.cpus: "8"`）；但拆出计划**不加 CPU 配额**——配额会节流 ffmpeg，当前也没有 CPU 争抢，属于过度设计；扩容只加副本（见 Q16）。
- **Q6 loop 检测联动要不要改公式？** 不改。`rec // 2` 的设计意图就是让频次硬停贴着步数墙，把崩溃转成干净停止；改动公式属于另一项设计决策。风险以 G4 前置 + 服务端钳制总闸承接，并在观察期盯 `total_tokens` 异常。（2026-12-03 用户确认接受）
- **Q7 递增 `config_version` 吗？** 不递增。无 schema 字段变化；两处服务器取值变更由 runbook 手改。
- **Q8 `config.yaml` 不入库怎么「成对」？** 仓库侧三处（前端、网关常量、schema 默认）+ 示例配置由成对守卫钉住；服务器 `config.yaml` 由 R4 的验证命令钉住。
- **Q9 grill 前置。** 豁免（配置/运维批 + 常量调整，无新功能/产品面）。
- **Q10 要不要给非 create 入口补 remotion 池探测（原「条件 PR 3」）？** 本批不做。G2=a 下没有存量任务，池下线后 `/create` 即 503，不会产生新的 remotion 任务；做它还要解除「不改 remotion_course 业务代码」的约束。但这个缺陷是真实的：日后若重新启用 remotion 池（回滚场景同理），只要池再次不可用，已有的 remotion 任务走「重新合成 / 草稿渲染 / 帧重生后自动重合成」就会永久停在合成中——**重新启用前必须先修**。届时的范围：`backend/app/gateway/routers/video_gen.py` 的 `/recompose`（`:2475` 之后）、`/render`（`:2424`）、`POST …/still-preview`（`:2743` 之后）加路由层 503 守卫（任务状态保持不变；still-preview 要先核对前端对非 2xx 的处理，`api.ts:979-1003`），再加 `service.py` 三处 remotion 交棒点（`:2903`、`:3503`、`:4564`）的兜底，覆盖不经过路由的自动重合成路径。
- **Q11 PPT sidecar 中文报错。** 可选，由 G5 驱动；G5 已回填 0，不做（T1.8 未触发）。
- **Q12 通路 B 怎么办？** G0 已回填 A，本条不触发。
- **Q13 PR 顺序。** PR 2 先做，PR 1 其次。两组改动互不依赖；先做 PR 2 是因为撞步数墙是当下的痛点，且它不等任何服务器前提。（2026-12-03 用户拍板）
- **Q14 谁开发、谁部署。** PR 开发由 agent 按根 `AGENTS.md`「Git 约定」的 PR 评审流完成（含 OCR 通过后的合并）；服务器部署与操作由用户以 root 按 runbook 执行，agent 不登录服务器。（2026-12-03 用户拍板）
- **Q15 旧沙箱容器怎么处理。** 强制重建：网关重启后、任何新 run 之前，删掉全部旧沙箱容器（R1）。（2026-12-03 按建议确认）
- **Q16 外部评审（Kimi，2026-12-03）的采纳情况。** 采纳：扩容触发查询与 worker 认领谓词对齐（`claimed_by IS NULL` + registry 派生白名单）；利用率改按 9 个槽计；拆出计划去掉 CPU 配额；前端行为断言放进默认门禁；R2 预检改用 `--env-file`；remotion 回滚分「紧急恢复 / 长期启用」；停池前即时复核；R1 只删旧上限的沙箱；R4 回滚判据给数字；T2.x 改勾选制。未采纳（过度设计）：扩容的受控并发验收与 p95 基线对照协议（约 3 天 5 个任务，样本撑不起 p95；认领是共享队列轮询，第 4 个副本只要 healthy 就会参与）；维护窗流量冻结（日均约 25 个 run，静默窗口加停手点足够）；回滚演练里的「真实 PPTX 走 sidecar」「真实 remotion 任务」（7 天零请求的能力，确认密钥在位即可）。评审之外另补一处：nginx 的 upstream 在启动时解析 IP，网关或 frontend 容器重启/重建后要重启 nginx。

---

## 七、范围外发现（本轮未改；执行时登记 `docs/findings-backlog.md`）

> 本轮未直接写 backlog：该文件在工作区有未提交改动（`M docs/findings-backlog.md`），避免与在途修改混在一起。以下按「`- [ ] YYYY-MM-DD 一句话 + 指针`」格式登记。

- `/recompose`、`/render`、`/still-preview` 及帧重生后的自动重合成在 remotion 池不可用时无保护，未认领的 composing 行永不被收尸——今天就成立，与是否下线无关；本批因线上无存量任务（G2=a）不触发，但重新启用 remotion 池前必须先修（Q10）；指针：`backend/app/gateway/routers/video_gen.py:897-906`、`backend/app/gateway/_shared/task_framework/service.py:715-731`。
- `SandboxConfig` 的 docstring（`sandbox_config.py:23,50`）与 `local_backend.py:920-926` 的注释（写「内存上限 3g」）与实现/生产档不一致；指针：`backend/packages/harness/deerflow/config/sandbox_config.py`、`backend/packages/harness/deerflow/community/aio_sandbox/local_backend.py`。
- `scripts/deploy.sh` 与 `scripts/docker.sh` 的 `up` 从不启动任何 worker，却为从未启动的 ppt-converter 生成密钥；指针：`scripts/deploy.sh:123-143,235`、`scripts/docker.sh:168,188-205`。
- `docs/personal-server-deployment-guide.md` 引用的两份运维手册在仓库内不存在（悬空引用）；指针：该文件 `:94`、`:157`。
- `backend/tests/test_worker_probe_url.py` 模块 docstring 仍称 `WORKER_HEALTH_URL`「全仓零处设置」，与现状不符；指针：该文件 `:1-23`。

---

## 附录 A：compose 语义实证（本机 Docker 29.2.0 / Compose v5.0.2，隔离临时项目，已清理）

| 探针 | 结果 |
|---|---|
| T1a `:?` 只写在未激活 profile 的服务里，变量未设，`config --services` | **exit 1**（`required variable … is missing a value`）；显式带 `--profile legacy` 同样 exit 1 |
| T1b `:?` 写在常驻服务里，变量未设 | exit 1（任务书所述回归点的基线；当前三个 compose 文件实测均如此） |
| T3/T5 `--profile legacy up -d` 起的容器，随后不带 profile 的 `up -d`（带或不带 `--remove-orphans`） | legacy 容器**继续运行**，不被停止也不被重建 |
| T7 显式下线 | `--profile legacy stop <svc>` + `--profile legacy rm -f <svc>` 生效 |
| T8 回滚 | `--profile legacy up -d <svc>` 生效 |
| T9 不带 profile 的 `down` | 不删除 legacy 容器（网络提示 still in use）；需 `--profile legacy down` |
| T10/T11 点名服务的 `up -d --remove-orphans <svc>` | 不误删未点名的常驻服务，也不删 legacy 容器；只有从文件中彻底移除的服务定义才被当孤儿清除 |
| 语法 | `--profile` 是全局 flag，须放在子命令之前；等价写法 `COMPOSE_PROFILES=legacy` |

**适用范围（服务器是 Compose v2.6.0，本表是在 v5.0.2 上测的）：** 本计划对旧版并不依赖上表的大部分结论——`:?` 无论版本都会摘干净（T1a 只是说明为什么必须摘）；legacy 容器在 R2 里一律显式 `stop/rm`，不指望 `up -d` 替我们停（T5）；本服务器的部署流程不带 `--remove-orphans`（T4、T10/T11 不涉及）。真正需要旧版实测的只有一点：`profiles` / `--profile` 在 v2.6.0 上照常工作（v2.0 起就有，预检 `--profile legacy config --services` 会验证）。（CPU 配额的两种写法也于 2026-12-03 实测过，v2.6.0 都接受——仅留档，拆出计划不再使用配额。）

## 附录 B：PR 1 的容量账（G0 取证：48 核 / 188G）

| 项 | 下线前 | 下线后 |
|---|---|---|
| compose 内存上限合计 | worker 3×8g + 网关 20g + ppt 4×3g + remotion 10g = 66g | worker 3×8g + 网关 20g = 44g |
| worker 合成槽 | 9（约 3 天完成 5 个任务，槽位利用率约 0.03%） | 不变；扩容已拆出，触发条件见 pending 计划 |
| 沙箱 | 每个 3g 硬顶（或 `.env` 覆盖值） | 每个 6g 硬顶；10 个活跃最坏 60g，合计仍在 192G 内 |
