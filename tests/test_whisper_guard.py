from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.whisper_guard import ensure_local_whisper_serialized  # noqa: E402


class FakeModel:
    def __init__(self) -> None:
        self._count_lock = threading.Lock()
        self.active = 0
        self.max_active = 0

    def transcribe(self, value: str) -> str:
        with self._count_lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(0.04)
        with self._count_lock:
            self.active -= 1
        return value


class FakeWhisperProvider:
    def __init__(self, provider_type: str, model: FakeModel | None) -> None:
        self.provider_config = {"id": "whisper_selfhost", "type": provider_type}
        self.model = model


class WhisperGuardTests(unittest.TestCase):
    def test_installs_and_serialises_transcribe(self) -> None:
        model = FakeModel()
        provider = FakeWhisperProvider("openai_whisper_selfhost", model)
        self.assertTrue(ensure_local_whisper_serialized(provider))
        self.assertTrue(ensure_local_whisper_serialized(provider))
        self.assertIsNotNone(getattr(model, "_voice_call_transcribe_serial_lock", None))

        results: list[str] = []
        threads = [
            threading.Thread(
                target=lambda: results.append(model.transcribe("ok")),
                name=f"whisper-test-{index}",
            )
            for index in range(4)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(results, ["ok"] * 4)
        self.assertEqual(model.max_active, 1)

    def test_non_whisper_provider_is_not_patched(self) -> None:
        model = FakeModel()
        provider = FakeWhisperProvider("some_cloud_stt", model)
        self.assertFalse(ensure_local_whisper_serialized(provider))
        self.assertIsNone(getattr(model, "_voice_call_transcribe_serial_lock", None))

    def test_missing_model_is_safe(self) -> None:
        provider = FakeWhisperProvider("openai_whisper_selfhost", None)
        self.assertFalse(ensure_local_whisper_serialized(provider))


if __name__ == "__main__":
    unittest.main()

