# Video-gen 单行语义字幕、字符级词对齐与旧任务零付费升级（PR2/3）

> **状态**：已执行（2026-11-29；PR #72 https://github.com/littlebear2020/SuperTrainerAgent/pull/72；未部署，未调用付费 API）。计划：`docs/plans/2026-11-29-video-gen-frame-regeneration-subtitle-repair-plan.md` §6（Task 4–8）；执行基线 commit `ff614585`（PR1 合入）。
> **TL;DR**：字幕此前被引擎主动折成两行（无条件 `layout_two_lines` + 短 cue 合并到两行宽），连续中文词时间戳被错误合并、切点按宽度比例猜。本批：`segment()` 新增内部 `max_lines`（缺省 2 = voice_twin 不变），video_gen 普通成片与 ViMax 传 1——不折行、合并上限收到单行宽、尾段过短改选前一切点、切点跳过括号/引号配对内部、有词级时间戳时优先落在 TTS 词边界；LLM 切分结果确定性验收修复 + 版本化缓存；字符偏移映射替代宽度比例对齐；`subtitle_policy_version` 让旧任务重合成时一次性零付费升级（优先复用旧 LLM 缓存），已锁定字幕只做换行折叠（超宽拆两条 + 降级告知）；ASS 原子写、派生失败阻断重合成。影响面 = `backend/app/gateway/video_gen/{subtitle_engine,storyboard,service,degradations}.py`、`engines/vimax/narration_generator.py`、`routers/video_gen.py` 字幕保存/样式端点段与 `_DEGRADATION_LABELS`、backend/worker 测试；不改数据库、Provider 配置、Remotion 模板/props、voice_twin 行为、前端（PR3）。

## Task 4：单行硬约束

- `segment(..., max_lines=2)`：`max_lines=1` 时不调 `layout_two_lines`，`_post_guard`/`_finalize_guards` 的合并上限从 `max_width*2` 收到 `max_width`，`cut_chunks` 开启尾段重平衡（折后显示宽度 < 2 全角当量的尾段从前一段末尾挪 token，两段仍 ≤ max_width、不丢字）。`_write_storyboard_srt` 三处与 ViMax `narration_generator` 两处 `segment()` 传 1；`_enforce_sequential` 加 `max_lines` 关键字参数（ViMax 传 1）。
- 超宽不可拆原子（超长英文词/数字串）走唯一硬切例外：按显示宽度切片成 `latin_frag`，碎片间不插空格（`Supercalifragilisticexpialidocious` 不丢字、不溢出）。
- 既有入口测试契约改为每条一行（`test_subtitle_wrap.py`、ViMax 对齐用例放宽 80ms 间隙容差）；`test_subtitle_engine.py` 缺省两行用例原样保留。
- backlog 登记：`remotion_course` 模板字幕读 TTS 原始 `frame.srt`，未接入语义断句/词级对齐。

## Task 5：切点与 LLM 结果验收

- 切点优先级不变（句末 > 子句 > 空格 > 连词 > 硬切），各层跳过落在括号/引号配对内部的候选（整段都在配对内才退到硬切）。
- LLM 提示词改为「一片就是一条单行字幕」；结果经 `repair_llm_chunks`：片首闭标点归上一片尾、片尾开括号归下一片首、单片超宽按规则链再拆（不因一片超宽放弃全部语义边界），正文等值仍须成立。
- 缓存键加入算法版本 / `max_lines` / 宽度（旧键条目不再命中）；命中也过同一套校验（超宽片原位修复、正文按「去空白 + 去首尾标点」等值，R-9）；缓存写入改临时文件 + 原子替换。`legacy_llm_cache_key` 保留旧键算法供升级查旧缓存。

## Task 6：字符级词对齐

- `normalize_word_cues`：只在相邻 Latin 片段于原文中确属同一完整词（整词匹配）时合并；CJK 词、独立英文词不再因间隔 <20ms 被合并。
- `_map_chunks_to_words`：正文（去空白/标点、小写）字符偏移 ↔ Provider 词区间 ↔ 时间；chunk 边界取末字符所属词终点，切点落在长词内部按词内字符占比插值，钳制单调；失配才回退宽度比例（记日志：`_align_word_cues` 记 chunk/词数，`_write_storyboard_srt` 记帧号 + 原因，不记正文）。
- `_split_long_cue` 二次拆分复用同一映射（限定在该 cue 时间窗内的词）；有词级时间戳时切点优先级新增「Provider 词边界」层——`"你好世界啊呀第一句台词" | "继续说下去哦"` 而非在长词中间硬切。

## Task 7：旧任务升级与 ASS 可靠性

- `Storyboard.subtitle_policy_version`（`to_dict`/`from_dict` 显式白名单同加，存量缺省 0，当前 1）；service 侧 `_write_storyboard_srt_v1` 在 SRT/ASS 写成功后经 `_update_storyboard` 落版本。
- 重合成无漂移分支：版本 < 1 → `_upgrade_subtitle_policy` 一次性零付费升级（与 `_refresh_ass_from_existing_srt` 的 v2「不重切」决策相反，仅对版本 0 执行一次）：未锁定 → 优先按旧缓存键查旧 LLM chunks、逐片过新规则校验（含句末标点样例），不合格/缺失走规则链（已知降级，不调 LLM/TTS/视觉）；已锁定 → 每条 cue 换行折叠（D2：CJK 相邻不空格、Latin/数字侧补空格，实现下沉为 `subtitle_engine.merge_cue_text`，ViMax `_merge_cue_text` 委托），折后 ≤ max_width 正文/时间不变，超宽在原换行处拆两条、时间按显示宽度比例，`record_degradation(KIND_SUBTITLE_LOCKED_SPLIT)` + `_DEGRADATION_LABELS`「已锁定字幕因单行超宽拆为两条，时间按字宽比例重排」；连音频时长都没有 → `ValueError`「缺少音频时长…请重新生成配音后再合成」；`subtitle_style=none` 只重切 SRT 不动 .ass。
- `write_ass`/`write_srt` 同目录临时文件 + `os.replace`；重合成前 ASS 派生失败抛 `ValueError`「字幕生成失败，未重新合成：…」并阻止构建 worker payload（不得带旧 .ass 假成功）；样式保存同值重试在 `.ass` 缺失时真正重试派生。`ass_warning` 的前端消费在 PR3。

## Task 8：行为验收（真实 `_write_storyboard_srt` + 本地 FFmpeg）

- 行为矩阵：横屏 / 竖屏 / 1:1 × 长中文、标点、连词、括号、英文小数、短尾、超长词、短句 → SRT 每条一行、单片 ≤ max_width、不丢字、时间不重叠、不越过帧边界、ASS Dialogue 不含 `\N`。
- 本地 FFmpeg 真实烧录（`color` 底 + `ass=` 滤镜）：成片 ffprobe 可解码、时长正确；每条 cue 中点抽帧共 8 张存证，已复制到主 clone `temp/2026-11-29-video-gen-subtitle/`（gitignored：`1920x1080_cue{0..3}.png`、`1080x1920_cue{0..3}.png`）。agent 查看横屏 cue0「首先介绍视频生成的整体架构和核心」与竖屏 cue0「首先介绍视频生成的整体架构」两帧：单行、居中、无裁切、无重影；其余 6 张供用户抽查。
- 旧未锁任务升级零外部付费：LLM 调用桩被调用即失败，旧缓存合格时 chunks 原样复用（断言 SRT 切分 = 旧 LLM 语义边界），不合格时走规则链；旧锁定任务正文/时间保持（超宽拆分除外），`_attach_degradation_warning`（任务详情响应注入函数）输出含「锁定字幕」；当前版本重合成不重切（`test_t1b` 改为版本 1 断言）。ViMax / voice_twin 相关套件与 worker 独立套件复跑见验收记录。

## 执行记录与决策（相对计划的偏差）

- 切点新增「Provider 词边界」优先层（计划只写了句末/子句/空格/连词/硬切）：按词级时间戳切分时，长词中间硬切只能插值估时间且观感差（"…台词继续 / 说下去哦"），落在 TTS 词边界既准又自然；无词级时间戳时该层不生效，行为与计划一致。
- `write_srt` 与 `write_ass` 一并改为原子写（计划只点名 ASS）：canonical SRT 半写同样会让锁字幕/重合成读到残缺文件。
- 已锁定字幕升级会改写 `subtitle.srt`（只做换行折叠/拆分，正文与时间按规则保留）——计划 §6 Task 7「正文/时间保留（超宽拆分除外）」口径。
- 走规则链的升级路径属已知降级（旧 LLM 缓存不合格或缺失时），不调 LLM 是为了零付费；用户若在意可重新生成配音触发 LLM 重切。

## 评审轮次（CI OCR + 整分支独立评审）

- OCR 第 1 轮（run 46275073725）3 条内联，均成立并修复：① high——升级路径调 `_write_storyboard_srt` 时其内部吞掉 ASS 派生失败，SRT 已重写、版本已落，盘上却留着旧两行 `.ass`（worker 优先烧录、且不再重试）→ `_write_storyboard_srt` 加 `strict_ass`：升级路径上抛；渲染/重生路径不抛但**删掉陈旧 .ass**（worker 回落新 SRT）且不落版本（下次重合成再试）。② medium——锁定分支先改写用户 SRT 再派生 ASS，派生失败即不可逆改写且拆分告知在重试时永久丢失 → 先派生 ASS 成功再改写 SRT。③ medium——`_split_long_cue` 钳制后零时长子片会被下游过滤掉（丢字）→ 零时长子片并入相邻片（开头子片文本带入下一片）。

- OCR 第 2 轮（run 46275730846）2 条，均处理：medium——`_write_storyboard_srt_v1` 对已锁定 storyboard 只派生 ASS（两行原样）却落版本 1，之后重合成跳过锁定折叠/拆分 → 锁定时不落版本（交给升级路径）；medium——worker 独立套件遗留的 1 字节文件 `docker/production-worker/-` 被 `git add -A` 带进提交（backlog 2026-11-28 已登记）→ 已从索引与磁盘移除。
- 整分支独立评审（fresh reviewer）1 Critical + 4 Important + 若干 minor，均成立并修复：**C1** 单行模式不规范化旁白/LLM 片里的换行——cue 内留下真实换行 → SRT 两行、ASS 续行被 libass 丢弃（比修前的 `\N` 折行还差）→ CRLF→LF、换行视为强制 cue 边界（规则链按行切、`_enforce_single_line_chunks`/`repair_llm_chunks` 按换行拆片、字面量 `\N` 剥除）、出口前最后一道换行→空格兜底；**I1** 尾段重平衡可能把 `），` 挪到下一条开头并拆开括号对 → 挪完校验（尾段不得避头开头、前段不得留未闭合开符号），不合格还原；**I2** 未闭合的开引号/开括号让整段后续标点切点全部失效、只剩硬切（两种模式都受影响）→ 按全文标记孤引号（`unmatched_opener`）当普通字符，配对闭符号在后面 token 里的不算孤；**I3** `_map_chunks_to_words` 钳制出的零时长 cue 被出口过滤丢正文（词时间非单调）→ 共用 `_collapse_zero_duration` 并入相邻片；**I4** 漂移分支绕过升级：已锁定 v0 只派生 ASS 就落版本、未锁定 v0 不查旧 LLM 缓存 → 漂移分支对锁定 v0 走 `_upgrade_subtitle_policy`，`_write_storyboard_srt_v1` 对 v0 自动复用旧缓存（R-3）。minor 顺手修：none 样式升级改用 `derive_ass=False`（不再复制一份无词级对齐的循环）；`normalize_word_cues` 的原文定位逐 token 前进；锁定升级的解析错误也包成可操作文案；用户文案只带异常类型（内部路径进日志）；再拆片段过 `clean`；全零时长子片兜底。**婉拒**：M1 缓存校验的宽松归一（去全部标点）——R-9 的"去首尾标点"在不知道原切块边界时只能如此收口，且仅被篡改缓存触达；M7 `llm_resegment` 缺省 `max_lines=1`——唯一调用方就是单行路径。

- OCR 第 3 轮 1 条 medium：尾段重平衡的 `n_move` 数的是前段全部避头 token 而非末尾连续避头串，前段以闭标点结尾时只挪标点 → 永远校验失败、重平衡静默失效 → 改为「末尾连续避头串 + 其前一个 token」一并挪；顺带修掉纯空白 chunk（旁白首尾/连续换行）被当作过短尾段把前段正文拽过来的问题。

- OCR 第 4 轮（run 46277677303）3 条新发现，均成立并修复：high——锁定升级用有损 `_parse_srt`（短块被丢）覆盖用户 SRT 可能永久删 cue → 解析条数 ≠ 文件 `-->` 数即拒绝、给可操作文案（CRLF 文件按通用换行读取可完整解析，正常升级）；medium——`strict_ass` 先抛后删留下「新 SRT + 旧两行 ASS」混搭 → 任何模式都先删陈旧 .ass；medium——`_collapse_zero_duration` 并入不检宽度会溢出单行 → 传入 `max_width`，并不下时保留为 10ms 独立 cue（不丢字、不溢出）。

- OCR 第 5 轮（run 46278415342）4 条 medium，均成立并修复：`_write_storyboard_srt_v1` 的旧缓存复用改为按帧补齐（`_precompute_llm_chunks` 关闭/预算耗尽返回 `{}` 或部分 dict，整体替换会漏掉）；括号/引号配对标记改字符粒度（栈存 `(token, 开符号)`，孤引号 token 整体不计深度）；`_collapse_zero_duration` 开头零时长 prefix 并入前检宽、放不下保留为 10ms 独立 cue、全部零时长也合成一条（不丢字）；已锁定字幕拆条后每行再过单行宽度（原行自身超宽按规则再拆、时间按子片宽度细分）。

- OCR 第 6 轮（run 46279077284）1 条 medium：规则链把词边界当切点前没校验词文本与旁白等值（TTS 常有「五十」vs「50」等不一致 → 两套坐标系、切点随机落到词中间）→ 失配则忽略词边界并记 info 日志（与 `_split_long_cue` 口径一致）。

- OCR 第 7 轮（run 46279638317）1 条 medium：已锁定字幕超宽行再拆时经 `_enforce_single_line_chunks` 对子片 `clean()`，会删掉用户行首/行尾标点（丢用户正文）→ 改为只切不 clean（与 `repair_llm_chunks` 同口径）。

- OCR 第 8 轮（run 46280270203）零内联，汇总 low 批量修：ViMax `_write_srt` 的 ASS 派生失败同样删陈旧 .ass（与本批 `_drop_stale_ass` 口径一致）；锁定升级的有损解析判定只数时间轴行（用户 cue 正文含 `-->` 不再误判）；`_write_storyboard_srt_v1` 旧缓存合并一次建表；`segment` 去掉重复的单行兜底调用。

- OCR 第 9 轮（run 46281112578）3 条 medium，均成立并修复：样式保存的「同值重试派生 ASS」复用了 `_style_changed`，会顺带把继承自项目的样式双写进 DB payload（冻结成任务级）→ 拆成独立 `_ass_retry` 标志只驱动 ASS 派生；Entry-1 / render 出 payload 前的两处漂移分支仍直调同步 `_write_storyboard_srt`（v0 任务不走旧缓存复用、不落版本）→ 改为 `_write_storyboard_srt_v1`；用错误文案前缀做控制流 → 引入 `SubtitleUpgradeError(ValueError)`。其余 5 条 low 为风格/性能备注（`_rebalance` 候选构造、`normalize_word_cues` 定位推进等），婉拒。

- OCR 第 11–12 轮（run 46282880793 / 46282349672）：medium——配对守卫回退太粗：引号/括号内容跨 chunk（闭符号在后续 token）时所有切点层被跳过、直接任意字硬切 → 改为两轮：先只取配对外候选，整轮无候选再退一层在配对内标点处切；且只对「整体宽度 > max_width、放不下一个 chunk」的配对开放退层（放得下的配对仍切在配对外，宁可前面短一点），并新增「闭括号/闭引号之后」边界层。low 批量修：ViMax 删陈旧 .ass 失败记日志；零时长 pending 累加超宽时再拆；none 样式经 `_write_storyboard_srt_v1` 不派生 .ass（与升级/刷新路径同口径）；拆分告知文案改「拆为多条」；`normalize_word_cues` 原文定位逐 token 跟进；锁定升级的有损解析判定改为「用户正文一字不少」比对（空 cue 块本就无正文可丢、不再误判；畸形时间轴块丢正文则拒绝）。

- OCR 第 13 轮（run 46283951420）：medium——ViMax `_write_srt` 0 条 cue 早退（无对白 / 全为标点）时上一版 .srt/.ass 留盘，worker 会把上一版字幕烧进成片 → 早退前删掉两件旧产物；low——`_collapse_zero_duration` 末条 10ms 跨在窗口末尾上会越过去与下一条重叠 → 整体退回窗口内（窗口本身装不下碎片时维持碎片自带的 10ms、不外扩）；low——超宽原子碎片落在 `.`/`,` 后会被下游 `clean()` 剥掉（丢字且等值校验测不出）→ 切碎片时把该字符带入下一片。

- OCR 第 14 轮（run 46285073585）零内联、10 条 low：批量修 8 条——句末「立即断句」路径也遵守配对契约（放得下的引号对内部不在句号处断）；闭引号边界层只判字符不判 kind（弯引号不是 punct kind）；畸形旧缓存条目（非字符串）走规则链；SRT 缺失兜底 strict；`ass_ok` 与底层派生路径同源；词匹配正则缓存改 `lru_cache(4096)`；`_win` 显式初始化；`_prev_start` 合并分支同步。婉拒 2 条：固定 `.tmp` 名（单写者场景，评审亦未判为缺陷）、其余为同一问题的重复表述。

## 验收记录

- 新测试 `tests/test_subtitle_single_line.py`（55 条）：Task 4 批次旧实现 `10 failed / 1 passed`（`每条字幕只能一行`、`单片超宽`、`合并上限`）；Task 7/8 批次对 Task 6 末态源码 `11 failed`（policy/升级/锁定拆分/派生阻断/原子写/同值重试/超长词矩阵）；终态 `56 passed`；OCR 第 1 轮修复后 `60 passed`；评审修复后 `68 passed`；OCR 第 4 轮修复后 `72 passed`；OCR 第 5 轮修复后 `76 passed`；OCR 第 6 轮修复后 `77 passed`；OCR 第 7 轮修复后 `78 passed`；OCR 第 8 轮修复后 `80 passed`；OCR 第 9 轮修复后 `80 passed`；第 11–12 轮修复后 `84 passed`；第 13 轮修复后 `87 passed`；第 14 轮修复后 `89 passed`
- `cd backend && uv run pytest tests/test_subtitle_single_line.py tests/test_subtitle_engine.py tests/test_subtitle_wrap.py tests/test_video_gen_subtitle_edit.py tests/test_vimax_narration_alignment.py tests/test_vimax_narration_concat_duration.py tests/test_vimax_narration_fallback.py tests/test_vimax_narration_generator.py tests/test_vimax_narration_orientation_concat.py tests/test_vimax_dubbing_format_repair.py tests/test_recompose_missing_files.py tests/test_video_gen_edit_effectiveness.py tests/test_subtitle_llm_chunks_budget.py tests/test_video_gen_storyboard_writes.py tests/test_video_gen_service.py tests/test_frame_regenerate_target_outcome.py tests/test_frame_regenerate.py tests/test_regenerate_frame_tts_error.py tests/test_video_gen_regenerate_modes.py tests/test_video_gen_preview_state.py tests/test_remotion_course_api.py tests/test_remotion_course_pipeline_split.py tests/test_voice_twin.py tests/test_voice_twin_production.py -q` → `758 passed`
- `cd backend && uv run pytest tests/ -q`（全量，a54ad7f2）→ `10572 passed, 98 skipped, 457 warnings`（334s）；评审修复后 `6f7f4e77` → `10584 passed`、`222d32b7` → `10585 passed`、`30ea32ea` → `10588 passed`、`dc916005` → `10594 passed`、`a1311b80` → `10596 passed`、终态 `a749f1e2` → `10605 passed, 98 skipped, 457 warnings`（354s）
- `cd docker/production-worker && ../../backend/.venv/bin/python -m pytest tests/ -q`（a749f1e2）→ `362 passed`
- `pre-commit run --files <改动文件>` → `ruff lint / ruff format / gitleaks / docs convention 全 Passed`
- PR #72：CI `quick-checks / backend-unit-tests / review` 终态全绿；OCR 共 15 轮（3 内联 → 2 → 1 → 1 high+2 medium → 4 medium → 1 medium → 1 medium → 零内联+low 批量 → 3 medium → 零内联+low 批量 → `0 finding(s)` → 1 medium+4 low → 1 medium+2 low → 零内联+10 low → 1 medium[前提不成立，婉拒]），medium 及以上全部修复或留处置，low 批量修复；`gh pr merge --rebase` 合入 main
