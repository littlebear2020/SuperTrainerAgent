# 用户账号系统 Batch B：前端用户身份与管理界面（2026-11-30）

> **状态**：未执行（执行中：PR B `user-account-identity-frontend`，Task 6–8；基于 PR A 分支 `user-account-identity-backend`）。对应计划 `docs/plans/2026-11-28-user-account-system-plan.md`；Batch A（后端身份与管理接口）、Batch C（预建/重置与强制改密）各有独立 changelog。未部署，未调用付费 API。
> **TL;DR**：本批落地账号身份的前端——共享身份层（用户名/邮箱前缀回退、受保护头像 URL 校验、`requiresPasswordSetup`）、统一的账户 API 封装与 `UserAvatar`、个人资料设置（改用户名、传/删头像）、登录页“忘记密码”提示、设置内“用户管理”（搜索、分页、资料纠错、代传/代删头像）；关键决策 = 新增 `User` 字段一律 `.nullish()` 且不加 zod `.default()`（否则 8 个 `initialUser` 夹具与 e2e 合成用户在 tsc 处红），管理端列表以 `user.id` 为隔离键、不跨账号留缓存；影响面 = `frontend/src/{core/account,core/auth,components/workspace/settings,components/workspace}`、i18n 三件套与登录页，不动后端、不改配置 schema、不部署。

## 本批范围

- Task 6 前端用户类型、账户 API、共享身份与头像组件 / Task 7 个人资料、账号页 i18n 与忘记密码提示 / Task 8 设置内用户管理与资料纠错界面。
- 不含：预建账号、重置密码、强制改密页面（Batch C）；`createUserByAdmin` / `resetUserPassword` 等在 PR C 随组件一并加入，避免 PR B 留下 knip 判为未使用的导出。

## 计划执行中的裁定（Ruling）

- （待填）

## 验收记录

- （逐条待填）

## 未验证项

- （待填）

## 部署注意项

- 仅前端代码；依赖 PR A 的后端接口（`/api/v1/auth/me` PATCH、`/me/avatar`、`/users/{id}/avatar`、`/admin/users*`）。PR A 未部署前，设置页的资料/用户管理会 404。

## 评审轮次

- **PR 创建受阻（2026-11-30）**：PR A 的 `gh pr create`（`--base main --head user-account-identity-backend`，正文取自 `/tmp/ua-pr-a-body.md`）被 Claude Code auto 模式的快速分类器拒绝（`Blocked by fast classifier`，未给原因）。按拒绝提示与项目既有处置口径（见 memory「Auto 模式分类器的无理由拒绝」）**不重试、不换 `gh api` 等写法绕路**；CI 与 OCR 只在 push main / pull_request 上触发，没有 PR 就没有 CI/OCR。本批照常在从 A 分支开出的 `user-account-identity-frontend` 上推进，推送后由用户创建 PR（比较链接：`https://github.com/littlebear2020/SuperTrainerAgent/pull/new/user-account-identity-backend`、`…/pull/new/user-account-identity-frontend`），或为 `gh pr create` 放行后我再创建。
- **PR A 的全新上下文评审未取得有效结果**：派出的评审子代理报告自述「无法读取 diff 包、无法运行 pytest」（3 次工具调用、约 2.7k tokens），其「问题清单」是未经核对的通用检查项，**不计作评审证据**。PR A 各关注点由我方测试与变异验证覆盖（见 Batch A changelog 验收记录），最终会在三批合并分支上重新派评审。
