"""Small, dependency-free helpers for reading AstrBot plugin configuration."""

from __future__ import annotations

from typing import Any


def cfg_get(config: Any, path: str, default: Any = None) -> Any:
    """Read a dotted path from a mapping, returning ``default`` when absent."""

    current = config
    for key in path.split("."):
        if isinstance(current, dict):
            if key not in current:
                return default
            current = current[key]
        else:
            return default
    return default if current is None else current


def as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "y", "on", "是", "开"}:
            return True
        if lowered in {"0", "false", "no", "n", "off", "否", "关"}:
            return False
    return default


def as_int(value: Any, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError):
        result = default
    if minimum is not None:
        result = max(minimum, result)
    if maximum is not None:
        result = min(maximum, result)
    return result


def as_float(
    value: Any,
    default: float,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        result = default
    if minimum is not None:
        result = max(minimum, result)
    if maximum is not None:
        result = min(maximum, result)
    return result


def as_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value)


def as_str_list(value: Any) -> list[str]:
    """Accept a list/tuple/set or a comma/newline separated string."""

    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        items = list(value)
    elif isinstance(value, str):
        items = value.replace("，", ",").replace("\n", ",").split(",")
    else:
        items = [value]
    result: list[str] = []
    for item in items:
        text = str(item).strip()
        if text and text not in result:
            result.append(text)
    return result


def as_str_list_or_default(value: Any, default: list[str]) -> list[str]:
    result = as_str_list(value)
    return result if result else list(default)

