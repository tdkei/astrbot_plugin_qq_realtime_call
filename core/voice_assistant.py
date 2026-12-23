"""Local desktop voice assistant with wake-word and voiceprint gates."""

from __future__ import annotations

import asyncio
import copy
from collections import deque
from datetime import datetime, timezone
import platform as platform_module
import re
import sys
import time
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astrbot.api import logger

from .assistant_tools import build_assistant_tool_driver
from .call_context import OwnerEventSnapshot
from .config_utils import as_bool, as_float, cfg_get
from .defaults import DEFAULT_ASSISTANT_SYSTEM_PROMPT
from .memory_writeback import MemoryWritebackService
from .peer import PeerIdentity
from .providers import (
    ProviderResolutionError,
    resolve_provider_bundle,
    stt_is_local,
    stt_privacy_info,
)
from .session import VoiceCallSession
from .vad import Utterance
from .voiceprint import (
    VOICEPRINT_CONSENT_WAIT_SECONDS,
    VOICEPRINT_ENROLL_SECONDS,
    VOICEPRINT_SAMPLE_RATE,
    SpeakerEmbedder,
    VoiceprintError,
    VoiceprintStore,
    cosine_similarity,
    default_voiceprint_model_path,
    default_voiceprint_path,
    record_voiceprint_audio,
    voiced_milliseconds,
)


_TRAILING_SEPARATORS = " \t\r\n，,。.、:：!！?？;；"


def normalize_wake_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(ch for ch in text if ch.isalnum())


def validate_wake_word(value: Any) -> str:
    """Return an error string for an invalid configured wake word."""

    word = str(value or "").strip()
    chars = re.sub(r"\s+", "", word)
    if len(chars) < 2:
        return "唤醒词至少需要 2 个字。"
    if len(chars) > 10:
        return "唤醒词最多 10 个字。"
    if not normalize_wake_text(word):
        return "唤醒词需要包含可识别的文字。"
    return ""


def wake_word_warning(value: Any) -> str:
    word = re.sub(r"\s+", "", str(value or "").strip())
    if len(word) == 2:
        return (
            "当前唤醒词只有 2 个字，容易在日常说话中出现，而且声纹样本较短，"
            "验证会更不稳；推荐使用 3 个字以上的唤醒词。"
        )
    return ""


def wake_command_from_text(text: Any, wake_word: Any) -> str | None:
    """Return the command after a wake-word prefix, "" for wake only, or None."""

    value = unicodedata.normalize("NFKC", str(text or "")).strip()
    wake = unicodedata.normalize("NFKC", str(wake_word or "")).strip()
    if not value or not wake:
        return None
    if value.casefold().startswith(wake.casefold()):
        return value[len(wake) :].lstrip(_TRAILING_SEPARATORS)
    normalized_value = normalize_wake_text(value)
    normalized_wake = normalize_wake_text(wake)
    if not normalized_wake or not normalized_value.startswith(normalized_wake):
        return None
    seen = 0
    for index, char in enumerate(value):
        if not char.isalnum():
            continue
        seen += 1
        if seen >= len(normalized_wake):
            return value[index + 1 :].lstrip(_TRAILING_SEPARATORS)
    return ""


@dataclass(frozen=True)
class AssistantSettings:
    enabled: bool = False
    wake_word: str = "你好助手"
    follow_up_seconds: float = 15.0
    input_device: str = ""
    output_device: str = ""
    memory_enabled: bool = False
    voiceprint_threshold: float = 0.55
    voiceprint_model_path: str = ""
    system_prompt: str = DEFAULT_ASSISTANT_SYSTEM_PROMPT
    enable_tools: bool = False

    @classmethod
    def from_config(cls, config: Any) -> "AssistantSettings":
        wake = str(cfg_get(config, "assistant.wake_word", "你好助手") or "").strip()
        return cls(
            enabled=as_bool(
                cfg_get(config, "assistant.enabled", False), False
            ),
            wake_word=wake,
            follow_up_seconds=as_float(
                cfg_get(config, "assistant.follow_up_seconds", 15.0),
                15.0,
                minimum=5.0,
                maximum=60.0,
            ),
            input_device=str(
                cfg_get(config, "assistant.input_device", "") or ""
            ).strip(),
            output_device=str(
                cfg_get(config, "assistant.output_device", "") or ""
            ).strip(),
            memory_enabled=as_bool(
                cfg_get(config, "assistant.memory_enabled", False), False
            ),
            enable_tools=as_bool(
                cfg_get(config, "assistant.enable_tools", False), False
            ),
            voiceprint_threshold=as_float(
                cfg_get(config, "assistant.voiceprint_threshold", 0.55),
                0.55,
                minimum=0.0,
                maximum=1.0,
            ),
            voiceprint_model_path=str(
                cfg_get(config, "assistant.voiceprint_model_path", "") or ""
            ).strip(),
            system_prompt=str(
                cfg_get(
                    config,
                    "assistant.system_prompt",
                    DEFAULT_ASSISTANT_SYSTEM_PROMPT,
                )
                or DEFAULT_ASSISTANT_SYSTEM_PROMPT
            ).strip(),
        )


class VoiceAssistantManager:
    """Owns the desktop assistant audio session and privacy state."""

    def __init__(
        self,
        *,
        context: Any,
        config: Any,
        data_dir: str | Path,
        call_manager: Any | None = None,
    ) -> None:
        self.context = context
        self.config = config
        self.data_dir = Path(data_dir)
        self.call_manager = call_manager
        self.settings = AssistantSettings.from_config(config)
        self.voiceprints = VoiceprintStore(
            default_voiceprint_path(self.data_dir)
        )
        self.model_path = self._resolve_model_path(self.settings)
        self.session: VoiceCallSession | None = None
        self.last_error = ""
        self._embedder: SpeakerEmbedder | None = None
        self._embedder_error = ""
        self._state = "disabled"
        self._awake_until = 0.0
        self._suspended_for_call = False
        self._shutting_down = False
        self._enrolling = False
        self._lifecycle_lock = asyncio.Lock()
        self._enrollment_lock = asyncio.Lock()
        self._monitor_task: asyncio.Task | None = None
        self._writeback: MemoryWritebackService | None = None
        self._runtime_config: dict[str, Any] = {}
        self._consent_tokens: dict[str, float] = {}
        self._diagnostics: deque[dict[str, Any]] = deque(maxlen=40)
        self._tool_driver: Any | None = None
        self._tool_names: tuple[str, ...] = ()
        self._tool_error = ""
        self._started_at = 0.0
        self._stopped_at = 0.0

    def _resolve_model_path(self, settings: AssistantSettings) -> Path:
        configured = str(settings.voiceprint_model_path or "").strip()
        if not configured:
            return default_voiceprint_model_path(self.data_dir)
        path = Path(configured).expanduser()
        if not path.is_absolute():
            path = self.data_dir / path
        return path

    @property
    def running(self) -> bool:
        return self.session is not None and self.session.running

    @property
    def state(self) -> str:
        self._expire_awake()
        return self._state

    def _expire_awake(self) -> None:
        if self._awake_until and time.monotonic() >= self._awake_until:
            self._awake_until = 0.0
            if self._state == "awake":
                self._state = "standby"

    async def initialize(self) -> None:
        if self._monitor_task is None or self._monitor_task.done():
            self._monitor_task = asyncio.create_task(
                self._monitor_loop(), name="voice-assistant-monitor"
            )
        try:
            await self.start()
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            logger.exception("[voice-assistant] 启动失败：%s", exc)

    async def shutdown(self) -> None:
        self._shutting_down = True
        task = self._monitor_task
        self._monitor_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        await self.stop(reason="plugin_shutdown")
        writeback = self._writeback
        if writeback is not None:
            try:
                await writeback.drain(timeout=3.0)
            except Exception:
                pass
            self._writeback = None

    def _runtime_configuration(self) -> dict[str, Any]:
        try:
            runtime = copy.deepcopy(dict(self.config))
        except Exception:
            runtime = {}
        audio = dict(runtime.get("audio") or {})
        audio.update(
            {
                "capture_mode": "microphone",
                "input_device": self.settings.input_device,
                "output_device": self.settings.output_device,
                "barge_in": False,
                "sample_rate": VOICEPRINT_SAMPLE_RATE,
            }
        )
        runtime["audio"] = audio
        conversation = dict(runtime.get("conversation") or {})
        conversation["system_prompt"] = self.settings.system_prompt
        conversation["record_to_memory"] = self.settings.memory_enabled
        conversation["memory_source_tag"] = "voice_assistant"
        runtime["conversation"] = conversation
        return runtime

    def _tool_owner_snapshot(
        self,
        snapshot: OwnerEventSnapshot | None,
        owner_qq: str,
    ) -> OwnerEventSnapshot | None:
        """Find an identity for tools even before the first QQ message after reload."""

        if snapshot is not None:
            return snapshot
        manager = self.call_manager
        if manager is not None:
            ids_getter = getattr(manager, "_known_bot_self_ids", None)
            resolver = getattr(manager, "_owner_snapshot_from_platform", None)
            if callable(ids_getter) and callable(resolver):
                try:
                    ids = list(ids_getter() or [])
                except Exception:
                    ids = []
                for self_id in ids:
                    try:
                        found = resolver(self_id)
                    except Exception:
                        found = None
                    if found is not None:
                        return found
        if not owner_qq:
            return None
        # A minimal local identity still lets tools that only need the owner
        # context run.  Tools tied to a specific bot account can require the
        # next owner QQ message to restore a full snapshot.
        return OwnerEventSnapshot(
            umo=f"voice_assistant:FriendMessage:{owner_qq}",
            platform_id="voice_assistant",
            platform_name="aiocqhttp",
            session_id=owner_qq,
            self_id="voice_assistant",
            sender_id=owner_qq,
            sender_name=owner_qq,
        )

    async def start(self) -> bool:
        async with self._lifecycle_lock:
            if self.session is not None:
                if not self.session.closed:
                    return True
                self.session = None
            self.settings = AssistantSettings.from_config(self.config)
            self.model_path = self._resolve_model_path(self.settings)
            self.last_error = ""
            self._tool_driver = None
            self._tool_names = ()
            self._tool_error = ""
            self._suspended_for_call = False
            if self._shutting_down or not self.settings.enabled:
                self._state = "disabled"
                return False
            if self.call_manager is not None and self._is_call_active():
                self._suspended_for_call = True
                self._state = "suspended_for_call"
                return False
            problem = validate_wake_word(self.settings.wake_word)
            if problem:
                self._state = "error"
                self.last_error = problem
                logger.warning("[voice-assistant] 配置无效：%s", problem)
                return False
            if not self.model_path.is_file():
                self._state = "error"
                self.last_error = (
                    "未找到本地声纹模型，请将 CAM++ ONNX 模型放到："
                    f"{self.model_path}"
                )
                logger.warning("[voice-assistant] %s", self.last_error)
                return False
            runtime = self._runtime_configuration()
            try:
                providers = await resolve_provider_bundle(
                    self.context, runtime
                )
            except ProviderResolutionError as exc:
                self._state = "error"
                self.last_error = str(exc)
                logger.warning(
                    "[voice-assistant] 无法解析 Provider：%s", exc
                )
                return False
            if not stt_is_local(providers.stt_type):
                privacy = stt_privacy_info(
                    providers.stt_id, providers.stt_type
                )
                if privacy["warning"]:
                    # The spoken transcript is still required locally for
                    # wake-word matching and voiceprint verification.
                    logger.warning(
                        "[voice-assistant] 语音助手要求本地 STT，当前配置：%s",
                        privacy["warning"],
                    )
                self._state = "error"
                self.last_error = (
                    "语音助手只支持本地 STT。唤醒词检测需要本地处理音频，"
                    "不能使用云端 STT。"
                )
                return False
            snapshot = None
            if self.call_manager is not None:
                getter = getattr(self.call_manager, "current_owner_snapshot", None)
                if callable(getter):
                    snapshot = getter()
            owner_qq = str(cfg_get(self.config, "owner_qq", "") or "").strip()
            if self.settings.enable_tools:
                tool_snapshot = self._tool_owner_snapshot(snapshot, owner_qq)
                if tool_snapshot is None:
                    self._tool_error = (
                        "已开启工具调用，但缺少主人 QQ 身份，无法创建工具上下文。"
                    )
                else:
                    self._tool_driver = build_assistant_tool_driver(
                        context=self.context,
                        snapshot=tool_snapshot,
                        owner_qq=owner_qq,
                    )
                    if self._tool_driver is None:
                        self._tool_error = "已开启工具调用，但没有可用的 AstrBot 工具。"
                    else:
                        self._tool_names = self._tool_driver.names
                if self._tool_error:
                    logger.warning("[voice-assistant] %s", self._tool_error)
                else:
                    logger.info(
                        "[voice-assistant] 工具调用已开启：%d 个工具",
                        len(self._tool_names),
                    )
            session: VoiceCallSession | None = None
            try:
                session = VoiceCallSession(
                    providers=providers,
                    config=runtime,
                    loop=asyncio.get_running_loop(),
                    data_dir=self.data_dir / "assistant" / "session",
                    reason="assistant",
                    call_hwnd=None,
                    astrbot_context=(
                        self.context
                        if snapshot is not None or self._tool_driver is not None
                        else None
                    ),
                    owner_snapshot=snapshot,
                    llm_tools=None,
                    assistant_tool_driver=self._tool_driver,
                    hangup_callback=None,
                    weight_manager=None,
                    instance_id=(
                        snapshot.self_id if snapshot is not None else "assistant"
                    ),
                    peer=PeerIdentity(),
                    wait_for_answer=False,
                    utterance_gate=self._check_utterance,
                    on_turn_finished=self._on_turn_finished,
                )
                await session.start()
            except Exception as exc:
                self._state = "error"
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.exception(
                    "[voice-assistant] 启动音频会话失败：%s", exc
                )
                return False
            self.session = session
            self._runtime_config = runtime
            self._writeback = MemoryWritebackService(self.context, runtime)
            self._state = "standby"
            self._awake_until = 0.0
            self._started_at = time.time()
            self._stopped_at = 0.0
            logger.info(
                "[voice-assistant] 已启动：本地唤醒词、本地声纹验证、"
                "追问窗口 %.0f 秒",
                self.settings.follow_up_seconds,
            )
            return True

    async def stop(self, *, reason: str = "") -> bool:
        async with self._lifecycle_lock:
            session = self.session
            self.session = None
            self._tool_driver = None
            self._tool_names = ()
            self._tool_error = ""
            self._awake_until = 0.0
            if session is None:
                if not self.settings.enabled or self._shutting_down:
                    self._state = "disabled"
                return False
            logger.info(
                "[voice-assistant] 停止：%s", reason or "requested"
            )
            try:
                await session.stop(reason or "assistant_stop")
            except Exception as exc:
                logger.warning(
                    "[voice-assistant] 停止音频会话时出错：%s", exc
                )
            self._stopped_at = time.time()
            if self._shutting_down or not self.settings.enabled:
                self._state = "disabled"
            elif reason == "call_active":
                self._state = "suspended_for_call"
            else:
                self._state = "standby"
            return True

    def _is_call_active(self) -> bool:
        manager = self.call_manager
        if manager is None:
            return False
        is_active = getattr(manager, "is_active", None)
        if not callable(is_active):
            return False
        try:
            return bool(is_active())
        except Exception:
            return False

    async def _monitor_loop(self) -> None:
        while not self._shutting_down:
            try:
                await asyncio.sleep(0.5)
                if self._shutting_down or self._enrolling:
                    continue
                if self.session is not None and self.session.closed:
                    self.session = None
                    self._awake_until = 0.0
                    if self.settings.enabled:
                        self._state = "error"
                        self.last_error = "语音助手音频会话已停止"
                    continue
                active = self._is_call_active()
                if active and self.session is not None:
                    logger.info(
                        "[voice-assistant] 检测到 QQ 通话，暂停桌面语音助手"
                    )
                    self._suspended_for_call = True
                    await self.stop(reason="call_active")
                elif (
                    not active
                    and self._suspended_for_call
                    and self.session is None
                    and self.settings.enabled
                ):
                    self._suspended_for_call = False
                    await self.start()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "[voice-assistant] 状态监视异常：%s", exc
                )

    async def _get_embedder(self) -> SpeakerEmbedder:
        if self._embedder is not None:
            return self._embedder
        embedder = await asyncio.to_thread(SpeakerEmbedder, self.model_path)
        self._embedder = embedder
        self._embedder_error = ""
        return embedder

    async def _speaker_allowed(self, utterance: Utterance) -> bool:
        profile = self.voiceprints.load()
        if profile is None:
            return False
        try:
            embedder = await self._get_embedder()
            current = await asyncio.to_thread(
                embedder.embed,
                utterance.samples,
                utterance.sample_rate,
            )
        except VoiceprintError as exc:
            self._diagnostics.append(
                {
                    "time": time.time(),
                    "level": "WARNING",
                    "message": "本地声纹识别出错，本轮已忽略",
                    "exception_type": type(exc).__name__,
                }
            )
            logger.warning(
                "[voice-assistant] 本地声纹识别出错，本轮已忽略（%s）",
                type(exc).__name__,
            )
            return False
        except Exception as exc:
            self._diagnostics.append(
                {
                    "time": time.time(),
                    "level": "WARNING",
                    "message": "本地声纹识别异常，本轮已忽略",
                    "exception_type": type(exc).__name__,
                }
            )
            logger.warning(
                "[voice-assistant] 本地声纹识别异常，本轮已忽略（%s）",
                type(exc).__name__,
            )
            return False
        if profile.size != current.size:
            self._diagnostics.append(
                {
                    "time": time.time(),
                    "level": "WARNING",
                    "message": "声纹特征维度不匹配，本轮已忽略",
                }
            )
            logger.warning(
                "[voice-assistant] 声纹特征维度不匹配，本轮已忽略"
            )
            return False
        score = cosine_similarity(profile, current)
        if score < self.settings.voiceprint_threshold:
            # Deliberately omit the score, transcript and any embedding data
            # from the log.  A generic event is enough for troubleshooting.
            self._diagnostics.append(
                {
                    "time": time.time(),
                    "level": "WARNING",
                    "message": "声纹验证未通过，本轮已忽略",
                }
            )
            logger.warning("[voice-assistant] 声纹验证未通过，本轮已忽略")
            return False
        return True

    async def _check_utterance(
        self, utterance: Utterance, transcript: str
    ) -> str | None:
        """Admit only a voiceprint-verified wake word or command."""

        now = time.monotonic()
        self._expire_awake()
        awake = self._state == "awake" and now < self._awake_until
        wake_command = wake_command_from_text(
            transcript, self.settings.wake_word
        )
        if not awake and wake_command is None:
            return None
        if not await self._speaker_allowed(utterance):
            # Verification failures are deliberately silent and are neither
            # retained nor logged.  Drop back to standby on a failed phrase.
            self._awake_until = 0.0
            if self._state == "awake":
                self._state = "standby"
            return None
        command = wake_command if wake_command is not None else transcript.strip()
        if not command:
            self._awake_until = now + self.settings.follow_up_seconds
            self._state = "awake"
            logger.info("[voice-assistant] 声纹验证通过，等待指令")
            return None
        self._state = "processing"
        self._awake_until = now + self.settings.follow_up_seconds
        logger.info("[voice-assistant] 声纹验证通过，处理指令")
        return command.strip() or None

    def _on_turn_finished(self, outcome: dict[str, Any]) -> None:
        if not isinstance(outcome, dict):
            return
        if not str(outcome.get("user_text") or "").strip():
            # Wake-only and rejected utterances never enter the assistant
            # history or the follow-up window.
            return
        self._awake_until = (
            time.monotonic() + self.settings.follow_up_seconds
        )
        if self.session is not None and not self.session.closed:
            self._state = "awake"
        if self.settings.memory_enabled:
            self._schedule_memory_write(outcome)

    def _schedule_memory_write(self, outcome: dict[str, Any]) -> None:
        writeback = self._writeback
        if writeback is None:
            return
        snapshot = None
        getter = getattr(
            self.call_manager, "current_owner_snapshot", None
        )
        if callable(getter):
            try:
                snapshot = getter()
            except Exception:
                snapshot = None
        if snapshot is None:
            return
        profile_id = ""
        session = self.session
        if session is not None and getattr(session, "tts_profile", None) is not None:
            profile_id = str(getattr(session.tts_profile, "id", "") or "")
        persona_name = ""
        if session is not None:
            persona = getattr(
                getattr(session, "prompt_manager", None),
                "persona",
                None,
            )
            persona_name = str(getattr(persona, "name", "") or "")
        try:
            scheduled = writeback.schedule_turn(
                outcome,
                snapshot=snapshot,
                peer=PeerIdentity(),
                instance_key=snapshot.self_id or "assistant",
                profile_id=profile_id,
                persona_name=persona_name,
                call_id="voice_assistant",
            )
            if scheduled:
                writeback.flush_call(
                    "voice_assistant", reason="assistant_turn"
                )
        except Exception as exc:
            logger.warning(
                "[voice-assistant] 记忆回写安排失败：%s", type(exc).__name__
            )

    # ------------------------------------------------------- voiceprint consent
    def issue_voiceprint_consent(self) -> dict[str, Any]:
        now = time.monotonic()
        # Re-opening the dialog invalidates any earlier consent that was not
        # confirmed.  It also makes a page refresh restart the 10-second wait.
        self._consent_tokens.clear()
        token = uuid.uuid4().hex
        self._consent_tokens[token] = now
        return {
            "token": token,
            "wait_seconds": VOICEPRINT_CONSENT_WAIT_SECONDS,
            "expires_seconds": 600,
        }

    async def enroll_voiceprint(self, token: str) -> dict[str, Any]:
        issued = self._consent_tokens.get(str(token or ""))
        if issued is None:
            raise VoiceprintError("声纹授权已失效，请重新打开授权提示框")
        elapsed = time.monotonic() - issued
        if elapsed < VOICEPRINT_CONSENT_WAIT_SECONDS:
            remaining = int(VOICEPRINT_CONSENT_WAIT_SECONDS - elapsed) + 1
            raise VoiceprintError(
                f"请先阅读授权说明，倒计时结束前不能开始录制（还需 {remaining} 秒）"
            )
        if elapsed > 600.0:
            self._consent_tokens.pop(str(token), None)
            raise VoiceprintError("声纹授权已过期，请重新打开授权提示框")
        if self._enrolling:
            raise VoiceprintError("当前正在处理另一次声纹录入")
        self._consent_tokens.pop(str(token), None)
        async with self._enrollment_lock:
            self._enrolling = True
            was_running = self.session is not None
            self.last_error = ""
            samples = None
            try:
                if was_running:
                    await self.stop(reason="voiceprint_enrollment")
                embedder = await self._get_embedder()
                samples = await asyncio.to_thread(
                    record_voiceprint_audio,
                    VOICEPRINT_ENROLL_SECONDS,
                    device_name=self.settings.input_device,
                )
                voiced_ms = voiced_milliseconds(samples)
                if voiced_ms < 500:
                    raise VoiceprintError(
                        "没有检测到足够清晰的语音，请靠近麦克风后重新授权录入"
                    )
                embedding = await asyncio.to_thread(
                    embedder.embed, samples, VOICEPRINT_SAMPLE_RATE
                )
                self.voiceprints.save(embedding)
                self._awake_until = 0.0
                logger.info(
                    "[voice-assistant] 本地声纹已保存（维度=%d）",
                    int(embedding.size),
                )
                return {
                    "saved": True,
                    "dimension": int(embedding.size),
                    "created_at": self.voiceprints.load_metadata().get(
                        "created_at"
                    ),
                }
            finally:
                samples = None
                self._enrolling = False
                if (
                    was_running
                    and self.settings.enabled
                    and not self._shutting_down
                ):
                    await self.start()

    async def delete_voiceprint(self) -> bool:
        async with self._enrollment_lock:
            self._awake_until = 0.0
            if self._state == "awake":
                self._state = "standby"
            return self.voiceprints.delete()

    # --------------------------------------------------------------------- status
    def _effective_state(self) -> str:
        self._expire_awake()
        return self._state

    def status(self) -> dict[str, Any]:
        metadata = self.voiceprints.load_metadata()
        stt_id = str(
            cfg_get(self.config, "providers.stt_provider_id", "") or ""
        ).strip()
        return {
            "enabled": bool(self.settings.enabled),
            "running": self.running,
            "state": self._effective_state(),
            "wake_word": self.settings.wake_word,
            "wake_word_warning": wake_word_warning(self.settings.wake_word),
            "follow_up_seconds": self.settings.follow_up_seconds,
            "awake_remaining_seconds": (
                max(0.0, self._awake_until - time.monotonic())
                if self._awake_until
                else 0.0
            ),
            "memory_enabled": bool(self.settings.memory_enabled),
            "tools_enabled": bool(self.settings.enable_tools),
            "tools_active": self._tool_driver is not None,
            "tool_count": len(self._tool_names),
            "tool_names": list(self._tool_names),
            "tool_error": self._tool_error,
            "memory_available": bool(
                self.call_manager is not None
                and hasattr(self.call_manager, "current_owner_snapshot")
                and callable(self.call_manager.current_owner_snapshot)
                and self.call_manager.current_owner_snapshot() is not None
            ),
            "input_device": self.settings.input_device,
            "output_device": self.settings.output_device,
            "voiceprint_enrolled": self.voiceprints.load() is not None,
            "voiceprint_created_at": metadata.get("created_at"),
            "voiceprint_model_ready": self.model_path.is_file(),
            "voiceprint_model_path": str(self.model_path),
            "consent_wait_seconds": VOICEPRINT_CONSENT_WAIT_SECONDS,
            "enroll_seconds": VOICEPRINT_ENROLL_SECONDS,
            "local_stt_only": True,
            "stt_privacy": self._stt_privacy_status(stt_id),
            "last_error": self.last_error,
            "started_at": self._started_at,
            "stopped_at": self._stopped_at,
        }

    def build_error_report(self) -> dict[str, Any]:
        """Return a user-exportable diagnostic report with no audio/voiceprint data."""

        stt_id = str(
            cfg_get(self.config, "providers.stt_provider_id", "") or ""
        ).strip()
        stt_privacy = self._stt_privacy_status(stt_id)
        try:
            metadata_path = Path(__file__).resolve().parents[1] / "metadata.yaml"
            version = ""
            for line in metadata_path.read_text(encoding="utf-8").splitlines():
                if line.startswith("version:"):
                    version = line.split(":", 1)[1].strip()
                    break
        except Exception:
            version = ""
        return {
            "format": "astrbot_plugin_qq_realtime_call.voice_assistant.error_report",
            "format_version": 1,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "plugin_version": version,
            "python": sys.version.split()[0],
            "platform": platform_module.platform(),
            "assistant": {
                "enabled": bool(self.settings.enabled),
                "running": self.running,
                "state": self._effective_state(),
                "last_error": self.last_error,
                "follow_up_seconds": self.settings.follow_up_seconds,
                "memory_enabled": bool(self.settings.memory_enabled),
                "tools_enabled": bool(self.settings.enable_tools),
                "tools_active": self._tool_driver is not None,
                "tool_count": len(self._tool_names),
                "input_device": self.settings.input_device,
                "output_device": self.settings.output_device,
                "stt_provider_id": stt_id,
                "stt_local": bool(stt_privacy.get("local")),
            },
            "recent_diagnostics": list(self._diagnostics),
            "privacy": {
                "includes_audio": False,
                "includes_transcript": False,
                "includes_voiceprint_data": False,
                "includes_similarity_score": False,
            },
        }

    def _stt_privacy_status(self, stt_id: str) -> dict[str, Any]:
        provider_type = ""
        getter = getattr(self.context, "get_provider_by_id", None)
        if stt_id and callable(getter):
            try:
                provider = getter(stt_id)
            except Exception:
                provider = None
            provider_config = getattr(provider, "provider_config", None)
            if isinstance(provider_config, dict):
                provider_type = str(
                    provider_config.get("type")
                    or provider_config.get("provider")
                    or ""
                )
        return stt_privacy_info(stt_id, provider_type)
