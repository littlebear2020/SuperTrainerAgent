# Video-gen 帧稳定身份 PR2：单帧预览 / 重生轮次协议

> **状态**：已执行（2026-12-08；执行计划 `docs/plans/pending/2026-12-08-video-gen-frame-op-identity-plan.md` Task 2；分支 `video-gen-frame-identity-pr2` → PR #101 → main，rebase 合入 `23e9981c`（2026-12-08T06:17:22Z）；未部署、未调用付费 API、未跑 live）。
> **TL;DR**：「这是哪一轮」从响应里的时间戳改成显式标识——`…/preview` 与 `…/regenerate` 接受 `Idempotency-Key`（= 本轮 `op_id`），写 running 的同一次落盘里给帧开一轮（`<通道>_op_id` / `<通道>_round`，重生另记 `regen_mode`）；202 响应带 `op_id` / `round`。同一个 key 重发返回 `replayed`、不开新轮、不调 Provider（修前会再开一轮、重复扣费）；别的 key 撞上在途轮次返回 `already_running`，并拿到那一轮的 op_id / round。
> **关键决策**：旧前端零改动——不带 key 照常受理、`started_at` 照旧；批量预览不写 running、在终态写入时开轮（登记时 `round` 为 null，D8）；终态守卫沿用 PR1b 评审后的口径（帧上记着**仍在途**的别的轮才不写，缺失继续）。
> **影响面**：新增 `frame_rounds.py` 与 `test_frame_op_protocol.py`（12 个用例函数 / 14 条用例）；改 `service.py`、`routers/video_gen.py`；13 个既有测试文件随签名迁移（只改桩的返回值与响应断言里的键，不删用例）；`backend/docs/VIDEO_GEN_NOTES.md` 新增一节。前端、worker、config 一行未动。

## 做法

**`frame_rounds.py`（新建）**

- `Channel = Literal["preview", "regen"]`；`RoundStart(started_at, round)`：一轮开成后的身份。
- `parse_idempotency_key(raw) -> str | None`：缺省返回 `None`（调用方生成 `uuid4().hex`）；不匹配 `^[A-Za-z0-9-]{1,64}$` 抛 `ValueError`，路由转 400 `Invalid Idempotency-Key`。空串算不合法——它不是「缺省」。
- `begin_round(frame, channel, op_id) -> int`：帧上 `<通道>_round = 旧值 + 1`、`<通道>_op_id = op_id`；旧数据没有 round（或不是正整数）从 1 起。
- `owns_round(frame, channel, op_id) -> bool`：终态写入守卫②。帧上记着**仍在途**（running、未过 10 分钟折算线）的别的轮 → `False`；op_id 缺失 → 继续；残留已结束的旧轮 op_id → 继续（PR1b 评审第 1 轮定下的口径，原 `_terminal_write_allowed` 迁到这里并更名）。
- `RUNNING_STATE_STALE_SECONDS` / `_frame_state_is_stale` 从 `service.py` 迁来（守卫要知道「帧上那一轮」是否仍在途），`service.py` re-export 给既有引用点。

**`service.py`**

- `_set_preview_state(…, *, op_id) -> RoundStart`、`_set_regen_state(…, *, op_id, mode=None) -> RoundStart`：`state == "running"` 时 `begin_round`（与状态同一次落盘），重生带了 `mode` 就一并写 `regen_mode`；终态只记本轮 op_id、沿用已开的 round。帧已不在盘上 → 不写，`RoundStart.round == 0`。
- `_generate_frame_preview(…, *, op_id, open_round_on_terminal=False)`、`_write_preview_error(…, *, op_id, open_round_on_terminal=False)`：批量预览传 `True`，在终态（done / error，含「空画面描述跳过」落的 error）写入的同一次落盘里开轮；单帧预览沿用写 running 时开的那一轮。
- `regenerate_all_audio`：逐帧写 running 时开轮并记 `regen_mode = "audio_only"`。`_regen_op_tag` 多一个 `mode=`（后台被直接调用、补写 running 的那条路径同样记 mode）。

**`routers/video_gen.py`**

- `InflightOp` 增加 `round: int | None`（批量预览 / 批量配音登记时还没开轮 → `None`）、`aliases: set[str]`（加入这一轮的 key，只在内存里、随条目摘除丢弃）、`mode: str | None`（`already_running` / `replayed` 响应带回）。占位 `_RegenStarting` 以 `RoundStart | None` 落定，`_join_inflight` 返回 `(条目, RoundStart | None)`。
- `preview_frame_visual` / `regenerate_frame` 新增请求头 `Idempotency-Key`，受理按计划 §3.4 六步：状态闸 → 解析 key（不合法 400）→ 读帧 id 快照并 `resolve_frame` → 遇上在途条目走 `_join_or_replay` → 没有条目但帧上记着这个 key 也判 `replayed` → 互斥检查、登记占位、过期重置、写 running 开轮、派发。重生入口的 stage 覆盖检查与视觉互斥照旧，排在重放判定之前。
- `_join_or_replay(entry, joined, disk_started_at, op_key, *, mode)`：key 等于条目的 op_id 或在 aliases 里 → `replayed`；别的 key 记进 aliases → `already_running`。两个入口共用。
- 响应：`started` 带 `op_id` / `round` / `started_at`（重生另带 `mode`）；`already_running` / `replayed` 带那一轮的 `op_id` / `round` / `started_at`。批量配音入口登记的条目带 `mode="audio_only"`。

## 与计划的偏差

① **RED 先在「脚手架」上跑**：只给两个路由接上 `Idempotency-Key` 头参数、不做任何协议逻辑。否则 10 条用例全部因 `TypeError: unexpected keyword argument` 失败，说明不了行为。脚手架上的失败落在行为上（见「RED 清单」），另做了一次「实现换回 `f947ec79`」的回放取证。

② **守卫②的归属与命名**：计划 Interfaces 写的是 `owns_round(frame, channel, op_id)`，实现时把 PR1b 的 `_terminal_write_allowed` 原样迁到 `frame_rounds.py` 并更名；`RUNNING_STATE_STALE_SECONDS` / `_frame_state_is_stale` 一并迁入（否则 `frame_rounds` 要反向依赖 `service`）。

③ **`InflightOp` 比计划多一个字段 `mode`**：计划只列了 `round` 与 `aliases`；§3.3 要求 `already_running` / `replayed` 的 `mode`「从条目或帧上的 `regen_mode` 读出」，条目上得有地方放。

④ **受理写 running 时帧恰好被删**：`RoundStart.round` 是 `int`（计划 Interfaces），没有开成轮时为 `0`；路由在响应里按「未开轮」回 `round: null`（§3.3 的 `int | null`）。行为与修前一致——仍返回 202 `started`、盘上什么都不写、后台不调 Provider；用一条用例如实钉住，没有改成 409（计划外的加固不做）。

⑤ **`_regen_op_tag` 多一个 `mode=`**：计划没列。后台被直接调用（未经路由）时它会补写 running——那是开轮的一次写入，不记 mode 的话帧上留着上一轮的 `regen_mode`。

⑥ **批量预览的「空画面描述跳过」也开轮**：计划写「批量预览不写 running，在终态写入时开轮」；跳过落的也是一次终态写入，不开的话帧上会出现「有 op_id、没有 round」的半截身份。

⑦ **多 2 条守卫用例**：`test_regen_replay_same_key_in_flight_and_after_completion`（重生通道的第 4、5 步——计划的重放用例只给了预览通道）、`test_preview_frame_deleted_during_acceptance_writes_nothing`（偏差 ④）。

⑧ **PR1b 的合入信息与评审第 2 轮处置在本批回填**（PR #100 已关闭，分支侧无法再推）；PR1b changelog 的评审第 2 轮 medium（重生链路内部落盘仍按 index）按计划 D4 婉拒，本批按承诺在 `VIDEO_GEN_NOTES.md` 写明 §1 不变量与这个前提。

## RED 清单

脚手架（仅接头参数）上 `cd backend && PYTHONPATH=. uv run pytest tests/test_frame_op_protocol.py -q -p no:cacheprovider --no-header -rf` → `12 failed, 1 warning in 0.77s`（10 个用例函数，其中一条参数化成 3 条）：

| 用例 | 脚手架上的失败表现 |
|---|---|
| `test_running_write_begins_round_with_idempotency_key` | `KeyError: 'op_id'`：202 响应没有本轮身份 |
| `test_replay_while_in_flight_returns_replayed_without_second_dispatch` | `assert 'already_running' == 'replayed'`：在途期间重发同一个 key 被当成「加入在途轮次」 |
| `test_replay_after_completion_does_not_start_new_round` | `assert 'started' == 'replayed'`：跑完后再发同一个 key 又开了一轮 |
| `test_join_returns_round_op_id_and_alias_replays` | `KeyError: 'op_id'`：加入在途轮次拿不到那一轮的身份 |
| `test_bulk_terminal_begins_round_and_click_joins_queued_frame` | `KeyError: 'round'` |
| `test_regen_round_writes_mode` | `KeyError: 'op_id'` |
| `test_batch_audio_join_returns_batch_op_id` | `KeyError: 'round'` |
| `test_invalid_idempotency_key_400[65 个字符 / 含 _ / 空串]` | `Failed: DID NOT RAISE HTTPException`：不合法的 key 被照单全收 |
| `test_legacy_request_without_key_still_works` | `KeyError: 'round'` |
| `test_fold_and_expire_keep_round_identity` | `KeyError: 'round'`：折算与过期重置两段本就通过（它们不动 op / round），红在新一轮的响应上 |

回放取证（两份实现换回 `f947ec79`——PR1b 合入后、PR2 之前——移走 `frame_rounds.py`、只保留头参数脚手架；跑完按字节还原，三份实现的 sha256 与门禁时一致）：`… pytest tests/test_frame_op_protocol.py -q -p no:cacheprovider --no-header -W ignore --tb=line -rfE` → `14 failed, 1 warning in 0.93s`。

| 用例 | 基准上的失败表现（`test_frame_op_protocol.py` 行号） |
|---|---|
| `test_running_write_begins_round_with_idempotency_key` | L119 `KeyError: 'op_id'` |
| `test_replay_while_in_flight_returns_replayed_without_second_dispatch` | L149 `{'started_at': '…', 'status': 'already_running'}` |
| `test_replay_after_completion_does_not_start_new_round` | L170 `{'started_at': '…', 'status': 'started'}` |
| `test_join_returns_round_op_id_and_alias_replays` | L192 `KeyError: 'op_id'` |
| `test_bulk_terminal_begins_round_and_click_joins_queued_frame` | L221 `KeyError: 'round'` |
| `test_preview_frame_deleted_during_acceptance_writes_nothing` | L254 `KeyError: 'op_id'` |
| `test_regen_round_writes_mode` | L280 `KeyError: 'op_id'` |
| `test_regen_replay_same_key_in_flight_and_after_completion` | L310 `KeyError: 'op_id'`（响应没有本轮身份，走不到重放判定） |
| `test_batch_audio_join_returns_batch_op_id` | L356 `KeyError: 'round'` |
| `test_invalid_idempotency_key_400[×3]` | L381 `Failed: DID NOT RAISE HTTPException` |
| `test_legacy_request_without_key_still_works` | L397 `KeyError: 'round'` |
| `test_fold_and_expire_keep_round_identity` | L431 `KeyError: 'round'` |

没有「基准上就通过」的用例：这一批每条都断言了响应里的 `op_id` / `round`（或重放行为），基准响应不带这两个键。

## GREEN

| 范围 | 命令 | 结果 |
|---|---|---|
| 计划 Step 3 的三个文件 | `PYTHONPATH=. uv run pytest tests/test_frame_op_protocol.py tests/test_preview_frame_identity.py tests/test_regen_frame_identity.py -q` | `28 passed`（补 2 条守卫后 补 2 条守卫后重跑 `30 passed`） |
| 新文件稳定性 | 同上，只跑 `test_frame_op_protocol.py` 连跑 5 遍 | 5 次都是 `14 passed`（在途 / 排队用例靠事件与登记点同步，不靠 sleep） |
| 受影响的既有用例 | `python3 /tmp/run_files_par.py "$PWD" 240 6 <42 个文件>`（grep 命中在途表、两个入口、状态写入函数的全部测试文件） | `OK FILES: 42` / `FAILED FILES: 0` / `HUNG: []` |
| 后端全量 | `cd backend && make test` | `11241 passed, 108 skipped, 566 warnings in 176.63s (0:02:56)`，exit 0（main `f947ec79` 为 11227 + 本批 14） |

## 既有用例迁移（只改桩的签名 / 返回值与响应断言里的键，不删用例）

| 迁移类型 | 文件 |
|---|---|
| `_generate_frame_preview` / `_write_preview_error` 的桩补 `open_round_on_terminal=False`（批量路径现在传这个参数；桩不收 → `TypeError` 被批量的 `except Exception` 吞掉，调用记录为空） | `test_preview_all_endpoint.py`（7 处：6 个生成桩 + 1 个错误写回桩）、`test_preview_accounting_context.py`、`test_preview_all_retry_settle.py` |
| `_set_preview_state` / `_set_regen_state` 的桩返回 `RoundStart(ts, 1)` 而不是时间戳字符串 | `test_preview_async_endpoint.py`、`test_preview_failed_recovery.py`、`test_video_gen_status_gates.py`、`test_remotion_course_api.py` |
| 202 响应的精确断言补 `op_id` / `round`（重生的 `already_running` 另补 `mode`） | `test_frame_regenerate.py`、`test_frame_regenerate_target_outcome.py`、`test_frame_visual_operation_conflicts.py`、`test_preview_async_endpoint.py`、`test_preview_failed_recovery.py`、`test_video_gen_status_gates.py` |

没有抓到实现回归：第一遍 19 条失败全部是上面三类（`AttributeError: 'str' object has no attribute 'round'`、桩不收新参数、响应多键），迁移后全绿。

## 变异记录（临时改坏 → 跑红 → 按变异前的字节还原；未进提交）

`python3 /tmp/mutate.py /tmp/pr2/mut-pr2.json`，每步断言锚点唯一。计划 Step 4 规定的三点全部 KILLED：

| # | 变异 | 结果 |
|---|---|---|
| M1 | 去掉第 4 步「key == 条目 op_id」的重放判定 | KILLED，2 条红：`test_replay_while_in_flight_returns_replayed_without_second_dispatch`、`test_regen_replay_same_key_in_flight_and_after_completion` |
| M3 / M4 | 去掉第 5 步重放判定（预览 / 重生） | KILLED：`test_replay_after_completion_does_not_start_new_round` / `test_regen_replay_same_key_in_flight_and_after_completion` |
| M5 | 批量预览终态不开轮 | KILLED，`test_bulk_terminal_begins_round_and_click_joins_queued_frame` |

自选 11 点：

| # | 变异 | 结果 |
|---|---|---|
| M2 | 第 4 步不把加入的 key 记进 aliases | KILLED，`test_join_returns_round_op_id_and_alias_replays` |
| M6 | `begin_round` 不递增（每轮都写 1） | KILLED，2 条红：`test_running_write_begins_round_with_idempotency_key`、`test_fold_and_expire_keep_round_identity` |
| M7 | `Idempotency-Key` 不校验 | KILLED，3 条红：`test_invalid_idempotency_key_400[×3]` |
| M8 | 受理时不采用客户端的 key（仍由服务端生成） | KILLED，6 条红 |
| M9 | 重生写 running 时不记 `regen_mode` | KILLED，2 条红 |
| M10 | 批量配音条目不带 `mode` | KILLED，`test_batch_audio_join_returns_batch_op_id` |
| M11 | `already_running` 不带那一轮的 round | KILLED，`test_join_returns_round_op_id_and_alias_replays` |
| M12 | 受理时帧已删：round 原样回 0 而不是 null | KILLED，`test_preview_frame_deleted_during_acceptance_writes_nothing` |
| M13 | 批量配音逐帧写 running 不记 `mode="audio_only"` | KILLED，`test_batch_audio_join_returns_batch_op_id` |
| M14 | 占位以 `RoundStart(started_at, 0)` 落定 | **SURVIVED（等价变异）**：占位结果里的 `round` 没有读者——等待方读的是条目上的 `round`，先到的请求在落定占位之前就已写好 |

## 验收记录

- RED（脚手架）→ `12 failed, 1 warning in 0.77s`
- GREEN（计划 Step 3 的三个文件）→ `28 passed, 1 warning in 0.88s`
- 迁移中 19 条失败的短回溯 → `AttributeError: 'str' object has no attribute 'round'`（7 条，桩返回字符串）、批量 5 条 `assert [] == [...]`（桩不收新参数）、精确断言 `Left contains 3 more items: {'mode': 'all', 'op_id': …, 'round': 1}`
- 迁移后定向 `python3 /tmp/run_files_par.py "$PWD" 240 6 <42 个文件>` → `OK FILES: 42` / `FAILED FILES: 0` / `HUNG: []`
- 变异 `python3 /tmp/mutate.py /tmp/pr2/mut-pr2.json` → `M1 … M14`：13 个 KILLED、`M14` SURVIVED（等价）
- `uv run ruff check tests/ app/gateway` → `All checks passed!`
- RED 回放（见「RED 清单」）→ `14 failed, 1 warning in 0.93s`；还原后 `routers/video_gen.py` / `service.py` / `frame_rounds.py` 的 sha256 与还原前逐项相同
- 后端全量 `cd backend && make test` → `11241 passed, 108 skipped, 566 warnings in 176.63s (0:02:56)`，exit 0
- `cd frontend && pnpm test` → `Test Files 332 passed (332)` / `Tests 2736 passed (2736)`，exit 0
- `cd frontend && E2E_PORT=3257 pnpm test:e2e` → `250 passed (2.8m)`、`3 skipped`，exit 0
- 根目录 `make check` → exit 0（backend ruff `All checks passed!`；frontend eslint `✖ 120 problems (0 errors, 120 warnings)`，warning 为存量；prettier `All matched files use Prettier code style!`；knip 通过；i18n `829 个叶子全活`；docs convention OK）
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`
- PR #101 第 1 轮（head `30e865b0`）：`gh pr checks 101` → `backend-unit-tests pass 3m43s` / `quick-checks pass 24s` / `review pass 1m41s`；`mergeStateStatus` → `CLEAN`；评审摘要 `Review complete: 0 finding(s) across 3 selected item(s)`，内联评论 0 条
- 合入 `GH_REPO=littlebear2020/SuperTrainerAgent gh pr merge 101 --rebase` → exit 0；`gh pr view 101 --json state,mergedAt,mergeCommit` → `state=MERGED mergedAt=2026-12-08T06:17:22Z mergeCommit=23e9981c`；`git diff --stat 30e865b0 origin/main` → 空（分支内容与合入后的 main 一致）；远程分支与 worktree 已清

## 旧前端套件（兼容判据）

PR2 不改前端；CI 对不改前端的 PR 不触发前端任务，在本分支上本地跑。前端目录与基准 `5522128e` 逐哈希相同（`git rev-parse HEAD:frontend 5522128e:frontend` → 都是 `b06784d21de462c3fcb688249d20f0a1810a247f`）。

- `cd frontend && pnpm test` → `Test Files 332 passed (332)` / `Tests 2736 passed (2736)`，exit 0
- `E2E_PORT=3257 pnpm test:e2e`（独跑，错开默认端口）→ `250 passed (2.8m)`、`3 skipped`，exit 0

与 PR1a、PR1b 的结果逐项相同。

协议层面的兼容由后端用例钉住：不带 `Idempotency-Key` 照常 202、`started_at` 非空、op_id 由服务端生成（`test_legacy_request_without_key_still_works`）；`already_running` 仍带 `started_at`（`test_join_returns_round_op_id_and_alias_replays`）；既有的去重用例（`test_preview_inflight_dedupe` 一类）只随响应多键更新断言。

## 未验证边界

- **未部署、未调用付费 API、未跑 live**。Provider 一律是桩并断言 `generate_image` 调用次数 / 重生桩的调用次数。
- **D7 的已知边界**：一个「加入他人在途轮次」的请求响应丢失，且那一轮在重试到达前已经结束 → 当作新请求开新轮。aliases 只在内存里；重试窗口约 7 秒、一轮生成十几秒以上。收尾批次登记 backlog。
- **在途登记仍是进程内结构**（`GATEWAY_WORKERS=1`）不变。
- **旧前端兼容的证据形态同 PR1a / PR1b**：前端套件 mock 了全部后端 API，证明的是「前端一行不改照常自洽」。
- **重生后台的内部逻辑仍按 index**（PR #100 评审第 2 轮 medium，按 D4 婉拒）：`VIDEO_GEN_NOTES.md` 已写明依据的不变量。

## 评审处置

**第 1 轮**（head `30e865b0`，CI 三项 pass：`backend-unit-tests` 3m43s / `quick-checks` 24s / `review` 1m41s；PR 状态 CLEAN）：`OpenCodeReview` → `Review complete: 0 finding(s) across 3 selected item(s)`，内联评论 0 条。没有发现、没有需要处置的项，合入的就是这个 head。

PR #101 的合入信息与本节随 PR3 的批次回填（PR 已关闭，分支侧无法再推）。
