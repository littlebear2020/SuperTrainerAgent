"""单帧预览写回安全（2026-12-03 分镜画面独立重生与预览竞态治理计划 PR2 Task 3A）。

修前三个缺陷（计划 §2.1）：
① ``/preview`` 固定文件名 ``visuals/img_NNNN.png`` 原地覆盖——拆帧继承共享该文件的兄弟帧一并换图；
② 预览成功无条件写回视觉三字段——生成期间同帧被上传替换或改写并落盘后，迟到预览覆盖他方结果；
③ 读盘在取得并发信号量之前——排队期间改了画面描述仍按旧提示词生成，排队期间的上传被覆盖。

保证边界（只在本文件钉住的范围内成立，见计划 Global Constraints「预览写回红线及其边界」）：提交点复核只在
单 Gateway 进程内、只对「预览读盘之后、提交之前已落盘」的改写生效；提交之后的锁外整文件写回、他进程写入、
任务级输入变化不在范围内。
"""

import asyncio
import base64
import io
import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from _regen_helpers import frame_id
from starlette.datastructures import Headers, UploadFile
from test_frame_regenerate_target_outcome import VOICE, U, _make_route_request, _make_service, _old_bytes, _route_svc

from app.gateway.video_gen.providers.base import ImageRef
from app.gateway.video_gen.storyboard import Storyboard, StoryboardConfig, StoryboardFrame

_TAGGED_RE = re.compile(r"^visuals/img_0000_[0-9a-f]{32}\.png$")
_UPLOAD_MSG = "该帧使用的是你上传的画面"
_NO_PROMPT_MSG = "Frame has no image_prompt"
_YIELD_INPUT = "画面描述或生成设置已修改，本次预览未应用"
_YIELD_VISUAL = "画面已被其他操作更新，本次预览未应用"


def _raw(n: int) -> bytes:
    return b"\x89PNG-new" + bytes([n]) * 600


def _png(n: int) -> str:
    return "data:image/png;base64," + base64.b64encode(_raw(n)).decode()


def _frame(i: int, rel: str | None = None) -> StoryboardFrame:
    """AI 图帧：有 URL + 画面描述；rel 给出本地文件引用（None = 尚未本地化）。"""
    return StoryboardFrame(index=i, narration=f"旁白{i}", image_prompt=f"p{i}", visual_url=f"http://old/{i}.png", visual_type="image", local_visual_path=rel, duration=2.0)


def _write_task(tmp_path, task_id: str, frames: list[StoryboardFrame], files: dict[str, bytes]) -> Path:
    task_dir = tmp_path / U / "tasks" / task_id
    (task_dir / "visuals").mkdir(parents=True)
    for rel, data in files.items():
        (task_dir / rel).write_bytes(data)
    sb = Storyboard(title="t", config=StoryboardConfig(video_type="ai_image", width=1080, height=1920, voice_id=VOICE), frames=frames)
    (task_dir / "storyboard.json").write_text(json.dumps(sb.to_dict(), ensure_ascii=False), encoding="utf-8")
    return task_dir


def _task(status: str) -> MagicMock:
    task = MagicMock()
    task.status = status
    task.task_type = "ai_image"
    task.payload = json.dumps({"engine": "auto"})
    return task


def _dict(task_dir: Path) -> dict:
    return json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))


def _fid(svc, task_id: str, idx: int) -> str:  # noqa: ANN001
    """按镜号取盘上帧 id（帧身份计划 PR1b：预览受理 / 写回 / 在途登记一律按帧 id；旧夹具无 id 时就地补齐）。"""
    return frame_id(Path(svc._storage_dir) / U / "tasks" / task_id, idx)


def _frame_dict(task_dir: Path, idx: int) -> dict:
    return next(f for f in _dict(task_dir)["frames"] if f["index"] == idx)


def _tagged_files(task_dir: Path) -> list[str]:
    return sorted(p.name for p in (task_dir / "visuals").glob("img_0000_*"))


def _upload() -> UploadFile:
    return UploadFile(filename="f.png", file=io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32), headers=Headers({"content-type": "image/png"}))


class _StubImageProvider:
    """按调用序号返回互异字节的 data URI；gate=True 时进入后挂起直到 release（模拟生成期间）。"""

    def __init__(self, *, gate: bool = False) -> None:
        self.gate = gate
        self.calls: list[str] = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def generate_image(self, prompt, **kwargs):  # noqa: ANN001, ANN202
        n = len(self.calls) + 1
        self.calls.append(prompt)
        if self.gate:
            self.entered.set()
            await self.release.wait()
        return ImageRef(url=_png(n), width=1080, height=1920)


def _preview_service(tmp_path, provider: _StubImageProvider, *, status: str = "draft"):
    """真实 VideoGenService（_update_storyboard 写锁、状态机都是真的）+ Provider 桩。"""
    svc = _make_service(tmp_path)
    svc._providers = SimpleNamespace(make_ai_image=lambda name: provider)
    svc.repo.get = AsyncMock(return_value=_task(status))
    svc.repo.update = AsyncMock()
    svc.repo.add_dirty_frame = AsyncMock()
    _route_svc(svc, "ai_image")  # get_task + _active_tasks（上传路由需要）
    return svc


@pytest.fixture(autouse=True)
def _irrelevant_helpers(monkeypatch):
    """隔离角色/锚图/i2i 提示等 helper（与 test_video_gen_preview_concurrency 同款）；清 inflight 表。"""
    from app.gateway.routers import video_gen as router
    from app.gateway.video_gen import service as svc_mod

    monkeypatch.setattr(svc_mod, "_inject_project_character_context", lambda *a, **k: None)
    monkeypatch.setattr(svc_mod, "_warn_if_image_provider_not_i2i", lambda *a, **k: None)
    monkeypatch.setattr(svc_mod, "_character_ref_paths_from_payload", lambda p: None)
    router._preview_inflight.clear()
    yield
    router._preview_inflight.clear()


@pytest.fixture(autouse=True)
def _fresh_preview_sem():
    """隔离懒单例：每用例按本用例 config 重建信号量，用后复位（test_video_gen_preview_concurrency 同款）。"""
    from app.gateway.video_gen import service as svc_mod

    svc_mod._reset_preview_sem_for_test()
    yield
    svc_mod._reset_preview_sem_for_test()


async def _gated_preview(svc, task_id: str, idx: int = 0) -> asyncio.Task:
    """经路由 bg 发起预览并等到 Provider 已进入（已读盘、持并发闸、生成中挂起）。"""
    from app.gateway.routers.video_gen import _preview_frame_bg

    bg = asyncio.create_task(_preview_frame_bg(svc, task_id, _fid(svc, task_id, idx), U))
    await svc._providers.make_ai_image(None).entered.wait()
    return bg


async def _queued_preview(monkeypatch, svc, provider: _StubImageProvider, task_id: str, idx: int = 0):
    """测试协程自己占住并发闸（上限 1），发起预览并等它到达并发闸——确定性排队，不靠 sleep 猜时序。"""
    from app.gateway.routers.video_gen import _preview_frame_bg
    from app.gateway.video_gen import service as svc_mod

    svc._config.preview_all_concurrency = 1
    sem = svc_mod._get_preview_sem(1)
    await sem.acquire()  # 闸空闲 → 立即取得，测试协程持有唯一许可
    requested = asyncio.Event()
    real_get = svc_mod._get_preview_sem

    def _tracked_get(limit=None):  # noqa: ANN001
        requested.set()
        return real_get(limit)

    monkeypatch.setattr(svc_mod, "_get_preview_sem", _tracked_get)
    bg = asyncio.create_task(_preview_frame_bg(svc, task_id, _fid(svc, task_id, idx), U))
    await requested.wait()
    assert provider.calls == [], "预览须在排队：Provider 尚未被调用"
    return bg, sem


# ── Step 1：操作专属文件 + 引用安全的旧文件清理 ────────────────────────────


@pytest.mark.asyncio
async def test_preview_writes_tagged_file_and_keeps_shared_old_file_for_sibling(tmp_path):
    """两帧共享固定旧文件 visuals/img_0000.png（拆帧继承）：预览帧 0 → 目标落 img_0000_<tag>.png 且字节为新图；
    帧 1 路径不变、旧文件字节不变（修前固定文件名原地覆盖共享文件）。"""
    task_dir = _write_task(tmp_path, "pv_iso_share", [_frame(0, "visuals/img_0000.png"), _frame(1, "visuals/img_0000.png")], {"visuals/img_0000.png": _old_bytes(0)})
    provider = _StubImageProvider()
    svc = _preview_service(tmp_path, provider)

    await svc._generate_frame_preview("pv_iso_share", _fid(svc, "pv_iso_share", 0), U, op_id="op-share")

    f0, f1 = _frame_dict(task_dir, 0), _frame_dict(task_dir, 1)
    assert _TAGGED_RE.match(f0["local_visual_path"]), f"目标须落操作专属路径，得到 {f0['local_visual_path']}"
    assert (task_dir / f0["local_visual_path"]).read_bytes() == _raw(1)
    assert f0["visual_url"] == _png(1) and f0["visual_type"] == "image" and f0["preview_state"] == "done"
    assert f1["local_visual_path"] == "visuals/img_0000.png" and f1["visual_url"] == "http://old/1.png"
    assert (task_dir / "visuals/img_0000.png").read_bytes() == _old_bytes(0), "兄弟帧仍引用旧文件 → 字节不变"


@pytest.mark.asyncio
async def test_preview_deletes_old_file_when_only_target_referenced_it(tmp_path):
    """对照：旧文件只被目标引用 → 提交后删除（无引用才删）。"""
    task_dir = _write_task(tmp_path, "pv_iso_solo", [_frame(0, "visuals/img_0000.png")], {"visuals/img_0000.png": _old_bytes(0)})
    provider = _StubImageProvider()
    svc = _preview_service(tmp_path, provider)

    await svc._generate_frame_preview("pv_iso_solo", _fid(svc, "pv_iso_solo", 0), U, op_id="op-solo")

    f = _frame_dict(task_dir, 0)
    assert not (task_dir / "visuals/img_0000.png").exists(), "无其他引用 → 旧文件清理"
    assert _TAGGED_RE.match(f["local_visual_path"]) and (task_dir / f["local_visual_path"]).exists()


@pytest.mark.asyncio
async def test_preview_never_deletes_user_upload_file(tmp_path):
    """对照：目标旧引用是用户上传文件（边界形态——带本地上传引用但仍保留 visual_url，上传守卫按 url
    判据放行）→ 提交后上传文件原样保留（非 AI 前缀不在清理范围；旧实现预览后本就不清理任何旧文件）。"""
    upload = b"\x89PNG-upload" + b"\x02" * 600
    task_dir = _write_task(tmp_path, "pv_iso_upload", [_frame(0, "visuals/frame_000.png")], {"visuals/frame_000.png": upload})
    provider = _StubImageProvider()
    svc = _preview_service(tmp_path, provider)

    await svc._generate_frame_preview("pv_iso_upload", _fid(svc, "pv_iso_upload", 0), U, op_id="op-upload")

    assert (task_dir / "visuals/frame_000.png").read_bytes() == upload
    assert _TAGGED_RE.match(_frame_dict(task_dir, 0)["local_visual_path"])


# ── Step 2：提交点复核（D6）—— 生成期间同帧被改写并落盘 → 让位 ──────────────


@pytest.mark.asyncio
async def test_late_preview_yields_to_real_upload_route(tmp_path):
    """真实上传路由：预览生成期间上传替换同帧（上传只查 _regen_inflight）→ 放行后预览让位：
    上传结果保留、preview_state=error 且文案为「画面已被其他操作更新」、刚本地化的文件已删、无新增 dirty。"""
    from app.gateway.routers.video_gen import upload_frame_visual

    task_dir = _write_task(tmp_path, "pv_yield_upload", [_frame(0, "visuals/img_0000.png")], {"visuals/img_0000.png": _old_bytes(0)})
    provider = _StubImageProvider(gate=True)
    svc = _preview_service(tmp_path, provider, status="ready")

    bg = await _gated_preview(svc, "pv_yield_upload")
    up = await upload_frame_visual(_make_route_request(svc), "pv_yield_upload", 0, file=_upload())
    # 2026-12-04 Task 5：上传替换落操作专属文件名（frame_NNN_<uuid4 hex>{ext}）
    assert up["ok"] is True
    assert up["path"].startswith("visuals/frame_000_") and up["path"].endswith(".png")
    svc.repo.add_dirty_frame.assert_awaited_once_with("pv_yield_upload", 0)  # 上传自身那一次
    svc.repo.add_dirty_frame.reset_mock()

    provider.release.set()
    await bg

    f = _frame_dict(task_dir, 0)
    assert f["local_visual_path"] == up["path"] and f["visual_url"] is None, "上传结果须保留"
    assert (task_dir / up["path"]).exists()
    assert f["preview_state"] == "error" and f["preview_error"] == _YIELD_VISUAL, "让位文案须原样可读，不带异常类名前缀"
    assert _tagged_files(task_dir) == [], "让位的预览文件须删除"
    svc.repo.add_dirty_frame.assert_not_awaited()
    assert provider.calls == ["p0"]


@pytest.mark.asyncio
async def test_late_preview_yields_to_lock_free_full_file_writeback(tmp_path):
    """提交前已落盘的整文件写回（形态同任务级渲染收尾 service.py:3471，不走写锁）→ 提交点读盘面现值 → 让位。
    本用例只证明「提交时读盘面现值」的检测机制，不代表 re-render 全流程已覆盖。"""
    task_dir = _write_task(tmp_path, "pv_yield_full", [_frame(0, "visuals/img_0000.png")], {"visuals/img_0000.png": _old_bytes(0)})
    provider = _StubImageProvider(gate=True)
    svc = _preview_service(tmp_path, provider)

    bg = await _gated_preview(svc, "pv_yield_full")
    sb = _dict(task_dir)
    sb["frames"][0].update(visual_url="http://other/0.png", local_visual_path="visuals/img_0100_x.png")
    (task_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")

    provider.release.set()
    await bg

    f = _frame_dict(task_dir, 0)
    assert f["visual_url"] == "http://other/0.png" and f["local_visual_path"] == "visuals/img_0100_x.png", "他方写回须保留"
    assert f["preview_state"] == "error" and f["preview_error"] == _YIELD_VISUAL, "让位文案须原样可读，不带异常类名前缀"
    assert _tagged_files(task_dir) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("field", "value"), [("image_prompt", "新提示词"), ("visual_source", "ai_video")])
async def test_late_preview_yields_when_generation_input_changed(tmp_path, field, value):
    """生成期间经 _update_storyboard 改画面描述 / 生成来源 → 按旧输入生成的图不得落到新输入的帧：
    视觉三字段不动、让位文案为「画面描述或生成设置已修改」、孤儿清理。"""
    tid = f"pv_yield_{field}"
    task_dir = _write_task(tmp_path, tid, [_frame(0, "visuals/img_0000.png")], {"visuals/img_0000.png": _old_bytes(0)})
    provider = _StubImageProvider(gate=True)
    svc = _preview_service(tmp_path, provider)

    bg = await _gated_preview(svc, tid)
    await svc._update_storyboard(task_dir, lambda data: data["frames"][0].__setitem__(field, value))
    provider.release.set()
    await bg

    f = _frame_dict(task_dir, 0)
    assert f[field] == value
    assert f["visual_url"] == "http://old/0.png" and f["local_visual_path"] == "visuals/img_0000.png" and f["visual_type"] == "image", "视觉三字段未被改写"
    assert f["preview_state"] == "error" and f["preview_error"] == _YIELD_INPUT, "让位文案须原样可读，不带异常类名前缀"
    assert _tagged_files(task_dir) == []
    assert provider.calls == ["p0"]


@pytest.mark.asyncio
async def test_late_preview_commits_when_only_narration_and_regen_state_changed(tmp_path):
    """对照：生成期间只改 narration 与 regen_state（audio_only 重生在途）→ 不属于生成输入或视觉三字段 → 正常提交。"""
    task_dir = _write_task(tmp_path, "pv_keep", [_frame(0, "visuals/img_0000.png")], {"visuals/img_0000.png": _old_bytes(0)})
    provider = _StubImageProvider(gate=True)
    svc = _preview_service(tmp_path, provider)

    bg = await _gated_preview(svc, "pv_keep")

    def _mutate(data: dict) -> None:
        data["frames"][0]["narration"] = "用户改过的旁白"
        data["frames"][0]["regen_state"] = "running"

    await svc._update_storyboard(task_dir, _mutate)
    provider.release.set()
    await bg

    f = _frame_dict(task_dir, 0)
    assert f["preview_state"] == "done" and "preview_error" not in f
    assert f["visual_url"] == _png(1) and _TAGGED_RE.match(f["local_visual_path"]) and (task_dir / f["local_visual_path"]).exists()
    assert f["narration"] == "用户改过的旁白" and f["regen_state"] == "running", "他方写入保留"


# ── Step 3：排队期间的输入变化（读盘必须在取得并发闸之后）────────────────────


@pytest.mark.asyncio
async def test_queued_preview_uses_prompt_changed_while_queued(tmp_path, monkeypatch):
    """排队期间改画面描述 → 按新提示词生成并正常提交（修前读盘在排队之前 → 旧提示词）。"""
    task_dir = _write_task(tmp_path, "pv_queue_prompt", [_frame(0)], {})
    provider = _StubImageProvider()
    svc = _preview_service(tmp_path, provider)
    bg, sem = await _queued_preview(monkeypatch, svc, provider, "pv_queue_prompt")

    await svc._update_storyboard(task_dir, lambda data: data["frames"][0].__setitem__("image_prompt", "排队期间改的提示词"))
    sem.release()
    await bg

    assert provider.calls == ["排队期间改的提示词"]
    f = _frame_dict(task_dir, 0)
    assert f["preview_state"] == "done" and f["visual_url"] == _png(1) and _TAGGED_RE.match(f["local_visual_path"])


@pytest.mark.asyncio
async def test_queued_preview_skips_frame_uploaded_while_queued(tmp_path, monkeypatch):
    """排队期间上传替换该帧 → 取得闸后重读、重跑上传守卫：不调 Provider、落不可预览错误、上传结果保留。"""
    from app.gateway.routers.video_gen import upload_frame_visual

    task_dir = _write_task(tmp_path, "pv_queue_upload", [_frame(0)], {})
    provider = _StubImageProvider()
    svc = _preview_service(tmp_path, provider)
    bg, sem = await _queued_preview(monkeypatch, svc, provider, "pv_queue_upload")

    up = await upload_frame_visual(_make_route_request(svc), "pv_queue_upload", 0, file=_upload())
    # 2026-12-04 Task 5：上传替换落操作专属文件名（frame_NNN_<uuid4 hex>{ext}）
    assert up["ok"] is True
    assert up["path"].startswith("visuals/frame_000_") and up["path"].endswith(".png")
    sem.release()
    await bg

    assert provider.calls == []
    f = _frame_dict(task_dir, 0)
    assert f["local_visual_path"] == up["path"] and f["visual_url"] is None, "上传结果保留"
    assert f["preview_state"] == "error" and _UPLOAD_MSG in f["preview_error"]
    assert _tagged_files(task_dir) == []


@pytest.mark.asyncio
async def test_queued_preview_skips_frame_whose_prompt_was_cleared(tmp_path, monkeypatch):
    """排队期间画面描述被清空（PUT 对它无非空校验）→ 重读后重新保证「提示词非空」：不调 Provider、落不可预览错误。"""
    task_dir = _write_task(tmp_path, "pv_queue_empty", [_frame(0)], {})
    provider = _StubImageProvider()
    svc = _preview_service(tmp_path, provider)
    bg, sem = await _queued_preview(monkeypatch, svc, provider, "pv_queue_empty")

    await svc._update_storyboard(task_dir, lambda data: data["frames"][0].__setitem__("image_prompt", ""))
    sem.release()
    await bg

    assert provider.calls == []
    f = _frame_dict(task_dir, 0)
    assert f["preview_state"] == "error" and _NO_PROMPT_MSG in f["preview_error"]


@pytest.mark.asyncio
async def test_queued_preview_skips_when_target_frame_was_deleted(tmp_path, monkeypatch):
    """排队期间末帧被删（目标索引越界）→ 重读后重新保证「帧存在」：不调 Provider，preview_error 不写到任何其他帧。"""
    task_dir = _write_task(tmp_path, "pv_queue_gone", [_frame(0), _frame(1)], {})
    provider = _StubImageProvider()
    svc = _preview_service(tmp_path, provider)
    bg, sem = await _queued_preview(monkeypatch, svc, provider, "pv_queue_gone", idx=1)

    await svc._update_storyboard(task_dir, lambda data: data.__setitem__("frames", [f for f in data["frames"] if f["index"] != 1]))
    sem.release()
    await bg

    assert provider.calls == []
    data = _dict(task_dir)
    assert [f["index"] for f in data["frames"]] == [0]
    assert "preview_error" not in data["frames"][0] and "preview_state" not in data["frames"][0], "错误不得写到其他帧"
    assert _tagged_files(task_dir) == []
