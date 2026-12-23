"""Compose the live-call system prompt from AstrBot persona + voice constraints."""

from __future__ import annotations

import inspect
from astrbot.api import logger
from dataclasses import dataclass
from typing import Any, Iterable

from .call_context import OwnerEventSnapshot
from .config_utils import as_bool, cfg_get
from .defaults import (
    ASSISTANT_CONSTRAINTS_PROMPT,
    CALL_CONSTRAINTS_PROMPT,
    DEFAULT_PERSONA_MODE,
    DEFAULT_SYSTEM_PROMPT,
    PERSONA_MODE_ASTRBOT,
    PERSONA_MODE_DEFAULT,
)
from .peer import PeerIdentity



@dataclass(frozen=True)
class PersonaResolution:
    prompt: str = ""
    name: str = ""
    used: bool = False
    source: str = "none"


def configured_persona_mode(config: Any) -> str:
    raw = cfg_get(config, "conversation.persona_mode", DEFAULT_PERSONA_MODE)
    mode = str(raw or DEFAULT_PERSONA_MODE).strip().lower()
    if mode not in {PERSONA_MODE_ASTRBOT, PERSONA_MODE_DEFAULT}:
        logger.warning(
            "[voice-call] 未知 conversation.persona_mode=%r，按默认 %s 处理",
            raw,
            DEFAULT_PERSONA_MODE,
        )
        return DEFAULT_PERSONA_MODE
    return mode


def configured_include_memory(config: Any) -> bool:
    return as_bool(cfg_get(config, "conversation.include_memory", True), True)


def configured_system_prompt(config: Any) -> str:
    return str(
        cfg_get(config, "conversation.system_prompt", DEFAULT_SYSTEM_PROMPT)
        or DEFAULT_SYSTEM_PROMPT
    ).strip()


def _field(value: Any, key: str) -> Any:
    if isinstance(value, dict):
        return value.get(key)
    return getattr(value, key, None)


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _persona_from_result(result: Any) -> Any:
    if isinstance(result, tuple):
        for item in result:
            if _text(_field(item, "prompt")):
                return item
        return result[1] if len(result) > 1 else result[0] if result else None
    return result


def _persona_resolution(persona: Any, *, source: str) -> PersonaResolution:
    prompt = _text(_field(persona, "prompt"))
    if not prompt:
        return PersonaResolution(source=source)
    name = _text(_field(persona, "name")) or _text(_field(persona, "persona_id"))
    return PersonaResolution(
        prompt=prompt,
        name=name,
        used=True,
        source=source,
    )


async def resolve_astrbot_persona(
    context: Any,
    snapshot: OwnerEventSnapshot | None,
) -> PersonaResolution:
    """Resolve the effective AstrBot persona, never raising into the call."""

    manager = getattr(context, "persona_manager", None)
    if manager is None:
        logger.warning(
            "[voice-call] AstrBot persona_manager 不可用，回退到原始 system_prompt"
        )
        return PersonaResolution()
    if snapshot is None or not snapshot.umo:
        logger.warning(
            "[voice-call] 缺少主人会话快照，无法确定人格归属，回退到原始 system_prompt"
        )
        return PersonaResolution()

    selected_attempted = False
    if snapshot is not None and snapshot.umo:
        resolver = getattr(manager, "resolve_selected_persona", None)
        if callable(resolver):
            selected_attempted = True
            try:
                result = await _maybe_await(
                    resolver(
                        umo=snapshot.umo,
                        platform_name=snapshot.platform_name,
                    )
                )
                resolution = _persona_resolution(
                    _persona_from_result(result),
                    source="selected",
                )
                if resolution.used:
                    logger.info(
                        "[voice-call] 通话人格：%s（%s）",
                        resolution.name or "(未命名)",
                        snapshot.umo,
                    )
                    return resolution
            except Exception as exc:
                logger.warning(
                    "[voice-call] 获取当前会话人格失败（%s），尝试默认人格",
                    exc,
                )

    default_getter = getattr(manager, "get_default_persona_v3", None)
    if callable(default_getter) and not selected_attempted:
        try:
            try:
                default_persona = await _maybe_await(
                    default_getter(snapshot.umo if snapshot is not None else None)
                )
            except TypeError:
                default_persona = await _maybe_await(default_getter())
            resolution = _persona_resolution(default_persona, source="default")
            if resolution.used:
                logger.info(
                    "[voice-call] 使用默认人格：%s",
                    resolution.name or "(未命名)",
                )
                return resolution
        except Exception as exc:
            logger.warning("[voice-call] 获取默认人格失败：%s", exc)
    elif callable(default_getter) and selected_attempted:
        # The selected persona was missing/empty; the default persona is still
        # a valid "current persona" fallback before dropping to system_prompt.
        try:
            try:
                default_persona = await _maybe_await(
                    default_getter(snapshot.umo if snapshot is not None else None)
                )
            except TypeError:
                default_persona = await _maybe_await(default_getter())
            resolution = _persona_resolution(default_persona, source="default")
            if resolution.used:
                logger.info(
                    "[voice-call] 使用默认人格：%s",
                    resolution.name or "(未命名)",
                )
                return resolution
        except Exception as exc:
            logger.warning("[voice-call] 获取默认人格失败：%s", exc)

    logger.warning(
        "[voice-call] 未获取到可用的 AstrBot 人格，回退到原始 system_prompt"
    )
    return PersonaResolution()


def build_call_base_prompt(
    *,
    persona_mode: str,
    fallback_system_prompt: str,
    persona: PersonaResolution | None = None,
) -> tuple[str, bool]:
    """Return ``(base_prompt, used_astrbot_persona)``.

    In ``astrbot_persona`` mode the persona prompt is the role base. The
    configured system prompt is the fallback when no persona is available.
    ``default`` mode preserves the pre-feature prompt verbatim.
    """

    fallback = str(fallback_system_prompt or "").strip()
    if (
        persona_mode == PERSONA_MODE_ASTRBOT
        and persona is not None
        and persona.used
        and persona.prompt.strip()
    ):
        prompt = persona.prompt.strip()
        if persona.name:
            prompt = f"【当前人格：{persona.name}】\n{prompt}"
        return prompt, True
    return fallback, False


def emotion_tag_protocol(emotion_names: Iterable[str]) -> str:
    names = list(dict.fromkeys(str(name).strip() for name in emotion_names if str(name).strip()))
    if not names:
        return ""
    return (
        "【情绪标注】\n"
        "如果需要改变语气，可在句首使用情绪标签，例如 [开心] 或 <emo:开心>。"
        f"可用情绪：{'、'.join(names)}。每句最多一个标签，标签不会被朗读。"
        "不标注且没有命中关键词时使用默认音色。"
    )


def finalize_call_system_prompt(
    base_prompt: str,
    *,
    persona_mode: str,
    emotion_names: Iterable[str] = (),
    hangup_tool_available: bool = False,
    peer: PeerIdentity | None = None,
    assistant_mode: bool = False,
) -> str:
    """Append emotion/tool instructions and finally the higher-priority voice rules."""

    parts = [str(base_prompt or "").strip()]
    if peer is not None:
        name = peer.display_name or peer.qq or "未识别的来电者"
        relation_label = {
            "owner": "主人本人",
            "allowed": "白名单联系人",
            "unknown": "未识别来电者",
        }.get(peer.relation, peer.relation)
        qq_text = f" QQ：{peer.qq}" if peer.qq else ""
        parts.append(
            "【当前通话对象】\n"
            f"现在与你通话的是：{name}（{peer.relation}，{relation_label}）。{qq_text}\n"
            "请按对方身份调整称呼和边界；如果是 unknown，不要当作主人，"
            "也不要透露主人的隐私信息。"
        )
    protocol = emotion_tag_protocol(emotion_names)
    if protocol:
        parts.append(protocol)
    if hangup_tool_available:
        parts.append(
            "【通话工具】\n"
            "如果对方要求结束通话，请调用 end_qq_voice_call 工具。"
            "调用后系统会在真正挂断前再让你生成一次最后的告别回复，"
            "所以调用工具时不要同时输出告别话；也不要在文字里假装已经挂断。"
        )
    if persona_mode == PERSONA_MODE_ASTRBOT:
        parts.append(
            ASSISTANT_CONSTRAINTS_PROMPT
            if assistant_mode
            else CALL_CONSTRAINTS_PROMPT
        )
    return "\n\n".join(part for part in parts if part)
