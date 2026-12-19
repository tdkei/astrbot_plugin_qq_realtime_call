"""Provider-agnostic streaming adapter for AstrBot chat providers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any


class LLMStreamError(RuntimeError):
    """Raised when an AstrBot chat provider returns an error response."""


def _response_text(response: Any) -> str:
    text = getattr(response, "completion_text", "")
    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)
    return text


async def iter_llm_text(
    provider: Any,
    messages: list[dict[str, str]],
    system_prompt: str,
    *,
    request_max_retries: int = 1,
    func_tool: Any | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
) -> AsyncIterator[str]:
    """Yield incremental reply text from an AstrBot provider.

    AstrBot's OpenAI/Gemini/Anthropic providers yield incremental chunks with
    ``is_chunk=True`` and then a complete final response. Other providers (or
    test doubles) may only yield the complete response. This adapter handles
    both forms and never emits the final response twice.
    """

    call_kwargs: dict[str, Any] = {
        "contexts": messages,
        "system_prompt": system_prompt,
        "request_max_retries": request_max_retries,
    }
    if func_tool is not None:
        call_kwargs["func_tool"] = func_tool

    def collect_tool_calls(response: Any) -> list[dict[str, Any]]:
        names = getattr(response, "tools_call_name", None) or []
        args = getattr(response, "tools_call_args", None) or []
        ids = getattr(response, "tools_call_ids", None) or []
        calls: list[dict[str, Any]] = []
        for index, name in enumerate(names):
            if not name:
                continue
            calls.append(
                {
                    "name": str(name),
                    "args": args[index] if index < len(args) else {},
                    "id": str(ids[index]) if index < len(ids) else "",
                }
            )
        return calls

    stream_method = getattr(provider, "text_chat_stream", None)
    if callable(stream_method):
        yielded_chunk = False
        final_text = ""
        tool_call_seen = False
        try:
            stream = stream_method(**call_kwargs)
            async for response in stream:
                role = getattr(response, "role", "assistant")
                text = _response_text(response)
                if role == "err":
                    raise LLMStreamError(text or "LLM 返回了错误响应")
                # Anthropic emits a tool-call chunk at content_block_stop and
                # also includes the call in the final non-chunk response.
                # Collect only final responses so the call is never executed
                # twice.
                calls = (
                    []
                    if getattr(response, "is_chunk", False)
                    else collect_tool_calls(response)
                )
                if calls:
                    tool_call_seen = True
                    if tool_calls is not None:
                        tool_calls.extend(calls)
                    continue
                if role == "tool":
                    # A tool-call result is metadata, not speakable content.
                    tool_call_seen = True
                    continue
                if getattr(response, "is_chunk", False):
                    if text:
                        yielded_chunk = True
                        yield text
                else:
                    final_text = text
        except NotImplementedError:
            if yielded_chunk:
                raise
        else:
            if not yielded_chunk and final_text and not tool_call_seen:
                yield final_text
            return

    # Some providers only implement the non-streaming API.
    chat_method = getattr(provider, "text_chat", None)
    if not callable(chat_method):
        raise LLMStreamError("当前 LLM Provider 不支持 text_chat 或 text_chat_stream")
    response = await chat_method(**call_kwargs)
    role = getattr(response, "role", "assistant")
    text = _response_text(response)
    if role == "err":
        raise LLMStreamError(text or "LLM 返回了错误响应")
    calls = collect_tool_calls(response)
    if calls:
        if tool_calls is not None:
            tool_calls.extend(calls)
        return
    if role == "tool":
        return
    if text:
        yield text
