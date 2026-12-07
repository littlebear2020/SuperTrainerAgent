# 研发流程提效：pre-push 门禁复活 + 评审轮次收敛

> **状态**：已执行（2026-12-07；分支 `dev-flow-round-cap`，走分支 + PR + AI 评审，未部署、未调用付费 API）。
> **TL;DR**：典型 PR 近期 5 轮完整 CI ≈ 175 分钟，而一次成型的仅 6–7 分钟——瓶颈是轮次不是单次耗时；本批做 P0+P1：修好从未生效的本地 pre-push 三道闸、AI 评审加 draft 守卫、WIP 改走 draft 通道、评审轮次上限 3 轮并给 medium/low 出口。关键决策 = 只动流程与门禁形态、不动测试覆盖与 E2E 分级（后者留 P2）；影响面 = `Makefile`/`.pre-commit-config.yaml`/`.github/workflows/ai-review.yml`/`AGENTS.md`，不动 backend/frontend 代码。

## 根因（2026-12-07 实测）

- **每 push 触发 7 个 job**，实测关键路径：E2E 8m40s–9m54s（+perf-budgets 约 1m）、backend pytest 4m37s–4m53s、frontend vitest 2m42s–2m53s、lint 1m21s–2m05s、Quick Checks 17s–28s、AI 评审 2m08s–2m54s。一次 push ≈ 10 分钟墙钟。
- **轮次与墙钟近线性**（近 12 个 PR）：#91（2 commit / 1 轮）7 分钟；#90 6 分钟；#89 19 分钟；#86 26 分钟；#84（11 commit / 5 轮）72 分钟；#88（7 commit / 4 轮）105 分钟；#87（11 commit / 5 轮）175 分钟。**同一套门禁下 6 分钟与 175 分钟的差别全在轮数**，砍 E2E 那 2 分钟收益 <5%。
- **本地门禁挂空档**：`.pre-commit-config.yaml` 里 `stages: [pre-push]` 三道闸从未触发——本机 `.git/hooks/pre-push` 只有 git-lfs 单钩子，`make install` 只装了 pre-commit 阶段。于是本可本地 2 分钟发现的红灯都要花一轮 CI 才发现，白增一到两轮。同一缺口也让 `main-push-path-guard`（核心路径禁直推第一层）从未生效。
- **AI 评审是唯一没有 draft 守卫的 workflow**（`types` 里也没有 `ready_for_review`）：WIP 推送照样烧 token 照样出 medium 发现，制造"还没做完就被要求改"的额外轮次。其余 5 个测试 workflow 本就有 `draft == false` 守卫。
- **评审轮次无上限**：AI 评审每轮对全量 PR diff 重审，发现非单调（同问题换措辞复现、已婉拒项再提），AGENTS.md 原文只写"有发现 → 修复或带回拍板"，没有收敛条件。严重度实际是 `high / medium / low`（实取 PR #84 inline 评论 badge），原文的"Critical/Important"是旧口径。

## 本批改动

- **P0 · 本地门禁复活**：`Makefile` 的 `install` 改为 `pre-commit install --hook-type pre-commit --hook-type pre-push`；`.pre-commit-config.yaml` 注释同步；`AGENTS.md`「完成定义」新增 hook 安装自检条。
- **P1 · AI 评审 draft 守卫**：`.github/workflows/ai-review.yml` 的 job `if` 加 `github.event.pull_request.draft == false`，同时把 `ready_for_review` 补进 `types`（否则 draft 转正式时评审永不触发）。
- **P1 · 流程三项入约**（`AGENTS.md`「Git 约定」PR 评审流）：① draft PR 作 WIP 通道（WIP push 零 CI 成本，`gh pr ready` 一次性触发全矩阵；≤2 commit 小修可直接开正式 PR）；② 一轮一推（发现攒齐 + 本地自查后再推，不为每个 commit 推一次）；③ 评审轮次上限 3 轮 + 分流（第 3 轮起仅 high 必修，medium 低成本顺手修 / 否则登记 `docs/findings-backlog.md` 并在 PR 留处置评论，low 默认不修批量记 backlog，处置必须留痕）。

## 不在本批范围（P2，待收效后评估）

- 快门禁前置 gating（把 Quick Checks 收进同一个 `ci.yml` 作 `needs:` 上游，红灯直接 skip 下游矩阵——现状是 docs 违例也能烧掉一整轮 E2E）。
- E2E 分级（`synchronize` 只跑 `@smoke` 子集，全量只在 `ready_for_review` / push main 跑）与 E2E 路径过滤（`!frontend/tests/unit/**`）。需给 Playwright 用例打标，动测试结构。

## 预期效果

以 PR #87 型批次为样本：5 轮 → 2 轮，且首轮不再因本地漏检而红，墙钟 175 分钟 → 60–70 分钟量级。小修 PR（6–7 分钟那类）维持现状。测试覆盖不缩水：本批不新增/不删减任何测试或 CI job。

## 验收记录

- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过（docs 命名/位置/月度归档/根目录白名单/CLAUDE 指针/测试落位/plan 状态头/backend/docs 形态/二进制禁区门禁/禁区规则镜像一致性）`，EXIT=0
- `pre-commit run --files Makefile .pre-commit-config.yaml .github/workflows/ai-review.yml AGENTS.md <changelog>`（本机此前未装 hooks，手动跑）→ `gitleaks (secret scan) Passed` / `docs convention check Passed`；ruff / eslint / prettier 三项 `(no files to check) Skipped`
- `cd backend && uv run --frozen python -c "yaml.safe_load(...)"` → `OK yaml parse: ../.github/workflows/ai-review.yml` / `OK yaml parse: ../.pre-commit-config.yaml`（`types` 与 job `if` 改动语法可解析）
- `make -n install` → `cd backend && uv run --with pre-commit pre-commit install --hook-type pre-commit --hook-type pre-push`
- `sed -n '82,96p' Makefile | grep -n '^    '` → `(none)`（recipe 无非 Tab 缩进，`make` 不报 missing separator）
- **行为级：hook 装机前后对照**——装前 `ls .git/hooks | grep -v sample` → `post-checkout / post-commit / post-merge / pre-push`（`pre-push` 为 git-lfs 单钩子，主题闸从未触发）；装后 → 多出 `pre-commit` 与 `pre-push`（生成物），原 git-lfs 钩子被迁为 `pre-push.legacy` 并保留（`Running in migration mode with existing hooks at .git/hooks/pre-push.legacy`）
- **行为级：draft PR 零 CI**（本 PR #92 自身为探针）：`gh pr create --draft` 后 `gh run list --branch dev-flow-round-cap` → `AI Code Review / Quick Checks` 两条均为 `completed / skipped`（1s，零 job 运行），其余 4 个测试 workflow 因 `frontend/**`、`backend/**` 路径过滤未命中，本 PR 不触发（预期：本批不动代码）
- **行为级：`gh pr ready` 一次性触发**→ `Quick Checks completed success`、`AI Code Review in_progress → pass`；转正式前的 draft 态无任何 job 运行
- 真实行为级验证（draft PR 零 CI、gh pr ready 触发全矩阵）→ 本 PR 自身即探针，见下方「AI 评审记录」

## AI 评审记录（OCR）

- 第 1 轮（PR #92，转正式后）→ `pass`，inline 评论 0 条、汇总评论无发现（`gh api pulls/92/comments` → `0`）。按本批新入约的轮次口径无需修订轮。

## 未验证边界

- 未部署。
- draft 守卫与轮次上限是流程约定，机械门禁只覆盖 hook 安装形态，不覆盖"agent 是否真的攒齐再推"。
- P2（快门禁前置、E2E 分级）未做，单轮 10 分钟量级不变。
