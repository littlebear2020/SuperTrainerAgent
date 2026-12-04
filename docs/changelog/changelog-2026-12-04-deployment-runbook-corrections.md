# 部署 runbook 订正：R2 预检变量 / 停池探测缓存 / 网关 recreate 口径 / PPT 回滚前提（2026-12-04）

> **状态**：已执行（评审意见逐条核实属实后订正；分支 `worktree-runbook-corrections` + PR，合入后在主计划状态头回填 PR 编号）。对应主计划 `docs/plans/2026-11-30-deployment-capacity-and-image-cleanup-plan.md` 的 R1/R2/R4 runbook，是前批 `changelog-2026-12-03-deployment-capacity-and-image-cleanup-batch-a.md` 的评审订正；未部署、未调用付费 API，服务器操作仍由用户以 root 执行。
> **TL;DR**：本批只改部署文档、deploy compose 注释与 R1/R2/R4 runbook，零业务代码。① R2 第二条 compose 预检补上 `:?` 要求的两个变量（原命令实测 exit 1）；② 停 remotion 池后网关的池探测缓存最长 60 秒仍可能放行 create——R2 在停池后、验证前显式 `restart gateway` + 就绪探测 + `restart nginx`，再验 503 并复核 G2；③ 计划 R1/R4 及其回滚残留的 `restart gateway` 统一为 `up -d --force-recreate --no-deps gateway`（与部署指南同口径）；④ PPT 回滚的「一条命令」改为条件性表述——网关经 `env_file` 只在容器创建时读密钥。影响面 = `docker/docker-compose-deploy.yaml`（仅注释，渲染结果不变）、`docs/personal-server-deployment-guide.md`、`docs/remotion-course-pipeline.md`（一句）、主计划；不递增 `config_version`，不处理 Q10、不恢复脚本密钥逻辑、不动 `recursion_limit`。

## 核实记录（先核实、后修改）

| # | 评审意见 | 结论 | 依据 |
|---|---|---|---|
| 1 | R2 第二条预检缺两个 `:?` 变量 | 属实 | `docker/docker-compose-deploy.yaml` 网关 env 对 `DEER_FLOW_HOST_BASE_DIR` / `DEER_FLOW_HOST_SKILLS_PATH` 用 `:?`。按服务器布局（部署目录放 compose 副本 + 空 `.env`）复现：原第二条命令 → `required variable DEER_FLOW_HOST_BASE_DIR is missing a value`、exit 1；补上两个变量 → 6 行、exit 0 |
| 2 | 停池后不是无条件立即 503 | 属实 | `backend/app/gateway/video_gen/worker_probe.py:55-72`：remotion 池探测结果成功与失败都写入 `_remotion_probe_cache`（失败 = `caps=[]`，`:69-71`），TTL 60s；`routers/video_gen.py:903-912` 的 create 入口只看这份缓存。缓解面：R2 的 `up -d` 会重建网关（env 变了）清一次缓存，但从重建到停池之间仍可能有成功探测，窗口存在 |
| 3 | 计划 R1/R4 及回滚残留 `restart gateway` | 属实；措辞需收敛 | 计划 `:222` / `:226` / `:249`（另 `:187` / `:253` 写「重启网关」）与指南「沙箱内存与暖池调整」口径不一致。**附带发现**：指南原有的「`restart` 无效」在本机复现不出——Docker Desktop 29.2.0（Linux VM 6.12.67 / Compose v5.0.2，VM 内 ext4 volume）实测 `sed -i` 换 inode 后运行中容器仍读旧文件，`compose restart` 后读到新 inode 的新内容。`--force-recreate` 是两种情况都成立的超集，仍按评审统一；指南两处改为不断言 `restart` 必然失效，并注明服务器 Docker 版本未实测 |
| 4a | PPT 回滚并非无条件一条命令 | 属实 | 网关 `ppt_extract.py:435` 在模块导入时从进程 env 读 `PPT_CONVERTER_SECRET`；网关 env 来自 compose `env_file: ./.env`，只在**容器创建**时读入，`restart` 不重读。`.env` 的密钥晚于网关创建 → 网关持旧值或空值，converter `docker/ppt-converter/app.py:45-54` fail-closed 401。同类表述另见 compose 文件头 `:29`、ppt-converter 段首 `:46` 与指南排障「PPT 导出 401」，一并订正 |
| 4b | 沙箱「3 GiB / replicas=3」歧义；「两个 legacy 容器都靠 PPT 密钥」有误 | 属实 | 3g / 2g / 3 是程序内置默认值（`backend/packages/harness/deerflow/config/sandbox_config.py:23,28,29`），生产目标是 `6g` / `6`；remotion-worker 的 env 不含 `PPT_CONVERTER_SECRET`，靠它的是网关与 ppt-converter。计划 R2「legacy profile 的两个容器都靠它」同误，一并订正 |

## 改动清单

- [x] `docker/docker-compose-deploy.yaml`（仅注释）：gateway 段「回滚只需…」改为条件性表述，写明 `env_file` 只在创建时读、`restart` 不重读、否则先 recreate 网关；ppt-converter 段首与文件头各补一句密钥前提。
- [x] `docs/personal-server-deployment-guide.md`：legacy 口径段（remotion 一条命令 / ppt 有条件；靠密钥的是网关与 ppt-converter；503 的 60 秒缓存窗口）；「legacy 服务启用 / 下线」代码块（第二条预检补两个变量；ppt 启用/回滚分「前提成立 / 不成立」两支并给只比时间的判别；下线后清缓存的 `restart gateway` + 子 shell 就绪探测 + `restart nginx`）；沙箱默认值标注为程序内置默认并指向生产档；「`restart` 无效」两处改为不断言；排障「视频任务一直排队」「PPT 导出 401」同步。
- [x] 主计划：R2 第二条预检补变量；R2 新增「清网关的池探测缓存，再验 503」步骤（含被受理时的停手规则）；R1/R4 与两处回滚统一 `up -d --force-recreate --no-deps gateway` + 子 shell 就绪探测；R2 的密钥依赖表述与 ppt 回滚前提；T1.1 备注、状态头、TL;DR 同步。
- [x] `docs/remotion-course-pipeline.md`「部署形态」：「直接 503」补 60 秒缓存窗口一句。

## 验收记录

- 复现（本机 Docker Compose v5.0.2，`/tmp` 下按服务器布局放 compose 副本 + 空 `.env`）：`docker compose --profile legacy --env-file /tmp/zc-empty.env config --services`（不带两个变量，即原第二条）→ `error while interpolating services.gateway.environment.[]: required variable DEER_FLOW_HOST_BASE_DIR is missing a value`，`exit=1`
- 修正后第一条：`DEER_FLOW_HOST_BASE_DIR=… DEER_FLOW_HOST_SKILLS_PATH=… docker compose --env-file /tmp/zc-empty.env config --services` → `frontend` / `gateway` / `nginx` / `production-worker`（4 行），`exit=0`
- 修正后第二条（同两个变量 + `--profile legacy`）→ 上述 4 行 + `ppt-converter` / `remotion-worker`（6 行），`exit=0`
- compose 渲染等价（注释改动前后，同一目录先后 `docker compose -p zc-cmp --profile legacy --env-file <空文件> config`）：`diff before.out after.out` 无输出 → 渲染结果完全一致（217 行）
- `restart` 与单文件挂载实验（Docker Desktop 29.2.0 / Linux VM 6.12.67-linuxkit / Compose v5.0.2，VM 内 ext4 volume 上的单文件 ro 挂载，已清理）：`sed -i` 换 inode（`3214949` → `3214998`）后运行中容器 `cat` → `v1`；`docker compose restart` 后 → `v2`，容器内 `stat -c %i` = `3214998`
- `cd backend && PYTHONPATH=. uv run --no-sync pytest tests/test_metrics.py tests/test_worker_probe_url.py -q` → `50 passed, 1 warning in 69.90s (0:01:09)`
- `make -C backend lint` → `uv run ruff check .` `All checks passed!`；`uv run ruff format --check .` `1375 files already formatted`
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`
- `pre-commit run --files <5 个改动文件>` → gitleaks `Passed`、docs convention check `Passed`；ruff lint / ruff format / eslint / prettier 均 `Skipped`（无对应文件）

## 未验证项

- 服务器（Compose v2.6.0，Docker 版本未知）上的两条预检、`restart gateway` 清缓存、`up -d --force-recreate --no-deps gateway`：均未在服务器实测，本机结果不代表服务器。
- `TZ=UTC stat -c %y .env` 与 `docker inspect --format '{{.Created}}'` 的判别法只比时间、不读密钥值，未在服务器演练。
- 本批不跑 frontend 侧门禁（`make -C frontend check`）：无前端文件改动，由 PR 侧 CI 兜底。
