"""上传替换落操作专属文件并先落位再提交（2026-12-04 预览按轮次结案与任务级入口防护计划 Task 5 / P8 / D7 / D13）。

修前：上传替换写固定文件名 ``visuals/frame_NNN{ext}``，对「帧号与文件名一致」的那一帧上传时原地覆盖该文件——
拆帧后共享它的兄弟帧一并被换（backlog 126）；且先提交分镜、后 rename，rename 失败或进程在两步间退出会留下
悬空引用。

本文件钉住：目标文件名版本化（``visuals/frame_NNN_<uuid4 hex>{ext}``，``_local_path`` / ``dest`` / 响应 ``path``
三处同步）；临时文件先 rename 到 UUID 正式名、再锁内提交分镜；未应用（在途 409 / 分镜已删）或提交抛错 → 删除
本次正式文件再抛；旧文件一律保留（D7）；``frame_has_user_visual`` 对版本化路径仍判为用户素材。

2026-12-07 加固批 A2（T-3 / T-4）：残留断言改用 ``frame_000*``（原 ``frame_000_*`` 不匹配固定名，文件名退回固定名后
恒真）；409 用例加「既有共享上传文件」一档钉住回滚只删本次文件；补「updater 未执行」「提交抛错」两条回滚分支。
"""

import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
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


def _visuals_files(task_dir) -> list[str]:
    """visuals/ 下与上传相关的落盘痕迹（升序）：正式文件 + 临时文件，固定名回退也算。

    - 用 ``frame_`` 前缀而不是 ``frame_000_*``：后者不匹配固定名 ``frame_000.jpg``（文件名退回固定名后残留断言恒真），
      也匹配不到其他帧号（T-4 对最后一帧上传，落的是 ``frame_001_…``）；
    - 用 ``iterdir`` 而不是 glob：临时文件带前导点（``.frame_000.<uuid>.jpg.upload``），glob 默认不匹配。
    """
    visuals = task_dir / "visuals"
    if not visuals.is_dir():
        return []
    return sorted(p.name for p in visuals.iterdir() if p.name.lstrip(".").startswith("frame_"))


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


@pytest.mark.parametrize("preexisting", [False, True], ids=["no_old_file", "old_shared_upload"])
def test_upload_409_on_locked_frame_rolls_back_without_touching_old_file(tmp_path, preexisting):
    """锁内复核发现在途重生（409）→ 本次正式文件被删除、分镜引用不动。

    带旧共享上传文件的一档同时钉住「回滚只删本次文件」：上一批 PR5 之前按目标路径 ``frame_000.jpg`` 落盘再删，
    会把用户既有上传一并删掉（与 ``_localize_image`` 误删同族）——文件名退回固定名时该档必须红。
    """
    app, task_dir = _make_app_with_mock(tmp_path)
    visuals = task_dir / "visuals"
    visuals.mkdir(exist_ok=True)
    sb = _sb(task_dir)
    if preexisting:
        (visuals / "frame_000.jpg").write_bytes(b"OLD-SHARED")
        sb["frames"][0]["local_visual_path"] = "visuals/frame_000.jpg"
        sb["frames"][0]["visual_url"] = None
    sb["frames"][0]["regen_state"] = "running"
    sb["frames"][0]["regen_state_at"] = datetime.now(UTC).isoformat()  # 新鲜 running，不是 >10min 的失效态
    _write_sb(task_dir, sb)
    ref_before = _sb(task_dir)["frames"][0].get("local_visual_path")

    resp = _upload(TestClient(app))

    assert resp.status_code == 409, resp.text
    assert _visuals_files(task_dir) == (["frame_000.jpg"] if preexisting else []), "回滚须删除本次正式文件（含固定名回退）"
    if preexisting:
        assert (visuals / "frame_000.jpg").read_bytes() == b"OLD-SHARED", "回滚不得动既有上传文件"
    assert _sb(task_dir)["frames"][0].get("local_visual_path") == ref_before, "在途 409 不得提交引用"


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
    assert _visuals_files(task_dir) == [], "不得残留正式文件"


@pytest.mark.parametrize("gone", ["storyboard_deleted", "frame_deleted"])
def test_upload_not_applied_deletes_versioned_file_and_leaves_storyboard(tmp_path, gone):
    """updater 未执行（提交前分镜被删 / 目标帧被删）→ 409「状态已变化」、本次正式文件被删、分镜不被本次上传改写。

    路由开头的存在性与帧数校验基于快照，校验到提交之间有 await——用例在提交前改变盘面，走真实的
    ``_update_storyboard``（文件不存在 → 不执行；帧越界 → updater 整体不落任何字段）。
    """
    app, task_dir = _make_app_with_mock(tmp_path)
    svc = app.state.video_gen_service
    real_update = svc._update_storyboard

    async def _vanish_before_commit(target_dir, updater):
        if gone == "storyboard_deleted":
            (task_dir / "storyboard.json").unlink()
        else:
            sb = _sb(task_dir)
            sb["frames"] = sb["frames"][:-1]  # 目标是最后一帧（index 1）：删帧后越界
            _write_sb(task_dir, sb)
        return await real_update(target_dir, updater)

    svc._update_storyboard = _vanish_before_commit

    resp = _upload(TestClient(app), index=1)

    assert resp.status_code == 409, resp.text
    assert "状态已变化" in resp.json()["detail"]
    assert _visuals_files(task_dir) == [], "未应用须删除本次正式文件"
    if gone == "storyboard_deleted":
        assert not (task_dir / "storyboard.json").exists(), "未应用不得重建分镜"
    else:
        sb_after = _sb(task_dir)
        assert [f["index"] for f in sb_after["frames"]] == [0], "分镜保持删除后的形态"
        assert all("local_visual_path" not in f for f in sb_after["frames"]), "未应用不得写入上传引用"


def test_upload_commit_failure_deletes_versioned_file_and_leaves_storyboard(tmp_path, monkeypatch):
    """``_update_storyboard`` 抛错（分镜写盘失败）→ 500、本次正式文件被删、分镜未改。"""
    app, task_dir = _make_app_with_mock(tmp_path)
    before = (task_dir / "storyboard.json").read_text(encoding="utf-8")
    real_replace = Path.replace

    def _fail_storyboard_write(self, target):  # noqa: ANN001
        if Path(target).name == "storyboard.json":
            raise OSError("disk full")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", _fail_storyboard_write)

    resp = _upload(TestClient(app, raise_server_exceptions=False))

    assert resp.status_code == 500
    assert (task_dir / "storyboard.json").read_text(encoding="utf-8") == before, "提交抛错不得改分镜"
    assert _visuals_files(task_dir) == [], "提交抛错须删除本次正式文件"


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
