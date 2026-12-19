"""Owner call-intent detection kept free of AstrBot imports for testability."""

from __future__ import annotations

import re

_CALL_INTENT_PATTERNS = (
    re.compile(r"(?:给我|帮我|替我).{0,8}(?:打|拨|拨打).{0,8}(?:语音)?电话"),
    re.compile(r"(?:打|拨打).{0,6}(?:语音)?电话.{0,3}给我"),
    re.compile(r"打给我"),
    re.compile(r"call\s+me", re.IGNORECASE),
)
_NEGATIVE_CALL = re.compile(r"(?:不要|别|不用|先不|不想|别再|取消|甭).{0,10}(?:打|拨|电话)")
COMMAND_NAMES = {"voicecall", "语音通话", "qqcall"}


def wants_call(text: str) -> bool:
    """Return True when a private message clearly asks for a voice call."""

    content = (text or "").strip()
    if not content:
        return False
    first_parts = content.split(None, 1)
    if first_parts and first_parts[0].casefold() in COMMAND_NAMES:
        return False
    if _NEGATIVE_CALL.search(content):
        return False
    return any(pattern.search(content) for pattern in _CALL_INTENT_PATTERNS)

