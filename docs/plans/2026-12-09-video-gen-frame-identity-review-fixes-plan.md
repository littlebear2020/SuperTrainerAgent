# Video-gen 帧身份批复核修复计划（受理守卫 / 写回漂移 / 拆帧 id / 前端离线与挂载键）

> **状态**：已执行（2026-12-09 定稿、基准 commit `60fd08fc`；2026-12-10 执行完毕，四个 PR 全部合入 main；本行即执行记录）。**2026-12-10 复核**：主 clone 已到 `e7a5ee6d`，`60fd08fc..e7a5ee6d` 的 7 个 commit 全属 model-config 批（PR #114），本计划涉及的后端 / 前端 / 测试文件**零漂移**；全部代码锚点与 7 处文档订正锚点已重新核过（均恰好出现 1 次）。**执行记录（2026-12-10）**：PR1 #115 `f4182b39`（changelog `docs/changelog/changelog-2026-12-09-video-gen-frame-identity-review-fixes-pr1.md`；PR 号回填 `5bf5ed0f`）→ PR2 #116 `d8c5a764`（changelog `…-pr2.md`；PR 号回填 `3082ee65`；评审第 1 轮 3 条的处置 `e57b3424`）→ PR3 #117 `bc6ef5fa`（changelog `…-pr3.md`）→ PR4 纯 docs 直推（本 commit）。门禁：`cd backend && make test` 各 PR 全绿（PR2 / PR3 的首跑各出现 1 次与本批无关的 `test_aio_sandbox_local_backend.py::test_empty_environment_does_not_warn` 顺序相关偶发，同码重跑绿）；`cd frontend && pnpm check && pnpm test`（PR3：`✖ 119 problems (0 errors, 119 warnings)`、`Test Files 340 passed (340)` / `Tests 2869 passed (2869)`）；PR3 e2e 全量 `73 passed (51.9s)`；根 `make check` exit=0；`python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过`。`config_version` 未碰。**未验证边界**：未部署、未调用任何付费 / live API（`RUN_LIVE` 未开）；E2E 全程走 mock，不是后端实测；断网行为只在单测里验证；多进程未实测；详情页的批量配音标志仍读冻结的 task payload。**已知遗留**：mock 无 D4 守卫；mock 的重排正例仍是 PR2 M1 之前的口径且缺 draft-only / `_structural_edit_blocked` 409（无 spec 走重排）；mock 的批量登记没有逐帧推进 / 结束出口；`video-gen-frame-visual-isolation.spec.ts:243` 在一轮全量里偶发超时；PR3 评审第 1 轮 3 medium + 3 low 未修（处置见 PR #117 评论与 PR3 changelog 的「AI 评审处置」节）。
> **TL;DR**：修掉 2026-12-08 帧身份批（#99–#104）复核出的 2 HIGH + 10 MEDIUM（**全部仍未修**），外加本次复盘新增的 5 项（N1–N5）。核心是「互斥只做了一半」——`/render` 缺在途重生预检、帧级三入口看不到「任务级启动中」、在途重生期间仍可改帧输入/字幕/音色、批量配音把途中被改的帧写回旧音并清 pending、重排按过期 `from_index` 重映射分组与调度表。
> 关键决策 = 后端 2 个 PR（受理与读出守卫 / 写回与重排）+ 前端 1 个 PR + 纯 docs 收尾；H2 拆帧取「首段继承父帧 id + 承接盘上扩展键 + 静默转可见」而不碰 `graphic_spec` 故意不透传的决定；离线问题按「付费 mutation 逐个 `networkMode: "always"`」收敛，不改全站 QueryClient 默认值。
> 影响面 = `backend/app/gateway/routers/video_gen.py`、`backend/app/gateway/video_gen/{service,frame_ops}.py`、`frontend/src/core/video-gen/{hooks,types}.ts`、`frontend/src/components/workspace/video-gen/*`、`frontend/tests/e2e/utils/mock-video-api.ts` + 后端/前端测试 + 3 份文档。不改 config schema、不改数据库、不碰 worker/模板、不部署、不调付费 API。

**For agentic workers：** 本计划自包含——所有锚点都按基准 commit `60fd08fc` 核过；执行前先跑 §0.2 的漂移检查。逐 Task 实施、每步 `- [ ]` 执行即勾；本地提交 ≠ 授权部署。用户已授权的只有「按本计划改代码 + 走 PR 评审流」，**不含部署、不含任何付费/live 调用**。

---

## 0. 执行约定

### 0.1 工作区、分支与合入顺序

- [x] 用 `git worktree add ../SuperTrainerAgent-frame-review -b frame-review-fixes`（主 clone 恒停在 main；**主 clone 有用户未提交改动**：`docs/findings-backlog.md`（18 行）、`docs/plans/pending/2026-11-24-video-operation-generation-plan.md`（+421）与若干未跟踪文件——**绝不 stash / reset / clean / checkout 覆盖它们**）。**顺序不能反**：新 worktree 只带已提交内容，未跟踪的本计划文档不会跟过去——必须先按下一条把它提交到 main，再建 worktree。
- [x] 计划文档本身先落到 main（纯 docs 直推）：`git add docs/plans/2026-12-09-video-gen-frame-identity-review-fixes-plan.md && git commit -m "docs(video-gen): 帧身份复核修复计划（受理守卫/写回漂移/拆帧 id/前端离线）"`，再从 main 建 worktree。
- [x] 四个 PR，**必须按 PR1 → PR2 → PR3 → PR4 顺序合入**（后端先行，避免「新前端 + 旧后端」这一禁止部署形态）；允许提前开 PR（不必等上一个合入），但合入前必须 rebase 到最新 main。
- [x] PR1 / PR2 命中核心路径 `backend/app/**/video_gen*` → **必须分支 + PR + AI 评审**，「≤5 文件小修直推」豁免不适用。PR3 跨层且 >5 文件 → 同样走 PR。PR4 纯 docs → 直推 main。
- [x] 评审轮次上限 3 轮：第 3 轮起仅 `high` 必修；`medium` 成本低就顺手修，否则登记 `docs/findings-backlog.md` 并在 PR 留处置评论；`low` 默认不修、批量记 backlog。处置必须留痕。
- [x] 一轮一推：评审发现攒齐后一次修完再推，推送前先本地自查（§7）。

### 0.2 执行前漂移检查（必跑）

```bash
git diff 60fd08fc --stat -- \
  backend/app/gateway/routers/video_gen.py \
  backend/app/gateway/video_gen/service.py \
  backend/app/gateway/video_gen/frame_ops.py \
  backend/app/gateway/video_gen/frame_rounds.py \
  frontend/src/core/video-gen/hooks.ts \
  frontend/src/core/video-gen/types.ts \
  frontend/src/components/workspace/video-gen \
  frontend/tests/e2e/utils/mock-video-api.ts
```

- [x] 输出为空 → 锚点可用。若非空：逐个锚点重新 `grep -n` 定位（**按符号名定位，不要按行号硬改**），并在本计划末尾记一行「基准漂移」。
- [x] 确认没有别人已经在修：`grep -rn "moved_index\|skip_frame_ids\|networkMode" backend/app frontend/src`（2026-12-09 复查为 0 命中）。

### 0.3 门禁（每个 PR 推送前）

- [x] `cd backend && make test`（xdist 并行，约 2 分钟；不得有新增 failed）
- [x] `cd frontend && pnpm check && pnpm test`（前端 PR 必跑；后端 PR 若未动前端可跳过 `pnpm test`，但 `make check` 仍要过）
- [x] 根 `make check`
- [x] `python3 scripts/check_docs_convention.py`
- [x] 定向回归：`cd backend && python -m pytest tests/test_frame_id_addressing.py tests/test_frame_reorder.py tests/test_frame_regenerate_target_outcome.py tests/test_task_level_preview_guard.py tests/test_video_gen_preview_state.py tests/test_video_gen_edit_effectiveness.py tests/test_video_gen_subtitle_edit.py tests/test_video_gen_service.py -q`

### 0.4 红线（违反即停手）

- 不读、不复制、不外发 `.env` / 密钥；需要配置形态看 `.env.example`。
- 不碰禁区：`frontend/src/components/ui/`、`frontend/src/components/ai-elements/`、`skills/public/ppt-master/`、`backend/packages/vimax/`、`docker/sandbox/cache/`、`video-templates/course-standard/.baseline-m0/`。
- 不改 `config.yaml` / `config.example.yaml`（本计划零 config 改动）。
- 不部署、不跑 `RUN_LIVE=1`、不调任何付费 provider；mock 不冒充实测，未验证项如实列在 changelog。
- `docs/findings-backlog.md` **只追加**（`- [ ] YYYY-MM-DD 一句话 + 指针`），不改写既有行——该文件在主 clone 有用户 **18 行**未提交改动（2026-12-07/08，插在第 177 行后，现共 283 行）；worktree 里看到的是**已提交版本**，追加一律落在文件末尾。
- 不 `git stash` / `reset --hard` / `clean -fd`；不动用户未跟踪文件。

---

## 1. 盘点结论：还剩哪些问题

### 1.1 上次评审（帧身份批 #99–#104）的 12 条——**全部仍未修**

| ID | 问题 | 现状锚点（`60fd08fc`） | 归属 |
|---|---|---|---|
| **H1** | `/render` 无在途重生预检；帧级三入口只看 `_active_tasks`，看不到「任务级启动中」→ 双向可并发，成片静默用旧图 | `routers/video_gen.py`：`render_from_draft` 2689（预览守卫 2706，`_task_level_starting.add` 2712）；`regenerate_frame` 3423；`dismiss_frame_regen` 3561；`regenerate_all_audio` 4055；`_task_level_pipeline_active` 2671 | PR1 |
| **H2** | 草稿期「生成配音」拆帧把父帧换成无 `id` 新对象 → 在途付费预览提交点 `gone` → 静默丢图、用户以为还在生成 | `service.py`：`_split_long_narration_frames` 3759（`new_frame = StoryboardFrame(` 3820、`frames = new_frames` 3860、`_persist` 3878、`ensure_frame_ids` 3883）；提交点 4969-5029 | PR2 |
| **M1** | 重排把 `scene_groups` 按**请求里的过期 `from_index`** 重映射（帧按 id 解析出的 `cur` 移动）——本批唯一真回归 | `routers/video_gen.py`：`_adjust_index` 3923；`_reorder_updater` 内 `cur` 解析 ~3998、`insert_pos` ~4005、分组重映射 4013 | PR2 |
| **M2** | 在途那一轮模式不同仍「加入」（`mode=entry.mode`，从不比对请求 mode）→ 点「重生画面」被并入音频轮，UI 提示「配音已更新」 | `routers/video_gen.py`：`_join_or_replay` 226；调用点 3443 | PR1 + PR3（mock） |
| **M3** | 重生提交点无输入指纹复核（预览有）→ 在途重生时改 `image_prompt`/`visual_source` 返回 200，随后按旧提示词生成的付费图被提交并标 `visual_committed=True` | `routers/video_gen.py`：`update_storyboard_frame` 2066（`_frame_edit_updater` ~2169）；`service.py`：`_make_on_frame_done._updater` 2952-2960 | PR1 |
| **M4** | 批量配音写回无条件清 `pending_regen_frames` → 途中保存旁白 → pending 被清 → 「重新合成」放行 → 旧旁白音频进成片 | `service.py`：`regenerate_all_audio` 2231，`_writeback` 2323，pending 过滤 2336 | PR2 |
| **M5** | 字幕保存无在途重生守卫（反向时序：重生开始 → 保存字幕 200 → 重生写回覆盖 SRT） | `routers/video_gen.py`：`update_subtitle` 1989 | PR1 |
| **M6** | 详情页 `FrameOpsPanel` `key={f.index}` + 本地 useState 无同步 | `video-gen-detail.tsx` 1169（注释 1183） | PR3 |
| **M7** | GET 10 分钟折算把**本进程仍在途**的轮次折成 `error`（不改 `*_op_id`）→ 前端判 `resolved` → 假失败 + 轮询停 → 真成功永不提示 | `service.py`：`fold_stale_running_states` 1644；`frame_rounds.py`：`RUNNING_STATE_STALE_SECONDS = 600`（28）；路由 GET 折算调用 1643 | PR1 |
| **M8** | 离线点击 → mutation 暂停而非失败 → 恢复联网后**静默补发付费生成** | `hooks.ts`：`useRegenerateFrame` 512（`useMutation` 531）、`usePreviewFrame` 705（726）；`query-client-provider.tsx` 8 | PR3 |
| **M9** | 课程分镜页 `batchAudioRunning` 是冻结快照（task 查询拿到一次即 `enabled:false`）→ 冻结为 true 则 D11 接回腿整页失效，冻结为 false 则批量在途时逐帧弹成功 toast | `remotion-course-storyboard.tsx` 797-803（`resolvedTask` 797、`useVideoTask(..., { enabled: !resolvedTask })` 798、`batchAudioRunning` 803）；`gone` 分支 967-971 | PR1（后端半）+ PR3（前端半） |
| **M10** | 重排不重映射 `shot_table`（`frame_ops` 只有 insert/delete 版本）→ 重排后点「生成画面描述」LLM 拿到别帧的景别/运镜 | `frame_ops.py`：`remap_shot_table_after_insert` 56 / `_after_delete` 71；重排写回 4013 附近 | PR2 |

### 1.2 本次复盘新增（2026-12-09，上次评审未覆盖的写入口与范围）

| ID | 问题 | 锚点 | 归属 |
|---|---|---|---|
| **N1** | `bulk_visual_source`（任务级一键关图文卡）与 `regenerate_frame_prompt`（付费 LLM 写 `image_prompt`）都是**帧输入写入口**，只有状态门、没有在途守卫——与 M3 同类：写进去就与在途那一轮的结果不符（`visual_source` / `image_prompt` 都在预览提交指纹的输入组里） | `routers/video_gen.py`：`bulk_visual_source` 2228；`regenerate_frame_prompt` 2351（写回 `field_updates` 2425-2480） | PR1 |
| **N2** | 批量配音期间改**音色/语速/字幕样式**（`update_storyboard_config` 只有状态门）→ 入口快照的旧 voice/speed 合成的音被写回、pending 不标、config 已是新值 → 静默旧音。草稿配音有 `verify_drift`（旁白 + config voice/speed，≤2 轮）兜住，**批量配音没有** | `routers/video_gen.py`：`update_storyboard_config` 1714；`service.py`：`regenerate_all_audio` 入口读 `storyboard.config.voice_id` / `tts_speed`（2268-2290） | PR1 |
| **N3** | `trigger_draft_audio` 裸 `asyncio.create_task`、**无防重**：手动触发与草稿管线自动配音（`service.py` 3107）可同时在途 → 两次付费 TTS + 两次 payload 写；与 `/render` 启动中窗口也无互斥 | `routers/video_gen.py`：`trigger_draft_audio` 4133（`create_task` 4170）；`service.py`：`_generate_draft_audio` 3960 | PR1 |
| **N4** | `key={frame.index}` 实际有 **4 处**，且分镜页那两处的 `FrameCard` 握着 `editingField` / `editValue` / `uploadTick` / `imgFailed` / `debounceRef` / `lastSubmittedRef`——重排/删帧（draft 态就在这一页）后实例被复用，编辑草稿与防抖提交闭包留在**另一帧**上 | `video-gen-storyboard.tsx` 1593、1618（`FrameCard = memo(FrameCardInner)` 777）；`video-gen-frame-strip.tsx` 523（`ThumbClip` 178，握 `imgFailed`） | PR3 |
| **N5** | 离线静默补发不只两处：全仓无 `networkMode`，视频链 **14 个付费 mutation** 全部中招（批量预览 / 批量配音 / 草稿配音 / 重生画面描述 / 渲染 / 重新合成 / 重渲染 / 风格锚 / 角色图 / ViMax redo / 脚本提取 / 建任务） | `hooks.ts`：207 / 435 / 512 / 606 / 705 / 761 / 858 / 1087 / 1109 / 1197 / 1306 / 1421 / 1446 / 1007；`query-client-provider.tsx` 8（裸 `new QueryClient()`） | PR3 |

### 1.3 测试与文档缺口（上次评审列出，仍未补）

- [x] 测试缺口 6 条：① `owns_round` 的「过 10 分钟折算线」分支永不可失败（`_clear_old_errors` 先 pop 了状态，`routers/video_gen.py` 3121-3134）；② `_ids_blocked_409` 6 个调用点（181 / 2884 / 3019 / 3394 / 3545 / 4069）只有 2 个有「缺 id → 409 而非 500」断言；③ 唯一带 `X-Frame-Id` 的重排用例分组映射是恒等且夹具无 `scene_groups` → M1 零覆盖；④ `tests/test_preview_all_endpoint.py:324` 的 `_Svc` stub 缺 `_update_storyboard`，`AttributeError` 被路由 `except Exception` 吞掉，「只读一次」断言测错对象；⑤ E2E mock 的重生入口规则漏 `regen_state === "running"` 分支（`mock-video-api.ts` 1215 vs `visual_availability.py` 197）→ mock 202 / 生产 409；⑥ `_required_index`（`service.py` 522）零断言、`_write_entry_snapshot`（`routers/video_gen.py` 172）服务的 3 个入口（2095 / 2377 / 3725）只钉住 1 个。
- [x] 文档缺口 5 条：① 8 条评审处置承诺「登记 backlog」未兑现（PR1a:131/151 `write_storyboard_file` 非原子写——backlog:129 只覆盖「不持写锁」那一半；PR1b:206/207 重生链路内部仍按 index + `_delete_frame` 整文件回写；PR3:118/122-125 稳定错误码 / 4096 魔法数字 / `frameDeleteRequests` / `{frameIndex; frameId?}` 重复 8 次 / `frame.id ??= mockFrameId(i)`）；② `docs/plans/2026-12-08-video-gen-frame-op-identity-plan.md:335` 的「与计划的偏差」自称 curated top-4 却把「PR5 多删一个测试文件」排在 `owns_round` 守卫放宽之上；③ `backend/docs/VIDEO_GEN_NOTES.md:170` 的保证边界漏了根级 `pending_regen_frames` 被抹与 dataclass 视觉字段被旧快照还原；④ 两种禁止部署形态的**用户可见表现**未写；⑤ 同文件 :303 用「knip 没有死导出」作删除判据（knip 对类型符号结构性看不见）。
- [x] 三处**错误断言**必须订正（PR1 内）：2026-12-08 plan 的状态头与 :50（「三个渲染入口预检都对在途预览与在途重生 409」——对 `/render` 不成立）、`docs/changelog/changelog-2026-12-08-video-gen-frame-identity-pr1b.md:203`（「regenerate 入口窄窗口由放行变 409」实测只在分镜**仍缺 id** 时成立）、同 plan :320 的部署侧生效验证②（offline 应重试 3 次后提示——修前不可达）。

### 1.4 已核对无问题（不必再查）

- 预览 ↔ 重生**双向**互斥都在：预览入口查 `_regen_visual_inflight`（2917），重生入口查 `_preview_inflight`（3460），`preview_all_frames` 也处理在途登记（3038 / 3104 / 3111 / 3161）。
- 结构编辑（增删 / 重排）已有 `_structural_edit_blocked`（156）挡在途重生（含批量配音）；重排是 **draft-only**（3974），ready/failed 不会重排 → 批量配音期间帧序稳定。
- `updateFrameLayout` / `updateFrameVisualSource` 走的是**同一个** PUT 帧端点（`api.ts` 997 / 1066）→ M3 的守卫自动覆盖。
- 前端帧类型已有 `id?: string | null`（`types.ts:132`）→ `key={f.id ?? f.index}` 零类型改动。
- 前端**没有**离线队列 / `onlineManager` / mutation 缓存持久化（`navigator.onLine`、`addEventListener("online"`、`persistQueryClient` 全仓 0 命中）→ `networkMode` 改动无旁路影响。
- 草稿配音 `_generate_draft_audio` 已有 `verify_drift`（旁白 + config voice/speed，≤2 轮重配）→ N2 只针对**批量配音**。
- 8 个单帧端点全部读 `X-Frame-Id` 且 gone → 409 固定文案；10 个前端写函数全部带 id；无未守卫的 `f["id"]` KeyError 路径（上次评审已核）。
- **部署前提**（本计划零改动，但上线前要人工确认）：`_preview_sem` / `_synth_locks` / `_still_inflight` 都是进程内；服务器须 `GATEWAY_WORKERS=1`、gateway 单容器。

### 1.5 未验证边界（如实写进 changelog）

- 未部署、未调用任何付费 API、未跑 live；多进程行为、真实 provider 并发、nginx 单 upstream 形态均未实测。
- E2E 层全是 mock；M1 / M2 这类「过期页面」场景在 E2E 里没有真实覆盖。
- H2 修完后的「静默 → 可见 error」路径只由后端单测钉住，没有真实浏览器验证。

---

## 2. 需要拍板的四处（已给推荐，执行侧按推荐做；用户否决才改）

- **D1（H2 拆帧）**：推荐 **首段继承父帧 `id` + `_persist` 承接盘上扩展键**，让在途预览的提交点从「`gone` 静默丢图」变成「`input` 指纹不符 → 落 `preview_state=error` 可见终态」。**不**改 `graphic_spec` / `visible_*`「故意不透传」的既有决定（提交点会因此判 `input`，付费图仍会被 `_unlink_localized()` 删掉——换来的是不再静默）。备选：只在 `gone` 分支给前端加 toast（更轻，但父帧 id 仍消失、后续按 id 的操作全部失效）。**不推荐**为保付费图去豁免拆帧导致的指纹差异（会把「用户真的清空 spec」与「拆帧清空 spec」混为一谈）。
- **D2（M3 / N1 挡到哪一层）**：推荐**只挡在途重生**（帧级：PUT 帧 / 重生画面描述；任务级：字幕 / 一键关图文卡 / 配音设置），不挡在途**预览**——预览通道已有 D16 提交点指纹复核，不符时落可见 error 终态，语义是「用户更新的输入优先」。备选：预览在途也 409（多一处行为变更，且与 D16 重复）。
- **D3（M8 / N5 离线范围）**：推荐**视频链付费 mutation 逐个加 `networkMode: "always"`**（14 处，范围可控、与已验证的参考实现同款）。备选：`query-client-provider.tsx` 里 `new QueryClient({ defaultOptions: { mutations: { networkMode: "always" } } })` 一行覆盖全站——更轻但**跨功能行为变更**（聊天等其它模块的离线 mutation 从「暂停后补发」变成「立即失败」），属产品决定，不在本批做。
- **D4（N2 批量配音期间改配音设置）**：推荐 **`update_storyboard_config` 在有帧重生在途时 409**（仅当本次改动含 `voice_id` / `tts_speed` / `subtitle_style`；`bgm_volume` 不拦），与 M5 字幕守卫同口径。备选：照草稿配音的 `verify_drift` 在 `_writeback` 里做漂移重配（更贵、要改批量语义）。

---

## 3. PR1 — 后端·受理与读出守卫

**分支**：`frame-review-fixes-pr1`（基于 main）。**文件**：`backend/app/gateway/routers/video_gen.py`、`backend/app/gateway/video_gen/service.py`、`backend/tests/*`、`docs/plans/2026-12-08-video-gen-frame-op-identity-plan.md`、`docs/changelog/changelog-2026-12-08-video-gen-frame-identity-pr1b.md`、`backend/docs/VIDEO_GEN_NOTES.md`、新 `docs/changelog/changelog-2026-12-09-video-gen-frame-identity-review-fixes-pr1.md`。

**接口约定（后续 Task 依赖）**

- `_task_level_pipeline_active(svc, task_id) -> bool`（router 2671）：已存在，语义 = 「启动中（`_task_level_starting`）」或 `_active_tasks` 在途未完成。
- `_join_or_replay(entry, joined, disk_started_at, op_key, *, mode, requested_mode: str | None = None) -> dict`：新增关键字参数。
- `fold_stale_running_states(data, *, skip_frame_ids: set[str] | None = None) -> None`（service 1644）：新增关键字参数，缺省行为不变。
- `svc._draft_audio_inflight: set[str]`：`VideoGenService.__init__` 新增实例属性。

### Task 1.1 — H1：`/render` 在途重生预检 + 帧级三入口认「任务级启动中」

- [x] `render_from_draft`（2689）：在**现有预览守卫之后、`_task_level_starting.add(task_id)`（2712）之前**、同一同步段内插入：

  ```python
  if any(k[0] == task_id for k in _regen_inflight):
      raise HTTPException(status_code=409, detail="有帧正在重新生成，请等待完成后再开始渲染")
  ```

  （与 `/recompose` 2765、`/re-render` 2815 同款判定；文案按入口改成「后再开始渲染」。）
- [x] `regenerate_frame`（3423）：把 `existing = svc._active_tasks.get(task_id)` + `if existing is not None and not existing.done():` 整段换成 `if _task_level_pipeline_active(svc, task_id):`，**409 文案不变**（「任务正在合成中，请等待完成后再重新生成帧」）。
- [x] `dismiss_frame_regen`（3561）：同款替换，文案不变（「任务正在合成中，请等待完成后再操作」）。
- [x] `regenerate_all_audio`（4055）：同款替换，文案不变（「任务正在合成中，请等待完成后再重生配音」）。
- [x] 补注释：说明「帧 id 已齐时 `_frame_ids_ready` 的 guard 不会被咨询，这道是启动中窗口的唯一防线」。

**测试**（`backend/tests/test_task_level_preview_guard.py`）

- [x] `test_render_rejected_while_frame_regen_in_flight`：往 `_regen_inflight` 塞 `(task_id, frame_id)` 条目 → POST `/render` → 409 + `_task_level_starting` 里**没有** task_id + service 未被调用。
- [x] `test_frame_entries_rejected_while_task_level_starting`（parametrize `entry` ∈ {`regenerate`, `dismiss`, `regenerate-audio`}）：`_active_tasks` 为空、只把 task_id 放进 `_task_level_starting` → 三入口各 409。
- [x] **改掉既有用例的相反断言**：`test_task_level_preview_guard.py` 里 docstring 写着「/render 没有 regen 预检，照常走到 service」的那条（`backend/tests/test_task_level_preview_guard.py:323`）必须改成断言 409，否则本 Task 无法转绿。

### Task 1.2 — M2：模式不同不得「加入」在途那一轮

- [x] `_join_or_replay`（226）签名加 `requested_mode: str | None = None`；在 **`replayed` 判定之后**、`entry.aliases.add(op_key)` 之前插入：

  ```python
  if entry.mode is not None and requested_mode is not None and entry.mode != requested_mode:
      raise HTTPException(status_code=409, detail="该镜正在以另一种模式重新生成，请等待完成后再操作")
  ```

  `entry.mode is None`（旧登记 / 测试桩）不判；同一个 key 的重放不受影响。
- [x] `regenerate_frame`（3443）调用点传 `requested_mode=mode`；`preview_frame_visual`（2910）**不传**（预览只有一种模式）。
- [x] 补 docstring：`requested_mode` 的语义 = 「在途 audio_only 而本次要画面 → 加入会让调用方按在途那一轮的 mode 判终态，画面这一段根本没人做」。

**测试**（`backend/tests/test_frame_regenerate_target_outcome.py`）

- [x] `test_join_inflight_with_different_mode_is_409`（parametrize：请求 `visual_only` × 在途 `audio_only`、请求 `audio_only` × 在途 `all`）→ 409，且在途条目的 `aliases` **没有**被写入、后台未重复派发。
- [x] `test_join_inflight_same_mode_still_joins`：请求 `audio_only` × 在途 `audio_only`（含批量配音登记）→ 仍 `already_running` + `round is None` + `mode == "audio_only"`（D8 形状不回归）。

### Task 1.3 — M3 + N1：在途重生时不得改帧输入

- [x] `update_storyboard_frame`（2066）：在 `_frame_edit_updater` 定义前加 `edit_blocked: list[bool] = [False]`；updater **第一件事**（`_target_in` 之后）加：

  ```python
  if target is not None and edits and target.get("regen_state") == "running" and not _frame_state_is_stale(target, "regen_state", "regen_state_at"):
      edit_blocked[0] = True
      return
  ```

  `await svc._update_storyboard(...)` 返回后立刻 `if edit_blocked[0]: raise HTTPException(status_code=409, detail=_regen_inflight_detail(task, task_id, frame_index))`。
  **锁内复核**是必须的（入口快照与写盘之间有窗口）；`_frame_state_is_stale` 豁免失效的 running（进程重启后 bg 丢失、>10min，GET 侧已折算 error）——与上传端点同口径。若 `_frame_state_is_stale` 尚未导入，从 `app.gateway.video_gen.frame_rounds` 补进 import。
- [x] `bulk_visual_source`（2228）：状态门之后加任务级守卫 `if any(k[0] == task_id for k in _regen_inflight): raise HTTPException(status_code=409, detail="有帧正在重新生成，请等待完成后再关闭图文卡")`。
- [x] `regenerate_frame_prompt`（2351）：**在按 `X-Frame-Id` / index 解析出目标帧、拿到 `frame["id"]` 之后、任何 LLM 调用之前**加帧级守卫 `if (task_id, frame["id"]) in _regen_inflight: raise HTTPException(status_code=409, detail=_regen_inflight_detail(task, task_id, frame_index))`。
- [x] 三处都补一行注释指回 D2（只挡在途重生；预览在途由 D16 提交点指纹复核收口）。

**测试**（`backend/tests/test_frame_id_addressing.py` + 新 `backend/tests/test_frame_input_edit_guards.py`）

- [x] `test_put_frame_rejected_while_frame_regen_running`：目标帧 `regen_state="running"` 且未过期 → PUT 改 `image_prompt` → 409 + 盘面**未被写入**（`_update_storyboard` 已跑但 updater 提前 return）+ `pending_regen_frames` 未变。
- [x] `test_put_frame_allowed_when_regen_running_is_stale`：`regen_state_at` 早于 10 分钟 → PUT 200 且写入生效。
- [x] `test_put_frame_other_frame_regen_running_allowed`：别的帧在途 → 本帧 PUT 200。
- [x] `test_bulk_disable_graphic_rejected_while_regen_in_flight` → 409 + 盘面 `visual_source` 未变。
- [x] `test_regenerate_prompt_rejected_while_frame_regen_running` → 409 + **planner 桩未被调用**（断言付费 LLM 没跑）。

### Task 1.4 — M5 + N2：字幕与配音设置的在途守卫

- [x] `update_subtitle`（1989）：状态门之后加任务级守卫 `if any(k[0] == task_id for k in _regen_inflight): raise HTTPException(status_code=409, detail="有帧正在重新生成，请等待完成后再修改字幕")`（归属校验已在上方完成，不向非属主泄露在途状态）。
- [x] `update_storyboard_config`（1714）：状态门之后、落盘之前加：

  ```python
  if any(k[0] == task_id for k in _regen_inflight) and (
      {"voice_id", "tts_speed", "subtitle_style"} & edits.keys() or _explicit_voice_null
  ):
      raise HTTPException(status_code=409, detail="有帧正在重新生成，请等待完成后再修改配音设置")
  ```

  `edits` / `_explicit_voice_null` 在该函数上半部已算出（`_explicit_voice_null` 约 1732、`edits` 约 1734），守卫放在它们之后。`bgm_volume`-only 不拦。

**测试**

- [x] `backend/tests/test_video_gen_subtitle_edit.py::test_put_subtitle_rejected_while_frame_regen_in_flight` → 409 + 字幕文件未变。
- [x] `backend/tests/test_video_gen_edit_effectiveness.py::test_config_voice_change_rejected_while_regen_in_flight`（parametrize `voice_id` / `tts_speed` / `subtitle_style` / 显式 null）→ 409 + config 未变；`test_config_bgm_only_allowed_while_regen_in_flight` → 200。

### Task 1.5 — M7：GET 折算跳过本进程在途帧

- [x] `fold_stale_running_states`（service 1644）加 `*, skip_frame_ids: set[str] | None = None`；循环开头 `if skip_frame_ids and isinstance(f, dict) and f.get("id") in skip_frame_ids: continue`。
- [x] 路由 GET（1643）改成：

  ```python
  _inflight_ids = {k[1] for k in _regen_inflight if k[0] == task_id} | {k[1] for k in _preview_inflight if k[0] == task_id}
  fold_stale_running_states(storyboard, skip_frame_ids=_inflight_ids)
  ```

  注释写明：长生视频重生最坏约 13.5min > 10min 阈值；跨进程在途（多 worker）仍按 10min 折算兜底。

**测试**（`backend/tests/test_video_gen_preview_state.py`）

- [x] `test_get_storyboard_does_not_fold_inflight_running_frame`：帧 `regen_state="running"` 且 `regen_state_at` 为 20 分钟前 + 该帧 id 在 `_regen_inflight` → GET 响应里仍是 `running`；同一份盘面但不在途 → 折成 `error`（两条都断言，证明只跳过在途）。
- [x] `test_fold_stale_running_states_skips_inflight_frames`：纯函数级，`skip_frame_ids` 命中 / 未命中 / `None` 三态。

### Task 1.6 — N3：草稿配音防重

- [x] `VideoGenService.__init__` 加 `self._draft_audio_inflight: set[str] = set()`。
- [x] `service.py`：把现有 `_generate_draft_audio`（3960）**改名**为 `_generate_draft_audio_impl`，新增薄壳（避免给 100+ 行体重新缩进）：

  ```python
  async def _generate_draft_audio(self, task_id: str, task_dir: Path, user_id: str | None = None) -> None:
      if task_id in self._draft_audio_inflight:
          logger.info("draft audio already in flight for task %s; skip duplicate", task_id)
          return
      self._draft_audio_inflight.add(task_id)
      try:
          await self._generate_draft_audio_impl(task_id, task_dir, user_id=user_id)
      finally:
          self._draft_audio_inflight.discard(task_id)
  ```

  两个调用点（router 4170、service 3107）**不改**，仍调 `_generate_draft_audio`。
- [x] `trigger_draft_audio`（4133）：在 `asyncio.create_task` 之前加两行——`if task_id in svc._draft_audio_inflight: return {"status": "already_running"}`（200，与 `preview_all` 的 `already_running` 同惯例，前端 `onSuccess` 只 invalidate、不会弹「失败」）；以及 `if _task_level_pipeline_active(svc, task_id): raise HTTPException(status_code=409, detail=_TASK_LEVEL_BUSY_DETAIL)`。

**测试**（`backend/tests/test_video_gen_service.py` 或新 `backend/tests/test_draft_audio_inflight.py`）

- [x] `test_generate_draft_audio_skips_duplicate`：并发调两次 `_generate_draft_audio`（impl 用桩）→ impl 只被调用 1 次。
- [x] `test_trigger_draft_audio_returns_already_running`：先让 impl 挂起，再 POST `/generate-audio` → 200 `{"status": "already_running"}`。
- [x] `test_draft_audio_inflight_released_after_failure`：impl 抛异常 → 集合已清空 → 再次触发正常执行（证明 `finally` 生效）。

### Task 1.7 — M9 后端半：GET storyboard 合并 `audio_regen_running`

- [x] 路由 GET 合并 payload 的那段（`storyboard["audio_ready"] = ...` 附近，~1647）加一行 `storyboard["audio_regen_running"] = bool(payload.get("audio_regen_running"))`。
- [x] 注释：课程分镜页的 `batchAudioRunning` 原来读冻结的 task payload（`enabled:false`），改读这个实时字段（前端半在 PR3）。

**测试**：`test_video_gen_preview_state.py::test_get_storyboard_exposes_audio_regen_running`（payload 有 / 无该键两种）。

### Task 1.8 — 补齐测试缺口（后端侧）

- [x] `_ids_blocked_409` 覆盖：parametrize 五个端点（preview 2884 / preview-all 3019 / regenerate 3394 / dismiss 3545 / regenerate-audio 4069），断言「盘面缺 id + 任务级管线在途 → 409 且不是 500」。
- [x] `_write_entry_snapshot`（172）服务的另外两个入口（`regenerate_frame_prompt` 2377、`upload_frame_visual` 3725）各补一条「旧分镜补 id 后按 id 定位」断言。
- [x] `_required_index`（service 522）三条分支（正常 / 缺 index / 非 dict）各一条断言——**先读函数再写**。
- [x] `tests/test_preview_all_endpoint.py:324`：给 `_Svc` stub 补 `_update_storyboard`（或把断言改成它真正想测的对象），让「只读一次」不再是被 `except Exception` 吞掉的 `AttributeError`。
- [x] `owns_round` 的「过 10 分钟折算线」分支：加一条不经过 `_clear_old_errors` 的直接单测（`frame_rounds.owns_round` + `_frame_state_is_stale` 组合），钉住这一支。

### Task 1.9 — 文档订正（PR1 范围；逐条精确锚点见**附录 A**）

- [x] **A1 + A2**：`docs/plans/2026-12-08-video-gen-frame-op-identity-plan.md` 的 D17 行（:50）两处「三个渲染入口预检都对在途预览 / 重生 409」→ 改成「在途**预览**三入口都有预检；在途**重生**只有 `/recompose` 与 `/re-render` 有，`/render` 原先缺，2026-12-09 复核批补上」。
- [x] **A5**：`docs/changelog/changelog-2026-12-08-video-gen-frame-identity-pr1b.md:203` 的「regenerate 入口的窄窗口行为变化」补订正——该 409 只对**盘面帧 id 缺失**的旧分镜成立；带 id 的分镜上帧级三入口原先只看 `_active_tasks`，已改成认 `_task_level_pipeline_active`。
- [x] **A6**：`backend/docs/VIDEO_GEN_NOTES.md` 轮次协议段补「重生通道上模式与在途那一轮不同 → 409『该镜正在以另一种模式重新生成，请等待完成后再操作』」。
- [x] **A3 / A4 / A7 不在本 PR**：A3 依赖 PR3 的 `networkMode`、A4 要等 PR1–PR3 全合入、A7 同时覆盖 PR2 的 M4（同一锚点被两个 PR 先后改会脆）。本 PR 的 changelog 里先把这批的用户可感知行为记全：GET 折算跳过在途帧、在途重生改帧输入 / 改字幕 / 改配音设置 → 409、草稿配音防重。
- [x] 新建 `docs/changelog/changelog-2026-12-09-video-gen-frame-identity-review-fixes-pr1.md`：状态头 + ≤5 行 TL;DR + **验收记录**（每行 `命令 → 实际输出关键行`）+ 用户可感知变更（哪些操作从 200 变 409、各文案）+ 未验证边界。

### Task 1.10 — PR1 收口

- [x] 跑 §0.3 全部门禁，把实际输出关键行贴进 changelog 的验收记录。
- [x] `git add` → commit（`fix(video-gen): 受理与读出守卫——/render 补在途重生预检、帧级三入口认任务级启动中、模式不同不再加入、在途重生禁改帧输入/字幕/配音设置、GET 折算跳过在途帧、草稿配音防重`）→ push → `GH_REPO=littlebear2020/SuperTrainerAgent gh pr create --draft`（标题 = 批次摘要，正文带本计划与 changelog 链接）→ 自查绿后 `gh pr ready` → 等 AI 评审 + PR 侧 CI（后台完成通知驱动，**不轮询**）→ 按 §0.1 的轮次规则处置 → `gh pr merge --rebase`。

---

## 4. PR2 — 后端·写回与重排

**分支**：`frame-review-fixes-pr2`（基于 main；PR1 合入后 rebase，两者在 `routers/video_gen.py` / `service.py` 有重叠但改动区域不同，冲突按符号名解）。**文件**：`backend/app/gateway/video_gen/frame_ops.py`、`backend/app/gateway/video_gen/service.py`、`backend/app/gateway/routers/video_gen.py`、`backend/tests/{test_frame_id_addressing,test_frame_reorder,test_video_gen_service,test_video_gen_edit_effectiveness}.py`、新 changelog。

**接口约定**

- `frame_ops.moved_index(old_idx: int, cur: int, insert_pos: int) -> int`
- `frame_ops.remap_shot_table_after_reorder(rows: list[dict] | None, cur: int, insert_pos: int) -> list[dict] | None`
- `_adjust_index` 从 router **删除**（唯一调用点是重排的分组重映射）。

### Task 2.1 — M1 + M10：重排按**实际位移**重映射分组与调度表

- [x] `frame_ops.py` 末尾新增（算法照抄，勿改语义）：

  ```python
  def moved_index(old_idx: int, cur: int, insert_pos: int) -> int:
      """帧重排后旧下标 → 新下标，按**实际位移**算（不看请求里的 from/to）。"""
      if old_idx == cur:
          return insert_pos
      if cur < insert_pos:
          # 前移：原 (cur, insert_pos] 的帧整体左移一位
          return old_idx - 1 if cur < old_idx <= insert_pos else old_idx
      # 后移：原 [insert_pos, cur) 的帧整体右移一位
      return old_idx + 1 if insert_pos <= old_idx < cur else old_idx


  def remap_shot_table_after_reorder(rows: list[dict] | None, cur: int, insert_pos: int) -> list[dict] | None:
      """帧重排后的 shot_table 同步：行仍绑原帧，frame_index 按实际位移重映射。无表原样返回。"""
      if not rows:
          return rows
      for r in rows:
          fi = r.get("frame_index")
          if isinstance(fi, int) and not isinstance(fi, bool):
              r["frame_index"] = moved_index(fi, cur, insert_pos)
      return rows
  ```

- [x] router：删除 `_adjust_index`（3923-3945）；`_reorder_updater`（~3994-4014）里分组重映射改成 `group["frame_indices"] = sorted(moved_index(fi, cur, insert_pos) for fi in group.get("frame_indices", []))`，并在其后加：

  ```python
  if data.get("shot_table"):
      data["shot_table"] = remap_shot_table_after_reorder(data["shot_table"], cur, insert_pos)
  ```

  import 加 `from app.gateway.video_gen.frame_ops import moved_index, remap_shot_table_after_reorder`；docstring 里「remapped via `_adjust_index`」改成「按实际位移（`frame_ops.moved_index`）」。
- [x] **不要**改边界检查：`x_frame_id is None and frm >= n_frames`（3991）在分组改用 `cur` 之后已无害（过期 `frm` 不再参与任何映射）；在注释里写清这一点。
- [x] 补注释解释两个旧映射漏掉的场景：`cur != frm`（过期页面带 `X-Frame-Id`）与 `from == to`（帧仍会移到 `to - 1`）。

**测试**

- [x] `backend/tests/test_frame_id_addressing.py::test_reorder_with_frame_id_remaps_groups_by_actual_move`：夹具**带 `scene_groups`**；请求 `from_index` 指向 A、但 `X-Frame-Id` 指向 B → 断言 B 落到实际位移后的位置，且每个 group 的 `frame_indices` 恰好覆盖原属帧、值域 `0..n-1` 无重复。
- [x] `::test_reorder_from_equals_to_still_remaps_groups`：`from == to` → 帧仍移动（`insert_pos = to - 1`），分组随之更新（旧映射在此返回恒等 → 断言不再恒等）。
- [x] `backend/tests/test_frame_reorder.py`：加一条 `shot_table` 重排用例（行内容不变、只改 `frame_index`；无表时零变化）。
- [x] `backend/tests/test_video_gen_service.py`：把 `test_adjust_index_*` 五条替换成 `test_moved_index_*`（noop / 前移 / 后移 / 相邻前移 / `test_moved_index_uses_actual_move_not_request_from_to`）。

### Task 2.2 — H2：拆帧首段继承父帧 id + 承接盘上扩展键

- [x] `service.py` `_split_long_narration_frames`（3759）：在段循环里 `landed == 0` 分支（`new_frame.actual_visual_duration = frame.actual_visual_duration` 旁边）加 `if frame.id: new_frame.id = frame.id`；注释写明「首段语义上就是父帧（只缩短旁白），id 必须连续，否则在途预览 / 重生的按 id 写回全部落空」。
- [x] `_persist`（3878）改成三步：① 覆盖前先快照 `old_by_id = {f.get("id"): f for f in (data.get("frames") or []) if isinstance(f, dict) and f.get("id")}`；② `data["frames"] = [asdict(f) for f in new_frames]` + `ensure_frame_ids(data)`（保持原样）；③ 对每个 `raw["id"] in old_by_id` 的帧，把旧帧有、新帧没有的键补回去：`for k, v in old_by_id[raw["id"]].items(): raw.setdefault(k, v)`（只补**缺失键**——`graphic_spec` / `visible_*` 是 dataclass 字段、已在 `asdict` 里且为 `None`，**不会**被覆盖，「故意不透传」的决定不受影响）。随后 `f.id = raw["id"]` 的回填循环保持不变。
- [x] 注释写明这一步同时修掉「整文件写盘丢原始键」在这一条路径上的表现（协议键 `preview_op_id` / `preview_round` / `regen_*` / `regen_failed_stage` / `visual_committed` 不再被 `asdict` 抹掉），并说明**只**覆盖拆帧路径，其它整文件写盘路径仍在 backlog。
- [x] 更新 `_split_long_narration_frames` docstring：补「首段继承父帧 id 与盘上扩展键；在途预览提交点会因 `graphic_spec`/`visible_*` 变空而判 `input` → 落可见 error 终态（不再静默）」。

**测试**（`backend/tests/test_video_gen_service.py` 或新 `backend/tests/test_frame_split_identity.py`）

- [x] `test_split_first_segment_inherits_parent_id_and_extra_keys`：父帧带 `id` + `preview_op_id` / `preview_round` / `preview_state="running"` / `regen_failed_stage="tts"` → 拆帧后首段 `id` 与父帧相同且四个扩展键都在；第二段 `id` 是新的且无这些键；未被拆的帧保留自己的扩展键。
- [x] `test_split_first_segment_keeps_graphic_spec_none`：`graphic_spec` 在父帧有值 → 首段仍为 `None`（证明 `setdefault` 没有把「故意不透传」的字段救回来）。
- [x] `test_split_keeps_root_pending_regen_frames`：根级 `pending_regen_frames` 拆帧前后不变（`data` 只替换 `frames`）。
- [x] `test_preview_commit_after_split_is_visible_not_silent`：对「首段继承 id 但指纹变了」这一情形，断言 `_preview_commit_fingerprint(首段) != _preview_commit_fingerprint(父帧)` 且差异落在输入组（→ 提交点走 `input` 分支、落 `preview_state=error`，不是 `gone` 静默）。

### Task 2.3 — M4：批量配音写回不再吃掉途中被改的帧

- [x] `service.py` `regenerate_all_audio`（2231）：在 `by_index = {...}` 之后加 `drifted: list[int] = []`；`_writeback`（2323）里在「失败 / 跳过帧 `continue`」之后加：

  ```python
  if f.get("narration") != new.narration:
      drifted.append(new.index)
      continue  # 旁白已变：按旧旁白合成的音不写回
  ```

  pending 过滤改成 `data["pending_regen_frames"] = [i for i in pend if i not in succeeded or i in drifted]`；`_update_storyboard` 之后加一条 `logger.warning("regenerate-audio: narration changed during bulk dubbing for frames %s (task %s); kept their pending markers", drifted, task_id)`。
- [x] 注释说明：改旁白端点只挡**已在跑**的帧，尚未开跑的帧仍可改；本帧保留 pending → recompose / re-render 守卫继续 409 引导用户重配该帧。

**测试**：`backend/tests/test_video_gen_edit_effectiveness.py::test_t6f_narration_edited_during_bulk_keeps_pending_and_old_audio`（入口快照后、writeback 前改某帧旁白 → 该帧 `audio_path` / `duration` / `srt` / `speech_duration` 保持旧值、`pending_regen_frames` 仍含该 index、其余帧正常写回）。

### Task 2.4 — PR2 收口

- [x] §0.3 门禁 + changelog `docs/changelog/changelog-2026-12-09-video-gen-frame-identity-review-fixes-pr2.md`（含验收记录、用户可感知变更：重排在过期页面不再写坏分组 / 调度表；拆帧后不再静默丢预览；批量配音不再把改过的帧写成旧音）。
- [x] 文档订正 **A7**（附录 A）：`backend/docs/VIDEO_GEN_NOTES.md` 的「加入他人在途轮次」句——它同时覆盖 M7（GET 折算跳过在途帧）、M3/M5/N2（在途重生改帧输入 / 改字幕 / 改配音设置 → 409）与 M4（批量配音漂移），**放本 PR 一次改完**（PR1 只在 changelog 里记前两条）。
- [x] commit（`fix(video-gen): 写回与重排——重排按实际位移重映射分组与调度表、拆帧首段继承父帧 id 并承接扩展键、批量配音保留途中被改帧的 pending`）→ PR（draft → ready → 评审 → `--rebase` 合入）。

---

## 5. PR3 — 前端（挂载键 / 离线 / 课程页冻结标志 / E2E mock）

**分支**：`frame-review-fixes-pr3`（基于 main，与 PR1/PR2 文件不重叠，可提前开；**必须在 PR1 之后合入**）。**文件**：`frontend/src/core/video-gen/{hooks,types}.ts`、`frontend/src/components/workspace/video-gen/{video-gen-detail,video-gen-storyboard,video-gen-frame-strip,remotion-course-storyboard}.tsx`、`frontend/tests/e2e/utils/mock-video-api.ts`、`frontend/tests/unit/**`、新 changelog。

### Task 3.1 — M6 + N4：四处 `key={frame.index}` 改成 `key={frame.id ?? frame.index}`

- [x] `video-gen-detail.tsx:1169`（`FrameOpsPanel`）+ 1183 的注释（改成「按下标挂载时，增删 / 重排后换到该下标的那一帧会复用同一个实例（本地草稿、进行中的上传闭包都留在上面）→ 换帧必重挂」）。
- [x] `video-gen-storyboard.tsx:1593` 与 `:1618`（`FrameCard`，两处渲染分支都要改）。
- [x] `video-gen-frame-strip.tsx:523`（`ThumbClip`）。
- [x] 不要改 `selectedFrame`（仍是 index）：详情页在 ready/failed 态不能重排/删帧（重排 draft-only），保留现状并在注释里写明这个边界。

**测试**（`frontend/tests/unit/components/workspace/video-gen/`，新建 `storyboard-frame-key.dom.test.tsx` 或扩现有 `storyboard-insert-frame.dom.test.tsx`）

- [x] 分镜页：在帧 A 上打开旁白编辑框并输入草稿 → 触发重排（hook 层返回新帧序）→ 断言编辑框**不在**新帧序的同一 index 上保留旧草稿（实例已重挂）。
- [x] 帧条：`imgFailed` 不跨帧粘连（先让帧 A 的图加载失败，再重排，断言新落到该 index 的帧不显示失败占位）。
- [x] 详情页：选中帧 id 变化时面板重挂（`FrameOpsPanel` 的本地 state 不带到另一帧）。

### Task 3.2 — M8 + N5：付费 mutation 离线照常发（失败可见），不再静默补发

- [x] 在下列 hook 的 `useMutation({...})` 里各加一行 `networkMode: "always"`（注释统一口径：「离线也照常发，失败按既有重试/提示；默认 `networkMode: "online"` 会让 mutation 离线暂停、恢复联网后自动补发——用户点完关 Wi-Fi 再打开会在毫无提示的情况下突然开轮」）：
  `useSubmitVideo` 207、`useRenderFromDraft` 435、`useRegenerateFrame` 512、`useRegenerateAllAudio` 606、`usePreviewFrame` 705、`usePreviewAll` 761、`useRegenerateFramePrompt` 858、`useExtractScript` 1007、`useRecomposeTask` 1087、`useReRenderTask` 1109、`useGenerateStyleAnchor` 1197、`useGenerateCharacterSheet` 1306、`useRedoVimaxShot` 1421、`useGenerateAudio` 1446。
- [x] **不改** `query-client-provider.tsx`（D3 备选不做）；不改任何非付费 mutation。

**测试**（`frontend/src/core/video-gen/*.dom.test.tsx` 或 `frontend/tests/unit/core/video-gen/`）

- [x] 代表性三条（`usePreviewFrame` / `useRegenerateFrame` / `useRegenerateAllAudio`）：`onlineManager.setOnline(false)` + fetch 桩 → `mutate` 在一个 tick 内以网络错误 settle（**不是** pending 挂起），且 fetch 被调用过；`setOnline(true)` 后**不会**再补发一次。
- [x] 既有「失败按同一个 `Idempotency-Key` 重试 3 次后提示」的用例保持绿（证明 `networkMode` 没把重试链打断）。

### Task 3.3 — M9 前端半：课程分镜页读实时标志

- [x] `types.ts`：`StoryboardData` 加 `audio_regen_running?: boolean`。
- [x] `remotion-course-storyboard.tsx:803`：`const batchAudioRunning = storyboard?.audio_regen_running === true;`（替换 `task?.payload?.audio_regen_running`；该页的 `storyboard` 来自 `useStoryboardWithAudioPolling`，:878），注释写明「task 查询拿到一次即 `enabled:false`，标志被冻结；改读随 storyboard 轮询的实时字段（PR1 后端已合并 `audio_regen_running`）」。
- [x] 确认 `decideOpStep` 那个 effect 的依赖数组（`batchAudioRunning` 已在里面）无需其它改动；`gone` / `superseded` 分支（967-971）保持静默收口不变。

**测试**：`remotion-course-storyboard.dom.test.tsx` 加一条——storyboard 响应带 `audio_regen_running: true` 时，批量在途期间逐帧重生不弹「帧 N 配音已更新」；`false` 时照常。

### Task 3.4 — E2E mock 与后端同口径（不做会假绿）

- [x] `mock-video-api.ts` 帧重生入口：在 `already_running` 分支里、写入 `aliases` 之前加——`if (entry.mode && entry.mode !== mode) return reject(409, { detail: "该镜正在以另一种模式重新生成，请等待完成后再操作" });`（与 PR1 Task 1.2 逐字一致）。
- [x] 补 `regen_state === "running"` 分支（与 `backend/app/gateway/video_gen/visual_availability.py:197` 同口径），修掉「mock 202 / 生产 409」。
- [x] 新增 `/preview-all` 与 `/regenerate-audio` 两条 mock 路由，返回 D8 形状（批量登记的帧 `round: null`、`mode: "audio_only"`），让 `round: null` 这一形状首次有 E2E 覆盖。
- [x] storyboard GET 响应补 `audio_regen_running`（Task 3.3 依赖）。
- [x] 重排 mock 的负例（越界 / 过期 `from_index` + `X-Frame-Id`）——若成本超过半小时，改为登记 backlog，不硬塞。

**测试**：扩展现有 video-gen 帧操作 spec（先 `ls frontend/tests/e2e | grep -i video` 定位），至少一条断言「在途 audio_only 时点重生画面 → 409 提示，不出现『配音已更新』」。

### Task 3.5 — PR3 收口

- [x] `cd frontend && pnpm check && pnpm test`（E2E 若本地可跑则跑定向 spec；CI 侧由 PR 矩阵覆盖）+ 根 `make check` + docs 检查。
- [x] changelog `docs/changelog/changelog-2026-12-09-video-gen-frame-identity-review-fixes-pr3.md`（验收记录 + 用户可感知变更：离线点击会立刻失败并提示，不再悄悄补发；换帧必重挂；课程页批量配音标志实时）。
- [x] 文档订正 **A3**（附录 A）：2026-12-08 计划 :320 的生效验证② 补上「依赖前端帧级 mutation 的 `networkMode: "always"`；修前默认 `online` 会静默暂停、恢复联网后突然补发」——本 PR 落地后才成立。
- [x] commit（`fix(video-gen): 前端——四处挂载键改帧 id、付费 mutation 离线照常发并可见失败、课程页批量配音标志改实时、E2E mock 与后端同口径`）→ PR → 合入。

---

## 6. PR4 — 收尾 docs（纯 docs，直推 main）

- [x] `docs/findings-backlog.md` **追加** 8 条（格式 `- [ ] 2026-12-09 帧身份复核：<一句话> + 指针`）：
  ① `write_storyboard_file` 非原子写（backlog:129 只覆盖「不持写锁」那一半）；② 重生链路内部落盘仍按 index；③ `_delete_frame` 整文件回写；④ 稳定错误码缺失；⑤ mock 里 `4096` 魔法数字；⑥ `frameDeleteRequests` 用途；⑦ `{frameIndex; frameId?}` 重复 8 次；⑧ `frame.id ??= mockFrameId(i)`。**只追加，不改既有行**（worktree 里是已提交版本；主 clone 有用户 18 行未提交改动，同步 main 时会撞「本地改动会被覆盖」，见 §9 的配方）。
- [x] **A4**（附录 A）：`docs/plans/2026-12-08-video-gen-frame-op-identity-plan.md` 的「未修的已知项」行后追加一行「2026-12-09 复核批（已修，见该批 changelog）：…」——**必须等 PR1–PR3 全部合入后再写**，否则会描述尚未合入的行为。
- [x] 同文件 :335「与计划的偏差」把 `owns_round` 守卫放宽排到「PR5 多删一个测试文件」之前；:303 补一句「knip 对类型符号结构性看不见，不能单独作删除判据」。
- [x] `backend/docs/VIDEO_GEN_NOTES.md` 补「两种禁止部署形态的用户可见表现」：新前端 + 旧后端 = 每次点击立即提示「分镜正在更新，请稍后再试」且不发请求（帧无 id）；后端回退但盘上已有 id = 每轮只能等到 5 分钟超时。
- [x] 本计划状态头回填为「已执行」：合入的 PR 号与 commit、changelog 链接、门禁汇总（`cd backend && make test` / `pnpm check && pnpm test` / `make check` / `check_docs_convention.py` 的实际输出关键行）、未验证边界、已知遗留。
- [x] `python3 scripts/check_docs_convention.py` 通过 → commit（`docs(video-gen): 帧身份复核批收尾——补登 8 条 backlog、订正 2026-12-08 计划两处、记录禁止部署形态的用户可见表现、回填执行状态`）→ 直推 main。

---

## 7. 全局验收（每个 PR 的 changelog 都要有「验收记录」节）

| 命令 | 期望 |
|---|---|
| `cd backend && make test` | 与基线相比**无新增 failed**（记录 passed / skipped 数字） |
| `cd backend && python -m pytest tests/test_frame_id_addressing.py tests/test_frame_reorder.py tests/test_frame_regenerate_target_outcome.py tests/test_task_level_preview_guard.py tests/test_video_gen_preview_state.py tests/test_video_gen_edit_effectiveness.py tests/test_video_gen_subtitle_edit.py tests/test_video_gen_service.py -q` | 全绿 |
| `cd frontend && pnpm check` | 0 errors（warnings 数与基线相同） |
| `cd frontend && pnpm test` | 全绿（记录文件数 / 条数） |
| `make check` | 通过 |
| `python3 scripts/check_docs_convention.py` | 通过 |

行为级断言（**本批是行为变更批，必须 ≥1 条**）：PR1 的三入口 409 与 GET 折算跳过在途帧、PR2 的重排分组实际位移与批量配音保留 pending、PR3 的离线失败可见与换帧重挂——都是「用户可感知行为」的端到端/组件级断言，不是签名断言。

---

## 8. 不要做

- 不要为了「顺手」把 H2 改成豁免拆帧导致的指纹差异（会破坏 `graphic_spec` 故意不透传的决定）。
- 不要把 M8 改成全站 `QueryClient` 默认值（D3 备选，需产品决定）。
- 不要给在途**预览**加 409（D2 已定：预览由 D16 指纹复核收口）。
- 不要改 `resume_draft` 接受的状态集合（`DRAFT, STORY_READY, "failed", "ready"`）——H1 是在路由层补预检，不是收紧 service 语义。
- 不要动 `selectedFrame` 的 index 语义、不要重构 `FrameCard` / `FrameOpsPanel` 的结构（只换 key）。
- 不要在 PR1/PR2 里顺手修 backlog 里的其它项（`upload_frame_visual` 不清 `regen_failed_stage`、批量配音 `skipped_frames` 不可见、`_cleanup_regen_orphans` 按帧号、整文件写盘的其它路径……）——只登记，不改。
- 不要部署、不要跑 live / 付费调用；不要读 `.env`。

---

## 9. 移交

- 执行侧默认**不 push、不开 PR 就不算完成**——本计划已授权走 §0.1 的 PR 评审流；收尾时回报：分支名、diff 统计、测试命令与结果、是否碰 `config_version`（本批应为「未碰」）、AI 评审各轮处置。
- 与用户主 clone 的交接：PR4 往 `docs/findings-backlog.md` 追加的 8 行会与主 clone 的 18 行未提交改动撞「本地改动会被覆盖」。**执行侧不要去动主 clone**；在最终汇报里把同步配方写给用户：先查 `HEAD..origin/main` 与脏文件的交集 → 只 stash 相交文件 → ff → pop（冲突按日期保留双方）→ `add`+`reset` 还原未暂存 → drop。
- 本计划给出的算法与 409 文案，与 2026-12-09 的一版参考实现一致（该版在 34 文件定向套件上 425 → 438 passed、全量失败集不变；`git apply --check` 在 `60fd08fc` 上干净）。**参考补丁不在仓库内**——2026-12-10 已核实 `/tmp` 里的补丁与文档订正脚本均已清空，不要去找它；文档订正改用附录 A 的精确锚点。

---

## 附录 A — 文档订正的精确锚点（7 处）

每条都按 `60fd08fc` 与 `e7a5ee6d` 核过「恰好出现 1 次」。执行时先 `grep -cF -- "<OLD>" <file>` 确认仍为 1 再替换；**`--` 不可省**（多条原文以 `-` 开头，会被 grep 当成选项）。任何一条计数 ≠ 1 就停手，先看是不是别人改过。

| 编号 | 归属 | 文件 |
|---|---|---|
| A1 / A2 | PR1 | `docs/plans/2026-12-08-video-gen-frame-op-identity-plan.md`（D17 行，:50） |
| A3 | PR3 | 同上（生效验证②，:320） |
| A4 | PR4 | 同上（「未修的已知项」行） |
| A5 | PR1 | `docs/changelog/changelog-2026-12-08-video-gen-frame-identity-pr1b.md`（:203） |
| A6 | PR1 | `backend/docs/VIDEO_GEN_NOTES.md`（轮次协议段） |
| A7 | PR2 | `backend/docs/VIDEO_GEN_NOTES.md`（「加入他人在途轮次」句） |

### A1 — 2026-12-08 计划 · qc_repair 那句

OLD

```text
（该行只处理 `qc_repair` 状态，三个渲染入口预检都对在途预览 / 重生 409），真实窗口在草稿期拆帧，见 D17。
```

NEW

```text
（该行只处理 `qc_repair` 状态），真实窗口在草稿期拆帧，见 D17。**r3（2026-12-09 复核订正）**：本句原先写的「三个渲染入口预检都对在途预览 / 重生 409」不成立——在途**预览**三入口都有预检，在途**重生**只有 `/recompose` 与 `/re-render` 有，`/render`（`resume_draft` 接受 ready / failed）原先没有，已由 2026-12-09 复核批补上；`qc_repair` 的结论本身不受影响。
```

### A2 — 2026-12-08 计划 · D17 行后半句

OLD

```text
，三个渲染入口预检都对在途预览与在途重生 409
```

NEW

```text
；三个渲染入口对在途**预览**都有预检，对在途**重生**只有 `/recompose` 与 `/re-render` 有——`/render` 原先缺，2026-12-09 复核批补上
```

### A3 — 2026-12-08 计划 · 生效验证②（PR3 落地后才成立）

OLD

```text
② 打开浏览器开发者工具把网络切成 offline 后点预览 → 自动重试 3 次后提示；
```

NEW

```text
② 打开浏览器开发者工具把网络切成 offline 后点预览 → 自动重试 3 次后提示（依赖前端帧级 mutation 的 `networkMode: "always"`；修前默认 `online` 会静默暂停、恢复联网后突然补发）；
```

### A4 — 2026-12-08 计划 · 「未修的已知项」行（PR1–PR3 全合入后才写）

OLD

```text
- **未修的已知项**（都在 backlog）：D7 的已知边界、整文件写盘丢原始键、D17 的拆帧窗口、「重试用尽 / 本地超时之后继续跟到终态」的几个窄边界，以及评审 low。
```

NEW = OLD 原文保留，其后**另起一行**追加：

```text
- **2026-12-09 复核批（已修，见该批 changelog）**：`/render` 缺在途重生预检；帧级三入口只看 `_active_tasks` 的「启动中」窗口；模式不同仍「加入」在途那一轮；在途重生时仍可改帧输入 / 改字幕 / 改配音设置；批量配音期间旁白被改的帧被写回旧音并清 pending；GET 折算把本进程在途帧折成 error；重排的分组 / 调度表重映射（`_adjust_index` → `frame_ops.moved_index`）；面板按下标挂载；离线时付费 mutation 静默暂停。
```

### A5 — PR1b changelog · regenerate 入口窄窗口

OLD

```text
- **regenerate 入口的窄窗口行为变化**：任务级管线「启动中」时由放行变 409（偏差 ④）。
```

NEW

```text
- **regenerate 入口的窄窗口行为变化**：任务级管线「启动中」时由放行变 409（偏差 ④）。**2026-12-09 复核订正**：这条只对**盘面帧 id 缺失**的旧分镜成立（`_frame_ids_ready` 的 guard 只在 `frame_ids_missing` 时才被咨询）；带 id 的分镜上，帧级三入口（regenerate / dismiss / regenerate-audio）原先只看 `_active_tasks`，任务级管线「启动中」的那段窗口里仍会放行——2026-12-09 复核批已把这三处改成认 `_task_level_pipeline_active`。
```

### A6 — VIDEO_GEN_NOTES · 轮次协议段

OLD

```text
（批量预览 / 批量配音登记时还没开轮，`round` 为 `null`）。`started_at` 留给旧前端。
```

NEW

```text
（批量预览 / 批量配音登记时还没开轮，`round` 为 `null`）；**重生通道上模式与在途那一轮不同 → 409**「该镜正在以另一种模式重新生成，请等待完成后再操作」（2026-12-09 复核批）。`started_at` 留给旧前端。
```

### A7 — VIDEO_GEN_NOTES · 「加入他人在途轮次」句（PR2 一次改完）

OLD

```text
「加入他人在途轮次」的响应丢失、且那一轮在重试到达前已结束 → 当作新请求开新轮。
```

NEW

```text
「加入他人在途轮次」的响应丢失、且那一轮在重试到达前已结束 → 当作新请求开新轮；GET 折算跳过本进程在途登记里的帧（>10min 仍在跑的一轮不再被折成 error）；在途重生期间改帧输入 / 改字幕 / 改配音设置 → 409；批量配音期间旁白被改的帧不写回、保留 pending（2026-12-09 复核批）。
```
