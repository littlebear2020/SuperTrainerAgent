# Video-gen 帧稳定身份 PR3：前端单帧请求带 X-Frame-Id

> **状态**：已执行（2026-12-08；执行计划 `docs/plans/pending/2026-12-08-video-gen-frame-op-identity-plan.md` Task 3；分支 `video-gen-frame-identity-pr3` → PR #102 → main，rebase 合入 `f3a1134a`（2026-12-08T07:17:59Z）；未部署、未调用付费 API、未跑 live）。
> **TL;DR**：前端所有「不涉及轮次」的单帧写请求——保存 / 切视觉来源 / 改版式（同一个 PUT 帧端点）、删除帧、重排、上传替换、放弃重生、重生画面描述——都带上用户点的那一帧的 `X-Frame-Id`。过期页面上（另一个标签页删过帧）这些操作现在被后端以 409 固定文案拒绝，不再改到别的帧；遇到这个 409 时页面自动重新拉取分镜。
> **关键决策**：帧缺 id 时不发请求头（composing 期打开的旧分镜仍按 index，旧行为不变）；删除在点删除的那一刻定格帧 id（确认弹层期间分镜可能已被重拉）；三个原本以帧序号为 variables 的 hook 改成 `{ frameIndex, frameId }`。
> **影响面**：`frontend/src/core/video-gen/{types,api,hooks}.ts` 与 6 个调用点组件；新增 3 个测试文件（33 条）；3 个既有测试文件随签名迁移（只改调用形状与断言里的参数，不删用例）；E2E mock 的帧夹具补 id、PUT / DELETE 帧按 `x-frame-id` 定位。后端、预览 / 重生的判定逻辑一行未动。

## 做法

**`types.ts`**：`StoryboardFrameData` 增加 §3.1 的全部可选字段——`id?: string | null`、`preview_op_id?` / `preview_round?`、`regen_op_id?` / `regen_round?` / `regen_mode?`（轮次字段本批只声明类型，消费在 PR4 / PR5）。

**`api.ts`**

- 内部 helper `frameHeaders(frameId?: string | null)`：非空才返回 `{ "X-Frame-Id": frameId }`。
- 8 个函数末尾各加 `frameId?: string | null`：`updateStoryboardFrame`、`deleteFrame`、`reorderFrames`（= 被移动的那一帧）、`uploadFrameVisual`（FormData，不设 `Content-Type`，只多这一个头）、`dismissFrameRegen`、`regenerateFramePrompt`，以及同一个 PUT 帧端点的 `updateFrameLayout`、`updateFrameVisualSource`（偏差 ①）。
- `FRAME_GONE_MESSAGE`（后端 `_FRAME_GONE_DETAIL` 的逐字常量）与 `isFrameGoneError(err)`。

**`hooks.ts`**

- 对应 hook 的 variables 增加 `frameId?: string | null`。`useDeleteFrame`、`useDismissFrameRegen`、`useRegenerateFramePrompt` 原本是裸帧序号，改成 `{ frameIndex, frameId }`（偏差 ③）。
- `invalidateOnFrameGone(qc, taskId, err)`：遇到「帧已不在」的 409 时失效分镜查询。接进 5 个没有 settle 失效的 hook：删除、重排、上传替换、放弃重生、重生画面描述（偏差 ②）；`useUpdateStoryboardFrame` / `useUpdateFrameLayout` / `useUpdateFrameVisualSource` 本来就有 `onSettled` 失效，不需要。

**调用点**（6 个组件）：每处传 `frame.id`。分镜页的 `handleDeleteFrame` 在 await 确认弹层**之前**取帧 id；课程分镜页的 `PromptField` 多一个 `frameId` 透传；拖拽重排用 `frames[from]?.id`。`regenPromptMut.variables` 的两处比较随 variables 形状改为 `.frameIndex`。

**E2E mock**（`tests/e2e/utils/mock-video-api.ts`）：`MockStoryboardFrame` 加 `id`；`upsertStoryboard` 就地给缺 id 的帧按位置补 32 位十六进制（spec 与 mock 共用同一引用的现状不变，spec 夹具不用逐个改）；新增 `locateFrame`（带头按 id、盘上没有 → 409 固定文案；不带头按 index）；PUT 帧接上它；补上此前缺失的 DELETE 帧处理器（原来落到「Unhandled video API」404），新增帧带 id；记录 `frameDeleteRequests`（所带的 X-Frame-Id）。

## 与计划的偏差

① **多带 2 个 API 函数**：计划列了 6 个。`updateFrameLayout` 与 `updateFrameVisualSource` 打的也是 PUT `/storyboard/frames/{i}`，是 D3「PUT 帧」覆盖的同一个端点，课程分镜页与分镜页都在用——不带的话过期页面上改版式 / 切来源仍会落到别的帧。两个函数都在 PR3 的允许路径里。

② **409 后的重新拉取从删除扩到另外 4 个入口**：计划的 dom 用例只要求「删除 → toast 固定文案、分镜重新拉取」。另外 4 个 hook（重排 / 上传替换 / 放弃重生 / 重生画面描述）同样没有 settle 失效，遇到这个 409 会停在过期数据上，一并接上同一个助手。只在错误文案等于固定文案时触发：别的 409（如「任务正在合成中」）与 5xx 不触发（有用例钉住）。

③ **三个 hook 的 variables 从裸帧序号改成对象**：计划的写法是「variables 增加 `frameId?`」，对裸数字 variables 只能改成 `{ frameIndex, frameId }`。受影响的真实调用点 4 处（都在允许清单的组件里）。

④ **`src/` 里与 hook 同目录的 dom 测试随签名迁移**：`src/core/video-gen/hooks-regen-prompt.dom.test.tsx` 以 `renderHook` 方式真用 `useRegenerateFramePrompt`，`mutateAsync(3)` 改为 `mutateAsync({ frameIndex: 3 })`（只改调用形状，断言不动）。计划 Files 写的是 `frontend/tests/`，这个文件是受签名变更影响的既有用例。

⑤ **重生页的 draft 态重排没有带帧 id**：`video-gen-detail.tsx` 也调 `useReorderFrames`，但该文件不在 PR3 的允许路径里（在 PR5 的清单里）。`frameId` 是可选字段，这个调用点保持不动、照常编译；PR5 改该文件时补上。已登记为遗留项。

⑥ **多一个测试文件**：`tests/unit/core/video-gen/frame-gone-refetch.dom.test.tsx`（偏差 ② 的守卫：4 个 hook + 「别的失败不触发」）。

⑦ **计划 Task 3 没列变异步骤**，本批自选 7 点，见「变异记录」。

⑧ **PR2 的合入信息与评审结果在本批回填**（PR #101 已关闭，分支侧无法再推）。

## RED 清单

实现前 `pnpm exec vitest run tests/unit/core/video-gen/api-frame-id.test.ts tests/unit/components/workspace/video-gen/frame-id-precondition.dom.test.tsx tests/unit/core/video-gen/frame-gone-refetch.dom.test.tsx` → `Test Files 3 failed (3)`，`Tests 14 failed | 17 passed (31)`：

| 用例 | 基准上的失败表现 |
|---|---|
| `api-frame-id.test.ts`：8 个函数 ×「带帧 id → 请求头带 X-Frame-Id」 | `AssertionError: expected null to be '0123456789abcdef0123456789abcdef'`——多出来的 `frameId` 实参被忽略，请求头里没有帧身份 |
| `api-frame-id.test.ts`：上传替换只多一个 X-Frame-Id | `expected [] to deeply equal [ 'x-frame-id' ]` |
| `frame-gone-refetch.dom.test.tsx`：重排 / 上传替换 / 放弃重生 / 重生画面描述 | `expected null to be 'cccccccccccccccccccccccccccccccc'`；其中「重生画面描述」把整个对象当成了路径里的帧序号 |
| `frame-id-precondition.dom.test.tsx`：另一标签页删过帧 → DELETE 带 X-Frame-Id | `expected null to be 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'`。这条用例先断言「只发了 1 次 DELETE」与地址（基准上成立），再断言请求头——红在这里；toast 文案与重新拉取的断言排在后面，基准上没有走到（文案本来就会直显后端 detail，重新拉取是本批新加的，由变异 F4 / F6 钉住） |

基准上通过的 17 条是前后都必须绿的回归守卫：16 条「帧 id 为 null / 缺省 → 不带 X-Frame-Id」与页面级「帧缺 id → DELETE 不带头」。`frame-gone-refetch` 里「别的 409 / 5xx 不触发重新拉取」2 条是实现后补的守卫（防偏差 ② 的助手判得过宽），它的「改坏即红」由变异 F3 给出。

## GREEN

| 范围 | 命令 | 结果 |
|---|---|---|
| 计划 Step 2：3 个新文件 + `tests/unit/components/workspace/video-gen` | `pnpm exec vitest run <3 个新文件> tests/unit/components/workspace/video-gen` | `Test Files 57 passed (57)` / `Tests 417 passed (417)` |
| 前端全量 | `cd frontend && pnpm test` | `Test Files 335 passed (335)` / `Tests 2769 passed (2769)`，exit 0（main `23e9981c` 为 2736 + 本批 33） |

## 既有用例迁移（只改调用形状与断言里的参数，不删用例）

| 文件 | 改动 |
|---|---|
| `tests/unit/components/workspace/video-gen/storyboard-delete-frame-confirm.dom.test.tsx` | `toHaveBeenCalledWith(1)` → `toHaveBeenCalledWith({ frameIndex: 1, frameId: null })`（夹具帧无 id，点删除时定格为 null） |
| `tests/unit/components/workspace/video-gen/remotion-course-storyboard.dom.test.tsx` | 同上，`frameId: undefined`（课程页直接传 `frame.id`） |
| `src/core/video-gen/hooks-regen-prompt.dom.test.tsx` | `mutateAsync(3)` → `mutateAsync({ frameIndex: 3 })`（2 处，断言不动） |

全量第一遍只红了上面前两个文件的断言（`expected "vi.fn()" to be called with arguments: [ 1 ]`），没有抓到实现回归。

## 变异记录（临时改坏 → 跑红 → 按变异前的字节还原；未进提交）

`python3 /tmp/mutate_fe.py /tmp/pr3/mut-pr3.json`，每步断言锚点唯一：

| # | 变异 | 结果 |
|---|---|---|
| F1 | `frameHeaders` 永不带头 | KILLED，API 级 8 条 + 上传 Content-Type + hook 级 4 条 + 页面级 1 条全红 |
| F2 | 上传替换替浏览器设了 `Content-Type` | KILLED，「上传替换不替浏览器设 Content-Type」 |
| F3 | 「帧已不在」的判定不比文案（任何 Error 都算） | KILLED，「别的 409 / 5xx：不失效分镜查询」2 条 |
| F4 | `invalidateOnFrameGone` 从不失效 | KILLED，页面级 + hook 级 4 条 |
| F5 | 分镜页删除不传点删时定格的帧 id | KILLED，页面级过期页面用例 |
| F6 | `useDeleteFrame` 遇到帧已在不重新拉取 | KILLED，页面级过期页面用例 |
| F7 | 重排不把被移动帧的 id 带出去 | KILLED，hook 级重排用例 |

## 验收记录

- RED（见「RED 清单」）→ `Tests 14 failed | 17 passed (31)`
- GREEN（计划 Step 2）→ `Test Files 57 passed (57)` / `Tests 417 passed (417)`
- 迁移后的第一遍全量 `pnpm test` → `Tests 1 failed | 2766 passed (2767)`：唯一一条是我把迁移断言的期望写成了 `frameId: undefined`（分镜页点删除时是 `?? null`）→ 订正为 `null`
- 变异 `python3 /tmp/mutate_fe.py /tmp/pr3/mut-pr3.json` → `F1 … F7` 全部 KILLED，还原后 tsc 通过
- `cd frontend && pnpm check` → exit 0（eslint `✖ 120 problems (0 errors, 120 warnings)`，与基线相同、没有新增；prettier `All matched files use Prettier code style!`；tsc 通过；knip 通过）
- `cd frontend && pnpm test` → `Test Files 335 passed (335)` / `Tests 2769 passed (2769)`，exit 0
- `cd frontend && E2E_PORT=3257 pnpm test:e2e` → `250 passed (2.9m)`、`3 skipped`，exit 0（E2E mock 的帧夹具带 id、PUT / DELETE 帧按 `x-frame-id` 定位之后全绿）
- 根目录 `make check` → exit 0（backend ruff `All checks passed!`；frontend eslint 0 errors；prettier、knip 通过；i18n `829 个叶子全活`；docs convention OK）
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`

## 可感知变更

计划的 ④：在过期页面上编辑、删除、上传、重排已经变化的帧，返回「该镜已被删除或位置已变化，请刷新后重试」，不再改到别的帧上；页面随即自动重新拉取分镜。

## 未验证边界

- **未部署、未调用付费 API、未跑 live**。E2E 与组件测试全部 mock 后端 API。
- **重生页 draft 态重排不带帧 id**（偏差 ⑤），PR5 补。
- **插帧（POST frames）与静帧预览（T7 `still-preview`）仍按位置**：插帧是计划 D3 明确不加头的；静帧预览按内容 `cache_key` 寻址，不在本计划范围。
- **E2E mock 的帧 id 按位置补**：同一个 spec 重复 upsert 时同一位置拿到同一个 id；spec 自己带了 id 的保留。只有 PUT / DELETE 帧按 `x-frame-id` 定位，其余单帧端点在 PR4 随轮次协议一起补。

## 评审处置

**第 1 轮**（head `32b9a1e5`，CI 六项 pass：`e2e-tests` 11m19s / `frontend-unit-tests` 2m14s / `lint-frontend` 1m29s / `perf-budgets` 1m13s / `quick-checks` 21s / `review` 2m19s；PR 状态 CLEAN）：`OpenCodeReview` → `found 8 issue(s)`，无 `high`。以「无 `high` + CI 绿」合入的就是这个 head，没有为本 PR 再推一轮——4 条 `medium` 涉及的文件（`api.ts`、E2E mock）都在 PR4 的允许路径内，而且 PR4 本来就要改这两个文件，修复作为 PR4 开头的两笔 commit 落地（见 `changelog-2026-12-08-video-gen-frame-identity-pr4.md`「PR3 评审跟进」）。处置评论：https://github.com/littlebear2020/SuperTrainerAgent/pull/102#issuecomment-7509341376

| # | 级别 | 发现 | 处置 |
|---|---|---|---|
| 1 | medium | `isFrameGoneError` 按错误文案匹配，且对不带状态码的普通 `Error` 也放行——因为 `updateStoryboardFrame` 等 5 个 API 函数 `throw new Error(detail)` 丢了 status；建议后端在响应里带稳定错误码 | 部分采纳，随 PR4 修：7 个函数改为抛 `VideoApiError(detail, status)`，判定收紧为「`VideoApiError` 且 409 且文案等于固定文案」（评审列了 5 个，`reorderFrames` / `dismissFrameRegen` 同样丢 status，一并改）。错误码婉拒：计划 D3 与 Global Constraints 把固定文案定为契约，后端不在前端批次的范围内；登记 backlog（收尾批次） |
| 2 | medium | E2E mock 的 PUT 帧在不带头且 index 越界时回 200 + 原分镜，线上回 400 | 随 PR4 修（越界回 400 `frame_index N out of range`） |
| 3 | medium | E2E mock 只在 PUT / DELETE 帧上解析 `X-Frame-Id`；reorder / upload-visual / dismiss / regenerate 的处理器忽略该头，过期页面上的 409 路径在 E2E 里成了盲区 | 随 PR4 修 reorder / upload-visual / dismiss，并补「过期页面上传替换」E2E 钉住；`preview` 路由是 PR4 的计划项、`regenerate` 路由是 PR5 的计划项（协议 §3.4） |
| 4 | medium | E2E mock 的 DELETE 帧在 index 越界时回 200 `deleted`（假成功），线上回 400 `Invalid frame index` | 随 PR4 修 |
| 5 | low | mock 里 `4096` 是魔法数字，正确性依赖「夹具帧数 < 4096」 | 登记 backlog（收尾批次） |
| 6 | low | mock 里 `frameDeleteRequests` 的类型在接口与实现里重复声明 | 登记 backlog（收尾批次） |
| 7 | low | `{ frameIndex; frameId? }` 这一形状在 hooks.ts 里重复声明 8 次，可抽 `FrameRef` | 登记 backlog（收尾批次）；PR4 / PR5 改 hook 签名时一并评估 |
| 8 | low | mock 的 `frame.id ??= mockFrameId(i)` 不补显式的 `id: null`，与注释「mock 的帧一律有 id」不符 | 登记 backlog（收尾批次）：显式 `null` 是为了模拟未迁移的帧，属有意保留，该改的是注释 |

合入信息与本节随 PR4 的批次回填（PR 已关闭，分支侧无法再推）。
