"""P1-2: ai_image 生成图本地化（对齐 ai_video D1）。

修复前：ai_image 帧只留远程 visual_url（Ark/360 临时 URL）→ URL 过期后
recompose 全量重下载失败 → 全片黑场占位；详情页缩略图也裂。

2026-12-07 加固批 A1：写入协议改「临时文件 → 成功 replace」，失败只删本次临时文件。
固定名路径（无 asset_tag）上目标可能是上一轮仍被 storyboard 引用的成品，按目标路径
unlink 会把它删掉——既有素材在任何失败路径都必须逐字节保留。
"""

import base64
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.gateway.video_gen.providers.base import ImageRef
from app.gateway.video_gen.storyboard import Storyboard, StoryboardConfig, StoryboardFrame
from app.gateway.video_gen.visual_sources import ai_image as ai_image_mod
from app.gateway.video_gen.visual_sources.ai_image import AIImageVisualSource, _localize_image

_PREV_IMAGE = b"\xff\xd8\xff" + b"old" * 300  # 目标位置上「上一轮成品」的已知字节
_FRESH_IMAGE = b"\x89PNG" + b"new" * 300


def _frame(i=0):
    return StoryboardFrame(index=i, narration=f"旁白{i}", image_prompt=f"prompt{i}")


def _part_residue(task_dir: Path) -> list[str]:
    """task_dir 下的 .part 残留（相对路径，升序）。

    必须走 pathlib：本批临时名带前导点（``.img_NNNN.png.<uuid8>.part``），``glob.glob("*.part")``
    默认不匹配前导点文件，用它写「无残留」断言恒真。
    """
    return sorted(str(p.relative_to(task_dir)) for p in task_dir.rglob("*.part"))


def _seed_existing(task_dir: Path, rel: str = "visuals/img_0000.png") -> Path:
    """模拟目标位置上已有的上一轮成品，返回其路径。"""
    out = task_dir / rel
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(_PREV_IMAGE)
    return out


def _half_write_then_raise(self, data):  # noqa: ANN001
    Path(self).parent.mkdir(parents=True, exist_ok=True)
    with open(self, "wb") as fh:
        fh.write(data[:8])  # 半写
    raise OSError("disk full")


def _data_uri(data: bytes, mime: str = "image/png") -> str:
    return f"data:{mime};base64," + base64.b64encode(data).decode()


def _http_ok(monkeypatch, content: bytes) -> None:
    async def _fake_download(url, **k):
        return content

    monkeypatch.setattr(ai_image_mod, "safe_download", _fake_download)


def _case_source(branch: str, content: bytes = _FRESH_IMAGE) -> str:
    return "http://cdn/x.png" if branch == "http" else _data_uri(content)


def test_part_residue_scanner_sees_dotfiles(tmp_path):
    """扫描器自检：带前导点的 .part 必须被「无残留」断言看见（防退回 glob.glob 后恒真）。"""
    _seed_existing(tmp_path)
    (tmp_path / "visuals" / ".img_0000.png.deadbeef.part").write_bytes(b"x")
    assert _part_residue(tmp_path) == ["visuals/.img_0000.png.deadbeef.part"]


@pytest.mark.asyncio
async def test_localize_data_uri(tmp_path):
    """seedream b64_json 形态（data:image/png;base64,...）直接解码落盘。"""
    png_bytes = b"\x89PNG" + b"1" * 600
    uri = "data:image/png;base64," + base64.b64encode(png_bytes).decode()
    rel = await _localize_image(uri, _frame(3), tmp_path)
    assert rel == "visuals/img_0003.png"
    assert (tmp_path / rel).read_bytes() == png_bytes
    assert _part_residue(tmp_path) == []


@pytest.mark.asyncio
async def test_localize_http_success(tmp_path):
    content = b"\xff\xd8\xff" + b"2" * 600

    async def _fake_download(url, **k):
        return content

    with patch.object(ai_image_mod, "safe_download", _fake_download):
        rel = await _localize_image("http://cdn/x.jpg", _frame(0), tmp_path)
    assert rel == "visuals/img_0000.png"
    assert (tmp_path / rel).read_bytes() == content
    assert _part_residue(tmp_path) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["download_raises", "content_too_small"])
async def test_localize_http_all_failures_keep_existing_file(tmp_path, monkeypatch, failure):
    """A1 ①：目标位置已有上一轮成品时，本次下载全部失败 → 返回 None 且既有成品逐字节保留。"""
    out = _seed_existing(tmp_path)

    async def _raise(url, **k):
        raise OSError("cdn down")

    async def _tiny(url, **k):
        return b"tiny"

    monkeypatch.setattr(ai_image_mod, "safe_download", _raise if failure == "download_raises" else _tiny)
    monkeypatch.setattr(ai_image_mod, "_LOCALIZE_RETRY_DELAYS", [0, 0])

    rel = await _localize_image("http://cdn/x.png", _frame(0), tmp_path)

    assert rel is None
    assert out.read_bytes() == _PREV_IMAGE, "失败清理不得删除目标位置上的既有素材"
    assert _part_residue(tmp_path) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["invalid_base64", "disk_full"])
async def test_localize_data_uri_failure_keeps_existing_file(tmp_path, monkeypatch, failure):
    """A1 ②：data-uri 分支失败且目标已有成品 → None、成品逐字节保留、无 .part 残留。

    invalid_base64：一个字节都没写就在实参求值阶段抛错（错误填充 → binascii.Error）；
    disk_full：半写后抛错。
    """
    out = _seed_existing(tmp_path)
    uri = "data:image/png;base64,abc"
    if failure == "disk_full":
        uri = _data_uri(_FRESH_IMAGE)
        monkeypatch.setattr(Path, "write_bytes", _half_write_then_raise)

    rel = await _localize_image(uri, _frame(0), tmp_path)

    assert rel is None
    assert out.read_bytes() == _PREV_IMAGE, "失败清理不得删除目标位置上的既有素材"
    assert _part_residue(tmp_path) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("preexisting", [False, True], ids=["target_absent", "target_preexisting"])
async def test_localize_http_write_failure_never_touches_existing_file(tmp_path, monkeypatch, preexisting):
    """http(s) 写盘异常（半写后抛错、重试全失败）→ 返回 None、不留半写残片（OCR R1）。

    A1 ④：目标原本不存在 → 失败后仍不存在；原本存在 → 逐字节保留。
    """
    out = tmp_path / "visuals" / "img_0000.png"
    if preexisting:
        _seed_existing(tmp_path)

    _http_ok(monkeypatch, b"\xff\xd8\xff" + b"2" * 600)
    monkeypatch.setattr(ai_image_mod, "_LOCALIZE_RETRY_DELAYS", [0, 0])
    monkeypatch.setattr(Path, "write_bytes", _half_write_then_raise)

    rel = await _localize_image("http://cdn/x.jpg", _frame(0), tmp_path)

    assert rel is None
    if preexisting:
        assert out.read_bytes() == _PREV_IMAGE, "半写清理不得删除目标位置上的既有素材"
    else:
        assert not out.exists(), "http(s) 半写残片须删除"
    assert _part_residue(tmp_path) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("branch", ["http", "data_uri"])
async def test_localize_success_replaces_existing_file(tmp_path, monkeypatch, branch):
    """A1 ③（守卫非 RED：旧实现也过）：正常路径下既有成品被新内容替换、返回值等于 rel、无 .part 残留。"""
    out = _seed_existing(tmp_path)
    _http_ok(monkeypatch, _FRESH_IMAGE)

    rel = await _localize_image(_case_source(branch), _frame(0), tmp_path)

    assert rel == "visuals/img_0000.png"
    assert out.read_bytes() == _FRESH_IMAGE
    assert _part_residue(tmp_path) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("branch", "asset_tag", "mime", "expected_rel", "tmp_name_pattern"),
    [
        ("http", None, "image/png", "visuals/img_0000.png", r"\.img_0000\.png\.[0-9a-f]{8}\.part"),
        ("data_uri", None, "image/png", "visuals/img_0000.png", r"\.img_0000\.png\.[0-9a-f]{8}\.part"),
        ("data_uri", None, "image/jpeg", "visuals/img_0000.jpg", r"\.img_0000\.jpg\.[0-9a-f]{8}\.part"),
        ("http", "1733123456789", "image/png", "visuals/img_0000_1733123456789.png", r"\.img_0000_1733123456789\.png\.[0-9a-f]{8}\.part"),
    ],
)
async def test_localize_writes_via_part_file_then_replace(tmp_path, monkeypatch, branch, asset_tag, mime, expected_rel, tmp_name_pattern):
    """写入协议：只写同目录临时文件 ``.<正式名>.<uuid8>.part``，成功才 replace 到目标。

    前导点 + 唯一后缀对齐上传段约定；带前导点故不命中 ``_cleanup_regen_orphans`` 的 ``img_NNNN_*`` 通配
    （``img_0000_<tag>.png.part`` 这种不带点的名字会被当成孤儿删掉）。
    """
    _http_ok(monkeypatch, _FRESH_IMAGE)
    written: list[Path] = []
    replaced: list[tuple[Path, Path]] = []
    real_write_bytes, real_replace = Path.write_bytes, Path.replace

    def _spy_write(self, data):  # noqa: ANN001
        written.append(Path(self))
        return real_write_bytes(self, data)

    def _spy_replace(self, target):  # noqa: ANN001
        replaced.append((Path(self), Path(target)))
        return real_replace(self, target)

    monkeypatch.setattr(Path, "write_bytes", _spy_write)
    monkeypatch.setattr(Path, "replace", _spy_replace)
    url = "http://cdn/x.png" if branch == "http" else _data_uri(_FRESH_IMAGE, mime)

    rel = await _localize_image(url, _frame(0), tmp_path, asset_tag=asset_tag)

    assert rel == expected_rel
    out = tmp_path / expected_rel
    assert out.read_bytes() == _FRESH_IMAGE
    assert len(written) == 1, "只允许一次写入，且落在临时文件上"
    tmp = written[0]
    assert tmp != out and tmp.parent == out.parent, "临时文件必须与目标同目录（replace 才是原子的）"
    assert re.fullmatch(tmp_name_pattern, tmp.name), tmp.name
    assert replaced == [(tmp, out)]
    assert _part_residue(tmp_path) == []


@pytest.mark.asyncio
async def test_localize_http_too_small_returns_none(tmp_path):
    async def _fake_download(url, **k):
        return b"tiny"

    with (
        patch.object(ai_image_mod, "safe_download", _fake_download),
        patch.object(ai_image_mod, "_LOCALIZE_RETRY_DELAYS", [0]),
    ):
        rel = await _localize_image("http://cdn/x.jpg", _frame(0), tmp_path)
    assert rel is None  # 保留远程 url，worker 下载兜底
    assert _part_residue(tmp_path) == []


@pytest.mark.asyncio
async def test_render_localizes_and_persists_via_on_frame_done(tmp_path):
    """render() 成功后：帧带 local_visual_path，且 on_frame_done 在其后调用（落盘依赖）。"""
    provider = MagicMock()
    provider.generate_image = AsyncMock(return_value=ImageRef(url="http://cdn/a.png", width=1080, height=1920, source="t"))
    src = AIImageVisualSource(provider)
    sb = Storyboard(
        title="t",
        config=StoryboardConfig(video_type="ai_image", width=1080, height=1920),
        frames=[_frame(0), _frame(1)],
    )
    done: list[int] = []

    async def on_done(i):
        done.append(i)

    with patch.object(ai_image_mod, "_localize_image", new_callable=AsyncMock) as m_loc:

        async def _fake(url, frame, td):
            (tmp_path / "visuals").mkdir(exist_ok=True)
            rel = f"visuals/img_{frame.index:04d}.png"
            (tmp_path / rel).write_bytes(b"img")
            return rel

        m_loc.side_effect = _fake
        await src.render(sb, on_frame_done=on_done, task_dir=tmp_path)

    assert sb.frames[0].local_visual_path == "visuals/img_0000.png"
    assert sb.frames[1].local_visual_path == "visuals/img_0001.png"
    assert done == [0, 1]


@pytest.mark.asyncio
async def test_render_failed_frame_stays_none_no_reuse(tmp_path):
    """BUG 1-B：失败帧不再复用上帧画面->visual_url 留 None、无 local_visual_path。

    注意覆盖率闸：MIN_COVERAGE=0.6，3 帧 1 败 -> 2/3 通过（>60%）-> 不触发 coverage guard。
    """
    provider = MagicMock()
    calls = {"n": 0}

    async def gen(prompt, *, size, reference_image_paths=None):
        calls["n"] += 1
        if calls["n"] <= 2:
            return ImageRef(url=f"http://cdn/{calls['n']}.png", width=1080, height=1920, source="t")
        raise RuntimeError("boom")  # 帧2两次都失败 -> 留 None（BUG 1-B：不再复用帧1）

    provider.generate_image = gen
    src = AIImageVisualSource(provider)
    sb = Storyboard(
        title="t",
        config=StoryboardConfig(video_type="ai_image", width=1080, height=1920),
        frames=[_frame(0), _frame(1), _frame(2)],
    )

    async def _fake(url, frame, td):
        (tmp_path / "visuals").mkdir(exist_ok=True)
        rel = f"visuals/img_{frame.index:04d}.png"
        (tmp_path / rel).write_bytes(b"img")
        return rel

    with patch.object(ai_image_mod, "_localize_image", side_effect=_fake):
        await src.render(sb, task_dir=tmp_path)

    assert sb.frames[2].visual_url is None, "BUG 1-B：失败帧不再复用上帧图，留 None"
    assert sb.frames[2].visual_type != "image_reuse", "不再产生 image_reuse 标记"
    assert not hasattr(sb.frames[2], "local_visual_path") or sb.frames[2].local_visual_path is None, "失败帧无本地文件"
