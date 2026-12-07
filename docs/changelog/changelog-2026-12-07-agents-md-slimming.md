# AGENTS.md 事实订正与瘦身

> **状态**：已执行（2026-12-07；分支 `agents-md-slimming`，走分支 + PR；纯文档批，无代码/部署变更）。
> **TL;DR**：根 `AGENTS.md` 每次会话整份加载却含 6 处与仓库实况不符的说法 + 约 4000 字的文档治理细节；本批订正事实、把细则下沉到 `docs/README.md`「文档治理细则」、删批次代号与日期来历，文件 13,607 → 10,196 字符（−25%）。关键决策 = 只搬不改语义，被搬内容全部在 README 落地，机检口径（校验项 15/19）逐字保留；影响面 = `AGENTS.md`、`docs/README.md` 两份文档，不动代码、CI、部署。

## 核实结论（外部建议 6 条，逐条对账）

| # | 建议 | 核实结果 |
|---|---|---|
| 1 | 本地 pre-commit 没装、「make install 不装 pre-push」 | **已失效**：同日早间的研发流程提效批已装上两阶段钩子（`.git/hooks` 现有 `pre-commit` / `pre-push` / `pre-push.legacy`），`make install` 也已带 `--hook-type pre-push`。本次只把「只装一段会静默不跑」写进完成定义 |
| 2 | sleep 拦截钩子实际没配 | **成立**：`hooks: {}`，`.claude/settings.json` 被忽略且不存在。原文写成「Claude Code = 机械拦截」，改为「目前未启用、靠自律」并给出启用方法 |
| 3 | 合并门槛用了 OCR 没有的分级 | **已修过**：同日批次已把 `Critical/Important` 改成 `high/medium/low`。本次核对实测 badge（6 个 PR 共 23 条：high 3 / medium 16 等），确认 `high` 确为最高档——外部建议里「只有 low/medium」的说法本身也不准 |
| 4 | 「免费私有仓挂不了 branch protection」前提过时 | **成立**：`gh repo view` → `visibility=PUBLIC`。改为「现为 PUBLIC，免费套餐可开，但当前未启用；若启用须给小修直推留管理员绕过口子」 |
| 5 | worktree 命名旧仓库名、数量超限 | **成立**：实际是 `SuperTrainerAgent-<topic>`，当前 5 个（规则写 ≤2–3）。改为新命名，并给「只留验收证据、不再写入的不计入」的豁免 |
| 6 | 全量测试命令不一致（根串行 / backend 并行） | **成立**：根写 `uv run pytest tests/ -q`（串行 11k 用例），backend 写 `make test`（xdist 约 2 分钟）。两处统一为 `make test` |

## 本批改动

- **事实订正**（上表 2/4/5/6）：长命令节写明 sleep 钩子未启用；合入门补偿控制改写前提起因；worktree 命名与数量豁免；测试命令统一 `make test`。
- **去掉重复**：根文件里「测试落位」原先在文档治理与完成定义各写一遍，现只在完成定义留一处；`config_version` 规则保留在禁区节（backend/AGENTS.md 的副本不动）。
- **文档治理瘦身**：根文件该节压到 9 条规则；命名细节、pending 隔离来历、TL;DR / 验收记录来历、归档迁移史、完整 19 项机检清单移到 `docs/README.md`「文档治理细则」。
- **Remotion 节下沉**：6 条压到 4 条，只留红线（默认不启动、池不在时 create 503、非 create 入口需补池探测、改模板须重建镜像、legacy 语义不可合并），其余指向 `docs/remotion-course-pipeline.md`——该文件已覆盖 brand_pack / visuals 前缀 / TEMPLATE_VERSION / profiles legacy / still-preview 等全部细节（已逐项 grep 确认）。
- **可读性**：删掉 `MA-P0` / `C3` / `C10` / `P0-1` / `P0-3` / `K16` / `E4` / `批 A1` 等内部批次代号与其日期，只保留「规则 + 一句原因」（如「放错位置静默不跑、CI 假绿」）。「四入口共治」改写为可执行表述。
- **补入跨工具须知**（原先只在个人记忆里，其他工具会话看不到）：① 没有明确指令不部署、没有授权不跑付费调用（含 live L1/L2/L3）；② 钩子没装时手动 `pre-commit run --files`；③ 删 worktree 前先清点被 git 忽略的证据目录；④ ViMax 不在项目范围内（放项目速览，避开禁区节解析）。
- **顺序**：`边界与禁区` 提到 `文档治理` 之前，红线更靠前。

## 机检口径（改文档时最容易踩的）

- 校验项 15：`## 边界与禁区` 标题与条目「反引号目录以 `/` 结尾 + `——`」写法逐字保留，禁区集合仍等于 `rule.json` 的 6 条。
- 校验项 19：含「不可直推核心路径清单」的锚点行 + 紧随其后的 `  - \`` 条目行，提取出的 13 条 pattern 与 `CORE_PATH_PATTERNS` 完全一致。
- ViMax 的「不在范围内」写进**项目速览**而非禁区节——禁区节每多一个「以 `/` 结尾的反引号目录 + `——`」条目就会打破 15 的集合相等。

## 验收记录

- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过（…禁区规则镜像一致性）`，EXIT=0（改写前后各跑一次，均绿）
- `wc -m AGENTS.md` → 改前 `13607`，改后 `10196`（−3411 字符，−25%）
- `awk '{if (length($0)>400) …}' AGENTS.md` → 改前 19 行超 400 字、最长 1728；改后 10 行、最长 684
- `git diff --numstat AGENTS.md docs/README.md` → `66/67` 与 `48/0`（AGENTS.md 净减，细则移入 README）
- `grep` 目标文档确认下沉内容已存在：`brand_pack` / `visuals/embedded` / `chat-handoff` / `TEMPLATE_VERSION` / `profiles: [legacy]` / `still-preview` / `WORKER_POOL` 在 `docs/remotion-course-pipeline.md` 各命中 ≥1
- 行为级验证：本 PR 只改 `*.md`，`ai-review.yml` 的 `paths-ignore` 命中 `**.md` → 不触发 OCR；测试 workflow 按 `backend/**` / `frontend/**` 路径过滤不触发；只有 Quick Checks 跑（含 docs convention）

## AI 评审记录（OCR）

- 纯文档批：`paths-ignore: ['docs/**', '**.md', …]` 命中 → 评审不触发（有意设计，docs 批次不烧 token）。人工自查见上表与机检记录。

## 未验证边界

- 未部署、未调用付费 API。
- branch protection 仍是「可开但未启用」——本批只订正文描述，未在 GitHub 上开；是否启用仍需用户决定。
- 休眠的 sleep 拦截钩子只写了「如何启用」，未实际注册（注册会改变所有会话的工具行为，属独立决定）。
