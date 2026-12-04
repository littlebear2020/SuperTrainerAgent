# Video-gen 预览按轮次结案与任务级入口防护（PR5/6）

> **状态**：已执行（2026-12-04；PR 号与合入 commit 见计划 `docs/plans/2026-12-04-video-gen-preview-round-and-task-guard-plan.md` 状态头回填；未部署，未调用付费 API）。计划 Task 5（§3 PR5）；执行基线 commit `4f51feb5`（PR4 合入后的 main；PR5 worktree 开发期先基于 PR4 分支、PR4 合入后 rebase 到 main）。
> **TL;DR**：上传替换写固定文件名 `visuals/frame_NNN{ext}`——对「帧号与文件名一致」的那一帧上传时会原地覆盖该文件，拆帧后共享它的兄弟帧一并被换（backlog 126）；且「先提交分镜、后 rename」在 rename 失败或进程退出时留下悬空引用。本批：目标文件名版本化（`frame_NNN_<uuid4 hex>{ext}`，`_local_path` / `dest` / 响应 `path` 三处同步）；临时文件先 rename 到 UUID 正式名、再锁内提交分镜，未应用或抛错删本次文件再抛；旧文件一律保留（D7）；`frame_has_user_visual` 与前端 `isUserVisual` 判据不变。影响面 = 上传端点 + 相关测试；不改 `service.py`、worker、config、模板。

## 根因与修法

- **根因**（计划 §2.1 P8、§2.4 #5/#6）：`upload_frame_visual` 以固定名 `visuals/frame_{frame_index:03d}{ext}` 落盘并整体 `replace`——拆帧逐段继承视觉三字段但不复制文件，兄弟帧共享同一上传文件；对「帧号与文件名一致」的那一帧上传同扩展名新图即原地覆盖，兄弟帧一起被换。版本化后若沿用「先提交分镜、后 rename」，UUID 目标名是全新路径，rename 失败或进程在两步间退出会留下悬空引用。
- **版本化命名**：`visuals/frame_{frame_index:03d}_{uuid4().hex}{ext}`；`_local_path`、`dest` 与响应 `path` 三处同步。
- **提交顺序（D13）**：临时文件（`.frame_NNN.<uuid>.upload`，不命中孤儿清理通配）先 `replace` 到 UUID 正式名 → 锁内 `_update_storyboard` 提交 → updater 返回未应用（分镜已删 / 帧在途 409）或提交抛错 → 删除本次正式文件再抛；提交成功后 `add_dirty_frame` / `touch_task` 失败**不**删文件（视觉已提交，不伪造回滚）。
- **旧文件（D7）**：一律保留，不扩任何清理 helper 的前缀；安全回收另立（§7）。
- **判据不变**：`frame_has_user_visual` 与前端 `isUserVisual` 都是 `visuals/frame_` 前缀 + 无 `visual_url`，版本化路径仍命中；全仓对上传文件名只有前缀判断、无 `frame_NNN` 解析。

## 保证边界

- **磁盘只增不减**：旧上传文件不删除（D7）；`_cleanup_regen_orphans` 的 `frame_NNN_*` 通配会命中版本化名，但其清理时机与引用检查沿用既有逻辑（本批不扩）。
- **rename 失败**：分镜未提交、无残留（先落位再提交）；HTTP 500 由框架返回。
- 本批不部署、不调付费 API。

## 执行记录与决策

- **决策：响应 `path` 用版本化名**——前端与 worker 只按 `visuals/frame_` 前缀判用户素材、按路径读文件，不做 `frame_NNN` 解析；返回新名与盘面/storyboard 一致。
- **决策：提交成功后 dirty/touch 失败不删文件**——视觉已提交进分镜，删文件会把已提交引用变成悬空；失败照常上抛 500。
- **既有用例迁移**（allow 内 + 实测追加）：`test_frame_upload.py`、`test_video_gen_storyboard_writes.py`、`test_frame_regenerate_target_outcome.py` 的固定名断言改为版本化前缀/响应路径；`test_frame_preview_writeback_isolation.py` 两处上传成功断言同步（该文件在 §3 PR5 的 Test 清单内，属「用户上传相关用例」名称迁移，不是「不删旧文件」语义变化）。

## 验收记录

- `cd backend && uv run pytest tests/test_upload_visual_versioning.py -q`（旧实现）→ `2 failed, 2 passed`：版本化文件名用例（兄弟帧/旧文件被覆盖）与「rename 失败分镜不改」用例 RED；在途 409 回滚与 `frame_has_user_visual` 判据对照绿
- 同命令（修后）→ `4 passed`；上传相关定向 `test_upload_visual_versioning.py test_frame_upload.py test_video_gen_storyboard_writes.py test_frame_regenerate_target_outcome.py test_frame_preview_writeback_isolation.py test_frame_regenerate_visual_isolation.py -q -n auto --dist loadfile` → `107 passed`
- `cd backend && CI=true PYTHONPATH=. uv run pytest tests/ -q -n auto --dist loadfile`（全量，后台）→ `11155 passed, 105 skipped, 568 warnings`（211.09s；PR4 后基线 11150 + 新增 4 + 迁移用例 +1）
- 变异验证（两点各自 RED、还原后 GREEN、`git status --short` 干净）：M4 恢复固定文件名（`frame_NNN{ext}`）→ `test_upload_writes_versioned_file_keeps_sibling_and_old_file` `1 failed`（兄弟帧被覆盖），还原后 GREEN；M5 恢复「先提交后 rename」→ `test_rename_failure_leaves_storyboard_unchanged_and_no_residue` `1 failed`（rename 失败仍提交了分镜），还原后 `4 passed`
- `pre-commit run --files <改动文件>`（本机未装 hooks，手动）→ `ruff lint / ruff format / gitleaks 全部 Passed`
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过`

## AI 评审记录（OCR）

（待 PR 评审轮次回填）

## 未验证边界

- 未部署、未调用付费 API：上传走 TestClient + 临时目录，真实网关未验证；计划 §5 部署后真实验收未执行。
- 旧上传文件的安全回收不在本批（D7/§7）——磁盘只增不减。
