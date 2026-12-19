"""Local diagnostics for the STT/TTS provider chain and audio devices."""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from .audio_io import list_audio_devices_threaded
from .pipeline import PipelineSettings
from .providers import resolve_provider_bundle
from .text_utils import clean_for_speech, clean_transcript

logger = logging.getLogger(__name__)

SELFTEST_TEXT = "这是一条语音通话链路自检。如果你能听到这句话，说明语音合成正常。"


def _safe_line(value: Any, limit: int = 500) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return text[:limit] + ("…" if len(text) > limit else "")


async def run_selftest(
    context: Any,
    config: Any,
    data_dir: Path,
    text: str = "",
) -> str:
    """Synthesize a sentence locally and transcribe the resulting audio."""

    providers = await resolve_provider_bundle(context, config)
    settings = PipelineSettings.from_config(config)
    speakable = clean_for_speech(text or SELFTEST_TEXT) or SELFTEST_TEXT
    diagnostics_dir = Path(data_dir) / "diagnostics"
    diagnostics_dir.mkdir(parents=True, exist_ok=True)

    started = time.monotonic()
    tts_started = time.monotonic()
    audio_path = await asyncio.wait_for(
        providers.tts.get_audio(speakable),
        timeout=settings.tts_timeout_seconds,
    )
    tts_elapsed = time.monotonic() - tts_started
    if not audio_path:
        raise RuntimeError("TTS Provider 没有返回音频文件路径")

    suffix = Path(str(audio_path)).suffix or ".wav"
    saved = diagnostics_dir / f"selftest-{uuid.uuid4().hex[:10]}{suffix}"
    await asyncio.to_thread(shutil.copyfile, str(audio_path), str(saved))
    stt_started = time.monotonic()
    transcript = await asyncio.wait_for(
        providers.stt.get_text(str(saved)),
        timeout=settings.stt_timeout_seconds,
    )
    stt_elapsed = time.monotonic() - stt_started
    transcript = clean_transcript(str(transcript or ""))
    if settings.log_transcripts:
        logger.info("[voice-call] selftest transcript: %s", transcript)

    # Bound the diagnostics directory.
    try:
        files = sorted(
            diagnostics_dir.glob("selftest-*"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        cutoff = time.time() - 7 * 24 * 3600
        for index, item in enumerate(files):
            if not item.is_file():
                continue
            if index >= 20 or item.stat().st_mtime < cutoff:
                item.unlink(missing_ok=True)
    except OSError:
        pass

    return (
        "语音链路自检完成\n"
        f"STT: {providers.stt_id} ({providers.stt_type})\n"
        f"TTS: {providers.tts_id} ({providers.tts_type})\n"
        f"LLM: {providers.llm_id} ({providers.llm_type})\n"
        f"合成文本: {_safe_line(speakable, 200)}\n"
        f"回听转写: {_safe_line(transcript, 300) or '（空）'}\n"
        f"TTS 耗时: {tts_elapsed:.2f}s；STT 耗时: {stt_elapsed:.2f}s；"
        f"总耗时: {time.monotonic() - started:.2f}s\n"
        f"音频文件: {saved}"
    )


async def format_audio_devices() -> str:
    info = await asyncio.to_thread(list_audio_devices_threaded)
    speakers = info.get("speakers") or []
    microphones = info.get("microphones") or []
    loopbacks = info.get("loopback_inputs") or []
    lines = ["音频设备（用于插件 audio 配置）"]
    lines.append(
        "扬声器/输出（audio.output_device 填 TTS 送入的虚拟声卡；"
        "audio.loopback_speaker 填 QQ 通话声音播放到的扬声器，留空用默认）："
    )
    lines.extend(f"  - {name}" for name in speakers[:30])
    if not speakers:
        lines.append("  （无）")
    lines.append("")
    lines.append("可用于回环采集的输入端点（由上面的扬声器产生，一般无需直接填写）：")
    for name in loopbacks[:30]:
        lines.append(f"  - {name}")
    if not loopbacks:
        lines.append("  （无）")
    lines.append("")
    lines.append("麦克风（capture_mode=microphone 时填 input_device）：")
    lines.extend(f"  - {name}" for name in microphones[:20])
    if not microphones:
        lines.append("  （无）")
    return "\n".join(lines)
