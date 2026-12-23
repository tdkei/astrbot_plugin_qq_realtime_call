"""Visible Windows application windows for choosing microphone-use rules."""

from __future__ import annotations

import os
import sys
from typing import Any


MAX_WINDOW_CHOICES = 100
MAX_WINDOW_TITLE_LENGTH = 200


def summarize_window_choices(
    windows: list[tuple[int, str, int, str]],
    own_pid: int,
) -> list[dict[str, str]]:
    """Filter, sort and deduplicate visible-window records for the picker."""

    result: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for _hwnd, title, pid, app_name in windows:
        clean_title = " ".join(str(title or "").split())
        clean_app = str(app_name or "").strip()
        if not clean_title or not clean_app or int(pid) == int(own_pid):
            continue
        key = (clean_app.casefold(), clean_title.casefold())
        if key in seen:
            continue
        seen.add(key)
        result.append(
            {
                "title": clean_title[:MAX_WINDOW_TITLE_LENGTH],
                "app_name": clean_app,
            }
        )
    result.sort(
        key=lambda row: (
            row["app_name"].casefold(),
            row["title"].casefold(),
        )
    )
    return result[:MAX_WINDOW_CHOICES]


def _is_cloaked_window(hwnd: int) -> bool:
    """Hide DWM-cloaked UWP/background windows from the visible-window list."""

    try:
        import ctypes

        cloaked = ctypes.c_int(0)
        result = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            int(hwnd),
            14,  # DWMWA_CLOAKED
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return result == 0 and bool(cloaked.value)
    except Exception:
        return False


def list_visible_application_windows() -> list[dict[str, str]]:
    """Return visible top-level app windows with their process names.

    The list is only used as a local picker: window titles and process names
    are returned to the authenticated console and never persisted.  The
    stored rule remains the short process name returned as ``app_name``.
    """

    if sys.platform != "win32":
        return []
    import psutil
    import win32con
    import win32gui
    import win32process

    raw: list[tuple[int, str, int, str]] = []

    def visit(hwnd: int, _extra: Any) -> bool:
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if not title:
                return True
            if _is_cloaked_window(hwnd):
                return True
            ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            if ex_style & win32con.WS_EX_TOOLWINDOW:
                return True
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            if right <= left or bottom <= top:
                return True
            _thread_id, pid = win32process.GetWindowThreadProcessId(hwnd)
            if not pid:
                return True
            try:
                app_name = psutil.Process(int(pid)).name()
            except Exception:
                app_name = f"PID {int(pid)}"
            raw.append((int(hwnd), title, int(pid), app_name))
        except Exception:
            return True
        return True

    win32gui.EnumWindows(visit, None)
    return summarize_window_choices(raw, os.getpid())
