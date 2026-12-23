"""Local desktop voice assistant with wake-word and voiceprint gates."""

from __future__ import annotations

import asyncio
import copy
from collections import deque
from datetime import datetime, timezone
from difflib import SequenceMatcher
from functools import lru_cache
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

from .assistant_agent import build_assistant_agent_runner
from .assistant_tools import build_assistant_tool_driver
from .call_context import OwnerEventSnapshot
from .config_utils import as_bool, as_float, cfg_get
from .defaults import DEFAULT_ASSISTANT_SYSTEM_PROMPT
from .memory_writeback import MemoryWritebackService
from .microphone_usage import (
    microphone_use_mode_from_config,
    normalize_microphone_app_list,
    other_microphone_users,
    resolve_other_microphone_use,
)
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
    VOICEPRINT_FILE_MIN_VOICED_MS,
    VOICEPRINT_FILE_TOTAL_MAX_SECONDS,
    VOICEPRINT_MAX_FILES,
    VOICEPRINT_CONSENT_WAIT_SECONDS,
    VOICEPRINT_ENROLL_SECONDS,
    VOICEPRINT_MIC_BATCH_MAX_CLIPS,
    VOICEPRINT_SAMPLE_RATE,
    SpeakerEmbedder,
    VoiceprintError,
    VoiceprintStore,
    combine_voiceprint_embeddings,
    cosine_similarity,
    default_voiceprint_model_path,
    default_voiceprint_path,
    load_voiceprint_file_samples,
    record_voiceprint_audio,
    voiced_milliseconds,
)


_TRAILING_SEPARATORS = " \t\r\n，,。.、:：!！?？;；"
VOICEPRINT_CONSENT_TTL_SECONDS = 600.0
VERIFY_AFTER_WAKE_DISABLE_WAIT_SECONDS = 5.0
VERIFY_AFTER_WAKE_DISABLE_CONSENT_TTL_SECONDS = 600.0
WAKE_FUZZY_THRESHOLD = 0.80


class AssistantConsentError(ValueError):
    """A warning-confirmation token is missing, immature or expired."""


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


@dataclass(frozen=True)
class WakeWordRoute:
    wake_word: str
    instance: str


MAX_WAKE_WORD_ROUTES = 32


def parse_wake_word_routes(value: Any) -> tuple[WakeWordRoute, ...]:
    """Parse wake-word -> bot instance mappings."""

    if not isinstance(value, list):
        return ()
    routes: list[WakeWordRoute] = []
    for item in value:
        if not isinstance(item, dict):
            # Preserve an invalid row so configuration validation can report it.
            routes.append(WakeWordRoute("", ""))
            continue
        wake_word = str(item.get("wake_word") or "").strip()
        instance = str(
            item.get("instance") or item.get("instance_id") or ""
        ).strip()
        if not wake_word and not instance:
            continue
        routes.append(WakeWordRoute(wake_word, instance))
    return tuple(routes)


def validate_wake_word_routes(
    routes: tuple[WakeWordRoute, ...] | list[WakeWordRoute],
    *,
    require_any: bool = True,
) -> str:
    """Return a validation error for duplicate/invalid wake routes."""

    if require_any and not routes:
        return "至少需要添加一个“唤醒词 → 机器人实例”映射。"
    if len(routes) > MAX_WAKE_WORD_ROUTES:
        return f"最多添加 {MAX_WAKE_WORD_ROUTES} 个唤醒词映射。"
    seen: dict[str, int] = {}
    for index, route in enumerate(routes, start=1):
        problem = validate_wake_word(route.wake_word)
        if problem:
            return f"第 {index} 个映射唤醒词无效：{problem}"
        normalized = normalize_wake_text(route.wake_word)
        if normalized in seen:
            return (
                f"第 {index} 个唤醒词与第 {seen[normalized]} 个唤醒词重复；"
                "每个唤醒词只能对应一个机器人实例。"
            )
        if not str(route.instance or "").strip():
            return f"第 {index} 个映射缺少机器人实例。"
        seen[normalized] = index
    return ""


def wake_word_routes_warning(routes: tuple[WakeWordRoute, ...]) -> str:
    warnings: list[str] = []
    for route in routes:
        if len(re.sub(r"\s+", "", route.wake_word)) == 2:
            warnings.append(
                f"映射唤醒词「{route.wake_word}」只有 2 个字，容易误触发，"
                "声纹样本也更短；推荐改为 3 个字以上。"
            )
    return " ".join(warnings)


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


@lru_cache(maxsize=256)
def _wake_syllables(text: str) -> tuple[str, ...]:
    try:
        from pypinyin import lazy_pinyin
    except Exception:
        return ()
    normalized = normalize_wake_text(text)
    if not normalized:
        return ()
    return tuple(part.casefold() for part in lazy_pinyin(normalized))


def _wake_pinyin(text: str) -> str:
    """Return a tone-less pinyin key for fuzzy ASR wake matching."""

    return "".join(_wake_syllables(text))


def _wake_syllables_match(
    prefix_syllables: tuple[str, ...],
    wake_syllables: tuple[str, ...],
) -> bool:
    if (
        not prefix_syllables
        or len(prefix_syllables) != len(wake_syllables)
        or prefix_syllables[0] != wake_syllables[0]
    ):
        return False
    ratios = [
        SequenceMatcher(None, left, right).ratio()
        for left, right in zip(prefix_syllables, wake_syllables)
    ]
    return (
        min(ratios) >= 0.6
        and sum(ratios) / len(ratios) >= WAKE_FUZZY_THRESHOLD
    )


def _command_after_alnum_prefix(value: str, count: int) -> str:
    seen = 0
    for index, char in enumerate(value):
        if not char.isalnum():
            continue
        seen += 1
        if seen >= count:
            return value[index + 1 :].lstrip(_TRAILING_SEPARATORS)
    return ""


def wake_command_from_fuzzy_text(
    text: Any, wake_word: Any
) -> str | None:
    """Match an ASR homophone prefix, including one missing middle syllable.

    Examples: 住手1 → 助手1 and 助1 → 助手1.  A trailing
    differing syllable is deliberately not treated as a deletion, because
    that could make a normal phrase such as 你好助手打开灯 match 你好助手二.
    """

    value = unicodedata.normalize("NFKC", str(text or "")).strip()
    normalized_value = normalize_wake_text(value)
    normalized_wake = normalize_wake_text(wake_word)
    wake_length = len(normalized_wake)
    if not normalized_wake or len(normalized_value) < wake_length:
        return None
    wake_syllables = _wake_syllables(normalized_wake)
    consumed = 0
    if len(wake_syllables) == wake_length:
        prefix = normalized_value[:wake_length]
        prefix_syllables = _wake_syllables(prefix)
        if _wake_syllables_match(prefix_syllables, wake_syllables):
            consumed = wake_length
        elif wake_length >= 3:
            # Sensitive microphones often drop one middle syllable.  Do not
            # permit a missing final syllable, as it is usually the start of
            # the command following a shorter wake word.
            short_prefix = normalized_value[: wake_length - 1]
            short_syllables = _wake_syllables(short_prefix)
            if len(short_syllables) == wake_length - 1:
                for missing in range(1, wake_length - 1):
                    candidate = (
                        wake_syllables[:missing]
                        + wake_syllables[missing + 1 :]
                    )
                    if _wake_syllables_match(short_syllables, candidate):
                        consumed = wake_length - 1
                        break
    else:
        # Non-Han or mixed-script wake words keep the simpler same-length
        # pinyin-string comparison.
        wake_pinyin = _wake_pinyin(normalized_wake)
        prefix_pinyin = _wake_pinyin(normalized_value[:wake_length])
        if (
            wake_pinyin
            and prefix_pinyin
            and SequenceMatcher(
                None, prefix_pinyin, wake_pinyin
            ).ratio()
            >= WAKE_FUZZY_THRESHOLD
        ):
            consumed = wake_length
    if not consumed:
        return None
    return _command_after_alnum_prefix(value, consumed)


@dataclass(frozen=True)
class AssistantSettings:
    enabled: bool = False
    wake_word_instances: tuple[WakeWordRoute, ...] = ()
    follow_up_seconds: float = 15.0
    input_device: str = ""
    output_device: str = ""
    memory_enabled: bool = False
    verify_after_wake: bool = True
    voiceprint_threshold: float = 0.45
    voiceprint_model_path: str = ""
    system_prompt: str = DEFAULT_ASSISTANT_SYSTEM_PROMPT
    enable_tools: bool = False
    allow_other_microphone_use: bool = False
    microphone_use_mode: str = "block_all"
    microphone_use_whitelist: tuple[str, ...] = ()
    microphone_use_blacklist: tuple[str, ...] = ()

    @classmethod
    def from_config(cls, config: Any) -> "AssistantSettings":
        whitelist = normalize_microphone_app_list(
            cfg_get(config, "assistant.microphone_use_whitelist", [])
        )
        blacklist = normalize_microphone_app_list(
            cfg_get(config, "assistant.microphone_use_blacklist", [])
        )
        mode = microphone_use_mode_from_config(
            cfg_get(config, "assistant.microphone_use_mode", ""),
            legacy_allow=as_bool(
                cfg_get(
                    config,
                    "assistant.allow_other_microphone_use",
                    False,
                ),
                False,
            ),
            whitelist=whitelist,
            blacklist=blacklist,
        )
        return cls(
            enabled=as_bool(
                cfg_get(config, "assistant.enabled", False), False
            ),
            wake_word_instances=parse_wake_word_routes(
                cfg_get(config, "assistant.wake_word_instances", [])
            ),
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
            verify_after_wake=as_bool(
                cfg_get(config, "assistant.verify_after_wake", True), True
            ),
            enable_tools=as_bool(
                cfg_get(config, "assistant.enable_tools", False), False
            ),
            allow_other_microphone_use=mode in {"allow_all", "blacklist"},
            microphone_use_mode=mode,
            microphone_use_whitelist=whitelist,
            microphone_use_blacklist=blacklist,
            voiceprint_threshold=as_float(
                cfg_get(config, "assistant.voiceprint_threshold", 0.45),
                0.45,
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
        self._voiceprint_retry_token = ""
        self._mic_batch_token = ""
        self._mic_batch_samples: list[Any] = []
        self._verify_disable_tokens: dict[str, float] = {}
        self._diagnostics: deque[dict[str, Any]] = deque(maxlen=40)
        self._tool_driver: Any | None = None
        self._tool_names: tuple[str, ...] = ()
        self._tool_error = ""
        self._agent_runner: Any | None = None
        self._capability_mode = "off"
        self._active_target_key = ""
        self._target_snapshots: dict[str, OwnerEventSnapshot] = {}
        self._target_agent_runners: dict[str, Any] = {}
        self._target_tool_drivers: dict[str, Any] = {}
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
            self._agent_runner = None
            self._capability_mode = "off"
            self._suspended_for_call = False
            if self._shutting_down or not self.settings.enabled:
                self._state = "disabled"
                return False
            if self.call_manager is not None and self._is_call_active():
                self._suspended_for_call = True
                self._state = "suspended_for_call"
                return False
            problem = validate_wake_word_routes(
                self.settings.wake_word_instances
            )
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
            self._target_agent_runners = {}
            self._target_tool_drivers = {}
            self._target_snapshots = {}
            # Every wake word has an instance target.  Use the first
            # resolvable routed instance as the initial session identity;
            # before the first wake it only supplies defaults for TTS/persona.
            initial_route = None
            for route in self.settings.wake_word_instances:
                resolved = self._snapshot_for_wake_target(route.instance)
                if resolved is not None:
                    snapshot = resolved
                    initial_route = route
                    break
            if initial_route is None and snapshot is None:
                snapshot = self._tool_owner_snapshot(None, owner_qq)
            self._active_target_key = (
                initial_route.instance
                if initial_route is not None
                else (
                    snapshot.self_id
                    if snapshot is not None and snapshot.self_id
                    else ""
                )
            )
            if self._active_target_key and snapshot is not None:
                self._target_snapshots[self._active_target_key] = snapshot
            if self.settings.enable_tools:
                tool_snapshot = self._tool_owner_snapshot(snapshot, owner_qq)
                if tool_snapshot is None:
                    self._tool_error = (
                        "已开启完整能力，但缺少主人 QQ 身份，无法创建 Agent 上下文。"
                    )
                else:
                    self._agent_runner = build_assistant_agent_runner(
                        context=self.context,
                        snapshot=tool_snapshot,
                        owner_qq=owner_qq,
                    )
                    if self._agent_runner is not None:
                        self._capability_mode = "full_agent"
                        if self._active_target_key:
                            self._target_agent_runners[
                                self._active_target_key
                            ] = self._agent_runner
                        logger.info(
                            "[voice-assistant] AstrBot 完整 Agent 能力已开启"
                            "（沿用当前主人会话的人格、历史、工具、技能与 hooks）"
                        )
                    else:
                        # Compatibility fallback for hosts without the public
                        # AgentService API or without a usable owner platform.
                        self._tool_driver = build_assistant_tool_driver(
                            context=self.context,
                            snapshot=tool_snapshot,
                            owner_qq=owner_qq,
                        )
                        if self._tool_driver is not None:
                            self._tool_names = self._tool_driver.names
                            self._capability_mode = "plugin_mcp"
                            if self._active_target_key:
                                self._target_tool_drivers[
                                    self._active_target_key
                                ] = self._tool_driver
                            self._tool_error = (
                                "AstrBot Agent Runtime 不可用，已降级为仅插件 / MCP 工具。"
                            )
                        else:
                            self._tool_error = (
                                "已开启完整能力，但当前没有可用的 AstrBot Agent 或工具。"
                            )
                if self._tool_error and self._capability_mode != "plugin_mcp":
                    logger.warning("[voice-assistant] %s", self._tool_error)
                elif self._capability_mode == "plugin_mcp":
                    logger.warning("[voice-assistant] %s", self._tool_error)
                elif self._capability_mode == "full_agent":
                    logger.info(
                        "[voice-assistant] 完整能力模式：沿用 AstrBot Agent 配置"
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
                        if self._agent_runner is None
                        else None
                    ),
                    owner_snapshot=snapshot,
                    llm_tools=None,
                    assistant_tool_driver=self._tool_driver,
                    assistant_agent_runner=self._agent_runner,
                    hangup_callback=None,
                    weight_manager=None,
                    instance_id=(
                        self._active_target_key or "assistant"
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
            try:
                await self._sync_other_microphone_capture()
            except Exception as exc:
                logger.warning(
                    "[voice-assistant] 初始化麦克风占用采集门控失败（%s）",
                    type(exc).__name__,
                )
            return True

    async def stop(self, *, reason: str = "") -> bool:
        async with self._lifecycle_lock:
            session = self.session
            self.session = None
            self._tool_driver = None
            self._tool_names = ()
            self._tool_error = ""
            self._agent_runner = None
            self._capability_mode = "off"
            self._active_target_key = ""
            self._target_snapshots = {}
            self._target_agent_runners = {}
            self._target_tool_drivers = {}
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

    def _other_microphone_gate(self) -> tuple[bool, str]:
        return resolve_other_microphone_use(
            self._other_microphone_users(),
            self.settings.microphone_use_mode,
            self.settings.microphone_use_whitelist,
            self.settings.microphone_use_blacklist,
        )

    async def _sync_other_microphone_capture(self) -> None:
        """Close or reopen the real microphone capture for the active rule.

        The monitor calls this while the assistant is running.  Pausing the
        capture device via the session keeps the session's conversation state
        and history while ensuring no samples are read during a blocked period.
        """

        session = self.session
        if (
            session is None
            or not session.running
            or session.closed
            or self._suspended_for_call
        ):
            return
        if self.settings.microphone_use_mode == "allow_all":
            allowed, rule = True, "allow_all"
        else:
            allowed, rule = self._other_microphone_gate()
        if not allowed and not session.capture_paused:
            try:
                if await session.pause_capture():
                    logger.info(
                        "[voice-assistant] 其他应用占用麦克风且当前规则不允许采集，"
                        "已关闭麦克风采集（%s）",
                        rule,
                    )
            except Exception as exc:
                logger.warning(
                    "[voice-assistant] 暂停麦克风采集失败（%s）",
                    type(exc).__name__,
                )
        elif allowed and session.capture_paused:
            try:
                if await session.resume_capture():
                    logger.info(
                        "[voice-assistant] 其他应用占用麦克风规则已允许采集，"
                        "已恢复麦克风采集"
                    )
            except Exception as exc:
                logger.warning(
                    "[voice-assistant] 恢复麦克风采集失败（%s）",
                    type(exc).__name__,
                )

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
                if (
                    self.session is not None
                    and not self._suspended_for_call
                    and self.settings.enabled
                ):
                    await self._sync_other_microphone_capture()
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

    def _match_wake_command(
        self, transcript: str
    ) -> tuple[str | None, str | None, str | None]:
        """Return (matched wake word, target instance, command or "")."""

        candidates = [
            (route.wake_word, route.instance)
            for route in self.settings.wake_word_instances
        ]
        # Prefer the longest matching word so "你好助手二" is not consumed by
        # a shorter "你好助手" mapping.
        candidates.sort(
            key=lambda item: len(normalize_wake_text(item[0])), reverse=True
        )
        for wake_word, instance in candidates:
            command = wake_command_from_text(transcript, wake_word)
            if command is not None:
                return wake_word, instance, command
        for wake_word, instance in candidates:
            command = wake_command_from_fuzzy_text(transcript, wake_word)
            if command is not None:
                logger.debug("[voice-assistant] 唤醒词近音匹配命中")
                return wake_word, instance, command
        return None, None, None

    def _other_microphone_users(self) -> list[str]:
        try:
            return other_microphone_users()
        except Exception:
            return []

    def _snapshot_for_wake_target(
        self, instance_key: str
    ) -> OwnerEventSnapshot | None:
        cached = self._target_snapshots.get(instance_key)
        if cached is not None:
            return cached
        manager = self.call_manager
        if manager is None:
            return None
        resolver = getattr(manager, "owner_snapshot_for_instance", None)
        snapshot = None
        if callable(resolver):
            try:
                snapshot = resolver(instance_key)
            except Exception:
                snapshot = None
        if snapshot is None:
            fallback = getattr(manager, "_owner_snapshot_from_platform", None)
            if callable(fallback):
                try:
                    snapshot = fallback(instance_key)
                except Exception:
                    snapshot = None
        if snapshot is not None:
            owner_qq = str(
                cfg_get(self.config, "owner_qq", "") or ""
            ).strip()
            if owner_qq and not snapshot.sender_id:
                snapshot = snapshot.with_fallback(owner_qq)
            self._target_snapshots[instance_key] = snapshot
        return snapshot

    async def _activate_wake_target(self, instance_key: str) -> bool:
        """Switch session context to the mapped bot instance, if needed."""

        target_key = str(instance_key or "").strip()
        if not target_key:
            return False
        if target_key == self._active_target_key:
            return True
        snapshot = self._snapshot_for_wake_target(target_key)
        if snapshot is None:
            message = "唤醒词映射的机器人实例不可用，已忽略本轮"
            self._diagnostics.append(
                {
                    "time": time.time(),
                    "level": "WARNING",
                    "message": message,
                }
            )
            logger.warning("[voice-assistant] %s", message)
            return False
        session = self.session
        if session is None:
            return False
        owner_qq = str(cfg_get(self.config, "owner_qq", "") or "").strip()
        agent_runner = None
        tool_driver = None
        if self._capability_mode == "full_agent":
            agent_runner = self._target_agent_runners.get(target_key)
            if agent_runner is None:
                agent_runner = build_assistant_agent_runner(
                    context=self.context,
                    snapshot=snapshot,
                    owner_qq=owner_qq,
                )
                if agent_runner is None:
                    logger.warning(
                        "[voice-assistant] 无法为实例切换完整 Agent 能力"
                    )
                    return False
                self._target_agent_runners[target_key] = agent_runner
        elif self._capability_mode == "plugin_mcp":
            tool_driver = self._target_tool_drivers.get(target_key)
            if tool_driver is None:
                tool_driver = build_assistant_tool_driver(
                    context=self.context,
                    snapshot=snapshot,
                    owner_qq=owner_qq,
                )
                if tool_driver is None:
                    logger.warning(
                        "[voice-assistant] 无法为实例切换插件 / MCP 工具"
                    )
                    return False
                self._target_tool_drivers[target_key] = tool_driver
        try:
            await session.select_assistant_instance(
                snapshot=snapshot,
                instance_id=target_key,
                agent_runner=agent_runner,
                tool_driver=tool_driver,
            )
        except Exception as exc:
            logger.warning(
                "[voice-assistant] 切换机器人实例失败（%s）",
                type(exc).__name__,
            )
            return False
        self._active_target_key = target_key
        if agent_runner is not None:
            self._agent_runner = agent_runner
        if tool_driver is not None:
            self._tool_driver = tool_driver
            self._tool_names = tool_driver.names
        return True

    async def _check_utterance(
        self, utterance: Utterance, transcript: str
    ) -> str | None:
        """Admit only a voiceprint-verified wake word or command."""

        now = time.monotonic()
        self._expire_awake()
        if self.settings.microphone_use_mode != "allow_all":
            other_allowed, other_rule = resolve_other_microphone_use(
                self._other_microphone_users(),
                self.settings.microphone_use_mode,
                self.settings.microphone_use_whitelist,
                self.settings.microphone_use_blacklist,
            )
            if not other_allowed:
                logger.debug(
                    "[voice-assistant] 其他应用正在使用麦克风，"
                    "按麦克风占用模式忽略本轮（%s）",
                    other_rule,
                )
                return None
        awake = self._state == "awake" and now < self._awake_until
        matched_wake, wake_target, wake_command = self._match_wake_command(
            transcript
        )
        if not awake and matched_wake is None:
            return None
        # The wake word is always verified.  Only follow-up commands in an
        # already-awakened window can skip verification, and only when the user
        # explicitly opted out after the warning countdown.
        requires_voiceprint = (
            matched_wake is not None or self.settings.verify_after_wake
        )
        if requires_voiceprint:
            if not await self._speaker_allowed(utterance):
                # Verification failures are deliberately silent and are
                # neither retained nor logged.  Drop back to standby on a
                # failed phrase.
                self._awake_until = 0.0
                if self._state == "awake":
                    self._state = "standby"
                return None
        if matched_wake is not None and not await self._activate_wake_target(
            wake_target or ""
        ):
            self._awake_until = 0.0
            if self._state in {"awake", "processing"}:
                self._state = "standby"
            return None
        command = (
            wake_command if matched_wake is not None else transcript.strip()
        )
        if not command:
            self._awake_until = now + self.settings.follow_up_seconds
            self._state = "awake"
            logger.info("[voice-assistant] 声纹验证通过，等待指令")
            return None
        self._state = "processing"
        self._awake_until = now + self.settings.follow_up_seconds
        if requires_voiceprint:
            logger.info("[voice-assistant] 声纹验证通过，处理指令")
        else:
            logger.info(
                "[voice-assistant] 处于已唤醒的追问窗口，声纹复核已关闭，处理指令"
            )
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
        # The full AstrBot Agent runtime persists its own conversation turns;
        # adding the plugin's call-style writeback here would duplicate them.
        if self.settings.memory_enabled and not outcome.get("agent_managed"):
            self._schedule_memory_write(outcome)

    def _schedule_memory_write(self, outcome: dict[str, Any]) -> None:
        writeback = self._writeback
        if writeback is None:
            return
        session = self.session
        snapshot = (
            getattr(session, "owner_snapshot", None)
            if session is not None
            else None
        )
        if snapshot is None:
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
    def _clear_mic_batch(self) -> None:
        self._mic_batch_token = ""
        self._mic_batch_samples.clear()

    def issue_voiceprint_consent(self) -> dict[str, Any]:
        now = time.monotonic()
        # Re-opening the dialog invalidates any earlier consent that was not
        # confirmed.  It also makes a page refresh restart the 10-second wait.
        self._consent_tokens.clear()
        self._voiceprint_retry_token = ""
        self._clear_mic_batch()
        token = uuid.uuid4().hex
        self._consent_tokens[token] = now
        return {
            "token": token,
            "wait_seconds": VOICEPRINT_CONSENT_WAIT_SECONDS,
            "expires_seconds": int(VOICEPRINT_CONSENT_TTL_SECONDS),
        }

    def _rotate_voiceprint_retry_token(self, issued: float) -> str:
        """Issue a fresh retry token tied to the original consent expiry."""

        token = uuid.uuid4().hex
        self._consent_tokens.clear()
        self._consent_tokens[token] = issued
        self._voiceprint_retry_token = token
        return token

    def _voiceprint_retry_status(self) -> dict[str, Any]:
        token = self._voiceprint_retry_token
        issued = self._consent_tokens.get(token) if token else None
        if issued is None:
            self._voiceprint_retry_token = ""
            return {"available": False, "token": "", "expires_seconds": 0}
        remaining = VOICEPRINT_CONSENT_TTL_SECONDS - (time.monotonic() - issued)
        if remaining <= 0:
            self._consent_tokens.pop(token, None)
            self._voiceprint_retry_token = ""
            return {"available": False, "token": "", "expires_seconds": 0}
        return {
            "available": True,
            "token": token,
            "expires_seconds": max(0, int(remaining)),
        }

    def _validate_voiceprint_consent(self, token: str) -> float:
        issued = self._consent_tokens.get(token)
        if issued is None:
            raise VoiceprintError("声纹授权已失效，请重新打开授权提示框")
        elapsed = time.monotonic() - issued
        if elapsed < VOICEPRINT_CONSENT_WAIT_SECONDS:
            remaining = int(VOICEPRINT_CONSENT_WAIT_SECONDS - elapsed) + 1
            raise VoiceprintError(
                f"请先阅读授权说明，倒计时结束前不能开始录制（还需 {remaining} 秒）"
            )
        if elapsed > VOICEPRINT_CONSENT_TTL_SECONDS:
            self._consent_tokens.pop(token, None)
            if self._voiceprint_retry_token == token:
                self._voiceprint_retry_token = ""
            if self._mic_batch_token == token:
                self._clear_mic_batch()
            raise VoiceprintError("声纹授权已过期，请重新打开授权提示框")
        return issued

    async def record_voiceprint_mic_sample(
        self, token: str
    ) -> dict[str, Any]:
        """Record one 5-second microphone clip into the pending multi-clip batch.

        The batch is extracted only by ``finish_voiceprint_mic_enrollment``.
        All clips stay in memory; the consent token stays valid for the whole
        batch until the original consent expiry time.
        """

        token = str(token or "").strip()
        issued = self._validate_voiceprint_consent(token)
        if self._mic_batch_token and self._mic_batch_token != token:
            raise VoiceprintError(
                "当前有未完成的多段麦克风录入，请先完成或取消"
            )
        if (
            self._mic_batch_token == token
            and len(self._mic_batch_samples) >= VOICEPRINT_MIC_BATCH_MAX_CLIPS
        ):
            raise VoiceprintError(
                f"最多录入 {VOICEPRINT_MIC_BATCH_MAX_CLIPS} 段，"
                "请确认不再录入并提取声纹"
            )
        if self._enrolling:
            raise VoiceprintError("当前正在处理另一次声纹录入")
        async with self._enrollment_lock:
            issued = self._validate_voiceprint_consent(token)
            if self._mic_batch_token and self._mic_batch_token != token:
                raise VoiceprintError(
                    "当前有未完成的多段麦克风录入，请先完成或取消"
                )
            if (
                self._mic_batch_token == token
                and len(self._mic_batch_samples)
                >= VOICEPRINT_MIC_BATCH_MAX_CLIPS
            ):
                raise VoiceprintError(
                    f"最多录入 {VOICEPRINT_MIC_BATCH_MAX_CLIPS} 段，"
                    "请确认不再录入并提取声纹"
                )
            if self._enrolling:
                raise VoiceprintError("当前正在处理另一次声纹录入")
            self._enrolling = True
            was_running = self.session is not None
            recorded = False
            try:
                if was_running:
                    await self.stop(reason="voiceprint_enrollment")
                samples = await asyncio.to_thread(
                    record_voiceprint_audio,
                    VOICEPRINT_ENROLL_SECONDS,
                    device_name=self.settings.input_device,
                )
                voiced_ms = await asyncio.to_thread(
                    voiced_milliseconds, samples
                )
                if voiced_ms < 500:
                    raise VoiceprintError(
                        "没有检测到足够清晰的语音，请靠近麦克风后重新录入"
                    )
                if self._mic_batch_token != token:
                    self._mic_batch_token = token
                    self._mic_batch_samples = []
                self._mic_batch_samples.append(samples)
                recorded = True
                if self._voiceprint_retry_token == token:
                    self._voiceprint_retry_token = ""
                self.last_error = ""
                count = len(self._mic_batch_samples)
                return {
                    "token": token,
                    "count": count,
                    "max_clips": VOICEPRINT_MIC_BATCH_MAX_CLIPS,
                    "clip_seconds": VOICEPRINT_ENROLL_SECONDS,
                    "total_seconds": count * VOICEPRINT_ENROLL_SECONDS,
                }
            finally:
                self._enrolling = False
                if (
                    not recorded
                    and self._mic_batch_token != token
                    and token in self._consent_tokens
                ):
                    # Keep the previous "retry without another countdown"
                    # behavior when the very first clip of a batch failed.
                    self._rotate_voiceprint_retry_token(issued)
                if (
                    was_running
                    and self.settings.enabled
                    and not self._shutting_down
                ):
                    await self.start()

    async def finish_voiceprint_mic_enrollment(
        self, token: str
    ) -> dict[str, Any]:
        """Average pending mic clips and save the one local voiceprint."""

        token = str(token or "").strip()
        self._validate_voiceprint_consent(token)
        if (
            self._mic_batch_token != token
            or not self._mic_batch_samples
        ):
            raise VoiceprintError(
                "还没有可提取的麦克风录音，请先录入至少 1 段"
            )
        if self._enrolling:
            raise VoiceprintError("当前正在处理另一次声纹录入")
        async with self._enrollment_lock:
            self._validate_voiceprint_consent(token)
            if (
                self._mic_batch_token != token
                or not self._mic_batch_samples
            ):
                raise VoiceprintError(
                    "还没有可提取的麦克风录音，请先录入至少 1 段"
                )
            if self._enrolling:
                raise VoiceprintError("当前正在处理另一次声纹录入")
            self._enrolling = True
            was_running = self.session is not None
            try:
                if was_running:
                    await self.stop(reason="voiceprint_enrollment")
                embedder = await self._get_embedder()
                embeddings: list[Any] = []
                for sample in list(self._mic_batch_samples):
                    embedding = await asyncio.to_thread(
                        embedder.embed, sample, VOICEPRINT_SAMPLE_RATE
                    )
                    embeddings.append(embedding)
                combined = combine_voiceprint_embeddings(embeddings)
                count = len(embeddings)
                self.voiceprints.save(combined)
                self._consent_tokens.pop(token, None)
                self._voiceprint_retry_token = ""
                self._clear_mic_batch()
                self._awake_until = 0.0
                logger.info(
                    "[voice-assistant] 本地声纹已保存"
                    "（来源=麦克风多段，数量=%d，维度=%d）",
                    count,
                    int(combined.size),
                )
                return {
                    "saved": True,
                    "dimension": int(combined.size),
                    "created_at": self.voiceprints.load_metadata().get(
                        "created_at"
                    ),
                    "source": "microphone_batch",
                    "clip_count": count,
                    "duration_seconds": count * VOICEPRINT_ENROLL_SECONDS,
                }
            finally:
                self._enrolling = False
                # On failure the pending in-memory clips and consent remain
                # valid at the original expiry time so finish can be retried.
                if (
                    was_running
                    and self.settings.enabled
                    and not self._shutting_down
                ):
                    await self.start()

    async def cancel_voiceprint_mic_enrollment(
        self, token: str
    ) -> dict[str, Any]:
        """Discard pending microphone clips and invalidate their consent."""

        token = str(token or "").strip()
        if self._mic_batch_token and self._mic_batch_token != token:
            raise VoiceprintError(
                "出现未匹配的麦克风录入会话，请重新打开授权提示框"
            )
        if self._enrolling:
            raise VoiceprintError("当前正在处理声纹录入，暂时无法取消")
        async with self._enrollment_lock:
            if self._mic_batch_token and self._mic_batch_token != token:
                raise VoiceprintError(
                    "出现未匹配的麦克风录入会话，请重新打开授权提示框"
                )
            discarded = len(self._mic_batch_samples)
            self._clear_mic_batch()
            self._consent_tokens.pop(token, None)
            if self._voiceprint_retry_token == token:
                self._voiceprint_retry_token = ""
            return {
                "cancelled": True,
                "discarded_clips": discarded,
            }

    async def enroll_voiceprint(self, token: str) -> dict[str, Any]:
        token = str(token or "").strip()
        issued = self._consent_tokens.get(token)
        if issued is None:
            raise VoiceprintError("声纹授权已失效，请重新打开授权提示框")
        elapsed = time.monotonic() - issued
        if elapsed < VOICEPRINT_CONSENT_WAIT_SECONDS:
            remaining = int(VOICEPRINT_CONSENT_WAIT_SECONDS - elapsed) + 1
            raise VoiceprintError(
                f"请先阅读授权说明，倒计时结束前不能开始录制（还需 {remaining} 秒）"
            )
        if elapsed > VOICEPRINT_CONSENT_TTL_SECONDS:
            self._consent_tokens.pop(str(token), None)
            if self._voiceprint_retry_token == token:
                self._voiceprint_retry_token = ""
            raise VoiceprintError("声纹授权已过期，请重新打开授权提示框")
        if self._enrolling:
            raise VoiceprintError("当前正在处理另一次声纹录入")
        async with self._enrollment_lock:
            issued = self._consent_tokens.get(token)
            if issued is None:
                raise VoiceprintError("声纹授权已失效，请重新打开授权提示框")
            if time.monotonic() - issued > VOICEPRINT_CONSENT_TTL_SECONDS:
                self._consent_tokens.pop(token, None)
                if self._voiceprint_retry_token == token:
                    self._voiceprint_retry_token = ""
                raise VoiceprintError("声纹授权已过期，请重新打开授权提示框")
            if self._enrolling:
                raise VoiceprintError("当前正在处理另一次声纹录入")
            self._enrolling = True
            was_running = self.session is not None
            self.last_error = ""
            samples = None
            saved = False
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
                        "没有检测到足够清晰的语音，请靠近麦克风后重新录入"
                    )
                embedding = await asyncio.to_thread(
                    embedder.embed, samples, VOICEPRINT_SAMPLE_RATE
                )
                self.voiceprints.save(embedding)
                self._consent_tokens.pop(token, None)
                self._voiceprint_retry_token = ""
                saved = True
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
                if not saved and self._consent_tokens.get(token) is not None:
                    self._rotate_voiceprint_retry_token(issued)
                if (
                    was_running
                    and self.settings.enabled
                    and not self._shutting_down
                ):
                    await self.start()

    async def enroll_voiceprint_from_files(
        self, token: str, files: list[str]
    ) -> dict[str, Any]:
        """Extract and average voiceprints from user-selected audio files.

        Sources are read-only and never copied or deleted.  Only the combined
        normalized embedding is written to the local voiceprint store.
        """

        token = str(token or "").strip()
        issued = self._consent_tokens.get(token)
        if issued is None:
            raise VoiceprintError("声纹授权已失效，请重新打开授权提示框")
        elapsed = time.monotonic() - issued
        if elapsed < VOICEPRINT_CONSENT_WAIT_SECONDS:
            remaining = int(VOICEPRINT_CONSENT_WAIT_SECONDS - elapsed) + 1
            raise VoiceprintError(
                f"请先阅读授权说明，倒计时结束前不能开始读取（还需 {remaining} 秒）"
            )
        if elapsed > VOICEPRINT_CONSENT_TTL_SECONDS:
            self._consent_tokens.pop(token, None)
            if self._voiceprint_retry_token == token:
                self._voiceprint_retry_token = ""
            raise VoiceprintError("声纹授权已过期，请重新打开授权提示框")
        if self._enrolling:
            raise VoiceprintError("当前正在处理另一次声纹录入")

        if not isinstance(files, (list, tuple)):
            files = []
        paths: list[Path] = []
        seen: set[str] = set()
        for raw_path in files:
            text = str(raw_path or "").strip()
            if not text:
                continue
            source = Path(text).expanduser()
            try:
                key = str(source.resolve())
            except OSError:
                key = str(source)
            if key in seen:
                continue
            seen.add(key)
            paths.append(source)
        if not paths:
            raise VoiceprintError("请先选择至少 1 条用于声纹提取的音频文件")
        if len(paths) > VOICEPRINT_MAX_FILES:
            raise VoiceprintError(
                f"最多选择 {VOICEPRINT_MAX_FILES} 条音频文件"
            )

        async with self._enrollment_lock:
            issued = self._consent_tokens.get(token)
            if issued is None:
                raise VoiceprintError("声纹授权已失效，请重新打开授权提示框")
            if time.monotonic() - issued > VOICEPRINT_CONSENT_TTL_SECONDS:
                self._consent_tokens.pop(token, None)
                if self._voiceprint_retry_token == token:
                    self._voiceprint_retry_token = ""
                raise VoiceprintError("声纹授权已过期，请重新打开授权提示框")
            if self._enrolling:
                raise VoiceprintError("当前正在处理另一次声纹录入")
            self._enrolling = True
            was_running = self.session is not None
            self.last_error = ""
            embeddings: list[Any] = []
            total_duration = 0.0
            saved = False
            try:
                if was_running:
                    await self.stop(reason="voiceprint_enrollment")
                embedder = await self._get_embedder()
                for source in paths:
                    pcm, duration = await asyncio.to_thread(
                        load_voiceprint_file_samples, source
                    )
                    total_duration += float(duration)
                    if total_duration > VOICEPRINT_FILE_TOTAL_MAX_SECONDS:
                        raise VoiceprintError(
                            "所选音频总时长超过 "
                            f"{VOICEPRINT_FILE_TOTAL_MAX_SECONDS:g} 秒限制"
                        )
                    voiced_ms = await asyncio.to_thread(
                        voiced_milliseconds, pcm
                    )
                    if voiced_ms < VOICEPRINT_FILE_MIN_VOICED_MS:
                        raise VoiceprintError(
                            f"音频文件「{source.name}」中没有检测到足够的"
                            "清晰语音，请换用清晰且主要只有您本人的语音"
                        )
                    embedding = await asyncio.to_thread(
                        embedder.embed, pcm, VOICEPRINT_SAMPLE_RATE
                    )
                    embeddings.append(embedding)
                combined = combine_voiceprint_embeddings(embeddings)
                self.voiceprints.save(combined)
                self._consent_tokens.pop(token, None)
                self._voiceprint_retry_token = ""
                saved = True
                self._awake_until = 0.0
                logger.info(
                    "[voice-assistant] 本地声纹已保存"
                    "（来源=音频文件，数量=%d，维度=%d）",
                    len(embeddings),
                    int(combined.size),
                )
                return {
                    "saved": True,
                    "dimension": int(combined.size),
                    "created_at": self.voiceprints.load_metadata().get(
                        "created_at"
                    ),
                    "source": "files",
                    "file_count": len(embeddings),
                    "duration_seconds": round(total_duration, 3),
                }
            finally:
                embeddings.clear()
                self._enrolling = False
                if not saved:
                    # File enrollment is consumed after a failed attempt;
                    # choosing corrected files requires a fresh consent.
                    self._consent_tokens.pop(token, None)
                    if self._voiceprint_retry_token == token:
                        self._voiceprint_retry_token = ""
                if (
                    was_running
                    and self.settings.enabled
                    and not self._shutting_down
                ):
                    await self.start()

    async def delete_voiceprint(self) -> bool:
        async with self._enrollment_lock:
            self._consent_tokens.clear()
            self._voiceprint_retry_token = ""
            self._clear_mic_batch()
            self._awake_until = 0.0
            if self._state == "awake":
                self._state = "standby"
            return self.voiceprints.delete()

    # ------------------------------------------- follow-up verification consent
    def issue_verify_after_wake_disable_consent(self) -> dict[str, Any]:
        # Re-opening the warning invalidates earlier unconsumed confirmations.
        now = time.monotonic()
        self._verify_disable_tokens.clear()
        token = uuid.uuid4().hex
        self._verify_disable_tokens[token] = now
        return {
            "token": token,
            "wait_seconds": VERIFY_AFTER_WAKE_DISABLE_WAIT_SECONDS,
            "expires_seconds": VERIFY_AFTER_WAKE_DISABLE_CONSENT_TTL_SECONDS,
        }

    def consume_verify_after_wake_disable_consent(self, token: str) -> None:
        token = str(token or "").strip()
        issued = self._verify_disable_tokens.get(token)
        if issued is None:
            raise AssistantConsentError(
                "关闭提示已失效，请重新勾选关闭并阅读风险警示。"
            )
        elapsed = time.monotonic() - issued
        if elapsed < VERIFY_AFTER_WAKE_DISABLE_WAIT_SECONDS:
            remaining = int(
                VERIFY_AFTER_WAKE_DISABLE_WAIT_SECONDS - elapsed
            ) + 1
            raise AssistantConsentError(
                f"请先阅读风险警示，倒计时结束前不能确认关闭（还需 {remaining} 秒）"
            )
        if elapsed > VERIFY_AFTER_WAKE_DISABLE_CONSENT_TTL_SECONDS:
            self._verify_disable_tokens.pop(token, None)
            raise AssistantConsentError(
                "关闭确认已过期，请重新勾选关闭并阅读风险警示。"
            )
        self._verify_disable_tokens.pop(token, None)

    # --------------------------------------------------------------------- status
    def _instance_choices(self) -> list[dict[str, str]]:
        instances = getattr(self.call_manager, "instances", None)
        if not isinstance(instances, dict):
            return []
        choices: list[dict[str, str]] = []
        for key, state in instances.items():
            clean_key = str(key or "").strip()
            if not clean_key:
                continue
            label = str(
                getattr(state, "display_name", "")
                or getattr(state, "self_id", "")
                or clean_key
            )
            choices.append(
                {
                    "key": clean_key,
                    "label": label,
                    "self_id": str(getattr(state, "self_id", "") or ""),
                }
            )
        return choices

    def _effective_state(self) -> str:
        self._expire_awake()
        return self._state

    def status(self) -> dict[str, Any]:
        metadata = self.voiceprints.load_metadata()
        retry = self._voiceprint_retry_status()
        stt_id = str(
            cfg_get(self.config, "providers.stt_provider_id", "") or ""
        ).strip()
        other_microphone_apps = self._other_microphone_users()
        (
            other_microphone_allowed,
            other_microphone_rule,
        ) = resolve_other_microphone_use(
            other_microphone_apps,
            self.settings.microphone_use_mode,
            self.settings.microphone_use_whitelist,
            self.settings.microphone_use_blacklist,
        )
        return {
            "enabled": bool(self.settings.enabled),
            "running": self.running,
            "state": self._effective_state(),
            "wake_word_instances": [
                {"wake_word": route.wake_word, "instance": route.instance}
                for route in self.settings.wake_word_instances
            ],
            "wake_word_instances_warning": wake_word_routes_warning(
                self.settings.wake_word_instances
            ),
            "active_target_key": self._active_target_key,
            "instance_choices": self._instance_choices(),
            "follow_up_seconds": self.settings.follow_up_seconds,
            "awake_remaining_seconds": (
                max(0.0, self._awake_until - time.monotonic())
                if self._awake_until
                else 0.0
            ),
            "memory_enabled": bool(self.settings.memory_enabled),
            "verify_after_wake": bool(self.settings.verify_after_wake),
            "verify_after_wake_disable_wait_seconds": (
                VERIFY_AFTER_WAKE_DISABLE_WAIT_SECONDS
            ),
            "tools_enabled": bool(self.settings.enable_tools),
            "allow_other_microphone_use": bool(
                self.settings.allow_other_microphone_use
            ),
            "microphone_use_mode": self.settings.microphone_use_mode,
            "microphone_use_whitelist": list(
                self.settings.microphone_use_whitelist
            ),
            "microphone_use_blacklist": list(
                self.settings.microphone_use_blacklist
            ),
            "other_microphone_apps": other_microphone_apps,
            "other_microphone_allowed": other_microphone_allowed,
            "other_microphone_rule": other_microphone_rule,
            "microphone_capture_paused": bool(
                self.session is not None and self.session.capture_paused
            ),
            "tools_active": (
                self._agent_runner is not None or self._tool_driver is not None
            ),
            "capability_mode": self._capability_mode,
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
            "voiceprint_threshold": float(self.settings.voiceprint_threshold),
            "voiceprint_created_at": metadata.get("created_at"),
            "voiceprint_model_ready": self.model_path.is_file(),
            "voiceprint_model_path": str(self.model_path),
            "consent_wait_seconds": VOICEPRINT_CONSENT_WAIT_SECONDS,
            "enroll_seconds": VOICEPRINT_ENROLL_SECONDS,
            "voiceprint_retry_available": bool(retry["available"]),
            "voiceprint_retry_token": str(retry["token"]),
            "voiceprint_retry_expires_seconds": int(retry["expires_seconds"]),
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
                "verify_after_wake": bool(self.settings.verify_after_wake),
                "tools_enabled": bool(self.settings.enable_tools),
                "tools_active": (
                    self._agent_runner is not None
                    or self._tool_driver is not None
                ),
                "capability_mode": self._capability_mode,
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
