from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.llm_tools import (  # noqa: E402
    OUTGOING_CALL_TOOL_NAME,
    HANGUP_TOOL_NAME,
    hangup_call_tool_enabled,
    hangup_call_tool_exposed,
    outgoing_call_tool_enabled,
    outgoing_call_tool_exposed,
    start_qq_voice_call_tool,
)


class FakeEvent:
    def __init__(self, sender: str = "10001", private: bool = True) -> None:
        self.sender = sender
        self.private = private

    def is_private_chat(self) -> bool:
        return self.private

    def get_sender_id(self) -> str:
        return self.sender


class FakeManager:
    def __init__(
        self,
        owner: str = "10001",
        error: Exception | None = None,
        windows_enabled: bool = True,
        windows_supported: bool = True,
    ) -> None:
        self.owner_qq = owner
        self.calls = 0
        self.error = error
        self.windows_enabled = windows_enabled
        self.windows_supported = windows_supported
        self.active = True

    def is_active(self) -> bool:
        return self.active

    async def start_outgoing_call(self) -> str:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return ""


class LlmOutgoingCallTests(unittest.IsolatedAsyncioTestCase):
    def test_enabled_by_default_and_can_be_disabled(self) -> None:
        self.assertTrue(outgoing_call_tool_enabled({}))
        self.assertFalse(
            outgoing_call_tool_enabled(
                {"llm_tools": {"enable_outgoing_call": False}}
            )
        )

    def test_tool_name_is_stable(self) -> None:
        self.assertEqual(OUTGOING_CALL_TOOL_NAME, "start_qq_voice_call")
        self.assertEqual(HANGUP_TOOL_NAME, "end_qq_voice_call")

    def test_tool_is_exposed_only_to_owner_private_chat(self) -> None:
        manager = FakeManager()
        self.assertTrue(
            outgoing_call_tool_exposed(
                config={},
                manager=manager,
                event=FakeEvent(),
            )
        )
        self.assertFalse(
            outgoing_call_tool_exposed(
                config={"llm_tools": {"enable_outgoing_call": False}},
                manager=manager,
                event=FakeEvent(),
            )
        )
        self.assertFalse(
            outgoing_call_tool_exposed(
                config={},
                manager=manager,
                event=FakeEvent(private=False),
            )
        )
        self.assertFalse(
            outgoing_call_tool_exposed(
                config={},
                manager=manager,
                event=FakeEvent(sender="20002"),
            )
        )
        self.assertFalse(
            outgoing_call_tool_exposed(
                config={},
                manager=FakeManager(windows_enabled=False),
                event=FakeEvent(),
            )
        )

    def test_hangup_tool_requires_active_owner_private_call(self) -> None:
        manager = FakeManager()
        self.assertTrue(hangup_call_tool_enabled({}))
        self.assertTrue(
            hangup_call_tool_exposed(
                config={},
                manager=manager,
                event=FakeEvent(),
            )
        )
        manager.active = False
        self.assertFalse(
            hangup_call_tool_exposed(
                config={},
                manager=manager,
                event=FakeEvent(),
            )
        )
        manager.active = True
        self.assertFalse(
            hangup_call_tool_exposed(
                config={},
                manager=manager,
                event=FakeEvent(private=False),
            )
        )
        self.assertFalse(
            hangup_call_tool_exposed(
                config={},
                manager=manager,
                event=FakeEvent(sender="20002"),
            )
        )
        self.assertFalse(
            hangup_call_tool_exposed(
                config={"llm_tools": {"enable_hangup_call": False}},
                manager=manager,
                event=FakeEvent(),
            )
        )

    async def test_owner_private_chat_can_dial(self) -> None:
        manager = FakeManager()
        result = await start_qq_voice_call_tool(
            config={},
            manager=manager,
            event=FakeEvent(),
        )
        self.assertEqual(manager.calls, 1)
        self.assertIn("已发起", result)

    async def test_disabled_tool_does_not_dial(self) -> None:
        manager = FakeManager()
        result = await start_qq_voice_call_tool(
            config={"llm_tools": {"enable_outgoing_call": False}},
            manager=manager,
            event=FakeEvent(),
        )
        self.assertEqual(manager.calls, 0)
        self.assertIn("禁用", result)

    async def test_group_chat_is_rejected(self) -> None:
        manager = FakeManager()
        result = await start_qq_voice_call_tool(
            config={},
            manager=manager,
            event=FakeEvent(private=False),
        )
        self.assertEqual(manager.calls, 0)
        self.assertIn("私聊", result)

    async def test_non_owner_is_rejected(self) -> None:
        manager = FakeManager()
        result = await start_qq_voice_call_tool(
            config={},
            manager=manager,
            event=FakeEvent(sender="20002"),
        )
        self.assertEqual(manager.calls, 0)
        self.assertIn("主人", result)

    async def test_missing_owner_is_rejected(self) -> None:
        manager = FakeManager(owner="")
        result = await start_qq_voice_call_tool(
            config={},
            manager=manager,
            event=FakeEvent(),
        )
        self.assertEqual(manager.calls, 0)
        self.assertIn("owner_qq", result)

    async def test_manager_error_is_reported(self) -> None:
        manager = FakeManager(error=RuntimeError("没有打开的聊天窗口"))
        result = await start_qq_voice_call_tool(
            config={},
            manager=manager,
            event=FakeEvent(),
        )
        self.assertEqual(manager.calls, 1)
        self.assertIn("拨号失败", result)
        self.assertIn("没有打开的聊天窗口", result)


if __name__ == "__main__":
    unittest.main()
