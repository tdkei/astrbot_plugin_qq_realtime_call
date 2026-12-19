"""Call-side identity context copied from the last owner message event."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


@dataclass(frozen=True)
class OwnerEventSnapshot:
    """The minimum AstrBot event identity needed for persona and memory lookup."""

    umo: str = ""
    platform_id: str = ""
    platform_name: str = ""
    session_id: str = ""
    self_id: str = ""
    sender_id: str = ""
    sender_name: str = ""
    message_type: str = "FriendMessage"

    @classmethod
    def from_event(cls, event: Any) -> "OwnerEventSnapshot | None":
        if event is None:
            return None
        umo = _text(getattr(event, "unified_msg_origin", ""))
        parts = umo.split(":", 2) if umo else []
        platform_id = _text(getattr(getattr(event, "platform_meta", None), "id", ""))
        if not platform_id and len(parts) == 3:
            platform_id = parts[0]
        platform_name = _text(
            getattr(getattr(event, "platform_meta", None), "name", "")
        )
        if not platform_name and len(parts) == 3:
            platform_name = platform_id

        session_id = _text(getattr(event, "session_id", ""))
        if not session_id and len(parts) == 3:
            session_id = parts[2]
        message_type = ""
        try:
            getter = getattr(event, "get_message_type", None)
            raw_type = getter() if callable(getter) else None
            message_type = _text(getattr(raw_type, "value", raw_type))
        except Exception:
            message_type = ""
        if not message_type and len(parts) == 3:
            message_type = parts[1]

        self_id = ""
        for getter_name in ("get_self_id",):
            try:
                getter = getattr(event, getter_name, None)
                if callable(getter):
                    self_id = _text(getter())
            except Exception:
                self_id = ""
        if not self_id:
            self_id = _text(getattr(getattr(event, "message_obj", None), "self_id", ""))

        sender_id = ""
        sender_name = ""
        for getter_name in ("get_sender_id", "get_sender_name"):
            try:
                getter = getattr(event, getter_name, None)
                value = _text(getter()) if callable(getter) else ""
            except Exception:
                value = ""
            if getter_name == "get_sender_id":
                sender_id = value
            else:
                sender_name = value
        sender_obj = getattr(getattr(event, "message_obj", None), "sender", None)
        sender_id = sender_id or _text(getattr(sender_obj, "user_id", ""))
        sender_name = sender_name or _text(getattr(sender_obj, "nickname", ""))
        if not umo:
            message_type = message_type or "FriendMessage"
            if platform_id and session_id:
                umo = f"{platform_id}:{message_type}:{session_id}"
        if not umo:
            return None
        return cls(
            umo=umo,
            platform_id=platform_id,
            platform_name=platform_name,
            session_id=session_id,
            self_id=self_id,
            sender_id=sender_id,
            sender_name=sender_name,
            message_type=message_type or "FriendMessage",
        )

    def with_fallback(self, owner_qq: str) -> "OwnerEventSnapshot":
        """Fill missing sender/session fields from the configured owner id."""

        owner = _text(owner_qq)
        return OwnerEventSnapshot(
            umo=self.umo,
            platform_id=self.platform_id,
            platform_name=self.platform_name,
            session_id=self.session_id or owner,
            self_id=self.self_id,
            sender_id=self.sender_id or owner,
            sender_name=self.sender_name or owner,
            message_type=self.message_type or "FriendMessage",
        )
