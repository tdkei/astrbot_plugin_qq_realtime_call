"""Conversation state for one call or one voice-message chat."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class TurnHistory:
    """A tiny, bounded chat history made of plain user/assistant messages."""

    max_messages: int = 16
    max_chars: int = 6000
    messages: list[dict[str, str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.max_messages = max(2, int(self.max_messages))
        self.max_chars = max(200, int(self.max_chars))

    def add_user(self, text: str) -> None:
        text = str(text or "").strip()
        if not text:
            return
        self.messages.append({"role": "user", "content": text})
        self._trim()

    def add_assistant(self, text: str) -> None:
        text = str(text or "").strip()
        if not text:
            return
        # Avoid duplicating an assistant message that was already appended by
        # a caller that streams and then finalises the same reply.
        last = self.messages[-1] if self.messages else None
        if last and last.get("role") == "assistant" and last.get("content") == text:
            return
        self.messages.append({"role": "assistant", "content": text})
        self._trim()

    def messages_for_llm(self) -> list[dict[str, str]]:
        return [dict(message) for message in self.messages]

    def clear(self) -> None:
        self.messages.clear()

    def __len__(self) -> int:
        return len(self.messages)

    def _trim(self) -> None:
        while len(self.messages) > self.max_messages:
            self.messages.pop(0)
        while self.messages and self.messages[0].get("role") != "user":
            self.messages.pop(0)

        def total_chars() -> int:
            return sum(len(item.get("content", "")) for item in self.messages)

        # Drop the oldest user/assistant pair until the history fits. Always
        # keep at least the newest user message so the LLM sees the utterance
        # that triggered this turn.
        while total_chars() > self.max_chars and len(self.messages) > 1:
            while self.messages and self.messages[0].get("role") != "user":
                self.messages.pop(0)
            if len(self.messages) <= 1:
                break
            self.messages.pop(0)
            if self.messages and self.messages[0].get("role") == "assistant":
                self.messages.pop(0)
        if len(self.messages) > self.max_messages:
            self.messages = self.messages[-self.max_messages :]
            while self.messages and self.messages[0].get("role") != "user":
                self.messages.pop(0)

    def snapshot(self) -> list[dict[str, Any]]:
        """For diagnostic status output, without exposing full transcripts."""

        return [{"role": item["role"], "chars": len(item["content"])} for item in self.messages]

