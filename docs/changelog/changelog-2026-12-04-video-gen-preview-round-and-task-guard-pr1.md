# Video-gen 预览按轮次结案与任务级入口防护（PR1/6）

> **状态**：已执行（2026-12-04；PR 号与合入 commit 见计划 `docs/plans/2026-12-04-video-gen-preview-round-and-task-guard-plan.md` 状态头回填；未部署，未调用付费 API）。计划 Task 1（§3 PR1）；执行基线 commit `bec89e7c`（计划移入 `docs/plans/`），调研基准 `4a86cfc8`（video-gen 路径零漂移）。
> **TL;DR**：任务级三入口（`/recompose`、`/re-render`、`/render`）与预览两入口（单帧 `/preview`、`/preview-all`）互相看不到对方在途：批量预览没跑完就点「开始渲染」，被草稿渲染跳过的帧在成片里变成占位黑场；重合成通过预检后、在远程探测期间被预览插入，同样产出旧 payload。本批做成双向原子 admission：预览在途 → 任务级入口 409（文案列出在等哪几镜）；任务级管线启动中/在途 → 预览入口 409；被拒请求不留登记、不启动管线。影响面 = `backend/app/gateway/routers/video_gen.py` + backend 测试；不改 `service.py`、前端、worker、config、模板、上传端点。

## 根因与修法

- **根因**（计划 §2.1 P5、§2.4 #3）：任务级入口的预检只查 `_regen_inflight`（`/render` 连预检都没有），预览入口只在入口读一次任务状态；管线要等远程探测/信号量才写 running、`_active_tasks` 登记在 service 内 DB 读取之后——只靠任务状态兜不住「预检通过 → 等探测（状态仍是 ready）→ 预览插入」的窗口。
- **修法（D1/D11，双向原子）**：
  - 任务级三入口：鉴权之后、与既有 `_regen_inflight` 预检同一段同步代码里做预览检查——`_task_level_preview_guard_detail(task_id, action)`：批量在途（`_preview_all_running`）用任务级口径「本任务正在批量生成预览图，请等待完成后再…」；否则列单帧在途镜号（`_preview_inflight` 的键，1 基升序、「、」分隔）「第 N 镜正在生成预览图，请等待完成后再…」。通过后**同一同步段**登记 `_task_level_starting`（`dict[str, int]` 计数：同任务并发请求各自 +1、返回 -1、归零即摘），持有到 service 调用返回（此时管线已登记 `svc._active_tasks`，三个方法都经 `_register_active_task` 同步登记）。
  - 预览两入口：单帧在 `key in _preview_inflight` 检查的同一段同步代码里、批量在 `_preview_all_running` 检查的同一段里（路由读盘不 await），同步检查 `_task_level_pipeline_active(svc, task_id)`（启动中标记 或 `_active_tasks` 里未完成的管线）→ 409「任务正在合成中，请等待完成后再生成预览图」，命中不登记。
  - `/render` 补 `svc.get_task` 归属校验（不存在/非属主 → 404 `Task not found`，与 `/recompose`、`/re-render` 对齐），先于任何含镜号的文案——防向非属主泄露「第 N 镜正在生成预览」。
  - `audio_only` 与批量配音不进新 guard：`_regen_inflight` 既有预检保持原样与原文案（`/recompose`、`/re-render` 对任何重生在途含 `audio_only` 仍 409 原文案；`/render` 本就没有 regen 预检，照常）。
- **前端零改动**：三处任务级 mutation 与两处预览 mutation 的 `onError` 已直接 toast 后端 detail。

## 执行记录与决策

- 新测试 `backend/tests/test_task_level_preview_guard.py`（20 用例）走真实路由 + Event 挂起（Provider / TTS / service 调用），不靠 sleep 猜时序：(a) 单帧预览在途 → 三入口 409 含镜号、`_active_tasks` 无新增、无启动中残留；(b) 批量在途 → 三入口 409 批量口径；(c) 反向对三入口参数化——入口通过预检后挂在 service 调用上（管线尚未登记 `_active_tasks`），期间单帧与批量预览各 409 且不登记、Provider 未调，service 返回即摘标记、预览恢复受理；`_active_tasks` 已有未完成管线同样 409，管线结束后恢复受理；(d) 对照——`audio_only` 在途（真实路由 + 挂起 TTS）与批量配音同形登记：`/recompose`、`/re-render` 仍只被既有预检按**原文案** 409、`/render` 照常走到 service；无预览在途时三入口行为不变；(e) `/render` 对非属主返回 404 而非 409。
- 写测试时的一处订正：最初把 `audio_only` 对照写成「三入口正常受理」，实测既有 `_regen_inflight` 预检对 `audio_only` 在途同样 409（原文案）——与计划 §2.4 #10 的订正口径一致（「不是正常受理」），对照用例按真实行为改写。
- 既有用例调整：`test_preview_async_endpoint.py`（3 处）、`test_preview_all_endpoint.py`（3 处走路由的桩）与 `test_preview_failed_recovery.py`（3 处，**计划 allow 未列**——首轮全量跑出 2 条 `AttributeError: '_Svc' object has no attribute '_active_tasks'` 才暴露，同模块相邻测试文件、同一原因、同一行修法，按「allow 外的同模块相邻文件可改、记入 changelog」处理）的 `_Svc` 桩补 `_active_tasks: dict = {}`——路由现在读 `svc._active_tasks`（生产代码保持直接属性访问，与本文件既有 guard 一致，不为测试桩加 `getattr` 容错）。
- 决策：`/render` 只加预览 guard、不新增 `_regen_inflight` 预检（计划 Interfaces「既有预检保持原样」、`/render` 修前就没有；(d) 要求无预览在途时三入口行为与修前一致）。`/render` 对不存在/非属主任务的响应由 409（`resume_draft` 的 ValueError 文案）改为 404 `Task not found`（D11 要求归属校验先于含镜号文案；无测试依赖旧文案）。

## 验收记录

- `cd backend && uv run pytest tests/test_task_level_preview_guard.py -q`（旧实现）→ `11 failed, 9 passed`，11 条全部为 `Failed: DID NOT RAISE <class 'fastapi.exceptions.HTTPException'>`（两方向都未拒绝 + `/render` 无 404）；9 条对照用例修前修后都应绿
- 同命令（修后）→ `20 passed`
- `cd backend && uv run pytest tests/test_task_level_preview_guard.py tests/test_preview_async_endpoint.py tests/test_preview_all_endpoint.py tests/test_video_gen_status_gates.py tests/test_frame_visual_operation_conflicts.py tests/test_frame_regenerate.py tests/test_frame_regenerate_target_outcome.py -q -n auto --dist loadfile` → `127 passed`（基线 107 + 新增 20）
- `cd backend && CI=true PYTHONPATH=. uv run pytest tests/ -q -n auto --dist loadfile`（全量，= `make test`，后台；**首轮** 134.92s）→ `2 failed, 11130 passed, 105 skipped`——2 条即上文 `test_preview_failed_recovery.py` 的桩缺属性；补桩后定向 `uv run pytest tests/test_preview_failed_recovery.py tests/test_task_level_preview_guard.py tests/test_preview_async_endpoint.py tests/test_preview_all_endpoint.py -q` → `40 passed`
- 同全量命令（**补桩后重跑**，后台 79.98s，`53aa163e`）→ `11132 passed, 105 skipped, 564 warnings`（基线 11112 + 新增 20）
- OCR R1 修复：`uv run pytest tests/test_task_level_preview_guard.py -q -k starting_mark_held`（set 实现）→ `1 failed`（`DID NOT RAISE`）；改计数后全文件 → `21 passed`；回归清单（含 `test_preview_failed_recovery.py`）→ `133 passed`
- 同全量命令（**计数修复后重跑**，后台，`70e66552`）→ `11133 passed, 105 skipped, 564 warnings`（基线 11112 + 新增 21；76.40s）
- 变异验证：M1 把三处 `_preview_blocked = _task_level_preview_guard_detail(...)` 改为 `None` → `test_task_level_preview_guard.py` `6 failed, 14 passed`（(a)(b) 用例）；`git checkout -- backend/app/gateway/routers/video_gen.py` 还原后 `20 passed`。M2 把两处 `if _task_level_pipeline_active(svc, task_id):` 改为 `if False:` → `4 failed, 16 passed`（(c) 用例）；还原后 `20 passed`、`git status --short` 干净
- `pre-commit run --files <改动文件>`（本机未装 hooks，手动）→ `ruff lint Passed / ruff format Passed / gitleaks Passed`
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过`

## AI 评审记录（OCR）

- **第 1 轮（run 47266886460）**：2 条，均 low。
  - `routers/video_gen.py` L2490 bug·low——**成立，已修**（`70e66552`）：`_task_level_starting` 原为 `set`、`finally` 无条件 `discard`；同任务两个任务级请求并发时，先返回者会清掉后到者仍在 service 内（远程探测/写库，管线尚未登记 `_active_tasks`）那段窗口的保护，若先返回者的管线恰在此期间完成并弹出，预览即可插入。改为计数字典；新增 `test_starting_mark_held_until_all_concurrent_task_level_calls_return`（set 实现 RED `DID NOT RAISE` → 计数实现 GREEN）。
  - `routers/video_gen.py` L2457 maintainability·low——**婉拒**：建议把 `svc._active_tasks` 的读取收进 service 方法（`is_pipeline_active`）。`service.py` 是 PR1 的禁改路径；同文件既有 3 处 guard（单帧重生 / 放弃重生 / 批量配音，`:3015`、`:3145`、`:3591`）本就直接读 `svc._active_tasks` 且用同一表达式，本批只是把表达式收进路由内的 `_task_level_pipeline_active` 一处；路由层对 service 私有登记表的既有读法不在本批「只做行为修复、不做结构重构」范围内，待那几处 guard 下次被触及时一并上提。

## 未验证边界与部署注意

- **单进程前提**：`_preview_inflight` / `_preview_all_running` / `_task_level_starting` / `svc._active_tasks` 全是进程内结构，本 PR 新增的 409 与既有去重一样只在单 Gateway 进程下成立；`GATEWAY_WORKERS` 调大即同时失效（部署侧已确认为 1）。
- **`run_pipeline_for_tool` 未纳入**（agent 工具直接起管线）：渲染的是 agent 自己创建的任务，与人类用户在同一任务上点预览属跨执行者的罕见交叠，本批不纳入，登记 backlog（计划 §7 第 8 项）。
- **索引漂移未根治**（D5）：不禁用增删帧；删中间镜后的镜号漂移靠 Task 3 的「帧已消失立即收口」兜，根治需稳定帧 ID。
- **批量撞帧**：入口已存在的冲突立即 409；入口检查之后、派发之前才启动的画面重生仍由 `_one` 跳过、走既有 5 分钟无进展兜底——措辞不升级。
- 未部署、未调用付费 API：全部走 Provider 桩与临时目录；计划 §5 部署后真实验收未执行。本 PR 只发 Gateway 即生效（前端零改动）。
