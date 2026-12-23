"""Detect Windows applications other than this AstrBot process using a mic."""

from __future__ import annotations

import os
import sys
import time
from typing import Any


MICROPHONE_CONSENT_KEY = (
    r"Software\Microsoft\Windows\CurrentVersion"
    r"\CapabilityAccessManager\ConsentStore\microphone"
)
MICROPHONE_APP_LIST_LIMIT = 64
MICROPHONE_APP_NAME_LIMIT = 128
MICROPHONE_USE_MODES = (
    "allow_all",
    "block_all",
    "blacklist",
    "whitelist",
)
DEFAULT_MICROPHONE_USE_MODE = "block_all"


def _clean_microphone_app_name(value: Any) -> str:
    text = str(value or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    text = text.replace("/", "\\").rsplit("\\", 1)[-1].strip()
    return text


def _microphone_app_match_key(value: Any) -> str:
    text = _clean_microphone_app_name(value).casefold()
    return text[:-4] if text.endswith(".exe") else text


def _microphone_app_items(value: Any) -> list[Any]:
    if isinstance(value, str):
        normalized = value.replace("，", ",").replace("；", ",").replace(";", ",")
        return [
            part
            for line in normalized.splitlines()
            for part in line.split(",")
        ]
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return []


def validate_microphone_app_list(value: Any) -> str | None:
    """Return a user-facing validation error, or None for a valid list."""

    if not isinstance(value, (str, list, tuple, set)):
        return "名单必须是应用名列表"
    items = _microphone_app_items(value)
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            return "名单中的每一项都必须是文本"
        name = _clean_microphone_app_name(item)
        if not name:
            continue
        if len(name) > MICROPHONE_APP_NAME_LIMIT:
            return f"单个应用名不能超过 {MICROPHONE_APP_NAME_LIMIT} 个字符"
        key = _microphone_app_match_key(name)
        if key:
            seen.add(key)
    if len(seen) > MICROPHONE_APP_LIST_LIMIT:
        return f"名单最多 {MICROPHONE_APP_LIST_LIMIT} 个应用"
    return None


def normalize_microphone_app_list(value: Any) -> tuple[str, ...]:
    """Return deduplicated application names without paths or empty rows."""

    result: list[str] = []
    seen: set[str] = set()
    for item in _microphone_app_items(value):
        name = _clean_microphone_app_name(item)
        key = _microphone_app_match_key(name)
        if not name or not key or key in seen:
            continue
        seen.add(key)
        result.append(name)
    return tuple(result)


def microphone_use_mode_from_config(
    value: Any,
    *,
    legacy_allow: bool = False,
    whitelist: Any = (),
    blacklist: Any = (),
) -> str:
    """Return a valid mode, migrating the old boolean-plus-lists config."""

    text = str(value or "").strip().lower()
    if text in MICROPHONE_USE_MODES:
        # AstrBot inserts schema defaults before the plugin reads the config.
        # A v2.0.0 config with the old allow switch enabled therefore arrives
        # as block_all + legacy_allow=True.  Treat that injected default as
        # the legacy allow_all choice rather than silently tightening it.
        if text == "block_all" and legacy_allow:
            return "allow_all"
        return text
    if legacy_allow:
        return (
            "blacklist"
            if normalize_microphone_app_list(blacklist)
            else "allow_all"
        )
    return (
        "whitelist"
        if normalize_microphone_app_list(whitelist)
        else DEFAULT_MICROPHONE_USE_MODE
    )


def resolve_other_microphone_use(
    active_apps: list[str] | tuple[str, ...],
    mode: str,
    whitelist: Any = (),
    blacklist: Any = (),
) -> tuple[bool, str]:
    """Resolve the active four-mode rule for other apps using a microphone.

    ``blacklist`` mode blocks a match and allows other occupants.  In
    ``whitelist`` mode one whitelisted occupant is enough to allow the turn;
    otherwise it is blocked.  Matching is case-insensitive and accepts either
    ``QQ`` or ``QQ.exe`` for the same process.
    """

    app_keys = {
        key
        for key in (
            _microphone_app_match_key(app) for app in active_apps
        )
        if key
    }
    if not app_keys:
        return True, "none"
    mode_text = str(mode or "").strip().lower()
    if mode_text == "allow_all":
        return True, "allow_all"
    if mode_text == "block_all":
        return False, "block_all"
    if mode_text == "whitelist":
        allowed = {
            key
            for key in (
                _microphone_app_match_key(app)
                for app in normalize_microphone_app_list(whitelist)
            )
            if key
        }
        return bool(app_keys & allowed), "whitelist"
    if mode_text == "blacklist":
        blocked = {
            key
            for key in (
                _microphone_app_match_key(app)
                for app in normalize_microphone_app_list(blacklist)
            )
            if key
        }
        return not bool(app_keys & blocked), "blacklist"
    return False, "block_all"


def _decode_nonpackaged_path(entry_name: str) -> str:
    """Registry keys encode a Windows path with '#' instead of a backslash."""

    return str(entry_name or "").replace("#", "\\")


def _normalise_exe_path(path: str) -> str:
    text = str(path or "").strip()
    if not text:
        return ""
    return os.path.normcase(os.path.normpath(text))


def _active_microphone_entries() -> list[tuple[str, str]]:
    """Read currently active ConsentStore entries.

    Returns ``("path", exe_path)`` for non-packaged apps and
    ``("package", package_name)`` for packaged apps.  Values are read-only.
    """

    if sys.platform != "win32":
        return []
    try:
        import winreg
    except ImportError:
        return []

    entries: set[tuple[str, str]] = set()

    def visit(key: Any, relative: str) -> None:
        try:
            start, _ = winreg.QueryValueEx(key, "LastUsedTimeStart")
            stop, _ = winreg.QueryValueEx(key, "LastUsedTimeStop")
        except OSError:
            start = stop = 0
        if start and not stop:
            parts = [part for part in relative.split("\\") if part]
            if "NonPackaged" in parts:
                index = parts.index("NonPackaged")
                raw = "\\".join(parts[index + 1 :])
                path = _decode_nonpackaged_path(raw)
                if path:
                    entries.add(("path", path))
            elif parts:
                entries.add(("package", parts[-1]))
        try:
            for index in range(winreg.QueryInfoKey(key)[0]):
                name = winreg.EnumKey(key, index)
                try:
                    child = winreg.OpenKey(key, name)
                except OSError:
                    continue
                try:
                    visit(child, f"{relative}\\{name}" if relative else name)
                finally:
                    winreg.CloseKey(child)
        except OSError:
            pass

    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, MICROPHONE_CONSENT_KEY)
    except OSError:
        return []
    try:
        visit(root, "")
    finally:
        winreg.CloseKey(root)
    return sorted(entries)


def _own_process_ids() -> set[int]:
    """IDs for this Python process, its launcher, and helper children."""

    ids = {os.getpid(), os.getppid()}
    try:
        import psutil

        current = psutil.Process(os.getpid())
        ids.update(parent.pid for parent in current.parents())
        ids.update(child.pid for child in current.children(recursive=True))
    except Exception:
        pass
    return ids


_CAPTURE_DEVICE_CACHE: tuple[float, list[Any]] | None = None
_CAPTURE_DEVICE_CACHE_TTL = 15.0


def _active_capture_devices() -> list[Any]:
    """Return active capture endpoints, caching the slow COM enumeration."""

    global _CAPTURE_DEVICE_CACHE
    now = time.monotonic()
    if _CAPTURE_DEVICE_CACHE is not None:
        cached_at, cached = _CAPTURE_DEVICE_CACHE
        if now - cached_at < _CAPTURE_DEVICE_CACHE_TTL:
            return list(cached)
    from pycaw.constants import AudioDeviceState, EDataFlow
    from pycaw.utils import AudioUtilities

    devices = [
        device
        for device in AudioUtilities.GetAllDevices(
            data_flow=EDataFlow.eCapture.value
        )
        if device.state == AudioDeviceState.Active
    ]
    _CAPTURE_DEVICE_CACHE = (now, devices)
    return list(devices)


def _active_session_process_ids() -> set[int] | None:
    """Return PIDs with an active capture session via Windows Core Audio."""

    try:
        devices = _active_capture_devices()
        from pycaw.api.audiopolicy import IAudioSessionControl2
    except Exception:
        return None
    pids: set[int] = set()
    for device in devices:
        try:
            enumerator = device.AudioSessionManager.GetSessionEnumerator()
            count = int(enumerator.GetCount())
        except Exception:
            continue
        for index in range(count):
            try:
                control = enumerator.GetSession(index).QueryInterface(
                    IAudioSessionControl2
                )
                if int(control.GetState()) != 1:  # AudioSessionState.Active
                    continue
                pid = int(control.GetProcessId() or 0)
            except Exception:
                continue
            if pid > 0:
                pids.add(pid)
    return pids


def _process_names(pids: set[int]) -> list[str]:
    if not pids:
        return []
    names: set[str] = set()
    try:
        import psutil

        for pid in pids:
            try:
                names.add(psutil.Process(pid).name())
            except Exception:
                names.add(f"PID {pid}")
    except Exception:
        names.update(f"PID {pid}" for pid in pids)
    return sorted(name for name in names if name)


def other_microphone_users_from_snapshot(
    entries: list[tuple[str, str]],
    processes: list[tuple[int, str, str]],
    own_pids: set[int],
) -> list[str]:
    """Return display names for active microphone entries not owned by us.

    A non-packaged entry is ignored when its executable path only belongs to
    our process tree (or no longer exists).  This avoids mistaking the
    assistant's own background capture for another application.
    """

    by_path: dict[str, list[tuple[int, str]]] = {}
    for pid, exe, name in processes:
        key = _normalise_exe_path(exe)
        if key:
            by_path.setdefault(key, []).append((int(pid), str(name or "")))

    users: set[str] = set()
    for kind, value in entries:
        if kind == "package":
            if value:
                users.add(value)
            continue
        candidates = by_path.get(_normalise_exe_path(value), [])
        outside = [
            (pid, name)
            for pid, name in candidates
            if int(pid) not in own_pids
        ]
        if outside:
            display = outside[0][1] or os.path.basename(value) or "未知应用"
            users.add(display)
    return sorted(users)


def _running_processes() -> list[tuple[int, str, str]]:
    try:
        import psutil
    except Exception:
        return []
    result: list[tuple[int, str, str]] = []
    for process in psutil.process_iter(["pid", "exe", "name"]):
        try:
            info = process.info
            exe = str(info.get("exe") or "")
            if exe:
                result.append(
                    (
                        int(info.get("pid") or 0),
                        exe,
                        str(info.get("name") or ""),
                    )
                )
        except Exception:
            continue
    return result


def other_microphone_users() -> list[str]:
    """Return apps other than this process currently using the microphone."""

    active_pids = _active_session_process_ids()
    if active_pids is not None:
        return _process_names(active_pids - _own_process_ids())
    entries = _active_microphone_entries()
    if not entries:
        return []
    return other_microphone_users_from_snapshot(
        entries, _running_processes(), _own_process_ids()
    )
