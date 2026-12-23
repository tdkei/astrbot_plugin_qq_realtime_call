from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.call_context import OwnerEventSnapshot  # noqa: E402
from core.call_prompt import CallPromptManager  # noqa: E402
from core.defaults import (  # noqa: E402
    ASSISTANT_CONSTRAINTS_PROMPT,
    ASSISTANT_TOOLS_SYSTEM_PROMPT,
    CALL_CONSTRAINTS_PROMPT,
)
from core.memory_hooks import is_memory_plugin_metadata  # noqa: E402


class FakePersonaManager:
    def __init__(self, persona: dict | None) -> None:
        self.persona = persona

    async def resolve_selected_persona(self, *, umo, platform_name):
        return "persona-id", self.persona, False

    async def get_default_persona_v3(self, umo=None):
        return self.persona


class CallPromptManagerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.snapshot = OwnerEventSnapshot(
            umo="platform_a:FriendMessage:10001",
            platform_id="platform_a",
            platform_name="aiocqhttp",
            session_id="10001",
            self_id="20002",
            sender_id="10001",
            sender_name="owner",
        )
        self.persona_manager = FakePersonaManager(
            {"name": "示例助手A", "prompt": "你是示例助手A，游戏开发部成员。"}
        )

    def make_manager(
        self,
        *,
        persona_mode: str = "astrbot_persona",
        include_memory: bool = True,
        injector=None,
        timeout: float = 1.0,
    ) -> CallPromptManager:
        return CallPromptManager(
            context=SimpleNamespace(persona_manager=self.persona_manager),
            config={
                "owner_qq": "10001",
                "conversation": {
                    "system_prompt": "旧系统提示词",
                    "persona_mode": persona_mode,
                    "include_memory": include_memory,
                },
            },
            snapshot=self.snapshot,
            memory_injector=injector,
            memory_timeout=timeout,
            emotion_names=("开心",),
        )

    async def test_persona_and_memory_are_composed_in_order(self) -> None:
        calls: list[dict] = []
        sentinel_event = object()

        async def injector(*, system_prompt, contexts, prompt):
            calls.append(
                {
                    "system_prompt": system_prompt,
                    "contexts": contexts,
                    "prompt": prompt,
                }
            )
            return SimpleNamespace(
                system_prompt=system_prompt + "\n\n<memory>我们之前聊过</memory>",
                contexts=contexts
                + [{"role": "user", "content": "<memory>记忆块</memory>"}],
                prompt=prompt,
                memory_context={"raw_memories": [{"id": "memory-1"}]},
                event=sentinel_event,
            )

        manager = self.make_manager(injector=injector)
        prepared = await manager.prepare_turn(
            history_before=[{"role": "user", "content": "以前的话"}],
            current_text="现在的话",
        )
        self.assertEqual(calls[0]["prompt"], "现在的话")
        self.assertEqual(calls[0]["contexts"], [{"role": "user", "content": "以前的话"}])
        self.assertIn("游戏开发部", calls[0]["system_prompt"])
        self.assertNotIn(CALL_CONSTRAINTS_PROMPT, calls[0]["system_prompt"])
        self.assertIn("示例助手A", prepared.system_prompt)
        self.assertIn("<memory>我们之前聊过</memory>", prepared.system_prompt)
        self.assertIn("<memory>记忆块</memory>", prepared.contexts[-1]["content"])
        self.assertTrue(prepared.system_prompt.endswith(CALL_CONSTRAINTS_PROMPT))
        self.assertLess(
            prepared.system_prompt.index("游戏开发部"),
            prepared.system_prompt.index(CALL_CONSTRAINTS_PROMPT),
        )
        self.assertTrue(prepared.used_persona)
        self.assertEqual(
            prepared.memory_context, {"raw_memories": [{"id": "memory-1"}]}
        )
        self.assertIs(prepared.memory_event, sentinel_event)

    async def test_default_persona_mode_does_not_use_persona_or_memory(self) -> None:
        calls = 0

        async def injector(**_kwargs):
            nonlocal calls
            calls += 1
            return None

        manager = self.make_manager(persona_mode="default", injector=injector)
        prepared = await manager.prepare_turn(
            history_before=[],
            current_text="你好",
        )
        self.assertEqual(calls, 0)
        self.assertFalse(prepared.used_persona)
        self.assertTrue(prepared.system_prompt.startswith("旧系统提示词"))
        # Emotion protocol is still offered when the emotion feature is set up.
        self.assertIn("情绪标注", prepared.system_prompt)
        self.assertNotIn(CALL_CONSTRAINTS_PROMPT, prepared.system_prompt)

    async def test_include_memory_false_skips_injector(self) -> None:
        calls = 0

        async def injector(**_kwargs):
            nonlocal calls
            calls += 1
            return None

        manager = self.make_manager(include_memory=False, injector=injector)
        prepared = await manager.prepare_turn(history_before=[], current_text="你好")
        self.assertEqual(calls, 0)
        self.assertIn("游戏开发部", prepared.system_prompt)
        self.assertTrue(prepared.system_prompt.endswith(CALL_CONSTRAINTS_PROMPT))

    async def test_memory_failure_falls_back_to_base_prompt(self) -> None:
        async def injector(**_kwargs):
            raise RuntimeError("memory db unavailable")

        manager = self.make_manager(injector=injector)
        prepared = await manager.prepare_turn(history_before=[], current_text="你好")
        self.assertIn("游戏开发部", prepared.system_prompt)
        self.assertTrue(prepared.system_prompt.endswith(CALL_CONSTRAINTS_PROMPT))

    async def test_memory_timeout_falls_back_to_base_prompt(self) -> None:
        async def injector(**_kwargs):
            await asyncio.sleep(5)
            return None

        manager = self.make_manager(injector=injector, timeout=0.05)
        prepared = await asyncio.wait_for(
            manager.prepare_turn(history_before=[], current_text="你好"),
            timeout=1.0,
        )
        self.assertIn("游戏开发部", prepared.system_prompt)
        self.assertTrue(prepared.system_prompt.endswith(CALL_CONSTRAINTS_PROMPT))

    async def test_persona_unavailable_falls_back_to_system_prompt(self) -> None:
        self.persona_manager.persona = None
        manager = self.make_manager()
        prepared = await manager.prepare_turn(history_before=[], current_text="你好")
        self.assertFalse(prepared.used_persona)
        self.assertTrue(prepared.system_prompt.startswith("旧系统提示词"))
        self.assertTrue(prepared.system_prompt.endswith(CALL_CONSTRAINTS_PROMPT))

    async def test_assistant_mode_uses_assistant_constraints_and_tool_guidance(
        self,
    ) -> None:
        manager = CallPromptManager(
            context=SimpleNamespace(persona_manager=self.persona_manager),
            config={
                "owner_qq": "10001",
                "conversation": {
                    "system_prompt": "旧系统提示词",
                    "persona_mode": "astrbot_persona",
                    "include_memory": False,
                },
            },
            snapshot=self.snapshot,
            emotion_names=(),
            assistant_mode=True,
            assistant_tools_enabled=True,
        )
        prepared = await manager.prepare_turn(
            history_before=[], current_text="帮我查天气"
        )
        self.assertIn("【工具调用】", prepared.system_prompt)
        self.assertIn(ASSISTANT_TOOLS_SYSTEM_PROMPT, prepared.system_prompt)
        self.assertIn(ASSISTANT_CONSTRAINTS_PROMPT, prepared.system_prompt)
        self.assertNotIn(CALL_CONSTRAINTS_PROMPT, prepared.system_prompt)
        self.assertNotIn("【当前通话对象】", prepared.system_prompt)
        self.assertNotIn("end_qq_voice_call", prepared.system_prompt)

        manager.assistant_tools_enabled = False
        manager._initialized = True
        without_tools = await manager.prepare_turn(
            history_before=[], current_text="帮我查天气"
        )
        self.assertNotIn("【工具调用】", without_tools.system_prompt)
        self.assertIn(ASSISTANT_CONSTRAINTS_PROMPT, without_tools.system_prompt)

    def test_memory_plugin_metadata_filter(self) -> None:
        self.assertTrue(
            is_memory_plugin_metadata(
                SimpleNamespace(name="astrbot_plugin_angel_memory", desc="长期记忆")
            )
        )
        self.assertTrue(
            is_memory_plugin_metadata(
                SimpleNamespace(name="astrbot_plugin_angel_eye", desc="群聊记录查询"),
                module_path="data.plugins.astrbot_plugin_angel_memory.main",
            )
        )
        self.assertFalse(
            is_memory_plugin_metadata(
                SimpleNamespace(name="astrbot_plugin_angel_heart", desc="群聊拟人接话")
            )
        )


class OwnerEventSnapshotTests(unittest.TestCase):
    def test_from_event_fills_identity(self) -> None:
        class FakeEvent:
            unified_msg_origin = "platform_a:FriendMessage:10001"
            session_id = "10001"
            platform_meta = SimpleNamespace(id="platform_a", name="aiocqhttp")
            message_obj = SimpleNamespace(
                self_id="20002",
                sender=SimpleNamespace(user_id="10001", nickname="owner"),
            )

            def get_message_type(self):
                return SimpleNamespace(value="FriendMessage")

            def get_self_id(self):
                return "20002"

            def get_sender_id(self):
                return "10001"

            def get_sender_name(self):
                return "owner"

        snapshot = OwnerEventSnapshot.from_event(FakeEvent())
        self.assertIsNotNone(snapshot)
        assert snapshot is not None
        self.assertEqual(snapshot.umo, "platform_a:FriendMessage:10001")
        self.assertEqual(snapshot.platform_id, "platform_a")
        self.assertEqual(snapshot.self_id, "20002")
        self.assertEqual(snapshot.sender_id, "10001")
        filled = snapshot.with_fallback("99999")
        self.assertEqual(filled.sender_id, "10001")


if __name__ == "__main__":
    unittest.main()
