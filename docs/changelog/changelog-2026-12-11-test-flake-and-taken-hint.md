# 后端两条偶发用例修稳；向导「已被占用」红字改输入框即清

> **状态**：已执行并合入 main（2026-12-11；PR #123，rebase 合入 `c39c2ad3`；未部署、未调用付费 API、未跑 live）
> **TL;DR**：PR #122 收尾时登记的三条遗留清掉两条：① 沙箱空环境用例把构造也放进 `caplog.at_level`，不再受同一 worker 里 `deerflow` logger 档位影响；② liveness 滴答用例改成等条件（上限 2s），不再吃机器负载；③ 向导命中「已被占用」后改输入框，红字当场消失。
> **关键决策**：两条后端用例只动测试、不碰产品代码——沙箱那条的根因在测试自身的断言范围（`__init__` 在 `at_level` 之外打 INFO），liveness 那条是固定 0.18s 的时长假设；③ 只在 onChange 里补 `setManualTaken(null)`，`addManual` 的早退顺序不动（`manualInvalid` 那条经核实不可达）。
> **影响面**：backend 2 个测试文件；frontend 1 个组件 + 1 个测试文件；后端无产品逻辑变更、无 i18n 改动；`config_version` 未碰；禁区一行未动。

## 背景

PR #122 的全量后端测试两次红在两条与代码无关的用例上（`test_empty_environment_does_not_warn`、`test_with_liveness_ticks_and_stops`），单独跑都过；评审第 2 轮另指出「已被占用」红字在改输入框后会残留。三条都登记在 `docs/findings-backlog.md`。

## 做法

| 问题 | 改动 | 回归 / 验证 |
|---|---|---|
| 沙箱空环境用例在全量跑里偶发失败 | `test_aio_sandbox_local_backend.py`：把 `LocalContainerBackend(...)` 构造移进 `caplog.at_level(WARNING, logger=...)` 块——`__init__` 会打一条 INFO（Apple Container 不可用、回退 Docker），原先构造在块外，同一 xdist worker 里先跑过 `apply_logging_level` 的用例把 `deerflow` logger 抬到 INFO 后这条就漏进 `caplog.records` | 进程内先把 `deerflow` logger 设成 INFO 再跑该用例：改前 `1 failed`，改后 `1 passed`；整个文件 `36 passed` |
| liveness 滴答用例在机器负载高时偶发失败 | `test_task_framework_liveness.py`：`await asyncio.sleep(0.18)` 改成轮询 `touch_count >= 2`（每 10ms 一次，上限 2s），断言不变 | 把 `TaskRepository.touch` 换成慢 0.2s 的版本再跑该用例：改前 `实际 1` 失败，改后 `1 passed`；整个文件 `12 passed` |
| 命中「已被占用」后改输入框，红字留到下一次提交 | `console-add-model-dialog.tsx`：手动 id 输入框的 onChange 补 `setManualTaken(null)`（`manualInvalid` 原本就清） | `console-add-model-dialog.dom.test.tsx`：命中后改输入框 → `wizard-manual-taken` 当场消失，再提交新 id 正常加入 |

## 验收记录

- 沙箱 RED `cd backend && CI=true PYTHONPATH=. uv run python -c "<把 deerflow logger 设成 INFO 后用 pytest.main 跑 test_empty_environment_does_not_warn>"` → `1 failed, 1 warning in 1.75s`（`assert not [<LogRecord: deerflow.community.aio_sandbox.local_backend, 20, ... local_backend.py, 513`）
- 沙箱 GREEN 同上 → `1 passed, 1 warning in 0.16s`；`uv run pytest tests/test_aio_sandbox_local_backend.py -q` → `36 passed, 1 warning in 0.81s`
- liveness RED `cd backend && CI=true PYTHONPATH=. uv run python -c "<把 TaskRepository.touch 换成慢 0.2s 的版本后用 pytest.main 跑 test_with_liveness_ticks_and_stops>"` → `AssertionError: 上下文内 updated_at 须前进 ≥2 次，实际 1`；`1 failed, 2 warnings in 0.32s`
- liveness GREEN 同上 → `1 passed, 2 warnings in 0.55s`；`uv run pytest tests/test_task_framework_liveness.py -q` → `12 passed, 1 warning in 24.17s`
- 占用提示 RED `cd frontend && pnpm exec vitest run tests/unit/components/workspace/console/console-add-model-dialog.dom.test.tsx` → `Test Files 1 failed (1)`；`Tests 1 failed | 61 passed (62)`
- 占用提示 GREEN `cd frontend && pnpm exec vitest run tests/unit/components/workspace/console/console-add-model-dialog.dom.test.tsx tests/unit/components/workspace/console/console-models-panel.dom.test.tsx` → `Test Files 2 passed (2)`；`Tests 88 passed (88)`
- 根 `make check` → `All checks passed!`（ruff）；`1457 files already formatted`；eslint `✖ 119 problems (0 errors, 119 warnings)`（存量 warning）；`All matched files use Prettier code style!`；`i18n key 存活检测通过：1075 个叶子全活。`；`OK 仓库治理约定全过`
- `cd backend && make test` → `12347 passed, 109 skipped, 639 warnings in 114.54s (0:01:54)`
- `cd frontend && pnpm check && pnpm test` → eslint `✖ 119 problems (0 errors, 119 warnings)`；`All matched files use Prettier code style!`；`Test Files 344 passed (344)`；`Tests 2979 passed (2979)`（stderr 里的 `ECONNREFUSED 127.0.0.1:3000` 与 `blob:mock` 是别处用例的存量噪声，非本批文件，退出码 0）
- PR #123 CI `GH_REPO=littlebear2020/SuperTrainerAgent gh pr checks 123 --watch` → `backend-unit-tests` / `frontend-unit-tests` / `lint-frontend` / `e2e-tests` / `perf-budgets` / `quick-checks` / `review` 全部 `pass`（e2e 10m58s）
- AI 评审（OpenCodeReview 第 1 轮）→ `Review complete: 0 finding(s) across 1 selected item(s).`；无内联评论，无第 2 轮

## 未验证

- 未部署、未调用付费 API、未跑 live。
- 沙箱用例的污染源（哪个用例把 `deerflow` logger 抬到 INFO 后没还原）仍未定位；本批只让这条用例不受影响。

## 已知遗留

- 向导拦下带空白 id 时不指出是哪一项（PR #122 评审 low，未修）。
- `hint` 三层嵌套三元（PR #122 评审 low，未修）。
