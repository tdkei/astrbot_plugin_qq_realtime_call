from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.providers import stt_is_local, stt_privacy_info  # noqa: E402
from core.assistant_tools import (  # noqa: E402
    AssistantToolDriver,
    build_assistant_tool_driver,
)
from core.call_context import OwnerEventSnapshot  # noqa: E402
from core.manager import VoiceCallManager  # noqa: E402
from core.vad import Utterance  # noqa: E402
from core.voice_assistant import (  # noqa: E402
    VoiceAssistantManager,
    validate_wake_word,
    wake_command_from_text,
    wake_word_warning,
)
from core.voiceprint import (  # noqa: E402
    VoiceprintError,
    VoiceprintStore,
    cosine_similarity,
)


def make_config(**assistant_overrides):
    assistant = {
        "enabled": False,
        "wake_word": "你好助手",
        "follow_up_seconds": 15,
        "memory_enabled": False,
    }
    assistant.update(assistant_overrides)
    return {"assistant": assistant, "audio": {"capture_mode": "loopback"}}


def make_utterance() -> Utterance:
    return Utterance(
        samples=np.zeros(480, dtype=np.int16),
        sample_rate=16000,
        duration_s=0.03,
    )


class WakeWordTests(unittest.TestCase):
    def test_wake_word_length_limit_and_warning(self) -> None:
        self.assertTrue(validate_wake_word("啊"))
        self.assertTrue(validate_wake_word("一二三四五六七八九十一"))
        self.assertEqual(validate_wake_word("你好"), "")
        self.assertEqual(validate_wake_word("你好助手"), "")
        self.assertTrue(wake_word_warning("你好"))
        self.assertEqual(wake_word_warning("你好助手"), "")

    def test_wake_prefix_returns_command_or_empty_for_wake_only(self) -> None:
        self.assertEqual(
            wake_command_from_text("你好助手，今天天气怎么样？", "你好助手"),
            "今天天气怎么样?",
        )
        self.assertEqual(wake_command_from_text("你好助手！", "你好助手"), "")
        self.assertIsNone(wake_command_from_text("今天天气怎么样", "你好助手"))

    def test_wake_prefix_tolerates_spacing_and_punctuation(self) -> None:
        self.assertEqual(
            wake_command_from_text("你好 助手：打开记事本", "你好助手"),
            "打开记事本",
        )


class VoiceprintTests(unittest.TestCase):
    def test_store_keeps_only_one_local_embedding_and_can_delete_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = VoiceprintStore(Path(tmp) / "voiceprint.json")
            store.save(np.asarray([3.0, 4.0], dtype=np.float32))
            loaded = store.load()
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertAlmostEqual(float(np.linalg.norm(loaded)), 1.0, places=6)
            self.assertAlmostEqual(float(loaded[0]), 0.6, places=6)
            self.assertAlmostEqual(float(loaded[1]), 0.8, places=6)
            metadata = store.load_metadata()
            self.assertEqual(metadata["dimension"], 2)
            self.assertNotIn("audio", metadata)
            self.assertNotIn("samples", metadata)
            self.assertTrue(store.delete())
            self.assertFalse(store.exists())
            self.assertFalse(store.delete())

    def test_cosine_similarity(self) -> None:
        self.assertAlmostEqual(
            cosine_similarity([1.0, 0.0], [1.0, 0.0]), 1.0
        )
        self.assertAlmostEqual(
            cosine_similarity([1.0, 0.0], [0.0, 1.0]), 0.0
        )
        self.assertEqual(cosine_similarity([1.0], [1.0, 0.0]), 0.0)


class VoiceAssistantTests(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_configuration_uses_microphone_and_15s_defaults(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = make_config(
                input_device="USB Mic",
                output_device="USB Speaker",
            )
            manager = VoiceAssistantManager(
                context=object(), config=config, data_dir=tmp
            )
            runtime = manager._runtime_configuration()
            self.assertEqual(runtime["audio"]["capture_mode"], "microphone")
            self.assertEqual(runtime["audio"]["input_device"], "USB Mic")
            self.assertEqual(runtime["audio"]["output_device"], "USB Speaker")
            self.assertEqual(runtime["audio"]["sample_rate"], 16000)
            self.assertFalse(runtime["audio"]["barge_in"])
            self.assertEqual(config["audio"]["capture_mode"], "loopback")
            status = manager.status()
            self.assertEqual(status["follow_up_seconds"], 15.0)
            self.assertFalse(status["voiceprint_enrolled"])
            self.assertNotIn("last_user", status)
            self.assertNotIn("last_assistant", status)

    async def test_tools_switch_defaults_off_and_can_be_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            disabled = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )
            self.assertFalse(disabled.settings.enable_tools)
            self.assertFalse(disabled.status()["tools_enabled"])
            enabled = VoiceAssistantManager(
                context=object(),
                config=make_config(enable_tools=True),
                data_dir=tmp,
            )
            self.assertTrue(enabled.settings.enable_tools)
            self.assertTrue(enabled.status()["tools_enabled"])

    async def test_tool_driver_executes_with_owner_event_context(self) -> None:
        snapshot = OwnerEventSnapshot(
            umo="platform_a:FriendMessage:10001",
            platform_id="platform_a",
            platform_name="aiocqhttp",
            session_id="10001",
            self_id="bot-a",
            sender_id="10001",
            sender_name="owner",
        )

        class FakeTool:
            name = "echo_tool"
            active = True

            def __init__(self) -> None:
                self.event = None
                self.permissions = None
                self.args = None

            async def call(self, context, **kwargs):
                self.event = context.context.event
                self.permissions = context.context.permissions
                self.args = kwargs
                return "echo:" + str(kwargs.get("text", ""))

        tool = FakeTool()
        driver = AssistantToolDriver(
            context=SimpleNamespace(
                get_config=lambda: {"admins_id": ["10001"]}
            ),
            snapshot=snapshot,
            owner_qq="10001",
            toolset=SimpleNamespace(tools=[tool]),
        )
        self.assertEqual(
            await driver.execute("echo_tool", {"text": "你好"}),
            "echo:你好",
        )
        self.assertEqual(tool.args, {"text": "你好"})
        event = tool.event
        self.assertEqual(event.unified_msg_origin, snapshot.umo)
        self.assertEqual(event.get_sender_id(), "10001")
        self.assertEqual(event.get_self_id(), "bot-a")
        self.assertTrue(event.is_private_chat())
        self.assertEqual(event.role, "admin")
        self.assertTrue(tool.permissions.is_admin)

    async def test_tool_discovery_excludes_qq_call_and_inactive_tools(self) -> None:
        from astrbot.core.agent.tool import FunctionTool, ToolSet

        def make_tool(name: str, active: bool = True) -> FunctionTool:
            return FunctionTool(
                name=name,
                description="test " + name,
                parameters={"type": "object", "properties": {}},
                active=active,
            )

        full = ToolSet(
            tools=[
                make_tool("lookup_weather"),
                make_tool("start_qq_voice_call"),
                make_tool("end_qq_voice_call"),
                make_tool("inactive_tool", active=False),
            ]
        )
        context = SimpleNamespace(
            get_config=lambda: {"admins_id": []},
            get_llm_tool_manager=lambda: SimpleNamespace(
                get_full_tool_set=lambda: full
            ),
        )
        snapshot = OwnerEventSnapshot(
            umo="platform_a:FriendMessage:10001",
            platform_id="platform_a",
            platform_name="aiocqhttp",
            session_id="10001",
            self_id="bot-a",
            sender_id="10001",
            sender_name="owner",
        )
        driver = build_assistant_tool_driver(
            context=context, snapshot=snapshot, owner_qq="10001"
        )
        self.assertIsNotNone(driver)
        assert driver is not None
        self.assertEqual(driver.names, ("lookup_weather",))

    async def test_wake_and_each_command_need_speaker_verification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )
            manager._state = "standby"
            verify = AsyncMock(return_value=True)
            manager._speaker_allowed = verify
            utterance = make_utterance()

            self.assertIsNone(
                await manager._check_utterance(utterance, "你好助手")
            )
            self.assertEqual(manager.state, "awake")
            self.assertEqual(verify.await_count, 1)

            verify.return_value = False
            self.assertIsNone(
                await manager._check_utterance(utterance, "今天天气怎么样")
            )
            self.assertEqual(manager.state, "standby")
            self.assertEqual(verify.await_count, 2)

            verify.return_value = True
            command = await manager._check_utterance(
                utterance, "你好助手，今天天气怎么样"
            )
            self.assertEqual(command, "今天天气怎么样")
            self.assertEqual(manager.state, "processing")
            self.assertEqual(verify.await_count, 3)

    async def test_follow_up_expires_without_reverifying_plain_speech(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )
            manager._state = "awake"
            manager._awake_until = time.monotonic() - 1.0
            verify = AsyncMock(return_value=True)
            manager._speaker_allowed = verify
            self.assertIsNone(
                await manager._check_utterance(make_utterance(), "帮我查天气")
            )
            verify.assert_not_awaited()
            self.assertEqual(manager.state, "standby")

    async def test_consent_wait_is_enforced_and_successful_enrollment_saves_embedding(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )

            class FakeEmbedder:
                def embed(self, samples, sample_rate):
                    return np.asarray([3.0, 4.0], dtype=np.float32)

            manager._embedder = FakeEmbedder()
            consent = manager.issue_voiceprint_consent()
            token = consent["token"]
            self.assertEqual(consent["wait_seconds"], 10.0)
            with self.assertRaises(VoiceprintError):
                await manager.enroll_voiceprint(token)
            manager._consent_tokens[token] -= 11.0
            with (
                patch(
                    "core.voice_assistant.record_voiceprint_audio",
                    return_value=np.ones(16000, dtype=np.int16),
                ),
                patch(
                    "core.voice_assistant.voiced_milliseconds",
                    return_value=700,
                ),
            ):
                result = await manager.enroll_voiceprint(token)
            self.assertTrue(result["saved"])
            loaded = manager.voiceprints.load()
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertAlmostEqual(float(loaded[0]), 0.6, places=6)
            self.assertAlmostEqual(float(loaded[1]), 0.8, places=6)
            self.assertEqual(
                [p.suffix for p in Path(tmp).rglob("*") if p.is_file()],
                [".json"],
            )

    async def test_reopening_consent_invalidates_previous_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )
            first = manager.issue_voiceprint_consent()["token"]
            second = manager.issue_voiceprint_consent()["token"]
            self.assertNotEqual(first, second)
            with self.assertRaises(VoiceprintError):
                await manager.enroll_voiceprint(first)

    async def test_speaker_verification_failure_is_not_stored_as_an_error(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )
            manager._state = "standby"
            manager._speaker_allowed = AsyncMock(return_value=False)
            await manager._check_utterance(make_utterance(), "你好助手")
            self.assertEqual(manager.last_error, "")
            self.assertEqual(manager.state, "standby")

    async def test_failed_voiceprint_check_logs_only_generic_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )
            manager.voiceprints.save(np.asarray([1.0, 0.0], dtype=np.float32))

            class OtherEmbedder:
                def embed(self, samples, sample_rate):
                    return np.asarray([0.0, 1.0], dtype=np.float32)

            manager._embedder = OtherEmbedder()
            with patch("core.voice_assistant.logger.warning") as warning:
                self.assertFalse(
                    await manager._speaker_allowed(make_utterance())
                )
            self.assertEqual(warning.call_count, 1)
            logged = " ".join(str(item) for item in warning.call_args.args)
            self.assertIn("声纹验证未通过", logged)
            self.assertNotIn("0.0", logged)
            self.assertNotIn("0.55", logged)

    async def test_voiceprint_error_log_omits_exception_details(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )
            manager.voiceprints.save(np.asarray([1.0, 0.0], dtype=np.float32))

            class BrokenEmbedder:
                def embed(self, samples, sample_rate):
                    raise VoiceprintError("SECRET-embedding-value-and-audio")

            manager._embedder = BrokenEmbedder()
            with patch("core.voice_assistant.logger.warning") as warning:
                self.assertFalse(
                    await manager._speaker_allowed(make_utterance())
                )
            self.assertEqual(warning.call_count, 1)
            logged = " ".join(str(item) for item in warning.call_args.args)
            self.assertIn("VoiceprintError", logged)
            self.assertNotIn("SECRET", logged)

    async def test_error_report_excludes_audio_transcript_and_voiceprint_data(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )
            manager.voiceprints.save(np.asarray([1.0, 0.0], dtype=np.float32))

            class OtherEmbedder:
                def embed(self, samples, sample_rate):
                    return np.asarray([0.0, 1.0], dtype=np.float32)

            manager._embedder = OtherEmbedder()
            with patch("core.voice_assistant.logger.warning"):
                await manager._speaker_allowed(make_utterance())
            report = manager.build_error_report()
            text = json.dumps(report, ensure_ascii=False)
            self.assertIn("声纹验证未通过", text)
            self.assertFalse(report["privacy"]["includes_audio"])
            self.assertFalse(report["privacy"]["includes_transcript"])
            self.assertFalse(report["privacy"]["includes_voiceprint_data"])
            self.assertFalse(report["privacy"]["includes_similarity_score"])

            def key_names(value):
                if isinstance(value, dict):
                    names = set(value)
                    for child in value.values():
                        names.update(key_names(child))
                    return names
                if isinstance(value, list):
                    names = set()
                    for child in value:
                        names.update(key_names(child))
                    return names
                return set()

            names = key_names(report)
            for forbidden in (
                "audio",
                "transcript",
                "embedding",
                "embedding_vector",
                "similarity",
                "score",
                "voiceprint_enrolled",
                "voiceprint_model_ready",
                "voiceprint_data",
                "voiceprint_vector",
            ):
                self.assertNotIn(forbidden, names)

    def test_stt_privacy_classification(self) -> None:
        self.assertTrue(stt_is_local("sensevoice_stt_selfhost"))
        self.assertTrue(stt_is_local("openai_whisper_selfhost"))
        self.assertFalse(stt_is_local("openai_whisper_api"))
        self.assertEqual(stt_privacy_info("sensevoice", "sensevoice_stt_selfhost")["warning"], "")
        info = stt_privacy_info("whisper_cloud", "openai_whisper_api")
        self.assertFalse(info["local"])
        self.assertIn("隐私泄露风险", info["warning"])

    def test_call_status_exposes_cloud_stt_privacy_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = make_config()
            config["providers"] = {"stt_provider_id": "cloud_stt"}
            context = SimpleNamespace(
                get_provider_by_id=lambda provider_id: SimpleNamespace(
                    provider_config={"type": "openai_whisper_api"}
                )
            )
            manager = VoiceCallManager(
                context=context, config=config, data_dir=tmp
            )
            info = manager._stt_privacy_status()
            self.assertFalse(info["local"])
            self.assertIn("隐私泄露风险", info["warning"])

    def test_owner_snapshot_survives_manager_reconstruction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = make_config()
            config["owner_qq"] = "10001"
            snapshot = OwnerEventSnapshot(
                umo="platform_a:FriendMessage:10001",
                platform_id="platform_a",
                platform_name="aiocqhttp",
                session_id="10001",
                self_id="bot-a",
                sender_id="10001",
                sender_name="owner",
            )
            first = VoiceCallManager(
                context=object(), config=config, data_dir=tmp
            )
            first._save_owner_snapshot(snapshot)
            second = VoiceCallManager(
                context=object(), config=config, data_dir=tmp
            )
            self.assertEqual(second.current_owner_snapshot(), snapshot)


if __name__ == "__main__":
    unittest.main()
