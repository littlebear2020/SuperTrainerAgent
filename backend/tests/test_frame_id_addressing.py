"""帧稳定身份 PR1b Slice 1c：单帧接口按 ``X-Frame-Id`` 定位（2026-12-08 帧身份计划 D3 / D4）。

修前单帧接口只认路径里的 index：过期页面（另一个标签页删过帧）上编辑、删除、上传、重排会改到或删掉
别的帧。修后带头 → 按 id 定位，找不到 409 且文案固定；不带头 → 按 index（旧客户端），行为与基准一致。
另加一道结构编辑加固：同任务有重生在途 → 增删 / 重排 409（不依赖状态推理）。
"""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.datastructures import Headers, UploadFile
from test_frame_regenerate_target_outcome import VOICE, U, _make_service

from app.gateway.routers.video_gen import router
from app.gateway.video_gen.storyboard import Storyboard, StoryboardConfig, StoryboardFrame, ensure_frame_ids

T = "vg_addr"
FRAME_GONE = "该镜已被删除或位置已变化，请刷新后重试"
BASE = f"/api/video/tasks/{T}"


def _frames(n: int, *, image_prompt: bool = True) -> list[StoryboardFrame]:
    return [StoryboardFrame(index=i, narration=f"旁白{i}", image_prompt=f"p{i}" if image_prompt else "", duration=2.0) for i in range(n)]


def _write(task_dir: Path, frames: list[StoryboardFrame], *, task_type: str = "ai_image") -> dict:
    raw = Storyboard(title="t", config=StoryboardConfig(video_type=task_type, width=1080, height=1920, voice_id=VOICE), frames=frames).to_dict()
    ensure_frame_ids(raw)
    (task_dir / "storyboard.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    return raw


def _app(tmp_path, *, status: str = "draft", task_type: str = "ai_image", n: int = 4, frames=None):
    """真 service（写盘 / 删帧 / 重排都是真的）+ TestClient；返回 (client, task_dir, svc)。"""
    app = FastAPI()
    app.include_router(router)
    storage_root = (tmp_path / "storage").resolve()
    task_dir = storage_root / U / "tasks" / T
    task_dir.mkdir(parents=True)
    _write(task_dir, frames if frames is not None else _frames(n), task_type=task_type)
    svc = _make_service(tmp_path)
    svc._storage_dir = str(storage_root)
    task = MagicMock()
    task.id = T
    task.status = status
    task.task_type = task_type
    task.payload = json.dumps({"engine": "auto", "script_model": "m"})
    svc.get_task = AsyncMock(return_value=task)
    svc._active_tasks = {}
    svc.repo.get = AsyncMock(return_value=task)
    svc.repo.update = AsyncMock()
    svc.repo.add_dirty_frame = AsyncMock()
    svc.repo.clear_dirty_frames = AsyncMock()
    app.state.video_gen_service = svc
    return TestClient(app), task_dir, svc


def _disk(task_dir: Path) -> dict:
    return json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))


def _ids(task_dir: Path) -> list[str]:
    return [f["id"] for f in _disk(task_dir)["frames"]]


def _hdr(fid: str) -> dict:
    return {"X-Frame-Id": fid}


def _upload() -> UploadFile:
    return UploadFile(filename="f.png", file=io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32), headers=Headers({"content-type": "image/png"}))


@pytest.fixture(autouse=True)
def _clean_registries():
    from app.gateway.routers import video_gen as router_mod

    router_mod._preview_inflight.clear()
    router_mod._regen_inflight.clear()
    router_mod._regen_visual_inflight.clear()
    yield
    router_mod._preview_inflight.clear()
    router_mod._regen_inflight.clear()
    router_mod._regen_visual_inflight.clear()


# ── 带 id：按 id 定位 ────────────────────────────────────────────────────────


def test_put_frame_with_frame_id_edits_that_frame_even_if_index_moved(tmp_path):
    """过期页面：另一个标签页删掉帧 0 后，仍按旧 index 2 + 原 id 发 PUT → 改到的是 id 对应的那帧
    （现在是第 2 镜），现在占 index 2 的那帧（原帧 3）不变。"""
    client, task_dir, _ = _app(tmp_path, n=4)
    ids = _ids(task_dir)
    assert client.delete(f"{BASE}/storyboard/frames/0").status_code == 200
    assert _ids(task_dir) == ids[1:]

    resp = client.put(f"{BASE}/storyboard/frames/2", json={"narration": "改的是原第 3 镜"}, headers=_hdr(ids[2]))

    assert resp.status_code == 200, resp.text
    frames = _disk(task_dir)["frames"]
    assert [f["narration"] for f in frames] == ["旁白1", "改的是原第 3 镜", "旁白3"]
    assert [f["id"] for f in frames] == [ids[1], ids[2], ids[3]], "帧表结构不变"
    assert frames[2]["narration"] == "旁白3", "现在占 index 2 的那帧（原帧 3）不被改"


def test_put_frame_unknown_frame_id_409_and_no_write(tmp_path):
    client, task_dir, _ = _app(tmp_path, n=3)
    before = (task_dir / "storyboard.json").read_bytes()

    resp = client.put(f"{BASE}/storyboard/frames/1", json={"narration": "不该落盘"}, headers=_hdr("f" * 32))

    assert resp.status_code == 409
    assert resp.json()["detail"] == FRAME_GONE
    assert (task_dir / "storyboard.json").read_bytes() == before, "409 时不得写盘"


def test_delete_with_stale_frame_id_is_409_and_deletes_nothing(tmp_path):
    """同一个 id 删两次（两个标签页重复删除）→ 第二次 409，帧数只减 1。"""
    client, task_dir, _ = _app(tmp_path, n=3)
    ids = _ids(task_dir)

    first = client.delete(f"{BASE}/storyboard/frames/1", headers=_hdr(ids[1]))
    second = client.delete(f"{BASE}/storyboard/frames/1", headers=_hdr(ids[1]))

    assert first.status_code == 200, first.text
    assert second.status_code == 409
    assert second.json()["detail"] == FRAME_GONE
    assert _ids(task_dir) == [ids[0], ids[2]], "只删掉目标那一帧"


def test_reorder_follows_frame_id_and_mismatch_409(tmp_path):
    """带头重排：被移动的是 id 对应的那帧（哪怕过期页面的 from_index 已指向别的帧）；未知 id → 409 不写盘。"""
    client, task_dir, _ = _app(tmp_path, n=4)
    ids = _ids(task_dir)

    # 过期页面的 from_index=0（那帧已被另一个标签页删掉）；按 id 移动原帧 2 到开头
    assert client.delete(f"{BASE}/storyboard/frames/0").status_code == 200
    moved = client.put(f"{BASE}/storyboard/reorder", json={"from_index": 0, "to_index": 0}, headers=_hdr(ids[2]))
    assert moved.status_code == 200, moved.text
    assert _ids(task_dir) == [ids[2], ids[1], ids[3]]

    before = (task_dir / "storyboard.json").read_bytes()
    stale = client.put(f"{BASE}/storyboard/reorder", json={"from_index": 0, "to_index": 2}, headers=_hdr("e" * 32))
    assert stale.status_code == 409
    assert stale.json()["detail"] == FRAME_GONE
    assert (task_dir / "storyboard.json").read_bytes() == before


def _set_scene_groups(task_dir: Path, groups: list[dict]) -> None:
    """把 scene_groups 写进盘面（_write 走 Storyboard.to_dict，不带分组）。"""
    raw = _disk(task_dir)
    raw["scene_groups"] = groups
    (task_dir / "storyboard.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")


def test_reorder_with_frame_id_remaps_groups_by_actual_move(tmp_path):
    """带头重排时分组按**实际位移**重映射（2026-12-09 复核批 M1）。

    请求的 from_index 指向 A、X-Frame-Id 指向 C → 被移动的是 C，分组里的 frame_indices
    必须跟着 C 的真实位移走。修前按请求的 from/to 映射，分组指错帧。
    """
    client, task_dir, _ = _app(tmp_path, n=4)
    ids = _ids(task_dir)
    _set_scene_groups(
        task_dir,
        [
            {"index": 0, "title": "组A", "frame_indices": [0, 1]},
            {"index": 1, "title": "组B", "frame_indices": [2, 3]},
        ],
    )

    resp = client.put(f"{BASE}/storyboard/reorder", json={"from_index": 0, "to_index": 1}, headers=_hdr(ids[2]))
    assert resp.status_code == 200, resp.text
    assert _ids(task_dir) == [ids[0], ids[2], ids[1], ids[3]], "被移动的是 id 对应的那一帧"

    raw = _disk(task_dir)
    groups = raw["scene_groups"]
    idx_of = {f["id"]: f["index"] for f in raw["frames"]}
    assert sorted(groups[0]["frame_indices"]) == sorted([idx_of[ids[0]], idx_of[ids[1]]]), "组A 仍只含原来的两帧"
    assert sorted(groups[1]["frame_indices"]) == sorted([idx_of[ids[2]], idx_of[ids[3]]]), "组B 仍只含原来的两帧"
    flat = [i for g in groups for i in g["frame_indices"]]
    assert len(flat) == 4 and sorted(flat) == list(range(4)), "值域 0..n-1 且无重复"


def test_reorder_from_equals_to_still_remaps_groups(tmp_path):
    """from == to 仍是一次真实位移（insert_pos = to - 1）：帧换了位置，分组必须跟着换。

    修前 `_adjust_index` 在 from == to 时返回恒等映射，分组就停在旧下标上。
    """
    client, task_dir, _ = _app(tmp_path, n=3)
    ids = _ids(task_dir)
    _set_scene_groups(task_dir, [{"index": i, "title": f"组{i}", "frame_indices": [i]} for i in range(3)])

    resp = client.put(f"{BASE}/storyboard/reorder", json={"from_index": 1, "to_index": 1})
    assert resp.status_code == 200, resp.text
    assert _ids(task_dir) == [ids[1], ids[0], ids[2]], "from == to 时帧仍会前移一位"

    raw = _disk(task_dir)
    idx_of = {f["id"]: f["index"] for f in raw["frames"]}
    assert [g["frame_indices"] for g in raw["scene_groups"]] == [[idx_of[ids[0]]], [idx_of[ids[1]]], [idx_of[ids[2]]]]
    assert [g["frame_indices"] for g in raw["scene_groups"]] != [[0], [1], [2]], "不再是恒等映射"


def test_reorder_with_non_int_group_index_returns_200(tmp_path):
    """分组的 frame_indices 里有脏数据（非整数）时重排不得 500（2026-12-10 评审复核 M-4）。

    修前分组重映射对每一项都调 moved_index，str / None 与 int 比较 → TypeError → 500。
    修后整数项照常按实际位移重映射，非整数项原样保留。
    """
    client, task_dir, _ = _app(tmp_path, n=3)
    ids = _ids(task_dir)
    _set_scene_groups(
        task_dir,
        [
            {"index": 0, "title": "组A", "frame_indices": [0, "脏"]},
            {"index": 1, "title": "组B", "frame_indices": [1, None, 2]},
        ],
    )

    resp = client.put(f"{BASE}/storyboard/reorder", json={"from_index": 1, "to_index": 1})
    assert resp.status_code == 200, resp.text
    assert _ids(task_dir) == [ids[1], ids[0], ids[2]], "from == to 时帧仍会前移一位"

    raw = _disk(task_dir)
    idx_of = {f["id"]: f["index"] for f in raw["frames"]}
    groups = raw["scene_groups"]
    a_ints = [i for i in groups[0]["frame_indices"] if isinstance(i, int) and not isinstance(i, bool)]
    b_ints = [i for i in groups[1]["frame_indices"] if isinstance(i, int) and not isinstance(i, bool)]
    assert a_ints == [idx_of[ids[0]]], "组A 的整数项跟着它那帧走"
    assert b_ints == sorted([idx_of[ids[1]], idx_of[ids[2]]]), "组B 的整数项跟着它那两帧走"
    assert "脏" in groups[0]["frame_indices"] and None in groups[1]["frame_indices"], "非整数项原样保留"


def test_upload_commits_to_frame_by_id_when_earlier_frame_deleted_mid_upload(tmp_path, monkeypatch):
    """临时文件写入与提交之间删掉帧 0 → 上传结果落在目标 id 的帧上，邻帧（原帧 3，现在占 index 2）的
    ``local_visual_path`` 不变。修前按列表下标提交，上传会落到邻帧上。"""
    client, task_dir, svc = _app(tmp_path, n=4)
    ids = _ids(task_dir)
    original = svc._update_storyboard
    calls: list[int] = []

    async def _delete_earlier_before_commit(task_dir_, updater):
        calls.append(1)
        if len(calls) == 1:
            await svc._delete_frame(T, U, 0)
        return await original(task_dir_, updater)

    monkeypatch.setattr(svc, "_update_storyboard", _delete_earlier_before_commit)

    resp = client.post(f"{BASE}/frames/2/upload-visual", files={"file": ("f.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32, "image/png")}, headers=_hdr(ids[2]))

    assert resp.status_code == 200, resp.text
    frames = _disk(task_dir)["frames"]
    assert [f["id"] for f in frames] == [ids[1], ids[2], ids[3]], "提交期间删掉的只有帧 0"
    assert frames[1]["id"] == ids[2] and frames[1]["local_visual_path"] == resp.json()["path"], "上传落在目标 id 的帧上"
    assert frames[2]["id"] == ids[3] and frames[2]["local_visual_path"] is None, "邻帧不被写入"
    svc.repo.add_dirty_frame.assert_awaited_once_with(T, 1)  # dirty 用 updater 内取到的当前 index


# ── 不带头：与基准一致 ──────────────────────────────────────────────────────


def test_requests_without_frame_id_keep_index_semantics(tmp_path):
    """PUT / DELETE / 重排 / 上传 / regenerate_prompt 不带头 → 仍按路径 index（旧客户端）。"""
    client, task_dir, svc = _app(tmp_path, n=4)
    ids = _ids(task_dir)

    assert client.put(f"{BASE}/storyboard/frames/1", json={"narration": "按 index 改"}).status_code == 200
    assert _disk(task_dir)["frames"][1]["narration"] == "按 index 改" and _disk(task_dir)["frames"][1]["id"] == ids[1]

    up = client.post(f"{BASE}/frames/2/upload-visual", files={"file": ("f.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32, "image/png")})
    assert up.status_code == 200 and _disk(task_dir)["frames"][2]["local_visual_path"] == up.json()["path"]

    async def _fake_prompts(llm, narrations, **kwargs):
        return ["重生后的画面描述"]

    with patch("deerflow.models.create_chat_model", return_value=MagicMock()), patch("app.gateway.video_gen.orchestration.storyboard_planner._generate_image_prompts", new=AsyncMock(side_effect=_fake_prompts)):
        rp = client.post(f"{BASE}/storyboard/frames/3/regenerate_prompt")
    assert rp.status_code == 200, rp.text
    assert _disk(task_dir)["frames"][3]["image_prompt"].startswith("重生后的画面描述")

    assert client.put(f"{BASE}/storyboard/reorder", json={"from_index": 0, "to_index": 2}).status_code == 200
    assert _ids(task_dir) == [ids[1], ids[0], ids[2], ids[3]], "from 0 → to 2：帧 0 挪到 index 1"

    assert client.delete(f"{BASE}/storyboard/frames/1").status_code == 200
    assert _ids(task_dir) == [ids[1], ids[2], ids[3]]
    svc.repo.add_dirty_frame.assert_awaited_once_with(T, 2)


def test_dismiss_without_frame_id_keeps_index_semantics(tmp_path):
    """dismiss 不带头：按路径 index 放弃该帧的重生失败（ready 任务）。"""
    frames = _frames(2)
    client, task_dir, svc = _app(tmp_path, status="ready", frames=frames)
    ids = _ids(task_dir)
    raw = _disk(task_dir)
    raw["frames"][0].update({"regen_state": "error", "regen_error": "第 1 镜画面重生失败", "regen_failed_stage": "visual", "regen_state_at": "2026-11-29T00:00:00+00:00", "visual_committed": False})
    (task_dir / "storyboard.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

    resp = client.post(f"{BASE}/frames/0/regenerate/dismiss")

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"status": "dismissed", "frame_index": 0}
    f0 = _disk(task_dir)["frames"][0]
    assert f0["id"] == ids[0] and "regen_state" not in f0 and "visual_committed" not in f0


def test_dismiss_with_frame_id_clears_that_frame(tmp_path):
    """带头 dismiss：按 id 找帧（路径 index 已指向别的帧），只清目标帧。"""
    client, task_dir, _ = _app(tmp_path, status="failed", n=3)
    ids = _ids(task_dir)
    raw = _disk(task_dir)
    raw["frames"][2].update({"regen_state": "error", "regen_error": "第 3 镜画面重生失败", "regen_failed_stage": "visual", "regen_state_at": "2026-11-29T00:00:00+00:00", "visual_committed": False})
    (task_dir / "storyboard.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

    resp = client.post(f"{BASE}/frames/1/regenerate/dismiss", headers=_hdr(ids[2]))

    assert resp.status_code == 200, resp.text
    frames = _disk(task_dir)["frames"]
    assert "regen_state" not in frames[2] and frames[2]["id"] == ids[2], "目标帧（index 2）被清"
    assert frames[1]["id"] == ids[1] and "regen_state" not in frames[1]


# ── 结构编辑 × 重生在途 ──────────────────────────────────────────────────────


def test_structural_edits_409_while_regen_inflight(tmp_path):
    """同任务登记了一个重生在途 → add / delete / reorder 都 409、不写盘（D4 的加固，不依赖状态推理）。"""
    from app.gateway.routers.video_gen import InflightOp

    client, task_dir, _ = _app(tmp_path, n=3)
    ids = _ids(task_dir)
    from app.gateway.routers import video_gen as router_mod

    router_mod._regen_inflight[(T, ids[1])] = InflightOp(frame_id=ids[1], frame_index=1, op_id="op-inflight", task=MagicMock())
    before = (task_dir / "storyboard.json").read_bytes()
    try:
        add = client.post(f"{BASE}/storyboard/frames", json={"narration": "新帧"})
        delete = client.delete(f"{BASE}/storyboard/frames/1", headers=_hdr(ids[1]))
        reorder = client.put(f"{BASE}/storyboard/reorder", json={"from_index": 0, "to_index": 2})
    finally:
        router_mod._regen_inflight.pop((T, ids[1]), None)

    for resp in (add, delete, reorder):
        assert resp.status_code == 409, f"应 409，got {resp.status_code}: {resp.text}"
        assert "重新生成" in resp.json()["detail"]
    assert (task_dir / "storyboard.json").read_bytes() == before, "被拒的结构编辑不得写盘"


# ── 盘上第 0 位：index 0 是合法值，不得被 `or` 当成假值 ──────────────────────


def _shrink_to(task_dir: Path, keep: list[int]) -> list[str]:
    """直接改写盘面分镜：只留原来这几帧并重排 index——模拟「草稿期删过帧、渲染后过期页面」的盘面形态。"""
    raw = _disk(task_dir)
    raw["frames"] = [raw["frames"][i] for i in keep]
    for i, f in enumerate(raw["frames"]):
        f["index"] = i
    (task_dir / "storyboard.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return [f["id"] for f in raw["frames"]]


def test_upload_dirty_uses_disk_index_when_frame_is_now_first(tmp_path):
    """过期页面：原第 2 镜已在盘上第 0 位，路径 index 仍为 1。带 id 上传 → 落在目标帧，dirty 标在盘上的 0。
    修前 ``int(index or frame_index)`` 把 0 当假值，脏帧标到了挪过来的邻帧上。"""
    client, task_dir, svc = _app(tmp_path, status="ready", n=3)
    ids = _ids(task_dir)
    assert _shrink_to(task_dir, [1, 2]) == [ids[1], ids[2]]

    resp = client.post(f"{BASE}/frames/1/upload-visual", files={"file": ("f.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32, "image/png")}, headers=_hdr(ids[1]))

    assert resp.status_code == 200, resp.text
    f0 = _disk(task_dir)["frames"][0]
    assert f0["id"] == ids[1] and f0["local_visual_path"] == resp.json()["path"], "上传落在目标帧"
    assert [c.args for c in svc.repo.add_dirty_frame.await_args_list] == [(T, 0)], "dirty 标在目标帧当前的 index"


@pytest.mark.asyncio
async def test_regen_background_uses_disk_index_when_frame_is_now_first(tmp_path):
    """同一个形态下的单帧重生：在途登记的镜号、后台拿到的 index（音频拼接 / pending / dirty / 文件名）都是盘上的 0。"""
    from test_frame_regenerate_target_outcome import _make_route_request

    from app.gateway.routers.video_gen import RegenerateFrameRequest, _regen_inflight, regenerate_frame

    _, task_dir, svc = _app(tmp_path, status="ready", n=3)
    ids = _ids(task_dir)
    assert _shrink_to(task_dir, [1, 2]) == [ids[1], ids[2]]
    svc._regenerate_frame_staged = AsyncMock(return_value={"frame_index": 0})
    fid = ids[1]

    resp = await asyncio.wait_for(regenerate_frame(_make_route_request(svc), T, 1, body=RegenerateFrameRequest(mode="visual_only"), x_frame_id=fid), 5)

    assert resp["status"] == "started"
    entry = _regen_inflight[(T, fid)]
    assert entry.frame_index == 0, "在途登记的镜号是盘面当前 index"
    await asyncio.wait_for(asyncio.shield(entry.task), 5)
    assert svc._regenerate_frame_staged.await_args.args[2] == 0, "重生内部逻辑拿到的 index 是盘上的 0"
    assert svc.repo.add_dirty_frame.await_args.args == (T, 0)
    done = _disk(task_dir)["frames"][0]
    assert done["id"] == fid and done["regen_state"] == "done"


def test_dismiss_cleans_orphans_of_disk_index_when_frame_is_now_first(tmp_path):
    """带 id 放弃重生：响应镜号与孤儿清理都按盘上的 0——不得去清别的镜的素材文件。"""
    client, task_dir, svc = _app(tmp_path, status="failed", n=3)
    ids = _ids(task_dir)
    assert _shrink_to(task_dir, [1, 2]) == [ids[1], ids[2]]
    raw = _disk(task_dir)
    raw["frames"][0].update({"regen_state": "error", "regen_error": "第 2 镜画面重生失败", "regen_failed_stage": "visual", "regen_state_at": "2026-11-29T00:00:00+00:00", "visual_committed": False})
    (task_dir / "storyboard.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    (task_dir / "visuals").mkdir(exist_ok=True)
    (task_dir / "visuals" / "img_0000_abandoned.png").write_bytes(b"orphan of the frame now at index 0")
    (task_dir / "visuals" / "img_0001_other.png").write_bytes(b"orphan of the neighbour")

    resp = client.post(f"{BASE}/frames/1/regenerate/dismiss", headers=_hdr(ids[1]))

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"status": "dismissed", "frame_index": 0}
    assert not (task_dir / "visuals" / "img_0000_abandoned.png").exists(), "清理目标帧（盘上第 0 镜）的孤儿"
    assert (task_dir / "visuals" / "img_0001_other.png").exists(), "不得清到别的镜的文件"


def test_regenerate_prompt_context_uses_disk_index_when_frame_is_now_first(tmp_path):
    """带 id 重生画面描述：相邻旁白上下文按盘上的 0 取（第 0 镜没有前一镜），不读到挪过来的邻帧。"""
    client, task_dir, svc = _app(tmp_path, n=3)
    ids = _ids(task_dir)
    assert _shrink_to(task_dir, [1, 2]) == [ids[1], ids[2]]
    seen: list[dict] = []

    async def _spy(llm, narrations, **kwargs):
        seen.append(kwargs.get("context") or {})
        return ["重生后的画面描述"]

    with patch("deerflow.models.create_chat_model", return_value=MagicMock()), patch("app.gateway.video_gen.orchestration.storyboard_planner._generate_image_prompts", new=AsyncMock(side_effect=_spy)):
        resp = client.post(f"{BASE}/storyboard/frames/1/regenerate_prompt", headers=_hdr(ids[1]))

    assert resp.status_code == 200, resp.text
    adjacent = seen[0].get("adjacent_narrations", {})
    assert adjacent.get("prev") is None, "盘上第 0 镜没有前一镜"
    assert adjacent.get("next") == "旁白2", "后一镜是盘上紧随其后的那帧"
    assert _disk(task_dir)["frames"][0]["id"] == ids[1] and _disk(task_dir)["frames"][0]["image_prompt"].startswith("重生后的画面描述")


def test_put_frame_on_legacy_storyboard_writes_by_id_after_migration(tmp_path, monkeypatch):
    """旧分镜（无帧 id）第一次被 PUT 碰到：受理快照先补齐 id，写回按 id 定位——读快照与写回之间前面的帧被删，
    编辑仍落在原来那一帧上。修前快照里 ``_frame_id`` 取到 None，updater 退回按 index 键定位：目标帧挪位后对不上，
    编辑静默丢失。"""
    client, task_dir, svc = _app(tmp_path, n=3)
    legacy = _disk(task_dir)
    for f in legacy["frames"]:
        f.pop("id", None)
    (task_dir / "storyboard.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    assert all("id" not in f for f in _disk(task_dir)["frames"]), "前提：盘上是没有帧 id 的旧分镜"
    original = svc._update_storyboard
    calls: list[int] = []

    async def _delete_earlier_before_real_commit(task_dir_, updater, **kwargs):
        if getattr(updater, "__name__", "") != "<lambda>" and not calls:  # 补齐 id 的那次迁移不算
            calls.append(1)
            await svc._delete_frame(T, U, 0)
        return await original(task_dir_, updater, **kwargs)

    monkeypatch.setattr(svc, "_update_storyboard", _delete_earlier_before_real_commit)

    resp = client.put(f"{BASE}/storyboard/frames/2", json={"narration": "改的是原第 3 镜"})

    assert resp.status_code == 200, resp.text
    frames = _disk(task_dir)["frames"]
    assert len(frames) == 2 and all(f.get("id") for f in frames), "受理时已补齐帧 id"
    assert [f["image_prompt"] for f in frames] == ["p1", "p2"], "帧 0 已删，剩下原帧 1、2"
    assert frames[1]["narration"] == "改的是原第 3 镜", "编辑落在原来那一帧（现在是第 2 镜）"
    assert calls == [1]


def test_regenerate_prompt_on_legacy_storyboard_writes_by_id_after_migration(tmp_path, monkeypatch):
    """`_write_entry_snapshot` 服务的第二个入口（重生画面描述）：旧分镜（无帧 id）第一次被碰到——受理快照先
    补齐 id，写回按 id 定位；读快照与写回之间前面的帧被删，重生结果仍落在原来那一帧上。"""
    client, task_dir, svc = _app(tmp_path, n=3)
    legacy = _disk(task_dir)
    for f in legacy["frames"]:
        f.pop("id", None)
    (task_dir / "storyboard.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    original = svc._update_storyboard
    calls: list[int] = []

    async def _delete_earlier_before_real_commit(task_dir_, updater, **kwargs):
        if getattr(updater, "__name__", "") != "<lambda>" and not calls:  # 补齐 id 的那次迁移不算
            calls.append(1)
            await svc._delete_frame(T, U, 0)
        return await original(task_dir_, updater, **kwargs)

    monkeypatch.setattr(svc, "_update_storyboard", _delete_earlier_before_real_commit)

    async def _fake_prompts(llm, narrations, **kwargs):
        return ["重生后的画面描述"]

    with patch("deerflow.models.create_chat_model", return_value=MagicMock()), patch("app.gateway.video_gen.orchestration.storyboard_planner._generate_image_prompts", new=AsyncMock(side_effect=_fake_prompts)):
        resp = client.post(f"{BASE}/storyboard/frames/2/regenerate_prompt")

    assert resp.status_code == 200, resp.text
    frames = _disk(task_dir)["frames"]
    assert len(frames) == 2 and all(f.get("id") for f in frames), "受理时已补齐帧 id"
    assert frames[0]["image_prompt"] == "p1", "帧 0 已删，剩下原帧 1、2"
    assert frames[1]["image_prompt"].startswith("重生后的画面描述"), "重生落在原来那一帧（现在是第 2 镜）"
    assert calls == [1]


def test_upload_on_legacy_storyboard_commits_by_id_after_migration(tmp_path, monkeypatch):
    """`_write_entry_snapshot` 服务的第三个入口（上传替换）：旧分镜（无帧 id）第一次被碰到——受理快照先补齐
    id，提交按 id 定位；读快照与提交之间前面的帧被删，上传仍落在原来那一帧上、邻帧不被写入。"""
    client, task_dir, svc = _app(tmp_path, n=4)
    legacy = _disk(task_dir)
    for f in legacy["frames"]:
        f.pop("id", None)
    (task_dir / "storyboard.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    original = svc._update_storyboard
    calls: list[int] = []

    async def _delete_earlier_before_real_commit(task_dir_, updater, **kwargs):
        if getattr(updater, "__name__", "") != "<lambda>" and not calls:  # 补齐 id 的那次迁移不算
            calls.append(1)
            await svc._delete_frame(T, U, 0)
        return await original(task_dir_, updater, **kwargs)

    monkeypatch.setattr(svc, "_update_storyboard", _delete_earlier_before_real_commit)

    resp = client.post(f"{BASE}/frames/2/upload-visual", files={"file": ("f.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32, "image/png")})

    assert resp.status_code == 200, resp.text
    frames = _disk(task_dir)["frames"]
    assert len(frames) == 3 and all(f.get("id") for f in frames), "受理时已补齐帧 id"
    assert frames[1]["local_visual_path"] == resp.json()["path"], "上传落在原来那一帧（现在是第 2 镜）"
    assert frames[2]["local_visual_path"] is None, "邻帧（原帧 3，现在第 3 镜）不被写入"
    svc.repo.add_dirty_frame.assert_awaited_once_with(T, 1)  # dirty 用 updater 内取到的当前 index
    assert calls == [1]


# ── 盘面缺 id + 任务级管线在途 → 409 而非 500（2026-12-09 复核批 Task 1.8） ──

_IDS_BLOCKED_CASES = [
    ("preview", "/frames/0/preview", None, "任务正在合成中，请等待完成后再生成预览图"),
    ("preview-all", "/preview-all", None, "任务正在合成中，请等待完成后再生成预览图"),
    ("regenerate", "/frames/0/regenerate", {"mode": "all"}, "任务正在合成中，请等待完成后再重新生成帧"),
    ("dismiss", "/frames/0/regenerate/dismiss", None, "任务正在合成中，请等待完成后再操作"),
    ("regenerate-audio", "/regenerate-audio", None, "任务正在合成中，请等待完成后再重生配音"),
]


@pytest.mark.parametrize("entry, path, body, busy_detail", _IDS_BLOCKED_CASES, ids=[c[0] for c in _IDS_BLOCKED_CASES])
def test_ids_missing_while_task_level_pipeline_active_is_409_not_500(tmp_path, entry, path, body, busy_detail):
    """旧分镜（无帧 id）+ 任务级管线「启动中」：补齐被 guard 拦下、盘面仍缺 id → 按该入口「任务正在合成中」的
    原文案 409，而不是带着缺 id 的分镜往下走（``frame["id"]`` KeyError → 500）。五个写入口各钉一条。

    批量配音入口在到达 ``_ids_blocked_409`` 之前就有同文案的任务级管线预检，两条路都落到同一个 409——这里钉的是
    入口级结果（409 + 不写盘）。"""
    from app.gateway.routers import video_gen as router_mod

    client, task_dir, _ = _app(tmp_path, status="ready", n=2)
    legacy = _disk(task_dir)
    for f in legacy["frames"]:
        f.pop("id", None)
    (task_dir / "storyboard.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    before = (task_dir / "storyboard.json").read_bytes()

    router_mod._task_level_starting.add(T)
    try:
        resp = client.post(f"{BASE}{path}", json=body)
    finally:
        router_mod._task_level_starting.discard(T)

    assert resp.status_code == 409, f"{entry}: 应 409，got {resp.status_code}: {resp.text}"
    assert resp.json()["detail"] == busy_detail
    assert (task_dir / "storyboard.json").read_bytes() == before, "被拒的请求不得写盘（帧 id 也不得补齐）"
