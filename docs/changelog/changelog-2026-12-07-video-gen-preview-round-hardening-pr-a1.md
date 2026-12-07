# Video-gen 预览按轮次结案批遗留缺陷加固（A1：本地化失败不删既有素材）

> **状态**：已执行（2026-12-07；PR 号与合入 commit 见计划 `docs/plans/2026-12-07-video-gen-preview-round-hardening-plan.md` 状态头回填；未部署，未调用付费 API）。计划 Task A1（§4）；执行基线 commit `56279afc`（计划 r3 定稿时的 main HEAD，开工漂移复核零 diff）。
> **TL;DR**：上批 PR4 给 `_localize_image` 加的失败清理按**目标路径** unlink——固定名路径（无 `asset_tag`）上目标可能是上一轮仍被 storyboard 引用的成品，下载全失败或 data-uri 解码抛错都会把它删掉（P0 数据丢失，上批引入）。本批：两个分支统一改「写同目录临时文件 `.<正式名>.<uuid8>.part` → 成功 `replace`」，任何失败只删临时文件；目标位置的既有文件任何失败路径都不删、不截断。影响面 = `ai_image.py` 的 `_localize_image` 写入路径（唯一生产改动）+ `test_ai_image_localize.py`；不改调用方、`ai_video.py`、service、路由、前端、config。

## 根因与修法

- **根因**（计划 §1 P0-1a / P0-1b）：`_localize_image` 的失败清理是 `out.unlink(missing_ok=True)`——http(s) 分支重试全失败后无条件执行；data-uri 分支在 `rel` 已算出时执行。`fill` 仅在 `asset_tag` 为真时传参，正式渲染链路无 tag，目标是固定名 `visuals/img_NNNN.png`：「删本次半写残片」与「删上一轮成品」在该路径上不可区分。data-uri 分支更易触发：`rel` 在 `b64decode` 之前算出，实参求值阶段抛错时一个字节都没写仍会 unlink。
- **写入协议（D1）**：`_part_path(out)` = `out.parent / f".{out.name}.{uuid4().hex[:8]}.part"`；`_drop_part(tmp)` = `unlink(missing_ok=True)`、OSError 只留日志。两分支统一为「写 tmp → `tmp.replace(out)` → 返回 `rel`；任一步异常只 `_drop_part(tmp)` → 返回 `None`」。
- **http(s) 分支的清理放在重试循环内的 `except`**：写盘半写后当场清掉本次临时文件，重试间 `sleep` 被取消（`CancelledError` 不走 `except Exception`）也不留残片；临时文件只存在于「`write_bytes` → `replace` / `_drop_part`」这一个同步段内。
- **不变项**：重试语义（`_LOCALIZE_RETRY_DELAYS`、≥512B 校验）、data-uri 分支 `b64decode` 的求值顺序（错误仍在写入前抛出）、调用方、`_localize_video`。

## 保证边界

- 目标位置上的既有文件在任何**失败**路径都不被删除、不被截断；成功路径是同目录 `replace`（读方要么看到旧完整文件、要么看到新完整文件）。
- 临时名带前导点：不命中 `_cleanup_regen_orphans` 的 `img_NNNN_*` 通配，也不会被当成视觉素材（实测 `Path.glob("img_0003_*")` 不匹配 `.img_0003_….part`）。
- 「`b64decode` 不抛错但解出空内容」属于成功路径，会照常替换目标——不在本批保证内，见「未验证边界」。

## 执行记录与决策

- **偏差 1（计划样例与事实不符，按事实执行）**：计划 Step 1 ② 的样例 `data:image/png;base64,!!!!` **不会抛错**——`base64.b64decode` 默认 `validate=False`，丢弃非法字符后返回 `b''`。用例改用错误填充串 `data:image/png;base64,abc`（实测抛 `binascii.Error: Incorrect padding`）。
- **偏差 2（新增用例，不改计划口径）**：Step 1 ③ 按计划标「守卫非 RED」；另加一条写入协议形状用例 `test_localize_writes_via_part_file_then_replace`（临时名 / 同目录 / 只写一次 / `replace` 落点，含带 `asset_tag` 与 jpeg 后缀两种形态）——它在旧实现下红，单独计数，不混入 ③。
- **决策：两个模块级私有 helper（`_part_path` / `_drop_part`）而非内联**——两分支共用同一套命名与清理，仍只服务 `_localize_image` 的写入路径。
- **决策：扫描器自检用例**——「无 `.part` 残留」统一走 `_part_residue()`（`Path.rglob`），并加 `test_part_residue_scanner_sees_dotfiles` 钉住它能看见前导点文件（防退回 `glob.glob` 后全部残留断言恒真，计划 Step 1 ⑤）。
- **既有用例迁移**：`test_localize_http_write_failure_leaves_no_partial_file` 改名 `test_localize_http_write_failure_never_touches_existing_file` 并按「目标原本存在 / 不存在」参数化（计划 Step 1 ④）；原断言「失败后目标文件必须不存在」只在目标原本不存在时成立。
- **本批未写代码前的事实核实**：`base64.b64decode('!!!!') == b''`、`'abc'` 抛 `Incorrect padding`；`Path.glob('*.part')` 匹配前导点文件而 `glob.glob` 不匹配。

## 验收记录

- 漂移复核 `git diff 56279afc --stat -- backend/app/gateway/video_gen backend/app/gateway/routers/video_gen.py frontend/src/core/video-gen frontend/src/components/workspace/video-gen frontend/src/app/workspace/video-gen` → 空；`git status --short` 同路径 → 空；`HEAD == origin/main == 56279afc`
- 开工前置 `make install` → `pre-commit installed at .git/hooks/pre-commit`、`pre-commit installed at .git/hooks/pre-push`；`ls .git/hooks | grep -v sample` → `post-checkout post-commit post-merge pre-commit pre-push pre-push.legacy`
- RED `cd backend && PYTHONPATH=. uv run pytest tests/test_ai_image_localize.py -q`（实现未动）→ `9 failed, 9 passed`
  - `test_localize_http_all_failures_keep_existing_file[download_raises|content_too_small]` → `FileNotFoundError: …/visuals/img_0000.png`（既有成品被删）
  - `test_localize_data_uri_failure_keeps_existing_file[invalid_base64|disk_full]` → 同上
  - `test_localize_http_write_failure_never_touches_existing_file[target_preexisting]` → 同上
  - `test_localize_writes_via_part_file_then_replace` ×4 → `AssertionError: 临时文件必须与目标同目录`（旧实现直写目标，无临时文件）
- 守卫非 RED（同一命令下已绿，共 9 条）：`test_localize_success_replaces_existing_file` ×2（守成功路径替换 + 返回值 + 无残留）、`…never_touches_existing_file[target_absent]`（守目标原本不存在时失败后不留半写文件）、扫描器自检、原 4 条用例 + 新增残留断言
- GREEN + 相关回归 `uv run pytest tests/test_ai_image_localize.py tests/test_preview_commit_cleanup.py tests/test_frame_regenerate_target_outcome.py tests/test_frame_preview_writeback_isolation.py -q` → `90 passed`
- 全量门禁 `cd backend && CI=true PYTHONPATH=. uv run pytest tests/ -q -n auto --dist loadfile`（后台）→ `11166 passed, 108 skipped, 567 warnings in 164.25s (0:02:44)`，exit 0（本文件用例 6 → 18）
- `uv run ruff check app/gateway/video_gen/visual_sources/ai_image.py tests/test_ai_image_localize.py` → `All checks passed!`；`uv run ruff format --check …` → `2 files already formatted`
- 变异还原后 `git status --short` → 0 脏文件；重跑 `tests/test_ai_image_localize.py -q` → `18 passed`

## 变异记录（临时改 → 跑红 → `git checkout --` 还原；均未进提交）

| # | 变异 | 预期 | 实际 |
|---|---|---|---|
| M1 | 失败路径改回 `out.unlink(missing_ok=True)`（计划 Step 6 指定） | ①② 必须红 | `6 failed, 12 passed`：①×2、②×2、④×2（`target_absent` 因临时文件残留红，`target_preexisting` 因成品被删红） |
| M2 | 去掉两分支的 `_drop_part` | 「无残留」断言必须红 | `3 failed, 15 passed`：②[disk_full]、④×2 |
| M3 | 临时名去掉前导点（`{out.name}.…part`） | 命名断言必须红 | `4 failed, 14 passed`：协议形状 ×4 |
| M4 | 测试侧 `_part_residue` 改 `glob.glob` | 扫描器自检必须红 | `1 failed, 17 passed`：`test_part_residue_scanner_sees_dotfiles` |

## AI 评审记录（OCR）

- PR #94（`video-gen-localize-atomic-write` → main）：AI 评审 1 轮（run 47766818824）→ `Review complete: 0 finding(s) across 1 selected item(s).`；PR 侧 CI 全绿，`gh pr merge --rebase` 合入 `6f373133` + `a557efea`（2026-12-07）。

## 未验证边界

- 仅本地文件系统语义（macOS 开发机 + pytest `tmp_path`）；`replace` 的原子性依赖同目录同文件系统，未在部署环境（Linux 容器卷）验证。未部署。
- 未调用付费 API：Provider 与下载均为桩（`safe_download` monkeypatch、`write_bytes` 打桩模拟磁盘满）。
- 崩溃（进程在写临时文件与 `replace` 之间被杀）残留的 `.part` 不会被自动清理（计划 §9 / §10.13，backlog）。
- `_localize_video` 仍是原地 `write_bytes`，磁盘满会截断既有 `shot_NNNN.mp4` / `ext_NNNN.mp4`（计划 §10.10，backlog）。
- **范围外发现**：data-uri 的 base64 含非法字符时 `b64decode` 静默丢弃（`validate=False`），可能写入 0 字节文件并按成功返回 `rel`，经成功路径覆盖既有成品——修前修后都如此，不属失败路径，本批不改，已登记 backlog。
