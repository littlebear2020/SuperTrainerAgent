# Video-gen 单镜重生、真实重合成与单行语义字幕修复实施计划

> **状态**：已执行（2026-11-30 全部合入 main：PR1 #71 https://github.com/littlebear2020/SuperTrainerAgent/pull/71 → `ff614585`、PR2 #72 https://github.com/littlebear2020/SuperTrainerAgent/pull/72 → `03a95501`、PR3 #73 https://github.com/littlebear2020/SuperTrainerAgent/pull/73 → `32363df2`，三个 PR 严格串行、各自通过 CI 与 AI 评审；changelog：`docs/changelog/changelog-2026-11-29-video-gen-frame-regeneration-subtitle-repair-pr1.md`、`docs/changelog/changelog-2026-11-29-video-gen-frame-regeneration-subtitle-repair-pr2.md`、`docs/changelog/changelog-2026-11-30-video-gen-frame-regeneration-subtitle-repair-pr3.md`；终态 origin/main `32363df2` 门禁：backend `10605 passed, 98 skipped`、worker `362 passed`、frontend `pnpm check` 0 errors + vitest `2224 passed`、`make check` 通过、docs convention 通过；未部署、未调用付费 API；§9 真实 Provider 验收未执行。定稿 2026-11-29，同日用户 `/goal` 确认执行；调研基准 commit `5b8fd0fb`；同日按代码核验评审修订，决策见 §12。）
> **TL;DR**：离线复现已证明 AI 生图/生视频的目标镜失败会被整批覆盖率掩盖，外层仍写 `done`，重合成继续使用旧镜头；字幕则被现行代码主动折成两行，且连续词时间戳被错误合并、切点按宽度比例猜测。方案 = 目标镜硬结果与旧片保护 → 单行语义切分与字符级词对齐 → 前端终态/缓存/失败回显闭环。影响 backend、worker 测试和 frontend，不改数据库结构、Provider 配置或 Remotion 模板。
> **For agentic workers：** 使用 `executing-plans` 单执行者串行实施；每个 PR 先用独立 worktree（从 `origin/main` 开分支）隔离工作区。本计划已随执行确认入库 main，各 PR worktree 自带本文件。每个修复先写会失败的测试、确认 RED，再写最小实现；PR1 → PR2 → PR3 不得并行，不得在多个 worktree 同时改共享文件。

## 1. 目标、边界与成功标准

### 1.1 用户目标

1. 已产出 `ai_image` / `ai_video` 视频后，单镜重生结果真实：`regen_state=done` ⇔ 本镜新画面已生成并落盘，且该 `done` 属于本次操作；失败必须显示真实失败、按阶段留痕（画面 / 配音）且可重试，不得把旧镜或占位镜冒充新结果；画面阶段的失败只能被画面阶段的成功或用户显式「放弃重生、沿用旧画面」清除，配音成功不得清除（§12 R-1），未解决期间该镜只能重试原阶段或显式放弃（§12 R-11）；放弃仅在画面阶段失败且新视觉从未提交到 storyboard（`visual_committed=False`，旧镜文件未被覆盖）时可用。
2. 点击“重新合成”后，只有在 Worker 用当前分镜产出了可解码的新成片时才成功；失败保留上一份成片并展示原因。
3. 新生成镜头在帧条和操作面板中立即可见；失败任务刷新/重新打开后仍能检查镜头。
4. `video_gen` 普通成片（`subtitle.srt` / `.ass` 烧录）与 ViMax 自动字幕每条 cue 始终只有一行；超出宽度时新增 cue，不插 `\N`、不写 SRT 真实换行、不缩字、不截断正文。`remotion_course` 的 Remotion 模板字幕不在此列（见 §1.2）。
5. 断句优先级稳定：句末标点 > 子句标点 > 空格/连词等语义边界 > 最后的硬切；标点不得落到下一条开头，括号/引号、数字、小数、英文词不得被不合理拆散。
6. 有词级时间戳（`frame.srt` 非空）时，字幕时间边界由实际文本与 TTS 词级时间戳的字符对应决定，不再按词数/宽度比例猜；无词级时间戳的 TTS 或对齐失配时才显式回退到时长分配并留痕。

### 1.2 范围

- 主修复类型：`ai_image`、`ai_video`，含存量别名 `ai_visual`。
- 字幕语义修复覆盖 video_gen 普通成片（`subtitle.srt` / `.ass`）与 ViMax；不改 ViMax 逐镜重做算法。`remotion_course` 的模板字幕**不在本批范围**：它读的是 TTS 原始逐词 `frame.srt`（`service.py:1197` 写入，`remotion_course_props.py:421` 直读，无词级数据时合成句级），而 `_write_storyboard_srt` 的重切结果从不回写 `frame.srt`——本批不改变 Remotion 字幕的断句/对齐，其显示本已单行（逐词或合成长度受控），保持现状；接入语义断句需改 props 与模板，另行立项（Task 4 登记 backlog）。不改 Remotion 模板、像素基线或品牌包。
- `voice_twin` 继续使用其当前两行策略（`segment()` 缺省 `max_lines=2`），通过内部参数隔离，不随本批改行为；PPT 字幕走 vendored `skills/public/ppt-master/scripts/tts_backends/subtitle_timing.py` 独立引擎，不经过 `subtitle_engine`，与本批无关。
- 保留“单镜重生成功后，由用户显式点击重新合成”的现有交互；不在本批新增自动付费重生或自动合成。
- 不新增行数开关，不新增数据库列，不改 `config*.yaml`，不新增第三方分词库。

### 1.3 明确不做

- 不重复重写 `_finalize_output` / `_ffmpeg_convert_format`。**PR1 实测订正（2026-11-29）**：`_finalize_output` 的原子替换只覆盖非 mp4 路径；mp4→mp4 的最终步（`_ffmpeg_convert_format` stream copy + faststart）是同 inode 原地重写 `output.mp4`，该窗口内崩溃/磁盘满会损坏上一份成片（拼接/调色/淡入淡出阶段失败不受影响）。已登记 findings backlog，是否另批修由用户决定；worker 生产实现在 PR1 ban 内，本批不改。
- 不把 Provider 重试、内容审核、模型选型、参考图策略纳入本批；真实上游错误若仍存在，另行按实际日志立项。
- 不实现 BGM 换曲、成片改画幅、历史视频批量迁移；字幕编辑器不开放手工新增/删除 cue，但升级锁定字幕时允许规则化拆分超宽 cue（§12 R-2）。
- 不改 Worker 的两条既有降级策略：损坏素材 → 黑场占位继续、字幕烧录失败 → `subtitle_status=failed` 继续出片（E2 设计，`video_gen_ai_visual.py:490-497/608-616`、`_ffmpeg_helpers.py:546-556`）；本批“失败保留旧成片”只在拼接/交付校验等真正走任务失败路径的接缝上断言。
- 不建完整 HTTP→Gateway→Worker→DB 的隔离库 E2E；PR1 以路由函数级（直接调 `_regenerate_frame_bg`）+ 服务级探针 + Worker 真实 FFmpeg 三层覆盖接缝（§12 R-4）。
- 不在本批实现 `docs/plans/pending/2026-11-24-video-operation-generation-plan.md` 的完整 generation/attempt 体系；两份计划若均启动，必须串行，禁止并行修改 `service.py`、路由和前端 hooks。
- 不为新字幕另建 LLM chunks 持久化；旧任务升级优先复用旧 LLM 缓存（经新规则校验），不合格才走规则链（§6 Task 7、§12 R-3）。

## 2. 调查证据与根因

### 2.1 已复现：目标镜失败被写成成功【P0】

代码链：

- `backend/app/gateway/video_gen/service.py:4889-4897` 用 `only_frames=[frame_index]` 调视觉源，但没有对“本次目标镜”做成功后置验收。
- `backend/app/gateway/video_gen/visual_sources/ai_image.py:509-583` 和 `visual_sources/ai_video.py:959-982` 以全分镜覆盖率判定整批是否失败（`MIN_COVERAGE`：ai_image 0.6、ai_video 0.5）；其他镜的旧 URL 会抬高覆盖率。
- `backend/app/gateway/routers/video_gen.py:2916-2935` 只要 service 没抛异常，就标 dirty 并写 `regen_state=done`。
- `backend/app/gateway/video_gen/visual_sources/ai_video.py:857-882` 失败时只在内存写静态占位；`on_frame_done` 仅在成功路径 `:690-691` 调用，占位不会持久化，磁盘继续保留旧镜。

不联网、不付费的服务级探针分别强制目标镜生图/生视频失败，实际输出：

```text
IMAGE regen_state=done，dirty_marked=1，disk_visual_url=旧 URL
VIDEO regen_state=done，dirty_marked=1，disk_visual_url=旧 URL，disk_local_path=null
```

结论：这是“重生假成功 → 重新合成仍用旧镜”的直接根因，不是单纯前端缓存。

### 2.2 重新合成的真实失败与假成功必须分开【P0】

- `backend/app/gateway/video_gen/service.py:2387-2400` 会把任何 `regen_state=error` 的帧拦在重合成前；一次失败后持续 409 是现有保护，不应为让流程“通过”而删除。但后端没有任何清除 `regen_state=error` 的路径（只有成功 regen 才写 `done`；前端 `regenTrack.ts:19` 只是点击时乐观清缓存）——PR1 修后 Provider 持续失败 = 任务永久不可重合成，必须给出显式出口（§12 R-1）。
- 画面与配音共用同一个 `regen_state`：批量重生配音在 `service.py:2053-2066` 对 TTS 成功帧无条件写 `done`，路由单帧成功路径（`routers/video_gen.py:2935`）也不分 mode——画面阶段的 error 会被一次无关的配音成功清掉，随后旧画面静默合成。`_set_regen_state` 在非 error 时还会删除 `regen_error`（`:4746`），所以只保留失败阶段不够，错误正文也要在非覆盖操作期间保留。`regen_state_at`（`:4742`）每次状态变化都写，可作本轮判代与版本参数。`frames_in_regen_error`（`visual_availability.py:182`）只认 `regen_state == "error"`——若非覆盖操作把帧写成 `running`，这个窗口内 recompose 不会被该帧拦住。
- `service.py:4996-5003`：`all` 模式下视觉已落盘（`on_frame_done` 已执行）后 TTS 失败 → 标 dirty 并抛出 → 路由写 error。此时磁盘已是**新**画面。而且“画面阶段失败”不等于“磁盘未变”：`on_frame_done`（`:4874-4897`）在新视觉生成后立即写盘，随后的复用镜更新（`:4899-4919`）、覆盖率检查、service 后置验收仍可能失败——仍是 visual stage，磁盘却已是新画面。只有“画面段失败 **且** 新视觉未提交”才能承诺沿用旧画面。
- 本地化在回调之前写**固定路径**：`_localize_image` → `visuals/img_{index:04d}.png`（`ai_image.py:553-559`、`:285`）、`_localize_video` → `visuals/shot_{index:04d}.mp4`（`ai_video.py:606-613`、`:182`），然后才调 `on_frame_done`。storyboard 层的“未提交”不等于文件层“未覆盖”：回调失败时 storyboard 仍指旧路径、文件内容却已是新素材。真正的旧镜保护必须落到文件路径上。
- `backend/app/gateway/video_gen/service.py:2414-2435` 真实派发 Worker；`docker/production-worker/pipelines/_ffmpeg_helpers.py:955-975` 的 `_finalize_output` 对非 mp4 路径原子替换旧输出（mp4→mp4 最终步为原地重写，见 §1.3 订正）。
- `docker/production-worker/worker.py:584-588` 只在成功后清 dirty；这是正确语义，保留。
- 旧 E2E 文档中“output.mp4 不覆盖”的历史缺陷已被 `_finalize_output` 修复；本批需增加内容级回归，防止再次只凭状态判断成功。
- 当前本机没有运行 gateway/frontend/worker，也没有可复查的历史任务产物或相关错误日志；因此“每次失败的上游 Provider 原因”仍未证实，不能宣称本计划能修复所有外部生成失败。

### 2.3 镜头回显与失败可见性缺口【P1】

- `frontend/src/components/workspace/video-gen/video-gen-detail.tsx:225-228` 的 `showTimeline` 不含 `failed`；失败任务重新打开详情页时，帧条/操作面板失去数据源。
- `frontend/src/core/video-gen/api.ts:225-245` 把单镜重生响应声明成 `{frame_index, storyboard}`，实际路由返回 `{status: "started", mode}` 或 `{status: "already_running"}`（后者不带 mode，`routers/video_gen.py:2879-2881`）；类型契约失真。
- 分镜轮询只由本地 `regenPending.size > 0` 驱动（`video-gen-detail.tsx:256`）：他标签页已 running（返回 `already_running`）或运行中刷新页面时本地 pending 为空，不轮询，永远停在 running。
- 本地素材文件名固定（`visuals/img_{index:04d}{ext}`，`ai_image.py:278`），URL/路径“指纹”不能证明内容更新；Provider 也可能返回相同 URL。用指纹判“done 但内容未变 = 契约违例”会误伤合法成功。
- 详情页在 `regen_state=done` 时更新 `thumbVersion`；“新素材已落盘但后续配音失败”的部分成功场景当前没有任何可区分的信号（画面/配音共用一个 `regen_state`，见 §2.2），前端无法据此决定显示新画面还是引导重配配音——PR1 的 `regen_failed_stage` 提供该信号。
- `frontend/src/components/workspace/video-gen/work-media.tsx:70-100` 使用固定 thumbnail URL；backlog 2026-11-28 已登记重合成后的缩略图缓存风险，本批纳入。
- `remotion-course-asset-area.tsx:103-114` 在 202 受理时调用“已重新生成”成功文案/回调，把 HTTP 受理误当终态；需改为终态驱动。

### 2.4 已复现：两行与不合理断句是当前实现的主动行为【P0】

- `backend/app/gateway/video_gen/subtitle_engine.py:487-490` 无条件调用 `layout_two_lines()`。
- 同文件 `:686-713`、`:628-653` 允许短 cue 合并到 `max_width * 2`，直接制造双行。
- `:777-866` 的折行评分只看宽度方差/金字塔形状，没有标点优先级；实测出现“创建第一 / 个任务”。
- `llm_resegment()` 在 `:1263-1273` 只校验文本拼接，不校验单片宽度；超宽 LLM 结果随后仍被折成两行。
- 缓存键 `:1227` 只有旁白 + 宽度，没有算法/提示词/行数版本；升级后可能继续吃旧切分缓存。

实测样本：

```text
首先介绍视频生成的\N整体架构和核心流程
然后演示如何创建第一\N个任务并等待草稿完成
```

### 2.5 已复现：词级时间戳被错误合并且对齐比例错误【P0】

- `normalize_word_cues()` 在 `subtitle_engine.py:1107-1117` 对任意相邻 token（间隔 <20ms）一律合并，没有执行注释声称的“同一英文词”条件。连续中文词因此塌成一个词。
- `_align_word_cues()` 在 `:554-582` 按“chunk 累计宽度 × word 数量”分配时间，未做实际字符对应。
- `_split_long_cue()` 在 `:759-768` 二次拆分又回到宽度比例，丢失原始词级边界。

实测：

```text
5 个连续中文词归一后只剩 1 个词
“甲乙”实际应在 2.0s 结束，现算法在 1.0s 结束
```

可参考 `skills/public/ppt-master/scripts/tts_backends/subtitle_timing.py:35-73` 的“文本字符键 ↔ Provider 词边界”映射思路，但不得从 backend 反向依赖 vendored 技能树，也不修改该 vendored 文件。

### 2.6 旧任务与 ASS 派生缺口【P1】

- `backend/app/gateway/video_gen/service.py:1056-1081` 重合成默认只从旧 SRT 派生 ASS；只改引擎不会改变旧任务。
- 手工字幕已有“换行折叠成空格”的规则（`routers/video_gen.py:1610-1630`），保持；但仓内另有一套折叠规则——ViMax `_merge_cue_text`（`engines/vimax/narration_generator.py:102-114`）按 D2 契约：CJK 相邻不加空格、任一侧 Latin/数字加空格。对中文锁定字幕用前者会产出“创建第一 个任务”。
- 两行 cue 宽度可达 `2×max_width`（landscape 16 / portrait 13，`subtitle_engine.py:440`）；折成一行后超宽，而 ASS `WrapStyle: 2` 禁自动折行 → 溢出屏幕。“正文/时间不变”+“单行”对超宽锁定 cue 不可兼得，需明确规则（§12 R-2）。
- `ass_warning` 只在配置保存/手工保存的同步响应里返回（`routers/video_gen.py:1606/1842`）；重合成是异步的，`useRecomposeTask` 不消费该字段——升级期通知需要持久化载体。现成载体 = `degradations.py` 的 `record_degradation` sidecar（详情页 warning banner 已展示），但路由只对 `_VIMAX_SHOT_DETAIL_KINDS`（`:148`）透出 detail，其余 kind 按 `_DEGRADATION_LABELS` 取中文文案、未知 kind 走兜底「出现降级处理（kind）」（`:188-197`）——新 kind 不配文案等于用户看不到通知。
- LLM 重切的 prompt 已约束每片宽度（`宽度上限：{max_width}`，`subtitle_engine.py:1244`）：旧缓存 chunks 以单行为目标生成，双行主要来自后续短 cue 合并与 `layout_two_lines`——旧缓存可经新规则校验后复用，不必一律降级到规则链。但 prompt 约束不等于结果合法（旧实现没有强制校验单片宽度），复用前仍须过校验。另：缓存写入的是 `clean()` 之后的结果（`:1270-1295`），`clean()` 去首尾标点（`:412-422`），而 `_normalize_for_compare` 只去空白（`:1204-1206`）——复用时若拿缓存文本与原文严格等值比较，带句末标点的旧缓存会被全部误杀。
- `ass_warning` 后端已有返回值，但前端 API 类型与成功回调未消费；ASS 刷新失败时旧 ASS 仍可能被 Worker 优先烧录，不能继续提示纯成功。

## 3. 方案选择与推荐

| 方案 | 内容 | 评价 |
|---|---|---|
| A. 目标镜硬结果 + 单行策略 + 字符级词对齐（推荐） | 单镜显式 `require_all_targets`，失败保留旧镜；普通 video_gen 固定单行；文本偏移映射词级时间；旧任务按版本一次性重建 | 根治已复现根因，改动可分层测试，无需数据库迁移 |
| B. 只修前端回显与 ASS `WrapStyle` | 改缓存、关自动换行、加 toast | 不解决旧镜假成功、双行 SRT、断句和词级错位，拒绝 |
| C. 直接并入完整视频操作代际重写 | 同时改 generation、attempt、所有产物目录和状态写入 | 能解更长队列/跨代问题，但范围与风险远大于本次已证实缺陷；按既有 pending 计划另行串行执行 |

核心不变量：

1. 单镜只有在本镜新素材真实生成且成功持久化后才能 `done`，且该 `done` 必须属于本次操作（`regen_state_at` ≥ 本次响应的 `started_at`）；帧的未解决失败（`regen_state=error` + `regen_failed_stage` + `regen_error`）只能被覆盖该阶段的成功或用户显式放弃清除；未解决失败存在时，不覆盖该阶段的操作不得启动（单帧 409、批量跳过该帧），因此任一时刻最多只有一个未解决失败。
2. 新视觉未成功落盘的失败不得新增 dirty；新视觉已落盘（`visual_committed=True`）而后续任一环节失败时，必须保留真实 dirty。任何失败不得删除上一份成片、不得覆盖旧镜文件、不得把静态占位/旧 URL 当新结果；用户显式「放弃重生、沿用旧画面」仅在 `regen_failed_stage=visual` 且 `visual_committed=False` 时可用（§12 R-1、R-8、R-12）。
3. 重合成成功必须同时满足：当前输入已下发、Worker 成功、交付物可解码、输出路径指向本次结果。
4. 自动字幕输出 `!text.includes("\n") && !text.includes("\\N")`；每行显示宽度不超限，超长英文原子只允许走明确的最后硬切例外。
5. 文本不丢字（既有行尾标点清洗策略除外）、时间不重叠、不越出对应音频/镜头区间。
6. 用户锁定字幕不被 LLM 擅自重写；升级只做可解释的单行折叠，正文保留、原时间保留——折后超宽的锁定 cue 例外：在原 `\N` 处拆为两条、时间按显示宽度比例分配，并通过 degradation sidecar 持久化告知用户（§12 R-2）。

## 4. 串行 PR 与路径边界

| 批次 | 允许路径（allow） | 禁改路径（ban） | 共享基座触达 |
|---|---|---|---|
| PR1 单镜真实结果与重合成 | `backend/app/gateway/video_gen/{service.py,degradations.py,visual_availability.py,visual_sources/base.py,visual_sources/ai_image.py,visual_sources/ai_video.py,visual_sources/mixed.py,visual_sources/remotion_course_visuals.py}`；`backend/app/gateway/routers/video_gen.py`（限 `regenerate_frame`/`_regenerate_frame_bg` 与新增「放弃重生」端点）；相关 backend tests；`docker/production-worker/tests/` 新增行为测试 | Provider 实现/包裹链、frontend、config、worker 生产实现、vendored、模板 | `service.py`、视觉源接口与 `routers/video_gen.py` 单镜重生段，PR1 独占 |
| PR2 单行语义字幕 | `subtitle_engine.py`、`storyboard.py`、`service.py`、`routers/video_gen.py`（字幕保存/样式端点段）、`engines/vimax/narration_generator.py`、`degradations.py`（新增 `KIND_SUBTITLE_LOCKED_SPLIT`）；相关 backend/worker tests。`pipelines/remotion_course_props.py` 不在范围（§1.2） | voice_twin 业务实现、skills（含 vendored PPT `subtitle_timing.py`）、`pipelines/remotion_course_props.py`、模板、Provider、frontend、config | 字幕引擎、`service.py` 与 `routers/video_gen.py`，待 PR1 合入后 rebase |
| PR3 前端终态与回显 | `frontend/src/core/video-gen/**`、详情/帧条/帧操作/作品媒体相关组件、`remotion-course-asset-area.tsx`；相关 unit/e2e/mock | backend、worker、registry 禁区组件、全局 QueryClient、无关作品模块 | `hooks.ts` 与详情页，待 PR2 合入后 rebase |

若 PR1 的真实 Worker 测试暴露当前生产实现缺陷，停止并先修订本表，不得借测试名义直接扩大 worker 生产代码范围。

串行依赖说明：PR1↔PR2 的串行是**文件级**（共用 `service.py`、`routers/video_gen.py`，按 AGENTS.md 路径重叠即禁并行），无功能依赖；PR3 依赖两者（PR1 的 error 语义与放弃端点、PR2 的派生失败阻断与 `ass_warning`）。

## 5. PR1：单镜真实结果与重合成闭环

### Task 1：先固定失败场景

- [x] 新增 `backend/tests/test_frame_regenerate_target_outcome.py`，参数化 `ai_image` / `ai_video`：三镜任务仅重生镜 1，Provider 桩强制该镜失败，其余镜保留旧 URL。
- [x] 断言旧实现 RED 的准确表现：当前为 `regen_state=done + dirty=1 + 磁盘旧 URL`；目标行为为 `regen_state=error`、含镜号与可读原因、旧镜不变、无新增 dirty。
- [x] 增加成功对照：新 URL/本地路径与 `visual_type` 均落盘，dirty **含**目标镜（若该镜有 `image_reuse` 跟随帧，`service.py:4899-4919` 会把复用镜一并标 dirty——断言用 ⊇ 而非 ==），音频和 SRT 在 `visual_only` 下字节不变。
- [x] 增加 AI 视频“生成失败 → 静态占位”的显式分支：占位绝不能被判为重生成功；旧镜和旧成片均保留。
- [x] 增加分轨**完整序列**测试（走真实 `_set_regen_state` + 路由入口 + `_regenerate_frame_bg` / `regenerate_all_audio`，不是只测静态守卫）：A. 画面失败（error + stage=visual + `visual_committed=False`）→ 发起 `audio_only` → 入口 409、状态与 `_regen_inflight` 不变 → 显式放弃 → 清除 → `audio_only` 成功 → done；B. 画面失败 → `all` 重试、画面再失败 → 仍 error/visual（覆盖同 stage）→ `all` 再试成功 → done 且清除；C. 画面失败 → `all`、画面成功（`visual_committed=True`）但 TTS 失败 → stage=tts、dirty 已标、放弃端点 409 → `audio_only` 成功 → done；D. 批量重生配音：任务含 visual-error 帧与 tts-error 帧 → 前者被跳过且状态不变、后者正常覆盖并清除、其余帧 done；E. 覆盖操作运行中 `regen_state=running` 但 error/stage 原样保留、recompose 仍被拦。
- [x] 增加路由函数级测试（直接调 `_regenerate_frame_bg`，先例 `test_regenerate_frame_tts_error.py`）：画面失败时路由写 error + stage、不 add_dirty、错误文案经 `to_user_message`；画面成功 + TTS 失败时 add_dirty 并写 stage=tts；复用镜更新在 `visual_committed=True` 后抛错时 stage=visual、`visual_committed=True`、add_dirty。
- [x] 增加 service 后置验收：视觉源空 target、无 URL、类型不符、回调未持久化、只有占位都必须失败；不能只看“render 返回了”。占位识别谓词 = `local_visual_path` 以 `visuals/placeholder_` 开头（`ai_video.py:301` 的命名约定），不用“无 URL 且有本地路径”这种把合法本地化视频也算进去的模糊口径。
- [x] 增加「放弃重生」用例：仅 `regen_failed_stage=visual` **且** `visual_committed=False` 的 error 帧可放弃；放弃后 `regen_state/regen_error/regen_failed_stage/regen_state_at` 清空、dirty 不变、磁盘旧镜不变；此后重合成只因 regen error 的 409 消失，`pending_regen_frames`（旁白待重配）等其他守卫照常拦截；非 error 帧、stage≠visual、或 `visual_committed=True` 的帧调用放弃端点返回 409；该帧在途（`_regen_inflight`）或有 active pipeline 时返回 409。
- [x] 增加文件层保护用例：桩让 `on_frame_done` 的 storyboard 写回抛错（本地化已成功）→ storyboard 仍指旧路径、`visual_committed=False`、旧路径文件内容哈希不变、`op` 路径下的新文件为孤儿；随后放弃成功且孤儿被清理；下一次该镜重生开始时也会清理残留孤儿。

### Task 2：实现目标镜硬结果，保留整批覆盖率语义

- [x] 在视觉源内部接口增加可选 `require_all_targets: bool = False`，仅 `_regenerate_frame` 传 `True`；普通全量/批量渲染保持现有覆盖率（`MIN_COVERAGE`：ai_image 0.6、ai_video 0.5）与占位降级。
- [x] AIImage/AIVideo 记录结构化逐镜错误；严格模式逐镜检查“无异常 + 新视觉 URL + 期望类型 + 必要持久化”，目标失败时抛 `TargetRegenError(frame_index, reason)`（定义在 `visual_sources/base.py`，PR1 allow 已含；`RuntimeError` 子类，属性 `frame_index`/`reason`，Task 1 按属性断言；`RuntimeError` 基类使现有路由 `except` 与日志路径不变）。
- [x] 入口规则（产品规则，替代多错误集合）：帧存在未解决错误（`regen_failed_stage` 非空）时，只接受覆盖该 stage 的操作——`covers`：`all`={visual,tts,srt}，`visual_only`={visual}，`audio_only`/批量配音={tts,srt}。非覆盖操作：单帧端点在同步校验段返回 409，文案指明下一步（“第 N 镜画面重生失败未解决，请先重试画面或放弃重生”），不登记 `_regen_inflight`、不改状态；批量重生配音（`regenerate_all_audio`）跳过该帧并记录原因，不改其状态、不影响其他帧。这样任一时刻最多只有一个未解决错误，不会被非覆盖操作的失败覆盖。
- [x] `_set_regen_state` 状态模型（集中实现，所有写路径共用）：① 写 `running` → `regen_state=running` + 刷新 `regen_state_at`，**不清**`regen_error`/`regen_failed_stage`（改掉 `:4746` 的无条件 pop）；② 写 `error` → state/at + `regen_error` + `regen_failed_stage`（`visual`/`tts`/`srt`），`_regenerate_frame` 在画面段、TTS 段、SRT 段的 except 分别带 stage——由入口规则保证只有覆盖操作能走到这里，所以覆盖旧值是对的（`all` 重试过了画面段才可能落到 tts，说明画面错误已被新画面解决）；③ 写 `done` → 清 error/stage。只有覆盖该 stage 的成功或显式放弃才清除。
- [x] `frames_in_regen_error`（`visual_availability.py:182`）扩展：`regen_state == "error"` **或** `regen_failed_stage` 非空的帧都拦——关闭非覆盖操作 `running` 窗口内 recompose 被放行的口子。
- [x] 单镜重生的本地化文件使用本次操作专属路径，不先覆盖旧文件：`visuals/img_{index:04d}_{op}{ext}` / `visuals/shot_{index:04d}_{op}.mp4`（`op` = 本次 `started_at` 的 epoch 毫秒；保留 `img_`/`shot_` 前缀以维持既有前缀判定；AI 视频续写/延伸文件同样带 `op`，复用 `_localize_video` 已有的 `dest_name` 参数）。下载/解码/ffprobe 都针对新文件；`on_frame_done` 成功写回 storyboard（新路径 + `visual_committed=True`）才算提交；写回失败 → storyboard 与旧文件完全不变，新文件为孤儿。孤儿清理：该镜下次重生开始时与放弃时删除 `img_NNNN_*`/`shot_NNNN_*` 中不被 storyboard 引用的文件；成功后在复用镜更新（`:4899-4919`）改写完所有跟随帧后删除旧路径文件。全量/批量渲染不走此规则（没有旧镜要保护，维持固定文件名）。
- [x] `visual_committed` 标志：`regenerate_frame` 同步写 `running` 时，若 mode 覆盖画面（`all`/`visual_only`）同次写该帧 `visual_committed=False`；`_make_on_frame_done` 的 updater 在写新 `visual_url`/`local_visual_path`（上条的 `op` 路径）的**同一次** `_update_storyboard` 里写 `visual_committed=True`（原子）。commit 之后的任何失败（复用镜更新 `:4899-4919`、覆盖率、service 后置验收）→ stage=visual、`visual_committed=True`，并 `add_dirty_frame`（新画面已在盘）。
- [x] Mixed/Remotion 编排层按本次实际 target 转发严格标志，不把其他源或其他镜纳入本次成功判定。
- [x] `_regenerate_frame` 再做一次 service 级后置验收，形成纵深防御；失败时不用静态占位替代用户要求的新画面。
- [x] 保持“清理内存旧值以强制生成”与“磁盘旧值直到成功才替换”分离；不新增先清磁盘素材的行为。
- [x] 路由（`routers/video_gen.py:regenerate_frame`）在派发前**同步**写 `running`（含 `regen_state_at`；mode 覆盖画面时同次写 `visual_committed=False`）并把该服务端时间作为 `started_at` 随 202 返回；`already_running` 分支也返回该帧当前 `regen_state_at` 作为 `started_at`（供他标签页/刷新场景判代）；`_regen_inflight` 登记不变，bg 函数内不再重复写 running。
- [x] 路由（`_regenerate_frame_bg`）在异常时通过现有 `to_user_message` 映射用户文案（替换 :2939 的 `type(e).__name__` 直拼）；仅成功路径执行 `add_dirty_frame → 清 pending → regen_state=done`。
- [x] 新增显式「放弃本次重生、沿用旧画面」端点（`routers/video_gen.py`，PR1 allow 已含）。前置校验：任务归属（`get_task(task_id, user_id)`）、`status ∈ {ready, failed}`、`frame_index` 在范围、`(task_id, frame_index)` 不在 `_regen_inflight`、无 active pipeline、该帧 `regen_state == "error"` 且 `regen_failed_stage == "visual"` 且 `visual_committed is False`（新视觉从未提交到 storyboard，旧路径文件未被覆盖——版本化路径保证）。动作：清 `regen_state/regen_error/regen_failed_stage/regen_state_at`；dirty 与 `pending_regen_frames` 不动；旧镜与旧成片不动；清理该镜 `op` 孤儿文件。`visual_committed=True` 的任何失败（含 visual stage 在 commit 之后的失败）以及 `stage ∈ {tts, srt}` 都不提供放弃——没有前代快照，不承诺回退；前者的下一步是重试画面，后者是 `audio_only` 重配（Task 10）。只响应前端用户点击，不做任何自动放弃。
- [x] 已存在 dirty 不得因新一轮失败被清掉；已成功写入但后续配音失败的 `all` 模式须保留真实 dirty，并将失败阶段写清，禁止报整项成功。

### Task 3：用真实 Worker 行为证明重合成不是假成功

- [x] 在 `docker/production-worker/tests/` 新增小型真实 FFmpeg 测试：两个可区分颜色的本地图像生成初版，再将镜 1 换成另一颜色，按 `changed_frames=[1]` 重合成。
- [x] 断言只有镜 1 segment 被重建；旧 output 保留到最终原子替换；最终 output 与初版哈希不同，并在各镜中点抽帧验证颜色属于新输入。
- [x] 失败注入点统一用拼接阶段（`_ffmpeg_concat` 抛异常，`_ffmpeg_helpers.py:611`）；**不用**交付校验接缝——`_validate_deliverable`（`worker.py:562`）在 pipeline 返回后才调用，此时 `_finalize_output`（`video_gen_ai_visual.py:787`）已原子替换 output，校验失败时旧片已被新产物覆盖，“旧 output 保留”会假红。断言任务 failed、旧 output 失败前后哈希一致且仍可解码、dirty 未清、错误原因可读。损坏素材 → 黑场占位继续、字幕烧录失败 → `subtitle_status=failed` 继续出片是现行 E2 降级设计（§1.3），不在本批改为整任务失败；可加一条对照断言“字幕烧录失败时任务仍完成且 `subtitle_status=failed` 可见”。
- [x] 保留并运行现有 dirty 清锁、输出原子覆盖、缓存回退测试，不改弱断言。
- [x] 运行 PR1 定向与相关回归，记录 RED→GREEN 证据；完成后写 PR1 changelog（含「验收记录」），走分支 + PR + OCR。

## 6. PR2：单行语义断句、真实词对齐与旧任务升级

### Task 4：把“单行”变成引擎硬约束

- [x] 先改测试契约：① 经 video_gen/ViMax 入口（`_write_storyboard_srt`、`narration_generator`）且断言行数或 `\N` 的测试（`test_subtitle_wrap.py`、`test_video_gen_subtitle_edit.py`、`test_vimax_narration_orientation_concat.py`、`test_vimax_dubbing_format_repair.py` 等）改为每条 cue 不含 `\n` / `\N`、超宽原文生成更多 cue；② `test_subtitle_engine.py` 中 31 处直接调 `segment()` 的用例测的是缺省 `max_lines=2`（voice_twin 口径），**原样保留不删**，另加 `max_lines=1` 的参数化用例；③ 经 `_write_storyboard_srt` 但只断言时间/文本的用例不动。
- [x] `segment()` 增加内部 `max_lines: Literal[1, 2] = 2`；`_write_storyboard_srt` 的三处调用（`service.py:1015/1024/1034`）与 ViMax `narration_generator.py:198/201` 显式传 `1`；voice_twin（`voice_twin/production_service.py:672`）不传，缺省行为不变；`remotion_course` 不在本批范围（§1.2），不改 `remotion_course_props.py`。
- [x] 在 `docs/findings-backlog.md` 登记一行：`remotion_course` 模板字幕读 TTS 原始 `frame.srt`，未接入语义断句/词级对齐（指针：`service.py:1197`、`pipelines/remotion_course_props.py:419-429`）。
- [x] 单行模式的合并上限从 `max_width * 2` 收到 `max_width`；不再调用 `layout_two_lines`。ViMax `_enforce_sequential` 加 `max_lines: Literal[1, 2] = 2` 关键字参数：合并上限取 `max_width * max_lines`，`max_lines=1` 时合并后不调 `layout_two_lines`（现在它硬编码 `max_line_width * 2` 并重折行，`narration_generator.py:135-150`）；调用点 `narration_generator.py:206` 随 `segment()` 同步传 `1`。
- [x] 超宽文本必须再拆成新 cue；无法拆开的英文/数字原子若本身超宽，走唯一明确的硬切例外并保证不丢字、不溢出第二行。
- [x] 在 SRT 与 ASS 两层增加单行断言；ASS 仍 `WrapStyle: 2`，但只关闭自动折行不能替代切分。

### Task 5：修复语义切点与 LLM 结果验收

- [x] 保留 `tokenize/join_tokens/kinsoku`，以显示宽度为硬约束重排切点：句末 > 子句 > 空格 > 连词/常见语义边界 > 硬切（优先级链已存在于 `subtitle_engine.py:286/346`，连词表复用现有 `_CONJUNCTIONS`（`:41`），不另建表）；加入短碎段与过短尾段惩罚——过短 = 折后显示宽度 < 2 个全角当量，此类尾段并入前 cue 或改选前一个合法切点——避免“啊/好/文”独立成 cue。
- [x] 切点不得位于闭标点之前、开标点之后、括号/引号对内部的不合法边界、数字/小数/英文词内部；无合法断点才允许最后的 CJK 字边界硬切。
- [x] 保留现有“行尾标点清洗”显示契约，但标点必须先参与切分，再清洗；不得把标点留到下一条开头。
- [x] LLM prompt 明确“一片就是一条单行字幕”；响应除文本等值外，还校验片宽、空片、避头避尾与合法边界。
- [x] 对 LLM 个别超宽片调用确定性修复，不因为一片超宽就放弃全部有效语义边界；文本不一致/坏 JSON/超时仍回退规则链。
- [x] 缓存键加入算法/提示词版本、`max_lines` 和宽度；缓存命中也必须重新过相同校验。缓存写入使用原子替换。

### Task 6：用文本偏移替代宽度比例猜时间

- [x] 修复 `normalize_word_cues`：只有相邻 Latin 片段在原文中确属同一不可拆词时才可合并；中文词、独立英文词、正常连续词不得仅因间隔 <20ms 被合并。
- [x] 建立去空白/大小写归一后的“原文本字符偏移 ↔ 每个 Provider word 字符区间 ↔ start/end”映射；要求完整、顺序、无重复覆盖，失配才回退。
- [x] 每个语义 chunk 顺序定位其实际字符范围：开始取首字符所属词起点，结束取末字符所属词终点；若切点落在 Provider 长词内部，按该词内字符占比插值，并钳制单调不重叠。
- [x] `_split_long_cue` 二次拆分复用同一映射，不得重新回到纯宽度比例；合并 cue 保留最早 start 与最晚 end。
- [x] 对齐失败回退到现有音频时长分配时记录帧号与原因（不记用户正文），不得把估算结果标成精确词级对齐。
- [x] 覆盖连续/有间隙词、中文二字词、英文字母拆分、数字/百分号、标点独立 token、LLM 改切点、长词内部切点、词耗尽和失配回退。

### Task 7：旧任务无付费升级与 ASS 可靠性

- [x] `Storyboard` 增加向后兼容的 `subtitle_policy_version`（存量缺省 0，当前单行版本为 1）；这是 storyboard JSON 的加法式字段，不做数据库迁移。`to_dict`（`storyboard.py:202`）与 `from_dict`（`:222`）均为显式白名单，两处同加。
- [x] SRT、ASS、storyboard.json 三者都成功后才写 `subtitle_policy_version=1`；根字段通过 `_update_storyboard(task_dir, updater)` 原子写（先例 `subtitle_locked`，`service.py:2074`），不能只改内存 `Storyboard` 对象——recompose 不重写整份 storyboard.json，内存改动不会落盘。锁定任务折叠/拆分后同样落版本（否则每次重合成重复升级）。重合成遇到旧版本且未锁定：利用现有 narration、frame.srt 与音频时长按新规则重建，不调用 LLM/TTS、不重生视觉。**优先复用旧 LLM 缓存**：按旧键 `sha256(f"{narration}|{max_width}")`（`subtitle_engine.py:1227`）在缓存文件里查找，命中的 chunks 逐片过新规则校验，合格则直接作为 `llm_chunks` 输入（零付费保住原语义断句）；不合格或缺失才走规则链。校验的文本等值按“去空白 + 去首尾标点”归一化比较（与 `clean()` 的行首/行尾标点清洗策略一致——缓存里存的就是清洗后的文本），**不用** `_normalize_for_compare` 的严格去空白等值（会把“第一句。第二句！”这类正常缓存全部误杀）；非标点正文仍须逐字等值。其余校验项：单片 ≤ `max_width`、避头避尾、合法边界。注意这与 `_refresh_ass_from_existing_srt` 的 v2 决策（`service.py:1061`）相反，仅对版本 0 任务执行一次；走规则链的路径属已知降级，changelog 写明。
- [x] 已锁定旧字幕只做每条 cue 的换行折叠与 ASS 派生，不调用 LLM。折叠规则复用 D2 契约（CJK 相邻不加空格、任一侧 Latin/数字加空格，同 `_merge_cue_text`），不用手工字幕路由的无条件空格。折后 ≤ `max_width` 的 cue 正文/时间不变；折后超宽的 cue 在原 `\N` 处拆为两条、时间按显示宽度比例分配，并通过 `record_degradation(task_dir, kind=KIND_SUBTITLE_LOCKED_SPLIT, detail="N 条已锁定字幕因单行超宽拆为两条", frame_index=...)` 持久化告知——不用 `ass_warning`，它只在同步保存响应里，重合成是异步且 `useRecomposeTask` 不消费。同时必须在 `routers/video_gen.py` 的 `_DEGRADATION_LABELS` 增加该 kind 的中文文案（如「已锁定字幕因单行超宽拆为两条，时间按字宽比例重排」；有 `frame_index` 时路由自动加「帧 N：」前缀，`:188-197`），否则走兜底「出现降级处理（kind）」、detail 不上屏。用户之后的编辑仍走现有单行校验。
- [x] 若连音频时长都不可用（`speech_duration` 与 `duration` 均缺），返回可操作错误，不用零时长/猜测结果冒充升级完成；仅缺词级时间戳不是阻断（按时长分配回退并留痕）。
- [x] ASS 写入改为同目录临时文件 + 原子替换；重合成前派生失败必须阻止本次派发并显示“字幕生成失败，未重新合成”，不得继续使用旧 ASS 假成功。
- [x] 配置保存/手工字幕保存保留 SRT 本体已保存的事实，但返回并消费 `ass_warning`；同值重试必须能真正重试派生。

### Task 8：字幕行为验收

- [x] 运行真实 `_write_storyboard_srt`：横屏、竖屏、1:1、长中文、标点、连词、括号、英文、小数、极短尾段、超长词、空/纯标点、多个镜头。
- [x] 验证 SRT 每条只有一行、文本不丢、时间不重叠、不越过帧/音频边界；ASS Dialogue 不含 `\N`。
- [x] 用本地 FFmpeg 生成短片并实际烧录 ASS，ffprobe 验证可解码；抽帧图附入 changelog 交用户检查单行、无裁切、无重影（自动断言以上一条为准；按 /goal 约定 agent 查看了 2 帧后附证据继续——8 帧在主 clone `temp/2026-11-29-video-gen-subtitle/`，用户抽查仍可选）。
- [x] 验证旧未锁任务升级零外部付费调用：旧 LLM 缓存合格时被复用（断言 LLM 未被调用且 chunks 来自旧缓存），**含句末标点的旧缓存必须命中**（“第一句。第二句！”样例）；不合格时走规则链。旧锁定任务正文/时间保持（超宽拆分除外），且 `GET /api/video/tasks/{task_id}` 返回的 `degradation_warning` 含「锁定字幕」字样（API 级断言，不只检查 sidecar 文件；`degradation_warning` 由任务详情响应注入 `routers/video_gen.py:384`，不在 GET storyboard 里）；当前版本重合成不无故重切。
- [x] 跑 ViMax/voice_twin 相关回归与 worker 字幕回归（Remotion 不受本批影响，跑既有套件确认无回归即可）；完成后写 PR2 changelog（含「验收记录」与规则链降级说明），走分支 + PR + OCR。

## 7. PR3：前端终态、镜头回显与全链路验收

### Task 9：修复单镜状态与媒体回显

- [x] 修正 `regenerateFrame` 返回类型为真实 202 判别联合 `{status: "started", mode, started_at} | {status: "already_running", started_at}`（`started_at` = 服务端写入 running 时的 `regen_state_at`，PR1 提供）；同步修正 API/组件测试，不允许类型继续虚构同步返回 storyboard。
- [x] `showTimeline` 纳入 `failed`，确保失败任务刷新后仍可查看分镜与重试；轮询条件 = 本地有 pending regen **或** storyboard 任一帧 `regen_state === "running"`（后者带 300s 上限自停），覆盖他标签页已 running 与运行中刷新页面；不让所有失败任务永久轮询。本地 300s 超时停止轮询时必须显示“等待超时，可重试”并保留刷新入口（后端 stale 折算为 10 分钟），不得永久停在 running。
- [x] 本轮身份 = 响应的 `started_at`：只有 `regen_state ∈ {done, error}` 且该帧 `regen_state_at ≥ started_at` 时才释放 pending、刷新帧条与面板；迟到的上一轮 done/error 忽略。`started_at` 来源三种：POST 202 响应值；`already_running` 响应值；页面刷新后首见某帧 `running`（本页没有 POST 响应）时，取该帧当时的 `regen_state_at` 记为本页跟踪的 `started_at`，之后只接受不早于它的终态。媒体刷新用 `regen_state_at` 作版本参数（`Cache-Control: no-cache` + 版本参数）；**不以 URL/本地路径是否变化作为成功判据**（本地文件名固定、Provider 可能返回同 URL）——成功真实性由 PR1 后端不变量保证。部分成功也必须显示真实新素材，同时展示后续阶段失败。本条是过渡实现：若 pending 代际计划先合入，改用其服务端 `generation` 契约，不平行再造。
- [x] 删除“done 但指纹未变 = 契约违例”的前端判定（§2.3：会误伤同 URL/固定文件名的合法成功）；`types.ts` 已有 `regen_state_at`（`:163`），只新增 `regen_failed_stage`、`visual_committed` 字段。
- [x] 本地视觉路由继续 `Cache-Control: no-cache` + 版本参数；图片和视频都补加载失败态，不能静默停留在空白播放器。
- [x] 作品缩略图 URL 使用现有 `delivery.file_updated_at` 派生版本；查看器的媒体 key/URL 随当前交付时间更新，解决固定 URL 旧图。完成后勾掉 findings backlog 中 2026-11-28「缩略图 URL 缓存失效未处理」条目。
- [x] 主成片保留 composing→ready 刷新，并以交付 `file_updated_at` 变化补足快速终态/直接 ready 场景；若 generation 计划已先合入，则改用其 generation 契约，不平行再造一套。

### Task 10：统一受理与终态反馈

- [x] 202 仅显示“已受理/正在生成”，最终成功只能由本次 `regen_state=done` 触发；同步 4xx、异步 error、超时分别可重试且原因可见。
- [x] 修复 Remotion 素材区把 202 当成功的问题；以其本次服务端时间戳判代，done/error 后再更新预览和 toast。
- [x] 重合成按钮在已有 regen in-flight、pending 旁白、regen error 时给出具体下一步；regen error 帧按 stage 分流：`stage=visual` → 重试，或「放弃重生、沿用旧画面」后再合成；`stage ∈ {tts, srt}` → 「重配配音」（`audio_only`），不显示放弃；对 error 帧发起非覆盖操作收到 409 时，直接展示服务端文案（先重试原阶段或放弃），不另造一套本地判断；不得为提升点击率删除服务端保护。
- [x] 新增「放弃重生、沿用旧画面」按钮：仅 `regen_state=error` 且 `regen_failed_stage === "visual"` 且 `visual_committed === false` 的帧显示，二次确认文案明确“将沿用重生前的画面（本次未生成新画面）”；成功后该帧状态清空、帧条仍显示旧镜、不弹“画面已更新”。`visual_committed === true` 的 error 帧不显示放弃，下一步为重试画面。
- [x] 补 `ass_warning` API 类型和两个保存成功回调的警示反馈；SRT 已保存与 ASS 待重试分开描述。
- [x] 保留现有确认弹层与手动重合成，不新增自动收费操作。

### Task 11：真实浏览器行为验收（mock 零付费）

- [x] 扩展 `mock-video-api.ts`，支持 running→done/error、每镜新旧 URL/本地路径、dirty 增减、重合成延迟/失败、交付时间变化；先证明夹具确实能控制终态和乱序。
- [x] AI 生图与 AI 生视频分别覆盖：保存提示词 → 单镜重生 → 轮询 → 新镜画面可见 → 重新合成 → 新成片/缩略图刷新。
- [x] 覆盖目标镜失败：无假成功 toast、旧镜保留、错误可见、失败页刷新后仍可操作、重合成不会拿旧镜冒充新镜。
- [x] 覆盖部分成功、重复点击、迟到上一轮 done（`regen_state_at < started_at`，必须被忽略）、进程重启式 stale running、运行中刷新页面后到达终态、`already_running`（他标签页在跑，按其 `started_at` 判代）、本地轮询超时后显示“等待超时，可重试”、failed 直开页面、移动端无横向溢出。
- [x] 覆盖 error 帧「放弃重生、沿用旧画面」：二次确认 → 状态清空 → 重合成按钮可用 → 成片仍为旧镜；`stage=tts` 的 error 帧不显示放弃按钮、显示「重配配音」；`stage=visual` 但 `visual_committed=true` 的帧同样不显示放弃；`mock-video-api.ts` 补 `started_at`/`regen_state_at`/`regen_failed_stage`/`visual_committed` 字段与乱序终态，以及“刷新后首见 running → 以其 `regen_state_at` 为基线 → 终态到达”的序列。
- [x] 覆盖字幕编辑器旧双行数据打开/保存后变单行，以及 `ass_warning` 不冒纯成功。
- [x] 完成 PR3 changelog（含「验收记录」），走分支 + PR + OCR。

## 8. 总体验证与交付门禁

- [x] PR 间严格串行；每次 rebase 后重跑受影响测试。任一新测试在旧实现上通过，先修测试，不得直接宣称覆盖。
- [x] 后端最终：`cd backend && uv run pytest tests/ -q` 全绿。
- [x] Worker 最终：`cd docker/production-worker && python -m pytest tests/ -q` 全绿；若出现 backlog 已登记的 1 字节文件 `-`（2026-11-28 条目），单独核实并清理测试产物，不顺手改无关测试。
- [x] 前端最终：`cd frontend && pnpm check && pnpm test` 全绿。
- [x] 行为最终：目标 Playwright 单 worker 运行，再对单镜重生/重合成核心场景 `--repeat-each=3`；不使用已知不稳定的 `networkidle` 充当异步完成条件。
- [x] 根门禁：`make check` 与 `python3 scripts/check_docs_convention.py` 全绿。
- [x] 所有长测试/构建后台运行，运行期间冻结被测代码、数据库与端口；不与其他批共享可变输入。
- [x] 检查 `git status`，删除本批生成的临时日志/媒体/测试输出，不触碰当前工作区已有的用户改动。
- [x] 三个 PR 均通过 CI 与 OCR，无未解决 Critical/Important；按实际勾选更新本计划唯一状态头，并链接各 changelog。

## 9. 部署后真实验收（需另行授权）

默认不部署、不调用付费 API。获得明确授权后，使用隔离账号/临时任务并限制为每种类型一个短视频：

1. AI 生图：生成两镜短片 → 改镜 1 提示词 → 重生 → 重合成；比较镜 1 新旧素材与成片对应时点抽帧，镜 2 不变。
2. AI 生视频：同样验证动态镜头真实更新、时长/音画同步、播放器与帧条同步刷新。
3. 注入一次可控 Provider 失败：确认旧镜/旧片保留、无 done/dirty 假成功、错误可行动，恢复后重试成功。
4. 用含多句、逗号、连词、括号、英文与小数的真实旁白验收单行字幕；实际观看并抽查 ASS/SRT/成片，而非只看 API 状态。
5. 记录真实上游错误、模型、耗时和脱敏产物证据；本机 mock/FFmpeg 通过不得写成 Provider live 已通过。
6. PR1 的路由函数级 + 服务级探针 + Worker 真实 FFmpeg 三层是独立测试，**不构成** HTTP→Gateway→Worker→DB 的端到端证明（§1.3、§12 R-4 已列为范围取舍）；该闭环由本节 1–3 在部署后覆盖，交付说明不得把三层独立测试写成“端到端已验证”。

## 10. 本次调查已执行的验证

- 后端定向：`194 passed`（字幕、单镜重生、recompose、覆盖率相关现有套件）。它们全绿但未覆盖本计划新增的目标镜失败场景。
- Worker 定向：`14 passed`；输出原子覆盖/真实 FFmpeg 相关另跑 `2 passed`。
- 前端定向：`26 passed`（regenTrack、visual-version、帧操作守卫）。
- 离线服务级探针：AI 生图与 AI 生视频均复现“目标镜失败 → done + dirty + 磁盘旧镜”。
- 字幕真实函数探针：复现双行、中文语义中间断行、连续词合并和时间边界错误。
- 未执行真实页面、真实付费 API、服务器日志取证或历史实片复验；这些边界不得在交付时省略。
- 以上数字是定稿时调查跑出的结果，用于说明“现有套件全绿但不覆盖本计划场景”，不作为验收依据；验收以 §8 命令与各 changelog「验收记录」为准。

## 11. 假设与待执行时复核

- “字幕变成一个”按“每条字幕一行”理解；不是每段视频只显示一条，也不是缩小字号塞下长句。
- 现有行尾标点清洗保留；本需求中的“标点断句合理”指切点、避头避尾与语义完整，不要求恢复所有句末标点显示。
- 当前工作区存在用户未提交改动，包括 findings backlog、视频操作代际计划及 drama-studio 文件；本计划与后续执行不得覆盖或清理它们。
- 默认本计划三个 PR 先于视频操作代际 pending 计划执行；若用户改变顺序，两份计划完整串行并重做漂移评估，不能并行派发。
- 真实 Provider 的持续失败原因尚未取得日志证据；PR1 修的是“失败被伪装成功与旧镜继续合成”，不是对外部服务可用性的保证。
- 「放弃重生、沿用旧画面」与锁定字幕超宽拆分分别按 §12 R-1、R-2 落字；若改选，只需删除对应条目（R-1：§5 Task 1/2 与 §7 Task 10/11 的「放弃重生」项；R-2：Task 7 第 3 条的超宽拆分句）并在 §1.3 补已知限制。
- 画面/配音分轨（`regen_failed_stage` + 入口规则 + 覆盖操作期间保留 error 的状态模型）、`visual_committed` 标志、单镜重生版本化文件路径、本轮判代（`started_at` vs `regen_state_at`）是 R-1 的前提，不随 R-1 翻转而删除。

## 12. 评审修订记录（2026-11-29）

同日四轮评审（第一轮自评、第二至四轮 Kimi 外部评审），每条诊断均对照基准 `5b8fd0fb` 核实后才改；第三轮纠正了第二轮自己写进 Task 2 的状态模型矛盾（running 清 stage 与 done 前读 stage 互斥）与「stage=visual 即磁盘未变」的错误前提；第四轮纠正了第三轮状态模型的单槽位覆盖漏洞（非覆盖操作的失败会把 visual 错误覆盖成 tts）与「storyboard 标志 = 文件未覆盖」的错误等价（本地化在回调之前写固定路径）；§2 引用的文件/行号/符号已全部核实存在。事实性订正已就地改入正文，不再单列：`MIN_COVERAGE` ai_video 为 0.5 非 0.6；`already_running` 不带 mode；PPT 不经过 `subtitle_engine`；`test_subtitle_engine.py` 直接调 `segment()` 的两行断言属缺省模式覆盖、不是要删的旧断言；**第二轮纠正第一轮的错误结论**——`remotion_course` 并不经 `frame.srt` 继承重切结果（`frame.srt` 是 TTS 原始逐词 SRT，`_write_storyboard_srt` 不回写）、旧 LLM 缓存并非按两行宽度生成（prompt 已约束单片宽度）、Worker 对损坏素材/字幕烧录失败是降级完成而非任务失败。

| # | 决策 | 选项 | 理由 |
|---|---|---|---|
| R-1 | regen error 帧增加显式「放弃重生、沿用旧画面」出口，按 `regen_failed_stage` 分轨 | A 加端点 + 按钮（采纳）/ B 零代码、§1.3 写已知限制 | 后端无任何清除 error 的路径，修后 Provider 持续失败 = 任务永久不可重合成；显式放弃是用户明示同意，与 D1“静默用旧画面伤信任”不冲突。分轨：画面/配音共用一个 `regen_state`，配音成功会清掉画面错误（`service.py:2053-2066`、路由不分 mode）；放弃仅限 `stage=visual` 且 `visual_committed=False`（R-7、R-8）——新画面已落盘的任何失败都无前代快照、不能承诺回退（`:4996-5003`） |
| R-2 | 锁定旧字幕折后超宽的 cue 在原 `\N` 处拆两条、时间按宽度比例、degradation sidecar 告知 | 拆分（采纳）/ 允许溢出 / 保持两行 | `WrapStyle: 2` 禁自动折行，不拆即溢出；保持两行违背本批目标。通知载体用 `record_degradation`（持久化、banner 现成展示）而非 `ass_warning`（仅同步响应、重合成异步不消费）；§1.3「不增删 cue」收窄为“编辑器不开放手工增删” |
| R-3 | 旧任务升级优先复用旧 LLM 缓存（经新规则校验），不合格才走规则链 | 校验复用（采纳，第二轮修订）/ 一律规则链 / 落盘新 chunks | 第一轮“旧 chunks 按两行宽度算不可复用”判断有误：prompt 已约束 `宽度上限：{max_width}`，双行来自后续合并；旧键查找 + 校验 = 零付费保住语义断句。仍不新建 chunks 持久化 |
| R-4 | 评审明确不加 | — | regen 端点 fuzz/对抗用例、字幕黄金夹具、新 CI workflow、完整 HTTP→Gateway→Worker→DB 隔离库 E2E（路由函数级 + 服务级 + Worker 真实 FFmpeg 三层已覆盖接缝）、改 Worker 降级策略（损坏素材→占位、字幕烧录失败→继续是 E2 设计）——超出目标所需 |
| R-5 | 本轮终态身份 = 服务端 `started_at`（写 running 时的 `regen_state_at`），前端不用 URL/路径指纹判成功 | 服务端判代（采纳）/ 客户端指纹 / 等代际计划 | 本地文件名固定 `visuals/img_{index:04d}`、Provider 可能同 URL，指纹会误伤合法成功；`regen_state_at` 已存在（`:4742`），只差把它随 202 返回。代际计划先合入则复用其 `generation` |
| R-6 | `remotion_course` 模板字幕移出本批范围，登记 backlog | 移出（采纳）/ 纳入 props 改造 | 其字幕读 TTS 原始 `frame.srt`，接入语义断句需改 props + 模板（像素基线要重建），超出“不改 Remotion 模板”的既定边界；显示本已单行 |
| R-7 | regen 状态模型：`running` 不清 error/stage；recompose 守卫扩展到 `regen_failed_stage` | 覆盖期间保留（采纳）/ 画面配音独立字段 | 第二轮写的“running/done 清 stage + done 前读 stage”互斥（running 一写守卫就读不到）；`:4746` 非 error 还删 `regen_error`；`frames_in_regen_error` 只认 error，running 窗口会放行 recompose。独立字段要改前端读两套状态，重于需要。第三轮的“非覆盖操作 done 改写为 error”已被 R-11 的入口规则取代 |
| R-8 | `visual_committed` 标志作为「可放弃」的独立前提 | 独立标志（采纳）/ 仅凭 stage | `on_frame_done`（`:4874-4897`）在新视觉生成后立即写盘，复用镜更新/覆盖率/后置验收仍可失败——`stage=visual` 不证明磁盘未变。标志与新视觉同一次原子写；commit 后失败必须标 dirty（不变量 2 收窄） |
| R-9 | 旧 LLM 缓存复用的文本等值按“去空白 + 去首尾标点”归一化 | 归一化比较（采纳）/ 严格等值 | 缓存存的是 `clean()` 后文本（`:1270-1295`），`clean()` 去首尾标点（`:421`），`_normalize_for_compare` 只去空白——严格等值会把带句末标点的正常缓存全部误杀回规则链 |
| R-10 | 新 degradation kind 必须配 `_DEGRADATION_LABELS` 中文文案才算通知闭环 | 加文案（采纳）/ detail 透出 | 路由对非 `_VIMAX_SHOT_DETAIL_KINDS` 的 kind 只显示标签、未知 kind 走兜底「出现降级处理（kind）」（`:188-197`）——只写 sidecar 用户看不到；补 API 级断言 |
| R-11 | 入口规则：未解决错误存在时，不覆盖该阶段的操作不得启动（单帧 409、批量跳过） | 入口规则（采纳）/ 按阶段保存错误集合 | 第三轮的单槽位 `regen_failed_stage` 会被非覆盖操作的失败覆盖（visual error → audio_only 失败 → 变 tts → 再配音成功 → done，视觉错误消失、放弃按钮消失）。错误集合要改存储形态与前端展示；入口规则用“先解决再动别的”换掉多错误状态，且不损失任何可达结果（放弃后即可做配音） |
| R-12 | 单镜重生本地化使用本次操作专属路径（`img_NNNN_{op}` / `shot_NNNN_{op}`），storyboard 写回才算提交 | 版本化路径（采纳）/ 仅 storyboard 标志 | `_localize_image`/`_localize_video` 在 `on_frame_done` 之前写固定路径（`ai_image.py:553-559`、`ai_video.py:606-613`），回调失败时 storyboard 指旧路径而文件已是新素材——`visual_committed=False` 不等于旧文件未覆盖。`_localize_video` 已有 `dest_name` 参数可复用；保留前缀以维持既有判定 |
