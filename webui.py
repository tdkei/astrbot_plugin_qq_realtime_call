"""AstrBot plugin-page API: status, profile editing, import and TTS preview."""

from __future__ import annotations

import asyncio
import base64
import copy
from astrbot.api import logger
import math
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from .core.audio_validation import audio_duration_info, reference_duration_error
from .core.audio_edit import (
    AudioEditError,
    FFmpegNotAvailableError,
    analyze_reference_audio,
    apply_reference_edit,
    ffmpeg_status,
    install_ffmpeg_package,
)
from .core.audio_file_picker import pick_audio_file, pick_audio_files
from .core.app_windows import list_visible_application_windows
from .core.config_utils import as_bool, cfg_get
from .core.emotion import EmotionRegistry, strip_emotion_tags
from .core.microphone_usage import (
    MICROPHONE_USE_MODES,
    microphone_use_mode_from_config,
    normalize_microphone_app_list,
    validate_microphone_app_list,
)
from .core.profile_edit import (
    migrate_legacy_emotion_refs,
    scan_import_candidates,
    validate_profile_payload,
)
from .core.providers import ProviderResolutionError, resolve_provider_bundle
from .core.tts_overlay import EmotionTTSService, is_gsv_provider
from .core.tts_profiles import TTSProfileRegistry, effective_emotion_registry
from .core.voice_assistant import (
    AssistantConsentError,
    AssistantSettings,
    parse_wake_word_routes,
    validate_wake_word_routes,
)
from .core.voiceprint import (
    VOICEPRINT_MAX_FILES,
    VoiceprintError,
    voiceprint_file_preview_wav,
)

try:  # AstrBot plugins expose this proxy only inside a request handler.
    from astrbot.api.web import error_response, json_response, request
except Exception:  # pragma: no cover - older AstrBot or unit tests
    error_response = None
    json_response = None
    request = None


PLUGIN_NAME = "astrbot_plugin_qq_realtime_call"
VIEW_NAME = "call-console"


def _audio_mime(path: str | Path) -> str:
    return {
        ".mp3": "audio/mpeg",
        ".flac": "audio/flac",
        ".ogg": "audio/ogg",
        ".m4a": "audio/mp4",
        ".aac": "audio/aac",
    }.get(Path(path).suffix.lower(), "audio/wav")


def is_dashboard_admin(username: Any, root_config: Any) -> bool:
    """Only the configured Dashboard login user is an admin for this page.

    API keys are authenticated by the host too, but their username is
    ``api_key:<id>`` and is deliberately not treated as the Dashboard admin.
    """

    current = str(username or "").strip()
    if not current or current.startswith("api_key:"):
        return False
    dashboard = {}
    if isinstance(root_config, dict):
        dashboard = root_config.get("dashboard") or {}
    elif hasattr(root_config, "get"):
        try:
            dashboard = root_config.get("dashboard") or {}
        except Exception:
            dashboard = {}
    configured = (
        str(dashboard.get("username") or "").strip()
        if isinstance(dashboard, dict)
        else ""
    )
    return bool(configured) and current == configured


class CallPageApi:
    """Bound handlers registered through ``Context.register_web_api``."""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin
        self.context = plugin.context
        self.config = plugin.config
        self.manager = plugin.manager
        self.assistant = getattr(plugin, "assistant", None)
        self.data_dir = Path(plugin.data_dir)
        self._reload_task: asyncio.Task | None = None
        self._ffmpeg_install_task: asyncio.Task | None = None
        self._ffmpeg_install_error: str | None = None
        self._reference_edit_lock = asyncio.Lock()
        self._file_dialog_future: asyncio.Future[str] | None = None
        self._file_dialog_id = ""
        self._voiceprint_file_dialog_future: asyncio.Future[list[str]] | None = None
        self._voiceprint_file_dialog_id = ""

    # ------------------------------------------------------------------ plumbing
    def register(self) -> bool:
        if request is None or error_response is None or json_response is None:
            logger.info(
                "[voice-call] 当前 AstrBot 没有 astrbot.api.web，跳过插件扩展页 API 注册"
            )
            return False
        register = getattr(self.context, "register_web_api", None)
        if not callable(register):
            logger.info(
                "[voice-call] 当前 AstrBot 没有 register_web_api，跳过插件扩展页 API 注册"
            )
            return False
        routes = (
            ("page/status", self.page_status, ["GET"], "通话页：读取实时状态"),
            ("page/bootstrap", self.page_bootstrap, ["GET"], "通话页：读取配置与选项"),
            ("page/save", self.page_save, ["POST"], "通话页：保存 profiles 与情绪参考音频"),
            (
                "page/import_scan",
                self.page_import_scan,
                ["POST"],
                "通话页：扫描参考音频目录",
            ),
            (
                "page/reference_audio",
                self.page_reference_audio,
                ["POST"],
                "通话页：直接试听参考音频",
            ),
            (
                "page/reference_pick_file",
                self.page_reference_pick_file,
                ["POST"],
                "通话页：打开 Windows 文件选择窗口",
            ),
            (
                "page/reference_pick_status",
                self.page_reference_pick_status,
                ["POST"],
                "通话页：读取 Windows 文件选择结果",
            ),
            (
                "page/ffmpeg_status",
                self.page_ffmpeg_status,
                ["GET"],
                "通话页：检查 FFmpeg 是否可用",
            ),
            (
                "page/ffmpeg_install",
                self.page_ffmpeg_install,
                ["POST"],
                "通话页：经用户同意后自动安装 FFmpeg",
            ),
            (
                "page/reference_edit_analyze",
                self.page_reference_edit_analyze,
                ["POST"],
                "通话页：用 FFmpeg 分析参考音频节点音量",
            ),
            (
                "page/reference_edit_apply",
                self.page_reference_edit_apply,
                ["POST"],
                "通话页：用 FFmpeg 裁剪/调整参考音频",
            ),
            ("page/preview", self.page_preview, ["POST"], "通话页：试听合成"),
            (
                "page/assistant/status",
                self.page_assistant_status,
                ["GET"],
                "语音助手：读取状态",
            ),
            (
                "page/assistant/save",
                self.page_assistant_save,
                ["POST"],
                "语音助手：保存设置并热重载",
            ),
            (
                "page/assistant/voiceprint/consent",
                self.page_assistant_voiceprint_consent,
                ["POST"],
                "语音助手：生成声纹授权提示",
            ),
            (
                "page/assistant/voiceprint/enroll",
                self.page_assistant_voiceprint_enroll,
                ["POST"],
                "语音助手：授权确认后录入声纹",
            ),
            (
                "page/assistant/voiceprint/delete",
                self.page_assistant_voiceprint_delete,
                ["POST"],
                "语音助手：删除本地声纹",
            ),
            (
                "page/assistant/voiceprint/mic/record",
                self.page_assistant_voiceprint_mic_record,
                ["POST"],
                "语音助手：录入一段麦克风声纹样本",
            ),
            (
                "page/assistant/voiceprint/mic/finish",
                self.page_assistant_voiceprint_mic_finish,
                ["POST"],
                "语音助手：确认不再录入并提取多段声纹",
            ),
            (
                "page/assistant/voiceprint/mic/cancel",
                self.page_assistant_voiceprint_mic_cancel,
                ["POST"],
                "语音助手：取消并丢弃未完成的多段麦克风录入",
            ),
            (
                "page/assistant/voiceprint/files/pick",
                self.page_assistant_voiceprint_files_pick,
                ["POST"],
                "语音助手：打开声纹音频多选文件窗口",
            ),
            (
                "page/assistant/voiceprint/files/pick_status",
                self.page_assistant_voiceprint_files_pick_status,
                ["POST"],
                "语音助手：读取声纹音频文件选择结果",
            ),
            (
                "page/assistant/voiceprint/files/preview",
                self.page_assistant_voiceprint_files_preview,
                ["POST"],
                "语音助手：试听声纹候选音频（内存转码，不保存）",
            ),
            (
                "page/assistant/voiceprint/files/enroll",
                self.page_assistant_voiceprint_files_enroll,
                ["POST"],
                "语音助手：从多条音频文件提取并保存声纹",
            ),
            (
                "page/assistant/verify_after_wake/consent",
                self.page_assistant_verify_after_wake_consent,
                ["POST"],
                "语音助手：生成关闭唤醒后声纹复核的风险警示",
            ),
            (
                "page/assistant/report",
                self.page_assistant_report,
                ["GET"],
                "语音助手：导出不含音频和声纹数据的错误报告",
            ),
            (
                "page/assistant/microphone_windows",
                self.page_assistant_microphone_windows,
                ["GET"],
                "语音助手：列出当前可见窗口供选择麦克风占用规则应用",
            ),
        )
        for suffix, handler, methods, description in routes:
            register(
                f"/{PLUGIN_NAME}/{suffix}",
                handler,
                methods,
                description,
            )
        return True

    def _forbidden(self) -> Any | None:
        try:
            username = getattr(request, "username", "") if request is not None else ""
        except Exception:
            username = ""
        try:
            root_config = self.context.get_config()
        except Exception:
            root_config = {}
        if is_dashboard_admin(username, root_config):
            return None
        return error_response("Forbidden", status_code=403)

    async def _json_body(self) -> tuple[dict[str, Any] | None, Any | None]:
        try:
            payload = await request.json(default={})
        except Exception as exc:
            return None, error_response(f"请求 JSON 无效：{exc}", status_code=400)
        if not isinstance(payload, dict):
            return None, error_response("请求 JSON 必须是对象", status_code=400)
        return payload, None

    @staticmethod
    def _public_error(exc: Exception) -> Any:
        return error_response(
            f"{type(exc).__name__}: {exc}",
            status_code=500,
        )

    # -------------------------------------------------------------------- status
    def _status_payload(self) -> dict[str, Any]:
        status = self.manager.status()
        status["server_time"] = time.time()
        status["page"] = {
            "name": VIEW_NAME,
            "refresh_ms": 1500,
        }
        return status

    async def page_status(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        try:
            return json_response(self._status_payload())
        except Exception as exc:
            logger.exception("[voice-call] 页面状态读取失败：%s", exc)
            return self._public_error(exc)

    # ----------------------------------------------------------------- assistant
    def _assistant_or_error(self) -> tuple[Any, Any | None]:
        assistant = self.assistant
        if assistant is None:
            return None, error_response("语音助手模块不可用", status_code=503)
        return assistant, None

    async def page_assistant_status(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        assistant, error = self._assistant_or_error()
        if error is not None:
            return error
        try:
            payload = dict(assistant.status())
            payload["available"] = True
            return json_response(payload)
        except Exception as exc:
            logger.exception("[voice-assistant] 页面状态读取失败：%s", exc)
            return self._public_error(exc)

    async def page_assistant_save(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        payload, error = await self._json_body()
        if error is not None:
            return error
        assert payload is not None
        current = cfg_get(self.config, "assistant", {})
        assistant_cfg = dict(current) if isinstance(current, dict) else {}
        enabled = as_bool(payload.get("enabled"), False)
        if "voiceprint_threshold" in payload:
            try:
                voiceprint_threshold = float(
                    payload.get("voiceprint_threshold")
                )
            except (TypeError, ValueError):
                return error_response(
                    "声纹相似度阈值必须在 0 到 1 之间。",
                    status_code=400,
                )
            if (
                not math.isfinite(voiceprint_threshold)
                or voiceprint_threshold < 0.0
                or voiceprint_threshold > 1.0
            ):
                return error_response(
                    "声纹相似度阈值必须在 0 到 1 之间。",
                    status_code=400,
                )
            assistant_cfg["voiceprint_threshold"] = voiceprint_threshold
        # The old single default wake word is intentionally removed.  Remove
        # a stale value on the first save so config and UI agree on one source
        # of truth: wake_word_instances.
        assistant_cfg.pop("wake_word", None)
        current_routes = parse_wake_word_routes(
            assistant_cfg.get("wake_word_instances") or []
        )
        if "wake_word_instances" in payload:
            raw_routes = payload.get("wake_word_instances")
            if raw_routes is None:
                raw_routes = []
            if not isinstance(raw_routes, list):
                return error_response(
                    "wake_word_instances 必须是列表", status_code=400
                )
            routes = parse_wake_word_routes(raw_routes)
            assistant_cfg["wake_word_instances"] = [
                {
                    "wake_word": route.wake_word,
                    "instance": route.instance,
                }
                for route in routes
            ]
        else:
            routes = current_routes
        route_problem = validate_wake_word_routes(
            routes, require_any=enabled
        )
        if route_problem:
            return error_response(route_problem, status_code=400)
        current_verify_after_wake = as_bool(
            cfg_get(self.config, "assistant.verify_after_wake", True), True
        )
        verify_after_wake = as_bool(
            payload.get("verify_after_wake", current_verify_after_wake),
            current_verify_after_wake,
        )
        if current_verify_after_wake and not verify_after_wake:
            assistant, assistant_error = self._assistant_or_error()
            if assistant_error is not None:
                return assistant_error
            try:
                assistant.consume_verify_after_wake_disable_consent(
                    str(payload.get("verify_after_wake_disable_token") or "")
                )
            except AssistantConsentError as exc:
                return error_response(str(exc), status_code=400)
        for field, label in (
            ("microphone_use_whitelist", "麦克风占用白名单"),
            ("microphone_use_blacklist", "麦克风占用黑名单"),
        ):
            if field not in payload:
                continue
            raw_apps = payload.get(field)
            if raw_apps is None:
                raw_apps = []
            problem = validate_microphone_app_list(raw_apps)
            if problem:
                return error_response(
                    f"{label}：{problem}", status_code=400
                )
            assistant_cfg[field] = list(
                normalize_microphone_app_list(raw_apps)
            )
        if "microphone_use_mode" in payload:
            mode = str(payload.get("microphone_use_mode") or "").strip()
            if mode not in MICROPHONE_USE_MODES:
                return error_response(
                    "未知的麦克风占用模式，请重新选择", status_code=400
                )
        elif "allow_other_microphone_use" in payload:
            # Compatibility for clients using the old boolean setting.
            mode = microphone_use_mode_from_config(
                "",
                legacy_allow=as_bool(
                    payload.get("allow_other_microphone_use"), False
                ),
                whitelist=assistant_cfg.get(
                    "microphone_use_whitelist", []
                ),
                blacklist=assistant_cfg.get(
                    "microphone_use_blacklist", []
                ),
            )
        else:
            mode = AssistantSettings.from_config(
                self.config
            ).microphone_use_mode
        assistant_cfg.update(
            {
                "enabled": enabled,
                "memory_enabled": as_bool(
                    payload.get("memory_enabled"), False
                ),
                "verify_after_wake": verify_after_wake,
                "enable_tools": as_bool(
                    payload.get("enable_tools"), False
                ),
                "microphone_use_mode": mode,
                "allow_other_microphone_use": mode
                in {"allow_all", "blacklist"},
                "input_device": str(
                    payload.get("input_device", "") or ""
                ).strip(),
                "output_device": str(
                    payload.get("output_device", "") or ""
                ).strip(),
            }
        )
        try:
            save_async = getattr(self.config, "save_config_async", None)
            if callable(save_async):
                saved = await save_async({"assistant": assistant_cfg})
                if saved is False:
                    return error_response(
                        "配置写入失败，请查看 AstrBot 日志", status_code=500
                    )
            else:
                save = getattr(self.config, "save_config", None)
                if not callable(save):
                    return error_response("当前配置对象不支持保存", status_code=500)
                save({"assistant": assistant_cfg})
        except Exception as exc:
            logger.exception("[voice-assistant] 保存设置失败：%s", exc)
            return self._public_error(exc)
        result: dict[str, Any] = {"saved": True}
        reloader = getattr(self.context, "reload_star", None)
        if not callable(reloader):
            result["reload"] = {"supported": False}
            return json_response(result)
        if self.manager.is_active():
            self._schedule_reload_after_call()
            result["reload"] = {
                "supported": True,
                "scheduled": True,
                "message": "已保存；当前通话结束后自动热重载",
            }
            return json_response(result)
        ok, err = await reloader(PLUGIN_NAME)
        result["reload"] = {
            "supported": True,
            "scheduled": False,
            "ok": bool(ok),
            "error": err,
        }
        if not ok:
            logger.warning("[voice-assistant] 保存后热重载失败：%s", err)
        return json_response(result)

    async def page_assistant_voiceprint_consent(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        assistant, error = self._assistant_or_error()
        if error is not None:
            return error
        try:
            return json_response(assistant.issue_voiceprint_consent())
        except Exception as exc:
            logger.exception("[voice-assistant] 创建声纹授权失败：%s", exc)
            return self._public_error(exc)

    async def page_assistant_verify_after_wake_consent(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        assistant, error = self._assistant_or_error()
        if error is not None:
            return error
        try:
            return json_response(
                assistant.issue_verify_after_wake_disable_consent()
            )
        except Exception as exc:
            logger.exception("[voice-assistant] 创建关闭复核风险警示失败：%s", exc)
            return self._public_error(exc)

    async def page_assistant_voiceprint_enroll(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        assistant, error = self._assistant_or_error()
        if error is not None:
            return error
        payload, error = await self._json_body()
        if error is not None:
            return error
        assert payload is not None
        token = str(payload.get("token") or "").strip()
        if not token:
            return error_response("缺少声纹授权令牌，请重新打开授权提示框", status_code=400)
        try:
            return json_response(await assistant.enroll_voiceprint(token))
        except VoiceprintError as exc:
            return error_response(str(exc), status_code=400)
        except Exception as exc:
            logger.exception("[voice-assistant] 声纹录入失败：%s", exc)
            return self._public_error(exc)

    async def page_assistant_voiceprint_mic_record(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        assistant, error = self._assistant_or_error()
        if error is not None:
            return error
        payload, error = await self._json_body()
        if error is not None:
            return error
        assert payload is not None
        token = str(payload.get("token") or "").strip()
        if not token:
            return error_response(
                "缺少声纹授权令牌，请重新打开授权提示框", status_code=400
            )
        try:
            return json_response(
                await assistant.record_voiceprint_mic_sample(token)
            )
        except VoiceprintError as exc:
            return error_response(str(exc), status_code=400)
        except Exception as exc:
            logger.exception("[voice-assistant] 多段麦克风录入失败：%s", exc)
            return self._public_error(exc)

    async def page_assistant_voiceprint_mic_finish(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        assistant, error = self._assistant_or_error()
        if error is not None:
            return error
        payload, error = await self._json_body()
        if error is not None:
            return error
        assert payload is not None
        token = str(payload.get("token") or "").strip()
        if not token:
            return error_response(
                "缺少声纹授权令牌，请重新打开授权提示框", status_code=400
            )
        try:
            return json_response(
                await assistant.finish_voiceprint_mic_enrollment(token)
            )
        except VoiceprintError as exc:
            return error_response(str(exc), status_code=400)
        except Exception as exc:
            logger.exception("[voice-assistant] 多段麦克风声纹提取失败：%s", exc)
            return self._public_error(exc)

    async def page_assistant_voiceprint_mic_cancel(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        assistant, error = self._assistant_or_error()
        if error is not None:
            return error
        payload, error = await self._json_body()
        if error is not None:
            return error
        assert payload is not None
        token = str(payload.get("token") or "").strip()
        if not token:
            return error_response("缺少声纹录入会话令牌", status_code=400)
        try:
            return json_response(
                await assistant.cancel_voiceprint_mic_enrollment(token)
            )
        except VoiceprintError as exc:
            return error_response(str(exc), status_code=400)
        except Exception as exc:
            logger.exception("[voice-assistant] 取消多段麦克风录入失败：%s", exc)
            return self._public_error(exc)

    async def page_assistant_voiceprint_delete(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        assistant, error = self._assistant_or_error()
        if error is not None:
            return error
        try:
            return json_response(
                {"deleted": await assistant.delete_voiceprint()}
            )
        except Exception as exc:
            logger.exception("[voice-assistant] 删除声纹失败：%s", exc)
            return self._public_error(exc)

    async def page_assistant_voiceprint_files_pick(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        payload, error = await self._json_body()
        if error is not None:
            return error
        assert payload is not None
        if (
            self._file_dialog_future is not None
            and not self._file_dialog_future.done()
        ) or (
            self._voiceprint_file_dialog_future is not None
            and not self._voiceprint_file_dialog_future.done()
        ):
            return error_response(
                "已有一个 Windows 文件选择窗口打开，请先完成或取消它。",
                status_code=409,
            )
        self._voiceprint_file_dialog_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        self._voiceprint_file_dialog_future = loop.run_in_executor(
            None,
            pick_audio_files,
            str(payload.get("initial_path") or ""),
        )
        return json_response(
            {"request_id": self._voiceprint_file_dialog_id, "done": False}
        )

    async def page_assistant_voiceprint_files_pick_status(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        payload, error = await self._json_body()
        if error is not None:
            return error
        assert payload is not None
        request_id = str(payload.get("request_id") or "")
        future = self._voiceprint_file_dialog_future
        if future is None or request_id != self._voiceprint_file_dialog_id:
            return error_response(
                "文件选择请求已失效，请重新选择音频文件", status_code=410
            )
        if not future.done():
            return json_response({"request_id": request_id, "done": False})
        try:
            paths = list(await future)
        except Exception as exc:
            self._voiceprint_file_dialog_future = None
            self._voiceprint_file_dialog_id = ""
            logger.exception(
                "[voice-assistant] 声纹音频文件选择窗口失败：%s", exc
            )
            return json_response(
                {
                    "request_id": request_id,
                    "done": True,
                    "cancelled": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
        self._voiceprint_file_dialog_future = None
        self._voiceprint_file_dialog_id = ""
        if not paths:
            return json_response(
                {"request_id": request_id, "done": True, "cancelled": True}
            )
        if len(paths) > VOICEPRINT_MAX_FILES:
            return json_response(
                {
                    "request_id": request_id,
                    "done": True,
                    "cancelled": False,
                    "error": f"一次最多选择 {VOICEPRINT_MAX_FILES} 条音频文件",
                }
            )
        files: list[dict[str, Any]] = []
        for path_text in paths:
            path = Path(str(path_text))
            exists = await asyncio.to_thread(path.is_file)
            if not exists:
                files.append(
                    {
                        "path": str(path),
                        "name": path.name,
                        "error": "文件不存在或已无法访问",
                    }
                )
                continue
            duration_info = await asyncio.to_thread(audio_duration_info, path)
            try:
                size_bytes = await asyncio.to_thread(lambda: path.stat().st_size)
            except OSError:
                size_bytes = 0
            files.append(
                {
                    "path": str(path),
                    "name": path.name,
                    "size_bytes": int(size_bytes),
                    "duration_seconds": duration_info.get("duration_seconds"),
                    "duration_error": duration_info.get("duration_error"),
                }
            )
        return json_response(
            {
                "request_id": request_id,
                "done": True,
                "cancelled": False,
                "files": files,
            }
        )

    async def page_assistant_voiceprint_files_preview(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        payload, error = await self._json_body()
        if error is not None:
            return error
        assert payload is not None
        path_text = str(payload.get("path") or "").strip()
        if not path_text:
            return error_response("缺少要试听的音频文件路径", status_code=400)
        source = Path(path_text)
        try:
            data, duration = await asyncio.to_thread(
                voiceprint_file_preview_wav, source
            )
        except VoiceprintError as exc:
            return error_response(str(exc), status_code=400)
        except Exception as exc:
            logger.warning(
                "[voice-assistant] 音频试听失败（%s）", type(exc).__name__
            )
            return error_response("音频试听失败，请查看 AstrBot 日志", status_code=400)
        return json_response(
            {
                "path": str(source),
                "name": source.name,
                "bytes": len(data),
                "mime": "audio/wav",
                "duration_seconds": round(duration, 3),
                "audio_base64": base64.b64encode(data).decode("ascii"),
            }
        )

    async def page_assistant_voiceprint_files_enroll(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        assistant, error = self._assistant_or_error()
        if error is not None:
            return error
        payload, error = await self._json_body()
        if error is not None:
            return error
        assert payload is not None
        token = str(payload.get("token") or "").strip()
        if not token:
            return error_response(
                "缺少声纹授权令牌，请重新打开授权提示框", status_code=400
            )
        files = payload.get("files")
        if not isinstance(files, list):
            return error_response("请先选择至少 1 条音频文件", status_code=400)
        try:
            return json_response(
                await assistant.enroll_voiceprint_from_files(
                    token, [str(item or "") for item in files]
                )
            )
        except VoiceprintError as exc:
            return error_response(str(exc), status_code=400)
        except Exception as exc:
            logger.exception("[voice-assistant] 音频文件声纹录入失败：%s", exc)
            return self._public_error(exc)

    async def page_assistant_report(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        assistant, error = self._assistant_or_error()
        if error is not None:
            return error
        try:
            return json_response(assistant.build_error_report())
        except Exception as exc:
            logger.exception("[voice-assistant] 生成错误报告失败：%s", exc)
            return self._public_error(exc)

    async def page_assistant_microphone_windows(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        try:
            windows = await asyncio.to_thread(
                list_visible_application_windows
            )
        except Exception as exc:
            logger.warning(
                "[voice-assistant] 枚举可见窗口失败（%s）",
                type(exc).__name__,
            )
            return error_response(
                "无法读取当前窗口列表，请查看 AstrBot 日志",
                status_code=500,
            )
        return json_response({"windows": windows})

    # ----------------------------------------------------------------- bootstrap
    def _raw_profiles(self) -> list[dict[str, Any]]:
        profiles = cfg_get(self.config, "tts.profiles", [])
        if not isinstance(profiles, (list, tuple)):
            return []
        return [copy.deepcopy(item) for item in profiles if isinstance(item, dict)]

    def _raw_global_refs(self) -> list[dict[str, Any]]:
        refs = cfg_get(self.config, "tts.emotion_refs", [])
        if not isinstance(refs, (list, tuple)):
            return []
        return [copy.deepcopy(item) for item in refs if isinstance(item, dict)]

    def _weight_choices(self) -> dict[str, Any]:
        gpt_dirs: list[Path] = []
        sovits_dirs: list[Path] = []

        def add_dir(path_text: Any, kind: str) -> None:
            text = str(path_text or "").strip()
            if not text:
                return
            path = Path(text).expanduser()
            directory = path if path.is_dir() else path.parent
            target = gpt_dirs if kind == "gpt" else sovits_dirs
            try:
                if directory.is_dir() and directory not in target:
                    target.append(directory)
            except OSError:
                pass

        try:
            tts_providers = list(self.context.get_all_tts_providers() or [])
        except Exception:
            tts_providers = []
        for provider in tts_providers:
            if not is_gsv_provider(provider):
                continue
            config = getattr(provider, "provider_config", {}) or {}
            add_dir(
                getattr(provider, "gpt_weights_path", "")
                or config.get("gpt_weights_path"),
                "gpt",
            )
            add_dir(
                getattr(provider, "sovits_weights_path", "")
                or config.get("sovits_weights_path"),
                "sovits",
            )
        for profile in self._raw_profiles():
            add_dir(profile.get("gpt_weights_path"), "gpt")
            add_dir(profile.get("sovits_weights_path"), "sovits")
        # If only one half was configured, try the conventional sibling folder.
        for directory in list(gpt_dirs):
            sibling = directory.parent / "SoVITS_weights_v2ProPlus"
            if sibling.is_dir() and sibling not in sovits_dirs:
                sovits_dirs.append(sibling)
        for directory in list(sovits_dirs):
            sibling = directory.parent / "GPT_weights_v2ProPlus"
            if sibling.is_dir() and sibling not in gpt_dirs:
                gpt_dirs.append(sibling)

        result: dict[str, Any] = {
            "gpt": [],
            "sovits": [],
            "gpt_dirs": [str(path) for path in gpt_dirs],
            "sovits_dirs": [str(path) for path in sovits_dirs],
        }
        for kind, dirs, suffixes in (
            ("gpt", gpt_dirs, (".ckpt",)),
            ("sovits", sovits_dirs, (".pth", ".pt")),
        ):
            seen: set[str] = set()
            for directory in dirs:
                try:
                    files = sorted(
                        (
                            item
                            for item in directory.iterdir()
                            if item.is_file() and item.suffix.lower() in suffixes
                        ),
                        key=lambda item: item.name.casefold(),
                    )
                except OSError:
                    continue
                for item in files:
                    resolved = str(item.resolve())
                    if resolved in seen:
                        continue
                    seen.add(resolved)
                    result[kind].append({"name": item.name, "path": resolved})
        return result

    async def page_bootstrap(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        try:
            raw_profiles = self._raw_profiles()
            raw_refs = self._raw_global_refs()
            editor_profiles = [
                {key: value for key, value in profile.items() if key != "emotion_refs"}
                for profile in raw_profiles
            ]
            return json_response(
                {
                    "profiles": editor_profiles,
                    "default_profiles": str(
                        cfg_get(self.config, "tts.default_profiles", "") or ""
                    ),
                    "global_emotion_refs": migrate_legacy_emotion_refs(
                        raw_profiles, raw_refs
                    ),
                    "available_weights": self._weight_choices(),
                    "status": self._status_payload(),
                    "source_tag": str(
                        cfg_get(
                            self.config,
                            "conversation.memory_source_tag",
                            "voice_call",
                        )
                        or "voice_call"
                    ),
                }
            )
        except Exception as exc:
            logger.exception("[voice-call] 页面 bootstrap 读取失败：%s", exc)
            return self._public_error(exc)

    # ----------------------------------------------------------------------- save
    async def page_save(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        payload, error = await self._json_body()
        if error is not None:
            return error
        assert payload is not None
        normalized, default_text, normalized_refs, errors = validate_profile_payload(
            payload.get("profiles", []),
            payload.get("default_profiles", ""),
            payload.get("emotion_refs", []),
        )
        if errors:
            return error_response(
                "配置校验失败：" + "；".join(errors[:4]),
                status_code=400,
                data={"errors": errors},
            )
        try:
            tts = copy.deepcopy(dict(cfg_get(self.config, "tts", {}) or {}))
            tts["profiles"] = normalized
            tts["default_profiles"] = default_text
            tts["emotion_refs"] = normalized_refs
            save_async = getattr(self.config, "save_config_async", None)
            if callable(save_async):
                saved = await save_async({"tts": tts})
                if saved is False:
                    return error_response("配置写入失败，请查看 AstrBot 日志", status_code=500)
            else:
                save = getattr(self.config, "save_config", None)
                if not callable(save):
                    return error_response("当前配置对象不支持保存", status_code=500)
                save({"tts": tts})
        except Exception as exc:
            logger.exception("[voice-call] 保存 TTS profile 失败：%s", exc)
            return self._public_error(exc)

        reloader = getattr(self.context, "reload_star", None)
        result: dict[str, Any] = {
            "saved": True,
            "profiles": len(normalized),
            "emotion_refs": len(normalized_refs),
            "default_profiles": default_text,
        }
        if not callable(reloader):
            result["reload"] = {"supported": False}
            return json_response(result)
        if self.manager.is_active():
            self._schedule_reload_after_call()
            result["reload"] = {
                "supported": True,
                "scheduled": True,
                "message": "已保存；当前通话结束后自动热重载",
            }
            return json_response(result)
        ok, err = await reloader(PLUGIN_NAME)
        result["reload"] = {"supported": True, "scheduled": False, "ok": bool(ok), "error": err}
        if not ok:
            logger.warning("[voice-call] 配置已保存但热重载失败：%s", err)
        return json_response(result)

    def _schedule_reload_after_call(self) -> None:
        if self._reload_task is not None and not self._reload_task.done():
            return

        async def delayed() -> None:
            try:
                while self.manager.is_active():
                    await asyncio.sleep(0.5)
                ok, err = await self.context.reload_star(PLUGIN_NAME)
                if not ok:
                    logger.warning(
                        "[voice-call] 通话结束后的配置热重载失败：%s", err
                    )
            except Exception as exc:
                logger.warning("[voice-call] 通话结束后的热重载异常：%s", exc)

        self._reload_task = asyncio.create_task(
            delayed(), name="voice-call-reload-after-call"
        )

    # --------------------------------------------------------------- import scan
    async def page_import_scan(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        payload, error = await self._json_body()
        if error is not None:
            return error
        assert payload is not None
        audio_dir = str(payload.get("audio_dir") or "").strip()
        all_txt = str(
            payload.get("all_txt_path") or payload.get("all_txt") or ""
        ).strip()
        if not audio_dir or not all_txt:
            return error_response("请填写参考音频目录和 all.txt 路径", status_code=400)
        try:
            data = await asyncio.to_thread(
                scan_import_candidates,
                audio_dir,
                all_txt,
                search=str(payload.get("search") or ""),
                limit=int(payload.get("limit") or 2000),
            )
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        except Exception as exc:
            logger.exception("[voice-call] 扫描参考音频目录失败：%s", exc)
            return self._public_error(exc)
        return json_response(data)

    # -------------------------------------------------------------- reference audio
    async def page_reference_audio(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        payload, error = await self._json_body()
        if error is not None:
            return error
        assert payload is not None
        try:
            index = int(payload.get("index"))
        except (TypeError, ValueError):
            return error_response("无效的参考音频条目编号", status_code=400)
        refs = migrate_legacy_emotion_refs(
            self._raw_profiles(),
            self._raw_global_refs(),
        )
        if index < 0 or index >= len(refs):
            return error_response(
                "参考音频条目不存在；若刚修改了列表，请先保存并热重载后再试听",
                status_code=400,
            )
        reference = refs[index]
        path_text = str(
            payload.get("path") or reference.get("ref_audio_path") or ""
        ).strip()
        if not path_text:
            return error_response("该条目没有填写参考音频路径", status_code=400)
        audio_path = Path(path_text)
        try:
            if not await asyncio.to_thread(audio_path.is_file):
                return error_response(
                    f"参考音频不存在：{path_text}", status_code=400
                )
            data = await asyncio.to_thread(audio_path.read_bytes)
        except Exception as exc:
            logger.exception("[voice-call] 读取参考音频失败：%s", exc)
            return error_response(f"读取参考音频失败：{exc}", status_code=400)
        if not data:
            return error_response("参考音频文件为空", status_code=400)
        mime = _audio_mime(audio_path)
        duration_info = await asyncio.to_thread(audio_duration_info, audio_path)
        return json_response(
            {
                "index": index,
                "emotion": str(reference.get("name") or ""),
                "match_instances": reference.get("match_instances", []),
                "bytes": len(data),
                "mime": mime,
                "duration_seconds": duration_info.get("duration_seconds"),
                "duration_ok": duration_info.get("duration_ok"),
                "duration_error": duration_info.get("duration_error"),
                "audio_base64": base64.b64encode(data).decode("ascii"),
            }
        )

    async def page_reference_pick_file(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        payload, error = await self._json_body()
        if error is not None:
            return error
        assert payload is not None
        if (
            self._file_dialog_future is not None
            and not self._file_dialog_future.done()
        ) or (
            self._voiceprint_file_dialog_future is not None
            and not self._voiceprint_file_dialog_future.done()
        ):
            return error_response(
                "已有一个 Windows 文件选择窗口打开，请先完成或取消它。",
                status_code=409,
            )
        self._file_dialog_id = uuid.uuid4().hex
        initial_path = payload.get("initial_path") or ""
        loop = asyncio.get_running_loop()
        self._file_dialog_future = loop.run_in_executor(
            None, pick_audio_file, initial_path
        )
        return json_response(
            {"request_id": self._file_dialog_id, "done": False}
        )

    async def page_reference_pick_status(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        payload, error = await self._json_body()
        if error is not None:
            return error
        assert payload is not None
        request_id = str(payload.get("request_id") or "")
        future = self._file_dialog_future
        if future is None or request_id != self._file_dialog_id:
            return error_response(
                "文件选择请求已失效，请重新点击“选择文件”", status_code=410
            )
        if not future.done():
            return json_response({"request_id": request_id, "done": False})
        try:
            path_text = await future
        except Exception as exc:
            self._file_dialog_future = None
            self._file_dialog_id = ""
            logger.exception("[voice-call] Windows 文件选择窗口失败：%s", exc)
            return json_response(
                {
                    "request_id": request_id,
                    "done": True,
                    "cancelled": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
        self._file_dialog_future = None
        self._file_dialog_id = ""
        if not path_text:
            return json_response(
                {"request_id": request_id, "done": True, "cancelled": True}
            )
        path = Path(path_text)
        if not await asyncio.to_thread(path.is_file):
            return json_response(
                {
                    "request_id": request_id,
                    "done": True,
                    "cancelled": False,
                    "error": f"所选参考音频不存在：{path}",
                }
            )
        info = await asyncio.to_thread(audio_duration_info, path)
        return json_response(
            {
                "request_id": request_id,
                "done": True,
                "cancelled": False,
                "path": path.as_posix(),
                "filename": path.name,
                **info,
            }
        )

    def _edit_reference_target(self, payload: dict[str, Any]) -> tuple[Path | None, dict[str, Any] | None]:
        refs = migrate_legacy_emotion_refs(
            self._raw_profiles(),
            self._raw_global_refs(),
        )
        reference: dict[str, Any] | None = None
        try:
            index = int(payload.get("index"))
        except (TypeError, ValueError):
            index = -1
        if 0 <= index < len(refs):
            reference = refs[index]
        path_text = str(
            payload.get("path") or (reference or {}).get("ref_audio_path") or ""
        ).strip()
        if not path_text:
            return None, reference
        return Path(path_text).expanduser(), reference

    async def page_ffmpeg_status(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        try:
            status = ffmpeg_status()
            status["installing"] = bool(
                self._ffmpeg_install_task is not None
                and not self._ffmpeg_install_task.done()
            )
            status["install_error"] = self._ffmpeg_install_error
            return json_response(status)
        except Exception as exc:
            logger.exception("[voice-call] 检查 FFmpeg 失败：%s", exc)
            return self._public_error(exc)

    async def page_ffmpeg_install(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        status = ffmpeg_status()
        if status.get("installed"):
            return json_response(
                {**status, "started": False, "installing": False, "install_error": None}
            )
        if self._ffmpeg_install_task is not None and not self._ffmpeg_install_task.done():
            return json_response(
                {"started": False, "installing": True, "message": "FFmpeg 正在安装中"}
            )
        self._ffmpeg_install_error = None

        async def runner() -> None:
            try:
                await asyncio.to_thread(install_ffmpeg_package)
                self._ffmpeg_install_error = None
            except Exception as exc:
                self._ffmpeg_install_error = f"{type(exc).__name__}: {exc}"
                logger.exception("[voice-call] 自动安装 FFmpeg 失败：%s", exc)

        self._ffmpeg_install_task = asyncio.create_task(
            runner(), name="voice-call-ffmpeg-install"
        )
        return json_response(
            {
                "started": True,
                "installing": True,
                "message": "正在通过 pip 安装 imageio-ffmpeg（需要联网）…",
            }
        )

    async def page_reference_edit_analyze(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        payload, error = await self._json_body()
        if error is not None:
            return error
        assert payload is not None
        path, reference = self._edit_reference_target(payload)
        if path is None:
            return error_response("请先选择一条有参考音频路径的条目", status_code=400)
        if not await asyncio.to_thread(path.is_file):
            return error_response(f"参考音频不存在：{path}", status_code=400)
        if not ffmpeg_status().get("installed"):
            return error_response(
                "未检测到 FFmpeg，请同意自动安装后再编辑参考音频",
                status_code=409,
                data={"code": "ffmpeg_missing"},
            )
        try:
            analysis = await asyncio.to_thread(analyze_reference_audio, path)
            data = await asyncio.to_thread(path.read_bytes)
        except FFmpegNotAvailableError as exc:
            return error_response(str(exc), status_code=409)
        except AudioEditError as exc:
            return error_response(str(exc), status_code=400)
        except Exception as exc:
            logger.exception("[voice-call] 分析参考音频失败：%s", exc)
            return self._public_error(exc)
        if not data:
            return error_response("参考音频文件为空", status_code=400)
        return json_response(
            {
                "name": str((reference or {}).get("name") or path.name),
                "match_instances": (reference or {}).get("match_instances", []),
                "path": path.as_posix(),
                "bytes": len(data),
                "mime": _audio_mime(path),
                "audio_base64": base64.b64encode(data).decode("ascii"),
                **analysis,
            }
        )

    async def page_reference_edit_apply(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        if self.manager.is_active():
            return error_response(
                "通话或监听进行中，暂不支持修改参考音频；请结束后再操作",
                status_code=409,
            )
        payload, error = await self._json_body()
        if error is not None:
            return error
        assert payload is not None
        path, _reference = self._edit_reference_target(payload)
        if path is None:
            return error_response("请先选择一条有参考音频路径的条目", status_code=400)
        overwrite = payload.get("overwrite") is True
        async with self._reference_edit_lock:
            try:
                result = await asyncio.to_thread(
                    apply_reference_edit,
                    path,
                    start=payload.get("start"),
                    end=payload.get("end"),
                    volume_db=payload.get("volume_db", 0.0),
                    overwrite=overwrite,
                )
                data = await asyncio.to_thread(Path(result["path"]).read_bytes)
            except FFmpegNotAvailableError as exc:
                return error_response(str(exc), status_code=409)
            except AudioEditError as exc:
                return error_response(str(exc), status_code=400)
            except Exception as exc:
                logger.exception("[voice-call] 编辑参考音频失败：%s", exc)
                return self._public_error(exc)
        if not data:
            return error_response("FFmpeg 输出为空", status_code=500)
        result["mime"] = _audio_mime(result["path"])
        result["bytes"] = len(data)
        result["audio_base64"] = base64.b64encode(data).decode("ascii")
        return json_response(result)

    # -------------------------------------------------------------------- preview
    async def page_preview(self):
        denied = self._forbidden()
        if denied is not None:
            return denied
        payload, error = await self._json_body()
        if error is not None:
            return error
        assert payload is not None
        lock = getattr(self.manager, "_lock", None)
        schedule_cleanup = getattr(
            self.manager, "_schedule_weight_vram_cleanup", None
        )
        if lock is None:
            try:
                return await self._preview_from_payload(payload)
            finally:
                if callable(schedule_cleanup):
                    schedule_cleanup()
        async with lock:
            try:
                return await self._preview_from_payload(payload)
            finally:
                if callable(schedule_cleanup):
                    schedule_cleanup()

    async def _preview_from_payload(self, payload: dict[str, Any]):
        # Keep the same lock as manager session start/stop so an incoming call
        # cannot begin while a WebUI preview is switching/synthesizing audio.
        if self.manager.is_active():
            return error_response(
                "当前有通话/监听会话占用 GPT-SoVITS 权重，暂不支持试听；"
                "请先结束通话，避免切换权重造成串音。",
                status_code=409,
            )
        text = str(payload.get("text") or "").strip()
        if not text:
            return error_response("请输入试听文本", status_code=400)
        if len(text) > 500:
            return error_response("试听文本不能超过 500 字", status_code=400)
        profile_id = str(payload.get("profile_id") or "").strip()
        registry = TTSProfileRegistry.from_config(self.config)
        profile = registry.get(profile_id)
        if profile is None:
            return error_response("请选择一个有效的 TTS profile", status_code=400)
        global_registry = EmotionRegistry.from_config(self.config)
        emotion_registry = effective_emotion_registry(
            self.config,
            profile,
            global_registry=global_registry,
        )
        emotion_name = str(payload.get("emotion") or "").strip()
        emotion = None
        if emotion_name:
            emotion = emotion_registry.find_by_name(emotion_name)
            if emotion is None:
                return error_response(
                    f"profile「{profile.id}」的匹配实例没有情绪「{emotion_name}」",
                    status_code=400,
                )
        else:
            emotion = emotion_registry.default_entry()
        if emotion is not None:
            duration_error = reference_duration_error(emotion.ref_audio_path)
            if duration_error:
                return error_response(
                    f"所选情绪参考音频「{emotion.name}」{duration_error}",
                    status_code=400,
                )
        clean_text = strip_emotion_tags(text, emotion_registry).strip()
        if not clean_text:
            return error_response("试听文本为空", status_code=400)

        try:
            providers = await resolve_provider_bundle(self.context, self.config)
        except ProviderResolutionError as exc:
            return error_response(f"无法解析 TTS Provider：{exc}", status_code=400)
        if not is_gsv_provider(providers.tts):
            return error_response(
                "当前 TTS Provider 不是 gsv_tts_selfhost，无法按 profile 试听",
                status_code=400,
            )
        weight_manager = self.manager._weight_manager_for(providers.tts)
        preview_root = self.data_dir / "tmp"
        preview_root.mkdir(parents=True, exist_ok=True)
        try:
            with tempfile.TemporaryDirectory(
                prefix="preview-", dir=str(preview_root)
            ) as temp_dir:
                service = EmotionTTSService(
                    provider=providers.tts,
                    config=self.config,
                    registry=emotion_registry,
                    temp_dir=temp_dir,
                    weight_manager=weight_manager,
                    gpt_weights_path=profile.gpt_weights_path,
                    sovits_weights_path=profile.sovits_weights_path,
                )
                weight_result = await service.ensure_weights()
                if weight_result is not None and not weight_result.ok:
                    return error_response(
                        f"权重切换失败：{weight_result.error}",
                        status_code=400,
                    )
                path = await asyncio.wait_for(
                    service.get_audio(clean_text, emotion), timeout=180.0
                )
                audio_file = Path(str(path))
                try:
                    data = await asyncio.to_thread(audio_file.read_bytes)
                finally:
                    try:
                        audio_file.unlink(missing_ok=True)
                    except OSError:
                        pass
                if not data:
                    return error_response("TTS 返回了空音频", status_code=500)
                mime = "audio/wav"
                if data[:3] == b"ID3" or data[:2] == b"\xff\xfb":
                    mime = "audio/mpeg"
                return json_response(
                    {
                        "audio_base64": base64.b64encode(data).decode("ascii"),
                        "mime": mime,
                        "profile_id": profile.id,
                        "emotion": emotion.name if emotion is not None else "",
                        "bytes": len(data),
                    }
                )
        except asyncio.TimeoutError:
            return error_response("试听合成超时", status_code=504)
        except Exception as exc:
            logger.exception("[voice-call] 试听合成失败：%s", exc)
            return error_response(f"试听失败：{type(exc).__name__}: {exc}", status_code=500)
