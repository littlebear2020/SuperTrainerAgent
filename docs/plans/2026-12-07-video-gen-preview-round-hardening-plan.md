# Video-gen 预览按轮次结案批遗留缺陷加固（r3）

> **状态**：已执行（2026-12-07；用户授权后由 zcode 串行执行 A1 → A2 → B → C，单执行者、每批独立 worktree；未部署、未调用付费 API、未跑 live）。**合入**：A1 = PR #94（`6f373133` + `a557efea`）、A2 = PR #95（`4716f8a7` + `2f3eca11`）、B = PR #96（`6306a4b3` 帧漂移 + 路由 → `ff2923e3` 受理闸门 + 期限 → `6b2ef877` / `0444dc39` / `b941c9c1` 评审与回归修复，另 5 个 changelog 提交，head `354cd671`），收尾 C 为纯 docs 直推 main（本提交）。**changelog**：`docs/changelog/changelog-2026-12-07-video-gen-preview-round-hardening-pr-a1.md`、`…-pr-a2.md`、`…-pr-b.md`（RED 清单、变异记录、与计划的偏差、评审处置均在其中）。**执行结果**：A1 / A2 按计划落（小偏差见各自 changelog）；B 的 D7 口径按评审第 2 轮细化（开窗那次回读不计入到期判定），并修掉本批自己引入、由 CI 的 E2E 拦下的一处回归（本地等待超时后手动重试漏报「画面已更新」），其余偏差逐条记在 B changelog「与计划的偏差」。**终态门禁**（C，B 合入后的 main `354cd671`）：后端全量 `11180 passed, 108 skipped`（exit 0）；前端 `pnpm check` `0 errors`（120 warnings，均为存量）、`pnpm test` `330 files / 2686 tests` 全过；根 `make check` exit 0（ruff / eslint / tsc / prettier / knip / i18n 全过）；docs convention `OK 仓库治理约定全过`。**未验证边界**：未部署，部署后的生效验证未做；「点击 → 202」在途窗口与到期判定残余窗口的实际命中率未实测；断言层级为 jsdom（vitest dom）与 Playwright + mock API（E2E），没有真实后端联调；单 Gateway 进程前提（`GATEWAY_WORKERS=1`）。执行记录见文末「## 12. 执行记录」。
> **定稿记录**（r3 定稿时状态头的原文，留作来历）：r2 = 依据独立复核（zcode）对 r1 的修订：删除 2 条建立在不成立前提上的决策（D6/D8）、改写 3 条判据（D2/D3 闸门与期限分离、D4 帧数判据、D7 到期基准）、拆批次为 A1/A2/B/C。r3 = 第二轮复核后的 9 处一致性/事实订正（§6 Interfaces 按闸门模型重写、D7 回读判据排除本地写缓存、批次评审纪律对齐现行 `AGENTS.md`、基准 commit 更新），**设计与批次划分未变**。逐条改动与证据见 §1.2。本计划源自对已执行批次「预览按轮次结案与任务级入口防护」（`docs/plans/2026-12-04-video-gen-preview-round-and-task-guard-plan.md`，PR #86–#91 → `2dca6b8c`/`ec56f182`/`24d6f7d7`/`4f51feb5`/`140a5f85`/`f1cfb81f`，收尾 `e448d3ea`）的外部独立复核（Trae 通读 `bec89e7c..HEAD` 47 文件）与执行者逐条源码核实，不是从在行计划拆出的批次；基准 commit（r3 定稿时 main HEAD）`56279afc`（`e448d3ea..56279afc` 只有 Makefile、`AGENTS.md`、`docs/README.md`、两份 changelog、CI 与 hooks 共 7 个文件，均不在本批路径内）。执行前须 `git diff 56279afc --stat -- backend/app/gateway/video_gen backend/app/gateway/routers/video_gen.py frontend/src/core/video-gen frontend/src/components/workspace/video-gen frontend/src/app/workspace/video-gen` 与 `git status --short` 复核漂移）。
> **TL;DR**：修上批三处「声称已修但实际有洞」的不变量——本地化失败清理会删上一轮仍被引用的图（P0，data-uri 分支更易触发）、「只认本轮终态」在点击→202 窗口不成立（P0，预览与重生）、切任务串状态且渲染错编辑器（P0），另把 3 处恒真断言转成撤回即红。
> **关键决策**：写入协议改「临时文件 → 成功 `replace`」，失败只删临时文件（目标既有文件任何路径都不删）；受理闸门**自点击起生效且无期限**，10 秒确认期限只在 POST 非 4xx 失败后才起算；帧漂移用「帧数变化 + 该 index 身份不符」判定（不引入稳定 ID）；后端本批只改 `ai_image.py` 一个生产文件。
> **影响面**：`backend/app/gateway/video_gen/visual_sources/ai_image.py`（1 个生产文件）、后端与前端测试、`frontend/src/core/video-gen/`、`frontend/src/components/workspace/video-gen/` 两页一路由；不改 config、不改数据库、不动 worker/模板/供应商、不部署、不调付费 API。

**Goal**：把上批三个「声称已修但实际有洞」的不变量补成真正成立——① 失败清理永不删仍被引用的既有素材；② 「只认本轮终态」从**点击那一刻**起成立（含 POST 在途窗口），预览与重生一致；③ 切任务不串帧、不渲染错编辑器；④ 让 6 处测试真正具备撤回即红的能力。

**Architecture**：后端只改一个点——`_localize_image` 的写入协议（临时文件 + `replace`，失败只删临时文件）。前端把受理确认机制拆成两段：**闸门**（点击即武装、无期限、只接受「帧 running」或「晚于点击基线的终态」，202 带有效锚点时解除）与**确认期限**（仅 POST 非 4xx 失败后起算 10 秒）；判「帧漂移」用点击时的帧数 + 身份快照而非 `isSuccess`；分流层按 `taskId` 复位、路由页以 `key={taskId}` 强制换任务重挂载。测试侧按「撤回修复必须红」逐条加固。

**Tech Stack**：Python 3.12 / FastAPI / asyncio / pytest；Next.js 16 / React 19 / TypeScript / TanStack Query / Vitest（node + dom）。不新增依赖。

**来源与评审豁免**：本批属缺陷修复（无新功能面），按约定豁免 grill 前置。用户可感知变更一处：切任务时编辑器重建、不再复用上一条任务的组件状态（含已展开分组等本地 UI 状态）。其余为「错误提示不再误弹」类修正——闸门期内不再对上一轮的旧终态弹「画面已更新」，正常路径没有新增可见状态。

## 1. 复核结论（逐条评估 Trae 反馈）

| Trae 编号 | 主张 | 我的核实 | 定级（我的判断） | 处置 |
|---|---|---|---|---|
| P0-1a | http(s) 分支失败后无条件 `out.unlink()`，无 `asset_tag` 时 `out` 是固定名 `visuals/img_NNNN.png`，会删上一轮仍被 storyboard 引用的图 | **成立**。`ai_image.py:304` 的 `out = task_dir / rel`；`fill`（`ai_image.py:573`）仅在有 `asset_tag` 时传参，正式渲染链路无 tag | P0（数据丢失，本批引入） | Task A1 |
| P0-1b | **data-uri 分支同缺陷，且更易触发**：`rel` 在 `b64decode` 之前算出，参数求值阶段抛错（非法 base64 / 磁盘满）时一个字节都没写仍会 `unlink` | **成立**。`ai_image.py:281-286`：`rel = tagged_visual_name(...)` 先赋值，`write_bytes(base64.b64decode(b64))` 的实参求值可能抛错 | P0（同缺陷） | Task A1 |
| P0-1c | 新测试 `test_ai_image_localize.py` 断言「失败后目标文件必须不存在」，固化了错误语义 | **成立**。该断言对「本次新建」成立、对「既有文件」错误 | P1（随 A1 一起改） | Task A1 |
| P0-2a | 预览在「点击 → 202」窗口不成立：`trackPreview` 先 `previewAnchorRef.delete(i)`，锚点只在 202 写入；`isPreviewResolved` 无锚点时退化为「任一终态即结案」 | **成立**。`video-gen-storyboard.tsx:806-830`、`previewAll.ts:76-90`。窗口 = POST 往返（入口数据库查询、同步写盘阻塞事件循环、网络），是否命中取决于轮询相位，命中率未实测 | P0（本批核心承诺的漏洞） | Task B |
| P0-2a' | （r1 的归因）「写锁被占数百毫秒～数秒」 | **不成立**，见 §1.2 第 7 行：`_sb_write_lock` 临界区无 await，永不挂起 | — | 已删除 |
| P0-2b | 重生同理且更糟：`trackRegen` 不清 `regenStartedAtRef` / `regenCommittedStartRef`，超时与 4xx 释放路径也不清 → 上一轮锚点残留，`≥` 直接结案 | **成立**。`video-gen-detail.tsx:274-294`（不清 startedAt）、`:600-611`（超时只清 seenAt） | P0（同根因） | Task B |
| P0-3 | 分镜路由页无 `key={taskId}`（注释却写「与 storyboard 路由页同款」），且 `StoryboardRouteSplit` 的 `resolvedType` 不随 taskId 复位 → ① 按帧 index 存的确认窗/基线串到新任务；② `remotion_course` → AI 任务会渲染错编辑器 | **成立**。`[taskId]/page.tsx` 只给详情页加了 key；`storyboard/page.tsx` 无 key；`storyboard-route-split.tsx:30-52` 的 `resolvedType` 一旦落定 `enabled: false` 且不重置 | P0（② 为既有严重缺陷，① 是本批放大） | Task B |
| P1-1 | 索引漂移未覆盖：删**前面**的帧会 reindex，pending 的 index 指向另一帧，「帧已消失」分支永不触发 | **成立**。后端 `_add_frame`/`_delete_frame` 重排 `0..N`；前端按 `index` 找帧 | P1（帧数判据兜底；长修见 §10.1） | Task B |
| P1-2 | 确认窗到期不看回读是否在途：到期那刻若回读本身慢，会对「已受理且已付费」弹「未送达」 | **成立**。结案 effect 只判 `now >= deadline`，无 `isFetching` / 「起算后至少一次成功回读」条件 | P1 | Task B（D7） |
| P2-1 | `already_running` 不再立即返回：并发第二请求 `await` 占位，锁被占多久挂多久；客户端超时后转网络失败走确认窗 | **机制描述成立，但现有代码不可达**：`_sb_write_lock` 全仓仅 `service.py:2000` 一处持有、临界区无 await，占位从登记到 `set_result` 之间无让出点（§1.2 第 5 行）；现有用例必须 monkeypatch 挂起才能走到 `await entry` | P3（不可达） | 后端上限移出；前端 `already_running + null` 并入 D2 闸门 |
| P2-2 | 「数据已加载」用 `isSuccess` 代理不可靠：`status=generating` 时 `select` 归一为 `undefined`，但 `isSuccess` 仍 true → 在途预览被静默释放 | **成立**。`hooks.ts:273-274` 的 `storyboardSelect` 返回 `undefined`；上批的消失分支正是 `f === undefined && isSuccess` | P2（低概率但修法一行） | Task B（D5） |
| P3-1 | `started_at` 在写锁外计算（`_now` 先算再等锁），时间戳顺序 ≠ 落盘顺序 | **机制描述成立，但现有代码不可达**：取时与落盘之间无让出点，顺序恒等（§1.2 第 8 行）。移入锁内还会带出「updater 未执行 / 帧已不存在时返回什么」的未定义语义，而路由仍照常把该值当 `started_at` 返回 | P3（不可达） | 移出，与 D6 合并登记 backlog（§10.9） |
| P3-2 | `regenCommittedStartRef` 残留 → `visualUpdated` 误判 false → 漏 `bumpThumbVersion` + 文案降级 | **成立**，与 P0-2b 同处 | 随 P0-2b | Task B |
| T-1 | `test_preview_round_settle.py` 的「不派发」用例无效：`pytest.fail` 在 fire-and-forget task 里被吞 | **部分成立**：`_bg = pytest.fail` 这一路确实恒真（`_preview_frame_bg` 没被 await 到），但紧随的 `("rs_fail", 1) not in _preview_inflight` 是真断言、撤回占位清理会红 | P1（假绿，半数） | Task A2（计数断言 + 占位清理双断言） |
| T-2 | `test_task_level_preview_guard.py` 的 `_starting()` 用 `getattr(..., set())` 兜底 → 删掉标记逻辑仍恒真 | **成立**（`tests/test_task_level_preview_guard.py:49-53`） | P1（假绿） | Task A2 |
| T-3 | `test_upload_visual_versioning.py` 的 409 用例撤回 PR5 后仍绿（`glob("frame_000_*")` 不匹配固定名 `frame_000.jpg`） | **成立**（`tests/test_upload_visual_versioning.py:65-78`） | P2（假绿） | Task A2 |
| T-4/5/6 | 缺口：上传「未应用 / 提交抛错 → 删本次文件」两分支无用例；PR6「不 stat」无用例；批量「只清一次」无 call-count | **成立** | P2 | Task A2 |

### 1.1 口径订正（对已交付报告与历史记录的修正）

1. 未修清单 #1 只写 http 分支 → **补：data-uri 分支同缺陷且更易触发**（`rel` 早于 `b64decode`）。
2. 「10 秒确认窗残余 = 写锁被占超 10 秒」不完整且归因有误 → 真实残余两条：**① POST 在途窗口（P0-2）**、② 回读本身慢（P1-2）。**删掉「写锁被占超过窗口」**（锁临界区无 await，不可能被占）。
3. 「预览在途删帧立即收口」只覆盖 **index 消失**；reindex（删前面的帧）未覆盖（P1-1）。
4. `[taskId]/page.tsx` 注释「与 storyboard 路由页同款」与事实不符（分镜页从未加 key）。
5. 历史 changelog 一律**追加式订正**（不改原文、不追溯改勾选）：PR2/PR3 changelog 的「未验证边界」各追加一行指向本节，**订正行按上条口径写，不得写入已删除的「写锁被占」说法**。

### 1.2 评审修订记录（r1 → r2，逐条证据）

| # | r1 的写法 | r2 改为 | 证据 |
|---|---|---|---|
| 1 | D2/D3：确认窗「从点击时开窗」，10 秒期限自点击起算 | 拆成**闸门**（点击武装、无期限）与**确认期限**（仅 POST 非 4xx 失败后起算） | 期限从点击起算会把「POST 在途超过 10 秒」判成未送达并丢跟踪——恰是 P0-2 要修的那段窗口 |
| 2 | D4：身份 = `narration + image_prompt + duration`，不符即收口 | 记**帧数 + 身份（`narration` + `image_prompt`）**；帧数不变不判漂移；帧数变化且该 index 身份不符 → 静默收口 | 后端提交指纹 `_PREVIEW_FINGERPRINT_INPUT_KEYS`（`service.py:521`）不含 `narration`/`duration`；批量配音会写回 `duration`（`service.py:3877`）。原设计会把正常提交的预览静默收口，并吞掉后端「本次预览未应用」的终态提示 |
| 3 | D7：到期需「开窗后至少一次成功回读」 | 基准改为**期限起算时刻**；另加「无成功回读 + 无回读在途 + 距起算超 30 秒 → 判定」的网络不可用兜底 | 期限起点已与开窗解耦（第 1 行）；后台标签页轮询暂停 / 定时器节流时，只凭墙钟会误报未送达，只凭回读又永不判定 |
| 4 | D1：临时名 `<rel>.part` | 临时名 = 前导点 + 正式名 + 唯一后缀 + `.part`（对齐上传段 `.frame_000.<uuid>.png.upload`，`routers/video_gen.py:3459`） | `img_0003_<tag>.png.part` 会命中 `_cleanup_regen_orphans` 的 `img_NNNN_*` 通配（`service.py:5168`，放弃重生端点 `routers/video_gen.py:3303` 会调它）。当前写入与 `replace` 同一同步段、无可让出点，属防御性命名 |
| 5 | D6：占位等待加 5 秒上限 + 前端把 `already_running + null` 当未确认 | **后端整条移出**。前端改为：`already_running` 且 `started_at` 为 null → **不写 null 锚点、不解除闸门**，按点击基线继续等 | ⓐ `_sb_write_lock` 全仓仅 `service.py:2000` 一处持有，临界区（`2001-2005`）无 await；`_expire_stale_running_state` / `_set_preview_state` 到落盘之间没有让出点 → `await entry` 永不挂起。ⓑ **`already_running + null` 今天就可达**，现实路径是重生页 × 批量配音：批量配音入口一次性登记**全部**目标帧（`routers/video_gen.py:3745-3750`），`running` 由后台逐帧写（`service.py:2226`），没轮到的帧仍带上一轮的终态；此时点该帧重生 → `already_running` 且 `started_at` 为 null（`_regen_started_at` 只认 `regen_state=running`），前端现行为是 `set(i, accepted.started_at ?? undefined)`（`video-gen-detail.tsx:306`）→ 退回「任一终态即结案」，P0-2 在这条路径上仍然活着。（批量**预览**不是主路径：入口会先清掉待派发帧的 `preview_error` / `preview_state` / `preview_state_at`（`routers/video_gen.py:2876-2895`），只有那次写盘失败才残留旧终态。）ⓒ 不开 10 秒窗因此不会对「跟到批量出图」误报未送达：批量完成时 `_generate_frame_preview` 自己写 `preview_state=done` + 时间戳（`service.py:4883-4884`），基线比较即命中 |
| 6 | Task 1 单批次含后端生产改动 + 6 项测试 | 拆 A1（`ai_image.py` 单点修复）与 A2（仅测试、共享基座触达=否） | 最高风险项改动最小、可独立合入回退；A2 不碰生产代码，评审面小 |
| 7 | 后端「改三个点」（含预览状态取时点、`already_running` 上限） | **只改一个点**（`_localize_image` 写入协议） | 同第 5、8 行 |
| 8 | D8：`_now` 移进取时（锁内取时），带一条变异与一条并发用例 | **整条移出** | 取时与落盘之间无让出点，时间戳顺序恒等于落盘顺序，无可观测缺陷；移入锁内还会让「updater 未执行 / 帧已不存在时返回什么」变成未定义语义，而路由仍照常把该值当 `started_at` 返回 |

## 2. 决策表

| # | 决策 | 结论 | 理由 |
|---|---|---|---|
| D1 | 本地化写入协议 | 写临时文件 `.<out.name>.<uuid8>.part` → 成功 `tmp.replace(out)` → 任一步异常只 `tmp.unlink(missing_ok=True)` → 返回 `None`。**目标位置上的既有文件在任何失败路径都不被删除、不被截断** | 「删本次新文件」与「删既有文件」在固定名路径上不可区分；临时文件 + `replace` 让「本次是否写过」结构上可判定。前导点 + 唯一后缀对齐上传段约定，且不命中孤儿清理通配 |
| D2 | 受理闸门（预览与重生同一语义） | **点击（onMutate）即武装、无期限**：记点击时钟基线、帧数、帧身份快照。闸门期内只接受两种状态——帧 `running`；或时间戳**严格晚于**点击基线的终态。202 带非空 `started_at` → 解除闸门并写锚点；202 为 `already_running` 且 `started_at` 为 null → **不写 null 锚点、不解除闸门**（继续按基线等）；同步 4xx → 随收口解除；5 分钟兜底释放不变。点击时同时清 `regenStartedAtRef` / `regenCommittedStartRef` | 一处覆盖「POST 在途」与「响应丢失」两种窗口，且不引入新的可见状态；`already_running + null` 的主路径是**重生页 × 批量配音**（入口登记全部帧、running 逐帧写，见 §1.2 第 5 行 ⓑ），写 null 锚点等于退回旧语义。另：结案 effect 的「首见 running」分支（`video-gen-storyboard.tsx:1064`）仍写 null 锚点，属无时间戳旧数据的既有退化路径，本批不动 |
| D3 | 确认期限 | **只在 `onUnconfirmed`（POST 非 4xx 失败）起算 10 秒**；窗内 `onAccepted` 只关窗（是否写锚点按 D2）；到期判定见 D7 | 期限不再覆盖 POST 在途，避免「服务端慢但已受理」被判未送达 |
| D4 | 帧漂移判据 | 点击时记**帧数与帧身份**（`narration` + `image_prompt`）。结案时帧数不变 → 视为同一帧、不判漂移（在途改旁白 / 改画面描述都照常跟踪，由后端决定提交与否，终态提示照常显示）；帧数变化且该 index 身份与快照不符 → **静默收口**（停止跟踪、不弹提示）；index 消失 → 同款静默收口 | 稳定 ID 是根治（§10.1）；本版挡住「删前面的帧导致 index 指向另一帧」。身份不含 `duration`：批量配音会写回 duration，且后端提交指纹也不含它 |
| D5 | 「数据已加载」判据 | 改为 `!!storyboardQuery.data?.frames` | `isSuccess` 在 `select` 归一为 `undefined` 时仍为 true |
| D6 | `already_running` 占位等待上限 | **移出本批**（前提不成立，见 §1.2 第 5 行；前端侧已并入 D2） | 去向：§10.9 与 backlog |
| D7 | 到期判定 | 以**期限起算时刻**为基准：ⓐ 到期且有成功回读 → 判定；ⓑ 到期、无成功回读、有回读在途 → 顺延；ⓒ 到期、无成功回读、无在途回读、且距起算已超 30 秒 → 判定（网络不可用兜底）；ⓓ 其余 → 触发一次回读并等待。**「成功回读」= 真打到服务端并拿到响应**：起算时显式发起一次 `refetch()` 并记录其完成时刻，不用 `dataUpdatedAt` | 避免对已付费结果误报「未送达」，又保留兜底上限。`dataUpdatedAt` 会被本地 `setQueryData` 刷新（点击乐观清空、编辑帧、批量兜底清错都会），拿它当「已回读」会恒真 |
| D8 | 时间戳取时点 | **移出本批**（时间戳顺序恒等于落盘顺序，见 §1.2 第 8 行） | 去向：§10.9 与 backlog（与 D6 合并一条） |
| D9 | 测试修正口径 | 三处恒真用例改为「撤回即红」；新增用例只针对本批修的语义，不扩大到无关模块。无法靠撤回变红的，必须在 changelog 标「守卫非 RED」并写清该断言守的是什么 | 上批的变异验证对这三处失效，等于假绿 |

## 3. 批次与路径边界

| 批次 | 允许路径（allow） | 禁改路径（ban） | 共享基座触达 |
|---|---|---|---|
| **A1**（先合）后端数据安全 | `backend/app/gateway/video_gen/visual_sources/ai_image.py`（仅 `_localize_image` 两个分支的写入路径）；`backend/tests/test_ai_image_localize.py`；A1 changelog | 其余所有生产文件（含 `service.py`、`routers/video_gen.py`、`ai_video.py`）、前端、worker、config、模板、供应商 | 否 |
| **A2** 后端测试转真 | `backend/tests/{test_preview_round_settle,test_task_level_preview_guard,test_upload_visual_versioning,test_preview_commit_cleanup,test_remotion_course_props,test_preview_all_retry_settle}.py`；A2 changelog | **任何生产代码**（若某条必须改实现才能红，停手回报，见 §9 末行） | 否 |
| **B** 前端加固 | `frontend/src/core/video-gen/{hooks.ts,regenTrack.ts,previewAll.ts}`（`previewAll.ts` 仅可加导出，三个计数函数不动）；`frontend/src/components/workspace/video-gen/{video-gen-storyboard.tsx,video-gen-detail.tsx,storyboard-route-split.tsx}`；`frontend/src/app/workspace/video-gen/[taskId]/storyboard/page.tsx`；`frontend/tests/unit/...`（相关新建/修改）；B changelog | 后端所有文件、`components/ui/`、`ai-elements/`、`previewAll.ts` 计数函数、`video-gen-frame-ops-panel` 等透传组件（除确有必要，须记 changelog）、`remotion-course-storyboard.tsx`（见 §10.11） | 否 |
| **C** 收尾（纯 docs） | 本计划、`docs/findings-backlog.md`（勾销 / 追加）、PR2/PR3 changelog（仅追加「订正」行） | 任何代码 | 纯 docs |

- changelog 命名随批次后缀：`changelog-<执行日>-video-gen-preview-round-hardening-pr-a1.md` / `-pr-a2.md` / `-pr-b.md`；C 为收尾 docs 提交（状态头 + backlog 即记录，不另写 changelog）。
- 四个批次**互不依赖**（A1 与 B 已无 `already_running` 语义耦合），但仍按 A1 → A2 → B → C 串行合入，各自从最新 main 开 worktree。
- **开工前置**：新 worktree 先 `make install`（或 `pre-commit install --hook-type pre-commit --hook-type pre-push`），并 `ls .git/hooks | grep -v sample` 自检 `pre-commit` 与 `pre-push` 两阶段都在——只装 pre-commit 时仓库的 backend 快测 / frontend 测试 / 核心路径禁直推三道 pre-push 闸从不触发。
- **PR 形态**：A1、A2、B 各 ≤2 个 commit，一次成型，直接开正式 PR（不必先 draft）；若某批确定要多轮推送，先 `gh pr create --draft`，自查绿后再 `gh pr ready` 一次性触发矩阵。
- **评审流**：A1、A2、B 走分支 + PR + OCR（命中 `backend/app/**/video_gen*` 核心路径与跨层）；C 纯 docs 直推 main（评审对这类 diff 无增益）。
- **评审纪律**（对齐现行 `AGENTS.md` 的轮次上限，并沿用上批更紧的口径）：**每个 PR 只修第 1 轮评审**；第 2 轮起**仅 high 必修**，medium 视成本二选一（顺手修或登记 `docs/findings-backlog.md`）、low 批量记 backlog；**所有处置必须留痕**（PR 评论或 backlog 条目），不静默丢弃。合入条件 = **无 high 发现且 CI 绿** → `gh pr merge --rebase`。

## 4. Task A1（后端·数据安全）：本地化失败不碰既有素材

**Interfaces：**

- `_localize_image`（`ai_image.py:264`）：两个分支统一为
  `tmp = out.parent / f".{out.name}.{uuid4().hex[:8]}.part"` → 写 `tmp` → `tmp.replace(out)` → 返回 `rel`；
  任一步异常 → `tmp.unlink(missing_ok=True)` → 返回 `None`。**`out` 在任何失败路径都不被删除**。
- http(s) 分支的「内容过小 / 下载异常」重试语义与 `_LOCALIZE_RETRY_DELAYS` 不变；data-uri 分支的 `b64decode` 求值顺序不变（错误仍在写入前抛出）。
- 不改 `_localize_video`（见 §10.10）。

- [x] **Step 1：写失败测试（先 RED）。**
  - [x] ① http(s) 分支：目标文件已存在（模拟上一轮成品，写入已知字节），本次下载全部失败 → 返回 `None` **且目标文件仍在、字节不变**；同目录无 `*.part` 残留。
  - [x] ② data-uri 分支：非法 base64（`data:image/png;base64,!!!!`）且目标文件已存在 → 返回 `None`、目标文件仍在且字节不变；无 `.part` 残留。
  - [x] ③ 两个分支的正常路径：目标文件被新内容原子替换、返回值等于 `rel`、无 `.part` 残留（**守卫非 RED**：现实现也能过）。
  - [x] ④ 改写既有断言：`test_ai_image_localize.py` 里「失败后目标文件必须不存在」改为「仅在目标原本不存在时可为空；原本存在时必须逐字节保留」。
  - [x] ⑤ 「无 `.part` 残留」必须用 `Path.glob("*.part")` 或 `iterdir()` 扫描——**不能用 `glob.glob("*.part")`**：后者默认不匹配前导点文件，本批临时名以 `.` 开头，那样写断言恒真。
- [x] **Step 2：确认 RED。** `cd backend && uv run pytest tests/test_ai_image_localize.py -q`：① ② 必须因「目标文件被删」真实失败；③ 允许首绿并在 changelog 标「守卫非 RED」。
- [x] **Step 3：实现。** 按 Interfaces 改 `_localize_image` 两个分支；不动调用方、不动 `ai_video.py`。
- [x] **Step 4：确认 GREEN 并跑相关回归。** `uv run pytest tests/test_ai_image_localize.py tests/test_preview_commit_cleanup.py tests/test_frame_regenerate_target_outcome.py tests/test_frame_preview_writeback_isolation.py -q`
- [x] **Step 5：本地提交（一笔）。** `fix(video-gen): 本地化失败只清本次临时文件，不再删除既有素材`
- [x] **Step 6：全量门禁与变异验证。** 后台 `cd backend && CI=true PYTHONPATH=. uv run pytest tests/ -q -n auto --dist loadfile`；变异一条：把失败路径改回 `out.unlink(missing_ok=True)` → ① ② 必须红，还原后 GREEN。
- [x] **Step 7：changelog、推送、PR 与合入。** 写 A1 changelog（含验收记录、变异记录、未验证边界：仅本地文件系统语义、未部署）；按 PR 评审流推送建 PR、等 CI+OCR、只修第 1 轮、绿即合入。

## 5. Task A2（后端·测试）：三处恒真断言转真 + 三处缺口

**前提**：本任务不改任何生产代码。若某条「撤回即红」验证必须改生产代码才能红，说明断言选错了对象——改断言，不扩权。**变异验证允许临时改生产代码**：改 → 跑红 → `git checkout -- <file>` 还原 → 再跑绿；**绝不进提交**，提交前 `git status --short` 必须只剩测试文件与 changelog。

- [x] **Step 1：T-1 `test_preview_round_settle.py::test_running_write_failure_does_not_dispatch_or_register`。**
  - [x] 把 `_bg = pytest.fail` 换成**调用计数** stub；`await asyncio.sleep(0)` 两拍后断言调用数 == 0。
  - [x] 保留并强化占位清理断言：`("rs_fail", 1) not in vg._preview_inflight`。
  - [x] 变异：把 `_preview_inflight[key] = asyncio.create_task(...)` 移到 `try` 之前 → 必须红；删掉 `except` 里的占位 `pop`/`set_result` → 必须红。
- [x] **Step 2：T-2 `test_task_level_preview_guard.py`。**
  - [x] `_starting()` 去掉 `getattr(..., set())` 兜底，直接访问 `router._task_level_starting`；夹具中断言该属性存在。
  - [x] 变异：删掉任务级标记的登记逻辑 → 必须红。
- [x] **Step 3：T-3 `test_upload_visual_versioning.py` 409 用例。**
  - [x] 断言改为 `not list((task_dir / "visuals").glob("frame_000*"))`（覆盖固定名回退），并断言分镜引用未变。
  - [x] 变异：把上传文件名改回固定名 `frame_000.{ext}` → 必须红。
- [x] **Step 4：T-4 / T-5 / T-6 补缺口（各自标注是否 RED）。**
  - [x] T-4：上传「updater 未应用（分镜已删）」与「`_update_storyboard` 抛错」两分支 → 本次版本化文件被删、分镜未改。撤掉对应清理分支验证能红。
  - [x] T-5：PR6「文件不存在 / 绝对路径 / 远程 URL 不 stat」——`monkeypatch` 给 `Path.stat` 计数，断言三种情形下 `stat` 调用数不增。撤掉 `_visual_key` 的路径门控验证能红。
  - [x] T-6：批量清错「只写一次」——`_update_storyboard` 计数，3 帧只允许 1 次清错写。撤掉 `cleared_old_errors` 收敛验证能红。
- [x] **Step 5：确认 GREEN。** `uv run pytest tests/test_preview_round_settle.py tests/test_task_level_preview_guard.py tests/test_upload_visual_versioning.py tests/test_preview_commit_cleanup.py tests/test_remotion_course_props.py tests/test_preview_all_retry_settle.py -q -n auto --dist loadfile`
- [x] **Step 6：本地提交（一笔）。** `test(video-gen): 三处恒真断言转真并补上传/静帧/批量缺口用例`
- [x] **Step 7：全量门禁。** 后台 `cd backend && CI=true PYTHONPATH=. uv run pytest tests/ -q -n auto --dist loadfile` 全绿。
- [x] **Step 8：changelog、推送、PR 与合入。** A2 changelog 逐条记「撤回什么 → 哪条用例红」；评审流合入。

## 6. Task B（前端）：点击即受保护、帧漂移不误判、切任务不串状态

**Interfaces：**

- **预览（`video-gen-storyboard.tsx`）——三个 ref 的分工**
  - `previewAnchorRef`（不变）：本轮服务端锚点，**只由 202 带时间戳写入**。
  - `previewGateRef`：由原 `previewConfirmRef` 升级——**闸门条目** `{ baselineAt: string | null | undefined; deadline?: number; deadlineFrom?: number }`。条目自**点击**即存在且无期限；期限只在 `onUnconfirmed` 时补写。
  - `previewFrameSnapRef`（新增）：`{ count: number; identity: string }`，`identity` = `narration` + `image_prompt` 的稳定拼接。
  - `previewConfirmTimersRef` 保留，仅在设了 `deadline` 时定时。
- **预览——各回调**
  - `trackPreview(i)`：先 `previewAnchorRef.delete(i)`；记点击基线（`previewClickBaselineRef`，已有）与帧数/身份快照；**武装闸门** `previewGateRef.set(i, { baselineAt })`（无 `deadline`）；再乐观清状态。**不在点击时开期限**（D2/D3）。
  - `handlePreviewAccepted(i, accepted)`：`previewGateRef` 无该帧（已释放）→ 直接返回，不写锚点、不弹「正在确认」。`started_at` 非空 → 写 `previewAnchorRef` 并删闸门条目（`dropPreviewConfirm`）；`started_at` 为 null（`already_running`，或旧后端的 `started`）→ **保留闸门条目、不写锚点、不设期限**，继续按点击基线等，由 5 分钟兜底释放。
  - `handlePreviewUnconfirmed(i)`：已不在跟踪 → 返回 `false`（hook 据此不弹提示）。否则在**已有闸门条目**上补 `deadline = now + 10s` 与 `deadlineFrom = now`、预约定时器，并在起算时**显式 `refetch()` 并记录其完成**（D7 的「成功回读」判据）；没有条目则先建条目再补期限。
- **预览——结案 effect（每次数据更新与时钟 tick）**
  1. 先判剪枝：`f === undefined && !!storyboardQuery.data?.frames` → 静默收口；同 index 存在但帧数变化且身份与快照不符 → 静默收口（D4/D5）。
  2. 闸门条目在位（POST 在途、`already_running + null`、失败后的期限内都算）：`isAcceptedAfterBaseline(data, gate.baselineAt)` 为真 → 解除闸门、以读到的 `preview_state_at` 写锚点，落回常规按锚点结案。
  3. 闸门条目带 `deadline` 且满足 D7 的到期条件 → 收口并提示「未送达」。
  4. 其余 → `continue`（等下一次回读或下一拍）。
  5. 无闸门条目、有锚点 → 现有按锚点结案；无闸门且无锚点（理论不可达）→ 保留 `isPreviewResolved` 的 null 退化分支，不动。
- **hook 契约（`hooks.ts`）**：`usePreviewFrame` / `useRegenerateFrame` 的 `onAccepted` / `onUnconfirmed` / `onSyncError` 允许返回 `false`，表示**父组件已不再跟踪该帧** → hook 跳过该次 toast（`invalidate` 照常）。
- **重生（`video-gen-detail.tsx`）——与预览同一套规则**
  - `trackRegen(i)`：**清** `regenStartedAtRef` / `regenCommittedStartRef`（P0-2b + P3-2），记点击基线与帧数/身份快照，武装 `regenGateRef` 条目（无期限）。
  - `trackRegenAccepted(i, accepted)`：`started_at` 非空 → 写 `regenStartedAtRef` 并删闸门条目；为 null → 保留闸门、不写锚点。
  - `handleRegenUnconfirmed(i)`：在闸门条目上补期限（同预览）。
  - 结案 effect：与预览第 1–5 步逐条对应（帧漂移 helper 两页共用）。
- **路由（P0-3）**：`storyboard-route-split.tsx` 把 `resolvedType` 与 `taskId` 一起记（`resolvedTaskId !== taskId` 即视为未落定，`useVideoTask` 重新 `enabled`）；`storyboard/page.tsx` 的 `<StoryboardRouteSplit>` 加 `key={taskId}`。
- **类型**：`previewAll.ts` 可新增导出（如帧身份 helper），三个计数函数不动。

- [x] **Step 1：写失败测试（先 RED）。** 新建 / 修改 `frontend/tests/unit/components/workspace/video-gen/` 下用例：
  - [x] ① **点击→202 在途**（dom，分镜页）：`previewFrame` 返回手动可控 Promise；点击后先落地一次轮询（服务端仍是上一轮 `done`）→ 不得结案、不得弹「画面已更新」；随后 resolve 202（`started_at=T_RUN`），再读到 `preview_state_at ≥ T_RUN` 的终态 → 结案一次。
  - [x] ②a **POST 很慢但最终 202**：全程不结案、不弹成功，最终按本轮正常结案一次。
  - [x] ②b **POST 失败且服务端未受理**：10 秒后提示未送达并释放。
  - [x] ③ **`already_running` + null（预览页）**：**前置条件——点击后、新终态落地前，回读仍返回旧终态（`preview_state_at` 等于点击基线）**；点击 → 202 返回 `already_running`、`started_at: null` → 不得按旧语义立即结案；随后落地一次晚于点击基线的 `done` → 结案并弹成功。
  - [x] ③' **`already_running` + null（重生页，批量配音在途）**：批量配音已登记全部帧、该帧尚未开始（帧上仍是上一轮 `done`）时点重生 → 202 返回 `already_running`、`started_at: null` → 不得按旧终态结案；读到本轮 `running` 后转正常跟踪；读到本轮终态后结案。
  - [x] ④a **在途改旁白 / 改画面描述**：帧数不变 → 不收口；后端终态到达后照常结案并显示后端提示（只改旁白为成功、改了画面描述为「本次预览未应用」）。
  - [x] ④b **帧自身被删**（index 消失）→ 静默收口、无 toast（**守卫非 RED**：旧代码下已绿，现有 `preview-sync-409-release.dom.test.tsx` 的 ⑪ 用例已覆盖，保留作回归）。
  - [x] ④c **删前面的帧**（帧数变化、该 index 身份不符）→ 静默收口、无 toast。
  - [x] ⑤ **数据未加载**：`getStoryboard` 返回 `{status:"generating"}`（`select` → `undefined`，`isSuccess` 仍 true）→ 在途预览**不得**被释放。
  - [x] ⑥ **到期 vs 在途回读**：期限到期那刻恰有回读进行中 → 不判未送达、顺延；无在途回读且距起算超 30 秒 → 判定。
  - [x] ⑦ **重生残留锚点**：上一轮超时释放 → 再点重生 → 轮询先返回上一轮 `done` → 不结案；202 到达后读到本轮终态才结案（并 `bumpThumbVersion`）。
  - [x] ⑧a **同一实例换 taskId**：`StoryboardRouteSplit` 以不同 `taskId` 重渲染 → `useVideoTask` 重新请求（`enabled` 复位）、按新任务类型分流。
  - [x] ⑧b **页面级 key**：渲染 `storyboard/page.tsx`，换 `taskId` 后编辑器重新挂载（用挂载计数断言）。
- [x] **Step 2：确认 RED。** `cd frontend && pnpm exec vitest run tests/unit/components/workspace/video-gen/preview-sync-409-release.dom.test.tsx tests/unit/components/workspace/video-gen/video-gen-detail-regen-confirm.dom.test.tsx tests/unit/components/workspace/video-gen/storyboard-route-split.dom.test.tsx`（最后一件为新建；⑧b 可为独立文件）。
  - [x] **必须真实失败**：① ②a ③ ③' ④c ⑤ ⑦ ⑧a ⑧b。
  - [x] **守卫非 RED（旧代码下已绿）**：④b（现有 ⑪ 已覆盖）、②b、④a、⑥ —— 若意外首绿，同样在 changelog 写明它守的是什么，不得默默当 RED 计入。
- [x] **Step 3：实现。** 按 Interfaces 改两页 + 分流层 + 路由页；不动 `previewAll.ts` 计数函数、不动面板透传链、不动课程分镜页。
- [x] **Step 4：确认 GREEN 并跑相关回归。** 重跑 Step 2，加 `tests/unit/core/video-gen`（node 全量）与 `tests/unit/components/workspace/video-gen`（dom 全量）；`pnpm exec tsc --noEmit`。
- [x] **Step 5：本地提交（两笔）。**
  1. `fix(video-gen): 受理闸门自点击时生效，期限只在 POST 失败后起算`
  2. `fix(video-gen): 帧数判据替代 isSuccess 判漂移，分镜路由按 taskId 重挂载`
- [x] **Step 6：全量门禁与变异验证。** 后台 `pnpm check && pnpm test`；变异九点各自 RED、还原后 GREEN（变异是临时本地改动，验证后 `git checkout --` 还原，不进提交）：
  - [x] 点击不武装闸门（判定移回只有 202 之后）→ ① 红
  - [x] 期限改回点击起算 → ②a 红
  - [x] `started_at` 为 null 时写回 null 锚点（还原旧行为）→ ③ 红
  - [x] 点击不清 `regenStartedAtRef` → ⑦ 红
  - [x] 数据已加载改回 `isSuccess` → ⑤ 红
  - [x] 去掉分流层按 taskId 复位 → ⑧a 红
  - [x] 去掉路由页 `key` → ⑧b 红
  - [x] 去掉「帧数不变不判漂移」→ ④a 红
  - [x] 去掉帧漂移判定（不比对快照）→ ④c 红
- [x] **Step 7：changelog、推送、PR 与合入。** 写 B changelog（写明：切任务重建编辑器这一处可见变更；闸门期内不再对旧终态弹成功；`already_running + null` 不再退回旧语义）；评审流合入。

## 7. Task C（收尾与文档订正）

- [x] **Step 1：终态门禁。** 在最新 main 上后台串行：后端全量、`cd frontend && pnpm check && pnpm test`、根 `make check`、`python3 scripts/check_docs_convention.py`。
- [x] **Step 2：backlog 勾销与订正。**
  - [x] 勾掉「PR4 第 2 轮 high（`_localize_image` 误删）」。
  - [x] 把 §1.1 的五条订正写入对应条目。
  - [x] 新增条目（每条一行、带指针）：D6+D8 合并（前提 = `_update_storyboard` 临界区内无 await；一旦打破，须加占位等待上限并把 `already_running + null` 纳入确认期限）；课程分镜页响应丢失后的确认窗（`remotion-course-storyboard.tsx:960` 只接 `onRegenAccepted`，该页从 202 才开始跟踪，补窗需实现点击时跟踪 + 基线 + 期限 + 确认期轮询）；`_localize_video` 原地 `write_bytes`（磁盘满会截断既有 `shot_NNNN.mp4` / `ext_NNNN.mp4`，`ai_video.py:198`）；帧身份重定位 / 本地增删帧重映射（本批未做）；崩溃残留 `.part` 文件不自动清理。
- [x] **Step 3：历史 changelog 追加订正行（只追加，不改原文）。** PR2 / PR3 changelog 的「未验证边界」各追加一行 `- <日期> 订正：…见 docs/plans/<本计划> §1.1`（按 §1.1 第 5 条口径，不写「写锁被占」）。
- [x] **Step 4：本计划状态头回填「已执行」**（各 PR 合入 commit、changelog 链接、终态门禁汇总、未验证边界），纯 docs 直推 main。

## 8. 量化验收矩阵

| 目标 | 通过标准 | 证据 | 层级 |
|---|---|---|---|
| 失败清理不伤既有素材 | 目标文件已存在时，http(s) 全部失败 / 非法 base64 均保留原文件与字节；无 `.part` 残留 | A1 ①②③④ | 行为级 |
| 点击即受保护 | 点击后、202 前落地一次旧终态回读 → 不结案、不弹成功 | B ① | 行为级 |
| POST 在途超过数秒后受理不误报 | POST 慢返回 202 时全程不弹未送达，最终按本轮结案一次 | B ②a | 行为级 |
| POST 失败后 10 秒确认 | 服务端未受理 → 10 秒内不误弹成功；到期提示未送达并释放 | B ②b | 行为级 |
| 批量在途不误结案 | `already_running + null` 不按旧语义立即结案；批量完成后的新终态正常结案 | B ③ | 行为级 |
| 切任务不串状态 | 换 `taskId` 后分流层复位、编辑器重新挂载 | B ⑧a + ⑧b | 行为级 |
| 漂移不误收口 | 帧数不变时改旁白 / 画面描述照常结案并显示后端提示；帧数变化且身份不符 → 静默收口无 toast | B ④a + ④c | 行为级 |
| 未加载体不误判 | `status=generating`（`data` 为 undefined）时在途预览保持 | B ⑤ | 行为级 |
| 测试具备撤回即红能力 | 每处恒真用例在撤回对应实现后变红（变异记录在 changelog） | A2 Step 1-4 / B Step 6 | 实现级 |
| 无回归 | 后端全量 + 前端 `pnpm check && pnpm test` 全绿 | 各批次收尾门禁 | 实现级 |

## 9. 风险与已知边界

| 风险 | 缓解 |
|---|---|
| 闸门期内 POST 挂起不返回：闸门无期限，用户会一直看到转圈 | 由网关 / 浏览器超时把 POST 转成失败 → 走 10 秒期限；另有 5 分钟兜底释放（与现状同口径） |
| `already_running + null` 维持闸门会让该帧在 5 分钟内不被释放 | 只发生在「该帧确实有在途预览（批量 / 他标签页）」时；批量完成会写新终态，基线比较即命中 |
| 帧身份快照把「同帧完全重写（旁白与画面描述都换且帧数变化）」判为漂移 | 后果是**静默收口**：停止跟踪、不弹提示，图像照常出、用户看得到；比错帧误报成功轻 |
| 「静默收口」的两种触发（index 消失 / 帧数变化且身份不符）语义必须一致 | 统一为「停止跟踪、不弹提示」，实现与用例同口径，避免「不结案 vs 立即收口」两种说法打架 |
| 到期顺延 + 30 秒兜底会拉长「未送达」提示 | 只在回读确实在途时顺延；网络不可用时有 30 秒硬上限 |
| 崩溃残留的 `.part` 临时文件不会被自动清理 | 前导点命名不命中任何孤儿清理通配，也不会被当作视觉素材；量极小，进 backlog |
| 课程分镜页（`remotion-course-storyboard.tsx`）未接点击时跟踪与确认窗 | 已知边界：该页从 202 才开始跟踪，没有「点击→202 假结案」问题；补窗另立（§10.11） |
| 路由 `key={taskId}` 会重建编辑器组件（含已展开分组等本地 UI 状态） | 换任务是全量语义切换，重建符合预期；不影响同任务内交互 |
| 本批改动仍全部建立在单 Gateway 进程前提上 | 与上批同口径：`GATEWAY_WORKERS>1` 即失效，changelog 必须写明 |
| A2 若必须改生产代码才能让某条用例转红 | 停下回报，不扩权（A2 的 ban 是全生产代码） |

## 10. 显式推迟（不在本批）

1. **分镜稳定 ID**：根治索引漂移与「错误落到别的帧」，需贯穿 storyboard、worker 载荷与前端，另立计划（上批已立）。本批只做帧数 + 身份兜底。
2. **锁外整文件写回 + 分镜两套定义**：仍并入 pending 代际计划（`docs/plans/pending/2026-11-24-video-operation-generation-plan.md`）。
3. **在途登记外置（DB/缓存）**：仅多进程部署时才值得做。
4. **旧上传文件安全回收**：需先解决在途重生回滚引用（backlog 已登记）。
5. **`_cleanup_regen_orphans` 全目录扫描**：会误删他帧在途文件，维持「只漏清、不误删」。
6. **确认窗机制抽公共 hook**：两页实现仍同构，但本批为最小改动优先，不重构。
7. **成片缩略图自动重渲 / Remotion 静帧自动刷新（Task 5A）**：用户已决定不做。
8. **项目 LOGO 固定路径 key**：与 visual 指纹同族，另立。
9. **`_update_storyboard` 等待上限 + 预览状态取时点（原 D6/D8）**：前提是「临界区内无 await」，当前成立故不可达。一旦有人在该临界区内引入 await（如改 `to_thread` 写盘），须同时加占位等待上限、并把 `already_running + null` 纳入确认期限——登记 backlog，带此前提。
10. **`_localize_video` 原地写入**（`ai_video.py:198`）：磁盘满会截断既有 `shot_NNNN.mp4` / `ext_NNNN.mp4`；与 A1 同族但不同管线，登记 backlog。
11. **课程分镜页的确认窗**（`remotion-course-storyboard.tsx`）：该页无点击时跟踪，补窗需实现点击跟踪、基线、期限与确认期轮询，登记 backlog。
12. **帧身份重定位 / 本地增删帧后的按位移重映射**：本批只做「静默收口」，不把跟踪挪到新 index。
13. **崩溃残留 `.part` 文件的清理**：本批只保证不误删、不误用。

## 11. 部署与回退

- **部署顺序**：A1、A2 只发 Gateway；B 只发前端——**两者互不依赖**（B 未改响应契约，也不消费任何新后端语义）。仍建议按 A1 → A2 → B 串行合入以缩小排查面。
- **回退**：无 schema 迁移、无 config 变更；回退后重新暴露本批修掉的缺陷（本地化误删、点击到 202 窗口假结案、切任务串状态）。
- 本批不部署、不调付费 API、不跑 live。

## 12. 执行记录（2026-12-07）

执行者 zcode；单执行者串行：每批从最新 `origin/main` 开独立 worktree，前一批 rebase 合入并清理后才开下一批。主 clone 的本地 `main` 全程未前移（停在 `56279afc`）；本计划文件在执行前未入库（主 clone 里是未跟踪文件），由收尾批 C 随本提交入库。

### 12.1 批次、PR 与评审轮次

| 批次 | PR | 合入 commit（rebase 后） | PR 侧 CI | AI 评审 |
|---|---|---|---|---|
| A1 后端·数据安全 | #94 | `6f373133` + `a557efea` | 全绿 | 1 轮：`Review complete: 0 finding(s) across 1 selected item(s).` |
| A2 后端·测试 | #95 | `4716f8a7` + `2f3eca11` | 全绿 | 工作流 1 轮：`Review skipped: no items were selected.` |
| B 前端 | #96 | `6306a4b3`、`ff2923e3`、`6b2ef877`、`0444dc39`、`b941c9c1` + 5 个 changelog 提交，head `354cd671` | 六项全绿（含 E2E `249 passed / 2 flaky / 2 skipped`） | 3 轮：1 high / 1 medium / 3 low → 2 medium / 3 low → 2 medium / 5 low |
| C 收尾（纯 docs） | 直推 main | 本提交 | push 后工作流 | 不适用 |

### 12.2 终态门禁（C，B 合入后的 main `354cd671`，后台串行）

- 后端全量 `cd backend && CI=true PYTHONPATH=. uv run pytest tests/ -q -n auto --dist loadfile` → `11180 passed, 108 skipped, 568 warnings in 179.24s (0:02:59)`，exit 0
- 前端 `cd frontend && pnpm check && pnpm test` → `pnpm check` exit 0（`0 errors, 120 warnings`，均为存量；`All matched files use Prettier code style!`）；`pnpm test` → `Test Files  330 passed (330)` / `Tests  2686 passed (2686)`
- 根 `make check` → exit 0：`ruff check .` → `All checks passed!`；`ruff format --check .` → `1380 files already formatted`；eslint `0 errors, 120 warnings`（均为存量）；tsc 通过；prettier `All matched files use Prettier code style!`；knip 通过；i18n `829 个叶子全活`
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`，exit 0（计划文件落位后跑过一次；回填上面两处结果后又单独跑一次，同样通过）

### 12.3 与计划的偏差（汇总；逐条细节见各 changelog）

- **A1（2 条）**：计划 Step 1 ② 的样例 `data:image/png;base64,!!!!` 不会抛错（`b64decode` 默认 `validate=False`），改用错误填充串；另加一条写入协议形状用例（旧实现下红，单独计数）。
- **A2（6 条）**：T-5「文件不存在不 stat」与实现不符，改按真实不变量断言；T-3 的变异在原用例形态下不可观测，补「既有共享上传文件」一档；T-4 残留扫描器初版假绿（变异抓出）后修正；计划外的小强化（T-1 等待方、T-2 生命周期用例、临时文件残留扫描）；T-6 变异口径按「拆成逐帧各写一次」执行；T-2 定性订正。
- **B（13 条）**：提交顺序与数量（帧漂移先落，共 10 个提交）；既有用例 ⑥ 改写并加 ⑥'；⑦ 的场景为三步，且「点击不清 `regenStartedAtRef`」变异不可观测（M4 存活，§6 Step 6 第 4 个变异点的预期「⑦ 红」未成立，改由同处的 `regenCommittedStartRef` 变异 M4b 覆盖 ⑦）；D7 机制先按计划字面落、后按评审第 2 轮修订为「开窗那次回读不计入」；计划的 ⑥「守卫非 RED」实为意外红；重生页 D5 先偏离、后按评审改回；计划外的测试加固与 2 处实现补丁；ESLint 依赖写法；限频的页面级接线未钉；变异条数两次订正（终态 37 条，36 条杀掉）；评审第 1、2 轮的处置；**E2E 回归与核实疏漏**——PR #96 前三次推送的 E2E 均红而未核实，第 3 次推送后才发现并修复（超时后重试接管同一轮时漏报「画面已更新」）。
- **流程**：计划文件执行前未入库；主 clone 本地 `main` 未前移；C 的 worktree 基于 `origin/main`（`354cd671`）而非本地 `main`。
- **§1.1 第 4 条**（`[taskId]/page.tsx` 注释「与 storyboard 路由页同款」与事实不符）：B 给分镜路由页加上 `key={taskId}` 后该说法已成立，注释文字未动（该文件不在 B 的 §3 allow 清单内），也没有需要订正的 backlog / changelog 条目。

### 12.4 评审处置（B，PR #96）

- **已修**：第 1 轮 high（重生页 D5 失效）、第 1 轮 low（超时后迟到的 202 留下孤儿锚点 → 不再摘 timedOut）；第 2 轮 medium ×2（开窗那次回读不计入到期判定）、low（同一份缓存读两次）。
- **登 backlog**：第 1 轮 low ×2（mounted 守卫、抽公共 hook）；第 2 轮 low ×2（重生页数据未加载时跳过期限判定、抽公共 hook）；第 3 轮 medium ×2（拖拽重排不被识别为漂移、重生页数据未加载时 5 分钟兜底不跑）、low ×2（抽公共 hook、回调签名命名类型）。
- **婉拒**：第 3 轮 low ×3（「判定用的回读复用在途请求」×2——前提不成立：闸门只在无在途回读时触发，且 `refetch()` 默认 `cancelRefetch: true`；路由 `key` 与分流层复位「冗余」——计划 P0-3 要求的有意双保险）。

### 12.5 未验证边界

- 未部署、未调用付费 API、未跑 live；部署后的生效验证未做。
- 「点击 → 202」在途窗口、以及到期判定的残余窗口（服务端在闸门回读之后才落盘 running）在实际部署里的命中率未实测。
- 断言层级：vitest dom（jsdom + 真实 React / TanStack Query + 桩网络层）与 Playwright + mock API（E2E）；没有真实后端联调。本地全套 E2E 只在 B 收尾时跑过一次（`249 passed / 3 skipped / 1 failed`，失败项为无关的聊天滚动锚定用例，单独重跑 ×3 全过）；C 的终态门禁不含 E2E，以 PR #96 的 CI 为准。
- 单 Gateway 进程前提（`GATEWAY_WORKERS=1`）：`already_running + null` 不退回旧语义的后端前提（`_update_storyboard` 临界区内无 await）只在单进程内成立。
- 既有退化路径未动：running 但帧上无时间戳时锚点写成 null → 退回「任一终态即结案」。
