from __future__ import annotations

import logging
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.log_buffer import (  # noqa: E402
    PluginLogBuffer,
    PluginLogHandler,
    get_log_buffer,
    install_log_buffer,
)


class LogBufferTests(unittest.TestCase):
    def setUp(self) -> None:
        self.buffer = PluginLogBuffer(100)
        self.logger = logging.getLogger(
            f"astrbot_plugin_qq_realtime_call.test_log_buffer_{id(self)}"
        )
        self.logger.setLevel(logging.DEBUG)
        self.logger.propagate = False
        self.handler = PluginLogHandler(
            self.buffer, Path(__file__).resolve().parents[1]
        )
        self.logger.addHandler(self.handler)
        self.addCleanup(self.logger.removeHandler, self.handler)
        self.addCleanup(self.logger.setLevel, logging.NOTSET)

    def test_capture_and_filter_plugin_log_records(self) -> None:
        self.logger.info("voice call started")
        self.logger.warning("window closed")
        self.logger.error("conversion failed")
        entries = self.buffer.snapshot(limit=100)
        self.assertEqual([entry["level"] for entry in entries], ["INFO", "WARNING", "ERROR"])
        self.assertEqual(entries[0]["message"], "voice call started")
        self.assertIn("time_text", entries[0])
        self.assertEqual(len(self.buffer.snapshot(min_level="WARNING")), 2)
        self.assertEqual(len(self.buffer.snapshot(query="conversion")), 1)
        self.assertEqual(len(self.buffer.snapshot(limit=1)), 1)

    def test_non_plugin_logger_is_ignored(self) -> None:
        other = logging.getLogger("other.test.logger")
        other.propagate = False
        handler = PluginLogHandler(self.buffer, Path(__file__).parents[1] / "nonexistent")
        other.addHandler(handler)
        try:
            other.warning("not a plugin record")
        finally:
            other.removeHandler(handler)
        self.assertEqual(self.buffer.snapshot(limit=100), [])

    def test_buffer_deduplicates_immediate_repeated_message(self) -> None:
        self.logger.info("same message")
        self.logger.info("same message")
        self.logger.info("different message")
        entries = self.buffer.snapshot(limit=100)
        self.assertEqual(
            [entry["message"] for entry in entries],
            ["same message", "different message"],
        )

    def test_install_attaches_handler_to_existing_plugin_module_loggers(self) -> None:
        # Some modules are imported under data.plugins.... and may be created
        # before the buffer is installed with propagate=False. Attaching to the
        # existing logger objects (not only root) must still capture them.
        name = f"astrbot_plugin_qq_realtime_call.core.test_attach_{id(self)}"
        logger = logging.getLogger(name)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        install_log_buffer()
        marker = f"attach-check-{id(self)}"
        logger.info(marker)
        buffer = get_log_buffer()
        self.assertIsNotNone(buffer)
        assert buffer is not None
        self.assertEqual(len(buffer.snapshot(query=marker)), 1)


if __name__ == "__main__":
    unittest.main()
