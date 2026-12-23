"""Streaming STT -> LLM -> TTS pipeline for one active call."""

from __future__ import annotations

import asyncio
from astrbot.api import logger
import json
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .audio_io import write_wav_int16
from .config_utils import as_bool, as_float, as_int, cfg_get
from .conversation import TurnHistory
from .defaults import (
    DEFAULT_ERROR_REPLY,
    DEFAULT_SYSTEM_PROMPT,
    HANGUP_FAREWELL_REQUEST,
    HANGUP_FAREWELL_SYSTEM_PROMPT,
)
from .emotion import (
    EmotionRegistry,
    EmotionTracker,
    strip_emotion_tags,
)
from .llm_stream import iter_llm_text
from .llm_tools import HANGUP_TOOL_NAME
from .text_utils import (
    clean_for_speech,
    clean_transcript,
    is_meaningful_transcript,
    split_speech_segments,
    truncate_for_speech,
)
from .vad import Utterance
from .whisper_guard import ensure_local_whisper_serialized


TSpeaker = Callable[[str, "threading.Event | None"], Awaitable[bool]]


@dataclass
class PipelineSettings:
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    error_reply: str = DEFAULT_ERROR_REPLY
    soft_split_chars: int = 24
    hard_split_chars: int = 120
    max_reply_chars: int = 400
    stt_timeout_seconds: float = 90.0
    tts_timeout_seconds: float = 120.0
    log_transcripts: bool = True
    max_history_messages: int = 16
    max_history_chars: int = 6000

    @classmethod
    def from_config(cls, config: Any) -> "PipelineSettings":
        return cls(
            system_prompt=str(
                cfg_get(config, "conversation.system_prompt", DEFAULT_SYSTEM_PROMPT)
                or DEFAULT_SYSTEM_PROMPT
            ).strip(),
            error_reply=str(
                cfg_get(config, "conversation.error_reply", DEFAULT_ERROR_REPLY)
                or DEFAULT_ERROR_REPLY
            ).strip(),
            soft_split_chars=as_int(
                cfg_get(config, "conversation.soft_split_chars", 24),
                24,
                minimum=8,
                maximum=120,
            ),
            hard_split_chars=as_int(
                cfg_get(config, "conversation.hard_split_chars", 120),
                120,
                minimum=20,
                maximum=400,
            ),
            max_reply_chars=as_int(
                cfg_get(config, "conversation.max_reply_chars", 400),
                400,
                minimum=80,
                maximum=2000,
            ),
            stt_timeout_seconds=as_float(
                cfg_get(config, "conversation.stt_timeout_seconds", 90),
                90.0,
                minimum=5.0,
                maximum=600.0,
            ),
            tts_timeout_seconds=as_float(
                cfg_get(config, "conversation.tts_timeout_seconds", 120),
                120.0,
                minimum=5.0,
                maximum=600.0,
            ),
            log_transcripts=as_bool(
                cfg_get(config, "conversation.log_transcripts", True),
                True,
            ),
            max_history_messages=as_int(
                cfg_get(config, "conversation.max_history_messages", 16),
                16,
                minimum=2,
                maximum=100,
            ),
            max_history_chars=as_int(
                cfg_get(config, "conversation.max_history_chars", 6000),
                6000,
                minimum=400,
                maximum=50000,
            ),
        )


class CallPipeline:
    """Run one turn of a live call.

    Each turn writes the utterance to a temporary WAV, calls the configured
    AstrBot STT provider, streams the LLM reply, and synthesizes/spiaks one
    segment at a time. A speech-start event from the VAD sets ``stop_event``
    and cancels the turn, which gives the caller a barge-in experience.
    """

    def __init__(
        self,
        *,
        providers: Any,
        history: TurnHistory,
        settings: PipelineSettings,
        temp_dir: str | Path,
        speak: TSpeaker,
        prompt_manager: Any | None = None,
        llm_tools: Any | None = None,
        tool_driver: Any | None = None,
        agent_driver: Any | None = None,
        request_hangup: Callable[[], None] | None = None,
        emotion_registry: EmotionRegistry | None = None,
        tts_overlay: Any | None = None,
        on_subtitle: Callable[[dict[str, Any]], None] | None = None,
        on_turn_finished: Callable[[dict[str, Any]], None] | None = None,
        peer_label: str = "",
        utterance_gate: (
            Callable[[Utterance, str], Awaitable[str | None]] | None
        ) = None,
    ) -> None:
        self.providers = providers
        self.history = history
        self.settings = settings
        self.temp_dir = Path(temp_dir)
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self._speak = speak
        self.prompt_manager = prompt_manager
        self.llm_tools = llm_tools
        self.tool_driver = tool_driver
        self.agent_driver = agent_driver
        self.request_hangup = request_hangup
        self.emotion_registry = emotion_registry or EmotionRegistry()
        self.tts_overlay = tts_overlay
        self.on_subtitle = on_subtitle
        self.on_turn_finished = on_turn_finished
        self.peer_label = str(peer_label or "").strip()
        self.utterance_gate = utterance_gate

    async def handle_utterance(
        self,
        utterance: Utterance,
        stop_event: threading.Event | None = None,
    ) -> None:
        stop_event = stop_event or threading.Event()
        self._stream_buffer = ""
        self._emotion_tracker = EmotionTracker(self.emotion_registry)
        turn_id = uuid.uuid4().hex
        started_at = time.monotonic()
        wav_path = self.temp_dir / f"utterance-{uuid.uuid4().hex}.wav"
        assistant_parts: list[str] = []
        spoken_parts: list[str] = []
        self._current_spoken_parts = spoken_parts
        turn_user_text = ""
        turn_memory_context: dict[str, Any] = {}
        turn_memory_event: Any | None = None
        error_occurred = False
        completed_normally = False
        hangup_requested = False
        stt_task: asyncio.Task[str] | None = None

        def cleanup_wav(task: asyncio.Task) -> None:
            # Retrieve a possible exception from a background STT task that
            # outlived its cancelled turn, then delete the temporary WAV only
            # after the provider's executor thread has finished with it.
            try:
                task.exception()
            except (asyncio.CancelledError, Exception):
                pass
            try:
                wav_path.unlink(missing_ok=True)
            except OSError:
                pass

        try:
            write_wav_int16(wav_path, utterance.samples, utterance.sample_rate)
            ensure_local_whisper_serialized(self.providers.stt)
            stt_task = asyncio.create_task(
                self.providers.stt.get_text(str(wav_path))
            )
            stt_task.add_done_callback(cleanup_wav)
            # Shield the actual transcription. Whisper runs in an executor
            # thread that cannot be cancelled; dropping the outer await while
            # leaving the thread alive allowed a second utterance to start a
            # concurrent Whisper inference on the same model (not thread-safe,
            # and a native crash risk on Windows).
            raw_text = await asyncio.wait_for(
                asyncio.shield(stt_task),
                timeout=self.settings.stt_timeout_seconds,
            )
            transcript = clean_transcript(str(raw_text or ""))
            if not transcript or not is_meaningful_transcript(transcript):
                logger.debug("[voice-call] 忽略空或无效的转写结果")
                return
            if self.utterance_gate is not None:
                try:
                    admitted = await self.utterance_gate(utterance, transcript)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "[voice-call] 语音输入门控失败，已丢弃本轮：%s",
                        type(exc).__name__,
                    )
                    return
                if admitted is None:
                    return
                transcript = clean_transcript(str(admitted))
                if not transcript or not is_meaningful_transcript(transcript):
                    return
            if self.settings.log_transcripts:
                peer_prefix = f"[{self.peer_label}] " if self.peer_label else ""
                logger.info("[voice-call] 对方%s: %s", peer_prefix, transcript)
            turn_user_text = transcript
            self._emit_subtitle(
                {
                    "speaker": "user",
                    "text": transcript,
                    "emotion": "",
                    "ref_audio": "",
                }
            )
            self.history.add_user(transcript)
            if stop_event.is_set():
                return
            if self.agent_driver is not None:
                await self._run_astrbot_agent_turn(
                    transcript=transcript,
                    stop_event=stop_event,
                    assistant_parts=assistant_parts,
                )
                if not stop_event.is_set():
                    await self._consume_stream_chunk("", stop_event, flush=True)
                if self.settings.log_transcripts and assistant_parts:
                    peer_prefix = (
                        f"[{self.peer_label}] " if self.peer_label else ""
                    )
                    logger.info(
                        "[voice-call] 助手%s: %s",
                        peer_prefix,
                        self._clean_assistant_text(assistant_parts)[:300],
                    )
                completed_normally = not stop_event.is_set()
                logger.debug(
                    "[voice-call] turn latency %.2fs",
                    time.monotonic() - started_at,
                )
                return
            system_prompt = self.settings.system_prompt
            messages = self.history.messages_for_llm()
            if self.prompt_manager is not None:
                history_before = self.history.messages_for_llm()
                if history_before and history_before[-1].get("role") == "user":
                    history_before = history_before[:-1]
                try:
                    prepared = await self.prompt_manager.prepare_turn(
                        history_before=history_before,
                        current_text=transcript,
                        hangup_tool_available=bool(self.llm_tools),
                    )
                    prepared_memory_context = getattr(
                        prepared, "memory_context", None
                    )
                    if isinstance(prepared_memory_context, dict):
                        turn_memory_context = prepared_memory_context
                    prepared_memory_event = getattr(prepared, "memory_event", None)
                    if prepared_memory_event is not None:
                        turn_memory_event = prepared_memory_event
                    system_prompt = str(prepared.system_prompt or system_prompt)
                    prepared_messages = [
                        dict(item) for item in (prepared.contexts or [])
                    ]
                    if prepared.prompt:
                        prepared_messages.append(
                            {"role": "user", "content": str(prepared.prompt)}
                        )
                    if prepared_messages:
                        messages = prepared_messages
                except Exception as exc:
                    logger.warning(
                        "[voice-call] 组装通话人格/记忆提示词失败，回退原始提示词：%s",
                        exc,
                    )
                    system_prompt = self.settings.system_prompt
                    messages = self.history.messages_for_llm()
            tool_calls: list[dict[str, Any]] = []
            first_round_start = len(assistant_parts)
            iter_kwargs: dict[str, Any] = {
                "request_max_retries": 1,
                "tool_calls": tool_calls,
            }
            if self.tool_driver is not None:
                iter_kwargs["func_tool"] = getattr(
                    self.tool_driver, "toolset", None
                )
            elif self.llm_tools is not None:
                iter_kwargs["func_tool"] = self.llm_tools
            async for chunk in iter_llm_text(
                self.providers.llm,
                messages,
                system_prompt,
                **iter_kwargs,
            ):
                if stop_event.is_set():
                    break
                if not chunk:
                    continue
                assistant_parts.append(chunk)
                await self._consume_stream_chunk(chunk, stop_event)
            if tool_calls and self.tool_driver is not None:
                await self._run_assistant_tool_rounds(
                    messages=messages,
                    system_prompt=system_prompt,
                    assistant_parts=assistant_parts,
                    stop_event=stop_event,
                    initial_calls=tool_calls,
                    first_round_start=first_round_start,
                )
            elif tool_calls:
                for call in tool_calls:
                    name = str(call.get("name") or "")
                    if name != HANGUP_TOOL_NAME:
                        logger.warning(
                            "[voice-call] LLM 调用了未提供的工具：%s", name
                        )
                        continue
                    if hangup_requested:
                        continue
                    hangup_requested = True
                    logger.info(
                        "[voice-call] LLM 调用 %s，待最后一次告别回答后结束通话",
                        name,
                    )
                if hangup_requested:
                    # Flush any text the first pass produced before asking for
                    # a fresh, tool-free farewell generation.
                    if not stop_event.is_set():
                        await self._consume_stream_chunk(
                            "", stop_event, flush=True
                        )
                    await self._generate_hangup_farewell(
                        messages=messages,
                        system_prompt=system_prompt,
                        assistant_parts=assistant_parts,
                        stop_event=stop_event,
                    )
            # Flush a final clause without terminal punctuation.
            if not stop_event.is_set():
                await self._consume_stream_chunk("", stop_event, flush=True)
            if self.settings.log_transcripts and assistant_parts:
                peer_prefix = f"[{self.peer_label}] " if self.peer_label else ""
                logger.info(
                    "[voice-call] 助手%s: %s",
                    peer_prefix,
                    self._clean_assistant_text(assistant_parts)[:300],
                )
            completed_normally = not stop_event.is_set()
            logger.debug(
                "[voice-call] turn latency %.2fs",
                time.monotonic() - started_at,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            error_occurred = True
            logger.exception("[voice-call] 处理本轮语音失败：%s", exc)
            if not stop_event.is_set() and self.settings.error_reply:
                error_speech = clean_for_speech(self.settings.error_reply)
                try:
                    if error_speech:
                        await self._speak_segment(error_speech, stop_event)
                except asyncio.CancelledError:
                    raise
                except Exception as speak_error:
                    logger.warning(
                        "[voice-call] 播放错误提示也失败：%s", speak_error
                    )
        finally:
            # Keep the assistant's partial reply in context when the caller
            # barged in mid-answer. If generation ended normally, this is the
            # complete reply.
            assistant_text = self._clean_assistant_text(assistant_parts)
            if assistant_text:
                self.history.add_assistant(assistant_text)
            self._stream_buffer = ""
            # If the transcription task is still running in the background
            # (cancelled turn or STT timeout), its done callback owns cleanup
            # of the WAV file.
            if stt_task is None or stt_task.done():
                try:
                    wav_path.unlink(missing_ok=True)
                except OSError:
                    pass
            outcome = {
                "turn_id": turn_id,
                "timestamp": time.time(),
                "user_text": turn_user_text,
                "assistant_text": assistant_text,
                "spoken_text": "".join(spoken_parts).strip(),
                "completed": bool(
                    completed_normally
                    and not error_occurred
                    and not stop_event.is_set()
                ),
                "interrupted": bool(stop_event.is_set()),
                "error": bool(error_occurred),
                "memory_context": turn_memory_context,
                "memory_event": turn_memory_event,
                "agent_managed": self.agent_driver is not None,
            }
            self._emit_turn_finished(outcome)
            self._current_spoken_parts = []
            if hangup_requested:
                self._finish_model_hangup()

    async def _run_astrbot_agent_turn(
        self,
        *,
        transcript: str,
        stop_event: threading.Event,
        assistant_parts: list[str],
    ) -> None:
        """Let the configured AstrBot Agent handle this verified utterance."""

        if self.agent_driver is None or stop_event.is_set():
            return
        text = await self.agent_driver.generate(transcript)
        if stop_event.is_set():
            return
        text = str(text or "").strip()
        if not text:
            return
        assistant_parts.append(text)
        await self._consume_stream_chunk(text, stop_event)

    async def _run_assistant_tool_rounds(
        self,
        *,
        messages: list[dict[str, Any]],
        system_prompt: str,
        assistant_parts: list[str],
        stop_event: threading.Event,
        initial_calls: list[dict[str, Any]],
        first_round_start: int,
    ) -> None:
        """Execute opt-in general tools and let the model summarize their results."""

        driver = self.tool_driver
        if driver is None:
            return
        try:
            max_rounds = int(getattr(driver, "max_rounds", 4))
        except (TypeError, ValueError):
            max_rounds = 4
        max_rounds = min(8, max(1, max_rounds))
        pending = list(initial_calls)
        round_start = first_round_start
        rounds_used = 0

        while pending and rounds_used < max_rounds:
            if stop_event.is_set():
                return
            # Close any sentence produced alongside the tool call before the
            # tool starts running.
            await self._consume_stream_chunk("", stop_event, flush=True)
            if stop_event.is_set():
                return
            content = self._clean_assistant_text(
                assistant_parts[round_start:]
            ).strip()
            payloads: list[dict[str, Any]] = []
            prepared: list[tuple[str, str, Any]] = []
            used_ids: set[str] = set()
            for index, call in enumerate(pending):
                name = str(call.get("name") or "").strip()
                args = call.get("args")
                if isinstance(args, str):
                    argument_text = args
                elif isinstance(args, dict):
                    try:
                        argument_text = json.dumps(args, ensure_ascii=False)
                    except (TypeError, ValueError):
                        argument_text = "{}"
                else:
                    argument_text = "{}"
                call_id = str(call.get("id") or "").strip()
                if not call_id or call_id in used_ids:
                    call_id = f"assistant-tool-{uuid.uuid4().hex[:12]}-{index}"
                used_ids.add(call_id)
                payloads.append(
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": argument_text,
                        },
                    }
                )
                prepared.append((call_id, name, args))
            messages.append(
                {
                    "role": "assistant",
                    "content": content,
                    "tool_calls": payloads,
                }
            )
            for call_id, name, args in prepared:
                if stop_event.is_set():
                    return
                result = await self._execute_assistant_tool(name, args)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "name": name,
                        "content": result,
                    }
                )
            rounds_used += 1
            if stop_event.is_set():
                return
            round_start = len(assistant_parts)
            next_calls: list[dict[str, Any]] = []
            async for chunk in iter_llm_text(
                self.providers.llm,
                messages,
                system_prompt,
                request_max_retries=1,
                func_tool=getattr(driver, "toolset", None),
                tool_calls=next_calls,
            ):
                if stop_event.is_set():
                    break
                if not chunk:
                    continue
                assistant_parts.append(chunk)
                await self._consume_stream_chunk(chunk, stop_event)
            pending = next_calls

        if not pending or stop_event.is_set():
            return
        # Do not let a model loop forever on a broken tool.  A tool-free final
        # pass lets it explain what has been done and what is still unfinished.
        logger.warning(
            "[voice-call] 语音助手工具调用达到上限（%d 轮），停止继续调用并生成收尾回答",
            max_rounds,
        )
        await self._consume_stream_chunk("", stop_event, flush=True)
        if stop_event.is_set():
            return
        messages.append(
            {
                "role": "user",
                "content": (
                    "（系统提示：本轮工具调用次数已达上限。请不要再调用工具，"
                    "根据已有工具结果用一到三句口语直接回复用户；"
                    "如果还没有完成，就如实说明未完成。）"
                ),
            }
        )
        try:
            async for chunk in iter_llm_text(
                self.providers.llm,
                messages,
                system_prompt,
                request_max_retries=1,
            ):
                if stop_event.is_set():
                    break
                if not chunk:
                    continue
                assistant_parts.append(chunk)
                await self._consume_stream_chunk(chunk, stop_event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "[voice-call] 工具调用达到上限后的收尾回答失败（%s）",
                type(exc).__name__,
            )

    async def _execute_assistant_tool(self, name: str, args: Any) -> str:
        driver = self.tool_driver
        if driver is None:
            return "error: 工具调用未开启。"
        has_tool = getattr(driver, "has_tool", None)
        if callable(has_tool) and not has_tool(name):
            logger.warning(
                "[voice-call] 语音助手调用了未提供的工具：%s", name or "(未知)"
            )
            return f"error: 工具 {name or '(未知)'} 没有向语音助手提供。"
        logger.info("[voice-call] 语音助手调用工具：%s", name or "(未知)")
        try:
            execute = getattr(driver, "execute", None)
            if not callable(execute):
                return "error: 当前没有可用的工具执行器。"
            result = await execute(name, args)
            text = str(result).strip()
            return text or "（工具已完成，但没有返回文本）"
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "[voice-call] 语音助手工具执行失败（%s）", type(exc).__name__
            )
            return f"error: 工具 {name or '(未知)'} 执行失败（{type(exc).__name__}）。"

    async def _generate_hangup_farewell(
        self,
        *,
        messages: list[dict[str, Any]],
        system_prompt: str,
        assistant_parts: list[str],
        stop_event: threading.Event,
    ) -> None:
        """Generate and speak one last reply before the model-requested hangup."""

        followup_messages = [dict(item) for item in messages]
        prior_text = self._clean_assistant_text(assistant_parts).strip()
        if prior_text:
            followup_messages.append(
                {"role": "assistant", "content": prior_text}
            )
        followup_messages.append(
            {"role": "user", "content": HANGUP_FAREWELL_REQUEST}
        )
        followup_system_prompt = (
            f"{system_prompt}\n\n{HANGUP_FAREWELL_SYSTEM_PROMPT}"
        )
        try:
            async for chunk in iter_llm_text(
                self.providers.llm,
                followup_messages,
                followup_system_prompt,
                request_max_retries=1,
            ):
                if stop_event.is_set():
                    break
                if not chunk:
                    continue
                assistant_parts.append(chunk)
                await self._consume_stream_chunk(chunk, stop_event)
            if not stop_event.is_set():
                await self._consume_stream_chunk("", stop_event, flush=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[voice-call] 挂断前最后一次回答生成失败：%s", exc)

    def _finish_model_hangup(self) -> None:
        callback = self.request_hangup
        if callback is None:
            logger.warning("[voice-call] 缺少挂断回调，无法执行模型挂断")
            return
        try:
            callback()
        except Exception as exc:
            logger.warning("[voice-call] 触发模型挂断失败：%s", exc)

    async def _consume_stream_chunk(
        self,
        chunk: str,
        stop_event: threading.Event,
        *,
        flush: bool = False,
    ) -> None:
        # ``self._stream_buffer`` belongs to the current turn. The session
        # serialises turns, and handle_utterance resets it before and after.
        if not hasattr(self, "_stream_buffer"):
            self._stream_buffer = ""
        self._stream_buffer += chunk
        segments, remainder = split_speech_segments(
            self._stream_buffer,
            soft_limit=self.settings.soft_split_chars,
            hard_limit=self.settings.hard_split_chars,
        )
        self._stream_buffer = remainder
        if flush and remainder:
            segments.append(remainder)
            self._stream_buffer = ""
        for segment in segments:
            if stop_event.is_set():
                return
            parsed = self._emotion_tracker.consume(segment)
            if not parsed.text:
                continue
            speakable = truncate_for_speech(
                clean_for_speech(parsed.text),
                self.settings.max_reply_chars,
            )
            if not speakable:
                continue
            completed = await self._speak_segment(
                speakable,
                stop_event,
                emotion=parsed.emotion,
            )
            if stop_event.is_set():
                return
            if completed:
                spoken = getattr(self, "_current_spoken_parts", None)
                if isinstance(spoken, list):
                    spoken.append(speakable)
                emotion_name = (
                    str(getattr(parsed.emotion, "name", "") or "")
                    if parsed.emotion is not None
                    else ""
                )
                ref_audio = (
                    str(getattr(parsed.emotion, "ref_audio_path", "") or "")
                    if parsed.emotion is not None
                    else ""
                )
                self._emit_subtitle(
                    {
                        "speaker": "assistant",
                        "text": speakable,
                        "emotion": emotion_name,
                        "ref_audio": ref_audio,
                    }
                )

    def _emit_subtitle(self, payload: dict[str, Any]) -> None:
        callback = self.on_subtitle
        if callback is None:
            return
        try:
            callback(dict(payload))
        except Exception as exc:
            logger.debug("[voice-call] 字幕回调失败：%s", exc)

    def _emit_turn_finished(self, payload: dict[str, Any]) -> None:
        callback = self.on_turn_finished
        if callback is None:
            return
        try:
            callback(dict(payload))
        except Exception as exc:
            logger.warning("[voice-call] 回合完成回调失败：%s", exc)

    def _clean_assistant_text(self, parts: list[str]) -> str:
        raw = strip_emotion_tags("".join(parts), self.emotion_registry)
        return clean_for_speech(raw).strip()

    async def _tts_audio(self, text: str, emotion: Any | None = None) -> str:
        if self.tts_overlay is not None:
            return await self.tts_overlay.get_audio(text, emotion)
        return await self.providers.tts.get_audio(text)

    async def _speak_segment(
        self,
        text: str,
        stop_event: threading.Event,
        *,
        emotion: Any | None = None,
    ) -> bool:
        if self.settings.log_transcripts:
            emotion_name = getattr(emotion, "name", "") if emotion is not None else ""
            logger.debug(
                "[voice-call] TTS%s: %s",
                f"[{emotion_name}]" if emotion_name else "",
                text[:120],
            )
        audio_path = await asyncio.wait_for(
            self._tts_audio(text, emotion),
            timeout=self.settings.tts_timeout_seconds,
        )
        if stop_event.is_set():
            return False
        if not audio_path:
            raise RuntimeError("TTS Provider 没有返回音频文件路径")
        completed = await self._speak(str(audio_path), stop_event)
        if not completed:
            logger.debug("[voice-call] 本轮语音播放被用户打断")
        return bool(completed)

    async def speak_plain(self, text: str, stop_event: threading.Event | None = None) -> bool:
        """Utility for diagnostics: synthesize and play a standalone sentence."""

        speakable = clean_for_speech(
            strip_emotion_tags(text, self.emotion_registry)
        )
        if not speakable:
            return False
        stop_event = stop_event or threading.Event()
        audio_path = await asyncio.wait_for(
            self._tts_audio(speakable),
            timeout=self.settings.tts_timeout_seconds,
        )
        if not audio_path:
            raise RuntimeError("TTS Provider 没有返回音频文件路径")
        return await self._speak(str(audio_path), stop_event)


async def collect_text_reply(
    providers: Any,
    history: TurnHistory,
    system_prompt: str,
    *,
    timeout_seconds: float = 90.0,
) -> str:
    """Non-realtime helper used by the voice-message fallback."""

    async def run() -> str:
        parts: list[str] = []
        async for chunk in iter_llm_text(
            providers.llm,
            history.messages_for_llm(),
            system_prompt,
            request_max_retries=1,
        ):
            if chunk:
                parts.append(chunk)
        return "".join(parts)

    text = await asyncio.wait_for(run(), timeout=timeout_seconds)
    return clean_for_speech(text)
