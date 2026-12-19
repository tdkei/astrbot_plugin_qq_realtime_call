"""Serialise local Whisper inference inside the AstrBot process.

OpenAI Whisper's ``model.transcribe`` is not thread-safe. AstrBot's local
Whisper provider runs ``transcribe`` in the default executor, and the audio
provider's ``run_in_executor`` work continues even if the awaiting asyncio
task is cancelled. A cancelled call can therefore leave one transcription
running while the next call starts another one on the same model. On Windows
this can end in a native crash inside ``torch_cpu.dll``.

The guard wraps the shared model's bound ``transcribe`` method with a lock.
Because the wrapper lives on the model instance, it also serialises calls made
by AstrBot's own STT pipeline for the same provider instance.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

logger = logging.getLogger(__name__)

_LOCK_ATTR = "_voice_call_transcribe_serial_lock"
_INSTALL_LOCK = threading.Lock()


def _is_local_whisper(stt_provider: Any) -> bool:
    config = getattr(stt_provider, "provider_config", None)
    if not isinstance(config, dict):
        return False
    provider_type = str(config.get("type") or "").strip().lower()
    return provider_type in {"openai_whisper_selfhost", "whisper_selfhost"}


def ensure_local_whisper_serialized(stt_provider: Any) -> bool:
    """Install a per-model transcription lock and return whether it succeeded."""

    if not _is_local_whisper(stt_provider):
        return False
    model = getattr(stt_provider, "model", None)
    if model is None:
        return False
    with _INSTALL_LOCK:
        if getattr(model, _LOCK_ATTR, None) is not None:
            return True
        original = getattr(model, "transcribe", None)
        if not callable(original):
            return False
        lock = threading.Lock()

        def serialized_transcribe(*args: Any, **kwargs: Any) -> Any:
            with lock:
                return original(*args, **kwargs)

        serialized_transcribe.__name__ = getattr(original, "__name__", "transcribe")
        try:
            setattr(model, "transcribe", serialized_transcribe)
            setattr(model, _LOCK_ATTR, lock)
        except Exception as exc:
            logger.warning(
                "[voice-call] 无法为本地 Whisper 模型安装串行化锁：%s",
                exc,
            )
            return False
    logger.info("[voice-call] 已为本地 Whisper 模型启用串行推理保护")
    return True
