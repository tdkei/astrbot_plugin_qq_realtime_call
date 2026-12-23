from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT))

from core.audio_io import load_audio_file, resample_audio, write_wav_int16  # noqa: E402
from core.defaults import DEFAULT_ERROR_REPLY, DEFAULT_SYSTEM_PROMPT  # noqa: E402
from core.qq_windows import _normalise_process_names, _normalise_space  # noqa: E402


class SchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.schema = json.loads((PLUGIN_ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
        try:
            import yaml

            cls.metadata = yaml.safe_load((PLUGIN_ROOT / "metadata.yaml").read_text(encoding="utf-8"))
        except ImportError:  # pragma: no cover - PyYAML is part of AstrBot
            cls.metadata = None

    def test_required_plugin_files_exist(self) -> None:
        for relative in ("main.py", "metadata.yaml", "_conf_schema.json", "requirements.txt", "README.md"):
            self.assertTrue((PLUGIN_ROOT / relative).is_file(), relative)

    def test_metadata_has_required_fields(self) -> None:
        if self.metadata is None:
            self.skipTest("PyYAML not installed")
        for field in ("name", "desc", "version", "author"):
            self.assertTrue(str(self.metadata.get(field) or "").strip(), field)
        self.assertEqual(self.metadata["name"], "astrbot_plugin_qq_realtime_call")
        self.assertEqual(self.metadata["version"], "v2.0.1")
        self.assertIn("aiocqhttp", self.metadata.get("support_platforms", []))

    def test_provider_defaults_and_audio_routes_present(self) -> None:
        providers = self.schema["providers"]["items"]
        self.assertEqual(providers["stt_provider_id"]["default"], "whisper_selfhost")
        self.assertEqual(providers["tts_provider_id"]["default"], "gsv_tts")
        audio = self.schema["audio"]["items"]
        self.assertEqual(audio["capture_mode"]["default"], "loopback")
        self.assertEqual(audio["output_device"]["default"], "CABLE Input")
        self.assertIn("barge_in", audio)

    def test_prompt_and_error_defaults_match_code(self) -> None:
        conversation = self.schema["conversation"]["items"]
        self.assertEqual(conversation["system_prompt"]["default"], DEFAULT_SYSTEM_PROMPT)
        self.assertEqual(conversation["error_reply"]["default"], DEFAULT_ERROR_REPLY)

    def test_windows_and_voice_message_defaults(self) -> None:
        windows = self.schema["windows_call"]["items"]
        self.assertTrue(windows["auto_listen"]["default"])
        self.assertFalse(windows["auto_answer"]["default"])
        self.assertTrue(windows["enabled"]["default"])
        self.assertTrue(windows["wait_for_answer"]["default"])
        self.assertEqual(windows["answer_wait_timeout_seconds"]["default"], 90.0)
        self.assertEqual(windows["allowed_callers"]["default"], [])
        self.assertFalse(self.schema["voice_message"]["items"]["enabled"]["default"])

    def test_llm_outgoing_call_tool_default_enabled(self) -> None:
        llm_tools = self.schema["llm_tools"]["items"]
        self.assertTrue(llm_tools["enable_outgoing_call"]["default"])
        self.assertTrue(llm_tools["enable_hangup_call"]["default"])

    def test_conversation_persona_and_memory_defaults(self) -> None:
        conversation = self.schema["conversation"]["items"]
        self.assertEqual(conversation["persona_mode"]["default"], "astrbot_persona")
        self.assertTrue(conversation["include_memory"]["default"])

    def test_voice_assistant_schema_declares_background_mic_and_opt_in_tools(
        self,
    ) -> None:
        assistant = self.schema["assistant"]
        items = assistant["items"]
        self.assertFalse(items["enabled"]["default"])
        self.assertFalse(items["enable_tools"]["default"])
        self.assertFalse(items["allow_other_microphone_use"]["default"])
        self.assertIn(
            "旧版兼容", items["allow_other_microphone_use"]["hint"]
        )
        mode = items["microphone_use_mode"]
        self.assertEqual(
            mode["options"],
            ["allow_all", "block_all", "blacklist", "whitelist"],
        )
        self.assertEqual(
            mode["labels"],
            [
                "其它应用占用时允许唤醒",
                "其它应用占用时不允许唤醒",
                "部分应用占用时不允许唤醒",
                "部分应用占用时允许唤醒",
            ],
        )
        self.assertEqual(mode["default"], "block_all")
        self.assertIn("四选一", mode["hint"])
        self.assertEqual(items["microphone_use_whitelist"]["type"], "list")
        self.assertEqual(items["microphone_use_whitelist"]["default"], [])
        self.assertEqual(items["microphone_use_blacklist"]["type"], "list")
        self.assertEqual(items["microphone_use_blacklist"]["default"], [])
        self.assertIn("whitelist", items["microphone_use_whitelist"]["hint"])
        self.assertIn("blacklist", items["microphone_use_blacklist"]["hint"])
        self.assertEqual(items["voiceprint_threshold"]["default"], 0.45)
        self.assertIn("默认 0.45", items["voiceprint_threshold"]["hint"])
        self.assertTrue(items["verify_after_wake"]["default"])
        self.assertIn("5 秒", items["verify_after_wake"]["hint"])
        routes = items["wake_word_instances"]
        self.assertEqual(routes["type"], "template_list")
        self.assertEqual(routes["default"], [])
        self.assertNotIn("wake_word", items)
        self.assertIn("没有默认唤醒词", routes["hint"])
        self.assertIn("instance", routes["templates"]["wake_instance"]["items"])
        self.assertIn("后台常驻", assistant["hint"])
        self.assertIn("后台常驻", items["enabled"]["hint"])

    def test_emotion_refs_schema_fields(self) -> None:
        tts = self.schema["tts"]["items"]
        emotion_refs = tts["emotion_refs"]
        self.assertEqual(emotion_refs["type"], "template_list")
        self.assertEqual(emotion_refs["default"], [])
        fields = emotion_refs["templates"]["emotion"]["items"]
        for field in (
            "name",
            "keywords",
            "ref_audio_path",
            "prompt_text",
            "prompt_lang",
            "speed_factor",
            "match_instances",
        ):
            self.assertIn(field, fields)
        self.assertEqual(fields["match_instances"]["type"], "list")
        self.assertEqual(fields["match_instances"]["default"], [])
        self.assertIn("3~10", fields["ref_audio_path"]["hint"])
        # Emotion refs now live in the shared list, not inside each profile.
        profile_fields = tts["profiles"]["templates"]["profile"]["items"]
        self.assertNotIn("emotion_refs", profile_fields)


class AudioHelperTests(unittest.TestCase):
    def test_write_and_load_wav_round_trip(self) -> None:
        samples = (np.sin(np.linspace(0, 40, 16000)) * 12000).astype(np.int16)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.wav"
            write_wav_int16(path, samples, 16000)
            loaded, rate = load_audio_file(path)
        self.assertEqual(rate, 16000)
        self.assertEqual(loaded.ndim, 1)
        self.assertAlmostEqual(float(loaded.max()), float(samples.max()) / 32768.0, places=3)
        self.assertAlmostEqual(float(loaded.min()), float(samples.min()) / 32768.0, places=3)

    def test_resample_length(self) -> None:
        samples = np.zeros(1600, dtype=np.float32)
        out = resample_audio(samples, 16000, 48000)
        self.assertEqual(out.size, 4800)
        self.assertEqual(resample_audio(samples, 16000, 16000).size, 1600)

    def test_audio_capture_gate_blocks_vad_until_opened(self) -> None:
        import threading
        from types import SimpleNamespace
        from unittest.mock import patch

        from core.audio_io import AudioCapture, CaptureSettings

        class CountingVad:
            frame_ms = 30

            def __init__(self) -> None:
                self.calls = 0

            def accept(self, frame):
                self.calls += 1
                return SimpleNamespace(started=False, utterance=None)

        def run_once(gate: threading.Event) -> int:
            vad = CountingVad()
            capture_holder: dict[str, AudioCapture] = {}

            class Recorder:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def record(self, numframes: int) -> np.ndarray:
                    capture_holder["capture"]._stop.set()
                    return np.zeros((numframes, 1), dtype=np.float32)

            class Device:
                name = "fake-output"

                def recorder(self, samplerate=None):
                    return Recorder()

            capture = AudioCapture(
                settings=CaptureSettings(sample_rate=16000),
                vad=vad,
                loop=SimpleNamespace(call_soon_threadsafe=lambda *a: None),
                on_speech_start=lambda: None,
                on_utterance=lambda utterance: None,
                on_error=lambda exc: None,
                gate=gate,
            )
            capture_holder["capture"] = capture
            with (
                patch("core.audio_io._import_soundcard", return_value=object()),
                patch("core.audio_io.resolve_speaker", return_value=Device()),
                patch(
                    "core.audio_io.resolve_loopback_input",
                    return_value=Device(),
                ),
            ):
                capture.start(timeout=2.0)
                capture.stop(timeout=2.0)
            return vad.calls

        closed_gate = threading.Event()
        self.assertEqual(run_once(closed_gate), 0)
        closed_gate.set()
        self.assertEqual(run_once(closed_gate), 1)

    def test_audio_capture_pause_closes_recorder_and_can_resume(self) -> None:
        import threading
        import time
        from types import SimpleNamespace
        from unittest.mock import patch

        from core.audio_io import AudioCapture, CaptureSettings

        class CountingVad:
            frame_ms = 30

            def accept(self, frame):
                return SimpleNamespace(started=False, utterance=None)

        lock = threading.Lock()
        entered = threading.Event()
        state = {"recorded": 0, "enters": 0, "exits": 0}

        class Recorder:
            def __enter__(self):
                with lock:
                    state["enters"] += 1
                return self

            def __exit__(self, *args):
                with lock:
                    state["exits"] += 1
                return False

            def record(self, numframes: int) -> np.ndarray:
                with lock:
                    state["recorded"] += 1
                entered.set()
                time.sleep(0.005)
                return np.zeros((numframes, 1), dtype=np.float32)

        class Device:
            name = "fake-output"

            def recorder(self, samplerate=None):
                return Recorder()

        capture = AudioCapture(
            settings=CaptureSettings(sample_rate=16000),
            vad=CountingVad(),
            loop=SimpleNamespace(call_soon_threadsafe=lambda *a: None),
            on_speech_start=lambda: None,
            on_utterance=lambda utterance: None,
            on_error=lambda exc: None,
        )
        with (
            patch("core.audio_io._import_soundcard", return_value=object()),
            patch("core.audio_io.resolve_speaker", return_value=Device()),
            patch(
                "core.audio_io.resolve_loopback_input",
                return_value=Device(),
            ),
        ):
            capture.start(timeout=2.0)
            self.assertTrue(entered.wait(1.0))
            capture.pause(timeout=2.0)
            paused_at = state["recorded"]
            time.sleep(0.05)
            self.assertEqual(state["recorded"], paused_at)
            self.assertEqual(state["exits"], state["enters"])
            entered.clear()
            capture.start(timeout=2.0)
            self.assertTrue(entered.wait(1.0))
            self.assertGreater(state["recorded"], paused_at)
            self.assertGreaterEqual(state["enters"], 2)
            capture.stop(timeout=2.0)
        self.assertEqual(state["exits"], state["enters"])


class WindowsHelperTests(unittest.TestCase):
    def test_process_name_defaults(self) -> None:
        self.assertEqual(_normalise_process_names(None), {"qq.exe", "qqnt.exe"})
        self.assertEqual(_normalise_process_names(["QQ.exe"]), {"qq.exe"})

    def test_button_name_normalisation(self) -> None:
        self.assertEqual(_normalise_space("语音 通话"), "语音通话")
        self.assertEqual(_normalise_space("语音-通话"), "语音通话")


if __name__ == "__main__":
    unittest.main()
