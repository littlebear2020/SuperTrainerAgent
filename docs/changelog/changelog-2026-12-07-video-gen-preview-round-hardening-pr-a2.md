# Video-gen 预览按轮次结案批遗留缺陷加固（A2：后端测试转真）

> **状态**：已执行（2026-12-07；PR 号与合入 commit 见计划 `docs/plans/2026-12-07-video-gen-preview-round-hardening-plan.md` 状态头回填；未部署，未调用付费 API）。计划 Task A2（§5）；执行基线 commit `a557efea`（A1 合入后的 main）。
> **TL;DR**：上批三处测试「撤回实现仍绿」——预览写 running 失败用例的 `pytest.fail` 落在 fire-and-forget 任务里被吞、任务级标记 `_starting()` 的 `getattr(…, set())` 兜底、上传 409 用例的 `glob("frame_000_*")` 不匹配固定名。本批**只改测试、零生产代码改动**：三处转真，并补上传两条回滚分支 / 静帧路径门控 / 批量清错单次写三处缺口。影响面 = 5 个后端测试文件（+14 用例）。
> **本批没有「实现前红」**：被测实现本就正确，用例出生即绿；「撤回即红」由 12 条**生产代码变异**证明（临时改 → 跑红 → `git checkout --` 还原，均未进提交）。

## 各条做了什么

- **T-1 `test_preview_round_settle.py`**：`_bg = pytest.fail` 换成**调用计数桩**，`sleep(0)` 两拍后断言派发数 == 0；保留占位清理断言。另加「占位等待方不悬挂」用例——先到请求写 running 失败后，等在占位上的并发请求须拿到 `set_result(None)` 并改走正常路径受理（钉住 `except` 里的 `set_result`，原先无任何用例覆盖）。
- **T-2 `test_task_level_preview_guard.py`**：`_starting()` 去掉 `getattr` 兜底直接访问 `router._task_level_starting`；夹具对五张表不再按 `hasattr` 过滤——属性缺失就在夹具里 `AttributeError`。另加标记生命周期直断言用例（service 调用期间在位、返回 / 抛错即摘，三入口 × 两种结局）。
- **T-3 `test_upload_visual_versioning.py`**：残留断言改用 `_visuals_files()`（按 `frame_` 前缀 + `iterdir`，固定名回退与带前导点的临时文件都列）；409 用例加「既有共享上传文件」一档，钉住回滚只删本次文件。
- **T-4**（同文件）：补「updater 未执行」（提交前分镜被删 / 目标帧被删，走真实 `_update_storyboard`）与「提交抛错」（分镜写盘 `replace` 失败）两条回滚分支——本次版本化文件被删、分镜未被本次上传改写。
- **T-5 `test_remotion_course_props.py`**：远程 URL / 绝对路径两种形态下 `Path.stat` 调用数不增；相对路径文件不存在时不崩、key 稳定且保持只含路径字符串的原形状（文件出现后 key 变化）。
- **T-6 `test_preview_all_retry_settle.py`**：3 帧旧错误只允许 1 次清错写（给 `_update_storyboard` 计数并记录每次清错写覆盖的帧数）。

## 与计划的偏差（按事实执行）

1. **T-5 的「文件不存在不 stat」与实现不符**：计划要求三种情形下断言 `stat` 调用数不增。事实是相对路径文件不存在时实现**会**调用 `stat` 并吞掉 `OSError`（`remotion_course_props.py:711-714`，代码注释里的「不 stat」对该情形不成立）。A2 不能改生产代码，该情形改按真实不变量断言（不崩 / key 稳定 / 形状不变）；「不 stat」只对远程 URL 与绝对路径两种情形断言。
2. **T-3 的变异在原用例形态下不可观测**：只把文件名改回固定名时，无既有文件的 409 用例仍绿（回滚照常把固定名文件删掉，什么都扫不到）。为让「撤回 PR5」可被观测，409 用例加「既有共享上传文件」一档——固定名变异下该档红，`no_old_file` 档仍绿（如实记录，不计红）。
3. **T-4 的残留扫描器初版有假绿**（变异验证抓出来的）：初版 hardcode `frame_000*`，而两条 T-4 用例对最后一帧（index 1）上传、落的是 `frame_001_…`，扫不到 → 变异 M4b 首轮 **0 红**。修正为按 `frame_` 前缀 + `iterdir` 后重跑，M4b → 2 红。
4. **计划外的小强化**（同文件、同一缺陷族）：T-1 的等待方用例、T-2 的标记生命周期用例；上传残留扫描连临时文件一起列（对应新增变异 M4c，钉 `finally` 的临时文件清理——原「no_residue」用例名不副实，只查正式文件）。
5. **T-6 的变异口径**：计划写「撤掉 `cleared_old_errors` 收敛」，实际按「把单次清错写拆成逐帧各写一次」执行；`cleared_old_errors` 的恢复逻辑本就由 `test_frame_skipped_after_clear_restores_old_error` 守。
6. **T-2 的定性订正**：`_starting()` 的那些断言在属性存在时本就真实，兜底只在属性被删 / 改名时才恒真——修后的差别是属性缺失会在夹具里直接失败（M2c：整文件 29 errors），而不是静默对空集断言。

## 验收记录

- 六文件定向 `cd backend && PYTHONPATH=. uv run pytest tests/test_preview_round_settle.py tests/test_task_level_preview_guard.py tests/test_upload_visual_versioning.py tests/test_preview_commit_cleanup.py tests/test_remotion_course_props.py tests/test_preview_all_retry_settle.py -q -n auto --dist loadfile` → `114 passed`（基线 100 + 本批 14）
- `uv run ruff check` / `ruff format --check`（五个改动文件）→ `All checks passed!` / `5 files already formatted`
- 变异还原后 `git status --short` → 0 脏文件（生产代码零残留）
- 全量后端 `cd backend && CI=true PYTHONPATH=. uv run pytest tests/ -q -n auto --dist loadfile`（后台）→ `11180 passed, 108 skipped, 566 warnings in 164.52s (0:02:44)`，exit 0（A1 后基线 11166 + 本批 14）
- 前端 `pnpm check`（本批无前端改动，按推送前口径照跑）→ exit 0（`0 errors, 120 warnings`，均为存量；`All matched files use Prettier code style!`）；`pnpm test` → `Test Files 329 passed (329)` / `Tests 2631 passed (2631)`
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过`

## 变异记录（生产代码临时改动 → 跑红 → 还原；未进提交）

| # | 变异（生产代码） | 结果 |
|---|---|---|
| M1a | 预览路由把派发 `_preview_inflight[key] = create_task(bg)` 移到 `try` 之前 | `3 failed`：T-1 目标用例 + 并发等待用例 + 新等待方用例 |
| M1b | 删 `except` 里的占位 `pop` | `2 failed`：T-1 目标用例 + 新等待方用例 |
| M1c | 删 `except` 里的 `placeholder.set_result(None)` | `1 failed`：新等待方用例（第二请求悬挂 → `TimeoutError`） |
| M2a | 删三入口的 `_task_level_starting.add` | `12 failed`：标记生命周期 ×6、启动中 409 ×3、重复请求预检 ×3 |
| M2b | `finally` 里不 `discard` 标记 | `17 failed`（标记生命周期 ×6 在内） |
| M2c | 整套标记删除（定义 + add/discard + `_task_level_pipeline_active` 的检查） | `29 errors`：该文件全部用例在夹具 `AttributeError` |
| M3 | 上传文件名改回固定名 `frame_{index:03d}{ext}` | `2 failed`：版本化成功用例 + 409 `[old_shared_upload]`；`[no_old_file]` 仍绿（见偏差 2） |
| M4a | 提交抛错分支不删正式文件 | `1 failed`：提交抛错用例 |
| M4b | updater 未执行分支不删正式文件 | `2 failed`（扫描器修正前 0 红，见偏差 3） |
| M4c | `finally` 不清临时文件 | `1 failed`：rename 失败用例 |
| M5 | 撤掉 `_visual_key` 的「非远程且非绝对」门控 | `1 failed`：远程 URL / 绝对路径不 stat 用例 |
| M6 | 单次清错写拆成逐帧各写一次 | `1 failed`：单次清错写用例（记录到 `[1, 1, 1]`） |

- M1a / M1b 在**旧用例**下也会红（旧用例的「不在在途表」断言本就真实，恒真的是 `pytest.fail` 那一半）——如实记录，不把旧断言说成无效。
- 两条无效变异已作废重做：初版 M2b/M2c 直接删 `discard` 行使 `finally:` 只剩注释（语法错误，收集期即炸），改为 `pass`；初版 M1c 的锚点在重生路由有同名片段，改为带上文文的唯一锚点。

## AI 评审记录（OCR）

- PR #95（`video-gen-tests-real-red` → main）：AI 评审工作流 1 轮（run 47769849980）→ `Review skipped: no items were selected.`（零发现）；PR 侧 CI 全绿，`gh pr merge --rebase` 合入 `4716f8a7` + `2f3eca11`（2026-12-07）。

## 未验证边界

- 本批不改生产代码，行为面零变化；未部署、未调用付费 API。
- **范围外发现**（已记入 backlog）：`tests/test_frame_visual_operation_conflicts.py` 的夹具与 `_visual()` 对 `_regen_visual_inflight` 用的是同款 `getattr(…, set())` 兜底（不在 A2 allow 清单内，未改）。
- 上传「提交抛错」路径会在任务目录留下 `storyboard.json.tmp`（`_update_storyboard` 写盘失败不清理临时文件，下次成功写回会覆盖）；与被测的回滚语义无关，未在本批处理。
