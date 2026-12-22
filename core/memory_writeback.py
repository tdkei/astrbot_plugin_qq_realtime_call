"""Asynchronous write-back of completed call turns to history and memory."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import inspect
import json
from astrbot.api import logger
from collections import OrderedDict
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from .call_context import OwnerEventSnapshot
from .config_utils import as_bool, cfg_get
from .defaults import DEFAULT_ERROR_REPLY
from .memory_hooks import (
    build_synthetic_event,
    is_memory_plugin_metadata,
)
from .peer import PeerIdentity
from .text_utils import clean_for_speech, is_meaningful_transcript



@dataclass(frozen=True)
class TurnRecord:
    turn_id: str
    timestamp: float = 0.0
    user_text: str = ""
    assistant_text: str = ""
    spoken_text: str = ""
    completed: bool = False
    interrupted: bool = False
    error: bool = False
    memory_context: dict[str, Any] | None = None
    memory_event: Any | None = None

    @classmethod
    def from_payload(cls, value: Any) -> "TurnRecord":
        payload = value if isinstance(value, dict) else {}
        raw_memory_context = payload.get("memory_context")
        return cls(
            turn_id=str(payload.get("turn_id") or ""),
            timestamp=float(payload.get("timestamp") or 0.0),
            user_text=str(payload.get("user_text") or "").strip(),
            assistant_text=str(payload.get("assistant_text") or "").strip(),
            spoken_text=str(payload.get("spoken_text") or "").strip(),
            completed=bool(payload.get("completed")),
            interrupted=bool(payload.get("interrupted")),
            error=bool(payload.get("error")),
            memory_context=(
                dict(raw_memory_context)
                if isinstance(raw_memory_context, dict)
                else None
            ),
            memory_event=payload.get("memory_event"),
        )


@dataclass
class _PendingCall:
    call_id: str
    records: list[TurnRecord] = field(default_factory=list)
    snapshot: OwnerEventSnapshot | None = None
    peer: PeerIdentity | None = None
    instance_key: str = ""
    profile_id: str = ""
    persona_name: str = ""


@dataclass
class _ReflectionInput:
    session_id: str
    memory_scope: str
    persona_name: str
    latest_user_text: str
    latest_assistant_text: str
    secretary_decision: dict[str, Any] = field(default_factory=dict)
    chat_records: list[dict[str, Any]] = field(default_factory=list)
    memory_context: dict[str, Any] = field(default_factory=dict)


def filter_turn_record(
    outcome: Any,
    *,
    error_reply: str = "",
    record_to_memory: bool = True,
) -> tuple[TurnRecord | None, str]:
    """Return a record when a turn is safe to persist, else a skip reason."""

    record = outcome if isinstance(outcome, TurnRecord) else TurnRecord.from_payload(outcome)
    if not record_to_memory:
        return None, "disabled"
    if not record.turn_id:
        return None, "missing_turn_id"
    if record.error:
        return None, "error"
    if record.interrupted or not record.completed:
        return None, "interrupted"
    if not record.user_text or not record.assistant_text:
        return None, "empty"
    if not is_meaningful_transcript(record.user_text):
        return None, "noise"
    expected_error = clean_for_speech(str(error_reply or "")).strip()
    if expected_error and record.assistant_text.strip() == expected_error:
        return None, "error_reply"
    return record, ""


class MemoryWritebackService:
    """Fire-and-forget conversation + memory-plugin writer for completed turns."""

    def __init__(self, context: Any, config: Any) -> None:
        self.context = context
        self.config = config
        self._recorded: "OrderedDict[str, None]" = OrderedDict()
        self._max_dedupe = 2000
        self._tasks: set[asyncio.Task] = set()
        self._pending_calls: dict[str, _PendingCall] = {}
        self.last_error = ""

    @property
    def enabled(self) -> bool:
        return as_bool(
            cfg_get(self.config, "conversation.record_to_memory", True), True
        )

    @property
    def source_tag(self) -> str:
        return (
            str(
                cfg_get(self.config, "conversation.memory_source_tag", "voice_call")
                or "voice_call"
            ).strip()
            or "voice_call"
        )

    @property
    def error_reply(self) -> str:
        return str(
            cfg_get(self.config, "conversation.error_reply", DEFAULT_ERROR_REPLY)
            or DEFAULT_ERROR_REPLY
        )

    def _remember_turn_id(self, turn_id: str) -> bool:
        if not turn_id or turn_id in self._recorded:
            return False
        self._recorded[turn_id] = None
        while len(self._recorded) > self._max_dedupe:
            self._recorded.popitem(last=False)
        return True

    def schedule_turn(
        self,
        outcome: Any,
        *,
        snapshot: OwnerEventSnapshot | None,
        peer: PeerIdentity | None,
        instance_key: str,
        profile_id: str = "",
        persona_name: str = "",
        call_id: str = "",
    ) -> bool:
        """Record one completed turn and queue its conversation-history write.

        Memory-plugin writes are deferred until :meth:`flush_call` receives the
        call-end signal, so the memory plugin can reflect on the whole call.
        """

        record, reason = filter_turn_record(
            outcome,
            error_reply=self.error_reply,
            record_to_memory=self.enabled,
        )
        if record is None:
            logger.debug("[voice-call] 跳过记忆回写：%s", reason)
            return False
        if snapshot is None or not snapshot.umo:
            logger.warning("[voice-call] 缺少主人私聊事件快照，无法回写记忆")
            return False
        if not self._remember_turn_id(record.turn_id):
            logger.debug(
                "[voice-call] 跳过重复的通话回合回写：%s", record.turn_id
            )
            return False
        pending_key = str(call_id or instance_key or "default").strip()
        pending = self._pending_calls.get(pending_key)
        if pending is None:
            pending = _PendingCall(call_id=pending_key)
            self._pending_calls[pending_key] = pending
        try:
            task = asyncio.create_task(
                self._write_turn(
                    record,
                    snapshot=snapshot,
                    peer=peer or PeerIdentity(),
                    instance_key=instance_key,
                    profile_id=profile_id,
                    persona_name=persona_name,
                ),
                name=f"voice-call-history-{record.turn_id[:8]}",
            )
        except RuntimeError:
            logger.warning("[voice-call] 无法创建会话历史回写任务")
            self._recorded.pop(record.turn_id, None)
            if not pending.records:
                self._pending_calls.pop(pending_key, None)
            return False
        pending.records.append(record)
        pending.snapshot = snapshot
        pending.peer = peer or PeerIdentity()
        pending.instance_key = instance_key
        pending.profile_id = profile_id
        pending.persona_name = persona_name
        self._tasks.add(task)
        task.add_done_callback(self._on_task_done)
        logger.info(
            "[voice-call] 已记录通话回合，待通话结束后整体反思：turn=%s call=%s "
            "instance=%s source=%s",
            record.turn_id,
            pending_key,
            instance_key or "(空)",
            self.source_tag,
        )
        return True

    def flush_call(self, call_id: str, *, reason: str = "") -> bool:
        """Submit the whole call transcript for one memory-plugin reflection."""

        key = str(call_id or "").strip()
        pending = self._pending_calls.pop(key, None) if key else None
        if pending is None or not pending.records:
            return False
        if pending.snapshot is None or not pending.snapshot.umo:
            logger.warning("[voice-call] 缺少主人会话快照，无法整体反思本轮通话")
            return False
        try:
            task = asyncio.create_task(
                self._write_call_reflection(pending, reason=reason),
                name=f"voice-call-reflection-{key[:8]}",
            )
        except RuntimeError:
            logger.warning("[voice-call] 无法创建整通对话反思任务")
            self._pending_calls[key] = pending
            return False
        self._tasks.add(task)
        task.add_done_callback(self._on_task_done)
        logger.info(
            "[voice-call] 通话结束，已安排整通对话记忆反思：call=%s turns=%d "
            "instance=%s reason=%s source=%s",
            key,
            len(pending.records),
            pending.instance_key or "(空)",
            reason or "requested",
            self.source_tag,
        )
        return True

    def flush_all_calls(self, *, reason: str = "plugin_shutdown") -> int:
        count = 0
        for key in list(self._pending_calls):
            if self.flush_call(key, reason=reason):
                count += 1
        return count

    def _on_task_done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        try:
            exc = task.exception()
        except Exception:
            exc = None
        if exc is not None:
            self.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("[voice-call] 记忆回写任务异常：%s", exc)

    async def drain(self, timeout: float = 5.0) -> None:
        pending = [task for task in self._tasks if not task.done()]
        if not pending:
            return
        done, still_pending = await asyncio.wait(pending, timeout=timeout)
        for task in still_pending:
            task.cancel()
        if still_pending:
            await asyncio.gather(*still_pending, return_exceptions=True)
        for task in done:
            try:
                task.result()
            except (asyncio.CancelledError, Exception):
                pass

    # --------------------------------------------------------------- conversation
    async def _write_conversation_history(
        self,
        record: TurnRecord,
        *,
        snapshot: OwnerEventSnapshot,
        peer: PeerIdentity,
        instance_key: str,
        profile_id: str,
    ) -> bool:
        cm = getattr(self.context, "conversation_manager", None) or getattr(
            self.context, "conversations", None
        )
        if cm is None:
            logger.debug("[voice-call] AstrBot conversation_manager 不可用，跳过会话历史回写")
            return False
        umo = snapshot.umo
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                cid = await cm.get_curr_conversation_id(umo)
                if not cid:
                    cid = await cm.new_conversation(
                        umo, platform_id=snapshot.platform_id or None
                    )
                await cm.add_message_pair(
                    cid,
                    {"role": "user", "content": record.user_text},
                    {"role": "assistant", "content": record.assistant_text},
                )
                try:
                    append_event = getattr(cm, "append_plugin_event", None)
                    if callable(append_event):
                        await append_event(
                            "astrbot_plugin_qq_realtime_call.voice_call_turn",
                            {
                                "turn_id": record.turn_id,
                                "memory_source_tag": self.source_tag,
                                "instance_key": instance_key,
                                "profile_id": profile_id,
                                "peer": peer.to_dict(),
                                "user_text": record.user_text,
                                "assistant_text": record.assistant_text,
                            },
                            cid=cid,
                            event_id=f"voice-call-{record.turn_id}",
                        )
                except Exception as exc:
                    logger.warning(
                        "[voice-call] 写入通话来源标记失败（会话历史已写入）：%s",
                        exc,
                    )
                return True
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "[voice-call] 写入 AstrBot 会话历史失败（第 %d 次）：%s",
                    attempt + 1,
                    exc,
                )
                if attempt == 0:
                    await asyncio.sleep(0.15)
        if last_error is not None:
            self.last_error = f"conversation: {last_error}"
        return False

    # -------------------------------------------------------------- memory plugins
    def _discover_memory_stars(self) -> list[Any]:
        getter = getattr(self.context, "get_all_stars", None)
        stars: list[Any] = []
        if callable(getter):
            try:
                stars = list(getter() or [])
            except Exception as exc:
                logger.debug("[voice-call] 读取插件列表失败：%s", exc)
        if not stars:
            try:
                from astrbot.core.star.star import star_map

                seen: set[int] = set()
                for meta in star_map.values():
                    if id(meta) in seen:
                        continue
                    seen.add(id(meta))
                    stars.append(meta)
            except Exception as exc:
                logger.debug("[voice-call] 无法读取 AstrBot star_map：%s", exc)
        result: list[Any] = []
        seen_names: set[str] = set()
        for meta in stars:
            if not getattr(meta, "activated", True):
                continue
            if not is_memory_plugin_metadata(meta):
                continue
            name = str(getattr(meta, "name", "") or "")
            if not name or name in seen_names:
                continue
            seen_names.add(name)
            result.append(meta)
        return result

    @staticmethod
    async def _maybe_await(value: Any) -> Any:
        if inspect.isawaitable(value):
            return await value
        return value

    @staticmethod
    def _merge_recalled_memories(records: list[TurnRecord]) -> list[dict[str, Any]]:
        """Union the long-term memories injected during the call, by id."""

        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for record in records:
            context = record.memory_context
            if not isinstance(context, dict):
                continue
            memories = context.get("raw_memories")
            if not isinstance(memories, list):
                continue
            for memory in memories:
                if not isinstance(memory, dict):
                    continue
                key = str(memory.get("id") or "").strip()
                if not key:
                    key = "fingerprint:" + json.dumps(
                        memory, ensure_ascii=False, sort_keys=True, default=str
                    )
                if key in seen:
                    continue
                seen.add(key)
                merged.append(memory)
        return merged

    @staticmethod
    def _reflection_turn_payloads(pending: _PendingCall) -> list[dict[str, Any]]:
        snapshot = pending.snapshot
        if snapshot is None:
            return []
        sender_id = snapshot.sender_id or snapshot.session_id
        sender_name = snapshot.sender_name or sender_id
        return [
            {
                "session_id": snapshot.umo,
                "timestamp": float(record.timestamp or 0.0),
                "req": SimpleNamespace(prompt=record.user_text),
                "resp": record.assistant_text,
                "sender_id": sender_id,
                "sender_name": sender_name,
                "chat_id": snapshot.umo,
                "sender_role": "",
                "source": "native",
            }
            for record in pending.records
        ]

    @staticmethod
    def _fallback_call_transcript(
        pending: _PendingCall, persona_name: str
    ) -> str:
        snapshot = pending.snapshot
        if snapshot is None:
            return ""
        sender = snapshot.sender_name or snapshot.sender_id or snapshot.session_id
        assistant = persona_name or "助理"
        lines: list[str] = []
        for record in pending.records:
            lines.append(f"[{sender}]: {record.user_text}")
            lines.append(f"[助理: {assistant}]: {record.assistant_text}")
        return "\n".join(lines)

    def _format_call_transcript(
        self, deepmind: Any, pending: _PendingCall, persona_name: str
    ) -> str:
        """Prefer the memory plugin's own transcript formatting when available."""

        turns = self._reflection_turn_payloads(pending)
        builder = getattr(deepmind, "_turns_to_chat_records", None)
        formatter = getattr(
            getattr(deepmind, "prompt_builder", None), "format_chat_records", None
        )
        if callable(builder) and callable(formatter):
            try:
                records = builder(turns, persona_name)
                formatted = formatter(records)
                if isinstance(formatted, (tuple, list)):
                    text = formatted[0] if formatted else ""
                else:
                    text = formatted
                if str(text or "").strip():
                    return str(text).strip()
            except Exception as exc:
                logger.debug(
                    "[voice-call] 记忆插件格式化整通对话失败，使用兜底格式：%s",
                    exc,
                )
        return self._fallback_call_transcript(pending, persona_name)

    async def _try_reflect_call_with_plugin(
        self, star: Any, pending: _PendingCall
    ) -> str | None:
        """Ask a DeepMind-style memory plugin to reflect on the whole call."""

        snapshot = pending.snapshot
        if snapshot is None or not snapshot.umo or not pending.records:
            return None
        star_cls = getattr(star, "star_cls", None)
        plugin_context = getattr(star_cls, "plugin_context", None)
        get_component = getattr(plugin_context, "get_component", None)
        if not callable(get_component):
            return None
        try:
            deepmind = get_component("deepmind")
        except Exception:
            return None
        reflect = getattr(deepmind, "_execute_async_analysis_task", None)
        if not callable(reflect):
            return None

        last = pending.records[-1]
        persona_name = pending.persona_name or ""
        memory_scope = "public"
        event = build_synthetic_event(self.context, snapshot, last.user_text)
        if event is not None:
            try:
                get_persona = getattr(
                    plugin_context, "get_event_persona_name", None
                )
                if callable(get_persona):
                    value = await self._maybe_await(get_persona(event))
                    if str(value or "").strip():
                        persona_name = str(value).strip()
            except Exception as exc:
                logger.debug("[voice-call] 反思解析会话人格失败：%s", exc)
            try:
                resolve_scope = getattr(
                    plugin_context, "resolve_memory_scope_from_event", None
                )
                if callable(resolve_scope):
                    value = await self._maybe_await(resolve_scope(event))
                    if str(value or "").strip():
                        memory_scope = str(value).strip()
            except Exception as exc:
                logger.debug("[voice-call] 反思解析记忆 scope 失败：%s", exc)
        if memory_scope == "public":
            try:
                resolve_scope_sync = getattr(
                    plugin_context, "resolve_memory_scope", None
                )
                if callable(resolve_scope_sync):
                    value = resolve_scope_sync(
                        snapshot.umo, persona_name=persona_name
                    )
                    value = await self._maybe_await(value)
                    if str(value or "").strip():
                        memory_scope = str(value).strip()
            except Exception as exc:
                logger.debug("[voice-call] 反思解析记忆 scope 失败：%s", exc)

        transcript = self._format_call_transcript(
            deepmind, pending, persona_name
        )
        if not transcript.strip():
            logger.warning("[voice-call] 整通对话内容为空，跳过记忆反思")
            return None
        memory_context = (
            dict(last.memory_context)
            if isinstance(last.memory_context, dict)
            else {}
        )
        memory_context.setdefault("session_id", snapshot.umo)
        if not isinstance(memory_context.get("memory_id_mapping"), dict):
            memory_context["memory_id_mapping"] = {}
        memories = self._merge_recalled_memories(pending.records)
        reflection_input = _ReflectionInput(
            session_id=snapshot.umo,
            memory_scope=memory_scope,
            persona_name=persona_name,
            latest_user_text=last.user_text,
            latest_assistant_text=last.assistant_text,
            memory_context=memory_context,
        )
        try:
            result = await self._maybe_await(
                reflect(
                    reflection_input,
                    historical_chat_text_override=transcript,
                    raw_memories_override=memories,
                )
            )
        except Exception as exc:
            logger.warning(
                "[voice-call] 记忆插件 %s 的整通对话反思失败：%s",
                getattr(star, "name", "?"),
                exc,
            )
            return None
        if not result:
            logger.warning(
                "[voice-call] 记忆插件 %s 的整通对话反思未成功完成，跳过本次记忆写入",
                getattr(star, "name", "?"),
            )
            return None
        logger.info(
            "[voice-call] 已由记忆插件反思整通对话并写入：%s（turns=%d）",
            getattr(star, "name", "?"),
            len(pending.records),
        )
        return str(getattr(star, "name", "") or "memory")

    def _event_for_reflection(
        self, pending: _PendingCall, record: TurnRecord
    ) -> Any | None:
        event = getattr(record, "memory_event", None)
        if event is not None:
            return event
        if pending.snapshot is None:
            return None
        return build_synthetic_event(self.context, pending.snapshot, record.user_text)

    @staticmethod
    def _utc_iso(timestamp: float) -> str:
        try:
            value = float(timestamp or 0.0)
            if value <= 0:
                return ""
            return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()
        except (TypeError, ValueError, OSError, OverflowError):
            return ""

    async def _reflect_with_livingmemory(
        self, star: Any, pending: _PendingCall
    ) -> str | None:
        """Archive the call through LivingMemory and force its manual summary."""

        name = str(getattr(star, "name", "") or "astrbot_plugin_livingmemory")
        plugin = getattr(star, "star_cls", None)
        if plugin is None:
            return None
        ensure_ready = getattr(plugin, "_ensure_plugin_ready", None)
        if callable(ensure_ready):
            try:
                ready, message = await self._maybe_await(ensure_ready(wait=False))
            except Exception as exc:
                logger.debug("[voice-call] LivingMemory 就绪检查失败：%s", exc)
                return None
            if not ready:
                logger.debug("[voice-call] LivingMemory 尚未就绪：%s", message)
                return None
        event_handler = getattr(plugin, "event_handler", None)
        conversation_manager = getattr(
            event_handler, "conversation_manager", None
        )
        if conversation_manager is None:
            return None
        last_event = None
        for record in pending.records:
            event = self._event_for_reflection(pending, record)
            if event is None:
                continue
            last_event = event
            if not getattr(event, "_lm_stored_user_content", None):
                await self._maybe_await(
                    conversation_manager.add_message_from_event(
                        event=event, role="user", content=record.user_text
                    )
                )
            await self._maybe_await(
                conversation_manager.add_message_from_event(
                    event=event, role="assistant", content=record.assistant_text
                )
            )
        if last_event is None:
            return None

        # Consume the plugin's own admin summarize command so it performs its
        # normal quality gate, dedupe, importance grading and memory indexing.
        run_command = getattr(plugin, "_run_command", None)
        if callable(run_command):
            messages = run_command(last_event, "handle_summarize", write=True)
            async for _item in messages:
                pass
        else:
            command_handler = getattr(plugin, "command_handler", None)
            summarize = getattr(command_handler, "handle_summarize", None)
            if not callable(summarize):
                return None
            messages = summarize(last_event)
            async for _item in messages:
                pass
        logger.info(
            "[voice-call] 已由 LivingMemory 整通反思写入：%s（turns=%d）",
            name,
            len(pending.records),
        )
        return name

    async def _reflect_with_memory_companion(
        self, star: Any, pending: _PendingCall
    ) -> str | None:
        """Feed the call into Memory Companion's timeline and force its summary."""

        name = str(
            getattr(star, "name", "") or "astrbot_plugin_memory_companion"
        )
        plugin = getattr(star, "star_cls", None)
        service = getattr(plugin, "service", None)
        if service is None:
            return None
        initialize = getattr(service, "initialize_database", None)
        if callable(initialize):
            try:
                if await self._maybe_await(initialize()) is False:
                    return None
            except Exception as exc:
                logger.debug("[voice-call] Memory Companion 数据库初始化失败：%s", exc)
                return None
        record_visible_turn = getattr(service, "record_visible_turn", None)
        if not callable(record_visible_turn):
            bridge = getattr(plugin, "memory_companion", None)
            record_visible_turn = getattr(bridge, "record_visible_turn", None)
        identity = getattr(service, "identity", None)
        resolve_event_context = getattr(identity, "resolve_event_context", None)
        if not callable(record_visible_turn) or not callable(resolve_event_context):
            return None

        last_context = None
        for record in pending.records:
            event = self._event_for_reflection(pending, record)
            if event is None:
                continue
            context = await self._maybe_await(resolve_event_context(event))
            if context is None:
                continue
            last_context = context
            message_obj = getattr(event, "message_obj", None)
            message_id = (
                str(getattr(context, "message_id", "") or "")
                or str(getattr(message_obj, "message_id", "") or "")
                or record.turn_id
            )
            common = {
                "scope": str(getattr(context, "scope", "") or "private"),
                "session_id": str(
                    getattr(context, "session_id", "")
                    or getattr(pending.snapshot, "umo", "")
                ),
                "platform": str(getattr(context, "platform", "") or ""),
                "user_id": str(getattr(context, "user_id", "") or ""),
                "user_name": str(getattr(context, "user_name", "") or ""),
                "group_id": str(getattr(context, "group_id", "") or ""),
                "message_id": message_id,
                "source": self.source_tag,
                "metadata": {
                    "bot_id": str(getattr(context, "bot_id", "") or ""),
                    "owner_bot_id": str(getattr(context, "bot_id", "") or ""),
                    "persona_id": str(getattr(context, "persona_id", "") or ""),
                    "platform": str(getattr(context, "platform", "") or ""),
                    "voice_call_id": pending.call_id,
                    "turn_id": record.turn_id,
                },
                "occurred_at": self._utc_iso(record.timestamp),
            }
            # record_visible_turn deduplicates user rows already captured by
            # the prompt-time hook by (event_type, session, subject, message_id).
            await self._maybe_await(
                record_visible_turn(
                    role="user", content=record.user_text, **common
                )
            )
            await self._maybe_await(
                record_visible_turn(
                    role="assistant",
                    content=record.assistant_text,
                    **{**common, "user_name": ""},
                )
            )
        if last_context is None:
            return None

        # This is the same call used by the plugin's /mcomp summarize command:
        # bypass automatic thresholds and let its summarizer reflect immediately.
        summarize = getattr(service, "maybe_summarize_session", None)
        memory_id = ""
        if callable(summarize):
            memory_id = await self._maybe_await(
                summarize(last_context, force=True)
            )
        else:
            last_event = self._event_for_reflection(
                pending, pending.records[-1]
            )
            commands = getattr(plugin, "commands", None)
            summarize_command = getattr(commands, "summarize", None)
            if last_event is None or not callable(summarize_command):
                return None
            memory_id = await self._maybe_await(summarize_command(last_event))
        logger.info(
            "[voice-call] 已由 Memory Companion 整通反思写入：%s"
            "（turns=%d memory=%s）",
            name,
            len(pending.records),
            memory_id or "(无新记忆)",
        )
        return name

    async def _reflect_with_memory_plugin(
        self, star: Any, pending: _PendingCall
    ) -> str | None:
        plugin_name = str(getattr(star, "name", "") or "").strip().lower()
        if plugin_name == "astrbot_plugin_livingmemory":
            return await self._reflect_with_livingmemory(star, pending)
        if plugin_name == "astrbot_plugin_memory_companion":
            return await self._reflect_with_memory_companion(star, pending)
        return await self._try_reflect_call_with_plugin(star, pending)

    async def _write_call_reflection(
        self, pending: _PendingCall, *, reason: str = ""
    ) -> None:
        memory_used: list[str] = []
        for star in self._discover_memory_stars():
            try:
                name = await self._reflect_with_memory_plugin(star, pending)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = f"memory: {exc}"
                logger.warning(
                    "[voice-call] 记忆插件 %s 的整通对话反思失败（不影响通话）：%s",
                    getattr(star, "name", "?"),
                    exc,
                )
                continue
            if name and name not in memory_used:
                memory_used.append(name)
        logger.info(
            "[voice-call] 整通对话记忆反思完成：call=%s turns=%d plugins=%s "
            "source=%s reason=%s",
            pending.call_id,
            len(pending.records),
            "、".join(memory_used) or "none",
            self.source_tag,
            reason or "requested",
        )

    async def _write_turn(
        self,
        record: TurnRecord,
        *,
        snapshot: OwnerEventSnapshot,
        peer: PeerIdentity,
        instance_key: str,
        profile_id: str,
        persona_name: str,
    ) -> None:
        history_ok = False
        try:
            history_ok = await self._write_conversation_history(
                record,
                snapshot=snapshot,
                peer=peer,
                instance_key=instance_key,
                profile_id=profile_id,
            )
        except Exception as exc:
            logger.warning("[voice-call] 会话历史回写异常：%s", exc)

        logger.info(
            "[voice-call] 通话会话历史回写完成：turn=%s history=%s",
            record.turn_id,
            "ok" if history_ok else "skipped/failed",
        )
