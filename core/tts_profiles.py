"""Per-bot TTS profiles: match self_id / persona to weights and emotion refs."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from .config_utils import as_str_list, cfg_get
from .emotion import EmotionRegistry

logger = logging.getLogger(__name__)


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _norm(value: Any) -> str:
    return re.sub(r"\s+", "", _text(value)).casefold()


@dataclass(frozen=True)
class TTSProfile:
    """One named bot-instance TTS profile."""

    id: str
    name: str
    match_self_ids: tuple[str, ...] = ()
    match_personas: tuple[str, ...] = ()
    gpt_weights_path: str = ""
    sovits_weights_path: str = ""
    emotion_registry: EmotionRegistry = EmotionRegistry()

    def matches_self_id(self, self_id: str) -> bool:
        wanted = _norm(self_id)
        return bool(wanted) and any(_norm(item) == wanted for item in self.match_self_ids)

    def matches_persona(self, persona_name: str) -> bool:
        wanted = _norm(persona_name)
        return bool(wanted) and any(
            _norm(item) == wanted for item in self.match_personas
        )


@dataclass(frozen=True)
class ProfileMatch:
    profile: TTSProfile
    matched_by: str
    matched_value: str = ""


class TTSProfileRegistry:
    """Profiles and defaults parsed from ``tts.profiles``."""

    def __init__(
        self,
        profiles: tuple[TTSProfile, ...] = (),
        default_profile_ids: tuple[str, ...] = (),
    ) -> None:
        self.profiles = tuple(profiles)
        self.default_profile_ids = tuple(default_profile_ids)

    @classmethod
    def from_config(cls, config: Any) -> "TTSProfileRegistry":
        raw = cfg_get(config, "tts.profiles", [])
        if not isinstance(raw, (list, tuple)):
            logger.warning("[voice-call] tts.profiles 不是列表，已忽略")
            raw = []
        profiles: list[TTSProfile] = []
        seen_ids: set[str] = set()
        for index, item in enumerate(raw):
            if not isinstance(item, dict):
                logger.warning("[voice-call] tts.profiles[%s] 不是对象，已跳过", index)
                continue
            profile_id = _text(item.get("id"))
            if not profile_id:
                logger.warning(
                    "[voice-call] tts.profiles[%s] 缺少 id，已跳过", index
                )
                continue
            normalized_id = _norm(profile_id)
            if normalized_id in seen_ids:
                logger.warning(
                    "[voice-call] tts.profiles 中 id「%s」重复，后一个已跳过",
                    profile_id,
                )
                continue
            seen_ids.add(normalized_id)
            profile = TTSProfile(
                id=profile_id,
                name=_text(item.get("name")) or profile_id,
                match_self_ids=tuple(as_str_list(item.get("match_self_id", []))),
                match_personas=tuple(as_str_list(item.get("match_persona", []))),
                gpt_weights_path=_text(item.get("gpt_weights_path")),
                sovits_weights_path=_text(item.get("sovits_weights_path")),
                emotion_registry=EmotionRegistry.from_raw(
                    item.get("emotion_refs", []),
                    f"tts.profiles[{profile_id}].emotion_refs",
                ),
            )
            if len(profile.match_self_ids) > 1:
                logger.warning(
                    "[voice-call] tts.profiles「%s」配置了多个 match_self_id：%s；"
                    "建议一条 profile 只归属一个实例，权重切换会通过共享锁排队",
                    profile.id,
                    "、".join(profile.match_self_ids),
                )
            profiles.append(profile)
        defaults = as_str_list(cfg_get(config, "tts.default_profiles", ""))
        return cls(tuple(profiles), tuple(defaults))

    def __bool__(self) -> bool:
        return bool(self.profiles)

    def __len__(self) -> int:
        return len(self.profiles)

    def get(self, profile_id: str | None) -> TTSProfile | None:
        wanted = _norm(profile_id)
        if not wanted:
            return None
        for profile in self.profiles:
            if _norm(profile.id) == wanted:
                return profile
        return None

    def match(self, self_id: str | None, persona_name: str | None) -> ProfileMatch | None:
        """Match self_id first, then persona; finally tts.default_profiles."""

        self_id_text = _text(self_id)
        if self_id_text:
            matched = [p for p in self.profiles if p.matches_self_id(self_id_text)]
            if len(matched) > 1:
                logger.warning(
                    "[voice-call] self_id「%s」同时命中多个 TTS profile：%s；"
                    "使用第一个，请检查 match_self_id 配置",
                    self_id_text,
                    "、".join(p.id for p in matched),
                )
            if matched:
                return ProfileMatch(matched[0], "self_id", self_id_text)

        persona_text = _text(persona_name)
        if persona_text:
            matched = [p for p in self.profiles if p.matches_persona(persona_text)]
            if len(matched) > 1:
                logger.warning(
                    "[voice-call] 人格名「%s」同时命中多个 TTS profile：%s；"
                    "使用第一个，请检查 match_persona 配置",
                    persona_text,
                    "、".join(p.id for p in matched),
                )
            if matched:
                return ProfileMatch(matched[0], "persona", persona_text)

        for default_id in self.default_profile_ids:
            profile = self.get(default_id)
            if profile is not None:
                return ProfileMatch(profile, "default", default_id)
            logger.warning(
                "[voice-call] tts.default_profiles 指向不存在的 profile「%s」",
                default_id,
            )
        return None

    def claim_owner_for_instance(self, self_id: str) -> tuple[TTSProfile, ...]:
        """Profiles whose match_self_id includes this instance (for UI display)."""

        if not _text(self_id):
            return ()
        return tuple(p for p in self.profiles if p.matches_self_id(self_id))


def profile_identity_summary(
    profile: TTSProfile | None,
    match: ProfileMatch | None = None,
) -> dict[str, Any]:
    """Small JSON-friendly profile description for status and the WebUI."""

    if profile is None:
        return {
            "id": "",
            "name": "",
            "matched_by": "global",
            "matched_value": "",
            "gpt_weights_path": "",
            "sovits_weights_path": "",
            "emotion_names": [],
        }
    return {
        "id": profile.id,
        "name": profile.name,
        "matched_by": match.matched_by if match is not None else "",
        "matched_value": match.matched_value if match is not None else "",
        "gpt_weights_path": profile.gpt_weights_path,
        "sovits_weights_path": profile.sovits_weights_path,
        "emotion_names": list(profile.emotion_registry.prompt_names()),
    }


def effective_emotion_registry(
    config: Any,
    profile: TTSProfile | None,
    *,
    self_id: str = "",
    global_registry: EmotionRegistry | None = None,
) -> EmotionRegistry:
    """Select the emotion refs that apply to this bot instance.

    New config uses the public ``tts.emotion_refs`` list where every entry has
    an optional ``match_instances`` multi-select (empty means all instances).
    For un-migrated v1.3 configs we still honor a matched profile's legacy
    ``emotion_refs`` until the global list declares instance assignments.
    """

    global_registry = global_registry or EmotionRegistry.from_config(config)
    if (
        profile is not None
        and profile.emotion_registry
        and not global_registry.has_instance_assignments()
    ):
        return profile.emotion_registry
    identifiers: list[str] = []
    if profile is not None:
        identifiers.extend([profile.id, profile.name, *profile.match_self_ids])
    if self_id:
        identifiers.append(self_id)
    return global_registry.for_instances(identifiers)
