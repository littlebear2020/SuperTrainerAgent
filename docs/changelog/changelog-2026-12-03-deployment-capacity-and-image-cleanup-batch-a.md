# 部署容量与镜像清理 Batch A：ppt-converter / remotion-worker 改 legacy profile 默认不启动（2026-12-03）

> **状态**：已执行（随 `chore(deploy)` PR 合入 main；PR 编号与合入提交在主计划状态头回填）。对应计划 `docs/plans/2026-11-30-deployment-capacity-and-image-cleanup-plan.md` 的 PR 1（T1.1–T1.7）；未部署、未调用付费 API，服务器侧 legacy 下线按 R2、沙箱调整按 R1 由用户执行。
> **TL;DR**：本批把 `ppt-converter` 与 `remotion-worker` 在三份 compose 里都改为 `profiles: [legacy]`——默认不构建不启动，定义与镜像全保留、一条命令回滚；关键决策 = `:?` 硬校验必须从网关 env 和 legacy 服务自身一起摘（实证：未激活 profile 的服务照样参与插值，残留一处 = 无密钥环境全部 compose 命令 exit 1），且合并不等于下线（`up -d` 不停已在跑的 legacy 容器，须显式 stop/rm）；影响面 = 零业务代码：三份 compose、两个脚本的密钥块、`.env.example`、`config.example.yaml` 注释示例、`test_metrics.py`、四份部署/管线文档与根 `AGENTS.md` Remotion 节；不递增 `config_version`，worker 定义不动（扩容已拆出为 pending 计划）。

## 改动清单

- [x] T1.1 三份 compose（`docker/docker-compose-deploy.yaml`、`docker/docker-compose.yaml`、`docker/docker-compose-dev.yaml`）：`ppt-converter` 与 `remotion-worker` 各加 `profiles: ["legacy"]`，其余定义（镜像、`mem_limit`、`replicas`、`stop_grace_period`、`shm_size`、`init`）原样保留；legacy 服务自身 `PPT_CONVERTER_SECRET` 的 `:?` 改 `:-`（空值时转换服务 fail-closed 401）；网关 env 删除 `PPT_CONVERTER_URL` / `PPT_CONVERTER_SECRET`（deploy、dev）与 `REMOTION_WORKER_HEALTH_URL`（quickstart）——代码默认值与被删值完全相同（`http://ppt-converter:8030`、`http://remotion-worker:8040`、密钥空），行为不变；三份文件头与段首注释同步为「默认四服务 + 两个 legacy 服务」，dev 写明本地联调命令 `docker compose -f docker/docker-compose-dev.yaml --profile legacy up -d remotion-worker`。
- [x] T1.2 `scripts/deploy.sh` 与 `scripts/docker.sh`：整体删除 `PPT_CONVERTER_SECRET` 生成/读取块（两个脚本的 `up` 只点名 frontend gateway nginx，从不启动 ppt-converter，密钥块已是死代码，D11），各留注释说明历史（SEC-H5）与现状（legacy profile；重新启用时在 `.env` 手工提供密钥）。`.env.example`：`PPT_CONVERTER_SECRET` 改为「仅 `--profile legacy` 启用 ppt-converter 时相关」，`REMOTION_WORKER_HEALTH_URL` 注明仅 `--profile legacy` 启用 remotion 池时相关，补一段 `SANDBOX_MEM_LIMIT` / `SANDBOX_SHM_SIZE` 压过 `config.yaml` 的提示（env > config，空串 = 显式关闭）。
- [x] T1.3 `backend/tests/test_metrics.py`：`test_docker_compose_ppt_converter_replicas`（裸 `index("ppt-converter:")` 实际先命中文件头注释，本身脆弱）替换为两个参数化用例 × 三份 compose——`test_legacy_services_are_profile_gated`（服务块内 `profiles:` 的取值含 `legacy`，只认键值不认注释）与 `test_no_required_converter_secret`（全文无 `PPT_CONVERTER_SECRET:?`，D2 回归守卫）；`test_docker_compose_has_replicas`（`replicas: 3`）与 `test_docker_compose_grace_covers_drain_budget` 不改，列入回归。
- [x] T1.4 `docker/docker-compose-deploy.yaml` production-worker 容量注释块按实际机器（48 核 / 188G）与下线后拓扑重写：compose 上限账 = worker 3×8g + 网关 20g = 44g（下线前另有 ppt 4×3g + remotion 10g，合计 66g）；沙箱每个 6g 硬顶且不是预留、shm 计入同一 cgroup；注明扩容触发条件见 `docs/plans/pending/2026-12-03-production-worker-scale-out-plan.md`。`deploy.replicas`、`MAX_CONCURRENT_TASKS`、`mem_limit`、`stop_grace_period` 一律不动。
- [x] T1.5 `config.example.yaml` AIO 注释示例：`mem_limit: 6g` 保持，`replicas: 3` → `6`，说明改写为软上限语义（活跃 + 暖总数达到该值只驱逐最老的暖容器，活跃容器不被强制停止，全活跃时仅告警并照常创建——与 `warm_pool_lifecycle.py` 的 `_replica_count` / `_evict_oldest_warm` 一致），并补「网关启动时加载一次、改后须重启；改 mem_limit/shm_size 后旧容器保留旧上限、需重建」。
- [x] T1.6 文档：`docs/personal-server-deployment-guide.md`（拓扑表两 legacy 服务单列、默认副本「0（legacy profile）」；构建/导出清单两个镜像标可选-回滚依赖-勿删；`.env` 必填项移除 `PPT_CONVERTER_SECRET` 改列 legacy 可选；`docker compose ps` 期望输出；排障条目；新增「legacy 服务启用 / 下线」「沙箱内存与暖池调整」两节，写明 D4：legacy 容器不会被 `up -d` 自动停掉）；`docs/architecture-overview.md` §4 补部署形态一句；`docs/remotion-course-pipeline.md` 补「部署形态」（默认不启动、启用命令、重新启用前必须先给非 create 入口补池探测 D1/Q10）与本机 E2E 注记；`docs/task-pipeline.md` 日志表 remotion 行标 legacy profile；根 `AGENTS.md` Remotion 节加一条默认不启动口径。
- [x] T1.7 PR 流程：分支 `deploy-legacy-services-gating`（基于 PR 2 合入后的 main `99f06433`），门禁见下，PR 标题与正文按计划。

## 验收记录

- `make check` → `make check exit=0`；ruff `All checks passed!`；eslint `✖ 120 problems (0 errors, 120 warnings)`（= 基线）；prettier `All matched files use Prettier code style!`；`i18n key 存活检测通过：807 个叶子全活。`；`OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`
- `cd backend && uv run pytest tests/ -q` → `11081 passed, 108 skipped, 554 warnings in 367.13s (0:06:07)`
- RED（变异验证，T1.3）：quickstart 的 `ppt-converter` 删 `profiles` 行 → 仅 `test_legacy_services_are_profile_gated[docker-compose.yaml]` 红（`1 failed, 5 passed`）；dev 的 `ppt-converter` 把 `:-` 改回 `:?` → 仅 `test_no_required_converter_secret[docker-compose-dev.yaml]` 红（`1 failed, 5 passed`）；还原后 `6 passed`。断点处（仅 deploy compose 已改）实测 `4 failed, 38 passed`，恰为 quickstart / dev 两文件 × 两用例
- GREEN（定向）：`cd backend && PYTHONPATH=. uv run pytest tests/test_metrics.py tests/test_worker_probe_url.py tests/test_gateway_runtime_cleanup.py tests/test_local_deploy_package_index.py tests/test_docker_sandbox_mode_detection.py -q` → `63 passed, 1 warning in 4.93s`
- 行为级（T1.1；本机 Docker Compose v5.0.2，`env -u PPT_CONVERTER_SECRET`，在 `/tmp` 按服务器/仓库相对路径搭目录并放空 `.env`）：deploy `docker compose -p deerflow-deploy -f docker-compose.yaml config --services` → exit 0，`frontend gateway nginx production-worker`（4 行）；加 `--profile legacy` → 6 行（含 `ppt-converter`、`remotion-worker`）；quickstart（`-p deer-flow`）同（4 / 6 行）；dev（`-p deer-flow-dev`）→ 5 行（`provisioner` 在 dev compose 里本就无 profile 门控）/ `--profile legacy` 7 行
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`
- `pre-commit run --files <13 个改动文件>` → ruff lint / ruff format / gitleaks / docs convention 全 `Passed`（eslint / prettier 无文件 Skipped）

## PR 评审处置（OCR 第 1 轮，run 47101153994）

- medium（maintainability，内联 ×2，`scripts/deploy.sh` L127 / `scripts/docker.sh` L191）：注释里的「重新启用 sidecar 时在 .env 手工提供密钥」对这两个脚本跑的 quickstart / dev compose 不成立——compose 以 `-f docker/…yaml` 调用时插值目录是 `docker/`，`${PPT_CONVERTER_SECRET:-}` 只读 shell 环境或 `docker/.env`，仓库根 `.env` 只经网关 `env_file: ../.env` 到达网关；按原注释只写仓库根 `.env` = 网关带密钥、转换服务空密钥 → 每个请求 401（SEC-H5 当初要防的问题换形式复现）。**采纳**。本机 `docker compose config` 实证（Compose v5.0.2）：只有仓库根 `.env` 时插值得 `unset`，`env_file` 侧得 `from-root`；shell 环境变量优先于 `docker/.env`。两个脚本的注释改为「两个通道」口径（仓库根 `.env` 给网关 + 启动命令带 shell 环境变量给转换服务插值）；同一不准确说法在 `docker/docker-compose.yaml`、`docker/docker-compose-dev.yaml` 注释与 `.env.example` 里各有一处，一并改正。服务器部署目录里 compose 与 `.env` 同目录，一个文件两处都到——deploy compose 与部署指南的写法不变。
- low（security，路由到汇总，`scripts/deploy.sh` L125）：建议注明旧的 `$DEER_FLOW_HOME/.ppt-converter-secret` 已是无主密钥、升级后可直接删除。**采纳**（并入上述注释）。
- low（maintainability，路由到汇总，`scripts/docker.sh` L190）：同上并建议清理 `.gitignore:107` 的忽略条目。**部分采纳**：注释补「现已无读取方，可直接删除」；`.gitignore` 条目**不改**——不在本批 allow 列表，且留着无害（历史部署的本地文件仍会被忽略，不会误入库），处置以 PR 评论留痕。

## PR 评审处置（OCR 第 2 轮，run 47108402383；第 1 轮的 2 条 medium 未再提）

- low（bug，路由到汇总，`docker/docker-compose-dev.yaml` L262 / `docker/docker-compose.yaml` L209 ×2）：指出 remotion 池默认关闭后 `/recompose`、`/still-preview` 对存量 remotion_course 任务无池探测（网关只在 create 入口探测），并建议「把非 create 入口补池探测提前到本批」。**部分采纳**：两份 compose 的 remotion 段各补一段 Q10 注释（与 deploy compose、`remotion-course-pipeline.md`「部署形态」一致）；「提前到本批做」**不采纳**——这是计划 Q4/Q10 与决策门 G2=a 的既定决策（线上无存量任务、池下线后 create 即 503 不产生新任务；做它要解除「不改 remotion_course 业务代码」的约束，属于 `backend/app/gateway/routers/video_gen.py` 禁改路径），保持「重新启用前必须先修」。
- low（maintainability，路由到汇总，`docker/docker-compose-deploy.yaml` L33）：建议 `scripts/deploy.sh` 的 `up -d` 前自动 `--profile legacy stop` 或打印提示。**婉拒**：自动停掉 legacy 容器是行为变更兼设计取舍（会停掉刻意以 `--profile legacy` 起的服务）；服务器走 deploy compose + R2 runbook 的显式 stop/rm，不经该脚本；注释已明示「`up -d` 不会停掉已在跑的 legacy 容器」。

## PR 评审处置（OCR 第 3 轮，run 47111549659；封顶轮）

- medium（maintainability，内联 ×2，`scripts/deploy.sh` L131 / `scripts/docker.sh` L194）：指出注释的「重新启用 sidecar」流程有缺口——两脚本的 `up -d --remove-orphans $services` 不带 profile，按注释手工起的 sidecar 不被纳管；且网关须 recreate 才能经 `env_file` 读到 `.env` 里的新密钥。**采纳两点、不采信一点**：注释补「常规部署/启动要带 `COMPOSE_PROFILES=legacy` 才会纳管该容器」与「已运行的网关须 recreate」；OCR 断言「不带 profile 的 `up --remove-orphans` 会把它当孤儿静默删除」与计划附录 A 的实测矛盾（T3/T5、T10/T11：Compose v5.0.2 上 legacy 容器继续运行、不被清除），本机无 daemon 无法复测，注释按实测写成「处理随 compose 版本而异（v5.0.2 实测不清除）」，不断言任一版本的行为。
- low（documentation，路由到汇总，`docker.sh` L194）：dev 联调命令缺 `-p deer-flow-dev`——从仓库根 `-f docker/…` 跑时项目名回落成目录名 `docker`，网络不同、网关解析不到 sidecar。**采纳**。计划 T1.1 原文给的命令同样漏了 `-p`，照抄进 dev compose、`docker.sh`、`remotion-course-pipeline.md` 的几处一并改为 `-p deer-flow-dev`（quickstart 侧对应 `-p deer-flow`）。
- low（maintainability，路由到汇总，dev compose L69）：`PPT_CONVERTER_SECRET=$(openssl rand …)` 一次性随机值只进 sidecar，用户拿不到明文写不进 `.env` → 必 401。**采纳**，改为两步（`export` 固定值 → 同值写 `.env` → 带环境变量启动）。
- low（bug，路由到汇总 ×2，dev / quickstart compose remotion 段）：池离线期间 still-preview 会在库里积压 `remotion_still` 任务，重新启用时被一次性渲染；建议加守卫或注明「启用前先清理」。**采纳注释**（两份 compose 的 Q10 注释各补一句「启用前先清理积压」）；网关侧守卫仍是 Q10 既定不做（ban 路径）。

## PR 评审处置（OCR 第 4 轮，run 47115408911；只记录、未处置——用户指示最后一轮不再改）

- medium（bug，内联，`docker/docker-compose-deploy.yaml` L247）：仍是 Q10「非 create 入口无守卫」，建议①同 PR 补守卫、②至少在部署批次加升级前 SQL 核验。记录：①为计划既定不做（ban 路径 `routers/video_gen.py`，口径「重新启用前必须先修」）；②runbook R2 本就有——前置「执行当天重跑 G2 查询」+ 停池前「立刻重跑、不用当天早些时候的结果」的停手点，操作卡照此交付。未改代码。
- low（maintainability，路由到汇总，`scripts/deploy.sh` L135）：`deploy.sh down` 不带 profile，曾以 `--profile legacy` 起过 sidecar 的环境执行 `down` 后 legacy 容器继续运行（计划附录 A T9 同一事实）。记录，未改；需要时 `docker compose --profile legacy down` 或先 `--profile legacy stop/rm`。

## 与计划的差异（以代码为准）

- 计划 R1 写 `docker compose restart gateway` 让 `config.yaml` 的沙箱配置生效；部署 compose 把 `config.yaml` 作单文件只读挂载，编辑器换 inode 后 `restart` 读到的仍是旧文件（部署指南既有口径，`:204`、`:238`）——R1 操作卡改用 `docker compose up -d --force-recreate --no-deps gateway`，指南新节同步写这一口径。
- 计划 T1.6 的 `AGENTS.md` 一条写「启用与下线口径见本计划」；落笔时改为指向常青文档（`docs/remotion-course-pipeline.md`「部署形态」、`docs/personal-server-deployment-guide.md`「legacy 服务启用 / 下线」）——计划是会归档的 dated 文档，根约定不指 dated 件。
- dev compose 的 `provisioner` 服务本就没有 profile 门控（文件头注释写 optional，`docker.sh start` 靠点名服务绕开），与本批无关、未改；因此 dev 的 `config --services` 默认是 5 行而非 4 行。

## 行为级验证（服务器，R2 / R1，用户执行）

- 主计划 R2：`docker compose ps` = nginx/frontend/gateway + 3×production-worker，无 legacy 容器；PPT 转视频全流程出片且 `grep -c "trying sidecar"` 增量为 0；`POST /api/video/create`（`video_type=remotion_course`）返回 503 与中文提示。
- 主计划 R1：`docker inspect` 新建沙箱 `Memory=6442450944`。
