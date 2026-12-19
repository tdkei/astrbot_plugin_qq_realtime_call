"""GPT-SoVITS weight switching with a process-wide mutex and cache."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)


def _ab_log(level: str, message: str) -> None:
    """Also route important switch events to AstrBot's visible plugin log."""

    try:
        from astrbot.api import logger as astrbot_logger

        getattr(astrbot_logger, level)(message)
    except Exception:
        pass


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


@dataclass
class WeightSwitchResult:
    ok: bool = True
    skipped: bool = False
    switched_gpt: bool = False
    switched_sovits: bool = False
    loaded_gpt: str = ""
    loaded_sovits: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "skipped": self.skipped,
            "switched_gpt": self.switched_gpt,
            "switched_sovits": self.switched_sovits,
            "loaded_gpt": self.loaded_gpt,
            "loaded_sovits": self.loaded_sovits,
            "error": self.error,
        }


class GsvWeightManager:
    """Serialize /set_gpt_weights and /set_sovits_weights calls.

    The GPT-SoVITS HTTP service holds one active GPT/SoVITS pair. Callers may
    ask for different profiles; this manager compares the request with the
    last successfully loaded pair and only issues the HTTP calls that differ.
    The asyncio lock makes two concurrent callers queue instead of
    interleaving their two weight switches.
    """

    def __init__(
        self,
        api_base: str = "http://127.0.0.1:9880",
        *,
        requester: Callable[[str, dict[str, Any]], Any] | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.api_base = str(api_base or "http://127.0.0.1:9880").rstrip("/")
        self.timeout = float(timeout)
        self._requester = requester
        self._loaded_gpt = ""
        self._loaded_sovits = ""
        self._lock = asyncio.Lock()
        self._warned_missing: set[str] = set()
        self.last_error = ""
        self.last_switch_at = 0.0
        self.switch_count = 0
        self._needs_cleanup = False

    @property
    def loaded_gpt(self) -> str:
        return self._loaded_gpt

    @property
    def loaded_sovits(self) -> str:
        return self._loaded_sovits

    def status(self) -> dict[str, Any]:
        return {
            "api_base": self.api_base,
            "loaded_gpt": self._loaded_gpt,
            "loaded_sovits": self._loaded_sovits,
            "loaded_gpt_name": Path(self._loaded_gpt).name if self._loaded_gpt else "",
            "loaded_sovits_name": (
                Path(self._loaded_sovits).name if self._loaded_sovits else ""
            ),
            "last_error": self.last_error,
            "last_switch_at": self.last_switch_at,
            "switch_count": self.switch_count,
            "locked": self._lock.locked(),
        }

    @property
    def needs_cleanup(self) -> bool:
        """Whether a weight switch left old model caches in the API process."""

        return self._needs_cleanup

    async def _request(self, endpoint: str, params: dict[str, Any]) -> Any:
        if self._requester is not None:
            result = self._requester(endpoint, dict(params))
            if hasattr(result, "__await__"):
                return await result
            return result

        try:
            import aiohttp
        except ImportError as exc:  # pragma: no cover - AstrBot installs it
            raise RuntimeError("缺少 aiohttp，无法切换 GPT-SoVITS 权重") from exc
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(endpoint, params=params) as response:
                body = await response.read()
                if response.status != 200:
                    text = body[:200].decode("utf-8", errors="replace")
                    raise RuntimeError(
                        f"GPT-SoVITS 权重切换返回 HTTP {response.status}: {text}"
                    )
                return body

    async def _set(self, path: str, kind: str) -> None:
        if kind == "gpt":
            endpoint = f"{self.api_base}/set_gpt_weights"
        else:
            endpoint = f"{self.api_base}/set_sovits_weights"
        await self._request(endpoint, {"weights_path": path})

    def _missing_warning(self, path: str) -> None:
        if path in self._warned_missing:
            return
        self._warned_missing.add(path)
        message = f"[voice-call] TTS profile 权重文件不存在，回退当前权重：{path}"
        logger.warning("%s", message)
        _ab_log("warning", message)

    async def ensure_weights(
        self,
        gpt_weights_path: str,
        sovits_weights_path: str,
    ) -> WeightSwitchResult:
        gpt = _text(gpt_weights_path)
        sovits = _text(sovits_weights_path)
        result = WeightSwitchResult(
            loaded_gpt=self._loaded_gpt,
            loaded_sovits=self._loaded_sovits,
        )
        if not gpt and not sovits:
            result.skipped = True
            return result

        missing: list[str] = []
        for path in (gpt, sovits):
            if not path:
                continue
            try:
                if not Path(path).is_file():
                    missing.append(path)
            except OSError:
                missing.append(path)
        if missing:
            for path in missing:
                self._missing_warning(path)
            message = "权重文件不存在：" + "、".join(missing)
            self.last_error = message
            result.ok = False
            result.error = message
            return result

        async with self._lock:
            result.loaded_gpt = self._loaded_gpt
            result.loaded_sovits = self._loaded_sovits
            try:
                if gpt and gpt != self._loaded_gpt:
                    await self._set(gpt, "gpt")
                    self._loaded_gpt = gpt
                    result.switched_gpt = True
                    logger.info(
                        "[voice-call] 已切换 GPT 权重：%s",
                        Path(gpt).name,
                    )
                    _ab_log("info", f"[voice-call] 已切换 GPT 权重：{Path(gpt).name}")
                if sovits and sovits != self._loaded_sovits:
                    await self._set(sovits, "sovits")
                    self._loaded_sovits = sovits
                    result.switched_sovits = True
                    logger.info(
                        "[voice-call] 已切换 SoVITS 权重：%s",
                        Path(sovits).name,
                    )
                    _ab_log(
                        "info",
                        f"[voice-call] 已切换 SoVITS 权重：{Path(sovits).name}",
                    )
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
                self.last_error = message
                logger.warning("[voice-call] 切换 GPT-SoVITS 权重失败，回退当前权重：%s", exc)
                _ab_log(
                    "warning",
                    f"[voice-call] 切换 GPT-SoVITS 权重失败，回退当前权重：{exc}",
                )
                result.ok = False
                result.error = message
                return result

            if result.switched_gpt or result.switched_sovits:
                self.switch_count += 1
                self.last_switch_at = time.time()
                self.last_error = ""
                self._needs_cleanup = True
            result.loaded_gpt = self._loaded_gpt
            result.loaded_sovits = self._loaded_sovits
            return result

    async def restart_after_switch(
        self,
        *,
        ready_timeout: float = 60.0,
        poll_interval: float = 0.5,
    ) -> bool:
        """Restart GPT-SoVITS after a completed call to drop stale CUDA caches.

        ``init_t2s_weights`` / ``init_vits_weights`` keep previous model memory
        cached after a switch, so the process stays several GB above its fresh
        footprint. This is best-effort: it is only called when no call is
        active, and a failed restart must not affect the next call.
        """

        async with self._lock:
            if not self._needs_cleanup:
                return False
            logger.info("[voice-call] 通话结束，重启 GPT-SoVITS 清理旧权重显存缓存")
            _ab_log("info", "[voice-call] 通话结束，重启 GPT-SoVITS 清理旧权重显存缓存")
            try:
                await self._request(
                    f"{self.api_base}/control", {"command": "restart"}
                )
            except Exception:
                # os.execl closes the HTTP connection before a response arrives.
                pass
            loop = asyncio.get_running_loop()
            deadline = loop.time() + max(0.0, float(ready_timeout))
            ready = False
            while loop.time() < deadline:
                await asyncio.sleep(max(0.01, float(poll_interval)))
                try:
                    await self._request(f"{self.api_base}/docs", {})
                except Exception:
                    continue
                ready = True
                break
            if not ready:
                logger.warning(
                    "[voice-call] 重启 GPT-SoVITS 释放显存后等待就绪超时；"
                    "下次通话会继续校验权重"
                )
                _ab_log(
                    "warning",
                    "[voice-call] 重启 GPT-SoVITS 释放显存后等待就绪超时",
                )
                return False
            self._needs_cleanup = False
            logger.info("[voice-call] GPT-SoVITS 已重启，旧权重显存缓存已释放")
            _ab_log("info", "[voice-call] GPT-SoVITS 已重启，旧权重显存缓存已释放")
            return True
