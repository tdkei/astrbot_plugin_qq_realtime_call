from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class LoggerPolicyTests(unittest.TestCase):
    def production_files(self) -> list[Path]:
        return [
            path
            for path in ROOT.rglob("*.py")
            if "tests" not in path.parts and path.name != "log_buffer.py"
        ]

    def test_logger_is_imported_from_astrbot_api(self) -> None:
        offenders: list[str] = []
        for path in self.production_files():
            text = path.read_text(encoding="utf-8")
            if "logging.getLogger(__name__)" in text:
                offenders.append(str(path.relative_to(ROOT)))
            imports_logger = re.search(
                r"^from astrbot\.api import .*\blogger\b", text, re.MULTILINE
            )
            if re.search(r"\blogger\.", text) and not imports_logger:
                offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(offenders, [])

    def test_no_standard_logging_module_in_regular_modules(self) -> None:
        offenders: list[str] = []
        for path in self.production_files():
            text = path.read_text(encoding="utf-8")
            if re.search(r"^\s*(?:import logging|from logging)\b", text, re.MULTILINE):
                offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
