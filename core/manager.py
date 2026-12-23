"""Call lifecycle manager: outbound dialing, incoming calls, sessions."""

from __future__ import annotations

import asyncio
from astrbot.api import logger
import json
import re
import sys
import time
import uuid
from functools import partial
from pathlib import Path
from typing import Any

from .call_context import OwnerEventSnapshot
from .config_utils import as_bool, as_float, as_int, as_str_list, cfg_get
from .defaults import (
    DEFAULT_CALL_WINDOW_TITLE,
    DEFAULT_CONTACT_TITLE,
)
from .instances import InstanceState
from .memory_writeback import MemoryWritebackService
from .peer import (
    PeerIdentity,
    owner_peer,
    parse_caller_aliases,
    peer_allows_session,
    resolve_call_peer,
)
from .providers import (
    ProviderResolutionError,
    resolve_provider_bundle,
    stt_privacy_info,
)
from .session import VoiceCallSession
from .tts_overlay import is_gsv_provider
from .tts_profiles import (
    ProfileMatch,
    TTSProfileRegistry,
    profile_identity_summary,
)
from .tts_weights import GsvWeightManager


_CALL_RINGING_TEXT_MARKERS = (
    "等待对方接听",
    "等待对方接受邀请",
    "等待对方回应",
    "正在连接中",
    "接通中",
    "正在呼叫",
    "对方正在通话中",
    "对方未接听",
    "未接听，点击回拨",
    "通话已结束",
    "已拒绝",
    "已取消，点击重拨",
    "waiting for",
    "connecting",
)
_CALL_CONNECTED_TEXT_MARKERS = (
    "关闭麦克风",
    "打开麦克风",
    "麦克风已关闭",
    "麦克风已开启",
    "退出通话",
    "屏幕共享",
    "共享中",
    "挂断",
    "end call",
    "mute microphone",
    "share screen",
    "leave call",
)
_CALL_DURATION_RE = re.compile(r"(?<!\d)\d{1,3}:\d{2}(?!\d)")


def detect_call_window_state(texts: list[str] | tuple[str, ...]) -> str:
    """Classify QQ call-window text as ringing, connected or unknown.

    QQ exposes both the waiting hint and in-call controls during ringing, so
    an explicit ringing marker always wins.  A duration or an in-call control
    without a ringing marker is treated as evidence that the call connected.
    """

    normalized = "\n".join(str(text or "") for text in texts).casefold()
    compact = re.sub(r"\s+", "", normalized)
    if any(marker in compact for marker in _CALL_RINGING_TEXT_MARKERS):
        return "ringing"
    if any(marker in compact for marker in _CALL_CONNECTED_TEXT_MARKERS):
        return "connected"
    if _CALL_DURATION_RE.search(compact):
        return "connected"
    return "unknown"



class CallError(RuntimeError):
    """A call operation could not be completed."""


class CallBusyError(CallError):
    """A call or audio session is already active."""


class CallConfigurationError(CallError):
    """Required configuration is missing."""


def _text_key(value: Any) -> str:
    return str(value if value is not None else "").strip()


class VoiceCallManager:
    """Owns the optional QQ window watcher and the current call session."""

    def __init__(self, *, context: Any, config: Any, data_dir: str | Path) -> None:
        self.context = context
        self.config = config
        self.data_dir = Path(data_dir)
        self.enabled = as_bool(cfg_get(config, "enabled", True), True)
        self.owner_qq = str(cfg_get(config, "owner_qq", "") or "").strip()
        self.windows_enabled = self.enabled and as_bool(
            cfg_get(config, "windows_call.enabled", True), True
        )
        self.windows_supported = sys.platform == "win32"
        self.watcher_enabled = self.windows_enabled and as_bool(
            cfg_get(config, "windows_call.watcher_enabled", True), True
        )
        self.auto_listen = as_bool(
            cfg_get(config, "windows_call.auto_listen", True), True
        )
        self.auto_answer = as_bool(
            cfg_get(config, "windows_call.auto_answer", False), False
        )
        self.wait_for_answer = as_bool(
            cfg_get(config, "windows_call.wait_for_answer", True), True
        )
        self.answer_wait_timeout_seconds = as_float(
            cfg_get(
                config,
                "windows_call.answer_wait_timeout_seconds",
                90.0,
            ),
            90.0,
            minimum=0.0,
            maximum=600.0,
        )
        self.allowed_callers = as_str_list(
            cfg_get(config, "windows_call.allowed_callers", [])
        )
        self.call_window_title = str(
            cfg_get(
                config,
                "windows_call.call_window_title",
                DEFAULT_CALL_WINDOW_TITLE,
            )
            or DEFAULT_CALL_WINDOW_TITLE
        ).strip()
        self.answer_button_names = as_str_list(
            cfg_get(
                config,
                "windows_call.answer_button_names",
                ["接听", "接听电话"],
            )
        ) or ["接听", "接听电话"]
        self.hangup_button_names = as_str_list(
            cfg_get(
                config,
                "windows_call.hangup_button_names",
                ["挂断", "挂断电话", "结束通话"],
            )
        ) or ["挂断", "挂断电话", "结束通话"]
        self.qq_process_names = as_str_list(
            cfg_get(config, "windows_call.qq_process_names", [])
        )
        self.poll_seconds = as_float(
            cfg_get(config, "windows_call.poll_seconds", 1.0),
            1.0,
            minimum=0.3,
            maximum=10.0,
        )
        self.contact_title = str(
            cfg_get(
                config,
                "windows_call.outgoing.contact_title",
                DEFAULT_CONTACT_TITLE,
            )
            or DEFAULT_CONTACT_TITLE
        ).strip()
        self.dial_button_names = as_str_list(
            cfg_get(
                config,
                "windows_call.outgoing.dial_button_names",
                ["语音通话", "语音电话"],
            )
        ) or ["语音通话", "语音电话"]
        self.use_uia = as_bool(
            cfg_get(config, "windows_call.outgoing.use_uia", True), True
        )
        self.dial_fallback_from_right = as_int(
            cfg_get(
                config,
                "windows_call.outgoing.fallback_offset_from_right",
                285,
            ),
            285,
            minimum=0,
            maximum=2000,
        )
        self.dial_fallback_y = as_int(
            cfg_get(config, "windows_call.outgoing.fallback_offset_y", 84),
            84,
            minimum=0,
            maximum=2000,
        )
        self.dial_timeout_seconds = as_float(
            cfg_get(config, "windows_call.outgoing.timeout_seconds", 12),
            12.0,
            minimum=3.0,
            maximum=60.0,
        )
        self.caller_aliases = parse_caller_aliases(
            cfg_get(config, "windows_call.caller_aliases", [])
        )
        self.allow_unknown_callers = as_bool(
            cfg_get(config, "windows_call.allow_unknown_callers", False), False
        )

        self.session: VoiceCallSession | None = None
        self._active_call_id = ""
        self.manual_session = False
        self._watcher_task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._vram_cleanup_task: asyncio.Task | None = None
        self._known_hwnds: set[int] = set()
        self._busy_hwnds: set[int] = set()
        self._started = False
        self._shutting_down = False
        self.last_error = ""
        self.last_message = ""
        self.last_action_at = 0.0
        self._owner_snapshot: OwnerEventSnapshot | None = None
        self._owner_snapshots: dict[str, OwnerEventSnapshot] = {}
        self._last_owner_instance_key = ""
        self._last_owner_event_at = 0.0
        self._last_owner_event_empty = False
        self.active_instance_key = ""
        self.instances: dict[str, InstanceState] = {}
        self._weight_managers: dict[str, GsvWeightManager] = {}
        self.profile_registry = TTSProfileRegistry.from_config(config)
        self.memory_writeback = MemoryWritebackService(context, config)
        self._seed_profile_instances()
        self._load_owner_snapshot()

    @property
    def _owner_snapshot_file(self) -> Path:
        return self.data_dir / "owner_snapshot.json"

    def _load_owner_snapshot(self) -> None:
        """Restore the last owner-chat identity after a plugin reload."""

        path = self._owner_snapshot_file
        if not path.is_file() or not self.owner_qq:
            return
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                return
            snapshot = OwnerEventSnapshot(
                umo=str(value.get("umo") or ""),
                platform_id=str(value.get("platform_id") or ""),
                platform_name=str(value.get("platform_name") or ""),
                session_id=str(value.get("session_id") or ""),
                self_id=str(value.get("self_id") or ""),
                sender_id=str(value.get("sender_id") or ""),
                sender_name=str(value.get("sender_name") or ""),
                message_type=str(value.get("message_type") or "FriendMessage"),
            )
            if (
                not snapshot.umo
                or snapshot.sender_id != self.owner_qq
                or snapshot.session_id != self.owner_qq
            ):
                return
            key = snapshot.self_id or snapshot.platform_id or "default"
            self._owner_snapshot = snapshot
            self._owner_snapshots[key] = snapshot
            self._last_owner_instance_key = key
        except Exception:
            pass

    def _save_owner_snapshot(self, snapshot: OwnerEventSnapshot) -> None:
        path = self._owner_snapshot_file
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_suffix(".json.tmp")
            temp.write_text(
                json.dumps(
                    {
                        "umo": snapshot.umo,
                        "platform_id": snapshot.platform_id,
                        "platform_name": snapshot.platform_name,
                        "session_id": snapshot.session_id,
                        "self_id": snapshot.self_id,
                        "sender_id": snapshot.sender_id,
                        "sender_name": snapshot.sender_name,
                        "message_type": snapshot.message_type,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            temp.replace(path)
        except Exception:
            pass

    def _seed_profile_instances(self) -> None:
        """Make profiled bot instances visible before their first owner event."""

        for profile in self.profile_registry.profiles:
            for self_id in profile.match_self_ids:
                key = _text_key(self_id)
                if not key or key in self.instances:
                    continue
                self.instances[key] = InstanceState(
                    key=key,
                    self_id=key,
                    display_name=profile.name,
                    profile=profile_identity_summary(
                        profile, ProfileMatch(profile, "self_id", key)
                    ),
                )

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        if not self.enabled:
            logger.info("[voice-call] 插件未启用，通话管理器不会启动")
            return
        if self.windows_enabled and not self.windows_supported:
            logger.warning(
                "[voice-call] windows_call.enabled=true，但当前不是 Windows，"
                "自动拨号/接听不可用；仍可用 /voicecall listen 手动启动音频会话"
            )
        if (
            self.auto_answer
            and not self.allowed_callers
            and not self.caller_aliases
            and not self.allow_unknown_callers
        ):
            logger.warning(
                "[voice-call] auto_answer=true 但 allowed_callers 为空，"
                "为避免自动接听陌生人，来电不会自动处理"
            )
        if (
            self.auto_listen
            and not self.allowed_callers
            and not self.caller_aliases
            and not self.allow_unknown_callers
        ):
            logger.info(
                "[voice-call] 未配置来电白名单/别名：只有能明确识别的 owner 来电"
                "才会自动监听；也可用 /voicecall listen 手动开始倾听。"
            )
        if self.watcher_enabled and self.windows_supported:
            self._watcher_task = asyncio.create_task(
                self._watcher_loop(), name="voice-call-qq-watcher"
            )
            logger.info(
                "[voice-call] QQ 通话窗口监视已启动（poll=%.1fs, auto_listen=%s, auto_answer=%s）",
                self.poll_seconds,
                self.auto_listen,
                self.auto_answer,
            )

    async def shutdown(self) -> None:
        self._shutting_down = True
        watcher = self._watcher_task
        self._watcher_task = None
        if watcher is not None:
            watcher.cancel()
            try:
                await watcher
            except (asyncio.CancelledError, Exception):
                pass
        cleanup_task = self._vram_cleanup_task
        self._vram_cleanup_task = None
        if cleanup_task is not None and not cleanup_task.done():
            cleanup_task.cancel()
            try:
                await cleanup_task
            except (asyncio.CancelledError, Exception):
                pass
        await self._stop_session(reason="plugin_shutdown")
        try:
            self.memory_writeback.flush_all_calls(reason="plugin_shutdown")
        except Exception as exc:
            logger.warning("[voice-call] 安排待处理的记忆反思失败：%s", exc)
        try:
            await self.memory_writeback.drain(timeout=5.0)
        except Exception as exc:
            logger.debug("[voice-call] 等待记忆回写任务收尾失败：%s", exc)
        # The UI worker is a daemon thread; tearing it down on unload avoids
        # accumulating threads after repeated plugin reloads.
        if self.windows_supported:
            try:
                from . import qq_windows

                await asyncio.to_thread(qq_windows.shutdown_ui_worker)
            except Exception:
                pass
        self._started = False

    # ------------------------------------------------------------------- queries
    def instance_key_from_event(self, event: Any | None) -> str:
        """Return the bot account key initiated by an AstrBot event."""

        if event is None:
            return self._last_owner_instance_key or ""
        self_id = ""
        try:
            getter = getattr(event, "get_self_id", None)
            if callable(getter):
                self_id = _text_key(getter())
            if not self_id:
                self_id = _text_key(
                    getattr(getattr(event, "message_obj", None), "self_id", "")
                )
        except Exception:
            self_id = ""
        if self_id:
            return self_id
        try:
            snapshot = OwnerEventSnapshot.from_event(event)
        except Exception:
            snapshot = None
        if snapshot is not None:
            return snapshot.self_id or snapshot.platform_id or "default"
        return self._last_owner_instance_key or "default"

    def _ensure_instance(
        self,
        key: str,
        snapshot: OwnerEventSnapshot | None = None,
        *,
        display_name: str = "",
    ) -> InstanceState:
        instance_key = _text_key(key) or "default"
        state = self.instances.get(instance_key)
        if state is None:
            state = InstanceState(
                key=instance_key,
                self_id=snapshot.self_id if snapshot is not None else instance_key,
                display_name=display_name,
            )
            self.instances[instance_key] = state
        if snapshot is not None:
            state.update_snapshot(snapshot)
            if not state.self_id:
                state.self_id = snapshot.self_id or state.self_id
        if display_name and not state.display_name:
            state.display_name = display_name
        if not state.display_name:
            state.display_name = state.platform_id or state.self_id or instance_key
        return state

    def _selected_instance_key(self, requested: str | None = None) -> str:
        key = _text_key(requested) or self._last_owner_instance_key
        if not key and self._owner_snapshot is not None:
            key = (
                self._owner_snapshot.self_id
                or self._owner_snapshot.platform_id
                or ""
            )
        return key or "default"

    def _snapshot_for_instance(self, key: str) -> OwnerEventSnapshot | None:
        state = self.instances.get(key)
        if state is not None and state.snapshot is not None:
            return state.snapshot
        return self._owner_snapshots.get(key)

    def current_owner_snapshot(self) -> OwnerEventSnapshot | None:
        """Return the latest owner-chat context suitable for assistant memory."""

        if self._owner_snapshot is not None:
            return self._owner_snapshot
        key = self._last_owner_instance_key
        if key:
            snapshot = self._snapshot_for_instance(key)
            if snapshot is not None:
                return snapshot
        if self._owner_snapshots:
            return list(self._owner_snapshots.values())[-1]
        # After a plugin reload there is no in-memory owner message yet.  If
        # there is exactly one connected QQ bot, reconstruct the owner's
        # private-chat snapshot from the live platform client instead of
        # leaving optional assistant memory unavailable until the next text
        # message.
        candidate_self_ids: list[str] = []
        platform_manager = getattr(self.context, "platform_manager", None)
        for platform in getattr(platform_manager, "platform_insts", None) or []:
            try:
                clients = getattr(platform, "bot", None)
                clients = getattr(clients, "_wsr_api_clients", None)
                if not isinstance(clients, dict):
                    continue
                for key in clients:
                    candidate = _text_key(key)
                    if candidate and candidate not in candidate_self_ids:
                        candidate_self_ids.append(candidate)
            except Exception:
                continue
        if len(candidate_self_ids) == 1:
            snapshot = self._owner_snapshot_from_platform(
                candidate_self_ids[0]
            )
            if snapshot is not None:
                return snapshot
        return None

    def owner_snapshot_for_instance(
        self, instance_key: str
    ) -> OwnerEventSnapshot | None:
        """Resolve the owner-chat snapshot for one explicitly selected bot."""

        key = _text_key(instance_key)
        if not key:
            return None
        snapshot = self._snapshot_for_instance(key)
        if snapshot is not None:
            return snapshot
        state = self.instances.get(key)
        candidates = [key]
        if state is not None:
            for value in (state.self_id, state.platform_id):
                text = _text_key(value)
                if text and text not in candidates:
                    candidates.append(text)
        for candidate in candidates:
            snapshot = self._owner_snapshot_from_platform(candidate)
            if snapshot is not None:
                if state is not None:
                    state.update_snapshot(snapshot)
                self._owner_snapshots[key] = snapshot
                return snapshot
        if state is not None and state.umo and state.platform_id:
            snapshot = OwnerEventSnapshot(
                umo=state.umo,
                platform_id=state.platform_id,
                platform_name=state.platform_name,
                session_id=self.owner_qq,
                self_id=state.self_id,
                sender_id=self.owner_qq,
                sender_name=self.owner_qq,
                message_type="FriendMessage",
            )
            state.update_snapshot(snapshot)
            self._owner_snapshots[key] = snapshot
            return snapshot
        return None

    def _owner_snapshot_from_platform(self, self_id: str) -> OwnerEventSnapshot | None:
        """Rebuild the owner-chat identity from a connected aiocqhttp bot.

        After an AstrBot restart, profiled instances exist before any owner
        message has recreated their per-instance event snapshot. The QQ
        window still tells us which bot received the call, and aiocqhttp's
        live client table maps that self_id to its configured platform id.
        Using a synthetic owner-chat snapshot for that exact instance avoids
        borrowing AstrBot's global default persona from another bot.
        """

        wanted = _text_key(self_id)
        owner = _text_key(self.owner_qq)
        if not wanted or not owner:
            return None
        manager = getattr(self.context, "platform_manager", None)
        for platform in getattr(manager, "platform_insts", None) or []:
            try:
                meta = platform.meta()
                platform_id = _text_key(getattr(meta, "id", ""))
                if not platform_id:
                    continue
                bot = getattr(platform, "bot", None)
                clients = getattr(bot, "_wsr_api_clients", None)
                if not isinstance(clients, dict):
                    continue
                if not any(_text_key(key) == wanted for key in clients):
                    continue
                platform_name = _text_key(getattr(meta, "name", "")) or "aiocqhttp"
                return OwnerEventSnapshot(
                    umo=f"{platform_id}:FriendMessage:{owner}",
                    platform_id=platform_id,
                    platform_name=platform_name,
                    session_id=owner,
                    self_id=wanted,
                    sender_id=owner,
                    sender_name=owner,
                    message_type="FriendMessage",
                )
            except Exception:
                continue
        return None

    def _known_bot_self_ids(self) -> tuple[str, ...]:
        values: list[str] = []
        for key, state in self.instances.items():
            for value in (state.self_id, key):
                text = _text_key(value)
                if text and text not in values:
                    values.append(text)
        for profile in self.profile_registry.profiles:
            for value in profile.match_self_ids:
                text = _text_key(value)
                if text and text not in values:
                    values.append(text)
        return tuple(values)

    def remember_owner_event(self, event: Any | None) -> None:
        """Keep enough identity from the owner's latest QQ private message.

        This is used for persona selection and the synthetic event passed to
        memory plugins. It is memory-only and must never break normal message
        handling.
        """

        if event is None or not self.owner_qq:
            return
        try:
            if not event.is_private_chat():
                return
            sender = str(event.get_sender_id() or "").strip()
            if sender != self.owner_qq:
                return
            platform_name = str(event.get_platform_name() or "").strip().lower()
            if platform_name and platform_name != "aiocqhttp":
                return
            snapshot = OwnerEventSnapshot.from_event(event)
            if snapshot is not None:
                snapshot = snapshot.with_fallback(self.owner_qq)
                key = snapshot.self_id or snapshot.platform_id or "default"
                self._owner_snapshot = snapshot
                self._owner_snapshots[key] = snapshot
                self._last_owner_instance_key = key
                self._save_owner_snapshot(snapshot)
                get_text = getattr(event, "get_message_str", None)
                try:
                    event_text = str(get_text() or "") if callable(get_text) else ""
                except Exception:
                    event_text = ""
                self._last_owner_event_at = time.time()
                self._last_owner_event_empty = not event_text.strip()
                state = self._ensure_instance(key, snapshot)
                if not state.display_name:
                    state.display_name = state.platform_id or key
        except Exception as exc:
            logger.debug("[voice-call] 记录主人会话事件失败：%s", exc)

    def is_active(self, instance_key: str | None = None) -> bool:
        active = self.session is not None and not self.session.closed
        if not active or instance_key is None:
            return active
        return _text_key(self.active_instance_key) == _text_key(instance_key)

    def should_handle_call_command(self) -> None:
        if not self.enabled:
            raise CallConfigurationError("语音通话插件未启用（enabled=false）")

    def access_ok(self, sender_id: str, is_admin: bool) -> bool:
        sender = str(sender_id or "").strip()
        return bool(sender and (sender == self.owner_qq or is_admin))

    def _instance_summary(self, state: InstanceState) -> dict[str, Any]:
        active = bool(
            state.active
            and self.active_instance_key == state.key
            and self.session is not None
            and not self.session.closed
        )
        live = self.session.status() if active and self.session is not None else None
        return {
            "key": state.key,
            "self_id": state.self_id,
            "platform_id": state.platform_id,
            "platform_name": state.platform_name,
            "umo": state.umo,
            "display_name": state.display_name,
            "label": state.display_name or state.platform_id or state.self_id or state.key,
            "active": active,
            "reason": state.reason,
            "manual": state.manual if active else False,
            "peer": state.peer.to_dict(),
            "profile": state.profile,
            "weights": state.weights,
            "last_error": state.last_error,
            "last_message": state.last_message,
            "last_action_at": state.last_action_at,
            "utterance_count": (
                live.get("utterance_count", state.utterance_count)
                if live is not None
                else state.utterance_count
            ),
            "history_messages": (
                live.get("history_messages", state.history_messages)
                if live is not None
                else state.history_messages
            ),
            "recent_subtitles": state.subtitle_snapshot(20),
            "session": live,
            "last_session": None if active else state.last_session,
        }

    def _stt_privacy_status(self) -> dict[str, Any]:
        session = self.session
        if session is not None:
            providers = getattr(session, "providers", None)
            stt_type = str(getattr(providers, "stt_type", "") or "")
            stt_id = str(getattr(providers, "stt_id", "") or "")
            if stt_type:
                return stt_privacy_info(stt_id, stt_type)
        stt_id = str(
            cfg_get(self.config, "providers.stt_provider_id", "") or ""
        ).strip()
        stt_type = ""
        provider = None
        getter = getattr(self.context, "get_provider_by_id", None)
        if stt_id and callable(getter):
            try:
                provider = getter(stt_id)
            except Exception:
                provider = None
        if provider is not None:
            provider_config = getattr(provider, "provider_config", None)
            if isinstance(provider_config, dict):
                stt_type = str(
                    provider_config.get("type")
                    or provider_config.get("provider")
                    or ""
                )
        return stt_privacy_info(stt_id, stt_type)

    def status(self, instance_key: str | None = None) -> dict[str, Any]:
        requested = _text_key(instance_key)
        session = self.session
        if requested and requested != self.active_instance_key:
            session = None
        watcher_running = bool(self._watcher_task and not self._watcher_task.done())
        summaries = [self._instance_summary(state) for state in self.instances.values()]
        summaries.sort(
            key=lambda item: (
                not bool(item.get("active")),
                -float(item.get("last_action_at") or 0),
                str(item.get("key") or ""),
            )
        )
        selected = self.instances.get(
            requested
            or self.active_instance_key
            or self._last_owner_instance_key
            or ""
        )
        global_scope = not requested
        active_state = self.instances.get(self.active_instance_key)
        peer_state = selected if requested else (active_state or selected)
        status = {
            "enabled": self.enabled,
            "platform": sys.platform,
            "windows_call_enabled": self.windows_enabled and self.windows_supported,
            "watcher_running": watcher_running,
            "owner_configured": bool(self.owner_qq),
            "contact_configured": bool(self.contact_title),
            "auto_listen": self.auto_listen,
            "auto_answer": self.auto_answer,
            "wait_for_answer": self.wait_for_answer,
            "answer_wait_timeout_seconds": self.answer_wait_timeout_seconds,
            "stt_privacy": self._stt_privacy_status(),
            "allowed_callers": self.allowed_callers,
            "caller_aliases": [alias.__dict__ for alias in self.caller_aliases],
            "allow_unknown_callers": self.allow_unknown_callers,
            "manual_session": (
                self.manual_session
                if global_scope
                else bool(
                    requested == self.active_instance_key
                    and self.session is not None
                    and self.manual_session
                )
            ),
            "session": session.status() if session is not None else None,
            "last_error": (
                self.last_error
                if global_scope
                else (selected.last_error if selected is not None else "")
            ),
            "last_message": (
                self.last_message
                if global_scope
                else (selected.last_message if selected is not None else "")
            ),
            "last_action_at": (
                self.last_action_at
                if global_scope
                else (selected.last_action_at if selected is not None else 0.0)
            ),
            "instances": summaries,
            "instance_key": requested,
            "active_instance_key": self.active_instance_key,
            "peer": (
                peer_state.peer.to_dict() if peer_state is not None else None
            ),
            "profile": dict(peer_state.profile) if peer_state is not None else {},
            "profile_registry": [profile.id for profile in self.profile_registry.profiles],
            "weight_manager": next(
                (manager.status() for manager in self._weight_managers.values()),
                None,
            ),
        }
        return status

    # ------------------------------------------------------------------ providers
    async def _resolve_providers(self, umo: str | None = None) -> Any:
        try:
            return await resolve_provider_bundle(self.context, self.config, umo=umo)
        except ProviderResolutionError as exc:
            raise CallError(str(exc)) from exc

    def _weight_manager_for(self, tts_provider: Any) -> GsvWeightManager | None:
        """Return the shared weight switcher for this GPT-SoVITS api_base."""

        if not is_gsv_provider(tts_provider):
            return None
        config = getattr(tts_provider, "provider_config", None)
        api_base = getattr(tts_provider, "api_base", "") or (
            config.get("api_base", "") if isinstance(config, dict) else ""
        )
        api_base = str(api_base or "http://127.0.0.1:9880").rstrip("/")
        manager = self._weight_managers.get(api_base)
        if manager is None:
            manager = GsvWeightManager(api_base)
            self._weight_managers[api_base] = manager
        return manager

    # -------------------------------------------------------------------- session
    async def _new_session(
        self,
        *,
        reason: str,
        hwnd: int | None,
        instance_key: str | None = None,
        snapshot: OwnerEventSnapshot | None = None,
        peer: PeerIdentity | None = None,
    ) -> VoiceCallSession:
        from .llm_tools import build_hangup_toolset

        key = self._selected_instance_key(instance_key)
        call_id = uuid.uuid4().hex
        if snapshot is None:
            snapshot = self._snapshot_for_instance(key)
        state = self._ensure_instance(key, snapshot)
        if peer is None:
            peer = state.peer
        providers = await self._resolve_providers(snapshot.umo if snapshot else None)
        hangup_tools = build_hangup_toolset(self.context, self.config)
        weight_manager = self._weight_manager_for(getattr(providers, "tts", None))
        session = VoiceCallSession(
            providers=providers,
            config=self.config,
            loop=asyncio.get_running_loop(),
            data_dir=self.data_dir / "calls",
            reason=reason,
            call_hwnd=hwnd,
            astrbot_context=self.context,
            owner_snapshot=snapshot,
            llm_tools=hangup_tools,
            hangup_callback=partial(self.hangup, instance_key=key),
            weight_manager=weight_manager,
            instance_id=key,
            peer=peer,
            on_subtitle=partial(self._on_subtitle, key),
            on_turn_finished=partial(self._on_turn_finished, key, call_id),
            wait_for_answer=bool(
                self.wait_for_answer
                and self.watcher_enabled
                and reason in {"incoming", "outgoing"}
            ),
        )
        try:
            await session.start()
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            logger.exception("[voice-call] 启动音频会话失败：%s", exc)
            raise CallError(f"启动通话音频会话失败：{exc}") from exc
        self.session = session
        self._active_call_id = call_id
        self.active_instance_key = key
        self.manual_session = reason == "manual"
        state.active = True
        state.reason = reason
        state.manual = reason == "manual"
        state.peer = peer or PeerIdentity()
        state.profile = dict(session.status().get("tts_profile") or {})
        state.last_persona_name = str(session.status().get("persona_name") or "")
        state.weights = dict(session.status().get("weights") or {})
        state.last_error = ""
        state.last_message = f"session started ({reason})"
        state.last_action_at = time.time()
        state.last_session = None
        if hwnd:
            self._known_hwnds.add(int(hwnd))
        self.last_message = f"session started ({reason})"
        self.last_action_at = time.time()
        logger.info(
            "[voice-call] 通话实例：%s；对端：%s（%s）；TTs profile：%s",
            key,
            state.peer.display_name or state.peer.qq or "未知",
            state.peer.relation,
            state.profile.get("id") or "global",
        )
        return session

    async def _maybe_mark_session_answered(self, session: Any) -> bool:
        """Unlock VAD input when QQ's call window shows that it connected."""

        if not getattr(session, "awaiting_answer", False):
            return False
        hwnd = getattr(session, "call_hwnd", None)
        texts: list[str] = []
        if hwnd:
            texts = await asyncio.to_thread(
                self._read_window_texts, int(hwnd)
            )
        if detect_call_window_state(texts) == "connected":
            session.begin_listening("window_text")
            logger.info("[voice-call] 检测到通话已接通，开始聆听音频")
            return True
        timeout = float(self.answer_wait_timeout_seconds or 0.0)
        started = float(getattr(session, "started_at", 0.0) or 0.0)
        if timeout > 0 and started > 0 and time.time() - started >= timeout:
            session.begin_listening("answer_timeout")
            logger.warning(
                "[voice-call] 等待接听超时 %.0f 秒，仍未识别到接通界面；"
                "开始聆听音频",
                timeout,
            )
            return True
        return False

    async def _stop_session(self, reason: str = "") -> bool:
        session = self.session
        instance_key = self.active_instance_key
        call_id = self._active_call_id
        self.session = None
        self._active_call_id = ""
        self.active_instance_key = ""
        self.manual_session = False
        if session is None:
            return False
        try:
            stop_task = asyncio.create_task(session.stop(reason))
            try:
                await asyncio.shield(stop_task)
            except asyncio.CancelledError:
                # A watcher shutdown must not leave the audio threads alive. Let
                # the already-started stop finish, then honour the cancellation.
                try:
                    await stop_task
                except Exception as exc:
                    logger.exception("[voice-call] 停止会话时出错：%s", exc)
                raise
            except Exception as exc:
                logger.exception("[voice-call] 停止会话时出错：%s", exc)
        finally:
            self._flush_call_memory(call_id, reason)
        state = self.instances.get(instance_key)
        if state is not None:
            state.active = False
            state.manual = False
            state.last_session = session.status()
            state.weights = dict(state.last_session.get("weights") or {})
            state.utterance_count = int(
                state.last_session.get("utterance_count", state.utterance_count) or 0
            )
            state.history_messages = int(
                state.last_session.get("history_messages", state.history_messages) or 0
            )
            if session.last_error:
                state.last_error = session.last_error
            state.last_message = f"session stopped ({reason or 'requested'})"
            state.last_action_at = time.time()
        self.last_message = f"session stopped ({reason or 'requested'})"
        self.last_action_at = time.time()
        if not self._shutting_down:
            self._schedule_weight_vram_cleanup()
        return True

    async def _cleanup_dead_session(self) -> None:
        session = self.session
        if session is not None and session.closed:
            instance_key = self.active_instance_key
            call_id = self._active_call_id
            if session.last_error:
                self.last_error = session.last_error
            self.session = None
            self._active_call_id = ""
            self.active_instance_key = ""
            self.manual_session = False
            state = self.instances.get(instance_key)
            if state is not None:
                state.active = False
                state.manual = False
                state.last_session = session.status()
                state.weights = dict(state.last_session.get("weights") or {})
                state.last_message = "session ended"
                state.last_action_at = time.time()
                if session.last_error:
                    state.last_error = session.last_error
            self.last_message = "session ended"
            self.last_action_at = time.time()
            self._flush_call_memory(call_id, "session_ended")
            if not self._shutting_down:
                self._schedule_weight_vram_cleanup()

    def _flush_call_memory(self, call_id: str, reason: str) -> None:
        if not call_id:
            return
        try:
            self.memory_writeback.flush_call(call_id, reason=reason)
        except Exception as exc:
            logger.warning(
                "[voice-call] 安排整通对话记忆反思失败（不影响通话收尾）：%s", exc
            )

    def _schedule_weight_vram_cleanup(self) -> None:
        """Best-effort cleanup after a call switched GPT-SoVITS weights."""

        if self._shutting_down:
            return
        if not any(
            bool(getattr(item, "needs_cleanup", False))
            for item in self._weight_managers.values()
        ):
            return
        task = self._vram_cleanup_task
        if task is not None and not task.done():
            return
        try:
            self._vram_cleanup_task = asyncio.create_task(
                self._cleanup_weight_vram(), name="voice-call-vram-cleanup"
            )
        except RuntimeError:
            self._vram_cleanup_task = None

    async def _cleanup_weight_vram(self) -> None:
        # Serialize with session start/stop. If a new call arrives first,
        # leave the cache alone and retry when that call ends.
        async with self._lock:
            if self.session is not None and not self.session.closed:
                return
            for weight_manager in list(self._weight_managers.values()):
                if not getattr(weight_manager, "needs_cleanup", False):
                    continue
                try:
                    await weight_manager.restart_after_switch()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "[voice-call] 重启 GPT-SoVITS 释放显存失败：%s", exc
                    )

    # --------------------------------------------------------------- public control
    async def start_outgoing_call(
        self,
        self_id: str | None = None,
        snapshot: OwnerEventSnapshot | None = None,
    ) -> str:
        self.should_handle_call_command()
        if not self.windows_enabled:
            raise CallConfigurationError(
                "windows_call.enabled=false，不能通过桌面 QQ 发起通话；"
                "可手动拨通后使用 /voicecall listen"
            )
        if not self.windows_supported:
            raise CallConfigurationError("自动拨打 QQ 通话仅支持 Windows 桌面 QQ")
        if not self.owner_qq:
            raise CallConfigurationError(
                "未配置 owner_qq，无法确定通话对象，也不会主动拨号"
            )
        if not self.contact_title:
            raise CallConfigurationError(
                "未配置 windows_call.outgoing.contact_title。"
                "请先在机器人电脑端打开与主人的 QQ 私聊窗口并填写其窗口标题"
            )
        from . import qq_windows

        key = self._selected_instance_key(self_id)
        if snapshot is None:
            snapshot = self._snapshot_for_instance(key)
        self._ensure_instance(key, snapshot)
        async with self._lock:
            await self._cleanup_dead_session()
            if self.session is not None:
                busy_key = self.active_instance_key or "未知实例"
                raise CallBusyError(
                    f"音频设备已被实例「{busy_key}」的通话或监听会话占用，"
                    "本次不会打断它；请先结束当前通话。"
                )
            try:
                existing = await asyncio.to_thread(
                    qq_windows.list_call_windows,
                    self.call_window_title,
                    self.qq_process_names,
                )
            except Exception as exc:
                raise CallError(f"检查 QQ 通话窗口失败：{exc}") from exc
            if existing:
                raise CallBusyError(
                    f"检测到已经存在的「{existing[0].title}」窗口，"
                    "请先处理当前电话（或使用 /voicecall listen 接管）"
                )
            logger.info("[voice-call] 准备向主人发起 QQ 语音通话")
            try:
                window = await asyncio.to_thread(
                    qq_windows.place_call,
                    contact_title=self.contact_title,
                    call_window_title=self.call_window_title,
                    dial_button_names=self.dial_button_names,
                    use_uia=self.use_uia,
                    fallback_offset_from_right=self.dial_fallback_from_right,
                    fallback_offset_y=self.dial_fallback_y,
                    timeout_seconds=self.dial_timeout_seconds,
                    process_names=self.qq_process_names,
                )
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                raise CallError(str(exc)) from exc
            # Reserve this window before opening the audio session so the
            # watcher cannot try to "auto-answer" our own outgoing call while
            # it is still ringing.
            self._known_hwnds.add(window.hwnd)
            try:
                peer = owner_peer(
                    self.owner_qq,
                    display_name=self.contact_title,
                    aliases=self.caller_aliases,
                )
                await self._new_session(
                    reason="outgoing",
                    hwnd=window.hwnd,
                    instance_key=key,
                    snapshot=snapshot,
                    peer=peer,
                )
            except Exception:
                # Do not leave a ringing/answered call orphaned if our audio
                # pipeline could not open. Best-effort hang-up.
                try:
                    result = await asyncio.to_thread(
                        qq_windows.hangup_call, window.hwnd, self.hangup_button_names
                    )
                    if not result.get("clicked"):
                        logger.warning(
                            "[voice-call] 音频启动失败后未能自动挂断：%s",
                            result.get("message"),
                        )
                except Exception:
                    pass
                raise
            logger.info("[voice-call] 外呼已发起，等待主人接听")
            # Keep outbound dialing silent in chat. The call window itself is
            # the only confirmation the owner needs.
            return ""

    async def start_manual_listen(
        self,
        self_id: str | None = None,
        snapshot: OwnerEventSnapshot | None = None,
    ) -> str:
        self.should_handle_call_command()
        key = self._selected_instance_key(self_id)
        if snapshot is None:
            snapshot = self._snapshot_for_instance(key)
        self._ensure_instance(key, snapshot)
        async with self._lock:
            await self._cleanup_dead_session()
            if self.session is not None:
                busy_key = self.active_instance_key or "未知实例"
                raise CallBusyError(
                    f"音频设备已被实例「{busy_key}」的通话或监听会话占用，"
                    "本次不会打断它；请先结束当前通话。"
                )
            await self._new_session(
                reason="manual",
                hwnd=None,
                instance_key=key,
                snapshot=snapshot,
                peer=PeerIdentity(),
            )
            logger.info("[voice-call] 手动监听会话已启动")
            return (
                "已开始监听通话音频（未自动拨号）。请手动接听/拨打，"
                "确保 QQ 的通话声音会从配置的回环设备输出；"
                "需要停止时发送 /voicecall stop。"
            )

    async def stop_session(
        self,
        reason: str = "user",
        *,
        instance_key: str | None = None,
    ) -> str:
        self.should_handle_call_command()
        async with self._lock:
            if (
                instance_key
                and self.active_instance_key
                and _text_key(instance_key) != self.active_instance_key
            ):
                return (
                    "当前实例没有进行中的通话；另一个机器人实例正在通话，"
                    "本次未停止任何会话。"
                )
            stopped = await self._stop_session(reason)
            if not stopped:
                return "当前没有正在运行的通话或监听会话。"
            return "已停止语音会话（不会替你在 QQ 里挂断电话）。"

    async def hangup(self, *, instance_key: str | None = None) -> str:
        self.should_handle_call_command()
        if (
            instance_key
            and self.active_instance_key
            and _text_key(instance_key) != self.active_instance_key
        ):
            return (
                "当前实例没有进行中的通话；另一个机器人实例正在通话，"
                "本次未执行挂断。"
            )
        if not self.windows_supported:
            await self._stop_session("hangup")
            return "已停止本地语音会话。当前平台不支持控制桌面 QQ 挂断，请在 QQ 里手动结束通话。"
        from . import qq_windows

        hwnd: int | None = None
        async with self._lock:
            session = self.session
            if session is not None:
                hwnd = session.call_hwnd
            await self._stop_session("hangup")
            windows: list[Any] = []
            try:
                windows = await asyncio.to_thread(
                    qq_windows.list_call_windows,
                    self.call_window_title,
                    self.qq_process_names,
                )
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.warning("[voice-call] 查找通话窗口失败：%s", exc)
            if hwnd is None and windows:
                hwnd = windows[0].hwnd
        if hwnd is None:
            return "已停止本地语音会话；没有找到可挂断的 QQ 通话窗口。"
        try:
            result = await asyncio.to_thread(
                qq_windows.hangup_call, int(hwnd), self.hangup_button_names
            )
        except Exception as exc:
            return f"已停止本地语音会话，但挂断操作失败：{exc}"
        self.last_message = f"hangup clicked={result.get('clicked')}"
        self.last_action_at = time.time()
        if result.get("clicked"):
            return "已停止语音会话并点击了 QQ 通话窗口的挂断按钮。"
        return (
            "已停止本地语音会话，但未能在 QQ 通话窗口点击挂断按钮："
            f"{result.get('message', '未知原因')}。请在 QQ 中手动挂断。"
        )

    # ---------------------------------------------------------------------- peers
    def _resolve_window_peer(
        self,
        window: Any,
        texts: list[str],
    ) -> PeerIdentity:
        return resolve_call_peer(
            title=str(getattr(window, "title", "") or ""),
            ui_texts=texts,
            owner_qq=self.owner_qq,
            allowed_callers=self.allowed_callers,
            caller_aliases=self.caller_aliases,
            call_window_title=self.call_window_title,
            ignore_qqs=self._known_bot_self_ids(),
        )

    def _read_window_texts(self, hwnd: int) -> list[str]:
        from . import qq_windows

        try:
            return list(qq_windows.window_texts(int(hwnd)) or [])
        except Exception as exc:
            logger.debug("[voice-call] 读取来电窗口文本失败：%s", exc)
            return []

    def _infer_incoming_instance_key(
        self,
        window: Any,
        texts: list[str],
    ) -> tuple[str, OwnerEventSnapshot | None, str]:
        haystack = " ".join(
            [str(getattr(window, "title", "") or ""), *(str(item) for item in texts)]
        )
        for key, state in self.instances.items():
            candidates = {state.self_id, key}
            for candidate in candidates:
                value = _text_key(candidate)
                if not value or len(value) < 5:
                    continue
                if re.search(rf"(?<!\d){re.escape(value)}(?!\d)", haystack):
                    return key, self._snapshot_for_instance(key), "window_text"
        if self._last_owner_instance_key and (
            self._last_owner_instance_key in self.instances
            or self._snapshot_for_instance(self._last_owner_instance_key) is not None
        ):
            key = self._last_owner_instance_key
            return key, self._snapshot_for_instance(key), "last_owner_instance"
        if len(self.instances) == 1:
            key = next(iter(self.instances))
            return key, self._snapshot_for_instance(key), "only_instance"
        if self.instances:
            return "", None, "ambiguous"
        return "default", self._snapshot_for_instance("default"), "no_instance"

    async def _await_incoming_instance_hint(
        self,
        since: float,
        timeout: float = 6.0,
    ) -> str:
        """Wait for QQ/SnowLuma's empty private-message event for an incoming call.

        With multiple logged-in bot accounts, the call window itself often has
        no self_id text. QQ/SnowLuma delivers an empty private message to the
        called account shortly after the call arrives; its event self_id is
        therefore a reliable instance hint. Waiting briefly avoids attributing
        the call to whichever bot last chatted with the owner.
        """

        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, float(timeout))
        while loop.time() < deadline:
            if self._last_owner_event_at >= since and self._last_owner_event_empty:
                key = self._last_owner_instance_key
                if key and (
                    key in self.instances
                    or self._snapshot_for_instance(key) is not None
                ):
                    return key
            await asyncio.sleep(0.15)
        return ""

    def _incoming_instance_from_window_process(self, window: Any) -> str:
        """Identify the QQ account that owns the call window.

        QQ keeps account-specific files open for each logged-in process.
        Matching those paths to configured self_id values works even when
        neither the window text nor a call-invite message arrives.
        """

        try:
            if sys.platform != "win32":
                return ""
            hwnd = int(getattr(window, "hwnd", 0) or 0)
            if not hwnd:
                return ""
            import ctypes
            from ctypes import wintypes

            pid = wintypes.DWORD()
            ctypes.windll.user32.GetWindowThreadProcessId(
                wintypes.HWND(hwnd), ctypes.byref(pid)
            )
            if not pid.value:
                return ""
            import psutil

            process = psutil.Process(int(pid.value))
            paths: list[str] = []
            current = process
            for _ in range(3):
                try:
                    if current.name().casefold() not in {"qq.exe", "qqnt.exe"}:
                        break
                    paths.extend(str(item.path) for item in current.open_files())
                except Exception:
                    break
                try:
                    current = current.parent()
                except Exception:
                    break
                if current is None:
                    break
            return self._instance_from_owner_paths(paths)
        except Exception as exc:
            logger.debug("[voice-call] 通过 QQ 进程识别来电实例失败：%s", exc)
        return ""

    def _instance_from_owner_paths(self, paths: list[str]) -> str:
        haystack = "\n".join(paths)
        if not haystack:
            return ""
        for key, state in self.instances.items():
            for candidate in (state.self_id, key):
                value = _text_key(candidate)
                if len(value) >= 5 and value in haystack:
                    return key
        return ""

    # --------------------------------------------------------- subtitles / memory
    def _on_subtitle(self, instance_key: str, payload: dict[str, Any]) -> None:
        state = self.instances.get(instance_key)
        if state is None:
            state = self._ensure_instance(
                instance_key, self._snapshot_for_instance(instance_key)
            )
        try:
            state.add_subtitle(
                speaker=str(payload.get("speaker") or ""),
                text=str(payload.get("text") or ""),
                emotion=str(payload.get("emotion") or ""),
                ref_audio=str(payload.get("ref_audio") or ""),
                peer=state.peer,
            )
        except Exception as exc:
            logger.debug("[voice-call] 记录通话字幕失败：%s", exc)
        if as_bool(
            cfg_get(self.config, "conversation.log_transcripts", True), True
        ):
            speaker = "对方" if payload.get("speaker") == "user" else "助手"
            logger.info(
                "[voice-call] 字幕[实例=%s 对端=%s/%s] %s: %s%s",
                instance_key or "(空)",
                state.peer.display_name or state.peer.qq or "未知",
                state.peer.relation,
                speaker,
                str(payload.get("text") or "")[:300],
                (
                    f" (情绪={payload.get('emotion')})"
                    if payload.get("emotion")
                    else ""
                ),
            )

    def _on_turn_finished(
        self, instance_key: str, call_id: str, outcome: dict[str, Any]
    ) -> None:
        try:
            state = self.instances.get(instance_key)
            snapshot = (
                state.snapshot
                if state is not None and state.snapshot is not None
                else self._snapshot_for_instance(instance_key)
            )
            self.memory_writeback.schedule_turn(
                outcome,
                snapshot=snapshot,
                peer=state.peer if state is not None else PeerIdentity(),
                instance_key=instance_key,
                profile_id=str(
                    (state.profile if state is not None else {}).get("id") or ""
                ),
                persona_name=(
                    state.last_persona_name if state is not None else ""
                ),
                call_id=call_id,
            )
        except Exception as exc:
            logger.warning("[voice-call] 安排记忆回写失败（不影响通话）：%s", exc)

    # --------------------------------------------------------------------- watcher
    async def _watcher_loop(self) -> None:
        from . import qq_windows

        while not self._shutting_down:
            try:
                await asyncio.sleep(self.poll_seconds)
                if self._shutting_down:
                    break
                await self._cleanup_dead_session()
                windows = await asyncio.to_thread(
                    qq_windows.list_call_windows,
                    self.call_window_title,
                    self.qq_process_names,
                )
                current_hwnds = {window.hwnd for window in windows}
                self._known_hwnds.intersection_update(current_hwnds)

                session = self.session
                if session is None:
                    self._busy_hwnds.clear()
                else:
                    # Hardware (WASAPI loopback + virtual mic) is global. Never
                    # let a second instance start a competing session. Record
                    # a clear warning and leave the window unclaimed; after
                    # the current call ends it can be handled by the normal
                    # incoming-call path.
                    for window in windows:
                        if window.hwnd in self._known_hwnds or window.hwnd in self._busy_hwnds:
                            continue
                        self._busy_hwnds.add(window.hwnd)
                        logger.warning(
                            "[voice-call] 实例「%s」正在通话，硬件被占用；"
                            "已拒绝新的来电窗口「%s」，不会打断当前通话",
                            self.active_instance_key or "未知",
                            window.title,
                        )
                if session is not None:
                    if self.manual_session:
                        continue
                    if session.call_hwnd in current_hwnds:
                        await self._maybe_mark_session_answered(session)
                        continue
                    async with self._lock:
                        session_now = self.session
                        if (
                            session_now is not None
                            and not self.manual_session
                            and session_now.call_hwnd not in current_hwnds
                        ):
                            logger.info(
                                "[voice-call] 通话窗口已关闭，停止音频会话"
                            )
                            await self._stop_session("call_window_closed")
                    continue

                if not self.auto_listen:
                    continue
                for window in windows:
                    if window.hwnd in self._known_hwnds:
                        continue
                    self._known_hwnds.add(window.hwnd)
                    texts = await asyncio.to_thread(
                        self._read_window_texts, window.hwnd
                    )
                    peer = self._resolve_window_peer(window, texts)
                    if not peer_allows_session(
                        peer, allow_unknown=self.allow_unknown_callers
                    ):
                        logger.info(
                            "[voice-call] 来电窗口「%s」无法确认身份"
                            "（display_name=%s qq=%s relation=%s source=%s），"
                            "已跳过自动监听",
                            window.title,
                            peer.display_name or "(空)",
                            peer.qq or "(空)",
                            peer.relation,
                            peer.source,
                        )
                        continue
                    wait_since = time.time()
                    key, snapshot, instance_source = self._infer_incoming_instance_key(
                        window, texts
                    )
                    if instance_source != "window_text":
                        process_key = await asyncio.to_thread(
                            self._incoming_instance_from_window_process, window
                        )
                        if process_key:
                            key = process_key
                            snapshot = self._snapshot_for_instance(key)
                            instance_source = "window_process"
                            logger.info(
                                "[voice-call] 通过 QQ 通话窗口所属进程确认被叫实例：%s",
                                key,
                            )
                    if snapshot is None and key:
                        snapshot = self._owner_snapshot_from_platform(key)
                        if snapshot is not None:
                            self._owner_snapshots[key] = snapshot
                            logger.info(
                                "[voice-call] 通过已连接平台实例补全主人会话上下文：%s",
                                snapshot.umo,
                            )
                    if (snapshot is None and bool(self.instances)) or (
                        len(self.instances) > 1
                        and instance_source
                        in {"last_owner_instance", "ambiguous"}
                    ):
                        invite_key = await self._await_incoming_instance_hint(
                            wait_since
                        )
                        if invite_key:
                            key = invite_key
                            snapshot = self._snapshot_for_instance(key)
                            instance_source = "call_invite_event"
                            logger.info(
                                "[voice-call] 通过来电附带的空消息事件确认被叫实例：%s",
                                key,
                            )
                    if not key:
                        logger.warning(
                            "[voice-call] 来电窗口「%s」对应多个机器人实例，"
                            "无法确认被叫的是哪一个；已跳过自动监听。"
                            "请在对应机器人私聊中使用 /voicecall listen 明确指定实例。",
                            window.title,
                        )
                        continue
                    self._ensure_instance(key, snapshot)
                    logger.info(
                        "[voice-call] 来电对象：%s（qq=%s, relation=%s, source=%s）；"
                        "实例=%s（匹配来源=%s）",
                        peer.display_name or peer.qq or "未知",
                        peer.qq or "(空)",
                        peer.relation,
                        peer.source,
                        key,
                        instance_source,
                    )
                    async with self._lock:
                        if self.session is not None and not self.session.closed:
                            break
                        try:
                            await self._new_session(
                                reason="incoming",
                                hwnd=window.hwnd,
                                instance_key=key,
                                snapshot=snapshot,
                                peer=peer,
                            )
                        except Exception as exc:
                            logger.warning(
                                "[voice-call] 接听来电前启动音频会话失败：%s", exc
                            )
                            break
                        logger.info(
                            "[voice-call] 检测到允许的来电（%s / %s），已启动音频会话",
                            peer.display_name or peer.qq or "未知",
                            peer.relation,
                        )
                        if self.auto_answer:
                            answer = await asyncio.to_thread(
                                qq_windows.answer_call,
                                window.hwnd,
                                self.answer_button_names,
                            )
                            if answer.get("clicked"):
                                logger.info(
                                    "[voice-call] 已自动点击接听：%s；"
                                    "等待窗口确认接通后开始聆听",
                                    answer.get("button", ""),
                                )
                            else:
                                logger.warning(
                                    "[voice-call] 自动接听失败：%s",
                                    answer.get("message", "未知原因"),
                                )
                    if self.session is not None:
                        break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.exception("[voice-call] 通话窗口监视循环异常：%s", exc)
                await asyncio.sleep(min(5.0, self.poll_seconds * 2))
