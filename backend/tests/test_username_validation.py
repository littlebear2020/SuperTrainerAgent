"""validate_username / username_lookup_key（计划 Task 2；规则见 Q6、Q24）。

用户名只用于展示，不参与登录：NFC 规范化后 trim，2–32 个 Unicode 码位，仅允许
汉字（U+4E00–9FFF 基本区）、ASCII 字母数字与 ``_.-``，至少含一个汉字/字母/数字。

凡是「看起来一样」或不可见的字符一律写成 ``\\u`` 转义——这里测的就是码位，不是字形。
"""

from __future__ import annotations

import unicodedata

import pytest

from app.gateway.auth.username import (
    USERNAME_MAX_LENGTH,
    USERNAME_MIN_LENGTH,
    UsernameValidationError,
    username_lookup_key,
    validate_username,
)

COMPAT_HAN = "\uf900"  # CJK 兼容表意文字，NFC 归并到 U+8C48
BASE_HAN = "\u8c48"  # 上者在基本区的同形字
UNMERGEABLE_COMPAT_HAN = "\ufa0e"  # 兼容区里 NFC 归并不到基本区的统一汉字
EXT_A_HAN = "\u3400"  # 扩展 A 区
EXT_B_HAN = "\U00020000"  # 扩展 B 区（增补平面）
IDEOGRAPHIC_SPACE = "\u3000"
ZERO_WIDTH_SPACE = "\u200b"


def test_fixture_code_points_are_what_the_tests_claim() -> None:
    """守住测试自身的前提：兼容区字符 NFC 后等于基本区字符，而另一个不会被归并。"""
    assert unicodedata.normalize("NFC", COMPAT_HAN) == BASE_HAN
    assert 0x4E00 <= ord(BASE_HAN) <= 0x9FFF
    assert unicodedata.normalize("NFC", UNMERGEABLE_COMPAT_HAN) == UNMERGEABLE_COMPAT_HAN
    assert 0xF900 <= ord(UNMERGEABLE_COMPAT_HAN) <= 0xFAFF


def test_length_bounds_are_two_to_thirty_two_code_points() -> None:
    assert (USERNAME_MIN_LENGTH, USERNAME_MAX_LENGTH) == (2, 32)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ab", "ab"),  # 下界 2
        ("a" * 32, "a" * 32),  # 上界 32
        ("中" * 32, "中" * 32),  # 按码位计数，不是字节
        ("张三", "张三"),
        ("  张三  ", "张三"),  # trim
        (IDEOGRAPHIC_SPACE + "张三" + IDEOGRAPHIC_SPACE, "张三"),  # 全角空格也是空白
        ("Alice", "Alice"),  # 展示保留原大小写
        ("张三abc123", "张三abc123"),  # 汉字与 ASCII 混排
        ("a_b.c-d", "a_b.c-d"),
        ("_a", "_a"),  # 标点可以出现，只要还有字母/数字/汉字
        ("9-", "9-"),
        # Q24：兼容区汉字先 NFC 归并到基本区，再按基本区处理
        (COMPAT_HAN + "ab", BASE_HAN + "ab"),
        (BASE_HAN + "ab", BASE_HAN + "ab"),
    ],
)
def test_validate_username_accepts_and_returns_stored_form(raw: str, expected: str) -> None:
    assert validate_username(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",  # trim 后为空
        "a",  # 过短
        "a" * 33,  # 过长
        "中" * 33,
        "a b",  # 内部空白
        "a\tb",
        "a\nb",
        "a" + IDEOGRAPHIC_SPACE + "b",  # 内部全角空格
        "a\x00b",  # 控制字符
        "a\x7fb",
        "a" + ZERO_WIDTH_SPACE + "b",  # 零宽空格
        "__",  # 纯标点
        "._",
        "---",
        "_-.",
        "ab\U0001f600",  # emoji
        "\U0001f600\U0001f600",
        "a/b",
        "a@b",
        "a\\b",
        "a:b",
        "a*b",
        "a,b",
        "a(b)",
        "a!b",
        "ａｂ",  # 全角字母：字母/数字只接受 ASCII（不用 NFKC）
        "éa",  # 非 ASCII 拉丁字母
        "иван",  # 西里尔字母
        "あい",  # 假名
        "한글",  # 谚文
        "٣٤",  # 阿拉伯-印度数字
        "ab²",  # 上标数字
        EXT_B_HAN + "a",  # 增补平面汉字：基本区之外一律拒绝
        EXT_A_HAN + "a",
        UNMERGEABLE_COMPAT_HAN + "a",  # 兼容区里 NFC 归并不到基本区的统一汉字
    ],
)
def test_validate_username_rejects(raw: str) -> None:
    with pytest.raises(UsernameValidationError):
        validate_username(raw)


@pytest.mark.parametrize("raw", [None, 123, b"abc", ["ab"]])
def test_validate_username_rejects_non_strings(raw: object) -> None:
    with pytest.raises(UsernameValidationError):
        validate_username(raw)  # type: ignore[arg-type]


def test_username_validation_error_is_value_error() -> None:
    assert issubclass(UsernameValidationError, ValueError)


def test_lookup_key_is_case_insensitive_and_nfc_normalized() -> None:
    assert username_lookup_key("Alice") == "alice"
    assert username_lookup_key("ALICE") == username_lookup_key("alice") == username_lookup_key("aLiCe")
    # 兼容区写法与基本区同形字落到同一个 key（防止 lower() 不归并造成「看起来一样」的重名）
    assert username_lookup_key(COMPAT_HAN + "a") == username_lookup_key(BASE_HAN + "a")
    # 汉字本身不受大小写影响
    assert username_lookup_key("张三A") == "张三a"


def test_lookup_key_of_validated_value_is_idempotent() -> None:
    value = validate_username("  Alice_01 ")
    assert username_lookup_key(value) == username_lookup_key(username_lookup_key(value)) == "alice_01"
