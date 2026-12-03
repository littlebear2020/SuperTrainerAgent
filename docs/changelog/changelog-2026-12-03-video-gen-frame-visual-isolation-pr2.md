# Video-gen 预览写回安全与同帧画面互斥（PR2/3）

> **状态**：已执行（2026-12-03；PR 号与合入 commit 见计划 `docs/plans/2026-12-03-video-gen-frame-visual-isolation-plan.md` 状态头回填；未部署，未调用付费 API）。计划 Task 3A/3B/3C（§3 PR2；决策 D3/D4/D6/D8 见 §2.2）；执行基线 = PR1 合入 `0ba5209d`。
> **TL;DR**：`/preview` 以固定文件名原地覆盖拆帧共享文件、成功后无条件写回视觉三字段、读盘在取得并发闸之前——迟到预览覆盖同帧的上传替换/改写结果，排队期间按旧提示词生成；且 `/preview` 与 `/regenerate` 各查各的在途表，同帧画面预览与画面重生可同时在途。本批：预览落 `img_NNNN_<uuid4>` 操作专属路径并在提交点复核指纹（输入五字段 + 视觉三字段，不一致即让位落 error 终态）、读盘移到并发闸之后并重跑守卫、路由级双向互斥 + `/preview-all` 入口 409、前端同步 409 即时释放 pending、草稿页缩略图版本并入本地路径。影响 backend `service.py`/`routers/video_gen.py`/两处 docstring 与 frontend `hooks.ts`/`video-gen-storyboard.tsx`/`visual-version.ts`；不改 Provider、Worker、config、上传/音频/任务级渲染端点、`previewAll.ts`、数据库。

## 根因与修法

- **固定文件名原地覆盖**（D3）：`_generate_frame_preview` 本地化到 `visuals/img_NNNN.png`，拆帧继承共享该文件的兄弟帧一并换图。现每次预览用 `uuid4().hex` 作 `asset_tag`，落 `img_NNNN_<32hex>.png`；提交后 `_delete_unreferenced_ai_visual` 按全帧引用清理旧文件（兄弟帧仍引用则保留；用户上传/embedded 不删）。全量渲染不传 tag 的固定命名不动。
- **迟到写回**（D6 提交点复核）：取得并发闸后对重读的原始帧 dict 取「提交指纹」（生成输入：`image_prompt`/`visual_source`/`graphic_spec`/`visible_characters`/`visible_props`；视觉三字段：`visual_url`/`local_visual_path`/`visual_type`，全部 `.get()` 取值、`sort_keys` 序列化比较），提交时在 `_update_storyboard` 写锁内用盘面现值重算：输入组不同 → 让位原因 `input`，只有视觉组不同 → `visual`（两组都不同按 `input`）。让位 = 不写任何字段、删刚本地化的文件、抛 `PreviewSupersededError(RuntimeError)`，由既有 `_preview_frame_bg` / `_preview_all_bg._one` 的 except 经 `_write_preview_error` 落 `preview_state=error`，文案二选一：`画面描述或生成设置已修改，本次预览未应用` / `画面已被其他操作更新，本次预览未应用`。读盘之后帧被删（提交时无帧可写）按 `input` 让位。
- **排队期间读到旧输入**：`storyboard.json` 读盘与帧级引用/提示词计算整体移入 `async with _get_preview_sem(...)` 临界区（纯本地同步计算，不增加对 Provider 的持锁时长）；取得闸后重跑两道守卫（帧存在 / 当前 `image_prompt` 非空 / 非用户上传素材）——只重跑上传守卫不够，排队期间描述可能被 PUT 清空，否则会以空提示词调用付费 Provider。校验不过按既有不可预览错误落 `preview_error`。
- **同帧画面互斥**（D4）：路由新增 `_regen_visual_inflight: set[(task_id, frame_index)]`，只登记路由派发的 `mode ∈ {all, visual_only}`；`audio_only` 与批量配音（`regenerate_all_audio` 把全部帧登记进 `_regen_inflight`）不写入。单帧 preview：`_preview_inflight` 命中 → `already_running`（原样）；画面集合命中 → 409 `该镜正在重新生成画面，请等待完成后再生成预览图`。regenerate：`_regen_inflight.setdefault` 占位成功后的同一同步段内，画面模式且 `_preview_inflight` 命中 → 摘占位（等待占位者改走正常路径）并 409 `该镜正在生成预览图，请等待完成后再重新生成`，否则 `_regen_visual_inflight.add`；`except BaseException` 与 bg `finally` 均在摘占位的同一同步段 `discard`。每组「检查冲突 + 写入自有登记」之间无 `await`。
- **批量入口 409**（D8）：`/preview-all` 算出 `pending` 后、登记 `_preview_all_running` 前同步检查——任一待生成帧在画面集合里，整个请求 409 `第 {镜号列表} 镜正在重新生成画面，请等待完成后再批量生成预览`（1 基、升序、`、` 分隔），不启动循环；只认画面集合。入口检查之后、`_one` 派发前才启动的画面重生，由 `_one` 重查跳过（不调 Provider、不写 `preview_error`）。前端零改动（`usePreviewAll.onError` 已直接 toast 后端 detail）。**措辞边界**：入口已存在的冲突立即 409；入口检查之后、派发之前才启动的画面重生仍可能走 5 分钟无进展兜底（只在跨页面操作时出现，计划风险表已知边界）——不是「批量撞车不再白等」。
- **前端同步冲突释放**：`usePreviewFrame` opts 增加 `onSyncError?: (index) => void`（与 `useRegenerateFrame` 同构），`onError` 调用并 `invalidateQueries([STORYBOARD_KEY, taskId])`；草稿页传入解除跟踪函数（删 `previewStartedAtRef`/`previewBaselineRef`、`releasePreview(i)`、invalidate 回读被 `onMutate` 乐观清掉的 `preview_state`/`preview_error`，不在本地回写旧状态）。`already_running`（202）、数据驱动释放、批量计数与轮询、5 分钟超时兜底不变，不新增自动重试。
- **草稿页缩略图版本**：`visualUrlVersion(url, uploadTick, localVisualPath?)` 增加可选第三参，有本地路径时并入版本尾段（同 URL 新本地路径 → 版本变 → 重取；同路径 → 稳定）；调用点传 `frame.local_visual_path`；`visual-version.ts` 与 `video-gen-storyboard.tsx` 两处「同名文件被覆盖且 local_visual_path 保持」的过期描述已改写。
- **docstring 同步**：`_delete_unreferenced_ai_visual`（preview/regen 共用）、`_cleanup_regen_orphans` / `tagged_visual_name` / `_localize_image`（comment-only，操作专属路径与孤儿清理由单镜重生与单帧预览共用）；`_regenerate_frame_bg` 异常分支两处「复用镜更新/写回」过期注释改为真实剩余阶段。
- **孤儿口径**：预览写回失败的孤儿与重生孤儿同口径，由该帧下次重生起点与放弃清理；预览起点不新增清理调用（避免进程数 >1 的误配下删掉他进程在途素材）。预览产物因此进入 `_cleanup_regen_orphans` 的 `img_NNNN_*` 通配范围，与放弃之间存在「本地化后、写回前被删」的窄窗口，兜底是 visual 路由本地缺失时回落 URL。

## 保证边界（原样，不加码）

预览结果不得覆盖「预览读盘之后、提交之前，目标帧的生成输入或视觉三字段已被改写并落盘」的状态；被丢弃的预览落明确终态（`preview_state=error` + 用户可读文案），不让前端等到 5 分钟超时。该保证**不**覆盖：提交之后的锁外整文件写回（任务级渲染收尾、QC 降级，见计划 §7）、他进程写入、任务级输入（角色三视图/道具表/锚图/风格来源/版式卡）变化。inflight 三结构与 storyboard 写锁都只在单 Gateway 进程下成立（部署侧 `GATEWAY_WORKERS=1` 已确认；调大即同时失效）。互斥只作用于同一 `(task_id, frame_index)` 的画面预览与画面模式重生，`preview_all_concurrency` 的并发语义不变，`audio_only` 与批量配音不进画面互斥集；不用 `regen_state` 推断模式。上传替换端点本批禁改。

## 执行记录与决策

- `test_video_gen_preview_state.py` 的 `_localize_image` 桩只收 3 个位置参数，预览改传 `asset_tag=` 后 TypeError 落 error——放宽桩签名收 `**kwargs`（harness 问题，非契约变化；计划只把它列为回归文件）。
- 提交点复核对「读盘之后、提交之前帧被删」按 `input` 让位（计划未写明该窗口）：无帧可写，`_write_preview_error` 对不存在的帧是空操作。
- 冲突矩阵用真实路由 + Event 挂起 Provider/bg；`audio_only` 在途走真实路由 + 挂起 `tts.synthesize`；批量配音在途用与 `regenerate_all_audio` 入口同形的手工 `_regen_inflight` 登记模拟（驱动真实批量 bg 需整条音频管线）。派发前重查用例在 `preview_all_frames` 返回后、bg 运行前登记画面重生，确定性复现窄竞态。
- 前端 dom 测试保留真实 `usePreviewFrame`（部分 mock hooks 模块）+ `api.previewFrame` 桩为 409 detail 拒绝，toast/invalidate/onSyncError 接线在真实 hook 里被测；真实 `STORYBOARD_KEY` 是 `"videoStoryboard"`（先例 harness 整模块 mock 时自造的是 `"video-storyboard"`），草稿页帧卡的预览按钮文案是「重新生成」。源码级调用点守卫改为抹空白与折行尾逗号后匹配（prettier 折行会绕过裸字面量）。
- Task 5A（Remotion 静帧自动刷新）按用户确认裁掉不做，与本 PR 无关，此处记一笔以便 PR3 对账。
- **`frontend/src/core/video-gen/api.ts` 触达**（计划 PR2 allow 未列）：OCR 第 1 轮 medium 指出 `previewFrame` 抛无 status 的 `Error`，hook 无法区分同步 4xx 与网络/5xx 失败；修法需要它抛 `VideoApiError(detail, status)`（同文件既有错误类，`Error` 子类，message 不变）。同模块相邻文件、非 ban 路径、1 行改动；按「评审发现成立即修」处理，在此登记以备对账。

## 评审轮次（CI OCR）

- OCR 第 1 轮（run 47132749773）4 条：**medium**（成立，已修 commit `1bf6314f`）——`usePreviewFrame.onError` 对所有失败都调 `onSyncError` 释放 pending，但 `previewFrame` 抛无 status 的 `Error`，分不清「同步 4xx（服务端未启动）」与「网络层失败 / 5xx（可能已 create_task 启动）」；后者释放会让 `previewPending` 归零停轮询、真实出图不被结案 → `previewFrame` 改抛 `VideoApiError`，hook 只对 4xx 释放，网络失败保留原有数据驱动 / 5 分钟兜底（新增 dom 用例：`TypeError` 失败后 spinner 仍在）。**low ×3**：① 组件侧 `untrackPreview` 与 hook `onError` 对同一 query 重复 invalidate → 去掉组件侧，由 hook 统一回读（与 `useRegenerateFrame` 同构）——已修；② 「删起始时间/基线 + 释放」三连在 release effect 内重复三次又新增第四份 → 抽 `settlePreview` 收口——已修；③ 建议在取提交指纹前补 `frame is None` 守卫——**婉拒**：闸内 raw 读盘、两道守卫、取指纹全是同步调用，协程内没有让出点（asyncio 只在 await 处切换），单进程下不存在「读盘之间帧被删」的窗口；他进程写入本就在保证边界之外，加守卫等于为范围外场景写无法在本进程内触达的代码。`useRegenerateFrame.onSyncError` 的同型问题按范围不扩改（它自 2026-11-30 PR3 起即如此，本批只动预览）。
- OCR 第 2 轮（run 47135973926）2 条 low：① 让位文案经 `_write_preview_error` 落盘时带 `PreviewSupersededError: ` 类名前缀、前端原样展示——成立，已修 commit `18fc5de8`：该异常只写 `str(exc)`（文案本身是完整用户可读句子），其余异常沿用「类名: 原文」；让位用例断言收紧为精确匹配（修前 RED `4 failed`）。② 建议 `_one` 在窄竞态跳过帧时写一条 `preview_error` 终态——**婉拒**：其前提「重生成功提交时本就会清掉旧 preview_error」不成立（`_make_on_frame_done` 的 updater 只写四个视觉字段，不清 `preview_error`），写了会让重生成功后的有图帧留下「上次预览失败」红点——这正是计划 D8 明确拒绝「后端写跳过终态」的原因；窄竞态只在跨页面操作出现，走既有 5 分钟无进展兜底为计划风险表已接受边界。

## 部署顺序（默认不部署）

PR2 先发布前端、再发布 Gateway：新 Gateway 对同帧画面重生在途的预览返回同步 409，旧前端收到 409 只 toast、pending 要等 5 分钟超时才释放；已打开的旧标签页仍跑旧 JS，刷新页面即恢复。草稿页缩略图版本一项无顺序约束（旧后端路径不变 → 行为同今天；旧前端遇新后端 → 仅同 URL 情形维持现状）。Worker 无需因本批重建。

## 验收记录

- `cd backend && uv run pytest tests/test_frame_preview_writeback_isolation.py -q`（旧实现）→ `12 failed`：目标落 `visuals/img_0000.png`（固定名）、迟到预览覆盖上传结果/锁外整文件写回/改输入帧、排队期间按旧/空提示词调 Provider、为已删帧生成
- `cd backend && uv run pytest tests/test_frame_visual_operation_conflicts.py -q`（旧实现）→ `6 failed, 1 passed`：4× `DID NOT RAISE HTTPException`（preview⇄visual regen 双向 + `/preview-all`×2）、派发前重查 `ImportError: cannot import name '_regen_visual_inflight'`、去重对照 `set() == {('vc_conc', 3)}`；audio_only/批量配音对照改前即绿
- `cd frontend && pnpm exec vitest run tests/unit/components/workspace/video-gen/preview-sync-409-release.dom.test.tsx`（旧实现）→ `AssertionError: expected 1 to be +0`（409 后 spinner 仍在：pending 未释放）；`visual-version.test.ts` → `2 failed`（同 URL 不同本地路径版本相同；调用点未传路径）
- 修后：`tests/test_frame_preview_writeback_isolation.py` → `12 passed`；十文件回归（含 `test_frame_regenerate.py` 固定名断言改前缀匹配、`test_ai_image_localize.py`、`test_regen_inherits_preview.py`、`test_preview_*`、`test_video_gen_preview_*`）→ `80 passed`；`tests/test_frame_visual_operation_conflicts.py` → `7 passed`；八文件回归（`test_preview_async_endpoint.py`/`test_preview_all_endpoint.py`/`test_video_gen_preview_concurrency.py`/`test_video_gen_preview_state.py`/`test_video_gen_status_gates.py`/`test_frame_regenerate*.py`）→ `118 passed`；PR1 套件 → `74 passed`
- 前端定向 `vitest run`（`preview-sync-409-release.dom` / `usePreviewTracker` / `previewAll` / `visual-version` / `legacy-preview-backend-wiring.dom` / `storyboard-no-auto-preview.dom`）→ `6 files, 40 passed`；`pnpm typecheck` → 无错误
- 评审修复后（`1bf6314f`）：`preview-sync-409-release.dom.test.tsx` 新增「网络层失败（`TypeError`）→ pending 保留、按钮仍禁用」用例（修前 RED：`expected +0 to be 1`）→ `2 passed`；前端定向 5 文件 → `35 passed`；`tests/unit/core/video-gen` → `35 files, 312 passed`；`cd frontend && pnpm check` → `0 errors`（120 warnings，均存量）；`pnpm test` → `Test Files 325 passed, Tests 2581 passed`（backend 未动，不重跑）
- 变异验证（每个变异点各自 RED，`git checkout --` 还原后 GREEN）：(a) 预览恢复 `asset_tag=None` → Task 3A Step 1 组 `4 failed`；(b) 移除提交点复核（`if False and now != fingerprint`）→ 四个让位用例 `4 failed`；(c) 读盘移回排队之前 → `test_queued_preview_uses_prompt_changed_while_queued` 红（`1 failed, 3 passed`——其余三例由闸内重跑的守卫独立兜住）；(d) 同时移除单帧双向互斥与 `/preview-all` 入口 409 及 `_one` 重查 → `5 failed, 2 passed`；(e) 版本去掉本地路径 → `1 failed | 5 passed`。还原后 `test_frame_preview_writeback_isolation.py` + `test_frame_visual_operation_conflicts.py` → `19 passed`，`visual-version.test.ts` → `6 passed`
- `cd backend && uv run pytest tests/ -q`（全量，后台 514s，`85c53171`）→ `11112 passed, 105 skipped, 555 warnings`；第 2 轮评审修复后（`18fc5de8`，后台 443s）→ `11112 passed, 105 skipped, 554 warnings`
- `cd frontend && pnpm check` → `0 errors`（122 warnings 均为存量；本批文件的 warning 已清）；`pnpm test` → `Test Files 325 passed, Tests 2580 passed`
- `pre-commit run --files <改动文件>`（本机未装 hooks，手动）→ `ruff lint / ruff format / eslint / prettier / gitleaks 全 Passed`
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过`
- 未验证边界：全部走 Provider/TTS 桩与临时任务目录，未调用真实 Provider、未部署；计划 §5 部署后真实验收未执行；提交之后的锁外整文件写回、他进程写入、任务级输入变化不在保证范围；批量入口检查之后派发之前才启动的重生仍走 5 分钟无进展兜底；本 PR 改了 `frontend/`，全量 Playwright 由 PR 侧 CI 执行。
