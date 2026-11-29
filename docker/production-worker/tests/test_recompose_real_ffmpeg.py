"""PR1 Task 3（2026-11-29 单镜重生计划 §5）：用真实 Worker + FFmpeg 行为证明「重新合成」不是假成功。

- 增量重合成 changed_frames=[1]：只重建镜 1 的 segment；旧 output 一直保留到拼接完成（最终替换前）；
  新 output 与初版哈希不同，各镜中点抽帧颜色属于新输入（内容级回归，不只看状态）。
  注：mp4→mp4 的最终步（``_ffmpeg_convert_format`` faststart）是同 inode 原地重写，``_finalize_output`` 的
  原子替换只覆盖非 mp4 路径——已登记 backlog，本批不改 worker 生产实现。
- 失败注入点统一用拼接阶段（``_ffmpeg_concat`` 抛异常）：任务 failed、旧 output 失败前后哈希一致
  且仍可解码、dirty 未清、错误原因可读。**不用**交付校验接缝——``_validate_deliverable`` 在 pipeline
  返回后才调用，此时 ``_finalize_output`` 已替换 output，在那里注入会得到"旧 output 保留"的假红。
- 对照：字幕烧录失败 → 任务仍完成且 ``subtitle_status=failed`` 可见（E2 降级设计，不在本批改为整任务失败）。

CI/本地无 ffmpeg 时 skip（不 fail）。运行方式：``backend/.venv/bin/python -m pytest tests/ -q``。
"""

import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import pipelines._ffmpeg_helpers as helpers  # noqa: E402
import pipelines.video_gen_ai_visual as mod  # noqa: E402
import worker  # noqa: E402

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
pytestmark = pytest.mark.skipif(not FFMPEG or not FFPROBE, reason="ffmpeg/ffprobe not installed — real-ffmpeg recompose test skipped")

COLORS = ("red", "green", "blue")  # 镜 0/1/2 初版
RGB = {"red": (255, 0, 0), "green": (0, 128, 0), "blue": (0, 0, 255), "yellow": (255, 255, 0)}
TASK_ID = "t_recompose"


def _color_png(path: Path, color: str) -> None:
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"color=c={color}:s=320x240:r=1", "-frames:v", "1", str(path)], capture_output=True, timeout=60, check=True)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _probe_ok(path: Path) -> bool:
    out = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)], capture_output=True, timeout=30)
    return out.returncode == 0 and b"video" in out.stdout


def _frame_rgb(video: Path, t: float) -> tuple[int, int, int]:
    """t 秒处整帧缩成 1 像素取平均（纯色帧即该色）。"""
    out = subprocess.run([FFMPEG, "-v", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1", "-vf", "scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, timeout=60, check=True)
    return tuple(out.stdout[:3])


def _close(actual: tuple[int, int, int], expected: tuple[int, int, int], tol: int = 40) -> bool:
    return all(abs(a - b) <= tol for a, b in zip(actual, expected))


def _payload(colors: dict[int, str], **over) -> dict:
    frames = [{"index": i, "visual_url": None, "visual_type": "image", "duration": 2.0, "narration": f"n{i}", "local_visual_path": f"visuals/img_{i:04d}.png"} for i in range(3)]
    # recompose_only：gateway 重合成 payload 的标记——worker 成功后据此清 dirty（process_task R5）
    p = {"frames": frames, "config": {"width": 320, "height": 240, "transition": "none"}, "subtitle_path": None, "audio_concat_path": None, "quality": "draft", "output_format": "mp4", "recompose_only": True}
    p.update(over)
    return p


def _write_images(task_dir: Path, colors: dict[int, str]) -> None:
    visuals = task_dir / "visuals"
    visuals.mkdir(parents=True, exist_ok=True)
    for i, color in colors.items():
        _color_png(visuals / f"img_{i:04d}.png", color)


def _seed(db: str, payload: dict, dirty: str = "[1]") -> None:
    conn = sqlite3.connect(db)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS unified_tasks (
            id TEXT PRIMARY KEY, user_id TEXT, domain TEXT, task_type TEXT,
            status TEXT, progress INTEGER DEFAULT 0, payload TEXT, result TEXT,
            error_message TEXT, claimed_by TEXT, claimed_at TEXT,
            lease_expires_at TEXT, retry_count INTEGER DEFAULT 0,
            dirty_frames TEXT DEFAULT '[]', priority INTEGER DEFAULT 0,
            title TEXT, thumbnail_url TEXT,
            created_at TEXT, updated_at TEXT)"""
    )
    conn.execute("INSERT OR REPLACE INTO unified_tasks (id,user_id,domain,task_type,status,payload,claimed_by,dirty_frames) VALUES (?,?,?,?,?,?,?,?)", (TASK_ID, "u1", "video_gen", "ai_image", "composing", json.dumps(payload), worker.WORKER_ID, dirty))
    conn.commit()
    conn.close()


def _row(db: str) -> sqlite3.Row:
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM unified_tasks WHERE id=?", (TASK_ID,)).fetchone()
    conn.close()
    return row


def _run(tmp_path: Path, payload: dict, db: str) -> sqlite3.Row:
    """走真实 worker._run_task → process_task → compose_ai_visual（真 ffmpeg，无 mock）。"""
    _seed(db, payload)
    worker._run_task({"id": TASK_ID, "user_id": "u1", "domain": "video_gen", "task_type": "ai_image", "payload": json.dumps(payload)})
    return _row(db)


@pytest.fixture()
def _worker_env(tmp_path, monkeypatch):
    db = str(tmp_path / "t.db")
    monkeypatch.setattr(worker, "DB_PATH", db)
    monkeypatch.setattr(worker, "STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(worker, "_DOMAIN_STORAGE", {"video_gen": str(tmp_path)})
    (tmp_path / "u1" / "tasks" / TASK_ID).mkdir(parents=True)
    return db


def test_incremental_recompose_rebuilds_only_frame_one_and_replaces_output_content(tmp_path, _worker_env):
    task_dir = tmp_path / "u1" / "tasks" / TASK_ID
    _write_images(task_dir, dict(enumerate(COLORS)))

    row = _run(tmp_path, _payload(COLORS), _worker_env)
    assert row["status"] == "ready", row["error_message"]
    output = task_dir / "output.mp4"
    v1 = _sha(output)
    segs = {i: task_dir / "segments" / f"seg_{i:03d}.mp4" for i in range(3)}
    assert all(p.exists() and p.stat().st_size > 1024 for p in segs.values()), "初版须落 segments 缓存（增量前提）"
    before = {i: (p.stat().st_mtime_ns, _sha(p)) for i, p in segs.items()}
    assert [_close(_frame_rgb(output, t), RGB[c]) for t, c in zip((1.0, 3.0, 5.0), COLORS)] == [True] * 3, "初版各镜中点颜色"

    # 镜 1 换成黄色 → 增量重合成只重建镜 1
    _color_png(task_dir / "visuals" / "img_0001.png", "yellow")
    seen_at_concat: list[str] = []
    real_concat = mod._ffmpeg_concat

    def _concat_spy(segs_, out, **kw):
        seen_at_concat.append(_sha(output))  # 拼接时旧 output 必须仍在
        return real_concat(segs_, out, **kw)

    with patch.object(mod, "_ffmpeg_concat", side_effect=_concat_spy):
        row = _run(tmp_path, _payload(COLORS, incremental=True, changed_frames=[1]), _worker_env)
    assert row["status"] == "ready", row["error_message"]
    assert row["dirty_frames"] == "[]", "成功重合成后清 dirty"

    after = {i: (p.stat().st_mtime_ns, _sha(p)) for i, p in segs.items()}
    assert after[0] == before[0] and after[2] == before[2], "未变更镜的 segment 不得重建"
    assert after[1][1] != before[1][1], "镜 1 segment 须按新输入重建"
    assert seen_at_concat and seen_at_concat[0] == v1, "旧 output 须保留到拼接完成（最终替换前）"
    v2 = _sha(output)
    assert v2 != v1, "新成片须与初版不同"
    assert [_close(_frame_rgb(output, t), RGB[c]) for t, c in zip((1.0, 3.0, 5.0), ("red", "yellow", "blue"))] == [True] * 3, "成片各镜中点颜色须属于新输入"


def test_concat_failure_keeps_old_output_decodable_and_dirty(tmp_path, _worker_env):
    task_dir = tmp_path / "u1" / "tasks" / TASK_ID
    _write_images(task_dir, dict(enumerate(COLORS)))
    assert _run(tmp_path, _payload(COLORS), _worker_env)["status"] == "ready"
    output = task_dir / "output.mp4"
    v1 = _sha(output)

    _color_png(task_dir / "visuals" / "img_0001.png", "yellow")
    with patch.object(mod, "_ffmpeg_concat", side_effect=RuntimeError("concat exploded")):
        row = _run(tmp_path, _payload(COLORS, incremental=True, changed_frames=[1]), _worker_env)

    assert row["status"] == "failed"
    assert "concat exploded" in (row["error_message"] or ""), "错误原因须可读"
    assert row["dirty_frames"] == "[1]", "失败不得清 dirty（用户可重试）"
    assert _sha(output) == v1 and _probe_ok(output), "失败须保留上一份成片且仍可解码"
    assert not (task_dir / "output.mp4.tmp").exists()


def test_subtitle_burn_failure_degrades_to_completed_with_status_failed(tmp_path, _worker_env):
    """对照（E2 设计）：字幕烧录失败 → 任务仍完成，subtitle_status=failed 可见——本批不改这条降级策略。"""
    task_dir = tmp_path / "u1" / "tasks" / TASK_ID
    _write_images(task_dir, dict(enumerate(COLORS)))
    bad_srt = task_dir / "subtitle.srt"
    bad_srt.write_text("this is not an srt at all\n\xff\xfe garbage", encoding="utf-8", errors="ignore")

    with patch.object(helpers, "_burn_subtitles", return_value=(False, "libass exploded")):
        row = _run(tmp_path, _payload(COLORS, subtitle_path=str(bad_srt)), _worker_env)

    assert row["status"] == "ready", row["error_message"]
    status = json.loads((task_dir / "subtitle_status.json").read_text(encoding="utf-8"))
    assert status["status"] == "failed" and "libass exploded" in status.get("error", "")
    assert _probe_ok(task_dir / "output.mp4")
