from __future__ import annotations

import math
import sys
import tempfile
import unittest
import wave
from array import array
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.audio_edit import (  # noqa: E402
    AudioEditError,
    analyze_reference_audio,
    apply_reference_edit,
    ffmpeg_status,
    find_ffmpeg,
    install_ffmpeg_package,
)


def write_tone(path: Path, seconds: float = 4.0, rate: int = 16000, amplitude: int = 8000) -> None:
    samples = array(
        "h",
        (
            int(amplitude * math.sin(2.0 * math.pi * 440.0 * index / rate))
            for index in range(int(rate * seconds))
        ),
    )
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(samples.tobytes())


class InstallerTests(unittest.TestCase):
    def test_install_skips_when_ffmpeg_already_exists(self) -> None:
        with patch("core.audio_edit.find_ffmpeg", return_value="/existing/ffmpeg"):
            result = install_ffmpeg_package()
        self.assertTrue(result["installed"])
        self.assertEqual(result["path"], "/existing/ffmpeg")

    def test_install_uses_pip_and_rechecks_ffmpeg(self) -> None:
        completed = SimpleNamespace(returncode=0, stdout="Successfully installed imageio-ffmpeg")
        with (
            patch("core.audio_edit.find_ffmpeg", side_effect=["", "/new/ffmpeg"]),
            patch("core.audio_edit.subprocess.run", return_value=completed) as run,
        ):
            result = install_ffmpeg_package()
        self.assertEqual(result["path"], "/new/ffmpeg")
        arguments = run.call_args.args[0]
        self.assertEqual(arguments[1:], ["-m", "pip", "install", "--disable-pip-version-check", "--no-input", "imageio-ffmpeg>=0.6"])

    def test_install_failure_surfaces_pip_output(self) -> None:
        completed = SimpleNamespace(returncode=1, stdout="ERROR: network unreachable")
        with (
            patch("core.audio_edit.find_ffmpeg", return_value=""),
            patch("core.audio_edit.subprocess.run", return_value=completed),
        ):
            with self.assertRaises(AudioEditError) as caught:
                install_ffmpeg_package()
        self.assertIn("pip 退出码 1", str(caught.exception))
        self.assertIn("network unreachable", str(caught.exception))


@unittest.skipUnless(find_ffmpeg(), "FFmpeg is not installed in this environment")
class AudioEditTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.source = self.tmp / "reference.wav"
        write_tone(self.source, 6.0)

    def test_ffmpeg_status_reports_executable(self) -> None:
        status = ffmpeg_status()
        self.assertTrue(status["installed"])
        self.assertTrue(Path(status["path"]).is_file())

    def test_analysis_reports_duration_and_node_volumes(self) -> None:
        result = analyze_reference_audio(self.source)
        self.assertAlmostEqual(result["duration_seconds"], 6.0, places=1)
        self.assertEqual(result["node_seconds"], 0.1)
        self.assertGreaterEqual(result["node_count"], 50)
        self.assertEqual(len(result["nodes"]), result["node_count"])
        first = result["nodes"][0]
        self.assertEqual(first["index"], 0)
        self.assertAlmostEqual(first["start"], 0.0)
        self.assertAlmostEqual(first["end"], 0.1)
        self.assertGreater(first["rms_dbfs"], -25.0)
        self.assertLess(first["rms_dbfs"], 0.0)
        self.assertIn("peak_dbfs", result)

    def test_apply_trims_and_adjusts_volume_into_new_file(self) -> None:
        before = analyze_reference_audio(self.source)
        result = apply_reference_edit(
            self.source, start=0.5, end=4.5, volume_db=-6.0, overwrite=False
        )
        target = Path(result["path"])
        self.assertTrue(target.is_file())
        self.assertNotEqual(target, self.source)
        self.assertFalse(result["overwritten"])
        self.assertAlmostEqual(result["duration_seconds"], 4.0, places=1)
        self.assertEqual(len(result["nodes"]), result["node_count"])
        self.assertLess(result["peak_dbfs"], before["peak_dbfs"] - 3.0)
        self.assertTrue(self.source.is_file())

    def test_invalid_selection_is_rejected(self) -> None:
        with self.assertRaises(AudioEditError) as caught:
            apply_reference_edit(self.source, start=0.0, end=2.0, overwrite=False)
        self.assertIn("3~10 秒", str(caught.exception))
        with self.assertRaises(AudioEditError):
            apply_reference_edit(self.source, start=0.0, end=7.0, overwrite=False)
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["reference.wav"])

    def test_overwrite_creates_backup_and_replaces_original(self) -> None:
        original_bytes = self.source.read_bytes()
        result = apply_reference_edit(
            self.source, start=0.0, end=4.0, volume_db=0.0, overwrite=True
        )
        self.assertTrue(result["overwritten"])
        self.assertEqual(Path(result["path"]), self.source)
        self.assertIsNotNone(result["backup_path"])
        self.assertTrue(Path(result["backup_path"]).is_file())
        self.assertEqual(Path(result["backup_path"]).read_bytes(), original_bytes)
        self.assertNotEqual(self.source.read_bytes(), original_bytes)
        self.assertAlmostEqual(result["duration_seconds"], 4.0, places=1)


if __name__ == "__main__":
    unittest.main()
