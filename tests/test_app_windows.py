from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.app_windows import (  # noqa: E402
    list_visible_application_windows,
    summarize_window_choices,
)


class ApplicationWindowChoiceTests(unittest.TestCase):
    def test_window_choices_skip_empty_own_and_duplicate_windows(self) -> None:
        rows = summarize_window_choices(
            [
                (1, "Chrome - Gmail", 100, "chrome.exe"),
                (2, "Chrome - Gmail", 101, "chrome.exe"),
                (3, "   ", 102, "chrome.exe"),
                (4, "own window", 42, "python.exe"),
                (5, "QQ", 200, "QQ.exe"),
                (6, "Chrome - Docs", 300, "chrome.exe"),
            ],
            own_pid=42,
        )
        self.assertEqual(
            rows,
            [
                {"title": "Chrome - Docs", "app_name": "chrome.exe"},
                {"title": "Chrome - Gmail", "app_name": "chrome.exe"},
                {"title": "QQ", "app_name": "QQ.exe"},
            ],
        )
        self.assertEqual(summarize_window_choices([], own_pid=42), [])

    @unittest.skipUnless(sys.platform == "win32", "Windows window listing")
    def test_visible_windows_are_plain_picker_records(self) -> None:
        rows = list_visible_application_windows()
        self.assertIsInstance(rows, list)
        for row in rows:
            self.assertEqual(set(row), {"title", "app_name"})
            self.assertTrue(row["title"])
            self.assertTrue(row["app_name"])


if __name__ == "__main__":
    unittest.main()
