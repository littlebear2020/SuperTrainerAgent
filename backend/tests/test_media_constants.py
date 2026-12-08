"""Guard test for METHOD_TO_MEDIA_TYPE / FREE_METHODS (C3/C8).

Ensures every ``method`` string used in ``record_external_api_call`` / ``_track_bridge_call`` call
sites is present in the constants dict. When a new tracking method is added without updating the
constants, this test fails.

收集口径（model-config 批次 2 改）：原先先收全仓所有 ``method=`` 字面量、再按 ``generate_`` /
``synthesize_`` / ``voice_`` 三个前缀筛，别的前缀（``web_search`` / ``transcribe`` …）全部漏检。
现在只看这两个函数的调用点：``method`` 写的是字面量就收集、全量比对；写成变量的调用点单独列出并
钉死——既有的两处由调用方给值，新增的调用点必须写字面量，否则这个守卫看不见它。
"""

from __future__ import annotations

import ast
import pathlib
import warnings

from app.gateway._shared.media_constants import FREE_METHODS, METHOD_TO_MEDIA_TYPE

#: 这两个函数的调用点才算账本方法；别的 ``method=`` 关键字参数与账本无关
_LEDGER_FUNCTIONS = ("record_external_api_call", "_track_bridge_call")
#: ``method`` 由调用方给值的既有调用点（throttle 按方法名转发、桥接层包了一层）。新增调用点不写进这里——写字面量
_DYNAMIC_METHOD_SITES = {
    "app/gateway/video_gen/engines/vimax/provider_bridge.py",
    "app/gateway/video_gen/providers/throttle.py",
}


def _ledger_call_sites() -> tuple[set[str], set[str]]:
    """→ (调用点里 ``method`` 的字符串字面量, ``method`` 不是字面量的调用点所在文件)。"""
    repo_root = pathlib.Path(__file__).resolve().parent.parent
    literals: set[str] = set()
    dynamic: set[str] = set()
    for py_file in sorted(repo_root.rglob("*.py")):
        relative = py_file.relative_to(repo_root)
        # 测试里的调用点是夹具（往账本里塞任意方法名的行），不是生产打点
        if ".venv" in py_file.parts or "__pycache__" in py_file.parts or relative.parts[0] == "tests":
            continue
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")  # 别的脚本里的非法转义序列不是这个守卫的事
                tree = ast.parse(py_file.read_text())
        except (SyntaxError, UnicodeDecodeError, OSError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
            if name not in _LEDGER_FUNCTIONS:
                continue
            keyword = next((kw.value for kw in node.keywords if kw.arg == "method"), None)
            # _track_bridge_call(provider, method, status, …)：method 也可能是第二个位置参数
            positional = node.args[1] if name == "_track_bridge_call" and len(node.args) > 1 else None
            value = keyword or positional
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                literals.add(value.value)
            else:
                dynamic.add(py_file.relative_to(repo_root).as_posix())
    return literals, dynamic


def test_all_method_literals_are_in_constants() -> None:
    """Every method literal at a ledger call site must be in METHOD_TO_MEDIA_TYPE — no prefix filter."""
    literals, _ = _ledger_call_sites()
    missing = literals - set(METHOD_TO_MEDIA_TYPE.keys())
    assert not missing, f"Tracking methods found in code but missing from METHOD_TO_MEDIA_TYPE: {missing}. Add them to app/gateway/_shared/media_constants.py"
    assert {"synthesize_sse", "generate_image", "web_search"} <= literals, "收集口径要真的覆盖到旧的与新的调用点"


def test_the_guard_sees_the_new_tool_methods() -> None:
    """四个新方法在账本调用点上是字面量：守卫认得它们，哪天从常量表里删掉就会红。"""
    literals, _ = _ledger_call_sites()
    assert {"web_search", "web_fetch", "transcribe", "recognize"} <= literals


def test_method_is_a_literal_at_every_new_call_site() -> None:
    """写成变量的调用点守卫看不见：只允许既有的两处，新增必须写字面量。"""
    _, dynamic = _ledger_call_sites()
    assert dynamic == _DYNAMIC_METHOD_SITES, f"这些账本调用点的 method 不是字面量（守卫会漏检）：{dynamic - _DYNAMIC_METHOD_SITES}——改成写字面量；已钉死的调用点被改掉或挪了位置：{_DYNAMIC_METHOD_SITES - dynamic}——同步更新本文件"


def test_free_methods_are_subset_of_known_methods() -> None:
    assert FREE_METHODS <= set(METHOD_TO_MEDIA_TYPE.keys()), "FREE_METHODS contains methods not in METHOD_TO_MEDIA_TYPE"


def test_voice_clone_upload_is_free() -> None:
    """voice_clone_upload must be in FREE_METHODS (it's a free operation)."""
    assert "voice_clone_upload" in FREE_METHODS


def test_voice_clone_upload_maps_to_tts() -> None:
    assert METHOD_TO_MEDIA_TYPE["voice_clone_upload"] == "tts"


def test_media_types_are_the_seven_known_types() -> None:
    """All media type values must be one of the known types（image / video / tts + 批次 2 的搜索 / 抓取 / 文档识别 / 语音识别）."""
    valid_types = {"image", "video", "tts", "search", "fetch", "ocr", "asr"}
    actual_types = set(METHOD_TO_MEDIA_TYPE.values())
    assert actual_types == valid_types, f"Unexpected media types: {actual_types - valid_types}"
