"""Windows desktop QQ automation used to dial, answer and hang up calls.

QQ's protocol/OneBot layer does not expose native call APIs. This module uses
the logged-in Windows QQ client: it finds visible QQ windows and clicks the
call / answer / hang-up controls through UI Automation, with a configurable
coordinate fallback for dialing.

All UI Automation work runs on one dedicated thread. ``comtypes``/UIA uses a
single-threaded COM apartment and controls cannot safely be shared between
threads. That thread never imports the audio stack (`soundcard`), which uses
MTA COM on its own worker threads.
"""

from __future__ import annotations

import logging
import queue
import re
import sys
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_QQ_PROCESS_NAMES = ("qq.exe", "qqnt.exe")


class QQWindowError(RuntimeError):
    """QQ desktop window/UI automation error."""


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    def as_dict(self) -> dict[str, Any]:
        return {
            "hwnd": self.hwnd,
            "title": self.title,
            "rect": [self.left, self.top, self.right, self.bottom],
        }


def _normalise_process_names(names: list[str] | tuple[str, ...] | None) -> set[str]:
    result = {str(item).strip().casefold() for item in (names or []) if str(item).strip()}
    return result or set(DEFAULT_QQ_PROCESS_NAMES)


def _normalise_space(text: str) -> str:
    return re.sub(r"[\s·•\-_]+", "", str(text or "")).casefold()


class _UiWorker:
    """Owns the UIA COM apartment and executes all QQ window operations."""

    def __init__(self) -> None:
        self._tasks: "queue.Queue[tuple[str, tuple[Any, ...], dict[str, Any], Future[Any]] | None]" = queue.Queue()
        self._ready = threading.Event()
        self.init_error: BaseException | None = None
        self.uia_error: str = ""
        self.auto: Any = None
        self._uia_initializer: Any = None
        self.win32gui: Any = None
        self.win32api: Any = None
        self.win32con: Any = None
        self.win32process: Any = None
        self.user32: Any = None
        self._thread = threading.Thread(
            target=self._run,
            name="voice-call-qq-ui",
            daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(20):
            raise QQWindowError("QQ 界面线程初始化超时")
        if self.init_error is not None:
            raise QQWindowError(f"无法初始化 Windows QQ 界面控制：{self.init_error}")

    # ------------------------------------------------------------------ plumbing
    def _run(self) -> None:
        try:
            import ctypes

            import psutil  # noqa: F401  (used by _process_name)
            import win32api
            import win32con
            import win32gui
            import win32process

            self.win32gui = win32gui
            self.win32api = win32api
            self.win32con = win32con
            self.win32process = win32process
            self.user32 = ctypes.windll.user32
        except BaseException as exc:
            self.init_error = exc
            self._ready.set()
            return

        # UIA is optional for window enumeration, but required for answer and
        # fallback-free dialing. Never let its failure kill the worker.
        try:
            import uiautomation as auto
            from uiautomation import UIAutomationInitializerInThread

            # A dedicated thread is used; COM has to be initialised here even
            # if another thread imported uiautomation/comtypes first.
            self._uia_initializer = UIAutomationInitializerInThread()
            self.auto = auto
        except BaseException as exc:
            self.uia_error = f"{type(exc).__name__}: {exc}"
        finally:
            self._ready.set()

        while True:
            task = self._tasks.get()
            if task is None:
                break
            method_name, args, kwargs, future = task
            if future.cancelled():
                continue
            try:
                result = getattr(self, method_name)(*args, **kwargs)
            except BaseException as exc:
                try:
                    future.set_exception(exc)
                except Exception:
                    pass
            else:
                try:
                    future.set_result(result)
                except Exception:
                    pass

    def submit(self, method_name: str, *args: Any, timeout: float = 30.0, **kwargs: Any) -> Any:
        future: Future[Any] = Future()
        self._tasks.put((method_name, args, kwargs, future))
        try:
            return future.result(timeout=timeout)
        except TimeoutError as exc:
            future.cancel()
            raise QQWindowError(
                f"QQ 界面操作「{method_name}」在 {timeout:.0f} 秒内没有完成"
            ) from exc

    # ------------------------------------------------------------------ windows
    def _process_name(self, hwnd: int) -> str:
        try:
            import psutil

            _, pid = self.win32process.GetWindowThreadProcessId(hwnd)
            return psutil.Process(pid).name().casefold()
        except Exception:
            return ""

    def _visible_qq_windows(
        self,
        process_names: list[str] | tuple[str, ...] | None = None,
    ) -> list[WindowInfo]:
        wanted = _normalise_process_names(process_names)
        rows: list[WindowInfo] = []
        win32gui = self.win32gui

        def callback(hwnd: int, _: Any) -> bool:
            try:
                if not win32gui.IsWindowVisible(hwnd):
                    return True
                title = (win32gui.GetWindowText(hwnd) or "").strip()
                if not title:
                    return True
                if self._process_name(hwnd) not in wanted:
                    return True
                left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                if right <= left or bottom <= top:
                    return True
                rows.append(
                    WindowInfo(
                        hwnd=int(hwnd),
                        title=title,
                        left=int(left),
                        top=int(top),
                        right=int(right),
                        bottom=int(bottom),
                    )
                )
            except Exception:
                return True
            return True

        try:
            win32gui.EnumWindows(callback, None)
        except Exception as exc:
            raise QQWindowError(f"枚举 QQ 窗口失败：{exc}") from exc
        return rows

    def list_qq_windows(
        self,
        process_names: list[str] | tuple[str, ...] | None = None,
    ) -> list[WindowInfo]:
        return self._visible_qq_windows(process_names)

    def list_call_windows(
        self,
        call_window_title: str,
        process_names: list[str] | tuple[str, ...] | None = None,
    ) -> list[WindowInfo]:
        keyword = str(call_window_title or "语音通话").strip().casefold()
        if not keyword:
            keyword = "语音通话"
        return [
            window
            for window in self._visible_qq_windows(process_names)
            if keyword in window.title.casefold()
        ]

    def find_chat_window(self, contact_title: str) -> WindowInfo | None:
        wanted = str(contact_title or "").strip()
        if not wanted:
            return None
        windows = self._visible_qq_windows()
        for window in windows:
            if window.title == wanted:
                return window
        # Be tolerant of clients that append an account suffix, while never
        # matching the generic main window title "QQ".
        for window in windows:
            if window.title.casefold() == wanted.casefold():
                return window
        return None

    def _describe_window_titles(self) -> str:
        titles: list[str] = []
        for window in self._visible_qq_windows():
            if window.title not in titles:
                titles.append(window.title)
        return "、".join(titles[:12]) or "无"

    # ------------------------------------------------------------------ UI actions
    def _root(self, hwnd: int) -> Any:
        if self.auto is None:
            raise QQWindowError(f"UI Automation 不可用：{self.uia_error or '未加载'}")
        return self.auto.ControlFromHandle(int(hwnd))

    @staticmethod
    def _normalised_button_names(names: list[str] | tuple[str, ...] | None) -> list[str]:
        result: list[str] = []
        for item in names or []:
            text = str(item or "").strip()
            if text and text not in result:
                result.append(text)
        return result

    def _find_button(
        self,
        root: Any,
        names: list[str] | tuple[str, ...] | None,
        *,
        allow_any_type: bool = False,
    ) -> Any | None:
        wanted = [(_normalise_space(name), name) for name in self._normalised_button_names(names)]
        if not wanted:
            return None
        seen = 0
        try:
            # QQ's call view can expose well over 1200 UIA nodes. Walk this
            # breadth-first with a larger budget so a deep hangup control is
            # not missed after the first large sibling subtree fills the limit.
            queue = [root]
            index = 0
            while index < len(queue) and seen < 6000:
                control = queue[index]
                index += 1
                seen += 1
                try:
                    control_type = control.ControlTypeName
                    name = (control.Name or "").strip()
                except Exception:
                    continue
                try:
                    children = control.GetChildren()
                except Exception:
                    children = []
                candidate_texts = [name]
                for attribute in ("HelpText", "AutomationId"):
                    try:
                        candidate_texts.append(
                            str(getattr(control, attribute, "") or "").strip()
                        )
                    except Exception:
                        pass
                if allow_any_type or control_type == "ButtonControl":
                    for candidate_text in candidate_texts:
                        normalised = _normalise_space(candidate_text)
                        if not normalised:
                            continue
                        for wanted_norm, _ in wanted:
                            if normalised == wanted_norm or wanted_norm in normalised:
                                return control
                queue.extend(children or [])
        except Exception as exc:
            logger.debug("[voice-call] UIA 查找按钮失败：%s", exc)
        return None

    def _click_point(self, x: int, y: int) -> None:
        self.win32api.SetCursorPos((int(x), int(y)))
        time.sleep(0.05)
        self.user32.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.05)
        self.user32.mouse_event(0x0004, 0, 0, 0, 0)

    def _click_control(self, control: Any) -> bool:
        try:
            rect = control.BoundingRectangle
            left, top, right, bottom = (
                int(rect.left),
                int(rect.top),
                int(rect.right),
                int(rect.bottom),
            )
        except Exception:
            return False
        if right <= left or bottom <= top:
            return False
        self._click_point((left + right) // 2, (top + bottom) // 2)
        return True

    def _force_foreground(self, hwnd: int) -> None:
        win32gui = self.win32gui
        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, self.win32con.SW_RESTORE)
                time.sleep(0.2)
        except Exception:
            pass
        attached: list[int] = []
        try:
            current_tid = self.win32api.GetCurrentThreadId()
            foreground = win32gui.GetForegroundWindow()
            tids: list[int] = []
            if foreground:
                tids.append(self.win32process.GetWindowThreadProcessId(foreground)[0])
            tids.append(self.win32process.GetWindowThreadProcessId(hwnd)[0])
            for tid in tids:
                if tid and tid != current_tid:
                    try:
                        self.win32process.AttachThreadInput(current_tid, tid, True)
                        attached.append(tid)
                    except Exception:
                        pass
            try:
                win32gui.BringWindowToTop(hwnd)
                win32gui.SetForegroundWindow(hwnd)
            except Exception:
                pass
        finally:
            for tid in attached:
                try:
                    self.win32process.AttachThreadInput(
                        self.win32api.GetCurrentThreadId(), tid, False
                    )
                except Exception:
                    pass
        time.sleep(0.25)

    def _activate_and_raise(self, hwnd: int) -> None:
        try:
            # Restore only minimized windows. Calling SW_RESTORE on a
            # maximized window would un-maximize it and shift the button
            # coordinates away from the values captured before activation.
            if self.win32gui.IsIconic(hwnd):
                self.win32gui.ShowWindow(hwnd, self.win32con.SW_RESTORE)
        except Exception:
            pass
        try:
            self.win32gui.SetWindowPos(
                hwnd,
                self.win32con.HWND_TOPMOST,
                0,
                0,
                0,
                0,
                self.win32con.SWP_NOMOVE
                | self.win32con.SWP_NOSIZE
                | self.win32con.SWP_SHOWWINDOW,
            )
        except Exception:
            pass
        self._force_foreground(hwnd)

    def _unraise(self, hwnd: int) -> None:
        try:
            self.win32gui.SetWindowPos(
                hwnd,
                self.win32con.HWND_NOTOPMOST,
                0,
                0,
                0,
                0,
                self.win32con.SWP_NOMOVE | self.win32con.SWP_NOSIZE,
            )
        except Exception:
            pass

    def place_call(
        self,
        *,
        contact_title: str,
        call_window_title: str,
        dial_button_names: list[str] | tuple[str, ...],
        use_uia: bool,
        fallback_offset_from_right: int,
        fallback_offset_y: int,
        timeout_seconds: float,
        process_names: list[str] | tuple[str, ...] | None = None,
    ) -> WindowInfo:
        title = str(contact_title or "").strip()
        if not title:
            raise QQWindowError(
                "未配置聊天窗口标题（windows_call.outgoing.contact_title）。"
                "请先在机器人 QQ 电脑端打开与主人的私聊窗口，并把窗口标题填入配置。"
            )
        windows = self._visible_qq_windows(process_names)
        chat = None
        for window in windows:
            if window.title == title:
                chat = window
                break
        if chat is None:
            for window in windows:
                if window.title.casefold() == title.casefold():
                    chat = window
                    break
        if chat is None:
            raise QQWindowError(
                f"没有找到标题为「{title}」的 QQ 聊天窗口。"
                f"当前可见的 QQ 窗口：{self._describe_window_titles()}。"
                "请先在机器人 QQ 电脑端打开与主人的私聊窗口（独立聊天窗口）。"
            )

        win32gui = self.win32gui
        previous = win32gui.GetForegroundWindow()
        clicked_button = ""
        try:
            self._activate_and_raise(chat.hwnd)
            # A minimized window has a (-32000, -32000) rectangle before it is
            # restored. Always recompute the rectangle used by the coordinate
            # fallback after activation.
            try:
                fresh = win32gui.GetWindowRect(chat.hwnd)
                chat = WindowInfo(
                    hwnd=chat.hwnd,
                    title=chat.title,
                    left=int(fresh[0]),
                    top=int(fresh[1]),
                    right=int(fresh[2]),
                    bottom=int(fresh[3]),
                )
            except Exception:
                pass
            handled = False
            if use_uia and self.auto is not None:
                try:
                    root = self._root(chat.hwnd)
                    button = self._find_button(root, dial_button_names)
                    if button is not None:
                        clicked_button = str(getattr(button, "Name", "") or "UIA 按钮")
                        handled = self._click_control(button)
                except Exception as exc:
                    logger.debug("[voice-call] UIA 查找拨号按钮失败，使用坐标回退：%s", exc)
            if not handled:
                x = chat.right - int(fallback_offset_from_right)
                y = chat.top + int(fallback_offset_y)
                if not (chat.left <= x <= chat.right and chat.top <= y <= chat.bottom):
                    raise QQWindowError(
                        "拨号按钮坐标不在聊天窗口内，请调整 "
                        "fallback_offset_from_right / fallback_offset_y"
                    )
                clicked_button = f"坐标({x},{y})"
                self._click_point(x, y)
            logger.info(
                "[voice-call] 已在聊天窗口「%s」点击通话按钮：%s",
                chat.title,
                clicked_button,
            )
            deadline = time.monotonic() + max(3.0, float(timeout_seconds))
            while time.monotonic() < deadline:
                calls = self.list_call_windows(call_window_title, process_names)
                if calls:
                    return calls[0]
                time.sleep(0.2)
            raise QQWindowError(
                f"已点击「{title}」窗口中的通话按钮（{clicked_button}），"
                f"但在 {timeout_seconds:g} 秒内没有检测到「{call_window_title}」窗口。"
                "可能是坐标/按钮不匹配，或 QQ 弹出了需要选择的菜单。"
                "请通过 /voicecall 命令查看状态并在 QQ 中手动发起一次通话验证。"
            )
        finally:
            try:
                self._unraise(chat.hwnd)
            except Exception:
                pass
            if previous:
                try:
                    win32gui.SetForegroundWindow(previous)
                except Exception:
                    pass

    def get_window_texts(self, hwnd: int) -> list[str]:
        texts: list[str] = []
        try:
            title = self.win32gui.GetWindowText(hwnd)
            if title:
                texts.append(title)
        except Exception:
            pass
        if self.auto is None:
            return texts
        try:
            root = self._root(hwnd)
            stack = [root]
            seen = 0
            while stack and seen < 600:
                control = stack.pop()
                seen += 1
                try:
                    name = (control.Name or "").strip()
                except Exception:
                    name = ""
                if name and name not in texts:
                    texts.append(name)
                try:
                    children = control.GetChildren()
                except Exception:
                    children = []
                for child in reversed(children or []):
                    stack.append(child)
        except Exception as exc:
            logger.debug("[voice-call] 读取 QQ 通话窗口文本失败：%s", exc)
        return texts

    def window_matches_allowed(
        self,
        hwnd: int,
        title: str,
        allowed_callers: list[str] | tuple[str, ...],
        *,
        call_window_title: str = "",
    ) -> bool:
        wanted = [str(item).strip().casefold() for item in allowed_callers or [] if str(item).strip()]
        if not wanted:
            return False
        haystacks = [str(title or "").casefold()]
        if self.auto is not None:
            haystacks.extend(text.casefold() for text in self.get_window_texts(hwnd))
        for name in wanted:
            if any(name in text for text in haystacks):
                return True
        return False

    def _click_button_on_call(
        self,
        hwnd: int,
        button_names: list[str] | tuple[str, ...],
        action: str,
    ) -> dict[str, Any]:
        if not self.win32gui.IsWindow(hwnd):
            return {
                "clicked": False,
                "action": action,
                "message": "通话窗口已经关闭",
            }
        try:
            self._activate_and_raise(hwnd)
            if self.auto is None:
                return {
                    "clicked": False,
                    "action": action,
                    "message": f"UI Automation 不可用：{self.uia_error or '未加载'}",
                }
            root = self._root(hwnd)
            button = self._find_button(root, button_names)
            if button is None and action == "hangup":
                fallback_names = [
                    *self._normalised_button_names(button_names),
                    "挂断通话",
                    "结束语音通话",
                    "结束通话",
                    "结束语音",
                    "退出通话",
                    "hangup",
                    "hang up",
                    "end call",
                ]
                button = self._find_button(
                    root, fallback_names, allow_any_type=True
                )
            if button is None:
                try:
                    texts = self.get_window_texts(hwnd)
                    logger.debug(
                        "[voice-call] 挂断按钮未找到；通话窗口可访问文本：%s",
                        " | ".join(texts[:60]),
                    )
                except Exception:
                    pass
                if action == "hangup" and self._try_close_call_window(hwnd):
                    return {
                        "clicked": True,
                        "action": action,
                        "button": "window-close",
                        "message": "未找到挂断按钮，已关闭通话窗口",
                    }
                return {
                    "clicked": False,
                    "action": action,
                    "message": "没有在通话窗口找到按钮：" + "、".join(
                        self._normalised_button_names(button_names)
                    ),
                }
            clicked = self._click_control(button)
            return {
                "clicked": bool(clicked),
                "action": action,
                "button": str(getattr(button, "Name", "") or ""),
                "message": "已点击" if clicked else "找到了按钮但无法点击",
            }
        except Exception as exc:
            return {
                "clicked": False,
                "action": action,
                "message": f"{type(exc).__name__}: {exc}",
            }
        finally:
            try:
                self._unraise(hwnd)
            except Exception:
                pass

    def _try_close_call_window(self, hwnd: int) -> bool:
        """Last-resort hangup: closing the QQ call window ends the call."""

        try:
            self.win32gui.PostMessage(int(hwnd), self.win32con.WM_CLOSE, 0, 0)
        except Exception as exc:
            logger.debug("[voice-call] 关闭通话窗口失败：%s", exc)
            return False
        time.sleep(0.8)
        try:
            return not bool(self.win32gui.IsWindow(int(hwnd)))
        except Exception:
            return False

    def answer_call(
        self,
        hwnd: int,
        button_names: list[str] | tuple[str, ...],
    ) -> dict[str, Any]:
        result = self._click_button_on_call(hwnd, button_names, "answer")
        if result.get("clicked"):
            time.sleep(0.3)
        return result

    def hangup_call(
        self,
        hwnd: int,
        button_names: list[str] | tuple[str, ...],
    ) -> dict[str, Any]:
        return self._click_button_on_call(hwnd, button_names, "hangup")

    def uia_status(self) -> dict[str, Any]:
        return {
            "available": self.auto is not None,
            "error": self.uia_error,
        }


_ui_worker: _UiWorker | None = None
_ui_worker_lock = threading.Lock()


def _worker() -> _UiWorker:
    global _ui_worker
    if sys.platform != "win32":
        raise QQWindowError("QQ 桌面通话控制仅支持 Windows")
    with _ui_worker_lock:
        if _ui_worker is None:
            _ui_worker = _UiWorker()
        return _ui_worker


def _submit(method: str, *args: Any, timeout: float = 30.0, **kwargs: Any) -> Any:
    return _worker().submit(method, *args, timeout=timeout, **kwargs)


def ui_available() -> bool:
    try:
        return bool(_worker().auto is not None)
    except Exception:
        return False


def ui_status() -> dict[str, Any]:
    try:
        return _submit("uia_status")
    except Exception as exc:
        return {"available": False, "error": str(exc)}


def list_qq_windows(process_names: list[str] | None = None) -> list[WindowInfo]:
    return _submit("list_qq_windows", process_names)


def list_call_windows(
    call_window_title: str = "语音通话",
    process_names: list[str] | None = None,
    *,
    timeout: float = 20.0,
) -> list[WindowInfo]:
    return _submit(
        "list_call_windows",
        call_window_title,
        process_names,
        timeout=timeout,
    )


def window_texts(hwnd: int) -> list[str]:
    return _submit("get_window_texts", int(hwnd), timeout=15.0)


def window_matches_allowed(
    hwnd: int,
    title: str,
    allowed_callers: list[str],
    *,
    call_window_title: str = "",
) -> bool:
    return bool(
        _submit(
            "window_matches_allowed",
            int(hwnd),
            str(title),
            list(allowed_callers),
            call_window_title=call_window_title,
            timeout=15.0,
        )
    )


def place_call(
    *,
    contact_title: str,
    call_window_title: str = "语音通话",
    dial_button_names: list[str] | None = None,
    use_uia: bool = True,
    fallback_offset_from_right: int = 285,
    fallback_offset_y: int = 84,
    timeout_seconds: float = 12.0,
    process_names: list[str] | None = None,
) -> WindowInfo:
    return _submit(
        "place_call",
        contact_title=contact_title,
        call_window_title=call_window_title,
        dial_button_names=list(dial_button_names or ["语音通话", "语音电话"]),
        use_uia=bool(use_uia),
        fallback_offset_from_right=int(fallback_offset_from_right),
        fallback_offset_y=int(fallback_offset_y),
        timeout_seconds=float(timeout_seconds),
        process_names=process_names,
        timeout=max(30.0, float(timeout_seconds) + 20.0),
    )


def answer_call(hwnd: int, button_names: list[str] | None = None) -> dict[str, Any]:
    return _submit(
        "answer_call",
        int(hwnd),
        list(button_names or ["接听", "接听电话"]),
        timeout=20.0,
    )


def hangup_call(hwnd: int, button_names: list[str] | None = None) -> dict[str, Any]:
    return _submit(
        "hangup_call",
        int(hwnd),
        list(button_names or ["挂断", "挂断电话", "结束通话"]),
        timeout=20.0,
    )


def shutdown_ui_worker() -> None:
    """Best-effort shutdown used by tests/reloads; the thread is a daemon."""

    global _ui_worker
    with _ui_worker_lock:
        worker = _ui_worker
        _ui_worker = None
    if worker is not None:
        worker._tasks.put(None)
        worker._thread.join(timeout=2)
