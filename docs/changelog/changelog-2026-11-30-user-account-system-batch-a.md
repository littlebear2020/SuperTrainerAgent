# 用户账号系统 Batch A：身份数据与管理接口后端（2026-11-30）

> **状态**：已执行（PR A #76 于 2026-12-01 rebase 合入 main，合入提交 `e393115b`；Task 0–5 全部完成）。对应计划 `docs/plans/2026-11-28-user-account-system-plan.md`；Batch B（前端身份与管理，PR B #77，`2c50eacd`）、Batch C（预建/重置与强制改密，PR C #78，`6aff117a`）各有独立 changelog。未部署，未调用付费 API。
> **TL;DR**：本批落地账号身份的后端地基——`users` 增加 `username` / `avatar_url` / `must_change_password` 三列与 `lower(username)` 大小写不敏感唯一索引（同一 revision `r1a2b3c4d5e6`，SQLite/Postgres 通用）、用户名校验、私有头像存储与读取接口、当前用户资料/头像接口、管理端用户列表与资料纠错接口；关键决策 = 头像以真实格式为准、Pillow 重编码为 PNG、随机版本 key 且读取必须登录，`set_avatar` 用 CAS 确认被替换的旧文件，已认证写接口全部收紧 CSRF（删除 `/me` 全方法豁免）；影响面 = `backend/app/gateway/{auth,routers}`、`csrf_middleware.py`、`persistence` 迁移与 `_helpers.py`，不动前端、不改配置 schema、不部署。

## 本批范围

- Task 0 基线与漂移检查 / Task 1 迁移与索引 / Task 2 用户名校验与聚焦仓储 / Task 3 私有头像存储 / Task 4 当前用户资料与头像 API + CSRF 收紧 / Task 5 管理端用户列表与资料纠错。
- 不含：预建账号、重置密码、强制改密（Batch C）；任何前端界面（Batch B）。

## 计划执行中的裁定（Ruling）

- **迁移 helpers 一并加固三处**（Task 1）：除计划要求的「SQLite 下索引名读 `sqlite_master`、列支持 SQL 表达式」外，还把 Boolean `server_default` 的 `0/1 ↔ false/true`、`String ↔ VARCHAR` 并入漂移比较的等价口径。两者都是在「应用回滚后前滚」场景下实测出现的**误报**警告（三列已存在时重跑本 revision，每列各报一次「已存在但定义漂移」），由 `test_user_profile_revision_is_idempotent_for_expression_index` 断言重跑静默。代价：漂移告警对这两类写法不再敏感（只是 warning，不改库）。
- **`test_usage_tombstones_migration` 不再把链头钉死在自己的 revision**（Task 1）：新增 revision 后「链头 == q0d1e2f3a4b5」必然失效，改为断言该 revision 仍在链上；「迁移链只有一个 head」改由 `test_user_profile_revision_upgrades_previous_head` 钉住。
- **真实 Postgres 往返测试不从 base 逐 revision 升级**（Task 1/12）：既有 revision `a0b1c2d3e4f5_enforce_writer_doc_versions_unique` 在 Postgres 上本来就跑不过（见「范围外发现」），所以 `test_postgres_profile_revision_round_trip` 用 `bootstrap_schema` 空库路径建出当前 schema，再把 `users` 手工退回上一 head 形状并 stamp，之后验证 upgrade / 大小写重名 / 多 NULL / `create_user` 冲突映射 / `set_avatar` CAS / `list_users` / downgrade / 再 upgrade / 版本号改回后重跑。
- **头像格式把 MPO 视作 JPEG**（Task 3）：很多手机相机写出的是 Pillow 报告为 `MPO` 的多图 JPEG 容器；不归并会把真实 JPEG 误判为不支持格式。
- **`set_avatar` 在提交之后不再 `await`**（Task 3）：保证写入一旦落库该调用不可能再失败，Service 因此不会为「已经发生的写入」去删新文件（取消同理：宁留孤儿，不留悬空引用）。

## 范围外发现（未改动，按约定登记）

- `a0b1c2d3e4f5_enforce_writer_doc_versions_unique` 里的 `SELECT … COUNT(*) c … HAVING c > 1` 在 Postgres 报 `column "c" does not exist`（SQLite 接受 HAVING 里引用 SELECT 别名）。后果：真实 Postgres 上**从空链逐 revision 升级**和 legacy 引导分支都会在该 revision 失败；`create_all + stamp head` 的空库路径与已版本化库不受影响。本批未触碰，记入 `docs/findings-backlog.md`（Batch C 收尾时统一登记，避免动用户未提交的 backlog 工作区）。

## 验收记录

- 开工基线（Task 0 Step 3）：`cd backend && PYTHONPATH=. uv run pytest tests/test_auth.py tests/test_auth_type_system.py tests/test_auth_middleware.py tests/test_csrf_middleware.py tests/test_initialize_admin.py -q` → `185 passed, 6 warnings in 21.79s`；`cd frontend && pnpm exec vitest run --project dom tests/unit/components/workspace/settings/settings-dialog-roles.dom.test.tsx tests/unit/components/workspace/workspace-nav-menu.dom.test.tsx` → `Test Files 2 passed (2)`、`Tests 6 passed (6)`。
- 漂移检查（Task 0 Step 1）：`git diff --stat 5b8fd0fb -- backend/app/gateway backend/packages/harness/deerflow/persistence frontend/src/core/auth frontend/src/core/account frontend/src/components/workspace/settings frontend/src/components/workspace/workspace-nav-menu.tsx` → `13 files changed`，全部为 video_gen 相关文件，认证/持久化/账号页零漂移；Alembic 唯一链头仍为 `q0d1e2f3a4b5`。
- 迁移（Task 1）：`uv run pytest tests/test_user_profile_migration.py tests/test_persistence_bootstrap.py tests/test_persistence_bootstrap_legacy_columns.py tests/test_usage_tombstones_migration.py -q` → `29 passed, 1 skipped`（skip = 默认 venv 无 asyncpg 的真实 Postgres 用例）。
- 真实 Postgres 16（Task 1–3 提前实测，Task 12 复核）：`TEST_POSTGRES_URL='postgresql+asyncpg://postgres:***@127.0.0.1:55432/deerflow_plan' uv run pytest tests/test_user_profile_migration.py::test_postgres_profile_revision_round_trip -m integration` → `1 passed`（独立 venv 装 `--extra postgres`，一次性容器 `postgres:16`，仅绑 127.0.0.1）。
- 用户名/仓储/头像（Task 2–3）：`uv run pytest tests/test_username_validation.py tests/test_user_repository_profile.py tests/test_avatar_store.py tests/test_auth.py -q` 均绿（`test_avatar_store.py` 70 项含 CAS 并发注入、2MiB 边界、EXIF、元数据剥离）。**变异验证**：撤销 `update_user` 的「不写新列」→ `test_update_user_with_stale_object_does_not_roll_back_profile_columns` 与 `test_sqlite_round_trip_profile_fields` 真红；`set_username` 的唯一冲突映射改永假 → 竞态用例真红（顺带实测 SQLite 真实报错文案为 `UNIQUE constraint failed: index 'uq_users_username_lower'`）；去掉 `set_avatar` 的 CAS 条件 → 4 个并发用例真红；不再清 `image.info` → ICC profile 泄进 PNG、`test_write_strips_metadata` 真红。
- 当前用户 API 与 CSRF（Task 4）：`uv run pytest tests/test_auth_profile_routes.py tests/test_csrf_middleware.py tests/test_auth_middleware.py tests/test_auth_type_system.py tests/test_auth.py tests/test_initialize_admin.py tests/test_csrf_token_endpoint.py tests/test_admin_dependency.py tests/test_harness_boundary.py -q` → `271 passed`。**变异验证**：去掉 `v` 版本匹配 / 去掉 `Cache-Control` → 10 项真红；把 `/me` 豁免加回 → 11 项真红。
- 管理端（Task 5）：`uv run pytest tests/test_auth_admin_users.py -q` → `28 passed`。**变异验证**：日志行多带用户输入与原始文件名 → `test_success_logs_carry_actor_target_action_time_and_no_secrets` 真红；去掉 router 级 `require_admin` → 5 项真红。
- 提交前门禁（Task 5 Step 4，被测树 = 提交树：先 `pre-commit run --files …`，无文件被改写，再跑全量）：
  - `pre-commit run --files <本 PR 改动文件>` → ruff lint / ruff format / gitleaks / docs convention 全部 `Passed`（eslint、prettier 因无前端文件为 `Skipped`）。
  - `cd backend && CI=true uv run pytest tests/ -q -x -n 4` → `10885 passed, 96 skipped, 554 warnings in 209.02s (0:03:29)`（skipped 较上一批基线 95 多出的 1 项 = 默认 venv 无 asyncpg 时跳过的真实 Postgres 往返用例）。
  - `cd backend && uv run ruff check app tests packages/harness/deerflow/persistence` → `All checks passed!`；`uv run ruff format --check …` → `1086 files already formatted`。
  - 根 `make -C <仓库根> check` → `make-check exit=0`：backend ruff `All checks passed!`；frontend eslint `✖ 120 problems (0 errors, 120 warnings)`（均为存量，与上一批基线一致）、`tsc --noEmit` 无输出、prettier `All matched files use Prettier code style!`、knip 通过、`i18n key 存活检测通过：717 个叶子全活。`；`OK 仓库治理约定全过（…）`。
  - 注意：第一次误在 `backend/` 目录里敲了 `make check`，得到 `No rule to make target 'check'`（该次不算数），改用 `make -C` 指定根目录后重跑才是上面的结果。
- （PR / CI / OCR 记录见「评审轮次」，合入前补全）

### OCR 修复轮（PR #76 第 1 次修复推送）的验收

- 修复面：`avatar.py`（解码与落盘分开捕获）、`routers/auth_admin.py`（列表 `q` 限长、`_audited` 对非 HTTP 异常也留一行失败日志）、`routers/auth_profile.py`（库里坏 key → 404）、`_helpers.py`（布尔默认值折叠只在 Boolean 列上）。
- 先红后绿：本轮新增/改写 14 项（13 个新增 + 1 个改写）里，12 项在对应生产改动落地前真红（`test_avatar_store` 的落盘失败用例用 HEAD 版 `avatar.py` 实测红：`AvatarInvalidError … from OSError: No space left on device`；admin 3 项、profile 5 个参数、migration 3 项，后三组为落地前的实测 `11 failed`），另 2 项是对既有行为的回归钉、改前改后都绿（MPO 样本被接受为 JPEG；解码/落盘拆分后真损坏图仍判无效——同样用 HEAD 版实测 `1 failed, 2 passed`）。落地后 `uv run pytest tests/test_avatar_store.py tests/test_auth_admin_users.py tests/test_auth_profile_routes.py tests/test_user_profile_migration.py -q -p no:cacheprovider` → `167 passed, 1 skipped, 92 warnings in 34.02s`（skip = 无 asyncpg 的真实 Postgres 用例）。
- **变异验证**（四处各改坏一次，目标用例真红，随后恢复，`/tmp/ua-c-mut` 清空）：删掉 `_audited` 的通用异常分支 → `test_an_unexpected_failure_*` 两项红；坏 key 处理改捕 `KeyError` → 5 个参数全红；去掉 `max_length=254` → `test_list_search_term_is_bounded_by_the_longest_possible_email` 红；布尔折叠对所有列生效 → `test_drift_check_only_folds_boolean_defaults_on_boolean_columns` 红。
- 全量：`cd backend && CI=true uv run pytest tests/ -q -x -n 4` → `10895 passed, 99 skipped, 553 warnings in 121.66s (0:02:01)`。skipped 比首轮的 96 多 3，已用 `-rs` 逐条核对：多出的 3 项是 `test_sandbox_orphan_reconciliation_e2e` 的 `Docker not available`（本次执行时 Docker 守护进程未启动，首轮时在跑），与本轮改动无关；99 项跳过全部是环境原因（无本地 `config.yaml`、无 Docker、`RUN_LIVE`/`VIMAX_E2E_RUN` 未开、无 asyncpg），无一属于本批用例。
- 门禁：`pre-commit run --files <改动文件>`（**先 `git add` 再跑**，gitleaks 钩子只扫暂存区）→ ruff lint / ruff format / gitleaks / docs convention 全部 `Passed`；`gitleaks detect --redact -v --no-banner --log-opts "08393158..HEAD"` → `8 commits scanned … no leaks found`。过程中 gitleaks 对本轮新增测试里一个手写的 32 位 hex 夹具误报一次（`generic-api-key`），改为由已登记的白名单值派生后消除，未新增白名单项。

## 未验证项

- 前端界面与 Playwright（Batch B / C 范围）。
- 浏览器内行为级验收（Task 12 范围，在 PR C 内以隔离栈实测）。
- 部署侧：未部署；`avatars` 目录位于既有 `.deer-flow` 持久卷，无需改 compose。

## 部署注意项

- 新增 Alembic revision `r1a2b3c4d5e6`（三列 + `lower(username)` 唯一索引）。**若存量库手工写过仅大小写不同的 username，建索引会失败并中止迁移**——不会自动合并或删数据；上线前可只读检查 `SELECT lower(username), count(*) FROM users WHERE username IS NOT NULL GROUP BY 1 HAVING count(*) > 1`。
- 回滚默认只回应用代码、保留新列，但**起旧代码前必须先把 `alembic_version` 改回 `q0d1e2f3a4b5`**，否则旧 gateway 启动即 `CommandError: Can't locate revision`（计划 Q25；Task 12 在临时库演练）。
- 浏览器侧：`/api/v1/auth/me` 的 PATCH/POST/DELETE 现在要 `X-CSRF-Token`；前端统一经 `core/api/fetcher.ts` 已带，直接调 API 的脚本需先取 `/api/v1/auth/csrf-token`。

## 评审轮次

PR #76（base `main`）。每次 push 都会重跑一轮 OCR，发现数不单调；处置均写成 PR 评论，不在此重复全文。

- **CI（首轮，head `20104fdf`）**：`quick-checks` 红——gitleaks 范围扫描对 `test_user_repository_profile.py` 的假头像 key 夹具报 `generic-api-key`。按仓库 C5 约定「按值白名单」修复（`13cb1556`，`.gitleaks.toml` 登记 `0123456789abcdef0123456789abcdef` 并注明为构造值）。本地 pre-commit 此前未报是因为 gitleaks 钩子只扫暂存区、我在 `git add` 之前跑的（空转通过）——此后一律先 add 再跑，并另跑范围扫描。
- **OCR 第 1 轮（`20104fdf`）**：6 条 low。**OCR 第 2 轮（`13cb1556`）**：3 条 medium 内联 + 4 条 low 汇总，与第 1 轮几乎不重合。
- **处置**：采纳——写盘失败不再被当成「图片损坏」(422)、库里坏 key 返回 404 而非 500、管理端非 HTTP 异常也留一行失败日志（`reason` = 异常类名，不记消息）、列表 `q` 限长 254、布尔默认值折叠只作用于 Boolean 列；驳回（附证据）——「MPO 会被受限打开拒绝」（用 Pillow 自造真实两帧 MPO 实测：受限打开照样认得 `MPO`，`_FORMAT_ALIASES` 不是死代码，并加用例钉住）、`AvatarWriteConflictError` 映射 409 新错误码（计划 Q22 明定按 500、不新增错误码，改用审计日志补洞）、并发上传响应可能指向已删 key（前端在 PR B 里上传期间禁用按钮并在写入后重读 `/me`）、头像上传限流（跨端点的独立功能，不在本批）、`avatar_url` 改名（字段名由计划 3.1 固定）、日志 f-string 预格式化（OCR 自评「非阻塞」）。
- **第 3 轮（本修复推送之后）与最终 CI / 合入提交**：合入后在收尾 docs 提交中补记。
