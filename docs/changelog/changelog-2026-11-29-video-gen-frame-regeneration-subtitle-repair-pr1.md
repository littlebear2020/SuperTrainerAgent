# Video-gen 单镜重生真实结果与重合成闭环（PR1/3）

> **状态**：已执行（2026-11-29；分支 `video-gen-frame-regen-pr1`，PR 见下方链接；未部署，未调用付费 API）。计划：`docs/plans/2026-11-29-video-gen-frame-regeneration-subtitle-repair-plan.md` §5（Task 1–3）；执行基线 commit `f533a80a`（计划入库）。
> **TL;DR**：单镜重生（ai_image/ai_video）的目标镜失败此前被整批覆盖率闸掩盖——其他镜的旧 URL 抬高覆盖率，render 不抛，路由写 `regen_state=done` + dirty，重新合成沿用旧镜。本批：视觉源增加严格模式（`require_all_targets`，目标镜失败/占位即抛 `TargetRegenError`）+ service 后置验收（新画面必须已提交到 storyboard）；regen 状态按阶段分轨（`regen_failed_stage`=visual/tts/srt、`visual_committed`），入口规则保证未解决错误只被覆盖该阶段的操作清除；本地化文件走本次操作专属路径（`img_NNNN_{op}`）不再先覆盖旧镜；新增「放弃重生、沿用旧画面」端点；202 返回 `started_at` 供前端判代。影响面 = `backend/app/gateway/video_gen/`（视觉源、service、visual_availability）与 `routers/video_gen.py` 单镜重生段、backend/worker 测试；不改数据库、Provider 配置、Remotion 模板、worker 生产实现、前端（前端在 PR3）。

## 根因与修法

- **假成功根因**（计划 §2.1）：`AIImageVisualSource`/`AIVideoVisualSource` 以全分镜覆盖率判整批成败（`MIN_COVERAGE` 0.6/0.5），单帧重生 `only_frames=[i]` 时其他镜旧 URL 把覆盖率抬过阈值；ai_video 失败帧只在内存写静态占位、不调 `on_frame_done`，路由只要 service 不抛就写 done。
- **修法**：视觉源接口新增 `require_all_targets: bool = False` 与 `asset_tag: str | None = None`，仅 `_regenerate_frame` 传 `True`；严格模式逐镜验收「无异常 + 新视觉 URL + 期望类型 + 非占位」，失败抛 `TargetRegenError(frame_index, reason)`（`RuntimeError` 子类，既有 except/日志路径不变），且不再写占位；Mixed/Remotion 编排层按本次 target 转发严格标志，未注册源/非槽位目标同样抛错。普通全量/批量渲染保持原覆盖率与占位降级不变。
- **service 纵深防御**：`_regenerate_frame` 在 render 返回后再验收一次（占位 / 无 URL / 类型不符 / 回调未持久化——磁盘 storyboard 必须 `visual_committed=True` 且指向本次新视觉）；若视觉源已把无效结果经回调写回，恢复重生前的画面引用（旧镜不变）。
- **状态模型**（`_set_regen_state`）：`running` 写 state + `regen_state_at`，**不清** `regen_error`/`regen_failed_stage`；`error` 附阶段（`_regenerate_frame` 在画面/配音/字幕段边界记录，经 `_regenerate_frame_staged` 打到异常的 `regen_stage`，不改异常类型）；`done` 清 error/stage。`visual_committed` 由路由在画面模式入口同次写 `False`，`_make_on_frame_done` 与新视觉路径同一次原子写 `True`。
- **入口规则（R-11）**：帧有未解决错误（`regen_failed_stage` 非空且 `regen_state ∈ {error, running}`）时，不覆盖该阶段的操作在同步校验段 409（「第 N 镜画面重生失败未解决，请先重试画面或放弃重生、沿用旧画面」），不登记 inflight；批量重生配音（`regenerate_all_audio`）跳过该帧并在返回值加 `skipped_frames`（无跳过时不加键，既有调用方按 `==` 比较）。判定谓词 `frame_unresolved_regen_stage` 落在 `visual_availability.py`；`frames_in_regen_error` 扩展为 `running` 且带未解决 stage 的帧也拦（关闭覆盖操作运行窗口内 recompose 被放行的口子）。
- **版本化路径（R-12）**：`_localize_image`/`_localize_video` 新增 `asset_tag`，单镜重生的本地化文件为 `visuals/img_{index:04d}_{op}{ext}` / `visuals/shot_{index:04d}_{op}.mp4`（`op` = 路由写 running 时的 `regen_state_at` 毫秒；续写片 `ext_/extended_` 同样带 op）；`on_frame_done` 写回成功才算提交；成功后在复用镜改写完后删除不再被引用的旧 AI 文件（`img_/shot_/extended_` 前缀；用户上传 `frame_` 与嵌入不删）；该镜下次重生开始时与放弃时清理 `img_NNNN_*` 等不被 storyboard 引用的孤儿。
- **路由**：派发前同步写 `running`（含 `regen_state_at`；画面模式同写 `visual_committed=False`），该时间戳作为 `started_at` 随 202 返回；`already_running` 也返回当前 `started_at`；bg 不重复刷新 `regen_state_at`（直接调用 bg 时补写）。bg 失败文案走 `to_user_message`（不再拼 `类型名: 原文`）并带镜号与阶段；新画面已提交（`visual_committed=True`）后的任何失败都 `add_dirty_frame`，不得静默吞掉新画面。
- **「放弃重生、沿用旧画面」端点（R-1）**：`POST /api/video/tasks/{task_id}/frames/{frame_index}/regenerate/dismiss`。前置：任务归属、`status ∈ {ready, failed}`、帧在范围、不在 `_regen_inflight`、无 active pipeline、`regen_state=="error"` 且 `regen_failed_stage=="visual"` 且 `visual_committed is False`，否则 409/400/404。动作：清 `regen_state/regen_error/regen_failed_stage/regen_state_at/visual_committed`；dirty 与 `pending_regen_frames` 不动；旧镜与旧成片不动；清理该镜 op 孤儿。只响应前端点击，不做自动放弃。

## 执行记录与决策（相对计划的偏差）

- 入口规则与 `frames_in_regen_error` 的判定加上了 `regen_state ∈ {error, running}` 条件（计划原文只说「`regen_failed_stage` 非空」）：`upload-visual` 端点（PR1 allow 之外）修复帧时只清 `regen_state/regen_error`，残留 stage 若单独生效会让上传修复后的帧被 409 / 拦住重合成。
- 严格模式跳过整批覆盖率闸（逐镜验收替代）：否则在其他镜为占位的任务里，目标镜重生成功也会因整批覆盖率不足恒败。
- 既有测试里「视觉源桩 render 什么都不做 = 成功」的写法正是本批禁止的假成功，改为 `tests/_regen_helpers.py` 的会生成的桩；`_regenerate_frame` 函数体保持原名（源码检视类测试不受影响），阶段标记由新增的 `_regenerate_frame_staged` 包装完成。
- Worker 侧只新增测试（`docker/production-worker/tests/test_recompose_real_ffmpeg.py`，真实 ffmpeg 经 `worker._run_task → compose_ai_visual`）。**不**断言「最终原子替换」：实测 mp4→mp4 的 `_ffmpeg_convert_format`（stream copy + faststart）是同 inode 原地重写 `output.mp4`，`_finalize_output` 的原子替换只覆盖非 mp4 路径——已登记 findings backlog，本批按 PR1 ban 不改 worker 生产实现。拼接/调色/淡入淡出阶段的失败仍保留旧成片（测试覆盖）。
- 失败注入点用 `_ffmpeg_concat`（拼接阶段），不用 `_validate_deliverable`：后者在 pipeline 返回后才调用，此时 output 已被替换，在那里注入会得到「旧 output 保留」的假红（计划 §5 Task 3）。

## 评审轮次（CI OCR + 整分支独立评审）

- OCR 第 1 轮（run 46267395015）3 条内联发现，均成立并修复（commit `81597174`，各带 RED→GREEN 测试）：① 路由 check-then-act——写 running 的 await 落在 inflight 检查与登记之间，并发请求会各写一次 running 并派发两个 bg → 先登记占位 `_RegenStarting` 再 await，并发请求等占位拿真实 `started_at`；入口规则改按失效重置后的盘面判。② 放弃端点校验基于开头快照 → updater 锁内复核，状态已变 409 且不清理孤儿（否则会删掉并发 render 刚本地化、尚未写回的文件）。③ `_regen_op_tag` 直接调用时会复用上一轮 done/error 的时间戳当本次标记（同名文件会在成功前覆盖已提交旧镜）→ 仅 `regen_state=="running"` 才复用。
- OCR 第 2 轮（run 46268193941）0 条内联、1 条 low 汇总（`check_strict_targets` 的 URL 判据只验证非空）：按设计婉拒——`_regenerate_frame` 在 render 前已把目标帧内存 `visual_url` 清空，未触达的目标镜 URL 为空必被拦；URL 是否变化不是成功判据（计划 §2.3，Provider 可能返回同 URL）。
- 整分支独立评审（fresh reviewer）：I-1 i2v 预览图保留作首帧 + 新视频本地化失败时，`local_visual_path` 仍指旧预览图而 worker 本地优先 → 成片是静态旧图却报 done（评审探针确认）→ `ai_video._attempt` 本地化失败且本地引用仍是保留预览时清掉它（worker 按 remote url 下载新视频）；service 后置验收增加「视频帧本地引用是图片」拒绝项。I-3 画面已提交（`visual_committed=True`）后进程重启，滞留 running 折算 error 时 stage 仍是 visual → `audio_only` 被"画面重生失败"拦掉、放弃也不可用，用户只剩付费重试画面 → 折算时（`_expire_stale_running_state` 与 `fold_stale_running_states`）已提交的 visual 阶段改为 tts。Minor 顺手修：在途帧不再做过期重置（合法长生视频最坏 13.5min > 10min 阈值，第二次点击不得把在途 running 折成 error）；Mixed/Remotion 严格模式原样上抛 `TargetRegenError`；批量配音 `_writeback` 排除跳过帧。I-4：计划 §1.3/§2.2 关于 `_finalize_output`「已原子覆盖」的前提对 mp4→mp4 不成立，已就地订正。
- 婉拒/延后的 minor：`visual_only`/BGM 段 commit 后的非画面失败仍标 stage=visual（文案含真实原因，低影响）；旧固定文件名（`img_NNNN.png`、`ext_/extended_NNNN.mp4`）失引用后不清理（存量泄漏，非本批引入）；`skipped_frames` 只进日志与返回值（路由丢弃，前端不展示）。

## 验收记录

- `cd backend && uv run pytest tests/test_frame_regenerate_target_outcome.py -q`（旧实现）→ `37 failed`（`assert 'done' == 'error'`：目标镜失败被写成 done；`ImportError: cannot import name 'TargetRegenError'/'dismiss_frame_regen'`）
- `cd backend && uv run pytest tests/test_frame_regenerate_target_outcome.py -q`（修后）→ `37 passed`；两轮评审修复后 `46 passed`
- `cd backend && uv run pytest tests/test_frame_regenerate.py tests/test_regenerate_frame_tts_error.py tests/test_video_gen_regenerate_modes.py tests/test_video_provider_fallback_refs.py tests/test_frame_pending_regen.py tests/test_regen_inherits_preview.py tests/test_regenerate_frame_deadlock.py tests/test_frame_upload.py tests/test_recompose_missing_files.py tests/test_remotion_course_pipeline_split.py tests/test_video_gen_edit_effectiveness.py tests/test_video_gen_preview_state.py tests/test_mixed_failure_propagation.py tests/test_visual_factory_graphic.py tests/test_tts_actual_voice_cas.py tests/test_video_gen_storyboard_writes.py tests/test_video_gen_service.py tests/test_course_project_style_anchor.py tests/test_multi_asset_injection.py tests/test_style_arbitration.py tests/test_style_wording_guard.py tests/test_storyboard_global_anchor.py tests/test_synthesize_audio_lock.py tests/test_tts_speed_section_id.py tests/test_preview_accounting_context.py tests/test_regenerate_frame_no_orphan_payload.py tests/test_video_gen_preview_consistency.py tests/test_video_gen_status_gates.py tests/test_remotion_course_api.py -q` → `380 passed`（含上述 37 条；评审修复后相关套件复跑见下）
- `cd docker/production-worker && ../../backend/.venv/bin/python -m pytest tests/test_recompose_real_ffmpeg.py tests/test_incremental_recompose.py tests/test_ffmpeg_helpers_real_ffmpeg.py tests/test_concat_stream_copy.py tests/test_deliverable_validation.py tests/test_worker_success_writeback.py -q` → `35 passed`（增量：只重建镜 1 segment、拼接时旧 output 哈希 = 初版、成片中点颜色红/黄/蓝；拼接失败：failed + 旧 output 哈希一致且可解码 + dirty `[1]` 保留；字幕烧录失败：ready + `subtitle_status=failed`）
- `cd backend && uv run pytest tests/ -q`（全量，后台 607s，bf1acdc1）→ `10501 passed, 98 skipped, 458 warnings`；评审修复后终态见「合入记录」
- `pre-commit run --files <改动文件>`（本机未装 hooks，手动）→ `ruff lint Passed / ruff format Passed / gitleaks Passed`
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过`
- PR/CI/OCR：见下方「合入记录」
