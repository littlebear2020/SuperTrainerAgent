# 用户账号系统 Batch A：身份数据与管理接口后端（2026-11-30）

> **状态**：未执行（执行中：PR A `user-account-identity-backend`，Task 0–5）。对应计划 `docs/plans/2026-11-28-user-account-system-plan.md`；Batch B（前端身份与管理）、Batch C（预建/重置与强制改密）各有独立 changelog。未部署，未调用付费 API。
> **TL;DR**：本批落地账号身份的后端地基——`users` 增加 `username` / `avatar_url` / `must_change_password` 三列与 `lower(username)` 大小写不敏感唯一索引（同一 revision `r1a2b3c4d5e6`，SQLite/Postgres 通用）、用户名校验、私有头像存储与读取接口、当前用户资料/头像接口、管理端用户列表与资料纠错接口；关键决策 = 头像以真实格式为准、Pillow 重编码为 PNG、随机版本 key 且读取必须登录，`set_avatar` 用 CAS 确认被替换的旧文件，已认证写接口全部收紧 CSRF（删除 `/me` 全方法豁免）；影响面 = `backend/app/gateway/{auth,routers}`、`csrf_middleware.py`、`persistence` 迁移与 `_helpers.py`，不动前端、不改配置 schema、不部署。

## 本批范围

- Task 0 基线与漂移检查 / Task 1 迁移与索引 / Task 2 用户名校验与聚焦仓储 / Task 3 私有头像存储 / Task 4 当前用户资料与头像 API + CSRF 收紧 / Task 5 管理端用户列表与资料纠错。
- 不含：预建账号、重置密码、强制改密（Batch C）；任何前端界面（Batch B）。

## 计划执行中的裁定（Ruling）

- （待填）

## 验收记录

- 开工基线（Task 0 Step 3）：`cd backend && PYTHONPATH=. uv run pytest tests/test_auth.py tests/test_auth_type_system.py tests/test_auth_middleware.py tests/test_csrf_middleware.py tests/test_initialize_admin.py -q` → `185 passed, 6 warnings in 21.79s`；`cd frontend && pnpm exec vitest run --project dom tests/unit/components/workspace/settings/settings-dialog-roles.dom.test.tsx tests/unit/components/workspace/workspace-nav-menu.dom.test.tsx` → `Test Files 2 passed (2)`、`Tests 6 passed (6)`。
- 漂移检查（Task 0 Step 1）：`git diff --stat 5b8fd0fb -- backend/app/gateway backend/packages/harness/deerflow/persistence frontend/src/core/auth frontend/src/core/account frontend/src/components/workspace/settings frontend/src/components/workspace/workspace-nav-menu.tsx` → `13 files changed`，全部为 video_gen 相关文件，认证/持久化/账号页零漂移；Alembic 唯一链头仍为 `q0d1e2f3a4b5`。
- （其余逐条待填）

## 未验证项

- （待填）

## 部署注意项

- （待填）

## 评审轮次

- （待填）
