"""Bridge voice-assistant turns into AstrBot's configured main Agent runtime."""

from __future__ import annotations

import asyncio
from typing import Any

from astrbot.api import logger

from .assistant_tools import build_owner_message_event
from .call_context import OwnerEventSnapshot


class AssistantAgentError(RuntimeError):
    """The configured AstrBot agent did not produce a usable reply."""


class AssistantAgentRunner:
    """Run verified voice input through the owner's current AstrBot Agent."""

    def __init__(
        self,
        *,
        context: Any,
        snapshot: OwnerEventSnapshot,
        owner_qq: str,
    ) -> None:
        self.context = context
        self.snapshot = snapshot
        self.owner_qq = str(owner_qq or snapshot.sender_id or "")

    async def generate(self, transcript: str) -> str:
        agent = getattr(self.context, "agent", None)
        run_turn = getattr(agent, "run_turn", None)
        if not callable(run_turn):
            raise AssistantAgentError("AstrBot Agent Runtime 不可用")
        from astrbot.api.agents import PlainInput, TurnStatus

        event = build_owner_message_event(
            context=self.context,
            snapshot=self.snapshot,
            owner_qq=self.owner_qq,
        )
        try:
            run = await run_turn(
                umo=self.snapshot.umo,
                input_message=[PlainInput(text=str(transcript or ""))],
                send_to_user=False,
                source_event=event,
                metadata={
                    "astrbot_plugin_qq_realtime_call": {
                        "kind": "voice_assistant_turn"
                    }
                },
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "[voice-assistant] 无法启动 AstrBot Agent 回合（%s）",
                type(exc).__name__,
            )
            raise AssistantAgentError("无法启动 AstrBot Agent 回合") from None
        try:
            result = await run.result()
        except asyncio.CancelledError:
            try:
                await run.cancel()
            except Exception:
                pass
            raise
        except Exception as exc:
            logger.warning(
                "[voice-assistant] AstrBot Agent 回合异常（%s）",
                type(exc).__name__,
            )
            raise AssistantAgentError("AstrBot Agent 回合异常") from None
        if result.status != TurnStatus.COMPLETED:
            error = getattr(result, "error", None)
            code = str(getattr(error, "code", "") or "")
            logger.warning(
                "[voice-assistant] AstrBot Agent 未完成本轮回答（status=%s%s）",
                getattr(result.status, "value", result.status),
                f", code={code}" if code else "",
            )
            raise AssistantAgentError("AstrBot Agent 未完成本轮回答")
        text = str(getattr(result, "text", "") or "").strip()
        if not text:
            logger.warning("[voice-assistant] AstrBot Agent 没有返回可朗读文本")
            raise AssistantAgentError("AstrBot Agent 没有返回可朗读文本")
        return text


def build_assistant_agent_runner(
    *,
    context: Any,
    snapshot: OwnerEventSnapshot | None,
    owner_qq: str,
) -> AssistantAgentRunner | None:
    """Return a runner only when the host exposes the programmatic agent API."""

    if snapshot is None or not snapshot.umo:
        return None
    agent = getattr(context, "agent", None)
    if not callable(getattr(agent, "run_turn", None)):
        return None
    get_platform = getattr(context, "get_platform_inst", None)
    try:
        platform = (
            get_platform(snapshot.platform_id) if callable(get_platform) else None
        )
    except Exception:
        platform = None
    if platform is None:
        return None
    return AssistantAgentRunner(
        context=context,
        snapshot=snapshot,
        owner_qq=owner_qq,
    )
