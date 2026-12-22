from __future__ import annotations

import asyncio
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import qq_windows  # noqa: E402
from core.call_context import OwnerEventSnapshot  # noqa: E402
from core.manager import VoiceCallManager, detect_call_window_state  # noqa: E402
from core.qq_windows import WindowInfo  # noqa: E402


class FakeSession:
    instances: list["FakeSession"] = []

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.providers = kwargs.get("providers")
        self.reason = kwargs.get("reason")
        self.call_hwnd = kwargs.get("call_hwnd")
        self.closed = False
        self.started = False
        self.started_at = 0.0
        self.stop_reasons: list[str] = []
        self.last_error = ""
        self.awaiting_answer = bool(kwargs.get("wait_for_answer"))
        self.listening_reasons: list[str] = []
        FakeSession.instances.append(self)

    async def start(self) -> None:
        self.started = True
        self.started_at = time.time()

    def begin_listening(self, reason: str = "") -> bool:
        if not self.awaiting_answer:
            return False
        self.awaiting_answer = False
        self.listening_reasons.append(reason)
        return True

    async def stop(self, reason: str = "") -> None:
        self.stop_reasons.append(reason)
        self.closed = True

    def status(self) -> dict:
        return {
            "running": self.started and not self.closed,
            "reason": self.reason,
            "capture": "fake",
            "output_device": "fake",
            "providers": {"stt": "fake", "tts": "fake", "llm": "fake"},
            "utterance_count": 0,
            "history_messages": 0,
            "last_error": self.last_error,
            "awaiting_answer": self.awaiting_answer,
        }


def make_config(**overrides) -> dict:
    config = {
        "enabled": True,
        "owner_qq": "10001",
        "providers": {
            "stt_provider_id": "whisper_selfhost",
            "tts_provider_id": "gsv_tts",
            "llm_provider_id": "",
        },
        "windows_call": {
            "enabled": True,
            "watcher_enabled": True,
            "poll_seconds": 0.01,
            "auto_listen": True,
            "auto_answer": True,
            "allowed_callers": ["主人"],
            "call_window_title": "语音通话",
            "answer_button_names": ["接听"],
            "hangup_button_names": ["挂断"],
            "qq_process_names": ["qq.exe"],
            "outgoing": {
                "contact_title": "主人",
                "use_uia": True,
                "dial_button_names": ["语音通话"],
                "fallback_offset_from_right": 285,
                "fallback_offset_y": 84,
                "timeout_seconds": 3,
            },
        },
    }
    config.update(overrides)
    return config


async def fake_resolve(context, config, umo=None):
    return object()


class ManagerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        FakeSession.instances = []
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def make_manager(self, config: dict | None = None) -> VoiceCallManager:
        manager = VoiceCallManager(
            context=object(),
            config=config or make_config(),
            data_dir=self._tmp.name,
        )
        manager.windows_supported = True
        manager.poll_seconds = 0.01
        return manager

    async def test_access_control(self) -> None:
        manager = self.make_manager()
        self.assertTrue(manager.access_ok("10001", False))
        self.assertTrue(manager.access_ok("99999", True))
        self.assertFalse(manager.access_ok("99999", False))
        self.assertFalse(manager.access_ok("", True))

    async def test_manual_listen_and_stop(self) -> None:
        manager = self.make_manager()
        with (
            patch("core.manager.resolve_provider_bundle", fake_resolve),
            patch("core.manager.VoiceCallSession", FakeSession),
        ):
            message = await manager.start_manual_listen()
            self.assertIn("已开始监听", message)
            self.assertIsInstance(manager.session, FakeSession)
            self.assertTrue(manager.session.started)
            self.assertTrue(manager.manual_session)
            session = manager.session
            stop_message = await manager.stop_session("test")
            self.assertIn("已停止", stop_message)
            self.assertTrue(session.closed)
            self.assertIsNone(manager.session)

    async def test_call_end_flushes_the_whole_call_once(self) -> None:
        manager = self.make_manager()
        snapshot = OwnerEventSnapshot(
            umo="platform_a:FriendMessage:10001",
            platform_id="platform_a",
            platform_name="aiocqhttp",
            session_id="10001",
            self_id="bot-a",
            sender_id="10001",
            sender_name="owner",
        )
        manager._ensure_instance("bot-a", snapshot)
        manager._last_owner_instance_key = "bot-a"
        with (
            patch("core.manager.resolve_provider_bundle", fake_resolve),
            patch("core.manager.VoiceCallSession", FakeSession),
            patch.object(
                manager.memory_writeback, "flush_call", return_value=True
            ) as flush,
        ):
            await manager.start_manual_listen(self_id="bot-a")
            session = manager.session
            assert session is not None
            call_id = manager._active_call_id
            session.kwargs["on_turn_finished"](
                {
                    "turn_id": "call-turn-1",
                    "timestamp": 1.0,
                    "user_text": "你好",
                    "assistant_text": "你好呀",
                    "completed": True,
                    "interrupted": False,
                    "error": False,
                }
            )
            self.assertIn(call_id, manager.memory_writeback._pending_calls)
            await manager.stop_session("test")
            flush.assert_called_once_with(call_id, reason="test")
        await asyncio.sleep(0)

    async def test_outgoing_dials_then_starts_session(self) -> None:
        manager = self.make_manager()
        window = WindowInfo(7, "语音通话", 0, 0, 100, 100)
        with (
            patch("core.manager.resolve_provider_bundle", fake_resolve),
            patch("core.manager.VoiceCallSession", FakeSession),
            patch.object(qq_windows, "list_call_windows", return_value=[]),
            patch.object(qq_windows, "place_call", return_value=window) as place,
            patch.object(qq_windows, "hangup_call", return_value={"clicked": True}),
        ):
            result = await manager.start_outgoing_call()
        self.assertEqual(result, "")
        place.assert_called_once()
        self.assertIsNotNone(manager.session)
        self.assertEqual(manager.session.call_hwnd, 7)
        self.assertEqual(manager.session.reason, "outgoing")
        self.assertIn(7, manager._known_hwnds)

    def test_call_window_text_state_detector(self) -> None:
        self.assertEqual(
            detect_call_window_state(
                ["语音通话", "等待对方接听...", "关闭麦克风", "挂断"]
            ),
            "ringing",
        )
        self.assertEqual(
            detect_call_window_state(["语音通话", "等待对方接受邀请"]),
            "ringing",
        )
        self.assertEqual(
            detect_call_window_state(["语音通话", "关闭麦克风", "屏幕共享", "挂断"]),
            "connected",
        )
        self.assertEqual(
            detect_call_window_state(["语音通话", "00:12"]), "connected"
        )
        self.assertEqual(
            detect_call_window_state(["语音通话", "主人"]), "unknown"
        )

    async def test_outgoing_waits_for_window_connected_before_listening(self) -> None:
        manager = self.make_manager()
        window = WindowInfo(7, "语音通话", 0, 0, 100, 100)
        with (
            patch("core.manager.resolve_provider_bundle", fake_resolve),
            patch("core.manager.VoiceCallSession", FakeSession),
            patch.object(qq_windows, "list_call_windows", return_value=[]),
            patch.object(qq_windows, "place_call", return_value=window),
            patch.object(qq_windows, "hangup_call", return_value={"clicked": True}),
        ):
            await manager.start_outgoing_call()
        session = manager.session
        self.assertIsInstance(session, FakeSession)
        assert session is not None
        self.assertTrue(session.awaiting_answer)
        with patch.object(
            qq_windows,
            "window_texts",
            return_value=["语音通话", "等待对方接听...", "关闭麦克风", "挂断"],
        ):
            self.assertFalse(await manager._maybe_mark_session_answered(session))
        self.assertTrue(session.awaiting_answer)
        with patch.object(
            qq_windows,
            "window_texts",
            return_value=["语音通话", "关闭麦克风", "屏幕共享", "挂断"],
        ):
            self.assertTrue(await manager._maybe_mark_session_answered(session))
        self.assertFalse(session.awaiting_answer)
        self.assertEqual(session.listening_reasons, ["window_text"])
        await manager.stop_session("test")

    async def test_answer_wait_timeout_starts_listening_as_fallback(self) -> None:
        manager = self.make_manager()
        manager.answer_wait_timeout_seconds = 1.0
        window = WindowInfo(7, "语音通话", 0, 0, 100, 100)
        with (
            patch("core.manager.resolve_provider_bundle", fake_resolve),
            patch("core.manager.VoiceCallSession", FakeSession),
            patch.object(qq_windows, "list_call_windows", return_value=[]),
            patch.object(qq_windows, "place_call", return_value=window),
            patch.object(qq_windows, "hangup_call", return_value={"clicked": True}),
        ):
            await manager.start_outgoing_call()
        session = manager.session
        assert session is not None
        session.started_at = time.time() - 2.0
        with patch.object(
            qq_windows, "window_texts", return_value=["语音通话"]
        ):
            self.assertTrue(await manager._maybe_mark_session_answered(session))
        self.assertEqual(session.listening_reasons, ["answer_timeout"])
        await manager.stop_session("test")

    async def test_outgoing_busy_when_call_window_exists(self) -> None:
        manager = self.make_manager()
        window = WindowInfo(8, "语音通话", 0, 0, 100, 100)
        with patch.object(qq_windows, "list_call_windows", return_value=[window]):
            with self.assertRaises(Exception) as ctx:
                await manager.start_outgoing_call()
        self.assertIn("已经存在", str(ctx.exception))

    async def test_watcher_detects_answers_and_stops(self) -> None:
        manager = self.make_manager()
        call_windows: list[WindowInfo] = [
            WindowInfo(5, "语音通话", 0, 0, 100, 100)
        ]
        window_texts = ["语音通话", "主人"]
        answered: list[int] = []

        def list_calls(*args, **kwargs):
            return list(call_windows)

        def answer(hwnd, names):
            answered.append(hwnd)
            return {"clicked": True, "button": "接听", "action": "answer"}

        with (
            patch("core.manager.resolve_provider_bundle", fake_resolve),
            patch("core.manager.VoiceCallSession", FakeSession),
            patch.object(qq_windows, "list_call_windows", side_effect=list_calls),
            patch.object(
                qq_windows,
                "window_texts",
                side_effect=lambda *args: list(window_texts),
            ),
            patch.object(qq_windows, "answer_call", side_effect=answer),
            patch.object(qq_windows, "hangup_call", return_value={"clicked": True}),
            patch.object(qq_windows, "shutdown_ui_worker", return_value=None),
        ):
            await manager.start()
            for _ in range(100):
                if manager.session is not None and answered:
                    break
                await asyncio.sleep(0.02)
            self.assertIsNotNone(manager.session)
            self.assertTrue(manager.session.started)
            self.assertEqual(answered, [5])
            # Clicking the answer button is not enough: keep dropping frames
            # until the call window reports that the call is connected.
            self.assertTrue(manager.session.awaiting_answer)
            self.assertEqual(manager.session.listening_reasons, [])
            window_texts[:] = ["语音通话", "关闭麦克风", "屏幕共享", "挂断"]
            for _ in range(100):
                if not manager.session.awaiting_answer:
                    break
                await asyncio.sleep(0.02)
            self.assertFalse(manager.session.awaiting_answer)
            self.assertEqual(
                manager.session.listening_reasons, ["window_text"]
            )
            session = manager.session
            call_windows.clear()
            for _ in range(100):
                if manager.session is None:
                    break
                await asyncio.sleep(0.02)
            # _stop_session clears self.session before the stop task finishes.
            await asyncio.sleep(0.02)
            self.assertIsNone(manager.session)
            self.assertTrue(session.closed)
            await manager.shutdown()

    async def test_outgoing_sets_owner_peer_and_instance_key(self) -> None:
        config = make_config()
        config["windows_call"]["outgoing"]["contact_title"] = "好友"
        manager = self.make_manager(config)
        window = WindowInfo(7, "语音通话", 0, 0, 100, 100)
        with (
            patch("core.manager.resolve_provider_bundle", fake_resolve),
            patch("core.manager.VoiceCallSession", FakeSession),
            patch.object(qq_windows, "list_call_windows", return_value=[]),
            patch.object(qq_windows, "place_call", return_value=window),
            patch.object(qq_windows, "hangup_call", return_value={"clicked": True}),
        ):
            await manager.start_outgoing_call(self_id="bot-a")
            self.assertEqual(manager.active_instance_key, "bot-a")
            state = manager.instances["bot-a"]
            self.assertEqual(state.peer.qq, "10001")
            self.assertEqual(state.peer.display_name, "好友")
            self.assertEqual(state.peer.relation, "owner")
            self.assertEqual(state.peer.source, "configured")
            status_a = manager.status("bot-a")
            self.assertEqual(status_a["peer"]["qq"], "10001")
            self.assertIsNotNone(status_a["session"])
            self.assertTrue(status_a["instances"][0]["active"])
            status_b = manager.status("bot-b")
            self.assertIsNone(status_b["session"])
            self.assertIsNone(status_b["peer"])
            with self.assertRaises(Exception) as ctx:
                await manager.start_outgoing_call(self_id="bot-b")
            self.assertIn("bot-a", str(ctx.exception))
            self.assertTrue(manager.is_active("bot-a"))
            self.assertFalse(manager.is_active("bot-b"))
            await manager.stop_session(instance_key="bot-a")

    async def test_instance_switching_does_not_stop_other_instance(self) -> None:
        manager = self.make_manager()
        with (
            patch("core.manager.resolve_provider_bundle", fake_resolve),
            patch("core.manager.VoiceCallSession", FakeSession),
        ):
            await manager.start_manual_listen(self_id="bot-a")
            self.assertTrue(manager.is_active("bot-a"))
            blocked_stop = await manager.stop_session(
                "test", instance_key="bot-b"
            )
            self.assertIn("另一个机器人实例", blocked_stop)
            self.assertTrue(manager.is_active("bot-a"))
            blocked_hangup = await manager.hangup(instance_key="bot-b")
            self.assertIn("另一个机器人实例", blocked_hangup)
            self.assertTrue(manager.is_active("bot-a"))
            await manager.stop_session("test", instance_key="bot-a")
            self.assertFalse(manager.is_active())

    async def test_unknown_incoming_is_not_auto_listened(self) -> None:
        manager = self.make_manager()
        call_windows = [WindowInfo(5, "语音通话", 0, 0, 100, 100)]
        with (
            patch("core.manager.resolve_provider_bundle", fake_resolve),
            patch("core.manager.VoiceCallSession", FakeSession),
            patch.object(qq_windows, "list_call_windows", return_value=call_windows),
            patch.object(
                qq_windows,
                "window_texts",
                return_value=["语音通话", "陌生人"],
            ),
            patch.object(qq_windows, "shutdown_ui_worker", return_value=None),
        ):
            await manager.start()
            await asyncio.sleep(0.12)
            self.assertIsNone(manager.session)
            self.assertEqual(manager._known_hwnds, {5})
            await manager.shutdown()

    async def test_remember_owner_event_keeps_snapshot_per_self_id(self) -> None:
        manager = self.make_manager()

        def fake_event(self_id: str, platform_id: str, umo: str):
            return SimpleNamespace(
                unified_msg_origin=umo,
                get_self_id=lambda: self_id,
                get_sender_id=lambda: "10001",
                get_sender_name=lambda: "好友",
                is_private_chat=lambda: True,
                get_platform_name=lambda: "aiocqhttp",
                get_message_type=lambda: "FriendMessage",
                message_obj=SimpleNamespace(
                    self_id=self_id,
                    session_id="10001",
                    sender=SimpleNamespace(user_id="10001", nickname="好友"),
                ),
                platform_meta=SimpleNamespace(id=platform_id, name="aiocqhttp"),
                session_id="10001",
            )

        manager.remember_owner_event(
            fake_event("bot-a", "platform_a", "platform_a:FriendMessage:10001")
        )
        manager.remember_owner_event(
            fake_event("bot-b", "key", "key:FriendMessage:10001")
        )
        self.assertEqual(manager._last_owner_instance_key, "bot-b")
        self.assertEqual(
            manager._snapshot_for_instance("bot-a").umo,
            "platform_a:FriendMessage:10001",
        )
        self.assertEqual(
            manager._snapshot_for_instance("bot-b").umo,
            "key:FriendMessage:10001",
        )
        self.assertEqual(manager.instances["bot-a"].self_id, "bot-a")
        self.assertEqual(manager.instances["bot-b"].self_id, "bot-b")

    async def test_incoming_instance_hint_waits_for_call_invite_event(self) -> None:
        manager = self.make_manager()
        since = time.time()

        def call_invite_event(self_id: str, platform_id: str, umo: str):
            return SimpleNamespace(
                unified_msg_origin=umo,
                get_self_id=lambda: self_id,
                get_sender_id=lambda: "10001",
                get_sender_name=lambda: "好友",
                is_private_chat=lambda: True,
                get_platform_name=lambda: "aiocqhttp",
                get_message_type=lambda: "FriendMessage",
                get_message_str=lambda: "",
                message_obj=SimpleNamespace(
                    self_id=self_id,
                    session_id="10001",
                    sender=SimpleNamespace(user_id="10001", nickname="好友"),
                ),
                platform_meta=SimpleNamespace(id=platform_id, name="aiocqhttp"),
                session_id="10001",
            )

        async def deliver_call_invite() -> None:
            await asyncio.sleep(0.05)
            manager.remember_owner_event(
                call_invite_event("bot-b", "key", "key:FriendMessage:10001")
            )

        task = asyncio.create_task(deliver_call_invite())
        key = await manager._await_incoming_instance_hint(since, timeout=1.0)
        await task
        self.assertEqual(key, "bot-b")
        self.assertTrue(manager._last_owner_event_empty)

    async def test_incoming_call_uses_invite_event_instead_of_stale_last_owner(self) -> None:
        manager = self.make_manager()

        def event(self_id: str, platform_id: str, umo: str, text: str):
            return SimpleNamespace(
                unified_msg_origin=umo,
                get_self_id=lambda: self_id,
                get_sender_id=lambda: "10001",
                get_sender_name=lambda: "好友",
                is_private_chat=lambda: True,
                get_platform_name=lambda: "aiocqhttp",
                get_message_type=lambda: "FriendMessage",
                get_message_str=lambda: text,
                message_obj=SimpleNamespace(
                    self_id=self_id,
                    session_id="10001",
                    sender=SimpleNamespace(user_id="10001", nickname="好友"),
                ),
                platform_meta=SimpleNamespace(id=platform_id, name="aiocqhttp"),
                session_id="10001",
            )

        manager.remember_owner_event(
            event("bot-a", "platform_a", "platform_a:FriendMessage:10001", "hi")
        )
        manager.remember_owner_event(
            event("bot-b", "key", "key:FriendMessage:10001", "hi")
        )
        # bot-a is the most recent ordinary chat, but the call arrives at bot-b.
        manager.remember_owner_event(
            event("bot-a", "platform_a", "platform_a:FriendMessage:10001", "latest chat")
        )
        self.assertEqual(manager._last_owner_instance_key, "bot-a")
        call_windows = [WindowInfo(5, "语音通话", 0, 0, 100, 100)]
        with (
            patch("core.manager.resolve_provider_bundle", fake_resolve),
            patch("core.manager.VoiceCallSession", FakeSession),
            patch.object(qq_windows, "list_call_windows", return_value=call_windows),
            patch.object(qq_windows, "window_texts", return_value=["语音通话", "主人"]),
            patch.object(qq_windows, "answer_call", return_value={"clicked": True}),
            patch.object(qq_windows, "shutdown_ui_worker", return_value=None),
        ):
            await manager.start()
            await asyncio.sleep(0.08)
            self.assertIsNone(manager.session)  # waiting for the invite event
            manager.remember_owner_event(
                event("bot-b", "key", "key:FriendMessage:10001", "")
            )
            for _ in range(100):
                if manager.session is not None:
                    break
                await asyncio.sleep(0.02)
            self.assertIsNotNone(manager.session)
            self.assertEqual(manager.active_instance_key, "bot-b")
            self.assertEqual(manager.session.kwargs["instance_id"], "bot-b")
            self.assertEqual(manager.session.kwargs["owner_snapshot"].self_id, "bot-b")
            await manager.shutdown()

    async def test_vram_cleanup_runs_once_when_idle(self) -> None:
        manager = self.make_manager()

        class CleanupWeightManager:
            needs_cleanup = True
            calls = 0

            async def restart_after_switch(self) -> bool:
                self.calls += 1
                self.needs_cleanup = False
                return True

        fake_weight_manager = CleanupWeightManager()
        manager._weight_managers["http://127.0.0.1:9880"] = fake_weight_manager
        manager._schedule_weight_vram_cleanup()
        for _ in range(50):
            if fake_weight_manager.calls:
                break
            await asyncio.sleep(0.02)
        self.assertEqual(fake_weight_manager.calls, 1)
        self.assertFalse(fake_weight_manager.needs_cleanup)
        await manager.shutdown()

    async def test_incoming_instance_matches_qq_owner_process_paths(self) -> None:
        manager = self.make_manager()
        manager._ensure_instance("100000001")
        manager._ensure_instance("100000002")
        instance_a_paths = [
            r"C:\Users\x\Documents\Tencent Files\100000001\nt_qq\nt_db\settings.db",
            r"C:\Users\x\AppData\Roaming\QQ\Partitions\qqnt_100000001\DIPS",
        ]
        instance_b_paths = [
            r"C:\Users\x\Documents\Tencent Files\100000002\nt_qq\nt_db\settings.db"
        ]
        self.assertEqual(
            manager._instance_from_owner_paths(instance_a_paths), "100000001"
        )
        self.assertEqual(manager._instance_from_owner_paths(instance_b_paths), "100000002")
        self.assertEqual(manager._instance_from_owner_paths([]), "")

    def test_snapshot_for_instance_does_not_leak_from_another_bot(self) -> None:
        manager = self.make_manager()
        snapshot = OwnerEventSnapshot(
            umo="key:FriendMessage:10001",
            platform_id="key",
            platform_name="aiocqhttp",
            session_id="10001",
            self_id="bot-b",
            sender_id="10001",
        )
        manager._owner_snapshot = snapshot
        manager._owner_snapshots["bot-b"] = snapshot
        self.assertIs(manager._snapshot_for_instance("bot-b"), snapshot)
        self.assertIsNone(manager._snapshot_for_instance("bot-a"))

    def test_owner_snapshot_from_connected_aiocqhttp_platform(self) -> None:
        manager = self.make_manager()
        manager.context = SimpleNamespace(
            platform_manager=SimpleNamespace(
                platform_insts=[
                    SimpleNamespace(
                        meta=lambda: SimpleNamespace(
                            id="platform_a", name="aiocqhttp"
                        ),
                        bot=SimpleNamespace(
                            _wsr_api_clients={"100000001": object()}
                        ),
                    )
                ]
            )
        )
        snapshot = manager._owner_snapshot_from_platform("100000001")
        self.assertIsNotNone(snapshot)
        assert snapshot is not None
        self.assertEqual(snapshot.umo, "platform_a:FriendMessage:10001")
        self.assertEqual(snapshot.platform_id, "platform_a")
        self.assertEqual(snapshot.platform_name, "aiocqhttp")
        self.assertEqual(snapshot.self_id, "100000001")
        self.assertIsNone(manager._owner_snapshot_from_platform("999999999"))

    async def test_incoming_window_process_snapshot_uses_connected_platform(self) -> None:
        manager = self.make_manager()
        manager._ensure_instance("100000001")
        manager._ensure_instance("100000002")
        manager.context = SimpleNamespace(
            platform_manager=SimpleNamespace(
                platform_insts=[
                    SimpleNamespace(
                        meta=lambda: SimpleNamespace(
                            id="platform_a", name="aiocqhttp"
                        ),
                        bot=SimpleNamespace(
                            _wsr_api_clients={"100000001": object()}
                        ),
                    )
                ]
            )
        )
        call_windows = [WindowInfo(5, "语音通话", 0, 0, 100, 100)]
        with (
            patch("core.manager.resolve_provider_bundle", fake_resolve),
            patch("core.manager.VoiceCallSession", FakeSession),
            patch.object(qq_windows, "list_call_windows", return_value=call_windows),
            patch.object(qq_windows, "window_texts", return_value=["语音通话", "主人"]),
            patch.object(qq_windows, "answer_call", return_value={"clicked": True}),
            patch.object(qq_windows, "shutdown_ui_worker", return_value=None),
            patch.object(
                manager,
                "_incoming_instance_from_window_process",
                return_value="100000001",
            ),
        ):
            await manager.start()
            for _ in range(100):
                if manager.session is not None:
                    break
                await asyncio.sleep(0.02)
            self.assertIsNotNone(manager.session)
            snapshot = manager.session.kwargs["owner_snapshot"]
            self.assertIsNotNone(snapshot)
            self.assertEqual(snapshot.umo, "platform_a:FriendMessage:10001")
            self.assertEqual(snapshot.self_id, "100000001")
            await manager.shutdown()


if __name__ == "__main__":
    unittest.main()
