"""Streaming voice activity detection and utterance assembly.

The capture thread feeds fixed 30 ms frames into :class:`StreamingVad`.  It
returns an event when speech starts (used for barge-in) and a complete
utterance when a sufficient amount of speech is followed by silence.
"""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

import numpy as np

SpeechDetector = Callable[[np.ndarray], bool]


@dataclass
class Utterance:
    """A complete segment of user speech in mono signed 16-bit PCM."""

    samples: np.ndarray
    sample_rate: int
    duration_s: float
    started_at: float = 0.0


@dataclass
class VadEvent:
    started: bool = False
    utterance: Utterance | None = None


def to_int16_mono(frame: np.ndarray) -> np.ndarray:
    """Convert float or integer audio frames to contiguous mono ``int16``."""

    array = np.asarray(frame)
    if array.ndim > 1:
        # (frames, channels) -> mono. Use the mean so a stereo loopback does
        # not accidentally drop the channel carrying the remote voice.
        array = array.mean(axis=1)
    if array.dtype == np.int16:
        return np.ascontiguousarray(array)
    if np.issubdtype(array.dtype, np.integer):
        info = np.iinfo(array.dtype)
        if info.max > 32767:
            array = array.astype(np.float32) / float(info.max)
        else:
            return np.ascontiguousarray(array.astype(np.int16))
    array = array.astype(np.float32)
    return np.ascontiguousarray(
        (np.clip(array, -1.0, 1.0) * 32767.0).astype(np.int16)
    )


class EnergySpeechDetector:
    """Dependency-free fallback detector for audio without WebRTC VAD."""

    def __init__(self, threshold: float = 0.02) -> None:
        self.threshold = max(0.001, float(threshold))

    def __call__(self, frame: np.ndarray) -> bool:
        samples = np.asarray(frame, dtype=np.float32)
        if samples.size == 0:
            return False
        rms = float(np.sqrt(np.mean((samples / 32768.0) ** 2)))
        return rms >= self.threshold


def create_speech_detector(
    engine: str,
    *,
    sample_rate: int,
    frame_ms: int,
    aggressiveness: int = 2,
    energy_threshold: float = 0.02,
) -> tuple[SpeechDetector, str]:
    """Build a detector, automatically falling back to energy on failure."""

    engine = (engine or "webrtcvad").strip().lower()
    if engine == "webrtcvad":
        try:
            import webrtcvad

            if sample_rate not in (8000, 16000, 32000, 48000):
                raise ValueError("webrtcvad 不支持当前采样率")
            if frame_ms not in (10, 20, 30):
                raise ValueError("webrtcvad 帧长必须为 10、20 或 30 毫秒")

            vad = webrtcvad.Vad(max(0, min(3, int(aggressiveness))))

            def detect(frame: np.ndarray) -> bool:
                return bool(vad.is_speech(frame.tobytes(), sample_rate))

            return detect, "webrtcvad"
        except Exception:
            # The caller only knows that we are using an energy detector; it
            # does not need to fail the whole call because a wheel is absent.
            pass
    return EnergySpeechDetector(energy_threshold), "energy"


class StreamingVad:
    """State machine that turns a stream of 30 ms frames into utterances."""

    def __init__(
        self,
        *,
        sample_rate: int,
        detector: SpeechDetector,
        frame_ms: int = 30,
        pre_roll_ms: int = 300,
        speech_start_ms: int = 90,
        silence_ms: int = 650,
        min_speech_ms: int = 180,
        max_utterance_seconds: float = 20.0,
    ) -> None:
        self.sample_rate = max(8000, int(sample_rate))
        self.frame_ms = max(10, min(30, int(frame_ms)))
        self.frame_samples = int(self.sample_rate * self.frame_ms / 1000)
        if self.frame_samples <= 0:
            raise ValueError("无效的 VAD 帧大小")
        self.frame_seconds = self.frame_samples / float(self.sample_rate)
        self.detector = detector
        self.pre_roll_frames = max(1, math.ceil(pre_roll_ms / self.frame_ms))
        self.start_frames = max(1, math.ceil(speech_start_ms / self.frame_ms))
        self.end_silence_frames = max(1, math.ceil(silence_ms / self.frame_ms))
        self.min_speech_frames = max(1, math.ceil(min_speech_ms / self.frame_ms))
        self.max_frames = max(1, math.ceil(max_utterance_seconds * 1000 / self.frame_ms))

        self._pre: deque[np.ndarray] = deque(maxlen=self.pre_roll_frames)
        self._speaking = False
        self._consecutive_speech = 0
        self._utterance_frames: list[np.ndarray] = []
        self._speech_frames = 0
        self._silence_frames = 0
        self._started_at = 0.0
        self.engine = "custom"

    @classmethod
    def from_settings(
        cls,
        *,
        sample_rate: int,
        engine: str,
        aggressiveness: int,
        energy_threshold: float,
        pre_roll_ms: int,
        speech_start_ms: int,
        silence_ms: int,
        min_speech_ms: int,
        max_utterance_seconds: float,
    ) -> "StreamingVad":
        detector, engine_name = create_speech_detector(
            engine,
            sample_rate=sample_rate,
            frame_ms=30,
            aggressiveness=aggressiveness,
            energy_threshold=energy_threshold,
        )
        instance = cls(
            sample_rate=sample_rate,
            detector=detector,
            pre_roll_ms=pre_roll_ms,
            speech_start_ms=speech_start_ms,
            silence_ms=silence_ms,
            min_speech_ms=min_speech_ms,
            max_utterance_seconds=max_utterance_seconds,
        )
        instance.engine = engine_name
        return instance

    @property
    def speaking(self) -> bool:
        return self._speaking

    @property
    def pending_frames(self) -> int:
        return len(self._utterance_frames)

    def accept(self, frame: np.ndarray) -> VadEvent:
        """Feed exactly one frame and return any start/end events."""

        pcm = to_int16_mono(frame)
        if pcm.size != self.frame_samples:
            raise ValueError(
                f"VAD 帧长度错误：需要 {self.frame_samples} 个样本，实际 {pcm.size}"
            )
        is_speech = bool(self.detector(pcm))
        now = time.monotonic()
        started = False
        finished: Utterance | None = None

        if not self._speaking:
            self._pre.append(pcm.copy())
            if is_speech:
                self._consecutive_speech += 1
                if self._consecutive_speech >= self.start_frames:
                    self._speaking = True
                    self._utterance_frames = [item.copy() for item in self._pre]
                    self._speech_frames = self._consecutive_speech
                    self._silence_frames = 0
                    self._started_at = now - len(self._utterance_frames) * self.frame_seconds
                    self._consecutive_speech = 0
                    self._pre.clear()
                    started = True
            else:
                self._consecutive_speech = 0
            return VadEvent(started=started)

        self._utterance_frames.append(pcm.copy())
        if is_speech:
            self._speech_frames += 1
            self._silence_frames = 0
        else:
            self._silence_frames += 1

        too_long = len(self._utterance_frames) >= self.max_frames
        silence_end = self._silence_frames >= self.end_silence_frames
        if too_long or silence_end:
            if self._speech_frames >= self.min_speech_frames:
                finished = self._finish_utterance()
            self._reset_utterance()
        return VadEvent(started=started, utterance=finished)

    def flush(self) -> Utterance | None:
        """Flush a call that is ending while the user is still speaking."""

        if not self._speaking:
            return None
        utterance = (
            self._finish_utterance()
            if self._speech_frames >= self.min_speech_frames
            else None
        )
        self._reset_utterance()
        return utterance

    def reset(self) -> None:
        self._pre.clear()
        self._reset_utterance()

    def _finish_utterance(self) -> Utterance:
        samples = np.concatenate(self._utterance_frames).astype(np.int16, copy=False)
        duration = samples.size / float(self.sample_rate)
        return Utterance(
            samples=samples,
            sample_rate=self.sample_rate,
            duration_s=duration,
            started_at=self._started_at,
        )

    def _reset_utterance(self) -> None:
        self._speaking = False
        self._consecutive_speech = 0
        self._utterance_frames = []
        self._speech_frames = 0
        self._silence_frames = 0
        self._started_at = 0.0
        self._pre.clear()
