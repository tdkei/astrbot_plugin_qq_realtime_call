"""Per-call prompt preparation: persona, memory plugins and call constraints."""

from __future__ import annotations

import asyncio
from astrbot.api import logger
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from .call_context import OwnerEventSnapshot
from .config_utils import cfg_get
from .defaults import (
    ASSISTANT_TOOLS_SYSTEM_PROMPT,
    MEMORY_HOOK_TIMEOUT_SECONDS,
    PERSONA_MODE_ASTRBOT,
    PERSONA_RESOLUTION_TIMEOUT_SECONDS,
)
from .prompting import (
    PersonaResolution,
    build_call_base_prompt,
    configured_include_memory,
    configured_persona_mode,
    configured_system_prompt,
    finalize_call_system_prompt,
    resolve_astrbot_persona,
)
from .peer import PeerIdentity



@dataclass(frozen=True)
class PreparedCallPrompt:
    system_prompt: str
    contexts: list[dict[str, Any]]
    prompt: str
    persona_mode: str
    used_persona: bool = False
    memory_context: dict[str, Any] | None = None
    memory_event: Any | None = None


MemoryInjector = Callable[..., Awaitable[Any]]


def _copy_contexts(value: Any) -> list[dict[str, Any]] | None:
    if not isinstance(value, list):
        return None
    copied: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            return None
        copied.append(dict(item))
    return copied


class CallPromptManager:
    """Resolve persona once per call and augment each turn with memory hooks."""

    def __init__(
        self,
        *,
        context: Any,
        config: Any,
        snapshot: OwnerEventSnapshot | None,
        emotion_names: tuple[str, ...] = (),
        memory_injector: MemoryInjector | None = None,
        memory_timeout: float = MEMORY_HOOK_TIMEOUT_SECONDS,
        peer: PeerIdentity | None = None,
        assistant_mode: bool = False,
        assistant_tools_enabled: bool = False,
    ) -> None:
        self.context = context
        self.config = config
        self.snapshot = (
            snapshot.with_fallback(
                str(cfg_get(config, "owner_qq", "") or "")
            )
            if snapshot is not None
            else None
        )
        self.persona_mode = configured_persona_mode(config)
        self.include_memory = (
            configured_include_memory(config)
            and self.persona_mode == PERSONA_MODE_ASTRBOT
        )
        self.fallback_system_prompt = configured_system_prompt(config)
        self.emotion_names = tuple(emotion_names)
        self.memory_injector = memory_injector
        self.memory_timeout = memory_timeout
        self.peer = peer
        self.assistant_mode = bool(assistant_mode)
        self.assistant_tools_enabled = bool(assistant_tools_enabled)
        self.persona: PersonaResolution | None = None
        self.base_prompt = self.fallback_system_prompt
        self.used_persona = False
        self._initialized = False

    async def initialize(self) -> None:
        if self._initialized:
            return
        if self.persona_mode == PERSONA_MODE_ASTRBOT:
            try:
                self.persona = await asyncio.wait_for(
                    resolve_astrbot_persona(self.context, self.snapshot),
                    timeout=PERSONA_RESOLUTION_TIMEOUT_SECONDS,
                )
            except TimeoutError:
                logger.warning(
                    "[voice-call] 获取 AstrBot 人格超时（%.1fs），回退到原始 system_prompt",
                    PERSONA_RESOLUTION_TIMEOUT_SECONDS,
                )
                self.persona = PersonaResolution()
            except Exception as exc:
                logger.warning(
                    "[voice-call] 获取 AstrBot 人格失败，回退到原始 system_prompt：%s",
                    exc,
                )
                self.persona = PersonaResolution()
            self.base_prompt, self.used_persona = build_call_base_prompt(
                persona_mode=self.persona_mode,
                fallback_system_prompt=self.fallback_system_prompt,
                persona=self.persona,
            )
        else:
            self.persona = None
            self.base_prompt, self.used_persona = build_call_base_prompt(
                persona_mode=self.persona_mode,
                fallback_system_prompt=self.fallback_system_prompt,
                persona=None,
            )
        self._initialized = True

    async def prepare_turn(
        self,
        *,
        history_before: list[dict[str, Any]],
        current_text: str,
        hangup_tool_available: bool = False,
    ) -> PreparedCallPrompt:
        await self.initialize()
        system_prompt = self.base_prompt
        contexts = [dict(item) for item in history_before]
        prompt = str(current_text or "")
        memory_context: dict[str, Any] | None = None
        memory_event: Any | None = None
        if (
            self.persona_mode == PERSONA_MODE_ASTRBOT
            and self.include_memory
            and self.memory_injector is not None
        ):
            try:
                injection = await asyncio.wait_for(
                    self.memory_injector(
                        system_prompt=system_prompt,
                        contexts=contexts,
                        prompt=prompt,
                    ),
                    timeout=max(0.2, self.memory_timeout),
                )
            except TimeoutError:
                logger.warning(
                    "[voice-call] 记忆注入超时（%.1fs），本轮使用基础提示词",
                    self.memory_timeout,
                )
                injection = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("[voice-call] 记忆注入失败，本轮已跳过：%s", exc)
                injection = None
            if injection is not None:
                try:
                    memory_event = getattr(injection, "event", None)
                    injected_memory_context = getattr(
                        injection, "memory_context", None
                    )
                    if isinstance(injected_memory_context, dict):
                        memory_context = injected_memory_context
                    injected_system = getattr(injection, "system_prompt", None)
                    if isinstance(injected_system, str) and injected_system.strip():
                        system_prompt = injected_system
                    injected_contexts = _copy_contexts(
                        getattr(injection, "contexts", None)
                    )
                    if injected_contexts is not None:
                        contexts = injected_contexts
                    injected_prompt = getattr(injection, "prompt", None)
                    if isinstance(injected_prompt, str) and injected_prompt.strip():
                        prompt = injected_prompt
                except Exception as exc:
                    logger.warning(
                        "[voice-call] 记忆注入结果无效，本轮已跳过：%s",
                        exc,
                    )
        if self.assistant_tools_enabled:
            system_prompt = (
                f"{system_prompt.rstrip()}\n\n"
                f"{ASSISTANT_TOOLS_SYSTEM_PROMPT}"
            )
        final_prompt = finalize_call_system_prompt(
            system_prompt,
            persona_mode=self.persona_mode,
            emotion_names=self.emotion_names,
            hangup_tool_available=hangup_tool_available,
            peer=self.peer,
            assistant_mode=self.assistant_mode,
        )
        return PreparedCallPrompt(
            system_prompt=final_prompt,
            contexts=contexts,
            prompt=prompt,
            persona_mode=self.persona_mode,
            used_persona=self.used_persona,
            memory_context=memory_context,
            memory_event=memory_event,
        )
