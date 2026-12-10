"""PR1（2026-11-29 单镜重生计划 §5）：目标镜重生结果必须真实。

修前复现（计划 §2.1）：Provider 桩强制目标镜失败 → 覆盖率按全分镜计分（其他镜旧 URL 抬高覆盖率）
→ render 不抛 → 路由写 done + dirty → 重合成沿用旧镜。本文件先固定 RED 表现，再钉目标行为：
regen_state=done ⇔ 本镜新画面真实生成并落盘；失败按阶段留痕（visual/tts）且可重试/可放弃。
"""

import asyncio
import base64
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from _regen_helpers import frame_id, inflight_op
from fastapi import HTTPException

from app.gateway.video_gen.storyboard import Storyboard, StoryboardConfig, StoryboardFrame, ensure_frame_ids

VOICE = "doubao:zh_female_vv_uranus_bigtts"
U = "test-user-autouse"  # conftest 自动注入的 get_effective_user_id()，路由与直接调用共用同一 task_dir
_NEW_PNG = "data:image/png;base64," + base64.b64encode(b"\x89PNG" + b"\x01" * 600).decode()


def _make_service(tmp_path):
    from app.gateway.video_gen.config import VideoGenConfig
    from app.gateway.video_gen.providers.registry import ProviderRegistry
    from app.gateway.video_gen.service import VideoGenService

    cfg = VideoGenConfig(qihu_api_key="t", tts_voice=VOICE)
    return VideoGenService(repo=MagicMock(), config=cfg, providers=ProviderRegistry(cfg), storage_dir=str(tmp_path), sandbox_provider=AsyncMock())


def _old_bytes(i: int) -> bytes:
    return b"\x89PNG-old" + bytes([i]) * 600


def _task_dir(tmp_path, task_id: str, task_type: str, *, n: int = 3, reuse: int | None = None) -> Path:
    """n 镜 ready 任务：每镜有旧 URL + 旧本地文件；reuse 指定的镜复用镜 1 的本地文件（image_reuse 跟随帧）。"""
    task_dir = tmp_path / U / "tasks" / task_id
    (task_dir / "visuals").mkdir(parents=True)
    frames = []
    for i in range(n):
        if task_type == "ai_image":
            rel = f"visuals/img_{i:04d}.png"
            (task_dir / rel).write_bytes(_old_bytes(i))
            frames.append(StoryboardFrame(index=i, narration=f"旁白{i}", image_prompt=f"p{i}", visual_url=f"http://old/{i}.png", visual_type="image", local_visual_path=rel, duration=2.0))
        else:
            rel = f"visuals/shot_{i:04d}.mp4"
            (task_dir / rel).write_bytes(b"\x00\x00\x00\x18ftypmp42-old" + bytes([i]) * 1024)
            frames.append(StoryboardFrame(index=i, narration=f"p{i}", image_prompt=f"p{i}", visual_url=f"http://old/{i}.mp4", visual_type="video", local_visual_path=rel, duration=2.0))
    if reuse is not None:
        frames[reuse].local_visual_path = frames[1].local_visual_path
    sb = Storyboard(title="t", config=StoryboardConfig(video_type=task_type, width=1080, height=1920, voice_id=VOICE), frames=frames)
    raw = sb.to_dict()
    ensure_frame_ids(raw)  # 盘面分镜的帧 id 在首次写入 / GET 时即已迁移；整帧相等断言按含 id 的现状比对
    (task_dir / "storyboard.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return task_dir


def _ready_task(task_type: str) -> MagicMock:
    task = MagicMock()
    task.status = "ready"
    task.task_type = task_type
    task.payload = json.dumps({"engine": "auto"})
    return task


def _frame(task_dir: Path, idx: int) -> dict:
    return json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))["frames"][idx]


class _FailImageProvider:
    def __init__(self, exc: Exception | None = None) -> None:
        self._exc = exc or RuntimeError("image provider down")

    async def generate_image(self, prompt, **kwargs):  # noqa: ANN001, ANN202
        raise self._exc


class _OkImageProvider:
    async def generate_image(self, prompt, **kwargs):  # noqa: ANN001, ANN202
        from app.gateway.video_gen.providers.base import ImageRef

        return ImageRef(url=_NEW_PNG, width=1080, height=1920)


class _FailVideoProvider:
    async def generate_video(self, prompt, **kwargs):  # noqa: ANN001, ANN202
        raise RuntimeError("video provider down")


class _OkVideoProvider:
    async def generate_video(self, prompt, **kwargs):  # noqa: ANN001, ANN202
        from app.gateway.video_gen.providers.base import VideoRef

        return VideoRef(url="http://cdn/new-shot.mp4", duration=5.0)


def _use_real_source(svc, task_type: str, provider) -> None:
    """_make_visual_source → 真实叶子源 + Provider 桩（走真实覆盖率/占位/本地化/on_frame_done 链）。"""
    if task_type == "ai_image":
        from app.gateway.video_gen.visual_sources.ai_image import AIImageVisualSource

        src = AIImageVisualSource(provider, concurrency=1)
    else:
        from app.gateway.video_gen.visual_sources.ai_video import AIVideoVisualSource

        src = AIVideoVisualSource(provider, concurrency=1, provider_name="stub", extend_enabled=False)
    svc._make_visual_source = MagicMock(return_value=src)


def _video_localize_stub(monkeypatch):
    """ai_video 成功路径的本地化桩：真实 http 下载不可测；按 dest_name 落盘并返回。"""

    async def _fake(url, frame, task_dir, *, dest_name=None, asset_tag=None, **kwargs):  # noqa: ANN001
        from app.gateway.video_gen.visual_sources.base import tagged_visual_name

        rel = dest_name or tagged_visual_name("shot", frame.index, asset_tag, ".mp4")
        out = Path(task_dir) / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42-new" + bytes([frame.index]) * 1024)
        return rel

    from app.gateway.video_gen.visual_sources import ai_video as mod

    monkeypatch.setattr(mod, "_localize_video", _fake)
    monkeypatch.setattr(mod, "_probe_video_seconds", lambda path: 5.0)
    monkeypatch.setattr(mod, "_scan_low_quality", lambda path, duration: None)


def _stage_error(stage: str, msg: str = "boom") -> Exception:
    """模拟 _regenerate_frame 按段标记的失败：异常携带 regen_stage（service 层写入）。"""
    exc = RuntimeError(msg)
    exc.regen_stage = stage
    return exc


def _k(task_id: str, task_dir: Path, idx: int) -> tuple[str, str]:
    """在途登记键 ``(task_id, frame_id)``（帧身份计划 PR1b：受理之后一律按帧 id）。"""
    return (task_id, frame_id(task_dir, idx))


async def _await_bg(task_id: str, idx: int) -> None:
    """等该任务第 idx 镜的重生后台结束（在途条目按帧 id 键，镜号取条目上的 ``frame_index``）。"""
    from app.gateway.routers.video_gen import _regen_inflight

    entry = next((e for (t, _), e in _regen_inflight.items() if t == task_id and e.frame_index == idx), None)
    pending = getattr(entry, "task", entry)
    if pending is not None and pending is not asyncio.current_task():
        await pending


def _make_route_request(svc):
    class _Req:
        class app:
            class state:
                video_gen_service = svc

    return _Req()


def _route_svc(svc, task_type: str) -> None:
    svc.get_task = AsyncMock(return_value=_ready_task(task_type))
    svc._active_tasks = {}


# ── Task 1 ①：目标镜失败 = error，不是 done ──────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("task_type", ["ai_image", "ai_video"])
async def test_target_frame_failure_is_error_not_done(tmp_path, task_type, monkeypatch):
    """三镜任务只重生镜 1、Provider 强制该镜失败：regen_state=error（含镜号+原因）、旧镜不变、无新增 dirty。"""
    from app.gateway.routers.video_gen import _regen_inflight, _regenerate_frame_bg

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_fail", task_type)
    svc.repo.get = AsyncMock(return_value=_ready_task(task_type))
    svc.repo.add_dirty_frame = AsyncMock()
    _use_real_source(svc, task_type, _FailImageProvider() if task_type == "ai_image" else _FailVideoProvider())
    old_hash = hashlib.sha256((task_dir / _frame(task_dir, 1)["local_visual_path"]).read_bytes()).hexdigest()

    _regen_inflight[_k("vg_fail", task_dir, 1)] = inflight_op(task_dir, 1)
    await _regenerate_frame_bg(svc, "vg_fail", frame_id(task_dir, 1), 1, U, mode="visual_only")  # visual_only 隔离画面段：修前走到 done + dirty

    f = _frame(task_dir, 1)
    assert f["regen_state"] == "error", "目标镜失败不得写成 done（修前整批覆盖率掩盖 → done + dirty）"
    assert f.get("regen_failed_stage") == "visual"
    assert "第 2 镜" in f["regen_error"] and "画面重生失败" in f["regen_error"]
    assert "provider down" in f["regen_error"], "原因须可读且含上游原文"
    assert f["visual_url"] == f"http://old/1.{'png' if task_type == 'ai_image' else 'mp4'}"
    assert f["local_visual_path"] == ("visuals/img_0001.png" if task_type == "ai_image" else "visuals/shot_0001.mp4")
    assert hashlib.sha256((task_dir / f["local_visual_path"]).read_bytes()).hexdigest() == old_hash
    assert not str(f["local_visual_path"]).startswith("visuals/placeholder_")
    svc.repo.add_dirty_frame.assert_not_awaited()
    assert _k("vg_fail", task_dir, 1) not in _regen_inflight


@pytest.mark.asyncio
async def test_ai_video_placeholder_is_never_success_and_keeps_old_shot(tmp_path, monkeypatch):
    """AI 视频「生成失败 → 静态占位」分支：占位不得被判成功、不得进入 storyboard、旧镜文件原样。"""
    from app.gateway.video_gen.visual_sources.ai_video import AIVideoVisualSource
    from app.gateway.video_gen.visual_sources.base import TargetRegenError

    task_dir = _task_dir(tmp_path, "vg_ph", "ai_video")
    sb = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    storyboard = Storyboard.from_dict(sb)
    storyboard.frames[1].visual_url = None
    storyboard.frames[1].local_visual_path = None
    src = AIVideoVisualSource(_FailVideoProvider(), concurrency=1, provider_name="stub", extend_enabled=False)

    with pytest.raises(TargetRegenError) as ei:
        await src.render(storyboard, only_frames=[1], task_dir=task_dir, require_all_targets=True)

    assert ei.value.frame_index == 1
    assert "占位" in ei.value.reason or "video provider down" in ei.value.reason
    assert (task_dir / "visuals" / "shot_0001.mp4").read_bytes() == b"\x00\x00\x00\x18ftypmp42-old" + b"\x01" * 1024


# ── Task 1 ②：成功对照 ────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("task_type", ["ai_image", "ai_video"])
async def test_target_frame_success_persists_new_visual_and_marks_dirty(tmp_path, task_type, monkeypatch):
    """成功：新 URL/本地路径/visual_type 落盘、本地文件走本次操作专属路径、dirty 含目标镜、done 清 error/stage。"""
    from app.gateway.routers.video_gen import _regen_inflight, _regenerate_frame_bg

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_ok", task_type)
    svc.repo.get = AsyncMock(return_value=_ready_task(task_type))
    svc.repo.add_dirty_frame = AsyncMock()
    if task_type == "ai_image":
        _use_real_source(svc, task_type, _OkImageProvider())
    else:
        _use_real_source(svc, task_type, _OkVideoProvider())
        _video_localize_stub(monkeypatch)
    # 预置上一轮失败留痕，验证 done 清除
    sb = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    sb["frames"][1].update({"regen_state": "error", "regen_error": "上一轮失败", "regen_failed_stage": "visual"})
    (task_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")

    _regen_inflight[_k("vg_ok", task_dir, 1)] = inflight_op(task_dir, 1)
    await _regenerate_frame_bg(svc, "vg_ok", frame_id(task_dir, 1), 1, U, mode="visual_only")

    f = _frame(task_dir, 1)
    assert f["regen_state"] == "done"
    assert "regen_error" not in f and "regen_failed_stage" not in f
    assert f["visual_committed"] is True
    expected_url = _NEW_PNG if task_type == "ai_image" else "http://cdn/new-shot.mp4"
    assert f["visual_url"] == expected_url
    assert f["visual_type"] == ("image" if task_type == "ai_image" else "video")
    prefix = "visuals/img_0001_" if task_type == "ai_image" else "visuals/shot_0001_"
    assert f["local_visual_path"].startswith(prefix), "本地文件须用本次操作专属路径，不先覆盖旧文件"
    assert (task_dir / f["local_visual_path"]).exists()
    old_rel = "visuals/img_0001.png" if task_type == "ai_image" else "visuals/shot_0001.mp4"
    assert not (task_dir / old_rel).exists(), "成功提交后旧路径文件应清理"
    assert _frame(task_dir, 0)["visual_url"].startswith("http://old/") and _frame(task_dir, 2)["visual_url"].startswith("http://old/")
    assert (task_dir / _frame(task_dir, 0)["local_visual_path"]).exists()
    svc.repo.add_dirty_frame.assert_awaited_with("vg_ok", 1)
    assert _k("vg_ok", task_dir, 1) not in _regen_inflight


@pytest.mark.asyncio
async def test_visual_only_success_keeps_audio_and_srt_bytes_and_leaves_reuse_frame_independent(tmp_path):
    """visual_only：audio.mp3/subtitle.srt 字节不变；复用帧（共享源帧本地文件）保持独立——仍引用旧路径、
    旧文件字节不变、不进 dirty（2026-12-03 分镜画面隔离：单镜操作不再隐式改写非目标帧）。"""
    from app.gateway.routers.video_gen import _regen_inflight, _regenerate_frame_bg

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_reuse", "ai_image", reuse=2)
    (task_dir / "audio.mp3").write_bytes(b"MP3-audio-bytes")
    srt_bytes = "1\n00:00:00,000 --> 00:00:02,000\n旁白\n".encode()
    (task_dir / "subtitle.srt").write_bytes(srt_bytes)
    svc.repo.get = AsyncMock(return_value=_ready_task("ai_image"))
    svc.repo.add_dirty_frame = AsyncMock()
    _use_real_source(svc, "ai_image", _OkImageProvider())

    _regen_inflight[_k("vg_reuse", task_dir, 1)] = inflight_op(task_dir, 1)
    await _regenerate_frame_bg(svc, "vg_reuse", frame_id(task_dir, 1), 1, U, mode="visual_only")

    assert (task_dir / "audio.mp3").read_bytes() == b"MP3-audio-bytes"
    assert (task_dir / "subtitle.srt").read_bytes() == srt_bytes
    new_rel = _frame(task_dir, 1)["local_visual_path"]
    assert new_rel.startswith("visuals/img_0001_")
    assert _frame(task_dir, 2)["local_visual_path"] == "visuals/img_0001.png", "复用帧须保持独立、不被改写为新路径"
    assert (task_dir / "visuals" / "img_0001.png").read_bytes() == _old_bytes(1), "复用帧仍引用旧文件 → 旧文件保留且字节不变"
    assert {c.args for c in svc.repo.add_dirty_frame.await_args_list} == {("vg_reuse", 1)}, "dirty 恰含目标镜，不含复用镜"


# ── Task 1 ③：service 后置验收（纵深防御）──────────────────────────────────


class _FakeSource:
    """按 scenario 伪造视觉源 render 的“返回了但目标镜没真正生成”形态。"""

    def __init__(self, scenario: str) -> None:
        self.scenario = scenario

    async def render(self, storyboard, *, only_frames=None, on_frame_done=None, task_dir=None, **kwargs):  # noqa: ANN001
        frame = next(f for f in storyboard.frames if f.index == 1)
        if self.scenario == "empty_target":
            return  # 什么都没做
        if self.scenario == "no_url":
            frame.local_visual_path = "visuals/img_0001_x.png"
        elif self.scenario == "wrong_type":
            frame.visual_url, frame.visual_type = _NEW_PNG, "video"
        elif self.scenario == "not_persisted":
            frame.visual_url, frame.visual_type, frame.local_visual_path = _NEW_PNG, "image", "visuals/img_0001_x.png"
            return  # 不调 on_frame_done
        elif self.scenario == "placeholder_only":
            frame.local_visual_path, frame.visual_type = "visuals/placeholder_0001.mp4", "video"
        if on_frame_done:
            await on_frame_done(1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scenario", "needle"),
    [("empty_target", "未生成"), ("no_url", "未生成"), ("wrong_type", "类型"), ("not_persisted", "写入分镜"), ("placeholder_only", "占位")],
)
async def test_service_post_acceptance_rejects_fake_success(tmp_path, scenario, needle):
    from app.gateway.video_gen.visual_sources.base import TargetRegenError

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, f"vg_{scenario}", "ai_image")
    svc.repo.get = AsyncMock(return_value=_ready_task("ai_image"))
    svc.repo.add_dirty_frame = AsyncMock()
    svc._make_visual_source = MagicMock(return_value=_FakeSource(scenario))

    with pytest.raises(TargetRegenError) as ei:
        await svc._regenerate_frame(f"vg_{scenario}", U, 1, task_dir, mode="visual_only")

    assert ei.value.frame_index == 1
    assert needle in ei.value.reason
    svc.repo.add_dirty_frame.assert_not_awaited()
    assert _frame(task_dir, 1)["visual_url"] == "http://old/1.png", "失败时磁盘 storyboard 不动"


# ── Task 1 ④：路由函数级（直接调 _regenerate_frame_bg）────────────────────


@pytest.mark.asyncio
async def test_bg_maps_error_text_and_marks_frame_number(tmp_path):
    """路由异常文案走 to_user_message：不再拼 `类型名: 原文`，限流等映射为中文。"""
    from app.gateway.routers.video_gen import _regen_inflight, _regenerate_frame_bg

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_msg", "ai_image")
    svc.repo.add_dirty_frame = AsyncMock()
    svc._regenerate_frame = AsyncMock(side_effect=_stage_error("visual", "HTTP 429 rate limited"))

    _regen_inflight[_k("vg_msg", task_dir, 1)] = inflight_op(task_dir, 1)
    await _regenerate_frame_bg(svc, "vg_msg", frame_id(task_dir, 1), 1, U)

    err = _frame(task_dir, 1)["regen_error"]
    assert "服务商限流" in err and "RuntimeError:" not in err
    assert err.startswith("第 2 镜画面重生失败：")


@pytest.mark.asyncio
async def test_bg_visual_success_then_tts_failure_keeps_dirty_and_stage_tts(tmp_path, monkeypatch):
    """画面成功（visual_committed=True）+ TTS 失败：add_dirty、stage=tts、新画面留盘。"""
    from app.gateway.routers.video_gen import _regen_inflight, _regenerate_frame_bg

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_tts", "ai_image")
    sb = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    sb["frames"][1]["narration"] = "用户改过的新旁白"  # CAS miss → TTS 必跑
    (task_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")
    svc.repo.get = AsyncMock(return_value=_ready_task("ai_image"))
    svc.repo.add_dirty_frame = AsyncMock()
    _use_real_source(svc, "ai_image", _OkImageProvider())

    _regen_inflight[_k("vg_tts", task_dir, 1)] = inflight_op(task_dir, 1)
    with patch("app.gateway.video_gen.orchestration.tts.synthesize", side_effect=RuntimeError("doubao TTS failed")):
        await _regenerate_frame_bg(svc, "vg_tts", frame_id(task_dir, 1), 1, U)

    f = _frame(task_dir, 1)
    assert f["regen_state"] == "error" and f["regen_failed_stage"] == "tts"
    assert "配音失败" in f["regen_error"]
    assert f["visual_committed"] is True and f["visual_url"] == _NEW_PNG
    svc.repo.add_dirty_frame.assert_awaited_with("vg_tts", 1)


@pytest.mark.asyncio
async def test_bg_failure_after_commit_marks_dirty_and_relaxes_stage(tmp_path):
    """commit 之后的失败（画面已提交、写 done 之前的 pending 清理写回抛错）：visual_committed=True、
    dirty 保留、阶段放宽到 tts（audio_only 可走、不再逼付费重试画面）。"""
    from app.gateway.routers.video_gen import _regen_inflight, _regenerate_frame_bg

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_post", "ai_image")
    svc.repo.get = AsyncMock(return_value=_ready_task("ai_image"))
    svc.repo.add_dirty_frame = AsyncMock()
    _use_real_source(svc, "ai_image", _OkImageProvider())
    real_update = svc._update_storyboard

    async def _fail_post_commit_write(task_dir_, updater):
        # 路由在画面提交之后、写 done 之前的写回（routers/video_gen.py:_clear_pending）——H7 删除后
        # 复用镜写回不再是 commit 之后的失败点，改在此注入
        if "_clear_pending" in getattr(updater, "__qualname__", ""):
            raise OSError("storyboard write failed")
        return await real_update(task_dir_, updater)

    svc._update_storyboard = _fail_post_commit_write
    _regen_inflight[_k("vg_post", task_dir, 1)] = inflight_op(task_dir, 1)
    await _regenerate_frame_bg(svc, "vg_post", frame_id(task_dir, 1), 1, U, mode="visual_only")

    f = _frame(task_dir, 1)
    assert f["regen_state"] == "error" and f["visual_committed"] is True
    # commit 之后画面段的失败：阶段字段按 _relax_committed_visual_stage 同口径落 tts（audio_only 可走、不再逼付费重试画面），
    # 文案仍按真实失败段写"画面重生失败"
    assert f["regen_failed_stage"] == "tts"
    assert "画面重生失败" in f["regen_error"] and "storyboard write failed" in f["regen_error"]
    svc.repo.add_dirty_frame.assert_awaited_with("vg_post", 1)


# ── Task 1 ⑤：路由同步写 running + started_at 判代 + 入口规则 ─────────────


@pytest.mark.asyncio
async def test_route_writes_running_before_dispatch_and_returns_started_at(tmp_path):
    """路由派发前同步写 running（含 regen_state_at、画面模式同写 visual_committed=False），并作为 started_at 返回；
    already_running 也返回同一 started_at；bg 不重复刷新 regen_state_at。"""
    from app.gateway.routers.video_gen import _regen_inflight, regenerate_frame

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_rt2", "ai_image")
    _route_svc(svc, "ai_image")
    svc.repo.add_dirty_frame = AsyncMock()
    gate = asyncio.Event()

    async def _blocked(*args, **kwargs):
        await gate.wait()
        return {"frame_index": 1}

    svc._regenerate_frame = _blocked
    try:
        r1 = await regenerate_frame(_make_route_request(svc), "vg_rt2", 1)
        assert r1["status"] == "started" and r1["mode"] == "all"
        f = _frame(task_dir, 1)
        assert f["regen_state"] == "running" and f["regen_state_at"] == r1["started_at"]
        assert f["visual_committed"] is False
        r2 = await regenerate_frame(_make_route_request(svc), "vg_rt2", 1)
        assert r2 == {"status": "already_running", "op_id": r1["op_id"], "round": 1, "started_at": r1["started_at"], "mode": "all"}  # 轮次协议 PR2：带在途那一轮的 op_id / round / mode
        assert _frame(task_dir, 1)["regen_state_at"] == r1["started_at"], "bg 不得重复刷新 regen_state_at"
        gate.set()
        await _await_bg("vg_rt2", 1)
        assert _frame(task_dir, 1)["regen_state"] == "done"
    finally:
        _regen_inflight.pop(_k("vg_rt2", task_dir, 1), None)


@pytest.mark.asyncio
async def test_route_audio_only_keeps_error_and_visual_committed(tmp_path):
    """覆盖操作（audio_only 覆盖 tts/srt）运行中：error/stage/visual_committed 原样保留，不写 visual_committed=False。"""
    from app.gateway.routers.video_gen import _regen_inflight, regenerate_frame

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_rt3", "ai_image")
    sb = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    sb["frames"][1].update({"regen_state": "error", "regen_error": "第 2 镜配音失败：x", "regen_failed_stage": "tts", "visual_committed": True})
    (task_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")
    _route_svc(svc, "ai_image")
    svc.repo.add_dirty_frame = AsyncMock()
    gate = asyncio.Event()

    async def _blocked(*args, **kwargs):
        await gate.wait()
        return {"frame_index": 1}

    svc._regenerate_frame = _blocked
    try:
        r1 = await regenerate_frame(_make_route_request(svc), "vg_rt3", 1, body=_Body("audio_only"))
        f = _frame(task_dir, 1)
        assert f["regen_state"] == "running" and f["regen_state_at"] == r1["started_at"]
        assert f["regen_error"] == "第 2 镜配音失败：x" and f["regen_failed_stage"] == "tts"
        assert f["visual_committed"] is True
        gate.set()
        await _await_bg("vg_rt3", 1)
        f = _frame(task_dir, 1)
        assert f["regen_state"] == "done" and "regen_error" not in f and "regen_failed_stage" not in f
    finally:
        _regen_inflight.pop(_k("vg_rt3", task_dir, 1), None)


class _Body:
    def __init__(self, mode: str) -> None:
        self.mode = mode


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stage", "mode", "allowed"),
    [("visual", "audio_only", False), ("visual", "visual_only", True), ("visual", "all", True), ("tts", "visual_only", False), ("tts", "audio_only", True), ("tts", "all", True), ("srt", "visual_only", False)],
)
async def test_route_entry_rule_only_covering_ops_may_start(tmp_path, stage, mode, allowed):
    """未解决错误存在时，不覆盖该阶段的操作：同步 409、不登记 inflight、状态不变；覆盖操作放行。"""
    from app.gateway.routers.video_gen import _regen_inflight, regenerate_frame

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, f"vg_rule_{stage}_{mode}", "ai_image")
    sb = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    sb["frames"][1].update({"regen_state": "error", "regen_error": "上一轮失败", "regen_failed_stage": stage, "regen_state_at": "2026-11-29T00:00:00+00:00", "visual_committed": False})
    (task_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")
    _route_svc(svc, "ai_image")
    svc.repo.add_dirty_frame = AsyncMock()
    gate = asyncio.Event()
    called = []

    async def _blocked(*args, **kwargs):
        called.append(1)
        await gate.wait()
        return {"frame_index": 1}

    svc._regenerate_frame = _blocked
    key = _k(f"vg_rule_{stage}_{mode}", task_dir, 1)
    try:
        if allowed:
            r = await regenerate_frame(_make_route_request(svc), key[0], 1, body=_Body(mode))
            assert r["status"] == "started"
            gate.set()
            await _await_bg(*key)
        else:
            with pytest.raises(HTTPException) as ei:
                await regenerate_frame(_make_route_request(svc), key[0], 1, body=_Body(mode))
            assert ei.value.status_code == 409
            assert "第 2 镜" in ei.value.detail and ("放弃重生" in ei.value.detail if stage == "visual" else "重配配音" in ei.value.detail)
            assert key not in _regen_inflight and called == []
            f = _frame(task_dir, 1)
            assert f["regen_state"] == "error" and f["regen_failed_stage"] == stage and f["regen_state_at"] == "2026-11-29T00:00:00+00:00"
    finally:
        gate.set()
        _regen_inflight.pop(key, None)


def test_frames_in_regen_error_covers_running_window():
    """recompose 守卫：running 但仍带未解决 stage 的帧也要拦；done/无状态（上传修复后）不拦。"""
    from app.gateway.video_gen.visual_availability import frames_in_regen_error

    frames = [
        {"index": 0, "regen_state": "error"},
        {"index": 1, "regen_state": "running", "regen_failed_stage": "visual"},
        {"index": 2, "regen_state": "running"},
        {"index": 3, "regen_state": "done", "regen_failed_stage": "visual"},
        {"index": 4, "regen_failed_stage": "visual"},
    ]
    assert frames_in_regen_error(frames) == [0, 1]


# ── Task 1 ⑥：分轨完整序列 ────────────────────────────────────────────────


async def _regen(svc, task_id: str, idx: int = 1, mode: str = "all"):
    from app.gateway.routers.video_gen import regenerate_frame

    return await regenerate_frame(_make_route_request(svc), task_id, idx, body=_Body(mode))


def _seed_error(task_dir: Path, idx: int, stage: str, committed: bool = False) -> None:
    sb = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    sb["frames"][idx].update({"regen_state": "error", "regen_error": f"第 {idx + 1} 镜失败", "regen_failed_stage": stage, "regen_state_at": "2026-11-29T00:00:00+00:00", "visual_committed": committed})
    (task_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")


@pytest.mark.asyncio
async def test_sequence_a_visual_error_blocks_audio_until_dismissed(tmp_path):
    """A：画面失败 → audio_only 入口 409、状态与 inflight 不变 → 显式放弃 → 清除 → audio_only 成功 → done。"""
    from app.gateway.routers.video_gen import _regen_inflight, dismiss_frame_regen
    from app.gateway.video_gen.visual_availability import frames_in_regen_error

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_seqA", "ai_image")
    _route_svc(svc, "ai_image")
    svc.repo.add_dirty_frame = AsyncMock()
    svc._regenerate_frame = AsyncMock(side_effect=_stage_error("visual", "provider down"))

    r = await _regen(svc, "vg_seqA")
    await _await_bg("vg_seqA", 1)
    f = _frame(task_dir, 1)
    assert r["status"] == "started" and f["regen_state"] == "error" and f["regen_failed_stage"] == "visual" and f["visual_committed"] is False
    assert frames_in_regen_error([f]) == [1]

    before = _frame(task_dir, 1)
    with pytest.raises(HTTPException) as ei:
        await _regen(svc, "vg_seqA", mode="audio_only")
    assert ei.value.status_code == 409
    assert _k("vg_seqA", task_dir, 1) not in _regen_inflight
    assert _frame(task_dir, 1) == before
    svc._regenerate_frame.assert_awaited_once()

    r = await dismiss_frame_regen(_make_route_request(svc), "vg_seqA", 1)
    assert r["status"] == "dismissed"
    f = _frame(task_dir, 1)
    for k in ("regen_state", "regen_error", "regen_failed_stage", "regen_state_at"):
        assert k not in f
    assert frames_in_regen_error([f]) == []

    svc._regenerate_frame = AsyncMock(return_value={"frame_index": 1})
    r = await _regen(svc, "vg_seqA", mode="audio_only")
    await _await_bg("vg_seqA", 1)
    assert r["status"] == "started" and _frame(task_dir, 1)["regen_state"] == "done"
    svc.repo.add_dirty_frame.assert_awaited_with("vg_seqA", 1)


@pytest.mark.asyncio
async def test_sequence_b_visual_retry_failure_stays_visual_then_success_clears(tmp_path):
    """B：画面失败 → all 重试画面再失败 → 仍 error/visual → all 再试成功 → done 且清除。"""
    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_seqB", "ai_image")
    _route_svc(svc, "ai_image")
    svc.repo.add_dirty_frame = AsyncMock()
    svc._regenerate_frame = AsyncMock(side_effect=[_stage_error("visual", "first"), _stage_error("visual", "second"), {"frame_index": 1}])

    await _regen(svc, "vg_seqB")
    await _await_bg("vg_seqB", 1)
    await _regen(svc, "vg_seqB")
    await _await_bg("vg_seqB", 1)
    f = _frame(task_dir, 1)
    assert f["regen_state"] == "error" and f["regen_failed_stage"] == "visual" and "second" in f["regen_error"]
    svc.repo.add_dirty_frame.assert_not_awaited()

    await _regen(svc, "vg_seqB")
    await _await_bg("vg_seqB", 1)
    f = _frame(task_dir, 1)
    assert f["regen_state"] == "done" and "regen_error" not in f and "regen_failed_stage" not in f
    svc.repo.add_dirty_frame.assert_awaited_once_with("vg_seqB", 1)


@pytest.mark.asyncio
async def test_sequence_c_committed_visual_then_tts_failure_cannot_dismiss(tmp_path):
    """C：画面成功（visual_committed=True）但 TTS 失败 → stage=tts、dirty 已标、放弃 409 → audio_only 成功 → done。"""
    from app.gateway.routers.video_gen import dismiss_frame_regen

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_seqC", "ai_image")
    _route_svc(svc, "ai_image")
    svc.repo.add_dirty_frame = AsyncMock()

    async def _commit_then_tts_fail(task_id, user_id, frame_index, td, mode="all", **kwargs):
        def _up(data):
            data["frames"][frame_index]["visual_committed"] = True

        await svc._update_storyboard(td, _up)
        await svc.repo.add_dirty_frame(task_id, frame_index)
        raise _stage_error("tts", "doubao TTS failed")

    svc._regenerate_frame = _commit_then_tts_fail
    await _regen(svc, "vg_seqC")
    await _await_bg("vg_seqC", 1)
    f = _frame(task_dir, 1)
    assert f["regen_state"] == "error" and f["regen_failed_stage"] == "tts" and f["visual_committed"] is True
    # dirty 可被 _regenerate_frame 与 bg 各标一次（repo 去重），但必须都是本帧
    assert {c.args for c in svc.repo.add_dirty_frame.await_args_list} == {("vg_seqC", 1)}

    with pytest.raises(HTTPException) as ei:
        await dismiss_frame_regen(_make_route_request(svc), "vg_seqC", 1)
    assert ei.value.status_code == 409
    assert _frame(task_dir, 1)["regen_state"] == "error"

    svc._regenerate_frame = AsyncMock(return_value={"frame_index": 1})
    await _regen(svc, "vg_seqC", mode="audio_only")
    await _await_bg("vg_seqC", 1)
    f = _frame(task_dir, 1)
    assert f["regen_state"] == "done" and "regen_failed_stage" not in f


@pytest.mark.asyncio
async def test_sequence_d_batch_audio_skips_visual_error_frames(tmp_path):
    """D：批量重生配音——visual-error 帧跳过且状态不变；tts-error 帧正常覆盖并清除；其余帧 done。"""
    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_seqD", "ai_image")
    _seed_error(task_dir, 0, "visual")
    _seed_error(task_dir, 1, "tts")
    before0 = _frame(task_dir, 0)
    svc.repo.get = AsyncMock(return_value=_ready_task("ai_image"))
    svc.repo.update = AsyncMock()
    svc.repo.clear_dirty_frames = AsyncMock()

    async def _noop_ff(*args, **kwargs):
        return None

    with (
        patch("app.gateway.video_gen.service._synth_frame_cas", new_callable=AsyncMock),
        patch("app.gateway.video_gen.service.run_ffmpeg", side_effect=_noop_ff),
        patch("app.gateway.video_gen.service._precompute_llm_chunks", new_callable=AsyncMock, return_value={}),
        patch("app.gateway.video_gen.service._write_storyboard_srt"),
    ):
        result = await svc.regenerate_all_audio("vg_seqD", U, {frame_id(task_dir, i): f"op{i}" for i in range(3)})  # 键为 frame id

    assert result["failed_frames"] == [] and result["regenerated"] == 2 and result["skipped_frames"] == [0]
    assert _frame(task_dir, 0) == before0, "visual-error 帧不得被批量配音改写状态"
    f1, f2 = _frame(task_dir, 1), _frame(task_dir, 2)
    assert f1["regen_state"] == "done" and "regen_failed_stage" not in f1 and "regen_error" not in f1
    assert f2["regen_state"] == "done"


@pytest.mark.asyncio
async def test_sequence_e_covering_op_running_keeps_error_and_blocks_recompose(tmp_path):
    """E：覆盖操作运行中 regen_state=running 但 error/stage 原样保留，recompose 守卫仍拦。"""
    from app.gateway.video_gen.visual_availability import frames_in_regen_error

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_seqE", "ai_image")
    _seed_error(task_dir, 1, "visual")
    _route_svc(svc, "ai_image")
    svc.repo.add_dirty_frame = AsyncMock()
    gate = asyncio.Event()

    async def _blocked(*args, **kwargs):
        await gate.wait()
        return {"frame_index": 1}

    svc._regenerate_frame = _blocked
    try:
        await _regen(svc, "vg_seqE")
        f = _frame(task_dir, 1)
        assert f["regen_state"] == "running" and f["regen_state_at"] != "2026-11-29T00:00:00+00:00"
        assert f["regen_failed_stage"] == "visual" and f["regen_error"] == "第 2 镜失败"
        assert frames_in_regen_error([f]) == [1]
        gate.set()
        await _await_bg("vg_seqE", 1)
        f = _frame(task_dir, 1)
        assert f["regen_state"] == "done" and "regen_failed_stage" not in f and "regen_error" not in f
    finally:
        gate.set()
        from app.gateway.routers.video_gen import _regen_inflight

        _regen_inflight.pop(_k("vg_seqE", task_dir, 1), None)


# ── Task 1 ⑦：「放弃重生、沿用旧画面」端点 ────────────────────────────────


@pytest.mark.asyncio
async def test_dismiss_clears_error_keeps_old_visual_and_dirty(tmp_path):
    """仅 error + stage=visual + visual_committed=False 可放弃：清状态、dirty/pending 不动、磁盘旧镜不变、409 消失。"""
    from app.gateway.routers.video_gen import dismiss_frame_regen
    from app.gateway.video_gen.visual_availability import frames_in_regen_error

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_dis", "ai_image")
    _seed_error(task_dir, 1, "visual")
    sb = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    sb["pending_regen_frames"] = [1]
    (task_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")
    _route_svc(svc, "ai_image")
    svc.repo.add_dirty_frame = AsyncMock()
    svc.repo.clear_dirty_frames = AsyncMock()
    old_hash = hashlib.sha256((task_dir / "visuals" / "img_0001.png").read_bytes()).hexdigest()

    r = await dismiss_frame_regen(_make_route_request(svc), "vg_dis", 1)

    assert r == {"status": "dismissed", "frame_index": 1}
    f = _frame(task_dir, 1)
    for k in ("regen_state", "regen_error", "regen_failed_stage", "regen_state_at", "visual_committed"):
        assert k not in f
    assert sb["pending_regen_frames"] == [1] and json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))["pending_regen_frames"] == [1]
    assert f["visual_url"] == "http://old/1.png" and f["local_visual_path"] == "visuals/img_0001.png"
    assert hashlib.sha256((task_dir / "visuals" / "img_0001.png").read_bytes()).hexdigest() == old_hash
    assert frames_in_regen_error([f]) == []
    svc.repo.add_dirty_frame.assert_not_awaited()
    svc.repo.clear_dirty_frames.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "stage", "committed", "status_code"),
    [
        ("done", None, None, 409),
        ("error", "tts", False, 409),
        ("error", "visual", True, 409),
        ("error", "visual", None, 409),  # visual_committed 缺失 = 不能证明旧画面未动
        ("error", None, False, 409),
    ],
)
async def test_dismiss_rejects_frames_without_dismissable_visual_error(tmp_path, state, stage, committed, status_code):
    from app.gateway.routers.video_gen import dismiss_frame_regen

    svc = _make_service(tmp_path)
    task_id = f"vg_dis_{state}_{stage}_{committed}"
    task_dir = _task_dir(tmp_path, task_id, "ai_image")
    sb = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    sb["frames"][1]["regen_state"] = state
    if stage:
        sb["frames"][1]["regen_failed_stage"] = stage
    if committed is not None:
        sb["frames"][1]["visual_committed"] = committed
    (task_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")
    _route_svc(svc, "ai_image")

    before = _frame(task_dir, 1)
    with pytest.raises(HTTPException) as ei:
        await dismiss_frame_regen(_make_route_request(svc), task_id, 1)
    assert ei.value.status_code == status_code
    assert _frame(task_dir, 1) == before


@pytest.mark.asyncio
async def test_dismiss_rejects_inflight_or_active_pipeline_or_bad_range(tmp_path):
    from app.gateway.routers.video_gen import _regen_inflight, dismiss_frame_regen

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_dis_g", "ai_image")
    _seed_error(task_dir, 1, "visual")
    _route_svc(svc, "ai_image")

    _regen_inflight[_k("vg_dis_g", task_dir, 1)] = inflight_op(task_dir, 1)
    try:
        with pytest.raises(HTTPException) as ei:
            await dismiss_frame_regen(_make_route_request(svc), "vg_dis_g", 1)
        assert ei.value.status_code == 409
    finally:
        _regen_inflight.pop(_k("vg_dis_g", task_dir, 1), None)

    gate = asyncio.Event()
    svc._active_tasks["vg_dis_g"] = asyncio.ensure_future(gate.wait())
    try:
        with pytest.raises(HTTPException) as ei:
            await dismiss_frame_regen(_make_route_request(svc), "vg_dis_g", 1)
        assert ei.value.status_code == 409
    finally:
        gate.set()
        await svc._active_tasks.pop("vg_dis_g")

    with pytest.raises(HTTPException) as ei:
        await dismiss_frame_regen(_make_route_request(svc), "vg_dis_g", 9)
    assert ei.value.status_code == 400


# ── Task 1 ⑧：文件层保护（版本化路径 + 孤儿清理）────────────────────────────


@pytest.mark.asyncio
async def test_writeback_failure_leaves_storyboard_and_old_file_untouched(tmp_path):
    """on_frame_done 写回抛错（本地化已成功）：storyboard 仍指旧路径、visual_committed=False、旧文件哈希不变、
    新文件为孤儿；放弃后孤儿被清理。"""
    from app.gateway.routers.video_gen import _regen_inflight, _regenerate_frame_bg, dismiss_frame_regen

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_wb", "ai_image")
    svc.repo.get = AsyncMock(return_value=_ready_task("ai_image"))
    svc.repo.add_dirty_frame = AsyncMock()
    _use_real_source(svc, "ai_image", _OkImageProvider())
    real_update = svc._update_storyboard

    async def _fail_frame_write(task_dir_, updater):
        if "_on_frame_done" in getattr(updater, "__qualname__", ""):
            raise OSError("storyboard write failed")
        return await real_update(task_dir_, updater)

    svc._update_storyboard = _fail_frame_write
    old_hash = hashlib.sha256((task_dir / "visuals" / "img_0001.png").read_bytes()).hexdigest()

    _regen_inflight[_k("vg_wb", task_dir, 1)] = inflight_op(task_dir, 1)
    await _regenerate_frame_bg(svc, "vg_wb", frame_id(task_dir, 1), 1, U, mode="visual_only")

    f = _frame(task_dir, 1)
    assert f["regen_state"] == "error" and f["regen_failed_stage"] == "visual" and f["visual_committed"] is False
    assert f["visual_url"] == "http://old/1.png" and f["local_visual_path"] == "visuals/img_0001.png"
    assert hashlib.sha256((task_dir / "visuals" / "img_0001.png").read_bytes()).hexdigest() == old_hash
    orphans = list((task_dir / "visuals").glob("img_0001_*.png"))
    assert len(orphans) == 1, "写回失败时新文件应为孤儿（不被 storyboard 引用）"
    svc.repo.add_dirty_frame.assert_not_awaited()

    svc._update_storyboard = real_update
    _route_svc(svc, "ai_image")
    await dismiss_frame_regen(_make_route_request(svc), "vg_wb", 1)
    assert list((task_dir / "visuals").glob("img_0001_*.png")) == []
    assert hashlib.sha256((task_dir / "visuals" / "img_0001.png").read_bytes()).hexdigest() == old_hash


@pytest.mark.asyncio
async def test_next_regen_start_cleans_residual_orphans(tmp_path):
    """该镜下次重生开始时清理不被 storyboard 引用的 img_NNNN_* 残留；成功后只留被引用的新文件。"""
    from app.gateway.routers.video_gen import _regen_inflight, _regenerate_frame_bg

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_orphan", "ai_image")
    (task_dir / "visuals" / "img_0001_1700000000000.png").write_bytes(b"orphan")
    (task_dir / "visuals" / "img_0002_1700000000000.png").write_bytes(b"other-frame-orphan")  # 其他镜的文件不得误删
    svc.repo.get = AsyncMock(return_value=_ready_task("ai_image"))
    svc.repo.add_dirty_frame = AsyncMock()
    _use_real_source(svc, "ai_image", _OkImageProvider())

    _regen_inflight[_k("vg_orphan", task_dir, 1)] = inflight_op(task_dir, 1)
    await _regenerate_frame_bg(svc, "vg_orphan", frame_id(task_dir, 1), 1, U, mode="visual_only")

    f = _frame(task_dir, 1)
    names = sorted(p.name for p in (task_dir / "visuals").glob("img_0001_*"))
    assert names == [Path(f["local_visual_path"]).name]
    assert not (task_dir / "visuals" / "img_0001.png").exists()
    assert (task_dir / "visuals" / "img_0002_1700000000000.png").exists()
    assert f["regen_state"] == "done"


# ── OCR 评审修复（PR #71）：并发竞态与过期快照 ─────────────────────────────


@pytest.mark.asyncio
async def test_route_concurrent_requests_dispatch_exactly_one_bg(tmp_path, monkeypatch):
    """写 running 的 await 落在 inflight 检查与登记之间时，两个并发请求不得都派发 bg（先占位登记再 await）。"""
    from app.gateway.routers.video_gen import _regen_inflight, regenerate_frame

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_race2", "ai_image")
    _route_svc(svc, "ai_image")
    svc.repo.add_dirty_frame = AsyncMock()
    real_set = svc._set_regen_state

    async def _slow_set(*a, **k):
        await asyncio.sleep(0.05)  # 模拟等 _sb_write_lock
        return await real_set(*a, **k)

    monkeypatch.setattr(svc, "_set_regen_state", _slow_set)
    gate = asyncio.Event()
    calls = []

    async def _blocked(*args, **kwargs):
        calls.append(1)
        await gate.wait()
        return {"frame_index": 1}

    svc._regenerate_frame = _blocked
    try:
        r1, r2 = await asyncio.gather(regenerate_frame(_make_route_request(svc), "vg_race2", 1), regenerate_frame(_make_route_request(svc), "vg_race2", 1))
        statuses = sorted(r["status"] for r in (r1, r2))
        assert statuses == ["already_running", "started"], statuses
        started = next(r for r in (r1, r2) if r["status"] == "started")
        assert next(r for r in (r1, r2) if r["status"] == "already_running")["started_at"] == started["started_at"]
        await asyncio.sleep(0.01)
        assert calls == [1], "两个并发请求只允许派发一个 bg"
        assert _frame(task_dir, 1)["regen_state_at"] == started["started_at"], "帧上的时间戳须与 started_at 一致（只写了一次 running）"
        gate.set()
        await _await_bg("vg_race2", 1)
    finally:
        gate.set()
        _regen_inflight.pop(_k("vg_race2", task_dir, 1), None)


@pytest.mark.asyncio
async def test_dismiss_rechecks_state_inside_updater(tmp_path):
    """校验与写入之间帧被并发改写（如同帧 /regenerate 刚启动）→ 不清状态、409、不清理孤儿。"""
    from app.gateway.routers.video_gen import dismiss_frame_regen

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_dis_race", "ai_image")
    _seed_error(task_dir, 1, "visual")
    (task_dir / "visuals" / "img_0001_1700000000001.png").write_bytes(b"just-localized")
    _route_svc(svc, "ai_image")
    real_update = svc._update_storyboard
    state = {"mutated": False}

    async def _concurrent_regen_starts(task_dir_, updater):
        if not state["mutated"]:
            state["mutated"] = True  # 快照已读、写入之前：同帧被 /regenerate 启动
            sb = json.loads((task_dir_ / "storyboard.json").read_text(encoding="utf-8"))
            sb["frames"][1].update({"regen_state": "running", "regen_state_at": "2026-11-29T00:00:01+00:00"})
            (task_dir_ / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")
        return await real_update(task_dir_, updater)

    svc._update_storyboard = _concurrent_regen_starts
    with pytest.raises(HTTPException) as ei:
        await dismiss_frame_regen(_make_route_request(svc), "vg_dis_race", 1)
    assert ei.value.status_code == 409
    f = _frame(task_dir, 1)
    assert f["regen_state"] == "running" and f["regen_failed_stage"] == "visual", "状态已变化时不得清掉 running"
    assert (task_dir / "visuals" / "img_0001_1700000000001.png").exists(), "未放弃成功时不得清理孤儿"


@pytest.mark.asyncio
async def test_regen_op_tag_does_not_reuse_previous_round_timestamp(tmp_path):
    """直接调用 bg（未经路由同步写 running）：帧上残留上一轮 done 的 regen_state_at 不得当本次 op 标记。"""
    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_tag", "ai_image")
    sb = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    sb["frames"][1].update({"regen_state": "done", "regen_state_at": "2026-11-28T00:00:00+00:00"})
    (task_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")

    op = await svc._regen_op_tag(task_dir, frame_id(task_dir, 1), covers_visual=True, op_id="op-tag")

    f = _frame(task_dir, 1)
    assert f["regen_state"] == "running" and f["visual_committed"] is False
    assert op and op != str(int(datetime.fromisoformat("2026-11-28T00:00:00+00:00").timestamp() * 1000))
    assert op == str(int(datetime.fromisoformat(f["regen_state_at"]).timestamp() * 1000))


# ── 整分支评审修复（PR #71）：i2v 预览残留、stale 后的阶段 ───────────────────


@pytest.mark.asyncio
async def test_ai_video_localize_failure_does_not_leave_stale_preview_as_local(tmp_path, monkeypatch):
    """i2v 预览图保留作首帧 + 新视频本地化失败：local_visual_path 不得仍指旧预览图——
    worker 本地优先，会把静态旧图合成进成片却报 done。"""
    from app.gateway.routers.video_gen import _regen_inflight, _regenerate_frame_bg
    from app.gateway.video_gen.visual_sources import ai_video as ai_video_mod

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_i2v", "ai_video")
    sb = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    (task_dir / "visuals" / "img_0001.png").write_bytes(_old_bytes(1))  # 残留 AI 预览图（_keep_preview_for_i2v 条件）
    sb["frames"][1].update({"visual_type": "image", "local_visual_path": "visuals/img_0001.png"})
    (task_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")
    svc.repo.get = AsyncMock(return_value=_ready_task("ai_video"))
    svc.repo.add_dirty_frame = AsyncMock()
    _use_real_source(svc, "ai_video", _OkVideoProvider())
    monkeypatch.setattr(ai_video_mod, "_localize_video", AsyncMock(return_value=None))  # 下载失败，保留 remote url
    monkeypatch.setattr(ai_video_mod, "_scan_low_quality", lambda path, duration: None)

    _regen_inflight[_k("vg_i2v", task_dir, 1)] = inflight_op(task_dir, 1)
    await _regenerate_frame_bg(svc, "vg_i2v", frame_id(task_dir, 1), 1, U, mode="visual_only")

    f = _frame(task_dir, 1)
    assert f["regen_state"] == "done"
    assert f["visual_type"] == "video" and f["visual_url"] == "http://cdn/new-shot.mp4"
    assert f.get("local_visual_path") is None, "本地化失败时不得让旧预览图冒充本地新视频"


@pytest.mark.asyncio
async def test_stale_running_after_visual_commit_relaxes_stage_to_tts(tmp_path):
    """画面已提交（visual_committed=True）后进程重启：滞留 running 失效折算时 stage 改为 tts——
    画面其实已成功，audio_only 可走、不再以"画面重生失败"逼用户付费重试画面。"""
    from datetime import timedelta

    from app.gateway.video_gen.service import fold_stale_running_states
    from app.gateway.video_gen.visual_availability import frame_unresolved_regen_stage

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_stale", "ai_image")
    stale_at = (datetime.now(UTC) - timedelta(minutes=11)).isoformat()
    sb = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    sb["frames"][1].update({"regen_state": "running", "regen_state_at": stale_at, "regen_error": "第 2 镜画面重生失败：x", "regen_failed_stage": "visual", "visual_committed": True})
    (task_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")

    folded = {"frames": [dict(sb["frames"][1])]}
    fold_stale_running_states(folded)
    assert folded["frames"][0]["regen_state"] == "error" and folded["frames"][0]["regen_failed_stage"] == "tts"

    await svc._expire_stale_running_state("vg_stale", frame_id(task_dir, 1), U, state_key="regen_state", error_key="regen_error", message="重新生成中断，请重试")
    f = _frame(task_dir, 1)
    assert f["regen_state"] == "error" and f["regen_failed_stage"] == "tts" and f["visual_committed"] is True
    assert frame_unresolved_regen_stage(f) == "tts"

    _route_svc(svc, "ai_image")
    svc.repo.add_dirty_frame = AsyncMock()
    svc._regenerate_frame = AsyncMock(return_value={"frame_index": 1})
    r = await _regen(svc, "vg_stale", mode="audio_only")
    await _await_bg("vg_stale", 1)
    assert r["status"] == "started" and _frame(task_dir, 1)["regen_state"] == "done"


def test_stale_running_without_commit_keeps_visual_stage(tmp_path):
    """对照：画面未提交（visual_committed=False）的滞留 running 折算后 stage 仍是 visual。"""
    from datetime import timedelta

    from app.gateway.video_gen.service import fold_stale_running_states

    frame = {"index": 0, "regen_state": "running", "regen_state_at": (datetime.now(UTC) - timedelta(minutes=11)).isoformat(), "regen_failed_stage": "visual", "visual_committed": False}
    folded = {"frames": [dict(frame)]}
    fold_stale_running_states(folded)
    assert folded["frames"][0]["regen_failed_stage"] == "visual"


# ── Mixed / Remotion 编排层转发严格标志 ─────────────────────────────────────


@pytest.mark.asyncio
async def test_mixed_forwards_strict_flag_only_in_strict_mode(tmp_path):
    """非严格模式不传新 kwargs（既有子源窄签名兼容）；严格模式转给命中本帧的子源，原样上抛 TargetRegenError。"""
    from app.gateway.video_gen.storyboard import Storyboard, StoryboardConfig, StoryboardFrame
    from app.gateway.video_gen.visual_sources.base import TargetRegenError
    from app.gateway.video_gen.visual_sources.mixed import MixedVisualSource

    sb = Storyboard(
        title="t",
        config=StoryboardConfig(video_type="ai_image", width=1080, height=1920),
        frames=[StoryboardFrame(index=0, narration="n", image_prompt="p"), StoryboardFrame(index=1, narration="n", image_prompt="p", visual_source="ai_video")],
    )
    seen: list[dict] = []

    class _Sub:
        async def render(self, storyboard, **kwargs):
            seen.append(dict(kwargs))

    await MixedVisualSource({"ai_image": _Sub(), "ai_video": _Sub()}).render(sb, only_frames=[1], task_dir=tmp_path)
    assert "require_all_targets" not in seen[0] and "asset_tag" not in seen[0]

    class _StrictSub:
        async def render(self, storyboard, **kwargs):
            seen.append(dict(kwargs))
            raise TargetRegenError(1, "video provider down")

    with pytest.raises(TargetRegenError) as ei:
        await MixedVisualSource({"ai_image": _Sub(), "ai_video": _StrictSub()}).render(sb, only_frames=[1], task_dir=tmp_path, require_all_targets=True, asset_tag="42")
    assert ei.value.frame_index == 1 and ei.value.reason == "video provider down"
    assert seen[-1]["require_all_targets"] is True and seen[-1]["asset_tag"] == "42"

    # 严格模式下目标镜的源未注册 → 不得静默成功
    with pytest.raises(TargetRegenError):
        await MixedVisualSource({}).render(sb, only_frames=[1], task_dir=tmp_path, require_all_targets=True)


@pytest.mark.asyncio
async def test_remotion_strict_mode_with_no_slot_target_raises(tmp_path):
    from app.gateway.video_gen.storyboard import Storyboard, StoryboardConfig, StoryboardFrame
    from app.gateway.video_gen.visual_sources.base import TargetRegenError
    from app.gateway.video_gen.visual_sources.remotion_course_visuals import RemotionCourseVisualSource

    sb = Storyboard(title="t", config=StoryboardConfig(video_type="remotion_course", width=1920, height=1080), frames=[StoryboardFrame(index=0, narration="n", layout="ConceptPage")])
    with pytest.raises(TargetRegenError) as ei:
        await RemotionCourseVisualSource(image_source=MagicMock(), video_source=MagicMock()).render(sb, only_frames=[0], task_dir=tmp_path, require_all_targets=True)
    assert ei.value.frame_index == 0


# ── OCR 第 3 轮：占位登记必须先于任何 await；commit 后画面段失败的可走出口 ─────────


@pytest.mark.asyncio
async def test_route_registers_placeholder_before_any_await(tmp_path, monkeypatch):
    """在途检查之后、占位登记之前不得有 await（失效重置/重读盘面）：否则两个并发请求都通过检查、都派发 bg。"""
    from app.gateway.routers.video_gen import _regen_inflight, regenerate_frame

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_race3", "ai_image")
    _route_svc(svc, "ai_image")
    svc.repo.add_dirty_frame = AsyncMock()

    async def _slow_expire(*a, **k):
        await asyncio.sleep(0.05)  # 失效重置要等 storyboard 锁
        return None

    monkeypatch.setattr(svc, "_expire_stale_running_state", _slow_expire)
    gate = asyncio.Event()
    calls = []

    async def _blocked(*args, **kwargs):
        calls.append(1)
        await gate.wait()
        return {"frame_index": 1}

    svc._regenerate_frame = _blocked
    try:
        r1, r2 = await asyncio.gather(regenerate_frame(_make_route_request(svc), "vg_race3", 1), regenerate_frame(_make_route_request(svc), "vg_race3", 1))
        statuses = sorted(r["status"] for r in (r1, r2))
        assert statuses == ["already_running", "started"], statuses
        assert all(r["started_at"] for r in (r1, r2))
        started = next(r for r in (r1, r2) if r["status"] == "started")
        assert _frame(task_dir, 1)["regen_state_at"] == started["started_at"], "只写了一次 running"
        await asyncio.sleep(0.01)
        assert calls == [1]
        gate.set()
        await _await_bg("vg_race3", 1)
    finally:
        gate.set()
        _regen_inflight.pop(_k("vg_race3", task_dir, 1), None)


@pytest.mark.asyncio
async def test_already_running_with_stale_snapshot_rereads_started_at(tmp_path, monkeypatch):
    """函数开头的 storyboard 快照早于在途请求写 running：already_running 的 started_at 须按盘面现值，不得为 null。"""
    from app.gateway.routers.video_gen import _regen_inflight, regenerate_frame

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_stale_snap", "ai_image")
    _route_svc(svc, "ai_image")
    svc.repo.add_dirty_frame = AsyncMock()
    gate = asyncio.Event()
    bg_task = asyncio.ensure_future(gate.wait())
    _regen_inflight[_k("vg_stale_snap", task_dir, 1)] = inflight_op(task_dir, 1, task=bg_task)  # 在途：另一个请求已派发 bg
    try:
        sb = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
        sb["frames"][1].update({"regen_state": "running", "regen_state_at": "2026-11-29T12:00:00.123456+00:00"})
        (task_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")
        stale_text = json.dumps({**sb, "frames": [{**sb["frames"][0]}, {k: v for k, v in sb["frames"][1].items() if k not in ("regen_state", "regen_state_at")}, sb["frames"][2]]}, ensure_ascii=False)
        real_ready = svc._frame_ids_ready
        calls = {"n": 0}

        async def _stale_first(task_dir_, **kwargs):  # 路由开头那次读到的是写 running 之前的盘面
            calls["n"] += 1
            if calls["n"] == 1:
                return json.loads(stale_text)
            return await real_ready(task_dir_, **kwargs)

        monkeypatch.setattr(svc, "_frame_ids_ready", _stale_first)
        r = await regenerate_frame(_make_route_request(svc), "vg_stale_snap", 1)
        assert r == {"status": "already_running", "op_id": "0" * 32, "round": None, "started_at": "2026-11-29T12:00:00.123456+00:00"}  # op_id / round 取自条目
    finally:
        gate.set()
        await bg_task
        _regen_inflight.pop(_k("vg_stale_snap", task_dir, 1), None)


# ── OCR 第 4 轮：严格模式下本地化失败不留旧本地引用；占位 Future 被取消 ────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("task_type", ["ai_image", "ai_video"])
async def test_strict_source_clears_stale_local_when_localization_fails(tmp_path, monkeypatch, task_type):
    """视觉源自洽：严格模式（asset_tag 非空）本地化失败时清掉旧 local_visual_path，worker 按 remote url 下载新画面。
    （service 路径在 render 前已清空本地引用，此处直接调源，覆盖无预清理的调用方。）"""
    from app.gateway.video_gen import storyboard as sb_mod
    from app.gateway.video_gen.visual_sources import ai_image as ai_image_mod
    from app.gateway.video_gen.visual_sources import ai_video as ai_video_mod
    from app.gateway.video_gen.visual_sources.ai_image import AIImageVisualSource
    from app.gateway.video_gen.visual_sources.ai_video import AIVideoVisualSource

    task_dir = _task_dir(tmp_path, "vg_loc_fail", task_type)
    storyboard = sb_mod.Storyboard.from_dict(json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8")))
    target = storyboard.frames[1]
    assert target.local_visual_path  # 旧本地文件仍在引用（无预清理）
    if task_type == "ai_image":
        src = AIImageVisualSource(_OkImageProvider(), concurrency=1)
        monkeypatch.setattr(ai_image_mod, "_localize_image", AsyncMock(return_value=None))
    else:
        src = AIVideoVisualSource(_OkVideoProvider(), concurrency=1, provider_name="stub", extend_enabled=False)
        monkeypatch.setattr(ai_video_mod, "_localize_video", AsyncMock(return_value=None))
        monkeypatch.setattr(ai_video_mod, "_scan_low_quality", lambda path, duration: None)
    await src.render(storyboard, only_frames=[1], task_dir=task_dir, require_all_targets=True, asset_tag="42")
    assert target.visual_url and target.visual_type == ("image" if task_type == "ai_image" else "video")
    assert target.local_visual_path is None, "本地化失败时旧本地文件不得冒充新画面"


@pytest.mark.asyncio
async def test_waiter_cancellation_does_not_break_starter(tmp_path, monkeypatch):
    """等待占位的并发请求被取消会把占位 Future 置为 cancelled：先到的请求仍须正常派发，后续请求仍得 already_running。"""
    from app.gateway.routers.video_gen import _regen_inflight, regenerate_frame

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_cancel", "ai_image")
    _route_svc(svc, "ai_image")
    svc.repo.add_dirty_frame = AsyncMock()
    real_set = svc._set_regen_state

    async def _slow_set(*a, **k):
        await asyncio.sleep(0.08)
        return await real_set(*a, **k)

    monkeypatch.setattr(svc, "_set_regen_state", _slow_set)
    gate = asyncio.Event()
    calls = []

    async def _blocked(*args, **kwargs):
        calls.append(1)
        await gate.wait()
        return {"frame_index": 1}

    svc._regenerate_frame = _blocked
    req = _make_route_request(svc)
    t1 = asyncio.ensure_future(regenerate_frame(req, "vg_cancel", 1))
    await asyncio.sleep(0.01)
    t2 = asyncio.ensure_future(regenerate_frame(req, "vg_cancel", 1))
    await asyncio.sleep(0.01)
    t2.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await t2
        r1 = await t1
        assert r1["status"] == "started" and r1["started_at"]
        r3 = await regenerate_frame(req, "vg_cancel", 1)
        assert r3["status"] == "already_running" and r3["started_at"] == r1["started_at"]
        gate.set()
        await _await_bg("vg_cancel", 1)
        assert calls == [1]
        assert _frame(task_dir, 1)["regen_state"] == "done"
    finally:
        gate.set()
        _regen_inflight.pop(_k("vg_cancel", task_dir, 1), None)


@pytest.mark.asyncio
async def test_audio_only_failure_before_tts_section_is_labelled_tts(tmp_path):
    """audio_only 的前置代码（payload 解析等）抛错不得标成 visual——否则放弃与 audio_only 都不可用，只剩付费 all 重试。"""
    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_ao_label", "ai_image")

    async def _boom(*a, **k):
        raise RuntimeError("payload broken")

    svc._regenerate_frame = _boom
    with pytest.raises(RuntimeError) as ei:
        await svc._regenerate_frame_staged("vg_ao_label", U, 1, task_dir, mode="audio_only")
    assert getattr(ei.value, "regen_stage", None) == "tts"
    with pytest.raises(RuntimeError) as ei2:
        await svc._regenerate_frame_staged("vg_ao_label", U, 1, task_dir, mode="visual_only")
    assert getattr(ei2.value, "regen_stage", None) == "visual"


# ── 2026-11-30 跟进（Trae 审查发现 2）：在途重生的帧不接受上传替换 ──────────────


@pytest.mark.asyncio
async def test_upload_visual_rejects_frame_in_regen_inflight(tmp_path):
    """同一帧「重生画面 + 上传替换」并发：后置验收失败的回滚会把上传引用覆盖回重生前画面——
    upload-visual 对在途帧同步 409（与 dismiss 同口径），且不写文件、不改 storyboard。"""
    import io

    from starlette.datastructures import UploadFile

    from app.gateway.routers import video_gen as router

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_upload", "ai_image")
    _route_svc(svc, "ai_image")
    before = _frame(task_dir, 1)
    before_files = sorted(p.name for p in (task_dir / "visuals").iterdir())

    router._regen_inflight[_k("vg_upload", task_dir, 1)] = inflight_op(task_dir, 1)
    try:
        up = UploadFile(filename="f.png", file=io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32))
        with pytest.raises(HTTPException) as ei:
            await router.upload_frame_visual(_make_route_request(svc), "vg_upload", 1, file=up)
        assert ei.value.status_code == 409
    finally:
        router._regen_inflight.pop(_k("vg_upload", task_dir, 1), None)
    assert _frame(task_dir, 1) == before
    assert sorted(p.name for p in (task_dir / "visuals").iterdir()) == before_files


@pytest.mark.asyncio
async def test_upload_visual_lock_recheck_when_regen_starts_mid_flight(tmp_path):
    """校验与写入之间有 await（读文件、写盘）：期间同帧被 /regenerate 启动并写 running →
    updater 锁内复核不得覆盖路径/清掉 running，调用方 409 并删掉刚上传的文件（TOCTOU，OCR 46326693093）。"""
    import io

    from starlette.datastructures import UploadFile

    from app.gateway.routers import video_gen as router

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_toctou", "ai_image")
    _route_svc(svc, "ai_image")
    real_update = svc._update_storyboard

    from datetime import UTC, datetime

    async def _racy_update(task_dir_: Path, updater) -> None:
        # 模拟：上传校验通过后、写 storyboard 前，另一请求对该帧发起重生并写入 running
        sb = json.loads((task_dir_ / "storyboard.json").read_text(encoding="utf-8"))
        sb["frames"][1]["regen_state"] = "running"
        sb["frames"][1]["regen_state_at"] = datetime.now(UTC).isoformat()  # 真在途（未失效）
        (task_dir_ / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")
        await real_update(task_dir_, updater)

    svc._update_storyboard = _racy_update
    # 该帧现有画面就是同名上传文件（png 换 png 最常见）：409 回滚不得覆盖/删除分镜仍引用的旧画面
    old_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16 + b"old-frame-1"
    (task_dir / "visuals" / "frame_001.png").write_bytes(old_png)
    sb = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    sb["frames"][1]["local_visual_path"] = "visuals/frame_001.png"
    (task_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")
    # 1x1 真 PNG（魔数嗅探要认）：与 test_e2e_recompose 同一夹具
    png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x00\x03\x00\x01\x5c\xcd\xff\x69\x00\x00\x00\x00IEND\xaeB`\x82"
    up = UploadFile(filename="f.png", file=io.BytesIO(png), headers={"content-type": "image/png"})
    with pytest.raises(HTTPException) as ei:
        await router.upload_frame_visual(_make_route_request(svc), "vg_toctou", 1, file=up)
    assert ei.value.status_code == 409
    f = _frame(task_dir, 1)
    assert f["regen_state"] == "running" and f["local_visual_path"] == "visuals/frame_001.png"
    # 旧画面原样（未被新上传覆盖、未被 unlink），也没有残留临时文件
    assert (task_dir / "visuals" / "frame_001.png").read_bytes() == old_png
    assert sorted(p.name for p in (task_dir / "visuals").iterdir() if p.name.startswith(".frame_")) == []


@pytest.mark.asyncio
async def test_upload_visual_allows_stale_running_after_backend_restart(tmp_path):
    """进程重启后 bg 任务丢失、帧永久停在 running（>10min）：GET 侧已折算 error 展示，上传替换是该帧的
    免费出口——锁内复核须按 _frame_state_is_stale 折算，失效的 running 视同非在途放行（OCR 46335009678）。"""
    import io
    from datetime import UTC, datetime, timedelta

    from starlette.datastructures import UploadFile

    from app.gateway.routers import video_gen as router

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_stale", "ai_image")
    _route_svc(svc, "ai_image")
    svc.repo.add_dirty_frame = AsyncMock()
    svc.repo.update = AsyncMock()  # touch_task → repo.update
    sb = json.loads((task_dir / "storyboard.json").read_text(encoding="utf-8"))
    sb["frames"][1].update({"regen_state": "running", "regen_state_at": (datetime.now(UTC) - timedelta(minutes=11)).isoformat(), "visual_committed": False})
    (task_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")
    png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x00\x03\x00\x01\x5c\xcd\xff\x69\x00\x00\x00\x00IEND\xaeB`\x82"
    up = UploadFile(filename="f.png", file=io.BytesIO(png), headers={"content-type": "image/png"})
    r = await router.upload_frame_visual(_make_route_request(svc), "vg_stale", 1, file=up)
    # 2026-12-04 Task 5：上传替换落操作专属文件名（frame_NNN_<uuid4 hex>{ext}）
    assert r["ok"] is True
    assert r["path"].startswith("visuals/frame_001_") and r["path"].endswith(".png")
    f = _frame(task_dir, 1)
    assert "regen_state" not in f and f["local_visual_path"] == r["path"]
    assert (task_dir / r["path"]).read_bytes() == png
    assert sorted(p.name for p in (task_dir / "visuals").iterdir() if p.name.startswith(".frame_")) == []


@pytest.mark.asyncio
async def test_upload_visual_during_batch_audio_regen_gives_dubbing_specific_409(tmp_path):
    """批量重生配音把全部帧登记进 _regen_inflight：此时上传 409 的文案要说「正在重新生成配音」，
    不能说「正在重新生成」误导用户等一个画面重生（PR #74 引入的 409 对配音轮次过宽，P3-3）。"""
    import io

    from starlette.datastructures import UploadFile

    from app.gateway.routers import video_gen as router

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_batch", "ai_image")
    _route_svc(svc, "ai_image")
    task = _ready_task("ai_image")
    task.payload = json.dumps({"engine": "auto", "audio_regen_running": True})
    svc.get_task = AsyncMock(return_value=task)
    for i in range(3):
        router._regen_inflight[_k("vg_batch", task_dir, i)] = inflight_op(task_dir, i)
    try:
        png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x00\x03\x00\x01\x5c\xcd\xff\x69\x00\x00\x00\x00IEND\xaeB`\x82"
        up = UploadFile(filename="f.png", file=io.BytesIO(png), headers={"content-type": "image/png"})
        with pytest.raises(HTTPException) as ei:
            await router.upload_frame_visual(_make_route_request(svc), "vg_batch", 1, file=up)
        assert ei.value.status_code == 409
        assert "配音" in ei.value.detail
    finally:
        for i in range(3):
            router._regen_inflight.pop(_k("vg_batch", task_dir, i), None)


# ── 2026-12-09 复核批 M2：模式不同不得「加入」在途那一轮 ────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("requested_mode,inflight_mode", [("visual_only", "audio_only"), ("audio_only", "all")])
async def test_join_inflight_with_different_mode_is_409(tmp_path, requested_mode, inflight_mode):
    """在途那一轮的模式与本次请求不同 → 409（在途条目的 aliases 不被写入、不重复派发）。
    修前「加入」按在途那一轮的 mode 返回 already_running：点「重生画面」被并入音频轮，
    调用方按 audio_only 判终态，画面这一段根本没人做，UI 却提示「配音已更新」。"""
    from app.gateway.routers.video_gen import InflightOp, RegenerateFrameRequest, _regen_inflight, regenerate_frame

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_mode_409", "ai_image")
    _route_svc(svc, "ai_image")
    svc.repo.add_dirty_frame = AsyncMock()
    svc._regenerate_frame_staged = AsyncMock(return_value={"frame_index": 1})
    gate = asyncio.Event()
    bg_task = asyncio.ensure_future(gate.wait())
    entry = InflightOp(frame_id=frame_id(task_dir, 1), frame_index=1, op_id="a" * 32, task=bg_task, mode=inflight_mode)
    _regen_inflight[_k("vg_mode_409", task_dir, 1)] = entry
    try:
        with pytest.raises(HTTPException) as ei:
            await regenerate_frame(_make_route_request(svc), "vg_mode_409", 1, RegenerateFrameRequest(mode=requested_mode))

        assert ei.value.status_code == 409
        assert "该镜正在以另一种模式重新生成，请等待完成后再操作" in ei.value.detail
        assert entry.aliases == set(), "被拒的请求不得写进在途条目的 aliases"
        assert _regen_inflight[_k("vg_mode_409", task_dir, 1)] is entry, "在途条目不得被替换"
        assert svc._regenerate_frame_staged.await_count == 0, "不得重复派发后台"
    finally:
        gate.set()
        await bg_task
        _regen_inflight.pop(_k("vg_mode_409", task_dir, 1), None)


@pytest.mark.asyncio
@pytest.mark.parametrize("inflight_mode", ["audio_only", None])
async def test_join_inflight_same_mode_still_joins(tmp_path, inflight_mode):
    """同模式（或旧登记 / 测试桩的 mode=None）仍按 D8 形状加入：already_running + round 为 null + mode 取在途那一轮。"""
    from app.gateway.routers.video_gen import InflightOp, RegenerateFrameRequest, _regen_inflight, regenerate_frame

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_mode_join", "ai_image")
    _route_svc(svc, "ai_image")
    svc.repo.add_dirty_frame = AsyncMock()
    svc._regenerate_frame_staged = AsyncMock(return_value={"frame_index": 1})
    gate = asyncio.Event()
    bg_task = asyncio.ensure_future(gate.wait())
    entry = InflightOp(frame_id=frame_id(task_dir, 1), frame_index=1, op_id="b" * 32, task=bg_task, mode=inflight_mode)
    _regen_inflight[_k("vg_mode_join", task_dir, 1)] = entry
    try:
        resp = await regenerate_frame(_make_route_request(svc), "vg_mode_join", 1, RegenerateFrameRequest(mode="audio_only"))

        expected = {"status": "already_running", "op_id": "b" * 32, "round": None, "started_at": None}
        if inflight_mode is not None:  # mode 读得到才带（与 _op_response 同口径）
            expected["mode"] = inflight_mode
        assert resp == expected
        assert entry.aliases == set(), "无 Idempotency-Key 的请求不带 key，不写 aliases"
        assert svc._regenerate_frame_staged.await_count == 0
    finally:
        gate.set()
        await bg_task
        _regen_inflight.pop(_k("vg_mode_join", task_dir, 1), None)
