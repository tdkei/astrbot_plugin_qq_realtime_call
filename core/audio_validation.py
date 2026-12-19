"""Reference-audio duration checks shared by validation, scanning, and preview."""

from __future__ import annotations

import logging
import math
import wave
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

REFERENCE_AUDIO_MIN_SECONDS = 3.0
REFERENCE_AUDIO_MAX_SECONDS = 10.0


class AudioDurationError(ValueError):
    """The file exists but its audio duration could not be determined."""


def probe_audio_duration(path: str | Path) -> float:
    """Return the duration of an audio file in seconds.

    ``soundfile`` reads headers for WAV/FLAC/OGG/MP3 and is already a plugin
    dependency. For plain WAV files an stdlib ``wave`` fallback keeps the
    validation usable in a minimal test environment.
    """

    file = Path(path)
    try:
        import soundfile as sf  # type: ignore[import-not-found]

        info = sf.info(str(file))
        duration = float(info.duration)
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("音频时长无效")
        return duration
    except Exception as sf_error:
        try:
            with wave.open(str(file), "rb") as wav:
                rate = float(wav.getframerate())
                if not math.isfinite(rate) or rate <= 0:
                    raise ValueError("音频采样率无效")
                duration = wav.getnframes() / rate
                if not math.isfinite(duration) or duration <= 0:
                    raise ValueError("音频时长无效")
                return duration
        except Exception as wave_error:
            raise AudioDurationError(
                f"无法读取音频时长：{Path(file).name}（"
                f"{type(sf_error).__name__}: {sf_error}; "
                f"{type(wave_error).__name__}: {wave_error}）"
            ) from wave_error


def audio_duration_info(path: str | Path) -> dict[str, Any]:
    """Return serializable duration information without raising."""

    try:
        duration = probe_audio_duration(path)
    except Exception as exc:
        return {
            "duration_seconds": None,
            "duration_ok": False,
            "duration_error": str(exc),
        }
    valid = REFERENCE_AUDIO_MIN_SECONDS <= duration <= REFERENCE_AUDIO_MAX_SECONDS
    return {
        "duration_seconds": round(duration, 3),
        "duration_ok": valid,
        "duration_error": None
        if valid
        else (
            f"参考音频时长必须为 {REFERENCE_AUDIO_MIN_SECONDS:g}~"
            f"{REFERENCE_AUDIO_MAX_SECONDS:g} 秒（当前 {duration:.2f} 秒）"
        ),
    }


def reference_duration_error(path: str | Path) -> str | None:
    """Human-readable error, or None when the reference audio is valid."""

    info = audio_duration_info(path)
    error = info.get("duration_error")
    return str(error) if error else None


def filter_reference_audio_registry(registry: Any) -> tuple[Any, list[tuple[Any, str]]]:
    """Drop *existing* references whose duration violates the 3–10s rule.

    Missing paths are kept here: the overlay already has its own missing-file
    fallback and unit tests commonly build configs with placeholder paths.
    A file that exists but is unreadable is dropped with a warning because
    neither GPT-SoVITS nor the user can use it as reference audio.
    """

    keep = []
    dropped: list[tuple[Any, str]] = []
    for entry in registry.entries:
        path = str(getattr(entry, "ref_audio_path", "") or "")
        try:
            exists = bool(path) and Path(path).is_file()
        except OSError:
            exists = False
        if exists:
            error = reference_duration_error(path)
            if error:
                dropped.append((entry, error))
                continue
        keep.append(entry)
    if not dropped:
        return registry, []
    return type(registry)(keep), dropped
