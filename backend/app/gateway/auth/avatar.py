"""Private avatar storage: the file layer (``AvatarStore``) and the DB/file compensation (``AvatarService``).

Plan: docs/plans/2026-11-28-user-account-system-plan.md Task 3 (Q8, Q9, Q22; section 4.3).

- The real format wins: Pillow decides (JPEG/PNG/WEBP only). Extension and MIME are advisory — a
  mismatch or a missing extension is accepted with a warning, so a phone upload without an
  extension is not turned away.
- Every accepted upload is decoded, EXIF-rotated, shrunk to <= 512px on the longest side and
  re-encoded as a metadata-free PNG under a random name. The client filename never reaches the
  filesystem or the logs.
- Files live in ``<base_dir>/users/<user-id>/avatars/`` on the persistent data volume; the DB keeps
  only the ``<32hex>.png`` key. Reads always go through an authenticated route.
- Order of operations (section 4.3): write the new file -> ``set_avatar`` CAS commit -> delete the
  file that commit really overwrote. Nothing is deleted before the DB commit, and a failed delete
  only leaves an unreachable orphan plus a warning.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from PIL import Image, ImageOps, UnidentifiedImageError
from starlette.datastructures import UploadFile

from deerflow.config.paths import Paths, get_paths

if TYPE_CHECKING:
    from app.gateway.auth.local_provider import LocalAuthProvider
    from app.gateway.auth.models import User

logger = logging.getLogger(__name__)

AVATAR_MAX_BYTES = 2 * 1024 * 1024
AVATAR_MAX_EDGE = 512  # stored image: longest side
AVATAR_MAX_INPUT_EDGE = 4096  # accepted input: each side
AVATAR_MAX_INPUT_PIXELS = 16_000_000  # accepted input: total pixels (decode-bomb guard)
_CHUNK_BYTES = 64 * 1024

AVATAR_KEY_RE = re.compile(r"[0-9a-f]{32}\.png")
_KEY_SUFFIX = ".png"

# Decoders allowed to even try on untrusted bytes (no EPS/Ghostscript etc.). MPO is the multi-picture
# JPEG container many phones write; Pillow reports it as "MPO" and it is a JPEG for our purposes.
_OPEN_FORMATS = ("JPEG", "PNG", "WEBP")
_FORMAT_ALIASES = {"MPO": "JPEG"}
_EXTENSION_FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}
_MIME_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}


class AvatarError(Exception):
    """The upload was rejected. The HTTP layer maps the subclasses to 413 / 415 / 422."""


class AvatarTooLargeError(AvatarError):
    """More than ``AVATAR_MAX_BYTES`` were uploaded (413 ``avatar_too_large``)."""


class AvatarUnsupportedTypeError(AvatarError):
    """The bytes are not a JPEG/PNG/WEBP image — SVG, text, other formats (415 ``avatar_unsupported_type``)."""


class AvatarInvalidError(AvatarError):
    """Empty, corrupt or over the pixel limits (422 ``avatar_invalid``)."""


@dataclass(frozen=True)
class StoredAvatar:
    key: str  # ``<32hex>.png`` — the only thing the DB stores


def avatar_version(avatar_key: str) -> str:
    """The ``v`` query value of the avatar URL: the key without its extension (32 hex chars)."""
    return avatar_key.removesuffix(_KEY_SUFFIX)


def _unlink_quietly(*paths: Path) -> None:
    for path in paths:
        path.unlink(missing_ok=True)


def _reencode_to_png(src: Path, dest: Path) -> str:
    """Validate *src* and write the normalized PNG to *dest*; return the detected source format.

    Runs in a worker thread (decode/resize are CPU-bound). Header checks come first so an oversized
    image is rejected before any pixel is decoded.

    Only *reading* the upload can say "this image is bad". Writing the result is a separate step on
    purpose: a full disk or a read-only directory is the server's problem, so it surfaces as the
    ``OSError`` it is (a 500) instead of being reported as a corrupt upload (a 422) that would make the
    user retry the same perfectly good picture.
    """
    try:
        with Image.open(src, formats=list(_OPEN_FORMATS)) as opened:
            detected = _FORMAT_ALIASES.get(opened.format or "", opened.format)
            if detected not in _OPEN_FORMATS:
                raise AvatarUnsupportedTypeError(f"unsupported image format {opened.format!r}")
            width, height = opened.size
            if width > AVATAR_MAX_INPUT_EDGE or height > AVATAR_MAX_INPUT_EDGE or width * height > AVATAR_MAX_INPUT_PIXELS:
                raise AvatarInvalidError("image dimensions exceed the limit")
            opened.load()
            image = ImageOps.exif_transpose(opened)  # first frame only; applies EXIF orientation
            has_alpha = image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info)
            image = image.convert("RGBA" if has_alpha else "RGB")
            image.thumbnail((AVATAR_MAX_EDGE, AVATAR_MAX_EDGE), Image.Resampling.LANCZOS)  # shrinks only
            image.info = {}  # drop EXIF / ICC / dpi etc. — nothing from the original survives
    except AvatarError:
        raise
    except UnidentifiedImageError as exc:  # before OSError: it is a subclass
        raise AvatarUnsupportedTypeError("not a JPEG, PNG or WEBP image") from exc
    except (OSError, SyntaxError, ValueError, EOFError, Image.DecompressionBombError) as exc:
        raise AvatarInvalidError("image is corrupt or cannot be decoded") from exc
    image.save(dest, format="PNG", optimize=True)
    return detected


class AvatarStore:
    """Filesystem side of avatars. Knows nothing about the database."""

    def __init__(self, paths: Paths | None = None) -> None:
        self._paths = paths

    def _avatar_dir(self, user_id: str) -> Path:
        # ``user_dir`` validates the id (alphanumerics, ``-``, ``_``) before it touches a path.
        return (self._paths or get_paths()).user_dir(user_id) / "avatars"

    def resolve(self, user_id: str, avatar_key: str) -> Path:
        """Path of a stored avatar. Only the exact ``<32hex>.png`` form is accepted — no separators, no traversal."""
        if not AVATAR_KEY_RE.fullmatch(avatar_key):
            raise ValueError("malformed avatar key")
        return self._avatar_dir(user_id) / avatar_key

    async def write(self, user_id: str, file: UploadFile) -> StoredAvatar:
        """Stream *file* to disk, validate it and store the normalized PNG; return its key.

        Raises an ``AvatarError`` subclass for anything unacceptable. Temp files live next to the
        result (same filesystem, so the final rename is atomic) and are always cleaned up.
        """
        directory = self._avatar_dir(user_id)
        await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=True)
        token = uuid4().hex
        raw_path = directory / f".upload-{token}.tmp"
        out_path = directory / f".avatar-{token}.tmp"
        key = f"{uuid4().hex}{_KEY_SUFFIX}"
        try:
            await self._stream_upload(file, raw_path)
            detected = await asyncio.to_thread(_reencode_to_png, raw_path, out_path)
            self._warn_if_claim_differs(file, detected)
            await asyncio.to_thread(os.replace, out_path, directory / key)
        finally:
            _unlink_quietly(raw_path, out_path)
        return StoredAvatar(key=key)

    async def delete(self, user_id: str, avatar_key: str | None) -> None:
        """Remove a stored avatar; ``None`` and already-missing files are no-ops, malformed keys raise ``ValueError``."""
        if avatar_key is None:
            return
        path = self.resolve(user_id, avatar_key)  # validates first: never unlink an arbitrary path
        await asyncio.to_thread(path.unlink, missing_ok=True)

    @staticmethod
    async def _stream_upload(file: UploadFile, dest: Path) -> None:
        """Copy the upload to *dest* in bounded chunks, giving up as soon as it exceeds the limit."""
        total = 0
        handle = await asyncio.to_thread(dest.open, "wb")
        try:
            while True:
                chunk = await file.read(_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > AVATAR_MAX_BYTES:
                    raise AvatarTooLargeError(f"avatar exceeds {AVATAR_MAX_BYTES} bytes")
                await asyncio.to_thread(handle.write, chunk)
        finally:
            await asyncio.to_thread(handle.close)
        if total == 0:
            raise AvatarInvalidError("empty file")

    @staticmethod
    def _warn_if_claim_differs(file: UploadFile, detected: str) -> None:
        """Extension and MIME are only hints: log when they disagree with the real format, never the filename."""
        suffix = Path((file.filename or "").replace("\\", "/")).suffix.lower()
        claimed_by_extension = _EXTENSION_FORMATS.get(suffix)
        content_type = (file.content_type or "").lower()
        claimed_by_mime = _MIME_FORMATS.get(content_type)
        if claimed_by_extension != detected or (claimed_by_mime is not None and claimed_by_mime != detected):
            logger.warning("avatar upload: extension %r / content-type %r do not match the detected format %s; storing by the detected format", suffix, content_type, detected)


class AvatarService:
    """Keeps the DB reference and the files consistent (section 4.3). Routes call this, never the pieces."""

    def __init__(self, store: AvatarStore, provider: LocalAuthProvider) -> None:
        self._store = store
        self._provider = provider

    async def upload(self, user_id: str, file: UploadFile) -> User:
        """Store *file* as the user's avatar; the overwritten file goes away only after the DB commit."""
        stored = await self._store.write(user_id, file)
        try:
            user, replaced = await self._provider.set_avatar(user_id, stored.key)
        except Exception:
            # The commit did not happen: drop the new file, the old key and file stay untouched.
            # (Not BaseException: if we were cancelled the commit may have landed, and deleting
            # the new file would leave the DB pointing at nothing — an orphan is the safe side.)
            await self._discard(user_id, stored.key, why="DB update failed")
            raise
        if replaced and replaced != stored.key:
            await self._discard(user_id, replaced, why="replaced by a new upload")
        return user

    async def remove(self, user_id: str) -> User:
        """Clear the avatar: commit NULL first, then delete the file. Idempotent when there is none."""
        user, replaced = await self._provider.set_avatar(user_id, None)
        if replaced:
            await self._discard(user_id, replaced, why="avatar removed")
        return user

    async def _discard(self, user_id: str, key: str, *, why: str) -> None:
        try:
            await self._store.delete(user_id, key)
        except Exception:
            logger.warning("avatar file delete failed (%s); leaving an unreachable orphan: user=%s key=%s", why, user_id, key, exc_info=True)


def get_avatar_service() -> AvatarService:
    """FastAPI dependency: the avatar service wired to the shared local auth provider."""
    from app.gateway.deps import get_local_provider  # local import: deps pulls in the whole auth stack

    return AvatarService(AvatarStore(), get_local_provider())
