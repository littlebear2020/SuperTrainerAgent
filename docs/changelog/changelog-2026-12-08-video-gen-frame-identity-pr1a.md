# Video-gen 帧稳定身份 PR1a：分镜帧 id 基础设施（零行为变更）

> **状态**：已执行（2026-12-08；执行计划 `docs/plans/pending/2026-12-08-video-gen-frame-op-identity-plan.md` Task 0 + Task 1a；分支 `video-gen-frame-identity-pr1a` → **PR #99**，三轮评审后 `gh pr merge --rebase` 合入 main `690f28b0`（2026-12-08；本文件内的分支侧提交哈希是合入前的，rebase 合入后 main 上对应 `c4a6d3c5` … `690f28b0` 共 7 笔）；未部署、未调用付费 API、未跑 live）。
> **TL;DR**：单帧接口全靠路径 index 定位，在途预览遇到前面的帧被删会把结果写到邻帧、批量预览会重复扣费。根治的第一步是给分镜帧一个持久身份：`StoryboardFrame` 新增 `id`，`ensure_frame_ids` 在 `_update_storyboard` 的 updater **前后各补一次**，6 处整文件写盘统一走 `write_storyboard_file`，GET 在可编辑态懒迁移。
> **关键决策**：不做全量离线迁移、不用 `default_factory`（未落盘的对象不该凭空有身份）；updater 之后那次补齐是必需的——拆帧 / 课程重解析两个 updater 整表替换帧表，只补前面会写出 `id: null`。
> **影响面**：`backend/app/gateway/video_gen/storyboard.py`、`service.py`（`_update_storyboard` / `_frame_ids_ready` / 6 处写盘）、`routers/video_gen.py`（仅 GET）；新增 `backend/tests/test_frame_identity.py`（13 条），3 个既有测试文件的夹具补帧 id。前端、worker、config 一行未动——**唯一可观察差异是 storyboard JSON 每帧多一个 `id` 字段**。

## Task 0：准备

- **计划入库**：`docs(plans): 帧稳定身份与单帧操作轮次协议计划入库（未执行）` → main `db5c1dce`（纯 docs 直推；pre-push 三道闸对 docs-only 推送零触发）。
- **漂移复核**：`git diff 5522128e --stat -- backend/app/gateway/video_gen backend/app/gateway/routers/video_gen.py frontend/src/core/video-gen frontend/src/components/workspace/video-gen frontend/src/components/workspace/messages/storyboard-confirm-card.tsx frontend/tests/e2e/utils/mock-video-api.ts` → 空输出（exit 0）。计划路径上零漂移，§1 证据的行号全部对得上，无需订正。
- **工作区**：`git worktree add ../SuperTrainerAgent-frame-identity-pr1a -b video-gen-frame-identity-pr1a origin/main`；`make install` → `✓ All dependencies installed`；`ls .git/hooks | grep -v sample` → `post-checkout / post-commit / post-merge / pre-commit / pre-push / pre-push.legacy`（worktree 共享主仓 hooks 目录，两阶段钩子都在）。

## 做法

**`storyboard.py`**

- `StoryboardFrame.id: str | None = None`——放在字段表**末尾**：全部构造点都是 kwargs（`grep -rn "StoryboardFrame("` 核过），不给位置参数让位。
- `new_frame_id()` = `uuid4().hex`；`ensure_frame_ids(data) -> bool` 原地补齐，空 id（缺键 / None / 空串）与重复 id 重新分配、重复时靠前的那帧保留原 id；`find_frame_by_id(data, frame_id)` 取原始帧 dict；`frame_ids_missing(data) -> bool` 给只读路径做「要不要走补齐写盘」的预判。
- `write_storyboard_file(path, storyboard)`：`to_dict` → `ensure_frame_ids` → 与现状相同的 `json.dumps(…, ensure_ascii=False, indent=2)`。补出的 id **同步回内存对象**（见「与计划的偏差」②）。

**`service.py`**

- `_update_storyboard`：持锁读盘后 `ensure_frame_ids(data)` → `updater(data)` → 再 `ensure_frame_ids(data)` → 原子写。前一次 = 存量旧分镜的懒迁移；后一次 = 兜住两个整表替换帧表的 updater（`_split_long_narration_frames` 的 `_persist`、课程重解析的 `_updater`）。
- 新增 `_frame_ids_ready(task_dir) -> dict | None`：文件不存在 → `None`；缺 id → 经 `_update_storyboard` 补齐后重读；已齐 → 不写盘。
- 6 处整文件写盘（基准 `2412 / 2457 / 3435 / 3500 / 4402 / 5918`）改调 `write_storyboard_file`；`_generate_storyboard_draft` 里因此不再使用的局部 `import json` 一并去掉。

**`routers/video_gen.py`（仅 GET）**

- `get_storyboard` 读到磁盘分镜后，仅在「`task.status ∈ {draft, ready, failed}` 且 `frame_ids_missing` 且任务级管线未在途」时调 `svc._frame_ids_ready`，拿到结果才替换响应；其余状态原样返回（可缺 `id`）。帧 id 已齐时**一次额外读盘都没有**——这是前端的高频轮询路径。

## 与计划的偏差

① **`id` 放在数据类字段表末尾**。计划只写了字段类型，没写位置；放末尾保证所有位置参数构造零影响。

② **`write_storyboard_file` 把补出的 id 同步回内存 `Storyboard`**。计划的口径是「`to_dict` → `ensure_frame_ids` → 写入」，没提同步。不同步的话同一个内存对象第二次落盘会分配**另一套** id（直渲路径写两次：草稿期早写 `early_sb_path` + 渲染后终写），期间拿到 id 的页面全部失效。由 `test_write_storyboard_file_keeps_ids_across_rewrites` 钉住。

③ **路由层 GET 先用 `frame_ids_missing` 预判，再调 `svc._frame_ids_ready`**（新增的小 helper，不在计划的接口清单里）。`_frame_ids_ready` 自己已经保证「已齐不写盘」，预判只是让已齐的轮询请求不进 service、不多读一次盘（`storyboard.json` 可达数百 KB）。

④ **测试比计划多两条**：`test_write_storyboard_file_keeps_ids_across_rewrites`（②的守卫）、`test_get_storyboard_does_not_write_while_task_pipeline_active`（D2 的「`_task_level_pipeline_active` 为假」这半个条件计划里没有用例，变异 M7 需要它才能被杀）。

⑤ **既有测试 3 处夹具补帧 id，断言不放宽**：

| 文件 | 改动 | 原因 |
|---|---|---|
| `test_frame_regenerate_target_outcome.py` | `_task_dir` 落盘前 `ensure_frame_ids(raw)` | `test_sequence_d_batch_audio_skips_visual_error_frames` 的整帧相等断言 `== before0` 在批量配音后多出一个 `id`（`_set_regen_state` 经 `_update_storyboard` 触发懒迁移）——真实盘面在首次写入 / GET 时即已迁移，夹具按含 id 的现状比对，断言仍是完整 dict 相等 |
| `test_video_gen_storyboard_prefers_disk.py` | 磁盘分镜的帧加 `"id": "a" * 32` | 桩 `_Svc` 没有 `_active_tasks` / `_frame_ids_ready`；本用例只验证「磁盘优先」 |
| `test_video_gen_preview_state.py` | `_write_storyboard_running(…, extra_frame={"id": "b" * 32})` | 桩是 `MagicMock`（不可 await）；本用例只验证「只读折算不落盘」 |

⑥ **变异做了 9 点**。Task 1a 在计划里没有列变异步骤（计划只对 PR1b / PR2 / PR4 / PR5 列了）；按批次的完成判据补做，见「变异记录」。

⑦ **提交比计划多一笔**（两条补充用例单列）；worktree 目录名带 `-pr1a` 后缀、分支名按 §4 表取 `video-gen-frame-identity-pr1a`（Task 0 Step 3 写的是不带后缀的目录与 `-pr1` 分支）。

## RED 清单

| 切片 | 命令 | 结果 |
|---|---|---|
| Slice 1a（Step 1，11 条在收集阶段即失败） | `cd backend && PYTHONPATH=. uv run pytest tests/test_frame_identity.py -q` | `ImportError: cannot import name 'ensure_frame_ids' from 'app.gateway.video_gen.storyboard'` → `1 warning, 1 error in 4.27s` / `Interrupted: 1 error during collection` |
| Slice 1b（Step 4，实现落地后回放取证：把 `routers/video_gen.py` 换回 Slice 1a 提交 `9bde1ac5` 的版本，跑 4 条 GET 用例） | `PYTHONPATH=. uv run pytest tests/test_frame_identity.py -q -k get_storyboard` | `test_get_storyboard_migrates_ids_once_in_draft` → `KeyError: 'id'`（返回的帧没有 id），`1 failed, 3 passed`；其余 3 条是「不写盘」的回归守卫，没有迁移代码时按构造通过 |

实现期间 reparse 用例的**夹具**调过两次（脚本不足 80 字会走纯切分、`CoverPage` 元帧在短课程里被 `gate_meta_frames` 筛掉），都是夹具问题，不是实现缺陷；订正后 `11 passed`。

## GREEN

| 步 | 命令 | 结果 |
|---|---|---|
| Slice 1a + 1b | `cd backend && PYTHONPATH=. uv run pytest tests/test_frame_identity.py -q` | `11 passed`（补两条守卫后 `13 passed`） |
| 受影响的 3 个既有文件 + 新文件 | `… pytest tests/test_frame_identity.py tests/test_frame_regenerate_target_outcome.py tests/test_video_gen_storyboard_prefers_disk.py tests/test_video_gen_preview_state.py -q` | `77 passed` |

## 变异记录（临时改坏 → 跑红 → `git checkout --` 按字节还原；未进提交）

驱动脚本对每个变异点先校验锚点唯一，改完跑 `tests/test_frame_identity.py`，还原后与 `HEAD` 逐字节比对。

| 变异 | 改坏什么 | 结果 |
|---|---|---|
| M1 | 去掉 updater **之后**的 `ensure_frame_ids` | KILLED，3 条红（整表替换 / 拆帧 / 课程重解析） |
| M2 | 去掉 updater **之前**的 `ensure_frame_ids` | KILLED，1 条红（`test_update_storyboard_migrates_ids_before_updater`：updater 看到的帧没有 id） |
| M3 | `write_storyboard_file` 不补 id | KILLED，2 条红 |
| M4 | `ensure_frame_ids` 不查重复 | KILLED，1 条红 |
| M5 | `write_storyboard_file` 不把 id 同步回内存对象 | KILLED，1 条红（`test_write_storyboard_file_keeps_ids_across_rewrites`） |
| M6 | GET 去掉状态闸（composing 也迁移） | KILLED，1 条红 |
| M7 | GET 去掉任务级管线在途检查 | KILLED，1 条红 |
| M8 | GET 已齐也进入补齐分支（`frame_ids_missing` 换成 `True`） | **存活——等价变异** |
| M9 | GET 永不迁移 | KILLED，1 条红 |
| M10 | GET 不把在途检查传进写锁（评审第 2 轮后追加） | KILLED，1 条红 |
| M11 | `_update_storyboard` 持锁后不复核 guard（评审第 2 轮后追加） | KILLED，1 条红 |
| M12 | 拆帧 `_persist` 不回填子帧 id（评审第 2 轮后追加） | KILLED，1 条红 |

**M8 为什么存活**：路由层的 `frame_ids_missing` 预判只是省一次读盘的优化；「已齐不写盘」由 `_frame_ids_ready` 内部保证（它读盘后 `ensure_frame_ids` 返回 `False` 就不调 `_update_storyboard`），所以去掉预判后 `spy.await_count == 0` 与 mtime 不变两条断言照样成立。计划要求的「已齐不写盘」这条性质本身由 M3 之外的两条用例 + `_frame_ids_ready` 的实现守着，预判不值得单独立用例。

还原后核对：`git status --short` 为空；`13 passed`。M7 首跑时对应的用例在 xdist 下因 `asyncio.ensure_future` 取不到事件循环而自身报错（`RuntimeError: There is no current event loop`），改成不依赖事件循环的桩（`SimpleNamespace(done=lambda: False)`）后重跑 KILLED。

## 验收记录

- 漂移复核 `git diff 5522128e --stat -- <计划路径>` → 空输出
- RED（Slice 1a）`PYTHONPATH=. uv run pytest tests/test_frame_identity.py -q` → `ImportError: cannot import name 'ensure_frame_ids'` / `Interrupted: 1 error during collection`
- RED（Slice 1b 回放）`… -k get_storyboard` → `1 failed, 3 passed`，`KeyError: 'id'`
- GREEN `PYTHONPATH=. uv run pytest tests/test_frame_identity.py -q` → `11 passed`（补两条守卫后 `13 passed`；评审第 1 轮后再补一条 → `14 passed`）；xdist 下 `-n auto` → `13 passed`
- 变异 9 点 → 8 KILLED + M8 等价变异（见「变异记录」）；还原后 `git status --short` 为空
- 后端全量第一次（夹具订正前，后台）`cd backend && make test` → `3 failed, 11188 passed, 108 skipped, 567 warnings in 145.95s`——3 条都是本批新字段影响的既有用例，见「与计划的偏差」⑤
- 后端全量终态（后台）`cd backend && make test` → `11193 passed, 108 skipped, 564 warnings in 106.42s (0:01:46)`，exit 0（基线 11180 + 本批 13）
- 静态 `uv run ruff check app tests` → `All checks passed!`；`uv run ruff format --check app tests` → `1041 files already formatted`
- 根 `make check`（后台）→ exit 0（eslint `✖ 120 problems (0 errors, 120 warnings)`，均为存量；`All matched files use Prettier code style!`；knip 只有既有的 `Configuration hints (1)`；`i18n key 存活检测通过：829 个叶子全活。`）
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`
- 前端零改动 `git diff --stat db5c1dce HEAD -- frontend` → 空输出；`git rev-parse 5522128e:frontend HEAD:frontend` → 两次都是 `b06784d21de462c3fcb688249d20f0a1810a247f`（与基准逐哈希相同）
- 评审第 1 轮守卫 `PYTHONPATH=. uv run pytest tests/test_frame_identity.py -q -k resyncs_duplicate`（对修前的助手）→ `AssertionError: 重复 id 的内存对象二次落盘 id 漂移：['a', 'f00b…'] → ['a', '0977…']`；修复后 `14 passed`
- 旧前端 `cd frontend && pnpm test` → `Test Files 332 passed (332)` / `Tests 2736 passed (2736)`；`pnpm test:e2e` 独跑 → `250 passed, 3 skipped (4.3m)`，exit 0（第一遍有 3 条已登记的偶发，见「旧前端套件」）
- 评审第 1 轮修复后的后端全量（独跑）`cd backend && make test` → `11194 passed, 108 skipped, 564 warnings in 164.42s (0:02:44)`，exit 0
- 评审第 2 轮守卫 `PYTHONPATH=. uv run pytest tests/test_frame_identity.py -q` → `15 passed`；变异 M10 / M11 → 各 1 条红，KILLED；还原后 `git status --short` 为空
- 评审第 2 轮第二条守卫 `PYTHONPATH=. uv run pytest tests/test_frame_identity.py -q` → `16 passed`；变异 M12 → 1 条红，KILLED
- 评审第 2 轮两条修复后的后端全量 `cd backend && make test` → `11196 passed, 108 skipped, 564 warnings in 82.70s (0:01:22)`，exit 0（head `519b94fc`；基线 11180 + 本批 16）
- PR #99 CI，评审第 1 轮修复后（head `e8b9486b`）→ 3 项全部 pass（`backend-unit-tests` 5m21s / `quick-checks` 26s / `review` 2m48s）
- PR #99 CI，首次推送（head `3176da55`）→ 3 项全部 pass（`backend-unit-tests` 4m39s / `quick-checks` 25s / `review` 1m52s）；**前端任务未触发**（本 PR 不改前端，workflow 按 paths 过滤）
- PR #99 CI，评审第 2 轮处置回填后（head `3fb1d1da`，第 3 轮）→ `gh pr checks 99`：`backend-unit-tests pass 4m03s / quick-checks pass 20s / review pass 1m12s`；评审 run `47985722957` 日志里 `high` 只出现在 workflow 自身的枚举行（effort / llm_reasoning_effort 的取值说明），无 high 发现，第 2 轮处置评论之后新增内联评论 0 条
- `gh pr merge 99 --rebase` → `MERGED 2026-12-08T04:31:26Z 690f28b0c2a0`；`git fetch origin --prune` → `db5c1dce..690f28b0 main -> origin/main`；远程分支 `video-gen-frame-identity-pr1a` 已删，worktree 已移除（移除前把 `frontend/playwright-report` / `test-results` 归档到仓库外）

## 旧前端套件（兼容判据）

后端 PR 不改前端；CI 对这类 PR 不触发前端任务，所以在分支上本地跑。前端目录与基准逐哈希相同（`git rev-parse 5522128e:frontend HEAD:frontend` → 都是 `b06784d21de462c3fcb688249d20f0a1810a247f`），跑的就是基准 `5522128e` 的旧前端。

- `cd frontend && pnpm test` → `Test Files 332 passed (332)` / `Tests 2736 passed (2736)`，exit 0
- `pnpm test:e2e` 第一遍（与另一个 worktree 的后端 pytest 并行，机器有负载）→ `247 passed / 3 skipped / 3 failed (5.0m)`。3 条失败都是 backlog 里已登记的负载敏感偶发，与本批无关：`chat-thread-recovery.spec.ts:811` 与 `:961`（2026-11-28 登记的滚动锚定超时）、`video-gen-frame-visual-isolation.spec.ts:243`（2026-12-07 登记的测试侧竞态）
- `pnpm test:e2e` 第二遍（独跑、无并行负载，head `59213391`）→ `250 passed, 3 skipped (4.3m)`，exit 0

## 评审处置

规则：第 1 轮的发现处置；第 2 轮起仅 `high` 必修，`medium` 顺手修或登记 backlog，`low` 登记；处置全部留痕（PR 评论或 backlog）。

**第 1 轮**（head `3176da55`，CI 三项全部 SUCCESS：`backend-unit-tests` / `quick-checks` / `review`；本 PR 不改前端，CI 的前端 dom / E2E 任务按 paths 过滤未触发）：`OpenCodeReview found 3 issue(s)`，无 `high` / `medium`，3 条 `low`。

- **发现 1**（`storyboard.py` L328，整文件写盘助手未走 tmp+rename、不持 `_sb_write_lock`）——**不修，PR 评论留痕 + Task 6 登记 backlog**。这 6 处写盘在基准上就是直写，本 PR 的口径是「与现状相同的 `json.dumps` 写入」、零行为变更；改成原子替换 / 持锁属于计划外的加固。GET 那句「原子写、读安全」在基准上也只对 `_update_storyboard` 成立，不是本 PR 引入的落差。与发现 3 是同一议题，合并成一条 backlog。
- **发现 2**（L325–L327，回填内存 id 只处理空 id）——**已修**。内存对象带重复 id（从脏数据读入）时，`ensure_frame_ids` 给靠后的重复帧换了新 id 写进 `data`，内存却仍留着旧（重复）id，下次写盘再换一次——正是回填要避免的漂移。改为 `frame.id = raw["id"]` 无条件同步（盘上那份是真源）。守卫 `test_write_storyboard_file_resyncs_duplicate_memory_ids` 先红（修前：二次落盘 `['a', 'f00b…'] → ['a', '0977…']`）后绿。
- **发现 3**（`routers/video_gen.py` L1469，GET 懒迁移的 check-then-act 窗口）——**第 1 轮不修**（与发现 1 合并登记），第 2 轮升级为 `medium` 后**已修**，见下。
- 第 1 轮没有需要登记 backlog 以外的婉拒项；发现 1 仍待 Task 6 登记。

**第 2 轮**（head `e8b9486b`，CI 三项再次全部 SUCCESS）：`OpenCodeReview found 2 issue(s)`，无 `high`，2 条 `medium`——**都已修**（head `7a320112` / `519b94fc`）。

**medium A**（内联，`routers/video_gen.py:1470`）：GET 的状态 / 在途检查在锁外，`_frame_ids_ready → _update_storyboard` 的读-改-写在锁内，等锁期间任务级管线启动（`resume_draft` 先落库再登记管线 → composing，worker 直接改写 storyboard.json）时锁内写盘可能覆盖 worker 的写入。

- **修法**：`_update_storyboard` 新增可选 `guard`——持锁后、写盘前做一次**同步**复核，不满足即放弃写盘并返回 `False`；`_frame_ids_ready` 透传；GET 以「任务级管线未在途」作 guard。路由层的外层检查保留（已在职的请求不进写锁），锁内的内层检查兜住等锁窗口。
- **与评审建议的差别**：建议是把「重查任务状态 + 在途」下沉到锁内。重查状态要查库，等于在 `_sb_write_lock` 里 await 一次数据库往返，期间所有 storyboard 写入都排队；而评审描述的那个窗口（「`resume_draft` 先落库再登记管线」）恰恰被进程内的启动标记盖住——三个任务级入口在调 service 之前就在同一段同步代码里登记 `_task_level_starting`。所以锁内只同步复核进程内标记，不查库。状态本身仍由路由层锁外的检查把关。
- **为什么第 1 轮没修、第 2 轮修**：第 1 轮按 `low` 口径判为「存量形态 + 计划外加固」；第 2 轮升到 `medium` 后按约定二选一，修复成本低，且 PR1b 在预览 / 重生 / 配音入口也新增了 `_frame_ids_ready` 的写盘调用点，同一道锁内复核能一并罩住，所以修。
- **守卫**：`test_get_storyboard_migration_gives_way_when_pipeline_starts_while_waiting_for_lock`——测试协程占住写锁，GET 停在等锁处时登记一个在途管线，放锁后断言不写盘、原样返回（可缺 id）。变异 M10（GET 不传 guard）/ M11（`_update_storyboard` 持锁后不复核）各 1 条红，KILLED。

**medium B**（落在 diff 之外、没能内联，`service.py` 的拆帧 `_persist`）：拆帧 `_persist` 整表替换 `data["frames"]` 后，盘上子帧的 id 来自 `_update_storyboard` 的后置补齐，内存侧 `storyboard.frames`（= `new_frames`）里子帧的 `id` 仍是 `None`；同一条管线后面的整文件写盘（直渲路径的终写）会再分配一次——两次落盘的 id 不同，期间拿到 id 的页面全部失效。

- **修法**：`_persist` 在 updater 里就 `ensure_frame_ids(data)` 并把 id 回填 `new_frames`，后面的 `write_storyboard_file` 原样复用。这是 D1 点名的那个整表替换 updater，属于「`id: null` 不得落盘」的同一条约束。
- **与 allow 路径的关系**：Task 1a 的允许路径写的是「`service.py`（仅 `_update_storyboard` 与 6 处整文件写盘）」，`_split_long_narration_frames` 不在字面清单里；改它的理由是这段代码正是 D1 里「之后那次补齐是必需的」所指的两个 updater 之一，修复只有 3 行、不改 id 分配语义。
- **守卫**：`test_split_frames_keep_ids_across_pipeline_rewrites`——拆帧落盘后断言内存对象与盘上 id 一致，再整文件写一次 id 不变。变异 M12（`_persist` 不回填子帧 id）1 条红，KILLED。

**第 3 轮**（head `3fb1d1da`，CI 三项全部 pass）：零新发现（第 2 轮处置评论之后新增内联评论 0 条）。无 `high` 且 CI 绿 → `gh pr merge 99 --rebase` 合入。发现 1（整文件写盘助手未做 tmp+rename、不持写锁）按处置留痕在 PR 评论，待 Task 6 登记 backlog。

## 未验证边界

- **未部署、未调用付费 API、未跑 live**。「零行为变更」的证据 = 全量后端测试 + 变异 9 点 + 前端零改动；没有在真实后端上手工点过。
- **旧前端兼容的证据形态与计划不同**：计划写「这三个 PR 的 CI 中前端 dom 与 E2E 全绿」，但 CI 对不改前端的 PR 不触发前端任务。改为在后端分支上本地跑前端套件（前端树与基准逐哈希相同），结果见「旧前端套件」一节；前端套件 mock 了全部后端 API，证明的是「前端一行不改照常自洽」，协议层面的兼容由后端测试钉住的响应契约（仍带 `started_at`、仍写 `*_state_at`）承担。
- ** composing 期被打开的旧分镜（无 id）**：GET 原样返回，页面不崩；点单帧操作按钮时的「分镜正在更新，请稍后再试」提示属于 PR3（Task 4 的 dom「帧缺 id」用例），本 PR 只保证数据层不写盘。
- **worker 侧与其他非网关整文件写盘**不在本 PR 范围：它们走原始 JSON 读改写、保留未知键，不会抹掉 `id`；真正会丢键的只有网关内经 `Storyboard.to_dict()` 的整文件写盘，已全部改走 `write_storyboard_file`。
- **M8 是等价变异**，没有为路由层的读盘预判单独立用例。
