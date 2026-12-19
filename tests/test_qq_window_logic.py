from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import qq_windows  # noqa: E402


class FakeGui:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.iconic = False

    def IsIconic(self, hwnd: int) -> bool:
        return self.iconic

    def ShowWindow(self, hwnd: int, command: int) -> None:
        self.calls.append(("ShowWindow", hwnd, command))

    def SetWindowPos(self, *args) -> None:
        self.calls.append(("SetWindowPos",) + args)

    def GetForegroundWindow(self) -> int:
        return 222

    def BringWindowToTop(self, hwnd: int) -> None:
        self.calls.append(("BringWindowToTop", hwnd))

    def SetForegroundWindow(self, hwnd: int) -> None:
        self.calls.append(("SetForegroundWindow", hwnd))


class FakeProcess:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def GetWindowThreadProcessId(self, hwnd: int) -> tuple[int, int]:
        return (100 if hwnd == 123 else 200, 1)

    def AttachThreadInput(self, current: int, other: int, attach: bool) -> None:
        self.calls.append((current, other, attach))


class FakeApi:
    def __init__(self) -> None:
        self.tid = 999

    def GetCurrentThreadId(self) -> int:
        return self.tid


class FakeControl:
    def __init__(
        self,
        name: str,
        control_type: str = "TextControl",
        *,
        help_text: str = "",
        automation_id: str = "",
        children: list["FakeControl"] | None = None,
    ) -> None:
        self.Name = name
        self.ControlTypeName = control_type
        self.HelpText = help_text
        self.AutomationId = automation_id
        self._children = children or []

    def GetChildren(self) -> list["FakeControl"]:
        return list(self._children)


def worker_with_fakes() -> tuple[qq_windows._UiWorker, FakeGui, FakeProcess, FakeApi]:
    worker = qq_windows._UiWorker.__new__(qq_windows._UiWorker)
    gui = FakeGui()
    process = FakeProcess()
    api = FakeApi()
    worker.win32gui = gui
    worker.win32process = process
    worker.win32api = api
    worker.win32con = SimpleNamespace(
        SW_RESTORE=9,
        HWND_TOPMOST=-1,
        SWP_NOMOVE=2,
        SWP_NOSIZE=1,
        SWP_SHOWWINDOW=64,
    )
    worker.user32 = SimpleNamespace(mouse_event=lambda *args: None)
    return worker, gui, process, api


class WindowLogicTests(unittest.TestCase):
    def test_force_foreground_uses_correct_thread_api(self) -> None:
        worker, gui, process, _ = worker_with_fakes()
        with patch.object(qq_windows.time, "sleep", return_value=None):
            worker._force_foreground(123)
        self.assertIn(("BringWindowToTop", 123), gui.calls)
        self.assertIn(("SetForegroundWindow", 123), gui.calls)
        self.assertIn((999, 200, True), process.calls)
        self.assertIn((999, 100, True), process.calls)
        self.assertIn((999, 100, False), process.calls)
        self.assertIn((999, 200, False), process.calls)

    def test_activate_does_not_unmaximize_normal_window(self) -> None:
        worker, gui, process, _ = worker_with_fakes()
        with patch.object(qq_windows.time, "sleep", return_value=None):
            worker._activate_and_raise(123)
        self.assertNotIn(("ShowWindow", 123, 9), gui.calls)

    def test_activate_restores_minimized_window_only(self) -> None:
        worker, gui, process, _ = worker_with_fakes()
        gui.iconic = True
        with patch.object(qq_windows.time, "sleep", return_value=None):
            worker._activate_and_raise(123)
        self.assertIn(("ShowWindow", 123, 9), gui.calls)

    def test_hangup_button_may_be_a_non_button_control(self) -> None:
        worker, _, _, _ = worker_with_fakes()
        hangup = FakeControl("挂断", "PaneControl")
        root = FakeControl("语音通话", children=[hangup])
        self.assertIsNone(worker._find_button(root, ["挂断"]))
        self.assertIs(worker._find_button(root, ["挂断"], allow_any_type=True), hangup)

    def test_hangup_button_can_match_accessibility_help_text(self) -> None:
        worker, _, _, _ = worker_with_fakes()
        hangup = FakeControl("", "ButtonControl", help_text="挂断电话")
        root = FakeControl("语音通话", children=[hangup])
        self.assertIs(worker._find_button(root, ["挂断"]), hangup)


if __name__ == "__main__":
    unittest.main()
