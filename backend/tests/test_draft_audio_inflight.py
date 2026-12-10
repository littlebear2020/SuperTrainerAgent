"""草稿配音防重（2026-12-09 帧身份复核批 N3）。

修前 ``trigger_draft_audio`` 裸 ``asyncio.create_task``、无防重：手动触发与草稿管线自动配音
（``service.py`` 的 draft 分支）可同时在途 → 两次付费 TTS + 两次 payload 写；与 ``/render`` 的
「启动中」窗口也无互斥。薄壳 ``_generate_draft_audio`` 按 task_id 去重，``finally`` 释放登记。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

U = "test-user-autouse"
_WAIT = 5


def _make_service(tmp_path):
    from app.gateway.video_gen.config import VideoGenConfig
    from app.gateway.video_gen.providers.registry import ProviderRegistry
    from app.gateway.video_gen.service import VideoGenService

    cfg = VideoGenConfig(qihu_api_key="t")
    return VideoGenService(repo=MagicMock(), config=cfg, providers=ProviderRegistry(cfg), storage_dir=str(tmp_path), sandbox_provider=AsyncMock())


def _task_dir(tmp_path, task_id: str) -> Path:
    d = tmp_path / U / "tasks" / task_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _make_request(svc):
    class _Req:
        class app:
            class state:
                video_gen_service = svc

    return _Req()


@pytest.mark.asyncio
async def test_generate_draft_audio_skips_duplicate(tmp_path):
    """同一 task 并发触发两次 → impl 只被调用 1 次（第二次直接返回，不开第二次付费 TTS）。"""
    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_dup")
    entered, release = asyncio.Event(), asyncio.Event()
    calls: list[str] = []

    async def _impl(task_id, task_dir_, user_id=None):
        calls.append(task_id)
        entered.set()
        await release.wait()

    svc._generate_draft_audio_impl = _impl
    first = asyncio.create_task(svc._generate_draft_audio("vg_dup", task_dir))
    try:
        await asyncio.wait_for(entered.wait(), _WAIT)
        assert svc._draft_audio_inflight == {"vg_dup"}, "在途期间登记须在位"

        await asyncio.wait_for(svc._generate_draft_audio("vg_dup", task_dir), _WAIT)  # 第二次：立即返回
        assert calls == ["vg_dup"], "重复触发不得再进 impl"
    finally:
        release.set()
        await asyncio.gather(first, return_exceptions=True)

    assert svc._draft_audio_inflight == set(), "结束后登记须摘除"


@pytest.mark.asyncio
async def test_trigger_draft_audio_returns_already_running(tmp_path):
    """手动 POST /generate-audio 时草稿配音已在途 → 200 ``{"status": "already_running"}``
    （与 preview_all 的 already_running 同惯例：前端 onSuccess 只 invalidate，不会弹「失败」）。"""
    from app.gateway.routers import video_gen as vg

    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_already")
    svc.get_task = AsyncMock(return_value=SimpleNamespace(status="draft", task_type="ai_image", payload="{}"))
    svc._active_tasks = {}
    entered, release = asyncio.Event(), asyncio.Event()

    async def _impl(task_id, task_dir_, user_id=None):
        entered.set()
        await release.wait()

    svc._generate_draft_audio_impl = _impl
    first = asyncio.create_task(svc._generate_draft_audio("vg_already", task_dir))
    try:
        await asyncio.wait_for(entered.wait(), _WAIT)

        resp = await vg.trigger_draft_audio("vg_already", _make_request(svc))

        assert resp == {"status": "already_running"}
    finally:
        release.set()
        await asyncio.gather(first, return_exceptions=True)


@pytest.mark.asyncio
async def test_draft_audio_inflight_released_after_failure(tmp_path):
    """impl 抛异常 → 登记仍被摘除（``finally``）→ 再次触发正常执行，不留永久「已在途」。"""
    svc = _make_service(tmp_path)
    task_dir = _task_dir(tmp_path, "vg_fail")

    async def _boom(task_id, task_dir_, user_id=None):
        raise RuntimeError("tts down")

    svc._generate_draft_audio_impl = _boom
    with pytest.raises(RuntimeError):
        await svc._generate_draft_audio("vg_fail", task_dir)

    assert svc._draft_audio_inflight == set(), "失败后登记须摘除"

    calls: list[str] = []

    async def _ok(task_id, task_dir_, user_id=None):
        calls.append(task_id)

    svc._generate_draft_audio_impl = _ok
    await svc._generate_draft_audio("vg_fail", task_dir)
    assert calls == ["vg_fail"], "失败后再次触发须正常执行"
