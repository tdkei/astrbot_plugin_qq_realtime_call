from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.session import VoiceCallSession  # noqa: E402


class _FakeTask:
    def __init__(self) -> None:
        self.cancelled = False

    def done(self) -> bool:
        return False

    def cancel(self) -> None:
        self.cancelled = True


class SessionBargeInTests(unittest.TestCase):
    def make_session(self) -> tuple[VoiceCallSession, _FakeTask, threading.Event]:
        session = VoiceCallSession.__new__(VoiceCallSession)
        session._running = True
        session.barge_in = True
        session._playback_active = False
        session._active_stop_event = threading.Event()
        task = _FakeTask()
        session._active_task = task  # type: ignore[assignment]
        return session, task, session._active_stop_event

    def test_speech_start_before_playback_does_not_cancel_tts(self) -> None:
        session, task, stop_event = self.make_session()
        session._on_speech_start()
        self.assertFalse(task.cancelled)
        self.assertFalse(stop_event.is_set())

    def test_speech_start_during_playback_cancels_reply(self) -> None:
        session, task, stop_event = self.make_session()
        session._playback_active = True
        session._on_speech_start()
        self.assertTrue(task.cancelled)
        self.assertTrue(stop_event.is_set())


if __name__ == "__main__":
    unittest.main()
