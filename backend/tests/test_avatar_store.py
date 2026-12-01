"""私有头像：AvatarStore（文件层）、AvatarService（DB 与文件的补偿编排）、set_avatar 的 CAS（计划 Task 3）。

图片一律在内存里用 Pillow 生成；仓储与服务走真实 SQLite；并发替换用 SQLAlchemy 的
``before_cursor_execute`` 在条件 UPDATE 之前确定性地注入（不靠线程竞速）。
"""

from __future__ import annotations

import io
import logging
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
import sqlalchemy as sa
from PIL import Image
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.datastructures import Headers, UploadFile

from app.gateway.auth.avatar import (
    AVATAR_MAX_BYTES,
    AvatarInvalidError,
    AvatarService,
    AvatarStore,
    AvatarTooLargeError,
    AvatarUnsupportedTypeError,
    avatar_version,
)
from app.gateway.auth.local_provider import LocalAuthProvider
from app.gateway.auth.models import User
from app.gateway.auth.repositories.base import AvatarWriteConflictError, UserNotFoundError
from app.gateway.auth.repositories.sqlite import SQLiteUserRepository
from deerflow.config.paths import Paths
from deerflow.persistence.bootstrap import bootstrap_schema

KEY_RE = re.compile(r"[0-9a-f]{32}\.png")


# ── 构造图片与上传对象 ────────────────────────────────────────────────


def _image_bytes(fmt: str, size: tuple[int, int] = (64, 64), mode: str = "RGB", color=(200, 30, 30), **save_kw) -> bytes:
    buf = io.BytesIO()
    Image.new(mode, size, color).save(buf, format=fmt, **save_kw)
    return buf.getvalue()


def _upload(data: bytes, filename: str | None = "avatar.png", content_type: str = "image/png") -> UploadFile:
    return UploadFile(file=io.BytesIO(data), size=len(data), filename=filename, headers=Headers({"content-type": content_type}))


def _open_stored(path: Path) -> Image.Image:
    img = Image.open(path)
    img.load()
    return img


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return Paths(base_dir=tmp_path / "deer-flow")


@pytest.fixture
def store(paths: Paths) -> AvatarStore:
    return AvatarStore(paths)


def _avatar_dir(paths: Paths, user_id: str) -> Path:
    return paths.user_dir(user_id) / "avatars"


def _files(paths: Paths, user_id: str) -> list[str]:
    directory = _avatar_dir(paths, user_id)
    return sorted(p.name for p in directory.iterdir()) if directory.exists() else []


# ── AvatarStore.write：格式、大小、像素 ───────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fmt", "filename", "content_type"),
    [
        ("JPEG", "a.jpg", "image/jpeg"),
        ("JPEG", "a.jpeg", "image/jpeg"),
        ("PNG", "a.png", "image/png"),
        ("WEBP", "a.webp", "image/webp"),
    ],
)
async def test_write_accepts_supported_formats_and_stores_png(store, paths, fmt, filename, content_type) -> None:
    user_id = str(uuid4())
    stored = await store.write(user_id, _upload(_image_bytes(fmt), filename, content_type))
    assert KEY_RE.fullmatch(stored.key)
    img = _open_stored(store.resolve(user_id, stored.key))
    assert img.format == "PNG"
    assert _files(paths, user_id) == [stored.key]


@pytest.mark.asyncio
async def test_write_accepts_exactly_two_mib_and_rejects_one_more_byte(store, paths) -> None:
    user_id = str(uuid4())
    base = _image_bytes("PNG")
    exact = base + b"\x00" * (AVATAR_MAX_BYTES - len(base))  # IEND 之后的尾随字节不影响解码
    assert len(exact) == AVATAR_MAX_BYTES == 2 * 1024 * 1024
    stored = await store.write(user_id, _upload(exact))
    assert KEY_RE.fullmatch(stored.key)

    with pytest.raises(AvatarTooLargeError):
        await store.write(user_id, _upload(exact + b"\x00"))
    assert _files(paths, user_id) == [stored.key], "超限上传不得留下任何文件（含临时文件）"


@pytest.mark.asyncio
async def test_write_streams_in_bounded_chunks_and_stops_reading_at_the_limit(store) -> None:
    reads: list[int | None] = []
    payload = io.BytesIO(b"\x89PNG" + b"\x00" * (5 * 1024 * 1024))

    class _SpyUpload(UploadFile):
        async def read(self, size: int = -1) -> bytes:  # type: ignore[override]
            reads.append(size)
            return await super().read(size)

    upload = _SpyUpload(file=payload, size=5 * 1024 * 1024, filename="big.png", headers=Headers({"content-type": "image/png"}))
    with pytest.raises(AvatarTooLargeError):
        await store.write(str(uuid4()), upload)
    assert all(isinstance(n, int) and 0 < n <= 256 * 1024 for n in reads), f"必须分块读取，不能整段读入内存: {reads[:5]}"
    assert payload.tell() <= AVATAR_MAX_BYTES + 256 * 1024, "超过上限后不应继续读完整个上传"


@pytest.mark.asyncio
async def test_write_rejects_empty_file_as_invalid(store) -> None:
    with pytest.raises(AvatarInvalidError):
        await store.write(str(uuid4()), _upload(b""))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data",
    [
        b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><script>alert(1)</script></svg>',
        b"this is just text pretending to be an avatar",
        b"\x00\x01\x02\x03" * 64,
    ],
    ids=["svg", "text", "binary-noise"],
)
async def test_write_rejects_non_images_even_when_named_png(store, paths, data) -> None:
    user_id = str(uuid4())
    with pytest.raises(AvatarUnsupportedTypeError):
        await store.write(user_id, _upload(data, "avatar.png", "image/png"))
    assert _files(paths, user_id) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["GIF", "BMP"])
async def test_write_rejects_valid_images_in_unsupported_formats(store, fmt) -> None:
    with pytest.raises(AvatarUnsupportedTypeError):
        await store.write(str(uuid4()), _upload(_image_bytes(fmt, mode="P" if fmt == "GIF" else "RGB", color=0 if fmt == "GIF" else (1, 2, 3)), f"a.{fmt.lower()}", f"image/{fmt.lower()}"))


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["PNG", "JPEG"])
async def test_write_rejects_truncated_images_as_invalid(store, paths, fmt) -> None:
    user_id = str(uuid4())
    full = _image_bytes(fmt, size=(300, 300))
    with pytest.raises(AvatarInvalidError):
        await store.write(user_id, _upload(full[: len(full) // 2], "cut", f"image/{fmt.lower()}"))
    assert _files(paths, user_id) == []


@pytest.mark.asyncio
async def test_write_accepts_a_real_multi_picture_mpo_jpeg_as_jpeg(store, paths, caplog) -> None:
    """手机导出的 MPO（多图容器 JPEG）：Pillow 在只允许 JPEG/PNG/WEBP 的受限打开下仍报 ``MPO``，
    ``_FORMAT_ALIASES`` 把它按 JPEG 放行——只取第一帧、重编码为无元数据 PNG。（OCR 曾断言这条别名分支走不到；此用例钉住事实。）"""
    first, second = Image.new("RGB", (96, 64), (200, 40, 40)), Image.new("RGB", (96, 64), (40, 40, 200))
    buf = io.BytesIO()
    first.save(buf, format="MPO", save_all=True, append_images=[second])
    data = buf.getvalue()
    with Image.open(io.BytesIO(data)) as probe:
        assert (probe.format, getattr(probe, "n_frames", 1)) == ("MPO", 2), "前提：这确实是一个两帧的 MPO，而不是普通 JPEG"

    user_id = str(uuid4())
    with caplog.at_level(logging.WARNING):
        stored = await store.write(user_id, _upload(data, "phone.jpg", "image/jpeg"))

    out = _open_stored(store.resolve(user_id, stored.key))
    assert (out.format, out.size) == ("PNG", (96, 64))
    red, _green, blue = out.convert("RGB").getpixel((0, 0))
    assert red > 150 and blue < 100, "取的是第一帧（红），不是第二帧（蓝）"
    assert _files(paths, user_id) == [stored.key]
    assert not [r for r in caplog.records if "differs" in r.getMessage()], "声明 image/jpeg 与真实格式（按 JPEG 计）一致，不应报“声明与真实格式不符”"


@pytest.mark.asyncio
async def test_a_failed_disk_write_is_a_server_error_not_a_corrupt_image(store, paths, monkeypatch) -> None:
    """磁盘满/目录只读发生在 ``save``，与图片本身无关：必须作为 ``OSError`` 冒出去（路由层按 500 处理），
    不能被误报成 ``AvatarInvalidError``（422 “image is corrupt”）而让用户反复重传同一张好图。"""
    full_disk = OSError(28, "No space left on device")
    upload = _upload(_image_bytes("PNG"), "ok.png", "image/png")  # 先把输入造好：补丁只能打在被测代码的 save 上，不能打在造数据的 save 上

    def failing_save(self, fp, format=None, **params):  # noqa: A002 — mirrors Pillow's signature
        raise full_disk

    monkeypatch.setattr(Image.Image, "save", failing_save)
    user_id = str(uuid4())

    with pytest.raises(OSError) as raised:
        await store.write(user_id, upload)

    assert raised.value is full_disk
    assert not isinstance(raised.value, AvatarInvalidError)
    assert _files(paths, user_id) == [], "失败后临时文件仍被清理"


@pytest.mark.asyncio
async def test_a_genuinely_corrupt_image_is_still_invalid_after_the_decode_save_split(store, paths) -> None:
    """拆分解码与落盘两段捕获后，真正损坏的图片仍是 422：回归防护。"""
    user_id = str(uuid4())
    data = _image_bytes("PNG", size=(120, 120))
    with pytest.raises(AvatarInvalidError):
        await store.write(user_id, _upload(data[: len(data) // 2], "cut.png", "image/png"))
    assert _files(paths, user_id) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("size", "accepted"), [((4096, 10), True), ((10, 4096), True), ((4097, 10), False), ((10, 4097), False), ((4000, 4001), False)])
async def test_write_enforces_pixel_limits(store, size, accepted) -> None:
    """单边 ≤ 4096 且总像素 ≤ 16MP；先看头部尺寸，超限不解码。"""
    data = _image_bytes("PNG", size=size)
    if accepted:
        assert KEY_RE.fullmatch((await store.write(str(uuid4()), _upload(data))).key)
    else:
        with pytest.raises(AvatarInvalidError):
            await store.write(str(uuid4()), _upload(data))


# ── 扩展名 / MIME 只是辅助 ────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "content_type"),
    [("photo.png", "image/png"), (None, "application/octet-stream"), ("avatar", "image/jpeg"), ("evil.gif", "image/gif")],
    ids=["ext-mismatch", "no-filename", "no-extension", "wrong-ext-and-mime"],
)
async def test_write_trusts_real_format_over_extension_and_warns(store, caplog, filename, content_type) -> None:
    data = _image_bytes("JPEG")  # 真实格式 JPEG
    with caplog.at_level(logging.WARNING, logger="app.gateway.auth.avatar"):
        stored = await store.write(str(uuid4()), _upload(data, filename, content_type))
    assert KEY_RE.fullmatch(stored.key)
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings, "扩展名缺失或与真实格式不符时必须记 warning（Q8）"
    assert not any("photo.png" in m or "evil.gif" in m for m in warnings), "日志不得带原始文件名"


@pytest.mark.asyncio
async def test_write_matching_extension_does_not_warn(store, caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="app.gateway.auth.avatar"):
        await store.write(str(uuid4()), _upload(_image_bytes("JPEG"), "me.JPG", "image/jpeg"))
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.asyncio
@pytest.mark.parametrize("filename", ["../../etc/evil.png", "..\\..\\evil.png", "/abs/evil.png", "a/b/c.png", "evil\n.png"])
async def test_write_never_uses_the_client_filename_for_storage(store, paths, tmp_path, filename) -> None:
    user_id = str(uuid4())
    stored = await store.write(user_id, _upload(_image_bytes("PNG"), filename))
    assert KEY_RE.fullmatch(stored.key)
    assert _files(paths, user_id) == [stored.key]
    created = {p.name for p in tmp_path.rglob("*") if p.is_file()}
    assert created == {stored.key}, f"除头像文件外不得写出任何东西: {created}"


# ── 重编码：EXIF / 模式 / 尺寸 / 元数据 ───────────────────────────────


@pytest.mark.asyncio
async def test_write_applies_exif_orientation(store) -> None:
    exif = Image.Exif()
    exif[0x0112] = 6  # 需顺时针旋转 90°
    user_id = str(uuid4())
    stored = await store.write(user_id, _upload(_image_bytes("JPEG", size=(200, 100), exif=exif), "r.jpg", "image/jpeg"))
    assert _open_stored(store.resolve(user_id, stored.key)).size == (100, 200)


@pytest.mark.asyncio
async def test_write_keeps_alpha_and_normalizes_other_modes(store) -> None:
    user_id = str(uuid4())

    async def stored_mode(data: bytes, name: str, ctype: str) -> str:
        stored = await store.write(user_id, _upload(data, name, ctype))
        return _open_stored(store.resolve(user_id, stored.key)).mode

    assert await stored_mode(_image_bytes("PNG", mode="RGBA", color=(1, 2, 3, 0)), "a.png", "image/png") == "RGBA"
    assert await stored_mode(_image_bytes("WEBP", mode="RGBA", color=(1, 2, 3, 128)), "a.webp", "image/webp") == "RGBA"
    palette = Image.new("P", (16, 16), 0)
    palette.putpalette([255, 0, 0] + [0] * 765)
    buf = io.BytesIO()
    palette.save(buf, format="PNG", transparency=0)
    assert await stored_mode(buf.getvalue(), "p.png", "image/png") == "RGBA"  # 调色板 + 透明 → RGBA
    assert await stored_mode(_image_bytes("PNG", mode="L", color=128), "g.png", "image/png") == "RGB"
    assert await stored_mode(_image_bytes("JPEG", mode="CMYK", color=(0, 0, 0, 0)), "c.jpg", "image/jpeg") == "RGB"  # PNG 不支持 CMYK


@pytest.mark.asyncio
@pytest.mark.parametrize(("size", "expected"), [((2000, 1000), (512, 256)), ((1000, 2000), (256, 512)), ((513, 513), (512, 512)), ((100, 50), (100, 50)), ((512, 512), (512, 512))])
async def test_write_downscales_to_512_longest_side_but_never_upscales(store, size, expected) -> None:
    user_id = str(uuid4())
    stored = await store.write(user_id, _upload(_image_bytes("PNG", size=size)))
    assert _open_stored(store.resolve(user_id, stored.key)).size == expected


@pytest.mark.asyncio
async def test_write_strips_metadata(store) -> None:
    """EXIF 与 ICC 都不得带进存储的 PNG（PNG 写出器会把 ``info['icc_profile']`` 原样写成 iCCP，所以光不传 exif 不够）。"""
    exif = Image.Exif()
    exif[0x010F] = "SecretCameraMaker"
    exif[0x0112] = 1
    icc = b"SecretIccProfileBytes" * 8
    user_id = str(uuid4())
    source = _image_bytes("JPEG", exif=exif, icc_profile=icc)
    assert icc in source and Image.open(io.BytesIO(source)).info.get("icc_profile") == icc  # 前提：输入确实带着
    stored = await store.write(user_id, _upload(source, "m.jpg", "image/jpeg"))
    path = store.resolve(user_id, stored.key)
    img = _open_stored(path)
    assert not img.getexif()
    assert "exif" not in img.info and "icc_profile" not in img.info and "dpi" not in img.info
    raw = path.read_bytes()
    assert b"SecretCameraMaker" not in raw and b"iCCP" not in raw


# ── resolve / delete ──────────────────────────────────────────────────


def test_resolve_returns_path_inside_the_users_avatar_dir(store, paths) -> None:
    user_id = str(uuid4())
    key = uuid4().hex + ".png"
    assert store.resolve(user_id, key) == _avatar_dir(paths, user_id) / key


@pytest.mark.parametrize(
    "bad_key",
    [
        "",
        "../" + "a" * 32 + ".png",
        "..\\" + "a" * 32 + ".png",
        "/etc/passwd",
        "a/" + "b" * 32 + ".png",
        "a" * 32,  # 缺扩展名
        "a" * 32 + ".jpg",
        "a" * 31 + ".png",  # 长度不对
        "A" * 32 + ".png",  # 大写 hex
        "g" * 32 + ".png",  # 非 hex
        "a" * 32 + ".png.png",
        "a" * 32 + ".png\n",  # `$` 会放过结尾换行，必须 fullmatch
        "a" * 32 + ".png\x00",
    ],
)
def test_resolve_and_delete_reject_malformed_keys(store, bad_key) -> None:
    with pytest.raises(ValueError):
        store.resolve(str(uuid4()), bad_key)


def test_resolve_rejects_unsafe_user_ids(store) -> None:
    with pytest.raises(ValueError):
        store.resolve("../other", uuid4().hex + ".png")


@pytest.mark.asyncio
async def test_delete_is_idempotent_and_ignores_none(store, paths) -> None:
    user_id = str(uuid4())
    stored = await store.write(user_id, _upload(_image_bytes("PNG")))
    await store.delete(user_id, None)
    assert _files(paths, user_id) == [stored.key]
    await store.delete(user_id, stored.key)
    assert _files(paths, user_id) == []
    await store.delete(user_id, stored.key)  # 重复删除不报错


@pytest.mark.asyncio
async def test_delete_rejects_malformed_keys_instead_of_unlinking_arbitrary_paths(store, tmp_path) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    with pytest.raises(ValueError):
        await store.delete(str(uuid4()), "../../victim.txt")
    assert victim.exists()


def test_avatar_version_is_the_key_without_extension() -> None:
    key = uuid4().hex + ".png"
    assert avatar_version(key) == key[: -len(".png")]
    assert re.fullmatch(r"[0-9a-f]{32}", avatar_version(key))


# ── 仓储：set_avatar（CAS）与服务补偿 ─────────────────────────────────


@pytest_asyncio.fixture
async def env(tmp_path: Path):
    db_path = tmp_path / "users.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    await bootstrap_schema(engine, backend="sqlite")
    repo = SQLiteUserRepository(async_sessionmaker(engine, expire_on_commit=False))
    provider = LocalAuthProvider(repo)
    paths = Paths(base_dir=tmp_path / "deer-flow")
    store = AvatarStore(paths)
    user = await repo.create_user(User(email="owner@example.com", password_hash="hash"))
    yield SimpleNamespace(engine=engine, repo=repo, provider=provider, paths=paths, store=store, service=AvatarService(store, provider), user=user, uid=str(user.id), db_path=db_path)
    await engine.dispose()


def _key() -> str:
    return uuid4().hex + ".png"


async def _db_avatar(env) -> str | None:
    async with env.engine.connect() as conn:
        return (await conn.execute(sa.text("SELECT avatar_url FROM users WHERE id = :id"), {"id": env.uid})).scalar()


def _raw_set_avatar(env, key: str | None) -> None:
    raw = sqlite3.connect(env.db_path)
    try:
        raw.execute("UPDATE users SET avatar_url = ? WHERE id = ?", (key, env.uid))
        raw.commit()
    finally:
        raw.close()


def _before_conditional_update(env, hook) -> None:
    """在每条 ``UPDATE users SET avatar_url`` 真正执行之前触发 hook（确定性地插入「并发」写入）。"""

    def _listener(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        if statement.lstrip().upper().startswith("UPDATE USERS SET AVATAR_URL"):
            hook()

    event.listen(env.engine.sync_engine, "before_cursor_execute", _listener)
    env.listener = _listener


@pytest.mark.asyncio
async def test_set_avatar_round_trip_reports_the_overwritten_key(env) -> None:
    first, second = _key(), _key()
    user, old = await env.repo.set_avatar(env.uid, first)
    assert (user.avatar_url, old) == (first, None)
    user, old = await env.repo.set_avatar(env.uid, second)
    assert (user.avatar_url, old) == (second, first)
    user, old = await env.repo.set_avatar(env.uid, None)
    assert (user.avatar_url, old) == (None, second)
    user, old = await env.repo.set_avatar(env.uid, None)  # 已无头像：幂等
    assert (user.avatar_url, old) == (None, None)
    assert await _db_avatar(env) is None


@pytest.mark.asyncio
async def test_set_avatar_unknown_user_raises_user_not_found(env) -> None:
    with pytest.raises(UserNotFoundError):
        await env.repo.set_avatar(str(uuid4()), _key())


@pytest.mark.asyncio
async def test_set_avatar_touches_only_the_avatar_column(env) -> None:
    async def row():
        async with env.engine.connect() as conn:
            return dict((await conn.execute(sa.text("SELECT * FROM users WHERE id = :id"), {"id": env.uid})).mappings().one())

    before = await row()
    await env.repo.set_avatar(env.uid, _key())
    after = await row()
    assert {k for k in before if before[k] != after[k]} == {"avatar_url"}


@pytest.mark.asyncio
async def test_set_avatar_cas_retries_and_returns_the_key_that_was_really_overwritten(env) -> None:
    """读旧值之后、条件 UPDATE 之前，别人把头像换成了 rival：第一次 CAS 命中 0 行，重读后覆盖的正是 rival。"""
    rival, mine = _key(), _key()
    fired: list[bool] = []

    def inject() -> None:
        if not fired:
            fired.append(True)
            _raw_set_avatar(env, rival)

    _before_conditional_update(env, inject)
    try:
        user, old = await env.repo.set_avatar(env.uid, mine)
    finally:
        event.remove(env.engine.sync_engine, "before_cursor_execute", env.listener)
    assert fired
    assert old == rival, "返回的旧 key 必须是被这次写入真正覆盖的那个，而不是读到的陈旧值（None）"
    assert user.avatar_url == mine and await _db_avatar(env) == mine


@pytest.mark.asyncio
async def test_set_avatar_gives_up_after_three_cas_failures(env) -> None:
    attempts: list[int] = []

    def inject() -> None:  # 每一次尝试前都有人抢先替换
        attempts.append(1)
        _raw_set_avatar(env, _key())

    _before_conditional_update(env, inject)
    try:
        with pytest.raises(AvatarWriteConflictError):
            await env.repo.set_avatar(env.uid, _key())
    finally:
        event.remove(env.engine.sync_engine, "before_cursor_execute", env.listener)
    assert len(attempts) == 3


# ── AvatarService ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_upload_success_keeps_new_file_and_deletes_the_replaced_one(env) -> None:
    first = await env.service.upload(env.uid, _upload(_image_bytes("PNG")))
    second = await env.service.upload(env.uid, _upload(_image_bytes("JPEG"), "b.jpg", "image/jpeg"))
    assert first.avatar_url != second.avatar_url
    assert _files(env.paths, env.uid) == [second.avatar_url]
    assert await _db_avatar(env) == second.avatar_url


@pytest.mark.asyncio
async def test_upload_db_failure_deletes_new_file_and_keeps_the_old_one(env, monkeypatch) -> None:
    first = await env.service.upload(env.uid, _upload(_image_bytes("PNG")))

    async def boom(*_a, **_k):
        raise RuntimeError("db down")

    monkeypatch.setattr(env.provider, "set_avatar", boom)
    with pytest.raises(RuntimeError):
        await env.service.upload(env.uid, _upload(_image_bytes("PNG")))
    assert _files(env.paths, env.uid) == [first.avatar_url], "失败后只剩旧头像文件，新文件必须被清掉"
    assert await _db_avatar(env) == first.avatar_url


@pytest.mark.asyncio
async def test_upload_for_unknown_user_leaves_no_file(env) -> None:
    ghost = str(uuid4())
    with pytest.raises(UserNotFoundError):
        await env.service.upload(ghost, _upload(_image_bytes("PNG")))
    assert _files(env.paths, ghost) == []


@pytest.mark.asyncio
async def test_upload_rejected_image_never_touches_db_or_old_file(env) -> None:
    first = await env.service.upload(env.uid, _upload(_image_bytes("PNG")))
    with pytest.raises(AvatarUnsupportedTypeError):
        await env.service.upload(env.uid, _upload(b"<svg/>", "x.png"))
    assert _files(env.paths, env.uid) == [first.avatar_url]
    assert await _db_avatar(env) == first.avatar_url


@pytest.mark.asyncio
async def test_remove_commits_the_db_before_deleting_the_file(env, monkeypatch) -> None:
    first = await env.service.upload(env.uid, _upload(_image_bytes("PNG")))
    seen: dict[str, object] = {}
    real_delete = env.store.delete

    async def spying_delete(user_id: str, key: str | None) -> None:
        raw = sqlite3.connect(env.db_path)
        try:
            seen["db_at_delete"] = raw.execute("SELECT avatar_url FROM users WHERE id = ?", (env.uid,)).fetchone()[0]
        finally:
            raw.close()
        seen["file_existed"] = env.store.resolve(user_id, key).exists()
        await real_delete(user_id, key)

    monkeypatch.setattr(env.store, "delete", spying_delete)
    user = await env.service.remove(env.uid)
    assert user.avatar_url is None
    assert seen == {"db_at_delete": None, "file_existed": True}, "必须先提交 NULL，再删文件"
    assert _files(env.paths, env.uid) == []
    assert first.avatar_url not in _files(env.paths, env.uid)


@pytest.mark.asyncio
async def test_remove_without_avatar_is_idempotent(env) -> None:
    user = await env.service.remove(env.uid)
    assert user.avatar_url is None
    assert (await env.service.remove(env.uid)).avatar_url is None


@pytest.mark.asyncio
async def test_remove_survives_a_missing_file(env) -> None:
    key = _key()
    await env.repo.set_avatar(env.uid, key)  # DB 有引用，磁盘上没有文件
    assert (await env.service.remove(env.uid)).avatar_url is None


@pytest.mark.asyncio
async def test_failed_file_delete_after_commit_only_warns(env, monkeypatch, caplog) -> None:
    await env.service.upload(env.uid, _upload(_image_bytes("PNG")))

    async def cannot_delete(*_a, **_k):
        raise PermissionError("read-only volume")

    monkeypatch.setattr(env.store, "delete", cannot_delete)
    with caplog.at_level(logging.WARNING, logger="app.gateway.auth.avatar"):
        replaced = await env.service.upload(env.uid, _upload(_image_bytes("PNG")))
    assert replaced.avatar_url == await _db_avatar(env), "新 URL 不受旧文件删除失败影响"
    assert any("orphan" in r.getMessage().lower() or "delete" in r.getMessage().lower() for r in caplog.records if r.levelno == logging.WARNING)


@pytest.mark.asyncio
async def test_concurrent_self_and_admin_uploads_leave_no_orphans(env) -> None:
    """「本人上传 A」读到旧值 None 之后、条件 UPDATE 之前，「管理员代传 B」已提交：最终库指向 A，B 的文件被删，无孤儿。"""
    admin_key = _key()
    admin_file = env.store.resolve(env.uid, admin_key)
    admin_file.parent.mkdir(parents=True, exist_ok=True)
    admin_file.write_bytes(_image_bytes("PNG"))  # 管理员那次上传已落盘
    fired: list[bool] = []

    def inject() -> None:
        if not fired:
            fired.append(True)
            _raw_set_avatar(env, admin_key)  # 管理员的 set_avatar 抢先提交

    _before_conditional_update(env, inject)
    try:
        mine = await env.service.upload(env.uid, _upload(_image_bytes("PNG")))
    finally:
        event.remove(env.engine.sync_engine, "before_cursor_execute", env.listener)

    assert fired
    assert await _db_avatar(env) == mine.avatar_url
    assert _files(env.paths, env.uid) == [mine.avatar_url], "DB 引用的文件存在，被替换的文件已删，没有孤儿"


@pytest.mark.asyncio
async def test_three_cas_failures_delete_the_new_file_and_surface_the_error(env) -> None:
    def inject() -> None:
        _raw_set_avatar(env, _key())

    _before_conditional_update(env, inject)
    try:
        with pytest.raises(AvatarWriteConflictError):
            await env.service.upload(env.uid, _upload(_image_bytes("PNG")))
    finally:
        event.remove(env.engine.sync_engine, "before_cursor_execute", env.listener)
    assert _files(env.paths, env.uid) == [], "放弃写入时新文件必须被清掉（注入的 key 本就没有文件）"
