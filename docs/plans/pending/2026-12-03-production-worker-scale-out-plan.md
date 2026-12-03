# production-worker 扩容实施计划（3×3 → 4×3）

> **状态**：未执行（拆分自 `docs/plans/2026-11-30-deployment-capacity-and-image-cleanup-plan.md` 的 T1.4 / R3，拆分时原计划进度：未执行；拆分原因 = 2026-12-03 服务器取证判定 worker 槽位不饱和，当批只订正 compose 注释）；定稿日 2026-12-03；基准 commit `b53632433931473fa480e67d9e8c66663c7f19d8`（拆分时的 main；执行前先 `git diff <基准> --stat` 评估漂移面）。执行时点由用户决定。
> **TL;DR**：把 production-worker 从 3 副本 × 3 槽扩到 4 副本 × 3 槽，共 12 槽，只加副本、不加 CPU 配额。从部署容量计划里拆出来，是因为取证时 3 个副本约 3 天只完成 5 个合成任务、合计忙 748 秒（槽位利用率约 0.03%），扩容没有收益。关键决策 = 用可查询的数字做触发条件，满足才做；不加 CPU 配额——配额会节流 ffmpeg，而当前没有 CPU 争抢。影响面 = `docker/docker-compose-deploy.yaml` 的 worker 段、`backend/tests/test_metrics.py` 的 replicas 断言、部署指南；不改业务代码，不递增 `config_version`，服务器侧只动 worker 一个服务。

## 一、拆分依据（2026-12-03 服务器取证）

| 指标 | 取证值 |
|---|---|
| worker 启动时间 | 2026-11-30T08:43:33Z（三个副本相同） |
| 约 3 天完成的合成任务 | 5 个（`ai_image` 4 个、`ai_video` 1 个、`voice_production` 0 个） |
| 合计忙碌时长 | 347.3 + 65.8 + 335.2 = 748.2 秒 |
| 槽位利用率 | 约 0.03%（748 秒 ÷ 9 个槽 ÷ 约 2.7 天） |
| 两次快照 `active_tasks` | 三个副本均为 0 / 3 |
| 排队中未认领的合成任务 | 0 |

9 个槽位对应这样的负载没有任何排队，扩容与「多路编码打满 CPU」的顾虑一并推迟。

## 二、触发条件（满足任一即重新评估是否执行）

- [ ] **出现排队**：高峰时段下面这条查询有结果，且持续超过 10 分钟。查询条件与 worker 的认领谓词同源（`docker/production-worker/worker.py:303-308`：`status='composing' AND claimed_by IS NULL` 加 `_pool_task_type_predicate()` 给出的类型谓词），所以不会被 remotion 或其它无人认领的任务误触发：

  ```bash
  docker exec -i $(docker ps --format '{{.Names}}' | grep -m1 production-worker) python - <<'PY'
  import sqlite3, worker
  pred, types = worker._pool_task_type_predicate()
  c = sqlite3.connect("file:" + worker.DB_PATH + "?mode=ro", uri=True)
  q = "SELECT task_type, COUNT(*), MIN(created_at) FROM unified_tasks WHERE status='composing' AND claimed_by IS NULL AND " + pred + " GROUP BY 1"
  rows = c.execute(q, types).fetchall()
  print("排队中（ffmpeg 池，按类型：数量 / 最早入队时间）:", rows if rows else "无")
  PY
  ```

- [ ] **槽位利用率超过 20%**（即 9 个槽平均有近 2 个在忙）：24 小时内各副本 `/metrics` 的 `worker_task_duration_seconds_sum` 增量之和 ÷（3 副本 × 3 槽 × 86400 秒）> 0.2。计数器在 worker 重启后归零——算增量前先看各副本的 `docker inspect --format '{{.State.StartedAt}}'`，窗口内重启过的副本算不出增量，换一个完整的窗口。
- [ ] 执行前复核主计划 G0 仍成立（仍是 deploy compose、部署目录 `/root/deerflow-deploy`），并重跑一次第一节的取证，确认不是一次性尖峰。

## 三、改动清单（一个 PR）

**允许路径（allow）:** `docker/docker-compose-deploy.yaml`（仅 production-worker 段与其上方注释块）、`backend/tests/test_metrics.py`、`docs/personal-server-deployment-guide.md`、本计划与对应 changelog。
**禁改路径（ban）:** `docker/production-worker/**`、`docker/docker-compose.yaml`、`docker/docker-compose-dev.yaml`、`backend/app/**`、`config*.yaml`、`frontend/**`。
**共享基座触达:** 否（`docker/` 是核心路径，走分支 + PR + OCR，不得直推 main）。

- [ ] `deploy.replicas: 3` → `4`。其余不动：`MAX_CONCURRENT_TASKS=3`、`mem_limit: 8g`、`mem_reservation: 1g`、`stop_grace_period: 420s`；**不加 `cpus`**（v2.6.0 虽然接受 `cpus: 8` 与 `deploy.resources.limits.cpus: "8"` 两种写法，但 ffmpeg 按宿主核数起线程池，配额只会带来节流；真出现 CPU 争抢时再单独评估）。
- [ ] 容量注释块按 48 核 / 188G 重写：compose 上限账 = worker 4×8g + 网关 20g = 52g；沙箱每个 6g 硬顶且不是预留，`shm` 用量计入同一 cgroup。
- [ ] `backend/tests/test_metrics.py`：`test_docker_compose_has_replicas` 改为段内断言 `assert "replicas: 4" in self._worker_service_section(content)`（ppt-converter 段同样保留 `replicas: 4`，全文子串匹配会假绿）；`test_docker_compose_grace_covers_drain_budget` 不改（3 槽 × 120 + 60 = 420s 仍成立）。
- [ ] `docs/personal-server-deployment-guide.md`：服务拓扑表的 worker 默认副本改 4，`docker compose ps` 的期望输出同步。
- [ ] 分支 `production-worker-scale-out-4x3`；门禁 `make check` + `cd backend && uv run pytest tests/ -q`；PR 标题 `chore(deploy): production-worker 扩容至 4 副本 × 3 槽`，正文链接本计划与 changelog。
- [ ] 文档动作：把本文件从 `docs/plans/pending/` 移回 `docs/plans/`，在状态头改原行标注执行日期与 changelog 链接；changelog 放 `docs/changelog/changelog-<执行日>-production-worker-scale-out.md`，含 TL;DR 与「验收记录」节；跑 `python3 scripts/check_docs_convention.py`。

## 四、服务器操作（用户以 root 执行，部署目录 `/root/deerflow-deploy`）

- [ ] 前置：主计划的 PR 1 已合入、R2 已完成（legacy 服务已下线——下面的容量账与「四个服务」的预期都以此为前提）；三个副本 `/health` 的 `active_tasks` 均为 0；主计划 R0 的静默窗口检查为 0。
- [ ] `cp docker-compose.yaml docker-compose.yaml.bak-$(date +%Y%m%d-%H%M)`，再用 main 上的 compose 覆盖 `docker-compose.yaml`；`docker compose config --services` 仍为四个服务。
- [ ] `docker compose up -d production-worker`——点名启动，只重建 worker，不碰网关、frontend 与 nginx（3 个旧副本的定义变了会被重建，带载时每个最多等 420s，所以要先排空）。
- [ ] 验证（行为级）：`docker compose ps` 见 4 个 worker 且 healthy；每个副本 `/health` 的 `max_concurrent` = 3、`worker_pool` = ffmpeg。认领是各副本轮询同一个队列，第 4 个副本只要 healthy 就会参与，不需要专门造并发任务去验证。

## 五、回滚与风险

- 回滚：服务器上先恢复 `docker-compose.yaml.bak-*` 并 `docker compose up -d production-worker`（回到 3 副本，不必等仓库），仓库侧再 revert。
- 观察：一周内任务照常完成、失败数没有增加，`docker stats` 里 worker 的 CPU 没有持续贴近宿主上限。约 3 天 5 个任务的样本量撑不起 p95 对比，不做。
- 风险：低。只多一个容器（8g 内存上限、空闲时几乎不占 CPU）。
