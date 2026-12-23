"""Lifecycle and audio loop for one live QQ voice call."""

from __future__ import annotations

import asyncio
from astrbot.api import logger
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from .audio_io import (
    AudioCapture,
    AudioPlayer,
    CaptureSettings,
    PlaybackExecutor,
    load_audio_file,
)
from .audio_validation import filter_reference_audio_registry
from .call_context import OwnerEventSnapshot
from .call_prompt import CallPromptManager
from .config_utils import as_bool, as_float, as_int, cfg_get
from .conversation import TurnHistory
from .emotion import EmotionRegistry
from .pipeline import CallPipeline, PipelineSettings
from .peer import PeerIdentity
from .tts_overlay import EmotionTTSService
from .tts_profiles import (
    ProfileMatch,
    TTSProfile,
    TTSProfileRegistry,
    effective_emotion_registry,
    profile_identity_summary,
)
from .vad import StreamingVad, Utterance



class VoiceCallSession:
    """Capture -> VAD -> STT -> LLM -> TTS playback for an active call."""

    def __init__(
        self,
        *,
        providers: Any,
        config: Any,
        loop: asyncio.AbstractEventLoop,
        data_dir: str | Path,
        reason: str = "manual",
        call_hwnd: int | None = None,
        astrbot_context: Any | None = None,
        owner_snapshot: OwnerEventSnapshot | None = None,
        llm_tools: Any | None = None,
        assistant_tool_driver: Any | None = None,
        assistant_agent_runner: Any | None = None,
        hangup_callback: Callable[[], Awaitable[str]] | None = None,
        weight_manager: Any | None = None,
        instance_id: str = "",
        peer: PeerIdentity | None = None,
        on_subtitle: Callable[[dict[str, Any]], None] | None = None,
        on_turn_finished: Callable[[dict[str, Any]], None] | None = None,
        wait_for_answer: bool = False,
        utterance_gate: (
            Callable[[Utterance, str], Awaitable[str | None]] | None
        ) = None,
    ) -> None:
        self.providers = providers
        self.config = config
        self.loop = loop
        self.reason = reason
        self.call_hwnd = call_hwnd
        self.astrbot_context = astrbot_context
        self.owner_snapshot = owner_snapshot
        self.instance_id = str(instance_id or "").strip()
        self.peer = peer or PeerIdentity()
        self.on_subtitle = on_subtitle
        self.on_turn_finished = on_turn_finished
        self.wait_for_answer = bool(wait_for_answer)
        self._listening_gate = threading.Event()
        if not self.wait_for_answer:
            self._listening_gate.set()
        self.weight_manager = weight_manager
        self._llm_tools = llm_tools
        self._assistant_tool_driver = assistant_tool_driver
        self._assistant_agent_runner = assistant_agent_runner
        self._hangup_callback = hangup_callback
        self._hangup_requested = False
        self.started_at = 0.0
        self.stopped_at = 0.0
        self.last_error = ""
        self.utterance_count = 0
        self._running = False
        self._capture_paused = False
        self._closed_event = asyncio.Event()
        self._stop_lock = asyncio.Lock()
        self._worker_task: asyncio.Task | None = None
        self._active_task: asyncio.Task | None = None
        self._active_stop_event: threading.Event | None = None
        self._playback_active = False
        self._queue: asyncio.Queue[Utterance] = asyncio.Queue()

        # ----- conversation settings -----
        self.pipeline_settings = PipelineSettings.from_config(config)
        self.history = TurnHistory(
            max_messages=self.pipeline_settings.max_history_messages,
            max_chars=self.pipeline_settings.max_history_chars,
        )
        self._assistant_instance_key = str(
            self.instance_id
            or (
                self.owner_snapshot.self_id
                if self.owner_snapshot is not None
                else ""
            )
            or "assistant"
        )
        self._assistant_histories = {self._assistant_instance_key: self.history}
        self.barge_in = as_bool(cfg_get(config, "audio.barge_in", True), True)
        self.max_pending = as_int(
            cfg_get(config, "audio.max_pending_utterances", 3),
            3,
            minimum=1,
            maximum=10,
        )

        # ----- audio settings -----
        self.capture_mode = str(
            cfg_get(config, "audio.capture_mode", "loopback") or "loopback"
        ).strip().lower()
        if self.capture_mode not in {"loopback", "microphone"}:
            logger.warning(
                "[voice-call] 未知 capture_mode=%s，使用 loopback", self.capture_mode
            )
            self.capture_mode = "loopback"
        self.sample_rate = as_int(
            cfg_get(config, "audio.sample_rate", 16000),
            16000,
            minimum=8000,
            maximum=48000,
        )
        self.loopback_speaker = str(cfg_get(config, "audio.loopback_speaker", "") or "")
        self.input_device = str(cfg_get(config, "audio.input_device", "") or "")
        self.output_device = str(cfg_get(config, "audio.output_device", "") or "")
        self.output_sample_rate = as_int(
            cfg_get(config, "audio.output_sample_rate", 48000),
            48000,
            minimum=8000,
            maximum=192000,
        )
        self.vad_engine = str(
            cfg_get(config, "audio.vad_engine", "webrtcvad") or "webrtcvad"
        ).strip().lower()
        self._vad = StreamingVad.from_settings(
            sample_rate=self.sample_rate,
            engine=self.vad_engine,
            aggressiveness=as_int(
                cfg_get(config, "audio.vad_aggressiveness", 2),
                2,
                minimum=0,
                maximum=3,
            ),
            energy_threshold=as_float(
                cfg_get(config, "audio.energy_threshold", 0.02),
                0.02,
                minimum=0.001,
                maximum=1.0,
            ),
            pre_roll_ms=as_int(
                cfg_get(config, "audio.pre_roll_ms", 300),
                300,
                minimum=0,
                maximum=2000,
            ),
            speech_start_ms=as_int(
                cfg_get(config, "audio.speech_start_ms", 90),
                90,
                minimum=30,
                maximum=1000,
            ),
            silence_ms=as_int(
                cfg_get(config, "audio.silence_ms", 650),
                650,
                minimum=150,
                maximum=3000,
            ),
            min_speech_ms=as_int(
                cfg_get(config, "audio.min_speech_ms", 180),
                180,
                minimum=30,
                maximum=2000,
            ),
            max_utterance_seconds=as_float(
                cfg_get(config, "audio.max_utterance_seconds", 20),
                20.0,
                minimum=2.0,
                maximum=120.0,
            ),
        )
        self.vad_engine = getattr(self._vad, "engine", self.vad_engine)
        self.data_dir = Path(data_dir)
        self.temp_dir = self.data_dir / "tmp"
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.emotion_registry = EmotionRegistry.from_config(config)
        self.tts_profiles = TTSProfileRegistry.from_config(config)
        self.tts_profile: TTSProfile | None = None
        self._tts_profile_match: ProfileMatch | None = None
        self.tts_overlay = EmotionTTSService(
            provider=providers.tts,
            config=config,
            registry=self.emotion_registry,
            temp_dir=self.temp_dir,
            weight_manager=weight_manager,
        )

        self._playback_executor = PlaybackExecutor()
        self._audio_player = AudioPlayer(
            output_device=self.output_device,
            output_sample_rate=self.output_sample_rate,
        )
        self.capture = AudioCapture(
            settings=CaptureSettings(
                mode=self.capture_mode,
                loopback_speaker=self.loopback_speaker,
                input_device=self.input_device,
                sample_rate=self.sample_rate,
            ),
            vad=self._vad,
            loop=loop,
            on_speech_start=self._on_speech_start,
            on_utterance=self._on_utterance,
            on_error=self._on_capture_error,
            gate=self._listening_gate,
        )
        self.prompt_manager = self._build_prompt_manager()
        self.pipeline = CallPipeline(
            providers=providers,
            history=self.history,
            settings=self.pipeline_settings,
            temp_dir=self.temp_dir,
            speak=self._speak_file,
            prompt_manager=self.prompt_manager,
            llm_tools=llm_tools,
            tool_driver=assistant_tool_driver,
            agent_driver=assistant_agent_runner,
            request_hangup=self._schedule_model_hangup,
            emotion_registry=self.emotion_registry,
            tts_overlay=self.tts_overlay,
            on_subtitle=on_subtitle,
            on_turn_finished=on_turn_finished,
            utterance_gate=utterance_gate,
            peer_label=(
                f"{self.peer.display_name or self.peer.qq or '未知'}/"
                f"{self.peer.relation}"
            ),
        )

    # ------------------------------------------------------------------ lifecycle
    def _build_prompt_manager(self) -> CallPromptManager | None:
        if self.astrbot_context is None:
            return None
        memory_injector = None
        if self.owner_snapshot is not None:

            async def inject_memory(
                *,
                system_prompt: str,
                contexts: list[dict[str, Any]],
                prompt: str,
            ) -> Any:
                from .memory_hooks import inject_memory_context

                return await inject_memory_context(
                    context=self.astrbot_context,
                    snapshot=self.owner_snapshot,
                    system_prompt=system_prompt,
                    contexts=contexts,
                    prompt=prompt,
                )

            memory_injector = inject_memory
        return CallPromptManager(
            context=self.astrbot_context,
            config=self.config,
            snapshot=self.owner_snapshot,
            emotion_names=self.tts_overlay.prompt_names,
            memory_injector=memory_injector,
            peer=None if self.reason == "assistant" else self.peer,
            assistant_mode=self.reason == "assistant",
            assistant_tools_enabled=(
                self.reason == "assistant"
                and self._assistant_tool_driver is not None
            ),
        )

    async def select_assistant_instance(
        self,
        *,
        snapshot: OwnerEventSnapshot | None,
        instance_id: str = "",
        agent_runner: Any | None = None,
        tool_driver: Any | None = None,
    ) -> None:
        """Switch persona, history, drivers and TTS to the selected bot."""

        if self.reason != "assistant":
            return
        key = str(
            instance_id
            or (snapshot.self_id if snapshot is not None else "")
            or "assistant"
        )
        if key != self._assistant_instance_key:
            self._assistant_histories[self._assistant_instance_key] = (
                self.history
            )
            history = self._assistant_histories.get(key)
            if history is None:
                history = TurnHistory(
                    max_messages=self.pipeline_settings.max_history_messages,
                    max_chars=self.pipeline_settings.max_history_chars,
                )
            self.history = history
            self.pipeline.history = history
            self._assistant_instance_key = key
        self.owner_snapshot = snapshot
        self.instance_id = key
        self._assistant_agent_runner = agent_runner
        self.pipeline.agent_driver = agent_runner
        self._assistant_tool_driver = tool_driver
        self.pipeline.tool_driver = tool_driver
        if self.astrbot_context is not None:
            prompt_manager = self._build_prompt_manager()
            if prompt_manager is not None:
                try:
                    await prompt_manager.initialize()
                except Exception as exc:
                    logger.warning(
                        "[voice-call] 切换机器人实例的提示词初始化失败：%s",
                        exc,
                    )
            self.prompt_manager = prompt_manager
            self.pipeline.prompt_manager = prompt_manager
        else:
            self.prompt_manager = None
            self.pipeline.prompt_manager = None
        await self._apply_tts_profile()

    @property
    def running(self) -> bool:
        return self._running

    @property
    def closed(self) -> bool:
        return self._closed_event.is_set()

    @property
    def awaiting_answer(self) -> bool:
        return not self._listening_gate.is_set()

    def begin_listening(self, reason: str = "") -> bool:
        """Open the capture-to-VAD gate once the call has been answered."""

        if self._listening_gate.is_set():
            return False
        self._listening_gate.set()
        logger.info(
            "[voice-call] 已确认接听，开始聆听通话音频（%s）",
            reason or "answered",
        )
        return True

    @property
    def capture_paused(self) -> bool:
        return self._capture_paused

    async def pause_capture(self) -> bool:
        """Close the capture device without ending the conversation session."""

        if not self._running or self.closed:
            return False
        if self._capture_paused:
            return True
        await asyncio.to_thread(self.capture.pause)
        self._vad.reset()
        self._capture_paused = True
        return True

    async def resume_capture(self) -> bool:
        """Reopen the capture device after ``pause_capture``."""

        if not self._running or self.closed:
            return False
        if not self._capture_paused:
            return True
        self._vad.reset()
        await asyncio.to_thread(self.capture.start)
        self._capture_paused = False
        return True

    async def wait_closed(self) -> None:
        await self._closed_event.wait()

    async def start(self) -> None:
        if self._running:
            raise RuntimeError("通话会话已经启动")
        self._cleanup_old_temp_files()
        if self.prompt_manager is not None:
            try:
                await self.prompt_manager.initialize()
            except Exception as exc:
                logger.warning("[voice-call] 通话提示词初始化失败：%s", exc)
        await self._apply_tts_profile()
        self._running = True
        self.started_at = time.time()
        self._worker_task = asyncio.create_task(
            self._worker_loop(), name="voice-call-worker"
        )
        try:
            resolved_output = await self.loop.run_in_executor(
                self._playback_executor.executor,
                self._audio_player.resolve_output,
            )
            await asyncio.to_thread(self.capture.start)
            logger.info(
                "[voice-call] 会话已启动：reason=%s capture=%s output=%s vad=%s barge_in=%s",
                self.reason,
                self.capture.description or self.capture_mode,
                resolved_output or self.output_device,
                self.vad_engine,
                self.barge_in,
            )
            if self.awaiting_answer:
                logger.info(
                    "[voice-call] 等待对方接听：暂不向 VAD 送入音频，避免回铃音误触发"
                )
        except BaseException:
            self._running = False
            try:
                await asyncio.to_thread(self.capture.stop)
            except Exception:
                pass
            await self._cancel_active()
            worker = self._worker_task
            self._worker_task = None
            if worker is not None:
                worker.cancel()
                try:
                    await worker
                except (asyncio.CancelledError, Exception):
                    pass
            self._playback_executor.close()
            self.stopped_at = time.time()
            self._closed_event.set()
            raise

    async def _apply_tts_profile(self) -> None:
        """Match this call's bot instance/persona and configure TTS + weights."""

        self_id = ""
        if self.owner_snapshot is not None:
            self_id = self.owner_snapshot.self_id
        if not self_id:
            self_id = self.instance_id
        persona_name = str(
            getattr(getattr(self.prompt_manager, "persona", None), "name", "") or ""
        )
        match = (
            self.tts_profiles.match(self_id, persona_name)
            if self.tts_profiles
            else None
        )
        profile = match.profile if match is not None else None
        effective = effective_emotion_registry(
            self.config,
            profile,
            self_id=self_id,
        )
        effective, dropped_refs = filter_reference_audio_registry(effective)
        for dropped_entry, dropped_error in dropped_refs:
            logger.warning(
                "[voice-call] 情绪参考音频「%s」不符合 3~10 秒时长限制，已忽略：%s",
                getattr(dropped_entry, "name", "?"),
                dropped_error,
            )
        if match is None:
            self.tts_profile = None
            self._tts_profile_match = None
            logger.info(
                "[voice-call] 未匹配 TTS profile（self_id=%s, persona=%s），"
                "使用匹配的全局 emotion_refs 回退与 Provider 默认权重",
                self_id or "(空)",
                persona_name or "(空)",
            )
        else:
            self.tts_profile = profile
            self._tts_profile_match = match
            assert profile is not None
            logger.info(
                "[voice-call] 命中 TTS profile: id=%s name=%s matched_by=%s "
                "self_id=%s persona=%s",
                profile.id,
                profile.name,
                match.matched_by,
                self_id or "(空)",
                persona_name or "(空)",
            )
        self.tts_overlay.configure_profile(
            effective,
            gpt_weights_path=profile.gpt_weights_path if profile is not None else "",
            sovits_weights_path=profile.sovits_weights_path if profile is not None else "",
        )
        self.emotion_registry = effective
        self.pipeline.emotion_registry = effective
        if self.prompt_manager is not None:
            self.prompt_manager.emotion_names = self.tts_overlay.prompt_names
        logger.debug(
            "[voice-call] 实例 emotion_refs: %s",
            "、".join(self.tts_overlay.prompt_names) or "(无)",
        )
        # Switch weights at call start as well as before each synthesis. The
        # shared manager caches the pair, so the per-segment checks are cheap.
        if profile is not None:
            try:
                await self.tts_overlay.ensure_weights()
            except Exception as exc:
                logger.warning(
                    "[voice-call] TTS profile 权重预切换失败，继续使用当前权重：%s",
                    exc,
                )

    async def stop(self, reason: str = "") -> None:
        async with self._stop_lock:
            if self._closed_event.is_set():
                return
            self._running = False
            self._capture_paused = False
            if self._active_stop_event is not None:
                self._active_stop_event.set()
            logger.info("[voice-call] 停止会话：%s", reason or "requested")
            try:
                await asyncio.to_thread(self.capture.stop)
            except Exception as exc:
                logger.debug("[voice-call] 停止采集时出错：%s", exc)
            worker = self._worker_task
            self._worker_task = None
            if worker is not None:
                worker.cancel()
                try:
                    await worker
                except (asyncio.CancelledError, Exception):
                    pass
            await self._cancel_active()
            self._playback_executor.close()
            # Flush a final partial utterance; do not process it after stop.
            try:
                self._vad.flush()
            except Exception:
                pass
            self.stopped_at = time.time()
            self._closed_event.set()
            logger.info("[voice-call] 会话已停止")

    # ----------------------------------------------------------------- callbacks
    def _on_speech_start(self) -> None:
        if not self._running or not self.barge_in:
            return
        # Only barge in while assistant audio is actually playing. Speech or
        # noise during LLM/TTS preparation must not discard a reply that is
        # about to be spoken; the queued utterance will be handled afterwards.
        if not self._playback_active:
            return
        task = self._active_task
        if task is None or task.done():
            return
        logger.info("[voice-call] 检测到用户开口，打断当前回复")
        event = self._active_stop_event
        if event is not None:
            event.set()
        task.cancel()

    def _on_utterance(self, utterance: Utterance) -> None:
        if not self._running:
            return
        self.utterance_count += 1
        while self._queue.qsize() >= self.max_pending:
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        self._queue.put_nowait(utterance)

    def _on_capture_error(self, exc: BaseException) -> None:
        if not self._running:
            return
        self.last_error = f"{type(exc).__name__}: {exc}"
        logger.error(
            "[voice-call] 音频采集异常：%s: %s",
            type(exc).__name__,
            exc,
        )
        self._running = False
        # Stop from the event loop; the watcher will see the session closed.
        asyncio.create_task(self.stop(reason="capture_error"))

    # --------------------------------------------------------------------- worker
    async def _worker_loop(self) -> None:
        try:
            while True:
                utterance = await self._queue.get()
                if not self._running:
                    continue
                if self.barge_in and self._playback_active:
                    await self._cancel_active()
                else:
                    await self._wait_active()
                if not self._running:
                    continue
                stop_event = threading.Event()
                self._active_stop_event = stop_event
                self._active_task = asyncio.create_task(
                    self._run_turn(utterance, stop_event)
                )
                self._active_task.add_done_callback(self._consume_task_exception)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("[voice-call] 会话工作循环异常：%s", exc)
            self.last_error = f"{type(exc).__name__}: {exc}"
            self._running = False
            asyncio.create_task(self.stop(reason="worker_error"))

    async def _run_turn(self, utterance: Utterance, stop_event: threading.Event) -> None:
        try:
            await self.pipeline.handle_utterance(utterance, stop_event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("[voice-call] 通话回合失败：%s", exc)
            self.last_error = f"{type(exc).__name__}: {exc}"

    def _consume_task_exception(self, task: asyncio.Task) -> None:
        if task.cancelled():
            return
        try:
            task.exception()
        except (asyncio.CancelledError, Exception):
            pass

    def _schedule_model_hangup(self) -> None:
        """End the call after the current model turn returns.

        The hangup tool is called from inside the active pipeline task. Calling
        ``manager.hangup()`` directly there would make ``session.stop()`` try to
        cancel the very task that is awaiting it. Wait for the active turn from
        a separate task, then let the normal hangup path stop the session and
        click QQ's hangup button.
        """

        if self._hangup_requested:
            return
        self._hangup_requested = True
        self._running = False
        if self._active_stop_event is not None:
            self._active_stop_event.set()
        active = self._active_task

        async def run_hangup() -> None:
            if active is not None and not active.done():
                try:
                    await active
                except (asyncio.CancelledError, Exception):
                    pass
            callback = self._hangup_callback
            if callback is None:
                try:
                    await self.stop(reason="model_hangup")
                except Exception as exc:
                    logger.warning("[voice-call] 模型挂断本地会话失败：%s", exc)
                return
            try:
                result = await callback()
                logger.info("[voice-call] 模型挂断结果：%s", result)
            except Exception as exc:
                logger.warning("[voice-call] 模型挂断失败：%s", exc)

        try:
            self._model_hangup_task = asyncio.create_task(
                run_hangup(), name="voice-call-model-hangup"
            )
        except RuntimeError:
            logger.warning("[voice-call] 无法创建模型挂断任务")

    async def _cancel_active(self) -> None:
        task = self._active_task
        event = self._active_stop_event
        if event is not None:
            event.set()
        self._active_task = None
        self._active_stop_event = None
        if task is None:
            return
        if not task.done():
            task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass

    async def _wait_active(self) -> None:
        task = self._active_task
        if task is None:
            return
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
        self._active_task = None
        self._active_stop_event = None

    # ------------------------------------------------------------------ audio out
    async def _speak_file(
        self,
        audio_path: str,
        stop_event: threading.Event | None,
    ) -> bool:
        if stop_event is not None and stop_event.is_set():
            return False
        try:
            data, rate = await self.loop.run_in_executor(
                self._playback_executor.executor,
                load_audio_file,
                audio_path,
            )
            if stop_event is not None and stop_event.is_set():
                return False
            self._playback_active = True
            try:
                return await self.loop.run_in_executor(
                    self._playback_executor.executor,
                    self._audio_player.play_blocking,
                    data,
                    rate,
                    stop_event,
                )
            finally:
                self._playback_active = False
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("[voice-call] 播放 TTS 失败：%s", exc)
            raise

    # -------------------------------------------------------------------- helpers
    def _cleanup_old_temp_files(self) -> None:
        cutoff = time.time() - 6 * 3600
        try:
            for pattern in ("utterance-*.wav", "tts-*.wav"):
                for path in self.temp_dir.glob(pattern):
                    try:
                        if path.stat().st_mtime < cutoff:
                            path.unlink(missing_ok=True)
                    except OSError:
                        pass
        except OSError:
            pass

    def status(self) -> dict[str, Any]:
        last_user = ""
        last_assistant = ""
        for item in reversed(self.history.messages):
            if not last_assistant and item.get("role") == "assistant":
                last_assistant = item.get("content", "")[:160]
            elif not last_user and item.get("role") == "user":
                last_user = item.get("content", "")[:160]
            if last_user and last_assistant:
                break
        return {
            "running": self._running,
            "capture_paused": self._capture_paused,
            "closed": self.closed,
            "reason": self.reason,
            "call_hwnd": self.call_hwnd,
            "started_at": self.started_at,
            "stopped_at": self.stopped_at,
            "capture": self.capture.description or self.capture_mode,
            "capture_mode": self.capture_mode,
            "output_device": self.output_device,
            "sample_rate": self.sample_rate,
            "vad_engine": self.vad_engine,
            "barge_in": self.barge_in,
            "awaiting_answer": self.awaiting_answer,
            "playing": self._playback_active,
            "utterance_count": self.utterance_count,
            "history_messages": len(self.history),
            "last_user": last_user,
            "last_assistant": last_assistant,
            "last_error": self.last_error,
            "providers": self.providers.status(),
            "persona_mode": getattr(self.prompt_manager, "persona_mode", None),
            "include_memory": bool(
                getattr(self.prompt_manager, "include_memory", False)
            ),
            "used_persona": bool(
                getattr(self.prompt_manager, "used_persona", False)
            ),
            "persona_name": (
                getattr(getattr(self.prompt_manager, "persona", None), "name", "")
                or ""
            ),
            "emotion_overlay_active": bool(
                getattr(self.tts_overlay, "active", False)
            ),
            "emotion_names": list(
                getattr(self.tts_overlay, "prompt_names", ()) or ()
            ),
            "peer": self.peer.to_dict(),
            "instance_id": self.instance_id,
            "tts_profile": profile_identity_summary(
                self.tts_profile, self._tts_profile_match
            ),
            "weights": (
                self.weight_manager.status()
                if self.weight_manager is not None
                else None
            ),
        }
