"""帧稳定身份（2026-12-08 帧身份计划 Task 1a / PR1a）：分镜帧 ``id`` 的分配、持久化与懒迁移。

修前分镜帧没有身份，单帧接口全靠路径 index 定位——在途预览遇到前面的帧被删会把结果写到邻帧
（根因见计划 §1）。本文件只钉「帧 id 基础设施」这一层，零行为变更：
- ``ensure_frame_ids`` 给无 id / 空 id / 重复 id 的帧原地分配 ``uuid4().hex``；
- ``_update_storyboard`` 在 updater **前后各补一次**——之后那次是必需的：拆帧 / 课程重解析两个
  updater 整表替换 ``data["frames"]``，新帧不带 id，``asdict`` 会写出 ``"id": null``；
- 6 处整文件写盘统一走 ``write_storyboard_file``；
- GET 只在可编辑态（draft / ready / failed 且无任务级管线在途）懒迁移，已齐不写盘，composing 只读。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.gateway.routers.video_gen import router
from app.gateway.video_gen.config import VideoGenConfig
from app.gateway.video_gen.providers.registry import ProviderRegistry
from app.gateway.video_gen.service import VideoGenService
from app.gateway.video_gen.storyboard import (
    Storyboard,
    StoryboardConfig,
    StoryboardFrame,
    ensure_frame_ids,
    find_frame_by_id,
    new_frame_id,
    write_storyboard_file,
)

_TEST_USER = "test-user-autouse"
_ID_RE = re.compile(r"^[0-9a-f]{32}$")

# 30 字无标点段 ×3 > 默认预算 → 在标点边界拆成 3 段（同 test_frame_split_persistence）
_SEG = "一二三四五六七八九十一二三四五六七八九十一二三四五六七八九十"
_LONG = f"{_SEG}。{_SEG}。{_SEG}"


def _make_service(tmp_path: Path) -> VideoGenService:
    cfg = VideoGenConfig(qihu_api_key="t", script_model="test-script-model")
    return VideoGenService(repo=MagicMock(), config=cfg, providers=ProviderRegistry(cfg), storage_dir=str(tmp_path), sandbox_provider=AsyncMock())


def _legacy_sb(n: int = 3) -> dict:
    """部署前落盘的旧分镜：帧没有 ``id`` 键。"""
    return {
        "title": "t",
        "config": {"video_type": "ai_image", "width": 720, "height": 1280},
        "frames": [{"index": i, "narration": f"旁白{i}", "duration": 1.5} for i in range(n)],
    }


def _task_dir(tmp_path: Path, task_id: str = "vg_ids") -> Path:
    d = tmp_path / "u1" / "tasks" / task_id
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------------------
# Slice 1a：id 基础
# ---------------------------------------------------------------------------


def test_ensure_frame_ids_assigns_unique_and_is_idempotent():
    data = _legacy_sb(3)
    assert ensure_frame_ids(data) is True
    ids = [f["id"] for f in data["frames"]]
    assert len(set(ids)) == 3
    assert all(_ID_RE.fullmatch(i) for i in ids), ids
    assert ensure_frame_ids(data) is False
    assert [f["id"] for f in data["frames"]] == ids, "幂等：第二次调用不得改 id"


def test_ensure_frame_ids_reassigns_duplicates_and_null():
    data = {"frames": [{"index": 0, "id": "a"}, {"index": 1, "id": "a"}, {"index": 2, "id": None}]}
    assert ensure_frame_ids(data) is True
    ids = [f["id"] for f in data["frames"]]
    assert ids[0] == "a", "靠前的那帧保留原 id"
    assert ids[1] != ids[2] and "a" not in ids[1:] and ids[1] and ids[2], ids


def test_storyboard_roundtrip_preserves_id():
    raw_id = new_frame_id()
    assert _ID_RE.fullmatch(raw_id)
    raw = _legacy_sb(1)
    raw["frames"][0]["id"] = raw_id
    assert Storyboard.from_dict(raw).to_dict()["frames"][0]["id"] == raw_id
    # find_frame_by_id 按 id 定位原始帧 dict
    assert find_frame_by_id(raw, raw_id) is raw["frames"][0]
    assert find_frame_by_id(raw, "missing") is None


def test_write_storyboard_file_assigns_missing_ids(tmp_path: Path):
    sb = Storyboard(
        title="t",
        config=StoryboardConfig(video_type="ai_image", width=720, height=1280),
        frames=[StoryboardFrame(index=i, narration=f"旁白{i}") for i in range(2)],
    )
    path = tmp_path / "storyboard.json"
    write_storyboard_file(path, sb)
    disk = json.loads(path.read_text(encoding="utf-8"))
    ids = [f["id"] for f in disk["frames"]]
    assert len(set(ids)) == 2 and all(_ID_RE.fullmatch(i) for i in ids), ids


def test_write_storyboard_file_keeps_ids_across_rewrites(tmp_path: Path):
    """同一个内存 Storyboard 写盘两次（直渲路径：草稿期早写 + 渲染后终写）id 不变——
    变了的话早写之后拿到的 id 在终写后全部失效。"""
    sb = Storyboard(
        title="t",
        config=StoryboardConfig(video_type="ai_image", width=720, height=1280),
        frames=[StoryboardFrame(index=0, narration="旁白0")],
    )
    path = tmp_path / "storyboard.json"
    write_storyboard_file(path, sb)
    first = json.loads(path.read_text(encoding="utf-8"))["frames"][0]["id"]
    write_storyboard_file(path, sb)
    second = json.loads(path.read_text(encoding="utf-8"))["frames"][0]["id"]
    assert first and _ID_RE.fullmatch(first)
    assert second == first, f"同一对象二次落盘 id 漂移：{first} → {second}"


def test_write_storyboard_file_resyncs_duplicate_memory_ids(tmp_path: Path):
    """内存对象带着重复 id（从脏数据读入）时，以盘上那份为准无条件回填——只回填空 id 的话，
    重复帧每次写盘都会被重新分配，两次落盘的 id 不同（PR #99 AI 评审第 1 轮）。"""
    raw = _legacy_sb(2)
    raw["frames"][0]["id"] = "a"
    raw["frames"][1]["id"] = "a"
    sb = Storyboard.from_dict(raw)
    path = tmp_path / "storyboard.json"
    write_storyboard_file(path, sb)
    first = [f["id"] for f in json.loads(path.read_text(encoding="utf-8"))["frames"]]
    write_storyboard_file(path, sb)
    second = [f["id"] for f in json.loads(path.read_text(encoding="utf-8"))["frames"]]
    assert first[0] == "a" and len(set(first)) == 2, first
    assert second == first, f"重复 id 的内存对象二次落盘 id 漂移：{first} → {second}"
    assert [f.id for f in sb.frames] == first


@pytest.mark.asyncio
async def test_update_storyboard_migrates_ids_before_updater(tmp_path):
    """updater 内部读到的每帧都已有 id（存量旧分镜的第一次写入即补齐）。"""
    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path)
    sb_path = task_dir / "storyboard.json"
    sb_path.write_text(json.dumps(_legacy_sb(3), ensure_ascii=False), encoding="utf-8")

    seen: list[list] = []

    def updater(data: dict) -> None:
        seen.append([f.get("id") for f in data["frames"]])
        data["frames"][0]["narration"] = "改写"

    assert await svc._update_storyboard(task_dir, updater) is True
    assert len(seen) == 1
    assert all(i and _ID_RE.fullmatch(i) for i in seen[0]), f"updater 运行时帧应已有 id：{seen[0]}"
    disk = json.loads(sb_path.read_text(encoding="utf-8"))
    assert [f["id"] for f in disk["frames"]] == seen[0], "落盘的 id 与 updater 看到的一致"
    assert disk["frames"][0]["narration"] == "改写"


@pytest.mark.asyncio
async def test_update_storyboard_assigns_ids_after_wholesale_replacement(tmp_path):
    """整表替换帧表的 updater（拆帧 / 课程重解析形态）写出的 id 必须非空。"""
    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path)
    sb_path = task_dir / "storyboard.json"
    sb_path.write_text(json.dumps(_legacy_sb(1), ensure_ascii=False), encoding="utf-8")

    def updater(data: dict) -> None:
        data["frames"] = [asdict(StoryboardFrame(index=0, narration="")), asdict(StoryboardFrame(index=1, narration="二"))]

    await svc._update_storyboard(task_dir, updater)
    disk = json.loads(sb_path.read_text(encoding="utf-8"))
    ids = [f["id"] for f in disk["frames"]]
    assert all(isinstance(i, str) and _ID_RE.fullmatch(i) for i in ids), f"整表替换后不得写出 id: null —— {ids}"
    assert len(set(ids)) == 2


@pytest.mark.asyncio
async def test_split_frames_persist_non_null_ids(tmp_path):
    """草稿期拆帧：子帧 id 非空且互不相同；**首段继承父帧 id**（H2，2026-12-09 复核批：首段语义上
    就是父帧、只缩短旁白，id 断了在途预览 / 重生的按 id 写回会全部落空），后续段拿新 id。"""
    svc = _make_service(tmp_path)
    sb_path = tmp_path / "storyboard.json"
    parent_id = "a" * 32
    raw = _legacy_sb(1)
    raw["frames"][0]["narration"] = _LONG
    raw["frames"][0]["id"] = parent_id
    sb_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

    await svc._split_long_narration_frames(Storyboard.from_dict(raw), tmp_path)

    disk = json.loads(sb_path.read_text(encoding="utf-8"))
    ids = [f["id"] for f in disk["frames"]]
    assert len(ids) == 3, "超长旁白帧应拆成 3 段"
    assert all(isinstance(i, str) and _ID_RE.fullmatch(i) for i in ids), f"拆帧子帧 id 不得为 null —— {ids}"
    assert len(set(ids)) == 3
    assert ids[0] == parent_id, "首段继承父帧 id"
    assert parent_id not in ids[1:], "后续段不继承父帧 id"


@pytest.mark.asyncio
async def test_split_frames_keep_ids_across_pipeline_rewrites(tmp_path):
    """拆帧落盘后，同一条管线后续的整文件写盘不得给子帧重新分配 id（PR #99 评审第 2 轮）：拆帧的 _persist
    把子帧 id 回填内存对象，后面 write_storyboard_file 原样复用。"""
    svc = _make_service(tmp_path)
    sb_path = tmp_path / "storyboard.json"
    raw = _legacy_sb(1)
    raw["frames"][0]["narration"] = _LONG
    raw["frames"][0]["id"] = "a" * 32
    sb_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    sb = Storyboard.from_dict(raw)

    await svc._split_long_narration_frames(sb, tmp_path)
    first = [f["id"] for f in json.loads(sb_path.read_text(encoding="utf-8"))["frames"]]
    assert [f.id for f in sb.frames] == first, "子帧 id 须回填内存对象"

    write_storyboard_file(sb_path, sb)
    second = [f["id"] for f in json.loads(sb_path.read_text(encoding="utf-8"))["frames"]]
    assert len(first) == 3 and second == first, f"管线终写重新分配了子帧 id：{first} → {second}"


def test_reparse_course_storyboard_persists_non_null_ids(tmp_path):
    """课程重解析整量覆盖帧表后，每帧 id 非空且互不相同。"""
    from app.gateway.video_gen.orchestration.course_script import CourseUnit

    app = FastAPI()
    app.include_router(router)
    storage_root = (tmp_path / "storage").resolve()
    task_dir = storage_root / _TEST_USER / "tasks" / "vg_rp"
    task_dir.mkdir(parents=True, exist_ok=True)
    sb_path = task_dir / "storyboard.json"
    sb_path.write_text(json.dumps(_legacy_sb(2), ensure_ascii=False), encoding="utf-8")

    cfg = VideoGenConfig(qihu_api_key="t", script_model="m")
    # 脚本须 > 80 字才走 AI 解析（否则 units_from_paragraphs 纯切分，桩不生效）；
    # 两个正文版式（CoverPage 等元帧在短课程里会被 gate_meta_frames 门槛筛掉）
    script = (
        "机器学习是人工智能的分支，通过数据训练模型获得预测能力。已在金融、医疗等多个行业落地，"
        "成为数字化转型的核心引擎。模型训练依赖大规模数据集与算力基础设施，评估指标覆盖准确率与召回率。"
        "工程实践中需要持续监控数据漂移，定期重新训练以维持线上效果稳定可靠。"
    )
    repo = MagicMock()
    repo.get = AsyncMock(return_value=SimpleNamespace(status="draft", task_type="remotion_course", payload=json.dumps({"mode": "fixed", "script": script})))
    repo.update = AsyncMock()
    svc = VideoGenService(repo=repo, config=cfg, providers=ProviderRegistry(cfg), storage_dir=str(storage_root), sandbox_provider=AsyncMock())
    app.state.video_gen_service = svc
    units = [CourseUnit(layout="ConceptPage", narration="帧一。"), CourseUnit(layout="ImageTextLeft", narration="帧二。")]

    with (
        patch("app.gateway.video_gen.orchestration.course_script.parse_course_script", new=AsyncMock(return_value=units)),
        patch("app.gateway.video_gen.service.create_script_llm", return_value=MagicMock()),
    ):
        resp = TestClient(app).post("/api/video/tasks/vg_rp/reparse", json={"course_parse_mode": "rewrite"})

    assert resp.status_code == 200, resp.text
    disk = json.loads(sb_path.read_text(encoding="utf-8"))
    ids = [f["id"] for f in disk["frames"]]
    assert len(ids) == 2
    assert all(isinstance(i, str) and _ID_RE.fullmatch(i) for i in ids), f"重解析帧 id 不得为 null —— {ids}"
    assert len(set(ids)) == 2


# ---------------------------------------------------------------------------
# Slice 1b：GET 懒迁移
# ---------------------------------------------------------------------------


def _get_app(tmp_path, *, status: str):
    app = FastAPI()
    app.include_router(router)
    storage_root = (tmp_path / "storage").resolve()
    task_dir = storage_root / _TEST_USER / "tasks" / "vg_get"
    task_dir.mkdir(parents=True, exist_ok=True)
    cfg = VideoGenConfig(qihu_api_key="t", script_model="m")
    svc = VideoGenService(repo=MagicMock(), config=cfg, providers=ProviderRegistry(cfg), storage_dir=str(storage_root), sandbox_provider=AsyncMock())
    svc.get_task = AsyncMock(return_value=SimpleNamespace(id="vg_get", status=status, task_type="ai_image", payload="{}", result="{}", progress=50))
    app.state.video_gen_service = svc
    return TestClient(app), task_dir, svc


def test_get_storyboard_migrates_ids_once_in_draft(tmp_path):
    client, task_dir, _ = _get_app(tmp_path, status="draft")
    sb_path = task_dir / "storyboard.json"
    sb_path.write_text(json.dumps(_legacy_sb(3), ensure_ascii=False), encoding="utf-8")

    first = client.get("/api/video/tasks/vg_get/storyboard")
    second = client.get("/api/video/tasks/vg_get/storyboard")
    assert first.status_code == 200 and second.status_code == 200
    ids1 = [f["id"] for f in first.json()["frames"]]
    ids2 = [f["id"] for f in second.json()["frames"]]
    assert all(_ID_RE.fullmatch(i) for i in ids1), ids1
    assert ids1 == ids2, "两次 GET 返回的 id 必须相同（迁移只发生一次）"
    assert [f["id"] for f in json.loads(sb_path.read_text(encoding="utf-8"))["frames"]] == ids1, "盘上已补齐"


def test_get_storyboard_does_not_write_when_ids_complete(tmp_path):
    client, task_dir, svc = _get_app(tmp_path, status="draft")
    sb_path = task_dir / "storyboard.json"
    raw = _legacy_sb(2)
    assert ensure_frame_ids(raw) is True
    sb_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    before_bytes = sb_path.read_bytes()
    before_mtime = os.stat(sb_path).st_mtime_ns

    spy = AsyncMock(wraps=svc._update_storyboard)
    with patch.object(svc, "_update_storyboard", spy):
        resp = client.get("/api/video/tasks/vg_get/storyboard")

    assert resp.status_code == 200
    assert spy.await_count == 0, "帧 id 已齐时 GET 不得触发 _update_storyboard"
    assert sb_path.read_bytes() == before_bytes
    assert os.stat(sb_path).st_mtime_ns == before_mtime, "GET 高频轮询路径不得改写文件"
    assert [f["id"] for f in resp.json()["frames"]] == [f["id"] for f in raw["frames"]]


def test_get_storyboard_does_not_write_while_composing(tmp_path):
    """composing 期 worker 持租约直接改写 storyboard.json——网关此时写盘会丢更新，只读返回（可缺 id）。"""
    client, task_dir, svc = _get_app(tmp_path, status="composing")
    sb_path = task_dir / "storyboard.json"
    sb_path.write_text(json.dumps(_legacy_sb(2), ensure_ascii=False), encoding="utf-8")
    before_bytes = sb_path.read_bytes()

    spy = AsyncMock(wraps=svc._update_storyboard)
    with patch.object(svc, "_update_storyboard", spy):
        resp = client.get("/api/video/tasks/vg_get/storyboard")

    assert resp.status_code == 200, resp.text
    assert spy.await_count == 0
    assert sb_path.read_bytes() == before_bytes, "composing 期 GET 不得写盘"
    assert all("id" not in f for f in resp.json()["frames"]), "composing 期原样返回（可缺 id）"


def test_get_storyboard_does_not_write_while_task_pipeline_active(tmp_path):
    """状态仍是可编辑态、但任务级管线已启动未登记完成的窗口（重新合成刚过预检）——同样只读，
    此刻写盘会与管线自己的写入打架。"""
    client, task_dir, svc = _get_app(tmp_path, status="draft")
    sb_path = task_dir / "storyboard.json"
    sb_path.write_text(json.dumps(_legacy_sb(2), ensure_ascii=False), encoding="utf-8")
    before_bytes = sb_path.read_bytes()
    # 未完成的后台任务（_task_level_pipeline_active 只看 done()）
    svc._active_tasks["vg_get"] = SimpleNamespace(done=lambda: False)

    spy = AsyncMock(wraps=svc._update_storyboard)
    with patch.object(svc, "_update_storyboard", spy):
        resp = client.get("/api/video/tasks/vg_get/storyboard")
    svc._active_tasks.pop("vg_get", None)

    assert resp.status_code == 200, resp.text
    assert spy.await_count == 0, "任务级管线在途时 GET 不得写盘"
    assert sb_path.read_bytes() == before_bytes
    assert all("id" not in f for f in resp.json()["frames"])


@pytest.mark.asyncio
async def test_get_storyboard_migration_gives_way_when_pipeline_starts_while_waiting_for_lock(tmp_path):
    """检查在锁外、写盘在锁内：GET 为补齐帧 id 等写锁期间任务级管线启动（composing 期 worker 直接改写
    storyboard.json）→ 拿到锁后复核发现管线在途，放弃写盘、原样返回（可缺 id）。PR #99 评审第 2 轮。"""
    from types import SimpleNamespace as _NS

    from app.gateway.routers import video_gen as router_mod

    client, task_dir, svc = _get_app(tmp_path, status="draft")
    sb_path = task_dir / "storyboard.json"
    sb_path.write_text(json.dumps(_legacy_sb(2), ensure_ascii=False), encoding="utf-8")
    before_bytes = sb_path.read_bytes()
    request = _NS(app=_NS(state=_NS(video_gen_service=svc)))

    await svc._sb_write_lock.acquire()  # 测试协程占住写锁：GET 会停在等锁处
    try:
        getter = asyncio.create_task(router_mod.get_storyboard(request, "vg_get"))
        await asyncio.sleep(0)  # 让 GET 跑到等锁
        svc._active_tasks["vg_get"] = _NS(done=lambda: False)  # 等锁期间任务级管线启动
    finally:
        svc._sb_write_lock.release()
    storyboard = await asyncio.wait_for(getter, 5)
    svc._active_tasks.pop("vg_get", None)

    assert all("id" not in f for f in storyboard["frames"]), "管线在途 → 不补齐、原样返回"
    assert sb_path.read_bytes() == before_bytes, "拿到锁后复核不通过，不得写盘"
