# Video-gen 预览按轮次结案与任务级入口防护（PR6/6）

> **状态**：已执行（2026-12-04；PR 号与合入 commit 见计划 `docs/plans/2026-12-04-video-gen-preview-round-and-task-guard-plan.md` 状态头回填；未部署，未调用付费 API）。计划 Task 6（§3 PR6）；执行基线 commit `140a5f85`（PR5 合入后的 main）。
> **TL;DR**：静帧缓存 key 只哈希素材路径——同名同扩展名的上传替换后路径不变、key 不变，静帧恒为旧渲染，手动点刷新也命中旧缓存（backlog 125）。本批：key_material 的 `visual` 段在「本地素材相对路径且文件存在」时并入 `{size, mtime_ns}`（元数据失效，不是内容指纹）；远程 URL / 文件不存在保持原形状。**已有静帧缓存一次性失效（重渲一次）**。影响面 = `pipelines/remotion_course_props.py` 的 `key_material` + 其测试；不改静帧 API、模板、前端刷新时机、worker、config。

## 根因与修法

- **根因**（计划 §2.1 P9、§2.4 #9 / D8）：`build_still_props` 的缓存键 `key_material["visual"] = visual.get("path") or visual.get("kind")`——同名同扩展名的替换路径不变 → key 不变 → 静帧恒为旧渲染（手动刷新也命中旧缓存）。新上传路径在 Task 5 起带 UUID（本身换 key），本项主要覆盖**存量固定路径**与错误旧缓存。
- **修法（D8）**：`visual["path"]` 是任务目录内相对路径且 `task_dir / path` 存在时，`visual` 段改为 `{"path", "size": st_size, "mtime_ns": st_mtime_ns}`；远程 URL（`http(s)://`）、绝对路径、文件不存在时保持原形状（不 stat）。
- **承诺边界（D8）**：size 或 mtime 变化即换 key；**等长且 mtime 不变**的替换不换 key；同字节重写会换 key。它是元数据失效，不是内容寻址。
- **缓存影响**：key 变化会让已有静帧缓存**一次性失效**（重新请求会重渲一次），不迁移、不清理旧缓存文件——changelog 明示，不静默上线。
- **不在本项范围**：项目 LOGO 固定路径（`brand.logoPath`，只哈希路径）同名覆盖仍命中旧缓存（§7 第 10 条）。

## 保证边界

- **一次性重渲**：上线后首次请求静帧会因 key 变化重渲一次；属预期成本。
- **不做内容指纹**：读文件算哈希对大视频帧代价高；本项只覆盖「同名替换」的元数据变化。
- 本批不部署、不调付费 API。

## 执行记录与决策

- **决策：绝对路径不 stat**——`visual["path"]` 可能来自远程 URL 或任务目录相对路径；只对「相对路径 + 目标任务目录内存在」加指纹，绝对路径维持原形状（避免把本机绝对路径的元数据写进缓存键）。
- **决策：`kind` 形态（graphic 无 path）不参与 stat**——键仍为 `kind` 字符串，形状与修前一致。

## 验收记录

- `cd backend && uv run pytest tests/test_remotion_course_props.py -q -k CacheKeyVisualFingerprint`（旧实现）→ `1 failed, 1 passed`：同路径 size/mtime 变化 key 不变（RED）；远程 URL / kind 形状对照绿
- 同命令（修后）→ `2 passed`；该文件全量 → `58 passed`
- `cd backend && CI=true PYTHONPATH=. uv run pytest tests/ -q -n auto --dist loadfile`（全量，后台）→ `11157 passed, 105 skipped, 572 warnings`（218.48s；PR5 后基线 11155 + 新增 2）
- 变异验证（两点各自 RED、还原后 GREEN、`git status --short` 干净）：M6 去掉 size/mtime 指纹 → `test_local_visual_size_or_mtime_changes_key` `1 failed`（size/mtime 变化不换 key），还原后 GREEN；M7 去掉 key_material 的 `visual` 段 → 两条指纹用例均 `2 failed`（远程 URL 形状与本地指纹都失效），还原后 `58 passed`
- `pre-commit run --files <改动文件>`（本机未装 hooks，手动）→ `ruff lint / ruff format / gitleaks 全部 Passed`
- `python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过`

## AI 评审记录（OCR）

（待 PR 评审轮次回填）

## 未验证边界

- 未部署、未调用付费 API：静帧 key 用真实文件系统与桩 props 构建验证，真实渲染未重跑；计划 §5 部署后真实验收未执行。
- 已有静帧缓存一次性失效（见「缓存影响」）。
- 项目 LOGO 固定路径同名覆盖仍命中旧缓存（§7 第 10 条，另立）。
