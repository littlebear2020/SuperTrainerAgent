# Video-gen 分镜画面独立重生与预览竞态治理实施计划

> **状态**：已执行（2026-12-03 定稿、同日用户 `/goal` 按 r5 授权实施、2026-12-04 全部合入 main：PR1 #81 https://github.com/littlebear2020/SuperTrainerAgent/pull/81 → `0ba5209d`、PR2 #82 https://github.com/littlebear2020/SuperTrainerAgent/pull/82 → `e40646ee`、PR3 #83 https://github.com/littlebear2020/SuperTrainerAgent/pull/83 → `4a1ace49`，三个 PR 严格串行、各自通过 CI 与 AI 评审；changelog：`docs/changelog/changelog-2026-12-03-video-gen-frame-visual-isolation-pr1.md`、`docs/changelog/changelog-2026-12-03-video-gen-frame-visual-isolation-pr2.md`、`docs/changelog/changelog-2026-12-04-video-gen-frame-visual-isolation-pr3.md`；终态 main `4a1ace49` 门禁：backend `11112 passed, 105 skipped`、frontend `pnpm check` 0 errors + vitest `2585 passed`、worker 定向回归 `12 passed`、`make check` 通过、docs convention 通过；§5 部署后真实验收未执行，未部署、未调用付费 API；**Task 5A（Remotion 静帧自动刷新）按用户确认裁掉不做——勾选框保持未勾，Task 5B 不依赖它**；D6（预览让位提示）按计划执行；部署侧 `GATEWAY_WORKERS=1` 已确认。调研基准 commit `ae39eb2b`；评审修订清单见 §2.3；执行决策与评审轮次见三份 changelog。）
> **TL;DR**：已复现的跨镜覆盖来自 `_regenerate_frame` 按旧 `local_visual_path` 相等把新路径传播给同文件的其他帧；本批改为单帧视觉操作只提交目标帧，非目标帧继续引用旧文件、保持不 dirty。预览侧做三层写回安全：操作专属文件名、同帧画面预览与画面重生互斥、提交点锁内复核（预览在途时目标帧的生成输入或画面被改写并已落盘，本次预览让位；只在单 Gateway 进程内、只对提交之前的改写生效）。三个串行 PR 分别处理后端正镜隔离、预览写回安全与仲裁、前端精确刷新；不改数据库、Provider、Worker 生产代码、上传端点或 Remotion 模板。
> **For agentic workers：** REQUIRED SUB-SKILL：用户确认执行后，按所选方式使用 `subagent-driven-development` 或 `executing-plans` 逐 Task 实施；先用 `using-git-worktrees` 从执行时 main 建隔离工作区。PR1 → PR2 → PR3 严格串行：每个 PR 走完“逐纵切 RED→GREEN 与 commit → 全量门禁 → 变异验证 → docs 提交 → 推送、PR、CI 与 AI 评审、合入”之后，下一个 PR 才从更新后的 main 开分支；不得并行派发，不得在同一会话跨 worktree 写入。每个纵切（Task 1/2、3A 后端、3A 前端配套、3B、4、5A、5B）各自先 RED 再 GREEN、各自一笔 commit。所有步骤用 checkbox 跟踪；本地提交不等于授权部署。

**Goal：** 任意分镜的画面预览或重生只能改变该分镜的素材引用、文件、dirty 与 UI 版本，连续操作 10、13、15、20 后各镜保持自己的结果，迟到预览不得覆盖同镜更新一代的重生结果。

**Architecture：** 利用单镜重生已有的操作专属文件路径，把“物理共享文件”与“逻辑跟随更新”解耦：目标帧写到新路径，非目标帧继续引用旧路径，引用计数确认无人使用后才清理旧文件。预览改为操作专属路径，并加三道写回防线：路由登记点的同帧画面互斥（避免白花生成费、给用户即时 409）、提交点锁内复核（目标帧的生成输入或视觉三字段在预览读盘之后被改写并落盘，本次预览结果让位并落明确终态）、引用安全的旧文件清理。不同帧预览保持现有并发，纯配音不被画面预览阻塞。前端把全局缩略图破缓存改为按帧版本，草稿页缩略图版本纳入本地素材路径；Remotion 静帧只在目标帧已提交素材路径变化时刷新。

**Tech Stack：** Python 3.12、FastAPI、asyncio、Pydantic、pytest；Next.js 16、React 19、TypeScript、TanStack Query、Vitest、Playwright；不新增第三方依赖，不改 config schema。

**Spec / 证据来源：**
- 本计划 §2 记录 2026-12-03 代码调查（r2 至 r4 均按 `ae39eb2b` 逐条复核行号）、现有测试与临时目录最小复现证据。
- `docs/plans/2026-11-29-video-gen-frame-regeneration-subtitle-repair-plan.md`：必须保留的目标镜真实提交、失败回滚、`visual_committed`、`started_at` 与版本化重生文件契约。
- `docs/plans/pending/2026-11-24-video-operation-generation-plan.md`：未来的任务级 generation/attempt 体系。该计划明确“单帧重生、批量配音、预览等不改变代际语义”（其 CAS 只作用于 recompose/re-render/render），**不能**指望它兜底单帧画面写回；两计划在 `service.py` 与 `routers/video_gen.py` 上路径重叠，必须串行。
- grill 豁免说明：本批属事故修复，按约定豁免 grill 前置；但含三项用户可感知的行为变更（同帧画面操作互斥 409、预览结果被丢弃时的失败提示、Remotion 静帧提交后自动刷新），已列入 §2.2 决策表，执行确认时请用户一并知悉。

## Global Constraints

- 后端单镜行为覆盖当前 `_RECOMPOSE_ALLOWED_TYPES`：`ai_image`、`ai_video`、`ai_visual`、`remotion_course`；主回归以 `ai_image` / `ai_video` 为主，课程管线的嵌入图、用户上传和槽位守卫不得放宽。
- 单帧 `visual_only` / `all` 的视觉提交只能修改目标帧的 `visual_url`、`visual_type`、`local_visual_path`、`visual_committed`；非目标帧的视觉三字段、重生状态与 dirty 不得隐式变化。不得保留任何以 `local_visual_path` 相等为条件的跨帧写入。
- 保留 2026-11-29 既有契约：目标新素材真实落盘才可 `done`；失败前旧镜保护、提交后失败 dirty、`regen_state_at` 判代、显式放弃和字幕/配音分轨不得回退。
- 不新增 `reuse_of` 字段，不迁移存量 storyboard，不新增数据库列，不改 `config*.yaml`，不新增自动付费生成或自动重合成。
- 不改 Provider 实现/包裹链、全量渲染的覆盖率与固定文件命名、Worker 生产实现、registry 组件、vendored 树、Remotion 模板或像素基线。
- 互斥范围必须如实描述：路由互斥只作用于同一 `(task_id, frame_index)` 的 `preview` 与画面模式 `regenerate`（双向），以及 `/preview-all` 入口对画面在途帧的拒绝；不得全局串行预览，`preview_all_concurrency` 的既有并发语义不变；`audio_only` 与批量配音不进入画面互斥集。上传替换端点本批禁改。
- 不得用 `regen_state` 推断重生模式：`audio_only` 与批量配音同样逐帧写 `regen_state=running`，没有持久化的模式字段。任何“画面重生在途”的判断只认路由层的画面在途集合。
- 进程内前提必须写明：inflight registry 与 storyboard 写锁都只在单 Gateway 进程下成立——`docker/docker-compose.yaml:78` 与 `docker/docker-compose-deploy.yaml:96` 的 `GATEWAY_WORKERS` 默认 1，但属部署环境变量、可被调大。不得把任何一项描述成跨进程保证；既有两套 inflight 去重依赖同一前提。
- 预览写回红线及其边界（必须原样落到函数 docstring 与 changelog，不得加码）：预览结果不得覆盖“预览读盘之后、提交之前，目标帧的生成输入或视觉三字段已被改写并落盘”的状态；被丢弃的预览必须落明确终态（`preview_state=error` + 用户可读文案），不得让前端等到 5 分钟超时。该保证**不**覆盖：提交之后的锁外整文件写回（任务级渲染收尾、QC 降级，见 §7）、他进程写入、任务级输入（角色三视图/道具表/锚图/风格来源/版式卡）变化。
- 静帧：Remotion 静帧只在目标帧已提交素材路径实际变化时请求。路径只在画面提交时变化一次；`all` 模式下提交发生在 `running` 期间（先提交画面、后配音、最后写 `done`），此时刷新一次是期望行为。“running 但尚未提交”（生成中）、无提交的 error、非目标帧变化均不得触发渲染。上传同名替换不在本批静帧刷新范围（静帧缓存 key 只哈希路径，见 §7）。
- 每个 PR 推送前各自跑全量门禁并做对应变异验证（根 `AGENTS.md` 完成定义与 backend 约定）：动 backend 的 PR 跑 `uv run pytest tests/ -q` 全绿，动 frontend 的 PR 跑 `pnpm check && pnpm test`；不得把全量验证推迟到后一个 PR 或总验收。
- 每个纵切先写失败测试、确认 RED，再写最小实现；backend 测试只放 `backend/tests/`，前端纯逻辑用 node 档、组件用 dom 档，Playwright 只放 `frontend/tests/e2e/`。新测试用唯一 task_id，并在 finally 或夹具中清理自己登记过的 inflight 表与全局单例（`backend/tests/conftest.py` 没有集中清理）。
- 默认不调用外部付费 API、不运行 live、不部署。全量测试、构建与长命令按根 `AGENTS.md` 后台串行执行，运行期间冻结输入。

## Review Focus

- **共享路径组仍引用旧文件：** 源帧独立重生后，其余帧（拆帧继承的子帧、遗留 `image_reuse` 冻结帧）应继续看到旧图，旧 segment 与旧文件保持一致，不得被误标 dirty；由 Task 1 的旧文件引用和字节测试覆盖。
- **目标本身是拆镜子帧或 `image_reuse` 帧：** 只让目标脱离共享组，其余帧不变；由 Task 1 参数化测试覆盖。
- **纯配音与画面预览并行：** `audio_only` / 批量配音不得被新互斥误伤，单帧与批量两个入口都只认画面在途集合；由 Task 3B 的模式矩阵测试覆盖。
- **提交点复核的真实覆盖面：** 测试必须区分“经 `_update_storyboard` 的协作式写者”（上传替换，走真实路由）与“提交前已落盘的整文件写回”；不得用同一 helper 模拟后宣称覆盖 re-render 全流程或跨进程。边界见 Global Constraints「预览写回红线及其边界」。
- **排队期间的输入变化：** 预览的读盘必须在取得并发信号量之后——否则批量预览的排队等待会让“旧提示词生成后被丢弃”成为常态，或让排队期间的上传被预览覆盖；由 Task 3A 的排队用例覆盖，该用例须先证明自己确实在排队。重读之后必须重新保证帧存在、提示词非空、非上传素材三条；只重跑上传守卫会让空提示词进入付费 Provider。
- **预览版本化后的孤儿与引用清理：** 仍被其他帧引用的旧文件不能删，未引用孤儿可清理；由 Task 3A 的文件存活测试覆盖。
- **静帧的刷新时机：** 接线是把“已提交素材路径”并入 effect 依赖，而不是 `regen_state_at`。要同时钉住两种 running：未提交（路径不变，不请求）与已提交（路径已变，恰好请求一次）。

## 1. 范围与成功标准

### 1.1 In scope

1. 删除单镜重生中基于旧路径相等的隐式跨镜传播，保留目标帧提交和引用安全的旧文件清理，清掉 `service.py` 里引用已删除逻辑的过期注释。
2. 预览文件版本化 + 引用安全的旧文件清理 + 提交点锁内复核（生成输入与视觉三字段），读盘移到取得信号量之后，修复 `/preview` 固定文件名原地覆盖共享文件与迟到写回。
3. 在同帧画面预览与 `all` / `visual_only` 重生之间建立互斥；批量预览入口遇画面重生在途帧直接 409，派发前再重查一次。
4. 修复预览同步 409 后前端 pending 不能立即释放的问题。
5. 草稿页缩略图版本纳入本地素材路径；AI 详情页缩略图刷新收窄到目标帧；Remotion 静帧按已提交素材路径刷新。
6. 增加可区分图片字节的多镜连续操作验收，避免现有 mock 全部返回同一张图而漏检。

### 1.2 Out of scope

- 不实现完整 operation generation / attempt fencing，不改 recompose、re-render、render 的跨代产物目录。提交点复核只是预览这一个写回点的字段级比对，不是代际体系。
- 不迁移、不重生成遗留 `image_reuse` 帧。`image_reuse` 失败复用逻辑已删除（`visual_sources/ai_image.py:600-602`），现仅存量数据。
- 不新增持久化的重生模式字段，前端不按 `regen_state` 推断模式。
- 不改上传替换端点：其固定文件名 `frame_NNN{ext}` 在拆帧共享组下的原地覆盖另行登记（§7）。
- 不给任务级 render / re-render 入口增加“预览在途”互斥，不改它们收尾的锁外整文件写回（§7）。
- 不修静帧缓存 key：同名上传替换后静帧仍为旧渲染（§7）。
- 不把 Remotion 的 `/still-preview` 改成 `/regenerate`；编辑器卡片（`remotion-course-storyboard.tsx`）与帧条成片缩略图不接自动刷新；不新增挂载后自动批量素材预览。
- 不解决 Provider 返回内容相似、审核、重试、计费或模型一致性问题。
- 不改全量渲染、QC、字幕、音频、上传替换和 Worker 生产路径；仅运行必要回归。

### 1.3 完成后的核心不变量

1. 共享路径组 `A/B/C` 中重生 `A`：`A` 指向新文件，`B/C` 保持旧路径、旧 URL、旧状态和旧 dirty；旧文件因 `B/C` 引用而保留。
2. 随后重生 `B`：只改变 `B`；`A` 的新文件及内容哈希保持，最终 `A/B` 路径与内容均不同。
3. 任意非目标帧不得新增 `regen_state_at`、`visual_committed` 或 dirty，不得发生 Provider 调用。
4. 同帧画面预览与画面重生不能同时在途。预览读盘之后、提交之前，若目标帧的生成输入或视觉三字段被改写并落盘，提交点让位并落明确终态——迟到预览没有无条件写回窗口（边界见 Global Constraints）。不同帧预览仍可并发，纯配音仍可并行。
5. 任一帧完成只刷新自己的缩略图/静帧；其他帧不重新请求、不自动渲染、不换图。

## 2. 已确认证据与方案决策

### 2.1 调研证据（r2 至 r4 按 `ae39eb2b` 逐条复核）

- `backend/app/gateway/video_gen/service.py:5304-5326`（H7 段）：`:5314` 只按 `index != target and local_visual_path == old_local` 匹配并改写所有其他帧，未检查 `visual_type` 或独立编辑历史；`:5322-5323` 把被跟随帧加入 dirty；`:5326` 随后清理旧文件。跟随帧被改到新路径后，又与源帧构成新一轮共享。
- 共享路径的现行来源有两个：拆帧在 `service.py:3739-3741` 逐段复制视觉三字段且不复制文件；遗留 `image_reuse` 冻结帧（`frame_ops.py:15-20`，`visual_type="image_reuse"`）。H7 注释引用的 `ai_image.py:146-158` 失败复用逻辑已不存在（`ai_image.py:600-602` 明确“不再复用上一帧画面”），该注释本身是过期信息。
- 图片服务在 `backend/app/gateway/routers/video_gen.py:3329-3333` 本地优先，因此路径传播会直接变成用户可见同图。
- 临时目录最小复现依次重生用户所见 10、20：初始两镜为 `img_0009.png`；第一次后两镜同为 `img_0009_<op>.png`；第二次后两镜同为 `img_0019_<op>.png`，dirty 为 `[9, 19]`。
- 现有测试钉住了错误契约：`backend/tests/test_frame_regenerate_target_outcome.py:258`（`:279-282` 断言复用镜跟随新路径、旧文件删除、复用镜进 dirty）与 `backend/tests/test_frame_regenerate.py:728`；缺少连续两轮独立重生测试。另有一条测试靠 H7 的内部函数名注入故障：`test_frame_regenerate_target_outcome.py:379` 的 `test_bg_failure_after_commit_marks_dirty_and_relaxes_stage` 在 `:391` 匹配 updater `__qualname__` 含 `_reuse_updater` 时抛错——H7 删除后注入点消失，用例必红。仓库内另一处 qualname 注入是 `_on_frame_done`（`:838`），不受影响。
- `/preview` 入口（`routers/video_gen.py:2569-2572`）与 `/regenerate` 入口（`:2913-2947`）各查各的 inflight 表，全文件无交叉检查。预览成功在 `service.py:4797-4811` 无条件写回视觉三字段，且 `:4791` 未传 `asset_tag` → 固定文件名 `visuals/img_NNNN.png`（`visual_sources/base.py:47-55`）。
- 三处 docstring 把操作专属路径描述成只有单镜重生在用：`tagged_visual_name`（`visual_sources/base.py:48-52`）、`_localize_image`（`visual_sources/ai_image.py:270`）、`_cleanup_regen_orphans`（`service.py:5039-5042`，只提重生孤儿）。D3 让预览也走这条路径之后，三处都会过期。
- 预览的读盘时序：`_generate_frame_preview` 在 `:4712` 读 storyboard、`:4766` 组提示词，之后才在 `:4778` 等并发信号量并调用 Provider。排队等待位于“读盘”与“生成”之间；最内层上传守卫（`:4711`）也在排队之前，覆盖不到排队期间的上传。
- `:4708` 的 `validate_frame_previewable`（`service.py:503-518`）检查 storyboard 存在、帧存在、`image_prompt` 非空。PUT 只对 `narration` 做非空校验（`routers/video_gen.py:1936-1940`），`image_prompt` 可以被写空；新增帧默认就是空 `image_prompt`（`video-gen-storyboard.tsx:619-620`）。帧没有稳定标识，身份只靠索引——删除中间帧会让后续帧的索引整体前移。
- 预览的帧级生成输入不止视觉三字段：`image_prompt`（`:4766`）、`visual_source` 与 `graphic_spec`（`:4767-4770`）、`visible_characters` 与 `visible_props`（参考图选择与指代声明，`visual_sources/ai_image.py:108-170`、`:206-207`）。PUT 允许改 `image_prompt` 与 `visual_source`（`routers/video_gen.py:1936`），草稿页的“生成画面描述”入口紧邻预览按钮且不随预览在途禁用（`frontend/src/components/workspace/video-gen/video-gen-storyboard.tsx:639`）。
- 上传替换只查 `_regen_inflight`（入口 `routers/video_gen.py:3183`、锁内复核 `:3235`），从不查 `_preview_inflight`，自身也无在途登记——所以“上传后迟到预览覆盖上传结果”靠路由互斥兜不住。上传写回走 `_update_storyboard`（`:3235-3253`），上传成功自身会标一次 dirty（`:3262`）。
- 写锁的边界：`_update_storyboard` 的锁是进程内的（`service.py:1959-1980`），且仓库内有多处**不走这把锁**的整文件写回 storyboard.json——任务级渲染收尾 `:3471`、QC 降级 `:2385` 与 `:2430`、提前落盘 `:3407`、vimax 任务准备 `:5820`。它们既能被提交点复核“看见”（只要落盘在提交之前），也能在提交之后覆盖预览已提交的结果。
- worker 两种缓存口径都支持“非目标不动即一致”：v1 增量只按 gateway 下发的 `changed_frames` 重建（`docker/production-worker/pipelines/video_gen_ai_visual.py:425-452`）；v2/v3 的帧 hash 含 `local_visual_path` 字符串（`video_gen_mixed.py:52-66`）。非目标帧路径不变且不 dirty，缓存 segment 即与 storyboard 一致。
- 前端详情页 `thumbVersion` 是任务级单值（`video-gen-detail.tsx:358-359`），三处 bump 都不带帧号（`:477` 重生失败但画面已提交、`:485` 重生完成、`:1117` 上传成功），所有本地帧的 `<img src>` 同时换 `?v=`。仓库内无其他 `thumbVersion` 消费方。
- 项目 ESLint 把 `react-hooks/purity` 设为 error（`frontend/eslint.config.js:34`，`eslint-plugin-react-hooks@7.1.1`）：渲染期直接调用 `Date.now()` 报错，现有 `useState(() => Date.now())` 的惰性初始化不报（已用同版本插件实测两种写法）。
- 草稿页卡片缩略图走本地路由，版本只由 `visual_url` 尾段与 `uploadTick` 派生（`frontend/src/core/video-gen/visual-version.ts:13-23`，唯一调用点 `video-gen-storyboard.tsx:256`），不含 `local_visual_path`。Provider 返回相同 URL 时版本不变、浏览器继续显示旧图——这是现状；D3 之后本地路径每次预览必变，是比 URL 尾段更可靠的版本来源。该文件与 `video-gen-storyboard.tsx:252-254` 的注释都写着“同名文件被覆盖且 local_visual_path 保持”，D3 后失效。
- `usePreviewFrame` 只有 `onMutate` 选项（`core/video-gen/hooks.ts:604-622`），同步错误只 toast；pending 释放靠数据驱动效应或 5 分钟 `PREVIEW_TIMEOUT_MS`（`previewAll.ts:108`、`video-gen-storyboard.tsx:916-956`）。对照：`useRegenerateFrame` 已有 `onSyncError`（`hooks.ts:455`、`:479-488`）。`usePreviewFrame` 全仓仅 `video-gen-storyboard.tsx:790` 一个调用点。
- 批量预览是纯显式入口（挂载自动触发已于 Task 21 删除，`video-gen-storyboard.tsx:910-915`），唯一调用链是确认弹窗经 `usePreviewAll`（`hooks.ts:625-642`），其 `onError` 直接 toast 后端 detail。结案判据是 `unresolvedPreviewCount === 0`（`:963-977`），否则 5 分钟无进展超时；批量一结案就关闭 `bulkPreviewActive`，而 storyboard 轮询只在 `previewPending.size > 0 || bulkPreviewActive` 时保持（`:810`）——结案之后页面收不到任何后续终态。
- `regen_state` 不区分模式：单帧 `audio_only` 与批量配音（`service.py:2200` 逐帧写 `running`）共用同一字段，没有持久化的模式字段。草稿页没有任何重生入口，也不读 `regen_state`——批量预览与画面重生撞上同一帧只会发生在跨页面。
- 重生提交不清 `preview_error`（`_make_on_frame_done` 的 updater 只写四个视觉字段，`service.py:2846-2853`），而草稿页对“有图但带 `preview_error`”的帧显示失败红点（`video-gen-storyboard.tsx:493-499`）。
- `_preview_sem` 是进程级懒加载单例，首个构造点定容、之后的 limit 不重新定容（`service.py:72-89`）；测试要改并发上限必须前后调用 `_reset_preview_sem_for_test()`（先例 `test_video_gen_preview_concurrency.py:62-69`）。
- Remotion `StillPreview` 的 effect 依赖是 `[taskId, frameIndex, layout, refreshTick, cleanup, revokeBlob]`（`still-preview.tsx:124`），不含任何素材版本；重生提交后不会自动刷新，只能点“刷新”按钮（T-E6/R21 定为手动，`:64`、`:151-161`）。effect cleanup 只停止前端等待与轮询（`:121-123`），不会取消已入队的 remotion-worker 静帧任务。帧条成片缩略图同理不自动刷新（`video-gen-frame-strip.tsx:151`）。
- 画面提交与整项终态不同步：`_make_on_frame_done` 在 `service.py:2858` 落盘新路径，`all` 模式随后才跑 TTS 与拼接（`:5343` 起），`regen_state=done` 由后台最后写（`routers/video_gen.py:3116`）。
- 静帧缓存 key 只哈希素材路径字符串（`pipelines/remotion_course_props.py:703-716` 的 `visual.path`）：重生写版本化路径会换 key，上传同名替换不会。
- E2E mock 对所有图片帧返回同一份样例图字节（`tests/e2e/utils/mock-video-api.ts:844-862`）；regenerate mock 只更新目标帧、终态可延迟（`:755-839`、`queueRegenOutcome :1038-1044`）。`/preview` 与 `/still-preview` 没有 mock（落到 `:1020-1022` 的 404 兜底）。帧条缩略图是 `<img loading="lazy">`（`video-gen-frame-strip.tsx:266-267`），选帧会横向滚动（`:436-450`）。
- PR 的 CI 会跑测试：改 `backend/**` 触发后端单测，改 `frontend/**` 触发前端单测与**全量 Playwright**（`.github/workflows/{backend-unit-tests,frontend-unit-tests,e2e-tests}.yml`，均 15 分钟上限；Playwright 在 CI 失败自动重试 2 次）。

### 2.2 评审决策记录

| 决策 | 采纳方案 | 不采纳方案与理由 |
|---|---|---|
| D1：跨镜跟随 | 单镜视觉操作永远不隐式修改非目标帧 | 只给 H7 加 `image_reuse` 条件：能保护拆帧共享组（子帧是普通 `image`），但历史 `image_reuse` 组内的独立编辑仍会互相覆盖——`image_reuse` 是失败冻结标记，不代表用户希望两帧永远同图；新增 `reuse_of` 并维护组关系超出本缺陷所需 |
| D2：旧复用帧一致性 | 非目标继续引用旧文件，按全帧引用检查后再清理 | 主动传播会违背单帧语义；直接删除旧文件会破坏非目标与缓存 segment |
| D3：预览文件 | 每次预览用 `uuid4().hex` 作 `asset_tag`，落 `img_NNNN_<32hex>.png`；提交后引用安全清理旧文件 | 固定文件名无法避免共享引用被原地改字节；毫秒时间戳有同帧快速操作碰撞风险。全仓无代码解析文件名中的 tag，已核实 |
| D4：预览/重生仲裁 | 路由原子登记点 + 独立 `_regen_visual_inflight` 集合，按画面模式双向互斥；批量派发前重查 | 把全部 `_regen_inflight` 当冲突会误伤 `audio_only` 和批量配音；全局锁会破坏批量预览并发；取消在途预览会让 `preview_state` 悬挂在 running 且可能仍计费 |
| D5：前端刷新 | 每帧版本映射 + 草稿页版本纳入本地路径 + 静帧按已提交素材路径刷新 | 保留全局版本会持续制造“其他镜也在重生”的观感；只改 UI 不能修后端持久化覆盖 |
| D6：提交点复核 | 预览在取得信号量之后读盘并取“提交指纹”（视觉三字段 + 五个生成输入字段），提交时在 storyboard 锁内比对盘面现值，不一致即让位：删孤儿文件、抛错落 `preview_state=error` | 只比对视觉三字段：按旧提示词生成的图会落到已改提示词的帧；读盘留在排队之前：排队期间改提示词会稳定触发“丢弃后重试”的二次付费，且排队期间的上传会被新快照接纳；扩互斥到上传与任务级渲染入口：需加在途登记并扩大 PR2 路由改动面 |
| D7：静帧刷新接线 | `StillPreview` 增加可选 `materialKey`（`local_visual_path` 与 `visual_url` 串接）并入 effect 依赖；刷新发生在画面提交时 | “等 `done` 才刷新”的门控：画面提交早于 `done`，提交后画面已是新素材，没有理由再等；用 `regen_state_at` 当版本：running 即变，会在生成期间渲一次旧素材 |
| D8：批量预览撞上画面重生 | `/preview-all` 入口同步检查：待生成帧中任一帧在画面在途集合里，整个请求 409 并在文案里列出镜号，不启动循环；前端零改动（`usePreviewAll.onError` 已直接 toast 后端 detail） | 前端按 `regen_state === "running"` 把帧排除出未结案计数：配音重生共用该字段，会把正在被允许并发生成的预览帧误判并提前结案、停轮询；后端写跳过终态：重生提交不清 `preview_error`，重生成功后草稿页会在有图帧上留下“上次预览失败”红点；保持现状接受 5 分钟停滞：数据安全但白等 |

需用户知悉的两点（执行确认时一并确认）：D6 会让“预览在途时同帧的画面描述、生成设置或画面被改写”从静默覆盖变成一条失败提示，已花的生成费不作数；D7 推翻了 T-E6（R21）“重生后手动刷新静帧”的既定选择，Task 5A 因此是行为新增而非缺陷修复，已设计为可独立裁剪的 commit。

### 2.3 评审修订清单（相对同日 r1 稿）

r2（按代码核验）：

| # | r1 的问题 | r2 处理 |
|---|---|---|
| 1 | 引用 `ai_image.py:146-158` 的 `image_reuse` 失败复用，并称“不重做 `image_reuse` 的生成策略” | 该逻辑已删除；证据改为“拆帧继承 + 遗留冻结帧”，Task 2 增加清理过期注释 |
| 2 | 不变量 4 声称“迟到操作无无条件写回窗口”，但上传替换不在互斥内且预览提交无条件 | 新增 D6 提交点复核，并入 Task 3A |
| 3 | “若 pending generation 计划先合入则复用其 fencing” | 该计划明确不改单帧/预览代际语义，改为本批自保、路径重叠串行 |
| 4 | “单 Gateway worker”未给出依据 | 补 `GATEWAY_WORKERS` 旋钮与 Task 0 的部署侧确认步骤 |
| 5 | Task 3 把文件版本化、互斥、前端释放塞进一个 RED→GREEN | 拆为 3A 与 3B，各自 RED→GREEN、各自 commit |
| 6 | PR2 allow 漏列 `test_frame_regenerate.py`（`:532` 固定名断言会被 D3 打红）；前端测试未具名 | 补齐路径，具名新建 dom 测试 |
| 7 | Task 1 Step 5 未点明 `:280-282` 三条断言的翻转方式 | 逐条写明；标注 `:218` 用例作为“无引用才删”的对照保持不动 |
| 8 | worker 回归命令 `python -m pytest` 在该目录无依赖声明，且无 ffmpeg 时静默 skip | 改用 backend venv 并加 `-rs`，skip 视为证据无效；修正“证明只有目标 segment 重建”的过度表述 |
| 9 | D4 写“按任务身份清理”但结构是 `set` | 改为“与 `_regen_inflight` 占位同段登记/摘除” |
| 10 | 静帧任务把“running 不触发”当作待修缺陷，且要求详情页 latch 终态 | 现状本就不自动刷新；接线简化为 `materialKey`，标明行为新增与成本 |
| 11 | E2E 断言“非目标无新增静帧请求”对 ai_image 任务是空断言 | 改为 regenerate POST 与 visual GET 计数；静帧只由 DOM 测试覆盖 |
| 12 | 缺 backlog 例行检查记录与范围外发现登记 | 新增 §7；changelog 按 `-pr1/-pr2/-pr3` 先例具名 |

r3（按第一轮外部评审意见逐条核实，全部成立）：

| # | r2 的问题 | r3 处理 |
|---|---|---|
| 1 | PR1 禁改路由，Task 2 却要求改 `routers/video_gen.py` 的两处注释，执行者会被自己的规则卡住 | 路由注释清理移到 PR2（Task 3B） |
| 2 | D6 声称兜住上传、re-render 与他进程；但写锁是进程内的，且存在锁外整文件写回；测试用同一 helper 模拟全部写者 | 保证收窄为“单进程、提交之前已落盘的改写”；测试至少一例走真实上传路由；锁外整文件写回的丢失更新登记 §7 |
| 3 | D6 只比对视觉三字段，按旧提示词生成的结果仍会提交到已改提示词的帧 | 指纹纳入五个生成输入字段；读盘移到取得信号量之后并重跑上传守卫（必要配套，见 Review Focus） |
| 4 | D3 后草稿页缩略图版本不含本地路径，同 URL 时仍显示旧图；两处注释失效 | PR2 把 `local_visual_path` 纳入版本并更新注释，前后端各自兼容 |
| 5 | “running 不触发静帧”与 `materialKey` 接线矛盾：画面提交发生在 running 期间；测试缺“running 且路径已变”；“cleanup 取消前一次请求”说法不准 | 改约束措辞与测试；写明 cleanup 只停止前端等待 |
| 6 | E2E 的“非目标零 visual GET”会被懒加载的首次加载误伤 | 先预热全部缩略图再记基线；断言改为非目标 src 不变、预热后无新增请求 |
| 7 | 批量冲突跳过后可能白等 5 分钟 | 前端结案计数排除画面重生在途帧（r4 撤回，见下表第 1、2 条） |
| 8 | PR1 只有定向测试，全量门禁推迟到 PR2 与总验收 | 每个 PR 推送前各自跑全量门禁，写入 Global Constraints 与各 Task |

r4（按第二轮外部评审意见逐条核实，全部成立）：

| # | r3 的问题 | r4 处理 |
|---|---|---|
| 1 | D8 用 `regen_state === "running"` 推断“画面重生在途”，但配音重生共用该字段、没有持久化模式：会把正在被允许并发生成预览的帧排除出未结案计数 | 撤回前端推断，改为 `/preview-all` 入口对画面在途帧整体 409；新增全局约束“不得用 `regen_state` 推断模式” |
| 2 | D8 结案后 `bulkPreviewActive` 关闭、轮询停止，等不到重生终态；进度计数与结案计数口径不一致 | 随第 1 条一并消除：不再改任何计数与轮询逻辑 |
| 3 | PR1 漏迁移 `test_bg_failure_after_commit_marks_dirty_and_relaxes_stage`（`:379`，注入点 qualname `_reuse_updater`） | 注入点改为路由 `_clear_pending`，断言不变；Task 1 增加 qualname 依赖复核 |
| 4 | 真实上传用例断言 `add_dirty_frame` 未被调用，但上传成功自身会标 dirty（`:3262`） | 先断言上传那一次调用并 `reset_mock()`，再断言预览没有新增调用 |
| 5 | 排队测试只把并发上限设为 1，但 `_preview_sem` 是进程级懒单例，全量套件里可能已被构造成 12 路，测试可能根本没排队 | 前后调用 `_reset_preview_sem_for_test()`，并先断言 Provider 尚未被调用 |
| 6 | Task 4 指定 `useRef(Date.now())`，命中 `react-hooks/purity`，`pnpm check` 直接失败（已用同版本插件复现） | 改为 `const [initialThumbVersion] = useState(() => Date.now())` |
| 7 | Task 6 先写“三个 PR 全部合入后”跑终态门禁、后才写串行过 CI 与评审，顺序自相矛盾；Task 3C 写完 changelog 没有提交步骤；D1 的不采纳理由把拆帧共享组算进了 `image_reuse` 条件管不到的范围 | 每个 PR 末尾固定“全量门禁 → 变异验证 → docs 提交 → 推送、PR、CI 与评审、合入”；Task 6 只做合入后的终态验收；D1 理由改正 |

r5（按第三轮外部评审意见逐条核实，全部成立）：

| # | r4 的问题 | r5 处理 |
|---|---|---|
| 1 | PR1 没有实现提交步骤：Task 2 在变异验证后直接做 `docs` 提交并推送，严格照做的执行者可能推出一个只有文档的 PR1（不触发后端 CI，改动也带不进 PR2）。这是 r4 重构收尾流程时弄丢的 | Task 2 拆出独立的实现提交并置于最前；每个 PR 推送前用 `git diff --name-only origin/main...HEAD` 确认含实现与测试文件 |
| 2 | 读盘移入信号量后只重跑上传守卫：排队期间 `image_prompt` 被清空，会以空提示词调用付费 Provider（提交指纹取自重读之后，拦不住）；末帧被删时索引越界，会在组提示词处异常 | 重读后重新保证帧存在、提示词非空、非上传素材三条（重跑两道守卫或等价检查）；排队用例补“清空提示词”“删除末帧”两例；中间帧被删导致索引指向另一帧的既有问题写入风险表 |
| 3 | D3 后 `tagged_visual_name`、`_cleanup_regen_orphans` 的 docstring 过期，但 `visual_sources/base.py` 不在 PR2 allow | PR2 allow 增加三处 comment-only 许可（含核实中多找到的 `_localize_image` docstring） |
| 4 | 批量撞帧的交付措辞容易被写成“不再白等” | Task 3C 限定交付说明的措辞，风险表同步 |

## 3. 串行 PR 与路径边界

| 批次 | 允许路径（allow） | 禁改路径（ban） | 共享基座触达 |
|---|---|---|---|
| PR1 单镜视觉隔离 | `backend/app/gateway/video_gen/service.py` 的单镜重生 H7 段与过期注释（`:5223`、`:5304-5326`）；`backend/tests/{test_frame_regenerate_visual_isolation.py,test_frame_regenerate_target_outcome.py,test_frame_regenerate.py,test_frame_split_persistence.py}`；本计划与 PR1 changelog | 路由（含注释）、Provider、frontend、Worker 生产代码、config、模板、pending generation 计划 | 是，`service.py`，PR1 独占 |
| PR2 预览写回安全与操作仲裁 | `backend/app/gateway/video_gen/service.py` 的 `_generate_frame_preview`，以及 `_delete_unreferenced_ai_visual` 与 `_cleanup_regen_orphans` 的 docstring；`backend/app/gateway/video_gen/visual_sources/{base.py,ai_image.py}`（仅 `tagged_visual_name` 与 `_localize_image` 的 docstring，comment-only）；`backend/app/gateway/routers/video_gen.py` 的 preview/preview-all/regenerate/`_preview_all_bg`/`_regenerate_frame_bg` inflight 段及该函数内两处过期注释；`backend/tests/{test_frame_preview_writeback_isolation.py,test_frame_visual_operation_conflicts.py}`（新建）、`test_frame_regenerate.py`（固定名断言）；`frontend/src/core/video-gen/{hooks.ts,visual-version.ts}`；`frontend/src/components/workspace/video-gen/video-gen-storyboard.tsx`；`frontend/tests/unit/components/workspace/video-gen/preview-sync-409-release.dom.test.tsx`（新建）；`frontend/tests/unit/core/video-gen/visual-version.test.ts`；可选 `backend/docs/VIDEO_GEN_NOTES.md`（在批量配音互斥口径旁补一条同帧画面写互斥）；PR2 changelog 与本计划 | Provider、Worker 生产代码、config、registry、上传/音频/任务级渲染端点、模板、`previewAll.ts`（批量计数与轮询逻辑不改）、pending generation 计划 | 是，与 PR1 串行；跨 backend/frontend 同 PR 审核 |
| PR3 精确回显与行为验收 | `frontend/src/components/workspace/video-gen/{video-gen-detail,video-gen-frame-strip,still-preview,remotion-course-frame-ops}.tsx`；`frontend/src/core/video-gen/visual-version.ts`（新增纯 helper）；`frontend/tests/e2e/utils/mock-video-api.ts`、`frontend/tests/e2e/video-gen-frame-visual-isolation.spec.ts`（新建）；相关 unit 测试；PR3 changelog 与本计划 | backend、Worker、registry、模板、全局 QueryClient、无关作品模块 | 是，详情页与帧条，PR3 独占 |

若必须触碰 ban 路径，停止并先修订本表；不得先改后补授权。三个 PR 均命中核心路径 `backend/app/**/video_gen*`（`scripts/check_main_push_paths.py` 的匹配已实测覆盖 `service.py` 与 `routers/video_gen.py`）或跨层，必须走分支 + PR + OCR，禁止直推 main。

每个 PR 的收尾步骤相同（下文各 PR 末尾逐步列出）：全量门禁 → 对应变异验证 → 一笔 `docs(video-gen)` 提交收录 changelog 与本计划的勾选 → 按根 `AGENTS.md` 的 PR 评审流推送、建 PR、等 CI 与 AI 评审、`gh pr merge --rebase` 合入。评审发现属设计取舍时带回用户拍板，不在执行侧自行扩大范围。推送前执行 `git diff --name-only origin/main...HEAD`，确认清单包含本 PR 的实现与测试文件而不只是文档——只有文档的 PR 不会触发对应的测试 CI，等于修复没有经过验证。

---

### Task 0：执行基线与漂移复核（不新增 PR）

- [x] **Step 1：取得用户启动执行的明确指令。** 在干净 main 记录 `EXEC_BASE_SHA=$(git rev-parse HEAD)`，执行 `git diff --stat ae39eb2b` 与 `git status --short`；保护当前已有的 docs、drama-studio 等用户改动。向用户确认 §2.2 末尾列出的两点（D6 让位提示、D7 静帧自动刷新）是否按本计划执行。
- [x] **Step 2：确认单进程前提。** 仓库内 `GATEWAY_WORKERS` 默认 1，但它属部署环境变量、仓库无法自证。向用户确认部署侧仍为 1；若已大于 1，D4 的互斥、D6 的提交点复核与既有两套 inflight 去重同样失效，先停止并升级方案（跨进程登记），不得照常实施。
- [x] **Step 3：复核共享写入点和测试消费者。** 重查 `_reuse_updater` 及测试对它的依赖（`grep -rn "_reuse_updater\|reuse_indices\|__qualname__" backend/tests`，当前仅 `test_frame_regenerate_target_outcome.py:391` 一处）、`_regen_inflight`、`_preview_inflight`、`_generate_frame_preview` 的读盘与信号量顺序、`upload_frame_visual` 的在途检查、锁外整文件写回位置、`thumbVersion`、`visualUrlVersion`、`StillPreview`；若 pending generation 计划已合入或 inflight 结构已变化，先修订 D4/D6/D8 和 Task 3，不能照旧照搬。
- [x] **Step 4：建立隔离工作区并确认计划门禁。** 使用 `using-git-worktrees`；运行 `python3 scripts/check_docs_convention.py`，预期 `OK`。

### Task 1（PR1）：先固定跨镜覆盖回归

**Files：**
- Create：`backend/tests/test_frame_regenerate_visual_isolation.py`
- Modify：`backend/tests/test_frame_regenerate_target_outcome.py`
- Modify：`backend/tests/test_frame_regenerate.py`
- Test：`backend/tests/test_frame_split_persistence.py`

**Interfaces：**
- 复用现有夹具：`_regenerate_frame_bg(svc, task_id, frame_index, user_id, mode="visual_only")`（测试自行登记 `_regen_inflight[key] = asyncio.current_task()`，先例 `test_frame_regenerate_target_outcome.py:220-236`）、`_make_service`（`:25-31`）、`_task_dir(..., reuse=…)`（`:34-50`）、`_use_real_source`（`:99-112`，真实 `AIImageVisualSource` / `AIVideoVisualSource`）与临时任务目录。
- 现有图片桩所有帧返回同一字节（`_NEW_PNG`，`:21`；`_regen_helpers.NEW_VISUAL_URL`）。新夹具的 `generate_image` 必须按每次生成返回唯一字节，例如按调用序号产出 `data:image/png;base64,…` 的 `ImageRef`（`_localize_image` 直接解码 data URI 落盘）。文件名由帧号与 op 决定、与字节无关，所以“路径不同”与“内容不同”必须分别断言。
- 新测试辅助函数返回每帧 `{visual_url, local_visual_path, sha256, regen_state, regen_state_at, visual_committed}` 与 `repo.add_dirty_frame` 调用集，禁止只断言 toast 或文件存在。

- [x] **Step 1：写用户序列失败测试。** 建 20 镜任务，让 9、12、14、19 中的 9/19 共享旧路径；依次重生 9、12、14、19。每轮断言只有目标路径和哈希变化；最终 9/19 不同路径、不同哈希，9 保持第一轮新结果，dirty 恰为四个目标且非目标无额外 dirty。
- [x] **Step 2：写共享形态参数化测试。** 四种形态各以“源帧”与“子帧”为目标跑一遍：(a) 拆帧继承——两帧 `visual_type="image"`、同一路径；(b) 遗留 `image_reuse`——跟随帧 `visual_type="image_reuse"`、同一路径；(c) 目标本身是 (a)/(b) 的子帧；(d) `ai_video`——两帧共享同一 i2v 首帧图路径。断言非目标视觉三字段、`regen_state(_at)`、`visual_committed` 完全不变。
- [x] **Step 3：写旧文件与 segment 一致性测试。** 源帧重生后，只要非目标仍引用旧路径，旧文件字节必须保留（worker 的缓存 segment 由该文件编码而来）；只有目标进入 dirty。最后一个引用迁移后才允许删除旧 AI 文件（`img_`/`shot_` 前缀；用户上传与 embedded 本就不删）。
- [x] **Step 4：运行并确认 RED。** 执行 `cd backend && uv run pytest tests/test_frame_regenerate_visual_isolation.py -q`；必须看到非目标被改写或额外 dirty 的真实失败。若旧实现全绿，先修夹具。
- [x] **Step 5：迁移依赖 H7 的既有测试，改写契约而非删覆盖。** 共三条：
  - `test_frame_regenerate_target_outcome.py:258` 改名为表达“复用帧保持独立”：`:280` 由“复用镜等于新路径”改为仍等于 `visuals/img_0001.png` 且文件哈希不变；`:281` 的“旧文件已删除”翻转为“旧文件保留”；`:282` 的 dirty 断言由包含 `{1, 2}` 改为恰含目标、不含 2；audio/SRT 字节不变断言保留。
  - `test_frame_regenerate.py:728` 改为“复用帧不被改写、不进 dirty”——注意它的 `fake_render` 把新画面写回同一路径，此用例只断言非目标不被改写与 dirty 集合，不承担哈希断言。
  - `test_frame_regenerate_target_outcome.py:379` 的 `test_bg_failure_after_commit_marks_dirty_and_relaxes_stage`：故障注入点 `:391` 由 qualname 含 `_reuse_updater` 改为含 `_clear_pending`（路由在画面提交之后、写 `done` 之前的写回，`routers/video_gen.py:3115`），`:380` 的 docstring 同步改写；`:399-404` 的断言一条不动（`regen_state == "error"`、`visual_committed is True`、`regen_failed_stage == "tts"`、文案含“画面重生失败”、dirty 已写）——它仍然覆盖“画面已提交、后续写回失败、保留 dirty 并把阶段放宽到 tts”这层保护。不得删除该用例。
  - 同文件 `:218`（无其他引用时旧文件删除）保持不动，作为“无引用才删”的对照。

### Task 2（PR1）：实现单镜独立提交与引用安全清理

**Files：**
- Modify：`backend/app/gateway/video_gen/service.py:5223`（过期注释）、`:5304-5326`（H7 段）
- Test：Task 1 全部文件

**Interfaces：**
- `_make_on_frame_done` 签名与目标写回契约不变。
- `_delete_unreferenced_ai_visual(task_dir, local_rel) -> bool` 继续作为唯一旧 AI 文件引用检查/删除 helper。
- 不产生跨镜 `reuse_indices`，不对非目标调用 `repo.add_dirty_frame`。
- PR1 不改路由（含注释）。`routers/video_gen.py` 里 `_regenerate_frame_bg` 异常分支的两处“复用镜更新/复用镜写回”注释在 PR1 合入后到 PR2 合入前短暂失真，由 Task 3B 清理。

- [x] **Step 1：移除 H7 的非目标传播。** 删除 `_reuse_updater`、内存非目标路径同步和 `reuse_indices` 的 dirty 循环（`:5310-5323`）；保留原有守卫条件（`old_local_visual_path and frame.local_visual_path`）与最后的 `_delete_unreferenced_ai_visual`（`:5326`）。i2v 首帧保留场景旧路径等于新路径，helper 会因“仍被目标引用”返回 False，无需特判。
- [x] **Step 2：清理 `service.py` 内的过期注释。** 改写 `:5223` 与 `:5304-5306`（后者引用的失败复用逻辑已不存在），说明共享路径来源 = 拆帧继承与遗留 `image_reuse`、单镜操作不改非目标帧、旧文件按全帧引用检查后清理。`frame_ops.py:15-20` 对遗留冻结帧的描述仍准确，不改。常青文档经查无 H7 口径（`backend/docs/VIDEO_GEN_NOTES.md` 等零命中），无需同步；历史已执行 plan 不改写。
- [x] **Step 3：运行并确认 GREEN。** 重跑 Task 1 Step 4，再执行 `cd backend && uv run pytest tests/test_frame_regenerate_visual_isolation.py tests/test_frame_regenerate_target_outcome.py tests/test_frame_regenerate.py tests/test_frame_split_persistence.py -q`，全部通过（含 Step 5 迁移后的 `:379` 用例）。
- [x] **Step 4：跑相关回归。** 执行 backend recompose/dirty/visual availability 定向测试。worker 侧只跑回归、不改实现：`cd docker/production-worker && ../../backend/.venv/bin/python -m pytest tests/test_recompose_real_ffmpeg.py tests/test_worker_localizes_downloads.py -q -rs`（该目录无独立依赖声明与配置，须用 backend venv；`test_recompose_real_ffmpeg.py` 在无 ffmpeg 时 skip，`-rs` 输出必须是 passed 而非 skipped，否则这条证据无效）。这两个用例只回归 worker 对 `changed_frames` 的消费与本地化落盘；“只有目标 segment 被重建”由 Task 1 的 dirty 调用集断言与 worker 既有 `changed_frames` 契约共同支撑，真实重建留 §5 第 3 条。
- [x] **Step 5：实现提交。** 暂存 `backend/app/gateway/video_gen/service.py` 与 Task 1 新增、修改的测试文件，提交 `fix(video-gen): 单镜画面重生不再隐式覆盖共享路径分镜`。这一笔必须先于任何 docs 提交落地：只含文档的 PR1 不会触发后端 CI，等于修复没有经过验证，而且之后从 main 开 PR2 时这些改动不会带过去。
- [x] **Step 6：PR1 推送前全量门禁。** 在已提交的树上后台执行 `cd backend && uv run pytest tests/ -q` 全绿、`python3 scripts/check_docs_convention.py` 为 `OK`、pre-commit 通过。
- [x] **Step 7：变异验证。** 在已提交的修复上临时恢复 H7 的非目标传播，Task 1 Step 1 的用户序列必须 RED；用 `git checkout -- backend/app/gateway/video_gen/service.py` 还原，确认 `git status --short` 干净后重跑 GREEN。记录 RED 与 GREEN 的关键输出行。
- [x] **Step 8：changelog 与 docs 提交。** 写 `docs/changelog/changelog-<执行日>-video-gen-frame-visual-isolation-pr1.md` 的「验收记录」（RED→GREEN、全量汇总行、变异验证、未付费边界）；勾选本计划对应步骤；提交 `docs(video-gen): 单镜画面隔离批 changelog 与计划勾选`。
- [x] **Step 9：推送、PR、合入。** 推送前执行 `git diff --name-only origin/main...HEAD`，确认清单含 `service.py` 与测试文件而不只是文档。随后按根 `AGENTS.md` 的 PR 评审流：设 `GH_REPO` 后 push 分支、`gh pr create`（标题为批次摘要，正文带本计划与 changelog 链接，并指向 §2.2 决策表）；等 PR 侧 CI 与 AI 评审完成（后台完成通知驱动，不轮询）。无 Critical/Important 且 CI 绿则 `gh pr merge --rebase`；有发现则修复后重推复跑，属设计取舍的带回用户拍板。合入后回到 main 拉取最新，再开 PR2 的分支。

### Task 3A（PR2）：预览写回安全——操作专属文件、提交点复核与草稿页显示配套

**Files：**
- Modify：`backend/app/gateway/video_gen/service.py:4697`（`_generate_frame_preview`：读盘 `:4712-4777`、信号量 `:4778`、本地化 `:4791`、提交 `:4793-4816`）
- Modify：`backend/app/gateway/video_gen/service.py:1540`（`_delete_unreferenced_ai_visual` docstring 扩展为 preview/regen 共用）
- Modify（仅 docstring，comment-only）：`backend/app/gateway/video_gen/service.py:5039-5042`（`_cleanup_regen_orphans`）、`backend/app/gateway/video_gen/visual_sources/base.py:48-52`（`tagged_visual_name`）、`backend/app/gateway/video_gen/visual_sources/ai_image.py:270`（`_localize_image`）
- Create：`backend/tests/test_frame_preview_writeback_isolation.py`
- Modify：`backend/tests/test_frame_regenerate.py:532`（固定名断言）
- Test：`backend/tests/{test_ai_image_localize.py,test_regen_inherits_preview.py,test_preview_async_endpoint.py,test_preview_all_endpoint.py,test_preview_failed_recovery.py,test_preview_accounting_context.py,test_video_gen_preview_state.py,test_video_gen_preview_concurrency.py}`
- Modify：`frontend/src/core/video-gen/visual-version.ts`、`frontend/src/components/workspace/video-gen/video-gen-storyboard.tsx:252-256`
- Modify：`frontend/tests/unit/core/video-gen/visual-version.test.ts`

**Interfaces：**
- `_generate_frame_preview` 签名与返回值不变；公开 API 请求/响应 schema 不变。
- 读盘时机：`:4708-4711` 两道守卫保持在信号量之外（同步校验时机不变）；`:4712-4777` 的 storyboard 读盘与帧级引用/提示词计算整体移入 `async with _get_preview_sem(...)` 临界区——这段是纯本地同步计算，不增加对 Provider 的持锁时长，信号量“只限 `generate_image` 并发数”的语义不变。取得信号量并重读后，必须对重读结果重新保证三条可预览语义——目标帧仍存在、当前 `image_prompt` 非空、不是用户上传素材。做法二选一：重跑 `:4708-4711` 两道守卫（各自读盘，代价可接受），或在刚重读的原始帧 dict 上做等价检查。只重跑上传守卫不够：排队期间 `image_prompt` 可能被清空（PUT 对它没有非空校验，新增帧默认就是空的），否则会以空提示词调用付费 Provider，而提交指纹取自重读之后，拦不住它。校验不过则不生成，按既有不可预览错误落 `preview_error`。
- 提交指纹 `_preview_commit_fingerprint(frame_dict)`：全部用 `.get()` 从**原始 dict**取值（快照与提交两端同形，避免解析模型默认值造成误判），分两组：
  - 生成输入：`image_prompt`、`visual_source`、`graphic_spec`、`visible_characters`、`visible_props`。
  - 视觉三字段：`visual_url`、`local_visual_path`、`visual_type`。
- 提交点复核（D6）：`_updater` 在 `_update_storyboard` 锁内用盘面现值重算指纹。输入组不同 → 不写任何字段，标记让位原因为 `input`；视觉组不同 → 标记 `visual`；两组都不同按 `input`。`_update_storyboard` 返回后若让位：删除刚本地化的文件并抛 `PreviewSupersededError`，文案按原因二选一——`画面描述或生成设置已修改，本次预览未应用` / `画面已被其他操作更新，本次预览未应用`——由现有 `_preview_frame_bg` / `_preview_all_bg._one` 的 `except` 经 `_write_preview_error` 落 `preview_state=error` 终态。异常类定义在 `service.py` 该函数附近，继承 `RuntimeError`，不新增模块。
- 保证边界写进函数 docstring（措辞以 Global Constraints「预览写回红线及其边界」为准，不得加码）：单进程；只对提交之前已落盘的改写生效；提交之后的锁外整文件写回、他进程、任务级输入变化不在范围内。
- 本地化：`op = uuid4().hex`，`_localize_image(url, frame, task_dir, asset_tag=op)`，落 `visuals/img_NNNN_<32hex>.png`。全量渲染不传 tag 的固定命名不动。
- 旧文件清理：`_updater` 在锁内记录覆盖前的 `local_visual_path`；提交成功后 `_delete_unreferenced_ai_visual(task_dir, 旧路径)`——仍被任意帧引用则保留，用户上传与 embedded 本就被 helper 拒绝。
- 孤儿入口不变：预览写回失败的孤儿与重生孤儿同口径，由该帧下次重生起点（`service.py:5221`）与放弃（`routers/video_gen.py:3059`）清理；预览起点不新增清理调用（避免在进程数大于 1 的误配下删掉他进程的在途素材）。预览产物因此进入 `_cleanup_regen_orphans` 的 `img_NNNN_*` 通配范围：与放弃操作之间存在“本地化后、写回前被删”的窄窗口，兜底是 visual 路由本地缺失时回落 URL（`:3323-3349`），不裂图。
- 草稿页显示配套：`visualUrlVersion(url, uploadTick, localVisualPath?)` 增加可选第三参，有本地路径时版本并入路径；调用点传 `frame.local_visual_path`。更新 `visual-version.ts:2-12` 与 `video-gen-storyboard.tsx:252-254` 的过期描述。新旧前后端任意组合都不劣于现状（旧后端路径不变 → 行为同今天；旧前端遇新后端 → 仅同 URL 情形维持现状），无部署顺序约束。

- [x] **Step 1：写文件隔离失败测试。** 两帧共享固定旧文件 `visuals/img_0000.png`（拆帧继承形态），预览帧 0：目标 `local_visual_path` 变为 `visuals/img_0000_<tag>.png` 且字节为新图；帧 1 路径不变、旧文件字节不变；旧文件因仍被帧 1 引用而保留。对照两组：旧文件仅目标引用则提交后删除；旧文件为用户上传（`visuals/frame_000.png`）则永不删除。
- [x] **Step 2：写提交点复核失败测试。** 用 Event 挂起桩的 `generate_image`，分四组：
  - 真实上传路径（必须有一例走真实路由，不得全部用 helper 模拟）：先让预览进入生成，再调用真实 `upload_frame_visual` 路由替换同帧（先例 `test_frame_regenerate_target_outcome.py:1283-1385`）。上传成功自身会标一次 dirty（`routers/video_gen.py:3262`）——先断言这一次调用，再对 `svc.repo.add_dirty_frame` 做 `reset_mock()`；放行后断言上传结果保留、`preview_state == "error"` 且 `preview_error` 含“画面已被其他操作更新”、刚本地化的文件已删除、`add_dirty_frame` 没有新增调用。
  - 提交前已落盘的整文件写回：挂起期间直接整份写回 storyboard.json（形态同 `service.py:3471`，该帧视觉字段已变）；放行后断言同样让位。此用例只证明“提交时读盘面现值”的检测机制，不代表 re-render 全流程已覆盖。
  - 生成输入变更：挂起期间经 PUT 路由或等价的 `_update_storyboard` 改 `image_prompt`、改 `visual_source` 各一例；断言让位且文案为“画面描述或生成设置已修改”。
  - 对照：挂起期间只改 `narration` 与 `regen_state`（`audio_only` 重生在途）→ 正常提交。
- [x] **Step 3：写排队期间输入变化测试。** `_preview_sem` 是进程级懒单例、首个构造点定容（`service.py:72-89`），只把 `preview_all_concurrency` 设为 1 不够：用例沿用 `test_video_gen_preview_concurrency.py:62-69` 的做法，前后调用 `_reset_preview_sem_for_test()` 按本用例 config 重建。用一个阻塞任务占住信号量，发起帧预览；先断言它确实在排队（Provider 尚未被调用），再在排队期间改该帧 `image_prompt`（另一例上传替换该帧）；放行后断言：改提示词的一例按**新**提示词生成并正常提交（桩记录收到的 prompt）；上传替换的一例不调用 Provider、落不可预览错误、上传结果保留。再加两例：排队期间把 `image_prompt` 清空 → 不调用 Provider、落既有不可预览错误；排队期间删除末帧使目标索引越界 → 不调用 Provider、`preview_error` 不写到任何其他帧。删除中间帧的情形不在本用例内：目标索引会指向另一帧，重读后的校验对那一帧成立，预览会为它生成——这是帧身份只靠索引的既有问题（见风险表），本批不修。
- [x] **Step 4：运行并确认 RED。** 执行 `cd backend && uv run pytest tests/test_frame_preview_writeback_isolation.py -q`；必须看到“固定文件名被原地覆盖”“迟到预览覆盖改写结果”“排队期间读到旧提示词”的真实失败。
- [x] **Step 5：实现后端。** 按 Interfaces 改 `_generate_frame_preview`，不触碰信号量上限、路由与 preview 状态机的其他部分。同步更新 `tagged_visual_name`、`_localize_image`、`_cleanup_regen_orphans` 三处 docstring（仅注释）：操作专属路径与孤儿清理由单镜重生和单帧预览共用。
- [x] **Step 6：更新既有固定名断言。** `test_frame_regenerate.py:532` 由等于 `visuals/img_0000.png` 改为以 `visuals/img_0000_` 开头；“真实落盘”与“ready 态 dirty”断言不变。
- [x] **Step 7：运行并确认 GREEN。** 重跑 Step 4，再执行 `cd backend && uv run pytest tests/test_frame_preview_writeback_isolation.py tests/test_frame_regenerate.py tests/test_ai_image_localize.py tests/test_regen_inherits_preview.py tests/test_preview_async_endpoint.py tests/test_preview_all_endpoint.py tests/test_preview_failed_recovery.py tests/test_preview_accounting_context.py tests/test_video_gen_preview_state.py tests/test_video_gen_preview_concurrency.py -q`，全部通过。
- [x] **Step 8：本地提交。** `fix(video-gen): 单帧预览落操作专属文件并在提交点复核，不再覆盖共享旧图或他方写回`。
- [x] **Step 9：写草稿页版本失败测试并确认 RED。** `visual-version.test.ts` 增加：同 URL、不同 `local_visual_path` → 版本不同；同 URL 同路径 → 版本稳定；并把既有源码级守卫扩为断言调用点传入 `frame.local_visual_path`（沿用该文件已注明的字面量匹配及其已知局限）。
- [x] **Step 10：实现并确认 GREEN。** 按 Interfaces 改 `visualUrlVersion` 与调用点、更新两处注释；执行 `cd frontend && pnpm exec vitest run tests/unit/core/video-gen/visual-version.test.ts` 与 `pnpm typecheck`。
- [x] **Step 11：本地提交。** `fix(video-gen): 草稿页缩略图版本纳入本地素材路径`。

### Task 3B（PR2）：同帧画面互斥与前端同步冲突释放

**Files：**
- Modify：`backend/app/gateway/routers/video_gen.py:55-59`（inflight 表旁新增画面在途集合）、`:2566-2573`（preview 入口）、`:2618-2629`（preview-all 入口）、`:2676-2703`（`_preview_all_bg._one`）、`:2913-2977`（regenerate 入口）、`:3064-3135`（`_regenerate_frame_bg` 及其异常分支两处过期注释）
- Create：`backend/tests/test_frame_visual_operation_conflicts.py`
- Modify：`frontend/src/core/video-gen/hooks.ts:604-622`（`usePreviewFrame`）
- Modify：`frontend/src/components/workspace/video-gen/video-gen-storyboard.tsx:757-790`（跟踪与解除跟踪）
- Create：`frontend/tests/unit/components/workspace/video-gen/preview-sync-409-release.dom.test.tsx`（沿用 `legacy-preview-backend-wiring.dom.test.tsx` 的手写 harness）
- Test：`backend/tests/{test_preview_async_endpoint.py,test_preview_all_endpoint.py,test_video_gen_preview_concurrency.py,test_video_gen_preview_state.py,test_video_gen_status_gates.py,test_frame_regenerate.py,test_frame_regenerate_target_outcome.py}`；`frontend/tests/unit/core/video-gen/{usePreviewTracker.test.ts,previewAll.test.ts}`

**Interfaces：**
- 路由新增私有 `_regen_visual_inflight: set[tuple[str, int]]`，只登记路由派发的 `mode in {"all", "visual_only"}`。批量配音（`:3496-3502` 把全部帧登记进 `_regen_inflight`）与 `audio_only` 不写入——独立集合也让手工只登记 `_regen_inflight` 的既有测试不受影响。
- 登记原子性——下列每组“检查冲突 + 写入自有登记”之间不得有 `await`：
  - 单帧 preview（`:2569` 起）：`key in _preview_inflight` 则返回 `already_running`（原样）；`key in _regen_visual_inflight` 则 409 `该镜正在重新生成画面，请等待完成后再生成预览图`；否则登记 `_preview_inflight[key]`。
  - regenerate（`:2945` 起）：`_regen_inflight.setdefault(key, placeholder)` 成功后，同一同步段内：画面模式且 `key in _preview_inflight` 则摘占位并 409 `该镜正在生成预览图，请等待完成后再重新生成`；画面模式则 `_regen_visual_inflight.add(key)`。`except BaseException`（`:2971`）摘占位的同一同步段内 `discard(key)`。
  - `_regenerate_frame_bg` 的 `finally`（`:3132-3135`）：身份比对通过、弹出 `_regen_inflight[key]` 的同一同步段内 `discard(key)`。集合以“与占位同段登记/摘除”保证摘不掉后来者的登记；`set` 无身份可比，不另存任务对象。
  - 批量 `_one`（`:2676` 起）：`key in _preview_inflight` 则跳过（原样）；`key in _regen_visual_inflight` 则跳过且不调 Provider、不写 `preview_error`；再登记占位。
- 批量入口 409（D8）：`/preview-all` 在算出 `pending`（`:2625`）之后、登记 `_preview_all_running` 之前同步检查——`pending` 中任一帧的 `(task_id, idx)` 在 `_regen_visual_inflight` 里，整个请求 409，detail 为 `第 {镜号列表} 镜正在重新生成画面，请等待完成后再批量生成预览`（1 基、升序），不启动循环。只认画面在途集合：`audio_only` 与批量配音在途不触发。前端零改动——`usePreviewAll.onError` 已直接 toast 后端 detail（`hooks.ts:636-640`）。
- 窄竞态边界：入口检查通过后、`_one` 派发前才启动的画面重生，由 `_one` 的重查跳过；该帧随后无图也无 `preview_error`，批量走既有“5 分钟无进展”兜底。只在跨页面操作时出现，接受并写入风险表。
- 同段清理 `_regenerate_frame_bg` 异常分支的两处过期注释（“复用镜更新”“复用镜写回”），改为真实剩余阶段（后置验收/配音/字幕）。
- 前端同步冲突释放：`usePreviewFrame` 的 opts 增加 `onSyncError?: (index: number) => void`，在 `onError` 调用，与 `useRegenerateFrame`（`hooks.ts:479-488`）同构。`video-gen-storyboard.tsx` 传入解除跟踪函数：`previewStartedAtRef.delete(i)`、`previewBaselineRef.delete(i)`、`releasePreview(i)`，并 `invalidateQueries([STORYBOARD_KEY, taskId])` 回读被 `onMutate` 乐观清掉的 `preview_state`/`preview_error`。`already_running`（202）、数据驱动释放、批量计数与轮询逻辑、5 分钟超时兜底均不变；不新增自动重试。

- [x] **Step 1：写冲突矩阵失败测试。** 用 Event 挂起 Provider 或 bg，走真实路由：preview 在途时 visual regen 返回 409 且不留下占位；visual regen 在途时 preview 返回 409；`/preview-all` 的待生成帧含画面在途帧时返回 409、文案含镜号、`_preview_all_running` 无登记、Provider 未被调用；待生成帧只含 `audio_only` 或批量配音在途时正常 `started`。不得依赖 sleep 猜时序。
- [x] **Step 2：写派发前重查与并发对照。** 入口检查通过后才登记画面重生 → `_one` 重查跳过且不调用 Provider；`audio_only` 与批量配音在途不阻塞 preview；不同帧 preview 可同时进入 Provider，既有并发上限不下降；同帧重复 preview 仍返回 `already_running`；同帧 regen 去重与占位 Future 语义不变。
- [x] **Step 3：写前端同步冲突释放 dom 测试。** preview POST 返回 409 时，目标 pending 立即释放、toast 显示后端 detail、storyboard 查询被 invalidate、不回写旧 preview 状态。
- [x] **Step 4：运行并确认 RED。** 执行 `cd backend && uv run pytest tests/test_frame_visual_operation_conflicts.py -q` 与 `cd frontend && pnpm exec vitest run tests/unit/components/workspace/video-gen/preview-sync-409-release.dom.test.tsx`；记录两表互不检查、批量入口不拒绝与 409 pending 未释放的失败。
- [x] **Step 5：实现后端仲裁。** 按 Interfaces 的同步登记顺序实现单帧互斥与批量入口 409，并同段清理两处过期注释。
- [x] **Step 6：实现前端。** 按 Interfaces 接线同步冲突释放；不改 `previewAll.ts` 与批量轮询逻辑。
- [x] **Step 7：运行并确认 GREEN。** 重跑 Step 4，再执行 `cd backend && uv run pytest tests/test_frame_visual_operation_conflicts.py tests/test_preview_async_endpoint.py tests/test_preview_all_endpoint.py tests/test_video_gen_preview_concurrency.py tests/test_video_gen_preview_state.py tests/test_video_gen_status_gates.py tests/test_frame_regenerate.py tests/test_frame_regenerate_target_outcome.py -q`，以及前端 `usePreviewTracker`、`previewAll`、`visual-version`、`legacy-preview-backend-wiring`、`storyboard-no-auto-preview` 定向 Vitest。
- [x] **Step 8：本地提交。** `fix(video-gen): 同帧画面预览与重生互斥，前端同步 409 即时释放`。

### Task 3C（PR2）：PR2 门禁、changelog 与合入

- [x] **Step 1：PR2 推送前全量门禁。** 后台串行执行 `cd backend && uv run pytest tests/ -q`、`cd frontend && pnpm check && pnpm test`、`python3 scripts/check_docs_convention.py`，全绿。
- [x] **Step 2：变异验证。** 四个变异点各自必须让对应用例 RED，还原后重跑 GREEN：(a) 预览恢复固定文件名 → Task 3A Step 1；(b) 移除提交点复核 → Task 3A Step 2；(c) 把读盘移回排队之前 → Task 3A Step 3；(d) 移除交叉互斥或批量入口 409（任一方向）→ Task 3B 矩阵。另对草稿页版本做一次变异：版本去掉本地路径 → Task 3A Step 9 必须 RED。
- [x] **Step 3：changelog 与 docs 提交。** 写 `docs/changelog/changelog-<执行日>-video-gen-frame-visual-isolation-pr2.md`，一份覆盖 3A 与 3B，「验收记录」列出冲突矩阵、并发保持、文件哈希、提交点复核（含真实上传路由与排队用例）、草稿页版本五组证据；保证边界原样写入，不加码；收尾说明写明部署顺序约束（前端先于 Gateway；草稿页版本一项无顺序约束）与未验证边界。对批量撞帧只能写“入口已存在的冲突立即 409；入口检查之后、派发之前才启动的画面重生仍可能走 5 分钟无进展兜底”，不得写成“批量撞车不再白等”。勾选本计划对应步骤；提交 `docs(video-gen): 预览写回安全批 changelog 与计划勾选`。
- [x] **Step 4：推送、PR、合入。** 同 Task 2 Step 9。PR 正文额外写明：PR2 改了 `frontend/`，会触发全量 Playwright；D6 的保证边界以计划 Global Constraints 为准。

### Task 4（PR3）：按帧刷新 AI 缩略图

**Files：**
- Modify：`frontend/src/components/workspace/video-gen/video-gen-detail.tsx:358-359`（状态）、`:477`、`:485`、`:1117`（三处 bump）、`:1072`（FrameStrip 传参）、`:1109`（FrameOpsPanel 传参）
- Modify：`frontend/src/components/workspace/video-gen/video-gen-frame-strip.tsx:51`（prop）、`:222`（`frameThumbSrc` 调用方）、`:173-201`（`ThumbClip`）
- Modify：`frontend/tests/unit/components/workspace/video-gen/video-gen-detail-regen-release.dom.test.tsx`（harness 已截获 `stripProps`）
- Create：`frontend/tests/unit/components/workspace/video-gen/video-gen-frame-strip-thumb-version.dom.test.tsx`
- Test：`frame-ops-panel.dom.test.ts`、`video-gen-frame-ops-panel.dom.test.tsx`、`frame-ops-narration-guard.dom.test.tsx`

**Interfaces：**
- 详情页维护 `thumbVersions: Readonly<Record<number, number>>`（初值 `{}`）；“初次加载版本”沿用现有的惰性 state 写法 `const [initialThumbVersion] = useState(() => Date.now())`——不得改成 `useRef(Date.now())`，渲染期直接调用 `Date.now()` 命中 `react-hooks/purity`（error 档）。`thumbVersionFor(idx)` 取映射值，缺省回落初值；`bumpThumbVersion(idx)` 只写一个键。
- `FrameStrip` 改收 `thumbVersions` 与 `defaultThumbVersion`，内部对每帧算出 number 传给 `ThumbClip`；`ThumbClip`、`frameThumbSrc`、`getFrameVisualUrl` 签名不变。`FrameOpsPanel` 仍收选中帧的单个 number，无需改动。
- 三处 bump 改为带帧号：`:477`/`:485` 用释放效应里的 `idx`；`:1117` 用闭包里的 `f.index`——`FrameOpsPanel` 以 `key={f.index}` 挂载，闭包绑定的是上传时的那一帧，没有选帧漂移。

- [x] **Step 1：写多帧刷新失败测试。** 详情页 harness：三帧任务，目标帧 done 且 committed 后，`stripProps.thumbVersions` 只含目标键；上传替换同样只含目标。帧条 dom 测试：给定两键映射，只有这两帧的 `<img src>` 带 bump 版本，其余帧仍是默认版本；regen tracker 不变。
- [x] **Step 2：运行并确认 RED。** 当前全局 `thumbVersion` 应导致映射无法表达按帧版本、非目标 src 同时变化。
- [x] **Step 3：实现按帧版本映射。** 保留初次加载版本与加载失败重试（`imgFailed` 随 src 复位）；后端的 `Cache-Control: no-cache` 不动；不得通过 React key 重挂载整个帧条（`ThumbClip` 仍以 `frame.index` 为 key）。
- [x] **Step 4：运行并确认 GREEN。** 重跑 Step 2 与三个 frame-ops 相关回归，执行 `cd frontend && pnpm typecheck`。
- [x] **Step 5：本地提交。** `fix(video-gen): 缩略图破缓存按目标分镜隔离`。

### Task 5A（PR3，可独立裁剪）：Remotion 静帧按已提交素材刷新

**Files：**
- Modify：`frontend/src/components/workspace/video-gen/still-preview.tsx:19-31`（props）、`:124`（effect 依赖）
- Modify：`frontend/src/components/workspace/video-gen/remotion-course-frame-ops.tsx:127-132`（传入 `materialKey`）
- Modify：`frontend/src/core/video-gen/visual-version.ts`（新增纯 helper `frameMaterialKey`）
- Create：`frontend/tests/unit/components/workspace/video-gen/still-preview-material.dom.test.tsx`
- Test：`frontend/tests/unit/core/video-gen/visual-version.test.ts`、`remotion-course-frame-ops.dom.test.tsx`
- 不改：`remotion-course-storyboard.tsx`（编辑器卡片保持手动刷新，避免每张卡片在提交后各起一个 remotion-worker 任务）、still API、缓存 key、模板

**Interfaces：**
- `StillPreview` 增加可选 `materialKey?: string` 并入 effect 依赖；调用方传 `frameMaterialKey(frame)`，取值为 `local_visual_path` 与 `visual_url` 串接。
- 刷新时机：视觉三字段只在画面提交时落盘（`_make_on_frame_done`，`service.py:2858`；`running` 期间后端不清盘面视觉字段），路径只在提交时变化一次。`all` 模式下提交发生在 `running` 期间，静帧会在“画面已提交、整项仍 running”时刷新一次——这是期望行为；“running 但尚未提交”不触发。不要把 `regen_state_at` 或 `visual_committed` 放进 key。
- 请求的取消语义：effect cleanup 只停止前端等待与轮询，不会取消已入队的 remotion-worker 静帧任务（它会自然完成并进入缓存）。后置验收失败时 `_restore_frame_visual` 写回旧值，key 变回后命中旧 cache_key 秒回，用户看到的是旧画面。
- 明确不覆盖：上传同名替换（路径不变，不触发刷新；缓存 key 问题见 §7）。
- 行为性质：推翻 T-E6（R21）“重生后手动刷新静帧”的既定选择（`still-preview.tsx:64`、`:151-161`），改为提交后自动刷新一次，刷新按钮保留。成本 = 选中帧每次画面提交多一个 remotion-worker 静帧任务（10–30s 量级）。若用户决定裁剪，整 Task 跳过即可，Task 5B 不依赖它。

- [ ] **Step 1：写静帧生命周期 dom 测试。** 挂载一次请求；running 且未提交（`regen_state_at` 变、素材 key 不变）不新增请求且旧 blob 保留；running 且已提交（素材 key 变、`regen_state` 仍为 running）新增恰好一次请求并 revoke 旧 blob；无提交的 error 不触发；`layout` 改变仍触发。记录 RED 范围：只有“素材 key 变化后恰好一次请求”在改前失败，“未提交的 running 不新增请求”改前即绿，作为回归守卫写入，不冒充 RED。
- [ ] **Step 2：实现最小接线。** 预览降级示意图继续明确标识，不能拿共同 fallback 冒充真实素材。
- [ ] **Step 3：运行并确认 GREEN。** 重跑 Step 1 与两个相关回归，执行 `cd frontend && pnpm typecheck`。
- [ ] **Step 4：本地提交。** `feat(video-gen): Remotion 静帧在素材提交后自动刷新一次`。

### Task 5B（PR3）：可区分字节的 E2E 行为验收与 PR3 收尾

**Files：**
- Modify：`frontend/tests/e2e/utils/mock-video-api.ts:844-862`（visual GET）、`:755-839`（regenerate）
- Create：`frontend/tests/e2e/video-gen-frame-visual-isolation.spec.ts`（参照 `video-gen-frame-regen.spec.ts` 的 mock 用法与终态等待）

**Interfaces：**
- mock visual GET：在样例图字节尾部追加帧号与代次标记（浏览器可正常解码；字节按帧、按代稳定且互异）。
- mock regenerate：目标帧 done 时递增该帧代次并写入新的 `local_visual_path`（`visuals/img_NNNN_<started_at>.png`，与后端版本化命名一致）；非目标帧字段不动；终态可延迟。
- 证据边界：该 E2E 走 mock，验证的是前端不串帧、不误刷以及 mock 契约；后端隔离由 Task 1 的真实 service 测试证明。
- 懒加载处理：帧条缩略图是 `loading="lazy"`，选帧滚动会让画面外的图首次进入视口并首次加载，这不是错误刷新。必须先预热再记基线。

- [x] **Step 1：扩展 mock 并先自证。** 验证不同帧、不同代的响应体确实不同，deferred 可控制，非目标字段不被 mock 改写；若夹具自身同图，先修夹具再写页面测试。
- [x] **Step 2：写 Playwright 用户序列。** 20 帧 ai_image 任务，初始 9/19 共享 `local_visual_path`。先把帧条横向滚到两端（或经 `page.evaluate` 把帧条 `img` 的 `loading` 置为 eager），等待全部缩略图 `complete`，再记录基线：每帧 `<img src>` 字符串与请求计数。然后依次重生帧 10、13、15、20，每次等待本轮真实终态。断言：帧 9 与 19 的 visual 响应体不同；四轮后帧 9 的响应体相对第一轮完成时不变；帧 19 为第四轮新字节；全程非目标帧的 `<img src>` 字符串不变、预热之后没有新增 visual GET、没有新增 regenerate POST。静帧请求不在本用例断言（ai_image 任务不发静帧），由 Task 5A 的 dom 测试覆盖。
- [x] **Step 3：运行行为门禁。** Playwright 的 webServer 会先执行 `pnpm build`（分钟级），按长命令规范后台运行：`cd frontend && pnpm exec playwright test tests/e2e/video-gen-frame-visual-isolation.spec.ts --workers=1`，随后 `--repeat-each=3 --workers=1`；不得使用 `networkidle` 充当完成条件。
- [x] **Step 4：PR3 推送前全量门禁。** 后台执行 `cd frontend && pnpm check && pnpm test` 全绿、`python3 scripts/check_docs_convention.py` 为 `OK`。
- [x] **Step 5：变异验证。** 恢复全局 `thumbVersion` → Task 4 必须 RED；若保留 Task 5A，把 `materialKey` 从 effect 依赖移除 → Task 5A Step 1 必须 RED。还原后重跑 GREEN。
- [x] **Step 6：本地提交。** `test(video-gen): 验证连续分镜重生保持画面独立`。
- [x] **Step 7：changelog 与 docs 提交。** 写 `docs/changelog/changelog-<执行日>-video-gen-frame-visual-isolation-pr3.md`，「验收记录」记录 DOM 请求计数、E2E 响应字节证据与变异验证；勾选本计划对应步骤；提交 `docs(video-gen): 精确回显批 changelog 与计划勾选`。
- [x] **Step 8：推送、PR、合入。** 同 Task 2 Step 9。

### Task 6：合入后终态验收与交付说明（不新增 PR）

- [x] **Step 1：终态完整本地门禁。** 三个 PR 全部合入后，在最新 main 上后台串行执行 `cd backend && uv run pytest tests/ -q`、`cd frontend && pnpm check && pnpm test`、Task 2 Step 4 的 worker 定向回归、根 `make check` 与 `python3 scripts/check_docs_convention.py`；记录关键汇总行。
- [x] **Step 2：审查累计 diff 与工作区。** 以 `git diff ae39eb2b..HEAD --stat` 对照 §3 allow/ban；执行 `git diff --check`、`git status --short`；删除本批临时日志、媒体与测试输出，不触碰用户已有改动。确认无 config_version、数据库 migration、Provider、Worker 生产、上传端点、任务级渲染端点、`previewAll.ts` 或模板变化。
- [x] **Step 3：回填计划状态并清理。** 把本计划状态头改为已执行（三个 PR 的合入 commit、三份 changelog 链接、终态门禁汇总行、未验证边界），纯 docs 小修按约定直推 main；`git worktree remove` 并删除远程分支。
- [x] **Step 4：部署顺序说明（默认不部署）。** 获授权后：PR1 只发 Gateway，无顺序约束；PR2 先发布前端、再发布 Gateway（旧前端遇到新 409 会等到 5 分钟超时）；PR3 只发前端。Worker 无需因本批重建。已打开的旧标签页仍跑旧 JS，冲突时会等待 5 分钟超时后才提示，刷新页面即恢复——属预期过渡，写入交付说明。
- [x] **Step 5：回退预案。** 代码回退前停止新操作并 drain 在途任务；不得删除 storyboard 仍引用的 `img_NNNN_<op>` 文件，不做破坏性数据库 downgrade。本批无 schema 迁移，旧版本可继续读取版本化本地路径，但回退后会重新暴露已修复缺陷，必须在交付说明中明示。

## 4. 量化验收矩阵

| 目标 | 通过标准 | 证据 |
|---|---|---|
| 连续独立重生 | 10→13→15→20 后，每帧只有自己的目标版本；10 不被 20 覆盖，10/20 路径与内容哈希不同 | Task 1 真实 service 测试；Task 5B Playwright 证明前端不串帧 |
| 非目标零副作用 | 非目标视觉三字段、regen 字段、Provider 调用和 dirty 均不新增 | Task 1 快照断言 |
| 共享组兼容 | 非目标继续引用旧图；旧文件与缓存 segment 保留，最后引用消失才清理 | Task 1/2/3A 文件测试 |
| 提交后失败保护不回退 | 画面已提交后的写回失败仍保留 dirty、阶段放宽到 tts | Task 1 Step 5 迁移后的 `:379` 用例 |
| 同帧写互斥 | preview 与 visual regen 双向 409；同帧去重不变 | Task 3B 确定性竞态测试 |
| 批量入口不与画面重生抢帧 | 待生成帧含画面在途帧时 `/preview-all` 整体 409；配音重生在途不触发 | Task 3B 路由测试 |
| 提交点复核（单进程、提交前） | 预览在途时目标帧的画面或生成输入被改写并落盘 → 结果让位、落 error 终态、孤儿清理；上传一例走真实路由 | Task 3A 提交点复核测试 |
| 排队期间的输入变化 | 排队期间改提示词 → 按新提示词生成；上传替换、清空提示词或末帧被删 → 不生成 | Task 3A 排队用例 |
| 非目标并发不回退 | 不同帧 preview 并发保持；`audio_only`/批量配音不被画面互斥阻塞 | Task 3B 对照矩阵 |
| 预览文件隔离 | 共享旧文件不被原地覆盖；版本化新路径提交，引用清理正确 | Task 3A 文件哈希测试 |
| 精确 UI 刷新 | 只有目标缩略图 URL/请求变化；同 URL 新本地路径时草稿页仍刷新；静帧在素材路径变化时请求一次（随 Task 5A 裁剪不适用：静帧保持手动刷新） | Task 3A/4 DOM 与 node 断言 |
| 测试能发现同图 | 至少 9/19 mock 图片字节不同，断言实际响应体而非只看 `?v=` | Task 5B 夹具自证 + E2E |

## 5. 部署后真实验收（需另行授权）

默认不部署、不调用付费 API。获得明确授权后，在隔离账号和临时短视频任务上执行：

1. 选择一个确实存在共享 `local_visual_path` 的测试任务（拆帧过的任务即有），记录操作前目标帧的 URL、路径和哈希；依次重生两个共享帧，确认二者最终独立且旧文件清理符合引用规则。
2. 在同帧注入可控预览延迟，再尝试画面重生，确认 409、无额外 Provider 计费、前端 pending 正常释放；随后按提示重试成功。另在预览在途时上传替换同帧，确认预览结果被让位并出现“本次预览未应用”提示，上传结果保留。
3. 验证 `ai_image` 与 `ai_video` 各一次目标重合成，只重建目标 segment；检查成片对应时点，非目标画面不变。
4. 若验收 `remotion_course`，区分 `/still-preview` 与 `/regenerate` 请求，确认目标素材提交后静帧更新一次（`all` 模式下这次更新先于 `done` 到达）、非目标不自动渲染。（Task 5A 已按用户确认裁掉：静帧不自动刷新，本条随裁剪**不适用**，保留手动刷新。）
5. 记录脱敏任务 ID、请求序列、哈希和真实上游错误；本地 mock/临时目录通过不得写成 Provider live 已通过。

## 6. 风险与已知边界

| 风险 / 边界 | 缓解 |
|---|---|
| 删除 H7 后共享组其余帧继续显示旧图 | 这是单帧独立语义的预期结果；旧文件与缓存 segment 同步保留，用户可显式重生该帧 |
| 预览版本化增加文件数量 | 成功后清理无引用旧文件；写回失败的孤儿由该帧下次重生或放弃清理；仍被引用的文件不得为省空间删除 |
| inflight 三结构清理错位 | visual 集合与 `_regen_inflight` 占位同段登记/摘除；占位失败路径与 bg `finally` 均覆盖，定向测试钉住 |
| 同帧预览在途时用户想重生被 409 | 预览最长 240s×重试；文案明确说明在等什么。不采用取消在途预览（状态悬挂且可能仍计费） |
| 生成期间改提示词或画面 → 结果让位 | 生成费已花、不作数；换来的是落盘画面始终对应当前提示词与最新写者，并有明确提示。排队期间的改写已通过“取得信号量后再读盘”避免白花 |
| 让位后草稿页的失败提示 | 有图帧显示红点、无图帧显示错误文案，均为如实状态；再次预览或上传替换会清掉 |
| 提交点复核的边界 | 只在单进程、只对提交之前已落盘的改写生效；提交之后的锁外整文件写回、他进程、任务级输入变化不在保证范围（§7） |
| `GATEWAY_WORKERS` 被调大 | 进程内互斥、提交点复核与既有去重同时失效；Task 0 要求确认部署值 |
| 与 pending generation 计划的关系 | 两计划路径重叠须串行；该计划不改单帧/预览代际语义，本批写回安全不依赖它 |
| 批量预览与画面重生撞帧（仅跨页面） | 入口已存在的冲突立即 409 并列出镜号，不启动循环、不白等；入口检查后、派发前才启动的重生由 `_one` 重查跳过，走既有 5 分钟无进展兜底。交付说明按此措辞，不得宣称“批量撞车不再白等” |
| 排队期间帧序变化 | 帧没有稳定标识，身份只靠索引：预览排队期间删除中间帧，目标索引会指向另一帧，重读后的校验对那一帧成立，预览会为它生成。现状同样存在，且现状是提示词与提交帧错位；本批不修。末帧被删（索引越界）已由重读后的校验拦住 |
| Remotion 静帧自动刷新的负载与既定决策 | 仅详情页选中帧、每次提交一次；编辑器卡片与帧条不接。推翻 T-E6（R21）的手动刷新选择，Task 5A 可整体裁剪 |
| 同名上传替换后静帧仍旧图 | 前置缺陷（缓存 key 只哈希路径），本批不修，已登记 §7 |
| Remotion 自动 still 与真实素材重生混淆 | 请求类型和 UI 文案保持区分；静帧只在已提交素材路径变化时刷新 |
| PR 的 CI 循环 | 每个 PR 推送前跑与 CI 同源的全量门禁和变异验证；PR 正文带决策表入口，评审发现属取舍的带回拍板而不就地扩改；改了 `frontend/` 的 PR 会跑全量 Playwright（CI 内失败自动重试 2 次），新 E2E 用例先在本地单跑通过再推送 |
| 真实事故尚未做现场 JSON 取证 | 实施测试覆盖已复现机制；部署后第 1 条补齐真实共享路径任务验收，不把假设写成现场事实 |

## 7. 范围外发现（已登记 `docs/findings-backlog.md`）

本计划定稿前已查 backlog：无与本批同根因的未决项。评审中确认、但按本批边界不修的同类或相邻问题如下，均按约定登记、不顺手改：

1. 静帧缓存 key 只哈希素材路径字符串：同名（同扩展名）上传替换后静帧恒为旧渲染，手动刷新也命中旧缓存。指针：`backend/app/gateway/video_gen/pipelines/remotion_course_props.py:703-716`。
2. 上传替换按目标帧号写固定文件名：对帧号与文件名一致的那一帧上传时原地覆盖该文件，拆帧后共享它的兄弟帧一并被换。指针：`backend/app/gateway/routers/video_gen.py:3205`、`:3257`。
3. `_cleanup_regen_orphans` 按文件名中的帧号通配：拆帧/重排/删帧使帧号漂移后，旧帧号名下的孤儿不再被任何帧的清理命中（只漏清、不误删）。指针：`backend/app/gateway/video_gen/service.py:5053-5057`。
4. Remotion 帧条成片缩略图不随素材提交自动重渲，保留旧成片画面直到刷新页面。指针：`frontend/src/components/workspace/video-gen/video-gen-frame-strip.tsx:151`。
5. storyboard.json 的锁外整文件写回（任务级渲染收尾 `service.py:3471`、QC 降级 `:2385`/`:2430`、提前落盘 `:3407`、vimax 任务准备 `:5820`）不经 `_update_storyboard` 的锁，会丢失渲染期间并发落盘的增量写（在途预览的提交与 `preview_state` 等）——这正是提交点复核在“提交之后”管不到的那一段；建议任务级 render/re-render 入口遇同任务预览在途即 409（与 `routers/video_gen.py:2521` 的 `_regen_inflight` 预检同款），或收尾改走锁内合并写。
