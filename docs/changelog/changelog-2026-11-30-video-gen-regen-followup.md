# Video-gen 单镜重生计划合入后跟进：详情页「画面已更新」守卫失效、在途帧上传替换（2026-11-30）

> **状态**：已执行（2026-11-30；PR #74 https://github.com/littlebear2020/SuperTrainerAgent/pull/74、跟进 2 PR #75 https://github.com/littlebear2020/SuperTrainerAgent/pull/75；未部署，未调用付费 API）。来源：Trae 对 `3da5544e` 的审查反馈（1 个 P2 真实缺陷 + 2 个 P3 边界）与对 `506d92dd` 的 8 项复核（见「跟进 2」）；对应计划 `docs/plans/2026-11-29-video-gen-frame-regeneration-subtitle-repair-plan.md`（已执行，本批为合入后跟进，不另开 plan）。
> **TL;DR**：PR3 声称「未知模式轮次只认 visual_committed 翻转」的修复在详情页无效——释放 effect 先 `delete` 再 `get` 起始值（恒 undefined → 守卫恒真），且 `already_running` 的起始值在 onMutate 清缓存之后才读（必为 undefined）。本批：起始值先取后删；改为在首次从服务端看到该帧 running 时记录（覆盖 started / already_running）；新增详情页 dom 用例（起始 true → done 仍 true → 「重新生成完成」、不冒「画面已更新」）与 e2e 用例。顺带：`upload-visual` 对在途重生帧同步 409（与 dismiss 同口径，避免后置验收回滚覆盖上传引用），前端上传按钮随 `regenPending` 禁用；两条 P3 设计取舍登记 findings backlog。影响面 = `frontend/src/components/workspace/video-gen/{video-gen-detail,video-gen-frame-ops-panel,remotion-course-asset-area}.tsx`、`backend/app/gateway/routers/video_gen.py`（`upload_frame_visual` 一处状态门）、对应测试与 backlog；不改数据库、部署。

## 发现 1（P2）：详情页「本轮是否提交画面」守卫失效 — 已修

- 根因两处叠加：① `video-gen-detail.tsx` 释放 effect 里 `regenCommittedStartRef.current.delete(idx)` 在 `get(idx)` 之前执行，读到的永远是 `undefined`，`!== true` 恒成立 → 退化成只看 `f.visual_committed === true`；② `already_running` 的起始值在 `trackRegenAccepted` 里从缓存读，但 `trackRegen`（onMutate）已先经 `clearFrameRegenState` 把该帧的 `visual_committed` 清空 → 必为 `undefined`。
- 复现：某帧此前成功重生过画面（`visual_committed=true` 持久保留）→ 别处发起该帧「重生配音」或刷新后首见 running → 完成后误报「帧 N 画面已更新」、bump 缩略图版本、误清冲突高亮。
- 修复：释放 effect 先取 `committedStart` 再删；删除 `trackRegenAccepted` 里注定读到 undefined 的缓存读取，改由「首见 effect」在**首次从服务端看到该帧 running** 时记录 `visual_committed`（`started` / `already_running` 都走这条路；画面轮次此时服务端已写 false，audio_only 轮次原样保留）。
- 测试：新增 `tests/unit/components/workspace/video-gen/video-gen-detail-regen-release.dom.test.tsx`（真实 `usePreviewTracker`）：起始 true → done true → `toast.success("帧 1 重新生成完成")`、不出现「画面已更新」（修前 RED）；起始 false → done true → 「画面已更新」；迟到上一轮终态不结案。e2e 新增「首见 running 且起始 committed=true → 重新生成完成、帧条不刷新」。

## 发现 2（P3）：同一帧「重生画面 + 上传替换」并发 — 已收口

- `upload_frame_visual` 此前不检查 `_regen_inflight`：重生后置验收失败时 `_restore_frame_visual` 的回滚会把上传引用覆盖回重生前画面。→ 与 `dismiss_frame_regen` 同口径：在途帧同步 409「该镜正在重新生成，请等待完成后再操作」，不写文件、不改 storyboard（新增 `test_upload_visual_rejects_frame_in_regen_inflight`，修前 RED）。前端两处上传按钮随 `regenPending` 禁用（面板 dom 用例）。
- 未做：回滚前「磁盘仍是本次写入值」的比对——409 已关闭并发入口，不再扩大改动面。

## 发现 3（P3）：设计取舍 — 登记 backlog

- 旧任务某帧既无 `speech_duration` 又无 `duration` 时字幕升级按设计失败（需先重生成配音）；锁定字幕 SRT 为 CRLF 时 `_parse_srt` 判「无法完整解析」拒绝升级。两条已登记 `docs/findings-backlog.md`（2026-11-30）。

## 跟进 2（PR #75 https://github.com/littlebear2020/SuperTrainerAgent/pull/75）：Trae 对 `506d92dd` 的 8 项复核

> **TL;DR**：修 4 项（P3-1~P3-4，均 RED→GREEN），其余 4 项低风险边界登记 backlog；不再扩大范围。

- **P3-1 分镜页 already_running 的 committed 起始值取自过期缓存**（PR #74 只修了详情页）：`trackStoryboardRegen` 在 202 时从 `qc.getQueryData` 读 `visual_committed`，而本页只在有帧 running 时才轮询、缓存常过期。→ 与详情页同口径：起始值改在**首次从服务端看到该帧 running** 时记录（`seenRunning`），判据收紧为「起始明确 false → 终态 true」。Trae 的复现用例（他处 audio_only、残留 committed=true → 不得误报「画面已更新」）修前 RED；另补「缓存 true、服务端实为画面轮次 → 应提示画面已更新」。
- **P3-2 字幕升级失败文案被加「参数或配置错误：」前缀**：`SubtitleUpgradeError(ValueError)` 走 `to_user_message` 的 ValueError 兜底。→ 异常带 `user_facing = True` 时原文透传（框架通用、不改类层级；普通 ValueError 仍加前缀）；任务框架对 ValueError 本就不重试，行为不变。用例断言最终文案等于原文。
- **P3-3 批量重生配音期间上传被 409 且文案误导、按钮未禁用、changelog 未记录**：批量配音把全部帧登记进 `_regen_inflight`，PR #74 的 409 对配音轮次过宽。→ 保留拦截（不知道在途轮次的 mode，放开需要改 PR1 的在途登记结构，不在本批），但 409 文案按 `payload.audio_regen_running` 区分「正在重新生成配音」（+后端用例）；详情页把 `batchAudioRunning` 传给 `FrameOpsPanel`，上传按钮禁用并给原因（+面板 dom 用例）。**行为变更补记**：PR #74 起批量配音进行中上传替换由「成功」变为「409」。
- **P3-4 「只认明确翻转」的用例无效**：原用例在没有在途帧时直接给 done，释放 effect 早退、断言必然成立。→ harness 的 `FrameStrip`/`FrameOpsPanel` 桩改为记录 props，用例走真实路径：选中帧 → `onRegenStart`（登记 pending）→ `onRegenAccepted(already_running)` → 直接给 done + committed=true → 断言「重新生成完成」且不出现「画面已更新」。把判据改回旧写法该用例失败（已验证）。
- **P4-1 ~ P4-4 登记 backlog**（`docs/findings-backlog.md` 2026-11-30 四条）：无字幕任务也走字幕升级；Remotion 帧 `visual_source` 已清空时「重新生成」必败且无法自救；在途 running 帧被说成「上次重新生成失败」；批量配音跳过的帧无用户可见汇总。

## 评审轮次

- OCR 第 1 轮（run 46325408139，PR #74）：零内联、2 条 low，均采纳：模式未知的轮次只认「起始明确为 false → 终态 true」的翻转（轮次在两次轮询间走完、从未以 running 出现时起始未知 → 保守按未更新画面，宁少报不误报；+dom 用例）；素材区上传按钮在「点击 → 服务端写 running」窗口内同样禁用（与重生按钮同口径）。

- OCR 第 2 轮（run 46326693093）：1 条 medium——`upload_frame_visual` 的在途校验与写入之间有 await（读文件、写盘），期间同帧可被 `/regenerate` 启动并写 running，updater 随后覆盖路径、`pop` 掉刚写入的 running → 与 dismiss 同口径在 updater 内复核：该帧 `regen_state == "running"` 则不改，调用方 409 并删掉刚落盘的上传文件（盘上状态也能覆盖多进程下他进程发起的重生）；新增 `test_upload_visual_lock_recheck_when_regen_starts_mid_flight`（修前路由上 RED → GREEN）。1 条 low 婉拒：面板上传按钮未加 clickWindow——详情页在 onMutate（点击瞬间）即 `trackRegen` 登记 pending，`regenPending` 已覆盖该窗口。

- OCR 第 3 轮（run 46328604605）：1 条 high——第 2 轮修复里的 `dest.unlink` 在锁内复核失败时可能删掉分镜仍引用的旧画面（`dest` 固定为 `visuals/frame_NNN.ext`，png 换 png 同名时 `write_bytes` 已先覆盖旧文件，再 unlink 即悬空）→ 改为先写临时文件 `.frame_NNN.ext.upload`，锁内 updater 确认应用后再 rename 到 `dest`，409 只删临时文件；用例加强为「同名旧画面原样、无残留临时文件」（修前 RED → GREEN）。

- OCR 第 4 轮（run 46335009678）：1 条 medium + 2 条 low，均修复：锁内复核只看盘面 `running` 没折算失效状态——进程重启后 bg 丢失的帧会永久停在 running（GET 侧已折算 error 展示），上传替换本是它们的免费出口，却会被 409 堵死 → 复核复用 `_frame_state_is_stale`，失效的 running 视同非在途放行（+用例，修前 RED）；临时文件名改带 uuid 后缀 + `finally` 清理（同帧并发上传不共路径、updater 抛异常不留残留）；`applied` 区分「在途」与「分镜/帧已不存在」两种 409 文案（与 dismiss 同口径）。

## 验收记录

- 新 dom 用例 `video-gen-detail-regen-release.dom.test.tsx`（真实 `usePreviewTracker`）：修前「起始 true → done 仍 true」用例 `AssertionError: expected "vi.fn()" to be called with arguments: ['帧 1 重新生成完成']`（实际弹的是「画面已更新」）→ 修复后 4/4 通过（含「轮次在两次轮询间走完」用例）；`npx vitest run tests/unit/core/video-gen tests/unit/components/workspace/video-gen src/core/video-gen src/components/workspace/video-gen` → `Test Files 93 passed`、`Tests 668 passed`。
- 后端：`uv run pytest tests/test_frame_regenerate_target_outcome.py tests/test_e2e_recompose.py tests/test_frame_upload.py tests/test_preview_preserves_upload.py -q` → `87 passed`（`test_upload_visual_rejects_frame_in_regen_inflight` 修前 `DID NOT RAISE` → 修后通过）；全量 `cd backend && uv run pytest tests/ -q` → `10609 passed, 95 skipped, 458 warnings in 360.00s`；TOCTOU 修复后 → `10610 passed, 95 skipped, 457 warnings in 308.16s`；临时文件修复后 → `10610 passed, 95 skipped, 457 warnings in 469.38s`；第 4 轮修复后 → `10611 passed, 95 skipped, 457 warnings in 324.27s`。
- Playwright（复用 `.next` 构建、单 worker）：`video-gen-frame-regen.spec.ts` `22 passed`（含新增「首见 running 且起始 committed=true → 重新生成完成、帧条不刷新」）；`video-gen-edit-safety.spec.ts` + `video-gen-storyboard-edit.spec.ts` → `9 passed`。
- `cd frontend && pnpm check && pnpm test` → eslint `0 errors, 119 warnings`（均存量）、vitest `Test Files 308 passed`、`Tests 2229 passed`；`make check` → `All checks passed!`；`python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过`；`pre-commit run --files <改动文件>` → ruff / eslint / prettier / gitleaks / docs 全 Passed。

### 评审轮次（跟进 2）

- OCR 第 1 轮（run 46344887759）：9 条 = 2 medium + 7 low。修复 medium：① 分镜页「帧回到无状态 → 条目作废」分支会误删本页 202 刚受理、尚未从服务端看到 running 的条目（失效回读落地前缓存里帧仍空闲），丢失 202 的 mode/started_at 判代 → 该类条目跳过作废（+用例，修前 RED）；② `batchAudioRunning` 只在 AI 管线分支生效、remotion 分支未透传 → 经 `RemotionCourseFrameOps` 传到素材区，上传按钮同步禁用。顺手修 3 条 low：dismiss 端点的在途 409 也用 `_regen_inflight_detail`（批量配音文案一致）；`user_facing` 透传挪到空消息兜底之后；`_regen_inflight_detail` 的两个参数因此不再死。婉拒：批量配音标记落库前的短窗口文案（非阻塞、不影响正确性）与其余 low（轮次上限）。

- OCR 第 2 轮（run 46347355437）：6 条 = 1 medium + 5 low。修复 medium：第 1 轮给「202 刚受理、尚未见 running」条目加的保留例外没有出口——该轮在首见 running 前被服务端清空后条目永久保留，之后他处纯配音轮次的终态会按已知模式误弹「画面已更新」→ 例外改为只在服务端折算窗口（`REGEN_SERVER_FOLD_MS` = 10min，`isRegenRoundFresh`）内保留，超时仍无状态即作废（regenTrack 单测 + 分镜页用例，修前 RED）。其余 5 条 low 婉拒（轮次上限）。

## 验收记录（跟进 2，PR #75）

- 新/改用例 RED 证据：分镜页 `already_running` 他处 audio_only 用例修前 `toast.success` 被以「帧 1 画面已更新」调用 → 修后 34/34；`to_user_message(SubtitleUpgradeError(...))` 修前带「参数或配置错误：」前缀 → 修后等于原文；批量配音期间上传 409 文案修前不含「配音」→ 修后通过；详情页「只认明确翻转」用例改回旧判据即失败（已验证）、新判据 4/4。
- `npx vitest run tests/unit/core/video-gen tests/unit/components/workspace/video-gen src/core/video-gen src/components/workspace/video-gen` → `Test Files 93 passed`、`Tests 671 passed`（OCR 第 1 轮修复后 `672 passed`、第 2 轮后 `674 passed`）；`cd frontend && pnpm check && pnpm test` → eslint `0 errors, 120 warnings`（均存量）、vitest `Test Files 308 passed`、`Tests 2232 passed`（第 1 轮修复后 `2233 passed`、第 2 轮后 `2235 passed`）。
- 后端定向 `uv run pytest tests/test_frame_regenerate_target_outcome.py tests/test_e2e_recompose.py tests/test_frame_upload.py tests/test_preview_preserves_upload.py -q` → `90 passed`；`tests/test_error_message_cn.py tests/test_error_message_empty_fallback.py tests/test_subtitle_single_line.py` → `109 passed`；全量 `cd backend && uv run pytest tests/ -q` → `10613 passed, 95 skipped, 458 warnings in 438.83s`（OCR 第 1 轮修复后 `10613 passed, 95 skipped, 457 warnings in 341.54s`）。
- Playwright（复用 `.next` 构建、单 worker）：`video-gen-frame-regen.spec.ts` `22 passed`；`video-gen-edit-safety.spec.ts` + `video-gen-storyboard-edit.spec.ts` → `9 passed`。
- `make check` → `All checks passed!`（首次因测试文件一个未使用变量被 ruff 拦下，修后通过）；`python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过`；`pre-commit run --files <改动文件>` → 全 Passed。
