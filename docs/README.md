# SuperTrainerAgent 文档导航

本目录只保留可公开的产品与开发文档。原项目内部审计、运维手册、计划和 changelog 未纳入公开快照。

## 产品与开发

| 文档 | 用途 |
|---|---|
| `architecture-overview.md` | 系统拓扑、请求链和任务链 |
| `personal-server-deployment-guide.md` | 通用服务器部署指南 |
| `remotion-course-pipeline.md` | Remotion 课程视频管线 |
| `task-pipeline.md` | 统一任务框架、worker 池与恢复机制 |
| `360-api-reference.md` | 360 平台 API 参考 |
| `findings-backlog.md` | 新问题登记处 |

后端模块笔记见 `backend/docs/`，前端模块笔记见 `frontend/docs/`，Harness 框架说明见 `backend/packages/harness/deerflow/HARNESS.md`。前端另有 `frontend/docs/LIVE_E2E_RUNBOOK.md`（真实部署验收套件的三档运行策略与凭据约定）。

## 开发约定

- 根 `AGENTS.md` 是项目约定入口，后端和前端目录另有各自约定。
- 新计划放在 `docs/plans/`，执行记录放在 `docs/changelog/`；需要时按根 `AGENTS.md` 的格式创建。
- 不提交真实主机、账号、访问令牌、内部任务 ID 或其他敏感运维信息。

## 文档治理细则

> 根 `AGENTS.md`「文档治理」节只列规则；本节放命名细节、来历与完整校验项清单。

### 命名与位置

- **plan**：`docs/plans/YYYY-MM-DD-<主题>-plan.md`——日期 = 定稿日，主题用英文 kebab-case；分批/拆分时主题后接批次后缀（如 `...-batch-b-plan.md`、`...-phase0-2-plan.md`）。现行计划放 `docs/plans/`，未执行拆分件放 `docs/plans/pending/`，已关闭历史档放 `docs/plans/archive/`。
- **changelog**：`docs/changelog/changelog-YYYY-MM-DD-<主题>.md`——日期 = 执行日，主题与对应 plan 对齐；一批次一份，批次后缀与 plan 一致。
- **pending 隔离**：计划定稿时，不当批执行的部分即拆分为 `docs/plans/pending/` 下的独立计划文档，头部标注拆分来源与原计划进度；已执行计划头部维护一行执行状态（已执行范围 + changelog 链接 + 拆出部分去向）。pending 头部须记「基准 commit」（定稿时的 HEAD 短 hash），执行前先 `git diff <基准> --stat` 评估漂移面；定稿超 30 天的 pending 由 check 脚本打印 warning（非阻断）。

### 必备要素

- **TL;DR**（文件名日期 ≥ 2026-10-08 的新增件，check 脚本阻断）：plan 与 changelog 在状态头之后必须有 ≤5 行 TL;DR；审计/评审类大文档（>40K）同样要求，存量不回填。写法：

  `> **TL;DR**：本批做了 X（一句话）；关键决策 = Y（为什么）；影响面 = Z（哪些目录/是否动部署）。`

- **验收记录节**（文件名日期 ≥ 2026-10-12 的新增件）：每行 = `命令 → 实际输出关键行`，关键行即可、不全量粘贴。来历：2026-10-12 FDE 事故——「测试绿了」与「需求满足了」之间要有可审计链路。防假证据边界：机检只管存在与形态，真实性由 CI run 引用、AI 评审抽查、用户抽检兜底。

### docs/ 归档

- 根目录只放常青文档与当月 dated 产物，且不得新建子目录。白名单 = `archive/`、`changelog/`、`plans/` + 当月 dated 目录；临时素材放仓库根的 `temp/`（`docs/demo-assets/` 类自建目录会被门禁拦截）。plan 与 changelog 各有专目录，不进月度归档。
- 每月初把上月 dated 文件（报告/调研/评审/设计稿/证据等）移入 `docs/archive/YYYY-MM/`；归档后跑 `python3 scripts/check_docs_convention.py` 确认违例归零。一条命令：`python3 scripts/archive_docs.py`（默认 dry-run，`--apply` 才移动）。
- 首批归档 2026-09-30：并入 2026-04~08，解散 `design/`、`notes/`、`superpowers/`、`pr-evidence/` 四个功能目录。
- `docs/plans/archive/` 内 2026-08 前旧命名存量（133 件）豁免、不做批量改名（批量改名断引用，治理成本大于收益）。豁免只覆盖存量，新归档计划一律用现行命名。

### 机械校验（`scripts/check_docs_convention.py`）

接入 CI（`.github/workflows/quick-checks.yml`，全 PR 必过）与 pre-commit（docs/ 变更时本地 commit 拦截）。校验项：

1. `docs/` 根目录不得出现 `changelog-*.md`（一律放 `docs/changelog/`）。
2. `docs/changelog/` 命名。
3. `docs/plans/` 与 `docs/plans/pending/` 命名（`archive/` 为历史冻结区，不校验）。
4. `docs/` 根目录 dated 文件/目录只保留当月，上月及更早应归档。
5. `docs/` 根目录无日期文档限常青白名单。
6. 仓库根 `.md` 限白名单（`AGENTS.md`、`CLAUDE.md`、`README.md`）。
7. `CLAUDE.md` 必须存在（至少仓库根）且只能是 `@./AGENTS.md` 指针。
8. 测试落位：backend 的 `test_*.py` 只允许在 `backend/tests/`；frontend `.test.*` 收 `frontend/tests/unit`、`frontend/src`，`.spec.*` 只允许 `frontend/tests/e2e`。放错目录收集不到 = 静默不跑、CI 假绿。
9. plan 头部 10 行内必须有执行状态声明。
10. `backend/docs` 只放常青笔记与 API 参考，日期前缀一次性产物判违例。
11. 服务器红线关键词唯一来源（非阻断 warning）。
12/13/16/17. 见脚本内 `TLDR_CUTOFF` / `PENDING_AGE_WARN_DAYS` / `BACKLOG_ENTRY_RE` / `EVIDENCE_CUTOFF` 常量注释。
14. 二进制禁区门禁：diff range 触及 `docker/sandbox/cache/` 或 `.baseline-m0/` 且无 `[binary-zone-ok]` 豁免 token → 阻断（需 `CONVENTION_BASE_SHA`/`CONVENTION_HEAD_SHA`；本地裸跑静默跳过）。
15. `AGENTS.md`「边界与禁区」↔ `.opencodereview/rule.json` 禁区集合相等（漂移 = AI 评审漏守或文档失声）。
18. plan 状态头唯一（双状态头 = 机器与人读到冲突信号）。
19. `AGENTS.md`「不可直推核心路径清单」↔ `scripts/check_main_push_paths.py` 的 `CORE_PATH_PATTERNS` 集合相等。

新增白名单或豁免须改脚本常量，不靠自觉。
