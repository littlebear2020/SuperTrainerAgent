# Video-gen 帧稳定身份与单帧操作轮次协议（根治索引漂移与受理确认补丁链）

> **状态**：已执行（2026-12-08 定稿并当日执行；基准 commit `5522128e`；Task 0–6 全部勾选，各 PR 的 RED → GREEN → 变异与门禁记录见 changelog）。**执行结果**：六个 PR 依次 `gh pr merge --rebase` 合入 main——PR1a #99 → `690f28b0`、PR1b #100 → `f947ec79`、PR2 #101 → `23e9981c`、PR3 #102 → `f3a1134a`、PR4 #103 → `2ac2f9c5`、PR5 #104 → `0a659f07`；changelog：`docs/changelog/changelog-2026-12-08-video-gen-frame-identity-pr{1a,1b,2,3,4,5}.md`（收尾时本文件从 `docs/plans/pending/` 移入 `docs/plans/`，六份 changelog 状态头里的计划路径同步改过）。门禁汇总：backend `cd backend && make test` → 11241 passed, 108 skipped, 568 warnings in 147.20s (0:02:27)；frontend `pnpm check && pnpm test` → `pnpm check` 0 errors（120 warnings，与基线相同）、`pnpm test` 332 文件 / 2741 条全过；根 `make check` 通过；`python3 scripts/check_docs_convention.py` 通过——终态门禁跑在 PR5 合入后的 main 上；PR3–PR5 的全量 E2E 见各自 changelog。旧前端兼容判据：PR1a / PR1b / PR2 不改前端（前端树与基准逐哈希相同），各自在后端分支上本地跑了基准的旧前端套件全绿（单测 332 文件 / 2736 条，E2E 250 passed / 3 skipped）——该套件 mock 了全部后端 API，证明的是「前端不改照常自洽」，协议层面的兼容由后端响应契约用例承担（见各 changelog「旧前端套件」一节）。未验证边界：未部署、未调用付费 API、未跑 live；部署顺序与生效验证见 §5（后端先行；新前端在线时不能回退后端）；已知遗留与评审未修项登记在 `docs/findings-backlog.md`（2026-12-08 帧身份条目）。来源：`docs/plans/2026-12-04-video-gen-preview-round-and-task-guard-plan.md` §7 第 5 项与 `docs/plans/2026-12-07-video-gen-preview-round-hardening-plan.md` §10.1 / §10.12 推迟的「分镜稳定 ID」（两处都写「另立计划」，此前从未立项），加上 2026-12-08 复核的新发现（预览在途时增删帧 → 批量预览重复扣费、错误落到邻帧）。执行前先跑 `git diff 5522128e --stat -- backend/app/gateway/video_gen backend/app/gateway/routers/video_gen.py frontend/src/core/video-gen frontend/src/components/workspace/video-gen frontend/src/components/workspace/messages/storyboard-confirm-card.tsx frontend/tests/e2e/utils/mock-video-api.ts` 评估漂移。不部署、不调付费 API。**r2（2026-12-08，独立复核后修订）**：`ensure_frame_ids` 改为 updater 前后各跑一次（两处 updater 整表替换帧表，只补前面会写出 `id: null`）；明确保留提交点指纹复核、op_id 缺失按「继续」处理（D16 / D17）；PR1 拆成 PR1a（帧 id 基础设施，零行为变更）与 PR1b（按 id 受理）；GET 迁移补「已齐不写盘」断言；补拆帧 / 重解析两条回归用例。复核指出但经核实不成立的一条：`qc_repair` 写盘期间不可能有在途单帧操作（该行只处理 `qc_repair` 状态），真实窗口在草稿期拆帧，见 D17。**r3（2026-12-09 复核订正）**：本句原先写的「三个渲染入口预检都对在途预览 / 重生 409」不成立——在途**预览**三入口都有预检，在途**重生**只有 `/recompose` 与 `/re-render` 有，`/render`（`resume_draft` 接受 ready / failed）原先没有，已由 2026-12-09 复核批补上；`qc_repair` 的结论本身不受影响。
> **TL;DR**：把「这是哪一帧」「这是哪一轮」从推断改成显式标识——分镜帧加持久 `id`，单帧接口按请求头 `X-Frame-Id` 定位、后台写回按 id；预览 / 重生每轮带客户端生成的 `Idempotency-Key`（= 本轮 `op_id`）与服务端递增的 `round`，都写在帧上。
> 关键决策 = 前端判「是否本轮」只比对 op_id；响应丢失靠同一 key 自动重试（服务端去重、不重复扣费）。由此整套删除点击基线 / 受理闸门 / 确认期限 / 补读 / 帧漂移快照。后端先行，且对旧前端完全兼容。
> 影响面 = 后端 video_gen 路由与 service、分镜数据（新增帧字段、懒迁移）、前端分镜页 + 重生页 + 课程分镜页 + hooks + E2E mock；6 个串行 PR（后端起手拆 PR1a / PR1b）；不改 config / 数据库 / worker / 模板，不部署。

> **For agentic workers：** 用户授权后按 `superpowers:executing-plans` 逐 Task 实施，先用 `superpowers:using-git-worktrees` 建隔离工作区。PR1a → PR1b → PR2 → PR3 → PR4 → PR5 严格串行，每个 PR 基于前一个合入后的 main（代码路径重叠，不得提前分支）。每步 `- [ ]` 执行即勾。本地提交不等于授权部署。

**Goal：** 单帧预览、单帧重生、上传、编辑、删除在任何并发顺序下都只作用于用户点的那一帧；前端只把本轮的终态当结案；POST 响应丢失时既不重复扣费、也不误报未送达。这三条由标识保证，而不是靠时间戳和窗口推断。

**Architecture：** 后端给每帧分配持久 `id`，在锁内写入、整文件写盘与 GET 时懒迁移补齐。所有单帧接口在受理时按 `X-Frame-Id` 解析出帧，之后的在途登记、后台任务、提交、错误写回都按 id。每次开新一轮，在同一次锁内写入里给帧写 `<通道>_op_id` 与 `<通道>_round`；同一个 `Idempotency-Key` 重发返回 `replayed`，不派发。前端用一个纯函数 `decideOpStep` 按「帧 id + op_id 相等」判定，网络或 5xx 失败用同一个 key 重试。

**Tech Stack：** Python 3.12 / FastAPI / asyncio / pytest；Next.js 16 / React 19 / TypeScript / TanStack Query 5.90 / Vitest（node + dom）/ Playwright；不新增依赖（前端 op id 用已有的 `@/core/utils/uuid`）。

**来源与评审豁免：** 本批是缺陷根治，没有新产品面，按约定豁免 grill 前置。用户可感知的变更有四处，都写进各 PR 的 changelog：① 预览或重生在途时删除或插入其他帧，结果仍落到原帧并正常提示（修前：前端静默停止跟踪，后端可能把错误写到邻帧、批量预览重复生成）；② 刷新分镜页后，仍在生成的预览会被接回，完成时提示（修前只有重生页这么做）；③ 网络或 5xx 失败时自动重试 3 次（约 7 秒），全部失败才提示，提示文案改为「未能确认是否已提交」；④ 在过期页面上编辑、删除、上传、重排已经变化的帧，返回「该镜已被删除或位置已变化，请刷新后重试」，不再改到别的帧上。

## 1. 根因与证据

| # | 现象 | 根因 | 证据（基准 `5522128e`） |
|---|---|---|---|
| 1 | 批量预览排队中的帧，遇到前面的帧被删后改去处理挪过来的邻帧：邻帧已有图也会重新生成（重复扣费、覆盖原图） | 后台拿到并发名额后按**序号**重读帧，只复查「存在 / 提示词非空 / 非上传」 | `service.py:4787`（`_generate_frame_preview` 信号量内按 `frame_index` 重读）；`routers/video_gen.py:2814` `_preview_all_bg` 派发时按 index 快照 |
| 2 | 在途单帧预览遇到前面的帧被删：提交时指纹不符而让位，付费图丢弃，「本次预览未应用」写到**邻帧**；原帧的 running 滞留到 10 分钟折算；点邻帧预览会挂到这一轮上 | 提交、写错误、在途登记都按 index | `service.py:4922` `_write_preview_error`、`:4857` 提交 updater、`routers/video_gen.py:55` `_preview_inflight` 键 |
| 3 | 上传与删帧并发：上传落到别的帧，没有任何复核 | 上传提交按**列表下标** `frames[_frame_index]` | `routers/video_gen.py:3402` `upload_frame_visual` 的 `_visual_updater` |
| 4 | 过期页面（另一个标签页删过帧）上编辑、删除、重排：改到或删掉别的帧 | 单帧接口只认路径里的 index | PUT `:1905`、DELETE `:2136`、重排 `:3640`、dismiss `:3241`、regenerate_prompt `:2164` |
| 5 | 前端 11-30 至 12-07 共 31 个 fix/refactor 提交、4 批，一直在补「这一次终态是不是本轮」 | 本轮身份只在 202 响应里，而响应会慢、会丢、会是 `already_running`，前端只能靠时间戳、点击基线、闸门、期限、补读来反推 | `video-gen-storyboard.tsx` / `video-gen-detail.tsx` 共 17 个跟踪 ref；`roundSettle.ts`；`regenTrack.ts` 的 `AcceptGate` 一族 |
| 6 | 前端按 index 跟踪，增删帧后只能用「帧数 + 旁白 + 画面描述」猜是不是同一帧，两个方向都会误判 | 没有帧身份 | `previewAll.ts` `hasFrameDrifted`（backlog「反向误判」「重排串帧」两条） |

**保留的不变量（本计划依赖、Task 1b 用测试钉住）：** 增删帧与重排只在 draft 允许，单帧重生只在 ready / failed 允许；任务一旦渲染就不会回到 draft（置 draft 的只有草稿生成：`service.py:3017` 与 `_shared/task_framework/service.py:912`，QC 修复会把 `auto_render` 置 True，`service.py:2420/2459`）。在此之上，Task 1 再给增删 / 重排加一道「同任务有重生在途 → 409」，不依赖状态推理。

## 2. 决策表

| # | 决策 | 结论 | 理由 |
|---|---|---|---|
| D1 | 帧身份 | `StoryboardFrame.id: str \| None = None`（数据类字段，整文件写回不丢），值为 `uuid4().hex`。分配点：① `_update_storyboard` **调 updater 之前和之后各跑一次** `ensure_frame_ids`——之后那次是必需的：有两个 updater **整表替换** `data["frames"]`，新帧用 `StoryboardFrame(...)` 现造、不带 id，`asdict` 会落 `"id": null` 把前一次的补丁覆盖掉（`service.py:3808` 拆帧 `_persist`、`routers/video_gen.py:2405` 课程重解析 `_updater`）；② 6 处整文件写盘（`service.py:2412/2457/3435/3500/4402/5918`）统一改走 `write_storyboard_file`；③ GET 懒迁移（D2）。重复 id 和空 id 由 `ensure_frame_ids` 重新分配，靠前的那帧保留原 id；拆帧子帧与重解析帧拿到**新** id（不继承父帧——内容已变，在途预览按 id 找不到帧即静默收口，不会写错帧） | 不做全量离线迁移（会碰全部用户数据）；不用 `default_factory`——未落盘的对象不该凭空有身份，测试快照也要确定性。只补「调用前」会在拆帧 / 重解析两条路径上写出 `id: null`，前端所有单帧操作都会退化成「分镜正在更新」 |
| D2 | GET 懒迁移的条件 | 只有在「任务状态 ∈ draft / ready / failed 且 `_task_level_pipeline_active` 为假」时才经 `_update_storyboard` 补 id；其余状态原样返回（可能缺 id） | composing 期 worker 持租约直接改写 storyboard.json（`docker/production-worker/pipelines/video_gen_ai_visual.py:_persist_local_visual`），网关此时写盘会丢更新。这些状态下单帧操作本来就会被状态闸 409 |
| D3 | 单帧接口寻址 | 新增可选请求头 `X-Frame-Id`，覆盖 PUT 帧、DELETE 帧、重排（被移动的那帧）、regenerate_prompt、preview、regenerate、dismiss、upload-visual。带头 → 按 id 定位，路径 index 只用于日志和旧客户端；找不到 → 409，detail 固定为「该镜已被删除或位置已变化，请刷新后重试」；不带头 → 按 index（旧客户端）。插帧（POST frames）仍按位置，不加头 | 请求头对 JSON / multipart / DELETE 一视同仁，不用改任何请求体模型。已实测 FastAPI `Header()` 在这三种形态下都能读到；nginx 配置不剥离带连字符的请求头。插入位置偏一格无害、用户可见 |
| D4 | 受理之后一律按 id | 在途登记的键改为 `(task_id, frame_id)`，值改为 `InflightOp`。预览后台（单帧 + 批量）、提交、错误写回、过期重置、`already_running` 读时间戳，全部按 id 找帧。帧在途中被删 → 不写任何状态，删除本次产物。重生后台的内部逻辑（音频拼接、`pending_regen_frames`、`dirty_frames`、文件名）继续按 index，依据是 §1 的不变量，再加上 Task 1 新增的「重生在途时增删 / 重排 409」 | 改动集中在受理和写回两端；重生内部换 id 没有收益 |
| D5 | 轮次身份 | 帧上按通道记 `<ch>_op_id` 和 `<ch>_round`（从 1 起递增），重生另记 `regen_mode`。开新一轮 = 在同一次锁内写入里 `round = 旧值 + 1` 并写 op_id：单帧操作在写 running 时开轮；批量预览不写 running，在终态写入时开轮；批量配音在逐帧写 running 时开轮。**终态写入的守卫是三重的**：帧 id 仍存在 + （帧上 op_id 缺失，或等于本轮）+ 提交点指纹复核通过（D16）。op_id **缺失按「未知、继续」处理**，不按「不符」——整文件写盘会把这几个原始键抹掉（见 D17），按不符处理会让付费结果被静默丢弃 | 相等比对取代时间戳比大小；round 只用来区分「旧数据」和「被更新的一轮取代」；缺 key 继续 = 与今天的行为逐字一致（今天没有 key 可比，只有指纹） |
| D6 | op id 来源 | 客户端点击时用 `@/core/utils/uuid` 生成，经 `Idempotency-Key` 发送；缺省时（旧客户端、批量预览、批量配音）由服务端生成 `uuid4().hex`。服务端只接受 `^[A-Za-z0-9-]{1,64}$`，否则 400 | 不用 `crypto.randomUUID`：只在安全上下文可用，HTTP 部署下是 undefined（`sanitize-markdown.ts:178` 踩过） |
| D7 | 幂等重放 | 同一个 key 重发 → 不开新轮、不派发、不扣费，返回 `status="replayed"` 加本轮 op_id / round。判定条件：在途条目的 op_id == key，或 key ∈ 条目的 `aliases`；或者没有在途、但帧上 `<ch>_op_id == key`。**已知边界**：一个「加入他人在途轮次」（already_running）的请求响应丢失，且那一轮在重试到达前已经结束 → 当作新请求开新轮。aliases 只存在内存里、随轮次结束丢弃；重试窗口约 7 秒，而一轮生成要十几秒以上，两者同时命中的概率很低 | 不为这个边界把 aliases 落盘 |
| D8 | already_running | 返回该轮的 op_id 与 round（批量排队尚未开轮时 round 为 `null`），并把请求的 key 记进条目 aliases；客户端改盯该轮 op_id | 取代 `already_running + started_at=null` 的退化路径（12-07 计划 §1.2 第 5 行） |
| D9 | 响应丢失 | 客户端对非 4xx 失败（网络 / 5xx）用同一个 key 自动重试 3 次，间隔 1s / 2s / 4s（TanStack `retry` / `retryDelay`；重试器以同一份 variables 调用 `mutationFn`，已核 query-core 5.90.20 `mutation.js`）。全部失败 → 释放 + 提示「网络异常，未能确认是否已提交」；若服务端其实已受理，轮询看到该帧 running 时按 D11 接回。删除：10 秒确认期限、30 秒硬上限、补读限频、点击基线、受理闸门 | 「是否已受理」由服务端去重回答，前端不再猜 |
| D10 | 客户端判定 | 单一纯函数 `decideOpStep`，规则见 §3.5。数据未加载（占位响应 / 查询停用）时只等、不收口，5 分钟超时照常计（两页统一）。超时后：预览释放并提示，重生提示后继续跟到终态（同现状） | 关掉 backlog「两页未加载口径不一」；不再有两份阶梯 |
| D11 | 接回 | 帧上 `<ch>_state == "running"`、有 op_id、本地未跟踪 → 按帧上的 op_id / round 跟踪，转圈、终态提示与本地发起的一致。分镜页新增这一能力；重生页把现有「首见 running」改为按 op_id 接回。批量配音进行中仍不接回（音频设置区 watcher 负责，现状）；没有 op_id 的 running（部署前旧后端遗留）不接回，由服务端 10 分钟折算收口。轮询条件加入「有可接回的 running 帧」 | D9 的「全部失败但服务端已受理」靠这一条收尾，同时补上刷新页面后丢跟踪 |
| D12 | 「画面已更新」判据 | `regen_mode !== "audio_only" && visual_committed === true`（视觉模式开轮时会把 `visual_committed` 置 false，`routers/video_gen.py` regenerate 写 running 处）。删除 committedStart / clickCommitted 记账。帧缺 `regen_mode`（部署前开的轮）→ 文案「重新生成完成」、不刷新缩略图 | 模式由服务端随轮次写在帧上，不用前端推断 |
| D13 | 不再兼容旧后端 | 前端删掉「旧后端无状态机」指纹腿（`isLegacyBackendPreviewUpdate`、`frameVisualFingerprint`、`legacyBackendHintShownRef`）。部署时后端先行；PR1a / PR1b / PR2 对旧前端完全兼容（仍写 `*_state_at`，响应仍带 `started_at`） | 新前端依赖新协议，兼容腿成了死代码 |
| D14 | 在途期间是否禁止增删帧 | 不禁止（沿用 12-04 D5 的体验结论）。有了 id 后已经不需要禁止 | — |
| D16 | 提交点指纹复核是否保留 | **保留** `_preview_commit_fingerprint` 的提交点复核（输入组 + 视觉组，`service.py:524`）。它的职责从「定位哪一帧」收窄为「这一帧在生成期间被改过」：输入组变了 → `PREVIEW_SUPERSEDED_INPUT_MESSAGE`；视觉组变了（上传替换、别的操作换图）→ `PREVIEW_SUPERSEDED_VISUAL_MESSAGE`。按 id 定位取代的是它原来的 index 语义，不是它本身 | 删掉它会让「预览在途时用户对同帧上传」的图被预览结果覆盖——视觉组含 `local_visual_path` / `visual_url` / `visual_type`，上传三者全改；`test_frame_preview_writeback_isolation.py:223` 已钉住「上传结果保留、文案为『画面已被其他操作更新』」。有它兜底，上传**不需要**清 op_id（P1-1 的顾虑由此消解，而不是靠新增一套失效规则） |
| D17 | 整文件写盘与在途单帧操作 | 已核实的窗口只有一个：**草稿期音频合成的拆帧**（`service.py:3808`，经 `_synthesize_audio_locked` 调用，由 `_generate_draft_audio` 以裸 `create_task` 起，不登记 `_active_tasks`）——任务仍是 draft，单帧预览可以同时在途，而 `data["frames"] = [asdict(f) ...]` 会抹掉 `preview_op_id` / `preview_round`。靠 D5「缺失即继续」+ D16 指纹复核收口：本轮结果照常提交（与今天一致），输入已变则按 superseded 落错误。`qc_repair` / 重解析 / 渲染写盘不在该窗口内：`qc_repair` 行只处理 `qc_repair` 状态（该状态下预览 / 重生入口 409）；三个渲染入口对在途**预览**都有预检，对在途**重生**只有 `/recompose` 与 `/re-render` 有——`/render` 原先缺，2026-12-09 复核批补上 | 不新增跨阶段互斥机制；该窗口在 backlog 登记（与「`to_dict()` 丢原始键」同一议题），等 raw-merge 方案 |
| D15 | 原样保留 | 单 Gateway 进程前提（在途登记在进程内）；index 作为顺序；点击时的乐观清空（只为显示，不再参与判定）；静帧预览（按内容 `cache_key` 寻址，没有这个问题）；缩略图版本号按 index（重生只在 ready / failed，没有重排） | — |

**明确不做：** 在途登记外置到 DB 或缓存（多进程部署）；整文件写回在锁外、以及「整文件写盘保留原始键」的 raw-merge helper（由 pending 代际计划 `2026-11-24-video-operation-generation-plan.md` 与 backlog 分别处理，与本计划互补、同一模式，但改的是任务级入口；两者不要并行执行）；插帧按 id 定位；离线全量迁移；**上传时清 op_id**（D16 的指纹复核已覆盖，加规则反而增加一处状态）；aliases 落盘；新增 CI workflow 或安全规则。

## 3. 协议规格（各 Task 共同遵守，字段名、头名、文案逐字使用）

### 3.1 帧字段（storyboard.json 原始帧，GET 原样返回）

| 字段 | 类型 | 写入方 | 说明 |
|---|---|---|---|
| `id` | `str`（32 位十六进制） | `ensure_frame_ids` | 帧的稳定身份；也是数据类字段 |
| `preview_op_id` / `preview_round` | `str` / `int` | 预览开轮（D5） | 原始键（与 `preview_state` 同类） |
| `regen_op_id` / `regen_round` / `regen_mode` | `str` / `int` / `"all" \| "audio_only" \| "visual_only"` | 重生开轮（含批量配音，mode 记 `audio_only`） | 原始键 |

既有的 `preview_state` / `preview_state_at` / `preview_error`、`regen_state` / `regen_state_at` / `regen_error` / `regen_failed_stage` / `visual_committed` 语义不变。GET 折算（`fold_stale_running_states`）、过期重置（`_expire_stale_running_state`）、dismiss、上传、批量清错**都不改** op_id / round / mode。

### 3.2 请求头

| 头 | 接口 | 缺省时 |
|---|---|---|
| `X-Frame-Id` | PUT `/storyboard/frames/{i}`、DELETE `/storyboard/frames/{i}`、PUT `/storyboard/reorder`（被移动的帧）、POST `…/regenerate_prompt`、POST `…/preview`、POST `…/regenerate`、POST `…/regenerate/dismiss`、POST `…/upload-visual` | 按路径 index（旧客户端） |
| `Idempotency-Key` | POST `…/preview`、POST `…/regenerate` | 服务端生成 op id；不做重放判定 |

### 3.3 202 响应（预览与重生）

`{"status": "started" | "already_running" | "replayed", "op_id": str, "round": int | null, "started_at": str | null}`；重生另带 `"mode"`（`started` 必带；其余从条目或帧上的 `regen_mode` 读出，读不到则省略）。`started_at` 继续保留给旧前端。

### 3.4 服务端受理顺序（预览；重生同构，另外保留现有的 stage 覆盖检查和视觉互斥）

1. 状态闸（现状）；`key = parse_idempotency_key(header)`，不合法 → 400 `"Invalid Idempotency-Key"`。
2. `raw = await svc._frame_ids_ready(task_dir)`，然后 `frame = resolve_frame(raw, frame_index, x_frame_id)`（找不到 → 409，detail 用 D3 的固定文案）。既有的可预览 / 上传守卫按 `frame["index"]` 调用。
3. 查 `entry = registry.get((task_id, frame["id"]))`。若是正在受理的占位 → 按现状 `await` 它；占位以 `None` 落定 → 当作没有条目。
4. 有条目：`key` 等于条目 op_id 或在 aliases 里 → `replayed`；否则把 `key`（有的话）加进 aliases → `already_running`（op_id / round 取自条目）。
5. 没有条目、`key` 非空，且帧上 `<ch>_op_id == key` → `replayed`（round 取帧上的值）。
6. 互斥检查（现状）→ `setdefault` 登记 `InflightOp(starting=占位)` → `await` 过期重置 → 开轮写 running（`begin_round`）→ 占位以 `RoundStart` 落定 → 派发后台任务 → `started`。第 3 步到登记之间不得有 await（现状约束不变）。

**终态写入守卫（三个分支共用，按此顺序）：** ① 按 id 在盘上找不到该帧 → 不写任何状态，删本轮产物，记日志；② 帧上 `<ch>_op_id` 存在且不等于本轮 op_id → 不写（被更新的一轮取代），记日志；**缺失 → 继续**（D5 / D17）；③ 预览的提交点指纹复核（D16）不过 → 不写视觉三字段，按 superseded 落 `error` 终态与文案。重生没有指纹复核，只走 ①②（它与上传、编辑的互斥由入口 409 与 `visual_committed` 承担，现状不变）。

### 3.5 客户端判定 `decideOpStep(op, view, ctx)`（按顺序取第一条命中）

| 条件 | 动作 |
|---|---|
| `!ctx.loaded` 且 `op.awaiting` 且已超 5 分钟 | `timeout` |
| `!ctx.loaded` | `wait` |
| `view === null`（已加载但没有该 id 的帧） | `gone`（静默收口） |
| `view.opId === op.opId` 且 `view.state ∈ {done, error}` | `resolved` |
| `view.opId === op.opId` 且 `view.state === "running"` 且 `op.round === null` | `adopt`（采纳 `view.round`） |
| `view.opId === op.opId` 且 `view.state === null` | `gone`（状态被放弃重生 / 上传 / 整文件写回清空） |
| `view.opId !== op.opId` 且 `op.round !== null` 且 `view.round !== null` 且 `view.round > op.round` | `superseded`（静默收口） |
| `op.awaiting` 且已超 5 分钟 | `timeout` |
| 其余 | `wait` |

## 4. 批次、路径与执行约定

| 批次 | 分支 | 允许路径 | 禁改 | 依赖 |
|---|---|---|---|---|
| **PR1a** 后端·帧 id 基础设施 | `video-gen-frame-identity-pr1a` | `backend/app/gateway/video_gen/storyboard.py`、`service.py`（仅 `_update_storyboard` 与 6 处整文件写盘）、`routers/video_gen.py`（仅 GET 懒迁移）；`backend/tests/`（新增 + 受新字段影响的既有断言）；PR1a changelog | 前端、worker、config、模板、`ai_image.py` / `ai_video.py`；**零行为变更**（唯一可观察差异是 JSON 多一个 `id` 字段） | 无 |
| **PR1b** 后端·按 id 受理与写回 | `video-gen-frame-identity-pr1b` | 同 PR1a 的 `service.py` / `routers/video_gen.py`（在途登记、`X-Frame-Id`、提交与错误写回）；`backend/tests/`（含 27 个受签名变更影响的既有用例）；PR1b changelog | 前端、worker、config、模板；不得改 PR1a 已定的 id 分配语义 | PR1a 合入 |
| **PR2** 后端·轮次协议 | `video-gen-frame-identity-pr2` | 同 PR1b + 新建 `backend/app/gateway/video_gen/frame_rounds.py` + `backend/docs/VIDEO_GEN_NOTES.md`（新增一节）；PR2 changelog | 同 PR1b | PR1b 合入 |
| **PR3** 前端·单帧请求带身份 | `video-gen-frame-identity-pr3` | `frontend/src/core/video-gen/{types.ts,api.ts,hooks.ts}`；调用点 `video-gen-storyboard.tsx`、`video-gen-frame-ops-panel.tsx`、`remotion-course-storyboard.tsx`、`remotion-course-asset-area.tsx`、`remotion-course-frame-ops.tsx`、`messages/storyboard-confirm-card.tsx`；`frontend/tests/`；PR3 changelog | 后端；预览 / 重生的判定逻辑（留给 PR4 / PR5） | PR2 合入 |
| **PR4** 前端·预览通道 | `video-gen-frame-identity-pr4` | 新建 `frontend/src/core/video-gen/frameOps.ts`；`api.ts`、`hooks.ts`、`usePreviewTracker.ts`、`previewAll.ts`、`video-gen-storyboard.tsx`；`frontend/tests/`（含 `e2e/utils/mock-video-api.ts`）；PR4 changelog | 后端；重生页 / 课程页的判定 | PR3 合入 |
| **PR5** 前端·重生通道 + 删除旧机制 | `video-gen-frame-identity-pr5` | `api.ts`、`hooks.ts`、`regenTrack.ts`、`previewAll.ts`、删除 `roundSettle.ts`；`video-gen-detail.tsx`、`remotion-course-storyboard.tsx`、三个透传组件；`frontend/tests/`；`docs/FRONTEND_MODULE_NOTES.md`（一节）；PR5 changelog | 后端 | PR4 合入 |
| **C** 收尾 | main 直推（纯 docs） | 本计划、`docs/findings-backlog.md` | 任何代码 | PR5 合入 |

- **PR 形态**：每个 PR 先 `gh pr create --draft`（`GH_REPO` 须设），本地自查绿后 `gh pr ready` 触发全矩阵；一轮评审的发现攒齐了一次推送。评审轮次上限 3 轮，第 3 轮起只有 `high` 必修，`medium` 视成本修或登记 backlog，`low` 批量登记；处置必须留痕（PR 评论或 backlog）。合入条件 = 无 `high` 且 CI 绿 → `gh pr merge --rebase`。若 `gh pr merge` 被拒，停在「PR CLEAN + 交接顺序」，交给用户合入。
- **编辑归属**：每个 PR 只勾自己 Task 的框；backlog 行与本计划状态头只在 Task 6（C）里改。
- **changelog**：`docs/changelog/changelog-<执行日>-video-gen-frame-identity-pr1.md` … `-pr5.md`，每份含 TL;DR、RED 清单、变异记录、验收记录（`命令 → 关键输出行`）、未验证边界。

## Global Constraints

- 不部署、不调付费 API、不跑 live 套件；测试里的 Provider 一律用桩（计数 `generate_image` 调用）。
- 单 Gateway 进程前提（`GATEWAY_WORKERS=1`）不变。
- 不改 `config.yaml` / schema / 数据库 / alembic / production-worker / Remotion 模板 / skills / `components/ui` / `components/ai-elements`。
- §3 的字段名、头名、响应字段、409 文案逐字使用。
- **旧前端兼容**：PR1a、PR1b、PR2 合入后，基准 `5522128e` 的前端不改一行也照常工作。证据 = 这三个 PR 的 CI 中前端 dom 与 E2E 全绿（它们都不改前端）。
- 测试落位：backend 只放 `backend/tests/`；前端纯逻辑 `tests/unit/**.test.ts`（node），组件 / hook `**.dom.test.tsx`（dom），E2E 放 `tests/e2e/`。
- 完成定义：backend `cd backend && make test` 全绿（后台跑）；frontend `cd frontend && pnpm check && pnpm test`；根目录 `make check`；文档 `python3 scripts/check_docs_convention.py`；涉及前端的 PR 后台跑 `pnpm test:e2e`。

## Review Focus

1. **旧分镜（无 id）在 composing 期被打开**：GET 不得写盘，页面不崩；点单帧操作按钮时提示「分镜正在更新，请稍后再试」，不发请求 → Task 1a `test_get_storyboard_does_not_write_while_composing` + Task 4 dom「帧缺 id」用例。
2. **两个标签页**：A 正在预览帧 5，B 删掉帧 2 → A 的结果落在原来那帧（现在是第 4 镜），A 提示「分镜 4 画面已更新」，邻帧没有错误 → Task 1b `test_inflight_preview_survives_earlier_frame_delete` + Task 4 E2E。
3. **代理返回 504 但服务端已受理**：重试命中 `replayed`，Provider 只被调用一次 → Task 2 `test_replay_while_in_flight_returns_replayed_without_second_dispatch` + Task 4 dom S3。
4. **部署瞬间遗留的、没有 op_id 的 running 帧**：不接回、不提示，10 分钟后由服务端折算 → Task 4 / Task 5 dom「legacy running 不接回」。
5. **批量配音进行中点某帧重生**（已登记、未开轮）：返回 `already_running`、round 为 null；该帧轮到并结束后，这次点击按该轮结案，文案「配音已更新」 → Task 2 `test_batch_audio_join_returns_batch_op_id` + Task 5 dom S14。
6. **预览在途时对同帧上传**：上传的图必须保留，预览不得覆盖，提示「画面已被其他操作更新，本次预览未应用」 → Task 1b `test_upload_during_preview_is_not_overwritten` + 既有 `test_frame_preview_writeback_isolation.py`。
7. **草稿期拆帧写盘与在途预览撞车**：预览结果照常提交或按 superseded 收口，不得因为 op 键被抹掉而静默丢弃 → Task 1b `test_preview_terminal_write_proceeds_when_op_key_missing`。


---

## Task 0：准备

- [x] **Step 1：计划入库。** 本文件在主 clone 中未跟踪：以 `docs(plans): 帧稳定身份与单帧操作轮次协议计划入库（未执行）` 直推 main（纯 docs，允许直推），让所有批次分支都包含它。
- [x] **Step 2：漂移复核。** 跑状态头里的 `git diff 5522128e --stat …`；有改动就逐个比对 §1 证据的行号，订正后再开工（订正写进 PR1a changelog「与计划的偏差」）。
- [x] **Step 3：工作区。** `git worktree add ../SuperTrainerAgent-frame-identity -b video-gen-frame-identity-pr1 origin/main`；在 worktree 里 `make install`；`ls .git/hooks | grep -v sample`（worktree 共享主仓 hooks 目录）应能看到 `pre-commit` 和 `pre-push`。backend 用 `uv sync --frozen`，不要复用主 clone 的 venv。

## Task 1a（PR1a，后端）：帧稳定 id 基础设施（零行为变更）

**Files：** 改 `backend/app/gateway/video_gen/storyboard.py`、`service.py`（仅 `_update_storyboard` 与 6 处整文件写盘）、`backend/app/gateway/routers/video_gen.py`（仅 GET 懒迁移）；新建 `backend/tests/test_frame_identity.py`；改受新字段影响的既有断言（手写的「完整 frame dict」相等断言补 `"id"` 键，不放宽）。

**Interfaces（Produces）：**
- `storyboard.py`：`StoryboardFrame.id: str | None = None`；`new_frame_id() -> str`；`ensure_frame_ids(data: dict) -> bool`（原地补齐并返回是否有改动）；`find_frame_by_id(data: dict, frame_id: str) -> dict | None`；`write_storyboard_file(path: Path, storyboard: Storyboard) -> None`（`to_dict` → `ensure_frame_ids` → 与现状相同的 `json.dumps(…, ensure_ascii=False, indent=2)` 写入）。
- `service.py`：`_update_storyboard` 在 updater **前后各调一次** `ensure_frame_ids`；`async _frame_ids_ready(self, task_dir: Path) -> dict | None`（文件不存在返回 None；缺 id 时经 `_update_storyboard` 补齐后重读，已齐时**不写盘**）。

**Slice 1a：id 基础**
- [x] **Step 1（RED）** `test_frame_identity.py`：
  - `test_ensure_frame_ids_assigns_unique_and_is_idempotent`：3 个无 id 的帧 → 返回 True，得到 3 个互不相同、匹配 `^[0-9a-f]{32}$` 的 id；再调一次返回 False，id 不变。
  - `test_ensure_frame_ids_reassigns_duplicates_and_null`：`[{"id":"a"},{"id":"a"},{"id":None}]` → 第 1 个仍为 `"a"`，后两个是新的且互不相同。
  - `test_storyboard_roundtrip_preserves_id`：`Storyboard.from_dict(raw).to_dict()["frames"][0]["id"] == raw` 里的 id。
  - `test_write_storyboard_file_assigns_missing_ids`：写出的文件里每帧都有 id。
  - `test_update_storyboard_migrates_ids_before_updater`：updater 内部读到的每帧都已有 id。
  - `test_update_storyboard_assigns_ids_after_wholesale_replacement`：updater 把 `data["frames"]` 整表换成 `[asdict(StoryboardFrame(index=0, narration=""))]` → 写出的 JSON 里 `id` 是 32 位十六进制，**不是 null**。
  - `test_split_frames_persist_non_null_ids`：构造带超长旁白的 1 帧分镜，走 `_split_long_narration_frames` 落盘 → 每帧 `id` 非空、互不相同，且与拆分前的帧 id 不重复（子帧拿新 id）。
  - `test_reparse_course_storyboard_persists_non_null_ids`：走课程重解析的 `_updater` 落盘 → 每帧 `id` 非空、互不相同。
- [x] **Step 2** 实现 D1；6 处整文件写盘改调 `write_storyboard_file`。
- [x] **Step 3（GREEN）** `cd backend && PYTHONPATH=. uv run pytest tests/test_frame_identity.py -q` 全过；提交 `feat(video-gen): 分镜帧加稳定 id，锁内写入与整文件写盘统一补齐`。

**Slice 1b：GET 懒迁移**
- [x] **Step 4（RED）** 同文件：
  - `test_get_storyboard_migrates_ids_once_in_draft`：盘上是无 id 的旧分镜，连续 GET 两次 → 两次返回的 id 相同，且盘上已有 id。
  - `test_get_storyboard_does_not_write_when_ids_complete`：帧已有 id → GET 不触发 `_update_storyboard`（monkeypatch 计数 == 0），文件 mtime 不变。
  - `test_get_storyboard_does_not_write_while_composing`：任务 composing → 文件字节不变，返回的帧没有 `id` 键。
- [x] **Step 5** 按 D2 实现；GREEN；提交 `feat(video-gen): GET 分镜在可编辑态懒迁移帧 id，渲染期只读且已齐不写盘`。
- [x] **Step 6 门禁 + PR**：后台 `make test`；`make check`；PR1a changelog；draft → ready → 评审 → 合入。

## Task 1b（PR1b，后端）：按 id 受理与写回

**Files：** 改 `service.py`、`backend/app/gateway/routers/video_gen.py`；新建 `backend/tests/test_frame_id_addressing.py`、`test_preview_frame_identity.py`、`test_regen_frame_identity.py`；改受签名变更影响的既有用例（`grep -l "_preview_inflight\|_regen_inflight\|_regen_visual_inflight\|_set_preview_state\|_set_regen_state\|_write_preview_error\|_generate_frame_preview\|_preview_all_bg" backend/tests/*.py`，基准时为 27 个文件）。

**Interfaces（Consumes Task 1a；Produces）：**
- `service.py`：`_set_preview_state(task_id, frame_id, user_id, state, error=None, *, op_id) -> str`；`_write_preview_error(task_id, frame_id, user_id, exc, *, op_id)`；`_expire_stale_running_state(task_id, frame_id, user_id, *, state_key, error_key, message)`；`_set_regen_state(task_dir, frame_id, state, error=None, *, stage=None, visual_committed=None, op_id) -> str`；`_generate_frame_preview(task_id, frame_id, user_id, *, op_id) -> str | None`；`_delete_frame(task_id, user_id, index, *, frame_id: str | None = None)`（带 frame_id 时按 id 删，找不到抛 `FrameGoneError`）；`regenerate_all_audio(task_id, user_id, op_ids: dict[str, str])`（键为 frame id）。`class FrameGoneError(LookupError)`。
- `routers/video_gen.py`：`@dataclass(eq=False) class InflightOp: frame_id: str; frame_index: int; op_id: str; starting: _RegenStarting | None = None; task: asyncio.Task | None = None`；`_preview_inflight` / `_regen_inflight: dict[tuple[str, str], InflightOp]`，`_regen_visual_inflight: set[tuple[str, str]]`；`resolve_frame(data: dict, frame_index: int, frame_id: str | None) -> dict`（失败抛 `HTTPException(409, "该镜已被删除或位置已变化，请刷新后重试")`；不带 id 且越界抛 400）；`_preview_frame_bg(svc, task_id, frame_id, user_id, op_id)`；`_preview_all_bg(svc, task_id, frame_ids: list[str], user_id)`；`_regenerate_frame_bg(svc, task_id, frame_id, frame_index, user_id, mode, op_id)`。后台任务 finally 里的身份比对改为 `entry.task is asyncio.current_task()`。PR1b 中 op_id 全部由服务端生成并写到帧上（`<ch>_op_id`）；终态写入按 §3.4 的三重守卫（op_id 缺失按「继续」）。


**Slice 1c：`X-Frame-Id` 寻址（同步接口）**
- [x] **Step 6（RED）** `test_frame_id_addressing.py`：
  - `test_put_frame_with_frame_id_edits_that_frame_even_if_index_moved`：先删掉帧 0，再用旧 index 加原 id 去 PUT → 改到的是 id 对应的那帧，现在占这个 index 的帧不变。
  - `test_put_frame_unknown_frame_id_409_and_no_write`：409，detail 为固定文案，文件字节不变。
  - `test_delete_with_stale_frame_id_is_409_and_deletes_nothing`：同一个 id 删两次 → 第二次 409，帧数只减 1（模拟两个标签页重复删除）。
  - `test_reorder_frame_id_mismatch_409`。
  - `test_upload_commits_to_frame_by_id_when_earlier_frame_deleted_mid_upload`：用 monkeypatch 在临时文件写入与提交之间删掉帧 0 → 上传路径落在目标 id 的帧上，邻帧的 `local_visual_path` 不变。
  - `test_requests_without_frame_id_keep_index_semantics`：参数化 PUT / DELETE / 重排 / dismiss / upload / regenerate_prompt，不带头时行为与基准一致。
  - `test_structural_edits_409_while_regen_inflight`：同任务登记了一个重生 → add / delete / reorder 都 409（D4 的加固）。
- [x] **Step 7** 实现 `resolve_frame`，并接入 §3.2 第一行列出的接口；上传、dismiss、PUT、regenerate_prompt 的写回 updater 改为按 id 找帧；`add_dirty_frame` 用 updater 内取到的当前 index。GREEN；提交 `fix(video-gen): 单帧接口按 X-Frame-Id 定位，过期页面的编辑/删除/上传不再落到别的帧`。

**Slice 1d：预览按 id（单帧 + 批量）——资金风险切片**
- [x] **Step 8（RED）** `test_preview_frame_identity.py`（Provider 用可控桩，记录 `generate_image` 调用次数）：
  - `test_inflight_preview_survives_earlier_frame_delete`：对帧 2（id X）发起预览，桩挂起期间删掉帧 0，再放行 → id X 的帧拿到新 `visual_url`、`preview_state == "done"`；现在 index 2 上的那帧没有 `preview_error` / `preview_state`；`(task, X)` 已出登记。
  - `test_deleted_target_writes_nothing_and_drops_artifact`：生成途中删掉目标帧 → 任何帧都没有本次写入的 `preview_error`；本次本地化的文件已删除。
  - `test_bulk_preview_queued_frames_follow_ids_after_delete`：`preview_all_concurrency=1`，5 帧中帧 1 已有图、其余 4 帧待生成；第一张挂起时删掉帧 0（待生成）→ `generate_image` 总调用次数 == 3（存活的待生成帧数），帧 1 的 `visual_url` 不变。
  - `test_preview_terminal_write_skipped_when_op_id_differs`：帧上 `preview_op_id` 被换成别的值后再写终态 → 不生效。
  - `test_preview_terminal_write_proceeds_when_op_key_missing`：在途期间用「整表替换 `data["frames"]`」的方式抹掉 `preview_op_id` / `preview_round`（模拟草稿期拆帧写盘，D17）→ 终态照常提交（与今天一致），不静默丢弃。
  - `test_upload_during_preview_is_not_overwritten`：预览挂起时对同帧上传 → 上传的三字段保留、`preview_state == "error"`、文案为 `PREVIEW_SUPERSEDED_VISUAL_MESSAGE`（D16 保住今天的行为；对应既有 `test_frame_preview_writeback_isolation.py:223`）。
- [x] **Step 9** 实现 D4 的预览部分：登记、后台、批量快照与 `_one`、提交、错误写回、过期重置、`_preview_started_at`、`_task_preview_inflight`（409 文案中的镜号改为读盘面当前 index，读不到用 `entry.frame_index`）。GREEN；提交 `fix(video-gen): 预览在途登记与写回按帧 id，增删帧不再重复生成或把错误写到邻帧`。

**Slice 1e：重生按 id 受理**
- [x] **Step 10（RED）** `test_regen_frame_identity.py`：
  - `test_regenerate_resolves_frame_id_and_writes_state_by_id`；
  - `test_regenerate_all_audio_registers_frame_ids`：登记键都是 `(task, frame_id)`，op_ids 覆盖全部目标帧；
  - `test_preview_regen_visual_mutual_exclusion_keyed_by_frame_id`：同一个 id 的预览与画面重生互斥 409，不同帧互不影响。
- [x] **Step 11** 实现 D4 的重生部分；更新受影响的既有用例（Files 中的 grep 清单），不得删除用例，只改键与签名。GREEN；提交 `refactor(video-gen): 重生与批量配音在途登记按帧 id`。

**收尾**
- [x] **Step 12 静态核对** `grep -nE '_inflight[^#]*\(task_id, (frame_index|idx)\)|key = \(task_id, (frame_index|idx)\)' backend/app/gateway/routers/video_gen.py` 无输出（基准时 8 处：2661 / 2757 / 2859 / 2905 / 3147 / 3379–3381）。`add_dirty_frame(task_id, frame_index)` 等 repo 调用按 index 是本计划的预期形态，不在检查范围。
- [x] **Step 13 变异（临时改，跑红后 `git checkout --` 还原）**：提交 updater 改回按 index → `test_inflight_preview_survives_earlier_frame_delete` 红；批量 `_one` 改回按 index 重读 → `test_bulk_preview_queued_frames_follow_ids_after_delete` 红；`resolve_frame` 忽略头 → `test_put_frame_with_frame_id_edits_that_frame_even_if_index_moved` 红；去掉重生在途检查 → `test_structural_edits_409_while_regen_inflight` 红；终态守卫改成「op key 缺失即跳过」→ `test_preview_terminal_write_proceeds_when_op_key_missing` 红；去掉提交点指纹复核 → `test_upload_during_preview_is_not_overwritten` 与既有 `test_frame_preview_writeback_isolation.py` 红。
- [x] **Step 14 门禁** 后台跑 `cd backend && make test` 全绿；`make check` 通过。
- [x] **Step 15** 写 PR1b changelog；draft PR → 自查 → ready → 评审 → 合入。

## Task 2（PR2，后端）：轮次协议

**Files：** 新建 `backend/app/gateway/video_gen/frame_rounds.py`、`backend/tests/test_frame_op_protocol.py`；改 `service.py`、`routers/video_gen.py`、`backend/docs/VIDEO_GEN_NOTES.md`。

**Interfaces（Consumes Task 1a + Task 1b；Produces 给前端的 §3 协议）：**
- `frame_rounds.py`：`Channel = Literal["preview", "regen"]`；`begin_round(frame: dict, channel: Channel, op_id: str) -> int`（写 `<ch>_round = 旧值 + 1` 与 `<ch>_op_id`，返回新 round）；`owns_round(frame: dict, channel: Channel, op_id: str) -> bool`；`parse_idempotency_key(raw: str | None) -> str | None`（不合法抛 `ValueError`）；`class RoundStart(NamedTuple): started_at: str; round: int`。
- `InflightOp` 增加 `round: int | None = None`、`aliases: set[str] = field(default_factory=set)`；占位 `_RegenStarting` 改为以 `RoundStart | None` 落定。
- `_set_preview_state(…, *, op_id) -> RoundStart`（state 为 running 时开轮）；`_generate_frame_preview(…, *, op_id, open_round_on_terminal: bool)` 与 `_write_preview_error(…, *, op_id, open_round_on_terminal: bool)`（批量传 True）；`_set_regen_state(…, *, op_id, mode: str | None = None) -> RoundStart`（running 时开轮并写 `regen_mode`）。

- [x] **Step 1（RED）** `test_frame_op_protocol.py`：
  - `test_running_write_begins_round_with_idempotency_key`：依次用 k1、k2 做两轮 → `preview_round` 为 1 → 2，`preview_op_id` 为 k1 → k2；202 带 `op_id` / `round` / `started_at`。
  - `test_replay_while_in_flight_returns_replayed_without_second_dispatch`：桩挂起时用 k1 发两次 → 第二次 `status == "replayed"`、op_id 为 k1；`generate_image` 只调用 1 次；登记里只有 1 个后台任务。
  - `test_replay_after_completion_does_not_start_new_round`：k1 跑完后再发 k1 → `replayed`，`preview_round` 不变，Provider 仍只调用 1 次。
  - `test_join_returns_round_op_id_and_alias_replays`：k1 在跑时发 k2 → `already_running`、op_id k1；再发 k2 → `replayed`、op_id k1。
  - `test_bulk_terminal_begins_round_and_click_joins_queued_frame`：并发 1，帧 B 在排队，用 k9 预览 B → `already_running`、`round is None`、op_id 为批量生成的 id；放行后帧 B 的 `preview_op_id` 等于该 id，`preview_round == 1`。
  - `test_regen_round_writes_mode`：mode=visual_only → 帧上 `regen_mode == "visual_only"`、`regen_round == 1`、`visual_committed is False`（running 时）。
  - `test_batch_audio_join_returns_batch_op_id`：批量配音已登记、帧 2 未开轮时点帧 2 重生 → `already_running`、round 为 None、op_id 等于批量为该帧生成的 id；帧 2 结束后 `regen_mode == "audio_only"`。
  - `test_invalid_idempotency_key_400`：参数化 65 个字符 / 含 `_` / 空串 → 400。
  - `test_legacy_request_without_key_still_works`：不带两个头 → 202，`started_at` 非空，`op_id` 匹配 `^[0-9a-f]{32}$`。
  - `test_fold_and_expire_keep_round_identity`：滞留 running → GET 折算后 op / round 不变；新一轮受理时过期重置写 error 不改 op / round，新一轮 round = 旧值 + 1。
- [x] **Step 2** 实现 §3.3 / §3.4 与 D5–D8；`VIDEO_GEN_NOTES.md` 新增「帧身份与单帧操作轮次协议」一节（只写字段、头、响应、§1 不变量，指向本计划）。
- [x] **Step 3（GREEN）** `PYTHONPATH=. uv run pytest tests/test_frame_op_protocol.py tests/test_preview_frame_identity.py tests/test_regen_frame_identity.py -q`；提交 `feat(video-gen): 单帧预览/重生轮次协议——op_id + round 写在帧上，Idempotency-Key 幂等重放`。
- [x] **Step 4 变异**：去掉第 4、5 步的重放判定 → 两条 replay 用例红；批量终态不开轮 → `test_bulk_terminal_begins_round_and_click_joins_queued_frame` 红。
- [x] **Step 5 门禁 + PR**：后台 `make test`；`make check`；PR2 changelog；draft → ready → 评审 → 合入。

## Task 3（PR3，前端）：单帧请求带帧身份（不涉及轮次的接口）

**Files：** `frontend/src/core/video-gen/types.ts`（`StoryboardFrameData` 增加 §3.1 的全部可选字段：`id?: string | null`、`preview_op_id?`、`preview_round?`、`regen_op_id?`、`regen_round?`、`regen_mode?`）；`api.ts`；`hooks.ts`；调用点见 §4 表；`tests/e2e/utils/mock-video-api.ts`（帧夹具补 id；PUT / DELETE 收到未知 `x-frame-id` 时返回 409 加固定文案）；新建 `tests/unit/core/video-gen/api-frame-id.test.ts`、`tests/unit/components/workspace/video-gen/frame-id-precondition.dom.test.tsx`。

**Interfaces：** `api.ts` 新增内部 helper `frameHeaders(frameId?: string | null): Record<string, string>`（非空时返回 `{"X-Frame-Id": frameId}`）；`updateStoryboardFrame` / `deleteFrame` / `reorderFrames` / `uploadFrameVisual` / `dismissFrameRegen` / `regenerateFramePrompt` 末尾各加参数 `frameId?: string | null`；对应 hooks 的 variables 增加 `frameId?: string | null`，调用点传 `frame.id`。

- [x] **Step 1（RED）** `api-frame-id.test.ts`：6 个函数在 `frameId` 非空时请求带 `X-Frame-Id`，为 null 时不带（fetch 桩断言 headers）。`frame-id-precondition.dom.test.tsx`：在分镜页删除一帧，mock 返回 409 加固定文案 → toast 文案等于该文案、分镜重新拉取、DELETE 只发 1 次。
- [x] **Step 2** 实现；GREEN（`pnpm exec vitest run` 上述两个文件 + `tests/unit/components/workspace/video-gen`）；提交 `fix(video-gen): 前端单帧编辑/删除/上传/重排带 X-Frame-Id，过期页面不再改到别的帧`。
- [x] **Step 3 门禁 + PR**：`pnpm check && pnpm test`；后台跑 `pnpm test:e2e`；PR3 changelog（写明可感知变更 ④）；draft → ready → 评审 → 合入。

## Task 4（PR4，前端）：预览通道迁到轮次协议

**Files：** 新建 `frontend/src/core/video-gen/frameOps.ts`、`tests/unit/core/video-gen/frameOps.test.ts`、`tests/unit/components/workspace/video-gen/preview-op-protocol.dom.test.tsx`、`tests/e2e/video-gen-frame-identity.spec.ts`；改 `api.ts`（`previewFrame`）、`hooks.ts`（`usePreviewFrame`、`usePreviewAll` 的 `onStarted` 快照）、`usePreviewTracker.ts`、`previewAll.ts`（`PreviewErrorSnapshot` 改为以 frame id 为键）、`video-gen-storyboard.tsx`、`mock-video-api.ts`（预览路由按 §3.3 / §3.4 最小实现：id 定位、op / round、重放、join）；删除 `preview-sync-409-release.dom.test.tsx` 与 `legacy-preview-backend-wiring.dom.test.tsx`（其中仍有效的场景迁进新文件，见 Step 4 的场景表）。

**Interfaces（Produces，PR5 复用）：**
```ts
export type FrameOpChannel = "preview" | "regen";
export type FrameOpAccepted = { status: "started" | "already_running" | "replayed"; op_id: string; round: number | null; started_at?: string | null; mode?: RegenMode };
export type FrameOpVars = { frameIndex: number; frameId: string; opId: string };
export function newFrameOpVars(frame: { index: number; id?: string | null }): FrameOpVars | null; // 缺 id → null
export type TrackedOp = { frameId: string; opId: string; round: number | null; since: number; awaiting: boolean };
export type FrameOpView = { opId: string | null; round: number | null; state: "running" | "done" | "error" | null };
export function frameOpView(frame: StoryboardFrameData, channel: FrameOpChannel): FrameOpView;
export function adoptableRunning(frames: StoryboardFrameData[] | undefined, channel: FrameOpChannel, tracked: ReadonlySet<string>): StoryboardFrameData[]; // running、有 op_id、未跟踪
export type OpStep = { action: "wait" | "resolved" | "gone" | "superseded" | "timeout" } | { action: "adopt"; round: number | null };
export function decideOpStep(op: TrackedOp, view: FrameOpView | null, ctx: { loaded: boolean; now: number }): OpStep;
export const FRAME_OP_RETRY_DELAYS_MS: readonly [1000, 2000, 4000];
```
`usePreviewTracker` 改为泛型 `usePreviewTracker<K extends string | number = number>()`（重生页在 PR5 之前仍用 number）。`usePreviewFrame` 的 variables 为 `FrameOpVars`；`retry: (n, e) => !isSyncReject(e) && n < 3`，`retryDelay: (n) => FRAME_OP_RETRY_DELAYS_MS[n]`；`onUnconfirmed` 只在最后一次失败后调用；`TrackedCallback` 契约（返回 false 则跳过 toast）保持不变。

- [x] **Step 1（RED）** `frameOps.test.ts`：§3.5 每行一个用例（表驱动），另加 `frameOpView` 的两个通道投影、`adoptableRunning` 排除「无 op_id」和「已跟踪」、`newFrameOpVars` 缺 id 返回 null。
- [x] **Step 2** 实现 `frameOps.ts`；GREEN；提交 `feat(video-gen): 单帧操作判定纯函数 decideOpStep（按帧 id + op_id）`。
- [x] **Step 3** `previewFrame(taskId, vars)` 发送两个头；`usePreviewFrame` 按 Interfaces 改造。hook 用例（放进 `preview-op-protocol.dom.test.tsx`）：fetch 两次 `TypeError` 后 202 → 共 3 次请求、`Idempotency-Key` 相同、`onAccepted` 调用 1 次；409 → 不重试，`onSyncError` 调用 1 次。重试次数按 TanStack 语义写死：`retry` 收到的 `failureCount` 从 0 起、在递增**之前**判定（`retryer.js:88,93`），所以 `retry: (n, e) => !isSyncReject(e) && n < 3` = 首次加 3 次重试；`retryDelay` 的 `n` 与 `FRAME_OP_RETRY_DELAYS_MS` 下标一一对应（1000 / 2000 / 4000）。
- [x] **Step 4（RED → GREEN）分镜页改写**：用 `previewOpsRef: Map<string, TrackedOp>` 取代锚点 / 闸门 / 基线 / 帧快照 / 确认定时器 / 补读 / 旧后端指纹腿；pending 以 frame id 为键（`FrameCard` 的 `previewPending.has(frame.id)`）；结案 effect = 先接回（D11），再对每个跟踪项跑 `decideOpStep`；轮询条件改为 thunk：`pending > 0 || bulk || adoptableRunning(...).length > 0`；批量旧错误兜底的快照以 frame id 为键；`newFrameOpVars` 返回 null 时提示「分镜正在更新，请稍后再试」并 invalidate。**`usePreviewFrame` 的 `retry` 只挂在「POST 从未得到响应」上**——有防御性第 4 次重试的问题：若服务端第一次就受理了，只有该轮在重试窗口（约 7 秒）内结束才会触发它的重试，与 D7 的已知边界同源，不需要额外处理。`preview-op-protocol.dom.test.tsx` 场景（每个断言 toast 次数与文案、pending 状态）：
  - S1 点击后回读到上一轮 done（op 不同）→ 不结案、不提示；
  - S2 POST 慢，202 后读到本 op 的 done → 结案 1 次，文案「分镜 N 画面已更新」；
  - S3 两次网络失败后成功 → 同一个 key，结案 1 次；
  - S4 三次重试全失败 → 释放，提示「网络异常，未能确认是否已提交」；随后回读到该帧 running（op = 本 key）→ 接回，终态时提示；
  - S5 `already_running`（op = 他人，round 为 null）→ 盯他人 op，终态时结案；
  - S6 在途期间删掉前面的帧 → 不收口，结果落在原帧上并提示（镜号是新的）；
  - S7 目标帧被删 → 静默收口；
  - S8 帧上 round 大于本轮且 op 不同 → 静默收口；
  - S9 `{status:"generating"}` 占位 → 不收口；
  - S11 刷新后帧仍在 running（有 op）→ 接回并提示；无 op 的 running → 不接回、不提示；
  - S12 超 5 分钟 → 释放并提示「分镜 N 预览超时，请重试」；
  - 帧缺 id → 不发请求，提示「分镜正在更新，请稍后再试」。
- [x] **Step 5 E2E** `video-gen-frame-identity.spec.ts`：预览帧 3 在途时删掉帧 1 → 出现「分镜 2 画面已更新」，该卡片显示新图，相邻卡片无错误提示。mock 按 §3.4 实现 id 定位与重放。
- [x] **Step 6 变异**：`decideOpStep` 改成比 round 不比 op_id → S1 红；去掉 `retry` → S3 红；pending 改回以 index 为键 → S6 红。
- [x] **Step 7 门禁 + PR**：`pnpm check && pnpm test`（`pnpm check` 若以 exit 2 失败，先跑 `pnpm exec eslint . --ext .ts,.tsx --prune-suppressions` 收尾）；后台跑 `pnpm test:e2e`；PR4 changelog（写明可感知变更 ①②③）；draft → ready → 评审 → 合入。

## Task 5（PR5，前端）：重生通道 + 课程分镜页 + 删除旧机制

**Files：** 改 `api.ts`（`regenerateFrame`）、`hooks.ts`（`useRegenerateFrame`）、`video-gen-detail.tsx`、`remotion-course-storyboard.tsx`、`video-gen-frame-ops-panel.tsx`、`remotion-course-frame-ops.tsx`、`remotion-course-asset-area.tsx`、`regenTrack.ts`、`previewAll.ts`、`mock-video-api.ts`（重生路由同 §3.4，含 `regen_mode`）、`docs/FRONTEND_MODULE_NOTES.md`；删除 `roundSettle.ts`、`tests/unit/core/video-gen/roundSettle.test.ts`；改写 `video-gen-detail-regen-confirm.dom.test.tsx` 与 `video-gen-detail-regen-release.dom.test.tsx`，合并成 `regen-op-protocol.dom.test.tsx`；改 `remotion-course-storyboard.dom.test.tsx`、`video-gen-frame-ops-panel-contract.dom.test.tsx`（只改 variables 形状，契约断言保留）、`tests/e2e/video-gen-frame-regen.spec.ts`；按删除内容同步精简 `regenTrack.test.ts` / `previewAll.test.ts`。

**Interfaces：** `useRegenerateFrame` 的 variables 为 `FrameOpVars & { mode: RegenMode }`，重试规则同 PR4；`onAccepted(vars, accepted: FrameOpAccepted)`。透传组件的 props 类型随之改为接收 `FrameOpVars`（PR #97 的「原样透传、不包箭头」约定不变）。课程分镜页改为点击即跟踪（`onMutate`），并接 `onUnconfirmed`。

- [x] **Step 1（RED → GREEN）重生页改写**：用 `regenOpsRef: Map<string, TrackedOp & { timedOut?: boolean }>` 取代 `regenStartedAtRef` / `regenGateRef` / `regenClickBaselineRef` / `regenClickCommittedRef` / `regenCommittedStartRef` / `regenFrameSnapRef` / `regenConfirmTimersRef` / `nudgeRegenConfirmRead`；「首见 running」改为 D11 接回（批量配音期间不接回，同现状）；文案与刷新缩略图按 D12。`regen-op-protocol.dom.test.tsx` 场景：S1–S5、S8、S11、S12（超时后提示「帧 N 等待超时，可重试」，之后终态到达仍提示一次）；S10 文案：`audio_only` → 「帧 N 配音已更新」，visual + `visual_committed` → 「帧 N 画面已更新」并调用 `bumpThumbVersion`，缺 `regen_mode` → 「帧 N 重新生成完成」且不刷新缩略图；error 加 `visual_committed` → 错误提示并刷新缩略图；S14 批量配音 join（Review Focus 5）。
- [x] **Step 2 课程分镜页**：改用 `decideOpStep` 与 `frameOpView`；用 `regen_mode` 替代 `tracked.mode` / `committedAtStart`，toast 文案不变；删除 `isRegenRoundFresh` 分支。dom 用例：点击即跟踪；5xx 时用同一个 key 重试；对他人的 running 接回。
- [x] **Step 3 删除旧机制**：删除 `roundSettle.ts`；从 `regenTrack.ts` 删 `AcceptGate`、`ACCEPT_CONFIRM_*`、`confirmDeadlineVerdict`、`shouldNudgeConfirmRead`、`isAcceptedAfterBaseline`、`isTerminalOfRound`、`isRegenResolved`、`isRegenRoundFresh`、`REGEN_SERVER_FOLD_MS`；从 `previewAll.ts` 删 `isPreviewResolved`、`hasFrameDrifted`、`snapshotFrame`、`frameIdentity`、`FrameSnapshot`、`FrameIdentityInput`、`isLegacyBackendPreviewUpdate`、`frameVisualFingerprint`。最后以 knip（`pnpm check` 内含）没有死导出为准：某个符号若仍有活引用就保留，并在 changelog 说明。（2026-12-09 复核批订正：knip 对类型符号结构性看不见，不能单独作删除判据。）
- [x] **Step 4 静态核对**：`grep -rnE "AcceptGate|decideRoundStep|isAcceptedAfterBaseline|hasFrameDrifted|ACCEPT_CONFIRM|nudgeConfirmRead|nudgeRegenConfirmRead" frontend/src` 无输出。
- [x] **Step 5 E2E**：`video-gen-frame-regen.spec.ts` 随 mock 更新后通过；`video-gen-frame-visual-isolation.spec.ts` 不改，照常通过。
- [x] **Step 6 变异**：D12 判据去掉 `regen_mode` 条件 → S10「配音已更新」用例红；接回时不跳过「无 op_id」→ S11 的「不接回」断言红。
- [x] **Step 7 门禁 + PR**：同 Task 4 Step 7；`FRONTEND_MODULE_NOTES.md` 写一节「单帧操作跟踪」（只写协议与判定入口，指向本计划）；PR5 changelog；draft → ready → 评审 → 合入。

## Task 6（C，收尾，纯 docs 直推 main）

- [x] **Step 1 终态门禁**（在最新 main 上后台串行跑）：`cd backend && make test`、`cd frontend && pnpm check && pnpm test`、根目录 `make check`、`python3 scripts/check_docs_convention.py`。
- [x] **Step 2 backlog 勾销**（每条写明「已由 2026-12-08 帧身份计划 PRn 处理」并给出指针）：课程分镜页没有点击闸门 / 确认窗；帧身份重定位；闸门补读限频没有 dom 用例；补读回调未挡组件卸载；受理闸门的有状态管道有两份；两页「数据未加载」口径不一；「何为终态」的投影写了三处；分镜跟踪条目按 index 存（重排串帧）；以及用户工作区中 2026-12-08 的「`hasFrameDrifted` 反向误判」「重生乐观清空抹掉基线」两条（如已入库）。新增 3 条：① D7 的已知边界（join 响应丢失且轮次已结束时会开新轮）；② 整文件 `to_dict()` 写盘会丢 `preview_state` / `regen_state` / `visual_committed` / 本批新增的 `*_op_id` / `*_round` 等原始键（拆帧、qc_repair、重解析三条路径都受影响）——本批靠 D5「缺失即继续」与 D16 指纹复核收口，未来若要让整文件写盘保留原始键需引入 raw-merge helper；③ 草稿期拆帧写盘与在途单帧预览的真实窗口（D17，本批不新增互斥机制）。
- [x] **Step 3** 本计划移到 `docs/plans/`，状态头改为「已执行」并填入各 PR 号、合入 commit、changelog 链接、门禁汇总与未验证边界（只改原状态行，不新增状态行）。
- [x] **Step 4** 主 clone 的 `docs/findings-backlog.md` 有用户未提交的改动：本步在 worktree 里改，合入后由用户同步（stash → ff → pop，冲突按日期保留双方）。

## 5. 部署与回退（不在本计划执行范围内，供部署时参考）

- **顺序**：PR1a + PR1b + PR2（后端）可以单独部署，旧前端照常工作；PR3–PR5（前端）依赖 PR2 的后端。推荐前后端同一次发布；如果分开发布，后端先行。
- **回退**：只回退前端 → 可以（后端兼容旧前端）。新前端在线时回退后端 → **不行**，必须连同前端一起回退。数据：storyboard.json 里的新键会被旧代码忽略（`from_dict` 过滤未知键）；旧代码整文件写盘会丢掉 `id`，再次升级后重新迁移（id 会变，但跨部署不存在在途操作，无影响）。没有数据库迁移。
- **生效验证（部署侧）**：① 草稿任务批量预览时删掉第 1 帧 → 各帧图与提示对得上，计费记录条数 = 存活的待生成帧数；② 打开浏览器开发者工具把网络切成 offline 后点预览 → 自动重试 3 次后提示（依赖前端帧级 mutation 的 `networkMode: "always"`；修前默认 `online` 会静默暂停、恢复联网后突然补发）；恢复网络后刷新，结果正常；③ 两个标签页：一个预览在途，另一个删除前面的帧 → 结果落在原帧上。

## 6. 执行记录（执行时填写）

2026-12-08 一日内执行完毕，单执行者串行，每个 PR 独立 worktree、基于上一个合入后的 `origin/main`。

| 批次 | PR | 合入 commit | AI 评审 | changelog |
|---|---|---|---|---|
| PR1a 后端·帧 id 基础设施 | #99 | `690f28b0` | 3 轮 | `docs/changelog/changelog-2026-12-08-video-gen-frame-identity-pr1a.md` |
| PR1b 后端·按 id 受理与写回 | #100 | `f947ec79` | 2 轮 | `…-pr1b.md` |
| PR2 后端·轮次协议 | #101 | `23e9981c` | 1 轮（0 条发现） | `…-pr2.md` |
| PR3 前端·单帧请求带身份 | #102 | `f3a1134a` | 1 轮 | `…-pr3.md` |
| PR4 前端·预览通道 | #103 | `2ac2f9c5` | 3 轮（上限轮合入） | `…-pr4.md` |
| PR5 前端·重生通道 + 删除旧机制 | #104 | `0a659f07` | 3 轮（上限轮合入） | `…-pr5.md` |

- **与计划的偏差**：各 PR 的 changelog 都有「与计划的偏差」一节；影响面较大的五条——PR1 拆成 PR1a / PR1b（r2 已并入本计划）、PR1b 的终态写入守卫②比计划 D5 字面放宽（「帧上 op_id 存在且不等于本轮 → 不写」改为「不等于本轮**且那一轮仍在途**才不写」，否则批量预览重试上一轮失败的帧会被永远卡死；PR #100 评审第 1 轮 high 3）、PR5 多删一个旧测试文件并把 `roundSettle.ts` 的删除提前、PR5 的 `useRegenVars` 收成 hook、§4「旧前端兼容」写的证据形态（CI 前端全绿）不成立（不改前端的 PR 不触发 CI 前端任务），改为在三个后端分支上本地跑基准的旧前端套件。
- **评审处置**：每个 PR 的 changelog 都有「评审处置」一节，逐轮逐条写明已修 / 不改的理由 / 登记 backlog；PR #103、#104 以「无 `high` + CI 绿」在第 3 轮（上限轮）合入，未修的 medium / low 全部登记 `docs/findings-backlog.md`。
- **未修的已知项**（都在 backlog）：D7 的已知边界、整文件写盘丢原始键、D17 的拆帧窗口、「重试用尽 / 本地超时之后继续跟到终态」的几个窄边界，以及评审 low。
- **2026-12-09 复核批（已修，见该批 changelog）**：`/render` 缺在途重生预检；帧级三入口只看 `_active_tasks` 的「启动中」窗口；模式不同仍「加入」在途那一轮；在途重生时仍可改帧输入 / 改字幕 / 改配音设置；批量配音期间旁白被改的帧被写回旧音并清 pending；GET 折算把本进程在途帧折成 error；重排的分组 / 调度表重映射（`_adjust_index` → `frame_ops.moved_index`）；面板按下标挂载；离线时付费 mutation 静默暂停。
- **2026-12-10 复核跟进批（已修，见该批 changelog）**：M9 只改了课程分镜页、详情页仍读冻结的 task payload（批量配音结束后「上传替换」与 D11 接回腿长期失效 / 批量在途时逐帧弹「配音已更新」）；重排时分组帧下标的非整数脏数据 500；缺时间戳的滞留 running 永久锁死 PUT / 上传；其余非付费写操作离线静默暂停、恢复联网后补发。
- **2026-12-10 复核跟进批·第 2 轮（已修，见该批 changelog）**：详情页 / 课程分镜页的轮询条件把批量配音在途标志门在「本页有跟踪项」上，而批量配音不是这两页的逐帧 op——全帧结案后轮询停掉，标志停在 true（「上传替换」与 D11 接回腿锁死到切窗口 / 刷新）；音频设置区 watcher 在后端 concat / LLM 分段 / 写 SRT 期间就发起自动 recompose，必吃 409。
