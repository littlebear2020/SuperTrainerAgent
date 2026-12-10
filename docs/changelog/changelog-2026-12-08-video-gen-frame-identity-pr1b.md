# Video-gen 帧稳定身份 PR1b：单帧接口按 X-Frame-Id 定位，在途登记与写回按帧 id

> **状态**：已执行（2026-12-08；执行计划 `docs/plans/2026-12-08-video-gen-frame-op-identity-plan.md` Task 1b；分支 `video-gen-frame-identity-pr1b` → PR #100 → main，rebase 合入 `f947ec79`（2026-12-08T05:36:56Z）；未部署、未调用付费 API、未跑 live）。
> **TL;DR**：PR1a 给了每帧一个持久 id，这一批把单帧操作全部改成按 id 走——8 个单帧接口带 `X-Frame-Id` 时按 id 定位（找不到 409、文案固定），受理之后在途登记、后台、提交、错误写回、过期重置一律按帧 id。修前的三条缺陷（过期页面改到别的帧、在途预览遇到删帧把错误写到邻帧、批量预览排队中重复生成邻帧）各有一条行为用例钉住。
> **关键决策**：重生后台的内部逻辑（音频拼接、`pending_regen_frames`、`dirty_frames`、文件名）仍按 index，代价是给增删 / 重排加一道「同任务有重生在途 → 409」；本轮 `op_id` 由服务端生成并写在帧上，终态写入三重守卫里「op_id 缺失按继续」；提交点指纹复核保留。
> **影响面**：`backend/app/gateway/video_gen/service.py`、`backend/app/gateway/routers/video_gen.py`；新增 `test_frame_id_addressing.py`（14 条）、`test_preview_frame_identity.py`（11 条）、`test_regen_frame_identity.py`（5 条）；28 个既有测试文件随签名迁移（只改键与签名、夹具落盘即带 id，不删用例）。前端、worker、config 一行未动；用户可感知的变更是计划的 ④（过期页面上的操作返回「该镜已被删除或位置已变化，请刷新后重试」，不再改到别的帧）。

## 做法

**`service.py`**

- `class FrameGoneError(LookupError)`：按帧 id 定位时该帧已不在盘上（在途期间被删 / 过期页面上的操作）。
- `_terminal_write_allowed(frame, channel, op_id)`：终态写入守卫②——帧上记着**别的**轮的 `<ch>_op_id`，且那一轮仍在途（状态 running、未过 10 分钟折算线）→ 不写；**缺失 → 继续**（整文件写盘会抹掉这些键，见 D17）；帧上残留**已结束**的旧轮 op_id → 继续（评审第 1 轮修正，见「评审处置」high 3）。
- `_disk_index(frame, fallback)` / `_required_index(frame, frame_id)`：帧在盘上的当前 index。**0 是合法 index**——`int(frame.get("index") or frame_index)` 会把第 0 位当成假值回落到过期页面的路径 index（评审第 1 轮 high 1 / 2）；按 id 定位到的帧没有整数 index 时抛 `FrameGoneError`，不替它猜 0。
- `_generate_frame_preview(task_id, frame_id, user_id, *, op_id)`：并发闸前按 id 读当前 index；闸内重读按 id 找帧，找不到 → `FrameGoneError`、不调 Provider；提交 updater 按顺序走三重守卫（帧按 id 找不到 → 不写；op_id 复核；提交点指纹复核）；帧已删 / 被更新的一轮取代 → 删刚本地化的文件再抛。
- `_write_preview_error` / `_set_preview_state` / `_expire_stale_running_state` / `_set_regen_state` / `_regen_op_tag`：第二参数从 index 改为帧 id，写回前按 id 找帧并复核 op_id（`running` 那一次不复核——它就是开轮）。
- `_delete_frame(..., frame_id=None)`、`validate_frame_previewable` / `assert_frame_previewable_not_upload` 的 `frame_id=`、`regenerate_all_audio(task_id, user_id, op_ids)`（键为 frame id；帧 id 不在快照里时兜底生成 op id 并记日志）。
- 预览提交后的 `add_dirty_frame` 用 updater 内取到的**提交时** index（进并发闸时的快照在生成 / 本地化期间可能已指向别的帧）。

**`routers/video_gen.py`**

- `resolve_frame(data, frame_index, frame_id)`：带头按 id（找不到 409，detail 固定 `该镜已被删除或位置已变化，请刷新后重试`），不带头按路径 index（旧客户端，越界 400）。接入 PUT 帧、DELETE 帧、重排、regenerate_prompt、preview、regenerate、dismiss、upload-visual 共 8 处；请求头参数统一写成 `x_frame_id: Annotated[str | None, Header(alias="X-Frame-Id")] = None`。
- `@dataclass(eq=False) class InflightOp`；`_preview_inflight` / `_regen_inflight` 的键改为 `(task_id, frame_id)`，`_regen_visual_inflight` 同步；后台任务 finally 按身份比对摘登记（`entry.task is asyncio.current_task()`）。
- `_preview_frame_bg(svc, task_id, frame_id, user_id, op_id=None)`、`_preview_all_bg(svc, task_id, frame_ids, user_id)`、`_regenerate_frame_bg(svc, task_id, frame_id, frame_index, user_id, mode, op_id=None)`、`_regenerate_all_audio_bg(..., frame_ids, op_ids)`；`_preview_started_at` / `_regen_started_at` / `_task_preview_inflight` 按帧 id 读盘（409 文案里的镜号取盘面当前 index，读不到用受理时的 `entry.frame_index`）。
- `_structural_edit_blocked(task_id)`：add / delete / reorder 入口，同任务有重生在途（含批量配音）→ 409 `有帧正在重新生成，请等待完成后再增删或重排分镜`。
- `_ids_blocked_409(sb, busy_detail)`：五个写入口（preview / preview-all / regenerate / dismiss / regenerate-all-audio）在 `_frame_ids_ready` 之后仍缺帧 id，只可能是补齐被任务级管线拦下（锁内复核放弃写盘，PR #99 评审第 2 轮引入的 guard）——按该入口「任务正在合成中」的原文案 409。见「与计划的偏差」④。
- `_write_entry_snapshot(svc, sb_path, busy_detail)`：PUT 帧 / 重生画面描述 / 上传三个同步写入口的受理快照。帧 id 已齐 → 原样返回（不进 service、不取写锁）；旧分镜 → 经 `_frame_ids_ready` 补齐，写回才按 id 定位。读不出 → `None`（调用方 404）。

## 与计划的偏差

① **Step 9 与 Step 11 并作一笔提交**。1d（预览）与 1e（重生）共用在途表的键类型与 `InflightOp`，拆成两笔要靠 hunk 级暂存，得不偿失。

② **批量排队用例直接驱动 `_preview_all_bg`**：`test_bulk_preview_queued_frames_follow_ids_after_delete` 用 `_preview_all_bg(svc, T, [fids[2], fids[0], fids[3], fids[4]], U)` 指定派发顺序（经路由入口时顺序由盘面决定，造不出「帧 2 先进 Provider、帧 0 还在排队」的时序）。

③ **后台函数的 `op_id` 给了缺省**（`op_id or uuid.uuid4().hex`）。计划的接口签名是必填；既有用例大量直接调 bg / service 方法而不经路由，缺省让它们只需改帧 id 一个参数。

④ **写入口多了「补 id 被任务级管线拦下 → 409」这一分支**（计划没写）。五个写入口在读出帧 id 快照时都带 guard：任务级管线启动中 / 在途就不写盘。此时分镜仍缺 id，若继续往下走是 `frame["id"]` KeyError → 500。这个回归是迁移既有用例 `test_regenerate_route_409_when_pipeline_active` 时被抓到的（基准 409，PR1b 初版 500），修实现、不改测试；另补一条预览入口的守卫。**可感知的变化**：regenerate 入口在「任务级管线启动中（只有 `_task_level_starting` 标记、`_active_tasks` 尚未登记）」这个窄窗口里，基准会放行，现在 409——与 D2 的条件（`_task_level_pipeline_active` 为假才补 id）一致。

⑤ **`_structural_edit_blocked` 与固定文案**：计划只写了「同任务登记了一个重生 → add / delete / reorder 都 409」，没给文案；这里定成常量 `_STRUCTURAL_EDIT_BLOCKED_DETAIL`。

⑥ **重排用例改名并合并**：`test_reorder_follows_frame_id_and_mismatch_409`（计划写的是 `test_reorder_frame_id_mismatch_409`），一条用例同时覆盖「被移动的是 id 对应的那帧」与「未知 id → 409 不写盘」。

⑦ **多 3 条守卫用例**：`test_preview_legacy_storyboard_while_pipeline_active_is_409_not_500`（偏差 ④）、`test_regen_terminal_write_skipped_when_op_id_differs[done|error]`（§3.4 守卫②的重生通道——计划只给预览通道列了 `test_preview_terminal_write_skipped_when_op_id_differs`）。

⑧ **`X-Frame-Id` 参数的声明形态**是 `Annotated[str | None, Header(alias="X-Frame-Id")] = None`：既有用例直接调用路由函数，`Header(default=None)` 的默认值是哨兵对象（真值），会被当成「带了头」。

⑨ **变异多做了 7 点，其中一点换了位置**：见「变异记录」——「批量 `_one` 改回按 index 重读」在最终结构里落在 `_generate_frame_preview` 的闸内重读（M2b），`_one` 自己那次快照查找按 index 已无影响（M2）。

⑩ **既有用例迁移落在 23 个文件**，计划的 grep 清单基准时是 27 个：清单里有 4 个文件只在文档字符串里提到这些名字、或桩签名本就是 `*a, **kw`，不需要改；另有 2 个不在清单里的文件（`test_frame_pending_regen.py`、`test_regenerate_frame_tts_error.py`）直接调 `_regenerate_frame_bg`，是全量测试抓出来的。一条用例随签名改名：`test_preview_started_at_locates_frame_by_index_not_position` → `…_by_id_not_position`（同一道保证，定位键从 index 换成 id）。

⑪ PR1a changelog 的第 3 轮 CI 结果与合入信息在本 PR 回填（PR #99 已于合入后关闭，分支侧无法再推）。

⑫ **终态写入守卫②比计划 D5 的字面多一个条件**。计划写「帧上 op_id 存在且不等于本轮 → 不写」；按字面实现时，批量预览重试「上一轮失败」的帧会被永远卡死——单帧预览失败 / 本地化失败会把那一轮的 op_id 留在帧上，而批量不写 running、本轮 op_id 与帧上不同是常态，提交与错误写回双双被挡（PR #100 评审第 1 轮 high 3）。改为「不等于本轮**且那一轮仍在途**才不写」。PR2 的轮次协议沿用这个口径。

## RED 清单

实现前回放取证：`git show 690f28b0:backend/app/gateway/{routers/video_gen.py,video_gen/service.py}` 覆盖两份实现（= PR1a 合入后、PR1b 之前），跑三个新文件，跑完按 sha256 还原。

`cd backend && PYTHONPATH=. uv run pytest tests/test_frame_id_addressing.py tests/test_preview_frame_identity.py tests/test_regen_frame_identity.py -q -p no:cacheprovider -W ignore --tb=line -rfE` → `19 failed, 3 passed`（`FFFFF..FFFFFFFF.FFFFFF`）

| 用例 | 基准上的失败表现 |
|---|---|
| `test_put_frame_with_frame_id_edits_that_frame_even_if_index_moved` | 改到了现在占 index 2 的那帧：`['旁白1', '旁白2', '改的是原第 3 镜'] == ['旁白1', '改的是原第 3 镜', '旁白3']` |
| `test_put_frame_unknown_frame_id_409_and_no_write` | `assert 200 == 409`（未知 id 照样按 index 写盘） |
| `test_delete_with_stale_frame_id_is_409_and_deletes_nothing` | `assert 200 == 409`（同一个 id 删两次，第二次删掉了别的帧） |
| `test_reorder_follows_frame_id_and_mismatch_409` | 重排后帧 id 顺序不对（移动的是 index 指向的那帧） |
| `test_upload_commits_to_frame_by_id_when_earlier_frame_deleted_mid_upload` | `上传落在目标 id 的帧上`：目标帧 `local_visual_path` 仍是 None，上传落到了邻帧 |
| `test_dismiss_with_frame_id_clears_that_frame` | `assert 409 == 200`，detail `该镜没有未解决的重生失败，无需放弃`（按 index 找到了没有失败的那帧） |
| `test_structural_edits_409_while_regen_inflight` | `ImportError: cannot import name 'InflightOp'` |
| `test_inflight_preview_survives_earlier_frame_delete`、`test_deleted_target_writes_nothing_and_drops_artifact`、`test_preview_terminal_write_skipped_when_op_id_differs`、`test_preview_terminal_write_proceeds_when_op_key_missing`、`test_upload_during_preview_is_not_overwritten`、`test_preview_without_frame_id_still_works_and_gets_frame_id` | `TypeError: preview_frame_visual() got an unexpected keyword argument 'x_frame_id'` |
| `test_bulk_preview_queued_frames_follow_ids_after_delete` | `TimeoutError`：批量后台按序号重读快照，帧 id 当序号一张都找不到，Provider 一次没进 |
| `test_regenerate_resolves_frame_id_and_writes_state_by_id`、`test_regen_terminal_write_skipped_when_op_id_differs[done]` / `[error]`、`test_preview_regen_visual_mutual_exclusion_keyed_by_frame_id` | `TypeError: regenerate_frame() got an unexpected keyword argument 'x_frame_id'` |
| `test_regenerate_all_audio_registers_frame_ids` | `登记键按帧 id`：`{('rg_id', 0), ('rg_id', 1), ('rg_id', 2)}` 对不上帧 id 键 |

通过基准的 3 条是前后都必须绿的回归守卫：`test_requests_without_frame_id_keep_index_semantics`、`test_dismiss_without_frame_id_keeps_index_semantics`（旧客户端不带头）、`test_preview_legacy_storyboard_while_pipeline_active_is_409_not_500`（管线在途时 409——它正是为偏差 ④ 那条回归立的）。行为点的「改坏即红」另由变异记录逐条给出。

## GREEN

| 范围 | 命令 | 结果 |
|---|---|---|
| 三个新文件 | `… pytest tests/test_frame_id_addressing.py tests/test_preview_frame_identity.py tests/test_regen_frame_identity.py` | `22 passed`（评审第 1 轮补 8 条守卫后 `30 passed`） |
| 后端全量 | `cd backend && make test` | `11218 passed, 108 skipped, 564 warnings in 74.90s (0:01:14)`（main `690f28b0` 为 11196 + 本批 22）；评审第 1 轮修复后 `11227 passed, 108 skipped, 564 warnings in 85.69s (0:01:25)`，exit 0（+ 本批 31：三个新文件 30 条、既有文件 1 条） |

## 既有用例迁移（只改键与签名，不删用例）

| 迁移类型 | 文件 |
|---|---|
| 在途登记键 → `(task_id, frame_id)`、登记值 → `InflightOp`；共用助手 `_k` / `_drain`（`test_frame_visual_operation_conflicts.py`）与 `_regen_helpers.frame_id` / `inflight_op` / `drain` | `test_frame_visual_operation_conflicts.py`、`test_preview_all_retry_settle.py`、`test_preview_round_settle.py`、`test_task_level_preview_guard.py`、`test_frame_regenerate.py`、`test_frame_regenerate_target_outcome.py`、`test_frame_regenerate_visual_isolation.py`、`test_video_gen_edit_effectiveness.py` |
| 直接调 service / bg 的新签名（帧 id + `op_id`） | `test_frame_preview_writeback_isolation.py`、`test_graphic_preview.py`、`test_preview_follows_image_provider.py`、`test_preview_accounting_context.py`、`test_preview_commit_cleanup.py`、`test_video_gen_preview_concurrency.py`、`test_video_gen_preview_state.py`、`test_frame_pending_regen.py`、`test_regenerate_frame_tts_error.py` |
| 桩 service 补 `_frame_ids_ready`（用真实现：夹具已带 id → 只读盘），夹具落盘即带 id | `test_preview_async_endpoint.py`、`test_preview_failed_recovery.py`、`test_preview_all_endpoint.py`、`test_video_gen_status_gates.py`、`test_remotion_course_api.py` |

| 评审第 1 轮：夹具落盘即带 id（三个同步写入口的受理快照改走 `_frame_ids_ready`） | `test_frame_upload.py`、`test_upload_visual_versioning.py`、`test_phase1_ir_wiring.py`、`test_video_gen_storyboard_writes.py`、`test_video_gen_subtitle_edit.py`；`test_remotion_course_api.py` 的 `_put_app` 夹具与两处手搓帧 dict（捕获的 updater 改按 id 定位，手搓的那帧要带上盘上的 id） |

另有 `test_preview_preserves_upload.py` 的源码锁随签名更新（`validate_frame_previewable(task_dir, frame_index, frame_id=`），同步点的位置不变。

**夹具落盘即带 id 的理由**：真实盘面上帧 id 在首次写入 / GET 时即已迁移；PR1b 的入口在读出帧 id 快照时若发现缺 id，要进写锁补齐——`test_concurrent_preview_all_starts_single_loop`（人为占住写锁，断言「去重检查 → 登记」零 await）在无 id 的夹具上会卡在等锁，这正是全量 `make test` 挂起超过 5 分钟的来源（逐文件带超时定位：`HUNG: ['tests/test_preview_all_retry_settle.py']`）。夹具带上 id 后断言原样成立。

**迁移中抓到并修实现的回归**：`test_regenerate_route_409_when_pipeline_active`（见偏差 ④）。其余失败都是预期内的签名 / 键变化。

## 变异记录（临时改坏 → 跑红 → 按字节还原；未进提交）

驱动脚本每步断言锚点唯一、改、跑、还原，并与变异前的字节逐字节比对。计划 Step 13 列的 6 点全部 KILLED：

| # | 变异 | 结果 |
|---|---|---|
| M1 | 预览提交 updater 改回按 index 找帧 | KILLED，`test_inflight_preview_survives_earlier_frame_delete` |
| M2b | 批量排队：拿到并发名额后的重读改回按 index（基准 `service.py:4787` 的行为） | KILLED，`test_bulk_preview_queued_frames_follow_ids_after_delete` |
| M3 | `resolve_frame` 忽略 `X-Frame-Id` | KILLED，`test_put_frame_with_frame_id_edits_that_frame_even_if_index_moved` |
| M4 | 去掉「重生在途 → 结构编辑 409」 | KILLED，`test_structural_edits_409_while_regen_inflight` |
| M5 | 终态守卫改成「op key 缺失即跳过」 | KILLED，`test_preview_terminal_write_proceeds_when_op_key_missing` |
| M6 | 去掉提交点指纹复核 | KILLED，5 条红：`test_upload_during_preview_is_not_overwritten` 与既有 `test_frame_preview_writeback_isolation.py` 4 条 |

自选 8 点：

| # | 变异 | 结果 |
|---|---|---|
| M2 | 批量 `_one` 的快照查找改回按 index | **SURVIVED（等价变异）**：最终结构里有害的重读在 `_generate_frame_preview` 的闸内（M2b），`_one` 这次查找发生在派发时刻，所有 `_one` 都在删帧之前就过了检查 |
| M7 | 写入口去掉 `_ids_blocked_409` 前置 | KILLED，2 条红：`test_preview_legacy_storyboard_while_pipeline_active_is_409_not_500`、既有 `test_regenerate_route_409_when_pipeline_active` |
| M8 | 预览错误写回：帧已删时写到第一帧 | KILLED，`test_deleted_target_writes_nothing_and_drops_artifact` |
| M9 | 预览在途登记键改回 `(task_id, index)` | KILLED，4 条红 |
| M10 | 重生入口忽略 `X-Frame-Id` | KILLED，`test_regenerate_resolves_frame_id_and_writes_state_by_id` |
| M11 | 重生终态写入不复核帧上 op_id | KILLED，2 条红：`test_regen_terminal_write_skipped_when_op_id_differs[done]` / `[error]` |
| M13 | 批量配音在途登记键改回 `(task_id, index)` | KILLED，`test_regenerate_all_audio_registers_frame_ids` |
| M15 | 重生在途登记键改回 `(task_id, index)` | KILLED，`test_regenerate_resolves_frame_id_and_writes_state_by_id` |

评审第 1 轮新增 5 点：

| # | 变异 | 结果 |
|---|---|---|
| M16 | 盘上 index 取值改回 `idx or fallback`（0 被当假值） | KILLED，4 条红（上传 dirty / 重生后台 / dismiss / 重生画面描述上下文，均为「帧已在盘上第 0 位」） |
| M17 | 终态守卫②改回「帧上 op_id 不符即不写」 | KILLED，2 条红：`test_bulk_retry_recovers_frame_with_stale_op_from_failed_single_preview`、`test_bulk_retry_recovers_frame_with_stale_running` |
| M18 | 脏帧标记改回用进并发闸时的 index 快照 | KILLED，`test_preview_dirty_marks_commit_time_index` |
| M19 | 同步写入口的受理快照不再补齐帧 id | KILLED，`test_put_frame_on_legacy_storyboard_writes_by_id_after_migration` |
| M20 | 批量配音 `op_ids` 改回裸取下标 | KILLED，既有文件新增 `test_t6f_batch_audio_tolerates_frame_id_missing_from_op_snapshot` |

评审修复后全部 20 点重跑一遍：19 个 KILLED、`M2` 等价（`M5` / `M10` 的锚点随修复后的代码更新，变异含义不变）。

## 验收记录

- Step 12 静态核对 `grep -nE '_inflight[^#]*\(task_id, (frame_index|idx)\)|key = \(task_id, (frame_index|idx)\)' backend/app/gateway/routers/video_gen.py` → 无输出（exit 1；基准时 8 处）
- 逐文件定位（迁移前，每文件 75 s 墙钟超时、4 并行）`python3 /tmp/run_files_par.py "$PWD" 75 6 <11 个预览相关文件>` → 10 个文件失败、`HUNG: ['tests/test_preview_all_retry_settle.py']`（进度 `.FF` 后停住）
- 迁移中的回归取证：`pytest tests/test_frame_regenerate.py::test_regenerate_route_409_when_pipeline_active` → `KeyError: 'id'`（修前）；修后通过，M7 再跑红
- RED 回放（见「RED 清单」）→ `19 failed, 3 passed, 1 warning in 6.01s`；还原后两份实现 `sha256` 与变异前一致
- GREEN：三个新文件 → `22 passed, 1 warning in 0.98s`
- 变异 `python3 /tmp/mutate.py /tmp/mut-pr1b.json` → `M1 … M15`：13 个 KILLED、`M2` SURVIVED（等价），加跑 `M2b` → KILLED；还原后 `service.py` 与备份逐字节一致、`routers/video_gen.py` sha256 `13c36939…`（4985 行）
- 后端全量第一遍 `cd backend && make test` → `3 failed, 11213 passed, 108 skipped`（两个不在计划 grep 清单里的文件直接调 `_regenerate_frame_bg`）；迁移后第二遍 → `11218 passed, 108 skipped, 564 warnings in 74.90s (0:01:14)`，exit 0
- `uv run ruff check app/gateway/routers/video_gen.py app/gateway/video_gen/service.py <改动的测试文件>` → `All checks passed!`；pre-commit（`ruff lint` / `ruff format` / `gitleaks`）→ Passed
- 评审第 1 轮 RED（修复前，7 条守卫用例）`pytest tests/test_frame_id_addressing.py tests/test_preview_frame_identity.py` → `7 failed, 17 passed`：上传 dirty `[('vg_addr', 1)]`、重生在途登记 `frame_index == 1`、dismiss 响应 `{'frame_index': 1}`、重生画面描述上下文读到 `prev: '旁白1'`、批量重试 `KeyError: 'preview_state'`（什么都不写）、dirty `add_dirty_frame('pv_id', 1)`
- 评审第 1 轮修复后同两个文件 + 另两个身份文件 → `45 passed`；加上旧分镜 PUT 与 `op_ids` 兜底两条守卫后的定向运行 → `41 passed`（`test_frame_id_addressing.py` + `test_video_gen_edit_effectiveness.py`）
- 评审第 1 轮修复后的第一遍全量 `cd backend && make test` → `23 failed, 11202 passed, 108 skipped`：23 条全在 6 个文件，都是夹具不带帧 id、桩 service 没有 `_frame_ids_ready`（三个同步写入口改走补 id 快照的连带）→ 入口改成「缺 id 才补齐」、夹具落盘补 id 后逐文件重跑 `OK FILES: 8 / FAILED FILES: 0`
- 评审第 1 轮修复后的后端全量 `cd backend && make test` → `11227 passed, 108 skipped, 564 warnings in 85.69s (0:01:25)`，exit 0
- 根目录 `make check` → exit 0（backend ruff 通过；frontend eslint `✖ 120 problems (0 errors, 120 warnings)`，warning 为存量；prettier `All matched files use Prettier code style!`；knip 通过；i18n `829 个叶子全活`；docs convention OK）；评审第 1 轮修复后重跑 → 同样 exit 0（ruff `1384 files already formatted`）
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`
- 评审第 2 轮（head `e7b8d3fe`）：`gh pr checks 100` → `backend-unit-tests pass 3m51s` / `quick-checks pass 21s` / `review pass 2m58s`；`gh pr view 100 --json mergeStateStatus` → `CLEAN`；评审摘要 `OpenCodeReview found 2 issue(s)`（1 条 medium 婉拒 / 1 条 low 登记，见「评审处置」）
- 合入 `GH_REPO=littlebear2020/SuperTrainerAgent gh pr merge 100 --rebase` → exit 0；`gh pr view 100 --json state,mergedAt,mergeCommit` → `state=MERGED mergedAt=2026-12-08T05:36:56Z mergeCommit=f947ec79`；`git diff --stat e7b8d3fe origin/main` → 空（分支内容与合入后的 main 一致）；远程分支与 worktree 已清

## 旧前端套件（兼容判据）

PR1b 不改前端，CI 不触发前端任务（同 PR1a 的口径）；前端目录与基准 `5522128e` 逐哈希相同（`git rev-parse HEAD:frontend 5522128e:frontend` → 都是 `b06784d21de462c3fcb688249d20f0a1810a247f`），在本分支上本地跑。

- `cd frontend && pnpm test` → `Test Files 332 passed (332)` / `Tests 2736 passed (2736)`，exit 0
- `E2E_PORT=3257 pnpm test:e2e`（独跑，错开默认端口）→ `250 passed, 3 skipped (2.2m)`，exit 0

与 PR1a 合入前的结果逐项相同；前端套件 mock 了全部后端 API，证明的是「前端一行不改照常自洽」，协议层面的兼容由后端用例钉住：不带头照常受理（`test_requests_without_frame_id_keep_index_semantics`、`test_preview_without_frame_id_still_works_and_gets_frame_id`、`test_dismiss_without_frame_id_keeps_index_semantics`），响应仍带 `started_at`、仍写 `*_state_at`。

## 评审处置

规则：第 1 轮的发现处置；第 2 轮起仅 `high` 必修，`medium` 顺手修或登记 backlog，`low` 登记；处置全部留痕（PR 评论或 backlog）。

**第 1 轮**（head `375a701d`，CI 三项 pass：`backend-unit-tests` 5m03s / `quick-checks` 23s / `review` 3m03s）：`OpenCodeReview found 12 issue(s)`——3 条 `high`、3 条 `medium`、6 条 `low`，**全部修复**。三条 high 都是真缺陷，各立守卫用例。

| # | 严重度 | 位置 | 发现 | 处置 |
|---|---|---|---|---|
| 1 | high | `routers/video_gen.py` 重生入口 | `int(frame.get("index") or frame_index)`：帧在盘上第 0 位时 0 被当假值，回落到过期页面的路径 index；随后传给重生后台（pending / dirty / 文件名） | **修**：统一 `_disk_index`（显式 `isinstance` 判断），全文件 9 处同款写法一并替换（含预览入口、批量 `_one`、上传 updater、dismiss）。守卫 `test_regen_background_uses_disk_index_when_frame_is_now_first`，变异 M16 |
| 2 | high | `routers/video_gen.py` dismiss | 同款写法：`_cleanup_regen_orphans(task_dir, _cur)` 会去清**另一帧**的孤儿文件，响应镜号也错 | **修**（同上）。守卫 `test_dismiss_cleans_orphans_of_disk_index_when_frame_is_now_first` |
| 3 | high | `service.py` 提交 updater | 终态守卫②对批量预览的误杀：帧上带旧轮残留的 `preview_op_id` 且无图时，批量重试在提交处被当成「被更新的一轮取代」——付费图被删、错误也不写，这一帧永远出不了图 | **修**：守卫②改成「不等于本轮且那一轮仍在途（running、未过 10 分钟折算线）才不写」。守卫 2 条：单帧预览失败后批量重试出图；崩溃滞留的 running 批量重试出图。变异 M17。与计划 D5 字面的偏差见「与计划的偏差」⑫ |
| 4 | medium | `routers/video_gen.py` 上传入口（及重生画面描述、重排） | 受理快照直接读盘、未经 `_frame_ids_ready`：旧分镜（无 id）时 `_fid` 为 None，在途检查永不命中、updater 退回按位置定位 | **修**：上传 / PUT 帧 / 重生画面描述三个入口改走 `_write_entry_snapshot`（缺 id 才补齐，已齐不进 service）。重排入口不改——它按 id 找被移动帧的那一步本来就在 updater 内、补齐之后。守卫 `test_put_frame_on_legacy_storyboard_writes_by_id_after_migration`，变异 M19 |
| 5 | medium | `routers/video_gen.py` 上传 updater | `applied_index[0] = int(_f.get("index") or frame_index)`：index 0 回落，dirty 打到错误的镜号 | **修**（`_disk_index`）。守卫 `test_upload_dirty_uses_disk_index_when_frame_is_now_first` |
| 6 | medium | `service.py` `_generate_frame_preview` 末尾 | `add_dirty_frame` 用进并发闸时的 index 快照；生成期间帧表变过就标到邻帧 | **修**：updater 成功分支记下提交时的 index，用它标 dirty。守卫 `test_preview_dirty_marks_commit_time_index`，变异 M18 |
| 7 | low | 预览入口 L2809 | `index or frame_index` 同款（只影响校验文案与日志） | **修**（`_disk_index`） |
| 8 | low | PUT 帧 L2032 | 旧分镜时 `_frame_id` 为 None，D3 的保护静默失效 | **修**（同 #4） |
| 9 | low | `service.py` 批量配音 | `op_ids[_fid]` 裸取：帧表被入口快照之外的写入整表替换时 KeyError，整批连同已成功帧的收尾一起失败 | **修**：`op_ids.get(_fid)` 缺键兜底生成并记日志。守卫 `test_t6f_batch_audio_tolerates_frame_id_missing_from_op_snapshot`，变异 M20 |
| 10 | low | `service.py` `_frame_index_of` / 闸内重读 | `int(frame.get("index") or 0)`：index 缺失时静默回退 0，dirty 标到第 0 帧 | **修**：`_required_index` 缺整数 index 即抛 `FrameGoneError` |
| 11 | low | 重生 / dismiss / 批量配音入口 | 改用 `_frame_ids_ready` 后读盘失败的异常口径与修前「不可读 → 404」不一致 | **修**：`except (OSError, ValueError)`（`JSONDecodeError` 是 `ValueError` 子类） |
| 12 | low | PUT 帧 `_target_in` 的无 id 回落 | 按列表下标定位与受理时的 `resolve_frame` 口径不一 | **修**：无 id 时先按 `index` 键定位，对不上再退回列表下标 |

第 1 轮没有需要登记 backlog 的婉拒项。

**第 2 轮**（head `e7b8d3fe`，CI 三项 pass：`backend-unit-tests` 3m51s / `quick-checks` 21s / `review` 2m58s；PR 状态 CLEAN）：`OpenCodeReview found 2 issue(s)`——1 条 `medium`、1 条 `low`，没有 `high`。本轮没有改代码，合入的就是已评审的这个 head。

| # | 严重度 | 位置 | 发现 | 处置 |
|---|---|---|---|---|
| 13 | medium | `service.py` 重生链路（内联在 L5263–5268） | 「混合身份」：状态按 frame id 写，`_regenerate_frame` 内部落盘（`_cas_updater` / `_audio_updater` / `_restore_frame_visual` / 后置验收）仍按 `frame_index`；担心重生期间前面的帧被删时，音频元数据 / 画面回滚写到挪过来的邻帧 | **婉拒，不改代码**。发现的前提走不到：增帧 / 删帧 / 重排三个入口都只允许 draft，单帧重生只在 ready / failed 受理，两组入口的状态域不相交；同任务有重生在途（含批量配音）时结构编辑另有 409（`_structural_edit_blocked`），守卫 `test_structural_edits_409_while_regen_inflight`。这是计划 D4 的明确决策，重生入口的 docstring 已写明；把入参切到 frame id 要改四处定位，属于计划外改动。PR2 在 `backend/docs/VIDEO_GEN_NOTES.md` 把 §1 不变量与这个前提写进「帧身份与单帧操作轮次协议」一节；收尾批次登记 backlog |
| 14 | low | `service.py` `_delete_frame` | 带 id 找不到帧时 updater 置 `_gone` 后返回，但 `_update_storyboard` 仍在锁内重读并整文件回写一次（含帧 id 懒迁移） | **登记**：锁内重读、不丢更新、没有删任何帧，只是一次无意义的写盘。收尾批次登记 backlog |

处置评论：https://github.com/littlebear2020/SuperTrainerAgent/pull/100#issuecomment-7507217205 。

## 未验证边界

- **未部署、未调用付费 API、未跑 live**。Provider 一律是桩并断言 `generate_image` 调用次数。
- **重生后台的内部逻辑仍按 index**（D4）：「帧表在重生期间不变」靠两道状态门（增删 / 重排只在 draft、重生只在 ready / failed）与本批新增的结构编辑 409 保证，没有在重生内部换 id。
- **单 Gateway 进程前提**不变：在途登记仍在进程内。
- **regenerate 入口的窄窗口行为变化**：任务级管线「启动中」时由放行变 409（偏差 ④）。**2026-12-09 复核订正**：这条只对**盘面帧 id 缺失**的旧分镜成立（`_frame_ids_ready` 的 guard 只在 `frame_ids_missing` 时才被咨询）；带 id 的分镜上，帧级三入口（regenerate / dismiss / regenerate-audio）原先只看 `_active_tasks`，任务级管线「启动中」的那段窗口里仍会放行——2026-12-09 复核批已把这三处改成认 `_task_level_pipeline_active`。
- **旧前端兼容的证据形态同 PR1a**：CI 对不改前端的 PR 不触发前端任务；前端目录与基准逐哈希相同（`git rev-parse HEAD:frontend 5522128e:frontend` → 都是 `b06784d21de462c3fcb688249d20f0a1810a247f`），本地套件结果见下方「旧前端套件」。
- **「仍在途」的判据用了既有的 10 分钟折算线**：守卫②区分「被更新的一轮取代」与「帧上残留的旧 op_id」靠的是帧状态 running 且未过折算线（`_frame_state_is_stale`），没有新增时间戳比较。一轮合法地跑超过 10 分钟时，并发的批量结果可以先提交、随后被这一轮覆盖——两份都是同一帧的图，不产生跨帧写入。
- **PR1a 遗留**：PR #99 评审 low 发现 1（`write_storyboard_file` 未做 tmp+rename、不持写锁）仍待 Task 6 登记 backlog。
- **评审第 2 轮留给收尾批次的两条**（PR #100 已关闭、分支侧无法再推，随 PR2 的 changelog 记录）：medium「重生链路内部落盘仍按 index」按 D4 婉拒，前提（帧表在重生期间不变）由 PR2 的 `backend/docs/VIDEO_GEN_NOTES.md` 写明，并在 Task 6 登记 backlog（将来放开任一侧状态门时须先切到 frame id）；low「`_delete_frame` 找不到帧时仍有一次整文件回写」在 Task 6 登记 backlog。
