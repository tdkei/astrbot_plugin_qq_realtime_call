from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_qq_realtime_call import webui  # noqa: E402


@unittest.skipIf(webui.request is None, "AstrBot web API is not installed")
class PageApiRegistrationTests(unittest.TestCase):
    def test_registers_only_under_plugin_prefix(self) -> None:
        routes: list[tuple] = []
        context = SimpleNamespace(
            register_web_api=lambda route, handler, methods, desc: routes.append(
                (route, handler, methods, desc)
            ),
            get_config=lambda: {"dashboard": {"username": "admin"}},
        )
        manager = SimpleNamespace(is_active=lambda: False)
        plugin = SimpleNamespace(
            context=context,
            config={},
            manager=manager,
            data_dir=Path(tempfile.mkdtemp()),
        )
        api = webui.CallPageApi(plugin)
        self.assertTrue(api.register())
        names = {route for route, _handler, _methods, _desc in routes}
        self.assertEqual(
            names,
            {
                f"/{webui.PLUGIN_NAME}/page/status",
                f"/{webui.PLUGIN_NAME}/page/bootstrap",
                f"/{webui.PLUGIN_NAME}/page/save",
                f"/{webui.PLUGIN_NAME}/page/import_scan",
                f"/{webui.PLUGIN_NAME}/page/reference_audio",
                f"/{webui.PLUGIN_NAME}/page/reference_pick_file",
                f"/{webui.PLUGIN_NAME}/page/reference_pick_status",
                f"/{webui.PLUGIN_NAME}/page/ffmpeg_status",
                f"/{webui.PLUGIN_NAME}/page/ffmpeg_install",
                f"/{webui.PLUGIN_NAME}/page/reference_edit_analyze",
                f"/{webui.PLUGIN_NAME}/page/reference_edit_apply",
                f"/{webui.PLUGIN_NAME}/page/preview",
                f"/{webui.PLUGIN_NAME}/page/assistant/status",
                f"/{webui.PLUGIN_NAME}/page/assistant/save",
                f"/{webui.PLUGIN_NAME}/page/assistant/voiceprint/consent",
                f"/{webui.PLUGIN_NAME}/page/assistant/voiceprint/enroll",
                f"/{webui.PLUGIN_NAME}/page/assistant/voiceprint/delete",
                f"/{webui.PLUGIN_NAME}/page/assistant/voiceprint/files/pick",
                f"/{webui.PLUGIN_NAME}/page/assistant/voiceprint/files/pick_status",
                f"/{webui.PLUGIN_NAME}/page/assistant/voiceprint/files/preview",
                f"/{webui.PLUGIN_NAME}/page/assistant/voiceprint/files/enroll",
                f"/{webui.PLUGIN_NAME}/page/assistant/voiceprint/mic/record",
                f"/{webui.PLUGIN_NAME}/page/assistant/voiceprint/mic/finish",
                f"/{webui.PLUGIN_NAME}/page/assistant/voiceprint/mic/cancel",
                f"/{webui.PLUGIN_NAME}/page/assistant/verify_after_wake/consent",
                f"/{webui.PLUGIN_NAME}/page/assistant/report",
                f"/{webui.PLUGIN_NAME}/page/assistant/microphone_windows",
            },
        )
        self.assertTrue(all(route.startswith(f"/{webui.PLUGIN_NAME}/") for route in names))
        self.assertTrue(
            all(
                methods
                == (
                    ["GET"]
                    if route.endswith(
                        (
                            "/page/status",
                            "/page/bootstrap",
                            "/page/ffmpeg_status",
                            "/page/assistant/status",
                            "/page/assistant/report",
                            "/page/assistant/microphone_windows",
                        )
                    )
                    else ["POST"]
                )
                for route, _handler, methods, _desc in routes
            )
        )


class CallConsoleAssetTests(unittest.TestCase):
    def test_assistant_console_has_consent_gated_enrollment(self) -> None:
        root = Path(__file__).resolve().parents[1] / "pages" / "call-console"
        html = (root / "index.html").read_text(encoding="utf-8")
        js = (root / "assistant.js").read_text(encoding="utf-8")
        self.assertIn('id="assistant-section"', html)
        self.assertIn('id="assistant-consent-backdrop"', html)
        self.assertIn('id="assistant-retry-enroll"', html)
        self.assertIn('id="assistant-retry-hint"', html)
        self.assertIn('id="assistant-tools"', html)
        self.assertIn('id="assistant-microphone-use-mode"', html)
        self.assertNotIn('id="assistant-allow-other-mic"', html)
        self.assertIn('id="assistant-microphone-use-blacklist-wrap"', html)
        self.assertIn('id="assistant-microphone-use-whitelist-wrap"', html)
        for mode_label in (
            "其它应用占用时允许唤醒",
            "其它应用占用时不允许唤醒",
            "部分应用占用时不允许唤醒",
            "部分应用占用时允许唤醒",
        ):
            self.assertIn(mode_label, html)
        self.assertIn('id="assistant-window-pick-blacklist"', html)
        self.assertIn('id="assistant-window-pick-whitelist"', html)
        self.assertIn('id="assistant-window-picker-backdrop"', html)
        self.assertIn("page/assistant/microphone_windows", js)
        self.assertIn("openWindowPicker", js)
        self.assertIn("addWindowPickerSelections", js)
        self.assertIn('id="assistant-voiceprint-threshold"', html)
        self.assertIn('id="assistant-voiceprint-file-block"', html)
        self.assertIn('id="assistant-voiceprint-files-pick"', html)
        self.assertIn('id="assistant-voiceprint-files-enroll"', html)
        self.assertIn('id="assistant-voiceprint-preview-audio"', html)
        self.assertIn("不修改、不复制、不删除原文件", html)
        self.assertIn('id="assistant-verify-after-wake"', html)
        self.assertIn("确认关闭唤醒后的声纹复核", html)
        self.assertIn("任何靠近麦克风的人都可以追加指令", html)
        self.assertIn("5 秒后才可确认", html)
        self.assertIn(
            "page/assistant/verify_after_wake/consent", js
        )
        self.assertIn("assistant-verify-disable-confirm", js)
        self.assertIn("后台常驻麦克风", html)
        self.assertIn("后台常驻占用所选麦克风", html)
        self.assertIn("允许语音助手使用完整 AstrBot 能力", html)
        self.assertIn('id="assistant-wake-routes"', html)
        self.assertIn('id="assistant-route-add"', html)
        self.assertNotIn('id="assistant-wake-word"', html)
        self.assertIn("没有单独或默认的唤醒词", html)
        self.assertIn("每个唤醒词都必须选择机器人实例", js)
        self.assertIn("wake_word_instances", js)
        self.assertIn("assistant-route-word", js)
        self.assertIn("assistant-route-instance", js)
        self.assertIn("instance_choices", js)
        self.assertIn("沿用当前主人会话的 Agent", js)
        self.assertIn("已降级为仅插件 / MCP 工具", js)
        self.assertIn("授权采集声纹", html)
        self.assertIn("麦克风录音和所选的音频文件只用于提取声纹", html)
        self.assertIn("原始录音在提取后立即丢弃", html)
        self.assertIn("未授权人员的语音不得被用于建立声纹档案", html)
        self.assertIn("page/assistant/voiceprint/consent", js)
        self.assertIn("page/assistant/voiceprint/mic/record", js)
        self.assertIn("page/assistant/voiceprint/mic/finish", js)
        self.assertIn("page/assistant/voiceprint/mic/cancel", js)
        self.assertIn('id="assistant-mic-batch-continue"', html)
        self.assertIn('id="assistant-mic-batch-finish"', html)
        self.assertIn('id="assistant-mic-batch-cancel"', html)
        self.assertIn("继续录入", html)
        self.assertIn("不再录入，提取声纹", html)
        self.assertIn("continueMicBatch", js)
        self.assertIn("finishMicBatch", js)
        self.assertIn("retryVoiceprintEnrollment", js)
        self.assertIn("voiceprint_retry_token", js)
        self.assertIn("page/assistant/voiceprint/files/pick", js)
        self.assertIn("page/assistant/voiceprint/files/preview", js)
        self.assertIn("page/assistant/voiceprint/files/enroll", js)
        self.assertIn("voiceprintFiles", js)
        self.assertIn("无需再次同意授权", js)
        self.assertIn("assistant-consent-confirm", js)
        self.assertIn("countdown", js.casefold())
        self.assertIn("page/assistant/voiceprint/delete", js)
        self.assertIn("page/assistant/report", js)
        self.assertIn("assistant-tools", js)
        self.assertIn("microphone_use_mode", js)
        self.assertIn("updateMicrophoneUseModeVisibility", js)
        self.assertIn('id="assistant-microphone-use-whitelist"', html)
        self.assertIn('id="assistant-microphone-use-blacklist"', html)
        self.assertIn("microphone_use_whitelist", js)
        self.assertIn("microphone_use_blacklist", js)
        self.assertNotIn("other_microphone_rule", js)
        self.assertIn("voiceprint_threshold", js)
        self.assertIn("other_microphone_apps", js)
        self.assertIn('id="assistant-report"', html)
        self.assertIn("导出错误报告", html)
        self.assertIn("报告不包含音频", js)
        self.assertIn("stt-risk-banner", js)

    def test_form_controls_stay_light_when_host_sets_dark_color_scheme(self) -> None:
        root = Path(__file__).resolve().parents[1] / "pages" / "call-console"
        css = (root / "style.css").read_text(encoding="utf-8")
        html = (root / "index.html").read_text(encoding="utf-8")
        # AstrBot's bridge sets an inline color-scheme: dark on <html> in dark
        # mode. The page is light, so our rule must win over that inline style
        # and native controls must be styled explicitly as well.
        self.assertIn("color-scheme: light !important", css)
        self.assertIn('name="color-scheme" content="light"', html)
        self.assertIn('input[type="checkbox"]', css)
        self.assertIn("accent-color: var(--accent)", css)
        self.assertIn("select option", css)
        self.assertIn("-webkit-text-fill-color", css)

    def test_console_has_direct_reference_audio_player(self) -> None:
        root = Path(__file__).resolve().parents[1] / "pages" / "call-console"
        html = (root / "index.html").read_text(encoding="utf-8")
        js = (root / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="reference-audio"', html)
        self.assertIn('id="reference-status"', html)
        self.assertIn("page/reference_audio", js)
        self.assertIn("play-reference", js)
        self.assertIn("试听参考音", js)
        self.assertIn("choose-reference-file", js)
        self.assertIn("reference_pick_file", js)
        self.assertIn("选择文件", js)

    def test_floating_single_save_button_and_leave_guard(self) -> None:
        root = Path(__file__).resolve().parents[1] / "pages" / "call-console"
        html = (root / "index.html").read_text(encoding="utf-8")
        js = (root / "app.js").read_text(encoding="utf-8")
        css = (root / "style.css").read_text(encoding="utf-8")
        self.assertIn('id="floating-save" class="floating-save"', html)
        self.assertRegex(html, r'id="floating-save"[^>]*>保存</button>')
        self.assertNotIn('id="save-profiles"', html)
        self.assertNotIn('id="save-emotions"', html)
        self.assertNotIn("保存并热重载", html)
        self.assertIn("beforeunload", js)
        self.assertIn("isDirty()", js)
        self.assertIn("unsaved-hint", js)
        self.assertIn("position: fixed", css)
        self.assertIn(".floating-save", css)

    def test_tts_preview_uses_manager_session_lock(self) -> None:
        source = (
            Path(__file__).resolve().parents[1] / "webui.py"
        ).read_text(encoding="utf-8")
        self.assertIn('lock = getattr(self.manager, "_lock", None)', source)
        self.assertIn("async with lock:", source)
        self.assertIn("_preview_from_payload", source)


if __name__ == "__main__":
    unittest.main()
