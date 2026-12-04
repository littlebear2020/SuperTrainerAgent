"""上传替换落操作专属文件并先落位再提交（2026-12-04 预览按轮次结案与任务级入口防护计划 Task 5 / P8 / D7 / D13）。

修前：上传替换写固定文件名 ``visuals/frame_NNN{ext}``，对「帧号与文件名一致」的那一帧上传时原地覆盖该文件——
拆帧后共享它的兄弟帧一并被换（backlog 126）；且先提交分镜、后 rename，rename 失败或进程在两步间退出会留下
悬空引用。

本文件钉住：目标文件名版本化（``visuals/frame_NNN_<uuid4 hex>{ext}``，``_local_path`` / ``dest`` / 响应 ``path``
三处同步）；临时文件先 rename 到 UUID 正式名、再锁内提交分镜；未应用（在途 409 / 分镜已删）或提交抛错 → 删除
本次正式文件再抛；旧文件一律保留（D7）；``frame_has_user_visual`` 对版本化路径仍判为用户素材。
"""

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient
from test_frame_upload import _make_app_with_mock

_VERSIONED = re.compile(r"^visuals/frame_000_[0-9a-f]{32}\.jpg$")
_NEW_BYTES = b"\xff\xd8\xff\xe0new_jpeg_upload"


def _sb(task_dir) -> dict:
    return json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))


def _write_sb(task_dir, data: dict) -> None:
    (task_dir / "storyboard.json").write_text(json.dumps(data), encoding="utf-8")


def _upload(client, index: int = 0, name: str = "new.jpg", data: bytes = _NEW_BYTES, mime: str = "image/jpeg"):
    return client.post(
        f"/api/video/tasks/vg_test123/frames/{index}/upload-visual",
        files={"file": (name, data, mime)},
    )


def test_upload_writes_versioned_file_keeps_sibling_and_old_file(tmp_path):
    """两帧共享旧上传文件：对帧 0 上传 → 帧 0 指向新版本化文件，兄弟帧路径与旧文件字节不变（D7）。"""
    app, task_dir = _make_app_with_mock(tmp_path)
    visuals = task_dir / "visuals"
    visuals.mkdir(exist_ok=True)
    old = visuals / "frame_000.jpg"
    old.write_bytes(b"OLD-SHARED")

    sb = _sb(task_dir)
    for idx in (0, 1):
        sb["frames"][idx]["local_visual_path"] = "visuals/frame_000.jpg"
        sb["frames"][idx]["visual_url"] = None
    _write_sb(task_dir, sb)

    resp = _upload(TestClient(app))

    assert resp.status_code == 200, resp.text
    path = resp.json()["path"]
    assert _VERSIONED.match(path), f"响应 path 须为版本化名：{path}"
    sb2 = _sb(task_dir)
    assert sb2["frames"][0]["local_visual_path"] == path, "目标帧指向新版本化文件"
    assert sb2["frames"][1]["local_visual_path"] == "visuals/frame_000.jpg", "兄弟帧引用不得被改写"
    assert old.read_bytes() == b"OLD-SHARED", "共享旧文件不得被覆盖"
    assert (task_dir / path).read_bytes() == _NEW_BYTES


def test_upload_409_on_locked_frame_deletes_versioned_file(tmp_path):
    """锁内复核发现在途重生（409）→ 本次正式文件被删除、分镜引用不动（无残留）。"""
    app, task_dir = _make_app_with_mock(tmp_path)
    sb = _sb(task_dir)
    sb["frames"][0]["regen_state"] = "running"
    sb["frames"][0]["regen_state_at"] = datetime.now(UTC).isoformat()  # 新鲜 running，不是 >10min 的失效态
    _write_sb(task_dir, sb)

    resp = _upload(TestClient(app))

    assert resp.status_code == 409, resp.text
    assert not list((task_dir / "visuals").glob("frame_000_*")), "回滚须删除本次正式文件"
    sb2 = _sb(task_dir)
    assert sb2["frames"][0].get("local_visual_path") in (None, ""), "在途 409 不得提交引用"


def test_rename_failure_leaves_storyboard_unchanged_and_no_residue(tmp_path, monkeypatch):
    """rename 到正式名失败 → 分镜不改、无残留（D13：先落位再提交）。"""
    app, task_dir = _make_app_with_mock(tmp_path)
    before = (task_dir / "storyboard.json").read_text(encoding="utf-8")

    real_replace = Path.replace

    def _fail_final(self, target):  # noqa: ANN001
        if Path(target).name.startswith("frame_000"):
            raise OSError("rename failed")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", _fail_final)

    resp = _upload(TestClient(app, raise_server_exceptions=False))

    assert resp.status_code == 500
    assert (task_dir / "storyboard.json").read_text(encoding="utf-8") == before, "rename 失败不得提交分镜"
    assert not list((task_dir / "visuals").glob("frame_000_*")), "不得残留正式文件"


def test_frame_has_user_visual_accepts_versioned_path():
    """版本化路径仍命中「用户上传」判据（预览不得覆盖）。"""
    from app.gateway.video_gen.service import frame_has_user_visual

    assert frame_has_user_visual(
        {
            "local_visual_path": "visuals/frame_000_deadbeefdeadbeefdeadbeefdeadbeef.png",
            "visual_url": None,
        }
    )
    assert not frame_has_user_visual({"local_visual_path": "visuals/img_0000_deadbeef.png", "visual_url": None})
