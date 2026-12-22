from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.call_context import OwnerEventSnapshot  # noqa: E402
from core.memory_writeback import (  # noqa: E402
    MemoryWritebackService,
    TurnRecord,
    _PendingCall,
    filter_turn_record,
)
from core.peer import PeerIdentity  # noqa: E402


def outcome(**overrides) -> dict:
    value = {
        "turn_id": "turn-1",
        "timestamp": 1.0,
        "user_text": "好友今天过得怎么样？",
        "assistant_text": "今天也辛苦了，好友。",
        "spoken_text": "今天也辛苦了，好友。",
        "completed": True,
        "interrupted": False,
        "error": False,
    }
    value.update(overrides)
    return value


class FakeConversationManager:
    def __init__(self) -> None:
        self.current = None
        self.created: list[tuple] = []
        self.pairs: list[tuple] = []
        self.events: list[tuple] = []

    async def get_curr_conversation_id(self, umo: str):
        return self.current

    async def new_conversation(self, umo: str, platform_id=None):
        self.current = "cid-1"
        self.created.append((umo, platform_id))
        return self.current

    async def add_message_pair(self, cid, user_message, assistant_message):
        self.pairs.append((cid, user_message, assistant_message))

    async def append_plugin_event(self, event_type, data, *, cid, event_id=None):
        self.events.append((event_type, data, cid, event_id))
        return event_id


class RecordingService(MemoryWritebackService):
    def __init__(self, context, config) -> None:
        super().__init__(context, config)
        self.calls: list[str] = []

    async def _write_turn(self, record, **kwargs) -> None:
        self.calls.append(record.turn_id)


class MemoryWritebackTests(unittest.IsolatedAsyncioTestCase):
    def make_service(self, **conversation) -> MemoryWritebackService:
        config = {"conversation": {"record_to_memory": True, **conversation}}
        return MemoryWritebackService(object(), config)

    def test_filter_rejects_errors_interrupted_noise_and_error_reply(self) -> None:
        self.assertIsNotNone(filter_turn_record(outcome()))
        for bad in (
            outcome(error=True),
            outcome(interrupted=True),
            outcome(completed=False),
            outcome(user_text=""),
            outcome(assistant_text=""),
            outcome(user_text="……"),
            outcome(assistant_text="抱歉，我这边刚刚没听清，你可以再说一遍吗？"),
            outcome(turn_id=""),
        ):
            record, _reason = filter_turn_record(
                bad,
                error_reply="抱歉，我这边刚刚没听清，你可以再说一遍吗？",
            )
            self.assertIsNone(record)
        record, _reason = filter_turn_record(
            outcome(), record_to_memory=False
        )
        self.assertIsNone(record)

    async def test_deduplicates_by_turn_id_and_respects_switch(self) -> None:
        service = RecordingService(
            object(), {"conversation": {"record_to_memory": True}}
        )
        snapshot = OwnerEventSnapshot(
            umo="platform_a:FriendMessage:10001",
            platform_id="platform_a",
            session_id="10001",
        )
        kwargs = {
            "snapshot": snapshot,
            "peer": PeerIdentity(qq="10001", relation="owner"),
            "instance_key": "bot-a",
        }
        self.assertTrue(service.schedule_turn(outcome(), **kwargs))
        self.assertFalse(service.schedule_turn(outcome(), **kwargs))
        await asyncio.sleep(0)
        self.assertEqual(service.calls, ["turn-1"])
        await service.drain()

        disabled = RecordingService(
            object(), {"conversation": {"record_to_memory": False}}
        )
        self.assertFalse(disabled.schedule_turn(outcome(), **kwargs))
        self.assertEqual(disabled.calls, [])

    async def test_conversation_history_pair_and_source_tag(self) -> None:
        cm = FakeConversationManager()
        service = MemoryWritebackService(
            SimpleNamespace(conversation_manager=cm),
            {"conversation": {"record_to_memory": True, "memory_source_tag": "phone-test"}},
        )
        snapshot = OwnerEventSnapshot(
            umo="platform_a:FriendMessage:10001",
            platform_id="platform_a",
            session_id="10001",
        )
        ok = await service._write_conversation_history(
            TurnRecord.from_payload(outcome()),
            snapshot=snapshot,
            peer=PeerIdentity(
                qq="10001",
                display_name="好友",
                relation="owner",
                source="configured",
            ),
            instance_key="bot-a",
            profile_id="assistant_a",
        )
        self.assertTrue(ok)
        self.assertEqual(cm.created, [("platform_a:FriendMessage:10001", "platform_a")])
        self.assertEqual(
            cm.pairs,
            [
                (
                    "cid-1",
                    {"role": "user", "content": "好友今天过得怎么样？"},
                    {"role": "assistant", "content": "今天也辛苦了，好友。"},
                )
            ],
        )
        self.assertEqual(len(cm.events), 1)
        event_type, data, cid, event_id = cm.events[0]
        self.assertIn("voice_call_turn", event_type)
        self.assertEqual(data["memory_source_tag"], "phone-test")
        self.assertEqual(data["instance_key"], "bot-a")
        self.assertEqual(cid, "cid-1")
        self.assertEqual(event_id, "voice-call-turn-1")

    async def test_turns_wait_for_call_end_then_reflect_as_one_transcript(self) -> None:
        reflections: list[tuple] = []

        class FakeDeepMind:
            async def _execute_async_analysis_task(
                self,
                reflection_input,
                historical_chat_text_override="",
                raw_memories_override=None,
            ):
                reflections.append(
                    (
                        reflection_input,
                        historical_chat_text_override,
                        list(raw_memories_override or []),
                    )
                )
                return True

        deepmind = FakeDeepMind()

        class PluginContext:
            async def get_event_persona_name(self, event):
                return "persona_a"

            async def resolve_memory_scope_from_event(self, event):
                return "scope_a"

            def get_component(self, name):
                return deepmind if name == "deepmind" else None

        star = SimpleNamespace(
            name="astrbot_plugin_angel_memory",
            activated=True,
            star_cls=SimpleNamespace(plugin_context=PluginContext()),
        )
        context = SimpleNamespace(get_all_stars=lambda: [star])
        service = RecordingService(
            context, {"conversation": {"record_to_memory": True}}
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
        kwargs = {
            "snapshot": snapshot,
            "peer": PeerIdentity(qq="10001", relation="owner"),
            "instance_key": "bot-a",
            "call_id": "call-1",
        }
        first = outcome(
            turn_id="turn-1",
            timestamp=10.0,
            user_text="第一句",
            assistant_text="第一答",
            memory_context={
                "raw_memories": [
                    {"id": "memory-1", "judgment": "甲"},
                    {"id": "memory-2", "judgment": "乙"},
                ],
                "memory_id_mapping": {"1": "memory-1"},
            },
        )
        second = outcome(
            turn_id="turn-2",
            timestamp=11.0,
            user_text="第二句",
            assistant_text="第二答",
            memory_context={
                "raw_memories": [
                    {"id": "memory-2", "judgment": "乙"},
                    {"id": "memory-3", "judgment": "丙"},
                ],
                "core_topic": "本次通话话题",
            },
        )

        self.assertTrue(service.schedule_turn(first, **kwargs))
        self.assertTrue(service.schedule_turn(second, **kwargs))
        await asyncio.sleep(0.01)
        self.assertEqual(service.calls, ["turn-1", "turn-2"])
        self.assertEqual(reflections, [])  # no per-turn memory write
        self.assertEqual(len(service._pending_calls["call-1"].records), 2)

        with patch("core.memory_writeback.build_synthetic_event", return_value=object()):
            self.assertTrue(service.flush_call("call-1", reason="hangup"))
            self.assertFalse(service.flush_call("call-1", reason="hangup"))
            await service.drain(timeout=1.0)
        await service.drain(timeout=1.0)

        self.assertEqual(len(reflections), 1)
        reflection_input, transcript, memories = reflections[0]
        self.assertEqual(
            reflection_input.session_id, "platform_a:FriendMessage:10001"
        )
        self.assertEqual(reflection_input.persona_name, "persona_a")
        self.assertEqual(reflection_input.memory_scope, "scope_a")
        self.assertEqual(reflection_input.latest_user_text, "第二句")
        self.assertEqual(reflection_input.latest_assistant_text, "第二答")
        self.assertEqual(
            reflection_input.memory_context["core_topic"], "本次通话话题"
        )
        self.assertEqual(reflection_input.memory_context["memory_id_mapping"], {})
        self.assertLess(transcript.index("第一句"), transcript.index("第二句"))
        self.assertIn("第一答", transcript)
        self.assertIn("第二答", transcript)
        self.assertEqual(
            [memory["id"] for memory in memories],
            ["memory-1", "memory-2", "memory-3"],
        )

    async def test_livingmemory_archives_turns_and_forces_summary(self) -> None:
        first_event = SimpleNamespace(
            _lm_stored_user_content="第一句",
            message_obj=SimpleNamespace(message_id="event-1"),
        )
        second_event = SimpleNamespace(
            message_obj=SimpleNamespace(message_id="event-2")
        )

        class ConversationManager:
            def __init__(self) -> None:
                self.added: list[tuple] = []

            async def add_message_from_event(self, *, event, role, content):
                self.added.append((event, role, content))
                return SimpleNamespace(role=role, content=content)

        conversation_manager = ConversationManager()

        class LivingMemoryPlugin:
            def __init__(self) -> None:
                self.event_handler = SimpleNamespace(
                    conversation_manager=conversation_manager
                )
                self.commands: list[tuple] = []

            async def _ensure_plugin_ready(self, *, wait=True):
                return True, ""

            async def _run_command(self, event, handler_name, *args, write=False):
                self.commands.append((event, handler_name, args, write))
                yield None

        plugin = LivingMemoryPlugin()
        star = SimpleNamespace(
            name="astrbot_plugin_livingmemory", star_cls=plugin, activated=True
        )
        snapshot = OwnerEventSnapshot(umo="platform_a:FriendMessage:10001")
        pending = _PendingCall(
            call_id="call-1",
            snapshot=snapshot,
            instance_key="bot-a",
            records=[
                TurnRecord(
                    turn_id="t1",
                    user_text="第一句",
                    assistant_text="第一答",
                    completed=True,
                    memory_event=first_event,
                ),
                TurnRecord(
                    turn_id="t2",
                    user_text="第二句",
                    assistant_text="第二答",
                    completed=True,
                    memory_event=second_event,
                ),
            ],
        )
        service = self.make_service()
        used = await service._reflect_with_memory_plugin(star, pending)
        self.assertEqual(used, "astrbot_plugin_livingmemory")
        self.assertEqual(
            [(role, content) for _event, role, content in conversation_manager.added],
            [
                ("assistant", "第一答"),
                ("user", "第二句"),
                ("assistant", "第二答"),
            ],
        )
        self.assertEqual(len(plugin.commands), 1)
        command_event, command_name, args, write = plugin.commands[0]
        self.assertIs(command_event, second_event)
        self.assertEqual(command_name, "handle_summarize")
        self.assertEqual(args, ())
        self.assertTrue(write)

    async def test_memory_companion_records_timeline_and_forces_summary(self) -> None:
        events = [
            SimpleNamespace(message_obj=SimpleNamespace(message_id="event-1")),
            SimpleNamespace(message_obj=SimpleNamespace(message_id="event-2")),
        ]

        class Identity:
            async def resolve_event_context(self, event):
                return SimpleNamespace(
                    scope="private",
                    session_id="platform_a:FriendMessage:10001",
                    platform="aiocqhttp",
                    user_id="10001",
                    user_name="owner",
                    group_id="",
                    bot_id="bot-a",
                    persona_id="persona_a",
                    message_id=event.message_obj.message_id,
                )

        class Service:
            def __init__(self) -> None:
                self.identity = Identity()
                self.turns: list[dict] = []
                self.summary_calls: list[tuple] = []

            async def initialize_database(self):
                return True

            async def record_visible_turn(self, **kwargs):
                self.turns.append(kwargs)
                return f"timeline-{len(self.turns)}"

            async def maybe_summarize_session(self, context, *, force=False):
                self.summary_calls.append((context, force))
                return "memory-1"

        service_object = Service()
        star = SimpleNamespace(
            name="astrbot_plugin_memory_companion",
            star_cls=SimpleNamespace(service=service_object),
            activated=True,
        )
        pending = _PendingCall(
            call_id="call-1",
            snapshot=OwnerEventSnapshot(umo="platform_a:FriendMessage:10001"),
            instance_key="bot-a",
            records=[
                TurnRecord(
                    turn_id="t1",
                    timestamp=10.0,
                    user_text="第一句",
                    assistant_text="第一答",
                    completed=True,
                    memory_event=events[0],
                ),
                TurnRecord(
                    turn_id="t2",
                    timestamp=11.0,
                    user_text="第二句",
                    assistant_text="第二答",
                    completed=True,
                    memory_event=events[1],
                ),
            ],
        )
        writer = self.make_service()
        used = await writer._reflect_with_memory_plugin(star, pending)
        self.assertEqual(used, "astrbot_plugin_memory_companion")
        self.assertEqual(
            [turn["role"] for turn in service_object.turns],
            ["user", "assistant", "user", "assistant"],
        )
        self.assertEqual(
            [turn["message_id"] for turn in service_object.turns],
            ["event-1", "event-1", "event-2", "event-2"],
        )
        self.assertEqual(service_object.turns[0]["metadata"]["bot_id"], "bot-a")
        self.assertEqual(
            service_object.turns[0]["metadata"]["persona_id"], "persona_a"
        )
        self.assertEqual(len(service_object.summary_calls), 1)
        self.assertTrue(service_object.summary_calls[0][1])


if __name__ == "__main__":
    unittest.main()
