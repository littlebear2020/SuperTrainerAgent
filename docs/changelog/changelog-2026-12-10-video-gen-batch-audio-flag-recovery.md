# Video-gen 批量配音在途标志的恢复（N-1）：轮询不再门在跟踪项上 + 自动 recompose 等标志转 false

> **状态**：已执行（2026-12-10；来源：Trae 对跟进批 PR #118 的第 2 轮评估——5 项修复全部确认无回归，剩 1 项残留 N-1 与 1 项上轮漏掉的真实缺口；分支 `batch-audio-flag-recovery` → PR #119 → main（rebase 合入 `0a32882c`，2026-12-10 07:57 UTC）；未部署、未调用付费 API、未跑 live）。
> **TL;DR**：详情页与课程分镜页的轮询条件去掉 `&& regenOpsRef.current.size > 0`——批量配音不是这两页的逐帧 op，标志单独维持轮询直到后端清掉它；音频设置区 watcher 在全帧结案后等 `audio_regen_running` 转 false 才发起自动 recompose（原先在后端 concat / LLM 分段 / 写 SRT 期间就发，必吃 409）。后端补一条特征化测试钉住「标志 true ⇒ recompose 409、后台结束才清标志摘登记」。
> **关键决策**：watcher 只在全成功路径上等标志（部分失败照旧立即收尾，它不发 recompose），12 分钟看门狗在等标志期间仍可达；不为此加客户端时间上限（残留标志会让两页持续 3s 轮询，登记 backlog）；后端顺序用特征化测试钉住，而不是只写进 changelog。
> **影响面**：frontend `video-gen-detail.tsx`、`remotion-course-storyboard.tsx`、`video-gen-detail-audio-settings.tsx` + 3 个测试文件；backend 1 个测试文件（无生产代码改动）；`docs/findings-backlog.md`（追加 1 行）、`docs/plans/2026-12-08-video-gen-frame-op-identity-plan.md`（追加 1 行）；`config_version` 未碰；worker、镜像、skills 一行未动。

## 逐条核实结论

| 项 | 核实结论 | 处置 |
|---|---|---|
| N-1 详情页 / 课程分镜页的「标志恢复」缺兜底 | 成立（读码逐条核对，见「根因」）。两页的轮询条件第 2 项都是 `cached?.audio_regen_running === true && regenOpsRef.current.size > 0`，而批量配音不是这两页的逐帧 op（`useRegenerateAllAudio` 只被 `AudioSettingsSection` 用），纯批量场景下 `regenOpsRef` 恒空 | 已修：两页各去掉 `&& regenOpsRef.current.size > 0` |
| 附带：音频设置区 watcher 在后台结束前就发起自动 recompose → 409 | 成立（读码 + 新增的后端特征化测试）。完成判定是「全帧 settled」，最后一帧 done 写进盘面时后端还在写回 / concat / LLM 分段 / 写 SRT，`_regen_inflight` 未释放 → `recompose_task` 守卫 409。不是这两批引入的（判定自 2026-09-28 F1 起如此），线上日志未查（未部署、无授权） | 已修：全成功路径等 `audio_regen_running` 转 false 再发 |
| Trae 建议 3：L-1 / L-2 / L-4 / M-2 TOCTOU / M-4 同类留在 backlog | 已在 2026-12-10 跟进批登记 `docs/findings-backlog.md` | 不动 |

## 根因

后端 `_regenerate_all_audio_bg`（`backend/app/gateway/routers/video_gen.py:4139-4171`）的顺序：

1. 置 `audio_regen_running = true`（payload）。
2. `svc.regenerate_all_audio`（`backend/app/gateway/video_gen/service.py:2239-2396`）：逐帧 `_set_regen_state` running → done / error（循环内）；**之后**才 `_update_storyboard` 写回 → `run_ffmpeg(_concat_audio)` → `_precompute_llm_chunks`（非 remotion 逐帧 LLM）→ `_write_storyboard_srt_v1` → payload `audio_ready` → 删 segments / manifest。
3. 内层 `finally` 清 `audio_regen_running`；外层 `finally` 摘 `_regen_inflight` 全部帧键（两者之间没有 await）。
4. `recompose_task` 的守卫（`routers/video_gen.py:2817-2820`）：`_regen_inflight` 里有该任务的键就 409「有帧正在重新生成，请等待完成后再重新合成」。

于是「全帧 settled」时标志必然仍为 true，而两页的轮询条件三项（本地 pending / 标志且有跟踪项 / 分镜里有 running 帧）全为 false → 停轮询，最后一次回读必然读到 true。此后只剩两条刷新路径：

- watcher 完成时 `setRegenWatch(null)` + 自动 recompose → `useRecomposeTask.onSuccess` 失效分镜——但那一刻 `_regen_inflight` 还握着全部帧，recompose 409 → `onError` 不失效；
- 窗口聚焦重取。

结果：`batchAudioRunning` 停在 true（「上传替换」禁用 + D11 接回腿关闭），直到切窗口 / 刷新。课程分镜页没有 watcher，只剩窗口聚焦一条路。

## 做法

**Fix A：两页轮询条件（frontend）**

- `video-gen-detail.tsx`、`remotion-course-storyboard.tsx`：第 2 项改为 `cached?.audio_regen_running === true`。
- 副作用核查：接回腿单独由 `!batchAudioRunning` 门住、跟踪项循环只遍历 `regenOpsRef`，多出来的轮询不会多弹任何 toast；原「超时后保留的跟踪项在批量配音进行中继续轮询」的口径是它的子集，不丢。

**Fix B：watcher 收尾（frontend）**

- `video-gen-detail-audio-settings.tsx`：收尾条件改为 `done + failed >= regenWatch.frames.length && (failed > 0 || storyboard.audio_regen_running !== true)`。
  - 部分失败照旧立即收尾（它不发 recompose，只提示去分镜页单独重生）。
  - 12 分钟看门狗在等标志期间仍可达（标志卡死时仍会超时提示，不会永远转圈）。
  - 旧后端不在 GET storyboard 合并该字段时 `undefined !== true`，行为同修前。

**后端特征化测试（无生产代码改动）**

- `test_t6d_batch_flag_true_keeps_recompose_409_until_bg_finishes`：用 barrier 把后台卡在 `svc.regenerate_all_audio` 里，断言标志 true 时 recompose 409、后台结束后登记全摘且标志已清。修前修后都过（特征化，不是 RED）；它钉住前端「等标志转 false 再发」所依赖的顺序——哪天把清标志提前到 concat / LLM 之前而不先摘登记，这条会红。

## RED 清单

| 项 | 命令 | RED | GREEN |
|---|---|---|---|
| Fix A + Fix B | `pnpm exec vitest run tests/unit/components/workspace/video-gen/regen-op-protocol.dom.test.tsx tests/unit/components/workspace/video-gen/remotion-course-storyboard.dom.test.tsx tests/unit/components/workspace/video-gen/audio-settings-section.dom.test.tsx` | `5 failed \| 88 passed`（详情页 S14 `expected 110 to be greater than 110`；详情页新 N-1 `expected 1 to be greater than 1`；课程分镜页既有用例与新 N-1 各 `expected false to be true`；watcher 在标志 true 时 `recomposeMut.mutate` 已被调用 1 次） | `93 passed (93)` |

两条既有用例原本钉住「标志 true 但无跟踪项 → 停轮询」，按新口径改成「继续轮询到标志转 false 后停」。

## 用户可感知变更

| 操作 | 修前 | 修后 |
|---|---|---|
| 详情页：批量重生配音跑完（页面一直开着） | 「上传替换」与 D11 接回腿锁死到切窗口 / 刷新 | 随轮询在后端清标志后自动恢复 |
| 课程分镜页：批量重生配音跑完 | 同上，且本页没有 watcher，只剩切窗口一条路 | 同上 |
| 音频设置区：「完成后自动重新合成」 | 后端还在 concat / LLM 分段 / 写 SRT 时就发 → 409「有帧正在重新生成，请等待完成后再重新合成」，成功提示与错误提示同时出现，分镜也不失效 | 等后端清标志后再发，合成正常启动 |

## 验收记录

| 命令 | 实际输出关键行 |
|---|---|
| `pnpm exec vitest run …/regen-op-protocol.dom.test.tsx …/remotion-course-storyboard.dom.test.tsx …/audio-settings-section.dom.test.tsx`（RED） | `Test Files 3 failed (3)` / `Tests 5 failed \| 88 passed (93)` |
| 同上（GREEN） | `Test Files 3 passed (3)` / `Tests 93 passed (93)` |
| `uv run --frozen --offline pytest tests/test_video_gen_edit_effectiveness.py -q -x -k "t6d"` | `2 passed, 32 deselected, 1 warning in 0.90s` |
| `cd backend && make test`（xdist 全量） | `12326 passed, 109 skipped, 634 warnings in 103.75s (0:01:43)`；exit=0 |
| `cd frontend && pnpm check` | `✖ 119 problems (0 errors, 119 warnings)`；`All matched files use Prettier code style!`；exit=0 |
| `cd frontend && pnpm test` | `Test Files 341 passed (341)` / `Tests 2879 passed (2879)`；exit=0 |
| `pre-commit run --files <7 个改动文件>` | 首轮 `prettier (frontend)` `Failed - files were modified by this hook`（改写 1 个测试文件的一处类型断言写法），重新暂存后 6 项全 Passed |
| `pnpm exec playwright test video --reporter=line` | `73 passed (54.9s)`；exit=0 |
| `make check`（根：ruff + eslint/tsc/prettier/knip/i18n + docs convention） | `✖ 119 problems (0 errors, 119 warnings)`；`All matched files use Prettier code style!`；`i18n key 存活检测通过：950 个叶子全活`；`OK 仓库治理约定全过`；`make check exit=0` |
| `python3 scripts/check_docs_convention.py` | `OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`；exit=0 |

## AI 评审处置

- PR #119 第 1 轮：`OpenCodeReview found 1 issue(s)`——1 条 `bug · low`（无内联评论、无 review 提交；low 被策略路由到汇总评论）：「放开标志门控后，残留标志会让本页无限轮询」。**成立但不修**：触发条件是进程在批量中途被杀且启动清理失败（正常路径的后台 `finally` 必清标志），根因是 GET 侧不折算残留标志；建议的「首见 true 起 12 分钟即停轮询」会把合法的长批量截断成标志冻结（正是 N-1 修掉的症状）。处置评论留在 PR #119，backlog 那一行补记客户端上限这个配套选项。
- PR 侧 CI 7 项全绿（backend-unit-tests / e2e-tests / frontend-unit-tests / lint-frontend / perf-budgets / quick-checks / review）→ 按约定 `gh pr merge --rebase` 合入，合入 commit `0a32882c`（2026-12-10 07:57 UTC）。

## 未验证边界

- **未部署、未跑 live / 付费调用**：两处修复只在单测（vitest）与 e2e mock 下验证；真实后端 batch audio 下详情页 / 课程分镜页的标志恢复仍未在浏览器实测（e2e mock 不置任务级标志，这条路径 e2e 覆盖不到）。
- **「自动 recompose 真在吃 409」**：结论来自读码 + 后端特征化测试，**线上日志未查**（未部署、无授权）。
- **残留标志**：进程在批量配音中途被杀、且重启时 `recover_audio_regen_flags` 清理失败的话，标志会一直停在 true，两页会持续 3s 轮询（修前是锁死到切窗口）。未加客户端时间上限，见「已知遗留」。
- **清标志与摘登记之间的理论窗口**：两者之间没有 await，但「客户端读到 false → 发 recompose → 请求到达」跨一次网络往返；若后台协程被饿死这么久仍可能 409（用户看到提示后可手动重试）。

## 已知遗留（登记 `docs/findings-backlog.md`，本批不改）

- GET storyboard 不折算残留的 `audio_regen_running`（只有启动清理清它）——本批让两页在标志为 true 时持续轮询，残留标志会让它们一直轮询下去。修法：GET 侧按后台任务是否仍在本进程存活来折算，或给标志加时间戳 + TTL。
- Trae 第 2 轮列出的其余项（L-1 / L-2 / L-4 / M-2 TOCTOU / M-4 同类）沿用 2026-12-10 跟进批的 backlog 登记，本批未动。
