"""Per-emotion GPT-SoVITS reference override for live call speech."""

from __future__ import annotations

import logging
import os
import uuid
from pathlib import Path
from typing import Any

from .emotion import EmotionRef, EmotionRegistry

logger = logging.getLogger(__name__)

_GSV_TYPES = {"gsv_tts_selfhost", "gsv_tts"}


def is_gsv_provider(provider: Any) -> bool:
    config = getattr(provider, "provider_config", None)
    if not isinstance(config, dict):
        return False
    provider_type = str(config.get("type") or "").strip().lower()
    provider_kind = str(config.get("provider") or "").strip().lower()
    return provider_type in _GSV_TYPES or provider_kind == "gpt_sovits"


def _path_exists(path_text: str) -> bool:
    value = str(path_text or "").strip()
    if not value:
        return False
    try:
        path = Path(os.path.expandvars(os.path.expanduser(value)))
        return path.is_file()
    except OSError:
        return False


def _provider_default_params(provider: Any, text: str) -> dict[str, Any]:
    builder = getattr(provider, "build_synthesis_params", None)
    if callable(builder):
        try:
            params = builder(text)
            if isinstance(params, dict):
                result = dict(params)
                result["text"] = text
                return result
        except Exception as exc:
            logger.debug("[voice-call] 读取 TTS Provider 默认参数失败：%s", exc)

    base = getattr(provider, "default_params", None)
    if not isinstance(base, dict):
        base = {}
    if not base:
        config = getattr(provider, "provider_config", None)
        raw = config.get("gsv_default_parms") if isinstance(config, dict) else None
        if isinstance(raw, dict):
            base = {
                str(key).removeprefix("gsv_"): str(value).lower()
                for key, value in raw.items()
            }
    result = dict(base)
    result["text"] = text
    return result


class EmotionTTSService:
    """Call GPT-SoVITS with per-segment reference audio, falling back safely."""

    def __init__(
        self,
        *,
        provider: Any,
        config: Any,
        registry: EmotionRegistry,
        temp_dir: str | Path,
        weight_manager: Any | None = None,
        gpt_weights_path: str = "",
        sovits_weights_path: str = "",
    ) -> None:
        self.provider = provider
        self.config = config
        self.registry = registry
        self.temp_dir = Path(temp_dir)
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.supported = is_gsv_provider(provider)
        self.active = bool(self.supported and registry)
        self.weight_manager = weight_manager
        self.gpt_weights_path = str(gpt_weights_path or "").strip()
        self.sovits_weights_path = str(sovits_weights_path or "").strip()

    def configure_profile(
        self,
        registry: EmotionRegistry,
        *,
        gpt_weights_path: str = "",
        sovits_weights_path: str = "",
    ) -> None:
        """Switch the reference data and weights used by future syntheses."""

        self.registry = registry
        self.active = bool(self.supported and registry)
        self.gpt_weights_path = str(gpt_weights_path or "").strip()
        self.sovits_weights_path = str(sovits_weights_path or "").strip()

    async def ensure_weights(self) -> Any | None:
        """Ask the shared GPT-SoVITS weight manager to load this profile."""

        if self.weight_manager is None or not self.supported:
            return None
        if not self.gpt_weights_path and not self.sovits_weights_path:
            return None
        try:
            return await self.weight_manager.ensure_weights(
                self.gpt_weights_path,
                self.sovits_weights_path,
            )
        except Exception as exc:
            logger.warning(
                "[voice-call] 确保 GPT-SoVITS profile 权重失败，继续使用当前权重：%s",
                exc,
            )
            return None

    @property
    def prompt_names(self) -> tuple[str, ...]:
        return self.registry.prompt_names() if self.active else ()

    def _api_base(self) -> str:
        config = getattr(self.provider, "provider_config", None)
        value = getattr(self.provider, "api_base", "")
        if not value and isinstance(config, dict):
            value = config.get("api_base", "")
        return str(value or "http://127.0.0.1:9880").rstrip("/")

    def build_params(self, text: str, entry: EmotionRef) -> dict[str, Any]:
        """Build GPT-SoVITS /tts query parameters for one reference."""

        params = _provider_default_params(self.provider, text)
        overrides = entry.synthesis_overrides()
        if not overrides.get("prompt_lang"):
            overrides.pop("prompt_lang", None)
        params.update(overrides)
        params["text"] = text
        return params

    def _select_reference(self, emotion: EmotionRef | None) -> EmotionRef | None:
        selected = emotion or self.registry.default_entry()
        if selected is not None and _path_exists(selected.ref_audio_path):
            return selected
        if selected is not None:
            logger.warning(
                "[voice-call] 情绪参考音频不存在，回退默认：%s（%s）",
                selected.name,
                selected.ref_audio_path or "(空路径)",
            )

        default = self.registry.default_entry()
        if default is not None and default is not selected:
            if _path_exists(default.ref_audio_path):
                return default
            logger.warning(
                "[voice-call] 默认参考音频不存在：%s（%s）",
                default.name,
                default.ref_audio_path or "(空路径)",
            )
        elif default is not None and default is selected:
            # The selected entry was already the default and its path failed.
            pass
        return None

    async def _request_tts(self, params: dict[str, Any]) -> bytes:
        endpoint = f"{self._api_base()}/tts"
        make_request = getattr(self.provider, "_make_request", None)
        if callable(make_request):
            data = await make_request(endpoint, params)
            if not isinstance(data, bytes) or not data:
                raise RuntimeError("GPT-SoVITS 返回了空音频")
            return data

        try:
            import aiohttp
        except ImportError as exc:
            raise RuntimeError("缺少 aiohttp，无法直接调用 GPT-SoVITS") from exc
        config = getattr(self.provider, "provider_config", None)
        timeout_value = (
            config.get("timeout", 60) if isinstance(config, dict) else 60
        )
        try:
            timeout_value = float(timeout_value)
        except (TypeError, ValueError):
            timeout_value = 60.0
        headers = getattr(self.provider, "request_headers", None)
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=timeout_value),
            headers=headers,
        ) as session:
            async with session.get(endpoint, params=params) as response:
                if response.status != 200:
                    body = await response.text()
                    raise RuntimeError(
                        f"GPT-SoVITS 返回 HTTP {response.status}: {body[:200]}"
                    )
                data = await response.read()
                if not data:
                    raise RuntimeError("GPT-SoVITS 返回了空音频")
                return data

    async def get_audio(
        self,
        text: str,
        emotion: EmotionRef | None = None,
    ) -> str:
        """Synthesize with the selected reference, or delegate to AstrBot."""

        # Weight switching is independent of emotion refs: a profile may have
        # weights but no per-instance emotion list (for example a follow-up
        # test of just the model). Do it before every synthesis; the shared
        # manager turns this into a cache hit when the pair is already loaded.
        await self.ensure_weights()
        if not self.active:
            return await self.provider.get_audio(text)
        entry = self._select_reference(emotion)
        if entry is None:
            logger.warning(
                "[voice-call] 没有可用的情绪参考音频，回退 TTS Provider 默认"
            )
            return await self.provider.get_audio(text)
        try:
            params = self.build_params(text, entry)
            data = await self._request_tts(params)
            path = self.temp_dir / f"tts-{uuid.uuid4().hex}.wav"
            path.write_bytes(data)
            logger.debug(
                "[voice-call] 情绪 TTS: %s -> %s",
                entry.name,
                entry.ref_audio_path,
            )
            return str(path)
        except Exception as exc:
            logger.warning(
                "[voice-call] 情绪 TTS 覆盖层失败（%s），回退 TTS Provider 默认：%s",
                entry.name,
                exc,
            )
            return await self.provider.get_audio(text)
