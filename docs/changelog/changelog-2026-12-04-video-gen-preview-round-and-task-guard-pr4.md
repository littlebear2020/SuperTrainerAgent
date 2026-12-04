# Video-gen 预览按轮次结案与任务级入口防护（PR4/6）

> **状态**：已执行（2026-12-04；PR 号与合入 commit 见计划 `docs/plans/2026-12-04-video-gen-preview-round-and-task-guard-plan.md` 状态头回填；未部署，未调用付费 API）。计划 Task 4（§3 PR4）；执行基线 commit `24d6f7d7`（PR3 合入后的 main；PR4 worktree 先建于 `ec56f182`、PR3 合入后 rebase）。
> **TL;DR**：预览提交点此前不区分「已提交 / 未执行 / 抛错」——分镜文件被删时按成功返回并标 dirty、把本地化重建的 `visuals/` 留成孤儿；提交抛错时新文件不清理；预览图存本地失败仍写 `preview_state=done`、只留会过期的临时地址。本批：`_update_storyboard` 返回是否执行；未执行/抛错都删刚本地化的文件（前者抛 `PreviewSupersededError`）；D6 存本地失败不写视觉三字段、保留旧图、落 error、不标 dirty；`_localize_image` data URI 异常路径删半写残片。影响面 = `service.py` 预览提交段 + `ai_image.py` 本地化 + 测试；不改路由、前端、worker、config、模板。

## 根因与修法

- **根因**（计划 §2.1 P6/P7、§2.4 #8）：`_update_storyboard` 在 storyboard 文件不存在时静默返回，调用方据此继续标 dirty 并 `return url`（删任务时预览「成功」返回、本地化把 `visuals/` 重建出来留孤儿目录；提交抛错时新文件不清理到该帧下次重生或放弃）。`_localize_image` 返回 `None` 时仍写 `visual_url` + `preview_state="done"`，只留临时地址——过期后缩略图裂开、重合成可能下载失败；data URI 半写异常时不清残片。
- **`_update_storyboard` 返回值**：`True` = updater 已执行；文件不存在 → `False`（静默返回语义不变；其余调用方忽略返回值即零变化）。
- **提交点三种结局**：已提交不变（写视觉三字段、`done`、清旧错、按引用清理旧文件、按任务状态标 dirty）；未执行（返回 `False`）→ 删除刚本地化的文件、抛 `PreviewSupersededError("分镜数据已不存在，本次预览未应用")`，不标 dirty、不返回 URL；抛错（读盘/写盘失败）→ 删除刚本地化的文件再原样上抛。error 是否落盘取决于分镜是否仍存在且可写，只保证「不成功、不脏、尽力清理」。
- **D6 存本地失败**：不写 `visual_url` / `local_visual_path` / `visual_type`（保留旧图），落 `preview_state="error"` + `preview_error="预览图已生成但保存到本地失败，请重试"`、刷新 `preview_state_at`；不标 dirty、返回 `None`（不返回 URL）。丢弃一次已付费生成的临时图——用户已拍板。
- **data URI 半写**：`rel` 先算出，异常路径 `unlink(missing_ok=True)` 删除本次目标文件后再返回 `None`；http(s) 分支沿用既有重试语义不动。

## 保证边界

- **异常终态不承诺必达**：未执行/抛错时 error 回写同样走 `_update_storyboard`；分镜已不存在时为空操作。保证的是「不返回成功、不标 dirty、尽力删除本次新文件」。
- **任务被删后** `_localize_image` 重建的空 `visuals/` 目录无害，不额外清理（本批只删本次文件）。
- 本批不部署、不调付费 API。

## 执行记录与决策

- **决策：未执行的让位文案**——统一用 `分镜数据已不存在，本次预览未应用`（与既有「画面描述或生成设置已修改」「画面已被其他操作更新」并列，用户可读）。
- **决策：存本地失败走 updater 内落 error、方法返回 None（不抛）**——调用方 `_preview_frame_bg` / `_preview_all_bg._one` 不需要额外处理；若抛普通异常会被 `_write_preview_error` 加上 `类名:` 前缀覆盖文案。
- **既有用例迁移**（计划已列 + 实测追加）：`test_video_gen_preview_state.py` 的 `_no_localize` 桩与 `test_preview_async_endpoint.py::test_generate_frame_preview_success_clears_preview_error`（原依赖下载失败仍 done+URL）均改为真实落盘的桩——D6 之后「本地化失败仍 done」不再成立。
- **allow 外相邻测试文件**：`test_preview_async_endpoint.py` 不在 §3 PR4 的 allow 清单内，但属同一缺陷的既有用例迁移（同模块、同原因），按「allow 外同模块相邻文件可改、记入 changelog」处理。

## 验收记录

- `cd backend && uv run pytest tests/test_preview_commit_cleanup.py -q`（旧实现）→ `4 failed`：未执行路径仍返回 URL/不删文件、提交抛错后文件残留、存本地失败仍写 `done`、data URI 半写残片残留
- 同命令（修后）→ `4 passed`；连同迁移后的 `test_video_gen_preview_state.py` → `12 passed`
- 定向 `test_preview_commit_cleanup.py test_frame_preview_writeback_isolation.py test_preview_async_endpoint.py test_preview_all_endpoint.py test_preview_failed_recovery.py test_preview_accounting_context.py test_video_gen_preview_state.py test_video_gen_preview_concurrency.py test_ai_image_localize.py test_regen_inherits_preview.py test_preview_round_settle.py test_preview_all_retry_settle.py -q -n auto --dist loadfile` → `70 passed`
- `cd backend && CI=true PYTHONPATH=. uv run pytest tests/ -q -n auto --dist loadfile`（全量，后台）→ `11150 passed, 105 skipped, 566 warnings`（219.21s；PR3 后基线 11146 + 新增 4）
- 变异验证（三点各自 RED、还原后 GREEN、`git status --short` 干净）：M1 未执行路径按成功返回（去掉 `if not applied` 的让位）→ `test_commit_skipped_when_storyboard_missing_deletes_localized_file_and_raises` `1 failed`，还原后 GREEN；M2 恢复「本地化失败仍写 done」（`if False and _localize_failed`）→ `test_localize_failure_lands_error_keeps_old_visual_and_no_dirty` `1 failed`，还原后 GREEN；M3 去掉 `_localize_image` 异常路径的删除（`if False and rel is not None`）→ `test_localize_data_uri_write_failure_leaves_no_partial_file` `1 failed`，还原后 `17 passed`（commit_cleanup + ai_image_localize + preview_state）
- `pre-commit run --files <改动文件>`（本机未装 hooks，手动）→ `ruff lint / ruff format / gitleaks 全部 Passed`
- OCR R1 修复：新增 http(s) 半写用例修前 `1 failed` → 修后 `6 passed`（`test_ai_image_localize.py`）；连带 `test_ai_image_localize + test_preview_commit_cleanup + test_video_gen_preview_state + test_preview_async_endpoint` → `23 passed`
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过`

## AI 评审记录（OCR）

- **第 1 轮（run 47331146684，CI 通过）**：2 条 low（汇总，无 medium），均已修；按用户指示，每个 PR 只修一轮评审，此后各轮只记录处置、CI 绿即合入。
  - low（`service.py` L4724）：`_generate_frame_preview` 签名仍写 `-> str`，而 D6 分支会 `return None`——类型契约与实现不一致。修法：签名改 `-> str | None`，docstring 写明「None = 存本地失败、错误终态已落盘」。
  - low（`ai_image.py` L311）：data URI 分支补了残片清理，但 http(s) 分支写盘半写后重试全失败仍会残留目标文件（D6 起 `_rel is None` 按失败处理，残片会一直留在任务目录）。修法：失败返回前 `out.unlink(missing_ok=True)`；新增用例（修前 RED）。

## 未验证边界

- 未部署、未调用付费 API：Provider 与本地化用桩，真实上游未验证；计划 §5 部署后真实验收未执行。
- 「异常终态只保证不成功、不脏、尽力清理」——分镜已被删时 error 不可见（见「保证边界」）。
- 旧上传/旧 AI 文件只增不减的回收策略不在本批（D7/§7）。
