"""Select and validate AstrBot STT / LLM / TTS providers for a call."""

from __future__ import annotations

from astrbot.api import logger
from dataclasses import dataclass
from typing import Any

from .config_utils import cfg_get
from .whisper_guard import ensure_local_whisper_serialized


LOCAL_STT_PROVIDER_TYPES = frozenset(
    {
        "openai_whisper_selfhost",
        "sensevoice_stt_selfhost",
    }
)


def stt_is_local(provider_type: str) -> bool:
    """Return True only for STT adapters known to run entirely locally."""

    return str(provider_type or "").strip().lower() in LOCAL_STT_PROVIDER_TYPES


def stt_privacy_info(
    provider_id: str = "",
    provider_type: str = "",
) -> dict[str, Any]:
    local = stt_is_local(provider_type)
    warning = ""
    if not local:
        label = provider_id or provider_type or "当前 STT Provider"
        warning = (
            f"当前使用 {label}。语音会发送到该服务提供方，可能被留存或处理，"
            "存在隐私泄露风险；如希望音频只在本地处理，请改用本地 STT。"
        )
    return {
        "id": str(provider_id or ""),
        "type": str(provider_type or ""),
        "local": local,
        "warning": warning,
    }



class ProviderResolutionError(RuntimeError):
    """No usable AstrBot provider could be resolved."""


@dataclass
class ProviderBundle:
    stt: Any
    tts: Any
    llm: Any
    stt_id: str = ""
    tts_id: str = ""
    llm_id: str = ""
    stt_type: str = ""
    tts_type: str = ""
    llm_type: str = ""

    def status(self) -> dict[str, str]:
        return {
            "stt": f"{self.stt_id} ({self.stt_type})",
            "tts": f"{self.tts_id} ({self.tts_type})",
            "llm": f"{self.llm_id} ({self.llm_type})",
        }


def _provider_id(provider: Any, fallback: str = "") -> str:
    config = getattr(provider, "provider_config", None)
    if isinstance(config, dict):
        value = config.get("id")
        if value:
            return str(value)
    return str(getattr(provider, "id", "") or fallback)


def _provider_type(provider: Any) -> str:
    config = getattr(provider, "provider_config", None)
    if isinstance(config, dict):
        return str(config.get("type") or config.get("provider") or "")
    return ""


def _provider_model(provider: Any) -> str:
    try:
        return str(provider.get_model())
    except Exception:
        return ""


def _is_usable(provider: Any, method: str) -> bool:
    return provider is not None and callable(getattr(provider, method, None))


def _make_error(what: str, configured: str, available: str) -> ProviderResolutionError:
    configured_text = f"配置的 ID「{configured}」" if configured else "当前会话 Provider"
    return ProviderResolutionError(
        f"无法解析 {what} Provider（{configured_text}）。"
        f"可用 Provider：{available or '无'}。请在 AstrBot 中配置并启用对应模型，"
        "或在插件设置里修改 Provider ID。"
    )


async def _get_using_stt(context: Any, umo: str | None) -> Any:
    method = getattr(context, "get_using_stt_provider_async", None)
    if not callable(method):
        return None
    try:
        return await method(umo) if umo else await method()
    except Exception:
        return None


async def _get_using_tts(context: Any, umo: str | None) -> Any:
    method = getattr(context, "get_using_tts_provider_async", None)
    if not callable(method):
        return None
    try:
        return await method(umo) if umo else await method()
    except Exception:
        return None


async def _get_using_llm(context: Any, umo: str | None) -> Any:
    method = getattr(context, "get_using_provider_async", None)
    if not callable(method):
        return None
    try:
        return await method(umo) if umo else await method()
    except Exception:
        return None


def _describe_available(items: list[Any]) -> str:
    parts: list[str] = []
    for provider in items:
        parts.append(f"{_provider_id(provider)}[{_provider_type(provider)}]")
    return "、".join(parts)


async def resolve_provider_bundle(
    context: Any,
    config: Any,
    *,
    umo: str | None = None,
) -> ProviderBundle:
    """Resolve STT/TTS/LLM while preferring the requested local providers.

    The lookup order is intentionally forgiving:

    1. explicit provider ID from the plugin configuration;
    2. AstrBot's current provider for the session;
    3. the local Whisper / GPT-SoVITS provider types, then any compatible
       provider.
    """

    stt_configured = str(cfg_get(config, "providers.stt_provider_id", "") or "").strip()
    tts_configured = str(cfg_get(config, "providers.tts_provider_id", "") or "").strip()
    llm_configured = str(cfg_get(config, "providers.llm_provider_id", "") or "").strip()

    all_stt = list(context.get_all_stt_providers()) if callable(getattr(context, "get_all_stt_providers", None)) else []
    all_tts = list(context.get_all_tts_providers()) if callable(getattr(context, "get_all_tts_providers", None)) else []
    all_llm = list(context.get_all_providers()) if callable(getattr(context, "get_all_providers", None)) else []

    # ----- STT -----
    stt = None
    if stt_configured:
        candidate = context.get_provider_by_id(stt_configured)
        if _is_usable(candidate, "get_text"):
            stt = candidate
        else:
            logger.warning(
                "[voice-call] 配置的 STT Provider「%s」不可用，尝试自动选择",
                stt_configured,
            )
    if stt is None:
        candidate = await _get_using_stt(context, umo)
        if _is_usable(candidate, "get_text"):
            stt = candidate
    if stt is None:
        preferred = [
            item
            for item in all_stt
            if _is_usable(item, "get_text")
            and (
                _provider_id(item) == "whisper_selfhost"
                or _provider_type(item) == "openai_whisper_selfhost"
            )
        ]
        stt = preferred[0] if preferred else None
    if stt is None:
        candidates = [item for item in all_stt if _is_usable(item, "get_text")]
        stt = candidates[0] if candidates else None
    if stt is None:
        raise _make_error("STT", stt_configured, _describe_available(all_stt))
    ensure_local_whisper_serialized(stt)

    # ----- TTS -----
    tts = None
    if tts_configured:
        candidate = context.get_provider_by_id(tts_configured)
        if _is_usable(candidate, "get_audio"):
            tts = candidate
        else:
            logger.warning(
                "[voice-call] 配置的 TTS Provider「%s」不可用，尝试自动选择",
                tts_configured,
            )
    if tts is None:
        candidate = await _get_using_tts(context, umo)
        if _is_usable(candidate, "get_audio"):
            tts = candidate
    if tts is None:
        preferred = [
            item
            for item in all_tts
            if _is_usable(item, "get_audio")
            and (
                _provider_type(item) in {"gsv_tts_selfhost", "gsv_tts", "gpt_sovits"}
                or _provider_id(item) == "gsv_tts"
                or str(
                    (getattr(item, "provider_config", {}) or {}).get("provider", "")
                    if isinstance(getattr(item, "provider_config", None), dict)
                    else ""
                )
                == "gpt_sovits"
            )
        ]
        tts = preferred[0] if preferred else None
    if tts is None:
        candidates = [item for item in all_tts if _is_usable(item, "get_audio")]
        tts = candidates[0] if candidates else None
    if tts is None:
        raise _make_error("TTS", tts_configured, _describe_available(all_tts))

    # ----- LLM -----
    llm = None
    if llm_configured:
        candidate = context.get_provider_by_id(llm_configured)
        if _is_usable(candidate, "text_chat") or _is_usable(candidate, "text_chat_stream"):
            llm = candidate
        else:
            logger.warning(
                "[voice-call] 配置的 LLM Provider「%s」不可用，尝试自动选择",
                llm_configured,
            )
    if llm is None:
        candidate = await _get_using_llm(context, umo)
        if _is_usable(candidate, "text_chat") or _is_usable(candidate, "text_chat_stream"):
            llm = candidate
    if llm is None:
        candidates = [
            item
            for item in all_llm
            if _is_usable(item, "text_chat") or _is_usable(item, "text_chat_stream")
        ]
        llm = candidates[0] if candidates else None
    if llm is None:
        raise _make_error("LLM", llm_configured, _describe_available(all_llm))

    bundle = ProviderBundle(
        stt=stt,
        tts=tts,
        llm=llm,
        stt_id=_provider_id(stt, stt_configured),
        tts_id=_provider_id(tts, tts_configured),
        llm_id=_provider_id(llm, llm_configured),
        stt_type=_provider_type(stt),
        tts_type=_provider_type(tts),
        llm_type=_provider_type(llm),
    )
    logger.info(
        "[voice-call] providers: STT=%s(%s), TTS=%s(%s), LLM=%s(%s, model=%s)",
        bundle.stt_id,
        bundle.stt_type,
        bundle.tts_id,
        bundle.tts_type,
        bundle.llm_id,
        bundle.llm_type,
        _provider_model(llm),
    )
    return bundle
