"""Emotion-tagged text parsing and GPT-SoVITS reference selection.

The call LLM may prefix a sentence with ``[开心]`` or ``<emo:开心>``.
These tags are metadata for the TTS voice and must never be spoken or added
to the conversation history. This module is intentionally dependency-free so
the parsing and fallback rules can be tested without AstrBot.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Iterable

from .config_utils import as_float, as_str_list, cfg_get
from .text_utils import normalize_for_matching

logger = logging.getLogger(__name__)

DEFAULT_EMOTION_ALIASES = frozenset({"default", "默认"})

_ANGLE_TAG = re.compile(r"<\s*emo\s*:\s*([^<>\n]{1,32}?)\s*>", re.IGNORECASE)
_LEADING_ANGLE_TAG = re.compile(
    r"^\s*<\s*emo\s*:\s*([^<>\n]{1,32}?)\s*>\s*",
    re.IGNORECASE,
)
_LEADING_BRACKET_TAG = re.compile(r"^\s*\[\s*([^\[\]\n]{1,16}?)\s*\]\s*")
_BOUNDARY_BRACKET_TAG = re.compile(
    r"(^|[。！？!?；;\n，,])([ \t]*)\[([^\[\]\n]{1,16})\](?![ \t]*\()",
    re.MULTILINE,
)
_TAG_LETTER = re.compile(
    r"[A-Za-z\u3400-\u4DBF\u4E00-\u9FFF\u3040-\u30FF\uAC00-\uD7AF]"
)


@dataclass(frozen=True)
class EmotionRef:
    """One configured GPT-SoVITS reference-audio voice."""

    name: str
    keywords: tuple[str, ...] = ()
    ref_audio_path: str = ""
    prompt_text: str = ""
    prompt_lang: str = ""
    speed_factor: float = 1.0
    match_instances: tuple[str, ...] = ()

    def synthesis_overrides(self) -> dict[str, Any]:
        """Parameters passed to the per-call GPT-SoVITS overlay."""

        return {
            "ref_audio_path": self.ref_audio_path,
            "prompt_text": self.prompt_text,
            "prompt_lang": self.prompt_lang,
            "speed_factor": self.speed_factor,
        }


@dataclass(frozen=True)
class EmotionSegment:
    """A speakable segment with its resolved reference voice."""

    text: str
    emotion: EmotionRef | None = None
    tag: str | None = None
    had_tag: bool = False


def _mapping_get(item: Any, key: str, default: Any = "") -> Any:
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _keywords(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        items: Iterable[Any] = re.split(r"[,，、\n]+", value)
    elif isinstance(value, (list, tuple, set, frozenset)):
        items = value
    else:
        items = ()
    result: list[str] = []
    for item in items:
        text = _text(item)
        if text:
            result.append(text)
    return tuple(dict.fromkeys(result))


def _canonical_name(name: str) -> str:
    folded = _text(name).casefold()
    if folded in DEFAULT_EMOTION_ALIASES:
        return "default"
    return folded


def _valid_tag_name(name: str) -> bool:
    name = _text(name)
    return bool(name) and len(name) <= 16 and bool(_TAG_LETTER.search(name))


class EmotionRegistry:
    """Configured ``tts.emotion_refs`` entries, preserving config order."""

    def __init__(self, entries: Iterable[EmotionRef] = ()) -> None:
        self.entries: tuple[EmotionRef, ...] = tuple(entries)

    @classmethod
    def from_config(cls, config: Any) -> "EmotionRegistry":
        return cls.from_raw(cfg_get(config, "tts.emotion_refs", []), "tts.emotion_refs")

    @classmethod
    def from_raw(cls, raw: Any, label: str = "emotion_refs") -> "EmotionRegistry":
        """Parse one raw emotion_refs list (used by profiles too)."""

        if not isinstance(raw, (list, tuple)):
            logger.warning("[voice-call] %s 不是列表，已忽略", label)
            return cls()
        entries: list[EmotionRef] = []
        for index, item in enumerate(raw):
            if not isinstance(item, dict):
                logger.warning(
                    "[voice-call] %s[%s] 不是对象，已跳过", label, index
                )
                continue
            name = _text(item.get("name"))
            if not name:
                logger.warning(
                    "[voice-call] %s[%s] 缺少 name，已跳过", label, index
                )
                continue
            entries.append(
                EmotionRef(
                    name=name,
                    keywords=_keywords(item.get("keywords")),
                    ref_audio_path=_text(item.get("ref_audio_path")),
                    prompt_text=_text(item.get("prompt_text")),
                    prompt_lang=_text(item.get("prompt_lang")),
                    speed_factor=as_float(
                        item.get("speed_factor", 1.0),
                        1.0,
                        minimum=0.1,
                        maximum=5.0,
                    ),
                    match_instances=tuple(
                        as_str_list(item.get("match_instances", []))
                    ),
                )
            )
        return cls(entries)

    def __bool__(self) -> bool:
        return bool(self.entries)

    def __len__(self) -> int:
        return len(self.entries)

    def find_by_name(self, name: str | None) -> EmotionRef | None:
        wanted = _canonical_name(name or "")
        if not wanted:
            return None
        for entry in self.entries:
            if _canonical_name(entry.name) == wanted:
                return entry
        return None

    def find_by_tag(self, tag: str | None) -> EmotionRef | None:
        """Resolve an explicit tag by emotion name or configured keyword."""

        entry = self.find_by_name(tag)
        if entry is not None:
            return entry
        if not tag or _canonical_name(tag) == "default":
            return None
        return self.keyword_match(tag)

    def default_entry(self) -> EmotionRef | None:
        for entry in self.entries:
            if _canonical_name(entry.name) == "default":
                return entry
        return None

    def keyword_match(self, text: str) -> EmotionRef | None:
        normalized = normalize_for_matching(text)
        if not normalized:
            return None
        best: tuple[int, EmotionRef] | None = None
        for entry in self.entries:
            for keyword in entry.keywords:
                needle = normalize_for_matching(keyword)
                if not needle or needle not in normalized:
                    continue
                if best is None or len(needle) > best[0]:
                    best = (len(needle), entry)
        return best[1] if best is not None else None

    def prompt_names(self) -> tuple[str, ...]:
        """Names offered to the LLM, excluding the fallback/default entry."""

        return tuple(
            dict.fromkeys(
                entry.name
                for entry in self.entries
                if _canonical_name(entry.name) != "default"
            )
        )

    def has_instance_assignments(self) -> bool:
        return any(entry.match_instances for entry in self.entries)

    def for_instances(self, identifiers: Iterable[Any]) -> "EmotionRegistry":
        """Filter entries to those matched to any of the instance identifiers.

        Empty ``match_instances`` means the reference is a generic fallback for
        all instances. Instance identifiers can be profile IDs, profile display
        names, or self_ids; comparisons ignore case and whitespace.
        """

        wanted = {
            re.sub(r"\s+", "", _text(value)).casefold()
            for value in identifiers
            if _text(value)
        }
        entries: list[EmotionRef] = []
        for entry in self.entries:
            if not entry.match_instances:
                entries.append(entry)
                continue
            entry_ids = {
                re.sub(r"\s+", "", _text(value)).casefold()
                for value in entry.match_instances
                if _text(value)
            }
            if entry_ids & wanted:
                entries.append(entry)
        return EmotionRegistry(entries)


def parse_emotion_prefix(text: str) -> tuple[str, str | None, bool]:
    """Strip leading emotion tags and return ``(text, tag, had_tag)``.

    Both ``[开心]`` and ``<emo:开心>`` are accepted, including several tags in
    a row. Explicit ``<emo:...>`` tags later in the segment are removed too.
    A leading Markdown link such as ``[文本](url)`` is not treated as a tag.
    """

    remaining = str(text or "")
    tag: str | None = None
    had_tag = False
    while True:
        angle = _LEADING_ANGLE_TAG.match(remaining)
        if angle is not None:
            candidate = _text(angle.group(1))
            if not candidate:
                break
            tag = candidate
            had_tag = True
            remaining = remaining[angle.end() :]
            continue
        bracket = _LEADING_BRACKET_TAG.match(remaining)
        if bracket is None:
            break
        candidate = _text(bracket.group(1))
        if not _valid_tag_name(candidate):
            break
        after = remaining[bracket.end() :]
        if after.lstrip().startswith("("):
            # Likely a Markdown link at the beginning of the reply.
            break
        tag = candidate
        had_tag = True
        remaining = after
    remaining = _ANGLE_TAG.sub("", remaining).strip()
    return remaining, tag, had_tag


def _replace_boundary_bracket(match: re.Match[str]) -> str:
    tag = _text(match.group(3))
    if not _valid_tag_name(tag):
        return match.group(0)
    return match.group(1)


def strip_emotion_tags(
    text: str,
    registry: EmotionRegistry | None = None,
) -> str:
    """Remove emotion tags before storing clean assistant history."""

    value = _ANGLE_TAG.sub("", str(text or ""))
    if registry is not None:
        names = sorted(
            {entry.name for entry in registry.entries if entry.name},
            key=len,
            reverse=True,
        )
        for name in names:
            value = re.sub(
                r"\[\s*" + re.escape(name) + r"\s*\](?![ \t]*\()",
                "",
                value,
                flags=re.IGNORECASE,
            )
    while True:
        value, count = _BOUNDARY_BRACKET_TAG.subn(_replace_boundary_bracket, value)
        if not count:
            break
    return value


class EmotionTracker:
    """Resolve each streamed segment to a reference voice for one call turn."""

    def __init__(self, registry: EmotionRegistry) -> None:
        self.registry = registry
        self.current_name: str | None = None
        self.explicit_tag_seen = False

    def reset(self) -> None:
        self.current_name = None
        self.explicit_tag_seen = False

    def _fallback(self) -> EmotionRef | None:
        return self.registry.default_entry()

    def consume(self, raw_text: str) -> EmotionSegment:
        text, tag, had_tag = parse_emotion_prefix(raw_text)
        text = strip_emotion_tags(text, self.registry).strip()
        selected: EmotionRef | None
        if had_tag:
            self.explicit_tag_seen = True
            self.current_name = tag
            selected = self.registry.find_by_tag(tag)
            if selected is None:
                logger.warning(
                    "[voice-call] 未知情绪标签「%s」，回退默认参考音频",
                    tag,
                )
                selected = self._fallback()
        else:
            if not self.explicit_tag_seen:
                keyword_entry = self.registry.keyword_match(text)
                if keyword_entry is not None:
                    self.current_name = keyword_entry.name
            selected = (
                self.registry.find_by_name(self.current_name)
                if self.current_name
                else None
            )
            if selected is None:
                selected = self._fallback()
        return EmotionSegment(
            text=text,
            emotion=selected,
            tag=tag,
            had_tag=had_tag,
        )


def load_emotion_registry(config: Any) -> EmotionRegistry:
    return EmotionRegistry.from_config(config)
