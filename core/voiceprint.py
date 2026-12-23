"""Local speaker-embedding storage and enrollment helpers.

Only the normalized embedding is stored on disk.  Enrollment audio stays in
memory and is discarded as soon as the embedding has been extracted.
"""

from __future__ import annotations

import io
import json
import math
import os
import threading
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np

from .audio_io import _import_soundcard, resolve_microphone
from .vad import to_int16_mono


VOICEPRINT_MODEL_FILENAME = (
    "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
)
VOICEPRINT_MODEL_ID = "3dspeaker_campplus_sv_zh-cn_16k_common"
VOICEPRINT_SAMPLE_RATE = 16000
VOICEPRINT_ENROLL_SECONDS = 5.0
VOICEPRINT_MIC_BATCH_MAX_CLIPS = 8
VOICEPRINT_CONSENT_WAIT_SECONDS = 10.0
VOICEPRINT_MAX_FILES = 8
VOICEPRINT_FILE_MAX_BYTES = 50 * 1024 * 1024
VOICEPRINT_FILE_MAX_SECONDS = 60.0
VOICEPRINT_FILE_TOTAL_MAX_SECONDS = 120.0
VOICEPRINT_FILE_MIN_VOICED_MS = 500
VOICEPRINT_FILE_EXTENSIONS = {
    ".wav",
    ".mp3",
    ".flac",
    ".ogg",
    ".m4a",
    ".aac",
    ".wma",
}


class VoiceprintError(RuntimeError):
    """Local voiceprint model, recording or enrollment failed."""


def default_voiceprint_model_path(data_dir: str | Path) -> Path:
    return (
        Path(data_dir)
        / "assistant"
        / "models"
        / VOICEPRINT_MODEL_FILENAME
    )


def default_voiceprint_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / "assistant" / "voiceprint.json"


def normalize_embedding(value: Any) -> np.ndarray:
    vector = np.asarray(value, dtype=np.float32).reshape(-1)
    if vector.size == 0:
        raise VoiceprintError("声纹特征为空")
    if not np.all(np.isfinite(vector)):
        raise VoiceprintError("声纹特征包含无效数值")
    norm = float(np.linalg.norm(vector))
    if not math.isfinite(norm) or norm <= 0.0:
        raise VoiceprintError("声纹特征长度无效")
    return vector / norm


def cosine_similarity(left: Any, right: Any) -> float:
    a = np.asarray(left, dtype=np.float32).reshape(-1)
    b = np.asarray(right, dtype=np.float32).reshape(-1)
    if a.size == 0 or a.size != b.size:
        return 0.0
    scale = float(np.linalg.norm(a) * np.linalg.norm(b))
    if not math.isfinite(scale) or scale <= 0.0:
        return 0.0
    return float(np.dot(a, b) / scale)


def combine_voiceprint_embeddings(embeddings: list[Any]) -> np.ndarray:
    """Average normalized sample embeddings into one local voiceprint."""

    normalized = [normalize_embedding(value) for value in embeddings if value is not None]
    if not normalized:
        raise VoiceprintError("没有可用于声纹录入的音频样本")
    size = normalized[0].size
    if any(item.size != size for item in normalized):
        raise VoiceprintError("声纹样本的特征维度不一致")
    combined = np.mean(np.stack(normalized, axis=0), axis=0)
    return normalize_embedding(combined)


class VoiceprintStore:
    """Single local voiceprint profile.  No raw audio is ever stored here."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def exists(self) -> bool:
        return self.path.is_file()

    def load_metadata(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {}
        return value if isinstance(value, dict) else {}

    def load(self) -> np.ndarray | None:
        value = self.load_metadata()
        raw = value.get("embedding")
        if not isinstance(raw, list) or not raw:
            return None
        try:
            return normalize_embedding(raw)
        except VoiceprintError:
            return None

    def save(self, embedding: Any) -> None:
        vector = normalize_embedding(embedding)
        payload = {
            "version": 1,
            "model": VOICEPRINT_MODEL_ID,
            "dimension": int(vector.size),
            "created_at": time.time(),
            "embedding": [float(item) for item in vector.tolist()],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        temp.write_text(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        os.replace(temp, self.path)

    def delete(self) -> bool:
        if not self.path.exists():
            return False
        try:
            self.path.unlink()
            return True
        except OSError as exc:
            raise VoiceprintError(f"删除声纹失败：{exc}") from exc


class SpeakerEmbedder:
    """Thin wrapper around sherpa-onnx's CAM++ speaker extractor."""

    def __init__(self, model_path: str | Path, *, num_threads: int = 1) -> None:
        self.model_path = Path(model_path)
        if not self.model_path.is_file():
            raise VoiceprintError(
                "未找到本地声纹模型，请将 CAM++ ONNX 模型放到："
                f"{self.model_path}"
            )
        try:
            import sherpa_onnx
        except Exception as exc:
            raise VoiceprintError(
                "未安装 sherpa-onnx，无法进行本地声纹验证"
            ) from exc
        config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(self.model_path),
            num_threads=max(1, int(num_threads)),
            debug=False,
            provider="cpu",
        )
        try:
            if not config.validate():
                raise VoiceprintError("声纹模型配置无效")
            self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
        except VoiceprintError:
            raise
        except Exception as exc:
            raise VoiceprintError(f"声纹模型加载失败：{exc}") from exc
        self._lock = threading.Lock()
        self.dimension = int(self._extractor.dim)

    @staticmethod
    def _waveform(samples: Any, sample_rate: int) -> np.ndarray:
        array = np.asarray(samples)
        if array.size == 0:
            raise VoiceprintError("没有可用于声纹识别的音频")
        if array.ndim > 1:
            array = array.mean(axis=1)
        if array.dtype == np.int16:
            array = array.astype(np.float32) / 32768.0
        elif np.issubdtype(array.dtype, np.integer):
            info = np.iinfo(array.dtype)
            array = array.astype(np.float32) / float(info.max)
        else:
            array = np.clip(array.astype(np.float32), -1.0, 1.0)
        if int(sample_rate) != VOICEPRINT_SAMPLE_RATE:
            raise VoiceprintError("声纹模型需要 16 kHz 单声道音频")
        return np.ascontiguousarray(array, dtype=np.float32)

    def embed(self, samples: Any, sample_rate: int) -> np.ndarray:
        waveform = self._waveform(samples, sample_rate)
        with self._lock:
            stream = None
            try:
                stream = self._extractor.create_stream()
                stream.accept_waveform(int(sample_rate), waveform)
                stream.input_finished()
                if not self._extractor.is_ready(stream):
                    raise VoiceprintError("音频太短或无效，无法提取声纹")
                raw = self._extractor.compute(stream)
            except VoiceprintError:
                raise
            except Exception as exc:
                raise VoiceprintError(f"声纹提取失败：{exc}") from exc
            finally:
                release = getattr(stream, "release", None)
                if callable(release):
                    try:
                        release()
                    except Exception:
                        pass
        return normalize_embedding(raw)


def record_voiceprint_audio(
    seconds: float = VOICEPRINT_ENROLL_SECONDS,
    *,
    device_name: str = "",
    sample_rate: int = VOICEPRINT_SAMPLE_RATE,
) -> np.ndarray:
    """Record one short PCM sample in memory for voiceprint extraction."""

    seconds = max(1.0, min(10.0, float(seconds)))
    total_frames = int(round(seconds * sample_rate))
    sc = _import_soundcard()
    device = resolve_microphone(sc, device_name)
    chunks: list[np.ndarray] = []
    captured = 0
    try:
        with device.recorder(samplerate=sample_rate) as recorder:
            empty_reads = 0
            while captured < total_frames:
                request = min(sample_rate // 2, total_frames - captured)
                block = recorder.record(numframes=request)
                if block is None or len(block) == 0:
                    empty_reads += 1
                    if empty_reads >= 20:
                        break
                    continue
                empty_reads = 0
                frame = to_int16_mono(np.asarray(block, dtype=np.float32))
                if frame.size == 0:
                    continue
                frame = frame[: total_frames - captured]
                chunks.append(frame)
                captured += int(frame.size)
    except VoiceprintError:
        raise
    except Exception as exc:
        raise VoiceprintError(f"无法录制声纹：{exc}") from exc
    if not chunks or captured < int(sample_rate * 0.5):
        raise VoiceprintError("没有录到有效音频，请检查麦克风和系统权限")
    return np.concatenate(chunks).astype(np.int16, copy=False)


def voiced_milliseconds(
    samples: Any,
    *,
    sample_rate: int = VOICEPRINT_SAMPLE_RATE,
    frame_ms: int = 30,
    aggressiveness: int = 2,
) -> int:
    """Return the amount of speech-like audio, using the local VAD library."""

    from .vad import create_speech_detector

    pcm = to_int16_mono(samples)
    frame_samples = int(sample_rate * frame_ms / 1000)
    if frame_samples <= 0 or pcm.size < frame_samples:
        return 0
    detector, _engine = create_speech_detector(
        "webrtcvad",
        sample_rate=sample_rate,
        frame_ms=frame_ms,
        aggressiveness=aggressiveness,
    )
    frames = 0
    for start in range(0, pcm.size - frame_samples + 1, frame_samples):
        if detector(pcm[start : start + frame_samples]):
            frames += 1
    return frames * frame_ms


def load_voiceprint_file_samples(
    path: str | Path,
) -> tuple[np.ndarray, float]:
    """Decode one selected audio file in memory for voiceprint extraction.

    The source file is only opened for reading and no audio copy is kept.
    The FFmpeg fallback may use an ephemeral temp directory, which it removes
    before returning; decoded PCM is otherwise held in memory only.
    """

    from .audio_io import load_audio_file, resample_audio

    source = Path(str(path or "").strip()).expanduser()
    if not source.is_file():
        raise VoiceprintError("所选音频文件不存在")
    if source.suffix.lower() not in VOICEPRINT_FILE_EXTENSIONS:
        raise VoiceprintError(
            f"音频文件「{source.name}」格式不受支持；"
            "支持 WAV、MP3、FLAC、OGG、M4A、AAC、WMA。"
        )
    try:
        size = source.stat().st_size
    except OSError as exc:
        raise VoiceprintError(
            f"无法读取音频文件「{source.name}」：{exc}"
        ) from exc
    if size <= 0:
        raise VoiceprintError(f"音频文件「{source.name}」为空")
    if size > VOICEPRINT_FILE_MAX_BYTES:
        raise VoiceprintError(
            f"音频文件「{source.name}」超过 "
            f"{VOICEPRINT_FILE_MAX_BYTES // (1024 * 1024)} MB 限制"
        )
    try:
        samples, sample_rate = load_audio_file(source)
    except Exception as exc:
        raise VoiceprintError(
            f"无法解码音频文件「{source.name}」：{exc}"
        ) from exc
    duration = float(samples.size) / float(sample_rate) if sample_rate else 0.0
    if duration > VOICEPRINT_FILE_MAX_SECONDS:
        raise VoiceprintError(
            f"音频文件「{source.name}」{duration:.1f} 秒，超过单条 "
            f"{VOICEPRINT_FILE_MAX_SECONDS:g} 秒限制"
        )
    pcm = to_int16_mono(
        resample_audio(samples, int(sample_rate), VOICEPRINT_SAMPLE_RATE)
    )
    if pcm.size == 0:
        raise VoiceprintError(f"音频文件「{source.name}」没有可用音频")
    return pcm, duration


def voiceprint_file_preview_wav(
    path: str | Path,
) -> tuple[bytes, float]:
    """Return a decoded WAV preview in memory; the source file is untouched."""

    pcm, duration = load_voiceprint_file_samples(path)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(VOICEPRINT_SAMPLE_RATE)
        output.writeframes(pcm.tobytes())
    return buffer.getvalue(), duration
