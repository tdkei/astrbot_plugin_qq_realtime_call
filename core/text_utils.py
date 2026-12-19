"""Text handling helpers shared by the call pipeline and voice-message mode."""

from __future__ import annotations

import re

_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_CODE_BLOCK = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE = re.compile(r"`([^`]*)`")
_URL = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MD_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]+\)")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE)
_LIST_MARKER = re.compile(r"^\s*(?:[-*+•]|\d+[.)、])\s+", re.MULTILINE)
_QUOTE_MARKER = re.compile(r"^\s*>\s?", re.MULTILINE)
_STAGE_DIRECTION = re.compile(
    r"[（(]\s*(?:笑|笑声|轻笑|大笑|叹气|停顿|沉默|点头|摇头|laughs?|sighs?|pause|silence)\s*[）)]",
    re.IGNORECASE,
)
_EMOJI = re.compile(
    "["
    "\U0001F000-\U0001FAFF"
    "\u2600-\u27BF"
    "\uFE0F\u200D"
    "]"
)
_MULTI_NEWLINE = re.compile(r"\s*\n+\s*")
_SPACES = re.compile(r"[ \t]+")
_MULTI_COMMA = re.compile(r"[，,]{2,}")
_COMMA_BEFORE_STOP = re.compile(r"[，,]+([。！？!?；;])")
_MULTI_STOP = re.compile(r"[。]{2,}")
_EDGE_PUNCT = " \t\r\n，,、；;"

_STRONG_CHARS = set("。！？!?；;\n")
_SOFT_CHARS = set("，,、")
_HALLUCINATION_TEXTS = {
    "字幕由amaraorg社区提供",
    "请不吝点赞订阅转发打赏支持明镜与点点栏目",
    "thankyouforwatching",
    "pleasesubscribe",
    "music",
    "音乐",
    "背景音乐",
    "谢谢观看",
    "谢谢收看",
    "感谢观看",
    "[music]",
    "[音乐]",
}


def clean_for_speech(text: str) -> str:
    """Turn a model reply into compact, speakable text.

    The function deliberately keeps the original language and punctuation
    needed by TTS prosody. It only removes formatting that should not be read
    aloud (Markdown, URLs, emoji, stage directions, code blocks). It must be
    idempotent enough to be called on partial and complete stream segments.
    """

    s = str(text or "")
    s = _THINK_BLOCK.sub("", s)
    s = _CODE_BLOCK.sub(" ", s)
    s = _INLINE_CODE.sub(r"\1", s)
    s = _MD_IMAGE.sub(r"\1", s)
    s = _MD_LINK.sub(r"\1", s)
    s = _URL.sub("链接", s)
    s = _STAGE_DIRECTION.sub("", s)
    s = s.replace("**", "").replace("__", "").replace("~~", "").replace("*", "")
    s = _HEADING.sub("", s)
    s = _LIST_MARKER.sub("", s)
    s = _QUOTE_MARKER.sub("", s)
    s = _EMOJI.sub("", s)
    s = _MULTI_NEWLINE.sub("，", s)
    s = _SPACES.sub(" ", s)
    s = s.replace("……", "，").replace("…", "，")
    s = _MULTI_COMMA.sub("，", s)
    s = _COMMA_BEFORE_STOP.sub(r"\1", s)
    s = _MULTI_STOP.sub("。", s)
    s = re.sub(r"[，,]{2,}", "，", s)
    s = re.sub(r"\s+([。！？!?；;，,])", r"\1", s)
    s = re.sub(r"([。！？!?；;])[，,]+", r"\1", s)
    return s.strip(_EDGE_PUNCT)


def split_speech_segments(
    buffer: str,
    *,
    soft_limit: int = 24,
    hard_limit: int = 120,
) -> tuple[list[str], str]:
    """Split a growing LLM text buffer into speakable complete segments.

    Arguments:
        buffer: Raw text accumulated so far from the LLM stream.
        soft_limit: Split on a comma once the current clause is at least this
            many characters long. Keeps the first audio response short.
        hard_limit: Force a split for a clause without punctuation.

    Returns:
        ``(segments, remainder)`` where ``segments`` can be sent to TTS now
        and ``remainder`` must be kept until more stream text arrives.
    """

    soft_limit = max(4, int(soft_limit))
    hard_limit = max(soft_limit, int(hard_limit))
    segments: list[str] = []
    start = 0
    index = 0
    length = len(buffer)
    while index < length:
        char = buffer[index]
        is_strong = char in _STRONG_CHARS
        # English full stop followed by whitespace: treat as a sentence end,
        # but do not split decimals or an abbreviation at a chunk boundary.
        if char == "." and index + 1 < length and buffer[index + 1].isspace():
            prev_char = buffer[index - 1] if index > 0 else ""
            is_strong = not prev_char.isdigit()
        if is_strong:
            end = index + 1
            while end < length and buffer[end] in _STRONG_CHARS:
                end += 1
            segment = buffer[start:end].strip()
            if segment:
                segments.append(segment)
            start = end
            index = end
            continue
        if char in _SOFT_CHARS and len(buffer[start:index].strip()) >= soft_limit:
            segment = buffer[start : index + 1].strip()
            if segment:
                segments.append(segment)
            start = index + 1
        index += 1

    remainder = buffer[start:].strip()
    while len(remainder) >= hard_limit:
        cut = remainder.rfind(" ", 0, hard_limit)
        if cut < soft_limit:
            cut = hard_limit
        segment = remainder[:cut].strip()
        if segment:
            segments.append(segment)
        remainder = remainder[cut:].strip()
    return segments, remainder


def normalize_for_matching(text: str) -> str:
    """Lowercase and remove punctuation/whitespace, for tiny transcript checks."""

    return re.sub(r"[\s\W_]+", "", str(text or "").casefold(), flags=re.UNICODE)


_HALLUCINATION_NORMALISED = {
    normalize_for_matching(item) for item in _HALLUCINATION_TEXTS
}


def is_meaningful_transcript(text: str) -> bool:
    """Reject empty, punctuation-only and common Whisper silence artefacts."""

    raw = str(text or "").strip()
    normalized = normalize_for_matching(raw)
    if not normalized:
        return False
    if normalized in _HALLUCINATION_NORMALISED:
        return False
    if not re.search(r"[A-Za-z0-9\u3400-\u4DBF\u4E00-\u9FFF\u3040-\u30FF\uAC00-\uD7AF]", raw):
        return False
    return True


def truncate_for_speech(text: str, max_chars: int = 400) -> str:
    """Cap overly long replies at a punctuation boundary when possible."""

    text = text.strip()
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    head = text[:max_chars]
    cut = max(head.rfind(mark) for mark in "。！？!?；;，,")
    if cut >= int(max_chars * 0.5):
        head = head[: cut + 1]
    return head.rstrip("，,、；; ") or text[:max_chars]


def clean_transcript(text: str) -> str:
    """Normalise an STT result without altering its wording."""

    text = str(text or "").strip()
    text = re.sub(r"\s+", " ", text)
    return text
