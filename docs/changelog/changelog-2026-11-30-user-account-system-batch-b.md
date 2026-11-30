# 用户账号系统 Batch B：前端用户身份与管理界面（2026-11-30）

> **状态**：未执行（执行中：PR B `user-account-identity-frontend`，Task 6–8；基于 PR A 分支 `user-account-identity-backend`）。对应计划 `docs/plans/2026-11-28-user-account-system-plan.md`；Batch A（后端身份与管理接口）、Batch C（预建/重置与强制改密）各有独立 changelog。未部署，未调用付费 API。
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

## 未验证项

- **PR / CI / OCR**：本批与 PR A 一样尚未创建 PR（见「评审轮次」），CI 与 OCR 都还没跑过。
- 真实浏览器 + 真实网关：刷新 / 重新登录后头像与用户名仍在、恰好 2MiB 经 nginx 被接受、2MiB+1 由应用层返回契约化 413 ——  Task 12 在隔离栈（真 gateway + Next + nginx）实测。e2e 里的网关是按契约写的 mock，不等同于真实网关。
- 普通用户看不到「用户管理」入口：由 Vitest 的角色门控用例覆盖；e2e 的 SSR 是合成管理员，构造不出普通用户会话。

## 范围外发现（未改动）

- `AuthProvider.refreshUser` 遇到网络异常会把 `user` 置为 `null`（既有行为）：资料保存成功后若恰好刷新失败，侧边栏会短暂显示为访客。本批沿用 `refreshUser`（计划要求复用、不另建平行状态），不顺手改。
- `tests/e2e/utils/locale.ts` 的 `E2E_BASE_URL` 默认端口是 3000，而 `playwright.config.ts` 默认 3107：未设置 `E2E_PORT` 时 `pinEnglishLocale` 的 cookie 会落在错误的 origin 上。本批 e2e 不依赖它（直接断言默认的中文文案）。

## 部署注意项

- 仅前端代码；依赖 PR A 的后端接口（`/api/v1/auth/me` PATCH、`/me/avatar`、`/users/{id}/avatar`、`/admin/users*`）。PR A 未部署前，设置页的资料/用户管理会 404。

## 评审轮次

- **PR 创建受阻（2026-11-30）**：PR A 的 `gh pr create`（`--base main --head user-account-identity-backend`，正文取自 `/tmp/ua-pr-a-body.md`）被 Claude Code auto 模式的快速分类器拒绝（`Blocked by fast classifier`，未给原因）。按拒绝提示与项目既有处置口径（见 memory「Auto 模式分类器的无理由拒绝」）**不重试、不换 `gh api` 等写法绕路**；CI 与 OCR 只在 push main / pull_request 上触发，没有 PR 就没有 CI/OCR。本批照常在从 A 分支开出的 `user-account-identity-frontend` 上推进，推送后由用户创建 PR（比较链接：`https://github.com/littlebear2020/SuperTrainerAgent/pull/new/user-account-identity-backend`、`…/pull/new/user-account-identity-frontend`），或为 `gh pr create` 放行后我再创建。
- **PR A 的全新上下文评审未取得有效结果**：派出的评审子代理报告自述「无法读取 diff 包、无法运行 pytest」（3 次工具调用、约 2.7k tokens），其「问题清单」是未经核对的通用检查项，**不计作评审证据**。PR A 各关注点由我方测试与变异验证覆盖（见 Batch A changelog 验收记录），最终会在三批合并分支上重新派评审。
