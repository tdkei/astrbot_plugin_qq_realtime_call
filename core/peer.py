"""Structured identity of the person on the other end of a voice call."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

RELATION_OWNER = "owner"
RELATION_ALLOWED = "allowed"
RELATION_UNKNOWN = "unknown"

SOURCE_CONFIGURED = "configured"
SOURCE_WINDOW_TITLE = "window_title"
SOURCE_UI_TEXT = "ui_text"
SOURCE_ALIAS_MAP = "alias_map"
SOURCE_UNKNOWN = "unknown"

_QQ_RE = re.compile(r"(?<!\d)(\d{5,12})(?!\d)")
_QQ_LABEL_RE = re.compile(
    r"(?:QQ|qq|账号|号码|扣扣)\s*(?:号)?\s*[:：]?\s*(\d{5,12})(?!\d)"
)
_CALL_TITLE_PATTERNS = (
    re.compile(r"^\s*与\s*(.+?)\s*的?\s*(?:语音|视频)?通话\s*$"),
    re.compile(r"^\s*和\s*(.+?)\s*的?\s*(?:语音|视频)?通话\s*$"),
    re.compile(r"^\s*(.+?)\s*(?:邀请你|邀请您)\s*(?:进行)?\s*(?:语音|视频)?通话"),
    re.compile(r"^\s*(?:语音|视频)?通话\s*[-—–－_:：]+\s*(.+?)\s*$"),
    re.compile(r"^\s*(.+?)\s*[-—–－_:：]+\s*(?:语音|视频)?通话\s*$"),
    re.compile(r"^\s*(.+?)\s*的\s*(?:语音|视频)?通话\s*$"),
    re.compile(r"^\s*(?:正在)?(?:与|和)\s*(.+?)\s*(?:进行)?\s*(?:语音|视频)?通话"),
)
_GENERIC_NAMES = {
    "",
    "语音通话",
    "视频通话",
    "通话中",
    "正在通话",
    "正在通话中",
    "等待接听",
    "等待对方接听",
    "对方已拒绝",
    "对方已取消",
    "已取消",
    "已挂断",
    "通话结束",
}
_NOISE_PATTERNS = (
    re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$"),
    re.compile(r"^通话时长\s*[:：]?\s*\d{1,2}:\d{2}(?::\d{2})?$"),
    re.compile(r"^\d+$"),
)
_NOISE_EXACT = {
    "接听",
    "挂断",
    "挂断电话",
    "结束通话",
    "静音",
    "取消静音",
    "开启静音",
    "免提",
    "开启免提",
    "关闭免提",
    "扬声器",
    "麦克风",
    "摄像头",
    "开启摄像头",
    "关闭摄像头",
    "屏幕共享",
    "停止共享",
    "邀请你语音通话",
    "邀请你视频通话",
    "语音通话",
    "视频通话",
    "通话中",
    "正在通话",
    "等待接听",
}


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _normalise_name(value: Any) -> str:
    normalised = unicodedata.normalize("NFKC", _text(value)).casefold()
    return re.sub(r"\s+", "", normalised)


@dataclass(frozen=True)
class PeerIdentity:
    """A peer identity with explicit provenance and whitelist relation."""

    qq: str = ""
    display_name: str = ""
    relation: str = RELATION_UNKNOWN
    source: str = SOURCE_UNKNOWN

    def to_dict(self) -> dict[str, str]:
        return {
            "qq": self.qq,
            "display_name": self.display_name,
            "relation": self.relation,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, value: Any) -> "PeerIdentity":
        if not isinstance(value, dict):
            return cls()
        relation = _text(value.get("relation")) or RELATION_UNKNOWN
        if relation not in {
            RELATION_OWNER,
            RELATION_ALLOWED,
            RELATION_UNKNOWN,
        }:
            relation = RELATION_UNKNOWN
        return cls(
            qq=_text(value.get("qq")),
            display_name=_text(value.get("display_name")),
            relation=relation,
            source=_text(value.get("source")) or SOURCE_UNKNOWN,
        )


@dataclass(frozen=True)
class CallerAlias:
    display_name: str
    qq: str


def parse_caller_aliases(value: Any) -> tuple[CallerAlias, ...]:
    """Accept template_list dicts, simple name/qq maps and 'name=qq' lines."""

    aliases: list[CallerAlias] = []
    seen: set[tuple[str, str]] = set()

    def add(name: Any, qq: Any) -> None:
        name_text = _text(name)
        qq_text = _text(qq)
        if not name_text or not qq_text or not qq_text.isdigit():
            return
        key = (_normalise_name(name_text), qq_text)
        if key in seen:
            return
        seen.add(key)
        aliases.append(CallerAlias(name_text, qq_text))

    if isinstance(value, dict):
        for name, qq in value.items():
            add(name, qq)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            if isinstance(item, CallerAlias):
                add(item.display_name, item.qq)
                continue
            if isinstance(item, dict):
                add(
                    item.get("display_name")
                    or item.get("name")
                    or item.get("alias"),
                    item.get("qq") or item.get("value"),
                )
                continue
            text = _text(item)
            match = re.match(r"^\s*(.+?)\s*(?:=|:|：|\||->|→)\s*(\d{5,12})\s*$", text)
            if match:
                add(match.group(1), match.group(2))
    elif isinstance(value, str):
        for line in re.split(r"[\n;；]+", value):
            match = re.match(
                r"^\s*(.+?)\s*(?:=|:|：|\||->|→)\s*(\d{5,12})\s*$", line
            )
            if match:
                add(match.group(1), match.group(2))
    return tuple(aliases)


def _allowed_sets(
    allowed_callers: Iterable[Any] | None,
    aliases: Sequence[CallerAlias],
) -> tuple[set[str], set[str]]:
    allowed_names: set[str] = set()
    allowed_qqs: set[str] = set()
    for item in allowed_callers or ():
        text = _text(item)
        if not text:
            continue
        if text.isdigit():
            allowed_qqs.add(text)
        else:
            allowed_names.add(_normalise_name(text))
    for alias in aliases:
        alias_name = _normalise_name(alias.display_name)
        if alias_name in allowed_names or alias.qq in allowed_qqs:
            allowed_names.add(alias_name)
            allowed_qqs.add(alias.qq)
    return allowed_names, allowed_qqs


def _owner_display_name(
    owner_qq: str,
    aliases: Sequence[CallerAlias],
    fallback: str = "",
) -> str:
    for alias in aliases:
        if alias.qq == owner_qq:
            return alias.display_name
    return _text(fallback) or owner_qq


def owner_peer(
    owner_qq: str,
    *,
    display_name: str = "",
    aliases: Iterable[Any] | tuple[CallerAlias, ...] = (),
) -> PeerIdentity:
    """The outbound call peer is always the configured owner."""

    parsed_aliases = (
        tuple(aliases)
        if aliases and isinstance(next(iter(aliases), None), CallerAlias)
        else parse_caller_aliases(list(aliases or ()))
    )
    owner = _text(owner_qq)
    if not owner:
        return PeerIdentity(source=SOURCE_UNKNOWN)
    return PeerIdentity(
        qq=owner,
        display_name=(
            _text(display_name) or _owner_display_name(owner, parsed_aliases)
        ),
        relation=RELATION_OWNER,
        source=SOURCE_CONFIGURED,
    )


def _find_known_name(
    haystack: str,
    *,
    aliases: Sequence[CallerAlias],
    allowed_names: set[str],
    owner_qq: str,
) -> tuple[str, str, str] | None:
    """Return (display_name, qq, source) for the strongest known-name match."""

    candidates: list[tuple[int, str, str, str]] = []
    # Prefer a full-name alias hit. Longest names win when one contains another.
    for alias in aliases:
        normalised = _normalise_name(alias.display_name)
        if normalised and normalised in haystack:
            candidates.append(
                (len(normalised), alias.display_name, alias.qq, SOURCE_ALIAS_MAP)
            )
    for name in allowed_names:
        if name and name in haystack:
            alias = next(
                (item for item in aliases if _normalise_name(item.display_name) == name),
                None,
            )
            display = alias.display_name if alias else name
            qq = alias.qq if alias else (_text(owner_qq) if name == _normalise_name(owner_qq) else "")
            candidates.append((len(name), display, qq, SOURCE_ALIAS_MAP if alias else SOURCE_UI_TEXT))
    if not candidates:
        return None
    _length, display, qq, source = max(candidates, key=lambda item: item[0])
    return display, qq, source


def _candidate_from_title(title: str, call_window_title: str) -> str:
    text = _text(title)
    if not text:
        return ""
    if _normalise_name(text) == _normalise_name(call_window_title):
        return ""
    for pattern in _CALL_TITLE_PATTERNS:
        match = pattern.search(text)
        if match:
            candidate = _text(match.group(1)).strip(" -—–－_:：，,")
            if _normalise_name(candidate) not in _GENERIC_NAMES:
                return candidate
    if call_window_title:
        stripped = re.sub(re.escape(call_window_title), "", text, flags=re.IGNORECASE)
        stripped = stripped.strip(" -—–－_:：，,()（）[]【】")
        if stripped and _normalise_name(stripped) not in _GENERIC_NAMES:
            return stripped
    if _normalise_name(text) not in _GENERIC_NAMES and not any(
        pattern.search(text) for pattern in _NOISE_PATTERNS
    ):
        return text
    return ""


def _candidate_from_ui(ui_texts: Sequence[Any]) -> str:
    for raw in ui_texts:
        text = _text(raw)
        if not text or text in _NOISE_EXACT:
            continue
        if _normalise_name(text) in _GENERIC_NAMES:
            continue
        if any(pattern.search(text) for pattern in _NOISE_PATTERNS):
            continue
        for pattern in _CALL_TITLE_PATTERNS:
            match = pattern.search(text)
            if match:
                candidate = _text(match.group(1)).strip(" -—–－_:：，,")
                if candidate and len(candidate) <= 40:
                    return candidate
        if len(text) <= 40 and "通话" not in text and "语音" not in text:
            return text
    return ""


def resolve_call_peer(
    *,
    title: str = "",
    ui_texts: Sequence[Any] | None = None,
    owner_qq: str = "",
    allowed_callers: Iterable[Any] | None = None,
    caller_aliases: Any = (),
    call_window_title: str = "",
    ignore_qqs: Iterable[Any] | None = None,
) -> PeerIdentity:
    """Resolve an incoming caller from QQ's window title and UIA text.

    A display name alone is never enough to call someone the owner. The owner
    relation requires the owner's QQ number (directly or through an explicit
    alias mapping). Unknown peers stay ``unknown``.
    """

    aliases = parse_caller_aliases(caller_aliases)
    allowed_names, allowed_qqs = _allowed_sets(allowed_callers, aliases)
    owner = _text(owner_qq)
    texts = [_text(title), *(_text(item) for item in (ui_texts or ()))]
    texts = [text for text in texts if text]
    haystack = " ".join(texts)
    normalised_haystack = _normalise_name(haystack)
    ignored = {_text(item) for item in (ignore_qqs or ()) if _text(item)}

    display_name = ""
    qq = ""
    source = SOURCE_UNKNOWN

    known = _find_known_name(
        normalised_haystack,
        aliases=aliases,
        allowed_names=allowed_names,
        owner_qq=owner,
    )
    if known is not None:
        display_name, qq, source = known
    else:
        display_name = _candidate_from_title(title, call_window_title)
        if display_name:
            source = SOURCE_WINDOW_TITLE
        else:
            display_name = _candidate_from_ui(ui_texts or ())
            if display_name:
                source = SOURCE_UI_TEXT

    # Prefer a labelled QQ number, then the configured known numbers, then raw
    # 5-12 digit candidates. Ignore numbers belonging to our own bot accounts.
    labelled: list[str] = []
    for text in texts:
        labelled.extend(_QQ_LABEL_RE.findall(text))
    raw: list[str] = []
    for text in texts:
        raw.extend(_QQ_RE.findall(text))
    known_numbers: list[str] = []
    if owner:
        known_numbers.append(owner)
    known_numbers.extend(sorted(allowed_qqs, key=len, reverse=True))
    known_numbers.extend(alias.qq for alias in aliases)

    for candidate in (
        *labelled,
        *known_numbers,
        *raw,
    ):
        if not candidate or candidate in ignored:
            continue
        if candidate not in raw and candidate not in labelled:
            continue
        if not any(
            re.search(rf"(?<!\d){re.escape(candidate)}(?!\d)", text)
            for text in texts
        ):
            continue
        qq = candidate
        break

    # An alias match is authoritative for the QQ number even if the number
    # itself is not printed in the window.
    if not qq and known is not None:
        qq = known[1]

    # Fill a display name for a QQ-only hit, and a QQ for a name-only allowed
    # caller through the explicit alias map.
    if not display_name and qq:
        alias = next((item for item in aliases if item.qq == qq), None)
        display_name = alias.display_name if alias else qq
    if qq and display_name == qq:
        alias = next((item for item in aliases if item.qq == qq), None)
        if alias:
            display_name = alias.display_name

    relation = RELATION_UNKNOWN
    if owner and qq == owner:
        relation = RELATION_OWNER
    elif qq and qq in allowed_qqs:
        relation = RELATION_ALLOWED
    elif not qq and _normalise_name(display_name) in allowed_names:
        # A whitelisted name remains usable when no alias/message lookup can
        # resolve a QQ number. It is still not the owner.
        relation = RELATION_ALLOWED

    return PeerIdentity(
        qq=qq,
        display_name=display_name,
        relation=relation,
        source=source if (display_name or qq) else SOURCE_UNKNOWN,
    )


def peer_allows_session(peer: PeerIdentity, *, allow_unknown: bool = False) -> bool:
    if peer.relation in {RELATION_OWNER, RELATION_ALLOWED}:
        return True
    return bool(allow_unknown and peer.relation == RELATION_UNKNOWN)
