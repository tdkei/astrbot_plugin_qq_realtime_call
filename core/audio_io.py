"""Windows audio capture and playback for real QQ call audio.

Speech is captured from the loopback endpoint of a speaker (normally the
speaker QQ uses for the call) and synthesized answers are played to the
virtual cable that is selected as QQ's microphone. We never send a QQ voice
message here: the TTS audio leaves through the configured output device and
is heard by the remote caller inside the ongoing call.

``soundcard`` uses COM on Windows. Importing it initializes COM only for the
importing thread, so every worker calls ``CoInitializeEx`` for itself. This
module also imports it lazily and never imports it in the UI-automation /
``comtypes`` thread, which uses STA.
"""

from __future__ import annotations

import importlib
import os
import sys
import tempfile
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .vad import Utterance, to_int16_mono


class AudioDeviceError(RuntimeError):
    """Audio device or capture/playback resource error."""


_SOUNDCARD_LOCK = threading.Lock()
_SOUNDCARD_IMPORT_ERROR: BaseException | None = None


def _co_initialize_mta() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        # 0x0 = COINIT_MULTITHREADED. S_FALSE / RPC_E_CHANGED_MODE are
        # harmless for our use; new mediafoundation threads work in MTA.
        ctypes.windll.ole32.CoInitializeEx(None, 0x0)
    except Exception:
        pass


def _import_soundcard() -> Any:
    """Import soundcard in an audio thread and initialise COM for that thread."""

    global _SOUNDCARD_IMPORT_ERROR
    if sys.platform != "win32":
        raise AudioDeviceError("实时通话音频目前仅支持 Windows（soundcard/WASAPI）")
    with _SOUNDCARD_LOCK:
        module = sys.modules.get("soundcard")
        if module is None:
            if _SOUNDCARD_IMPORT_ERROR is not None:
                raise AudioDeviceError(
                    f"无法导入 soundcard：{_SOUNDCARD_IMPORT_ERROR}"
                ) from _SOUNDCARD_IMPORT_ERROR
            try:
                module = importlib.import_module("soundcard")
            except BaseException as exc:  # keep a useful message for the UI thread
                _SOUNDCARD_IMPORT_ERROR = exc
                raise AudioDeviceError(
                    "未安装或无法加载 soundcard 音频库，请先安装插件依赖："
                    f"{type(exc).__name__}: {exc}"
                ) from exc
    _co_initialize_mta()
    return module


def _normalise_name(value: Any) -> str:
    return str(value or "").strip().casefold()


def _find_named(devices: list[Any], wanted: str) -> Any | None:
    """Find a device by exact name first, then unique case-insensitive substring."""

    wanted_norm = _normalise_name(wanted)
    if not wanted_norm:
        return None
    for device in devices:
        if _normalise_name(getattr(device, "name", "")) == wanted_norm:
            return device
    partial = [d for d in devices if wanted_norm in _normalise_name(getattr(d, "name", ""))]
    if not partial:
        return None
    # Prefer candidates whose names are closest to the requested string, and
    # use the first one deterministically.
    partial.sort(key=lambda d: abs(len(getattr(d, "name", "")) - len(wanted)))
    return partial[0]


def _device_names(devices: list[Any]) -> list[str]:
    names: list[str] = []
    for device in devices:
        name = str(getattr(device, "name", "") or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def list_audio_devices() -> dict[str, list[str]]:
    """Return speaker, microphone and loopback endpoint names (blocking)."""

    sc = _import_soundcard()
    speakers = list(sc.all_speakers())
    mics = list(sc.all_microphones(include_loopback=True))
    loopbacks = [m for m in mics if bool(getattr(m, "isloopback", False))]
    return {
        "speakers": _device_names(speakers),
        "loopback_inputs": _device_names(loopbacks),
        "microphones": _device_names(
            [m for m in mics if not bool(getattr(m, "isloopback", False))]
        ),
    }


def resolve_speaker(sc: Any, wanted_name: str) -> Any:
    wanted = str(wanted_name or "").strip()
    if not wanted:
        speaker = sc.default_speaker()
        if speaker is None:
            raise AudioDeviceError("未找到默认扬声器，请检查 Windows 音频输出设备")
        return speaker
    speakers = list(sc.all_speakers())
    speaker = _find_named(speakers, wanted)
    if speaker is None:
        raise AudioDeviceError(
            f"未找到输出设备「{wanted}」。可用输出设备："
            + "、".join(_device_names(speakers))
        )
    return speaker


def resolve_loopback_input(sc: Any, speaker: Any) -> Any:
    try:
        mic = sc.get_microphone(speaker.id, include_loopback=True)
    except Exception as exc:
        raise AudioDeviceError(
            f"无法打开输出设备「{speaker.name}」的 WASAPI 回环输入：{exc}"
        ) from exc
    if mic is None:
        raise AudioDeviceError(
            f"输出设备「{speaker.name}」不支持 WASAPI 回环，无法采集对方语音"
        )
    return mic


def resolve_microphone(sc: Any, wanted_name: str) -> Any:
    wanted = str(wanted_name or "").strip()
    if not wanted:
        mic = sc.default_microphone()
        if mic is None:
            raise AudioDeviceError("未找到默认麦克风，请配置 audio.input_device")
        return mic
    mics = list(sc.all_microphones(include_loopback=False))
    # Also allow configuring a loopback endpoint by name for virtual-cable
    # routing setups.
    all_mics = list(sc.all_microphones(include_loopback=True))
    mic = _find_named(mics, wanted) or _find_named(all_mics, wanted)
    if mic is None:
        raise AudioDeviceError(
            f"未找到输入设备「{wanted}」。可用输入设备："
            + "、".join(_device_names(all_mics))
        )
    return mic


def write_wav_int16(path: str | Path, samples: np.ndarray, sample_rate: int) -> str:
    """Write mono int16 PCM as a standard RIFF/WAVE file and return its path."""

    pcm = to_int16_mono(samples)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(int(sample_rate))
        wav.writeframes(pcm.tobytes())
    return str(path)


def _read_wav_with_wave(path: str) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wav:
        channels = wav.getnchannels()
        width = wav.getsampwidth()
        rate = wav.getframerate()
        frames = wav.readframes(wav.getnframes())
    if width == 2:
        samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 1:
        samples = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif width == 3:
        raw = np.frombuffer(frames, dtype=np.uint8).reshape(-1, 3)
        values = (
            raw[:, 0].astype(np.int32)
            | (raw[:, 1].astype(np.int32) << 8)
            | (raw[:, 2].astype(np.int8).astype(np.int32) << 16)
        )
        samples = values.astype(np.float32) / 8388608.0
    elif width == 4:
        samples = np.frombuffer(frames, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise AudioDeviceError(f"不支持的 WAV 采样位宽：{width * 8} bit")
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return samples.astype(np.float32, copy=False), int(rate)


def _decode_with_ffmpeg(path: str, target_rate: int = 16000) -> tuple[np.ndarray, int]:
    """Fallback decoder for MP3/OGG and unusual WAV encodings."""

    import shutil
    import subprocess

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise AudioDeviceError(
            "TTS 返回了非标准 WAV 音频，且系统没有 ffmpeg，无法解码。"
            "请安装 ffmpeg，或让 TTS 输出 16-bit PCM WAV。"
        )
    with tempfile.TemporaryDirectory(prefix="vc-decode-") as tmp:
        out = os.path.join(tmp, "decoded.wav")
        result = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(path),
                "-ac",
                "1",
                "-ar",
                str(int(target_rate)),
                "-sample_fmt",
                "s16",
                out,
            ],
            capture_output=True,
            timeout=120,
        )
        if result.returncode != 0 or not os.path.isfile(out):
            message = (result.stderr or b"").decode("utf-8", errors="replace")[-300:]
            raise AudioDeviceError(f"ffmpeg 解码音频失败：{message}")
        return _read_wav_with_wave(out)


def load_audio_file(path: str | Path) -> tuple[np.ndarray, int]:
    """Decode a TTS output file into mono float32 audio plus sample rate."""

    file_path = str(path)
    if not os.path.isfile(file_path):
        raise AudioDeviceError(f"音频文件不存在：{file_path}")
    try:
        import soundfile

        data, rate = soundfile.read(file_path, dtype="float32", always_2d=True)
        if data.size == 0:
            raise AudioDeviceError(f"TTS 音频为空：{file_path}")
        return data.mean(axis=1).astype(np.float32, copy=False), int(rate)
    except ImportError:
        pass
    except Exception as soundfile_error:
        # Some files are not supported by libsndfile. WAV is handled below,
        # anything else can still go through ffmpeg.
        try:
            return _read_wav_with_wave(file_path)
        except Exception:
            try:
                return _decode_with_ffmpeg(file_path)
            except Exception:
                raise AudioDeviceError(
                    f"无法解码 TTS 音频 {file_path}：{soundfile_error}"
                ) from soundfile_error
    try:
        return _read_wav_with_wave(file_path)
    except Exception:
        return _decode_with_ffmpeg(file_path)


def resample_audio(samples: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
    """Resample mono audio, preferring scipy when it is available."""

    samples = np.asarray(samples, dtype=np.float32)
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    if source_rate == target_rate or samples.size == 0:
        return samples
    try:
        from math import gcd

        from scipy.signal import resample_poly

        common = gcd(int(source_rate), int(target_rate))
        up = int(target_rate) // common
        down = int(source_rate) // common
        return np.asarray(
            resample_poly(samples, up, down),
            dtype=np.float32,
        )
    except Exception:
        # Linear interpolation is adequate for the usual TTS upsampling case
        # (24/32 kHz -> 48 kHz) when scipy is not installed.
        duration = samples.size / float(source_rate)
        target_count = max(1, int(round(duration * float(target_rate))))
        source_x = np.linspace(0.0, 1.0, num=samples.size, endpoint=False)
        target_x = np.linspace(0.0, 1.0, num=target_count, endpoint=False)
        return np.interp(target_x, source_x, samples).astype(np.float32, copy=False)


@dataclass
class CaptureSettings:
    mode: str = "loopback"  # "loopback" or "microphone"
    loopback_speaker: str = ""
    input_device: str = ""
    sample_rate: int = 16000


class AudioCapture:
    """Continuously capture frames in a thread and feed ``StreamingVad``."""

    def __init__(
        self,
        *,
        settings: CaptureSettings,
        vad: Any,
        loop: Any,
        on_speech_start: Callable[[], None],
        on_utterance: Callable[[Utterance], None],
        on_error: Callable[[BaseException], None],
        gate: threading.Event | None = None,
    ) -> None:
        self.settings = settings
        self.vad = vad
        self.loop = loop
        self.on_speech_start = on_speech_start
        self.on_utterance = on_utterance
        self.on_error = on_error
        self.gate = gate
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._startup_error: BaseException | None = None
        self._thread: threading.Thread | None = None
        self.description = ""
        self._started = False

    def start(self, timeout: float = 8.0) -> None:
        if self._started:
            raise RuntimeError("AudioCapture 已启动")
        if self._thread is not None and self._thread.is_alive():
            raise RuntimeError("AudioCapture 尚未停止")
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._startup_error = None
        self._started = True
        self._thread = threading.Thread(
            target=self._run,
            name="voice-call-capture",
            daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(timeout):
            self._stop.set()
            self._thread.join(1.0)
            self._started = False
            if not self._thread.is_alive():
                self._thread = None
            raise AudioDeviceError("打开音频回环输入超时")
        if self._startup_error is not None:
            error = self._startup_error
            if self._thread is not None:
                self._thread.join(1.0)
            if self._thread is not None and not self._thread.is_alive():
                self._thread = None
            self._started = False
            raise AudioDeviceError(
                f"打开音频输入失败：{error}"
            ) from error

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)
        if thread is None or not thread.is_alive():
            self._thread = None
            self._started = False

    def pause(self, timeout: float = 3.0) -> None:
        """Close the capture device until ``start`` is called again.

        Unlike the call-answering gate, this really stops reading samples from
        the device, so the microphone is not being captured while the assistant
        is paused for another application.
        """

        if not self._started:
            return
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)
        if thread is not None and thread.is_alive():
            raise AudioDeviceError("暂停音频采集超时")
        self._thread = None
        self._started = False

    def _notify(self, callback: Callable[[Any], None], *args: Any) -> None:
        try:
            self.loop.call_soon_threadsafe(callback, *args)
        except Exception:
            pass

    def _run(self) -> None:
        sc = None
        recorder_cm = None
        try:
            sc = _import_soundcard()
            if self.settings.mode == "microphone":
                device = resolve_microphone(sc, self.settings.input_device)
                self.description = f"microphone:{getattr(device, 'name', '')}"
            else:
                speaker = resolve_speaker(sc, self.settings.loopback_speaker)
                device = resolve_loopback_input(sc, speaker)
                self.description = f"loopback:{getattr(speaker, 'name', '')}"
            recorder_cm = device.recorder(samplerate=self.settings.sample_rate)
            recorder = recorder_cm.__enter__()
            self._ready.set()
            frame_samples = int(
                self.settings.sample_rate * self.vad.frame_ms / 1000
            )
            while not self._stop.is_set():
                block = recorder.record(numframes=frame_samples)
                if block is None or len(block) == 0:
                    continue
                frame = to_int16_mono(np.asarray(block, dtype=np.float32))
                if frame.size < frame_samples:
                    continue
                if frame.size > frame_samples:
                    frame = frame[:frame_samples]
                if self.gate is not None and not self.gate.is_set():
                    # Waiting for the callee to answer: keep draining the
                    # recorder, but do not let ringback tones enter the VAD.
                    continue
                event = self.vad.accept(frame)
                if event.started:
                    self._notify(self.on_speech_start)
                if event.utterance is not None:
                    self._notify(self.on_utterance, event.utterance)
        except BaseException as exc:
            self._startup_error = exc
            self._ready.set()
            if not self._stop.is_set():
                self._notify(self.on_error, exc)
        finally:
            if recorder_cm is not None:
                try:
                    recorder_cm.__exit__(None, None, None)
                except Exception:
                    pass
            self._ready.set()


class AudioPlayer:
    """Play TTS audio through a chosen output with prompt cancellation."""

    def __init__(
        self,
        *,
        output_device: str,
        output_sample_rate: int = 48000,
        chunk_ms: int = 80,
    ) -> None:
        self.output_device = output_device
        self.output_sample_rate = max(8000, int(output_sample_rate))
        self.chunk_ms = max(20, min(200, int(chunk_ms)))
        self._resolved_name = ""

    def resolve_output(self) -> str:
        sc = _import_soundcard()
        speaker = resolve_speaker(sc, self.output_device)
        self._resolved_name = str(getattr(speaker, "name", ""))
        return self._resolved_name

    def play_blocking(
        self,
        samples: np.ndarray,
        source_rate: int,
        stop_event: threading.Event | None,
    ) -> bool:
        sc = _import_soundcard()
        speaker = resolve_speaker(sc, self.output_device)
        data = resample_audio(samples, int(source_rate), self.output_sample_rate)
        if data.size == 0:
            return True
        chunk_frames = max(
            1, int(self.output_sample_rate * self.chunk_ms / 1000)
        )
        with speaker.player(samplerate=self.output_sample_rate) as player:
            offset = 0
            while offset < data.size:
                if stop_event is not None and stop_event.is_set():
                    return False
                chunk = data[offset : offset + chunk_frames]
                player.play(chunk)
                offset += chunk.size
            # Speaker.play() returns once data has been queued. Wait for the
            # device buffer to drain so the last syllable is not cut off when
            # the player context closes.
            deadline = time.monotonic() + (data.size / self.output_sample_rate) + 5.0
            while time.monotonic() < deadline:
                if stop_event is not None and stop_event.is_set():
                    return False
                try:
                    padding = int(player.currentpadding)
                except Exception:
                    padding = 0
                if padding <= 0:
                    break
                time.sleep(0.01)
            time.sleep(0.02)
        return True


class PlaybackExecutor:
    """A dedicated executor for soundcard work; keeps COM off AstrBot's pool."""

    def __init__(self) -> None:
        self.executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="voice-call-playback",
        )
        self._closed = False

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self.executor.shutdown(wait=False, cancel_futures=True)


def list_audio_devices_threaded() -> dict[str, list[str]]:
    """List devices on a fresh thread so COM is initialised in that thread."""

    from concurrent.futures import Future

    future: Future = Future()

    def work() -> None:
        try:
            future.set_result(list_audio_devices())
        except BaseException as exc:
            future.set_exception(exc)

    thread = threading.Thread(target=work, name="voice-call-device-list", daemon=True)
    thread.start()
    return future.result(timeout=15)
