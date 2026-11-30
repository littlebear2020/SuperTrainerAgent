# 用户账号系统 Batch C：预建账号、密码重置与强制改密闭环（2026-11-30）

> **状态**：未执行（执行中：PR C `user-account-password-reset`，Task 9–12；基于 PR B 分支 `user-account-identity-frontend`）。对应计划 `docs/plans/2026-11-28-user-account-system-plan.md`；Batch A（后端身份与管理接口）、Batch B（前端身份与管理界面）各有独立 changelog。未部署，未调用付费 API。
> **TL;DR**：本批闭合「管理员预建普通账号 / 重置密码 → 一次性初始或临时密码 → 首登强制改密」：后端 `POST /admin/users`（管理员自设初始密码、可选预填用户名）、`POST /admin/users/{id}/reset-password`（12 位一次性临时密码，仅响应一次）、`POST /complete-password-setup`（拒绝复用当前密码）、AuthMiddleware 对强制会话 deny-by-default、认证列写回全部改为条件更新、CLI 与管理端共用同一重置方法；前端补创建/重置弹窗与强制改密页；关键决策 = 密码保密收敛到管理端 router 的 `route_class`（去掉每条 422 的 `input`/`ctx`），不靠逐字段声明；影响面 = `backend/app/gateway/{auth,routers}`、设置页与 setup/login 页、i18n，不动配置 schema、不部署。

## 本批范围

- Task 9 管理员预建普通账号、密码重置与一次性临时密码 API / Task 10 强制改密后端、CLI 与自助改邮箱收口 / Task 11 预建账号、强制改密页面与一次性密码弹窗 / Task 12 跨库、全量回归与行为级验收。
- 三批串行：PR A（Task 0–5，后端身份）→ PR B（Task 6–8，前端身份与管理）→ 本批。本批不得拆成只合后端或只合前端（PR B 的 SSR 认强制标记，旧 `/change-password` 不清它，只回滚 C 会造成 `/setup` 跳转循环）。

## 计划执行中的裁定（Ruling）

- **`AdminUserCreateRequest` 放在 `auth_admin.py`**（Task 9）：计划 Task 9 的文件清单没有 `models.py`（它只出现在 Task 10 的清单里），请求模型只被这一个路由使用，就近放置。
- **`validated_username` 从 `apply_username` 里抽出**（Task 9）：预建要复用「NFC → trim → 格式」校验与 `username_invalid` 的契约文案，但不能立刻写库；抽成 `auth_profile.validated_username`，`apply_username` 改为调用它（行为不变，`test_auth_profile_routes` / `test_auth_admin_users` 回归通过）。
- **强度规则单一来源在 `auth/password.py`**（Task 9）：`_COMMON_PASSWORDS` / `_password_is_common` 从 `routers/auth.py` 搬到 `auth/password.py`（公开名 `password_is_common`），并新增 `MIN_PASSWORD_LENGTH = 8` 与 `password_meets_policy(value: object)`；register / change-password / initialize 的 `min_length` 改引用同一常量。黑名单内容逐字不变，没有任何测试 import 过旧的私有名。
- **Pydantic 层的 422 不记管理操作日志**（Task 9）：`extra_forbidden`、邮箱格式非法、请求体不是 JSON 对象等在进入处理函数之前就被拒，操作根本没有开始；日志只记路由自己判定的拒绝（`email_required`、`initial_password_invalid`、`username_invalid`、`email_already_exists`、`username_taken`、`admin_target_forbidden`、`user_not_found`），这些都带 `reason` 且 `target_user_id=None`（创建）或目标 ID（重置）。
- **“DB race” 用请求中途抢写来确定性复现**（Task 9）：创建路径没有「先查再插」，唯一性只由 INSERT 兜底，所以竞态测试在 `hash_password_async` 期间让另一笔写入抢先占住邮箱/用户名，断言仍是契约化 409 而不是 500。
- **日志断言只开 INFO + 本仓库模块的 DEBUG**（Task 9）：`aiosqlite` 在 DEBUG 下会逐条打印 SQL 及其绑定参数（INSERT 里就有 `password_hash`），一旦在测试里整体打开 DEBUG，“日志不含哈希” 的断言会被第三方 DEBUG 误伤。默认部署不会产生这种日志；见下「范围外发现」。
- **`ChangePasswordRequest` 整个去掉 `new_email` 字段**（Task 10）：不是“保留字段再在路由里拒绝”，而是模型 `extra="forbid"`，未知字段（包括仍带 `new_email` 的旧前端）得到 FastAPI 默认的 `extra_forbidden` 422 列表。计划 Q5/Q17：系统内不再有任何改邮箱的途径。
- **`complete-password-setup` 的两层判定**（Task 10）：路由先按已加载用户判 `password_setup_not_required`（409）与 `password_reuse`（422，`verify_password_async(new, current_hash)`），再做条件更新；仓储方法的 `WHERE` 里仍带 `token_version = :expected AND (needs_setup OR must_change_password)`，未命中时重读用户区分 `UserNotFoundError` / `PasswordSetupNotRequiredError` / `PasswordStateConflictError`。变异验证时去掉仓储 `WHERE` 里的 `(needs_setup OR must_change_password)`，只有仓储层用例变红——HTTP 路径上路由层已先行拦截，该条件是纵深防御（直接调仓储方法的人也无法对非强制用户改密），保留的代价为零。
- **登出对已消失账号幂等**（Task 10）：`bump_token_version` 的 `UserNotFoundError` 在 logout 里吞掉——cookie 已清、没有可撤销的会话，登出本身应当成功。
- **允许名单按 `path.rstrip("/")` 比对**（Task 10）：与 `_is_public` 同一归一化，`/api/v1/auth/me/` 与 `/me` 等价；但 `/api/v1/auth/me-but-longer`、`GET complete-password-setup`、`PATCH /me` 均被拒（用例逐条钉住）。
- **CLI 核心抽成 `reset_password(sf, email)`**（Task 10）：计划 Step 2 允许“必要时把核心逻辑抽成接收 repo 的函数”；入参取 session factory，`_run` 只负责起停引擎。提示语改为 `Next login requires a password change; the email is unchanged.`（CLI 输出本来就是英文，沿用）。
- **两处旧单测随被删除的行为改写**（Task 10）：`test_authenticate_auto_rehashes_legacy_hash` 与 `test_logout_bumps_token_version_and_persists` 原先断言 `update_user` 被调用——这正是计划 Q18 要拿掉的整行写回；改为断言 `rehash_password_hash` / `bump_token_version` 被调用且 `update_user` 未被调用。另有 `test_authenticate_keeps_the_stored_hash_when_the_rehash_lost_the_race` 新增。
- **邮箱确认框只在确认时才挂载，不做常驻 `AlertDialog` + `open` 切换**（Task 11）：这是真实浏览器里才暴露的缺陷。Radix 把 overlay 与 content 作为两个独立节点各自 portal 进 `<body>`，二者在 DOM 里的先后是**挂载先后**而非树内顺序；确认框在上一次的退出动画还没播完时再次打开，旧的 content 节点被保留、新的 overlay 却追加在它后面——overlay 盖在按钮上，确认框自己的按钮点不动（Playwright：`alert-dialog-overlay intercepts pointer events`；诊断时 `elementFromPoint` 在按钮中心命中的是 overlay，而 content 的 `pointer-events:auto`、`z-index:50` 都正常）。触发条件是“确认创建→被拒（409）→马上改字段再提交”。happy-dom 没有动画，单测复现不了，所以回归保护是 e2e 的 `explains an email or username that is already taken`（修复前红、修复后绿，同一用例重复 6 次 24/24 绿）。代价：确认框关闭时没有退出动画。
- **强制改密页遇到 401 / `password_state_conflict` 时，用“说明 + 一键重新登录”替换表单，不自动跳转**（Task 11）：计划要求“提示重新登录并跳 `/login`，不停留在无法提交的表单”。自动跳转会让说明一闪而过（用户不知道为什么被踢回登录页）；表单被整体替换，所以不会停在无法提交的状态，跳转由一次点击完成。代价：多一次点击。为此 `completePasswordSetup` 不走 `core/api/fetcher`（它对 401 会直接 `window.location.href = /login` 并抛 `Unauthorized`，页面就没机会解释），改用同样带凭据与 CSRF 头的 `sendKeepingUnauthorized`；其余账户 API 仍走 fetcher。
- **登录页用 `loginResponseSchema` 读响应；读不出来就按“无待改密”进 workspace**（Task 11）：登录响应是 `{expires_in, needs_setup, must_change_password}`，注册响应是整个用户，所以两个标记都是可选的、未知键忽略；兼容升级前只带 `needs_setup` 的旧形态。读不出（非 JSON）时进 workspace 的代价只是多一跳——workspace 布局在服务端复核强制标记并重定向到 `/setup`，不是绕过。已认证的强制用户直接访问 `/login`（`(auth)/layout` 对 `needs_setup` 标签放行）同样去 `/setup`。
- **重置弹窗拿到的是行的快照，不是 `items` 里的 id**（Task 11）：弹窗正在显示一次性密码时，列表刷新（搜索、翻页、创建后刷新）可能不再包含该行；若弹窗按 id 现查就会被拆掉并丢掉密码。变异验证：把弹窗挂载条件绑定到“该行仍在列表里”→ `keeps showing a temporary password even if the list it came from refreshes underneath` 红。
- **创建成功的提示是页内可关闭的 `role=status` 区块，不用 toast**（Task 11）：管理员需要这个归一化后的登录邮箱去交付给用户，toast 几秒就消失；提示里只有邮箱、没有任何密码。
- **预建弹窗 / 重置弹窗都以“条件挂载 + 随 `UserList` 的 actor key 卸载”做隔离**（Task 11）：`UserList` 以 `user.id` 为 key，管理员 A→B 时旧列表与其上所有弹窗在同一次提交里卸载（密码随组件状态一起销毁，在途请求被 abort，迟到响应是空操作）。创建弹窗关闭后到达的成功响应仍会把**不含密码的账号**交给父级（账号已经在服务端存在，列表要刷新、提示要出现）；重置弹窗没有任何把密码交给父级的回调，唯一出口是 `onClose()`。
- **创建弹窗对“网关自己的 list 形 422”的解释**（Task 11）：表单里邮箱以外的字段都有结构化错误码，所以无码的 422 只可能来自网关比前端更严的邮箱校验——显示“邮箱格式不正确”。强制改密页同理：前端先挡 `<8 位`，所以 list 形 422 只可能是“太常见”，显示 `passwordTooCommon`。
- **三处表单共用 `core/auth/email.ts` 的 `looksLikeEmail`**（Task 11）：预建弹窗需要与登录页、首个管理员表单同一口径的邮箱形态检查，顺手把两处各自的正则副本收成一份，避免长出第三份。
- **强制改密页文案重写、删除 `yourEmailPlaceholder`**（Task 11）：旧文案“完成管理员账号设置 / 设置你的真实邮箱与新密码”在本批之后是错的（不再改邮箱、对象也不只是管理员）。`currentPasswordPlaceholder` 保留——账号设置里的普通改密表单还在用。i18n 叶子数 782 → 807。

## 验收记录

- Task 9 RED：`PYTHONPATH=. uv run pytest tests/test_auth_admin_user_create.py tests/test_auth_admin_password_reset.py -q` → 重置测试文件因 `TEMPORARY_PASSWORD_ALPHABET` 尚不存在而收集失败；单独跑创建测试 → `43 failed`（`405 Method Not Allowed`，路由缺失）；未做 `route_class` 时 `input` 回显真实存在：数组 `["…"]`、字符串 `"…"`、表单 `initial_password=…` 三种请求体都把密码整体放进 `input`，截断 JSON 的错误带 `ctx.error`。
- Task 9 GREEN：同一命令 → `60 passed`；加计划 Step 7 的回归 `tests/test_auth.py tests/test_logout_revocation.py tests/test_auth_middleware.py tests/test_auth_admin_users.py` → `203 passed, 2 warnings in 47.53s`。
- Task 9 变异验证（改动后看测试真红，之后恢复）：去掉 `route_class=RedactedValidationRoute` → 8 个用例红（含全部 4 种非对象请求体）；`password_meets_policy` 去掉 `isinstance(str)` → 数组/对象初始密码两例与失败日志例红；`secrets.choice` 换成 `random.choice` → 仅 `test_generator_draws_every_character_with_secrets_choice` 红（统计型用例本就分辨不出）；去掉 `admin` 目标拒绝 → `test_admin_targets_including_the_caller_are_refused_and_untouched` 红；去掉 `Cache-Control: no-store` → 重置成功例红；重置 UPDATE 去掉 `token_version + 1` → 5 例红；去掉 `needs_setup=False` → 仅在把用例改成从 legacy `needs_setup=true` 账号起步后才红（第一版用例对该变异是绿的，已补强）；预建时 `must_change_password=False` → 2 例红。

- Task 10 RED：`PYTHONPATH=. uv run pytest tests/test_auth_middleware.py tests/test_auth.py tests/test_logout_revocation.py tests/test_auth_type_system.py -q` → `58 failed, 188 passed`（强制会话拒绝矩阵 51 例 + `new_email` / `LoginResponse` / rehash / logout 改写后的 7 例）；`tests/test_forced_password_change.py` 因 `PasswordSetupNotRequiredError` 尚不存在而收集失败。内部身份豁免用例（`test_internal_callers_are_exempt_from_the_forced_password_check`）在实现前即绿——当时没有任何代码读强制标记，它是防回归用例，已由下面的变异 B 证明有效。
- Task 10 GREEN：`tests/test_forced_password_change.py tests/test_auth_middleware.py tests/test_auth.py tests/test_logout_revocation.py tests/test_auth_type_system.py tests/test_initialize_admin.py` → `287 passed, 10 warnings in 34.50s`；加计划 Step 6 的其余回归与相关套件（`test_csrf_middleware.py`、Task 5/9 的管理端用例、`test_auth_profile_routes.py`、`test_ensure_admin.py`、`test_harness_boundary.py` 等 16 个文件）→ `502 passed, 10 warnings in 94.41s (0:01:34)`。
- Task 10 变异验证（改动后看测试真红，之后恢复；恢复后 `/tmp/ua-c-mut` 备份目录为空）：A 关掉中间件强制判定 → 55 例红（矩阵 51 + 4 个端到端）；B 把强制标记也套到 internal 身份 → `AttributeError: 'types.SimpleNamespace' object has no attribute 'needs_setup'`，内部身份用例红；C 允许名单加 `PATCH /me` → 4 例红；D 去掉 `password_reuse` 判定 → 3 个端到端用例红；E `complete` 的条件更新去掉 `token_version` → 交错用例 + 仓储用例红；F 去掉 `(needs_setup OR must_change_password)` → 仅仓储用例红（见裁定）；G logout 改回“读-改-整行写回” → 交错用例、`test_logout_revocation`、`update_user` 零调用方扫描 3 例红；H rehash 去掉 `password_hash = :old` → 交错用例 + 仓储用例红；I 普通改密去掉 `token_version` 条件 → 交错用例 + 仓储用例红；J `ChangePasswordRequest` 去掉 `extra="forbid"` → `new_email` 夹带用例与模型用例红；K 登录响应不再带 `must_change_password` → 4 个端到端用例红。

- Task 11 RED：`cd frontend && pnpm exec vitest run tests/unit/core/auth/types.test.ts tests/unit/core/account tests/unit/components/workspace/settings "tests/unit/app/(auth)"` → `Test Files 8 failed | 5 passed (13)`、`Failed Tests 74`，原因都对：`createUserByAdmin` / `resetUserPassword` / `completePasswordSetup is not a function`、新错误码不在 `AUTH_ERROR_CODES`、`create-user-dialog` / `reset-password-dialog` 模块不存在、强制改密页仍渲染邮箱/当前密码输入、登录页不读响应标记。
- Task 11 GREEN：同一组命令 → `Test Files 13 passed (13)`、`Tests 300 passed (300)`；`pnpm check` → `✖ 120 problems (0 errors, 120 warnings)`（= 基线，本批 0 新增告警）、`All matched files use Prettier code style!`、`pnpm-check exit=0`；`pnpm check:dead`（knip）→ 仅存量 `knip.json` 配置提示；`node scripts/check_i18n_keys.mjs` → `i18n key 存活检测通过：807 个叶子全活。`（PR B 为 782）。全量 `pnpm test` → `Test Files 321 passed (321)`、`Tests 2550 passed (2550)`、`pnpm-test exit=0`（PR B 为 317 / 2401）。
- Task 11 变异验证（改动后看测试真红，之后恢复；`/tmp/ua-c-mut` 备份目录恢复后为空）：① 创建弹窗跳过邮箱确认直接发送 → 22 例红；② 空用户名发 `""` 而不是 `null` → `sends the trimmed email and the password, with a blank username as null` 红；③ 重置弹窗关闭时不 abort 在途请求 → `drops a response that arrives after the dialog was closed` 红；④ 重置弹窗绑定到“该行仍在列表里” → `keeps showing a temporary password even if the list it came from refreshes underneath` 红；⑤ 管理员行也提供“重置密码” → `offers a reset button on ordinary users' rows and never on an administrator's` 红；⑥ 去掉 `UserList` 的 actor key → 5 例红（含创建弹窗卸载、重置密码同帧清零、迟到响应丢弃）；⑦ `completePasswordSetup` 改回走 fetcher → `hands a 401 back as an error instead of redirecting the page to /login` 红；⑧ 登录页忽略响应里的强制标记 → 5 例红（含 `?next=` 不能带强制用户绕过 `/setup`）；⑨ 已登录的强制用户访问 `/login` 去 workspace → 2 例红；⑩ 强制改密页不再把 401 当作会话结束 → `replaces the form with a sign-in-again notice after a dead session (401)` 红；⑪ 强制改密页只认旧的 `needs_setup`、不认 `must_change_password` → 11 例红。
- Task 11 Playwright（复用 `.next` 构建、手动起服务、未入库的临时配置 `frontend/playwright.manual.config.ts`）：`pnpm exec playwright test --config playwright.manual.config.ts tests/e2e/user-management.spec.ts` → 第一次 `13 passed, 1 failed`（见上面“确认框只在确认时才挂载”的裁定：真实浏览器里的 overlay 盖住按钮），修复并重新构建后 `14 passed (13.4s)`（原 8 + 新 6：预建成功含确认框取消不发请求与归一化邮箱、可选用户名、弱密码、邮箱/用户名冲突、重置入口只给普通用户、重置弹窗一次展示/复制/关闭不可回看/再次重置得新值）；四个弹窗用例 `--repeat-each 6` → `24 passed (30.3s)`；`account-profile.spec.ts` + `sidebar.spec.ts` → `8 passed (4.1s)`。三个目标 spec 合计 22 个用例全绿。用例里的“密码”都是只给 mock 网关用的假值，断言只比较、不截图、不 attach。

（Task 12 的验收记录随后补充。）

## 未验证项

- **PR / CI / OCR**：与 PR A、PR B 一样尚未创建 PR（见 Batch B changelog「评审轮次」），CI 与 OCR 都还没跑过。
- Task 12 的真实 Postgres、真实隔离栈行为验收与回滚演练尚未执行，结果在 Task 12 补入。

## 范围外发现（未改动）

- 全局日志级别设为 DEBUG 时，`aiosqlite` 会把每条 SQL 的绑定参数写进日志（含 `INSERT users` 的 `password_hash`、会话相关参数）。默认级别不触发，且这是第三方库行为，本批不改；生产保持 INFO 以上即可。

## 部署注意项

（Task 12 补入：数据库迁移无新 revision——本批只用 PR A 的 `must_change_password` 列；强制改密账号清单查询与回滚顺序见计划「六」。）

## 评审轮次

- PR 创建仍受阻（见 Batch B changelog「评审轮次」）：本批分支 `user-account-password-reset` 推送后需用户创建 PR，或为 `gh pr create` 放行后再创建。
