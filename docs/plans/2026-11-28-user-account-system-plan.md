# 用户账号系统（用户名 / 头像 / 预建账号 / 密码重置）实施计划

> **状态**：已执行（2026-12-02：三个串行 PR 全部合入 main——PR A #76 `e393115b`（2026-12-01，Task 0–5）、PR B #77 `2c50eacd`（2026-12-01，Task 6–8）、PR C #78 `6aff117a`（2026-12-02，Task 9–12；PR C 的 OCR 四轮：前三轮已处置，第 4 轮 9 条 low 按用户决定不处理）；changelog：`docs/changelog/changelog-2026-11-30-user-account-system-batch-{a,b,c}.md`；Task 12 Step 1–5 全部完成——SQLite 整栈行为验收 #1–#12 与回滚演练通过，真实 Postgres 只验证了迁移往返与仓储 SQL、未做整栈（部署到 Postgres 前以 Batch C changelog「未验证项」为准）；未部署、未调用付费 API；用户以 /goal 确认计划；定稿 2026-11-28，2026-11-29 按五轮评审修订并增补管理员预建账号，2026-11-30 第六轮代码与运行时实测核对修订——终版，修订点见「评审决策记录」Q1、Q15–Q25 与「六、风险与回滚方案」；调研基准 commit `5b8fd0fb`；开工漂移检查：仅 video_gen 文件有变化，Alembic 链头仍为 `q0d1e2f3a4b5`；三个串行 PR）。
> **TL;DR**：新增用户名、受登录保护的头像、管理端用户列表/资料纠错、普通用户预建与密码重置；强制改密使用独立 `must_change_password` 和独立提交接口，并在后端限制强制改密会话访问业务 API。三个串行 PR = 身份数据与管理接口 → 用户/管理界面 → 预建/重置与强制改密闭环；不改配置 schema、不引入邮件/对象存储、不部署。
> 2026-11-29 评审修订：强制改密拒绝复用初始/临时密码（Q15）、“旧会话失效”如实限定为新请求（Q16）、不改邮箱显式声明（Q17）、认证列写回全部改为聚焦条件更新（Q18）、头像用 `<img>`（Q19）；回滚默认只回应用代码、不 downgrade schema；预建账号由管理员设置初始密码、可选预填用户名且首登强制改密（Q20）。三轮补订：预建错邮箱的不可纠正后果显式化、create 冲突映射按实测形态写死；四轮补订：关闭缺 email 时 422 回显初始密码（`email_required`）、登录邮箱以归一化后的响应为准、创建/重置弹窗纳入 actor 隔离、预建失败日志 `target_user_id=null`、错邮箱处置 Q21 用户拍板；五轮补订：`initial_password` 改 `Any` 并由路由做类型/强度校验，关闭字段级 422 回显路径。
> 2026-11-30 六轮修订（逐条以代码/运行时实测核对）：非对象请求体（数组/字符串/表单编码）的 422 仍整体回显初始密码 → 管理端 router 统一去掉 `input`/`ctx`（Q23）；`UPDATE … RETURNING` 拿不到旧 key → `set_avatar` 改 CAS（Q22）；用户名先 NFC 再校验，杜绝兼容区同形重名（Q24）；应用回滚须先把 `alembic_version` 改回旧 head，否则旧代码启动即失败（Q25）；另订正前端 `User` 新字段类型（不加 zod `.default()`）、CLI 回归测试指错、PR B 状态更新时机与 OCR 合入判据。
> **For agentic workers:** REQUIRED SUB-SKILL：优先使用 `superpowers:executing-plans` 单执行者串行实施；用户明确选择多 Agent 时才使用 `superpowers:subagent-driven-development`。逐项勾选、先 RED 后 GREEN；执行前通过 `superpowers:using-git-worktrees` 建立隔离工作区。

**Goal:** 邮箱继续作为唯一登录凭证，用户可维护全局唯一用户名与持久头像；管理员可搜索用户、纠错资料、单个预建普通用户账号（管理员设置初始密码、可选预填用户名）并重置普通用户密码。预建用户首登与被重置用户重新登录后均只能进入强制改密流程，必须设置一个不同于初始/临时密码的新密码后才能使用系统；被重置用户旧会话对新请求立即失效（已建立的流式连接不在承诺内，见 Q16）。

**Architecture:** 在现有 `users` 表和 `UserRepository` 上扩展，使用应用层大小写不敏感查重与数据库 `lower(username)` 唯一索引双保险。头像以真实格式判定、经 Pillow 重编码后存入现有 `.deer-flow` 数据卷，数据库只保存随机版本标识，所有读取走认证接口。强制改密不复用普通改密接口：预建账号在创建时写入初始密码哈希并设置 `must_change_password`，重置密码增加 `token_version` 并设置同一标记；专用接口拒绝复用当前初始/临时密码、清除强制标记、轮换当前会话；中间件阻止强制改密会话访问业务 API，SSR 继续负责页面跳转。

**Tech Stack:** Python 3.12+、FastAPI、SQLAlchemy/Alembic、SQLite/Postgres、Pillow（现有直接依赖）、pytest；Next.js 16、React 19、TypeScript、Zod、Vitest、Playwright；不新增运行时依赖。

**Spec / 需求来源：** 用户提供的《用户账号系统需求说明 v1.0》（当前对话）及 2026-11-29 确认的管理员预建账号决策（Q20–Q21）；本文「评审决策记录」补齐代码事实、冲突解释与默认口径，执行者无需再访问对话。

## Global Constraints

- 邮箱仍是唯一登录凭证；用户名只用于展示，不参与登录，不做存量回填。
- 用户名先 NFC 规范化再 trim，结果为 2–32 个 Unicode 字符，允许 Han 汉字（规范化后仅 U+4E00–9FFF 基本区；兼容区 U+F900–FAFF 字符经 NFC 归并到基本区后按基本区处理，归并不到的与增补平面扩展区一律拒绝，见 Q24）、ASCII 英文字母、数字、`_`、`.`、`-`；至少含一个汉字/字母/数字，禁止内部空白、控制字符和纯标点；全局大小写不敏感唯一，展示保留原大小写。
- 用户名本期不可清空；没有用户名时显示邮箱 `@` 前缀。头像真实格式只允许 JPEG/PNG/WEBP（扩展名与 MIME 仅作辅助，见 Q8）、单文件不超过 `2 * 1024 * 1024` 字节，禁止 SVG；读取必须登录，公开分享页不增加头像。
- 管理入口为设置 → 用户管理，仅 `system_role == "admin"` 可见；所有管理路由在 router 上使用 `dependencies=[Depends(require_admin)]`，不得改用 `require_permission`。
- 管理端仅支持单个预建普通用户和重置普通用户；预建/重置管理员均不允许，管理员密码继续走服务器 CLI。预建账号由管理员设置初始密码，可选预填用户名，创建后不自动登录、不消耗邀请码；管理员可纠正任意用户（包括管理员）的用户名和头像，但不可修改既有用户邮箱、角色或状态。
- 预建初始密码由管理员自设，沿用现有密码强度规则；管理端仅在创建请求中传输并由当前表单短暂持有，**任何创建失败响应（含 Pydantic 校验类 422）都不携带初始密码**，不写数据库明文、不写日志、不进入列表/详情接口、不进入浏览器持久存储。实现口径：**保密由一处机制兜底**——管理端 router 使用自定义 `route_class`，捕获 `RequestValidationError` 后返回去掉每条错误 `input`/`ctx` 的同形 422 列表（Q23；请求体不是 JSON 对象——数组、字符串、表单编码 `initial_password=…`——时 Pydantic 的 `model_attributes_type` 会把整个 body 放进 `input`，实测确认，逐字段声明管不到）。字段级声明保留，用于给出可本地化错误码：创建模型的 `email` 声明为可选、由路由判定缺失 → 422 `email_required`；`initial_password` 声明为 `Any`，类型（必须是字符串）与强度校验全部在路由完成，缺失、非字符串、空值、过短、常见密码统一 422 `initial_password_invalid`。用户首登必须改密，且不得把初始密码原样作为新密码。
- 重置临时密码为 12 位安全随机字符（`secrets.choice`；alphabet = 大小写 ASCII 字母 + 数字共 55 字符，排除 `0/O/o/1/l/I/L`，不含空白与引号，熵约 69 bit），仅在重置响应和当前弹窗出现一次；不写数据库明文、不写日志、不进入列表/详情接口、不进入浏览器持久存储。
- 本批新增或修改的**已认证**状态变更 API——自助资料/头像、管理端预建/资料/头像/重置密码、complete-password-setup——均要求 CSRF Double Submit；现有 login/register/logout/initialize 的认证入口豁免与 Origin 校验保持原逻辑，不扩大豁免范围；不得沿用当前 `/api/v1/auth/me` 的全方法豁免。前端统一使用 `core/api/fetcher.ts` 的封装，multipart 不手工设置 `Content-Type`。
- 不新增邮件、SMTP、对象存储、审计表、删除/禁用用户、角色编辑、管理员/批量预建、批量修改、自助找回密码、用户名“恢复默认”功能。**本期不提供任何改邮箱途径**（自助、管理端、CLI 均不含，见 Q17）：既有邮箱写错只能由运维改库——这是知情决策，不是遗漏。
- 不修改 `frontend/src/components/ui/`、`frontend/src/components/ai-elements/`、vendored 树、真实密钥、运行数据库或 `config*.yaml`；无需递增 `config_version`。
- 新后端测试只放 `backend/tests/`；前端 Vitest 放 `tests/unit/`（DOM 文件使用 `.dom.test.tsx`），Playwright 放 `tests/e2e/`。
- 新增及本批触及的账号页文案同步维护 `zh-CN.ts`、`en-US.ts`、`locales/types.ts`；用户名按 React 文本渲染，不使用 `dangerouslySetInnerHTML`。
- 本功能命中认证与中间件核心路径，三个 PR 均必须走分支 + PR + OCR，不能直推 main；前一个 PR 合入后再从最新 main 开下一个。
- 每个 PR 提交前跑相关回归；最终交付必须满足 `cd backend && uv run pytest tests/ -q`、`cd frontend && pnpm check`、前端全量 Vitest、目标 Playwright 和真实浏览器行为验收。
- 不部署、不打真实付费 API、不操作测试服账号。真实验收使用隔离数据目录与一次性测试账号，证据只存脱敏截图/响应，不保存初始/临时密码。

## Review Focus

- **并发与 Unicode 边界：** `Alice`/`alice` 并发保存不能同时成功，纯 `_-.`、内外空白、控制字符、Han 与 ASCII 混排必须得到确定结果；Task 2 的参数化测试、唯一索引测试与 Task 4 的 409 映射共同钉住。
- **“图片扩展名正确”不等于图片安全：** SVG/文本伪装、扩展名与真实格式不一致、空文件、刚好 2MiB、超过 2MiB、损坏图与超大像素图均需明确结果且不得破坏旧头像（真实格式合法即接受，不合法即拒绝，见 Q8）；Task 3 全覆盖。
- **强制改密不能只靠隐藏页面：** 被重置会话的旧 token 必须 401；预建账号的初始密码会话与被重置账号的临时密码新会话访问业务 API 均必须 403，只有 GET `/me`、专用改密、登出和 CSRF 引导可用；改密后当前 cookie 可用且旧初始/临时密码失效，且**用当前初始/临时密码本身充当新密码必须 422**——否则强制改密不可成立；Task 10 做真实中间件/API 链路断言。
- **秘密泄露面：** 日志、列表、重复 GET、创建/异常响应（含 Pydantic 校验类 422，以及数组/字符串/表单编码等非对象请求体）、弹窗重开均不得再出现初始/临时密码；同时验证管理员目标边界，管理操作日志的业务字段只有 actor/target/action/time（失败可附 reason）；Task 9、11 覆盖。
- **跨用户缓存与状态陈旧：** 未登录头像 401、普通登录用户可按需求读取头像、更新/删除后 URL 版本变化且响应为私有缓存；自己保存和管理员编辑自己时侧边栏立即刷新，其他账号不得看到上一账号的本地临时密码状态，也不得从缓存渲染出上一账号的管理端用户列表（列表含全员邮箱）；新建/重置弹窗里的初始/临时密码状态同样随 actor 变化清空（均含组件不卸载、actor 从管理员 A 换成 B 的场景）；Task 3、4、6、7、8、11 覆盖。
- **并发写回不得撤销重置：** logout / 登录 rehash / 普通改密 / CLI 的写回与 `reset_local_password` 并发时，不得回滚 password_hash、token_version、must_change_password；complete 与并发 reset 交错以后者为准（条件更新 0 行 → 409）；头像并发替换后 DB 引用的文件必须存在、被替换的文件必须删除（CAS，Q22、3.2）；Task 2、3、10 覆盖。

## 一、调研结论与方案比较

### 1.1 已核实的代码事实

| 主题 | 调研结论 | 对实施的影响 |
|---|---|---|
| 用户模型 | `UserRow`/`User` 目前无 username/avatar/must_change_password；`update_user()` 整行写回，被 `logout`、登录 rehash、普通改密、CLI reset 以“读→改→写回”方式调用（4 处 app 调用方） | 新字段需同步 ORM、Pydantic、row converters；全部认证列写入改为聚焦条件更新，`update_user()` 不再被 app 代码用于认证列变更（Q18） |
| Alembic | 定稿时 head 为 `q0d1e2f3a4b5`（2026-11-30 复核未变）；空库走 `create_all + stamp head`，存量库走 revision；已版本化的库每次启动都执行 `upgrade head`，库里的版本号若是代码不认识的 revision，启动直接 `CommandError: Can't locate revision`（实测） | ORM 必须声明同一个函数索引，迁移也必须显式创建，不能只改其中一处；应用回滚须先把版本号改回旧 head（Q25） |
| SQLite 表达式索引 | 实测 `lower(username)` 可同时拒绝 `Alice`/`alice` 并允许多个 NULL；但 SQLAlchemy 常规反射跳过表达式索引，现有 `safe_create_index()` 第二次执行会尝试重复创建 | `_helpers.py` 的索引名检测须补 SQLite `sqlite_master` 路径，create/drop 共用；增加幂等和 downgrade 测试。SQLite batch 模式重建表时同样无法反射表达式索引——迁移必须“先加列后建索引 / 先删索引后删列”，顺序不可调换；日后任何对 `users` 的 batch 重建（如无关列的 `drop_column`）都会静默丢掉该索引（2026-11-30 实测） |
| CSRF | `should_check_csrf()` 当前对 `/api/v1/auth/me` 全方法豁免 | 新增 PATCH 前删除该特殊豁免；GET 本就天然豁免，不受影响 |
| 管理鉴权 | `require_admin` 是独立 FastAPI dependency，普通权限装饰器不能表达 admin | 新管理 router 在声明处统一挂 dependency，并用真实 403 测试证明 |
| 改密 | 普通改密要求当前密码；`needs_setup` 只有同时提交 `new_email` 才清除；强度校验只有 `min_length=8` + 常见密码黑名单，没有“不得等于当前密码” | 不复用普通改密完成强制流程；新增专用完成接口并移除改邮箱耦合；专用接口自己补“拒绝复用初始/临时密码”（Q15） |
| 强制页面 | 当前 `/setup` 有三个模式：`init_admin`（未登录 + setup-status，走 `/initialize`，自带邮箱字段）、`change_password`（`needs_setup`，唯一消费 `new_email` 的地方）、`loading` | `init_admin` 与 `/change-password` 无关，保持不动；强制改密模式只保留新密码与确认密码，模式判定写死（Task 11） |
| SSR | `needs_setup` tagged result 已能阻止 workspace 并允许 `/setup` | 保留 tagged union 名称以减少扩散，以 `needs_setup \|\| must_change_password` 触发同一分支 |
| 内部调用 | `AuthMiddleware` 对内部 token 请求用 `SimpleNamespace(id, system_role="internal")`，没有新字段属性 | 强制会话判定必须跳过 internal_user，否则 AttributeError → 500（Task 10） |
| 流式连接 | gateway 5 个 `StreamingResponse` 路由（thread_runs/runs/video_gen/ai_assist/voice_twin_production）只在流开始前校验一次 token_version | 重置只能保证新请求 401，在途流持续到结束；Goal 与验收如实措辞（Q16） |
| 头像存储 | `get_paths().user_dir(uuid)` 已校验路径段，`.deer-flow` 已挂载持久数据卷（仅 gateway 挂载全量，沙箱不挂载用户目录，无 rmtree 整个用户目录的清理例程）；Pillow 已是直接依赖 | 存 `users/{uuid}/avatars/`，无需改 compose 或新增依赖；不得使用用户文件名作为存储路径 |
| 上传校验先例 | `video_gen/upload_validation.py` 的 `validate_image_bytes/validate_logo_bytes` 以魔数嗅探为准、整段读入内存、不重编码 | 头像需要流式 + Pillow 重编码，故新建 `auth/avatar.py`，但格式判定沿用“真实内容为准、不信任扩展名”的仓库口径（Q8） |
| 请求体上限 | `nginx.conf` 与 `nginx.local.conf` 的 catch-all `/api/` 均为 `client_max_body_size 50M`；Starlette 在端点被调用前已把 multipart body 全部 spool 到磁盘 | 2MiB 是应用层判定，硬上限由 nginx 50M 决定；前端 413 处理仍须容忍 nginx 超限时返回的 HTML 响应 |
| 前端状态 | `AuthProvider.refreshUser()` 已存在；侧边栏只读取 `user.email`；仓库 `next/image` 零使用、`<img>` 为既有约定；设置组件不用 TanStack Query，登出不清 react-query 缓存（backlog 2026-11-24） | 扩展 schema 后复用 refresh，保存成功立即刷新，不另建平行用户状态；头像用 `<img>`（Q19）；管理端列表不跨账号留缓存（Task 8） |
| 测试基线 | `test_auth_type_system.py` 精确断言 LoginResponse 字段；设置弹窗测试精确断言 8 个 admin section；8 个前端 DOM 测试以 `initialUser={{id,email,system_role,needs_setup}}` 内联构造 `User`，`server.ts` 的 e2e 合成用户同形（tsc 覆盖 tests/） | 计划中显式更新这些回归，禁止为“过测试”删除旧安全断言；前端 `User` 新字段的类型不得让这些夹具编译失败（Task 6） |

### 1.2 方案比较

| 方案 | 结论 | 主要取舍 |
|---|---|---|
| **A：独立强制标记 + 专用完成接口 + 版本化私有头像（采用）** | 数据语义清晰，普通改密安全边界不变，可限制临时会话 API 能力 | 增加一个布尔字段和少量路由/中间件测试，但不把初始化、CLI、普通改密继续耦合 |
| B：复用 `needs_setup` 与现有 change-password | 否决 | 当前接口要求当前密码且清标记依赖 new_email；若全局放宽会削弱普通改密，若加条件则接口语义更难审查 |
| C：新增 `username_normalized` 列或 Postgres citext | 否决 | 额外列需要双写，citext 不兼容 SQLite；允许字符已限定为 Han/ASCII，`lower()` 函数索引即可满足两种数据库 |

## 二、评审决策记录（grilling frontier）

| # | Frontier 问题 | 定稿 / 推荐答案 | 边界与理由 |
|---|---|---|---|
| Q1 | D6 的“不做管理员代传头像”与 4.2.3、接口表、D4 冲突，听哪一处？ | **已确认（2026-11-29 用户拍板）：按 4.2.3 与接口契约实施管理员上传/删除头像，D6 该短语视为笔误。** | 单一决策、无备选分支；Task 5/8、接口表与真实验收中的管理员头像部分均属本期范围 |
| Q2 | `needs_setup` 复用还是新增字段？ | 新增 `must_change_password`，强制判定为 `needs_setup OR must_change_password`。 | 保留旧 CLI 已产生的 needs_setup 用户兼容；新重置只写 must_change_password，完成时两者都清除 |
| Q3 | 强制改密不收当前密码，怎样不削弱普通改密？ | 新增 `POST /api/v1/auth/complete-password-setup`，只接受 `new_password`，且仅强制标记用户可调用。普通 `/change-password` 仍必须验证当前密码。 | 登录后的有效强制会话就是本次预建/重置凭证；页面只提交新密码，确认密码仅前端校验 |
| Q4 | 只跳前端页面是否足够？ | 不足；AuthMiddleware 对强制会话增加业务 API deny-by-default，返回 403 `password_change_required`。 | 仅按“方法 + 精确路径”允许 GET `/me`、POST complete-password-setup，以及既有公共登录/初始化/logout/csrf-token；强制会话的 PATCH `/me` 和头像/其他业务 API 同样拒绝 |
| Q5 | D6 不做自助改邮箱，现有 `new_email` 怎么办？ | 强制流程彻底移除邮箱；同时将普通 change-password 的 `new_email` 兼容性入口关闭并拒绝额外字段。 | 邮箱在 Profile 中只读；更新旧测试为“提交 new_email 被拒绝”，避免遗留隐蔽改邮箱通道。注意这条通道是当前**唯一**的改邮箱途径（CLI reset → setup 页 `new_email`，且 CLI `--email` 可指向任意用户），关闭后系统内不再有任何改邮箱方式——已在「明确不做」显式声明（Q17） |
| Q6 | 用户名大小写与字符如何精确定义？ | 显示保留 trim 后原值；查重 key 使用 `casefold()`，DB 使用 `lower(username)`；允许 Han + ASCII，长度按 Unicode code point。后端先 NFC 规范化，再按码位范围判定汉字：仅 U+4E00–9FFF（基本区；兼容区按 Q24 经 NFC 归并后处理）；**勿用 `unicodedata.name` 前缀判定**——增补平面扩展区 B–H 的 name 同为 `CJK UNIFIED IDEOGRAPH-…`，会被误放行且多数字体渲染为方块；字母/数字仅接受 ASCII；前端只做同口径长度预检，格式以后端为准。 | 不引入全 Unicode 字母、不做存量回填（输入侧 NFC 见 Q24）、不允许清空；SQLite/Postgres 对允许字符的大小写规则一致 |
| Q7 | 唯一索引怎样做到空库与存量库一致且幂等？ | ORM `Index(..., func.lower(username), unique=True)` + revision 显式同索引；修复 helpers 对 SQLite 表达式索引的识别。 | 多个 NULL 合法；已有脏数据导致索引失败时迁移应响亮失败，不删数据、不自动合并 |
| Q8 | 头像保存原文件还是重编码？ | 以 Pillow 识别的**真实格式为准**（必须 ∈ JPEG/PNG/WEBP）；扩展名与 MIME 仅作辅助——缺失不拒、与真实格式不一致时按真实格式处理并记 warning（沿用 `video_gen/upload_validation.py` “嗅探为准、不信任用户扩展名”的仓库口径，也避免误拒无扩展名的移动端上传）。EXIF 校正后等比缩放到最长边不超过 512px，统一重编码 PNG。 | 去元数据与伪装内容（SVG/文本伪装由真实格式判定拒绝）；输入超过 4096px 或 16MP 拒绝为无效图片；输出 URL 用随机版本 key，无需 avatar_updated_at |
| Q9 | 头像如何防止公开与旧缓存？`v` 参数是什么语义？ | DB `avatar_url` 只存 `<32位hex>.png` 标识；API 输出 `/api/v1/auth/users/{id}/avatar?v=<hex>`，**`v` 必填且必须等于当前 key 去掉 `.png` 的 32 位 hex**——缺失、格式错误或与当前 key 不一致均 404 `avatar_not_found`，因此更新/删除后旧 URL 不可再读取；GET 返回 `Cache-Control: private, no-cache`、`Vary: Cookie`、`X-Content-Type-Options: nosniff`。 | 任何登录用户可读头像（不是 owner-only），匿名 401；服务端以 DB 当前 key 为准，`v` 只做匹配不做寻址 |
| Q10 | 管理员能对管理员做什么？ | 用户列表和用户名/头像纠错可见且可编辑任意用户；reset-password 对目标 admin 一律 403 `admin_target_forbidden`，包括自己。 | 避免管理员互相锁死；CLI 仍是管理员找回密码唯一入口 |
| Q11 | 临时密码是否增加时间过期字段？ | 本期不增加；改密前可再次登录但只能进入强制改密。改密成功后哈希与 token_version 变化使临时密码失效——**前提是专用接口拒绝“新密码 == 临时密码”**（Q15），否则哈希不变、临时密码被固化为永久密码。 | “只展示一次”由响应/前端状态保证；“不能长期使用”由后端 API 限制、拒绝复用与强制改密共同保证 |
| Q12 | OAuth-only 普通用户被重置怎么办？ | 允许写入本地密码哈希并进入强制改密，保留 oauth_provider/oauth_id。 | 当前 OAuth 路由仍是 placeholder；该策略避免管理端对普通账号出现不可恢复的死角 |
| Q13 | 相关 backlog P12（账号页中英文混杂）是否并入？ | 并入 `account-settings-page.tsx` 既有邀请码、改密、登出文案的 i18n；本批新增登录/资料/管理文案全部中英同步。 | 既有登录失败的后端英文统一映射不属于本需求，显式推迟；不据此把 P12 整项标记完成 |
| Q14 | 如何分批、是否部署？ | 三个串行 PR：后端身份 → 前端身份与管理 → 重置/强制闭环；全部在本机隔离环境验收，不部署。 | 避免半套强制改密先合入导致旧 UI 不兼容；PR 3 必须同时包含后端与前端闭环 |
| Q15 | 用户把预建初始密码或重置临时密码原样填成“新密码”怎么办？（2026-11-29 评审修订；Q20 扩到预建初始密码） | `complete-password-setup` 增加 `verify_password_async(new_password, user.password_hash)`，为真则 422 `password_reuse`，强制标记不变。 | 现有强度校验只有 `min_length=8` + 常见密码黑名单，管理员自设初始密码和 12 位随机临时密码都可能通过；不拦则管理员已知的密码被固化为永久密码，Q11/Q20 的承诺不成立 |
| Q16 | “旧会话全部失效”对在途流式连接成立吗？（2026-11-29 评审修订） | 不成立，如实降级承诺：token_version 只在中间件进入时校验一次，重置瞬间已建立的 SSE（thread_runs/runs/video_gen/ai_assist/voice_twin_production）会跑到自然结束（上限为各路由现有的读超时）。本期不在流循环内加周期校验。 | Goal 与验收 #7 按“新请求立即 401”措辞；流内重校验涉及 5 个路由，不在本需求内，如需切断另行立项 |
| Q17 | 关闭 `new_email` 后系统内不再有任何改邮箱途径，接受吗？（2026-11-29 评审修订） | 接受并显式声明：本期自助、管理端、CLI 均不改邮箱，邮箱写错由运维改库；不为本需求加 CLI `--new-email`。 | 这是知情决策而非遗漏；邮箱仍是唯一登录凭证，后果已写进「明确不做」，用户确认计划时知情 |
| Q18 | 整行写回会不会撤销密码重置？（2026-11-29 评审修订；二轮按评审从“只保护新列”扩到既有认证列） | 本批收口全部认证列写回：`update_user()` 不再被 app 代码用于密码、token_version 或强制状态变更（新列也不写）。logout → `bump_token_version`（DB 内 `token_version = token_version + 1`）；登录 rehash → `rehash_password_hash(user_id, old_hash, new_hash)`（`WHERE password_hash = :old`）；普通 change-password 与 complete → 带条件的单行 UPDATE（`WHERE token_version = :expected`，complete 另加 `AND (needs_setup OR must_change_password)`），命中 0 行时 409 `password_state_conflict`，不得静默成功；管理端与 CLI reset → `reset_local_password`。契约见 3.2。 | 旧流程“读→改→整行写回”与 reset 并发会把 password_hash/token_version 回滚到旧值——旧会话复活、临时密码失效，直接击穿核心目标；只保护新列不够，rehash 路径尤其会把 token_version 倒回去 |
| Q19 | 头像组件用 `next/image` 还是 `<img>`？（2026-11-29 评审修订） | `<img>`。 | 仓库 `next/image` 零使用、`<img>` 遍布 40 个文件（2026-11-30 复核；ESLint 已关闭 `@next/next/no-img-element`）；同源 `/api/...` 自动带 cookie，CSP `img-src 'self'` 已覆盖，不为一个头像引入新范式 |
| Q20 | 管理员能否预建账号，初始密码和用户名如何设置？（2026-11-29 用户拍板） | 支持单个预建普通用户：body 为 `{email, initial_password, username?}`（`email` 声明为可选、由路由判定缺失 → 422 `email_required`，避免 Pydantic `missing` 回显含密码的 partial body）；**初始密码由管理员自设**并沿用现有强度规则；**允许预填用户名**，省略/`null` 表示 NULL，提供字符串（含空串）则走统一 trim、格式与唯一性校验。创建即 `must_change_password=true、needs_setup=false`，不消耗邀请码、不自动登录。 | 创建成功返回 201 `AdminUserResponse`，不回显初始密码、不签发新用户 cookie、不影响管理员会话；首登走 complete-password-setup 并拒绝复用初始密码。只开放普通用户单个预建，不开放管理员/批量预建；创建与校验失败响应、日志均不得携带初始密码输入值。错邮箱账号的处置见 Q21 |
| Q21 | 预建错邮箱的账号既不能改邮箱也不能删除，接受吗？（2026-11-29 用户拍板） | 接受运维纠正：本期不改邮箱、不删/禁用用户；提交前邮箱确认框是产品内唯一拦截，错邮箱账号由运维改库。不引入“预建待激活”标记与删除接口。 | 这是知情决策。替代方案（允许删除未激活的预建账号）需要新标记区分“预建待激活”与“被重置用户”——两者 `must_change_password` 皆为 true，不能复用——会动迁移与接口，本期不做 |
| Q22 | 头像替换怎样拿到“真正被覆盖”的旧 key？（2026-11-30 评审修订） | `set_avatar` 改为 CAS：同一 session 内先读当前 `avatar_url`，再 `UPDATE … SET avatar_url=:new WHERE id=:id AND avatar_url IS NOT DISTINCT FROM :old`（SQLAlchemy `is_not_distinct_from`，SQLite 渲染 `IS`、Postgres 渲染 `IS NOT DISTINCT FROM`，已编译确认）；命中 0 行即已被并发替换，重读重试，至多 3 次，仍失败则抛错（Service 删除新文件，按 500 处理，不新增错误码）。删除 Task 3 原有的 SQLite ≥3.35 `RETURNING` 探测。 | 原方案“同一条 `UPDATE … RETURNING` 原子返回旧 key”不成立：RETURNING 给的是**更新后**的值（SQLite 3.50.4 实测返回新 key；Postgres ≤17 文档同样规定，PG18 才有 `RETURNING old.*`）。同时订正原理由：key 随机且永不复用，陈旧读取不会删掉 DB 正在引用的文件，真实后果是被并发覆盖的那个文件成为永久孤儿；CAS 让“被替换的文件一定被删”可测、可保证。人工上传的并发度下重试 3 次足够 |
| Q23 | 预建接口还有没有把初始密码回显进 422 的路径？（2026-11-30 评审修订） | 有：请求体不是 JSON 对象（数组、字符串、`application/x-www-form-urlencoded` 的 `initial_password=…`）时，FastAPI 先报 `model_attributes_type`，把**整个 body** 放进 `input`（FastAPI 0.136.1 / pydantic 2.13.3 实测，三种形态均泄露），逐字段声明管不到。管理端 router 改用自定义 `route_class`：捕获 `RequestValidationError`，返回去掉每条错误 `input`/`ctx` 的同形 422 列表（保留 type/loc/msg；实测数组/字符串/表单/缺字段/多余字段/类型错误均不再含密码）。 | 保密收敛为一处机制，覆盖管理端全部路由和日后新增字段；`email` 可选 → `email_required`、`initial_password: Any` → `initial_password_invalid` 两处字段级处理保留，作用变为“给出可本地化错误码”，不再承担保密。其他路由保持 FastAPI 默认 422 |
| Q24 | 兼容区汉字会不会造成“看起来一样的两个用户名”？（2026-11-30 评审修订） | 会：U+F900–FAFF 已分配的 472 个字符里有 450 个与基本区字 NFC 等价（如 U+F900 豈 ≡ U+8C48 豈），`lower()` 不归并，原规则下两者可同时注册。改为先 `unicodedata.normalize("NFC", …)` 再 trim、校验、查重和存储，汉字只认 U+4E00–9FFF：兼容区字符归并后按基本区处理；归并不到基本区的（兼容区 12 个统一汉字、10 个归并到扩展区的字符、40 个未分配码位）一律 `username_invalid`。 | 一行规范化：外观不变（NFC 等价字同形），码位数不变，前端长度预检口径不受影响。不用 NFKC——它会把全角字母转成半角，与 Q6“字母/数字只收 ASCII、展示保留原值”冲突 |
| Q25 | “只回滚应用、保留新列”能直接起旧代码吗？（2026-11-30 评审修订） | 不能：旧 gateway 启动时 bootstrap 对已版本化的库执行 `alembic upgrade head`，遇到本批 revision id 直接 `CommandError: Can't locate revision identified by 'r1a2b3c4d5e6'`（用当前 main 代码对临时 SQLite 实测）。应用回滚须在停流量后、起旧代码前，把 `alembic_version` 改回本 revision 的 `down_revision`（定稿时 `q0d1e2f3a4b5`）；实测改回后旧代码启动成功，旧 ORM 注册新用户时三列分别为 NULL/NULL/0。 | 只改版本号，不动列与索引。日后再次前滚会重跑本 revision：三列与索引已存在，由幂等 helpers 跳过（Task 1 幂等测试覆盖，Task 12 演练前滚）。回滚期间 `must_change_password` 仍为 true 的用户，前滚后会再被要求改密一次——偏安全，接受 |

**明确不做：** 邮件找回、任何形式的既有邮箱修改（自助/管理端/CLI，见 Q17）、删除/禁用用户（因此**预建错邮箱的账号无法在产品内纠正，只能运维改库**——Q21 用户拍板接受，提交前的邮箱确认框是唯一产品内拦截）、角色修改、管理员/批量预建、其他批量操作、用户名清空、公开头像、静态公开文件服务、审计表、对象存储、SMTP、部署、既有登录失败文案的全面整理、头像 GET 的 ETag/304、用户名保留字、为头像路径单独收紧 nginx 限额。

## 三、数据模型与迁移契约

### 3.1 字段与索引

| 名称 | ORM / DB 定义 | 应用语义 |
|---|---|---|
| `username` | `String(32), nullable=True` | 保存 NFC 规范化 + trim 后的展示值（Q24）；存量保持 NULL |
| `avatar_url` | `String(64), nullable=True` | 仅保存服务端生成的 `<uuid4-hex>.png`，不保存用户文件名、绝对路径或外部 URL |
| `must_change_password` | `Boolean, nullable=False, default=False, server_default=sa.false()` | 管理端预建/重置为 True；存量、初始化管理员与自助注册用户 False |
| `uq_users_username_lower` | `Index("uq_users_username_lower", func.lower(username), unique=True)` | NULL 不冲突；与应用层查重共同兜底 |

不新增 `avatar_updated_at`：随机版本 key 已承担缓存 busting，避免冗余时间戳。

新 revision = `r1a2b3c4d5e6_add_user_profile_fields.py`，定稿时 `down_revision = "q0d1e2f3a4b5"`。执行 Task 0 若链头已变化，必须改为执行时唯一 head 并同步测试常量，不能创建多 head。

`upgrade()` 顺序：safe_add username → safe_add avatar_url → safe_add must_change_password → safe_create_index。`downgrade()` 先 safe_drop_index，再按相反顺序 safe_drop_column。加列使用 `safe_add_column`；索引使用加固后的 `safe_create_index`/`safe_drop_index`。

### 3.2 仓储接口

`update_user()` 保留在接口中，但自 Task 10 起 app 代码不再用它变更任何认证列（Q18）；本批所有认证列写入走下列聚焦方法，均为单行 UPDATE、在 DB 内完成递增与条件判定。`UserRepository`、`SQLiteUserRepository`、`LocalAuthProvider` 同步提供：

- `async def set_username(user_id: str, username: str) -> User`：事务内排除自身做 `lower(username)` 查重，写单行；冲突抛 `UsernameAlreadyExistsError`，目标消失抛 `UserNotFoundError`。
- `async def set_avatar(user_id: str, avatar_key: str | None) -> tuple[User, str | None]`：只更新 avatar_url，返回值第二项是**真正被这次写入覆盖的旧 key**——CAS 实现（Q22）：先读当前值，再 `UPDATE … WHERE id=:id AND avatar_url IS NOT DISTINCT FROM :old`，0 行则重读重试（至多 3 次，仍失败抛错）；目标消失抛 `UserNotFoundError`。不得用 `UPDATE … RETURNING` 取旧值（它返回更新后的值）；Service 也不得用“先 `get_user` 再无条件 `set_avatar`”拼旧 key——并发替换时被覆盖的那个文件会成为永久孤儿。
- `async def list_users(*, q: str, page: int, page_size: int) -> tuple[list[User], int]`：`created_at DESC, id DESC` 稳定排序；q trim 后对 email/lower(username) 做转义 contains，返回分页前行和 total。`total_pages = max(1, ceil(total / page_size))`，超出范围的 page 返回空 items 而非 404。
- `LocalAuthProvider.create_user()` 扩展可选参数 `username: str | None = None`、`must_change_password: bool = False`，内部仍负责密码哈希；管理端预建以 `system_role="user"、needs_setup=False、must_change_password=True` 调用。`UserRepository.create_user()` 继续接收完整 `User` 并单条 INSERT；新增 `EmailAlreadyExistsError(ValueError)`，按数据库冲突分别映射 email / username——SQLite 的 IntegrityError 文本没有统一约束名：email 冲突为 `UNIQUE constraint failed: users.email`（只有列名），username 冲突为 `UNIQUE constraint failed: index 'uq_users_username_lower'`，按子串匹配；Postgres 按 `orig.__cause__.constraint_name`：`ix_users_email`（`create_all` 与 baseline revision 同名的唯一索引）→ email，`uq_users_username_lower` → username；两者都不中的 `IntegrityError` 原样抛出，不得把 username 唯一冲突误报成 email 已存在。
- `async def reset_local_password(user_id: str, password_hash: str) -> User`：单行更新 hash、`token_version += 1`、`must_change_password=True`、`needs_setup=False`；管理端与 CLI 共用；不返回或记录明文。
- `async def complete_password_setup(user_id: str, *, expected_token_version: int, password_hash: str) -> User`：`UPDATE … SET password_hash=:h, token_version=token_version+1, needs_setup=false, must_change_password=false WHERE id=:id AND token_version=:expected AND (needs_setup OR must_change_password)`；命中 0 行时重读判定——用户不存在抛 `UserNotFoundError`，非强制抛 `PasswordSetupNotRequiredError`，否则（并发 reset/logout 使版本变化）抛 `PasswordStateConflictError`。
- `async def change_password(user_id: str, *, expected_token_version: int, password_hash: str) -> User`：普通改密用，`WHERE id=:id AND token_version=:expected`；0 行按同样规则抛 `UserNotFoundError` / `PasswordStateConflictError`。
- `async def bump_token_version(user_id: str) -> int`：logout 专用，`UPDATE … SET token_version = token_version + 1 WHERE id=:id`，返回新版本，不带任何陈旧字段。
- `async def rehash_password_hash(user_id: str, *, old_hash: str, new_hash: str) -> bool`：登录 rehash 专用，`UPDATE … SET password_hash=:new WHERE id=:id AND password_hash=:old`，返回是否更新——哈希已被 reset 替换时不覆盖、不碰 token_version。
- `expected_token_version` 一律取请求开始时中间件已加载的 `user.token_version`（与 cookie 内 `ver` 已核对一致）。

## 四、HTTP 接口契约

### 4.1 路由

| 方法 | 路径 | 成功响应 | 权限与说明 |
|---|---|---|---|
| GET | `/api/v1/auth/me` | `UserResponse` | 扩展 username/avatar_url/must_change_password；保留 needs_setup |
| PATCH | `/api/v1/auth/me` | `UserResponse` | 当前用户修改 username，body 仅 `{username}`（`extra="forbid"`） |
| POST | `/api/v1/auth/me/avatar` | `UserResponse` | multipart 字段名 `file`；当前用户上传/更换 |
| DELETE | `/api/v1/auth/me/avatar` | `UserResponse` | 当前用户删除，avatar_url 变 null；已无头像时幂等返回 200（`avatar_url: null`），不 404 |
| GET | `/api/v1/auth/users/{id}/avatar?v=<32hex>` | PNG bytes | 任意有效登录会话；匿名 401；用户不存在、无头像、`v` 缺失/格式错误/与当前 key 不一致均 404 `avatar_not_found`（Q9） |
| POST | `/api/v1/auth/admin/users` | 201 `AdminUserResponse` | router 级 require_admin；body 为 `{email, initial_password, username?}`（`extra="forbid"`；`email: EmailStr \| None = None`，缺失由路由返回 422 `email_required`；`initial_password: Any`，缺失/非字符串/空值/过短/常见密码均由路由返回 422 `initial_password_invalid`；`EmailStr` 与 register 同一归一化——域名小写、本地部分保留，登录按库内精确匹配）；仅创建普通用户，初始密码由管理员自设，username 省略/`null` 时为 NULL；创建即强制改密，不消耗邀请码、不自动登录，响应不回显初始密码；**交付给用户的登录邮箱以响应 `AdminUserResponse.email`（归一化后）为准，不得以表单原始输入为准** |
| GET | `/api/v1/auth/admin/users?q=&page=1&page_size=20` | `AdminUserListResponse` | router 级 require_admin；page≥1，1≤page_size≤100，UI 固定 20；响应 `Cache-Control: no-store`（含全员邮箱） |
| PATCH | `/api/v1/auth/admin/users/{id}` | `AdminUserResponse` | 管理员修改任意用户 username |
| POST | `/api/v1/auth/admin/users/{id}/avatar` | `AdminUserResponse` | 管理员代传头像 |
| DELETE | `/api/v1/auth/admin/users/{id}/avatar` | `AdminUserResponse` | 管理员代删头像；补上 4.2.3 需要但建议表遗漏的方法；已无头像时幂等 200 |
| POST | `/api/v1/auth/admin/users/{id}/reset-password` | `{temporary_password}` | 仅目标 role=user；仅这一次响应含明文，响应 `Cache-Control: no-store` |
| POST | `/api/v1/auth/complete-password-setup` | `UserResponse` | 仅 needs_setup 或 must_change_password 会话；body 仅 new_password（`extra="forbid"`）；新密码等于当前初始/临时密码 → 422 `password_reuse`（Q15/Q20）；条件更新命中 0 行 → 409 `password_state_conflict`（Q18）；同时设置新 cookie |

`UserResponse = {id,email,system_role,needs_setup,must_change_password,username,avatar_url}`；`AdminUserResponse` 额外包含 `created_at`、`status`（按需求保留的预留字段，本期恒为 `"normal"`，前端只展示不据此分支）。`AdminUserListResponse = {items,total,page,page_size,total_pages}`；所有列表项都不含 password_hash、oauth_id、初始密码或临时密码。所有返回 `UserResponse`/`AdminUserResponse` 的端点——GET/PATCH `/me`、自助与管理端头像、管理端 POST 创建/PATCH 用户、register、initialize、complete-password-setup——统一经 `user_to_response` 序列化，不再手工构造；新增响应字段带默认值（`must_change_password=False`、`username/avatar_url=None`），既有 `UserResponse(id=…, email=…, system_role=…)` 构造与断言不变。本批新增/修改的请求模型（PATCH `/me` 与管理端 PATCH 用户共用的 `{username}` 模型、管理端创建用户、complete-password-setup、change-password）一律 `extra="forbid"`，未知字段 422；Pydantic 校验类 422（含 `extra_forbidden`）保留 FastAPI 默认 `detail: [...]` 列表形态，不包装为 `{code,message}`（前端 `parseAuthError` 对列表形态不报错、退回通用文案）；管理端 router（`/api/v1/auth/admin/users*`）经自定义 `route_class` 去掉每条错误的 `input`/`ctx`（Q23），其余路由保持 FastAPI 默认。`initial_password` 声明为 `Any = None`：路由先判定是否字符串，再调用共享强度规则，缺失/非字符串/空值/过短/常见密码统一返回 `initial_password_invalid`；`email` 声明为可选、缺失由路由返回 `email_required`。这两处字段级处理只负责给出可本地化错误码；保密由 route_class 兜底——请求体不是 JSON 对象时，Pydantic 的 `model_attributes_type` 会把整个 body（含密码）放进 `input`，字段级声明覆盖不到（实测，Q23）。

`LoginResponse = {expires_in,needs_setup,must_change_password}`，不在 body 返回 token。complete-password-setup 复用现有密码强度校验并拒绝复用当前密码（Q15），再经 `complete_password_setup(user_id, expected_token_version=user.token_version, password_hash)` 单行条件更新：hash 更新、token_version 在 DB 内 +1、清 needs_setup/must_change_password，重签 cookie 并返回最新用户。

### 4.2 错误码

统一使用 FastAPI `{detail:{code,message}}`；既有中间件/require_admin 的字符串 detail 保持兼容，前端按 HTTP status 辅助映射。

| 条件 | HTTP | code / 行为 |
|---|---:|---|
| username 空白、过短/长、非法字符、纯标点 | 422 | `username_invalid` |
| username 被占用（含大小写变体与 DB race） | 409 | `username_taken` |
| 预建 email 已存在（含 DB race） | 409 | `email_already_exists`；自助 register 的既有 400 不变 |
| 预建请求缺 email（路由判定，不走 Pydantic `missing`） | 422 | `email_required`，响应不含请求体 |
| 预建初始密码缺失、非字符串、为空、过短或属于常见密码 | 422 | `initial_password_invalid`；路由返回通用消息，响应不含任何请求体内容 |
| 头像超过 2MiB | 413 | `avatar_too_large` |
| Pillow 识别的真实格式 ∉ JPEG/PNG/WEBP、SVG/文本伪装 | 415 | `avatar_unsupported_type` |
| 损坏、像素超限、空文件 | 422 | `avatar_invalid` |
| 扩展名缺失或与真实格式不符、但真实格式合法 | 200 | 接受并按真实格式处理，记 warning（Q8） |
| reset 目标为 admin | 403 | `admin_target_forbidden` |
| 强制会话访问非允许业务 API | 403 | `password_change_required` |
| 非强制用户调用 complete-password-setup | 409 | `password_setup_not_required` |
| 强制改密的新密码等于当前初始/临时密码 | 422 | `password_reuse` |
| complete / change-password 的条件更新命中 0 行（并发 reset 或 logout 改变了 token_version） | 409 | `password_state_conflict`，前端提示重新登录 |
| 普通用户访问管理接口 | 403 | 现有 `Admin access required` |
| 未登录 | 401 | 现有 `not_authenticated` / token 错误 |
| 目标用户不存在；GET 头像时用户无头像或 `v` 缺失/不匹配（自助/管理端 DELETE 在目标用户存在时幂等 200，不 404） | 404 | `user_not_found` / `avatar_not_found` |
| 本批请求模型收到未知字段 | 422 | FastAPI 默认 `extra_forbidden` 列表形态，不包装；管理端路由的每条错误不含 `input`/`ctx`（Q23） |
| 缺失/错误 CSRF | 403 | 现有 CSRF 文本，不得放宽 |

### 4.3 文件与日志事务边界

- 上传先流式写随机临时文件并逐块计数，再做 Pillow 校验和重编码；临时文件落在头像目录内（同文件系统，保证原子 rename；不进系统 `/tmp`）；数据库更新成功前不删除旧头像。真实硬上限由 nginx 决定（`nginx.conf` 与 `nginx.local.conf` 的 catch-all `/api/` 均为 50M）——Starlette 在端点被调用前已把 multipart body 全部 spool 到磁盘，2MiB 是应用层判定，经 nginx 到达应用的 2MiB+1 字节会得到契约化 413 而非 nginx 拦截；前端 413 处理仍容忍 nginx 超限时的 HTML 响应体。
- 新文件落盘 → `set_avatar` 提交（旧 key 由 CAS 条件更新确认，Q22）；提交失败删除新文件并保留旧 key/旧文件；提交成功后删除返回的旧 key 文件，删除失败只记 warning，不影响新 URL。
- 删除先提交 `set_avatar(NULL)` 再删除旧文件；文件删除失败只产生不可访问的孤儿文件和 warning，不恢复 DB。
- 管理操作日志格式包含 `actor_id`、`target_user_id`、`action ∈ {user_create,password_reset,username_update,avatar_update,avatar_delete}`、`occurred_at(UTC ISO 8601)`；成功记 info，失败（含 `admin_target_forbidden`、目标不存在、email/username 冲突）记 warning 并附 `reason`。`user_create` 成功时 `target_user_id` 为新用户 ID；创建前校验失败或 INSERT 失败时 `target_user_id=null`、以 `reason` 区分，不得伪造目标 ID 或把重名已有用户当作新建目标。不记录初始/临时密码、password_hash、上传 bytes、原始 filename 或完整请求/响应。

## 五、串行 PR 与任务依赖

| PR | 范围 | 可独立验证的交付 | 依赖 |
|---|---|---|---|
| A / `user-account-identity-backend` | Task 0–5 | SQLite/Postgres 契约、用户名与头像自助/管理 API、用户列表；不破坏现有 UI | Task 0 确认链头 |
| B / `user-account-identity-frontend` | Task 6–8 | 用户资料页、侧边栏、忘记密码提示、管理列表与资料纠错 UI | 使用 PR A 已合入接口 |
| C / `user-account-password-reset` | Task 9–12 | 管理员预建普通账号、管理重置、创建/一次性密码弹窗、后端强制限制、SSR/页面强制改密、全量验收 | 不得拆成只合后端或只合前端 |

三个 PR 都涉及本计划与各自 changelog；PR B/C 都碰用户管理组件和 i18n，必须串行。禁止据此计划做并行 worktree 派发。

**合入判据（三个 PR 通用）：** OCR 的实际严重度标签是 low / medium / high，没有 Critical/Important——medium 及以上的内联发现按 AGENTS.md 的 Important 处理：修复，或附证据婉拒；low 一轮内批量修或婉拒。每轮处置写成一条 PR 评论。CI 全绿、且最近一轮没有未处置的 medium+ 时 `gh pr merge --rebase`。每次 push 都会重跑一轮 OCR，发现数不单调递减，修复前先把同一处的失败模式列全再一起推。

---

## Task 0：执行基线、漂移与文档准备

**Files:**
- Modify: `docs/plans/2026-11-28-user-account-system-plan.md`
- Create: `docs/changelog/changelog-<执行日>-user-account-system-batch-a.md`
- Reference: `docs/findings-backlog.md`（只读复核；不修改用户当前未提交内容）

- [x] **Step 1：检查漂移。** 运行 `git status --short`、`git diff --stat 5b8fd0fb -- backend/app/gateway backend/packages/harness/deerflow/persistence frontend/src/core/auth frontend/src/core/account frontend/src/components/workspace/settings frontend/src/components/workspace/workspace-nav-menu.tsx`；确认唯一 Alembic head 仍是 `q0d1e2f3a4b5`，否则更新本计划的 revision/down_revision/测试常量并说明。
- [x] **Step 2：建立隔离工作区。** 使用 `using-git-worktrees`；不碰主 clone 的未提交文件，使用全新临时 `DEER_FLOW_HOME` 和 SQLite，不链接真实运行数据库。**本计划文件在主 clone 中是未跟踪状态：执行开始时先把它单独作为纯 docs 提交直推 main（只含该文件，AGENTS.md 允许纯 docs 直推），之后每个批次分支从 `origin/main` 开出即自带本文件，各 PR 只勾自己的框；不得把主 clone 其他未提交/未跟踪文件带入。** 环境初始化：`cd backend && uv sync --frozen`、`cd frontend && pnpm install --frozen-lockfile`（离线可用则加 `--offline`）。
- [x] **Step 3：跑基线定向回归。** `cd backend && PYTHONPATH=. uv run pytest tests/test_auth.py tests/test_auth_type_system.py tests/test_auth_middleware.py tests/test_csrf_middleware.py tests/test_initialize_admin.py -q`；`cd frontend && pnpm exec vitest run --project dom tests/unit/components/workspace/settings/settings-dialog-roles.dom.test.tsx tests/unit/components/workspace/workspace-nav-menu.dom.test.tsx`。基线红先报告，不在本批修无关问题。
- [x] **Step 4：创建 Batch A changelog 并更新状态。** 状态原行改为“未执行（执行中：PR A）”，changelog 含 TL;DR、验收记录、未验证项、部署注意项。

## Task 1：用户字段、函数唯一索引与幂等迁移

**Files:**
- Create: `backend/packages/harness/deerflow/persistence/migrations/versions/r1a2b3c4d5e6_add_user_profile_fields.py`
- Modify: `backend/packages/harness/deerflow/persistence/user/model.py`
- Modify: `backend/packages/harness/deerflow/persistence/migrations/_helpers.py`
- Create: `backend/tests/test_user_profile_migration.py`
- Modify: `backend/tests/test_persistence_bootstrap.py`（仅在空库字段/索引断言需要处补充）

**Interfaces:**
- Produces: `UserRow.username/avatar_url/must_change_password`、`uq_users_username_lower`、SQLite/Postgres 均可执行的 upgrade/downgrade。

- [x] **Step 1：写失败迁移测试。** `test_user_profile_revision_upgrades_previous_head` 验证三列、索引、旧行 username/avatar 为 NULL 且 must=false（升到 **head** 后经 `sqlite_master` 断言索引仍在，兼作日后 users 表 batch 重建丢索引的回归哨兵）；`test_username_lower_unique_and_multiple_null` 验证 Alice/alice 冲突和两个 NULL；`test_user_profile_revision_is_idempotent_for_expression_index` 连续执行创建/升级不重复建索引；`test_user_profile_revision_downgrades_cleanly` 验证索引与列消失；`test_empty_bootstrap_has_profile_schema` 验证 create_all 与 revision 同形；Postgres 方言编译断言包含 `lower(username)`。另写 `test_postgres_profile_revision_round_trip`（`@pytest.mark.integration`，开头 `pytest.importorskip("asyncpg")`——asyncpg 是可选 extra，默认 venv 未装，不 skip 会在 `init_engine` 处 ImportError；仅 `TEST_POSTGRES_URL` 存在时运行，否则明确 skip），供 Task 12 真实 Postgres 验收复用。
- [x] **Step 2：运行并确认 RED。** `cd backend && PYTHONPATH=. uv run pytest tests/test_user_profile_migration.py -q`，预期因 revision/字段不存在而失败。
- [x] **Step 3：实现模型、迁移与索引反射加固。** ORM 和 revision 都声明 `lower(username)` 唯一索引；helpers 的 columns 类型允许 SQL 文本表达式，在 SQLite 下从 `sqlite_master` 获取索引名，create/drop 共用，其他 dialect 保持 inspector 路径，并同步更新 docstring。禁止用 `IF NOT EXISTS` 掩盖不同定义同名索引。顺序不可调换并在 revision 内写注释钉住原因：SQLite batch 模式重建表时无法反射表达式索引——必须先加列后建索引（upgrade）、先删索引后删列（downgrade）；ORM 模型旁同时注明：日后任何对 `users` 做 SQLite batch 重建的 revision 都会静默丢掉该索引，须在同一 revision 内重建。
- [x] **Step 4：运行并确认 GREEN。** 重跑 Step 2，再跑 `tests/test_persistence_bootstrap.py tests/test_persistence_bootstrap_legacy_columns.py tests/test_usage_tombstones_migration.py -q`。
- [x] **Step 5：提交。** `feat(auth): 增加用户资料字段与大小写不敏感唯一索引`。

## Task 2：用户名校验与聚焦仓储更新

**Files:**
- Create: `backend/app/gateway/auth/username.py`
- Modify: `backend/app/gateway/auth/models.py`
- Modify: `backend/app/gateway/auth/repositories/base.py`
- Modify: `backend/app/gateway/auth/repositories/sqlite.py`
- Modify: `backend/app/gateway/auth/local_provider.py`
- Create: `backend/tests/test_username_validation.py`
- Create: `backend/tests/test_user_repository_profile.py`
- Modify: `backend/tests/test_auth.py`（新字段 round-trip）

**Interfaces:**
- Produces: `validate_username(raw: str) -> str`、`username_lookup_key(value: str) -> str`、`UsernameValidationError`、`UsernameAlreadyExistsError`、`EmailAlreadyExistsError`、Task 3/4 使用的 `set_username`、Task 5 使用的 `list_users`，以及 Task 9 预建所需的 create 冲突映射。

- [x] **Step 1：写校验失败测试。** 参数化覆盖 trim 后 2/32 边界、中文基本区、中英文数字混排、`a_b.c-d`、`Alice`→lookup `alice`；NFC（Q24）：兼容区 U+F900 规范化为 U+8C48 后返回；拒绝空串/全空白/1 与 33 字符/内部空格与 tab/控制字符/纯 `_-.`/emoji/其他标点/斜杠/增补平面汉字（如 U+20000）/NFC 后不落在基本区的兼容区码位（如 U+FA0E）。明确 Python `len` 与前端 `Array.from` 的 code point 口径。
- [x] **Step 2：写仓储失败测试。** 新字段 create/read/update round-trip；同用户只改大小写成功；异用户 Alice/alice 409 领域异常；兼容区写法（U+F900）与已存在的基本区同形名（U+8C48）同样冲突；数据库直接插入大小写变体仍触发 IntegrityError；`create_user()` 对 email 冲突抛 `EmailAlreadyExistsError`、对 username 冲突抛 `UsernameAlreadyExistsError`，不得混报，其他 IntegrityError 原样抛出；q 对 email/username 大小写不敏感且 `%`/`_` 按字面搜索；每页 20、第二页、空页、稳定排序和 total；不泄露 password_hash 给响应 DTO；`update_user()` 不触碰新列——先 `set_username`，并用直接 SQL 写入 avatar_url 与 must_change_password（`set_avatar` 到 Task 3 才实现），再用陈旧 `User` 对象调 `update_user()`（模拟 logout/rehash 路径），断言三个新列保持库值而非被回滚。
- [x] **Step 3：确认 RED。** `PYTHONPATH=. uv run pytest tests/test_username_validation.py tests/test_user_repository_profile.py tests/test_auth.py -q`。
- [x] **Step 4：实现最小代码。** 校验函数只做规范与异常；set_username 在事务内查重，仅把 `uq_users_username_lower` 唯一冲突映射为 UsernameAlreadyExistsError；create_user 按 3.2 的实测形态映射 email/username 冲突（SQLite 子串：`users.email` / `uq_users_username_lower`；Postgres `constraint_name`），新增 `EmailAlreadyExistsError(ValueError)` 保持既有 register 的 ValueError 捕获兼容；其他 IntegrityError 均原样抛出。list_users 使用转义 contains 与稳定排序；row converters（`_row_to_user`/`_user_to_row`）补全新字段；`update_user()` 只写既有认证列、**不**写新列（其 app 调用方在 Task 10 全部改走聚焦方法，Q18）。
- [x] **Step 5：确认 GREEN 并提交。** 重跑上述测试与 `test_harness_boundary.py`；提交 `feat(auth): 增加用户名校验与资料仓储方法`。

## Task 3：安全头像存储、版本标识与缓存读取基础

**Files:**
- Create: `backend/app/gateway/auth/avatar.py`
- Modify: `backend/app/gateway/auth/repositories/base.py`
- Modify: `backend/app/gateway/auth/repositories/sqlite.py`
- Modify: `backend/app/gateway/auth/local_provider.py`
- Create: `backend/tests/test_avatar_store.py`

**Interfaces:**
- Produces（纯文件层）：`AvatarStore.write(user_id: str, file: UploadFile) -> StoredAvatar`、`AvatarStore.resolve(user_id: str, avatar_key: str) -> Path`、`AvatarStore.delete(user_id: str, avatar_key: str | None) -> None`；`StoredAvatar.key` 只含 `<32hex>.png`。
- Produces（事务编排层）：`AvatarService.upload(user_id: str, file: UploadFile) -> User`、`AvatarService.remove(user_id: str) -> User`，以及 `get_avatar_service() -> AvatarService`。Service 调用仓储 `set_avatar` 并负责新旧文件补偿；Store 不 import provider，路由不自行拼事务步骤。

- [x] **Step 1：写失败测试。** 用 Pillow 在内存生成合法 jpg/jpeg/png/webp；验证 2MiB 恰好接受、+1 字节 413、空文件/伪造 SVG/文本/损坏图/超 4096px 或 16MP 拒绝；扩展名缺失或与真实格式不符但真实格式合法 → 接受并按真实格式处理（记 warning，Q8）；路径穿越文件名不进入存储名；EXIF orientation 与 RGBA 正确转换；最终 PNG 最长边≤512。
- [x] **Step 2：写生命周期失败测试。** write 生成随机 key，resolve 只接受严格格式且拒绝 `../`/斜杠/绝对路径；用真实 SQLite + AvatarService 验证 upload 在 DB 失败时删新留旧、成功后删旧；remove 在 DB 提交后才删文件；重复删除文件不报错；set_avatar(NULL) round-trip；**并发补偿（CAS，Q22）**：在 `set_avatar` 读旧值与条件 UPDATE 之间注入一次并发替换（确定性 hook，不靠线程），断言重试后返回的旧 key 正是被覆盖的那个；“本人上传 A”与“管理员代传 B”交错后，DB 指向的文件一定存在、被替换的文件一定被删、无孤儿文件；连续 3 次 CAS 失败时抛错且新文件被删。
- [x] **Step 3：确认 RED。** `PYTHONPATH=. uv run pytest tests/test_avatar_store.py -q`。
- [x] **Step 4：实现 Store、Service 与流式上限。** Store 使用临时目录/随机临时文件、原子 rename、`ImageOps.exif_transpose` 和现有 Pillow；Service 按第 4.3 节编排 DB 与文件补偿。不读取整个上传文件到内存，不跟随用户 filename 写路径，不新增依赖。
- [x] **Step 5：确认 GREEN 并提交。** 重跑本文件和 `test_upload_validation_logo.py`；提交 `feat(auth): 增加私有头像安全存储`。

## Task 4：当前用户资料与头像 API、CSRF 收紧

**Files:**
- Create: `backend/app/gateway/routers/auth_profile.py`
- Modify: `backend/app/gateway/routers/auth.py`
- Modify: `backend/app/gateway/auth/models.py`
- Modify: `backend/app/gateway/auth/errors.py`
- Modify: `backend/app/gateway/app.py`
- Modify: `backend/app/gateway/csrf_middleware.py`
- Create: `backend/tests/test_auth_profile_routes.py`
- Modify: `backend/tests/test_auth_type_system.py`
- Modify: `backend/tests/test_csrf_middleware.py`
- Modify: `backend/tests/test_auth_middleware.py`

**Interfaces:**
- Consumes: `get_avatar_service()` 处理上传/删除的事务编排，`AvatarStore.resolve()` 只负责已认证 GET 的文件定位。
- Produces: `user_to_response(user: User) -> UserResponse`，把内部 avatar key 转成带版本号的受保护 URL；实现 Task 6 的 /me、PATCH、self avatar 和 GET avatar 契约。

- [x] **Step 1：写 API 失败测试。** 使用真实 SQLite + AuthMiddleware + CSRFMiddleware：/me 新字段；PATCH trim 成功、422/409、邮箱不变；上传后 GET 200 PNG、URL 版本变化、刷新仍可读取；`v` 四组——缺失、格式错误、旧版本 → 404，当前版本 → 200；DELETE 后 GET 404（旧 `v` 亦 404）、再次 DELETE 仍 200；其他登录用户 GET 200、匿名 401；私有缓存/nosniff/Vary 头正确。
- [x] **Step 2：写安全失败测试。** PATCH /me 无 CSRF 403、正确 CSRF 才进入校验；POST/DELETE avatar 同样检查；PATCH /me 带未知字段 422（`extra_forbidden`，FastAPI 默认列表形态）；非法 id 422、目标不存在 404；所有响应不含 password_hash；错误 detail code 与第四节一致。
- [x] **Step 3：确认 RED。** `PYTHONPATH=. uv run pytest tests/test_auth_profile_routes.py tests/test_csrf_middleware.py tests/test_auth_middleware.py -q`。
- [x] **Step 4：实现路由与序列化。** auth.py 的 GET /me、register、initialize 改用统一序列化器 `user_to_response`（新 router 的端点同样只用它）；新 router 挂载到 app；删除 `/me` 的特殊 CSRF 豁免但不动登录/注册等豁免；结构化错误码加入 AuthErrorCode；PATCH /me 请求模型 `extra="forbid"`。
- [x] **Step 5：确认 GREEN 与认证回归。** 重跑上述文件以及 `test_auth.py test_auth_type_system.py test_initialize_admin.py test_csrf_token_endpoint.py test_admin_dependency.py test_harness_boundary.py`。
- [x] **Step 6：提交。** 提交 `feat(auth): 开放当前用户资料与私有头像接口`（PR A 全量门禁在 Task 5 Step 4）。

## Task 5：管理端用户列表与用户名/头像纠错 API

**Files:**
- Create: `backend/app/gateway/routers/auth_admin.py`
- Modify: `backend/app/gateway/app.py`
- Modify: `backend/app/gateway/auth/models.py`
- Create: `backend/tests/test_auth_admin_users.py`

**Interfaces:**
- Consumes: Task 2 `list_users/set_username`、Task 3 `get_avatar_service()/AvatarStore.resolve()`、Task 4 序列化器。
- Produces: Task 8 的列表和资料纠错接口；本任务尚不实现预建账号或 reset-password。

- [x] **Step 1：写权限与列表失败测试。** admin 200、普通用户 403、匿名 401；检查路由 dependencies 确实为 require_admin。构造 21 个用户验证默认 20+1、total_pages、q 搜索 email/username、未设置 username 返回 null、status=normal、created_at 合法、响应无 hash/oauth_id、响应带 `Cache-Control: no-store`。管理端 PATCH / POST / DELETE avatar 缺失、错误 CSRF 均 403，合法 CSRF 才进入业务校验。
- [x] **Step 2：写纠错与日志失败测试。** admin 可改普通/管理员 username，可代传/代删头像；非法用户名/重名/目标不存在按契约；caplog 含 actor/target/action/occurred_at，且不含 password_hash、临时秘密或原始 filename；失败路径（目标不存在、重名）记 warning 且含 reason。
- [x] **Step 3：确认 RED 后实现。** 新 router 以 `/api/v1/auth/admin/users` 为 prefix 并 router 级 Depends(require_admin)；共享用户端校验和存储，不写第二套规则。
- [x] **Step 4：确认 GREEN 并跑 PR A 全量门禁。** 定向测试 + `test_admin_dependency.py test_auth_profile_routes.py test_auth_middleware.py`；**先**跑 `pre-commit run --files <本 PR 改动文件>`（ruff format / eslint --fix / prettier --write 会改写文件，必须在全量测试之前，保证被测树 = 提交树），若有文件被改写则重跑定向测试；再后台运行 `cd backend && uv run pytest tests/ -q` 等完成；最后 `uv run ruff check app tests packages/harness/deerflow/persistence` 与根 `make check`。
- [x] **Step 5：补 changelog、提交并走 PR。** 提交 `feat(auth-admin): 增加用户列表与资料纠错接口`；changelog 验收记录逐条填实际输出；推送后按「五」的合入判据处理 OCR，CI 全绿后 rebase 合入，再开 PR B。（PR A #76 于 2026-12-01 合入 main，`e393115b`。）

## Task 6：前端用户类型、账户 API、共享身份与头像组件

**Files:**
- Create: `docs/changelog/changelog-<执行日>-user-account-system-batch-b.md`（PR B 开工即建）
- Modify: `docs/plans/2026-11-28-user-account-system-plan.md`（PR B 开工时状态原行改为“未执行（执行中：PR B）”，逐项勾选）
- Create: `frontend/src/core/account/types.ts`
- Create: `frontend/src/core/account/profile.ts`
- Create: `frontend/src/core/account/api.ts`
- Create: `frontend/src/components/workspace/settings/user-avatar.tsx`
- Modify: `frontend/src/core/auth/types.ts`
- Modify: `frontend/src/core/auth/server.ts`
- Modify: `frontend/src/core/auth/AuthProvider.tsx`
- Modify: `frontend/src/components/workspace/workspace-nav-menu.tsx`
- Create: `frontend/tests/unit/core/account/profile.test.ts`
- Create: `frontend/tests/unit/core/account/api.dom.test.ts`
- Create: `frontend/tests/unit/core/auth/types.test.ts`
- Create: `frontend/tests/unit/core/auth/server.test.ts`
- Modify: `frontend/tests/unit/components/workspace/workspace-nav-menu.dom.test.tsx`

**Interfaces:**
- Produces: `getDisplayName(user)`、`getAvatarInitial(user)`、`getSafeAvatarUrl(user)`、`requiresPasswordSetup(user) = needs_setup || must_change_password`、`AccountApiError`、profile/admin API 函数和共享 `UserAvatar`；`userSchema` 新字段一律 `.nullish()`/`.optional()`、**不加 `.default()`**（zod 3.25 下 `.default()` 会让 `z.infer` 把字段变成必填，8 个 `initialUser={{…}}` DOM 测试夹具与 `server.ts` 的 e2e 合成用户会在 tsc 处红——2026-11-30 实测 TS2739），读取一律经上述 helpers 按 null/false 归一；前端 AuthErrorCode 同步新增本批结构化错误码。

- [x] **Step 1：写纯逻辑失败测试。** username 优先、空 username 回退邮箱前缀、异常空 email 回退 guest；中文字符首字、ASCII 大写；avatar 按完整格式 `^/api/v1/auth/users/{UUID}/avatar?v={32hex}$` 校验（不是 startsWith），拒绝外部/javascript/data URL、路径穿越和额外 query；缺省新字段的旧形态 `/me` JSON 可解析，helpers 把缺省按 null/false 处理；SSR 对任一强制标记返回 needs_setup。
- [x] **Step 2：写 API 与组件失败测试。** PATCH JSON 自动带 CSRF；avatar FormData 不手工 Content-Type；413/409/网络错误保留 AccountApiError code；AuthProvider.refreshUser 后 nav 立即显示新 username/头像，无 username 不空白；图片加载失败回退字母。
- [x] **Step 3：确认 RED。** `pnpm exec vitest run --project node tests/unit/core/account tests/unit/core/auth/types.test.ts tests/unit/core/auth/server.test.ts` 与对应 dom 文件分别运行。
- [x] **Step 4：实现共享模块。** 不在组件内各写邮箱前缀/头像规则；API 统一使用 fetcher；AuthProvider 用 userSchema 验证刷新结果；UserAvatar 使用原生 `<img>`（Q19：仓库无 `next/image` 先例；src 保持同源 `/api/...`，浏览器直接携带 cookie，CSP `img-src 'self'` 已覆盖），React 文本渲染用户名。
- [x] **Step 5：确认 GREEN 并提交。** 运行新增测试、nav 测试、`tests/unit/core/auth/next-path.test.ts tests/unit/core/auth/csrf.test.ts`；提交 `feat(account): 建立前端用户身份与头像共享层`。

## Task 7：用户个人资料、账号页 i18n 与忘记密码提示

**Files:**
- Create: `frontend/src/components/workspace/settings/profile-settings-section.tsx`
- Modify: `frontend/src/components/workspace/settings/account-settings-page.tsx`
- Modify: `frontend/src/app/(auth)/login/page.tsx`
- Modify: `frontend/src/core/i18n/locales/types.ts`
- Modify: `frontend/src/core/i18n/locales/zh-CN.ts`
- Modify: `frontend/src/core/i18n/locales/en-US.ts`
- Create: `frontend/tests/unit/components/workspace/settings/profile-settings-section.dom.test.tsx`
- Create: `frontend/tests/unit/components/workspace/settings/account-settings-page.dom.test.tsx`
- Create: `frontend/tests/unit/app/(auth)/login/page.dom.test.tsx`
- Create: `frontend/tests/e2e/account-profile.spec.ts`

**Interfaces:**
- Consumes: Task 4 self API、Task 6 API/identity/UserAvatar。

- [x] **Step 1：写 Profile 行为失败测试。** 展示头像/username/只读 email/本地化 role；保存成功更新表单并调用 refreshUser；空白/非法/409/413（应用层契约化 413；nginx 超限时返回的 HTML 413 也须回退到通用文案而非 JSON 解析报错）/415/422/网络错误显示对应语言；上传和删除立即刷新；无 username 不发送空串清空请求。
- [x] **Step 2：写登录提示与账号页回归。** 登录模式显示“忘记密码？”，点击只显示“请联系管理员重置密码”且不调用任何账号探测 API；注册模式不显示。账号页邀请码、改密、登出既有行为不变且使用中英文 key。
- [x] **Step 3：确认 RED 后实现。** Profile 独立成组件并替换原只有 Email/Role 的 section；登录提示为本地 UI 状态，不新增后端端点；完成本批涉及的 account-settings-page 文案 i18n，不顺手重构邀请码业务。
- [x] **Step 4：写并运行 Playwright 行为测试。** mock 真实 HTTP 契约，覆盖修改成功/大小写重复、上传刷新持久、删除回字母、非法格式和超 2MiB 提示、无用户名回退；常规 mock 套件不用于强制改密流程。
- [x] **Step 5：运行检查并提交。** 相关 Vitest + `pnpm exec playwright test tests/e2e/account-profile.spec.ts` + `pnpm check`；提交 `feat(account): 增加个人资料设置与忘记密码提示`。

## Task 8：设置内用户管理与资料纠错界面

**Files:**
- Modify: `docs/plans/2026-11-28-user-account-system-plan.md`（逐项勾选；PR B 状态行与 Batch B changelog 已在 Task 6 建立）
- Create: `frontend/src/components/workspace/settings/user-management-page.tsx`
- Create: `frontend/src/components/workspace/settings/edit-user-dialog.tsx`
- Modify: `frontend/src/components/workspace/settings/settings-dialog.tsx`
- Modify: `frontend/src/core/i18n/locales/types.ts`
- Modify: `frontend/src/core/i18n/locales/zh-CN.ts`
- Modify: `frontend/src/core/i18n/locales/en-US.ts`
- Modify: `frontend/tests/unit/components/workspace/settings/settings-dialog-roles.dom.test.tsx`
- Create: `frontend/tests/unit/components/workspace/settings/user-management-page.dom.test.tsx`
- Create: `frontend/tests/unit/components/workspace/settings/edit-user-dialog.dom.test.tsx`
- Create: `frontend/tests/e2e/user-management.spec.ts`

**Interfaces:**
- Consumes: Task 5 admin API 与 Task 6 共享组件；本任务不提供预建/重置按钮，二者在 Task 11 接入同一页面。

- [x] **Step 1：写入口与列表失败测试。** 普通用户仍只有 account/appearance；admin 为 9 个 section 且可见用户管理；role 从 admin→user 时菜单和内容同帧收口。列表展示头像/username/未设置+邮箱前缀/email/role/created_at/normal，搜索、20 条分页、空态、加载和错误重试可用；卸载后重新挂载不得先渲染上一次的列表数据；**不卸载组件**、actor 从管理员 A 变为管理员 B（AuthProvider 的 `user.id` 变化）时，同帧清空旧列表并丢弃 A 的迟到响应。
- [x] **Step 2：写编辑行为失败测试。** 管理员可修改 username、上传和删除头像；成功后更新当前行；若目标是当前登录 admin，同时 refreshUser 更新侧边栏；失败保留弹窗和原行数据。
- [x] **Step 3：确认 RED 后实现。** 设置新增 `users` section（UsersIcon），不放 console；搜索时 page 重置 1，page_size 固定 20；列表数据用组件局部状态，以当前 `user.id` 作为列表组件 key/隔离键，请求携带发起时的 actor id、响应到达时 actor 已变则丢弃——**不跨账号留缓存**（登出不清 react-query 缓存是既有 backlog，列表含全员邮箱）；编辑 dialog 使用受控状态，关闭清理文件选择和错误，不写 localStorage。
- [x] **Step 4：写并运行管理端 Playwright。** 覆盖按邮箱/用户名搜索、分页、未设置显示、用户名纠错、代传/代删头像、普通用户入口隐藏（角色门控由 Vitest 补齐）。
- [x] **Step 5：运行 PR B 门禁并走 PR。** **先** `pre-commit run --files <本 PR 改动文件>`（格式化在前，理由见 Task 5 Step 4），再 `pnpm check && pnpm test`，目标 Playwright；后台跑 backend 全量确认前端阶段无回归；根 `make check` 全过。提交 `feat(account-admin): 增加设置内用户管理与资料纠错`；Batch B changelog 记录实际输出，按「五」的合入判据处理 OCR、CI 全绿后合入。（PR B #77 于 2026-12-01 合入 main，`2c50eacd`。）

## Task 9：管理员预建普通账号、密码重置与一次性临时密码 API

**Files:**
- Modify: `backend/app/gateway/auth/password.py`
- Modify（仅当把常见密码规则抽到 `auth/password.py` 时）: `backend/app/gateway/routers/auth.py`
- Modify: `backend/app/gateway/auth/repositories/base.py`
- Modify: `backend/app/gateway/auth/repositories/sqlite.py`
- Modify: `backend/app/gateway/auth/local_provider.py`
- Modify: `backend/app/gateway/routers/auth_admin.py`
- Modify: `backend/app/gateway/auth/errors.py`
- Modify: `docs/plans/2026-11-28-user-account-system-plan.md`（状态原行改为“未执行（执行中：PR C）”，逐项勾选）
- Create: `backend/tests/test_auth_admin_user_create.py`
- Create: `backend/tests/test_auth_admin_password_reset.py`

**Interfaces:**
- Produces: `AdminUserCreateRequest`、Task 11 的 `POST /api/v1/auth/admin/users`、`generate_temporary_password() -> str`、`reset_local_password(...)` 与 reset-password endpoint。

- [x] **Step 1：写预建成功与秘密边界失败测试。** admin 创建返回 201：role=user、email 为归一化后的值（输入 `User@EXAMPLE.COM` → 响应 `User@example.com`）、username 有值时保存 trim 后原值、省略/null 时为 NULL、avatar=NULL、must=true、needs_setup=false、token_version=0，hash 可验证初始密码；响应/日志/后续列表均不含初始密码或 hash，不签发新用户 cookie、不改变 admin 当前会话。邀请码功能开启时仍不要求且不消耗邀请码；caplog 含 actor/target/action=user_create/occurred_at，成功与失败日志均不含初始密码或完整请求体。
- [x] **Step 2：写预建校验与权限失败测试。** email 冲突（含 DB race）409 `email_already_exists`、username 冲突 409 `username_taken`；非法 username、未知字段 422；缺失/非字符串/空/过短/常见初始密码 422 `initial_password_invalid`——数组 `["<密码>"]`、对象 `{"value": "<密码>"}`、数字三类直接 API 调用均断言响应体不包含原始输入；**直接 API 调用缺 `email` 并携带有效初始密码 → 422 `email_required`，响应体任何位置都不得出现该密码**（非法 username / 未知字段的 422 同样断言不含密码）；**请求体整体不是 JSON 对象**——JSON 数组 `["<密码>"]`、JSON 字符串 `"<密码>"`、`application/x-www-form-urlencoded` 的 `initial_password=<密码>`——均 422 且响应体任何位置不含密码、错误条目无 `input`/`ctx` 键（Q23）；普通操作者 403、匿名 401；缺失/错误 CSRF 403，合法 CSRF 才进入业务校验；失败 warning 的 `target_user_id=null`、含 reason 且不含秘密。
- [x] **Step 3：写生成器与重置权限失败测试。** 临时密码恒为 12 位且字符只来自明确 alphabet（排除 `0/O/o/1/l/I/L`）；使用 `secrets.choice`；admin 可重置普通用户，普通操作者 403，目标 admin（含自己）403 `admin_target_forbidden`，不存在 404。
- [x] **Step 4：写重置会话与秘密边界失败测试。** 两个旧 token 重置后立即 401，DB token_version 只 +1、must=true、needs_setup=false、hash 可验证临时密码但响应/日志无 hash；重置响应为 `Cache-Control: no-store`；OAuth-only 普通用户也可重置；后续 GET 用户列表不含第一次明文，除新的 reset 调用外不存在任何临时密码读取路由；caplog 包含 actor/target/action/time 且不含秘密；目标为 admin 的 403 记 warning 且不含任何密码；reset-password 缺失/错误 CSRF 403、合法 CSRF 才进入业务校验；连续两次 reset 以最后一次为准，第一个临时密码立即失效。
- [x] **Step 5：确认 RED。** `PYTHONPATH=. uv run pytest tests/test_auth_admin_user_create.py tests/test_auth_admin_password_reset.py -q`。
- [x] **Step 6：实现预建与重置。** 管理端 router 改用自定义 `route_class`（`APIRoute` 子类，`get_route_handler` 内捕获 `RequestValidationError`，返回去掉每条错误 `input`/`ctx` 的 422 列表，Q23）——保密的唯一兜底。创建请求模型 `extra="forbid"`、`email` 声明为可选并由路由判定缺失（`email_required`）；初始密码声明为 `Any`、先在路由层判定为字符串，再调用与 register 相同的 min_length=8 + 常见密码规则（单一来源：现有 `routers/auth.py` 的 `_password_is_common`，可抽到 `auth/password.py` 供两处引用，不复制黑名单），错误统一转成 `initial_password_invalid`。扩展 `LocalAuthProvider.create_user()` 可选 username/must 参数，单条 INSERT 并复用 Task 2 的 email/username 冲突映射；创建不递增 token_version、不调用邀请码校验、不签发新会话。生成器与 reset_local_password 使用安全随机和单行更新；reset 成功才返回 `{temporary_password}`，DB 失败不返回秘密；不在 endpoint 写第二套 token 失效逻辑。
- [x] **Step 7：确认 GREEN 并提交。** 重跑两个新测试 + `test_auth.py test_logout_revocation.py test_auth_middleware.py test_auth_admin_users.py`；提交 `feat(auth-admin): 增加普通用户预建与一次性密码重置`。

## Task 10：强制改密后端、CLI 与自助改邮箱收口

**Files:**
- Modify: `backend/app/gateway/routers/auth.py`
- Modify: `backend/app/gateway/auth/models.py`
- Modify: `backend/app/gateway/auth/errors.py`
- Modify: `backend/app/gateway/auth/reset_admin.py`
- Modify: `backend/app/gateway/auth/local_provider.py`
- Modify: `backend/app/gateway/auth/repositories/base.py`
- Modify: `backend/app/gateway/auth/repositories/sqlite.py`
- Modify: `backend/app/gateway/auth_middleware.py`
- Create: `backend/tests/test_forced_password_change.py`
- Modify: `backend/tests/test_auth_type_system.py`
- Modify: `backend/tests/test_auth_middleware.py`
- Modify: `backend/tests/test_auth.py`
- Reference（只跑不改：其 `needs_setup is False` / setup-status 断言不受本批影响）: `backend/tests/test_initialize_admin.py`

**Interfaces:**
- Consumes: Task 1 must_change_password、Task 9 预建账号与 reset_local_password。
- Produces: complete-password-setup、LoginResponse 强制标记、AuthMiddleware 强制会话限制；3.2 的 `complete_password_setup`/`change_password`/`bump_token_version`/`rehash_password_hash` 及其调用方收口（Q18）；SSR/Task 11 依赖的最终行为。

- [x] **Step 1：写完整行为失败测试。** 管理员重置普通用户 → 两个旧客户端 401 → 临时密码登录响应 must=true → GET /me 可读但 PATCH /me、头像 API 和 workspace 业务 API 均 403 password_change_required → complete 无 CSRF 403 → 带 CSRF 但新密码填临时密码本身 → 422 `password_reuse`，强制标记不变、业务 API 仍 403 → 带 CSRF 且只提交不同的 new_password 成功 → 两强制标记 false、token_version 再 +1 → 新 cookie 可访问业务 API → 临时密码登录 401 → 新密码可登录。断言 `password_change_required` 的 PATCH/头像请求须带合法 CSRF——CSRF 中间件在 Auth 之外层，无 CSRF 会先得到普通 403；无 CSRF 的 403 单独断言。
- [x] **Step 2：写边界与回归测试。** 预建账号无旧会话，初始密码登录响应 must=true、业务 API 403，复用初始密码 422 `password_reuse`，不同新密码 complete 成功后初始密码登录 401；非强制用户 complete 409；弱/常见新密码 422；legacy needs_setup 用户同流程可用；OAuth-only 被重置后可 complete；普通 change-password 仍要求当前密码，提交 new_email 被拒绝；CLI 设置 must=true、不再要求改邮箱且凭据文件权限仍为 0600（仓库此前没有 `reset_admin` 测试：用例落 `test_forced_password_change.py`，以隔离 `DEER_FLOW_HOME` + 临时 SQLite 驱动 `reset_admin`，必要时把核心逻辑抽成接收 repo 的函数）；首次 initialize/register/invite 流程不变；change-password 与 complete 带未知字段 422（`extra="forbid"`）。**交错测试**（用陈旧 `User` 对象确定性复现，不依赖线程）：rehash×reset 后旧 token 仍 401、最新临时密码可登录；logout×reset 后 password_hash/token_version 不回滚；complete×第二次 reset 后第二次重置不被覆盖（complete 得 409 `password_state_conflict`）；reset×reset 以最后一次为准；普通 change-password 条件更新 0 行 → 409。
- [x] **Step 3：确认 RED。** `PYTHONPATH=. uv run pytest tests/test_forced_password_change.py tests/test_auth_type_system.py tests/test_auth.py tests/test_initialize_admin.py -q`。
- [x] **Step 4：实现专用接口与中间件 allowlist。** 完成接口只接收 new_password，并拒绝复用当前密码（Q15），再经 `complete_password_setup` 条件更新——命中 0 行时重读判定：404 `user_not_found` / 409 `password_setup_not_required` / 409 `password_state_conflict`；登录/me 返回 must 标记；强制会话默认拒绝业务 API，仅按方法 + 精确路径放行 GET /me、POST complete，既有公共登录/初始化/logout/csrf-token 保持原逻辑；**internal_user（`SimpleNamespace(id, system_role="internal")`，没有新字段属性）必须跳过强制判定**，否则 AttributeError → 500——在 `test_auth_middleware.py` 为 `test_protected_post_with_internal_auth_header_passes` 补“内部调用不受强制判定影响”断言；不改变 token_version 验证顺序。
- [x] **Step 5：移除改邮箱耦合、收口认证列写回并更新 CLI。** change-password 保持当前密码校验、拒绝 new_email，改走 `change_password(user_id, expected_token_version=user.token_version, …)`；logout 改走 `bump_token_version`；登录 rehash 改走 `rehash_password_hash`；reset_admin 改调 `reset_local_password`（must=true、needs_setup=false），打印“下次登录必须改密，邮箱不变”，凭据写文件逻辑不变。改完后 app 代码中 `update_user()` 零调用方（方法保留在接口里，Q18）。
- [x] **Step 6：确认 GREEN 并提交。** 跑新测试及 `test_auth_middleware.py test_csrf_middleware.py test_auth_type_system.py test_auth.py test_initialize_admin.py test_logout_revocation.py`（注意：`test_cli_auth_providers.py` 测的是 Codex/Claude 模型 CLI 凭据，与账号 CLI 无关，不作本批回归）；提交 `feat(auth): 完成强制改密会话与CLI闭环`。

## Task 11：预建账号、强制改密页面与一次性密码弹窗

**Files:**
- Create: `frontend/src/components/workspace/settings/create-user-dialog.tsx`
- Create: `frontend/src/components/workspace/settings/reset-password-dialog.tsx`
- Modify: `frontend/src/core/account/api.ts`（新增 createUserByAdmin/resetUserPassword，避免在 PR B 提前留下未使用导出）
- Modify: `frontend/src/components/workspace/settings/user-management-page.tsx`
- Modify: `frontend/src/app/(auth)/setup/page.tsx`
- Modify: `frontend/src/app/(auth)/login/page.tsx`
- Modify: `frontend/src/core/auth/types.ts`
- Modify: `frontend/src/core/i18n/locales/types.ts`
- Modify: `frontend/src/core/i18n/locales/zh-CN.ts`
- Modify: `frontend/src/core/i18n/locales/en-US.ts`
- Create: `frontend/tests/unit/components/workspace/settings/create-user-dialog.dom.test.tsx`
- Create: `frontend/tests/unit/components/workspace/settings/reset-password-dialog.dom.test.tsx`
- Create: `frontend/tests/unit/app/(auth)/setup/page.dom.test.tsx`
- Modify: `frontend/tests/unit/app/(auth)/login/page.dom.test.tsx`
- Modify: `frontend/tests/e2e/user-management.spec.ts`

**Interfaces:**
- Consumes: Task 9/10 最终后端契约、Task 6 `requiresPasswordSetup` 派生逻辑。

- [x] **Step 1：写预建账号失败测试。** 用户管理页提供“新建用户”入口；dialog 仅含 email、初始密码、可选 username，不含角色或邀请码字段，角色固定为普通用户。**提交前弹出确认框回显完整邮箱**（预建错邮箱的账号不可改邮箱、不可删，确认框是产品内唯一拦截），确认后才发请求，取消则保留表单输入；确认框展示原始输入并提示“最终以创建成功后的登录邮箱为准”。初始密码使用 password 输入框，空值/过短前端提示且不发请求，后端 `initial_password_invalid`、email/username 冲突显示本地化错误；创建 201 后关闭并卸载表单、清空全部输入、刷新当前列表与 total，成功提示显示响应里的归一化邮箱（输入 `User@EXAMPLE.COM` → 显示 `User@example.com`，不以表单输入为准），页面不二次展示初始密码，不把密码放入 toast、query cache、localStorage 或列表。关闭/ESC/遮罩清理状态，迟到响应不得重新挂载或把密码写入父状态；失败保留 dialog 且不显示伪成功。**actor 隔离**：创建与重置弹窗均纳入当前 actor 的隔离边界——`user.id` 变化时立即卸载弹窗并清空初始/临时密码，丢弃前一 actor 的全部迟到响应，不得仅靠手动关闭清理（测试覆盖“组件不卸载、admin A → admin B”）。
- [x] **Step 2：写一次性密码失败测试。** 普通用户行显示重置入口，admin 行不显示（直接调用 API 仍须 403）；行内先确认目标和影响；重置成功只在当前 dialog 显示 12 位密码且可复制；关闭/ESC/遮罩均卸载并清零，重开不出现旧值，关闭后在途请求的迟到响应不得重新挂载或写入父状态；不把密码放 toast、query cache、localStorage 或列表；失败不产生伪密码；admin 目标的 403 显示本地化提示。
- [x] **Step 3：写 Setup/Login 失败测试。** 模式判定写死：`init_admin` 仅由“未登录 + setup-status 返回 needs_setup”触发，与 `/change-password` 无关、保持不动；已认证且 `needs_setup || must_change_password`（含 legacy `needs_setup=true, must=false`、预建账号）一律走强制表单——没有 email/currentPassword 输入，仅 new+confirm；确认不一致/弱密码不请求；`password_reuse` 422 显示本地化提示；complete 返回 401（管理员在用户改密前再次重置或其他端登出，旧会话已失效——比 409 更常见）或 409 `password_state_conflict` 时提示重新登录并跳 `/login`，不停留在无法提交的表单；成功只调用 complete、refreshUser 后进入 workspace；登录响应任一强制标记时去 /setup；已认证强制用户访问 /login 也去 /setup 而非 workspace。
- [x] **Step 4：确认 RED 后实现。** 新建 dialog 条件挂载并只在局部受控状态处理初始密码，创建/重置弹窗以当前 `user.id` 为 key、actor 变化即卸载，成功提示使用响应中的归一化邮箱，提交前确认框回显完整邮箱（复用现有 Dialog/AlertDialog，不手改 `components/ui/`），username 空白时发送 null 而非空串，成功后仅消费无密码的 AdminUserResponse 并刷新列表；Setup 分模式保留首次管理员创建逻辑，删除强制模式的邮箱/当前密码状态和提交字段；登录读取 LoginResponse 而不是一律 workspace；重置 dialog 条件挂载确保状态销毁，直接在局部状态处理 fetch 结果，不把初始/临时密码放进 TanStack Query mutation cache。
- [x] **Step 5：扩展管理端 Playwright。** 覆盖预建成功（含邮箱确认框取消不发请求、确认后才创建、大写域名输入后成功提示显示归一化邮箱）、可选用户名、弱密码、email/username 冲突、创建后无密码回显/持久化，以及重置弹窗一次展示、复制、关闭后不可回看、再次重置生成新值；不将真实初始/临时密码写进测试报告或截图。
- [x] **Step 6：运行检查并提交。** 相关 Vitest + 两个目标 Playwright + `pnpm check`；提交 `feat(account): 完成账号预建、密码重置与强制改密界面`。

## Task 12：跨库、全量回归与行为级验收

**Files:**
- Create: `docs/changelog/changelog-<执行日>-user-account-system-batch-c.md`
- Modify: `docs/plans/2026-11-28-user-account-system-plan.md`
- Modify: `docs/findings-backlog.md`（先核对已有条目，缺失才追加）
- Test: 本计划全部新增/修改测试；真实证据放 `temp/2026-11-28-user-account-system/`（gitignored，不入库）

- [x] **Step 1：执行真实 Postgres 迁移验收。** 前置：`asyncpg` 是可选 extra，默认 venv 未装（`init_engine` 会直接 ImportError），先 `cd backend && uv sync --extra postgres`（测试本身开头已 `importorskip`）。若 Docker 可用，以后台任务启动仅绑定 `127.0.0.1:55432` 的临时 `postgres:16` 容器（测试专用库 `deerflow_plan`、测试专用口令 `plan-only`，不得复用真实凭据）；用带失败退出的有界 `pg_isready` 探测就绪后，执行 `cd backend && TEST_POSTGRES_URL='postgresql+asyncpg://postgres:plan-only@127.0.0.1:55432/deerflow_plan' PYTHONPATH=. uv run pytest tests/test_user_profile_migration.py::test_postgres_profile_revision_round_trip -q -m integration`，完成 upgrade head → 字段/索引/大小写重名/多 NULL → 一次 `create_user` 的 email 与 username 冲突映射（Postgres 走 `constraint_name` 路径，断言分别抛 `EmailAlreadyExistsError` / `UsernameAlreadyExistsError`）→ downgrade → upgrade；结束后停止并删除容器与临时卷。若本机无 Docker、镜像不可用或 asyncpg 无法安装，必须在 changelog 明写“真实 Postgres 未验证”及原因，不得以 SQLite 通过冒充。
- [x] **Step 2：后端全量与静态门禁。** 先 `pre-commit run --files <本 PR 改动文件>`（格式化在前，理由见 Task 5 Step 4）；后台运行 `cd backend && uv run pytest tests/ -q` 等完成；运行 `uv run ruff check app tests packages/harness/deerflow/persistence`；根目录 `make check`。输出关键行写入 changelog，不允许只写“测试绿了”。
- [x] **Step 3：前端全量与目标 E2E。** `cd frontend && pnpm check && pnpm test`，再运行 `pnpm exec playwright test tests/e2e/account-profile.spec.ts tests/e2e/user-management.spec.ts tests/e2e/sidebar.spec.ts`；记录收集数、通过数，清理本轮新生成且无需交付的报告。
- [x] **Step 4：真实隔离栈行为验收。** 用临时 DEER_FLOW_HOME/SQLite 启动 gateway、Next.js 和 nginx，准备 ≥21 个账号：1 名 admin + ≥20 名普通用户（脚本经 `/register` 批量创建，关闭邀请码；其中 2 名执行详细流程，其一始终不设用户名——`/register` 不写 username，即等同存量 NULL，无需改库），通过真实 API/浏览器完成下表；随后开启邀请码，另由 admin 通过本批 UI 预建 1 名普通用户执行验收 #12，不使用付费模型。初始/临时密码只用于当次操作，证据截图必须遮挡密码与 cookie。

| 验收 # | 必做行为与通过判据 | 自动化锚点 |
|---|---|---|
| 1 | 修改用户名后账号页和侧边栏即时更新，刷新及重新登录后仍保持；Alice 与 alice 不能同时占用 | Task 4/7、E2E profile |
| 2 | username=NULL 用户所有本批界面显示邮箱前缀，管理列表显示“未设置” | Task 6/8 |
| 3 | 上传后账号页/侧边栏显示新头像，刷新与重新登录仍在；删除回字母 | Task 3/4/7、E2E profile |
| 4 | SVG、伪造格式、>2MiB 被拒且旧头像不变，提示明确；恰好 2MiB 经 nginx 被接受，2MiB+1 由应用层返回契约化 413（非 nginx HTML） | Task 3/7 |
| 5 | 管理列表 email/username 搜索正确；第一页 20 条、第二页 ≥1 条、total_pages 正确 | Task 5/8 |
| 6 | 临时密码只在当前弹窗出现，关闭后不能回看；再次重置才有新密码 | Task 9/11 |
| 7 | 被重置用户两个旧会话的新请求立即 401；临时登录被强制改密且业务 API 403；用临时密码充当新密码被拒；改密后进入工作区、临时密码失效（在途流式连接按 Q16 不在本条承诺内） | Task 10/11 + 双浏览器上下文实测 |
| 8 | 普通用户管理 API 403；匿名头像 401；另一登录用户按契约可读头像；公开分享页无头像 | Task 4/5/10 |
| 9 | 登录、注册、初始化、邀请码、普通改密、CLI reset 回归；强制页无邮箱/当前密码 | Task 10 + 现有测试集 |
| 10 | 后端全量 pytest、前端 pnpm check/Vitest、目标 Playwright 全绿；中英界面无本批新增硬编码英文 | Step 2/3 + 两 locale 浏览器抽查 |
| 11 | 管理员修改普通用户用户名并代传/代删头像后，目标行与该用户重新登录后的资料一致；管理员编辑自己时侧边栏立即更新；普通用户及匿名调用按契约被拒 | Task 5/8、E2E user-management |
| 12 | 管理员以自设初始密码预建普通用户并预填用户名，提交前邮箱确认框回显完整地址、取消不发请求；创建响应/列表/日志均无密码且管理员会话不变；以大写域名邮箱预建时成功提示显示归一化地址并能用它登录；预填用户名在管理列表及改密后侧边栏可见；新用户首登只能强制改密且业务 API 403，复用初始密码 422，设置不同新密码后进入工作区且初始密码失效；邀请码开启时预建仍不消耗邀请码 | Task 9/10/11 + 双浏览器上下文实测 |

- [x] **Step 5：回滚演练与最终文档。** 按「六、回滚顺序」演练：① 构造一个 `must_change_password=true` 的用户，执行门禁查询 `SELECT id, email FROM users WHERE must_change_password`，确认清单非空时阻止直接恢复流量；② 该用户完成改密后，演练**应用回滚**（先把 `alembic_version` 改回本 revision 的 `down_revision`，再三 PR 整体回到 Task 0 基线、保留新列，Q25）——旧 gateway 启动成功，登录/改密冒烟通过，username/avatar_url 仍在库中；③ 在临时 SQLite 副本上额外演练 **schema downgrade → upgrade**，确认头像文件仍在磁盘但 username、avatar_url 及其关联丢失且重新 upgrade 不恢复；④ 回到新代码对②的库再次启动（前滚），revision 重跑且幂等跳过已存在的三列与索引；确认头像目录仍位于持久卷。在 changelog 写实际回滚结果、Postgres 是否实测、未验证项。核对 `docs/findings-backlog.md`：管理端列表跨账号缓存已有 2026-11-24 条目，缺失才追加，不重复登记。计划状态原行改为“已执行（跨库验收完成）”或“已执行（SQLite 完成；真实 Postgres 未验证，部署前阻断）”，并链接三份 changelog/PR。（演练结果见 Batch C changelog 验收记录 Step 5；状态行取两种写法之外的如实版本：SQLite 整栈完成，真实 Postgres 只验证了迁移往返与仓储 SQL、未做整栈。）
- [x] **Step 6：PR C 收尾。** 提交 `feat(account): 完成账号系统行为验收与交付记录`（若代码均在前序提交，可只提交文档）；按「五」的合入判据处理 OCR，CI 全绿后 rebase 合入。确认无在途后台任务，`git status` 无本批测试垃圾，不删除用户原有文件。（PR C #78 于 2026-12-02 合入 main，`6aff117a`；按用户决定，第 3 轮修复推送 CI 绿后合入，第 4 轮 OCR 的 9 条 low 不再阻塞、未处理。）

## 六、风险与回滚方案

| 风险 | 预防/探测 | 回滚与处置 |
|---|---|---|
| 迁移链漂移或同名不同义索引 | Task 0 检查唯一 head；helpers 不用 IF NOT EXISTS 掩盖定义差异 | 停止发布；从最新 head 写新 revision，不修改已合入历史迁移 |
| 存量/手工库已有冲突 username | 上线前只读检查 lower(username) 分组计数；迁移创建索引失败即中止 | 不做自动合并/回填；由管理员先纠错或清理冲突后重跑，保留原始备份 |
| SQLite/Postgres 函数索引差异 | SQLite 真迁移 + Postgres 方言编译 + 临时 Postgres 实测 | 若 Postgres 未验证则不得宣称跨库完成；修复迁移后再部署 |
| 上传伪装、解压炸弹、磁盘占用 | 2MiB 流式上限、真实解码、16MP/4096px 上限、重编码 PNG、随机文件名 | 请求失败清理临时文件；DB 失败保留旧头像；孤儿文件只告警不公开 |
| 预建账号初始密码由管理员知晓 / 预建错邮箱 | 仅允许普通用户、初始密码强度校验、创建即 must=true、创建/异常响应与日志不回显、首登拒绝复用；提交前邮箱确认框回显完整地址 | 未改密账号只能进入强制流程；疑似泄露立即重置；回滚按强制态清单处置，不得当作普通账号恢复流量。错邮箱账号不可改邮箱、不可删/禁用——只能运维改库，Q21 已拍板接受 |
| 密码重置不可撤销 | 二次确认、只允许普通目标、临时密码一次展示、日志脱敏 | 代码/Schema 回滚不能恢复旧 password_hash/token_version；如需恢复只能依赖事前 DB 备份并评估后续数据丢失，否则再次重置 |
| 强制改密封锁所有账号 | 精确 allowlist、legacy needs_setup 测试、CLI 保留、双会话实测 | 三 PR **整体**回滚到 Task 0 基线（起旧代码前先把 `alembic_version` 改回旧 head，Q25），回滚后用旧 CLI 重置受影响账号；不得只回滚 PR C（PR B 的 SSR 仍认强制标记而旧 /change-password 不清它，会形成 /setup 跳转循环）；不得通过放宽 require_admin/token 校验“修复” |
| 预建初始密码或重置临时密码被固化为永久密码 | complete 接口拒绝复用当前密码（Q15/Q20），422 `password_reuse` | 仅强制改密路径有此保护；普通 change-password 的同型检查不在本批 |
| 在途流式连接不受重置影响 | 如实承诺“新请求 401”（Q16），验收 #7 按此措辞 | 已建立的 SSE 跑到自然结束；如需切断另行立项（流内周期校验 token_version） |
| 并发写回撤销重置 | 全部认证列写回改为聚焦条件更新，reset/complete 单行原子、带 `expected_token_version`（Q18）；`set_avatar` 以 CAS 确认真正被替换的旧 key（Q22） | 条件更新 0 行 → 409 `password_state_conflict`，前端提示重新登录；任何路径不得回退为整行写回 |
| 回滚后强制态丢失 | 默认只回滚应用、保留新列（起旧代码前先把 `alembic_version` 改回旧 head，否则旧 gateway 启动即 `CommandError`，Q25）；回滚前执行并保存 `SELECT id, email FROM users WHERE must_change_password`；清单非空时恢复流量前用旧 CLI（写 `needs_setup=true`）逐一重置 | 旧代码不认 `must_change_password`，未处置的预建/重置强制态用户会以初始/临时密码无限制登录；不得用新 CLI 重置代替（它写的标记旧代码不认）。Schema downgrade 另行确认，且丢失 username/avatar_url 关联 |
| 大请求绕过 2MiB 上限 | 硬上限由 nginx 50M 决定（两份 conf 的 catch-all `/api/` 一致），2MiB 为应用层判定 | 前端 413 处理容忍 nginx HTML 响应；为头像路径单独收紧 nginx 限额需动 `docker/`，本批不做 |
| 头像删除/替换数据丢失 | 先 DB 后删旧文件，上传失败保留旧文件；发布前备份 avatar 目录 | downgrade 不删头像文件；已删除文件只能从文件备份恢复，不承诺自动恢复 |
| 前端缓存显示旧身份 | URL 版本化、私有 no-cache、保存后 refreshUser | 刷新/重新登录验证；不得用公开长缓存换取性能 |

**回滚顺序：** 停止新版本流量并保留 DB/头像备份 → **默认只回滚应用代码**（三 PR 整体回到 Task 0 基线），保留新增列与索引，但**起旧代码前必须先把 `alembic_version` 改回本 revision 的 `down_revision`**（`UPDATE alembic_version SET version_num='q0d1e2f3a4b5'`；若执行时链头已变，以实际 down_revision 为准）——旧 gateway 启动时对已版本化的库执行 `upgrade head`，库里是它不认识的 revision 就直接 `CommandError`（Q25 实测）；改回后旧 ORM 只读写已声明列，`must_change_password` 的 server_default 保证旧代码 INSERT 不受影响，且不丢 username/avatar_url → 回滚前先执行并保存 `SELECT id, email FROM users WHERE must_change_password`：**清单非空时不得直接恢复流量**——旧代码不认强制标记，这些预建/重置账号会以初始/临时密码无限制登录；须在恢复流量前用**旧** CLI（`reset_admin --email <邮箱>`，它写 `needs_setup=true`，旧 UI 的 setup 流程会强制改密、需重填邮箱可填原值）逐一重置并带外送达新密码，多账号时每轮先把凭据文件里的密码取走再重置下一个。不得用新 CLI 重置代替（新 CLI 写 `must_change_password=true`，旧代码不认）。**Schema downgrade 是单独的高风险操作**，仅在明确确认后执行，且必须声明 username、avatar_url 及其关联将丢失（头像文件仍在磁盘但不会自动重新关联，重新 upgrade 也不恢复）；downgrade 必须用新代码执行（旧代码没有本 revision 脚本），完成后版本号即回到旧 head。**再次前滚**：新代码重跑本 revision，三列与索引已存在，由幂等 helpers 跳过；回滚期间 `must_change_password` 仍为 true 的用户会再被要求改密一次（偏安全，接受）。密码哈希、token_version、强制标记和已删除文件不是无损回滚项，不得承诺“完全恢复”。

## 七、交付物清单

- 一份 Alembic revision、三项 users 新字段和一个跨 SQLite/Postgres 的大小写不敏感唯一索引。
- 用户名/头像领域模块、聚焦仓储方法（含认证列条件更新）、用户自助接口、管理端预建/资料/重置接口、结构化错误码、操作日志。
- 设置内个人资料、共享侧边栏身份/头像、设置内用户管理、管理员预建普通账号弹窗、一次性密码弹窗、忘记密码提示。
- 独立强制改密 API/页面、强制会话后端限制、CLI 兼容更新。
- 后端迁移/仓储/路由/中间件测试，前端纯逻辑/DOM/Playwright 测试，SQLite 与真实 Postgres（可用时）证据、真实双会话验收记录。
- 三份 Batch changelog（含逐命令验收输出）、本计划状态/勾选更新；不包含部署或真实账号数据。
