# Video-gen 帧身份复核修复 PR2：写回与重排

> **状态**：已执行（2026-12-10；执行计划 `docs/plans/2026-12-09-video-gen-frame-identity-review-fixes-plan.md` §4 Task 2.1–2.4；分支 `frame-review-fixes-pr2` → PR #116 → main（rebase 合入；合入 commit 在收尾 docs 批回填）；未部署、未调用付费 API、未跑 live）。
> **TL;DR**：重排的分组 / 调度表重映射改按**实际位移**算（修前按请求里的 from/to：过期页面带 `X-Frame-Id` 或 `from == to` 时写坏 `scene_groups`，且完全不碰 `shot_table`）；拆帧首段继承父帧 id 并按 id 承接盘上扩展键（修前在途预览 / 重生的按 id 写回全部落空、协议键被 `asdict` 抹掉）；批量配音途中旁白被改的帧不再被写成「旧旁白的音」，并保留 `pending_regen_frames` 让 recompose / re-render 继续 409 引导重配。另订正 VIDEO_GEN_NOTES 的保证边界句（A7）。
> **关键决策**：M4 只比对旁白（盘上 `narration` ≠ 入口快照的 `narration` → 漂移），漂移帧保留旧音 / 旧元数据 + 保留 pending；失败 / 跳过帧的既有兜底一字未改。
> **影响面**：`backend/app/gateway/video_gen/{frame_ops,service}.py`、`backend/app/gateway/routers/video_gen.py`、`backend/docs/VIDEO_GEN_NOTES.md`；新增 `test_frame_split_identity.py`，改 5 个既有测试文件；`config_version` 未碰；前端、worker、镜像一行未动。

## 做法

**`video_gen/frame_ops.py`（Task 2.1）**

- 新增 `moved_index(old_idx, cur, insert_pos)`：旧下标 → 新下标，按**实际位移**算（`cur` = 被移动帧的当前下标，`insert_pos` = 落点），不看请求里的 from / to。
- 新增 `remap_shot_table_after_reorder(rows, cur, insert_pos)`：调度表的行仍绑原帧，只把 `frame_index` 按实际位移重映射；无表（缺键 / `[]`）原样返回。

**`routers/video_gen.py`（Task 2.1）**

- 删除 `_adjust_index`（唯一调用点就是重排的分组重映射）。
- `_reorder_updater`：`scene_groups[].frame_indices` 改用 `sorted(moved_index(fi, cur, insert_pos) …)`；其后加 `shot_table` 重映射（修前重排完全不碰调度表）。
- 越界检查 `x_frame_id is None and frm >= n_frames` **故意不改**：分组与调度表的映射已改用锁内的 `cur` / `insert_pos`，过期页面的 `frm` 不再参与任何映射，这道检查对它已无害（注释写明）。
- 注释写明旧映射漏掉的两种场景：① `cur != frm`（过期页面带 `X-Frame-Id`，被移动的是另一帧）；② `from == to`（帧仍会移到 `to - 1`，旧映射返回恒等）。

**`video_gen/service.py`（Task 2.2）**

- `_split_long_narration_frames`：段循环 `landed == 0` 分支加 `if frame.id: new_frame.id = frame.id`——首段语义上就是父帧（只缩短旁白），id 必须连续，否则在途预览 / 重生的按 id 写回全部落空（提交点找不到帧 → 静默收口）。
- `_persist` 改成三步：① 覆盖前按 id 快照旧帧；② `asdict` 整表替换 + `ensure_frame_ids`（原样）；③ 按 id 承接旧帧有、新帧没有的键（`setdefault`，只补**缺失键**）。协议键 `preview_op_id` / `preview_round` / `regen_*` / `regen_failed_stage` / `visual_committed` 不再被这次整文件写盘抹掉；`graphic_spec` / `visible_*` 是 dataclass 字段、已在 `asdict` 里且为 `None`，不会被覆盖（「故意不透传」的决定不受影响）。只管**这一次**写盘：承接的协议键活到本管线下一次整文件写盘为止（`_prepare_storyboard_video` 渲染完成后与 `_run_pipeline_engine` 里的 `write_storyboard_file` 仍会按 `to_dict()` 抹掉非 dataclass 键，属 backlog 的「整文件写盘丢原始键」）；草稿配音路径拆帧后只有 `_merge_audio_into_storyboard` 的读改写，承接的键能活到提交点。帧 id 是 dataclass 字段，不受整文件写盘影响。
- docstring 补 H2 说明：首段继承父帧 id 与盘上扩展键；在途预览提交点会因 `graphic_spec` / `visible_*` 变空而判 `input` → 落可见 error 终态（不再静默）。

**`video_gen/service.py`（Task 2.3）**

- `regenerate_all_audio`：`by_index` 之后加 `drifted: list[int] = []`；`_writeback` 在「失败 / 跳过帧 `continue`」之后加 `if f.get("narration") != new.narration: drifted.append(new.index); continue`——入口快照之后、writeback 之前这一帧的旁白被改 → 按旧旁白合成的音不写回（否则新旁白配旧音）。
- pending 过滤改成 `[i for i in pend if i not in succeeded or i in drifted]`：漂移帧保留 pending → recompose / re-render 守卫继续 409 引导用户重配该帧。
- `_update_storyboard` 之后加 `logger.warning("regenerate-audio: narration changed during bulk dubbing for frames %s (task %s); kept their pending markers", …)`（有漂移帧时才打）。
- 注释写明：改旁白端点只挡**已在跑**的帧（PR1 的 409），尚未开跑的帧仍可改。

## 与计划的偏差

① **`logger.warning` 加了 `if drifted:` 守卫**（计划写的是 `_update_storyboard` 之后无条件加一条）。无漂移时每轮批量配音都打一条空列表 warning 是噪音；语义不变。

② **T6f 夹具先把 `config.voice_id` 改成另一音色再调批量配音**（与同文件 T6a 同款前置）。音色不变时新旧音同 CAS hash，`audio_path` 的「不写回」不可观测（只能从 `duration` / `srt` / `speech_duration` 看出）；改音色后 CAS miss、新音落新文件，四个字段全部可观测。M4 本身仍只比对旁白。

③ **计划写「`test_adjust_index_*` 五条替换成 `test_moved_index_*`」，实际原有 4 条**；替换后是 5 条（noop / 前移 / 后移 / 相邻前移 / `uses_actual_move_not_request_from_to`）。

④ **`tests/test_frame_identity.py::test_split_frames_persist_non_null_ids` 跟着 H2 改口径**（计划没列这个文件）。它原断言「子帧不继承父帧 id」（2026-12-08 批的契约）；H2 让首段继承父帧 id 后，全量首跑即红（`1 failed, 12318 passed`，唯一失败项）。改成「首段继承父帧 id、后续段不继承」，id 非空 / 互不相同 / 回填内存对象（相邻用例 `test_split_frames_keep_ids_across_pipeline_rewrites`）三条原有保证不变。这是计划要求的行为变更带来的必要适配，不是新行为。

## AI 评审处置（PR #116 第 1 轮）

OpenCodeReview 报 3 条（2 medium + 1 low），无 high。处置：

| 严重度 | 发现 | 处置 |
|---|---|---|
| medium | 漂移帧只跳过 `storyboard.json` 写回，内存对象仍带「按旧旁白合成」的音，concat / SRT 用它；pending 的保留依赖改旁白端点已标；`regen_state` 已置 done | **不改代码，补注释**说明依赖已核实：改旁白端点对 ready/failed 态的旁白修改无条件标 pending（`_mark_pending = task.status in ("ready", "failed") and "narration" in edits`），批量配音只在 ready/failed 跑 → 漂移帧必已在 pending；recompose / re-render 被 pending 409 挡住、M1 只清被重配那一帧 → 音画错位不可达。回退内存侧反而有「旧产物缺失」的崩风险，故不做 |
| medium | H2 承接的协议键会被同管线后续的整文件写盘再抹一次，注释「同时修掉本条路径上的表现」易误读 | **改注释**（事实成立）：写清承接的键只活到本管线下一次整文件写盘为止（`_prepare_storyboard_video` 渲染后 / `_run_pipeline_engine`），草稿配音路径无后续整文件写盘；帧 id 是 dataclass 字段不受影响。不在本 PR 动 `write_storyboard_file`（计划 :469「整文件写盘的其它路径只登记不改」） |
| low | 重排后 `shot_table` 未按 `frame_index` 排序（插帧路径会 sort） | **不修**（low 默认不修）：消费方按 `frame_index` 查行，仅盘面行序差异；处置评论留在 PR #116 |

## RED 清单

| 任务 | 实现前 | 实现后 |
|---|---|---|
| Task 2.1（`test_video_gen_service.py` + `test_frame_id_addressing.py` + `test_frame_reorder.py`） | `8 failed`（`test_moved_index_*` 5 条 + 分组按实际位移 2 条 + `shot_table` 1 条） | `54 passed` |
| Task 2.2（新 `test_frame_split_identity.py`） | `2 failed, 2 passed`（首段继承 id / 扩展键 2 条红；`graphic_spec` 仍为 `None`、根级 `pending_regen_frames` 不变 2 条是特征化，首跑即绿） | `4 passed` |
| Task 2.3（`test_video_gen_edit_effectiveness.py::test_t6f_…`） | `1 failed`：把 `service.py` 临时换回修前版本（`git show HEAD:…`）跑，失败在 `assert f0["audio_path"] == old_path`（`…/audio/075b9137d7d5.mp3 != …/audio/cae679ba1852.mp3`） | `33 passed`（整文件） |

Task 2.1 / 2.2 的实现后复跑（rebase 到 main 之后）：`tests/{test_video_gen_service,test_frame_id_addressing,test_frame_reorder,test_frame_split_identity}.py` → `65 passed`。

## 用户可感知变更

| 操作 | 修前 | 修后 |
|---|---|---|
| 过期页面（帧已被移动过）带 `X-Frame-Id` 拖拽重排 | 帧落到新位置，但 `scene_groups` 按请求里的 from/to 映射 → 分组指向错帧 | 分组按实际位移重映射，仍绑原帧 |
| `from == to` 的重排（帧仍会移到 `to - 1`） | 分组映射返回恒等 → 分组指向错帧 | 同上 |
| 重排带 `shot_table` 的分镜 | 调度表 `frame_index` 完全不更新 → 行指向错帧 | `shot_table[].frame_index` 按实际位移重映射，行内容不变 |
| 旁白超长的帧拆帧，而该帧有在途预览 / 重生 | 首段拿到新 id → 在途那轮按 id 写回找不到帧，静默收口；协议键（`preview_op_id` / `regen_*` 等）被整表写盘抹掉 | 首段继承父帧 id、承接盘上扩展键；在途预览的提交点因指纹变了判 `input` → 落可见 error 终态（指纹断言见测试，未做端到端提交实测） |
| 批量配音途中改了某帧旁白（该帧尚未开跑） | 按旧旁白合成的音被写回（新旁白配旧音），pending 被清 → recompose / re-render 不再 409 | 该帧不写回（保留旧音与旧元数据）、保留 pending → recompose / re-render 继续 409 引导重配；其余帧照常写回 |

## 验收记录

| 命令 | 实际输出关键行 |
|---|---|
| `pre-commit run --files backend/app/gateway/video_gen/service.py backend/tests/test_video_gen_edit_effectiveness.py backend/docs/VIDEO_GEN_NOTES.md`（随后补跑 `backend/tests/test_frame_identity.py`） | `ruff lint … Passed` / `ruff format … Passed` / `gitleaks … Passed`（前端与 docs 钩子 `no files to check`） |
| `cd backend && make test` | 第 1 次 `1 failed, 12318 passed, 109 skipped`（唯一失败项 = 偏差 ④ 的 `test_frame_identity.py` 契约，改完复跑）；第 2 次 `1 failed, 12318 passed, 109 skipped`——失败项换成与本 PR 无关的 `tests/test_aio_sandbox_local_backend.py::test_empty_environment_does_not_warn`（顺序依赖 flake，见下方说明）；第 3 次（**同一份代码**，`-v`）`12319 passed, 109 skipped, 634 warnings in 88.94s`（exit=0）。无其它新增 failed |
| `cd backend && .venv/bin/python -m pytest tests/{test_frame_id_addressing,test_frame_reorder,test_frame_regenerate_target_outcome,test_task_level_preview_guard,test_video_gen_preview_state,test_video_gen_edit_effectiveness,test_video_gen_subtitle_edit,test_video_gen_service}.py -q --no-header -p no:cacheprovider`（计划 §7 定向） | `213 passed`（exit=0） |
| `cd backend && .venv/bin/python -m pytest tests/test_frame_identity.py tests/test_frame_split_identity.py -q --no-header -p no:cacheprovider` | `20 passed`（偏差 ④ 改完后的定向复跑） |
| `cd backend && .venv/bin/python -m pytest tests/test_video_gen_edit_effectiveness.py -q --no-header -p no:cacheprovider` | `33 passed`（exit=0） |
| `cd frontend && pnpm check` | `✖ 120 problems (0 errors, 120 warnings)` + `All matched files use Prettier code style!`（exit=0；本 PR 不碰前端，数字与 PR1 相同） |
| `cd frontend && pnpm test` | `Test Files 337 passed (337)` / `Tests 2860 passed (2860)`（exit=0） |
| `python3 scripts/check_docs_convention.py` | `OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`（exit=0） |
| `make check` | backend `All checks passed!` / `1456 files already formatted`；frontend `0 errors, 120 warnings` + Prettier + knip + `i18n key 存活检测通过：950 个叶子全活。`；`OK 仓库治理约定全过`（exit=0） |

**关于第 2 次全量里的 `test_empty_environment_does_not_warn`**：该用例单独跑 `36 passed`。它的构造器会探测 Apple Container 并在 `deerflow` logger 上打一条 INFO「Apple Container not available, falling back to Docker」，用例断言 `caplog.records` 为空——只要同一 xdist worker 上先跑过的某个用例把 `deerflow` / root 级别调到 ≤ INFO，这条 INFO 就会被捕获而变红。本 PR 的 diff 不碰日志配置与该文件；同一份代码第 3 次全量即全绿。**未在 main 上复现验证**这条 flake，也未定位具体是哪个用例调低了级别（本批不改它，见「未验证边界」）。

## 未验证边界

- **未部署、未调用任何付费 / live API**（`RUN_LIVE` 未开）；全部断言是 pytest 级，没有真实 TTS / 渲染 / 拖拽。
- **拆帧后的在途预览提交点是按指纹推断的**：`test_preview_commit_after_split_is_visible_not_silent` 断言的是「首段 id 不变 + 指纹差异落在输入组」，没有跑真实的预览提交端到端。
- **多进程未实测**：`shot_table` / `scene_groups` 的重映射在 `_update_storyboard` 的写锁内完成，跨进程并发重排未实测（与 PR1 同口径）。
- **批量配音漂移只覆盖旁白**：音色 / 语速在途中被改（PR1 的 N2 已对在途重生的任务 409，尚未开跑的帧仍可改）不在 M4 的比对范围。
- **全量里出现过一次与本 PR 无关的顺序依赖 flake**（`tests/test_aio_sandbox_local_backend.py::test_empty_environment_does_not_warn`，说明见「验收记录」）：未定位是哪个上游用例调低了日志级别，也未在 main 上复现；本批按「范围外只登记」处理——登记在 PR 处置评论与最终汇报，`docs/findings-backlog.md` 的追加行数由计划 §6 固定为 8 条，未塞第 9 条。

## 文档订正（附录 A）

- **A7**：`backend/docs/VIDEO_GEN_NOTES.md:170`「保证边界」句——`grep -cF --` 确认恰好 1 处后替换为：「『加入他人在途轮次』的响应丢失、且那一轮在重试到达前已结束 → 当作新请求开新轮；GET 折算跳过本进程在途登记里的帧（>10min 仍在跑的一轮不再被折成 error）；在途重生期间改帧输入 / 改字幕 / 改配音设置 → 409；批量配音期间旁白被改的帧不写回、保留 pending（2026-12-09 复核批）。」
- A3 / A4 不在本 PR（A3 依赖 PR3 的 `networkMode`、A4 要等 PR1–PR3 全合入）。
