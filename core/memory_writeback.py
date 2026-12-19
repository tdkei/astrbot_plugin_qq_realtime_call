"""Asynchronous write-back of completed call turns to history and memory."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from .call_context import OwnerEventSnapshot
from .config_utils import as_bool, cfg_get
from .defaults import DEFAULT_ERROR_REPLY
from .memory_hooks import (
    build_synthetic_event,
    call_memory_handler,
    discover_memory_handlers,
    is_memory_plugin_metadata,
)
from .peer import PeerIdentity
from .text_utils import clean_for_speech, is_meaningful_transcript

logger = logging.getLogger(__name__)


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

    @classmethod
    def from_payload(cls, value: Any) -> "TurnRecord":
        payload = value if isinstance(value, dict) else {}
        return cls(
            turn_id=str(payload.get("turn_id") or ""),
            timestamp=float(payload.get("timestamp") or 0.0),
            user_text=str(payload.get("user_text") or "").strip(),
            assistant_text=str(payload.get("assistant_text") or "").strip(),
            spoken_text=str(payload.get("spoken_text") or "").strip(),
            completed=bool(payload.get("completed")),
            interrupted=bool(payload.get("interrupted")),
            error=bool(payload.get("error")),
        )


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
    ) -> bool:
        """Queue a background write for one completed turn."""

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
                name=f"voice-call-memory-{record.turn_id[:8]}",
            )
        except RuntimeError:
            logger.warning("[voice-call] 无法创建记忆回写任务")
            self._recorded.pop(record.turn_id, None)
            return False
        self._tasks.add(task)
        task.add_done_callback(self._on_task_done)
        logger.info(
            "[voice-call] 已安排回写通话回合：turn=%s instance=%s source=%s",
            record.turn_id,
            instance_key or "(空)",
            self.source_tag,
        )
        return True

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

    async def _try_explicit_memory(
        self,
        star: Any,
        event: Any,
        *,
        record: TurnRecord,
        peer: PeerIdentity,
        instance_key: str,
        profile_id: str,
    ) -> str | None:
        """Use a discovered memory plugin's explicit remember API if present."""

        cls = getattr(star, "star_cls", None)
        if cls is None:
            return None
        plugin_context = getattr(cls, "plugin_context", None)
        runtime = getattr(cls, "memory_runtime", None)
        get_component = getattr(plugin_context, "get_component", None)
        if runtime is None and callable(get_component):
            try:
                runtime = get_component("memory_runtime")
            except Exception:
                runtime = None
        remember = getattr(runtime, "remember", None) if runtime is not None else None
        if not callable(remember):
            return None
        try:
            parameters = inspect.signature(remember).parameters
            required = {"memory_type", "judgment", "reasoning", "tags"}
            if not required.issubset(parameters):
                return None
        except (TypeError, ValueError):
            return None

        scope = "public"
        resolve_scope = getattr(
            plugin_context, "resolve_memory_scope_from_event", None
        )
        if callable(resolve_scope):
            try:
                resolved = await self._maybe_await(resolve_scope(event))
                if isinstance(resolved, str) and resolved.strip():
                    scope = resolved.strip()
            except Exception as exc:
                logger.debug("[voice-call] 解析记忆 scope 失败，使用 public：%s", exc)

        display_name = peer.display_name or peer.qq or "未知"
        tag = self.source_tag
        judgment = (
            f"[{tag}] 好友：{record.user_text}\n助手：{record.assistant_text}"
        )
        reasoning = (
            f"来自 QQ 实时语音通话（来源标识：{tag}；实例：{instance_key or '未知'}；"
            f"profile：{profile_id or 'global'}；对端：{display_name} / {peer.relation}）。"
            "由 astrbot_plugin_qq_realtime_call 在每轮通话结束后写入。"
        )
        tags = [tag, "语音通话"]
        kwargs: dict[str, Any] = {}
        if "memory_scope" in parameters:
            kwargs["memory_scope"] = scope
        try:
            await self._maybe_await(
                remember(
                    memory_type="event",
                    judgment=judgment,
                    reasoning=reasoning,
                    tags=tags,
                    **kwargs,
                )
            )
        except Exception as exc:
            logger.warning(
                "[voice-call] 记忆插件 %s 的显式 remember 失败，将回退钩子：%s",
                getattr(star, "name", "?"),
                exc,
            )
            return None
        logger.info(
            "[voice-call] 已通过显式 remember 写入记忆插件 %s（来源=%s，turn=%s）",
            getattr(star, "name", "?"),
            tag,
            record.turn_id,
        )
        return str(getattr(star, "name", "") or "")

    async def _run_memory_hooks(
        self,
        event: Any,
        *,
        record: TurnRecord,
        skip_plugin_names: set[str],
    ) -> list[str]:
        """Fallback: dispatch memory plugins' on_agent_done / after sent hooks."""

        try:
            from astrbot.core.agent.message import Message
            from astrbot.core.agent.run_context import ContextWrapper
            from astrbot.core.astr_agent_runtime.context import AstrAgentContext
            from astrbot.core.provider.entities import LLMResponse, ProviderRequest
            from astrbot.core.star.star import star_map
            from astrbot.core.star.star_handler import EventType
        except Exception as exc:
            logger.warning("[voice-call] 缺少记忆钩子依赖，跳过钩子回写：%s", exc)
            return []

        try:
            request = ProviderRequest(
                prompt=(
                    f"[memory_source_tag={self.source_tag}]\n"
                    f"{record.user_text}"
                ),
                session_id=str(getattr(event, "unified_msg_origin", "") or ""),
                contexts=[],
            )
            event.set_extra("provider_request", request)
            event.set_extra("memory_source_tag", self.source_tag)
            event.set_extra("voice_call_turn_id", record.turn_id)
            run_context = ContextWrapper(
                context=AstrAgentContext(context=self.context, event=event),
                messages=[Message(role="assistant", content=record.assistant_text)],
            )
            response = LLMResponse(
                role="assistant",
                completion_text=record.assistant_text,
            )
        except Exception as exc:
            logger.warning("[voice-call] 构造记忆钩子参数失败：%s", exc)
            return []

        used: list[str] = []
        for hook_type, args in (
            (EventType.OnAgentDoneEvent, (run_context, response)),
            (EventType.OnAfterMessageSentEvent, ()),
        ):
            try:
                handlers = discover_memory_handlers(hook_type)
            except Exception as exc:
                logger.warning("[voice-call] 无法发现记忆钩子 %s：%s", hook_type, exc)
                continue
            for handler in handlers:
                metadata = star_map.get(handler.handler_module_path)
                plugin_name = str(getattr(metadata, "name", "") or "")
                if plugin_name in skip_plugin_names:
                    continue
                try:
                    await call_memory_handler(handler, event, *args)
                    if plugin_name and plugin_name not in used:
                        used.append(plugin_name)
                except Exception as exc:
                    logger.warning(
                        "[voice-call] 记忆钩子 %s.%s 失败，已跳过：%s",
                        plugin_name or handler.handler_module_path,
                        handler.handler_name,
                        exc,
                    )
        return used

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

        memory_used: list[str] = []
        try:
            event = build_synthetic_event(self.context, snapshot, record.user_text)
            if event is None:
                logger.warning("[voice-call] 无法构造记忆回写事件，已跳过记忆写入")
            else:
                explicit_names: set[str] = set()
                for star in self._discover_memory_stars():
                    name = await self._try_explicit_memory(
                        star,
                        event,
                        record=record,
                        peer=peer,
                        instance_key=instance_key,
                        profile_id=profile_id,
                    )
                    if name:
                        explicit_names.add(name)
                        memory_used.append(name)
                hook_names = await self._run_memory_hooks(
                    event,
                    record=record,
                    skip_plugin_names=explicit_names,
                )
                for name in hook_names:
                    if name not in memory_used:
                        memory_used.append(name)
        except Exception as exc:
            self.last_error = f"memory: {exc}"
            logger.warning("[voice-call] 写入记忆插件失败（不影响通话）：%s", exc)

        logger.info(
            "[voice-call] 通话回合回写完成：turn=%s history=%s memory_plugins=%s source=%s",
            record.turn_id,
            "ok" if history_ok else "skipped/failed",
            "、".join(memory_used) or "none",
            self.source_tag,
        )
