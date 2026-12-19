from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = PLUGIN_ROOT.parent
sys.path.insert(0, str(WORKSPACE_ROOT))

try:
    from astrbot.core.provider.register import llm_tools

    from astrbot_plugin_qq_realtime_call import main as plugin_main
except Exception:  # pragma: no cover - AstrBot is only present in its runtime
    plugin_main = None
    llm_tools = None


class FakeManager:
    def __init__(self, *, active: bool = True) -> None:
        self.owner_qq = "10001"
        self.windows_enabled = True
        self.windows_supported = True
        self.active = active
        self.active_key: str | None = None
        self.hangup_calls = 0
        self.hangup_result = "已结束通话。"
        self.hangup_error: Exception | None = None

    def is_active(self, instance_key: str | None = None) -> bool:
        if self.active_key is not None and instance_key is not None:
            return self.active and str(instance_key) == str(self.active_key)
        return self.active

    def instance_key_from_event(self, event) -> str:
        return str(getattr(event, "get_self_id", lambda: "")() or "")

    async def hangup(self, *, instance_key: str | None = None) -> str:
        self.hangup_calls += 1
        if self.hangup_error is not None:
            raise self.hangup_error
        return self.hangup_result


class FakeEvent:
    def __init__(
        self,
        *,
        sender: str = "10001",
        private: bool = True,
        self_id: str = "99999",
    ) -> None:
        self.sender = sender
        self.private = private
        self.self_id = self_id

    def is_private_chat(self) -> bool:
        return self.private

    def get_sender_id(self) -> str:
        return self.sender

    def get_self_id(self) -> str:
        return self.self_id


class FakeToolSet:
    def __init__(self, names: list[str]) -> None:
        self.names = set(names)
        self.removed: list[str] = []

    def remove_tool(self, name: str) -> None:
        self.removed.append(name)
        self.names.discard(name)


@unittest.skipUnless(plugin_main is not None, "AstrBot runtime is not installed")
class AstrBotPluginHandlerTests(unittest.IsolatedAsyncioTestCase):
    def make_plugin(self, manager: FakeManager, config: dict | None = None):
        plugin = plugin_main.QQRealtimeCallPlugin.__new__(
            plugin_main.QQRealtimeCallPlugin
        )
        plugin.manager = manager
        plugin.config = config or {
            "enabled": True,
            "owner_qq": "10001",
            "llm_tools": {
                "enable_outgoing_call": True,
                "enable_hangup_call": True,
            },
            "windows_call": {"enabled": True},
        }
        return plugin

    async def test_llm_request_filter_hides_only_during_inactive_or_unsafe(self) -> None:
        manager = FakeManager(active=False)
        plugin = self.make_plugin(manager)
        tools = FakeToolSet(["start_qq_voice_call", "end_qq_voice_call"])
        request = SimpleNamespace(func_tool=tools)
        await plugin.filter_outgoing_call_tool(FakeEvent(), request)
        self.assertEqual(tools.removed, ["end_qq_voice_call"])

        manager.active = True
        tools = FakeToolSet(["start_qq_voice_call", "end_qq_voice_call"])
        await plugin.filter_outgoing_call_tool(
            FakeEvent(), SimpleNamespace(func_tool=tools)
        )
        self.assertEqual(tools.removed, [])

        tools = FakeToolSet(["start_qq_voice_call", "end_qq_voice_call"])
        await plugin.filter_outgoing_call_tool(
            FakeEvent(sender="20002"), SimpleNamespace(func_tool=tools)
        )
        self.assertEqual(
            tools.removed,
            ["start_qq_voice_call", "end_qq_voice_call"],
        )

        tools = FakeToolSet(["start_qq_voice_call", "end_qq_voice_call"])
        await plugin.filter_outgoing_call_tool(
            FakeEvent(private=False), SimpleNamespace(func_tool=tools)
        )
        self.assertEqual(
            tools.removed,
            ["start_qq_voice_call", "end_qq_voice_call"],
        )

    async def test_llm_request_filter_respects_hangup_config(self) -> None:
        plugin = self.make_plugin(
            FakeManager(active=True),
            {
                "enabled": True,
                "owner_qq": "10001",
                "llm_tools": {
                    "enable_outgoing_call": True,
                    "enable_hangup_call": False,
                },
                "windows_call": {"enabled": True},
            },
        )
        tools = FakeToolSet(["start_qq_voice_call", "end_qq_voice_call"])
        await plugin.filter_outgoing_call_tool(
            FakeEvent(), SimpleNamespace(func_tool=tools)
        )
        self.assertEqual(tools.removed, ["end_qq_voice_call"])

    async def test_hangup_tool_is_scoped_to_the_active_instance(self) -> None:
        manager = FakeManager(active=True)
        manager.active_key = "99999"
        plugin = self.make_plugin(manager)
        other_tools = FakeToolSet(["start_qq_voice_call", "end_qq_voice_call"])
        await plugin.filter_outgoing_call_tool(
            FakeEvent(self_id="88888"),
            SimpleNamespace(func_tool=other_tools),
        )
        self.assertEqual(other_tools.removed, ["end_qq_voice_call"])
        own_tools = FakeToolSet(["start_qq_voice_call", "end_qq_voice_call"])
        await plugin.filter_outgoing_call_tool(
            FakeEvent(self_id="99999"),
            SimpleNamespace(func_tool=own_tools),
        )
        self.assertEqual(own_tools.removed, [])

    async def test_end_tool_returns_manager_result(self) -> None:
        manager = FakeManager(active=True)
        plugin = self.make_plugin(manager)
        result = await plugin.end_qq_voice_call(FakeEvent())
        self.assertEqual(result, manager.hangup_result)
        self.assertEqual(manager.hangup_calls, 1)

    async def test_end_tool_failure_is_returned_as_text(self) -> None:
        manager = FakeManager(active=True)
        manager.hangup_error = RuntimeError("QQ window missing")
        plugin = self.make_plugin(manager)
        result = await plugin.end_qq_voice_call(FakeEvent())
        self.assertIn("挂断失败", result)
        self.assertIn("QQ window missing", result)
        self.assertEqual(manager.hangup_calls, 1)

    async def test_end_tool_guards_inactive_non_owner_and_disabled(self) -> None:
        manager = FakeManager(active=False)
        plugin = self.make_plugin(manager)
        self.assertIn("没有正在进行", await plugin.end_qq_voice_call(FakeEvent()))
        self.assertEqual(manager.hangup_calls, 0)

        manager.active = True
        self.assertIn(
            "只有主人",
            await plugin.end_qq_voice_call(FakeEvent(sender="20002")),
        )
        self.assertIn(
            "只有主人",
            await plugin.end_qq_voice_call(FakeEvent(private=False)),
        )
        self.assertEqual(manager.hangup_calls, 0)

        plugin.config["llm_tools"]["enable_hangup_call"] = False
        self.assertIn(
            "已禁用",
            await plugin.end_qq_voice_call(FakeEvent()),
        )
        self.assertEqual(manager.hangup_calls, 0)

    async def test_both_tools_are_registered_with_the_llm_tool_manager(self) -> None:
        self.assertIsNotNone(llm_tools)
        names = {tool.name for tool in llm_tools.func_list}
        self.assertIn("start_qq_voice_call", names)
        self.assertIn("end_qq_voice_call", names)

    async def test_memory_hook_fallback_receives_completed_turn(self) -> None:
        from astrbot.core.star.star_handler import EventType

        from astrbot_plugin_qq_realtime_call.core.memory_writeback import (
            MemoryWritebackService,
            TurnRecord,
        )

        seen: list[tuple] = []

        async def hook(event, *args) -> None:
            seen.append((event, args))

        handler = SimpleNamespace(
            handler_module_path="test.fake_memory.main",
            handler_name="hook",
            handler=hook,
        )

        class FakeEvent:
            def __init__(self) -> None:
                self.unified_msg_origin = "platform_a:FriendMessage:10001"
                self.extras = {}

            def set_extra(self, key, value) -> None:
                self.extras[key] = value

            def get_extra(self, key, default=None):
                return self.extras.get(key, default)

        def discover(event_type):
            if event_type == EventType.OnAgentDoneEvent:
                return [handler]
            if event_type == EventType.OnAfterMessageSentEvent:
                return [handler]
            return []

        service = MemoryWritebackService(
            object(), {"conversation": {"memory_source_tag": "phone-test"}}
        )
        record = TurnRecord(
            turn_id="turn-hook",
            user_text="好友你好",
            assistant_text="你好，好友。",
            completed=True,
        )
        event = FakeEvent()
        with (
            patch(
                "astrbot_plugin_qq_realtime_call.core.memory_writeback.discover_memory_handlers",
                side_effect=discover,
            ),
            patch(
                "astrbot.core.astr_agent_runtime.context.AstrAgentContext",
                side_effect=lambda **kwargs: SimpleNamespace(**kwargs),
            ),
            patch(
                "astrbot.core.agent.run_context.ContextWrapper",
                side_effect=lambda **kwargs: SimpleNamespace(**kwargs),
            ),
        ):
            _used = await service._run_memory_hooks(
                event, record=record, skip_plugin_names=set()
            )
        self.assertEqual(len(seen), 2)
        request = event.extras["provider_request"]
        self.assertIn("[memory_source_tag=phone-test]", request.prompt)
        self.assertIn("好友你好", request.prompt)
        first_args = seen[0][1]
        self.assertEqual(len(first_args), 2)
        run_context, response = first_args
        self.assertEqual(response.completion_text, "你好，好友。")
        self.assertIn("你好，好友。", str(run_context.messages))
        self.assertEqual(len(seen[1][1]), 0)

    async def test_memory_hook_gets_synthetic_owner_event_and_request(self) -> None:
        from astrbot_plugin_qq_realtime_call.core.call_context import (
            OwnerEventSnapshot,
        )
        from astrbot_plugin_qq_realtime_call.core import memory_hooks

        class FakeAdapter:
            def __init__(self) -> None:
                self.message = None

            def create_event(self, message):
                self.message = message
                return SimpleNamespace(
                    unified_msg_origin="",
                    is_wake=False,
                    message_obj=message,
                )

        class FakeContext:
            def __init__(self) -> None:
                self.adapter = FakeAdapter()

            def get_platform_inst(self, platform_id: str):
                self.assert_platform = platform_id
                return self.adapter

        seen: list[tuple] = []

        async def memory_hook(event, request) -> None:
            seen.append((event.unified_msg_origin, request.session_id))
            request.system_prompt += "\nMEMORY-INJECTED"
            request.contexts.append(
                {"role": "system", "content": "remembered preference"}
            )

        handler = SimpleNamespace(
            handler_module_path="test.astrbot_plugin_fake_memory.main",
            handler_name="on_llm_request",
            handler=memory_hook,
        )
        snapshot = OwnerEventSnapshot(
            umo="platform_a:FriendMessage:10001",
            platform_id="platform_a",
            platform_name="aiocqhttp",
            session_id="10001",
            self_id="100000001",
            sender_id="10001",
            sender_name="owner",
        )
        context = FakeContext()
        with patch.object(memory_hooks, "_discover_memory_handlers", return_value=[handler]):
            result = await memory_hooks.inject_memory_context(
                context=context,
                snapshot=snapshot,
                system_prompt="BASE",
                contexts=[{"role": "user", "content": "earlier"}],
                prompt="你好",
            )
        self.assertEqual(seen, [("platform_a:FriendMessage:10001", snapshot.umo)])
        self.assertEqual(context.adapter.message.self_id, "100000001")
        self.assertEqual(context.adapter.message.message_str, "你好")
        self.assertEqual(
            context.adapter.message.sender.user_id,
            "10001",
        )
        self.assertEqual(result.system_prompt, "BASE\nMEMORY-INJECTED")
        self.assertIn(
            {"role": "system", "content": "remembered preference"},
            result.contexts,
        )
        self.assertEqual(result.handlers, ("test.astrbot_plugin_fake_memory.main.on_llm_request",))


if __name__ == "__main__":
    unittest.main()
