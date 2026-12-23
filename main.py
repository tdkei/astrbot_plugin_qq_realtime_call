"""AstrBot plugin: real-time QQ voice calls using STT, LLM and TTS."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Record
from astrbot.api.provider import ProviderRequest
from astrbot.api.star import Context, Star
from astrbot.core.star.star_tools import StarTools

from .core.audio_io import AudioDeviceError
from .core.config_utils import as_bool, cfg_get
from .core.diagnostics import format_audio_devices, run_selftest
from .core.emotion import EmotionRegistry
from .core.intent import wants_call
from .core.llm_tools import (
    HANGUP_TOOL_NAME,
    OUTGOING_CALL_TOOL_NAME,
    hangup_call_tool_enabled,
    hangup_call_tool_exposed,
    outgoing_call_tool_enabled,
    outgoing_call_tool_exposed,
    start_qq_voice_call_tool,
)
from .core.manager import CallError, VoiceCallManager
from .core.providers import ProviderResolutionError
from .core.prompting import configured_include_memory, configured_persona_mode
from .core.voice_assistant import VoiceAssistantManager
from .core.voice_messages import VoiceMessageService

PLUGIN_NAME = "astrbot_plugin_qq_realtime_call"

_HELP_TEXT = """QQ 实时语音通话用法（仅私聊可用）

/voicecall call（或 /语音通话 call）
  通过机器人电脑上的 QQ 给主人拨打电话。主人私聊里直接说“给我打电话”也会触发。
  拨号前请先在机器人 QQ 桌面端打开与主人的独立聊天窗口，并填写 contact_title。

/voicecall listen
  不拨号，直接开始监听通话音频，适合先手动拨通/接听后接管。

/voicecall stop
  停止本地 AI 会话（不替你挂断 QQ 电话）。

/voicecall hangup
  停止会话并尝试点击 QQ 通话窗口的挂断按钮。

/voicecall status
  查看当前会话、Provider、音频设备和 QQ 窗口监视状态。

/voicecall devices
  列出音频设备，便于填写 audio.output_device / loopback_speaker。

/voicecall selftest [文本]
  用 whisper_selfhost 回听 gpt_sovits 生成的音频，验证本地 STT/TTS 链路。

在主人私聊中，LLM 也可以通过 start_qq_voice_call 工具主动发起通话；
可在插件设置里关闭“允许机器人主动拨打 QQ 语音通话”。
通话进行中，LLM 可以通过 end_qq_voice_call 工具结束通话。
人格/记忆与 TTS 情绪参考音频配置见 README。
在 AstrBot WebUI 的“扩展功能”中打开“通话控制台”，可查看实时状态、
管理 TTS profile、导入参考音频与试听。控制台也提供可选的桌面语音助手：
自定义唤醒词、本地声纹授权录入、删除与状态查看。
注意：云端 STT 会把语音发给第三方，存在泄露风险；语音助手仅支持本地 STT。

要求：Windows 桌面 QQ 已登录；TTS 输出设备设为虚拟声卡（如 CABLE Input），
Windows 默认录音设为对应录音端（如 CABLE Output，新版 QQ 跟随系统默认）。
合成语音会进入 QQ 通话，不是发一条 QQ 语音消息。"""


class QQRealtimeCallPlugin(Star):
    """Bridge AstrBot providers to a real Windows QQ voice call."""

    def __init__(
        self,
        context: Context,
        config: AstrBotConfig | dict[str, Any] | None = None,
    ) -> None:
        super().__init__(context)
        self.config: Any = config or {}
        self.data_dir: Path = StarTools.get_data_dir(PLUGIN_NAME)
        self.manager = VoiceCallManager(
            context=context,
            config=self.config,
            data_dir=self.data_dir,
        )
        self.assistant = VoiceAssistantManager(
            context=context,
            config=self.config,
            data_dir=self.data_dir,
            call_manager=self.manager,
        )
        self.voice_messages = VoiceMessageService(
            context=context,
            config=self.config,
            data_dir=self.data_dir,
        )
        self._started = False
        self.page_api: Any = None
        self._register_page_apis()

    def _register_page_apis(self) -> None:
        try:
            from .webui import CallPageApi

            page_api = CallPageApi(self)
            if page_api.register():
                self.page_api = page_api
        except Exception as exc:
            logger.warning("[voice-call] 注册插件扩展页 API 失败：%s", exc)

    # ------------------------------------------------------------------ lifecycle
    async def initialize(self) -> None:
        try:
            await self.manager.start()
            self._started = True
        except Exception as exc:
            logger.exception("[voice-call] 启动插件管理器失败：%s", exc)
        try:
            await self.assistant.initialize()
        except Exception as exc:
            logger.exception("[voice-assistant] 启动语音助手失败：%s", exc)

    async def terminate(self) -> None:
        try:
            await self.assistant.shutdown()
        except Exception as exc:
            logger.warning("[voice-assistant] 停止语音助手时出错：%s", exc)
        try:
            await self.manager.shutdown()
        except Exception as exc:
            logger.warning("[voice-call] 停止插件管理器时出错：%s", exc)
        finally:
            self._started = False

    # --------------------------------------------------------------------- helpers
    def _help_text(self) -> str:
        return _HELP_TEXT

    @staticmethod
    def _command_args(event: AstrMessageEvent) -> str:
        raw = (event.get_message_str() or "").strip()
        parts = raw.split(None, 1)
        return parts[1].strip() if len(parts) > 1 else ""

    def _access_ok(self, event: AstrMessageEvent) -> bool:
        return self.manager.access_ok(
            str(event.get_sender_id() or ""),
            bool(event.is_admin()),
        )

    def _instance_key_for_event(self, event: AstrMessageEvent | None) -> str:
        getter = getattr(self.manager, "instance_key_from_event", None)
        if callable(getter) and event is not None:
            try:
                return str(getter(event) or "")
            except Exception:
                pass
        if event is None:
            return ""
        try:
            return str(event.get_self_id() or "")
        except Exception:
            return ""

    @staticmethod
    def _peer_label(peer: dict | None) -> str:
        data = peer if isinstance(peer, dict) else {}
        name = str(data.get("display_name") or data.get("qq") or "未知").strip()
        relation = str(data.get("relation") or "unknown")
        qq = str(data.get("qq") or "")
        qq_text = f"，QQ {qq}" if qq else ""
        return f"{name}（{relation}{qq_text}）"

    def _status_text(self, instance_key: str = "") -> str:
        status = self.manager.status(instance_key or None)
        lines = ["QQ 实时语音通话状态"]
        if instance_key:
            lines.append(f"当前查询实例: {instance_key}")
        lines.append(f"插件启用: {status.get('enabled')}")
        lines.append(
            f"平台: {status.get('platform')}；Windows 桌面控制: "
            f"{status.get('windows_call_enabled')}"
        )
        lines.append(f"通话窗口监视: {status.get('watcher_running')}")
        lines.append(f"owner_qq 已配置: {status.get('owner_configured')}")
        lines.append(f"外呼聊天窗口已配置: {status.get('contact_configured')}")
        lines.append(
            f"LLM 主动拨号工具: {outgoing_call_tool_enabled(self.config)}"
        )
        lines.append(f"LLM 挂断工具: {hangup_call_tool_enabled(self.config)}")
        lines.append(
            f"人格模式: {configured_persona_mode(self.config)}；"
            f"记忆注入: {configured_include_memory(self.config)}"
        )
        lines.append(
            f"记忆回写: {as_bool(cfg_get(self.config, 'conversation.record_to_memory', True), True)}；"
            f"来源标签: {cfg_get(self.config, 'conversation.memory_source_tag', 'voice_call')}"
        )
        lines.append(
            f"情绪参考音频条目: {len(EmotionRegistry.from_config(self.config))}"
        )
        profiles = (status.get("profile_registry") or [])
        lines.append(f"TTS profiles: {len(profiles)}（{'、'.join(profiles) or '无'}）")
        lines.append(
            f"自动监听入站来电: {status.get('auto_listen')}；"
            f"自动接听: {status.get('auto_answer')}；"
            f"来电白名单数量: {len(status.get('allowed_callers') or [])}"
        )
        lines.append(f"手动监听: {status.get('manual_session')}")
        session = status.get("session")
        peer = status.get("peer")
        if peer and session:
            lines.append(f"正在与谁通话: {self._peer_label(peer)}")
        if session:
            reason_map = {
                "outgoing": "外呼",
                "incoming": "来电",
                "manual": "手动监听",
            }
            providers = session.get("providers") or {}
            lines.append(
                "当前会话: "
                f"{reason_map.get(session.get('reason'), session.get('reason'))}，"
                f"utterance={session.get('utterance_count')}，"
                f"history={session.get('history_messages')}"
            )
            lines.append(
                f"音频输入: {session.get('capture_mode')} / "
                f"{session.get('capture')}；输出: {session.get('output_device')}"
            )
            lines.append(
                f"VAD: {session.get('vad_engine')}；barge-in: "
                f"{session.get('barge_in')}"
            )
            lines.append(
                f"STT: {providers.get('stt', '未解析')}；"
                f"TTS: {providers.get('tts', '未解析')}；"
                f"LLM: {providers.get('llm', '未解析')}"
            )
            if "persona_mode" in session:
                persona_name = str(session.get("persona_name") or "").strip()
                used_persona = bool(session.get("used_persona"))
                if used_persona and persona_name:
                    persona_text = f"AstrBot 人格「{persona_name}」"
                elif used_persona:
                    persona_text = "AstrBot 人格（未命名）"
                else:
                    persona_text = "未使用人格，已回退原始提示词"
                lines.append(
                    f"通话人格: {persona_text}；模式: "
                    f"{session.get('persona_mode')}；记忆注入: "
                    f"{session.get('include_memory')}"
                )
            if "emotion_overlay_active" in session:
                emotion_names = session.get("emotion_names") or []
                available = "、".join(emotion_names) if emotion_names else "无"
                lines.append(
                    "情绪 TTS 覆盖层: "
                    f"{session.get('emotion_overlay_active')}；可用情绪: {available}"
                )
            last_user = str(session.get("last_user") or "")
            last_assistant = str(session.get("last_assistant") or "")
            if last_user:
                lines.append(f"最近对方: {last_user[:100]}")
            if last_assistant:
                lines.append(f"最近助手: {last_assistant[:100]}")
            if session.get("last_error"):
                lines.append(f"会话错误: {session.get('last_error')}")
        else:
            lines.append("当前没有通话/监听会话。")
        instances = status.get("instances") or []
        if instances:
            lines.append("机器人实例:")
            for item in instances:
                item_peer = item.get("peer") if isinstance(item, dict) else {}
                item_profile = item.get("profile") if isinstance(item, dict) else {}
                profile_id = (
                    str((item_profile or {}).get("id") or "global")
                    if isinstance(item_profile, dict)
                    else "global"
                )
                active_text = "通话中" if item.get("active") else "空闲"
                if item.get("active") and item.get("reason"):
                    active_text += f"（{item.get('reason')}）"
                lines.append(
                    f"- {item.get('label') or item.get('key')}"
                    f" [self_id={item.get('self_id') or '未知'}]: {active_text}；"
                    f"对端: {self._peer_label(item_peer)}；profile: {profile_id}"
                )
        if status.get("last_error"):
            lines.append(f"最近错误: {status.get('last_error')}")
        if status.get("last_message"):
            lines.append(f"最近动作: {status.get('last_message')}")
        return "\n".join(lines)

    async def _dispatch_voicecall(
        self,
        event: AstrMessageEvent,
        args: str,
    ) -> str:
        if not event.is_private_chat():
            return "请在私聊中使用 /voicecall 语音通话命令。"
        if not self._access_ok(event):
            return "只有主人或管理员可以使用语音通话命令。"
        if not as_bool(cfg_get(self.config, "enabled", True), True):
            return "语音通话插件未启用（enabled=false）。"

        parts = args.split(None, 1)
        action = parts[0].strip().lower() if parts else ""
        argument = parts[1].strip() if len(parts) > 1 else ""
        sender = str(event.get_sender_id() or "").strip()
        instance_key = self._instance_key_for_event(event)

        if action in {"", "help", "帮助", "用法", "?"}:
            return self._help_text()
        if action in {"status", "状态"}:
            return self._status_text(instance_key)
        if action in {"devices", "设备", "音频设备"}:
            try:
                return await format_audio_devices()
            except AudioDeviceError as exc:
                return f"读取音频设备失败：{exc}"
            except Exception as exc:
                return f"读取音频设备失败：{type(exc).__name__}: {exc}"
        if action in {"selftest", "test", "测试", "自检"}:
            if self.manager.is_active():
                return "当前有通话/监听会话，自检会占用 TTS 和输出设备，请先 /voicecall stop。"
            try:
                return await run_selftest(
                    self.context,
                    self.config,
                    self.data_dir,
                    argument,
                )
            except ProviderResolutionError as exc:
                return f"自检失败：{exc}"
            except Exception as exc:
                return f"自检失败：{type(exc).__name__}: {exc}"
        if action in {"call", "拨打", "打电话"}:
            if sender != self.manager.owner_qq:
                return "只有 owner_qq 本人可以要求拨打 QQ 语音通话。"
            try:
                self.manager.remember_owner_event(event)
                return await self.manager.start_outgoing_call(self_id=instance_key)
            except CallError as exc:
                return f"拨号失败：{exc}"
            except Exception as exc:
                return f"拨号失败：{type(exc).__name__}: {exc}"
        if action in {"listen", "监听", "接听", "start"}:
            try:
                self.manager.remember_owner_event(event)
                return await self.manager.start_manual_listen(self_id=instance_key)
            except CallError as exc:
                return f"启动监听失败：{exc}"
            except Exception as exc:
                return f"启动监听失败：{type(exc).__name__}: {exc}"
        if action in {"stop", "停止", "end"}:
            try:
                return await self.manager.stop_session(
                    reason="user_command", instance_key=instance_key
                )
            except CallError as exc:
                return f"停止失败：{exc}"
            except Exception as exc:
                return f"停止失败：{type(exc).__name__}: {exc}"
        if action in {"hangup", "挂断", "结束通话"}:
            try:
                return await self.manager.hangup(instance_key=instance_key)
            except CallError as exc:
                return f"挂断失败：{exc}"
            except Exception as exc:
                return f"挂断失败：{type(exc).__name__}: {exc}"
        return "未知子命令。\n\n" + self._help_text()

    # -------------------------------------------------------------------- commands
    @filter.command(
        "voicecall",
        alias={"语音通话", "qqcall"},
        desc="QQ 实时语音通话：拨号、监听、停止、状态、设备与自检",
    )
    async def voicecall_command(self, event: AstrMessageEvent):
        args = self._command_args(event)
        try:
            text = await self._dispatch_voicecall(event, args)
        except Exception as exc:
            logger.exception("[voice-call] 命令执行失败：%s", exc)
            text = f"语音通话命令执行失败：{type(exc).__name__}: {exc}"
        if text:
            yield event.plain_result(text)
        event.stop_event()

    @filter.llm_tool(name=OUTGOING_CALL_TOOL_NAME)
    async def start_qq_voice_call(self, event: AstrMessageEvent) -> str:
        """主动拨打主人的 QQ 语音通话。

        当主人明确表示想进行实时通话，或确实有必要主动语音联系主人时使用。
        工具会通过机器人电脑上的桌面 QQ 拨打已配置的 owner_qq；只有主人本人
        私聊时才能成功。对方接听后会打开实时语音通话，你可以直接听见并回答。
        没有通话必要时不要调用，也不要重复调用。
        """
        return await start_qq_voice_call_tool(
            config=self.config,
            manager=self.manager,
            event=event,
        )

    @filter.llm_tool(name=HANGUP_TOOL_NAME)
    async def end_qq_voice_call(self, event: AstrMessageEvent) -> str:
        """挂断当前正在进行的 QQ 语音通话。

        当主人明确要求挂断、结束通话或不想继续聊天，或你确实需要结束当前
        实时语音通话时使用。通话中调用后，系统会先再生成并播放一次最后的
        告别回答，然后再停止 AI 语音并尝试点击桌面 QQ 通话窗口的挂断按钮。
        只有在主人私聊且当前有进行中的通话时可用。
        """
        if not hangup_call_tool_enabled(self.config):
            return "主动挂断电话工具已禁用。"
        instance_key = self._instance_key_for_event(event)
        if not self.manager.is_active(instance_key):
            return "当前没有正在进行的通话。"
        owner = str(getattr(self.manager, "owner_qq", "") or "").strip()
        sender = str(event.get_sender_id() or "").strip()
        if not event.is_private_chat() or not owner or sender != owner:
            return "只有主人本人的私聊中才能挂断通话。"
        try:
            return await self.manager.hangup(instance_key=instance_key)
        except Exception as exc:
            logger.exception("[voice-call] LLM 挂断通话失败：%s", exc)
            return f"挂断失败：{type(exc).__name__}: {exc}"

    @filter.on_llm_request()
    async def filter_outgoing_call_tool(
        self,
        event: AstrMessageEvent,
        request: ProviderRequest,
    ) -> None:
        tools = getattr(request, "func_tool", None)
        remove_tool = getattr(tools, "remove_tool", None)
        if not callable(remove_tool):
            return
        if not outgoing_call_tool_exposed(
            config=self.config,
            manager=self.manager,
            event=event,
        ):
            remove_tool(OUTGOING_CALL_TOOL_NAME)
        if not hangup_call_tool_exposed(
            config=self.config,
            manager=self.manager,
            event=event,
        ):
            remove_tool(HANGUP_TOOL_NAME)

    # ------------------------------------------------------- natural language intent
    @filter.event_message_type(filter.EventMessageType.ALL, priority=1000)
    async def remember_owner_chat(self, event: AstrMessageEvent):
        # Record-only listener: never replies, stops the event or affects the
        # normal chat pipeline. The manager filters for owner private QQ chats.
        self.manager.remember_owner_event(event)

    @filter.event_message_type(filter.EventMessageType.ALL, priority=100)
    async def on_owner_call_message(self, event: AstrMessageEvent):
        if not event.is_private_chat():
            return
        owner = self.manager.owner_qq
        if not owner or str(event.get_sender_id() or "").strip() != owner:
            return
        if not self.manager.windows_enabled or not self.manager.windows_supported:
            return
        text = event.get_message_str() or ""
        if not wants_call(text):
            return
        try:
            self.manager.remember_owner_event(event)
            reply = await self.manager.start_outgoing_call(
                self_id=self._instance_key_for_event(event)
            )
        except CallError as exc:
            reply = f"拨号失败：{exc}"
        except Exception as exc:
            logger.exception("[voice-call] 自然语言拨号失败：%s", exc)
            reply = f"拨号失败：{type(exc).__name__}: {exc}"
        if reply:
            yield event.plain_result(reply)
        event.stop_event()

    # ------------------------------------------------------------ voice-message mode
    @filter.event_message_type(filter.EventMessageType.ALL, priority=90)
    async def on_voice_message(self, event: AstrMessageEvent):
        if not self.voice_messages.enabled:
            return
        sender = str(event.get_sender_id() or "").strip()
        if not self.voice_messages.is_user_allowed(sender):
            return
        if event.get_group_id() and not self.voice_messages.allow_groups:
            return
        records = [
            component
            for component in event.get_messages()
            if isinstance(component, Record)
        ]
        if not records:
            return

        history_key = f"{getattr(event, 'unified_msg_origin', '')}:{sender}"
        try:
            saved = await self.voice_messages.process_record(
                record=records[0],
                sender_id=sender,
                history_key=history_key,
                umo=getattr(event, "unified_msg_origin", None),
            )
        except asyncio.CancelledError:
            raise
        except ValueError as exc:
            # The user sent a voice message but no usable speech/text came
            # out. A short text hint is more useful than silence.
            logger.info("[voice-call] 语音消息未生成有效回复：%s", exc)
            yield event.plain_result("我没有听清这条语音，可以再说一遍吗？")
            event.stop_event()
            return
        except Exception as exc:
            logger.exception("[voice-call] 语音消息处理失败：%s", exc)
            yield event.plain_result("语音消息处理失败，请查看 AstrBot 日志。")
            event.stop_event()
            return
        try:
            yield event.chain_result([Record.fromFileSystem(str(saved))])
        finally:
            event.stop_event()
