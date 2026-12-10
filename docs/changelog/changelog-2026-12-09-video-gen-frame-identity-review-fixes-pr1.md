# Video-gen 帧身份复核修复 PR1：受理与读出守卫

> **状态**：已执行（2026-12-10；执行计划 `docs/plans/2026-12-09-video-gen-frame-identity-review-fixes-plan.md` §3 Task 1.1–1.10；分支 `frame-review-fixes-pr1` → PR #115 → main（rebase 合入；合入 commit 在收尾 docs 批回填）；未部署、未调用付费 API、未跑 live）。
> **TL;DR**：补齐 2026-12-08 帧身份批留下的受理守卫缺口——`/render` 补上在途重生预检；帧级三入口认任务级「启动中」窗口；模式不同不再「加入」在途那一轮；在途重生时改帧输入 / 字幕 / 配音设置一律 409；GET 折算跳过本进程在途帧；草稿配音按 task 去重；GET storyboard 带上实时 `audio_regen_running`。另补 5 处测试缺口与 4 处文档订正（A1/A2/A5/A6）。
> **关键决策**：D1–D4 按计划推荐执行——只挡在途**重生**、不挡在途预览（预览由 D16 提交点指纹复核收口）；配音设置只拦 `voice_id` / `tts_speed` / `subtitle_style`（含显式清空音色），BGM 音量照常可改。
> **影响面**：`backend/app/gateway/routers/video_gen.py`、`backend/app/gateway/video_gen/service.py`；新增 `test_draft_audio_inflight.py`、`test_frame_input_edit_guards.py`、`test_frame_rounds_unit.py`，改 10 个既有测试文件；`config_version` 未碰；前端、worker、镜像一行未动。

## 做法

**`routers/video_gen.py`**

- **H1 `/render` 在途重生预检**：`render_from_draft` 在预览守卫之后、任务级管线判定之前加 `if any(k[0] == task_id for k in _regen_inflight)` → 409 `有帧正在重新生成，请等待完成后再开始渲染`。原先 `/recompose` 与 `/re-render` 都有这道预检，只有 `/render` 没有（2026-12-08 计划的 D17 行记成「三个渲染入口都有」，A1/A2 已订正）。
- **帧级三入口认任务级启动中**：`regenerate_frame` / `dismiss_frame_regen` / `regenerate_all_audio` 的 `existing = svc._active_tasks.get(task_id)` + `not existing.done()` 换成 `_task_level_pipeline_active(svc, task_id)`（`_task_level_starting` 有标记 **或** `_active_tasks` 里那条没结束），409 文案一字未改。
- **M2 模式不同不得加入**：`_join_or_replay` 加关键字参数 `requested_mode`，在 `replayed` 判定之后、`entry.aliases.add(op_key)` 之前比对——`entry.mode` 与 `requested_mode` 都存在且不等 → 409 `该镜正在以另一种模式重新生成，请等待完成后再操作`。修前是静默「加入」另一模式的那一轮（画面重生被当成配音重生的一轮，结果按另一模式的语义落盘）。
- **M3 在途重生禁改帧输入**：PUT 帧的 updater 在 `_target_in` 之后第一件事——目标帧 `regen_state == "running"` 且未过 600s 折算线 → 标记 `edit_blocked`、不做任何改动直接返回；`_update_storyboard` 返回后按 409 抛 `_regen_inflight_detail(...)`（与重生入口同一文案）。`regenerate_frame_prompt` 在定位到帧之后、任何 LLM 调用之前查 `(task_id, _frame_id) in _regen_inflight` → 同一 409。**过折算线（≥600s）的帧仍可改**，避免卡死的在途把用户锁死。
- **N1 批量关图文卡**：`bulk_visual_source` 状态门之后加任务级守卫 → 409 `有帧正在重新生成，请等待完成后再关闭图文卡`。
- **M5 字幕**：`update_subtitle` 状态门之后加任务级守卫 → 409 `有帧正在重新生成，请等待完成后再修改字幕`。
- **N2 配音设置**：`update_storyboard_config` 在「无字段」400 之后加守卫——同任务有重生在途 **且** 本次动了 `voice_id` / `tts_speed` / `subtitle_style` 或显式把音色置空 → 409 `有帧正在重新生成，请等待完成后再修改配音设置`；只改 `bgm_volume` 照常 200（前端配置补丁是三态的「未动=键不发」，BGM 单独保存不会误触）。
- **M7 GET 折算跳过在途帧**：GET storyboard 先算出本进程在途帧 id 集合（`_regen_inflight` ∪ `_preview_inflight`），`fold_stale_running_states(storyboard, skip_frame_ids=...)`。长生视频重生最坏约 13.5 分钟 > 10 分钟折算线，修前在途帧会被 GET 提前折成 `error`。跨进程在途（多 worker）仍按 10 分钟兜底。
- **M9 后端半**：GET storyboard 合并 `storyboard["audio_regen_running"] = bool(payload.get("audio_regen_running"))`，给课程分镜页读实时标志用（前端半在 PR3）。
- **N3 草稿配音防重**：`trigger_draft_audio` 在 `asyncio.create_task` 之前加两道——`task_id in svc._draft_audio_inflight` → 200 `{"status": "already_running"}`；任务级管线在途 → 409 `_TASK_LEVEL_BUSY_DETAIL`。

**`video_gen/service.py`**

- `fold_stale_running_states(data, *, skip_frame_ids: set[str] | None = None)`：循环开头 `if skip_frame_ids and isinstance(f, dict) and f.get("id") in skip_frame_ids: continue`（关键字参数，既有调用点零改动）。
- `VideoGenService.__init__` 加 `self._draft_audio_inflight: set[str] = set()`。
- `_generate_draft_audio` 拆成去重薄壳 + `_generate_draft_audio_impl`（避免给 100+ 行体重新缩进）：薄壳登记 / 跳过 / `finally` 摘登记，两个调用点（router、service 内部）不改。

## 与计划的偏差

① **`tests/test_tts_speed_section_id.py::test_all_tts_call_sites_wire_section_id` 跟着 N3 改名**（计划没列这个文件）。它是静态守护，原先 `inspect.getsource(_generate_draft_audio)` 找 `"section_id": pl.get("course_project_id")`；N3 把方法体挪进 `_generate_draft_audio_impl` 后守护脱靶，全量测试首跑即红（`1 failed, 12308 passed`）。改成看 impl，并加一条「薄壳仍然委托给 impl」的断言防止守护再次脱靶。这是计划要求的重构带来的必要适配，不是新行为。

② **`_required_index` 的「非 dict」分支不存在**（Task 1.8 计划自己写了「先读函数再写」）：函数里直接 `frame.get("index")`，且两个调用点都拿 `find_frame_by_id` 的结果（只返回 dict）。改为钉住真实的第三条分支「index 非整数（`str` / `float` / `bool` / `None` / `list`）→ `FrameGoneError`」。

③ **批量配音入口的「缺 id + 管线在途 → 409」走的是任务级预检**：`regenerate_all_audio` 在到达 `_ids_blocked_409` 之前就被同文案的任务级预检挡住。用例钉的是入口级结果（409 + 盘面零变化），不是 `_ids_blocked_409` 本身。

④ **补的 5 处缺口是特征化测试**（首跑即绿）：它们描述的是既有行为、计划只是要「补上」，不套 RED→GREEN。其中 `test_preview_all_bg_reads_storyboard_once` 原断言「只读 1 次」量的其实是被 `except Exception` 吞掉的 `AttributeError`——给 `_Svc` 桩补了真实的 `_update_storyboard` 后，改名 `test_preview_all_bg_storyboard_reads_do_not_scale_with_frame_count` 并参数化 4 / 16 帧（两种帧数都只读 2 次：受理快照 + 清旧错写锁内）。

## RED 清单

实现前先写全部用例并跑（12 个相关测试文件）：

`cd backend && .venv/bin/python -m pytest tests/{test_draft_audio_inflight,test_frame_rounds_unit,test_frame_input_edit_guards,test_frame_id_addressing,test_frame_regenerate_target_outcome,test_preview_all_endpoint,test_task_level_preview_guard,test_video_gen_edit_effectiveness,test_video_gen_preview_state,test_video_gen_subtitle_edit,test_spf_nscenes,test_video_gen_router_authz}.py -q --no-header -p no:cacheprovider` → `24 failed, 178 passed`

失败原因全部是「功能还不存在」：409 没抛（`DID NOT RAISE` / `assert 200 == 409`）、`KeyError: 'audio_regen_running'`、`fold_stale_running_states() got an unexpected keyword argument 'skip_frame_ids'`、草稿配音重复触发真的跑了第二遍。实现后同一命令 → `209 passed`。

## 用户可感知变更

| 操作 | 修前 | 修后 |
|---|---|---|
| 有帧在重生时点「开始渲染」 | 200 受理，与后台重生抢盘面 | 409 `有帧正在重新生成，请等待完成后再开始渲染` |
| 某镜在以 `audio_only` 重生时点「重生画面」（或反过来） | 静默加入另一模式的那一轮 | 409 `该镜正在以另一种模式重新生成，请等待完成后再操作` |
| 某镜在重生时改它的旁白 / 画面描述（PUT 帧） | 200，后台写回可能覆盖 | 409（与该镜重生入口同一文案；`regen_state` 过 10 分钟折算线后放行） |
| 某镜在重生时点「重新生成画面描述」 | 200，白跑一次 LLM 且结果可能被覆盖 | 409（同一文案；按在途登记表判定，不看折算线） |
| 有帧在重生时改字幕 | 200 | 409 `有帧正在重新生成，请等待完成后再修改字幕` |
| 有帧在重生时改音色 / 语速 / 字幕样式 | 200 | 409 `有帧正在重新生成，请等待完成后再修改配音设置`（只改 BGM 音量照常） |
| 有帧在重生时批量关闭图文卡 | 200 | 409 `有帧正在重新生成，请等待完成后再关闭图文卡` |
| 任务级渲染刚启动（还没登记进 `_active_tasks`）时点单帧重生 / 放弃 / 重生配音 | 放行 | 409 `任务正在合成中，请等待完成后再…`（文案不变） |
| 长视频重生超过 10 分钟后刷新页面 | 在途帧被折成 `error` | 本进程在途帧保持 `running` |
| 重复点「生成配音」 | 后台跑第二遍 TTS | 200 `{"status": "already_running"}`，不再重复合成 |
| 刷新分镜 | 无 `audio_regen_running` 字段 | 带实时 `audio_regen_running`（PR3 的课程页据此显示） |

## 验收记录

| 命令 | 实际输出关键行 |
|---|---|
| `cd backend && make test` | `12309 passed, 109 skipped, 634 warnings in 119.02s`（exit=0）。首跑 `1 failed, 12308 passed`，唯一失败项是「偏差 ①」的静态守护脱靶，改完复跑全绿；无其它新增 failed |
| `cd backend && .venv/bin/python -m pytest tests/{test_draft_audio_inflight,test_frame_rounds_unit,test_frame_input_edit_guards,test_frame_id_addressing,test_frame_regenerate_target_outcome,test_preview_all_endpoint,test_task_level_preview_guard,test_video_gen_edit_effectiveness,test_video_gen_preview_state,test_video_gen_subtitle_edit,test_spf_nscenes,test_video_gen_router_authz}.py -q --no-header -p no:cacheprovider` | RED（实现前）`24 failed, 178 passed` → GREEN `209 passed` |
| `cd backend && .venv/bin/python -m pytest tests/test_tts_speed_section_id.py tests/test_draft_audio_inflight.py tests/test_spf_nscenes.py tests/test_video_gen_router_authz.py -q --no-header -p no:cacheprovider` | `18 passed`（静态守护改完后的定向复跑） |
| `cd frontend && pnpm check` | `✖ 120 problems (0 errors, 120 warnings)` + `All matched files use Prettier code style!`（exit=0） |
| `cd frontend && pnpm test` | `Test Files 337 passed (337)` / `Tests 2860 passed (2860)`（exit=0） |
| `make check` | backend `All checks passed!` / `1455 files already formatted`；frontend `0 errors, 120 warnings` + Prettier + knip + `i18n key 存活检测通过：950 个叶子全活。`；`OK 仓库治理约定全过`（exit=0） |
| `python3 scripts/check_docs_convention.py` | `OK 仓库治理约定全过（docs 命名/位置/月度归档/…/禁区规则镜像一致性）`（exit=0） |
| `pre-commit run --files <改动文件>` | `ruff lint … Passed` / `ruff format`（重排 1 个文件后复跑通过）/ `gitleaks … Passed` |

## 未验证边界

- **未部署、未调用任何付费 / live API**（`RUN_LIVE` 未开）；全部断言是 pytest 级，没有真实 TTS / 渲染。
- **多进程未实测**：`skip_frame_ids` 只覆盖本进程在途表；多 worker 部署下别的进程的在途帧仍按 10 分钟折算兜底（计划口径，未改）。
- **前端未改**：课程页仍读冻结的 task payload，`audio_regen_running` 的前端消费在 PR3；本 PR 的 409 文案前端已有通用错误提示路径，但未做端到端 UI 验证。
- **E2E mock 未同步**：PR3 Task 3.4 才把 `mock-video-api.ts` 的帧重生入口改成与后端同口径（模式不同 409、`regen_state === "running"` 409），在此之前 E2E 对这几条会假绿。

## 文档订正（附录 A）

- **A1 / A2**：`docs/plans/2026-12-08-video-gen-frame-op-identity-plan.md` 状态头（:3）与 D17 行（:50）——「三个渲染入口预检都对在途预览 / 重生 409」订正为「在途**预览**三入口都有预检；在途**重生**只有 `/recompose` 与 `/re-render` 有，`/render` 原先缺，本批补上」。
- **A5**：`docs/changelog/changelog-2026-12-08-video-gen-frame-identity-pr1b.md:203`——regenerate 入口的窄窗口 409 只对**盘面帧 id 缺失**的旧分镜成立；带 id 的分镜上帧级三入口原先只看 `_active_tasks`，现已改成认 `_task_level_pipeline_active`。
- **A6**：`backend/docs/VIDEO_GEN_NOTES.md:167` 轮次协议段补「重生通道上模式与在途那一轮不同 → 409『该镜正在以另一种模式重新生成，请等待完成后再操作』」。
- A3 / A4 / A7 不在本 PR（A3 依赖 PR3、A4 等三批全合入、A7 与 PR2 的 M4 共用同一锚点）。
