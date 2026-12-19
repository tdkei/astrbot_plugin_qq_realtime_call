from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.call_context import OwnerEventSnapshot  # noqa: E402
from core.memory_writeback import (  # noqa: E402
    MemoryWritebackService,
    TurnRecord,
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

    async def test_explicit_remember_gets_source_tag_and_both_texts(self) -> None:
        calls: list[dict] = []

        class Runtime:
            async def remember(
                self,
                memory_type: str,
                judgment: str,
                reasoning: str,
                tags: list[str],
                is_active: bool = False,
                strength=None,
                memory_scope: str = "public",
            ):
                calls.append(
                    {
                        "memory_type": memory_type,
                        "judgment": judgment,
                        "reasoning": reasoning,
                        "tags": tags,
                        "memory_scope": memory_scope,
                    }
                )
                return "memory-1"

        runtime = Runtime()
        plugin_context = SimpleNamespace(
            get_component=lambda name: runtime if name == "memory_runtime" else None
        )
        star = SimpleNamespace(
            name="fake_memory_plugin",
            activated=True,
            star_cls=SimpleNamespace(plugin_context=plugin_context),
        )
        service = self.make_service(memory_source_tag="phone-test")
        used = await service._try_explicit_memory(
            star,
            object(),
            record=TurnRecord.from_payload(outcome()),
            peer=PeerIdentity(qq="10001", display_name="好友", relation="owner"),
            instance_key="bot-a",
            profile_id="assistant_a",
        )
        self.assertEqual(used, "fake_memory_plugin")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["tags"][0], "phone-test")
        self.assertIn("好友今天过得怎么样？", calls[0]["judgment"])
        self.assertIn("今天也辛苦了，好友。", calls[0]["judgment"])
        self.assertEqual(calls[0]["memory_scope"], "public")


if __name__ == "__main__":
    unittest.main()
