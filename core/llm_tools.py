"""Logic behind the optional LLM function tool that starts an outbound call."""

from __future__ import annotations

import logging
import inspect
from typing import Any

from .config_utils import as_bool, cfg_get

logger = logging.getLogger(__name__)

OUTGOING_CALL_TOOL_NAME = "start_qq_voice_call"
HANGUP_TOOL_NAME = "end_qq_voice_call"
OUTGOING_CALL_TOOL_PATH = "llm_tools.enable_outgoing_call"
HANGUP_CALL_TOOL_PATH = "llm_tools.enable_hangup_call"


def outgoing_call_tool_enabled(config: Any) -> bool:
    return as_bool(cfg_get(config, OUTGOING_CALL_TOOL_PATH, True), True)


def hangup_call_tool_enabled(config: Any) -> bool:
    return as_bool(cfg_get(config, HANGUP_CALL_TOOL_PATH, True), True)


def _owner_private(event: Any, owner_qq: str) -> bool:
    try:
        if not bool(event.is_private_chat()):
            return False
        sender = str(event.get_sender_id() or "").strip()
    except Exception:
        return False
    return bool(owner_qq) and sender == owner_qq


def event_self_id(event: Any) -> str:
    """Best-effort bot account id from an AstrBot event."""

    try:
        getter = getattr(event, "get_self_id", None)
        if callable(getter):
            value = str(getter() or "").strip()
            if value:
                return value
        value = str(
            getattr(getattr(event, "message_obj", None), "self_id", "") or ""
        ).strip()
        return value
    except Exception:
        return ""


def _active_for_event(manager: Any, event: Any) -> bool:
    is_active = getattr(manager, "is_active", None)
    if not callable(is_active):
        return False
    self_id = event_self_id(event)
    if self_id:
        try:
            if "instance_key" in inspect.signature(is_active).parameters:
                return bool(is_active(instance_key=self_id))
        except (TypeError, ValueError):
            pass
    return bool(is_active())


def outgoing_call_tool_exposed(*, config: Any, manager: Any, event: Any) -> bool:
    """Whether this request may see the outbound-call tool at all."""

    if not outgoing_call_tool_enabled(config):
        return False
    if not bool(getattr(manager, "windows_enabled", False)):
        return False
    if not bool(getattr(manager, "windows_supported", False)):
        return False
    owner = str(getattr(manager, "owner_qq", "") or "").strip()
    return _owner_private(event, owner)


def hangup_call_tool_exposed(*, config: Any, manager: Any, event: Any) -> bool:
    """Expose the hangup tool only to the owner while a call is active."""

    if not hangup_call_tool_enabled(config):
        return False
    if not _active_for_event(manager, event):
        return False
    owner = str(getattr(manager, "owner_qq", "") or "").strip()
    return _owner_private(event, owner)


def build_hangup_toolset(context: Any, config: Any) -> Any | None:
    """Create a one-tool ToolSet for the call LLM, or None when disabled."""

    if not hangup_call_tool_enabled(config):
        return None
    try:
        tool_manager = None
        get_manager = getattr(context, "get_llm_tool_manager", None)
        if callable(get_manager):
            tool_manager = get_manager()
        if tool_manager is None:
            tool_manager = getattr(
                getattr(context, "provider_manager", None),
                "llm_tools",
                None,
            )
        get_func = getattr(tool_manager, "get_func", None)
        tool = get_func(HANGUP_TOOL_NAME) if callable(get_func) else None
        if tool is None or not bool(getattr(tool, "active", True)):
            return None
        from astrbot.core.agent.tool import ToolSet

        return ToolSet(tools=[tool])
    except Exception as exc:
        logger.warning("[voice-call] 获取挂断工具失败，通话将不提供该工具：%s", exc)
        return None


async def start_qq_voice_call_tool(
    *,
    config: Any,
    manager: Any,
    event: Any,
) -> str:
    """Handle an LLM request to start an owner-only QQ voice call."""

    if not outgoing_call_tool_enabled(config):
        return "主动拨打通话工具已禁用。"
    if not bool(event.is_private_chat()):
        return "主动拨打通话只能在私聊中使用。"
    sender = str(event.get_sender_id() or "").strip()
    owner = str(getattr(manager, "owner_qq", "") or "").strip()
    if not owner:
        return "拨号失败：未配置 owner_qq。"
    if sender != owner:
        return "只有主人本人可以主动拨打通话。"
    try:
        remember = getattr(manager, "remember_owner_event", None)
        if callable(remember):
            remember(event)
        self_id = event_self_id(event)
        start = manager.start_outgoing_call
        try:
            accepts_self_id = "self_id" in inspect.signature(start).parameters
        except (TypeError, ValueError):
            accepts_self_id = False
        if self_id and accepts_self_id:
            await start(self_id=self_id)
        else:
            await start()
    except Exception as exc:
        logger.warning("[voice-call] LLM 主动拨号失败：%s", exc)
        return f"拨号失败：{exc}"
    logger.info("[voice-call] LLM 已主动发起 QQ 语音通话")
    return "已发起 QQ 语音通话，等待对方接听。"
