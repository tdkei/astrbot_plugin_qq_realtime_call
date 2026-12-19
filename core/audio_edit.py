"""FFmpeg-backed reference audio editing and waveform-node analysis."""

from __future__ import annotations

import importlib
import logging
import math
import os
import shutil
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from .audio_validation import (
    REFERENCE_AUDIO_MAX_SECONDS,
    REFERENCE_AUDIO_MIN_SECONDS,
    probe_audio_duration,
)

logger = logging.getLogger(__name__)

ANALYSIS_SAMPLE_RATE = 16000
_MAX_NODES = 120
_CREATIONFLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class AudioEditError(RuntimeError):
    """Editing/analysis failed in a user-correctable way."""


class FFmpegNotAvailableError(AudioEditError):
    """FFmpeg is not installed or cannot be located."""


def find_ffmpeg() -> str:
    """Return an ffmpeg executable path, or an empty string when missing."""

    candidates: list[str] = []
    override = str(os.environ.get("QQ_CALL_FFMPEG_PATH") or "").strip()
    if override:
        candidates.append(override)
    for name in ("ffmpeg", "ffmpeg.exe"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    try:
        import imageio_ffmpeg  # type: ignore[import-not-found]

        found = imageio_ffmpeg.get_ffmpeg_exe()
        if found:
            candidates.append(str(found))
    except Exception:
        pass
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate:
            continue
        try:
            path = Path(candidate).expanduser().resolve()
        except OSError:
            continue
        key = str(path).casefold()
        if key in seen:
            continue
        seen.add(key)
        if path.is_file():
            return str(path)
    return ""


def ffmpeg_status() -> dict[str, Any]:
    path = find_ffmpeg()
    return {
        "installed": bool(path),
        "path": path,
        "installer": "pip imageio-ffmpeg",
    }


def _tail(text: str, limit: int = 1200) -> str:
    cleaned = " ".join(str(text or "").split())
    return cleaned[-limit:]


def install_ffmpeg_package(timeout: float = 600.0) -> dict[str, Any]:
    """Install imageio-ffmpeg into the current AstrBot Python (after consent)."""

    existing = find_ffmpeg()
    if existing:
        return {"installed": True, "path": existing}
    try:
        command = [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-input",
            "imageio-ffmpeg>=0.6",
        ]
        logger.info("[voice-call] 正在自动安装 FFmpeg（imageio-ffmpeg）：%s", " ".join(command))
        try:
            completed = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=_CREATIONFLAGS,
            )
        except subprocess.TimeoutExpired as exc:
            raise AudioEditError("自动安装 FFmpeg 超时，请检查网络或稍后重试") from exc
        except OSError as exc:
            raise AudioEditError(f"无法启动 pip 安装 FFmpeg：{exc}") from exc
        if completed.returncode != 0:
            raise AudioEditError(
                "自动安装 FFmpeg 失败（pip 退出码 "
                f"{completed.returncode}）：{_tail(completed.stdout)}"
            )
    except AudioEditError:
        raise
    except Exception as exc:
        raise AudioEditError(f"自动安装 FFmpeg 失败：{type(exc).__name__}: {exc}") from exc
    importlib.invalidate_caches()
    found = find_ffmpeg()
    if not found:
        raise AudioEditError(
            "imageio-ffmpeg 已安装，但仍找不到 ffmpeg 可执行文件；"
            "请重启 AstrBot 或手动安装 FFmpeg 并加入 PATH"
        )
    logger.info("[voice-call] FFmpeg 安装完成：%s", found)
    return {"installed": True, "path": found}


def _run_ffmpeg(ffmpeg: str, arguments: list[str], timeout: float = 120.0) -> subprocess.CompletedProcess:
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", *arguments]
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=_CREATIONFLAGS,
        )
    except subprocess.TimeoutExpired as exc:
        raise AudioEditError("FFmpeg 处理超时") from exc
    except OSError as exc:
        raise AudioEditError(f"无法启动 FFmpeg：{exc}") from exc
    if result.returncode != 0:
        error_text = _tail(result.stderr.decode("utf-8", errors="replace"))
        raise AudioEditError(f"FFmpeg 处理失败：{error_text}")
    return result


def _decode_mono(path: Path, ffmpeg: str) -> np.ndarray:
    result = _run_ffmpeg(
        ffmpeg,
        [
            "-i",
            str(path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(ANALYSIS_SAMPLE_RATE),
            "-f",
            "f32le",
            "pipe:1",
        ],
    )
    if not result.stdout:
        raise AudioEditError(f"FFmpeg 未解码出音频：{path.name}")
    samples = np.frombuffer(result.stdout, dtype="<f4")
    if samples.size == 0:
        raise AudioEditError(f"FFmpeg 未解码出音频：{path.name}")
    return samples.astype(np.float32, copy=False)


def _to_dbfs(value: float) -> float:
    if value <= 0.0 or not math.isfinite(value):
        return -100.0
    return round(max(-100.0, 20.0 * math.log10(value)), 1)


def analyze_reference_audio(
    path: str | Path,
    *,
    ffmpeg_path: str = "",
) -> dict[str, Any]:
    """Decode reference audio with FFmpeg and compute per-node RMS/peak levels."""

    source = Path(path)
    if not source.is_file():
        raise AudioEditError(f"参考音频不存在：{source}")
    ffmpeg = ffmpeg_path or find_ffmpeg()
    if not ffmpeg:
        raise FFmpegNotAvailableError("未检测到 FFmpeg，请同意自动安装")
    samples = _decode_mono(source, ffmpeg)
    duration = samples.size / float(ANALYSIS_SAMPLE_RATE)
    if duration <= 0:
        raise AudioEditError("参考音频为空")
    node_seconds = 0.1 if duration <= 12 else round(math.ceil(duration / _MAX_NODES * 10) / 10, 1)
    node_seconds = max(0.05, node_seconds)
    node_samples = max(1, int(round(node_seconds * ANALYSIS_SAMPLE_RATE)))
    nodes: list[dict[str, Any]] = []
    peak_value = 0.0
    for start_index in range(0, samples.size, node_samples):
        segment = samples[start_index : start_index + node_samples]
        if segment.size == 0:
            continue
        rms = float(np.sqrt(np.mean(np.square(segment, dtype=np.float64))))
        peak = float(np.max(np.abs(segment))) if segment.size else 0.0
        peak_value = max(peak_value, peak)
        nodes.append(
            {
                "index": len(nodes),
                "start": round(start_index / float(ANALYSIS_SAMPLE_RATE), 3),
                "end": round(min(duration, (start_index + segment.size) / float(ANALYSIS_SAMPLE_RATE)), 3),
                "rms_dbfs": _to_dbfs(rms),
                "peak_dbfs": _to_dbfs(peak),
            }
        )
    return {
        "duration_seconds": round(duration, 3),
        "node_seconds": node_seconds,
        "node_count": len(nodes),
        "nodes": nodes,
        "peak_dbfs": _to_dbfs(peak_value),
        "analysis_sample_rate": ANALYSIS_SAMPLE_RATE,
    }


def _finite_float(value: Any, label: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise AudioEditError(f"{label}必须是数字") from exc
    if not math.isfinite(number):
        raise AudioEditError(f"{label}必须是有限数字")
    return number


def _unique_path(path: Path, suffix: str = "") -> Path:
    if not path.exists():
        return path
    stem = path.stem + suffix
    for number in range(2, 10000):
        candidate = path.with_name(f"{stem}_{number}{path.suffix}")
        if not candidate.exists():
            return candidate
    raise AudioEditError("无法生成唯一的输出文件名")


def apply_reference_edit(
    path: str | Path,
    *,
    start: Any,
    end: Any,
    volume_db: Any = 0.0,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Trim an audio range and optionally adjust gain using FFmpeg.

    The resulting file must satisfy the same 3–10 second reference rule. By
    default a new file is written next to the original; with ``overwrite``
    the original is replaced only after a valid result is produced and a
    timestamped backup has been made.
    """

    source = Path(path)
    if not source.is_file():
        raise AudioEditError(f"参考音频不存在：{source}")
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise FFmpegNotAvailableError("未检测到 FFmpeg，请同意自动安装")
    start_value = _finite_float(start, "开始时间")
    end_value = _finite_float(end, "结束时间")
    volume_value = _finite_float(volume_db, "音量增益")
    if volume_value < -30.0 or volume_value > 30.0:
        raise AudioEditError("音量增益必须在 -30~30 dB 之间")
    source_duration = probe_audio_duration(source)
    if start_value < 0:
        raise AudioEditError("开始时间不能小于 0")
    if end_value <= start_value:
        raise AudioEditError("结束时间必须大于开始时间")
    if start_value >= source_duration:
        raise AudioEditError("开始时间不能超过原音频时长")
    if end_value > source_duration + 0.02:
        raise AudioEditError(
            f"结束时间 {end_value:.2f} 秒超过原音频时长 {source_duration:.2f} 秒"
        )
    end_value = min(end_value, source_duration)
    selection = end_value - start_value
    if selection < REFERENCE_AUDIO_MIN_SECONDS - 1e-4 or selection > REFERENCE_AUDIO_MAX_SECONDS + 1e-4:
        raise AudioEditError(
            f"修改后的音频时长必须在 {REFERENCE_AUDIO_MIN_SECONDS:g}~"
            f"{REFERENCE_AUDIO_MAX_SECONDS:g} 秒之间（当前选区 {selection:.2f} 秒）"
        )
    suffix = source.suffix or ".wav"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    temporary = source.with_name(f".qqcall-edit-{uuid.uuid4().hex}{suffix}")
    backup: Path | None = None
    target: Path
    if overwrite:
        target = source
    else:
        target = _unique_path(source.with_name(f"{source.stem}_edit_{stamp}{suffix}"))
    arguments = [
        "-y",
        "-i",
        str(source),
        "-ss",
        f"{start_value:.3f}",
        "-t",
        f"{selection:.3f}",
    ]
    if abs(volume_value) > 1e-9:
        arguments.extend(["-af", f"volume={volume_value:g}dB"])
    arguments.extend(["-vn", "-map_metadata", "-1", str(temporary)])
    try:
        _run_ffmpeg(ffmpeg, arguments)
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise AudioEditError("FFmpeg 未生成有效的音频文件")
        result_duration = probe_audio_duration(temporary)
        if result_duration < REFERENCE_AUDIO_MIN_SECONDS or result_duration > REFERENCE_AUDIO_MAX_SECONDS:
            raise AudioEditError(
                f"FFmpeg 生成的音频时长 {result_duration:.2f} 秒不符合 "
                f"{REFERENCE_AUDIO_MIN_SECONDS:g}~{REFERENCE_AUDIO_MAX_SECONDS:g} 秒限制"
            )
        if overwrite:
            backup = _unique_path(source.with_name(f"{source.name}.bak-{stamp}"))
            shutil.copy2(source, backup)
            os.replace(temporary, source)
        else:
            os.replace(temporary, target)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    analysis = analyze_reference_audio(target, ffmpeg_path=ffmpeg)
    return {
        "path": target.as_posix(),
        "overwritten": bool(overwrite),
        "backup_path": backup.as_posix() if backup is not None else None,
        **analysis,
    }
