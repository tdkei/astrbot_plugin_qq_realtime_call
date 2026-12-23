"""Opt-in AstrBot function-tool access for the voice assistant.

The tool bridge is built only after the caller has passed the local voiceprint
gate.  It exposes the same active plugin/MCP tools that AstrBot normally
offers, excluding this plugin's QQ-call control tools.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from typing import Any

from astrbot.api import logger

from .call_context import OwnerEventSnapshot


EXCLUDED_TOOL_NAMES = frozenset(
    {"start_qq_voice_call", "end_qq_voice_call"}
)
MAX_TOOL_RESULT_CHARS = 8000
MAX_TOOL_ROUNDS = 4


def _owner_is_admin(context: Any, owner_qq: str) -> bool:
    try:
        getter = getattr(context, "get_config", None)
        config = getter() if callable(getter) else None
        admins = getattr(config, "get", lambda key, default=None: default)(
            "admins_id", []
        )
        return str(owner_qq) in {str(item) for item in (admins or [])}
    except Exception:
        return False


def build_owner_message_event(
    *,
    context: Any,
    snapshot: OwnerEventSnapshot,
    owner_qq: str,
) -> Any:
    """Build a minimal AstrBot owner event for programmatic agent/tool calls."""

    from astrbot.core.message.components import Plain
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.platform.astrbot_message import (
        AstrBotMessage,
        MessageMember,
    )
    from astrbot.core.platform.message_type import MessageType
    from astrbot.core.platform.platform_metadata import PlatformMetadata

    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.self_id = snapshot.self_id or "voice_assistant"
    message.session_id = snapshot.session_id or owner_qq
    message.message_id = "voice-assistant-tool"
    message.sender = MessageMember(
        user_id=snapshot.sender_id or owner_qq,
        nickname=snapshot.sender_name or "",
    )
    message.message = [Plain(text="")]
    message.message_str = ""
    message.raw_message = None
    platform = PlatformMetadata(
        name=snapshot.platform_name or "aiocqhttp",
        description="local voice assistant",
        id=snapshot.platform_id or "voice_assistant",
    )
    event = AstrMessageEvent(
        "",
        message,
        platform,
        snapshot.session_id or owner_qq,
    )
    if _owner_is_admin(context, owner_qq):
        event.role = "admin"
    event.is_wake = True
    return event


class AssistantToolDriver:
    """Expose an AstrBot tool set and execute its tools in the owner context."""

    max_rounds = MAX_TOOL_ROUNDS

    def __init__(
        self,
        *,
        context: Any,
        snapshot: OwnerEventSnapshot,
        owner_qq: str,
        toolset: Any,
    ) -> None:
        self.context = context
        self.snapshot = snapshot
        self.owner_qq = str(owner_qq or snapshot.sender_id or "")
        self.toolset = toolset
        self.tools = list(getattr(toolset, "tools", []) or [])
        self.names = tuple(str(tool.name) for tool in self.tools)

    def has_tool(self, name: str) -> bool:
        return str(name) in self.names

    def _is_admin_owner(self) -> bool:
        return _owner_is_admin(self.context, self.owner_qq)

    def _build_run_context(self) -> Any:
        from astrbot.core.agent.run_context import ContextWrapper
        from astrbot.core.agent.runtime import AgentPermissions
        from types import SimpleNamespace

        event = build_owner_message_event(
            context=self.context,
            snapshot=self.snapshot,
            owner_qq=self.owner_qq,
        )
        agent_context = SimpleNamespace(
            context=self.context,
            event=event,
            extra={},
            permissions=AgentPermissions.from_event(event),
            send_to_user=False,
        )
        kwargs: dict[str, Any] = {
            "context": agent_context,
            "messages": [],
            "tool_call_timeout": 45,
        }
        try:
            from astrbot.core.agent.tool import ToolSet

            if isinstance(self.toolset, ToolSet):
                kwargs["tools"] = self.toolset
        except Exception:
            pass
        return ContextWrapper(**kwargs)

    @staticmethod
    def _coerce_result(value: Any) -> str:
        if value is None:
            return "（工具已完成，但没有返回文本）"
        if isinstance(value, str):
            text = value
        elif hasattr(value, "get_plain_text"):
            try:
                text = str(value.get_plain_text())
            except Exception:
                text = str(value)
        else:
            text = str(value)
        text = text.strip()
        if not text:
            return "（工具已完成，但没有返回文本）"
        if len(text) > MAX_TOOL_RESULT_CHARS:
            return text[:MAX_TOOL_RESULT_CHARS] + "\n…（工具结果过长，已截断）"
        return text

    async def execute(self, name: str, args: Any) -> str:
        name = str(name or "")
        tool = next(
            (
                candidate
                for candidate in self.tools
                if str(getattr(candidate, "name", "")) == name
            ),
            None,
        )
        if tool is None or not getattr(tool, "active", True):
            return f"error: 工具 {name or '(未知)'} 没有向语音助手提供。"
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except (TypeError, ValueError):
                return "error: 工具参数不是有效的 JSON 对象。"
        if not isinstance(args, dict):
            return "error: 工具参数必须是 JSON 对象。"
        try:
            run_context = self._build_run_context()
            result = tool.call(run_context, **args)
            if inspect.isawaitable(result):
                result = await asyncio.wait_for(result, timeout=45)
            return self._coerce_result(result)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Deliberately log no tool arguments or results: a tool result may
            # contain transcribed speech or other private content.
            logger.warning(
                "[voice-assistant] 工具 %s 执行失败（%s）",
                name or "(未知)",
                type(exc).__name__,
            )
            return f"error: 工具 {name or '(未知)'} 执行失败（{type(exc).__name__}）。"


def build_assistant_tool_driver(
    *,
    context: Any,
    snapshot: OwnerEventSnapshot,
    owner_qq: str,
) -> AssistantToolDriver | None:
    """Build the active plugin/MCP tool set, or return None when unavailable."""

    if context is None:
        return None
    try:
        get_manager = getattr(context, "get_llm_tool_manager", None)
        manager = get_manager() if callable(get_manager) else None
        if manager is None:
            manager = getattr(
                getattr(context, "provider_manager", None),
                "llm_tools",
                None,
            )
        if manager is None:
            return None
        get_full = getattr(manager, "get_full_tool_set", None)
        if callable(get_full):
            full = get_full()
        else:
            get_registered = getattr(manager, "get_registered_tools", None)
            if not callable(get_registered):
                return None
            from astrbot.core.agent.tool import ToolSet

            full = ToolSet(tools=list(get_registered() or []))
        tools: list[Any] = []
        seen: set[str] = set()
        for tool in list(getattr(full, "tools", []) or []):
            name = str(getattr(tool, "name", "") or "")
            if (
                not name
                or name in seen
                or name in EXCLUDED_TOOL_NAMES
                or not getattr(tool, "active", True)
            ):
                continue
            seen.add(name)
            tools.append(tool)
        if not tools:
            return None
        from astrbot.core.agent.tool import ToolSet

        return AssistantToolDriver(
            context=context,
            snapshot=snapshot,
            owner_qq=owner_qq,
            toolset=ToolSet(tools=tools),
        )
    except Exception as exc:
        logger.warning(
            "[voice-assistant] 读取 AstrBot 工具列表失败（%s）",
            type(exc).__name__,
        )
        return None
