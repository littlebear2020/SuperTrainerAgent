# Video-gen 预览按轮次结案与任务级入口防护（分镜画面隔离批跟进）

> **状态**：已执行（2026-12-04 用户 `/goal` 授权实施并当日完成；PR1→PR6 严格串行合入 main：PR1 #86 → `2dca6b8c`、PR2 #87 → `ec56f182`、PR3 #88 → `24d6f7d7`、PR4 #89 → `4f51feb5`、PR5 #90 → `140a5f85`、PR6 #91 → `f1cfb81f`；changelog：`docs/changelog/changelog-2026-12-04-video-gen-preview-round-and-task-guard-pr1.md` … `-pr6.md`（六份）；终态 main `f1cfb81f` 门禁：backend `11157 passed, 105 skipped`、`pnpm check` 0 errors + Prettier 通过、vitest `329 files / 2631 passed`、`make check` 通过、docs convention 通过；Task 7 把 PR3–PR6 未修评审汇总登记进 `docs/findings-backlog.md`（PR4 #89 第 2 轮 1 条 high：`_localize_image` 对固定名旧图误删，本批不修；PR3 最终轮 2 条 low、PR5 第 1 轮 1 条 low 亦未修但均非 medium；无其他未修 medium）；未部署、未调用付费 API；部署顺序与回退预案见「交付说明（Task 7 Step 6）」；执行基线 `bec89e7c`；累计 diff 45 文件对照 §3 allow/ban 无越界（allow 外仅同模块相邻测试、详情页路由 `key={taskId}` 与 `previewAll.ts` 类型别名，均记入各 PR changelog）。）
> **TL;DR**：隔离批把「单镜画面操作只改自己」做扎实了，但结案判定仍不区分终态属于哪一轮、任务级入口与预览在途互相看不到对方、预览提交失败时不清理产物。本批分六个串行 PR 收口：任务级与预览入口双向原子 admission、单帧预览同步受理并按 202 `started_at` 结案（响应丢失走 10 秒受理确认窗）并修重生网络失败、批量重试只清旧错并修删帧收口、预览提交失败清理与存本地失败不标完成、上传替换版本化文件名（不删旧文件）、静帧缓存 key 加元数据指纹。全部命中核心路径，必须走分支 + PR + OCR；默认不部署、不调付费 API。
> **For agentic workers：** 用户授权执行后，按 `executing-plans` 或 `subagent-driven-development` 逐 Task 实施；先用 `using-git-worktrees` 从执行时 main 建隔离工作区。PR1 → PR6 严格串行，后一批基于前一批合入后的 main；不得并行派发，不得在同一会话跨 worktree 写入。所有步骤用 checkbox 跟踪；本地提交不等于授权部署。

**Goal：** 前端只把本轮终态当作结案；任务级重新合成、重渲染、草稿渲染与在途预览互相拒绝而不是互相破坏；预览提交失败或存本地失败时不留「假成功」与孤儿文件；上传替换不再覆盖共享同一文件的兄弟帧；静帧缓存能识别同名替换的元数据变化。

**Architecture：** 结案按轮次沿用重生入口已验证的形态——预览路由在返回 202 前同步写 `running` 并返回 `started_at`（`already_running` 也带），前端以 `started_at` 为锚判终态；响应丢失（网络失败）时不凭一次回读下结论，而是保留等待 10 秒受理确认窗，窗内出现 `running` 或更晚终态即已受理，否则判未受理。任务级三入口与预览两入口互为原子 admission（同步登记「启动中」标记 / 同步检查对方在途）。批量预览只做一次清旧错、不预写 `running`。预览提交点区分「已提交 / 未执行 / 抛错」三种结局并清理刚本地化的文件。上传文件名版本化（先落位正式文件再提交分镜）；静帧 key 加大小与修改时间。

**Tech Stack：** Python 3.12、FastAPI、asyncio、Pydantic、pytest；Next.js 16、React 19、TypeScript、TanStack Query、Vitest、Playwright；不新增第三方依赖，不改 config schema、不改数据库、不加迁移。

**Spec / 证据来源：**

- `docs/plans/2026-12-03-video-gen-frame-visual-isolation-plan.md`（已执行）及其三份 changelog（PR1/PR2/PR3）。
- 2026-12-04 核查：隔离批执行效果评估、外部评审三条发现的逐条核实、第二轮独立复核（Kimi）九条的逐条核实（行号按 `4a86cfc8`，video-gen 路径其后无漂移）。
- `docs/plans/pending/2026-11-24-video-operation-generation-plan.md`（未执行）：任务级代际体系；与本计划在三个任务级入口上路径重叠，必须串行。
- `docs/findings-backlog.md` 2026-12-03 五条：静帧缓存 key（125 行）、上传固定文件名（126 行）、孤儿清理通配（127 行）、帧条成片缩略图（128 行）、锁外整文件写回（129 行）。

## Global Constraints

- **只做行为修复，不做结构重构。** 不拆 `service.py`、不拆路由文件、不把在途登记搬家、不动供应商包裹链、不动 worker 生产代码、不动模板与像素基线。
- **核心路径纪律：** 本计划命中 `backend/app/**/video_gen*` 与跨 backend/frontend，每个 PR 都必须走分支 + PR + OCR，禁止直推 main；不得修改 registry、认证、config、skills、seed、vendored ViMax 或 Remotion 模板。
- **进程内前提必须如实描述：** 在途登记（`_preview_inflight` / `_regen_visual_inflight` / `_preview_all_running` / 新增的任务级「启动中」标记）与 storyboard 写锁只在单 Gateway 进程下成立；`GATEWAY_WORKERS` 调大即同时失效。本计划新增的 409 与受理确认都建立在这一前提上，不得在任何文案或 changelog 里写成跨进程保证。
- **不改既有正确语义：** 预览与重生的互斥范围（仅同帧画面预览与画面模式重生）、批量预览并发上限、`audio_only` 与批量配音不进画面互斥集、`previewAll.ts` 的三个计数函数、5 分钟超时兜底、`already_running`（202）语义都不动。
- **不引入 Web Storage：** 不新增 localStorage/sessionStorage 键；不新增自动重试付费请求。
- **兼容而非伪造：** 测试只能使用已落地的生产字段；响应形态只做加法（`started_at` 为新增字段，旧前端忽略）。旧后端/存量帧没有 `preview_state_at` 时的兼容腿与「本轮受理确认」分开处理（见 D2/D3），不得让兼容腿吞掉受理确认。
- **付费与部署：** 默认不调用外部付费 API、不跑 live、不部署。竞态与产物归属用临时目录、可控 Provider 桩、真实 QueryClient 证明；未经用户另行授权不部署。
- **TDD 与落位：** 每个纵切先写失败测试、确认 RED，再写最小实现；backend 测试只放 `backend/tests/`，前端纯逻辑用 node 档、组件/hook 用 dom 档，Playwright 只放 `frontend/tests/e2e/`。新测试用唯一 task_id，并在 finally 或夹具中清理自己登记过的 inflight 表与全局单例。涉及网络失败后回读的用例必须用真实 QueryClient，不得把 storyboard 查询桩成只读缓存。
- **后台命令：** 全量测试、构建与任何长任务一律后台串行执行；运行期间冻结被测代码、数据库和测试输入。
- **grill 豁免：** 本批属缺陷修复（无新功能面），按约定豁免 grill 前置；但含四处用户可感知的行为变更（任务级与预览互相 409、网络失败后 10 秒确认窗与「未送达」提示、存本地失败改判失败、静帧缓存一次性失效），已列入 §2.2 决策表，授权执行时请用户一并知悉。

## Review Focus

- **409 的判定范围与方向：** 任务级入口只认「同任务存在预览在途」（单帧或批量）；预览入口只认「任务级管线在途或启动中」。两边都不得把 `audio_only`、批量配音算进去；被拒请求不得留下任何登记、不得启动管线。预览入口的检查必须与它自己的登记在同一段同步代码里。
- **结案锚点的时间来源：** 锚点与终态时间戳都来自服务端（202 返回的 `started_at` 与帧上 `preview_state_at`），不得用浏览器 `Date.now()` 与服务端时间比大小。响应丢失时的点击基线只用于 10 秒受理确认窗，不得传给 `≥` 语义的判代函数。
- **受理确认窗不得凭一次回读下结论：** 后台任务的 `running` 写入可能晚于前端第一次回读（任务调度 + 写锁等待），且 `refetchQueries()` 默认吞掉取数失败——确认窗只读**轮询落地后的缓存**，并依赖时钟 state 触发复核。
- **批量清错的一次写：** 只清旧 `preview_error`、不写 `running`；写盘放在登记之后的后台任务里，登记前不得有 await。
- **提交点三种结局：** 已提交、未执行（分镜文件不存在）、抛错（读盘/写盘失败）——后两种都不得按成功返回、不得标 dirty，尽力删除刚本地化的文件；只有分镜仍存在且可写时才保证 error 落盘。
- **存本地失败的取舍：** 不得留下「`preview_state=done` + 只有临时地址」的组合；具体取舍见 D6。
- **上传版本化不做删除：** 旧上传文件一律保留（D7），不扩任何清理 helper 的前缀；正式文件先落位、再提交分镜，回滚只删本次新文件。
- **静帧 key 变更的连带影响：** key 变化会让已有静帧缓存一次性失效（重渲一次），必须在 changelog 写明，不得静默上线；它是元数据失效，不是内容寻址。

## 1. 范围与成功标准

### 1.1 In scope

1. 任务级三入口（`/recompose`、`/re-render`、`/render`）在同任务有预览在途时同步 409；预览两入口在同任务管线在途/启动中时同步 409（双向原子）。
2. 单帧预览在 202 前同步受理，按 `started_at` 结案；响应丢失时经 10 秒受理确认窗区分「未受理」与「已受理」；重生请求的网络失败/5xx 不再立刻释放等待，也不被上一轮终态提前结案。
3. 批量预览重试能真正等到结果（派发后一次清旧错误 + 前端乐观清错）；预览在途删帧时前端立即收口；分镜页补预览时钟，5 分钟兜底真正按时触发。
4. 预览提交未执行或抛错时清理刚本地化的文件、不按成功返回；预览图存本地失败不再标「完成」，本地化半写不留残片。
5. 上传替换写操作专属文件名，不再覆盖共享同一文件的兄弟帧；旧文件保留（可独立裁剪）。
6. 静帧缓存 key 加入本地素材大小与修改时间，同名替换后静帧能更新（可独立裁剪；新上传路径本身已变，此项主要覆盖存量固定路径）。
7. 文档收尾：修正隔离计划里与 Task 5A 裁剪不一致的措辞，勾销 backlog 中本批修掉的条目。

### 1.2 Out of scope

- 不实现操作代际 / attempt 体系与操作 ID（见 pending 代际计划）；锚点复用重生的 `started_at` 形态。
- 不给分镜加稳定 ID，不把在途登记外置到数据库或缓存。
- 不删除旧上传文件，不做上传文件的垃圾回收（D7）。
- 不改锁外整文件写回（backlog 129 行）与孤儿清理按帧号通配（127 行）——理由见 §7。
- 不接 Remotion 静帧提交后自动刷新（Task 5A，用户已决定裁掉）与帧条成片缩略图自动重渲（128 行，同族）。
- 不改全量渲染、QC、字幕、音频、供应商、worker、模板、config、数据库；不改项目 LOGO 固定路径的缓存 key（§7）。
- 不做 `service.py` / 路由 / 前端大组件的拆分。

### 1.3 完成后的核心不变量

1. 同任务有预览在途时，三个任务级入口一律 409；同任务管线在途或启动中时，两个预览入口一律 409；两边都不启动任何管线、不写任何登记。
2. 单帧预览的 `running` 在 202 返回前已落盘；点击预览后，只有 `preview_state_at` 不早于本轮 `started_at` 的终态才结案，上一轮的 `done`/`error` 不得触发结案或成功提示。
3. POST 响应丢失时，10 秒内出现 `running` 或更晚终态 → 按已受理继续跟踪；否则判未受理，释放等待并提示「未送达」——不弹「画面已更新」，也不空等 5 分钟。分镜页数据长期不变时，5 分钟兜底仍按时触发。
4. 批量重试的帧在结果出来前保持「未结案」，页面持续轮询；结果出来（出图或新错误）后结案。
5. 预览在途期间目标帧被删 → 前端立即释放等待，不空转轮询。
6. 预览提交未执行或抛错 → 不返回成功、不标 dirty，尽力删除刚本地化的文件；分镜仍存在且可写时落 `preview_state=error` + 用户可读文案。
7. 预览图存本地失败 → 不得出现「`preview_state=done` 且只有临时地址」的帧，磁盘上不留半写残片。
8. 上传替换后，共享同一旧文件的兄弟帧字节不变；分镜提交时正式文件必已落位；旧上传文件保留。
9. 同名同扩展名的上传替换后，文件大小或修改时间变化 → 静帧缓存 key 变化，重新请求得到新渲染。

## 2. 问题清单与方案决策

### 2.1 问题清单（行号按 `4a86cfc8`）

| 编号 | 问题 | 证据 | 用户可见后果 | 严重度 | 归属 |
|---|---|---|---|---|---|
| P5 | 任务级入口与预览在途互相看不到 | 任务级入口预检只查 `_regen_inflight`：`routers/video_gen.py:2489`、`:2527`；`/render` 无预检：`:2430-2448`；管线启动后要等信号量才写 running：`_shared/task_framework/service.py:871-900`，`_active_tasks` 登记在 service 内 DB 读取与远程探测之后：`service.py:2605`；预览路由只在入口读一次任务状态、不查 `_active_tasks`：`routers/video_gen.py:2555-2561`。预览提交后删无人引用的旧文件：`service.py:4882-4884`；草稿渲染按「已有期望类型视觉」跳过帧：`frame_ops.py:26-41`、`service.py:4553`；worker 合成时才读本地文件、缺文件回落远程地址或出占位：`video_gen_segmented.py:77-103`、`video_gen_mixed.py:190-209`、`video_gen_ai_visual.py:269-274`；渲染按钮未受预览等待限制：`video-gen-storyboard.tsx:1223` | 两个方向都坏：批量预览没跑完就点「开始渲染」，被跳过的帧在成片里变成占位黑场或下载失败（改前原地覆盖同一文件不会坏——**隔离批新引入的失败模式**）；反过来，重合成通过预检后在远程探测期间被预览插入，同样产出旧 payload。重渲染收尾的整份写回（`service.py:3495`）还会把刚提交的预览结果还原成旧图（backlog 129 行） | 中高 | Task 1 |
| P3 | 批量预览重试「秒结案」 | 批量不清旧 `preview_error`：`routers/video_gen.py:2693-2724`；前端把「有 `preview_error`」当已结案：`previewAll.ts:101-105`；未结案数为 0 即停轮询：`video-gen-storyboard.tsx:979-995`、轮询开关 `:832`；按钮文案邀请重试：`previewAll.ts:46-50` | 点「失败 N 帧，点击重试」后页面立刻认为批量完成、停止轮询；后端在重试，新图要刷新或切回窗口才出现 | 中 | Task 3 |
| P1 | 单帧预览结案不区分轮次 | 结案只看终态：`previewAll.ts:59-66`；网络失败保留 pending 并立即回读：`hooks.ts:621-634`；成功/失败写入点不刷新 `preview_state_at`：`service.py:4850-4870`、`:4892-4909`；`running` 由后台任务而非路由写：`routers/video_gen.py:2582`、`:2593-2599`，还要等写锁：`service.py:1997-2002`；`already_running` 不带 `started_at`：`:2570-2571`；分镜页结案 effect 没有时钟 state（详情页有 `regenClock`：`video-gen-detail.tsx:440-444`）：`video-gen-storyboard.tsx:938-1002`；前端类型没有 `preview_state_at`：`types.ts:158` | POST 因网络失败没到服务端时，回读拿到上一轮的 `done` → 立刻结案并弹「画面已更新」，实际没有新图。另一标签页已完成瞬间再点得到 `already_running` 却等不到更晚终态 → 5 分钟超时。服务端后台丢失（进程重启）时分镜页数据不再变化，effect 不重跑，5 分钟兜底也不触发——转圈不止。根因自 2026-09-07 状态机起就存在 | 中 | Task 2 |
| P2 | 重生请求网络失败/5xx 立刻释放等待 | `hooks.ts:479-488` 对所有错误调 `onSyncError`；`api.ts:260` 抛无 status 的 `Error`；`regenTrack.ts:56` 在没有 `started_at` 时任何终态都算结案；重生每次写状态都刷新 `regen_state_at`：`service.py:5057-5080`（终态带新时间戳，后端无需改） | 网络抖动时页面以为没开始、不再跟踪；服务端其实已在重生，结果要刷新才看到。预览已修、重生没修 | 中偏低 | Task 2 |
| P8 | 上传替换写固定文件名 | `routers/video_gen.py:3241`、`:3251`，响应也回固定名：`:3299`；拆帧逐段继承视觉三字段不复制文件：`service.py` T1 段；先提交分镜再 rename：`:3271-3290` | 对帧号与文件名一致的那一帧上传时原地覆盖该文件，拆帧后共享它的兄弟帧一并被换（backlog 126 行）；版本化后若 rename 失败，分镜会引用从未存在的文件 | 中 | Task 5 |
| P4 | 预览在途删帧时前端无「帧已消失」分支 | 删除按钮不受预览等待限制：`video-gen-storyboard.tsx:404-413`；结案循环无 `!f` 分支：`:938-972`；后端不向其他帧写错误：`test_frame_preview_writeback_isolation.py:373-389`；详情页重生已有正确范例：`video-gen-detail.tsx:456-468` | 删掉正在预览的那一镜 → 转圈到超时；删中间镜 → 错误标记或等待落到序号相同的另一帧上 | 中偏低 | Task 3 |
| P7 | 预览图存本地失败仍标「完成」 | `service.py:4863-4870`：`_rel` 为空时仍写 `preview_state="done"`，只留会过期的临时地址；同函数注释自述临时地址过期会导致渲染下载失败黑场：`:4833-4836`；本地化半写异常时不清残片：`ai_image.py:272-284` | 预览显示成功，但地址过期后缩略图裂开，重新合成时可能下载失败；磁盘可能留下半写文件 | 中偏低 | Task 4 |
| P9 | 静帧缓存 key 只哈希素材路径 | `pipelines/remotion_course_props.py:703-717` | 同名同扩展名的上传替换后路径不变、key 不变，静帧恒为旧渲染，手动点刷新也命中旧缓存（backlog 125 行） | 中偏低 | Task 6 |
| P6 | 预览提交未执行或抛错时按成功处理 | `_update_storyboard` 文件不存在时静默返回：`service.py:1994-1996`；调用方据此继续标 dirty 并返回 URL：`:4872-4890`；删任务不检查预览在途且直接删目录：`:2824-2835` | 删任务时预览「成功」返回（用户已看不到），本地化会把 `visuals/` 重建出来留下孤儿目录；`_update_storyboard` 抛错时新文件不清理，直到该帧下次重生或放弃 | 低 | Task 4 |

### 2.2 评审决策记录

| 编号 | 决策 | 结论 | 理由 |
|---|---|---|---|
| D1 | 任务级入口用 409 还是让渲染强制重生在途预览的帧 | **409**（`/recompose`、`/re-render`、`/render` 三入口） | 强制重生要往 payload 加字段并改 `frames_to_regenerate` 口径，改动面更大；409 与既有 `_regen_inflight` 预检同形、可逆、风险最低。代价是用户需等在途预览结束（单帧几十秒；批量预览可能数分钟），文案要说清在等什么 |
| D11 | 任务级与预览只做单向 409，还是双向原子 admission | **双向原子**：三入口在通过预览检查后同步登记「启动中」标记（持有到 service 调用返回——此时管线已登记 `_active_tasks`，`service.py:2605`）；预览两入口在**与自身登记同一段同步代码**里检查「启动中」标记与 `_active_tasks`，命中 409。`/render` 先鉴权（`get_task` 归属校验）再检查，避免向非属主泄露镜号 | 只做单向时，「重合成通过预检 → 等远程探测/信号量（状态仍是 ready）→ 预览插入」仍能产出 P5 的坏成片（第二轮复核指出，状态门兜不住）。双向同步登记/检查后两个方向都原子。`run_pipeline_for_tool`（agent 工具直接起管线，`service.py:5949-6027`）不纳入：它在 `service.py`（PR1 禁改）且渲染的是 agent 自己创建的任务，与人类用户在同一任务上点预览属跨执行者的罕见交叠——登记 backlog（§7） |
| D2 | 结案按轮次用什么锚点 | **202 返回的 `started_at`**：预览路由在返回 202 前同步写 `running`（沿用重生入口的占位 Future 形态保证「检查 + 登记」原子），`started` 与 `already_running` 都返回该时间戳；前端 `isPreviewResolved(f, startedAt)` 采用 `isRegenResolved` 同款 `≥` 判代；两个终态写入点都刷新 `preview_state_at`。响应丢失（网络失败）拿不到 `started_at` → 走 D3 的受理确认窗 | 纯「点击时基线 + 严格大于」有三种兑现不了「只认本轮终态」：批量预览留下的存量终态没有时间戳；基线喂给 `≥` 判代会在 POST 失败前被轮询提前结案；另一标签页在 done 落盘到 inflight 摘除之间点击，`already_running` 永远等不到更晚终态。重生入口的同步受理 + `started_at` 是已验证形态，响应形态只加一个字段。代价：预览路由段进入 PR2 allow；`_preview_frame_bg` 不再写 running |
| D3 | 响应丢失后如何区分「未受理」与「已受理」 | **不凭一次回读下结论**：非 4xx 失败 → 保留 pending，提示「网络异常，正在确认预览是否已受理…」，记 10 秒受理确认期限；之后每次轮询落地复核——帧为 `running`、或终态时间戳晚于点击时的 `preview_state_at` 基线（严格大于）→ 已受理，转入正常跟踪；期限内仍无变化 → 判未受理，释放并提示「预览请求未送达，请重试」。回读本身失败不触发判定（只读轮询落地后的缓存）。重生同口径（基线取点击时的 `regen_state_at`，确认窗用详情页既有的 `regenClock`） | 路由只创建后台任务，`running` 由后台任务调度后才写、还要等写锁——前端第一次回读完全可能早于它；`refetchQueries()` 默认吞掉取数失败，直接读缓存会把「GET 仍失败」误判成「无状态」。丢掉一个已付费预览的跟踪（用户重试 = 双倍付费）比多等 10 秒更糟。D2 的同步受理把窗口压到「写锁等待」量级，10 秒（约 3 个轮询周期）足够覆盖 |
| D4 | 批量预览是否写 `preview_state=running` | **不写**，只在后台任务读到快照后做一次清旧 `preview_error` 的锁定写 | 批量结案走 `unresolvedPreviewCount`（无图且无错误即未结案），清错已足以修 P3；写 `running` 的生命周期闭合不了——`_one` 对上传/重生在途/已有视觉的提前 return、快照缺失直接 return 都会让帧滞留 running，尾帧排队超 10 分钟还会被 GET 侧折算成瞬时 error |
| D12 | 批量清错写盘放在哪 | **`_preview_all_bg` 成功读到快照之后、创建帧任务之前**，经 `svc._update_storyboard` 一次写；路由「去重检查 → 登记 `_preview_all_running`」之间保持零 await | 放在路由登记前会引入 await：两个并发 `/preview-all` 都通过去重检查后各启一个循环，后写者覆盖登记、旧 bg 的 finally 还会摘掉新登记。放后台任务里不破坏原子性，前端乐观清错盖住回读落地前的窗口；用既有 `_update_storyboard` 不必新增 service 方法（PR3 不碰 `service.py`） |
| D5 | 预览在途时是否禁用增删帧 | **不禁用**，只补「帧已消失立即收口」；索引漂移保留为已知边界 | 批量预览可能跑数分钟，禁掉结构性操作体验代价大；根治需要稳定帧 ID（§7 显式推迟） |
| D14 | 分镜页是否补预览时钟 | **补**：结案 effect 加一个与详情页 `regenClock` 同款的 5 秒 tick state | 现状数据长期不变时 effect 不重跑，`isPreviewTimedOut` 与批量「5 分钟无进展」只在别的依赖变化时才被评估；D3 的受理确认期限也需要时钟触发复核。不做时钟，兜底与确认窗都是空话 |
| D6 | 预览图存本地失败怎么处置 | **不写 `visual_url`、保留旧图、落 `preview_state=error` + 文案**（已生成的临时图丢弃） | 「done + 只有临时地址」会让后续合成踩过期地址；如实报错让用户重试最安全。代价是丢弃一次已付费的图——**请用户确认**；备选是保留临时地址并记降级 sidecar（不推荐：sidecar 挡不住合成时下载失败） |
| D7 | 上传版本化后旧上传文件是否删除 | **不删除**（r1 的「无人引用时删除」撤回） | 全帧引用检查保护不了「在途重生失败回滚要恢复的引用」：A/B 共享用户原图 O，A 重生保存旧路径 O 并写入待验收新结果，此时只剩 B 引用 O；并发的上传替换 B 让 O 无人引用而被删；A 后置验收失败把路径恢复成已删除的 O（`_restore_frame_visual` 不检查文件存在，`service.py:5166-5178`）。旧文件只多占磁盘，兄弟帧覆盖问题已由版本化修掉；安全回收另立（§7） |
| D13 | 上传版本化后的提交顺序 | **临时文件先 rename 到 UUID 正式名，再锁内提交分镜**；updater 返回未应用（分镜已删/帧在途 409）或提交抛错时删除本次新文件；提交成功后 `add_dirty_frame`/`touch_task` 失败不删文件（视觉已提交，不伪造回滚） | 沿用「先提交分镜再 rename」时，UUID 目标名是全新路径，rename 失败或进程在两步间退出会留下悬空引用；固定名时代同扩展名旧文件的偶然兜底在 UUID 后不存在。目标名已唯一，先落位不会覆盖任何现有文件 |
| D8 | 静帧 key 加什么指纹 | **本地文件大小 + mtime_ns**——元数据失效，不是内容指纹 | 读文件算哈希对大视频帧代价高；size 或 mtime 变化即换 key 足以覆盖「同名替换」。承诺只到这一步：等长且 mtime 不变的替换不换 key，同字节重写会换 key。对新上传，Task 5 的 UUID 路径本身就会换 key，本项主要覆盖存量固定路径 + 错误旧缓存。代价是已有静帧缓存一次性失效（重渲一次） |
| D9 | 孤儿清理按帧号通配是否改成全目录扫描 | **不改，显式推迟** | 全目录扫描会删掉其他帧在途操作刚本地化、尚未提交进 storyboard 的文件（不在引用集合里），把一次正常操作变成悬空路径；当前实现只漏清、不误删 |
| D10 | 与 pending 代际计划的先后 | **本计划先做**，代际计划后做 | 本计划对三入口的改动是「加同步预检 + 启动中标记」，与代际计划的受理/产物目录改造不冲突但路径重叠；先做小的可尽早消掉坏成片风险。若用户决定先做代际计划，则 Task 1 并入其中，其余 Task 仍按本计划串行 |

### 2.3 与 pending 操作代际计划的关系

- 两计划都改 `/recompose`、`/re-render`、`/render` 三个入口与 `service.py`，**必须串行，不得并行派发**。
- 代际计划明确「单帧重生、批量配音、预览等不改变代际语义」，因此本计划的受理锚点与任务级 409 都不依赖它，它也不兜底本计划修的问题。
- 本计划不改任务级产物的固定路径（`output.mp4` / `thumbnail.jpg`），不与代际计划的 generation/attempt 目录协议抢语义。

### 2.4 评审修订记录（r2，按第二轮独立复核逐条核实）

| # | 复核意见 | 核实 | r2 处理 |
|---|---|---|---|
| 1 | D3「一次旧状态回读 = 未受理」可能丢掉已启动的付费预览；`refetchQueries()` 吞掉取数失败 | 成立：`running` 由后台任务调度后写（`routers/video_gen.py:2593-2599`），还要等写锁（`service.py:1997-2002`）；TanStack `refetchQueries` 默认不抛取数错误 | 撤回「一次回读即判定」：D2 改为路由同步受理 + `started_at`；D3 改为 10 秒受理确认窗，只读轮询落地后的缓存；失败提示分两段（先「确认中」、后结论）。「operation ID」方案不采纳——比所需重，`started_at` 是重生入口已验证的形态 |
| 2 | 时间戳方案三类漏洞：存量无时间戳终态、基线喂 `≥` 被轮询提前结案、`already_running` 等不到更晚终态 | 三条均成立（批量终态无 `_at`；`isRegenResolved` 用 `≥`；done 落盘到 inflight 摘除之间有 `add_dirty_frame` 等待） | 锚点改为 202 `started_at`（`≥`），`already_running` 也返回它；点击基线只用于确认窗的严格大于，**不**传给判代函数；存量无 `_at` 的终态在确认窗内无变化即判未受理（不再假成功） |
| 3 | Task 1 的窄竞态状态门兜不住；`run_pipeline_for_tool` 未纳入 | 成立：管线要等信号量才写 running，`_active_tasks` 登记在 DB 读取与远程探测之后 | 采纳双向原子 admission（D11）；`run_pipeline_for_tool` 明确不纳入并给理由，登记 backlog |
| 4 | PR3 在登记前新增 await 破坏去重原子性；allow 禁改 `service.py` 却要新增方法 | 均成立 | 采纳：写盘移入 `_preview_all_bg`（D12），经既有 `_update_storyboard`，不新增 service 方法；补写锁被占用时的双请求并发测试 |
| 5 | D7 可能删除在途重生待恢复的用户原图 | 成立：`_restore_frame_visual` 不检查文件存在，跨帧交错可复现 | 采纳：撤回删除（D7），Task 5 只做版本化 + 提交顺序（D13） |
| 6 | 上传沿用「先提交分镜后 rename」会留悬空路径 | 成立：UUID 目标名没有旧文件兜底 | 采纳 D13 |
| 7 | 批量 running 生命周期不闭合；分镜页无时钟、5 分钟兜底不会按时触发 | 均成立：`_one` 提前 return / 快照缺失 return 不清 running；`video-gen-storyboard.tsx:938-1002` 的 effect 无时钟依赖 | 采纳：D4 改为只清错；D14 补预览时钟 |
| 8 | Task 4 异常终态承诺过强；本地化半写无清理；D6 会打红既有测试 | 均成立：error 回写依赖同一个 `_update_storyboard`；`ai_image.py:272-284` 异常路径不清残片；`test_video_gen_preview_state.py:73-94` 的 `_no_localize` 桩返回 None 却断言 done | 采纳：承诺收窄为「不返回成功、不标 dirty、尽力清理」；`ai_image.py` 进入 PR4 allow 并在异常路径删本次目标文件；该测试迁移列入 Task 4 |
| 9 | PR6 是元数据失效不是内容指纹；与 Task 5 功能重叠；LOGO 固定路径未覆盖 | 成立 | 采纳：D8 改措辞与承诺；Task 6 标注主要覆盖存量；LOGO 登记 §7 |
| 10 | 清单矛盾：Task 1「配音在途正常受理」与既有 409 冲突；PR4/PR5 测试迁移不在 allow；pending→plans 移动缺失；backlog 勾销分散且不在 allow；`/render` 检查先于鉴权 | 均成立 | 逐项修正（见 Task 0/1/4/5/7 与 §3） |

## 3. 串行 PR 与路径边界

| 批次 | 允许路径（allow） | 禁改路径（ban） | 共享基座触达 |
|---|---|---|---|
| PR1 任务级与预览双向 admission | `backend/app/gateway/routers/video_gen.py`（三个任务级入口的预检与「启动中」标记段；`preview_frame_visual` 与 `preview_all_frames` 的登记段）；`backend/tests/test_task_level_preview_guard.py`（新建）；`backend/tests/test_preview_async_endpoint.py`、`test_preview_all_endpoint.py`（既有用例按新 409 调整）；本计划与 PR1 changelog | `service.py`、前端、worker、config、模板、上传端点、pending 代际计划 | 是，`routers/video_gen.py`，PR1 独占 |
| PR2 同步受理与按轮次结案 | `backend/app/gateway/routers/video_gen.py`（`preview_frame_visual` 与 `_preview_frame_bg` 的受理段）；`backend/app/gateway/video_gen/service.py`（预览成功 updater 与 `_write_preview_error` 写 `preview_state_at`）；`backend/tests/{test_preview_round_settle.py,test_video_gen_preview_state.py,test_preview_async_endpoint.py}`；`frontend/src/core/video-gen/{api.ts,hooks.ts,previewAll.ts,types.ts,regenTrack.ts}`；`frontend/src/components/workspace/video-gen/{video-gen-storyboard.tsx,video-gen-detail.tsx}`；`frontend/tests/unit/...`（相关新建/修改）；PR2 changelog 与本计划 | 任务级入口段、上传端点、worker、config、模板、`previewAll.ts` 的三个计数函数、pending 代际计划 | 是，`service.py` + 预览路由段 + 前端数据层与两页，PR2 独占 |
| PR3 批量重试结案与删帧收口 | `backend/app/gateway/routers/video_gen.py`（`_preview_all_bg` 清错段与注释）；`backend/tests/{test_preview_all_endpoint.py,test_preview_all_retry_settle.py}`（后者新建）；`frontend/src/core/video-gen/hooks.ts`（`usePreviewAll` 乐观清错）；`frontend/src/components/workspace/video-gen/video-gen-storyboard.tsx`（结案循环缺失帧分支）；相关前端单测；PR3 changelog 与本计划 | `service.py`、任务级入口、单帧预览入口、上传端点、worker、config、模板、`previewAll.ts` 计数函数 | 与 PR2 串行（同触 `hooks.ts` 与分镜页） |
| PR4 提交失败清理与存本地失败 | `backend/app/gateway/video_gen/service.py`（`_generate_frame_preview` 提交段、`_update_storyboard` 返回值）；`backend/app/gateway/video_gen/visual_sources/ai_image.py`（`_localize_image` 异常路径清残片）；`backend/tests/{test_preview_commit_cleanup.py,test_video_gen_preview_state.py}`（前者新建、后者迁移本地化桩）；PR4 changelog 与本计划 | 路由、前端、worker、config、模板 | 是，`service.py`，PR4 独占 |
| PR5 上传版本化（可独立裁剪） | `backend/app/gateway/routers/video_gen.py`（上传段）；`backend/tests/test_upload_visual_versioning.py`（新建）；`backend/tests/{test_frame_upload.py,test_video_gen_storyboard_writes.py,test_frame_regenerate_target_outcome.py,test_frame_regenerate_visual_isolation.py}`（断言上传端点输出文件名的既有用例）；PR5 changelog 与本计划 | `service.py`（不改任何清理 helper）、前端、worker、供应商、config、模板 | 与 PR1/PR3 同文件 → 串行 |
| PR6 静帧 key 元数据指纹（可独立裁剪） | `backend/app/gateway/video_gen/pipelines/remotion_course_props.py`（`key_material` 段）；`backend/tests/test_remotion_course_props.py`；PR6 changelog 与本计划 | 前端、模板、worker、供应商、config | 独立文件 |
| 收尾（Task 7） | 本计划、`docs/findings-backlog.md`（勾销本批条目）、隔离计划 §4/§5 措辞订正、三份以上 changelog 的状态头 | 任何代码 | 纯 docs |

若必须触碰 ban 路径，停止并先修订本表；不得先改后补授权。每个 PR 的收尾步骤相同：全量门禁 → 对应变异验证 → 一笔 `docs(video-gen)` 提交收录 changelog 与本计划勾选 → 按根 `AGENTS.md` 的 PR 评审流推送、建 PR、等 CI 与 AI 评审、`gh pr merge --rebase` 合入。推送前执行 `git diff --name-only origin/main...HEAD`，确认清单包含实现与测试文件而不只是文档。backlog 勾销统一留到 Task 7 的收尾 docs 提交，各 PR 不改 `docs/findings-backlog.md`。

---

### Task 0：执行基线与前置确认（不新增 PR）

- [x] **Step 1：取得用户授权并记录基线。** 按约定把本计划从 `docs/plans/pending/` 移到 `docs/plans/`（纯 docs 提交直推 main），在干净 main 记录 `EXEC_BASE_SHA=$(git rev-parse HEAD)`；执行 `git diff 4a86cfc8 --stat` 与 `git status --short` 评估漂移；确认 §2.2 中需用户拍板的 D6（存本地失败丢弃已付费图）结论。
- [x] **Step 2：确认单进程前提。** 向用户确认部署侧 `GATEWAY_WORKERS` 仍为 1；若已大于 1，Task 1 的双向 admission 与 Task 2 的受理确认同样失效，先停止并升级方案（跨进程登记）。
- [x] **Step 3：复核本计划引用的写入点与测试消费者。** 重查 `_preview_inflight` / `_preview_all_running` / `_active_tasks` 的全部读写点、`preview_state_at` 的全部写入点、`isPreviewResolved` / `isRegenResolved` 的全部调用点、上传端点的固定名断言；确认 pending 代际计划未合入（若已合入，先修订 Task 1 与 D10）。
- [x] **Step 4：建立隔离工作区并过计划门禁。** 使用 `using-git-worktrees`；运行 `python3 scripts/check_docs_convention.py`，预期 `OK`。

### Task 1（PR1）：任务级与预览入口双向原子 admission

**Files：**

- Modify：`backend/app/gateway/routers/video_gen.py:2430-2448`（`/render`）、`:2460-2500`（`/recompose`）、`:2508-2538`（`/re-render`）、`:2566-2582`（`preview_frame_visual` 登记段）、`:2616-2646`（`preview_all_frames` 登记段）
- Create：`backend/tests/test_task_level_preview_guard.py`
- Modify（既有用例调整）：`backend/tests/test_preview_async_endpoint.py`、`test_preview_all_endpoint.py`

**Interfaces：**

- 新增私有 helper：`_task_preview_inflight(task_id) -> list[int]`（单帧 `_preview_inflight` 的键；批量 `_preview_all_running` 只报任务级在途，不逐帧展开）与 `_task_preview_guard_detail(...)`；新增模块级 `_task_level_starting: set[str]`（任务级「启动中」标记）。
- 任务级三入口：先鉴权（`/render` 在路由内补 `task = await svc.get_task(task_id, user_id)`，为 None 即 404——归属校验先于任何含镜号的文案），再与既有 `_regen_inflight` 预检同一段同步代码里做预览检查，命中即 `raise HTTPException(status_code=409, detail=...)`；通过后**同一同步段**登记 `_task_level_starting.add(task_id)`，调用 service，返回前 `discard`（service 返回时管线已登记 `_active_tasks`）。
- 预览两入口：单帧在 `key in _preview_inflight` 检查的同一段同步代码里、批量在 `_preview_all_running` 检查的同一段里，同步检查 `task_id in _task_level_starting or _active_tasks.get(task_id) 未完成` → 409 `任务正在合成中，请等待完成后再生成预览图`；命中不登记。
- 文案（用户向中文，含镜号、1 基升序、`、` 分隔）：`第 {镜号列表} 镜正在生成预览图，请等待完成后再{重新合成|重新生成画面|开始渲染}`；批量在途时用 `本任务正在批量生成预览图，请等待完成后再…`。
- 只认预览在途：`_regen_inflight` 既有预检保持原样与原文案；`audio_only`、批量配音不进新 guard。
- 前端零改动：三处 mutation 与两处预览 mutation 的 `onError` 已直接 toast 后端 detail。

- [x] **Step 1：写失败测试。** 走真实路由，用 Event 挂起 Provider 或 bg：(a) 单帧预览在途时 `/recompose`、`/re-render`、`/render` 各返回 409，文案含镜号，`svc._active_tasks` 无新增、`_task_level_starting` 无残留；(b) 批量预览在途时三入口 409 且文案为批量口径；(c) 反方向：`/recompose` 通过预检后挂在 service 调用上（桩住 `svc.recompose_task`），期间单帧与批量预览各返回 409 且不登记；`_active_tasks` 已有未完成管线时同样 409；(d) 对照：`audio_only` 在途不触发新 guard；**批量配音在途仍被既有 `_regen_inflight` 预检 409（原文案）**，不是「正常受理」；无预览在途时三入口行为与修前一致；(e) `/render` 对非属主任务返回 404 而非 409。不得依赖 sleep 猜时序。
- [x] **Step 2：确认 RED。** 执行 `cd backend && uv run pytest tests/test_task_level_preview_guard.py -q`；必须看到两方向都未拒绝的真实失败。
- [x] **Step 3：实现。** 按 Interfaces 加 helper、标记与两方向同步检查；不改 service、不改前端。
- [x] **Step 4：确认 GREEN 并跑相关回归。** 重跑 Step 2，再执行 `cd backend && uv run pytest tests/test_task_level_preview_guard.py tests/test_preview_async_endpoint.py tests/test_preview_all_endpoint.py tests/test_video_gen_status_gates.py tests/test_frame_visual_operation_conflicts.py tests/test_frame_regenerate.py tests/test_frame_regenerate_target_outcome.py -q`。
- [x] **Step 5：本地提交。** `fix(video-gen): 任务级入口与预览入口互为原子准入，遇对方在途即 409`。
- [x] **Step 6：全量门禁与变异验证。** 后台执行 `cd backend && uv run pytest tests/ -q` 全绿、`python3 scripts/check_docs_convention.py` 为 `OK`；变异：移除任一方向检查 → 对应用例 RED，还原后 GREEN。记录关键输出行。
- [x] **Step 7：changelog、勾选、推送与合入。** 写 `docs/changelog/changelog-<执行日>-video-gen-preview-round-and-task-guard-pr1.md`（含「验收记录」与未验证边界：单进程前提、`run_pipeline_for_tool` 未纳入、未部署）；勾选本计划；按 PR 评审流合入。

### Task 2（PR2）：同步受理 + 单帧预览与重生按轮次结案

**Files：**

- Modify：`backend/app/gateway/routers/video_gen.py:2566-2607`（`preview_frame_visual` 与 `_preview_frame_bg`：同步写 running、占位、`started_at`；bg 不再写 running）
- Modify：`backend/app/gateway/video_gen/service.py:4850-4870`（成功 updater 写 `preview_state_at`）、`:4892-4909`（`_write_preview_error` 写 `preview_state_at`）
- Create：`backend/tests/test_preview_round_settle.py`
- Modify：`backend/tests/test_video_gen_preview_state.py`（「bg 开始即写 running」用例改为「路由受理即写 running」）、`test_preview_async_endpoint.py`（响应形状加 `started_at`）
- Modify：`frontend/src/core/video-gen/types.ts:158`（帧类型补 `preview_state_at`；预览响应类型补 `started_at`）、`previewAll.ts:59-66`（`isPreviewResolved` 增加 `startedAt?` 参数，沿用 `isRegenResolved` 的 `≥` 判代；旧后端兼容腿只在无确认窗时生效）、`hooks.ts:604-636`（`usePreviewFrame`：`onAccepted` 回调；非 4xx 失败不调 `onSyncError`，交给确认窗）、`:451-490`（`useRegenerateFrame` 只对 4xx 调 `onSyncError`；非 4xx 标记确认窗）、`api.ts:260`（`regenerateFrame` 改抛 `VideoApiError`）
- Modify：`frontend/src/components/workspace/video-gen/video-gen-storyboard.tsx:774-812`（记锚点 `started_at` 与点击基线；`previewClock`）、`:938-1002`（结案循环：按锚点判代、确认窗复核、时钟依赖）；`video-gen-detail.tsx`（重生确认窗，复用 `regenClock`）
- Test：`frontend/tests/unit/core/video-gen/{previewAll.test.ts,regenTrack.test.ts}`、`frontend/tests/unit/components/workspace/video-gen/{preview-sync-409-release.dom.test.tsx,video-gen-detail-regen-release.dom.test.tsx}`（改用真实 QueryClient + `getStoryboard` 桩按调用次序返回帧状态）

**Interfaces：**

- 后端受理：`preview_frame_visual` 在登记占位、确认无冲突之后、返回 202 之前 `await svc._set_preview_state(task_id, frame_index, user_id, "running")`（写 `preview_state_at` 并清旧 `preview_error`），`started` 与 `already_running` 都返回 `started_at`（= 该帧当前 `running` 的 `preview_state_at`）；并发请求遇到占位时等占位拿真实 `started_at`（沿用重生入口 `_RegenStarting` 的形态与取消处理）。写 running 失败 → 摘占位、不派发、抛错。`_preview_frame_bg` 不再写 running。批量路径不经过此段（见 D4）。
- 后端终态：两个终态写入点都写 `f["preview_state_at"] = datetime.now(UTC).isoformat()`（与 `_set_preview_state` 同格式）；不改 `_set_preview_state` 现有语义。
- 前端判代：`isPreviewResolved(f, startedAt?)` = 终态 且（无 `startedAt` → 旧语义；`preview_state_at >= startedAt`）。`usePreviewFrame.onSuccess(accepted, i)` → `onAccepted(i, accepted)`，分镜页把 `started_at` 记进 `previewStartedAtRef`（现有 5 分钟超时仍用它作起点）。
- 受理确认窗（D3）：非 4xx 失败 → `onError` 不释放，toast「网络异常，正在确认预览是否已受理…」，记该帧确认期限（10 秒后）与点击时基线；结案循环在每次数据更新与时钟 tick 时复核：帧为 `running`、或终态且 `preview_state_at` 严格晚于基线 → 已受理（已终态则直接结案并提示）；到期仍无变化 → 释放并 toast「预览请求未送达，请重试」。确认窗期间旧后端兼容腿（无 `preview_state_at` 即结案）对该帧不生效。
- 分镜页时钟（D14）：结案 effect 增加依赖 `previewClock`（`setInterval` 5 秒 tick，pending 或批量进行中才跑），使 5 分钟兜底与确认窗在数据不变时也能触发。
- 重生（同口径）：`regenerateFrame` 改抛 `VideoApiError(detail, status)`（message 不变）；`useRegenerateFrame.onError` 只对 4xx 调 `onSyncError`，非 4xx 交详情页确认窗：`regen_state === "running"` 或终态且 `regen_state_at` **严格晚于**点击时基线 → 已受理；到期无变化 → 释放并提示失败。**点击基线不得作为 `startedAt` 传给 `isRegenResolved`**（其 `≥` 会把上一轮终态当本轮）。重生侧后端不改。
- 不改：`already_running`（202）语义、5 分钟超时兜底、`previewAll.ts` 的三个计数函数、批量路径的结案口径。

- [x] **Step 1：写后端失败测试。** ① 路由返回 202 时盘面已是 `running` 且 `started_at` 等于帧上 `preview_state_at`；② 并发第二请求在占位期等到真实 `started_at` 而不是无时间戳的 `already_running`；③ 写 running 失败 → 不派发、不留在途登记；④ 成功与失败两条终态写入都刷新 `preview_state_at`。旧行为下 ①②④ RED。
- [x] **Step 2：写前端失败测试（真实 QueryClient）。** `getStoryboard` 桩按调用次序返回指定帧状态：① POST 以 `TypeError` 失败、第一次回读返回上一轮 `done` → **不释放**、提示「确认中」；第二次回读返回 `running` → 转为正常跟踪、读到本轮 `done` 后结案；② POST 网络失败、10 秒内数据始终不变（上一轮 `done`）→ 到期释放并提示「未送达」，无成功 toast；③ 从未预览过的帧（点击前无状态）同 ②；④ 存量终态无 `preview_state_at`（批量留下的）同 ②，不得假成功；⑤ `already_running` 返回 `started_at`，读到 `preview_state_at >= started_at` 的终态即结案；⑥ 旧后端兼容腿：202 成功且帧无 `preview_state_at` → 终态即结案；⑦ 服务端后台丢失（数据不变）→ 5 分钟兜底按时触发；⑧ 重生：网络失败后第一次轮询返回上一轮 `done` → 不结案；随后 `running` → 读到本轮终态才结案；到期无变化 → 释放并提示失败；4xx 仍直接立即释放。
- [x] **Step 3：确认 RED。** 后端 `uv run pytest tests/test_preview_round_settle.py -q`；前端 `cd frontend && pnpm exec vitest run tests/unit/core/video-gen/previewAll.test.ts tests/unit/components/workspace/video-gen/preview-sync-409-release.dom.test.tsx tests/unit/components/workspace/video-gen/video-gen-detail-regen-release.dom.test.tsx`。
- [x] **Step 4：实现。** 按 Interfaces 改预览路由受理段、后端两处终态写入点与前端数据层、两页接线；`api.ts` 的 `regenerateFrame` 改抛 `VideoApiError`。
- [x] **Step 5：确认 GREEN 并跑相关回归。** 后端重跑 Step 3 并加 `tests/test_video_gen_preview_state.py tests/test_preview_async_endpoint.py tests/test_preview_failed_recovery.py tests/test_preview_accounting_context.py tests/test_frame_preview_writeback_isolation.py tests/test_frame_visual_operation_conflicts.py`；前端加 `tests/unit/core/video-gen`（node 档全量）与 `legacy-preview-backend-wiring.dom.test.tsx`、`storyboard-no-auto-preview.dom.test.tsx`；`pnpm typecheck` 无错误。
- [x] **Step 6：本地提交。** `fix(video-gen): 预览同步受理并按本轮 started_at 结案，网络失败走受理确认窗`。
- [x] **Step 7：全量门禁与变异验证。** 后台串行执行 `cd backend && uv run pytest tests/ -q`、`cd frontend && pnpm check && pnpm test`、`python3 scripts/check_docs_convention.py`；变异四点各自 RED、还原后 GREEN：① 路由改回由 bg 写 running → 「202 时盘面已 running」RED；② 移除终态写入点的时间戳刷新 → ④ RED；③ `isPreviewResolved` 忽略 `startedAt` → ⑧ 同型用例 RED；④ 去掉确认窗（非 4xx 立即释放）→ ① RED。记录关键输出行。
- [x] **Step 8：changelog、勾选、推送与合入。** changelog 写明保证边界（单进程；锚点与终态时间戳同源服务端时钟；确认窗 10 秒；旧后端兼容腿只在无确认窗时生效）、**部署顺序（先发 Gateway、再发前端——见 Task 7 Step 6）**与未验证边界（未部署、未调付费 API）；按 PR 评审流合入。

### Task 3（PR3）：批量预览重试结案 + 预览在途删帧收口

**Files：**

- Modify：`backend/app/gateway/routers/video_gen.py:2661-2730`（`_preview_all_bg`：读到快照后一次清旧错；docstring 与注释）
- Create：`backend/tests/test_preview_all_retry_settle.py`
- Modify：`frontend/src/core/video-gen/hooks.ts:639-656`（`usePreviewAll` 成功时乐观清待生成帧旧 `preview_error`）
- Modify：`frontend/src/components/workspace/video-gen/video-gen-storyboard.tsx:938-1002`（结案循环补「帧已消失」分支）
- Test：`backend/tests/test_preview_all_endpoint.py`、`frontend/tests/unit/core/video-gen/previewAll.test.ts`、`frontend/tests/unit/components/workspace/video-gen/`（分镜页结案相关）

**Interfaces：**

- 后端（D4/D12）：路由保持「去重检查 → 登记 `_preview_all_running`」零 await；`_preview_all_bg` 成功读到快照之后、创建帧任务之前，经一次 `svc._update_storyboard` 对全部 `frame_indices` 帧 `pop` 旧 `preview_error`（不写 `running`）；快照缺失/损坏的既有 return 仍在它之前，不留任何状态。`_one` 不写状态。
- 失败与跳过语义不变：`_one` 单帧失败仍写 `preview_error`（本轮新错误）；空提示词仍写明确跳过态；画面重生在途的帧仍跳过且不写错误（走 5 分钟无进展兜底）。
- 前端：`usePreviewAll.onSuccess` 在 `onStarted` 之前，用 `clearFramePreviewError` 对「无 `visual_url` 且非用户上传」的帧做一次乐观清错，避免结案 effect 在回读落地前就判定完成；`previewAll.ts` 的计数定义不改。
- 删帧收口：结案循环中 `f === undefined` 且 `storyboardQuery.data` 已加载（`isSuccess`）→ 立即 `settlePreview(idx)`，不弹成功/失败 toast；数据未加载时不得误判（保持等待）。

- [x] **Step 1：写后端失败测试。** ① 帧 3 上一次失败留有 `preview_error`、无图；调 `/preview-all` → 后台任务启动后该帧 `preview_error` 已清、**无 `preview_state`**；Provider 挂起期间该帧在盘面上既无图也无错误；放行后按结果落 `done` 或新错误。② 对照：`_one` 不逐帧写状态（批量 3 帧只有一次清错写）；空提示词帧仍写跳过态；画面重生在途帧不写错误。③ **原子性：人为占住 `_sb_write_lock`，两个并发 `/preview-all` → 只启动一个循环**，`_preview_all_running` 只有一份登记、`generate_image` 调用数不翻倍。
- [x] **Step 2：写前端失败测试。** ① 真实 QueryClient：缓存里三帧都有旧 `preview_error`，`previewAll` 成功后 → `unresolvedPreviewCount` 立即 > 0（乐观清错生效）、轮询保持；结果到达后归零并停轮询。② 分镜页 dom：跟踪中的帧从数据里消失 → pending 立即释放、无成功/失败 toast；数据未加载时仍等待。
- [x] **Step 3：确认 RED。** 后端 `uv run pytest tests/test_preview_all_retry_settle.py -q`；前端定向 vitest。
- [x] **Step 4：实现。** 按 Interfaces 改后台任务清错与前端乐观清错、结案循环缺失帧分支；不改 `service.py`。
- [x] **Step 5：确认 GREEN 并跑相关回归。** 后端 `tests/test_preview_all_retry_settle.py tests/test_preview_all_endpoint.py tests/test_preview_async_endpoint.py tests/test_video_gen_preview_concurrency.py tests/test_frame_visual_operation_conflicts.py tests/test_video_gen_preview_state.py`；前端 `tests/unit/core/video-gen`（node 档）与分镜页相关 dom 用例；`pnpm typecheck`。
- [x] **Step 6：本地提交。** `fix(video-gen): 批量预览重试按本轮结案，预览在途删帧立即收口`。
- [x] **Step 7：全量门禁与变异验证。** 同 Task 2 Step 7；变异两点：① 去掉后台任务清错 → 重试用例 RED；② 去掉乐观清错 → 前端「回读前即停轮询」用例 RED。还原后 GREEN。
- [x] **Step 8：changelog、勾选、推送与合入。** changelog 明确措辞边界：批量撞帧（入口检查之后、派发之前才启动的画面重生）仍走 5 分钟无进展兜底，不得写成「批量撞车不再白等」。

### Task 4（PR4）：预览提交失败清理 + 存本地失败不标完成

**Files：**

- Modify：`backend/app/gateway/video_gen/service.py:1994-2002`（`_update_storyboard` 返回是否执行）、`:4842-4890`（本地化、提交、清理、dirty 段）
- Modify：`backend/app/gateway/video_gen/visual_sources/ai_image.py:272-284`（`_localize_image` 异常路径删除本次目标文件）
- Create：`backend/tests/test_preview_commit_cleanup.py`
- Modify：`backend/tests/test_video_gen_preview_state.py`（本地化桩返回 None 却断言 done 的用例，改为成功落盘的桩）
- Test：`backend/tests/test_frame_preview_writeback_isolation.py`、`test_preview_async_endpoint.py`、`test_preview_all_endpoint.py`、`test_ai_image_localize.py`

**Interfaces：**

- `_update_storyboard` 返回 `bool`（`True`=updater 已执行；文件不存在 → `False`，静默返回语义不变，其余调用方忽略返回值即零变化）。
- 预览提交点三种结局：
  - 已提交：现有流程不变（写视觉三字段、`preview_state=done`、清旧错误、按引用清理旧文件、按任务状态标 dirty）。
  - 未执行（返回 `False`）：删除刚本地化的文件，抛 `PreviewSupersededError`（文案：`分镜数据已不存在，本次预览未应用`）；不标 dirty、不返回 URL。分镜已不存在时调用方的 error 回写同样是空操作——保证的是「不返回成功、不标 dirty、尽力清理」，不承诺落 error。任务被删后 `_localize_image` 已重建的空 `visuals/` 目录无害，不额外清理。
  - 抛错（读盘/写盘失败）：`try/except` 捕获后删除刚本地化的文件再原样上抛；error 是否落盘取决于分镜是否仍存在且可写，同样不作承诺。
- 本地化半写：`_localize_image` 的 data URI 分支在异常路径删除本次目标文件（`rel` 已算出即可精确定位）后再返回 `None`；http 分支沿用既有重试语义不动。
- 存本地失败（D6）：`_localize_image` 返回 `None` 时**不写** `visual_url` / `local_visual_path` / `visual_type`（保留旧图），落 `preview_state="error"` + `preview_error`（文案：`预览图已生成但保存到本地失败，请重试`），不标 dirty、不返回 URL。

- [x] **Step 1：写失败测试。** ① 分镜文件在预览生成后被删（整份消失）→ 断言抛让位异常、刚本地化的文件已删除、不标 dirty；② `_update_storyboard` 抛错（桩成写盘失败）→ 断言新文件已删除且异常上抛；③ 本地化返回 `None` → 断言帧上无新 `visual_url`、`local_visual_path` 保持旧值、`preview_state="error"` 且文案匹配、不标 dirty；④ `_localize_image` 写盘抛错 → 目标文件不存在；⑤ 对照：正常成功路径与既有让位路径行为不变（`test_frame_preview_writeback_isolation.py` 全绿）。
- [x] **Step 2：确认 RED。** 执行 `cd backend && uv run pytest tests/test_preview_commit_cleanup.py -q`；必须看到「按成功返回」「孤儿文件残留」「本地化失败仍 done」「半写残片」的真实失败。
- [x] **Step 3：实现。** 按 Interfaces 改 `_update_storyboard` 返回值、预览提交段与 `_localize_image` 异常路径；不改其他调用方。
- [x] **Step 4：确认 GREEN 并跑相关回归。** 重跑 Step 2，加 `tests/test_frame_preview_writeback_isolation.py tests/test_preview_async_endpoint.py tests/test_preview_all_endpoint.py tests/test_preview_failed_recovery.py tests/test_preview_accounting_context.py tests/test_video_gen_preview_state.py tests/test_video_gen_preview_concurrency.py tests/test_ai_image_localize.py tests/test_regen_inherits_preview.py`。
- [x] **Step 5：本地提交。** `fix(video-gen): 预览提交未执行或失败时清理产物，存本地失败不再标完成`。
- [x] **Step 6：全量门禁与变异验证。** 后台 `cd backend && uv run pytest tests/ -q` 全绿；变异三点：① 让未执行路径按成功返回 → 用例 RED；② 恢复「本地化失败仍写 done」→ 用例 RED；③ 去掉 `_localize_image` 异常路径的删除 → 残片用例 RED。还原后 GREEN。
- [x] **Step 7：changelog、勾选、推送与合入。** changelog 写明 D6 的取舍（丢弃一次已付费的临时图）与用户确认结论，以及「异常终态只保证不成功、不脏、尽力清理」的边界。

### Task 5（PR5，可独立裁剪）：上传替换版本化文件名

**Files：**

- Modify：`backend/app/gateway/routers/video_gen.py:3231-3300`（dest / `_local_path` / 响应 `path` 命名；提交顺序改为先落位再提交；回滚删新文件）
- Create：`backend/tests/test_upload_visual_versioning.py`
- Modify（断言上传端点输出文件名的既有用例）：`backend/tests/test_frame_upload.py`、`test_video_gen_storyboard_writes.py`、`test_frame_regenerate_target_outcome.py`（上传 TOCTOU 用例：409 回滚删新文件、旧画面不动）
- Test：`test_frame_preview_writeback_isolation.py`、`test_frame_regenerate_visual_isolation.py`（用户上传相关用例不改——本批不删旧文件）

**Interfaces：**

- 目标文件名：`visuals/frame_{frame_index:03d}_{uuid4().hex}{ext}`；`_local_path`、`dest` 与响应里的 `path` 三处同步版本化。
- 提交顺序（D13）：临时文件先 `replace` 到 UUID 正式名 → 锁内 `_update_storyboard` 提交 → updater 返回未应用（分镜已删 / 帧在途 409）或提交抛错 → 删除本次正式文件再抛；提交成功后 `add_dirty_frame` / `touch_task` 失败不删文件（视觉已提交）。
- `frame_has_user_visual` 与前端 `isUserVisual` 的判据都是 `visuals/frame_` 前缀 + 无 `visual_url`，版本化后仍然成立，**不改判据**；全仓对上传文件名只有前缀判断、无 `frame_NNN` 解析（2026-12-04 核查）。
- 旧文件（D7）：**一律保留**，不扩任何清理 helper 的前缀；安全回收另立（§7）。
- 兼容：旧前端与旧数据不受影响（旧文件名仍可读、仍被引用）；不做存量迁移。

- [x] **Step 1：写失败测试。** ① 两帧共享旧上传文件 `visuals/frame_000.png`（拆帧继承形态），对帧号与文件名一致的那一帧上传新图 → 目标帧指向新版本化文件、兄弟帧路径与字节不变、旧文件保留；② 提交时帧在途 409 / 分镜已删 → 正式文件被删、旧画面不动、无残留；③ rename 失败 → 分镜不改、无残留；④ `frame_has_user_visual` 对版本化路径仍判为用户素材（预览不得覆盖）。
- [x] **Step 2：确认 RED。** 执行 `cd backend && uv run pytest tests/test_upload_visual_versioning.py -q`；必须看到兄弟帧字节被改写的真实失败。
- [x] **Step 3：实现。** 按 Interfaces 改命名与提交顺序；不改 `service.py`。
- [x] **Step 4：确认 GREEN 并跑相关回归。** 重跑 Step 2，加全部上传相关既有用例并迁移固定名断言（允许路径所列文件）。
- [x] **Step 5：本地提交。** `fix(video-gen): 上传替换落操作专属文件并先落位再提交，不再覆盖共享该文件的兄弟帧`。
- [x] **Step 6：全量门禁与变异验证。** 后台 `cd backend && uv run pytest tests/ -q` 全绿；变异：恢复固定文件名 → 兄弟帧字节用例 RED；恢复「先提交后 rename」→ 悬空路径用例 RED。还原后 GREEN。
- [x] **Step 7：changelog、勾选、推送与合入。** changelog 写明旧上传文件保留（磁盘只增不减）与提交顺序变化。

### Task 6（PR6，可独立裁剪）：静帧缓存 key 加元数据指纹

**Files：**

- Modify：`backend/app/gateway/video_gen/pipelines/remotion_course_props.py:703-717`（`key_material`）
- Test：`backend/tests/test_remotion_course_props.py`（新增 key 变化用例）

**Interfaces：**

- 当 `visual["path"]` 是任务目录内的本地相对路径时，向 `key_material` 的 `visual` 段加入 `{"size": st_size, "mtime_ns": st_mtime_ns}`（`task_dir / path` 存在时）；文件不存在或为远程 URL 时不加（保持现有 key 形状）。
- 承诺边界（D8）：大小或 mtime 变化即换 key；等长且 mtime 不变的替换不换 key，同字节重写会换 key。对新上传，Task 5 的 UUID 路径本身已换 key，本项主要覆盖存量固定路径 + 错误旧缓存。项目 LOGO 固定路径不在本项范围（§7）。
- key 变化的影响：已有静帧缓存一次性失效（重新请求会重渲一次），不迁移、不清理旧缓存文件。
- 不改静帧 API、不改模板、不改前端刷新时机（自动刷新仍按用户决定不接）。

- [x] **Step 1：写失败测试。** 同一路径、同一扩展名，size 或 mtime 变化 → `cache_key` 变化；两者都不变 → key 稳定；远程 URL 与 `kind` 形态 → key 形状不变。
- [x] **Step 2：确认 RED。** 执行 `cd backend && uv run pytest tests/test_remotion_course_props.py -q -k cache_key`。
- [x] **Step 3：实现并确认 GREEN。** 按 Interfaces 改 `key_material`；重跑 Step 2 与该文件全量。
- [x] **Step 4：本地提交。** `fix(video-gen): 静帧缓存 key 并入本地素材大小与修改时间`。
- [x] **Step 5：全量门禁、changelog 与合入。** 后台 `cd backend && uv run pytest tests/ -q` 全绿；changelog 写明「已有静帧缓存一次性失效」与元数据指纹的承诺边界。

### Task 7：合入后终态验收与文档收尾（不新增 PR）

- [x] **Step 1：终态完整本地门禁。** 在最新 main 上后台串行执行 `cd backend && uv run pytest tests/ -q`、`cd frontend && pnpm check && pnpm test`、根 `make check` 与 `python3 scripts/check_docs_convention.py`；记录关键汇总行。
- [x] **Step 2：审查累计 diff 与工作区。** 以 `git diff <EXEC_BASE_SHA>..HEAD --stat` 对照 §3 allow/ban（用本批起点而非更早的调研基准，避免把其他批次改动算进来）；执行 `git diff --check`、`git status --short`；确认无 config_version、数据库迁移、供应商、worker 生产、模板、`previewAll.ts` 计数函数变化。
- [x] **Step 3：回填计划状态并清理。** 状态头改为已执行（各 PR 合入 commit、changelog 链接、终态门禁汇总行、未验证边界），纯 docs 小修按约定直推 main；`git worktree remove` 并删除远程分支。
- [x] **Step 4：勾销与登记 backlog（一笔 docs 提交）。** 勾掉本批修掉的条目（125 行按 D8 的实际承诺改写、126 行）；129 行改写为「Task 1 已消掉预览在途时启动管线这一方向，锁外整文件写回本身仍在」；新增 `run_pipeline_for_tool` 未纳入 admission、旧上传文件安全回收、项目 LOGO 固定路径缓存 key 三条。
- [x] **Step 5：修正隔离计划的不一致措辞。** `docs/plans/2026-12-03-video-gen-frame-visual-isolation-plan.md` §4 验收矩阵与 §5 第 4 条仍写着「静帧在素材路径变化时请求一次」，与 Task 5A 裁掉矛盾——补一行说明该条随 Task 5A 裁剪不适用（只改措辞，不改已勾选状态）。
- [x] **Step 6：交付说明。** 写明部署顺序：PR1/PR4/PR5/PR6 只发 Gateway；**PR2 先发 Gateway、再发前端**（新前端的结案锚点依赖 Gateway 的同步受理、`started_at` 与终态时间戳刷新；新 Gateway + 旧前端无问题，`started_at` 是加法字段）；PR3 两端都发才完整、任一顺序都不劣于现状。本批的任务级 409 对旧前端是即时 toast，不存在「等 5 分钟」的过渡问题。回退预案：本批无 schema 迁移；回退后会重新暴露已修复缺陷；不得删除 storyboard 仍引用的版本化文件。

## 4. 量化验收矩阵

| 目标 | 通过标准 | 证据 | 层级 |
|---|---|---|---|
| 任务级与预览互不抢帧 | 两方向各自在对方在途/启动中时 409、文案含镜号、无登记无管线；配音在途只被既有预检拒绝 | Task 1 真实路由竞态测试（含反向挂起 service） | 行为级 |
| 只认本轮终态 | 上一轮 `done` 不结案、不弹成功；本轮终态正常结案；`already_running` 带 `started_at` 能等到终态 | Task 2 真实 QueryClient dom 用例 | 行为级 |
| 202 即已受理 | 路由返回时盘面已 `running`，`started_at` 与帧上一致 | Task 2 后端路由测试 | 实现级 |
| 响应丢失不误判 | 第一次回读旧状态不释放；10 秒内 `running`/新终态 → 继续跟踪；到期无变化 → 释放并提示未送达（含从未预览与存量无时间戳帧） | Task 2 dom 用例 ①–④ | 行为级 |
| 重生网络失败不丢结果也不空等 | `running`/本轮新终态 → 保留等待；上一轮终态不提前结案；到期无变化 → 释放并提示失败；4xx 仍立即释放 | Task 2 详情页 dom 用例 ⑧ | 行为级 |
| 兜底按时触发 | 数据长期不变时 5 分钟超时仍触发 | Task 2 dom 用例 ⑦ | 行为级 |
| 批量重试真正等到结果 | 重试帧在结果前保持未结案、轮询不停；结果到达后结案；并发双请求只启一个循环 | Task 3 后端 + 真实 QueryClient dom 用例 | 行为级 |
| 删帧不空转 | 跟踪中的帧消失后立即释放等待、无误导 toast | Task 3 分镜页 dom 用例 | 行为级 |
| 提交失败不留孤儿不留假成功 | 未执行/抛错时不返回成功、不标 dirty、新文件被删 | Task 4 后端文件与状态断言 | 行为级 |
| 存本地失败不冒充完成 | 无「done + 仅临时地址」组合；旧图保留、落 error；无半写残片 | Task 4 后端断言 | 实现级 |
| 上传不覆盖兄弟帧且不悬空 | 兄弟帧路径与字节不变；正式文件先落位；回滚无残留；旧文件保留 | Task 5 文件哈希与回滚用例 | 行为级 |
| 静帧能识别同名替换的元数据变化 | 同路径 size 或 mtime 变化 → key 变化；都不变 → 稳定 | Task 6 key 用例 | 实现级 |
| 无回归 | 全量后端 + 前端门禁绿；既有隔离批后端用例与 E2E 仍绿 | 各 PR 收尾门禁 | 实现级 |

## 5. 部署后真实验收（需另行授权）

默认不部署、不调用付费 API。获得明确授权后，在隔离账号和临时任务上执行：

1. 草稿任务发起批量预览，未跑完时点「开始渲染」→ 预期 409 且文案说清在等什么；反向：点「开始渲染」后立即点某镜预览 → 预期 409「任务正在合成中」。等操作结束后再渲染，成片各镜与分镜页一致、无占位黑场。
2. ready 任务对某镜发起预览，随即点「重新合成」→ 预期 409；预览结束后重新合成，成片该镜为预览图。
3. 单帧预览时断网（或用代理制造 POST 失败）→ 预期先提示「确认中」，10 秒内提示「未送达」且不弹「画面已更新」；若服务端其实已受理，则转圈直到出图。恢复网络后重试成功。
4. 批量预览失败后点「失败 N 帧，点击重试」→ 预期进度持续到结果出来，不提前消失。
5. 预览在途时删除该镜 → 预期等待立即消失，不等 5 分钟。
6. 对拆帧共享同一上传文件的任务上传替换 → 兄弟帧画面不变；再次上传后旧文件仍在。
7. 记录脱敏任务 ID、请求序列、文件哈希与真实上游错误；本地桩与临时目录通过不得写成 Provider live 已通过。

## 6. 风险与已知边界

| 风险 / 边界 | 缓解 |
|---|---|
| 409 让用户等在途预览（批量可能数分钟） | 文案说清在等什么、列出镜号；不做自动排队或自动重试（避免重复付费） |
| 受理确认窗的残余误判 | 同步受理把「已启动却看不到 running」压到写锁等待量级；10 秒窗覆盖。写锁被占超过 10 秒的极端情况下会判未送达而服务端仍出图（图照常落盘、不重复计费，只是页面不再跟踪）——如实写入 changelog，不再加长窗口 |
| 结案锚点依赖服务端时间戳单调 | 202 返回与终态写入都来自同进程 `datetime.now(UTC)`；跨进程不在保证范围（单进程前提） |
| 旧后端 / 存量无 `preview_state_at` | 兼容腿保留：202 成功且帧无该字段时退回现有结案语义；但确认窗期间兼容腿不生效，避免批量留下的存量终态假成功 |
| 上传旧文件只增不减 | D7 明确保留；安全回收另立（§7） |
| 静帧 key 变化导致一次性重渲 | changelog 明示；不清理旧缓存文件 |
| `_update_storyboard` 返回值改动影响其他调用方 | 只加返回值、不改静默返回语义；其他调用方忽略返回值即零变化 |
| 与 pending 代际计划撞车 | 两计划都改三入口与 `service.py`，必须串行；执行前复核代际计划是否已合入（D10） |
| 索引漂移（删中间帧）未根治 | D5 明确不禁用结构性操作；根治需稳定帧 ID（§7 推迟） |
| 批量撞帧仍可能走 5 分钟兜底 | 入口已存在的冲突立即 409；入口检查之后、派发之前才启动的画面重生仍由 `_one` 跳过，走既有兜底——措辞不得升级 |
| `agent` 工具直接起管线（`run_pipeline_for_tool`）绕过 admission | 跨执行者罕见交叠，本批不纳入，登记 backlog（§7） |
| `GATEWAY_WORKERS` 被调大 | 进程内 409、受理锚点与既有去重同时失效；Task 0 要求确认部署值 |

## 7. 显式推迟（不在本批）

1. **孤儿清理按帧号通配**（backlog 127 行）：改全目录扫描会误删他帧在途操作刚本地化、尚未提交的文件，风险大于收益；现状只漏清、不误删。
2. **帧条成片缩略图不自动重渲**（backlog 128 行）：与用户已决定裁掉的 Task 5A 同族，本批不接。
3. **锁外整文件写回**（backlog 129 行）：Task 1 的双向 admission 消掉「预览在途时启动任务级管线」这一触发路径；把渲染收尾/QC 降级改成锁内合并写仍属结构性改动，建议并入 pending 代际计划（它会重写任务级产物目录）。
4. **分镜数据两套定义**（正式模型不含 `preview_state` / `regen_state` 等状态键，整份写回会丢状态）：结构性隐患，随第 3 项一并处理。
5. **分镜稳定 ID**：根治索引漂移与「错误落到别的帧」，需贯穿 storyboard、worker 载荷与前端，另立计划。
6. **在途登记外置（数据库/缓存）**：仅在准备多进程或多机部署时才值得做。
7. **Remotion 静帧提交后自动刷新**（Task 5A）：用户已决定裁掉，保持手动刷新；本批只修「手动刷新也命中旧缓存」的 key 问题。
8. **`run_pipeline_for_tool` 的 admission**：agent 工具链路渲染自己创建的任务，与人类预览的交叠罕见，且在 `service.py`；待代际计划重写任务级启动时一并纳入。
9. **旧上传文件的安全回收**：需先解决「在途重生回滚要恢复的引用」登记，另立计划。
10. **项目 LOGO 固定路径的静帧缓存 key**：`brand.logoPath` 只哈希路径，同名覆盖仍命中旧缓存，与本批 visual 指纹同族、同批不扩。

## 交付说明（Task 7 Step 6）

- **部署顺序**：PR1 / PR4 / PR5 / PR6 **只发 Gateway**（纯后端）；**PR2 先发 Gateway、再发前端**（新前端的结案锚点依赖 Gateway 的同步受理、`started_at` 与终态时间戳刷新；新 Gateway + 旧前端无问题，`started_at` 是加法字段）；**PR3 两端都发才完整、任一顺序都不劣于现状**。本批的任务级 409 对旧前端是即时 toast，不存在「等 5 分钟」的过渡问题。本批不部署。
- **回退预案**：本批无 schema 迁移、不改 config、不改数据库；回退后会重新暴露已修复缺陷（预览上一轮终态假结案、任务级与预览互相破坏、批量重试秒结案、预览提交孤儿文件、上传覆盖兄弟帧、静帧命中旧缓存）；**不得删除 storyboard 仍引用的版本化文件**（旧上传文件保留是 D7 的回收前提）。
