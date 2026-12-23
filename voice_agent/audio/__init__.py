"""Audio: mic capture, VAD, speech to text, text to speech, wake word.

Factories pick a backend from :class:`voice_agent.config.AudioConfig`. No optional dependency
is imported when this package is imported; a backend that cannot run raises
:class:`BackendUnavailable` with the exact install command.
"""
from __future__ import annotations

import importlib.util
import logging
import platform
import shutil
import sys
from typing import Any

log = logging.getLogger(__name__)

EXTRA_AUDIO = "pip install 'voice-agent[audio]'"
EXTRA_MAC = "pip install 'voice-agent[mac]'"
EXTRA_PIPER = "pip install 'voice-agent[piper]'"
EXTRA_KOKORO = "pip install 'voice-agent[kokoro]'"
EXTRA_WAKE = "pip install 'voice-agent[wake]'"
EXTRA_POCKETSPHINX = "pip install 'voice-agent[pocketsphinx]'"


class BackendUnavailable(RuntimeError):
    """A configured audio backend cannot run here (missing package, binary, platform or model)."""

    def __init__(self, name: str, install_hint: str) -> None:
        self.name = name
        self.install_hint = install_hint
        super().__init__(f"{name} is not available. {install_hint}")


# ---- probes (monkeypatched in tests) ----------------------------------------
def _importable(module: str) -> bool:
    """True if `module` can be found, without importing it."""
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def _platform() -> tuple[str, str]:
    return sys.platform, platform.machine().lower()


def _which(binary: str) -> str | None:
    return shutil.which(binary)


def _whispercpp_alive(url: str) -> bool:
    from voice_agent.audio.stt import whispercpp_alive

    return whispercpp_alive(url)


def _audio_cfg(cfg: Any) -> Any:
    if cfg is None:
        from voice_agent.config import AudioConfig

        return AudioConfig()
    return getattr(cfg, "audio", cfg)  # accept a full Config too


# ---- STT --------------------------------------------------------------------
def _faster_whisper(stt: Any, c: Any) -> Any:
    """FasterWhisperSTT on CUDA (float16) when a usable NVIDIA GPU is there, else CPU (int8)."""
    device, compute, why = stt.pick_whisper_device(getattr(c, "stt_device", "auto") or "auto")
    log.info("faster-whisper on %s (%s): %s", device, compute, why)
    return stt.FasterWhisperSTT(c.stt_model, device=device, compute_type=compute)


def make_stt(cfg: Any = None) -> Any:
    from voice_agent.audio import stt

    c = _audio_cfg(cfg)
    choice = c.stt
    if choice == "fake":
        from voice_agent.audio.fake import FakeSTT

        return FakeSTT()
    if choice == "faster_whisper":
        if not _importable("faster_whisper"):
            raise BackendUnavailable("faster-whisper", EXTRA_AUDIO)
        return _faster_whisper(stt, c)
    if choice == "mlx_whisper":
        plat, machine = _platform()
        if plat != "darwin" or machine != "arm64":
            raise BackendUnavailable("mlx-whisper", "it needs an Apple Silicon Mac; use stt = 'faster_whisper'")
        if not _importable("mlx_whisper"):
            raise BackendUnavailable("mlx-whisper", EXTRA_MAC)
        return stt.MlxWhisperSTT(c.stt_model)
    if choice == "whispercpp":
        return stt.WhisperCppSTT(c.whispercpp_url)  # ValueError for a non-loopback URL
    if choice == "pocketsphinx":
        if not _importable("pocketsphinx"):
            raise BackendUnavailable("pocketsphinx", EXTRA_POCKETSPHINX)
        return stt.PocketSphinxSTT()

    # auto: whisper when it can load its model, else PocketSphinx (offline, bundled model)
    plat, machine = _platform()
    has_sphinx = _importable("pocketsphinx")
    primary = None
    if plat == "darwin" and machine == "arm64" and _importable("mlx_whisper"):
        primary = stt.MlxWhisperSTT(c.stt_model)
    elif _importable("faster_whisper"):
        primary = _faster_whisper(stt, c)
    elif stt.is_loopback_url(c.whispercpp_url) and _whispercpp_alive(c.whispercpp_url):
        primary = stt.WhisperCppSTT(c.whispercpp_url)
    if primary is not None:
        return stt.FallbackSTT(primary, stt.PocketSphinxSTT) if has_sphinx else primary
    if has_sphinx:
        log.warning(stt.PocketSphinxSTT.FALLBACK_NOTICE)
        backend = stt.PocketSphinxSTT()
        backend.notice = stt.PocketSphinxSTT.FALLBACK_NOTICE  # shown by the runtime once the bus exists
        return backend
    hint = EXTRA_MAC if (plat == "darwin" and machine == "arm64") else EXTRA_AUDIO
    raise BackendUnavailable(
        "speech to text",
        f"{hint} (or run a whisper.cpp server on {c.whispercpp_url}, or {EXTRA_POCKETSPHINX} for an "
        "offline, lower-accuracy fallback)",
    )


# ---- TTS --------------------------------------------------------------------
def _piper_python() -> bool:
    return _importable("piper_tts") or _importable("piper")


def _windows_tts(tts: Any, voice: Any, rate: Any, plat: str) -> Any:
    """SAPI in-process (comtypes), else System.Speech through PowerShell, else None."""
    if plat != "win32":
        return None
    if _importable("comtypes"):
        return tts.SapiTTS(voice, rate)
    ps = _which("powershell") or _which("powershell.exe")
    return tts.PowerShellSpeechTTS(voice, rate, binary=ps) if ps else None


def make_tts(cfg: Any = None) -> Any:
    from voice_agent.audio import tts

    c = _audio_cfg(cfg)
    choice = c.tts
    voice, rate = c.tts_voice, c.tts_rate
    plat, _ = _platform()

    if choice == "none":
        return tts.NullTTS("disabled in config")
    if choice == "say":
        if plat != "darwin" or not _which("say"):
            raise BackendUnavailable("say", "macOS `say` only exists on macOS; use tts = 'piper' or 'espeak'")
        return tts.SayTTS(voice, rate)
    if choice == "sapi":
        backend = _windows_tts(tts, voice, rate, plat)
        if backend is None:
            raise BackendUnavailable("sapi", "Windows speech only exists on Windows (needs comtypes or "
                                     "PowerShell); use tts = 'piper' or 'espeak'")
        return backend
    if choice == "piper":
        has_py = _piper_python()
        if not has_py and not _which("piper"):
            raise BackendUnavailable("piper", EXTRA_PIPER)
        path = tts.find_piper_voice(voice)
        if path is None:
            raise BackendUnavailable(
                "piper voice",
                "download a voice (.onnx + .onnx.json) from rhasspy/piper-voices and set audio.tts_voice "
                "to its path (or put it in the data dir's voices/ folder)",
            )
        return tts.PiperTTS(path, rate, binary=None if has_py else _which("piper"))
    if choice == "kokoro":
        if not _importable("kokoro_onnx"):
            raise BackendUnavailable("kokoro", EXTRA_KOKORO)
        files = tts.find_kokoro_files()
        if files is None:
            raise BackendUnavailable(
                "kokoro model", "download kokoro-v1.0.onnx and voices-v1.0.bin into the data dir's kokoro/ "
                "folder (or set VA_KOKORO_MODEL and VA_KOKORO_VOICES)",
            )
        return tts.KokoroTTS(files[0], files[1], voice, rate)
    if choice == "espeak":
        binary = _which("espeak-ng") or _which("espeak")
        if not binary:
            raise BackendUnavailable("espeak", "install espeak-ng with your package manager (apt install espeak-ng)")
        return tts.EspeakTTS(voice, rate, binary=binary)

    # auto: never fails
    if plat == "darwin" and _which("say"):
        return tts.SayTTS(voice, rate)
    if plat == "win32":
        backend = _windows_tts(tts, voice, rate, plat)
        if backend is not None:
            return backend
    has_py = _piper_python()
    if has_py or _which("piper"):
        path = tts.find_piper_voice(voice)
        if path is not None:
            return tts.PiperTTS(path, rate, binary=None if has_py else _which("piper"))
    binary = _which("espeak-ng") or _which("espeak")
    if binary:
        return tts.EspeakTTS(None, rate, binary=binary)  # a say/piper voice name won't fit espeak
    log.warning("no text-to-speech backend found; replies will only be shown. Try: %s", EXTRA_PIPER)
    return tts.NullTTS("no backend found")


# ---- input ------------------------------------------------------------------
def make_input(cfg: Any = None) -> Any:
    """MicInput, or None when sounddevice (or PortAudio) is missing or audio is off."""
    c = _audio_cfg(cfg)
    if getattr(c, "mode", None) == "off":
        return None
    if not _importable("sounddevice"):
        log.warning("sounddevice is not installed; microphone disabled. Install it with: %s", EXTRA_AUDIO)
        return None
    try:
        import sounddevice  # noqa: F401  (PortAudio missing raises OSError here)
    except (ImportError, OSError) as e:
        log.warning("microphone unavailable (%s). Install PortAudio and %s", e, EXTRA_AUDIO)
        return None
    from voice_agent.audio.capture import MicInput

    return MicInput(c)


# ---- wake word --------------------------------------------------------------
def make_wake(cfg: Any = None, mic: Any = None, threshold: float = 0.5) -> Any:
    """OpenWakeWord when audio.mode == 'wake_word', else None.

    `mic` is the shared MicInput (one is created when omitted).
    """
    c = _audio_cfg(cfg)
    if getattr(c, "mode", None) != "wake_word":
        return None
    if not _importable("openwakeword"):
        raise BackendUnavailable("openwakeword", EXTRA_WAKE)
    if mic is None:
        mic = make_input(c)
        if mic is None:
            raise BackendUnavailable("microphone (sounddevice)", EXTRA_AUDIO)
    from voice_agent.audio.wake import OpenWakeWord

    return OpenWakeWord(mic, model=c.wake_word, threshold=threshold)


__all__ = ["BackendUnavailable", "make_stt", "make_tts", "make_input", "make_wake"]
