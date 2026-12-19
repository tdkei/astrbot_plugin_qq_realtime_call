from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.call_context import OwnerEventSnapshot  # noqa: E402
from core.defaults import CALL_CONSTRAINTS_PROMPT  # noqa: E402
from core.peer import PeerIdentity  # noqa: E402
from core.prompting import (  # noqa: E402
    PersonaResolution,
    build_call_base_prompt,
    configured_include_memory,
    configured_persona_mode,
    finalize_call_system_prompt,
    resolve_astrbot_persona,
)


class FakePersonaManager:
    def __init__(
        self,
        *,
        selected: dict | None = None,
        default: dict | None = None,
        error: Exception | None = None,
    ) -> None:
        self.selected = selected
        self.default = default
        self.error = error
        self.selected_calls: list[dict] = []

    async def resolve_selected_persona(self, *, umo, platform_name):
        self.selected_calls.append({"umo": umo, "platform_name": platform_name})
        if self.error is not None:
            raise self.error
        return "persona-id", self.selected, False

    async def get_default_persona_v3(self, umo=None):
        return self.default


class PersonaPromptTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_selected_astrbot_persona_is_resolved(self) -> None:
        manager = FakePersonaManager(
            selected={"name": "示例助手A", "prompt": "你是示例助手A，游戏开发部的成员。"}
        )
        context = SimpleNamespace(persona_manager=manager)
        result = await resolve_astrbot_persona(context, self.snapshot)
        self.assertTrue(result.used)
        self.assertEqual(result.name, "示例助手A")
        self.assertIn("游戏开发部", result.prompt)
        self.assertEqual(result.source, "selected")
        self.assertEqual(
            manager.selected_calls,
            [{"umo": "platform_a:FriendMessage:10001", "platform_name": "aiocqhttp"}],
        )

    async def test_default_persona_is_used_when_selected_is_empty(self) -> None:
        manager = FakePersonaManager(
            selected=None,
            default={"name": "default", "prompt": "默认人格设定"},
        )
        context = SimpleNamespace(persona_manager=manager)
        result = await resolve_astrbot_persona(context, self.snapshot)
        self.assertTrue(result.used)
        self.assertEqual(result.name, "default")
        self.assertEqual(result.prompt, "默认人格设定")
        self.assertEqual(result.source, "default")

    async def test_persona_error_never_escapes(self) -> None:
        manager = FakePersonaManager(error=RuntimeError("db down"))
        context = SimpleNamespace(persona_manager=manager)
        result = await resolve_astrbot_persona(context, self.snapshot)
        self.assertFalse(result.used)
        self.assertEqual(result.prompt, "")

    async def test_missing_persona_manager_is_safe(self) -> None:
        result = await resolve_astrbot_persona(SimpleNamespace(), self.snapshot)
        self.assertFalse(result.used)

    async def test_missing_snapshot_does_not_use_global_default_persona(self) -> None:
        manager = FakePersonaManager(
            default={"name": "别的实例默认人格", "prompt": "不应被电话会话借用"}
        )
        result = await resolve_astrbot_persona(
            SimpleNamespace(persona_manager=manager), None
        )
        self.assertFalse(result.used)
        self.assertEqual(result.prompt, "")
        self.assertEqual(manager.selected_calls, [])

    def test_mode_defaults_to_astrbot_persona(self) -> None:
        self.assertEqual(configured_persona_mode({}), "astrbot_persona")
        self.assertEqual(
            configured_persona_mode({"conversation": {"persona_mode": "default"}}),
            "default",
        )
        self.assertTrue(configured_include_memory({}))
        self.assertFalse(
            configured_include_memory({"conversation": {"include_memory": False}})
        )

    def test_persona_base_and_fallback(self) -> None:
        persona = PersonaResolution(
            prompt="你是测试角色，关键词：元气。",
            name="测试角色",
            used=True,
        )
        prompt, used = build_call_base_prompt(
            persona_mode="astrbot_persona",
            fallback_system_prompt="旧系统提示词",
            persona=persona,
        )
        self.assertTrue(used)
        self.assertIn("测试角色", prompt)
        self.assertIn("元气", prompt)
        fallback_prompt, used = build_call_base_prompt(
            persona_mode="astrbot_persona",
            fallback_system_prompt="旧系统提示词",
            persona=None,
        )
        self.assertFalse(used)
        self.assertEqual(fallback_prompt, "旧系统提示词")

    def test_persona_mode_puts_persona_first_and_constraints_last(self) -> None:
        base, _ = build_call_base_prompt(
            persona_mode="astrbot_persona",
            fallback_system_prompt="旧系统提示词",
            persona=PersonaResolution(
                prompt="你是测试角色，设定关键词：元气。",
                name="测试角色",
                used=True,
            ),
        )
        prompt = finalize_call_system_prompt(
            base,
            persona_mode="astrbot_persona",
            emotion_names=["开心", "温柔"],
        )
        self.assertIn("测试角色", prompt)
        self.assertIn("元气", prompt)
        self.assertIn("情绪标注", prompt)
        self.assertTrue(prompt.endswith(CALL_CONSTRAINTS_PROMPT))
        self.assertLess(prompt.index("测试角色"), prompt.index(CALL_CONSTRAINTS_PROMPT))

    def test_default_mode_is_unchanged_without_new_features(self) -> None:
        prompt = finalize_call_system_prompt(
            "旧系统提示词",
            persona_mode="default",
        )
        self.assertEqual(prompt, "旧系统提示词")

    def test_fallback_still_gets_voice_constraints(self) -> None:
        prompt = finalize_call_system_prompt(
            "旧系统提示词",
            persona_mode="astrbot_persona",
        )
        self.assertTrue(prompt.startswith("旧系统提示词"))
        self.assertTrue(prompt.endswith(CALL_CONSTRAINTS_PROMPT))

    def test_hangup_tool_note_is_included_when_available(self) -> None:
        prompt = finalize_call_system_prompt(
            "系统提示词",
            persona_mode="astrbot_persona",
            hangup_tool_available=True,
        )
        self.assertIn("end_qq_voice_call", prompt)
        self.assertTrue(prompt.endswith(CALL_CONSTRAINTS_PROMPT))

    def test_peer_section_precedes_call_constraints(self) -> None:
        prompt = finalize_call_system_prompt(
            "人格设定",
            persona_mode="astrbot_persona",
            peer=PeerIdentity(
                qq="10001",
                display_name="好友",
                relation="owner",
                source="configured",
            ),
        )
        self.assertIn("现在与你通话的是：好友（owner", prompt)
        self.assertLess(prompt.index("【当前通话对象】"), prompt.index(CALL_CONSTRAINTS_PROMPT))
        self.assertTrue(prompt.endswith(CALL_CONSTRAINTS_PROMPT))


if __name__ == "__main__":
    unittest.main()
