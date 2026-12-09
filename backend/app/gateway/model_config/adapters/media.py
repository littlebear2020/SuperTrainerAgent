"""adapter 共用的本地媒体处理：读 WAV 头、经 ffmpeg 管道转码——都在网关进程内完成，不打上游。

只收 / 只出某一种容器的渠道靠这里与工作区通用的格式（mp3 / m4a / 视频）对接：DeepSeek 的语音识别只收
16 位 PCM WAV，语音合成只出 wav / pcm。ffmpeg 跑在专用线程池（``run_ffmpeg``），不占事件循环；输入输出都
走管道，字节不落盘。
"""

from __future__ import annotations

import re
import struct
import subprocess
from dataclasses import dataclass

from app.gateway._shared.executors import run_ffmpeg
from app.gateway.model_config.adapters.base import AdapterError

TIMEOUT_SECONDS = 120.0
#: 归一化输出的时长封顶（秒）。比各家渠道最严的时长上限略大：超限的录音转码后仍然超限，调用方的校验照样拦得住
MAX_SECONDS = 125
#: ffmpeg 的 stderr 进异常消息前的截断长度
_EXCERPT = 200
#: ``convert_audio`` 认的格式名：文件后缀形态（mp3 / wav / flac …）。它会成为 ffmpeg 的一个参数，不能让 ``-y`` 这样的东西混进来
_FORMAT_NAME = re.compile(r"^[a-z0-9]{2,8}$")
#: ``-nostdin``：管道喂输入时 ffmpeg 不能再去读终端；``-vn``：视频只取音轨
_HEAD = ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", "pipe:0", "-vn"]
_NORMALISE_ARGV = [*_HEAD, "-t", str(MAX_SECONDS), "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav", "pipe:1"]


@dataclass(frozen=True)
class WavFacts:
    """RIFF WAV 的 ``fmt `` 与 ``data`` 两个块里的事实。``data_bytes`` 是实际跟着的数据字节数——流式写出的
    文件头里 data 长度常是占位值（0 / 0xFFFFFFFF），以实际字节为准。"""

    audio_format: int  # 1 = PCM；3 = IEEE float；0xFFFE = extensible
    channels: int
    sample_rate: int
    byte_rate: int
    bits: int
    data_bytes: int


def _scan(data: bytes) -> tuple[WavFacts, int] | None:
    """读出 ``fmt `` 与 ``data`` 两个块里的事实，外加 ``data`` 块正文的起始偏移。"""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    offset = 12
    fmt: tuple[int, ...] | None = None
    while offset + 8 <= len(data):
        kind = data[offset : offset + 4]
        size = struct.unpack_from("<I", data, offset + 4)[0]
        body = offset + 8
        if kind == b"fmt ":
            if size < 16 or body + 16 > len(data):
                return None
            audio_format, channels, sample_rate, byte_rate, _block_align, bits = struct.unpack_from("<HHIIHH", data, body)
            fmt = (audio_format, channels, sample_rate, byte_rate, bits)
        elif kind == b"data":
            if fmt is None:
                return None
            available = max(len(data) - body, 0)
            data_bytes = size if 0 < size <= available else available
            return WavFacts(*fmt, data_bytes), body
        offset = body + size + size % 2
    return None


def wav_facts(data: bytes) -> WavFacts | None:
    """读 WAV 头：不是 RIFF/WAVE、``fmt `` 不是常见形态、或 ``data `` 排在 ``fmt `` 前面时返回 None。"""
    scanned = _scan(data)
    return None if scanned is None else scanned[0]


def is_pcm16_wav(data: bytes) -> bool:
    facts = wav_facts(data)
    return facts is not None and facts.audio_format == 1 and facts.bits == 16 and facts.data_bytes > 0


def wav_duration_ms(data: bytes) -> int | None:
    facts = wav_facts(data)
    if facts is None or facts.byte_rate <= 0:
        return None
    return facts.data_bytes * 1000 // facts.byte_rate


def pcm16_mono(data: bytes) -> tuple[bytes, int] | None:
    """单声道 16 位 PCM WAV → (去掉头的原始 PCM, 采样率)；不是这种形态（或没有数据）返回 None。

    ``data`` 块的起始偏移按头里实际的块算：ffmpeg 从管道写出的 WAV 在 ``fmt `` 与 ``data `` 之间还有 ``LIST`` 块，
    不能按固定的 44 字节切。
    """
    scanned = _scan(data)
    if scanned is None:
        return None
    facts, body = scanned
    if facts.audio_format != 1 or facts.bits != 16 or facts.channels != 1 or facts.data_bytes <= 0:
        return None
    return data[body : body + facts.data_bytes], facts.sample_rate


def pcm16_to_wav(data: bytes, *, sample_rate: int, channels: int = 1) -> bytes:
    """一段 16 位 PCM 加上 44 字节的 WAV 头。"""
    block_align = channels * 2
    fmt_chunk = struct.pack("<IHHIIHH", 16, 1, channels, sample_rate, sample_rate * block_align, block_align, 16)
    return b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt " + fmt_chunk + b"data" + struct.pack("<I", len(data)) + data


def _run_ffmpeg(argv: list[str], data: bytes) -> bytes:
    """同步函数：经 ``run_ffmpeg`` 丢到专用线程池。失败一律转成 ``AdapterError``，不把 ``CalledProcessError`` 之类抛给分发层。"""
    try:
        proc = subprocess.run(argv, input=data, capture_output=True, timeout=TIMEOUT_SECONDS)
    except FileNotFoundError as exc:
        # 网关环境的问题（镜像里本该有 ffmpeg）：不是换一条绑定就能绕过的，直接报出来
        raise AdapterError("网关没有可用的 ffmpeg，无法转换音频格式。") from exc
    except subprocess.TimeoutExpired as exc:
        raise AdapterError(f"ffmpeg 转码超时（{TIMEOUT_SECONDS:g} 秒）。", status_code=504, retryable=True) from exc
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", "replace").strip()
        # 多半是输入本身解不了码（损坏的文件、不认识的容器）：换一条绑定也是同样的输入
        raise AdapterError(f"ffmpeg 转码失败：{stderr[-_EXCERPT:] if stderr else '（没有错误输出）'}")
    if not proc.stdout:
        raise AdapterError("ffmpeg 转码没有产出音频。")
    return proc.stdout


async def to_pcm16_wav(data: bytes, *, max_seconds: float = MAX_SECONDS) -> bytes:
    """任意容器（mp3 / m4a / ogg / 视频…）→ 16 kHz 单声道 16 位 PCM WAV，输出封顶在 ``max_seconds`` 秒。

    封顶只是为了让几小时的录音不至于把整段 PCM 灌进内存；时长上限由调用方按自己的渠道在转码后校验——默认值
    比各家渠道最严的时长上限略大，超限的录音转码后仍然超限。渠道自己的上限更宽时把封顶一起放宽，否则长录音会被
    悄悄截掉一截。
    """
    argv = _NORMALISE_ARGV if max_seconds == MAX_SECONDS else [*_HEAD, "-t", f"{max_seconds:g}", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav", "pipe:1"]
    return await run_ffmpeg(_run_ffmpeg, argv, data)


async def convert_audio(data: bytes, output_format: str) -> bytes:
    """换容器 / 编码（如 wav → mp3）。"""
    if not _FORMAT_NAME.fullmatch(output_format):
        raise AdapterError(f"不支持的音频格式 {output_format!r}。")
    # 输出选项必须排在输出地址前面：放到 ``pipe:1`` 之后就成了「下一个输出」的选项，ffmpeg 会报没有输出
    return await run_ffmpeg(_run_ffmpeg, [*_HEAD, "-f", output_format, "pipe:1"], data)


__all__ = ["MAX_SECONDS", "TIMEOUT_SECONDS", "WavFacts", "convert_audio", "is_pcm16_wav", "pcm16_mono", "pcm16_to_wav", "to_pcm16_wav", "wav_duration_ms", "wav_facts"]
