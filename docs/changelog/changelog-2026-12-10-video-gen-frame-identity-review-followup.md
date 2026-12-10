# Video-gen 帧身份复核跟进批：Trae 评估逐条核实与修复

> **状态**：已执行（2026-12-10；来源：Trae 对 2026-12-09 帧身份复核批 PR #115–#117 + 收尾 `66d324d9` 的代码评估；分支 `frame-review-followup` → PR #118 → main（rebase 合入 `ed5b8872`）；未部署、未调用付费 API、未跑 live）。
> **TL;DR**：详情页的批量配音在途标志改读随分镜轮询的实时字段（M9 遗漏的详情页半）；重排遇到分组帧下标里的非整数脏数据不再 500；缺 / 不可解析时间戳的滞留 running 不再永久锁死 PUT 与上传替换；其余 25 个非付费写操作 mutation 统一 `networkMode: "always"`（离线当场发、失败可见、恢复联网不补发）。M-2 补注释说明两处守卫口径；L-1 / L-2 / L-4 与核实中发现的两个同类缺口登记 backlog。
> **关键决策**：守卫侧新增「可证在途」判定（running 且时间戳可解析且未过 10 分钟折算线），GET 折算与 `owns_round` 的口径不动（向后兼容旧数据）；重生画面描述端点缺锁内复核（TOCTOU）不在本批改、登记 backlog；L-3 按用户选择扩到 video-gen 全部写操作，实际 25 个（评估清单的 24 个之外还有 `useUpdateStory`）。
> **影响面**：frontend `video-gen-detail.tsx`、`hooks.ts` + 4 个测试文件；backend `routers/video_gen.py`、`video_gen/frame_ops.py`、`video_gen/frame_rounds.py` + 3 个测试文件；`docs/findings-backlog.md`（追加 6 行）、`docs/plans/2026-12-08-video-gen-frame-op-identity-plan.md`（追加 1 行）；`config_version` 未碰；worker、镜像、skills 一行未动。

## 逐条核实结论

| 项 | 核实结论 | 处置 |
|---|---|---|
| M-1 详情页批量配音标志 | 成立。`useVideoTask` 在 ready 态不轮询（`videoTaskRefetchInterval` 只在 composing / recompose 宽限内），payload 冻结；GET storyboard 已合并实时 `audio_regen_running`（PR1），详情页没读它 | 已修（`f5eed7bb`） |
| M-2 两处守卫口径 | 成立但都安全：PUT 帧读盘面（锁内，覆盖多进程 / 他标签页），重生画面描述读进程内注册表（要在付费 LLM 之前就拒）。核实中发现重生描述端点只有入口守卫、没有锁内复核 | 补注释；TOCTOU 登记 backlog，不改 |
| M-3 缺时间戳的 running | 成立，暴露面窄（只有 2026-09-12 之前的旧数据 / 脏数据；`_set_regen_state` 写 running 必同时写时间戳）。上传替换守卫用同一谓词、同样锁死 | 已修（`5b15a1a3`），PUT 与上传两处 |
| M-4 重排 + 非整数下标 | 成立，且不限于 `from == to`：任何重排遇到非整数项都在 `moved_index` 里 TypeError → 500 | 已修（`2daf5339`） |
| L-1 `from == to` | 成立（`insert_pos = to - 1`）；前端两个拖拽入口与上下移按钮都拦同位，只有直接调 API / 过期页面发得出 | 不改，登记 backlog（产品口径） |
| L-2 E2E mock 三缺口 | 成立，与 PR #117 评审第 1 轮的 3 条 medium 是同一批 | 不改，登记 backlog |
| L-3 其余写操作离线暂停 | 成立。实际 25 个（不是 24：`useUpdateStory` 也在内） | 已修（`ce8a2d37`），按用户选择扩到 video-gen 全部写操作 |
| L-4 进程内卡死 bg 不折 error | 成立，是 M7 的设计取舍（不把在途帧误报成失败） | 不改，登记 backlog |
| L-5 A4「已修」清单没提详情页 M9 | 成立；A4 那行是 2026-12-09 批的记录，M9 两半都没提 | 不改历史行，在该计划末尾追加「2026-12-10 复核跟进批」一行 |

## 做法

**M-1 详情页批量配音标志（frontend）**

- `video-gen-detail.tsx`：`batchAudioRunning` 从 `task?.payload?.audio_regen_running` 改为 `storyboard?.audio_regen_running`，声明移到 `useStoryboardWithAudioPolling` 之后；轮询条件第 2 项改读 `qc.getQueryData<StoryboardData>([STORYBOARD_KEY, taskId])?.audio_regen_running`（React Query 在 render 期同步求值 `refetchInterval`，thunk 读后声明的 const 会 TDZ 炸页——PR3 Task 3.3 在课程分镜页踩过同一个坑）。
- 修前症状：payload 冻结为 true → 批量结束后「上传替换」与 D11 接回腿长期失效（直到窗口聚焦 / 刷新）；冻结为 false → 批量在途时逐帧弹「配音已更新」。
- 测试：`regen-op-protocol.dom.test.tsx`（S11 两条改用 storyboard 级标志；新增「payload 冻结 true、storyboard 实时 false → 逐帧 running 照常接回并提示」）、`detail-frame-panel-key.dom.test.tsx`（新增两条：冻结 true + 实时 false → 上传替换可点；冻结 false + 实时 true → 禁用）。

**M-4 重排脏数据（backend）**

- `frame_ops.remap_frame_indices_after_reorder`：整数项按实际位移重映射后排序，非整数项原样保留、不参与比较与排序（与 `remap_shot_table_after_reorder` 的 int 守卫同口径）；router 的分组重映射改用它。
- 修前：任何重排遇到非整数 `frame_indices` 项（str / None）都在 `moved_index` 的 `insert_pos <= old_idx < cur` 里 TypeError → 500，updater 抛异常不写盘。旧 `_adjust_index` 只在 `from == to` 时返回恒等，所以「`from == to` 才 500」偏窄。

**M-3 + M-2 守卫（backend）**

- `frame_rounds.frame_state_blocks_edit`：running **且**时间戳可解析**且**未过 10 分钟折算线才算在途；`_frame_state_is_stale` 拆出 `_running_since` 共用解析，口径不变（GET 折算、`owns_round`、POST 入口落盘重置都不动）。
- PUT 帧与上传替换两处守卫改用新判定：缺 / 不可解析时间戳的滞留 running 不再 409。修前这类帧 GET 侧按向后兼容不折算（UI 一直显示「生成中」），PUT / 上传又每次 409 → 永久锁死，只能点「重新生成」。
- M-2：PUT 帧（读盘面）与重生画面描述（读进程内注册表）两处补注释，说明是有意分工，并记下重生描述端点缺锁内复核的已知缺口。

**L-3 离线语义（frontend）**

- `hooks.ts` 其余 25 个 mutation 各加 `networkMode: "always"`，文件头写明离线语义与防遗漏的测试。
- 新增 `tests/unit/core/video-gen/mutation-network-mode.test.ts`（源码文本锁：所有 `return useMutation({` 的 hook 都带 `networkMode: "always"`，含「切块没漏掉任何 useMutation 调用」自检）；`hooks-network-mode.dom.test.tsx` 新增两条行为用例：`useDeleteFrame` 离线当场发、失败提示、恢复联网不补发（非幂等删除不得静默执行）；`useUpdateStoryboardFrame` 离线的乐观更新当场回滚并提示。

## RED 清单

| 项 | 命令 | RED | GREEN |
|---|---|---|---|
| M-1 | `pnpm exec vitest run tests/unit/components/workspace/video-gen/regen-op-protocol.dom.test.tsx tests/unit/components/workspace/video-gen/detail-frame-panel-key.dom.test.tsx` | `4 failed / 33 passed` | `37 passed` |
| M-4 | `.venv/bin/python -m pytest tests/test_video_gen_service.py::test_remap_frame_indices_after_reorder_keeps_non_int_entries tests/test_frame_id_addressing.py::test_reorder_with_non_int_group_index_returns_200 -q` | `2 failed`（ImportError；`TypeError: '<=' not supported between instances of 'int' and 'str'`） | `2 passed`；`test_frame_id_addressing.py` + `test_frame_ops_extraction.py` `30 passed` |
| M-3 | `.venv/bin/python -m pytest tests/test_frame_input_edit_guards.py -q` | `3 failed / 6 passed`（`assert 409 == 200`） | `9 passed`；与 `test_frame_id_addressing.py` 合跑 `33 passed` |
| L-3 | `pnpm exec vitest run tests/unit/core/video-gen/mutation-network-mode.test.ts src/core/video-gen/hooks-network-mode.dom.test.tsx` | `3 failed / 4 passed`（文本锁列出 25 个缺失 hook；两条行为用例 `expected to be called 1 times, but got 0 times`） | `7 passed` |

## 用户可感知变更

| 操作 | 修前 | 修后 |
|---|---|---|
| 详情页：批量重生配音结束后 | 「上传替换」与 D11 接回腿长期失效（task payload 冻结 true），直到窗口聚焦 / 刷新 | 随分镜轮询实时恢复 |
| 详情页：批量重生配音在途（页面在批量开始前已打开） | 逐帧弹「配音已更新」、帧条反复刷新（payload 冻结 false） | 不逐帧接回，由音频设置区的 watcher 统一反馈 |
| 重排：分组帧下标里有非整数脏数据 | 500（TypeError） | 200，整数项照常重映射，脏项原样保留 |
| 缺时间戳的滞留 running 帧：改旁白 / 提示词 / 上传替换 | 每次 409，永久锁死 | 放行 |
| 断网时点增删帧 / 重排 / 改帧 / 改配置 / 上传素材 / 删任务等非付费写操作 | 静默暂停、界面无失败提示，恢复联网后自动补发 | 当场发出，失败按各 hook 的 onError 提示，恢复联网不补发 |

## 验收记录

| 命令 | 实际输出关键行 |
|---|---|
| `cd backend && make test`（xdist 全量） | `12325 passed, 109 skipped, 634 warnings in 89.88s (0:01:29)`；`make test exit=0` |
| `cd frontend && pnpm check` | `✖ 119 problems (0 errors, 119 warnings)`；`All matched files use Prettier code style!`；`pnpm check exit=0` |
| `cd frontend && pnpm test` | `Test Files 341 passed (341)` / `Tests 2876 passed (2876)`；`pnpm test exit=0` |
| `make check`（根：ruff + eslint/tsc/prettier/knip/i18n + docs convention） | `All matched files use Prettier code style!`；`i18n key 存活检测通过：950 个叶子全活`；`OK 仓库治理约定全过`；`make check exit=0` |
| `python3 scripts/check_docs_convention.py` | `OK 仓库治理约定全过（…）`；exit=0 |
| `pnpm exec playwright test video --reporter=line`（第 1 轮全量） | `1 failed / 72 passed (1.1m)`；失败项 = `video-gen-frame-visual-isolation.spec.ts:243` 等「帧 13 画面已更新」15s 超时（PR #117 收尾记录的同一已知偶发） |
| `pnpm exec playwright test video-gen-frame-visual-isolation --reporter=line`（同一份代码单跑） | `2 passed (10.7s)`；`playwright exit=0` |
| `pnpm exec playwright test video --reporter=line`（第 2 轮全量） | `73 passed (51.7s)`；`playwright exit=0` |
| pre-commit（每笔 commit 自动） | 4 笔均 Passed；L-3 那笔首次被 `eslint (frontend)` 自动改写测试文件（`Failed - files were modified by this hook`），重新暂存后再提交 Passed |

## AI 评审处置

- PR #118 第 1 轮：`Review complete: 0 finding(s) across 5 selected item(s)`（无 high / medium / low，无内联评论、无 review 提交）→ 无需修复轮。
- PR 侧 CI 7 项全绿（backend-unit-tests / e2e-tests / frontend-unit-tests / lint-frontend / perf-budgets / quick-checks / review）→ 按约定 `gh pr merge --rebase` 合入，合入 commit `ed5b8872`（2026-12-10 07:02 UTC）。

## 未验证边界

- **未部署、未跑 live / 付费调用**：四项修复都只在单测（pytest / vitest）与 e2e mock 下验证。
- **M-1 真实批量配音**：e2e mock 没有「批量配音在途 + 详情页」组合，真实后端 batch audio 下详情页的标志恢复未在浏览器实测。
- **L-3 离线语义**：jsdom + mock fetcher 下验证；真实断网 / 弱网未实测。
- **M-3 放宽的边界**：现在只有「running + 时间戳可解析 + 未过 10 分钟折算线」才挡编辑，时间戳写坏的在途帧会被放行；`_set_regen_state` 是唯一写者且总是同时写两者，只有旧数据 / 脏数据命中。
- **e2e 偶发**：`video-gen-frame-visual-isolation.spec.ts:243` 在满载全量跑时仍可能等「帧 13 画面已更新」15s 超时（本批第 1 轮复现，单跑与第 2 轮全量通过），与本批改动路径无关，未修。
- **M-4 同类缺口未修**：增删帧的分组重映射遇非整数脏数据仍会 500（见「已知遗留」）。

## 已知遗留（登记 `docs/findings-backlog.md`，本批不改）

- **L-1**：`from_index == to_index` 仍是一次真实位移（帧前移一位），前端发不出；是否改成 no-op 是产品口径。
- **L-2**：E2E mock 的批量登记没有逐帧推进 / 结束出口、任务级标记不清除；mock 没有 D4 预览 / 重生互斥 409；mock 的重排正例仍是 PR2 M1 之前的口径且缺 draft-only 与 `_structural_edit_blocked` 409。
- **L-3 剩余**：全站 `QueryClient` 没有 `defaultOptions.mutations.networkMode`，其它域的写操作离线仍会暂停、恢复联网后补发。
- **L-4**：M7 起 GET 折算跳过本进程在途帧，进程内卡死的 bg 不再折成 error（设计取舍）。
- **M-2 核实中发现**：`regenerate_prompt` 只在付费 LLM 之前查进程内注册表，写回的 `_prompt_updater` 没有锁内复核——LLM 调用期间同帧被别的请求发起重生时，新画面描述会落到在途帧上。
- **M-4 同类**：增删帧的分组重映射（`remap_scene_groups_after_insert/delete`）遇到非整数脏数据同样 TypeError → 500，本批只加固了重排。
