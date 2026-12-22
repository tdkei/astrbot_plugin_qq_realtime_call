"""Best-effort dispatch of memory-plugin LLM request hooks for call turns."""

from __future__ import annotations

import asyncio
import inspect
import json
from astrbot.api import logger
import time
import uuid
from dataclasses import dataclass
from typing import Any

from .call_context import OwnerEventSnapshot
from .defaults import MEMORY_HOOK_TIMEOUT_SECONDS


_MEMORY_KEYWORDS = ("memory", "记忆")


@dataclass
class MemoryInjection:
    system_prompt: str
    contexts: list[dict[str, Any]]
    prompt: str
    handlers: tuple[str, ...] = ()
    memory_context: dict[str, Any] | None = None
    event: Any | None = None


def is_memory_plugin_metadata(
    metadata: Any,
    *,
    handler_name: str = "",
    module_path: str = "",
) -> bool:
    """Treat plugin metadata mentioning memory/记忆 as a memory plugin."""

    parts = [handler_name, module_path]
    for field in ("name", "display_name", "short_desc", "desc", "module_path"):
        parts.append(str(getattr(metadata, field, "") or ""))
    haystack = " ".join(parts).casefold()
    return any(keyword in haystack for keyword in _MEMORY_KEYWORDS)


def build_synthetic_event(
    context: Any,
    snapshot: OwnerEventSnapshot,
    transcript: str,
) -> Any | None:
    """Build a real AstrBot event for one synthetic owner-private message."""

    getter = getattr(context, "get_platform_inst", None)
    if not callable(getter) or not snapshot.platform_id:
        logger.debug("[voice-call] 记忆注入跳过：缺少平台适配器信息")
        return None
    try:
        adapter = getter(snapshot.platform_id)
    except Exception as exc:
        logger.debug("[voice-call] 记忆注入获取平台适配器失败：%s", exc)
        return None
    if adapter is None:
        logger.debug(
            "[voice-call] 记忆注入跳过：找不到平台适配器 %s",
            snapshot.platform_id,
        )
        return None
    try:
        from astrbot.core.message.components import Plain
        from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
        from astrbot.core.platform.message_type import MessageType

        message = AstrBotMessage()
        message.type = MessageType.FRIEND_MESSAGE
        message.self_id = snapshot.self_id
        message.session_id = snapshot.session_id
        message.message_id = f"voice-call-{uuid.uuid4().hex}"
        message.sender = MessageMember(
            user_id=snapshot.sender_id or snapshot.session_id,
            nickname=snapshot.sender_name or snapshot.sender_id,
        )
        message.message = [Plain(transcript)]
        message.message_str = transcript
        message.raw_message = None
        message.timestamp = int(time.time())
        message.group_id = ""
        event = adapter.create_event(message)
        if event is None:
            return None
        try:
            event.unified_msg_origin = snapshot.umo
        except Exception:
            pass
        event.is_wake = True
        return event
    except Exception as exc:
        logger.debug("[voice-call] 记忆注入构造临时事件失败：%s", exc)
        return None


async def call_memory_handler(handler: Any, *args: Any) -> None:
    """Invoke one discovered memory-plugin handler in its plugin scope."""

    from astrbot.core.star.star import star_map
    from astrbot.core.utils.plugin_scope import plugin_scope

    metadata = star_map.get(handler.handler_module_path)
    plugin_id = getattr(metadata, "plugin_id", None)
    with plugin_scope(plugin_id):
        result = handler.handler(*args)
        if inspect.isawaitable(result):
            await result


async def _call_memory_hook(handler: Any, event: Any, request: Any) -> None:
    await call_memory_handler(handler, event, request)


async def _dispatch_memory_hooks(
    handlers: list[Any],
    event: Any,
    request: Any,
) -> tuple[str, ...]:
    used: list[str] = []
    for handler in handlers:
        label = f"{handler.handler_module_path}.{handler.handler_name}"
        try:
            await _call_memory_hook(handler, event, request)
            used.append(label)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "[voice-call] 记忆插件钩子执行失败，已跳过：%s（%s）",
                label,
                exc,
            )
    return tuple(used)


def discover_memory_handlers(event_type: Any = None) -> list[Any]:
    """Find enabled OnLLMRequest/OnAgentDone/AfterMessageSent handlers."""

    from astrbot.core.star.star import star_map
    from astrbot.core.star.star_handler import EventType, star_handlers_registry

    hook_type = event_type or EventType.OnLLMRequestEvent
    handlers = star_handlers_registry.get_handlers_by_event_type(
        hook_type
    )
    selected: list[Any] = []
    for handler in handlers:
        metadata = star_map.get(handler.handler_module_path)
        if metadata is not None and not getattr(metadata, "activated", True):
            continue
        if is_memory_plugin_metadata(
            metadata,
            handler_name=getattr(handler, "handler_name", ""),
            module_path=getattr(handler, "handler_module_path", ""),
        ):
            selected.append(handler)
    return selected


def _discover_memory_handlers() -> list[Any]:
    return discover_memory_handlers()


async def inject_memory_context(
    *,
    context: Any,
    snapshot: OwnerEventSnapshot | None,
    system_prompt: str,
    contexts: list[dict[str, Any]],
    prompt: str,
    timeout: float = MEMORY_HOOK_TIMEOUT_SECONDS,
) -> MemoryInjection:
    """Run memory-plugin hooks with a synthetic owner private-chat event.

    Any failure, missing dependency, timeout or empty memory result simply
    returns the unmodified prompt so the voice call can continue.
    """

    original = MemoryInjection(
        system_prompt=system_prompt,
        contexts=[dict(item) for item in contexts],
        prompt=prompt,
    )
    if snapshot is None:
        logger.debug("[voice-call] 记忆注入跳过：没有主人最近聊天事件")
        return original
    event = build_synthetic_event(context, snapshot, prompt)
    if event is None:
        return original
    try:
        from astrbot.core.provider.entities import ProviderRequest

        request = ProviderRequest(
            prompt=prompt,
            session_id=snapshot.umo,
            contexts=[dict(item) for item in contexts],
            system_prompt=system_prompt,
        )
    except Exception as exc:
        logger.debug("[voice-call] 记忆注入构造请求失败：%s", exc)
        return original

    handlers = _discover_memory_handlers()
    if not handlers:
        logger.debug("[voice-call] 未发现可用的记忆插件钩子")
        return original
    try:
        used = await asyncio.wait_for(
            _dispatch_memory_hooks(handlers, event, request),
            timeout=max(0.2, float(timeout)),
        )
    except TimeoutError:
        logger.warning(
            "[voice-call] 记忆插件钩子超时（%.1fs），跳过本次记忆注入",
            timeout,
        )
        used = ()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("[voice-call] 记忆插件钩子失败，跳过：%s", exc)
        used = ()

    final_system_prompt = request.system_prompt
    if not isinstance(final_system_prompt, str):
        final_system_prompt = system_prompt
    final_contexts = request.contexts
    if not isinstance(final_contexts, list):
        final_contexts = original.contexts
    final_prompt = request.prompt
    if not isinstance(final_prompt, str) or not final_prompt.strip():
        final_prompt = prompt
    if used:
        logger.debug(
            "[voice-call] 记忆插件钩子已执行：%s",
            "、".join(used),
        )
    memory_context: dict[str, Any] | None = None
    try:
        raw_memory_context = getattr(event, "angelmemory_context", None)
        if isinstance(raw_memory_context, str) and raw_memory_context.strip():
            parsed = json.loads(raw_memory_context)
            if isinstance(parsed, dict):
                memory_context = parsed
        elif isinstance(raw_memory_context, dict):
            memory_context = dict(raw_memory_context)
    except Exception as exc:
        logger.debug("[voice-call] 读取本轮记忆插件上下文失败：%s", exc)
    return MemoryInjection(
        system_prompt=final_system_prompt,
        contexts=[dict(item) for item in final_contexts],
        prompt=final_prompt,
        handlers=used,
        memory_context=memory_context,
        event=event,
    )
