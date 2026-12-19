"""Per-bot-instance state kept by the voice call manager."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

from .call_context import OwnerEventSnapshot
from .peer import PeerIdentity


@dataclass
class InstanceState:
    """State of one bot account (self_id) as seen by the plugin."""

    key: str
    self_id: str = ""
    platform_id: str = ""
    platform_name: str = ""
    umo: str = ""
    display_name: str = ""
    snapshot: OwnerEventSnapshot | None = None
    peer: PeerIdentity = field(default_factory=PeerIdentity)
    profile: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    manual: bool = False
    active: bool = False
    last_error: str = ""
    last_message: str = ""
    last_action_at: float = 0.0
    utterance_count: int = 0
    history_messages: int = 0
    subtitles: deque[dict[str, Any]] = field(
        default_factory=lambda: deque(maxlen=100)
    )
    last_session: dict[str, Any] | None = None
    last_persona_name: str = ""
    last_profile: dict[str, Any] = field(default_factory=dict)
    weights: dict[str, Any] = field(default_factory=dict)

    def add_subtitle(
        self,
        *,
        speaker: str,
        text: str,
        emotion: str = "",
        ref_audio: str = "",
        peer: PeerIdentity | None = None,
        timestamp: float | None = None,
    ) -> None:
        import time as _time

        when = _time.time() if timestamp is None else float(timestamp)
        active_peer = peer or self.peer
        self.subtitles.append(
            {
                "timestamp": when,
                "time": _time.strftime("%H:%M:%S", _time.localtime(when)),
                "speaker": speaker,
                "text": str(text or ""),
                "emotion": str(emotion or ""),
                "ref_audio": str(ref_audio or ""),
                "peer_name": active_peer.display_name or active_peer.qq or "未知",
                "peer_qq": active_peer.qq,
                "peer_relation": active_peer.relation,
            }
        )

    def subtitle_snapshot(self, limit: int = 20) -> list[dict[str, Any]]:
        return [dict(item) for item in list(self.subtitles)[-limit:]]

    def update_snapshot(self, snapshot: OwnerEventSnapshot) -> None:
        self.snapshot = snapshot
        self.self_id = snapshot.self_id or self.self_id
        self.platform_id = snapshot.platform_id or self.platform_id
        self.platform_name = snapshot.platform_name or self.platform_name
        self.umo = snapshot.umo or self.umo
