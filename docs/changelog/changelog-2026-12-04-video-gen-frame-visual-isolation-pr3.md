# Video-gen 分镜画面隔离：精确回显与行为验收（PR3/3）

> **状态**：已执行（2026-12-04；PR 号与合入 commit 见计划 `docs/plans/2026-12-03-video-gen-frame-visual-isolation-plan.md` 状态头回填；未部署，未调用付费 API）。计划 Task 4 / 5B（§3 PR3；Task 5A 按用户确认裁掉）；执行基线 = PR2 合入 `e40646ee`。
> **TL;DR**：详情页 `thumbVersion` 是任务级单值——任一帧重生/上传成功 bump 后，所有本地帧的 `<img src>` 同时换 `?v=`，制造「其他镜也在重生」的观感并无谓重取全部缩略图。本批改为每帧版本映射（`thumbVersions[idx]` 有值用它、缺省回落初次加载版本，bump 只写一个键），帧条对每帧算出 number 传给 `ThumbClip`（签名不变）。另补可区分图片字节的 E2E：mock 的帧画面 GET 在样例图尾部追加「任务:帧号:素材路径」标记，用例按实际响应体断言连续重生 10→13→15→20 后各镜独立、非目标零刷新零请求。影响 frontend 详情页/帧条与 E2E mock；不改 backend、Worker、registry、模板、全局 QueryClient。Task 5A（Remotion 静帧按已提交素材自动刷新）按用户确认裁掉不做、勾选保持未勾。

## 根因与修法

- **按帧版本映射（Task 4，D5）**：`video-gen-detail.tsx` 以 `initialThumbVersion`（沿用惰性 state 写法 `useState(() => Date.now())`——渲染期直接调用 `Date.now()` 命中 `react-hooks/purity` error 档，不得改成 `useRef(Date.now())`）与 `thumbVersions: Readonly<Record<number, number>>`（初值 `{}`）替代单值 state；`thumbVersionFor(idx)` 取映射值、缺省回落初值，`bumpThumbVersion(idx)` 只写一个键。三处 bump 改为带帧号：重生失败但画面已提交 / 重生完成用释放效应里的 `idx`；上传成功用闭包里的 `f.index`（`FrameOpsPanel` 以 `key={f.index}` 挂载，绑定的是上传时的那一帧）。`FrameStrip` 改收 `thumbVersions` 与 `defaultThumbVersion`，内部对每帧算出 number 传给 `ThumbClip`；`ThumbClip`、`frameThumbSrc`、`getFrameVisualUrl` 签名不变，`FrameOpsPanel` 仍收选中帧的单个 number。初次加载版本与加载失败重试（`imgFailed` 随 src 复位）保留，后端 `Cache-Control: no-cache` 不动，未通过 React key 重挂载帧条。
- **可区分字节的 E2E（Task 5B）**：修前 E2E mock 对所有图片帧返回同一份样例图字节，「同图」漏检无法发现。mock 的 `frames/{i}/visual` GET 在样例 WebP 尾部追加 `\n<!--vg:<task>:<idx>:<material>-->`（material = 帧当前 `local_visual_path`，重生 done 时 mock 已写版本化新路径），按帧、按代稳定且互异；浏览器忽略 RIFF 块之后的尾随字节仍可正常解码（用例预热阶段断言全部 `naturalWidth > 0`）。新增 `mock.visualRequests` 记录，供「非目标零新增请求」断言。
- **用户序列用例**：20 帧 ai_image 任务，9/19 共享旧 `local_visual_path`；先把帧条懒加载图置为 eager 并等全部加载完成（预热，避免画面外缩略图首次加载被误判为刷新），记每帧 `<img src>` 与 visual GET 计数基线；依次重生 10、13、15、20，每轮等待真实终态（toast「画面已更新」+ 目标 src 变化）。断言实际响应体指纹（经浏览器 fetch 走同一 mock）：9 与 19 字节互异、9 保持第一轮结果、19 为第四轮新字节；全程非目标 `<img src>` 不变、预热后零新增 visual GET、regenerate POST 恰 4 次。
- **证据边界**：该 E2E 走 mock，验证的是前端不串帧、不误刷以及 mock 契约；后端隔离由 Task 1 的真实 service 测试证明。

## 执行记录与决策

- **Task 5A 裁剪**（用户 2026-12-03 确认）：`StillPreview` 的 `materialKey` 接线与 `frameMaterialKey` helper 不做，`still-preview.tsx` / `remotion-course-frame-ops.tsx` 未改动，勾选保持未勾；Task 5B Step 5 的「`materialKey` 变异」随之不适用。Remotion 静帧仍为手动刷新（T-E6/R21 既定选择）。
- E2E mock 的重生 done 已写 `visuals/img_NNNN_<stamp>.png` 版本化路径（PR3 既有），本批只扩展 visual GET 与请求记录，不改 regenerate 的状态机；非目标字段不被 mock 改写（自证用例按帧 JSON 全等断言）。
- 帧条 dom 测试渲染真实 `FrameStrip`（仓库既有 dom 测试均整模块 mock 它）：选帧滚动 effect 调 `container.scrollTo`，happy-dom 无实现，用例内桩掉；`getFrameVisualUrl` 桩成可观察的相对路径。
- 首次 E2E 本地运行耗时约 60 分钟：Next 构建期恰逢本机到 GitHub 的网络中断（构建期外部资源拉起挂起），网络恢复后的三次运行均正常（26s / 43s / 1.9m）。

## 验收记录

- `cd frontend && pnpm exec vitest run tests/unit/components/workspace/video-gen/video-gen-detail-regen-release.dom.test.tsx tests/unit/components/workspace/video-gen/video-gen-frame-strip-thumb-version.dom.test.tsx`（旧实现）→ `4 failed`（详情页 `stripProps.thumbVersions` 为 undefined ×2；帧条 src 不带按帧 `?v=` ×2）；修后与三个 frame-ops 回归（`frame-ops-panel.dom.test.ts` / `video-gen-frame-ops-panel.dom.test.tsx` / `frame-ops-narration-guard.dom.test.tsx`）同跑 → `5 files, 42 passed`；`pnpm typecheck` → 无错误；`FrameStrip` 旧 prop 无其他调用方
- E2E（`pnpm exec playwright test tests/e2e/video-gen-frame-visual-isolation.spec.ts --workers=1`，后台）：`-g "mock 自证"` → `1 passed (26.3s)`；完整 spec → `2 passed (42.7s)`；`--repeat-each=3 --workers=1` → `6 passed (1.9m)`
- PR #83 CI 首跑 e2e 失败：用户序列用例在慢 runner 上超 30s 默认超时（本地约 25–40s；同 job 另两条 agent-showcase 布局用例为与本批无关的重试项）。修法：该用例 `test.setTimeout(120_000)`（每轮等待的仍是真实终态，不改变判据）+ 终态 `afterPolls: 1`；受理提示断言改 `.first()` 并加 `regenerateRequests` 恰 1 次的契约断言（sonner 在动画/堆叠期间会同时渲染两个同文案节点，不是两次 mutate——契约断言证实）。复跑 `--repeat-each=3 --workers=1` → `6 passed (35.1s)`
- 变异验证：`bumpThumbVersion` 改为任一帧 bump 即全帧换版本（恢复全局 `thumbVersion` 语义）→ Task 4 用例 `2 failed`（`expected { '0': …, '1': …, '2': … } to deeply equal { '1': Any<Number> }` / `{ '2': … }`）；`git checkout --` 还原、工作区干净后重跑 → `8 passed`
- `cd frontend && pnpm check` → `0 errors`（120 warnings，均存量）；`pnpm test` → `Test Files 326 passed, Tests 2585 passed`；`python3 scripts/check_docs_convention.py` → `OK 仓库治理约定全过`（backend 未动，不重跑）
- `pre-commit run --files <改动文件>`（本机未装 hooks，手动）→ `eslint / prettier / gitleaks 全 Passed`
- 未验证边界：E2E 走 mock，未调用真实 Provider、未部署；计划 §5 部署后真实验收未执行；Remotion 静帧自动刷新（Task 5A）未实现；编辑器卡片与帧条成片缩略图不接自动刷新（计划 §1.2）；本 PR 改了 `frontend/`，全量 Playwright 由 PR 侧 CI 执行。
