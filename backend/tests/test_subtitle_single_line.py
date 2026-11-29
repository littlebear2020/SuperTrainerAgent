"""PR2（2026-11-29 单镜重生计划 §6）：video_gen 普通成片与 ViMax 字幕每条 cue 恒为单行。

修前（计划 §2.4）：`segment()` 无条件 `layout_two_lines`、短 cue 合并上限 `max_width*2`，主动制造两行
（"首先介绍视频生成的\\N整体架构和核心流程"）。本文件先固定 RED 表现，再钉目标行为：
每条 cue 不含 \\N / 真实换行、单片宽度 ≤ max_width、不丢字、时间不重叠；voice_twin 缺省两行策略不变。
"""

import hashlib
import logging
import re

import pytest

from app.gateway.video_gen.storyboard import Storyboard, StoryboardConfig, StoryboardFrame
from app.gateway.video_gen.subtitle_engine import _MAX_WIDTH, Cue, _text_display_width, segment

_WS = re.compile(r"\s")
_PUNCT = "。！？!?；;…、，,：:"


def _strip(s: str) -> str:
    return _WS.sub("", s).translate(str.maketrans("", "", _PUNCT))


def _assert_single_line(cues, max_width):
    assert cues
    for c in cues:
        assert "\n" not in c.text and "\\N" not in c.text, f"不得换行: {c.text!r}"
        assert _text_display_width(c.text) <= max_width + 1e-6, f"单片超宽: {c.text!r}"
    for a, b in zip(cues, cues[1:], strict=False):
        assert b.start >= a.end - 1e-6, f"时间重叠: {a} {b}"


# ── Task 4 ①：单行硬约束 ─────────────────────────────────────────────────────


@pytest.mark.parametrize("orientation", ["landscape", "portrait"])
def test_segment_single_line_never_folds_or_merges_beyond_one_line(orientation):
    text = "首先介绍视频生成的整体架构和核心流程以及各个模块的职责划分。然后演示如何创建第一个任务并等待草稿完成。最后讲解分镜编辑技巧与注意事项。"
    max_width = _MAX_WIDTH[orientation]
    cues = segment(text, audio_duration=12.0, orientation=orientation, max_lines=1)
    _assert_single_line(cues, max_width)
    assert len(cues) > 1
    assert _strip("".join(c.text for c in cues)) == _strip(text), "不丢字"
    assert all(c.end - c.start >= 0.01 for c in cues)


def test_segment_default_mode_still_two_lines_for_voice_twin():
    """缺省 max_lines=2（voice_twin 口径）不变：超宽文本仍折两行。"""
    text = "首先介绍视频生成的整体架构和核心流程"
    cues = segment(text, audio_duration=4.0)
    assert len(cues) == 1 and "\\N" in cues[0].text


def test_segment_single_line_english_and_digits_are_not_split_inside_atoms():
    text = "版本 3.14 的 API gateway 支持 retry 与 fallback 机制并且文档也很完善，详见 README.md 文件说明部分。"
    cues = segment(text, audio_duration=10.0, orientation="landscape", max_lines=1)
    _assert_single_line(cues, _MAX_WIDTH["landscape"])
    joined = "".join(c.text for c in cues)
    for atom in ("3.14", "gateway", "README.md", "fallback"):
        assert atom in joined, f"原子被拆散: {atom}"
    assert _strip(joined) == _strip(text.replace(" ", ""))


def test_segment_single_line_punctuation_stays_with_previous_cue():
    text = "第一句话到这里就结束了。第二句从这里开始，并且带一个逗号；第三句很短。"
    cues = segment(text, audio_duration=8.0, orientation="landscape", max_lines=1)
    _assert_single_line(cues, _MAX_WIDTH["landscape"])
    for c in cues:
        assert c.text[:1] not in "，。、；：？！）", f"标点落到下一条开头: {c.text!r}"


def test_segment_single_line_avoids_one_char_tail_when_rebalanceable():
    """过短尾段（折后 < 2 全角当量）不得独立成 cue：改选前一个合法切点，把字从前一条挪过来。"""
    max_width = _MAX_WIDTH["portrait"]
    text = "一" * (int(max_width) - 1) + "二" + "三"  # 贪心硬切会留下 "三" 一个字的尾巴
    cues = segment(text, audio_duration=4.0, orientation="portrait", max_lines=1)
    _assert_single_line(cues, max_width)
    widths = [_text_display_width(c.text) for c in cues]
    assert min(widths) >= 2, f"尾段过短: {widths}"
    assert "".join(c.text for c in cues) == text


def test_segment_single_line_brackets_and_quotes_never_split_across_cues():
    text = "这里有一段括号内容（包括逗号，和分号；以及句号。）括号结束后继续写，还有“引用内容”与「直角引号」也要完整保留下来不能拆开。"
    cues = segment(text, audio_duration=10.0, orientation="landscape", max_lines=1)
    _assert_single_line(cues, _MAX_WIDTH["landscape"])
    for c in cues:
        assert c.text.count("（") == c.text.count("）"), f"括号对被拆到两条: {c.text!r}"
        assert c.text.count("「") == c.text.count("」"), f"引号对被拆到两条: {c.text!r}"
        assert c.text.count("“") == c.text.count("”"), f"双引号被拆到两条: {c.text!r}"


def test_write_storyboard_srt_single_line_srt_and_ass(tmp_path):
    from app.gateway.video_gen.service import _write_storyboard_srt

    sb = Storyboard(
        title="t",
        config=StoryboardConfig(video_type="ai_image", width=1920, height=1080),
        frames=[
            StoryboardFrame(index=0, narration="嗯。好。首先介绍视频生成的整体架构和核心流程以及各个模块的职责划分。然后演示如何创建第一个任务。", duration=10.0, speech_duration=10.0),  # 短句开头：修前会并到下一条再折两行
            StoryboardFrame(index=1, narration="第二帧旁白比较短。", duration=3.0, speech_duration=3.0),
        ],
    )
    out = tmp_path / "subtitle.srt"
    _write_storyboard_srt(sb, str(out))
    blocks = [b for b in out.read_text(encoding="utf-8").strip().split("\n\n") if b.strip()]
    texts = []
    for b in blocks:
        lines = b.split("\n")
        assert len(lines) == 3, f"SRT 每条只能一行正文: {b!r}"
        assert "\\N" not in lines[2]
        assert _text_display_width(lines[2]) <= _MAX_WIDTH["landscape"], f"单片超宽: {lines[2]!r}"
        start_s, end_s = lines[1].split(" --> ")
        texts.append(lines[2])
    assert _strip("".join(texts)) == _strip(sb.frames[0].narration + sb.frames[1].narration), "不丢字"
    ass = (tmp_path / "subtitle.ass").read_text(encoding="utf-8")
    dialogues = [ln for ln in ass.splitlines() if ln.startswith("Dialogue:")]
    assert dialogues and all("\\N" not in d for d in dialogues), "ASS Dialogue 不得含 \\N"
    assert "WrapStyle: 2" in ass


def test_vimax_write_srt_single_line(tmp_path):
    from app.gateway.video_gen.engines.vimax import narration_generator as ng

    entries = [("嗯。好。首先介绍视频生成的整体架构和核心流程以及各个模块的职责划分。然后演示如何创建第一个任务。", 0.0, 10.0), ("第二镜旁白比较短。", 10.0, 13.0)]
    srt = tmp_path / "subtitle.srt"
    ng._write_srt(entries, srt, orientation="landscape", video_w=1920, video_h=1080)
    blocks = [b for b in srt.read_text(encoding="utf-8").strip().split("\n\n") if b.strip()]
    assert len(blocks) > 2
    for b in blocks:
        lines = b.split("\n")
        assert len(lines) == 3 and "\\N" not in lines[2], f"ViMax SRT 每条只能一行: {b!r}"
        assert _text_display_width(lines[2]) <= _MAX_WIDTH["landscape"], f"单片超宽: {lines[2]!r}"
    ass = (tmp_path / "subtitle.ass").read_text(encoding="utf-8")
    assert all("\\N" not in ln for ln in ass.splitlines() if ln.startswith("Dialogue:"))


def test_vimax_enforce_sequential_single_line_join_limit():
    from app.gateway.video_gen.engines.vimax.narration_generator import _enforce_sequential

    # 两 cue 各 6 字且重叠：12 ≤ 13 → 合并为一条单行（不折行）
    merged = _enforce_sequential([Cue("六" * 6, 0.0, 2.0), Cue("字" * 6, 1.95, 2.1)], orientation="portrait", max_lines=1)
    assert len(merged) == 1 and "\\N" not in merged[0].text and merged[0].text == "六" * 6 + "字" * 6
    # 6 + 10 = 16 > 13 → 单行模式不得合并（修前按两行宽 26 合并再折行）
    kept = _enforce_sequential([Cue("六" * 6, 0.0, 2.0), Cue("字" * 10, 1.95, 2.1)], orientation="portrait", max_lines=1)
    assert len(kept) == 2
    # 缺省 max_lines=2：voice_twin 口径不变（16 ≤ 26 合并）
    legacy = _enforce_sequential([Cue("六" * 6, 0.0, 2.0), Cue("字" * 10, 1.95, 2.1)], orientation="portrait")
    assert len(legacy) == 1


def test_split_long_cue_in_single_line_mode_keeps_one_line():
    """超时/超密 cue 二次拆分也不得回到两行。"""
    max_width = _MAX_WIDTH["landscape"]
    cues = segment("一" * 40, audio_duration=30.0, orientation="landscape", max_lines=1, max_dur=6.0)
    _assert_single_line(cues, max_width)
    assert all(c.end - c.start <= 6.0 + 1e-6 for c in cues)


# ── Task 5：LLM 结果验收与缓存 ────────────────────────────────────────────────

_NARR = "首先介绍视频生成的整体架构和核心流程以及各个模块的职责划分。然后演示如何创建任务。"


@pytest.mark.asyncio
async def test_llm_overwide_piece_is_repaired_not_discarded(tmp_path):
    """LLM 个别片超宽 → 确定性修复（按规则再拆），其余语义边界保留；不因一片超宽放弃全部。"""
    from test_subtitle_engine import _MockLLM

    from app.gateway.video_gen.subtitle_engine import llm_resegment

    overwide = "首先介绍视频生成的整体架构和核心流程以及各个模块的职责划分。"
    llm = _MockLLM([f'["{overwide}", "然后演示如何创建任务。"]'])
    chunks = await llm_resegment(_NARR, max_width=16.0, llm=llm, max_lines=1)
    assert chunks is not None
    assert all(_text_display_width(c) <= 16.0 for c in chunks), chunks
    assert chunks[-1] == "然后演示如何创建任务", "未超宽的语义片原样保留（行尾标点清洗策略不变）"
    assert "".join(chunks).replace(" ", "") == _NARR.replace(" ", "").replace("。", ""), "不丢字"
    assert llm._call_count == 1


@pytest.mark.asyncio
async def test_llm_leading_punctuation_moves_to_previous_piece():
    """标点不得落到下一条开头：LLM 把句号放到下一片首 → 修复为归上一片尾（不丢字）。"""
    from test_subtitle_engine import _MockLLM

    from app.gateway.video_gen.subtitle_engine import llm_resegment

    llm = _MockLLM(['["首先介绍整体架构和核心流程", "。然后演示如何创建任务。"]'])
    chunks = await llm_resegment("首先介绍整体架构和核心流程。然后演示如何创建任务。", max_width=16.0, llm=llm, max_lines=1)
    assert chunks == ["首先介绍整体架构和核心流程", "然后演示如何创建任务"]
    for c in chunks:
        assert c[:1] not in "，。、；：？！）", f"标点落到下一条开头: {c!r}"


@pytest.mark.asyncio
async def test_llm_cache_key_versioned_and_hits_are_revalidated(tmp_path):
    """缓存键含算法版本/max_lines/宽度；旧键条目不命中；命中也过同一套校验（超宽片被修复或重问）。"""
    import json as _json

    from test_subtitle_engine import _MockLLM

    from app.gateway.video_gen.subtitle_engine import llm_resegment

    cache = tmp_path / "llm_cache.json"
    old_key = hashlib.sha256(f"{_NARR}|16.0".encode()).hexdigest()[:16]
    cache.write_text(_json.dumps({old_key: ["这片超宽" * 10, "然后演示如何创建任务"]}, ensure_ascii=False), encoding="utf-8")
    llm = _MockLLM(['["首先介绍视频生成的整体架构和核心流程以及各个模块的职责划分。", "然后演示如何创建任务。"]'])
    chunks = await llm_resegment(_NARR, max_width=16.0, llm=llm, cache_path=str(cache), max_lines=1)
    assert llm._call_count == 1, "旧键条目不得命中"
    assert all(_text_display_width(c) <= 16.0 for c in chunks)
    saved = _json.loads(cache.read_text(encoding="utf-8"))
    assert old_key in saved and len(saved) == 2, "多帧共享缓存字典：旧条目保留、新键追加"
    assert not (tmp_path / "llm_cache.json.tmp").exists(), "缓存写入须原子替换，不留临时文件"

    # 同参再调 → 命中新键、不再调 LLM
    llm2 = _MockLLM(["[]"])
    again = await llm_resegment(_NARR, max_width=16.0, llm=llm2, cache_path=str(cache), max_lines=1)
    assert llm2._call_count == 0 and again == chunks

    # 投毒：新键下塞入正文正确但单片超宽的条目 → 命中也须过校验（原位修复后再用，不重问、不原样放行）
    new_key = next(k for k in saved if k != old_key)
    saved[new_key] = ["首先介绍视频生成的整体架构和核心流程以及各个模块的职责划分", "然后演示如何创建任务"]
    cache.write_text(_json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    llm3 = _MockLLM(["[]"])
    fixed = await llm_resegment(_NARR, max_width=16.0, llm=llm3, cache_path=str(cache), max_lines=1)
    assert llm3._call_count == 0, "正文等值、只是超宽 → 原位修复，不重问"
    assert all(_text_display_width(c) <= 16.0 for c in fixed), fixed
    assert "".join(fixed) == "首先介绍视频生成的整体架构和核心流程以及各个模块的职责划分然后演示如何创建任务"
    # 正文不等值的条目 → 视为未命中
    saved[new_key] = ["完全不同的文本", "然后演示如何创建任务"]
    cache.write_text(_json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    llm4 = _MockLLM(['["首先介绍视频生成的整体架构和核心流程以及各个模块的职责划分。", "然后演示如何创建任务。"]'])
    reasked = await llm_resegment(_NARR, max_width=16.0, llm=llm4, cache_path=str(cache), max_lines=1)
    assert llm4._call_count == 1 and reasked is not None


def test_llm_prompt_states_one_piece_is_one_single_line():
    from app.gateway.video_gen.subtitle_engine import _LLM_RESegment_SYSTEM

    assert "单行" in _LLM_RESegment_SYSTEM and "字幕" in _LLM_RESegment_SYSTEM


# ── Task 6：字符级词对齐 ─────────────────────────────────────────────────────


def test_normalize_word_cues_keeps_adjacent_cjk_words_apart():
    """修前：相邻 token 间隔 <20ms 一律合并，5 个连续中文词塌成 1 个词。"""
    from app.gateway.video_gen.subtitle_engine import normalize_word_cues

    words = [("你", 0.0, 0.5), ("好", 0.5, 1.0), ("世", 1.0, 1.5), ("界", 1.5, 2.0), ("啊", 2.0, 2.5)]
    out = normalize_word_cues(words, "你好世界啊")
    assert out == words


def test_normalize_word_cues_merges_split_latin_word_only():
    """英文词被 provider 拆成多段（hel + lo）且原文确为同一词 → 合并；独立英文词之间不合并。"""
    from app.gateway.video_gen.subtitle_engine import normalize_word_cues

    out = normalize_word_cues([("hel", 0.0, 0.3), ("lo", 0.3, 0.6), ("世界", 0.6, 1.2)], "hello世界")
    assert out == [("hello", 0.0, 0.6), ("世界", 0.6, 1.2)]
    out2 = normalize_word_cues([("hello", 0.0, 0.6), ("world", 0.6, 1.0)], "hello world")
    assert out2 == [("hello", 0.0, 0.6), ("world", 0.6, 1.0)]


def test_align_word_cues_maps_by_char_offsets_not_width_ratio():
    """按字符对应：chunk "甲乙" 的末字属于词 ("甲乙",0-2) → 结束 2.0s（修前按宽度比例分到 3.0s）。"""
    from app.gateway.video_gen.subtitle_engine import _align_word_cues

    cues = _align_word_cues(["甲乙", "丙丁"], [("甲乙", 0.0, 2.0), ("丙", 2.0, 3.0), ("丁", 3.0, 4.0)], 16.0)
    assert [(c.start, c.end) for c in cues] == [(0.0, 2.0), (2.0, 4.0)]
    assert [c.text for c in cues] == ["甲乙", "丙丁"]


def test_align_word_cues_interpolates_inside_long_provider_word():
    """切点落在 provider 长词内部 → 按词内字符占比插值，单调不重叠。"""
    from app.gateway.video_gen.subtitle_engine import _align_word_cues

    cues = _align_word_cues(["甲乙", "丙丁"], [("甲乙丙丁", 0.0, 4.0)], 16.0)
    assert [(c.start, c.end) for c in cues] == [(0.0, 2.0), (2.0, 4.0)]


def test_align_word_cues_falls_back_monotonic_when_words_mismatch():
    """词耗尽/失配 → 回退宽度比例：仍单调不重叠、不越出词时间范围。"""
    from app.gateway.video_gen.subtitle_engine import _align_word_cues

    cues = _align_word_cues(["甲乙", "丙丁", "戊己"], [("甲", 0.0, 1.0)], 16.0)
    assert [(c.start, c.end) for c in cues] == [(0.0, 1.0), (1.0, 1.0), (1.0, 1.0)] or all(b.start >= a.end for a, b in zip(cues, cues[1:], strict=False))


def test_segment_with_word_cues_ends_chunk_at_owning_word():
    """端到端：有词级时间戳时 cue 边界由实际文本与词时间戳的字符对应决定。"""
    text = "甲乙丙丁戊己庚辛壬癸"  # 每字一词、每词 1s；竖屏 13 宽不切，故用 max_dur 强制二次拆分
    words = [(ch, float(i), float(i + 1)) for i, ch in enumerate(text)]
    cues = segment(text, word_cues=words, orientation="portrait", max_lines=1, max_dur=3.0)
    assert len(cues) > 1
    for c in cues:
        # 边界落在词边界（整数秒）；相邻 cue 间隙规则会把前一条 end 提前 80ms
        assert abs(c.start - round(c.start)) < 1e-6, f"起点须落在词边界: {c}"
        assert abs(c.end - round(c.end)) < 1e-6 or abs(c.end + 0.08 - round(c.end)) < 1e-6, f"终点须落在词边界（或让出 80ms 间隙）: {c}"
    assert "".join(c.text for c in cues) == text


def test_alignment_fallback_logs_frame_index_without_narration(caplog):
    """对齐失配回退时长分配时记录帧号与原因，不记用户正文。"""

    from app.gateway.video_gen.service import _write_storyboard_srt

    secret = "这是不能进日志的旁白正文内容"
    sb = Storyboard(
        title="t", config=StoryboardConfig(video_type="ai_image", width=1080, height=1920), frames=[StoryboardFrame(index=3, narration=secret, duration=4.0, speech_duration=4.0, srt="1\n00:00:00,000 --> 00:00:01,000\n完全不同的词\n")]
    )
    with caplog.at_level(logging.INFO, logger="app.gateway.video_gen.service"):
        _write_storyboard_srt(sb, "/tmp/unused.srt")
    msgs = " ".join(r.getMessage() for r in caplog.records)
    assert "帧 3" in msgs or "frame 3" in msgs
    assert secret not in msgs
