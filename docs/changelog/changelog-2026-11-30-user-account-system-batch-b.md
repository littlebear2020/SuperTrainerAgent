# 用户账号系统 Batch B：前端用户身份与管理界面（2026-11-30）

> **状态**：已执行（PR B #77 于 2026-12-01 rebase 合入 main，合入提交 `2c50eacd`；Task 6–8 全部完成；PR A #76 合入提交 `e393115b`）。对应计划 `docs/plans/2026-11-28-user-account-system-plan.md`；Batch A（后端身份与管理接口）、Batch C（预建/重置与强制改密，PR C #78，`6aff117a`）各有独立 changelog。未部署，未调用付费 API。
> **TL;DR**：本批落地账号身份的前端——共享身份层（用户名/邮箱前缀回退、受保护头像 URL 校验、`requiresPasswordSetup`）、统一的账户 API 封装与 `UserAvatar`、个人资料设置（改用户名、传/删头像）、登录页“忘记密码”提示、设置内“用户管理”（搜索、分页、资料纠错、代传/代删头像）；关键决策 = 新增 `User` 字段一律 `.nullish()` 且不加 zod `.default()`（否则 8 个 `initialUser` 夹具与 e2e 合成用户在 tsc 处红），管理端列表以 `user.id` 为隔离键、不跨账号留缓存；影响面 = `frontend/src/{core/account,core/auth,components/workspace/settings,components/workspace}`、i18n 三件套与登录页，不动后端、不改配置 schema、不部署。

## 本批范围

- Task 6 前端用户类型、账户 API、共享身份与头像组件 / Task 7 个人资料、账号页 i18n 与忘记密码提示 / Task 8 设置内用户管理与资料纠错界面。
- 不含：预建账号、重置密码、强制改密页面（Batch C）；`createUserByAdmin` / `resetUserPassword` 等在 PR C 随组件一并加入，避免 PR B 留下 knip 判为未使用的导出。

## 计划执行中的裁定（Ruling）

- **`AccountApiError.code` 的取值**（Task 6）：网关给了结构化 code 就原样保留；否则为 `request_failed`（字符串 detail 的 403、Pydantic 列表形态的 422、nginx 的 HTML 错误页）、`network_error`（无响应，status 0）、`invalid_response`（2xx 但不符 schema）。nginx 超限的 HTML 413 因此带着 `status=413`，由 `describeAccountError` 统一按状态映射成「图片过大」，不会变成 JSON 解析异常。
- **管理端列表的 `email` 放宽为普通字符串**（Task 6）：`adminUserSchema` 覆盖了 `userSchema` 的 `.email()` 校验——一条遗留的非常规地址不应让整页列表解析失败（自助 `/me` 仍保持严格校验）。
- **共享 `ProfileEditor`**（Task 8）：个人资料页与管理员「编辑用户」弹窗的头像/用户名编辑机制完全相同，抽成一个组件而不是复制 ~120 行；调用方负责「写入并应用结果」（自助：`refreshUser`；管理端：替换该行，目标是自己时再 `refreshUser`），编辑器在回调**返回之后**才丢弃草稿，避免旧用户名闪回输入框。输入框显示 `draft ?? subject.username`，不在 effect 里同步（react-hooks ratchet 会把 `set-state-in-effect` 判新错误）。
- **不做前端 2MiB 预检**（Task 7）：服务端是唯一裁判——否则 UI 永远走不到网关契约化的 413，验收 #4「2MiB+1 由应用层返回契约化 413」就只能靠 API 脚本；前端只对用户名做同口径（码位）长度预检。
- **列表加载状态为派生量，不在 effect 里 `setState`**（Task 8）：`UserList` 持有 `loaded = {key, …}`，`key` 编码 `q/page/reload`；只有 `loaded.key === 当前请求 key` 才算数据，否则显示「加载中」——换页时上一页的行不会残留，迟到的旧响应也不可能显示。外层 `UserManagementPage` 以当前登录用户的 `user.id` 为 key 渲染 `UserList`：操作者变化时 React 在同一次提交里卸载旧列表（丢数据、abort 请求、迟到响应变空操作）。
- **Playwright 里「刷新后仍保持」用 `visibilitychange` 代替整页刷新**（Task 7）：e2e 的 SSR 是 `DEER_FLOW_AUTH_DISABLED` 的合成用户，整页刷新只会回到合成用户。真正的刷新 / 重新登录由 PR C 的隔离栈行为验收覆盖。另：管理员自编辑用例里 mock 的管理员行 id 必须与合成用户 id（`e2e-user`）一致，否则「目标就是当前登录管理员」的 id 比较为假——这一点是第一次跑 e2e 时用例变红才发现的，已在用例里写明原因。
- **存储断言用 spy，不读 `length`**（Task 8）：本机 Node 26 的 `localStorage` 全局不可用（`--localstorage-file` 未提供时只有警告），读 `length` 什么也证明不了；改为 stub `localStorage/sessionStorage` 并断言 `setItem` 从未被调用。

## 验收记录

- Task 6：`cd frontend && pnpm exec vitest run tests/unit/core/account tests/unit/core/auth tests/unit/components/workspace/workspace-nav-menu.dom.test.tsx` → `Test Files 7 passed (7)`、`Tests 91 passed (91)`。变异验证：`getSafeAvatarUrl` 改成 `startsWith("/api/v1/auth/users/")` → `profile.test.ts` 14+ 个拒绝用例真红（路径穿越、多余 query、缺/短/长/大写 `v`、片段、尾随换行、非 UUID id …）。
- Task 7：`pnpm exec vitest run tests/unit/components/workspace/settings "tests/unit/app/(auth)" tests/unit/components/workspace/workspace-nav-menu.dom.test.tsx tests/unit/core/account tests/unit/core/auth` → `Test Files 11 passed (11)`、`Tests 148 passed (148)`；i18n `node scripts/check_i18n_keys.mjs` → `i18n key 存活检测通过：761 个叶子全活。`（基线 717）。
- Task 8：同一组命令（含新增 `user-management-page` / `edit-user-dialog` / 9 段设置菜单）→ `Test Files 13 passed (13)`、`Tests 182 passed (182)`，且这 13 个文件输出无任何警告/噪声（全量日志里的 `ECONNREFUSED ::1:3000`、`blob:mock` 来自存量用例，与本批无关）；i18n → `782 个叶子全活`；`pnpm check:dead`（knip）→ 仅存量的 `knip.json` 配置提示。**变异验证**：去掉 `UserManagementPage` 的 `key={user.id}` → 「同帧清空」与「丢弃前一位管理员的迟到响应」两个用例真红；把 `settled` 改成总是取最近一次结果 → 「换页时不显示上一页的行」真红。
- Playwright（复用 `.next` 构建、手动起服务、用未入库的临时配置 `frontend/playwright.manual.config.ts`，以免每次都重跑 `pnpm build`）：`pnpm exec playwright test --config playwright.manual.config.ts tests/e2e/account-profile.spec.ts` → `7 passed`；`tests/e2e/user-management.spec.ts` → `8 passed`（第一次 `14 passed, 1 failed`：管理员自编辑用例的 mock id 与合成用户 id 不一致，见裁定，已修）。**变异验证**：让头像读取返回非图片 404 → 上传用例真红（头像回落成首字、`<img>` 不存在）；用「404 + 合法 PNG 字节」做的第一次变异**没有**变红（浏览器仍会解码合法图片），已换成非图片 body。
- 提交前门禁（Task 8 Step 5，先 `pre-commit run --files …` 无文件被改写，再跑全量）：`cd frontend && pnpm check` → `✖ 120 problems (0 errors, 120 warnings)`（与基线一致，本批 0 新增告警）、`All matched files use Prettier code style!`、`pnpm-check exit=0`；`pnpm test` → `Test Files 317 passed (317)`、`Tests 2401 passed (2401)`、`pnpm-test exit=0`。
- 性能预算（Task 8 Step 5）：`cd frontend && pnpm perf:check`（生产构建 + 路由资源量，与 `performance-budgets.json` 比对）→ `perf-check exit=0`；`/` JS 757242 B（预算 850000）、`/workspace/chats` JS 3303536 B（3750000）、`/workspace/chats/<id>` JS 3607425 B（4100000）、`/workspace/video-gen` JS 3628500 B（4100000）、`/workspace/writer` JS 3805403 B（4350000），各路由 CSS 均 ≤ 262808 B（预算 300000）。
- 后端全量回归（`git diff --stat 20104fdf HEAD -- backend` 为空：本批不含后端改动，此次是 PR A 之上的基线确认）：`cd backend && DEER_FLOW_HOME=<临时目录> CI=true uv run pytest tests/ -q -p no:cacheprovider -x -n 4` → `10885 passed, 96 skipped, 557 warnings in 588.97s (0:09:48)`、`pytest-full exit=0`。
- 根 `make check` → ruff `All checks passed!` + `1365 files already formatted`；前端 `✖ 120 problems (0 errors, 120 warnings)`、`All matched files use Prettier code style!`；knip 仅存量 `knip.json` 配置提示；`i18n key 存活检测通过：782 个叶子全活。`；`OK 仓库治理约定全过`；`make-check exit=0`。
- 评审跟进（PR #77 OCR 第 1 轮后，已改基到 `e393115b` 之上）：`cd frontend && pnpm exec vitest run tests/unit/components/workspace/settings tests/unit/components/workspace/workspace-nav-menu.dom.test.tsx tests/unit/core/account tests/unit/core/auth "tests/unit/app/(auth)"` → `Test Files 14 passed (14)`、`Tests 183 passed (183)`（先前 13 / 182，多出的 1 个文件 1 个用例就是新增的 `profile-editor.dom.test.tsx`；它在 `useId` 修复前真红：`AssertionError: expected 1 to be 2`）；先 `git add` 再 `pre-commit run --files …` → eslint / prettier / gitleaks `Passed`；`pnpm check` → `✖ 120 problems (0 errors, 120 warnings)`（基线不变）、`All matched files use Prettier code style!`、`pnpm-check exit=0`；`pnpm test` → `Test Files 318 passed (318)`、`Tests 2402 passed (2402)`、`pnpm-test exit=0`。随后把 `click` 参数收紧为 `HTMLElement`、未匹配请求默认改 404 之后整套重跑：同一组定向命令 `14 passed` / `183 passed`，`pnpm check` 同样 `0 errors, 120 warnings` + Prettier 通过 + `exit=0`，`pnpm test` 仍是 `318 passed (318)` / `2402 passed (2402)` / `exit=0`；`pnpm exec tsc --noEmit` 在收紧 `click` 后于 B、C 两个工作树上均 `exit 0`、0 个 `error TS`（先打印签名行确认改动已生效再跑）；C 工作树上另测 404 默认：`18 passed` 文件 / `334 passed` 用例。

## 未验证项

- **PR / CI / OCR**：#77 已创建，CI 与 OCR 的实际轮次与处置见「评审轮次」；改基到 main 之后的新头的 CI / OCR 结果与合入提交，合入后在收尾 docs 提交中补记。
- 真实浏览器 + 真实网关：刷新 / 重新登录后头像与用户名仍在、恰好 2MiB 经 nginx 被接受、2MiB+1 由应用层返回契约化 413 ——  Task 12 在隔离栈（真 gateway + Next + nginx）实测。e2e 里的网关是按契约写的 mock，不等同于真实网关。
- 普通用户看不到「用户管理」入口：由 Vitest 的角色门控用例覆盖；e2e 的 SSR 是合成管理员，构造不出普通用户会话。

## 范围外发现（未改动）

- `AuthProvider.refreshUser` 遇到网络异常会把 `user` 置为 `null`（既有行为）：资料保存成功后若恰好刷新失败，侧边栏会短暂显示为访客。本批沿用 `refreshUser`（计划要求复用、不另建平行状态），不顺手改。
- `tests/e2e/utils/locale.ts` 的 `E2E_BASE_URL` 默认端口是 3000，而 `playwright.config.ts` 默认 3107：未设置 `E2E_PORT` 时 `pinEnglishLocale` 的 cookie 会落在错误的 origin 上。本批 e2e 不依赖它（直接断言默认的中文文案）。

## 部署注意项

- 仅前端代码；依赖 PR A 的后端接口（`/api/v1/auth/me` PATCH、`/me/avatar`、`/users/{id}/avatar`、`/admin/users*`）。PR A 未部署前，设置页的资料/用户管理会 404。

## 评审轮次

- **PR 创建（2026-11-30）**：PR A 的 `gh pr create` 曾被 Claude Code auto 模式的快速分类器拒绝（`Blocked by fast classifier`，未给原因；按项目既有口径不重试、不换 `gh api` 写法绕路）；随后由用户创建 #76，并放行 `gh pr create` / `gh pr merge`；#77（base = A 的分支）由我创建。
- **PR A 的全新上下文评审未取得有效结果**：派出的评审子代理报告自述「无法读取 diff 包、无法运行 pytest」（3 次工具调用、约 2.7k tokens），其「问题清单」是未经核对的通用检查项，**不计作评审证据**。PR A 各关注点由我方测试与变异验证覆盖（见 Batch A changelog 验收记录），最终会在三批合并分支上重新派评审。
- **#77 首轮（head `7ba80be8`，base = A 的旧分支）**：CI 6/6 绿；OCR 第 1 轮 15 条 = 1 high + 3 medium（内联）+ 11 low（汇总）。每次 push 都会重跑一轮 OCR，发现数不单调；处置均写成 PR 评论，此处只记结论与依据。
- **改基（2026-12-01）**：#76 以 rebase 合入 main（`e393115b`）后，本分支 `git rebase --onto origin/main 20104fdf user-account-identity-frontend`（无冲突，4 笔提交换了 SHA）。#77 的 base 先改为 `main`、再 `--force-with-lease` 推送（顺序反了，#77 的 diff 会把 A 的全部改动再算一遍，OCR 也会重审一遍 A）。
- **处置·驳回（附证据）**：**high** `server.ts:106`「`must_change_password` 归入 `needs_setup` 造成 /setup↔/workspace 循环」——机制属实，但在 A+B 里不可达：非测试代码里没有任何写入点（`grep -rn must_change_password backend/app backend/packages/harness`：只有模型字段（默认 false）、序列化、仓储读取与建行时原样带上模型值、迁移默认值 false，没有任何一处把它置 true），预建 / 重置 / CLI 都在 PR C；只改 B 的 setup 页也解不了（旧 `/change-password` 清不掉该标记，完成接口 `complete-password-setup` 在 C），setup 页改用 `requiresPasswordSetup(user)` 已在 C 的 `e8ac1572`；计划「六」风险表也把 SSR 门与 PR C 绑定（“不得只回滚 PR C”）。**medium** `profile-settings-section.tsx:35`（刷新失败置 null）——`catch → setUser(null)` 是既有代码（对 AuthProvider 本批只在成功分支加了 schema 校验），计划 Task 7 要求复用 `refreshUser`，已列入「范围外发现」，backlog 随 PR C 的 Task 12 登记。**medium** `user-management-page.tsx:70`（editingId 不随列表清空）——编辑弹窗是 Radix 模态（打开时背景不可交互，该性质来自库的默认行为，本批没有单独写用例钉住），翻页 / 搜索在弹窗开着时点不到；换账号时 `UserList` 以 `user.id` 为 key 整体重建（含 `editingId`）；OCR 建议的「effect 里 `setEditingId(null)`」违反本仓 `react-hooks/set-state-in-effect: error`。**medium** `AuthProvider.tsx:73`（`refreshUser` 见强制标记不跳 /setup）——前提不成立：管理员重置会 bump `token_version`，已登录会话的下一次 `/me` 即 401（`refreshUser` 的 401 分支清 user 并跳登录）；「有效会话 + 强制标记」只出现在用临时密码重新登录之后，那条由登录页导向 /setup（PR C）；C 的隔离栈验收 #7 实测重置后两个旧会话的下一个请求立即 401。
- **处置·low（11 条）**：采纳 6——`dom-harness` 嵌套三元改为 `requestUrl()`；`click(element: HTMLElement)`（`tsc --noEmit` 在 B 与 C 两个工作树上均 0 错误，实测）；未匹配请求默认改 `404 {}`（AuthProvider 的 csrf 引导 `bootstrapCsrfToken` 只 `await fetch`、不看状态码；B 的 14 个文件 183 用例、C 的 18 个文件 334 用例在 404 下均绿，实测）；用户表头 `key` 改用稳定字段名；`ProfileEditor` 输入框 id 改 `useId()`（新增 `profile-editor.dom.test.tsx`，修复前先红：两个编辑器同挂时 `expected 1 to be 2`）；侧栏 tooltip 复用导出的 `GUEST_NAME`。婉拒 5——`AuthProvider` 解析失败 / `res.json()` 无保护（`res.json()` 本就在 `try` 内，抛出走既有的 `catch → setUser(null)`，与上面 medium 同属既有行为）；`"Unauthorized"` 字符串耦合（`core/api/fetcher.ts:85` 与 `core/uploads/api.ts:170` 是同一既有约定，本批不另立错误类）；`messages.ts` 缺 `avatar_not_found`（后端只在 `GET /users/{id}/avatar` 处理器内抛它，`auth_profile.py` 的 3 处 `raise _avatar_not_found()` 都在该函数里；头像由原生 `<img>` 加载、失败回退字母（计划 Task 6），不经 `describeAccountError`）；列表 effect 依赖冗余（effect 体里直接读 `query` / `page` / `requestKey`，`react-hooks/exhaustive-deps` 要求列出）；`types.ts` 的 6 个错误码「无消费者」（OCR 说得对：profile / admin 接口走 `AccountApiError.code`（字符串，由 `describeAccountError` 按字符串匹配），这 6 个 `AuthErrorCode` 成员没有类型化的消费者；但计划 Task 6 的 Interfaces 明定前端 `AuthErrorCode` 同步新增本批结构化错误码，故按计划保留——两套错误码体系并存是既有结构，本批不统一）。
- **第 2 轮及之后 / 合入提交**：合入后在收尾 docs 提交中补记。
