from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.call_context import OwnerEventSnapshot  # noqa: E402
from core.emotion import EmotionRegistry  # noqa: E402
from core.session import VoiceCallSession  # noqa: E402
from core.tts_profiles import TTSProfileRegistry  # noqa: E402


class FakeOverlay:
    def __init__(self) -> None:
        self.configured: list[tuple] = []
        self.weight_checks = 0
        self.prompt_names: tuple[str, ...] = ()

    def configure_profile(self, registry, **kwargs) -> None:
        self.configured.append((registry, kwargs))
        self.registry = registry
        self.prompt_names = registry.prompt_names()

    async def ensure_weights(self) -> None:
        self.weight_checks += 1

class SessionProfileTests(unittest.IsolatedAsyncioTestCase):
    def make_session(
        self,
        profiles: list[dict] | None,
        global_refs: list[dict] | None = None,
    ) -> VoiceCallSession:
        session = VoiceCallSession.__new__(VoiceCallSession)
        self.config = {"tts": {"profiles": profiles or []}}
        if global_refs is not None:
            self.config["tts"]["emotion_refs"] = global_refs
        session.config = self.config
        session.tts_profiles = TTSProfileRegistry.from_config(self.config)
        session.owner_snapshot = OwnerEventSnapshot(
            umo="key:FriendMessage:10001",
            platform_id="key",
            self_id="bot-b",
            sender_id="10001",
        )
        session.instance_id = "bot-b"
        session.prompt_manager = SimpleNamespace(
            persona=SimpleNamespace(name="示例助手B"), emotion_names=()
        )
        session.tts_overlay = FakeOverlay()
        session.pipeline = SimpleNamespace(emotion_registry=EmotionRegistry())
        session.tts_profile = None
        session._tts_profile_match = None
        return session

    async def test_session_applies_profile_by_self_id(self) -> None:
        profiles = [
            {
                "id": "assistant_a",
                "match_self_id": ["bot-a"],
                "match_persona": ["示例助手B"],
                "gpt_weights_path": "gpt-a.ckpt",
                "sovits_weights_path": "sovits-a.pth",
                "emotion_refs": [
                    {"name": "开心", "ref_audio_path": "a.wav"}
                ],
            },
            {
                "id": "assistant_b",
                "match_self_id": ["bot-b"],
                "match_persona": ["示例助手B"],
                "gpt_weights_path": "gpt-b.ckpt",
                "sovits_weights_path": "sovits-b.pth",
                "emotion_refs": [
                    {"name": "默认", "ref_audio_path": "b.wav"}
                ],
            },
        ]
        session = self.make_session(profiles)
        await session._apply_tts_profile()
        self.assertIsNotNone(session.tts_profile)
        self.assertEqual(session.tts_profile.id, "assistant_b")
        self.assertEqual(session.tts_profile.gpt_weights_path, "gpt-b.ckpt")
        self.assertEqual(session.tts_overlay.weight_checks, 1)
        self.assertEqual(
            session.tts_overlay.configured[-1][1]["gpt_weights_path"],
            "gpt-b.ckpt",
        )
        self.assertEqual(session.pipeline.emotion_registry.prompt_names(), ())

    async def test_constructor_initializes_prompt_manager_attribute(self) -> None:
        # Regression: _apply_tts_profile/start/status read self.prompt_manager;
        # constructing a real session must not rely on a test fixture manually
        # assigning that attribute.
        with tempfile.TemporaryDirectory() as temp:
            session = VoiceCallSession(
                providers=SimpleNamespace(tts=None, stt=None, llm=None),
                config={"tts": {}, "audio": {}},
                loop=asyncio.get_running_loop(),
                data_dir=temp,
            )
            self.assertTrue(hasattr(session, "prompt_manager"))
            self.assertIsNone(session.prompt_manager)
            self.assertIs(session.pipeline.prompt_manager, session.prompt_manager)
            session._playback_executor.close()

    async def test_voice_call_session_gates_vad_until_answer(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            session = VoiceCallSession(
                providers=SimpleNamespace(tts=None, stt=None, llm=None),
                config={"tts": {}, "audio": {}},
                loop=asyncio.get_running_loop(),
                data_dir=temp,
                reason="outgoing",
                wait_for_answer=True,
            )
            self.assertTrue(session.awaiting_answer)
            self.assertIs(session.capture.gate, session._listening_gate)
            self.assertFalse(session.capture.gate.is_set())
            self.assertTrue(session.begin_listening("test"))
            self.assertFalse(session.awaiting_answer)
            self.assertTrue(session.capture.gate.is_set())
            self.assertFalse(session.begin_listening("duplicate"))
            session._playback_executor.close()

    async def test_shared_emotion_refs_are_filtered_to_the_matched_instance(
        self,
    ) -> None:
        profiles = [
            {
                "id": "assistant_a",
                "match_self_id": ["bot-a"],
                "gpt_weights_path": "gpt-a.ckpt",
                "sovits_weights_path": "sovits-a.pth",
            },
            {
                "id": "assistant_b",
                "match_self_id": ["bot-b"],
                "gpt_weights_path": "gpt-b.ckpt",
                "sovits_weights_path": "sovits-b.pth",
            },
        ]
        refs = [
            {
                "name": "开心",
                "match_instances": ["assistant_a"],
                "ref_audio_path": "a.wav",
                "prompt_text": "サンプル",
            },
            {
                "name": "温柔",
                "match_instances": ["assistant_a", "assistant_b"],
                "ref_audio_path": "shared.wav",
                "prompt_text": "共有",
            },
            {
                "name": "default",
                "match_instances": [],
                "ref_audio_path": "generic.wav",
                "prompt_text": "通用",
            },
        ]
        session = self.make_session(profiles, refs)
        await session._apply_tts_profile()
        self.assertEqual(session.tts_profile.id, "assistant_b")
        self.assertEqual(session.pipeline.emotion_registry.prompt_names(), ("温柔",))
        effective = session.tts_overlay.configured[-1][0]
        self.assertEqual(effective.prompt_names(), ("温柔",))
        self.assertEqual(effective.default_entry().ref_audio_path, "generic.wav")
        self.assertEqual(effective.find_by_name("开心"), None)
        self.assertEqual(session.prompt_manager.emotion_names, ("温柔",))
    async def test_session_without_profiles_keeps_global_fallback(self) -> None:
        session = self.make_session([])
        await session._apply_tts_profile()
        self.assertIsNone(session.tts_profile)
        self.assertEqual(len(session.tts_overlay.configured), 1)
        self.assertEqual(session.pipeline.emotion_registry.prompt_names(), ())
        self.assertEqual(session.tts_overlay.weight_checks, 0)

    async def test_profile_apply_does_not_block_audio_start_on_weight_error(self) -> None:
        class FailingOverlay(FakeOverlay):
            async def ensure_weights(self) -> None:
                self.weight_checks += 1
                raise RuntimeError("weight service down")

        session = self.make_session(
            [
                {
                    "id": "assistant_a",
                    "match_self_id": ["bot-b"],
                    "emotion_refs": [],
                }
            ]
        )
        session.tts_overlay = FailingOverlay()
        # The session method must not propagate a failed pre-warm.
        await session._apply_tts_profile()
        self.assertEqual(session.tts_profile.id, "assistant_a")
        self.assertEqual(session.tts_overlay.weight_checks, 1)


if __name__ == "__main__":
    unittest.main()
