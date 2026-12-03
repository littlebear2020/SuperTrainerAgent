# Video-gen 分镜画面独立重生（PR1/3）

> **状态**：已执行（2026-12-03；PR 号与合入 commit 见计划 `docs/plans/2026-12-03-video-gen-frame-visual-isolation-plan.md` 状态头回填；未部署，未调用付费 API）。计划 Task 1–2（§3 PR1）；执行基线 commit `7b6ea1fd`（计划入库），调研基准 `ae39eb2b`（本批路径零漂移）。
> **TL;DR**：单镜画面重生的 H7 段按旧 `local_visual_path` 相等，把目标帧的新路径传播给共享同一文件的其他帧（拆帧继承的子帧、遗留 `image_reuse` 冻结帧、共享 i2v 首帧图的帧，甚至共享用户上传文件的帧）并标 dirty——用户连续重生 10、20 后两镜同图。本批删除该传播：单镜视觉操作只提交目标帧，非目标帧继续引用旧文件、保持不 dirty，旧 AI 文件按全帧引用检查后清理。影响面 = `backend/app/gateway/video_gen/service.py` 单镜重生段 + backend 测试；不改路由、Provider、Worker 生产代码、前端、config、数据库。

## 根因与修法

- **根因**（计划 §2.1）：`_regenerate_frame` 在新画面提交后，用 `_reuse_updater` 把所有 `local_visual_path == 旧路径` 的非目标帧改写为新路径并加入 dirty，再删旧文件。该逻辑为已删除的「ai_image 失败复用上一帧画面」（`visual_sources/ai_image.py:146-158`，现已不存在）而设；共享路径的现行来源是拆帧继承（`service.py` T1 逐段复制视觉三字段、不复制文件）与遗留 `image_reuse` 冻结帧——这些帧各自独立，不该被单镜操作连带覆盖。图片服务本地优先（`routers/video_gen.py` visual 路由），路径传播直接变成用户可见同图。
- **修法**：删除 `_reuse_updater`、内存非目标路径同步与 `reuse_indices` 的 dirty 循环；保留守卫 `old_local_visual_path and frame.local_visual_path` 与最后的 `_delete_unreferenced_ai_visual`（全帧引用检查：仍被任意帧引用则保留；用户上传 `frame_` / embedded 本就不删）。旧路径 == 新路径（同路径写回）时 helper 因仍被目标帧引用返回 False，无需特判。`_make_on_frame_done` 签名与目标写回契约不变；不产生跨镜 `reuse_indices`，不对非目标调用 `repo.add_dirty_frame`。
- **共享组其余帧**：继续显示旧图（单帧独立语义的预期结果）；旧文件与缓存 segment 同步保留（worker v1 增量按 `changed_frames` 重建、v2/v3 帧 hash 含路径——非目标路径不变且不 dirty，缓存 segment 与 storyboard 一致），用户可显式重生该帧。
- **过期注释清理**：`service.py:5223`（「H7: 捕获旧 local 路径…渲染成功后要同步它们」）与 `:5304-5306`（引用已删除的失败复用逻辑）改写为现行口径。路由 `routers/video_gen.py` `_regenerate_frame_bg` 异常分支的两处「复用镜更新/写回」注释在 PR1 合入后到 PR2 合入前短暂失真，由 PR2 Task 3B 清理（PR1 禁改路由）。

## 执行记录与决策

- 既有测试钉住了错误契约：`test_frame_regenerate_target_outcome.py::test_visual_only_success_keeps_audio_and_srt_bytes_and_dirties_reuse_frames` 与 `test_frame_regenerate.py::test_regenerate_frame_updates_reuse_frames` 改写为「复用帧保持独立」（契约翻转，不是删覆盖）；`test_bg_failure_after_commit_marks_dirty_and_relaxes_stage` 的故障注入点由 qualname `_reuse_updater` 改为路由 `_clear_pending`（画面提交之后、写 `done` 之前的写回），四条断言不动——仍覆盖「画面已提交、后续写回失败、保留 dirty 并把阶段放宽到 tts」。该用例夹具去掉 `reuse=2`（注入点不再依赖复用机制）。`:218` 用例（无其他引用时旧文件删除）保持不动，作为「无引用才删」的对照。
- 新测试的「用户上传对照」原计划写成改前即绿的守卫，实测为 RED：H7 的跟随只按路径相等、不看前缀，共享用户上传文件的兄弟帧同样被改写成新 AI 路径（文件本身因非 AI 前缀不删）。用例按真实行为改写。
- 既有图片桩所有帧返回同一字节，新夹具 `_UniqueImageProvider` 按调用序号产出互异字节的 data URI；路径不同与内容不同分别断言（文件名只由帧号与 op 决定）。
- Task 5A（Remotion 静帧自动刷新）按用户确认裁掉不做（勾选保持未勾），与本 PR 无关，此处仅记一笔以便 PR3 对账。

## 验收记录

- `cd backend && uv run pytest tests/test_frame_regenerate_visual_isolation.py -q`（旧实现）→ `9 failed`，全部为 `AssertionError: 非目标帧被改写: [(19, …'visuals/img_0009.png' → 'visuals/img_0009_<op>.png'…)]` 一类（含 i2v 首帧共享与用户上传共享）
- 迁移用例（旧实现）`… -k "leaves_reuse_frame or after_commit"` → `2 failed, 1 passed`（`复用帧须保持独立、不被改写为新路径`；`复用帧不得进 dirty`：`{('vg_ru', 1)} == set()`；注入点迁移用例改前改后均绿）
- `cd backend && uv run pytest tests/test_frame_regenerate_visual_isolation.py tests/test_frame_regenerate_target_outcome.py tests/test_frame_regenerate.py tests/test_frame_split_persistence.py -q`（修后）→ `99 passed`（基线 90 + 新增 9）
- 定向回归 `uv run pytest tests/test_recompose_dirty_frames_str.py tests/test_recompose_dirty_frames_timing.py tests/test_recompose_incremental.py tests/test_recompose_missing_files.py tests/test_visual_availability.py tests/test_frame_pending_regen.py tests/test_frames_to_regenerate.py tests/test_regenerate_frame_deadlock.py tests/test_regenerate_frame_no_orphan_payload.py tests/test_regenerate_frame_tts_error.py tests/test_video_gen_regenerate_modes.py tests/test_worker_clears_dirty_frames.py tests/test_regen_inherits_preview.py tests/test_ai_image_mixed_coverage.py tests/test_visual_sources_ai_image_coverage.py tests/test_ai_video_coverage_status.py tests/test_ai_video_coverage_threshold.py -q` → `95 passed`
- `cd docker/production-worker && ../../backend/.venv/bin/python -m pytest tests/test_recompose_real_ffmpeg.py tests/test_worker_localizes_downloads.py -q -rs` → `12 passed`（`-rs` 无 skipped，ffmpeg 在位）
- `cd backend && uv run pytest tests/ -q`（全量，后台 547s，`ae47ee21`）→ `11093 passed, 105 skipped, 555 warnings`
- 变异验证：临时恢复 H7 的非目标传播 → `tests/test_frame_regenerate_visual_isolation.py` `9 failed`；`git checkout -- backend/app/gateway/video_gen/service.py` 还原、`git status --short` 干净后重跑四文件 → `99 passed`
- `pre-commit run --files <改动文件>`（本机未装 hooks，手动）→ `ruff lint Passed / ruff format Passed / gitleaks Passed`
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过`
- 未付费边界：全部走 Provider 桩与临时任务目录，未调用真实 Provider、未部署；计划 §5 部署后真实验收未执行。
