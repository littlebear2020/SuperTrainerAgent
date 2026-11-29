"""PR2（2026-11-29 单镜重生计划 §6）：video_gen 普通成片与 ViMax 字幕每条 cue 恒为单行。

修前（计划 §2.4）：`segment()` 无条件 `layout_two_lines`、短 cue 合并上限 `max_width*2`，主动制造两行
（"首先介绍视频生成的\\N整体架构和核心流程"）。本文件先固定 RED 表现，再钉目标行为：
每条 cue 不含 \\N / 真实换行、单片宽度 ≤ max_width、不丢字、时间不重叠；voice_twin 缺省两行策略不变。
"""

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
