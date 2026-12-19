from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.audio_file_picker import dialog_initial_values  # noqa: E402


class AudioFilePickerTests(unittest.TestCase):
    def test_initial_values_use_the_current_reference_location(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "my_reference.wav"
            path.write_bytes(b"wav")
            directory, filename = dialog_initial_values(str(path))
        self.assertEqual(directory, str(path.parent))
        self.assertEqual(filename, "my_reference.wav")

    def test_initial_values_have_a_home_fallback(self) -> None:
        directory, filename = dialog_initial_values("")
        self.assertEqual(filename, "")
        if Path.home().is_dir():
            self.assertEqual(directory, str(Path.home()))


if __name__ == "__main__":
    unittest.main()
