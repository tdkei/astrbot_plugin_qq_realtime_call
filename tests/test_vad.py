from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.vad import (  # noqa: E402
    EnergySpeechDetector,
    StreamingVad,
    create_speech_detector,
    to_int16_mono,
)

SR = 16000
FRAME = 480  # 30 ms


def speech_frame() -> np.ndarray:
    frame = np.zeros(FRAME, dtype=np.int16)
    frame[:] = 5000
    return frame


def silence_frame() -> np.ndarray:
    return np.zeros(FRAME, dtype=np.int16)


def marker_detector(frame: np.ndarray) -> bool:
    return int(frame[0]) > 1000


def make_vad(**overrides) -> StreamingVad:
    kwargs = dict(
        sample_rate=SR,
        detector=marker_detector,
        pre_roll_ms=150,
        speech_start_ms=90,
        silence_ms=90,
        min_speech_ms=60,
        max_utterance_seconds=10.0,
    )
    kwargs.update(overrides)
    return StreamingVad(**kwargs)


class StreamingVadTests(unittest.TestCase):
    def test_speech_start_and_end_with_preroll(self) -> None:
        vad = make_vad()
        events = [vad.accept(silence_frame()) for _ in range(2)]
        self.assertFalse(any(event.started for event in events))
        events = [vad.accept(speech_frame()) for _ in range(3)]
        self.assertFalse(any(event.started for event in events[:2]))
        self.assertTrue(events[2].started)
        self.assertIsNone(events[2].utterance)

        # A second speech frame does not fire another start event.
        self.assertFalse(vad.accept(speech_frame()).started)
        finished = None
        for _ in range(3):
            event = vad.accept(silence_frame())
            finished = event.utterance or finished
        self.assertIsNotNone(finished)
        # Pre-roll (2 silence frames of 90 ms) + 4 speech frames + 3 silence.
        self.assertEqual(finished.samples.size, 9 * FRAME)
        self.assertEqual(finished.sample_rate, SR)
        self.assertAlmostEqual(finished.duration_s, 9 * FRAME / SR, places=4)
        self.assertFalse(vad.speaking)

    def test_short_burst_is_discarded(self) -> None:
        vad = make_vad(speech_start_ms=30, min_speech_ms=120, silence_ms=60)
        self.assertTrue(vad.accept(speech_frame()).started)
        finished = None
        for _ in range(4):
            event = vad.accept(silence_frame())
            finished = event.utterance or finished
        self.assertIsNone(finished)
        self.assertFalse(vad.speaking)

    def test_max_utterance_seconds_splits(self) -> None:
        vad = make_vad(
            speech_start_ms=30,
            min_speech_ms=30,
            silence_ms=3000,
            max_utterance_seconds=0.18,
        )
        event = vad.accept(speech_frame())
        self.assertTrue(event.started)
        utterance = None
        for _ in range(8):
            event = vad.accept(speech_frame())
            utterance = event.utterance or utterance
            if utterance is not None:
                break
        self.assertIsNotNone(utterance)
        self.assertGreaterEqual(utterance.duration_s, 0.18)

    def test_flush_returns_partial_utterance(self) -> None:
        vad = make_vad(speech_start_ms=30, min_speech_ms=30, silence_ms=3000)
        vad.accept(speech_frame())
        vad.accept(speech_frame())
        utterance = vad.flush()
        self.assertIsNotNone(utterance)
        self.assertFalse(vad.speaking)

    def test_energy_detector(self) -> None:
        detector = EnergySpeechDetector(0.02)
        quiet = np.zeros(FRAME, dtype=np.int16)
        loud = np.full(FRAME, 5000, dtype=np.int16)
        self.assertFalse(detector(quiet))
        self.assertTrue(detector(loud))
        made, engine = create_speech_detector(
            "energy", sample_rate=SR, frame_ms=30, energy_threshold=0.02
        )
        self.assertEqual(engine, "energy")
        self.assertFalse(made(quiet))

    def test_to_int16_mono_averages_stereo(self) -> None:
        stereo = np.array([[1.0, 1.0], [-1.0, -1.0]], dtype=np.float32)
        result = to_int16_mono(stereo)
        self.assertEqual(result.dtype, np.int16)
        self.assertEqual(result.tolist(), [32767, -32767])


if __name__ == "__main__":
    unittest.main()
