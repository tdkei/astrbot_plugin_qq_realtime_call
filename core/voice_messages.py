"""Optional QQ voice-message fallback: Record -> STT -> LLM -> TTS -> Record."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from .config_utils import as_bool, as_str_list, cfg_get
from .conversation import TurnHistory
from .pipeline import PipelineSettings, collect_text_reply
from .providers import resolve_provider_bundle
from .text_utils import clean_transcript, is_meaningful_transcript, truncate_for_speech

logger = logging.getLogger(__name__)

DEFAULT_VOICE_MESSAGE_PROMPT = (
    "你正在通过 QQ 语音消息与用户对话。用户发来的是语音，你的回答会被合成成语音。"
    "请用自然、口语化的中文，一到两句话回答，不要使用 Markdown、列表、标题、"
    "代码块或表情符号；不要朗读网址。"
)


def _normalise_trigger_text(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).casefold()


class VoiceMessageService:
    """Handle optional voice-message-to-voice-reply conversations."""

    def __init__(self, *, context: Any, config: Any, data_dir: Path) -> None:
        self.context = context
        self.config = config
        self.data_dir = Path(data_dir)
        self.enabled = as_bool(cfg_get(config, "enabled", True), True) and as_bool(
            cfg_get(config, "voice_message.enabled", False), False
        )
        self.allow_groups = as_bool(
            cfg_get(config, "voice_message.allow_groups", False), False
        )
        self.allowed_users = as_str_list(
            cfg_get(config, "voice_message.allowed_users", [])
        )
        self.owner_qq = str(cfg_get(config, "owner_qq", "") or "").strip()
        self._histories: dict[str, tuple[TurnHistory, float]] = {}
        self.settings = PipelineSettings.from_config(config)

    def is_user_allowed(self, sender_id: str) -> bool:
        sender = str(sender_id or "").strip()
        if not sender:
            return False
        allowed = set(self.allowed_users)
        if not allowed and self.owner_qq:
            allowed.add(self.owner_qq)
        return sender in allowed

    def _history_for(self, key: str) -> TurnHistory:
        now = time.time()
        # Expire quiet conversations and bound memory on busy bots.
        for stale_key, (_, updated_at) in list(self._histories.items()):
            if now - updated_at > 2 * 3600:
                self._histories.pop(stale_key, None)
        item = self._histories.get(key)
        if item is not None:
            history = item[0]
            self._histories[key] = (history, now)
            return history
        history = TurnHistory(
            max_messages=self.settings.max_history_messages,
            max_chars=self.settings.max_history_chars,
        )
        if len(self._histories) >= 100:
            oldest = min(self._histories, key=lambda k: self._histories[k][1])
            self._histories.pop(oldest, None)
        self._histories[key] = (history, now)
        return history

    def _system_prompt(self) -> str:
        custom = str(
            cfg_get(self.config, "voice_message.system_prompt", "") or ""
        ).strip()
        return custom or DEFAULT_VOICE_MESSAGE_PROMPT

    async def process_record(
        self,
        *,
        record: Any,
        sender_id: str,
        history_key: str,
        umo: str | None = None,
    ) -> Path:
        """Transcribe, answer and synthesize one voice message.

        Returns the local path of the synthesized reply audio. The caller is
        responsible for placing it in a QQ ``Record`` message.
        """

        started = time.monotonic()
        try:
            audio_path = await record.convert_to_file_path()
        except Exception as exc:
            raise RuntimeError(f"无法读取 QQ 语音消息：{exc}") from exc

        providers = await resolve_provider_bundle(self.context, self.config, umo=umo)
        settings = self.settings
        raw_text = await asyncio.wait_for(
            providers.stt.get_text(str(audio_path)),
            timeout=settings.stt_timeout_seconds,
        )
        transcript = clean_transcript(str(raw_text or ""))
        if not transcript or not is_meaningful_transcript(transcript):
            raise ValueError("没有识别出有效语音内容")
        if settings.log_transcripts:
            logger.info("[voice-call/voice-msg] %s: %s", sender_id, transcript)

        history = self._history_for(history_key)
        history.add_user(transcript)
        reply = await collect_text_reply(
            providers,
            history,
            self._system_prompt(),
            timeout_seconds=settings.tts_timeout_seconds,
        )
        reply = truncate_for_speech(reply, settings.max_reply_chars)
        if not reply:
            raise ValueError("模型没有返回可朗读的文本")
        history.add_assistant(reply)
        audio_file = await asyncio.wait_for(
            providers.tts.get_audio(reply),
            timeout=settings.tts_timeout_seconds,
        )
        if not audio_file:
            raise RuntimeError("TTS Provider 没有返回音频文件路径")

        # Copy the provider-owned temp audio into the plugin data directory so
        # it is still available when AstrBot sends the message. Keep the reply
        # directory bounded and drop old files.
        reply_dir = self.data_dir / "voice_replies"
        reply_dir.mkdir(parents=True, exist_ok=True)
        suffix = Path(str(audio_file)).suffix or ".wav"
        saved = reply_dir / f"{uuid.uuid4().hex}{suffix}"
        await asyncio.to_thread(shutil.copyfile, str(audio_file), str(saved))
        self._cleanup_reply_dir(reply_dir)
        logger.debug(
            "[voice-call/voice-msg] reply ready in %.2fs",
            time.monotonic() - started,
        )
        return saved

    @staticmethod
    def _cleanup_reply_dir(directory: Path, keep_seconds: float = 24 * 3600) -> None:
        cutoff = time.time() - keep_seconds
        try:
            files = sorted(
                directory.iterdir(),
                key=lambda item: item.stat().st_mtime if item.is_file() else 0,
                reverse=True,
            )
        except OSError:
            return
        for index, item in enumerate(files):
            if not item.is_file():
                continue
            try:
                if index >= 200 or item.stat().st_mtime < cutoff:
                    item.unlink(missing_ok=True)
            except OSError:
                pass
