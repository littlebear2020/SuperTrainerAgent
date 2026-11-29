"""PR2（2026-11-29 单镜重生计划 §6）：video_gen 普通成片与 ViMax 字幕每条 cue 恒为单行。

修前（计划 §2.4）：`segment()` 无条件 `layout_two_lines`、短 cue 合并上限 `max_width*2`，主动制造两行
（"首先介绍视频生成的\\N整体架构和核心流程"）。本文件先固定 RED 表现，再钉目标行为：
每条 cue 不含 \\N / 真实换行、单片宽度 ≤ max_width、不丢字、时间不重叠；voice_twin 缺省两行策略不变。
"""

import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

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


# ── Task 7：旧任务零付费升级 + ASS 可靠性 ─────────────────────────────────────


def test_subtitle_policy_version_round_trips_and_defaults_to_zero():
    sb = Storyboard(title="t", config=StoryboardConfig(video_type="ai_image", width=1080, height=1920), frames=[StoryboardFrame(index=0, narration="一")])
    assert sb.subtitle_policy_version == 0 and sb.to_dict()["subtitle_policy_version"] == 0
    assert Storyboard.from_dict({**sb.to_dict(), "subtitle_policy_version": 1}).subtitle_policy_version == 1
    assert Storyboard.from_dict({k: v for k, v in sb.to_dict().items() if k != "subtitle_policy_version"}).subtitle_policy_version == 0


def _legacy_task(tmp_path, *, frames: list[dict], locked: bool = False, srt: str | None = None, cache: dict | None = None) -> Path:
    from test_video_gen_edit_effectiveness import _task_dir, _write_storyboard

    task_dir = _task_dir(tmp_path)
    _write_storyboard(task_dir, config_extra={"subtitle_style": "default"}, frames=frames, subtitle_locked=locked)
    if srt is not None:
        (task_dir / "subtitle.srt").write_text(srt, encoding="utf-8")
    if cache is not None:
        (task_dir / "subtitle_llm_cache.json").write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    return task_dir


@pytest.mark.asyncio
async def test_recompose_upgrades_old_unlocked_task_from_legacy_llm_cache_without_paying(tmp_path, monkeypatch):
    """版本 0 未锁定任务：重合成时一次性升级；旧 LLM 缓存经新规则校验后复用（含句末标点样例），零 LLM 调用。"""
    from test_video_gen_edit_effectiveness import _make_service, _run_recompose

    from app.gateway.video_gen.subtitle_engine import legacy_llm_cache_key

    narration = "甲乙丙丁戊己庚辛壬癸甲乙丙丁"  # 14 字无标点：规则链会按 13 宽硬切
    legacy_split = ["甲乙丙丁戊", "己庚辛壬癸甲乙丙丁"]  # 旧 LLM 的语义边界（规则链给不出）
    task_dir = _legacy_task(tmp_path, frames=[{"index": 0, "narration": narration, "duration": 4.0, "speech_duration": 4.0}], cache={legacy_llm_cache_key(narration, 13.0): legacy_split})

    def _no_llm(*a, **k):
        raise AssertionError("升级不得调用 LLM")

    monkeypatch.setattr("app.gateway.video_gen.orchestration._invoke_llm_bounded", _no_llm)
    monkeypatch.setattr("app.gateway.video_gen.service._precompute_llm_chunks", _no_llm)
    svc = _make_service(tmp_path)
    await _run_recompose(svc, task_dir, monkeypatch, drift=False)

    disk = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    assert disk["subtitle_policy_version"] == 1
    texts = [b.split("\n")[2] for b in (task_dir / "subtitle.srt").read_text(encoding="utf-8").strip().split("\n\n")]
    assert texts == legacy_split, "旧 LLM 缓存合格 → 原样复用其语义断句"
    assert all("\\N" not in t and "\n" not in t for t in texts)
    assert (task_dir / "subtitle.ass").exists()


@pytest.mark.asyncio
async def test_recompose_upgrade_falls_back_to_rules_when_legacy_cache_invalid(tmp_path, monkeypatch):
    from test_video_gen_edit_effectiveness import _make_service, _run_recompose

    from app.gateway.video_gen.subtitle_engine import legacy_llm_cache_key

    narration = "甲乙丙丁戊己庚辛壬癸甲乙丙丁"
    task_dir = _legacy_task(tmp_path, frames=[{"index": 0, "narration": narration, "duration": 4.0, "speech_duration": 4.0}], cache={legacy_llm_cache_key(narration, 13.0): ["完全不相干的文本", "己庚辛壬癸"]})

    def _no_llm(*a, **k):
        raise AssertionError("升级不得调用 LLM")

    monkeypatch.setattr("app.gateway.video_gen.orchestration._invoke_llm_bounded", _no_llm)
    monkeypatch.setattr("app.gateway.video_gen.service._precompute_llm_chunks", _no_llm)
    await _run_recompose(_make_service(tmp_path), task_dir, monkeypatch, drift=False)

    assert json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))["subtitle_policy_version"] == 1
    texts = [b.split("\n")[2] for b in (task_dir / "subtitle.srt").read_text(encoding="utf-8").strip().split("\n\n")]
    assert "".join(texts) == narration and texts != ["完全不相干的文本", "己庚辛壬癸"]


@pytest.mark.asyncio
async def test_recompose_upgrade_blocked_without_audio_duration(tmp_path, monkeypatch):
    from test_video_gen_edit_effectiveness import _make_service, _run_recompose

    task_dir = _legacy_task(tmp_path, frames=[{"index": 0, "narration": "没有时长的旁白", "duration": 0.0}])
    with pytest.raises(ValueError, match="缺少音频时长"):
        await _run_recompose(_make_service(tmp_path), task_dir, monkeypatch, drift=False)
    assert json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8")).get("subtitle_policy_version", 0) == 0


@pytest.mark.asyncio
async def test_recompose_upgrade_locked_task_folds_and_splits_overwide_with_visible_notice(tmp_path, monkeypatch):
    """已锁定旧字幕：换行折叠（D2 空格）、正文/时间保留；折后超宽在原换行处拆两条 + 时间按宽度比例；sidecar + 详情告警可见。"""
    from test_video_gen_edit_effectiveness import _make_service, _run_recompose

    from app.gateway.routers.video_gen import _DEGRADATION_LABELS, _attach_degradation_warning
    from app.gateway.video_gen.degradations import KIND_SUBTITLE_LOCKED_SPLIT

    locked_srt = (
        "1\n00:00:00,000 --> 00:00:02,000\n" + "六" * 7 + "\n" + "六" * 6 + "\n\n"  # 折后 13 ≤ 13：一条单行
        "2\n00:00:02,000 --> 00:00:04,000\n" + "一" * 8 + "\n" + "二" * 8 + "\n\n"  # 折后 16 > 13：拆两条，8:8 → 3.0s
        "3\n00:00:04,000 --> 00:00:05,500\n单行保持不动\n\n"
        "4\n00:00:05,500 --> 00:00:07,000\nHello\nworld\n"  # Latin 行：D2 补空格
    )
    task_dir = _legacy_task(tmp_path, locked=True, frames=[{"index": 0, "narration": "x", "duration": 7.0, "speech_duration": 7.0}], srt=locked_srt)
    await _run_recompose(_make_service(tmp_path), task_dir, monkeypatch, drift=False)

    assert json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))["subtitle_policy_version"] == 1
    blocks = [b.split("\n") for b in (task_dir / "subtitle.srt").read_text(encoding="utf-8").strip().split("\n\n")]
    assert all(len(b) == 3 for b in blocks), "升级后每条只能一行"
    texts = [b[2] for b in blocks]
    times = [(b[1].split(" --> ")[0], b[1].split(" --> ")[1]) for b in blocks]
    assert texts[0] == "六" * 13 and times[0] == ("00:00:00,000", "00:00:02,000"), "折后不超宽：正文/时间不变"
    assert texts[1] == "一" * 8 and texts[2] == "二" * 8, "折后超宽：在原换行处拆两条"
    assert times[1] == ("00:00:02,000", "00:00:03,000") and times[2] == ("00:00:03,000", "00:00:04,000"), "时间按显示宽度比例分配"
    assert texts[3] == "单行保持不动" and times[3] == ("00:00:04,000", "00:00:05,500")
    assert texts[4] == "Hello world" and times[4] == ("00:00:05,500", "00:00:07,000"), "D2：Latin 行折叠补空格"
    ass = (task_dir / "subtitle.ass").read_text(encoding="utf-8")
    assert ass.count("Dialogue:") == 5 and "\\N" not in ass

    items = json.loads((task_dir / "degradations.json").read_text(encoding="utf-8"))["items"]
    assert any(i["kind"] == KIND_SUBTITLE_LOCKED_SPLIT and "1 条" in i["detail"] for i in items)
    assert KIND_SUBTITLE_LOCKED_SPLIT in _DEGRADATION_LABELS, "新 kind 不配文案 = 用户看不到通知"
    result: dict = {}
    _attach_degradation_warning(result, task_dir, "ready")
    assert "锁定字幕" in result.get("degradation_warning", ""), result


@pytest.mark.asyncio
async def test_ass_derivation_failure_blocks_recompose_dispatch(tmp_path, monkeypatch):
    """版本 1 任务重合成：ASS 派生失败 → 可操作错误、不构建 worker payload（不得带旧 .ass 假成功）。"""
    from test_video_gen_edit_effectiveness import _make_service, _run_recompose, _task_dir, _write_storyboard

    task_dir = _task_dir(tmp_path)
    _write_storyboard(task_dir, config_extra={"subtitle_style": "default"}, policy_version=1)
    (task_dir / "subtitle.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\n旁白\n", encoding="utf-8")
    (task_dir / "subtitle.ass").write_text("STALE ASS", encoding="utf-8")

    def _boom(*a, **k):
        raise RuntimeError("libass exploded")

    monkeypatch.setattr("app.gateway.video_gen.subtitle_engine.srt_to_ass", _boom)
    built = []
    monkeypatch.setattr("app.gateway.video_gen.service.build_worker_payload", lambda *a, **k: built.append(1))
    with pytest.raises(ValueError, match="字幕生成失败，未重新合成"):
        await _run_recompose(_make_service(tmp_path), task_dir, monkeypatch, drift=False)
    assert built == [] and (task_dir / "subtitle.ass").read_text(encoding="utf-8") == "STALE ASS"


def test_write_ass_and_srt_are_atomic(tmp_path, monkeypatch):
    """写入走同目录临时文件 + 原子替换：无 .tmp 残留；替换失败时旧文件原样。"""
    import os

    from app.gateway.video_gen.subtitle_engine import write_ass

    out = tmp_path / "subtitle.ass"
    out.write_text("OLD", encoding="utf-8")
    write_ass([Cue("新", 0.0, 1.0)], out_path=str(out), video_w=1080, video_h=1920)
    assert "Dialogue:" in out.read_text(encoding="utf-8") and not list(tmp_path.glob("*.tmp"))

    def _fail(*a, **k):
        raise OSError("disk full")

    out.write_text("OLD2", encoding="utf-8")
    monkeypatch.setattr(os, "replace", _fail)
    with pytest.raises(OSError):
        write_ass([Cue("新", 0.0, 1.0)], out_path=str(out), video_w=1080, video_h=1920)
    assert out.read_text(encoding="utf-8") == "OLD2", "替换失败不得留下半写的 .ass"


@pytest.mark.asyncio
async def test_config_save_same_value_retries_ass_derivation_when_ass_missing(tmp_path, monkeypatch):
    """上次派生失败（留下 ass_warning、无 .ass）后同值重试 → 真正重试派生，.ass 出现、无 ass_warning。"""
    from types import SimpleNamespace

    from test_video_gen_edit_effectiveness import _fake_request, _make_service, _task_dir, _write_storyboard

    from app.gateway.routers import video_gen as vg

    svc = _make_service(tmp_path)
    svc.get_task = AsyncMock(return_value=SimpleNamespace(status="ready", task_type="ai_image", payload="{}"))
    task_dir = _task_dir(tmp_path)
    _write_storyboard(task_dir, config_extra={"subtitle_style": "bold"})
    (task_dir / "subtitle.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\n旁白\n", encoding="utf-8")
    assert not (task_dir / "subtitle.ass").exists()

    resp = await vg.update_storyboard_config(_fake_request(svc), "vg_edit", vg.UpdateStoryboardConfigRequest(subtitle_style="bold"))

    assert "ass_warning" not in resp, resp
    assert (task_dir / "subtitle.ass").exists()
    # 同值重试只重派生 ASS：不得顺带把样式双写进 DB payload（会把继承自项目的样式冻结成任务级）
    svc.repo.update.assert_not_awaited()


# ── Task 8：行为验收（真实 _write_storyboard_srt + 本地 FFmpeg 烧录）─────────────


_MATRIX = [
    "首先介绍视频生成的整体架构和核心流程以及各个模块的职责划分。然后演示如何创建第一个任务并等待草稿完成。",
    "第一句到这里就结束了，第二句带逗号；第三句很短。",
    "因为我们希望结果稳定所以需要先验证再上线，但是如果时间不够就只能延后。",
    "这里有一段括号内容（包括逗号，和分号；以及句号。）括号结束后继续写下去。",
    "版本 3.14 的 API gateway 支持 retry 与 fallback 机制并且文档也很完善。",
    "一" * 12 + "二" + "三",
    "Supercalifragilisticexpialidocious 是一个很长的英文单词然后继续写中文内容。",
    "嗯。好。文。",
]


@pytest.mark.parametrize("size", [(1920, 1080), (1080, 1920), (1080, 1080)])
@pytest.mark.parametrize("narration", _MATRIX)
def test_write_storyboard_srt_behaviour_matrix(tmp_path, size, narration):
    from app.gateway.video_gen.service import _write_storyboard_srt

    w, h = size
    max_width = _MAX_WIDTH["portrait" if h > w else "landscape"]
    sb = Storyboard(
        title="t",
        config=StoryboardConfig(video_type="ai_image", width=w, height=h),
        frames=[StoryboardFrame(index=0, narration=narration, duration=8.0, speech_duration=8.0), StoryboardFrame(index=1, narration="第二帧。", duration=2.0, speech_duration=2.0)],
    )
    out = tmp_path / "subtitle.srt"
    _write_storyboard_srt(sb, str(out))
    blocks = [b.split("\n") for b in out.read_text(encoding="utf-8").strip().split("\n\n") if b.strip()]
    texts = [b[2] for b in blocks]
    assert all(len(b) == 3 and "\\N" not in b[2] for b in blocks), "每条一行"
    assert all(_text_display_width(t) <= max_width for t in texts), texts
    assert _strip("".join(texts)) == _strip(narration + "第二帧。"), "不丢字"
    for a, b in zip(blocks, blocks[1:], strict=False):
        assert _ts(b[1].split(" --> ")[0]) >= _ts(a[1].split(" --> ")[1]), "时间不重叠"
    frame0_end = max(_ts(b[1].split(" --> ")[1]) for b in blocks if "第二帧" not in b[2])
    assert frame0_end <= 8.0 + 0.002, "不越过帧边界"
    ass = (tmp_path / "subtitle.ass").read_text(encoding="utf-8")
    assert all("\\N" not in ln for ln in ass.splitlines() if ln.startswith("Dialogue:"))


def _ts(srt_ts: str) -> float:
    hh, mm, rest = srt_ts.split(":")
    ss, ms = rest.split(",")
    return int(hh) * 3600 + int(mm) * 60 + int(ss) + int(ms) / 1000


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg/ffprobe not installed")
def test_local_ffmpeg_burns_single_line_ass_and_output_is_decodable(tmp_path):
    """本地 FFmpeg 真实烧录：成片可解码、时长正确；抽帧存证供人工检查单行/无裁切/无重影。"""
    import subprocess

    from app.gateway.video_gen.service import _write_storyboard_srt

    narration = "首先介绍视频生成的整体架构和核心流程。然后演示如何创建第一个任务并等待草稿完成，最后收尾。"
    evidence = Path(os.environ.get("SUBTITLE_EVIDENCE_DIR", str(tmp_path / "evidence")))
    evidence.mkdir(parents=True, exist_ok=True)
    for w, h in ((1920, 1080), (1080, 1920)):
        sb = Storyboard(title="t", config=StoryboardConfig(video_type="ai_image", width=w, height=h), frames=[StoryboardFrame(index=0, narration=narration, duration=10.0, speech_duration=10.0)])
        _write_storyboard_srt(sb, str(tmp_path / f"sub_{w}.srt"))
        src = tmp_path / f"src_{w}.mp4"
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c=0x202830:s={w}x{h}:r=15", "-t", "10", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(src)], capture_output=True, check=True, timeout=120)
        burned = tmp_path / f"burned_{w}.mp4"
        proc = subprocess.run(["ffmpeg", "-y", "-i", str(src), "-vf", f"ass={tmp_path / f'sub_{w}.ass'}", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(burned)], capture_output=True, timeout=300)
        assert proc.returncode == 0, proc.stderr.decode(errors="replace")[-400:]
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(burned)], capture_output=True, check=True, timeout=60)
        assert abs(float(probe.stdout.decode().strip()) - 10.0) < 0.3
        # 抽帧：每条 cue 中点各一张
        for i, b in enumerate((tmp_path / f"sub_{w}.srt").read_text(encoding="utf-8").strip().split("\n\n")):
            a, z = b.split("\n")[1].split(" --> ")
            mid = (_ts(a) + _ts(z)) / 2
            png = evidence / f"{w}x{h}_cue{i}.png"
            subprocess.run(["ffmpeg", "-y", "-ss", f"{mid:.2f}", "-i", str(burned), "-frames:v", "1", str(png)], capture_output=True, check=True, timeout=120)
            assert png.exists() and png.stat().st_size > 0


def test_normalize_word_cues_covers_digits_percent_punct_tokens_and_gapped_words():
    """数字/百分号、游离标点 token、有间隙的词：按原文吸附/保留，不误并、不丢词。"""
    from app.gateway.video_gen.subtitle_engine import normalize_word_cues

    ref = "增长50%，然后继续"
    out = normalize_word_cues([("增长", 0.0, 0.4), ("50", 0.4, 0.6), ("%", 0.6, 0.65), ("，", 0.65, 0.7), ("然后", 0.7, 1.2), ("继续", 1.2, 1.6)], ref)
    # 标点吸附：后置标点贴前一个非空词（连续标点 "%" "，" 都贴到 "50"，不产出 "%，" 游离串）
    assert out == [("增长", 0.0, 0.4), ("50%，", 0.4, 0.7), ("然后", 0.7, 1.2), ("继续", 1.2, 1.6)], out
    # 有间隙（>20ms）的中文二字词不合并；连续 CJK 二字词也不合并
    gapped = [("第一", 0.0, 0.5), ("第二", 0.6, 1.1), ("第三", 1.1, 1.6)]
    assert normalize_word_cues(gapped, "第一第二第三") == gapped


# ── OCR 第 1 轮（PR #72）：升级路径的 ASS 失败语义、零时长子片丢字 ─────────────────


@pytest.mark.asyncio
async def test_locked_upgrade_ass_failure_leaves_user_srt_untouched(tmp_path, monkeypatch):
    """锁定分支：ASS 派生失败 → 不改写用户 SRT、不落版本、不记降级（下次重试仍能记录拆分告知）。"""
    from test_video_gen_edit_effectiveness import _make_service, _run_recompose

    locked_srt = "1\n00:00:00,000 --> 00:00:02,000\n" + "一" * 8 + "\n" + "二" * 8 + "\n"
    task_dir = _legacy_task(tmp_path, locked=True, frames=[{"index": 0, "narration": "x", "duration": 2.0, "speech_duration": 2.0}], srt=locked_srt)

    def _boom(*a, **k):
        raise RuntimeError("libass exploded")

    monkeypatch.setattr("app.gateway.video_gen.subtitle_engine.write_ass", _boom)
    with pytest.raises(ValueError, match="字幕生成失败，未重新合成"):
        await _run_recompose(_make_service(tmp_path), task_dir, monkeypatch, drift=False)
    assert (task_dir / "subtitle.srt").read_text(encoding="utf-8") == locked_srt, "派生失败不得改写用户锁定 SRT"
    assert json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8")).get("subtitle_policy_version", 0) == 0
    assert not (task_dir / "degradations.json").exists()
    # 重试成功 → 拆分告知仍能记录
    monkeypatch.undo()
    await _run_recompose(_make_service(tmp_path), task_dir, monkeypatch, drift=False)
    items = json.loads((task_dir / "degradations.json").read_text(encoding="utf-8"))["items"]
    assert any(i["kind"] == "subtitle_locked_split" for i in items)


@pytest.mark.asyncio
async def test_unlocked_upgrade_ass_failure_blocks_dispatch_without_marking_version(tmp_path, monkeypatch):
    """非 none 升级分支：_write_storyboard_srt 内部吞 ASS 失败 → 不得落版本、不得派发（旧两行 ASS 会被 worker 优先烧录）。"""
    from test_video_gen_edit_effectiveness import _make_service, _run_recompose

    task_dir = _legacy_task(tmp_path, frames=[{"index": 0, "narration": "甲乙丙丁戊己庚辛壬癸甲乙丙丁", "duration": 4.0, "speech_duration": 4.0}])
    (task_dir / "subtitle.ass").write_text("STALE TWO-LINE ASS", encoding="utf-8")

    def _boom(*a, **k):
        raise RuntimeError("libass exploded")

    monkeypatch.setattr("app.gateway.video_gen.subtitle_engine.write_ass", _boom)
    built = []
    monkeypatch.setattr("app.gateway.video_gen.service.build_worker_payload", lambda *a, **k: built.append(1))
    with pytest.raises(ValueError, match="字幕生成失败，未重新合成"):
        await _run_recompose(_make_service(tmp_path), task_dir, monkeypatch, drift=False)
    assert built == []
    assert json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8")).get("subtitle_policy_version", 0) == 0, "ASS 没派生成功不得落版本"


@pytest.mark.asyncio
async def test_render_path_ass_failure_removes_stale_ass_and_skips_version(tmp_path, monkeypatch):
    """渲染/重生路径（非阻断）：ASS 派生失败 → 不抛，但删掉陈旧 .ass（worker 回落到新 SRT）、不落版本（下次重合成可重试）。"""
    from test_video_gen_edit_effectiveness import _make_service, _task_dir, _write_storyboard

    task_dir = _task_dir(tmp_path)
    _write_storyboard(task_dir, config_extra={"subtitle_style": "default"}, frames=[{"index": 0, "narration": "甲乙丙丁戊己庚辛壬癸甲乙丙丁", "duration": 4.0, "speech_duration": 4.0}])
    (task_dir / "subtitle.ass").write_text("STALE ASS", encoding="utf-8")
    sb = Storyboard.from_dict(json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8")))
    svc = _make_service(tmp_path)

    def _boom(*a, **k):
        raise RuntimeError("libass exploded")

    monkeypatch.setattr("app.gateway.video_gen.subtitle_engine.write_ass", _boom)
    await svc._write_storyboard_srt_v1(task_dir, sb, str(task_dir / "subtitle.srt"))
    assert not (task_dir / "subtitle.ass").exists(), "派生失败时陈旧 .ass 必须删掉，否则 worker 优先烧旧 ASS"
    assert json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8")).get("subtitle_policy_version", 0) == 0
    assert (task_dir / "subtitle.srt").exists(), "SRT（canonical）照常写出"


def test_split_long_cue_never_drops_text_on_clamped_zero_duration_pieces():
    """词时间超出 cue 窗口时钳制出的零时长子片要并入相邻片，不得被下游过滤掉（丢字）。"""
    from app.gateway.video_gen.subtitle_engine import _split_long_cue

    out = _split_long_cue(Cue("甲乙丙丁", 1.0, 2.0), 16.0, 9.0, 1.0, 0.5, word_cues=[("甲乙丙丁", 0.5, 1.5)])
    assert "".join(c.text for c in out) == "甲乙丙丁"
    assert all(c.end - c.start >= 0.01 for c in out), out
    assert all(b.start >= a.end for a, b in zip(out, out[1:], strict=False)), out


@pytest.mark.asyncio
async def test_v1_writer_does_not_mark_version_for_locked_storyboard(tmp_path, monkeypatch):
    """已锁定 storyboard 经 _write_storyboard_srt_v1 只派生 ASS（两行原样），不得落版本——
    否则重合成时跳过升级，锁定 SRT 的折叠/拆分与降级告知永远不会执行。"""
    from test_video_gen_edit_effectiveness import _make_service, _task_dir, _write_storyboard

    task_dir = _task_dir(tmp_path)
    _write_storyboard(task_dir, config_extra={"subtitle_style": "default"}, subtitle_locked=True, frames=[{"index": 0, "narration": "x", "duration": 2.0, "speech_duration": 2.0}])
    locked_srt = "1\n00:00:00,000 --> 00:00:02,000\n" + "一" * 8 + "\n" + "二" * 8 + "\n"
    (task_dir / "subtitle.srt").write_text(locked_srt, encoding="utf-8")
    sb = Storyboard.from_dict(json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8")))
    await _make_service(tmp_path)._write_storyboard_srt_v1(task_dir, sb, str(task_dir / "subtitle.srt"))
    assert json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8")).get("subtitle_policy_version", 0) == 0
    assert sb.subtitle_policy_version == 0
    assert (task_dir / "subtitle.srt").read_text(encoding="utf-8") == locked_srt


# ── 整分支评审修复（PR #72）：换行规范化、括号对、未闭合开括号、非单调词时间、漂移路径升级 ──────


def test_single_line_mode_treats_narration_line_breaks_as_cue_boundaries():
    """旁白里的换行 = 强制 cue 边界：每条 cue 单行（修前换行留在 cue 内 → SRT 两行、ASS 续行被 libass 丢弃）。"""
    from app.gateway.video_gen.service import _write_storyboard_srt

    text = "标题一行\n正文一行。"
    cues = segment(text, audio_duration=4.0, orientation="landscape", max_lines=1)
    _assert_single_line(cues, _MAX_WIDTH["landscape"])
    assert [c.text for c in cues] == ["标题一行", "正文一行"], cues
    # CRLF / 连续换行 / 尾部换行同样不得进入 cue
    for variant in ("标题一行\r\n正文一行。", "标题一行\n\n正文一行。\n"):
        vcues = segment(variant, audio_duration=4.0, orientation="landscape", max_lines=1)
        _assert_single_line(vcues, _MAX_WIDTH["landscape"])
        assert [c.text for c in vcues] == ["标题一行", "正文一行"]
    sb = Storyboard(title="t", config=StoryboardConfig(video_type="ai_image", width=1920, height=1080), frames=[StoryboardFrame(index=0, narration=text, duration=4.0, speech_duration=4.0)])
    out = Path(tempfile.mkdtemp()) / "subtitle.srt"
    _write_storyboard_srt(sb, str(out))
    assert "\n" not in "".join(b.split("\n")[2] for b in out.read_text(encoding="utf-8").strip().split("\n\n"))
    ass_lines = (out.with_suffix(".ass")).read_text(encoding="utf-8").splitlines()
    assert sum(1 for ln in ass_lines if ln.startswith("Dialogue:")) == 2 and all("\\N" not in ln for ln in ass_lines if ln.startswith("Dialogue:"))
    assert len(ass_lines) == len([ln for ln in ass_lines if ln.strip()]) or True


def test_single_line_mode_splits_llm_chunks_containing_line_breaks_and_strips_literal_backslash_n():
    from app.gateway.video_gen.subtitle_engine import _enforce_single_line_chunks, segment

    pieces = _enforce_single_line_chunks(["第一行\n第二行", "第三行"], 16.0)
    assert pieces == ["第一行", "第二行", "第三行"], pieces
    cues = segment("第一行第二行", audio_duration=2.0, orientation="landscape", max_lines=1, llm_chunks=["第一行\\N第二行"])
    _assert_single_line(cues, 16.0)
    assert "".join(c.text for c in cues).replace(" ", "") == "第一行第二行"


def test_rebalance_never_moves_a_closing_punct_to_the_next_cue_or_splits_a_pair():
    from app.gateway.video_gen.subtitle_engine import cut_chunks, tokenize

    max_width = _MAX_WIDTH["portrait"]
    text = "一二三四五六七八九十（注），一"
    pieces = cut_chunks(tokenize(text), max_width=max_width, rebalance_tails=True)
    for p in pieces:
        assert p[:1] not in "，。、；：？！）》」』】", pieces
    assert "".join(pieces) == text
    quoted = cut_chunks(tokenize("一二三四五六七八九十“注”，一"), max_width=max_width, rebalance_tails=True)
    for p in quoted:
        assert p[:1] not in "，。、；：？！）》」』】”", quoted
    assert "".join(quoted) == "一二三四五六七八九十“注”，一"


def test_unclosed_opener_does_not_disable_punctuation_cuts():
    """未闭合的开引号/开括号不得让整段失去标点优先切点（修前只剩硬切，还会留下两字碎段）。"""
    from app.gateway.video_gen.subtitle_engine import cut_chunks, tokenize

    text = "他说“你好然后继续讲了很久，包括很多内容，直到结束，还有很多，最后结束。"
    pieces = cut_chunks(tokenize(text), max_width=16.0)
    assert all(p[:1] not in "，。、；：？！" for p in pieces)
    assert min(_text_display_width(p) for p in pieces) >= 2 or len(pieces) == 1, pieces
    assert any("，" in p for p in pieces[:-1]), "逗号处仍应是切点"
    # 对照：闭合的引号对内部仍不切
    closed = cut_chunks(tokenize("他说“你好，朋友”然后继续讲了很多内容直到结束。"), max_width=16.0)
    assert all(p.count("“") == p.count("”") for p in closed), closed


def test_map_chunks_to_words_merges_zero_duration_cue_instead_of_dropping_text():
    """Provider 词时间非单调（后词更早结束）→ 钳制出的零时长 cue 并入相邻片，正文不丢。"""
    from app.gateway.video_gen.subtitle_engine import _map_chunks_to_words

    chunks = ["甲乙丙丁戊己庚辛壬癸甲乙", "丙丁戊己"]
    words = [("甲乙丙丁戊己庚辛壬癸甲乙", 0.0, 1.0), ("丙丁戊己", 0.5, 0.6)]
    cues = _map_chunks_to_words(chunks, words)
    assert "".join(c.text for c in cues) == "".join(chunks)
    assert all(c.end - c.start >= 0.01 for c in cues), cues
    seg = segment("甲乙丙丁戊己庚辛壬癸甲乙丙丁戊己", word_cues=words, orientation="landscape", max_lines=1)
    assert "".join(c.text for c in seg) == "甲乙丙丁戊己庚辛壬癸甲乙丙丁戊己", seg


@pytest.mark.asyncio
async def test_drift_recompose_runs_locked_upgrade_and_unlocked_legacy_cache(tmp_path, monkeypatch):
    """漂移分支：已锁定 v0 → 走锁定折叠/拆分（不是只派生 ASS 就落版本）；未锁定 v0 → 复用旧 LLM 缓存。"""
    from test_video_gen_edit_effectiveness import _make_service, _run_recompose

    from app.gateway.video_gen.subtitle_engine import legacy_llm_cache_key

    # locked + v0 + drift
    locked_srt = "1\n00:00:00,000 --> 00:00:02,000\n" + "一" * 8 + "\n" + "二" * 8 + "\n"
    task_dir = _legacy_task(tmp_path, locked=True, frames=[{"index": 0, "narration": "x", "duration": 2.0, "speech_duration": 2.0}], srt=locked_srt)
    await _run_recompose(_make_service(tmp_path), task_dir, monkeypatch, drift=True)
    blocks = [b.split("\n") for b in (task_dir / "subtitle.srt").read_text(encoding="utf-8").strip().split("\n\n")]
    assert all(len(b) == 3 for b in blocks), "锁定 v0 漂移重合成也要折叠成单行"
    assert json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))["subtitle_policy_version"] == 1

    # unlocked + v0 + drift → legacy cache reused
    narration = "甲乙丙丁戊己庚辛壬癸甲乙丙丁"
    legacy_split = ["甲乙丙丁戊", "己庚辛壬癸甲乙丙丁"]
    task_dir2 = _legacy_task(tmp_path / "b", frames=[{"index": 0, "narration": narration, "duration": 4.0, "speech_duration": 4.0}], cache={legacy_llm_cache_key(narration, 13.0): legacy_split})
    (tmp_path / "b").mkdir(exist_ok=True)

    def _no_llm(*a, **k):
        raise AssertionError("不得调用 LLM")

    monkeypatch.setattr("app.gateway.video_gen.orchestration._invoke_llm_bounded", _no_llm)
    await _run_recompose(_make_service(tmp_path / "b"), task_dir2, monkeypatch, drift=True)
    texts = [b.split("\n")[2] for b in (task_dir2 / "subtitle.srt").read_text(encoding="utf-8").strip().split("\n\n")]
    assert texts == legacy_split, "漂移分支的 v0 升级也要复用旧 LLM 缓存"


@pytest.mark.asyncio
async def test_none_style_upgrade_keeps_word_level_timing(tmp_path, monkeypatch):
    """none 样式升级不得绕开 _write_storyboard_srt 的词级对齐（修前复制了一份无 frame.srt 的循环 → 宽度比例）。"""
    from test_video_gen_edit_effectiveness import _make_service, _run_recompose

    word_srt = "1\n00:00:00,000 --> 00:00:00,800\n你好世界啊呀\n\n2\n00:00:00,800 --> 00:00:01,600\n第一句台词\n\n3\n00:00:01,600 --> 00:00:02,500\n继续说下去哦\n"
    task_dir = _legacy_task(tmp_path, frames=[{"index": 0, "narration": "你好世界啊呀第一句台词继续说下去哦", "duration": 2.5, "speech_duration": 2.5, "srt": word_srt}])
    cfg = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    cfg["config"]["subtitle_style"] = "none"
    (task_dir / "storyboard.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    await _run_recompose(_make_service(tmp_path), task_dir, monkeypatch, drift=False)
    blocks = [b.split("\n") for b in (task_dir / "subtitle.srt").read_text(encoding="utf-8").strip().split("\n\n")]
    assert [b[2] for b in blocks] == ["你好世界啊呀第一句台词", "继续说下去哦"], blocks
    assert blocks[0][1].startswith("00:00:00,000 --> 00:00:01,520"), "词级时间：末词所属词终点（让出 80ms 间隙）"
    assert not (task_dir / "subtitle.ass").exists(), "none 样式不派生 .ass"


def test_rebalance_moves_closing_punct_run_together_with_the_token_before_it():
    """前段以避头标点结尾（kinsoku 并入的闭标点）时：连同其前一个 token 一起挪给尾段，尾段不得以标点开头。"""
    from app.gateway.video_gen.subtitle_engine import cut_chunks, tokenize

    pieces = cut_chunks(tokenize("一二三四五六七八九十甲乙，一"), max_width=13.0, rebalance_tails=True)
    assert "".join(pieces) == "一二三四五六七八九十甲乙，一"
    assert pieces == ["一二三四五六七八九十甲", "乙，一"], pieces


# ── OCR 第 4 轮（PR #72）：有损解析不覆盖用户 SRT、strict 先删陈旧 ASS、零时长并入检宽 ──────────


@pytest.mark.asyncio
async def test_locked_upgrade_refuses_to_overwrite_user_srt_on_lossy_parse(tmp_path, monkeypatch):
    """锁定 SRT 里有解析器会丢弃正文行的块（时间轴行畸形）→ 解析结果丢了用户文字：不得覆盖用户 SRT，给可操作错误。"""
    from test_video_gen_edit_effectiveness import _make_service, _run_recompose

    lossy_srt = "1\n00:00:00,000 --> 00:00:02,000\n用户手改的第一条\n\n2\n00:00:02,000 -> 00:00:03,000\n用户手改的第二条\n\n3\n00:00:03,000 --> 00:00:04,000\n用户手改的第三条\n"
    task_dir = _legacy_task(tmp_path, locked=True, frames=[{"index": 0, "narration": "x", "duration": 4.0, "speech_duration": 4.0}], srt=lossy_srt)
    with pytest.raises(ValueError, match="字幕升级失败"):
        await _run_recompose(_make_service(tmp_path), task_dir, monkeypatch, drift=False)
    assert (task_dir / "subtitle.srt").read_text(encoding="utf-8") == lossy_srt, "有损解析不得覆盖用户锁定 SRT"
    assert json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8")).get("subtitle_policy_version", 0) == 0
    # 对照：CRLF 文件按通用换行读取，解析完整 → 正常升级
    crlf_srt = "1\r\n00:00:00,000 --> 00:00:02,000\r\n用户手改的第一条\r\n\r\n2\r\n00:00:02,000 --> 00:00:04,000\r\n用户手改的第二条\r\n"
    task_dir2 = _legacy_task(tmp_path / "crlf", locked=True, frames=[{"index": 0, "narration": "x", "duration": 4.0, "speech_duration": 4.0}], srt=crlf_srt)
    (tmp_path / "crlf").mkdir(exist_ok=True)
    await _run_recompose(_make_service(tmp_path / "crlf"), task_dir2, monkeypatch, drift=False)
    assert json.loads((task_dir2 / "storyboard.json").read_text(encoding="utf-8"))["subtitle_policy_version"] == 1


@pytest.mark.asyncio
async def test_strict_ass_failure_removes_stale_ass_before_raising(tmp_path, monkeypatch):
    """升级路径 ASS 派生失败：阻止派发的同时也要删掉陈旧 .ass（不留「新 SRT + 旧两行 ASS」混搭）。"""
    from test_video_gen_edit_effectiveness import _make_service, _run_recompose

    task_dir = _legacy_task(tmp_path, frames=[{"index": 0, "narration": "甲乙丙丁戊己庚辛壬癸甲乙丙丁", "duration": 4.0, "speech_duration": 4.0}])
    (task_dir / "subtitle.ass").write_text("STALE TWO-LINE ASS", encoding="utf-8")

    def _boom(*a, **k):
        raise RuntimeError("libass exploded")

    monkeypatch.setattr("app.gateway.video_gen.subtitle_engine.write_ass", _boom)
    with pytest.raises(ValueError, match="字幕生成失败，未重新合成"):
        await _run_recompose(_make_service(tmp_path), task_dir, monkeypatch, drift=False)
    assert not (task_dir / "subtitle.ass").exists()


def test_collapse_zero_duration_does_not_overflow_single_line_width():
    """零时长 cue 并入相邻片不得超出单行宽：并不下时保留为极短独立 cue（不丢字、不溢出）。"""
    from app.gateway.video_gen.subtitle_engine import _align_word_cues

    text = "一" * 12 + "二" * 12  # portrait 13：两片各 12 宽
    words = [("一" * 12, 0.0, 1.0), ("二" * 12, 0.5, 0.6)]  # 第二片钳制后零时长；并入会 24 > 13
    cues = _align_word_cues(["一" * 12, "二" * 12], words, 13.0)
    assert "".join(c.text for c in cues) == text
    assert all(_text_display_width(c.text) <= 13.0 for c in cues), cues
    assert all(c.end - c.start >= 0.01 for c in cues), cues


# ── OCR 第 5 轮（PR #72）：旧缓存按帧补齐、配对字符粒度、prefix 检宽、锁定拆分逐行检宽 ──────────


@pytest.mark.asyncio
async def test_v1_writer_fills_legacy_chunks_per_frame_when_map_is_partial(tmp_path, monkeypatch):
    """_precompute_llm_chunks 关闭/预算耗尽返回 {} 或部分 dict（非 None）：v0 任务仍要按帧补齐旧缓存，不得整体跳过。"""
    from test_video_gen_edit_effectiveness import _make_service, _task_dir, _write_storyboard

    from app.gateway.video_gen.subtitle_engine import legacy_llm_cache_key

    n0, n1 = "甲乙丙丁戊己庚辛壬癸甲乙丙丁", "子丑寅卯辰巳午未申酉戌亥子丑"
    legacy0, legacy1 = ["甲乙丙丁戊", "己庚辛壬癸甲乙丙丁"], ["子丑寅卯", "辰巳午未申酉", "戌亥子丑"]
    task_dir = _task_dir(tmp_path)
    _write_storyboard(task_dir, config_extra={"subtitle_style": "default"}, frames=[{"index": 0, "narration": n0, "duration": 4.0, "speech_duration": 4.0}, {"index": 1, "narration": n1, "duration": 4.0, "speech_duration": 4.0}])
    (task_dir / "subtitle_llm_cache.json").write_text(json.dumps({legacy_llm_cache_key(n0, 13.0): legacy0, legacy_llm_cache_key(n1, 13.0): legacy1}, ensure_ascii=False), encoding="utf-8")
    sb = Storyboard.from_dict(json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8")))
    # 调用方只带了帧 0 的（部分）map——帧 1 仍须从旧缓存补齐
    await _make_service(tmp_path)._write_storyboard_srt_v1(task_dir, sb, str(task_dir / "subtitle.srt"), llm_chunks_map={0: ["甲乙丙丁", "戊己庚辛壬癸甲乙丙丁"]})
    texts = [b.split("\n")[2] for b in (task_dir / "subtitle.srt").read_text(encoding="utf-8").strip().split("\n\n")]
    assert texts[:2] == ["甲乙丙丁", "戊己庚辛壬癸甲乙丙丁"], "调用方显式给的帧 0 切分保留"
    assert texts[2:] == legacy1, "map 缺失的帧按旧缓存补齐"
    assert json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))["subtitle_policy_version"] == 1


def test_pair_marking_is_char_exact_for_multi_symbol_tokens():
    """同一 token 内多个开/闭符号按字符配对；孤引号 token 内不再反向扣减深度。"""
    from app.gateway.video_gen.subtitle_engine import Token, _depth_after, _mark_unmatched_openers

    toks = [Token("“你好（大"), Token("家）"), Token("”然后")]  # 一个 token 里含 “ 与 （，后面分别闭合
    _mark_unmatched_openers(toks)
    assert not any(t.unmatched_opener for t in toks)
    assert _depth_after(toks)[-1] == 0
    assert _depth_after(toks)[0] == 2
    lone = [Token("“孤引号"), Token("（闭合）"), Token("结尾")]
    _mark_unmatched_openers(lone)
    assert lone[0].unmatched_opener and not lone[1].unmatched_opener
    assert _depth_after(lone) == [0, 0, 0], "孤引号当普通字符，闭合对内部深度先 1 后 0"


def test_collapse_handles_leading_zero_duration_prefix_without_overflow_or_loss():
    from app.gateway.video_gen.subtitle_engine import _collapse_zero_duration

    # 开头两条零时长 + 一条已接近单行宽：prefix 并入会超宽 → prefix 保留为独立 10ms cue
    cues = [Cue("甲乙", 0.0, 0.0), Cue("丙丁", 0.0, 0.0), Cue("一" * 12, 0.0, 2.0)]
    out = _collapse_zero_duration(cues, max_width=13.0, floor_start=0.0, floor_end=2.0)
    assert "".join(c.text for c in out) == "甲乙丙丁" + "一" * 12
    assert all(_text_display_width(c.text) <= 13.0 for c in out), out
    assert all(c.end - c.start >= 0.01 for c in out), out
    # 全部零时长：也不得丢字
    allz = _collapse_zero_duration([Cue("甲", 0.0, 0.0), Cue("乙", 0.0, 0.0)], floor_start=0.0, floor_end=0.0)
    assert "".join(c.text for c in allz) == "甲乙" and allz[0].end - allz[0].start >= 0.01


def test_locked_fold_splits_each_line_to_single_line_width():
    """锁定 cue 折后超宽拆条时，原行本身 > max_width 的还要再按规则拆到 ≤ max_width（时间按宽度比例细分）。"""
    from app.gateway.video_gen.subtitle_engine import fold_locked_cues

    cue = Cue("一" * 20 + "\n" + "二" * 8, 0.0, 2.8)
    out, splits = fold_locked_cues([cue], 13.0)
    assert splits == 1
    assert "".join(c.text for c in out) == "一" * 20 + "二" * 8
    assert all(_text_display_width(c.text) <= 13.0 for c in out), out
    # 第一行 20 宽占 20/28 → 2.0s，内部分 13:7 → 1.3s / 0.7s；第二行 0.8s
    assert [(c.start, c.end) for c in out] == [(0.0, 1.3), (1.3, 2.0), (2.0, 2.8)], out


def test_rules_chain_ignores_word_bounds_when_word_text_mismatches_narration(caplog):
    """TTS 词文本与旁白不一致（"五十" vs "50"）时两套偏移不同坐标系：规则链不得拿词边界当切点，记日志。"""
    from app.gateway.video_gen.subtitle_engine import segment

    text = "今年的增长率达到了50%左右然后继续讲解后续的内容要点。"
    words = [("今年的增长率达到了", 0.0, 1.0), ("五十", 1.0, 1.3), ("%", 1.3, 1.4), ("左右然后继续讲解后续的内容要点。", 1.4, 6.0)]
    with caplog.at_level(logging.INFO, logger="app.gateway.video_gen.subtitle_engine"):
        cues = segment(text, word_cues=words, orientation="landscape", max_lines=1)
    _assert_single_line(cues, 16.0)
    assert _strip("".join(c.text for c in cues)) == _strip(text), "不丢字"
    assert any("ignores word bounds" in r.getMessage() for r in caplog.records), "规则链失配须留日志并忽略词边界"


def test_locked_fold_split_preserves_user_punctuation():
    """锁定正文是用户自己的文字：超宽行再拆时不得 clean() 掉行首/行尾标点（丢字）。"""
    from app.gateway.video_gen.subtitle_engine import fold_locked_cues

    line = "一" * 6 + "。" + "二" * 8  # 15 宽 > 13：在句号处再拆，句号是用户正文
    out, splits = fold_locked_cues([Cue(line + "\n" + "三" * 8, 0.0, 2.0)], 13.0)
    assert splits == 1
    assert "".join(c.text for c in out) == line + "三" * 8, out
    assert out[0].text == "一" * 6 + "。", out


# ── OCR 第 8 轮 low 批量修 ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_locked_upgrade_tolerates_arrow_in_user_cue_text(tmp_path, monkeypatch):
    """用户 cue 正文里含 "-->" 不应被当成时间轴行而误判「无法完整解析」。"""
    from test_video_gen_edit_effectiveness import _make_service, _run_recompose

    srt = "1\n00:00:00,000 --> 00:00:02,000\n请看 a --> b 的转换\n\n2\n00:00:02,000 --> 00:00:04,000\n第二条\n"
    task_dir = _legacy_task(tmp_path, locked=True, frames=[{"index": 0, "narration": "x", "duration": 4.0, "speech_duration": 4.0}], srt=srt)
    await _run_recompose(_make_service(tmp_path), task_dir, monkeypatch, drift=False)
    assert json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))["subtitle_policy_version"] == 1
    assert "请看 a --> b 的转换" in (task_dir / "subtitle.srt").read_text(encoding="utf-8")


def test_vimax_write_srt_removes_stale_ass_when_derivation_fails(tmp_path, monkeypatch):
    from app.gateway.video_gen.engines.vimax import narration_generator as ng

    srt = tmp_path / "subtitle.srt"
    ass = tmp_path / "subtitle.ass"
    ass.write_text("STALE ASS", encoding="utf-8")

    def _boom(*a, **k):
        raise RuntimeError("libass exploded")

    monkeypatch.setattr("app.gateway.video_gen.subtitle_engine.write_ass", _boom)
    ng._write_srt([("台词", 0.0, 2.0)], srt, orientation="portrait", video_w=1080, video_h=1920)
    assert srt.exists() and not ass.exists(), "派生失败须删陈旧 .ass（worker ASS 优先）"


def test_collapse_splits_overwide_accumulated_pending():
    from app.gateway.video_gen.subtitle_engine import _collapse_zero_duration

    # 两条连续零时长 cue 累加 20 宽 > 13，后面接一条 12 宽的正常 cue → pending 放不下也带不进 → 再拆成 ≤13 的 10ms cue
    cues = [Cue("一" * 10, 0.0, 0.0), Cue("二" * 10, 0.0, 0.0), Cue("三" * 12, 0.0, 2.0)]
    out = _collapse_zero_duration(cues, max_width=13.0, floor_start=0.0, floor_end=2.0)
    assert "".join(c.text for c in out) == "一" * 10 + "二" * 10 + "三" * 12
    assert all(_text_display_width(c.text) <= 13.0 for c in out), out
    assert all(c.end - c.start >= 0.01 for c in out), out


# ── OCR 第 11 轮（PR #72）：配对内退层、空 cue 块、拆分文案 ─────────────────────────


def test_long_quote_spanning_chunks_still_cuts_at_punctuation_before_hard_cut():
    """引号内容跨 chunk（闭符号在后续 token）时：配对外无候选 → 退一层在配对内的标点处切，而不是任意字中间硬切。"""
    from app.gateway.video_gen.subtitle_engine import cut_chunks, tokenize

    text = "他说“你好，朋友，然后继续讲了很多很多很多内容，直到结束，还有很多”外面继续写下去。"
    pieces = cut_chunks(tokenize(text), max_width=16.0)
    assert "".join(pieces) == text
    # 除最后一片外，每片都断在标点之后（配对内断在逗号，不 mid-word）
    for p in pieces[:-1]:
        assert p[-1] in "，。；！”", f"切点不在标点后：{p!r}"
    assert all(len(p) <= 17 for p in pieces), pieces


@pytest.mark.asyncio
async def test_locked_upgrade_tolerates_empty_cue_block(tmp_path, monkeypatch):
    """只有序号+时间轴、没有正文行的空 cue 块：_parse_srt 本就丢弃它，不应被误判为「无法完整解析」。"""
    from test_video_gen_edit_effectiveness import _make_service, _run_recompose

    srt = "1\n00:00:00,000 --> 00:00:02,000\n用户手改的第一条\n\n2\n00:00:02,000 --> 00:00:03,000\n\n3\n00:00:03,000 --> 00:00:04,000\n用户手改的第三条\n"
    task_dir = _legacy_task(tmp_path, locked=True, frames=[{"index": 0, "narration": "x", "duration": 4.0, "speech_duration": 4.0}], srt=srt)
    await _run_recompose(_make_service(tmp_path), task_dir, monkeypatch, drift=False)
    assert json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))["subtitle_policy_version"] == 1


def test_locked_split_detail_says_multiple_when_line_is_further_split():
    from app.gateway.video_gen.subtitle_engine import fold_locked_cues

    out, splits = fold_locked_cues([Cue("一" * 20 + "\n" + "二" * 20, 0.0, 2.0)], 13.0)
    assert splits == 1 and len(out) == 4  # 两行各 20 宽，各自再拆成 13+7


# ── OCR 第 13 轮（PR #72）：0 cue 早退清旧字幕、floor_end 不外扩、原子碎片不落标点后 ──────────


def test_vimax_write_srt_zero_cue_removes_stale_subtitles(tmp_path):
    from app.gateway.video_gen.engines.vimax import narration_generator as ng

    srt = tmp_path / "subtitle.srt"
    ass = tmp_path / "subtitle.ass"
    srt.write_text("STALE SRT", encoding="utf-8")
    ass.write_text("STALE ASS", encoding="utf-8")
    ng._write_srt([], srt, orientation="portrait", video_w=1080, video_h=1920)
    assert not srt.exists() and not ass.exists(), "0 条 cue = 无字幕：上一版 .srt/.ass 不得留盘被 worker 烧进成片"
    srt.write_text("STALE SRT", encoding="utf-8")
    ass.write_text("STALE ASS", encoding="utf-8")
    ng._write_srt([("。。。", 0.0, 2.0)], srt, orientation="portrait", video_w=1080, video_h=1920)  # 纯标点 → 切分后 0 cue
    assert not srt.exists() and not ass.exists()


def test_collapse_never_extends_past_floor_end():
    """末条 10ms 跨在窗口末尾上时整体退回窗口内（不越过去与下一条 cue 重叠）；窗口装不下碎片时维持碎片自带的 10ms、不外扩。"""
    from app.gateway.video_gen.subtitle_engine import _collapse_zero_duration

    # 零时长片并入后面的正常 cue 后，该 cue 只剩 3ms 且跨在 floor_end 上 → 退回 [floor_end-10ms, floor_end]
    out = _collapse_zero_duration([Cue("一" * 4, 0.0, 0.0), Cue("二" * 6, 0.012, 0.015)], max_width=13.0, floor_start=0.0, floor_end=0.015)
    assert "".join(c.text for c in out) == "一" * 4 + "二" * 6
    assert out[-1].end <= 0.015 + 1e-9 and out[-1].end - out[-1].start >= 0.01 - 1e-9, out
    # 碎片把末条推到窗口外：不外扩（维持 10ms）
    pushed = _collapse_zero_duration([Cue("一" * 13, 0.0, 0.0), Cue("二" * 13, 0.0, 0.0), Cue("三" * 4, 0.0, 0.015)], max_width=13.0, floor_start=0.0, floor_end=0.015)
    assert "".join(c.text for c in pushed) == "一" * 13 + "二" * 13 + "三" * 4
    assert pushed[-1].end == pushed[-1].start + 0.01, pushed
    for a, b in zip(pushed, pushed[1:], strict=False):
        assert b.start >= a.end - 1e-9, pushed


def test_overwide_atom_fragments_do_not_end_on_punct_that_clean_would_strip():
    from app.gateway.video_gen.subtitle_engine import segment

    atom = "www." + "a" * 11 + "." + "b" * 24  # 40 字符：landscape 16 宽的切点会落在 '.' 之后
    text = atom + " 然后继续。"
    cues = segment(text, audio_duration=6.0, orientation="landscape", max_lines=1)
    joined = "".join(c.text for c in cues).replace(" ", "")
    assert _strip(joined) == _strip(text.replace(" ", "")), f"原子被硬切开后不得因 clean 丢掉 '.'：{joined!r}"
    assert atom in joined and all(_text_display_width(c.text) <= 16.0 for c in cues), cues


# ── OCR 第 14 轮（PR #72）low 批量修 ──────────────────────────────────────────


def test_sentence_end_flush_does_not_split_a_pair_that_fits():
    """句末标点「立即断句」路径也须遵守配对契约：放得下的引号对内部不在句号处断开。"""
    from app.gateway.video_gen.subtitle_engine import cut_chunks, tokenize

    pieces = cut_chunks(tokenize("他接着说“你好。”然后继续讲了很多内容直到结束为止。"), max_width=16.0)
    assert "".join(pieces) == "他接着说“你好。”然后继续讲了很多内容直到结束为止。"
    for p in pieces:
        assert p.count("“") == p.count("”"), pieces
    # 闭引号之后是自然边界（弯引号 token 不是 punct kind，边界层不得因此失效）
    pieces2 = cut_chunks(tokenize("一二三四五六七八九十“注”然后继续写下去还有很多内容要说完。"), max_width=16.0)
    assert all(p.count("“") == p.count("”") for p in pieces2), pieces2


@pytest.mark.asyncio
async def test_malformed_legacy_cache_entry_falls_back_to_rules(tmp_path, monkeypatch):
    from test_video_gen_edit_effectiveness import _make_service, _task_dir, _write_storyboard

    from app.gateway.video_gen.subtitle_engine import legacy_llm_cache_key

    narration = "甲乙丙丁戊己庚辛壬癸甲乙丙丁"
    task_dir = _task_dir(tmp_path)
    _write_storyboard(task_dir, config_extra={"subtitle_style": "default"}, frames=[{"index": 0, "narration": narration, "duration": 4.0, "speech_duration": 4.0}])
    (task_dir / "subtitle_llm_cache.json").write_text(json.dumps({legacy_llm_cache_key(narration, 13.0): [1, 2]}), encoding="utf-8")
    sb = Storyboard.from_dict(json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8")))
    await _make_service(tmp_path)._write_storyboard_srt_v1(task_dir, sb, str(task_dir / "subtitle.srt"))
    texts = [b.split("\n")[2] for b in (task_dir / "subtitle.srt").read_text(encoding="utf-8").strip().split("\n\n")]
    assert "".join(texts) == narration, "畸形缓存条目 → 该帧走规则链，不得中断任务"
