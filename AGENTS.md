# Project Conventions

> 本文件每次会话整份加载，只放**全局约定与红线**；细则、来历与批次记录进 `docs/`，正文只留「规则 + 一句原因」。

## 项目速览

- **产品**：SuperTrainerAgent——AI 课程内容智能生产平台（课程视频、PPT 课件、声音分身、研究报告、视觉设计等），基于 TrainerAI v2 与 DeerFlow 2.0 多 agent 框架。能力实况以代码为准：预置专家 agent 见 `backend/seed/agents/`，技能见 `skills/`；`README.md` 只作概览（见「文档治理」README 防腐约定）。
- **拓扑**：浏览器 → nginx 反代（`/api/*` → gateway，`/` → 页面）→ `frontend/` Next.js :3000 + `backend/` FastAPI gateway :8001 + 独立 worker 池（视频合成等重 IO）。
- **目录地图**：`backend/`（Python 3.12+；`app/` = 应用层，`packages/harness/deerflow/` = 可发布 agent 框架）、`frontend/`（Next.js + React + TS + Tailwind）、`docker/`（镜像与 compose）、`skills/`（agent 技能）、`video-templates/`（Remotion 模板）、`docs/`（一切文档）。
- **分层**：本文件只放全局约定与红线；碰 `backend/`、`frontend/` 时先读各自目录的 `AGENTS.md`。
- **不在范围内**：ViMax 已确认不在项目范围内——能力、计划、测试、部署都不给它排期；`backend/packages/vimax/` 仅作 vendored 依赖对待。**声音分身 / 音色工坊（voice_twin 的产品功能）同样不在范围内**（2026-12-09 用户确认，口径同 ViMax）；**核心功能只聚焦首页展示的六项卡片**（具体以首页为准）。不在范围内的是产品功能而非共享代码：`app/gateway/voice_twin/` 里的豆包 / 火山 TTS 客户端是视频链在线配音的基座，照常维护。

## 边界与禁区（勿手改，各附原因）

- `.env`、密钥、证书等机密文件——勿读取、勿复制、勿外发（含贴入回复/日志/测试夹具）；需要配置形态时参考 `.env.example`。
- `frontend/src/components/ui/`、`frontend/src/components/ai-elements/`——registry 生成物（Shadcn/MagicUI/AI SDK），手改会在下次生成/同步时被覆盖，且 ESLint 豁免无校验兜底；定制走 theme token / className / 上层封装组件。
- `skills/public/ppt-master/`——vendored 上游树，补丁必须在 `TRAINERAI_PATCHES.md` 登记；塞未登记文件会污染补丁语义，下次对上游重打补丁时静默丢失。
- `backend/packages/vimax/`——vendored 第三方，pre-commit lint 豁免区；改动走 vendored patch 口径。
- `docker/sandbox/cache/`——离线 chrome/字体包，公司服务器离线镜像构建的唯一来源，勿删勿换。CI 有机械门禁，刻意更新须 commit message 带 `[binary-zone-ok]`。
- `video-templates/course-standard/.baseline-m0/`——像素回归基线；只有刻意改版式时才随 diff-gallery 流程更新。CI 有机械门禁，刻意更新须 commit message 带 `[binary-zone-ok]`。
- `config.yaml` 结构性改动须同步 `config.example.yaml` 并递增 `config_version`（部署端 config 只读挂载，靠版本号触发升级提示）。

AI 评审规则镜像见 `.opencodereview/rule.json`，改禁区时同步。

## 完成定义（交付前自查）

- **本地门禁先装好**：`make install` 会装 pre-commit + pre-push 两阶段钩子。只装前一段时，pre-push 的 backend 快测 / frontend 测试+typecheck / 核心路径禁直推三道闸会**静默不跑**。自检 `ls .git/hooks | grep -v sample` 应见 `pre-commit` 与 `pre-push`；钩子未装时手动跑 `pre-commit run --files <改动文件>` 代替。
- **静态门禁**：根 `make check` = backend ruff + frontend eslint/tsc/prettier/knip/i18n + docs convention。
- **backend**：迭代中跑定向 + 相关回归，提交前 `cd backend && make test`（xdist 并行，约 2 分钟）全绿；需要串行排查时 `make test-serial`。
- **frontend**：`cd frontend && pnpm check` 过。
- **测试落位**（放错位置静默不跑、CI 假绿）：backend pytest 只放 `backend/tests/`（豁免 `backend/scripts/` live 探针、vendored vimax、`docker/production-worker/` 独立套件）；frontend vitest 收 `tests/unit`/`src` 的 `.test.*`、playwright 收 `tests/e2e`。
- **测试分层**（markers 权威声明见 `backend/pyproject.toml`）：`slow`（真实等待 >1s）/ `e2e`（跨多层真实管线）/ `integration`（跨进程边界，预留）/ `live`（打真实付费 API，须 `RUN_LIVE=1` 显式 opt-in，默认不跑）。
- **验证清单分两层**：实现级（签名/常量/路由断言，进 pytest/vitest 拦回归）+ 行为级（用户可感知行为的端到端断言）。**仅行为变更批次**必须含 ≥1 条行为级断言（纯重构/文档/配置批豁免，须在 plan 写明）；优先廉价探针（ffprobe 抽查、API 级断言），重型渲染允许延后为「生效验证（部署侧）」条目。
- **文档**：新建/移动文档跑 `python3 scripts/check_docs_convention.py`，并按「文档治理」落位。
- **批次收尾**：写 changelog（小修小改除外）；已执行计划在头部维护执行状态。
- **范围外问题**：回复里说明并登记 `docs/findings-backlog.md`，不顺手改。

## Git 约定

- commit message 沿用现有历史风格：`type(scope): 中文摘要`——type 常用 `feat/fix/docs/test/chore/refactor`，scope 取模块名（如 `uploads`、`skills/sandbox`），可省；一笔 commit 一个主题，摘要写明"做了什么、为什么"（参照 `git log --oneline`）。
- **PR 评审流（agent 自动执行，用户无需指定）**：AI Code Review（ai-review.yml）仅 PR 触发——直推 main 永远吃不到评审层。
  - **直推 main**：小修（单主题、≤5 文件、非跨 backend/frontend 层）与纯 docs 批次（评审对这类 diff 无增益，docs 与 `*.md` 本就 paths-ignore）。
  - **分支 + PR**：成批工作——plan 驱动批次、>5 文件、跨层改动、或动核心链路（provider 包裹链/中间件链/config schema/沙箱）。
  - **全自动流程**：建分支（`<主题>-kebab-case`）→ 逐笔 commit → push → `gh pr create`（标题 = 批次摘要，正文带 plan/changelog 链接；gh 调用须设 `GH_REPO` 防解析到 upstream）→ 等 AI 评审 + PR 侧 CI（后台完成通知驱动，不轮询）→ 读评审结论：无 `high` 发现且 CI 绿 → `gh pr merge --rebase`（保逐笔主题提交、保线性历史）并回报用户；有发现 → 按下方「评审轮次上限」处理。
  - **draft PR 作 WIP 通道**：成批工作先 `gh pr create --draft`——WIP 期间任意 push 零 CI 成本（测试 workflow 与 AI 评审均有 `draft == false` 守卫），自查绿后再 `gh pr ready` 一次性触发全矩阵（`ready_for_review` 已列进各 workflow 的 types）。不要在正式态 PR 上边修边推：一次 push 买一次完整矩阵，实测关键路径 ≈ E2E 8–10 分钟。小修一次成型的（≤2 commit）可直接开正式 PR。
  - **一轮一推**：评审发现攒齐后一次修完再推，不按条推；推送前先本地自查（`make check` + 定向测试 + 必要时 `/code-review`）。不要为每个 commit 推一次 PR 分支。实测轮数与墙钟近线性：1 轮 ≈ 6–7 分钟、2 轮 ≈ 60–70 分钟、5 轮 ≈ 175 分钟。
  - **评审轮次上限与分流**：AI 评审每轮对全量 PR diff 重审，发现非单调（同一问题换措辞复现、已婉拒项会再提），无限轮次没有收敛保证。上限 3 轮：第 3 轮起仅 `high` 必修；`medium` 二选一——成本低就顺手修，否则登记 `docs/findings-backlog.md` 并在 PR 留处置评论后合入；`low` 默认不修、批量记 backlog。处置必须留痕（PR 评论或 backlog 条目），不静默丢弃。
  - PR 流程只叠加评审层，**不豁免本地门禁**（推送前全量测试绿的完成定义不变）；用户明确要求直推时以用户为准。
- **不可直推核心路径清单**：命中以下路径的改动**必须**走分支 + PR + OCR，「≤5 文件小修直推」豁免不适用——文件数少 ≠ 风险小。清单 SoT = `scripts/check_main_push_paths.py` 的 `CORE_PATH_PATTERNS`（镜像一致性由 check 脚本校验项 19 兜底；本机 pre-push 拦截 + push 后 CI 报警的形态见本节「合入门补偿控制」条）：
  - `backend/app/**/auth*`、`backend/app/**/*_auth*`（鉴权/凭据，含 admin_auth 类后缀形态）
  - `backend/app/**/middleware*`、`backend/packages/harness/deerflow/**/middleware*`（中间件链）
  - `backend/app/**/provider*`（provider 包裹链）
  - `backend/app/**/video_gen*`（视频生成管线）
  - `config*.yaml`（config schema，限根目录）
  - `docker/`、`skills/`、`backend/seed/agents/`（镜像 / 技能与加载 / 预置 agent）
  - `scripts/check_docs_convention.py`、`.github/workflows/`、`AGENTS.md`（门禁与约定本身）
- **合入门补偿控制**：仓库现为 PUBLIC，免费套餐即可开 branch protection，但**当前未启用**，故仍按三层补偿执行：①本机 pre-push 拦截——推 main 且命中核心路径即拒（`scripts/check_main_push_paths.py`；`--no-verify` 可绕过、需自律）；②push 后 CI 报警兜底——`.github/workflows/main-push-guard.yml` 报告模式 + docs-convention/secret-scan 本就跑在 push main 上，红/警即回滚；③纪律——合入检查单与并行流 review-before-push（见「多 Agent 并行研发」）。若要启用 branch protection，须给小修直推留管理员绕过口子，否则「≤5 文件小修直推」失效。

## 多 Agent 并行研发

- **五步流**：规划侧集中定稿两份独立 plan（各含 allow/ban 三栏，路径重叠表为空才派发）→ 两执行 Agent 各自独立 worktree 按各自 plan 实现 → 规划侧集中审两路 diff（共享基座层加重）→ 审过后才授权 push/PR（走「Git 约定」PR 评审流）→ **串行合入** main（先合一路，另一路 rebase 新 main 后再合；禁止双 PR 同时抢 main）。
- **模式共存**：单任务与并行双 worktree 共存——日常小改/单 plan 仍走单执行者流；并行是可选加速，仅当两路路径可互斥时开启。
- **会话指引**：两 worktree = 两独立会话（同工具或跨工具均可）；禁止同一会话跨两个 worktree 写。
- **worktree 卫生**：同时 ≤2–3 个（只保留验收证据、不再写入的不计入）；`git worktree add ../SuperTrainerAgent-<主题> -b <主题>`；合入后 `git worktree remove` + 删远程分支；主 clone 恒停在 main，不在主 clone 上开执行会话。**删 worktree 前先清点被 git 忽略的证据目录**——`git worktree remove` 会连带删掉它们，需要保留的先归档或改名。
- **review-before-push**：执行侧默认不 push、不开 PR，只提交本地 commits；收尾打包说明（分支名、diff 统计、测试命令与结果、是否碰 config_version）交规划侧；规划侧 `git diff main...<branch>`（共享基座 path 加重审）通过后才授权 push/PR。
- **派发前提**：plan 状态机干净（唯一状态头，check 脚本校验项 18 兜底）+ allow/ban 三栏齐 + 路径重叠表为空，缺一禁止派发；执行中途发现必碰 ban-list → 停工回规划侧重写互斥，勿私自扩权；姐妹 PR 合入后在本 worktree rebase main，解冲突仍守 ban-list，冲突落入禁改文件 → 停并交规划侧。
- **硬性提醒**：worktree 只隔离工作目录与 index，**不**消除共享文件上的 merge/rebase 冲突；产品侧 DeerFlow「多 agent」≠ 本仓研发多 Agent 并行（勿拿 `backend/seed/agents/` 能力叙事当 SDLC 并行 SOP）；OpenSpec 非前置、不强制。

## 长命令执行规范

- **后台化阈值**：预计 >120s 的命令（全量测试、构建、渲染、镜像、部署、迁移）一律 `run_in_background: true` 启动；>600s 必须后台；<120s 且结果立即需要的照常前台。
- **后台启动后按场景续接**：(a) 有可并行工作 → 继续做，完成通知到达时处理结果；(b) 无可并行工作 → 结束本轮、由完成通知唤醒，并显式声明「等待任务 X（id）完成」；(c) 纯定时等待用后台**裸** `sleep N` 作定时器；(d) 禁止用前台 sleep 序列填充等待。
- **禁止跨工具调用轮询**（`sleep N; tail/grep/cat …` 形态）。判据：删掉该命令，任务照常完成、只是更晚看到结果 → 是轮询。单条命令内的有界循环、功能性 sleep（限速退避、等远端排空）不受此限。
- **前台行首 `sleep` 的机械拦截目前未启用**：仓库内有 `scripts/hooks/guard_sleep_poll.py`（PreToolUse 钩子），但本机 `.claude/settings.json` 被 .gitignore 忽略且尚未创建，用户级 settings 也没挂任何 hook——**所以这条目前全靠自律**。要启用：在本机 `.claude/settings.json` 注册一个 PreToolUse 指向该脚本。Kimi Code / Cursor 等不读 `.claude/` 的工具同样靠自律。
- **就绪探测**用单条有界命令且必须带失败语义（探测超时须非零退出，不得静默放行）：
  `for i in $(seq 1 60); do curl -sf -o /dev/null <URL> && { echo READY; exit 0; }; sleep 2; done; echo "NOT READY" >&2; exit 1`
  探针族：HTTP=`curl -sf` / TCP=`nc -z` / 容器=`docker inspect` 健康态 / DB=`pg_isready` / 文件=`[ -f path ]`。
- **后台任务的输入冻结**：后台任务运行期间不得修改其输入（被测代码、构建上下文、数据库）；并行启动的任务不得共享可变状态（端口、数据库、构建目录）。
- **孤儿兜底**：收尾声明完成前确认无在途后台任务；会话恢复时先巡检孤儿任务。

## 文档治理

命名与位置的机械口径由 `scripts/check_docs_convention.py` 兜底（CI 全 PR 必过 + docs/ 变更时 pre-commit 本地拦截）；新建/移动文档后跑一遍，违例即改。历次约定的来历、迁移记录与完整校验项清单见 `docs/README.md`「文档治理细则」。

- **plan**：`docs/plans/YYYY-MM-DD-<主题>-plan.md`（日期 = 定稿日，主题英文 kebab-case）。未执行/拆出部分放 `docs/plans/pending/`，归档放 `docs/plans/archive/`；pending 头部记「基准 commit」，执行时移回 `docs/plans/` 并标注执行日期与 changelog 链接。
- **changelog**：`docs/changelog/changelog-YYYY-MM-DD-<主题>.md`，一批次一份，主题与 plan 对齐。小修小改（单文件、测试绿、无部署注意项与移交遗留）可不写，以 commit message 为准。
- **必备要素**：plan 与 changelog 在状态头之后必须有 ≤5 行 **TL;DR**（做了什么/关键决策/影响面）；changelog 必须含「验收记录」节，每行 = `命令 → 实际输出关键行`——「测试绿了」与「需求满足了」之间要有可审计链路。两条都由 check 脚本按文件名日期约束新增件。
- **plan 勾选制**：改动清单每项 `- [ ]`，执行即勾。跨会话恢复进度的第一动作 = 读勾选状态，不重读全文推断。
- **findings backlog**：任务范围外的发现登记 `docs/findings-backlog.md`（`- [ ] YYYY-MM-DD 一句话 + 指针`），不让它只在回复里说一次即蒸发；plan 定稿前先查一遍。
- **grill 前置**：功能类 plan（新功能/新产品面）定稿前用 grilling 技能过一轮决策树拷问（会话里没装就先装），结论落进 plan 的「评审决策记录」节。豁免：事故修复、明确小改、纯文档/配置批。
- **并行派发**：用于并行的 plan 必须含 allow / ban / 共享基座触达三栏，路径重叠表为空才派发（流程见「多 Agent 并行研发」）。
- **docs/ 按月归档**：根目录只放常青文档与当月 dated 产物，**不得新建子目录**（白名单 = `archive/`、`changelog/`、`plans/` + 当月 dated 目录；临时素材放 `temp/`）。每月初把上月 dated 文件移入 `docs/archive/YYYY-MM/`（`python3 scripts/archive_docs.py`，默认 dry-run）；**每月第一个碰 docs 的 PR 需顺带完成上月归档**（有意设计，非 CI 抽风）。
- **README 防腐**：README 只写机制与概览——Agent/技能/模型/通道等易变名册的单一事实源是代码，改名册时无需同步 README，也不要把易变清单与批次注记写回 README。

## 服务器与部署

- **没有明确指令不部署；没有授权不跑付费调用**（含 live L1/L2/L3 真实 API）。未验证项必须列出，mock 不冒充实测。
- 通用部署方式见 `docs/personal-server-deployment-guide.md` 与 `docker/` 中的配置样例。测试服务器的现行部署/回退/排障记录在**仓库外**，部署前先读、部署后回写；仓库里的旧部署脚本可能是老流程。
- 本仓库公开开发，真实主机、账号、密钥、内部任务 ID、用户数据和运行数据库不得提交。内部运维手册与部署记录应保存在仓库外。

## Remotion 课程视频管线（remotion_course）

- **全链路独立**：`video_type="remotion_course"` 不套用 ai_image / ai_video 口径（解析/分镜/素材/版式各自一套），合成走独立 remotion-worker 池。旧 `video_type="remotion"` 是 chat-handoff 链路（agent 现写代码），语义不同，门控不得合并。
- **默认部署不启动 remotion-worker 与 ppt-converter**（compose 里是 `profiles: [legacy]`）。池不在时 create 直接 503，**重新长期启用前必须先给 `/recompose`、`/render`、`/still-preview` 补池探测**（这三个入口无保护）。
- **改模板必须重建 remotion-worker 镜像**（TEMPLATE_VERSION hash 防漂移）；品牌包单一事实源是 `brand_pack.py`，props 构建在 gateway，worker 只消费。
- 起停口径、素材路径前缀语义（用户素材 vs AI 产物）、解析双档、QC 与测试清单等全部细节 → `docs/remotion-course-pipeline.md`。

## 检索指引（先找对目录再 grep）

全局入口：`docs/README.md`（区域地图 + 常青文档索引 + 找什么去哪 + 领域词汇表）。

- **检索 docs/ 默认排除冷区**（`docs/archive/` 与 `docs/plans/archive/` 是历史冻结区，结论可能已被后续批次勘误，勿作现行依据）：grep 加 `--glob '!docs/archive/**' --glob '!docs/plans/archive/**'`；查"某批为什么这么做"才进冷区。
- 现行长期口径 → docs/ 根目录常青文档 + 本文件；产品能力概览 → `README.md`（名册类以代码为准）。
