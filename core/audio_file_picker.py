"""Native Windows file picker for reference audio (runs on the AstrBot host)."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

AUDIO_FILE_TYPES = [
    ("音频文件", "*.wav *.mp3 *.flac *.ogg *.m4a *.aac *.wma"),
    ("所有文件", "*.*"),
]


def dialog_initial_values(initial_path: Any) -> tuple[str, str]:
    """Return (initial directory, initial file) for a file dialog."""

    text = str(initial_path or "").strip()
    if text:
        try:
            path = Path(text).expanduser()
            parent = path.parent
            if parent.is_dir():
                return str(parent), path.name if path.name else ""
        except OSError:
            pass
    try:
        home = Path.home()
        if home.is_dir():
            return str(home), ""
    except OSError:
        pass
    return "", ""


def pick_audio_file(initial_path: Any = "") -> str:
    """Open the native Windows Open File dialog and return the selected path.

    Tkinter's ``filedialog`` uses the Windows common file dialog. This function
    blocks until the user selects a file or cancels, so callers must run it in
    a worker thread (the WebUI API does this via ``run_in_executor``).
    """

    if sys.platform != "win32":
        raise RuntimeError("Windows 文件选择窗口仅在 Windows 上可用")
    import tkinter as tk
    from tkinter import filedialog

    initial_dir, initial_file = dialog_initial_values(initial_path)
    root = tk.Tk()
    try:
        root.withdraw()
        try:
            root.wm_attributes("-topmost", True)
        except Exception:
            pass
        options: dict[str, Any] = {
            "parent": root,
            "title": "选择参考音频（时长 3~10 秒）",
            "filetypes": AUDIO_FILE_TYPES,
        }
        if initial_dir:
            options["initialdir"] = initial_dir
        if initial_file:
            options["initialfile"] = initial_file
        selected = filedialog.askopenfilename(**options)
        return str(selected or "")
    finally:
        try:
            root.destroy()
        except Exception:
            logger.debug("[voice-call] 关闭文件选择窗口时出错", exc_info=True)
