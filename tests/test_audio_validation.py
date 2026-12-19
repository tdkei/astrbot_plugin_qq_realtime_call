from __future__ import annotations

import sys
import tempfile
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.audio_validation import (  # noqa: E402
    audio_duration_info,
    filter_reference_audio_registry,
    probe_audio_duration,
    reference_duration_error,
)
from core.emotion import EmotionRegistry  # noqa: E402


def write_test_wav(path: Path, seconds: float, rate: int = 8000) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x00\x00" * int(rate * seconds))


class AudioValidationTests(unittest.TestCase):
    def test_duration_probe_and_limits(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            good = folder / "good.wav"
            short = folder / "short.wav"
            long = folder / "long.wav"
            write_test_wav(good, 4.0)
            write_test_wav(short, 2.0)
            write_test_wav(long, 11.0)
            self.assertAlmostEqual(probe_audio_duration(good), 4.0, places=2)
            self.assertTrue(audio_duration_info(good)["duration_ok"])
            self.assertIsNone(reference_duration_error(good))
            self.assertIn("3~10 秒", reference_duration_error(short) or "")
            self.assertIn("2.00 秒", reference_duration_error(short) or "")
            self.assertIn("11.00 秒", reference_duration_error(long) or "")
            self.assertFalse(audio_duration_info(short)["duration_ok"])

    def test_invalid_or_unreadable_file_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            broken = Path(temp) / "broken.wav"
            broken.write_bytes(b"not audio")
            self.assertIsNotNone(reference_duration_error(broken))
            self.assertIn("无法读取音频时长", audio_duration_info(broken)["duration_error"])

    def test_registry_drops_existing_out_of_range_refs(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            good = folder / "good.wav"
            short = folder / "short.wav"
            write_test_wav(good, 4.0)
            write_test_wav(short, 2.0)
            registry = EmotionRegistry.from_config(
                {
                    "tts": {
                        "emotion_refs": [
                            {"name": "好", "ref_audio_path": str(good)},
                            {"name": "短", "ref_audio_path": str(short)},
                            {
                                "name": "placeholder",
                                "ref_audio_path": str(folder / "missing.wav"),
                            },
                        ]
                    }
                }
            )
            filtered, dropped = filter_reference_audio_registry(registry)
            self.assertEqual([entry.name for entry in filtered.entries], ["好", "placeholder"])
            self.assertEqual([entry.name for entry, _error in dropped], ["短"])


if __name__ == "__main__":
    unittest.main()
