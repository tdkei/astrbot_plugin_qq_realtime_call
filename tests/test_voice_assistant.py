from __future__ import annotations

import json
import io
import sys
import tempfile
import time
import unittest
import wave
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
from core.assistant_agent import (  # noqa: E402
    AssistantAgentError,
    build_assistant_agent_runner,
)
from core.call_context import OwnerEventSnapshot  # noqa: E402
from core.conversation import TurnHistory  # noqa: E402
from core.manager import VoiceCallManager  # noqa: E402
from core.session import VoiceCallSession  # noqa: E402
from core.vad import Utterance  # noqa: E402
from core.voice_assistant import (  # noqa: E402
    AssistantConsentError,
    AssistantSettings,
    VoiceAssistantManager,
    WakeWordRoute,
    parse_wake_word_routes,
    validate_wake_word,
    validate_wake_word_routes,
    wake_command_from_text,
    wake_command_from_fuzzy_text,
    wake_word_routes_warning,
    wake_word_warning,
)
from core.voiceprint import (  # noqa: E402
    VoiceprintError,
    VoiceprintStore,
    combine_voiceprint_embeddings,
    cosine_similarity,
    load_voiceprint_file_samples,
    voiceprint_file_preview_wav,
)


def make_config(**assistant_overrides):
    assistant = {
        "enabled": False,
        "wake_word_instances": [
            {"wake_word": "你好助手", "instance": "assistant"}
        ],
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


def write_pcm_wav(
    path: Path, samples: np.ndarray, sample_rate: int = 16000
) -> None:
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(sample_rate)
        output.writeframes(np.asarray(samples, dtype=np.int16).tobytes())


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

    def test_wake_word_fuzzy_matching_accepts_asr_homophones(self) -> None:
        self.assertEqual(
            wake_command_from_fuzzy_text("住手1", "助手1"), ""
        )
        self.assertEqual(
            wake_command_from_fuzzy_text("住手2，打开台灯", "助手2"),
            "打开台灯",
        )
        self.assertEqual(
            wake_command_from_fuzzy_text("住手1打开台灯", "助手1"),
            "打开台灯",
        )
        self.assertEqual(
            wake_command_from_fuzzy_text("助1能听到吗", "助手1"),
            "能听到吗",
        )
        self.assertIsNone(
            wake_command_from_fuzzy_text("今天天气怎么样", "助手1")
        )
        self.assertIsNone(wake_command_from_fuzzy_text("助手", "助手2"))
        self.assertIsNone(
            wake_command_from_fuzzy_text("你好助手，打开灯", "你好助手二")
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

    def test_multiple_embeddings_are_averaged_and_normalized(self) -> None:
        combined = combine_voiceprint_embeddings(
            [
                np.asarray([1.0, 0.0], dtype=np.float32),
                np.asarray([0.0, 2.0], dtype=np.float32),
            ]
        )
        self.assertAlmostEqual(float(np.linalg.norm(combined)), 1.0, places=6)
        self.assertAlmostEqual(float(combined[0]), 0.7071067, places=5)
        self.assertAlmostEqual(float(combined[1]), 0.7071067, places=5)

    def test_voiceprint_file_read_and_preview_leave_source_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "voice.wav"
            write_pcm_wav(
                source,
                np.full(16000, 1000, dtype=np.int16),
            )
            before = source.read_bytes()
            pcm, duration = load_voiceprint_file_samples(source)
            self.assertEqual(pcm.dtype, np.int16)
            self.assertEqual(pcm.size, 16000)
            self.assertAlmostEqual(duration, 1.0, places=3)
            preview, preview_duration = voiceprint_file_preview_wav(source)
            self.assertTrue(preview.startswith(b"RIFF"))
            with wave.open(io.BytesIO(preview), "rb") as decoded:
                self.assertEqual(decoded.getframerate(), 16000)
                self.assertEqual(decoded.getnchannels(), 1)
            self.assertAlmostEqual(preview_duration, 1.0, places=3)
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(
                [item.name for item in Path(tmp).iterdir()], ["voice.wav"]
            )
            with self.assertRaises(VoiceprintError):
                load_voiceprint_file_samples(Path(tmp) / "missing.wav")
            unsupported = Path(tmp) / "voice.txt"
            unsupported.write_text("not audio", encoding="utf-8")
            with self.assertRaises(VoiceprintError):
                load_voiceprint_file_samples(unsupported)


class WakeWordRouteTests(unittest.TestCase):
    def test_route_validation_rejects_duplicates_and_bad_rows(self) -> None:
        raw = [
            {"wake_word": "助手1", "instance": "111"},
            {"wake_word": "助手2", "instance": "222"},
            {"wake_word": "", "instance": ""},
        ]
        routes = parse_wake_word_routes(raw)
        self.assertEqual(
            routes,
            (
                WakeWordRoute("助手1", "111"),
                WakeWordRoute("助手2", "222"),
            ),
        )
        self.assertEqual(validate_wake_word_routes(routes), "")
        self.assertTrue(validate_wake_word_routes(()))
        self.assertEqual(
            validate_wake_word_routes((), require_any=False), ""
        )
        self.assertTrue(
            validate_wake_word_routes(
                (
                    WakeWordRoute("助手1", "111"),
                    WakeWordRoute("助手1", "222"),
                )
            )
        )
        self.assertTrue(
            validate_wake_word_routes(
                (WakeWordRoute("助手1", ""),)
            )
        )
        self.assertTrue(
            validate_wake_word_routes(
                (WakeWordRoute("啊", "111"),)
            )
        )
        self.assertIn(
            "2 个字",
            wake_word_routes_warning(
                (WakeWordRoute("助手", "111"),)
            ),
        )

    def test_old_single_wake_word_default_is_ignored(self) -> None:
        settings = AssistantSettings.from_config(
            {"assistant": {"wake_word": "你好助手"}}
        )
        self.assertFalse(hasattr(settings, "wake_word"))
        self.assertEqual(settings.wake_word_instances, ())


class VoiceAssistantTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        mic_probe = patch(
            "core.voice_assistant.other_microphone_users",
            return_value=[],
        )
        mic_probe.start()
        self.addCleanup(mic_probe.stop)

    async def test_wake_word_mappings_are_required_and_old_default_is_gone(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(),
                config=make_config(
                    wake_word="你好助手", wake_word_instances=[]
                ),
                data_dir=tmp,
            )
            self.assertEqual(manager.settings.wake_word_instances, ())
            self.assertEqual(
                manager._match_wake_command("你好助手，打开灯"),
                (None, None, None),
            )
            status = manager.status()
            self.assertNotIn("wake_word", status)
            self.assertNotIn("wake_word_warning", status)
            self.assertEqual(status["wake_word_instances"], [])
            self.assertTrue(
                validate_wake_word_routes(
                    manager.settings.wake_word_instances
                )
            )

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
            self.assertTrue(status["verify_after_wake"])
            self.assertFalse(status["allow_other_microphone_use"])
            self.assertEqual(status["microphone_use_mode"], "block_all")
            self.assertEqual(status["microphone_use_whitelist"], [])
            self.assertEqual(status["microphone_use_blacklist"], [])
            self.assertEqual(status["other_microphone_rule"], "none")
            self.assertTrue(status["other_microphone_allowed"])
            self.assertEqual(status["voiceprint_threshold"], 0.45)
            self.assertIn("other_microphone_apps", status)
            self.assertFalse(status["voiceprint_enrolled"])
            self.assertNotIn("last_user", status)
            self.assertNotIn("last_assistant", status)

    async def test_verify_after_wake_opt_out_skips_only_followup_checks(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(),
                config=make_config(verify_after_wake=False),
                data_dir=tmp,
            )
            self.assertFalse(manager.settings.verify_after_wake)
            self.assertFalse(manager.status()["verify_after_wake"])
            manager._state = "standby"
            manager._active_target_key = "assistant"
            verify = AsyncMock(return_value=True)
            manager._speaker_allowed = verify
            utterance = make_utterance()

            self.assertIsNone(
                await manager._check_utterance(utterance, "你好助手")
            )
            self.assertEqual(manager.state, "awake")
            self.assertEqual(verify.await_count, 1)

            self.assertEqual(
                await manager._check_utterance(utterance, "打开台灯"),
                "打开台灯",
            )
            self.assertEqual(verify.await_count, 1)
            self.assertEqual(manager.state, "processing")

            # A wake word inside the utterance is still verified, including
            # when the same utterance also contains the command.
            self.assertEqual(
                await manager._check_utterance(
                    utterance, "你好助手，打开台灯"
                ),
                "打开台灯",
            )
            self.assertEqual(verify.await_count, 2)

    async def test_longest_mapped_wake_word_selects_route_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(),
                config=make_config(
                    wake_word_instances=[
                        {"wake_word": "你好助手二", "instance": "111"},
                        {"wake_word": "助手2", "instance": "222"},
                    ]
                ),
                data_dir=tmp,
            )
            self.assertEqual(
                manager._match_wake_command("你好助手二，打开灯"),
                ("你好助手二", "111", "打开灯"),
            )
            self.assertEqual(
                manager._match_wake_command("助手2，打开灯"),
                ("助手2", "222", "打开灯"),
            )
            self.assertEqual(
                manager._match_wake_command("你好助手，打开灯"),
                (None, None, None),
            )
            self.assertEqual(
                manager._match_wake_command("只是普通说话"),
                (None, None, None),
            )

    async def test_asr_homophone_wake_word_selects_mapped_instance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(),
                config=make_config(
                    wake_word_instances=[
                        {"wake_word": "助手1", "instance": "111"},
                        {"wake_word": "助手2", "instance": "222"},
                    ]
                ),
                data_dir=tmp,
            )
            self.assertEqual(
                manager._match_wake_command("住手2，打开台灯"),
                ("助手2", "222", "打开台灯"),
            )
            self.assertEqual(
                manager._match_wake_command("住手1"),
                ("助手1", "111", ""),
            )
            self.assertEqual(
                manager._match_wake_command("助1能听到吗"),
                ("助手1", "111", "能听到吗"),
            )

    async def test_wake_word_route_switches_target_before_command(self) -> None:
        snapshot_a = OwnerEventSnapshot(
            umo="platform_a:FriendMessage:10001",
            platform_id="platform_a",
            session_id="10001",
            self_id="bot-a",
            sender_id="10001",
        )
        snapshot_b = OwnerEventSnapshot(
            umo="platform_a:FriendMessage:10001",
            platform_id="platform_a",
            session_id="10001",
            self_id="bot-b",
            sender_id="10001",
        )
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(),
                config=make_config(
                    wake_word_instances=[
                        {"wake_word": "你好助手", "instance": "bot-a"},
                        {"wake_word": "助手2", "instance": "bot-b"}
                    ]
                ),
                data_dir=tmp,
            )
            manager._active_target_key = "bot-a"
            manager._target_snapshots = {
                "bot-a": snapshot_a,
                "bot-b": snapshot_b,
            }
            manager.session = SimpleNamespace(
                select_assistant_instance=AsyncMock()
            )
            manager._speaker_allowed = AsyncMock(return_value=True)
            manager._state = "standby"
            command = await manager._check_utterance(
                make_utterance(), "助手2，打开台灯"
            )
            self.assertEqual(command, "打开台灯")
            select_call = manager.session.select_assistant_instance.await_args
            self.assertIs(select_call.kwargs["snapshot"], snapshot_b)
            self.assertEqual(select_call.kwargs["instance_id"], "bot-b")
            self.assertIsNone(select_call.kwargs["agent_runner"])
            self.assertIsNone(select_call.kwargs["tool_driver"])
            self.assertEqual(manager._active_target_key, "bot-b")
            self.assertEqual(manager.state, "processing")

            manager._state = "standby"
            manager._awake_until = 0.0
            manager.session.select_assistant_instance.reset_mock()
            self.assertIsNone(
                await manager._check_utterance(make_utterance(), "你好助手")
            )
            select_call = manager.session.select_assistant_instance.await_args
            self.assertIs(select_call.kwargs["snapshot"], snapshot_a)
            self.assertEqual(select_call.kwargs["instance_id"], "bot-a")
            self.assertEqual(manager._active_target_key, "bot-a")
            self.assertEqual(manager.state, "awake")

    async def test_session_switch_isolates_histories_and_updates_drivers(self) -> None:
        session = object.__new__(VoiceCallSession)
        session.reason = "assistant"
        session._assistant_instance_key = "bot-a"
        session.pipeline_settings = SimpleNamespace(
            max_history_messages=10, max_history_chars=1000
        )
        history_a = TurnHistory(max_messages=10, max_chars=1000)
        history_a.add_user("之前的内容")
        session.history = history_a
        session._assistant_histories = {"bot-a": history_a}
        session.pipeline = SimpleNamespace(
            history=history_a,
            agent_driver=None,
            tool_driver=None,
            prompt_manager="old",
        )
        session.owner_snapshot = OwnerEventSnapshot(
            umo="platform_a:FriendMessage:10001",
            platform_id="platform_a",
            session_id="10001",
            self_id="bot-a",
            sender_id="10001",
        )
        session.instance_id = "bot-a"
        session.astrbot_context = None
        session._assistant_agent_runner = None
        session._assistant_tool_driver = None
        session._apply_tts_profile = AsyncMock()
        snapshot_b = OwnerEventSnapshot(
            umo="platform_a:FriendMessage:10001",
            platform_id="platform_a",
            session_id="10001",
            self_id="bot-b",
            sender_id="10001",
        )
        runner = object()
        tool_driver = object()

        await session.select_assistant_instance(
            snapshot=snapshot_b,
            instance_id="bot-b",
            agent_runner=runner,
            tool_driver=tool_driver,
        )
        self.assertIsNot(session.history, history_a)
        self.assertIs(session.pipeline.history, session.history)
        self.assertIs(session.pipeline.agent_driver, runner)
        self.assertIs(session.pipeline.tool_driver, tool_driver)
        self.assertIsNone(session.pipeline.prompt_manager)
        self.assertIs(session._assistant_histories["bot-a"], history_a)
        self.assertEqual(session.owner_snapshot.self_id, "bot-b")
        self.assertEqual(session.instance_id, "bot-b")

        await session.select_assistant_instance(
            snapshot=session.owner_snapshot,
            instance_id="bot-a",
        )
        self.assertIs(session.history, history_a)
        self.assertIs(session.pipeline.history, history_a)
        self.assertIsNone(session.pipeline.agent_driver)
        self.assertIsNone(session.pipeline.tool_driver)
        self.assertEqual(session._apply_tts_profile.await_count, 2)

    async def test_disabling_verify_after_wake_needs_five_second_consent(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )
            consent = manager.issue_verify_after_wake_disable_consent()
            token = consent["token"]
            self.assertEqual(consent["wait_seconds"], 5.0)
            with self.assertRaises(AssistantConsentError):
                manager.consume_verify_after_wake_disable_consent(token)
            manager._verify_disable_tokens[token] -= 5.1
            manager.consume_verify_after_wake_disable_consent(token)
            with self.assertRaises(AssistantConsentError):
                manager.consume_verify_after_wake_disable_consent(token)

            first = manager.issue_verify_after_wake_disable_consent()[
                "token"
            ]
            second = manager.issue_verify_after_wake_disable_consent()[
                "token"
            ]
            self.assertNotEqual(first, second)
            with self.assertRaises(AssistantConsentError):
                manager.consume_verify_after_wake_disable_consent(first)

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

    async def test_full_agent_runner_uses_current_owner_agent_contract(self) -> None:
        from astrbot.api.agents import TurnStatus

        snapshot = OwnerEventSnapshot(
            umo="platform_a:FriendMessage:10001",
            platform_id="platform_a",
            platform_name="aiocqhttp",
            session_id="10001",
            self_id="bot-a",
            sender_id="10001",
            sender_name="owner",
        )

        class FakeRun:
            async def result(self):
                return SimpleNamespace(
                    status=TurnStatus.COMPLETED, text="已帮你处理。"
                )

        class FakeAgent:
            def __init__(self) -> None:
                self.calls: list[dict] = []

            async def run_turn(self, **kwargs):
                self.calls.append(kwargs)
                return FakeRun()

        agent = FakeAgent()
        context = SimpleNamespace(
            agent=agent,
            get_config=lambda: {"admins_id": ["10001"]},
            get_platform_inst=lambda platform_id: (
                object() if platform_id == "platform_a" else None
            ),
        )
        runner = build_assistant_agent_runner(
            context=context, snapshot=snapshot, owner_qq="10001"
        )
        self.assertIsNotNone(runner)
        assert runner is not None
        self.assertEqual(await runner.generate("帮我处理一下"), "已帮你处理。")
        call = agent.calls[0]
        self.assertEqual(call["umo"], snapshot.umo)
        self.assertFalse(call["send_to_user"])
        self.assertEqual(call["source_event"].get_sender_id(), "10001")
        self.assertEqual(call["source_event"].role, "admin")
        self.assertEqual(call["input_message"][0].text, "帮我处理一下")
        self.assertIn("astrbot_plugin_qq_realtime_call", call["metadata"])

    async def test_full_agent_runner_requires_host_api_and_usable_platform(
        self,
    ) -> None:
        snapshot = OwnerEventSnapshot(
            umo="platform_a:FriendMessage:10001",
            platform_id="platform_a",
            session_id="10001",
            self_id="bot-a",
            sender_id="10001",
        )
        no_agent = SimpleNamespace(
            get_platform_inst=lambda platform_id: object()
        )
        self.assertIsNone(
            build_assistant_agent_runner(
                context=no_agent, snapshot=snapshot, owner_qq="10001"
            )
        )
        no_platform = SimpleNamespace(
            agent=SimpleNamespace(run_turn=AsyncMock()),
            get_platform_inst=lambda platform_id: None,
        )
        self.assertIsNone(
            build_assistant_agent_runner(
                context=no_platform, snapshot=snapshot, owner_qq="10001"
            )
        )

    async def test_full_agent_runner_fails_cleanly_on_failed_turn(self) -> None:
        from astrbot.api.agents import TurnStatus

        snapshot = OwnerEventSnapshot(
            umo="platform_a:FriendMessage:10001",
            platform_id="platform_a",
            session_id="10001",
            self_id="bot-a",
            sender_id="10001",
        )

        class FakeRun:
            async def result(self):
                return SimpleNamespace(
                    status=TurnStatus.FAILED,
                    text="",
                    error=SimpleNamespace(code="provider_error"),
                )

        class FakeAgent:
            async def run_turn(self, **kwargs):
                return FakeRun()

        context = SimpleNamespace(
            agent=FakeAgent(),
            get_platform_inst=lambda platform_id: object(),
        )
        runner = build_assistant_agent_runner(
            context=context, snapshot=snapshot, owner_qq="10001"
        )
        self.assertIsNotNone(runner)
        assert runner is not None
        with self.assertRaises(AssistantAgentError):
            await runner.generate("测试")

    async def test_wake_and_each_command_need_speaker_verification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )
            manager._state = "standby"
            verify = AsyncMock(return_value=True)
            manager._speaker_allowed = verify
            utterance = make_utterance()
            manager._active_target_key = "assistant"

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

    async def test_other_app_microphone_use_blocks_unless_opted_in(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )
            manager._active_target_key = "assistant"
            manager._state = "standby"
            verify = AsyncMock(return_value=True)
            manager._speaker_allowed = verify
            manager._other_microphone_users = lambda: ["Other.exe"]
            self.assertEqual(
                manager.status()["other_microphone_apps"], ["Other.exe"]
            )
            self.assertIsNone(
                await manager._check_utterance(make_utterance(), "你好助手")
            )
            verify.assert_not_awaited()
            self.assertEqual(manager.state, "standby")

            allowed = VoiceAssistantManager(
                context=object(),
                config=make_config(allow_other_microphone_use=True),
                data_dir=tmp,
            )
            allowed._active_target_key = "assistant"
            allowed._state = "standby"
            allowed_verify = AsyncMock(return_value=True)
            allowed._speaker_allowed = allowed_verify
            allowed._other_microphone_users = lambda: ["Other.exe"]
            self.assertTrue(allowed.settings.allow_other_microphone_use)
            self.assertEqual(allowed.settings.microphone_use_mode, "allow_all")
            self.assertIsNone(
                await allowed._check_utterance(make_utterance(), "你好助手")
            )
            allowed_verify.assert_awaited_once()
            self.assertEqual(allowed.state, "awake")

    async def test_microphone_use_modes_gate_other_apps(self) -> None:
        async def run_case(
            users: list[str],
            mode: str,
            whitelist: list[str],
            blacklist: list[str],
        ) -> tuple[str, int, bool, str]:
            with tempfile.TemporaryDirectory() as tmp:
                manager = VoiceAssistantManager(
                    context=object(),
                    config=make_config(
                        microphone_use_mode=mode,
                        microphone_use_whitelist=whitelist,
                        microphone_use_blacklist=blacklist,
                    ),
                    data_dir=tmp,
                )
                manager._active_target_key = "assistant"
                manager._state = "standby"
                verify = AsyncMock(return_value=True)
                manager._speaker_allowed = verify
                manager._other_microphone_users = lambda: list(users)
                await manager._check_utterance(make_utterance(), "你好助手")
                status = manager.status()
                return (
                    manager.state,
                    verify.await_count,
                    status["other_microphone_allowed"],
                    status["other_microphone_rule"],
                )

        self.assertEqual(
            await run_case(["QQ.exe"], "allow_all", ["ignored"], ["ignored"]),
            ("awake", 1, True, "allow_all"),
        )
        self.assertEqual(
            await run_case(["QQ.exe"], "block_all", ["QQ"], ["QQ"]),
            ("standby", 0, False, "block_all"),
        )
        self.assertEqual(
            await run_case(["QQ.exe"], "blacklist", [], ["qq.exe"]),
            ("standby", 0, False, "blacklist"),
        )
        self.assertEqual(
            await run_case(["Other.exe"], "blacklist", ["Other"], ["QQ"]),
            ("awake", 1, True, "blacklist"),
        )
        self.assertEqual(
            await run_case(["QQ.exe"], "whitelist", ["qq"], []),
            ("awake", 1, True, "whitelist"),
        )
        self.assertEqual(
            await run_case(["Other.exe"], "whitelist", ["QQ"], ["Other"]),
            ("standby", 0, False, "whitelist"),
        )
        self.assertEqual(
            await run_case(
                ["QQ.exe", "chrome.exe"], "whitelist", ["chrome"], []
            ),
            ("awake", 1, True, "whitelist"),
        )
        self.assertEqual(
            await run_case([], "block_all", [], []),
            ("awake", 1, True, "none"),
        )

    async def test_blocked_microphone_rule_pauses_and_resumes_capture(
        self,
    ) -> None:
        class FakeSession:
            running = True
            closed = False

            def __init__(self) -> None:
                self.capture_paused = False
                self.pause_calls = 0
                self.resume_calls = 0

            async def pause_capture(self) -> bool:
                self.pause_calls += 1
                self.capture_paused = True
                return True

            async def resume_capture(self) -> bool:
                self.resume_calls += 1
                self.capture_paused = False
                return True

        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(),
                config=make_config(microphone_use_mode="block_all"),
                data_dir=tmp,
            )
            apps = ["QQ.exe"]
            manager._other_microphone_users = lambda: list(apps)
            session = FakeSession()
            manager.session = session  # type: ignore[assignment]
            await manager._sync_other_microphone_capture()
            self.assertTrue(session.capture_paused)
            self.assertEqual(session.pause_calls, 1)
            self.assertTrue(manager.status()["microphone_capture_paused"])
            await manager._sync_other_microphone_capture()
            self.assertEqual(session.pause_calls, 1)

            apps.clear()
            await manager._sync_other_microphone_capture()
            self.assertFalse(session.capture_paused)
            self.assertEqual(session.resume_calls, 1)
            self.assertFalse(manager.status()["microphone_capture_paused"])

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
            self.assertFalse(
                manager.status()["voiceprint_retry_available"]
            )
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
            self.assertFalse(
                manager.status()["voiceprint_retry_available"]
            )

    async def test_multiple_audio_files_enroll_averaged_voiceprint_without_saving_audio(
        self,
    ) -> None:
        class FileEmbedder:
            def __init__(self) -> None:
                self.calls = 0

            def embed(self, samples, sample_rate):
                self.calls += 1
                level = float(np.mean(samples))
                return (
                    np.asarray([1.0, 0.0], dtype=np.float32)
                    if level < 1500
                    else np.asarray([0.0, 1.0], dtype=np.float32)
                )

        with (
            tempfile.TemporaryDirectory() as data_tmp,
            tempfile.TemporaryDirectory() as source_tmp,
        ):
            manager = VoiceAssistantManager(
                context=object(),
                config=make_config(),
                data_dir=data_tmp,
            )
            embedder = FileEmbedder()
            manager._embedder = embedder
            first = Path(source_tmp) / "first.wav"
            second = Path(source_tmp) / "second.wav"
            write_pcm_wav(first, np.full(16000, 1000, dtype=np.int16))
            write_pcm_wav(second, np.full(16000, 2000, dtype=np.int16))
            before = {p.name: p.read_bytes() for p in (first, second)}

            token = manager.issue_voiceprint_consent()["token"]
            with self.assertRaises(VoiceprintError):
                await manager.enroll_voiceprint_from_files(
                    token, [str(first), str(second)]
                )
            manager._consent_tokens[token] -= 11.0
            with patch(
                "core.voice_assistant.voiced_milliseconds",
                return_value=1000,
            ):
                result = await manager.enroll_voiceprint_from_files(
                    token, [str(first), str(second)]
                )
            self.assertTrue(result["saved"])
            self.assertEqual(result["source"], "files")
            self.assertEqual(result["file_count"], 2)
            self.assertEqual(embedder.calls, 2)
            loaded = manager.voiceprints.load()
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertAlmostEqual(float(loaded[0]), 0.7071067, places=5)
            self.assertAlmostEqual(float(loaded[1]), 0.7071067, places=5)
            self.assertEqual(
                {p.name: p.read_bytes() for p in (first, second)}, before
            )
            self.assertEqual(
                [p.suffix for p in Path(source_tmp).iterdir()], [".wav", ".wav"]
            )
            self.assertEqual(
                [p.suffix for p in Path(data_tmp).rglob("*") if p.is_file()],
                [".json"],
            )
            self.assertFalse(
                manager.status()["voiceprint_retry_available"]
            )

    async def test_mic_batch_waits_for_explicit_finish_before_extracting(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )

            class BatchEmbedder:
                def __init__(self) -> None:
                    self.calls = 0

                def embed(self, samples, sample_rate):
                    self.calls += 1
                    return (
                        np.asarray([1.0, 0.0], dtype=np.float32)
                        if float(np.mean(samples)) < 1500
                        else np.asarray([0.0, 1.0], dtype=np.float32)
                    )

            embedder = BatchEmbedder()
            manager._embedder = embedder
            token = manager.issue_voiceprint_consent()["token"]
            manager._consent_tokens[token] -= 11.0
            first_clip = np.full(16000, 1000, dtype=np.int16)
            second_clip = np.full(16000, 2000, dtype=np.int16)
            with (
                patch(
                    "core.voice_assistant.record_voiceprint_audio",
                    side_effect=[first_clip, second_clip],
                ) as recorder,
                patch(
                    "core.voice_assistant.voiced_milliseconds",
                    return_value=1000,
                ),
            ):
                first = await manager.record_voiceprint_mic_sample(token)
                self.assertEqual(first["count"], 1)
                self.assertIsNone(manager.voiceprints.load())
                self.assertEqual(embedder.calls, 0)
                second = await manager.record_voiceprint_mic_sample(token)
                self.assertEqual(second["count"], 2)
                self.assertIsNone(manager.voiceprints.load())
                self.assertEqual(embedder.calls, 0)
                result = await manager.finish_voiceprint_mic_enrollment(token)
            self.assertTrue(result["saved"])
            self.assertEqual(result["source"], "microphone_batch")
            self.assertEqual(result["clip_count"], 2)
            self.assertEqual(recorder.call_count, 2)
            self.assertEqual(embedder.calls, 2)
            self.assertEqual(manager._mic_batch_samples, [])
            self.assertEqual(manager._mic_batch_token, "")
            self.assertNotIn(token, manager._consent_tokens)
            loaded = manager.voiceprints.load()
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertAlmostEqual(float(loaded[0]), 0.7071067, places=5)
            self.assertAlmostEqual(float(loaded[1]), 0.7071067, places=5)
            self.assertEqual(
                [p.suffix for p in Path(tmp).rglob("*") if p.is_file()],
                [".json"],
            )

    async def test_mic_batch_cancel_discards_clips_and_invalidates_consent(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )
            token = manager.issue_voiceprint_consent()["token"]
            manager._consent_tokens[token] -= 11.0
            with (
                patch(
                    "core.voice_assistant.record_voiceprint_audio",
                    return_value=np.ones(16000, dtype=np.int16),
                ),
                patch(
                    "core.voice_assistant.voiced_milliseconds",
                    return_value=1000,
                ),
            ):
                await manager.record_voiceprint_mic_sample(token)
            self.assertEqual(len(manager._mic_batch_samples), 1)
            result = await manager.cancel_voiceprint_mic_enrollment(token)
            self.assertTrue(result["cancelled"])
            self.assertEqual(result["discarded_clips"], 1)
            self.assertEqual(manager._mic_batch_samples, [])
            self.assertNotIn(token, manager._consent_tokens)
            self.assertIsNone(manager.voiceprints.load())
            with self.assertRaises(VoiceprintError):
                await manager.finish_voiceprint_mic_enrollment(token)

    async def test_mic_batch_enforces_clip_limit_and_keeps_failed_first_retry(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )
            token = manager.issue_voiceprint_consent()["token"]
            manager._consent_tokens[token] -= 11.0
            with (
                patch(
                    "core.voice_assistant.record_voiceprint_audio",
                    return_value=np.ones(16000, dtype=np.int16),
                ) as recorder,
                patch(
                    "core.voice_assistant.voiced_milliseconds",
                    return_value=1000,
                ),
                patch(
                    "core.voice_assistant.VOICEPRINT_MIC_BATCH_MAX_CLIPS",
                    2,
                ),
            ):
                await manager.record_voiceprint_mic_sample(token)
                await manager.record_voiceprint_mic_sample(token)
                with self.assertRaises(VoiceprintError):
                    await manager.record_voiceprint_mic_sample(token)
            self.assertEqual(recorder.call_count, 2)
            failed = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )
            token2 = failed.issue_voiceprint_consent()["token"]
            failed._consent_tokens[token2] -= 11.0
            with (
                patch(
                    "core.voice_assistant.record_voiceprint_audio",
                    side_effect=VoiceprintError("没有语音"),
                ),
                self.assertRaises(VoiceprintError),
            ):
                await failed.record_voiceprint_mic_sample(token2)
            self.assertTrue(failed._voiceprint_retry_token)
            self.assertNotEqual(failed._voiceprint_retry_token, token2)
            self.assertNotIn(token2, failed._consent_tokens)
            self.assertTrue(failed.status()["voiceprint_retry_available"])

    async def test_failed_enrollment_retry_needs_no_new_consent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )

            class FakeEmbedder:
                def embed(self, samples, sample_rate):
                    return np.asarray([3.0, 4.0], dtype=np.float32)

            manager._embedder = FakeEmbedder()
            token = manager.issue_voiceprint_consent()["token"]
            manager._consent_tokens[token] -= 11.0
            with (
                patch(
                    "core.voice_assistant.record_voiceprint_audio",
                    return_value=np.ones(16000, dtype=np.int16),
                ),
                patch(
                    "core.voice_assistant.voiced_milliseconds",
                    return_value=0,
                ),
            ):
                with self.assertRaises(VoiceprintError) as failure:
                    await manager.enroll_voiceprint(token)
            self.assertIn("重新录入", str(failure.exception))
            status = manager.status()
            retry_token = status["voiceprint_retry_token"]
            self.assertTrue(status["voiceprint_retry_available"])
            self.assertTrue(retry_token)
            self.assertNotEqual(retry_token, token)
            self.assertGreater(status["voiceprint_retry_expires_seconds"], 0)
            self.assertFalse(status["voiceprint_enrolled"])
            with self.assertRaises(VoiceprintError):
                await manager.enroll_voiceprint(token)

            # The original confirmation has already passed the wait period, so
            # the retry token works without another 10-second confirmation.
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
                result = await manager.enroll_voiceprint(retry_token)
            self.assertTrue(result["saved"])
            self.assertIsNotNone(manager.voiceprints.load())
            status = manager.status()
            self.assertFalse(status["voiceprint_retry_available"])
            self.assertEqual(status["voiceprint_retry_token"], "")
            with self.assertRaises(VoiceprintError):
                await manager.enroll_voiceprint(retry_token)

    async def test_retry_token_rotates_and_expires_with_original_consent(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = VoiceAssistantManager(
                context=object(), config=make_config(), data_dir=tmp
            )
            manager._embedder = SimpleNamespace(
                embed=lambda samples, sample_rate: np.asarray(
                    [3.0, 4.0], dtype=np.float32
                )
            )
            token = manager.issue_voiceprint_consent()["token"]
            manager._consent_tokens[token] -= 11.0
            with (
                patch(
                    "core.voice_assistant.record_voiceprint_audio",
                    return_value=np.ones(16000, dtype=np.int16),
                ),
                patch(
                    "core.voice_assistant.voiced_milliseconds",
                    return_value=0,
                ),
            ):
                with self.assertRaises(VoiceprintError):
                    await manager.enroll_voiceprint(token)
                first_retry = manager.status()["voiceprint_retry_token"]
                with self.assertRaises(VoiceprintError):
                    await manager.enroll_voiceprint(first_retry)
                second_retry = manager.status()["voiceprint_retry_token"]
            self.assertNotEqual(first_retry, second_retry)
            with self.assertRaises(VoiceprintError):
                await manager.enroll_voiceprint(first_retry)

            # Expiry is anchored to the original confirmation, not extended
            # indefinitely by each failed retry.
            manager._consent_tokens[second_retry] -= 601.0
            with self.assertRaises(VoiceprintError) as expired:
                await manager.enroll_voiceprint(second_retry)
            self.assertIn("过期", str(expired.exception))
            status = manager.status()
            self.assertFalse(status["voiceprint_retry_available"])
            self.assertEqual(status["voiceprint_retry_token"], "")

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
