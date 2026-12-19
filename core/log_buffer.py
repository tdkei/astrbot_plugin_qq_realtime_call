"""In-memory ring buffer for the plugin's own log records."""

from __future__ import annotations

# Used only for the standard Handler/LogRecord types that receive records from
# astrbot.api's plugin logger; this module does not create or emit a logger.
import logging
import re
import threading
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

PLUGIN_NAME = "astrbot_plugin_qq_realtime_call"
PLUGIN_LOGGER_NAME = f"astrbot.plugin.{PLUGIN_NAME}"
_HANDLER_MARK = "_voice_call_plugin_log_handler"
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_LEVELS = {
    "CRITICAL": 50,
    "ERROR": 40,
    "WARNING": 30,
    "WARN": 30,
    "INFO": 20,
    "DEBUG": 10,
}


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n…（已截断）"


class PluginLogBuffer:
    """Thread-safe bounded log store exposed to the WebUI log viewer."""

    def __init__(self, capacity: int = 1000) -> None:
        self.capacity = max(50, int(capacity))
        self._entries: deque[dict[str, Any]] = deque(maxlen=self.capacity)
        self._lock = threading.Lock()

    @property
    def size(self) -> int:
        with self._lock:
            return len(self._entries)

    def add_record(self, record: logging.LogRecord) -> None:
        timestamp = float(getattr(record, "created", 0.0) or 0.0)
        try:
            message = record.getMessage()
        except Exception:
            message = str(getattr(record, "msg", ""))
        exception = ""
        if record.exc_info:
            try:
                exception = logging.Formatter().formatException(record.exc_info)
            except Exception:
                exception = ""
        entry = {
            "timestamp": timestamp,
            "time_text": datetime.fromtimestamp(timestamp).strftime(
                "%Y-%m-%d %H:%M:%S.%f"
            )[:-3],
            "level": record.levelname,
            "levelno": int(record.levelno),
            "logger": record.name or "",
            "location": f"{record.filename}:{record.lineno}",
            "message": _clip(_ANSI_RE.sub("", message), 20000),
            "exception": _clip(_ANSI_RE.sub("", exception), 12000),
        }
        with self._lock:
            if self._entries:
                previous = self._entries[-1]
                # tts_weights logs once to the module logger and once to
                # astrbot.api.logger for AstrBot's own log console. Collapse
                # that immediate duplicate for the plugin viewer.
                if (
                    previous["level"] == entry["level"]
                    and previous["message"] == entry["message"]
                    and abs(previous["timestamp"] - timestamp) < 0.5
                ):
                    return
            self._entries.append(entry)

    def snapshot(
        self,
        *,
        limit: int = 300,
        min_level: str = "",
        query: str = "",
    ) -> list[dict[str, Any]]:
        try:
            threshold = _LEVELS.get(str(min_level or "").strip().upper(), 0)
        except Exception:
            threshold = 0
        needle = str(query or "").strip().casefold()
        with self._lock:
            entries = list(self._entries)
        matched: list[dict[str, Any]] = []
        for entry in entries:
            if entry["levelno"] < threshold:
                continue
            if needle:
                haystack = (entry["message"] + "\n" + entry.get("exception", "")).casefold()
                if needle not in haystack:
                    continue
            matched.append(dict(entry))
        try:
            wanted = max(1, min(int(limit), self.capacity))
        except Exception:
            wanted = 300
        return matched[-wanted:]


class PluginLogHandler(logging.Handler):
    """Capture records from this plugin's loggers into a bounded buffer."""

    def __init__(self, buffer: PluginLogBuffer, plugin_root: str | Path) -> None:
        super().__init__(level=logging.DEBUG)
        self.buffer = buffer
        self.plugin_root = Path(plugin_root).resolve()

    def _is_plugin_record(self, record: logging.LogRecord) -> bool:
        name = record.name or ""
        if PLUGIN_NAME in name or name.startswith(PLUGIN_LOGGER_NAME):
            return True
        try:
            path = Path(record.pathname).resolve()
            return path.is_relative_to(self.plugin_root)
        except (OSError, ValueError):
            return False

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(record, "_voice_call_plugin_log_captured", False):
            return
        if not self._is_plugin_record(record):
            return
        setattr(record, "_voice_call_plugin_log_captured", True)
        try:
            self.buffer.add_record(record)
        except Exception:  # logging handlers must never break the caller
            self.handleError(record)


def _targets() -> list[logging.Logger]:
    return [
        logging.getLogger(),
        logging.getLogger(PLUGIN_LOGGER_NAME),
    ]


def install_log_buffer(
    plugin_root: str | Path | None = None,
    capacity: int = 1000,
) -> PluginLogBuffer:
    """Attach (or reattach) the shared buffer handler; returns the buffer."""

    root = Path(plugin_root).resolve() if plugin_root else Path(__file__).resolve().parents[1]
    handler = None
    for target in _targets():
        for existing in list(target.handlers):
            if getattr(existing, _HANDLER_MARK, False):
                handler = existing
                break
        if handler is not None:
            break
    if handler is None:
        handler = PluginLogHandler(PluginLogBuffer(capacity), root)
        setattr(handler, _HANDLER_MARK, True)
    for target in _targets():
        if handler not in target.handlers:
            target.addHandler(handler)
    # Some plugin modules can be created with propagate=False by the host.
    # Attach the same handler (and capture-once marker) to every logger name
    # that belongs to this plugin package as well as to the root/plugin logger.
    for name, candidate in list(logging.root.manager.loggerDict.items()):
        if isinstance(candidate, logging.Logger) and PLUGIN_NAME in name:
            if handler not in candidate.handlers:
                candidate.addHandler(handler)
    return handler.buffer


def get_log_buffer() -> PluginLogBuffer | None:
    for target in _targets():
        for handler in list(target.handlers):
            if getattr(handler, _HANDLER_MARK, False):
                return handler.buffer
    return None
