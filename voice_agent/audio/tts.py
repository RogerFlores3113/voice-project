"""Text to speech backends: macOS `say`, Windows SAPI, piper, kokoro, espeak, and NullTTS.

Every `speak()` is cancellable (cancelling the awaiting task stops playback) and `stop()` is
idempotent. A call to `stop()` also drops speech queued behind the current utterance.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import queue
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from voice_agent.audio.capture import read_wav, to_float32_mono, wav_bytes
from voice_agent.audio.text import clean_for_speech

log = logging.getLogger(__name__)

DEFAULT_WPM = 175


async def _kill(proc: asyncio.subprocess.Process | None) -> None:
    if proc is None or proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), 0.5)
    except (TimeoutError, asyncio.TimeoutError):
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()


class _BaseTTS:
    name = "base"

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._gen = 0
        self._speaking = False

    @property
    def speaking(self) -> bool:
        return self._speaking

    async def speak(self, text: str) -> None:
        clean = clean_for_speech(text)
        if not clean:
            return
        gen = self._gen
        async with self._lock:
            if gen != self._gen:  # stop() was called while we waited our turn
                return
            self._speaking = True
            try:
                await self._speak(clean)
            finally:
                self._speaking = False

    async def stop(self) -> None:
        self._gen += 1
        await self._stop_playback()

    async def _speak(self, text: str) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    async def _stop_playback(self) -> None:
        return None


# ---------------------------------------------------------------------------
# subprocess-based engines
# ---------------------------------------------------------------------------
class _SubprocessTTS(_BaseTTS):
    """Runs one process per utterance, text on stdin (never parsed as options)."""

    def __init__(self) -> None:
        super().__init__()
        self._proc: asyncio.subprocess.Process | None = None

    def build_command(self) -> list[str]:  # pragma: no cover - abstract
        raise NotImplementedError

    async def _speak(self, text: str) -> None:
        cmd = self.build_command()
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        self._proc = proc
        try:
            if proc.stdin is not None:
                with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                    proc.stdin.write(text.encode("utf-8"))
                    await proc.stdin.drain()
                    proc.stdin.close()
            err = await proc.stderr.read() if proc.stderr is not None else b""
            await proc.wait()
            if (proc.returncode or 0) > 0:  # negative: killed by stop()
                # a silent failure here looks like "the agent never spoke" (no voice installed,
                # no audio device): say why
                log.warning("%s exited with %s: %s", cmd[0], proc.returncode,
                            err.decode("utf-8", "replace").strip()[:300] or "no message")
        except asyncio.CancelledError:
            await _kill(proc)
            raise
        finally:
            if self._proc is proc:
                self._proc = None

    async def _stop_playback(self) -> None:
        await _kill(self._proc)


class SayTTS(_SubprocessTTS):
    """macOS `say`. `-v voice`, `-r words-per-minute`; text read from stdin (`-f -`)."""

    name = "say"

    def __init__(self, voice: str | None = None, rate: int | None = None, binary: str = "say") -> None:
        super().__init__()
        self.voice = voice
        self.rate = rate
        self.binary = binary

    def build_command(self) -> list[str]:
        cmd = [self.binary]
        if self.voice:
            cmd += ["-v", self.voice]
        if self.rate:
            cmd += ["-r", str(int(self.rate))]
        return cmd + ["-f", "-"]


class EspeakTTS(_SubprocessTTS):
    """espeak-ng / espeak. `-v voice`, `-s words-per-minute`, `--stdin`."""

    name = "espeak"

    def __init__(self, voice: str | None = None, rate: int | None = None, binary: str | None = None) -> None:
        super().__init__()
        self.voice = voice
        self.rate = rate
        self.binary = binary or shutil.which("espeak-ng") or shutil.which("espeak") or "espeak-ng"

    def build_command(self) -> list[str]:
        cmd = [self.binary]
        if self.voice:
            cmd += ["-v", self.voice]
        if self.rate:
            cmd += ["-s", str(int(self.rate))]
        return cmd + ["--stdin"]


# ---------------------------------------------------------------------------
# playback of synthesized samples
# ---------------------------------------------------------------------------
def _player_command() -> tuple[list[str], bool] | None:
    """(command, reads_stdin). afplay needs a file path; the others read WAV from stdin."""
    if sys.platform == "darwin" and shutil.which("afplay"):
        return ["afplay"], False
    for cmd in (["aplay", "-q", "-"], ["paplay"], ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", "-"]):
        if shutil.which(cmd[0]):
            return cmd, True
    return None


class _SamplePlayer:
    """Plays float32 samples via sounddevice, else afplay/aplay/paplay/ffplay. Cancellable."""

    def __init__(self) -> None:
        self._sd: Any = None
        self._proc: asyncio.subprocess.Process | None = None
        self._sd_active = False

    def _sounddevice(self) -> Any:
        if self._sd is None:
            try:
                import sounddevice as sd

                self._sd = sd
            except (ImportError, OSError):
                self._sd = False
        return self._sd or None

    async def play(self, samples: np.ndarray, sample_rate: int) -> None:
        samples = to_float32_mono(samples)
        if samples.size == 0:
            return
        sd = self._sounddevice()
        if sd is not None:
            await self._play_sd(sd, samples, sample_rate)
            return
        player = _player_command()
        if player is None:
            log.warning("no audio output available (install sounddevice or aplay); skipping speech")
            return
        await self._play_proc(player, samples, sample_rate)

    async def _play_sd(self, sd: Any, samples: np.ndarray, sample_rate: int) -> None:
        duration = samples.size / float(sample_rate)
        sd.play(samples, sample_rate)
        self._sd_active = True
        loop = asyncio.get_running_loop()
        end = loop.time() + duration + 0.5
        try:
            while loop.time() < end:
                stream = sd.get_stream()
                if stream is None or not stream.active:
                    break
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            sd.stop()
            raise
        finally:
            self._sd_active = False

    async def _play_proc(self, player: tuple[list[str], bool], samples: np.ndarray, sample_rate: int) -> None:
        cmd, stdin = player
        data = wav_bytes(samples, sample_rate)
        tmp: str | None = None
        if not stdin:
            fd, tmp = tempfile.mkstemp(suffix=".wav", prefix="va-tts-")
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            cmd = cmd + [tmp]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE if stdin else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            self._proc = proc
            try:
                if stdin and proc.stdin is not None:
                    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                        proc.stdin.write(data)
                        await proc.stdin.drain()
                        proc.stdin.close()
                await proc.wait()
            except asyncio.CancelledError:
                await _kill(proc)
                raise
            finally:
                if self._proc is proc:
                    self._proc = None
        finally:
            if tmp:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)

    async def stop(self) -> None:
        if self._sd_active and self._sd:
            with contextlib.suppress(Exception):
                self._sd.stop()
        await _kill(self._proc)


class _SynthTTS(_BaseTTS):
    """Engines that synthesize samples in-process, then play them."""

    def __init__(self) -> None:
        super().__init__()
        self.player = _SamplePlayer()

    async def synthesize(self, text: str) -> tuple[np.ndarray, int]:  # pragma: no cover - abstract
        raise NotImplementedError

    async def _speak(self, text: str) -> None:
        gen = self._gen
        samples, sr = await self.synthesize(text)
        if gen != self._gen:  # stopped during synthesis
            return
        await self.player.play(samples, sr)

    async def _stop_playback(self) -> None:
        await self.player.stop()


# ---------------------------------------------------------------------------
# piper
# ---------------------------------------------------------------------------
def _import_piper() -> Any:
    try:
        import piper_tts as mod  # piper-tts >= 1.3
    except ImportError:
        import piper as mod  # older releases
    return mod


def piper_importable() -> bool:
    import importlib.util

    return any(importlib.util.find_spec(m) is not None for m in ("piper_tts", "piper"))


def find_piper_voice(configured: str | None = None, search_dirs: Sequence[Path] | None = None) -> Path | None:
    """A configured .onnx path, $VA_PIPER_VOICE, or the first .onnx voice in the usual dirs."""
    for cand in (configured, os.environ.get("VA_PIPER_VOICE")):
        if cand:
            p = Path(cand).expanduser()
            if p.is_file() and p.suffix == ".onnx":
                return p
            if p.is_dir():
                found = sorted(p.glob("*.onnx"))
                if found:
                    return found[0]
    if search_dirs is None:
        dirs: list[Path] = []
        with contextlib.suppress(Exception):
            from voice_agent.config import data_dir

            dirs += [data_dir() / "voices", data_dir() / "piper"]
        dirs += [Path.home() / ".local/share/piper", Path.home() / ".local/share/piper-voices"]
        search_dirs = dirs
    for d in search_dirs:
        with contextlib.suppress(OSError):
            found = sorted(Path(d).glob("*.onnx"))
            if found:
                return found[0]
    return None


class PiperTTS(_SynthTTS):
    """piper: python API when installed (voice loaded once), else the `piper` binary."""

    name = "piper"

    def __init__(self, voice_path: str | Path, rate: int | None = None, binary: str | None = None) -> None:
        super().__init__()
        self.voice_path = Path(voice_path)
        self.rate = rate
        self.binary = binary
        self._voice: Any = None
        self._load_lock = threading.Lock()

    @property
    def length_scale(self) -> float | None:
        return DEFAULT_WPM / float(self.rate) if self.rate else None

    def _load(self) -> Any:
        with self._load_lock:
            if self._voice is None:
                mod = _import_piper()
                self._voice = mod.PiperVoice.load(str(self.voice_path))
            return self._voice

    def _synth_python(self, text: str) -> tuple[np.ndarray, int]:
        voice = self._load()
        mod = _import_piper()
        syn = None
        if self.length_scale and hasattr(mod, "SynthesisConfig"):
            syn = mod.SynthesisConfig(length_scale=self.length_scale)
        if hasattr(voice, "synthesize_wav"):  # >= 1.3: synthesize() yields AudioChunk
            chunks = list(voice.synthesize(text, syn_config=syn))
            if not chunks:
                return np.zeros(0, dtype=np.float32), 22050
            sr = int(chunks[0].sample_rate)
            pcm = np.concatenate([np.frombuffer(c.audio_int16_bytes, dtype="<i2") for c in chunks])
            return to_float32_mono(pcm), sr
        import io
        import wave

        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:  # 1.2 API writes into a wave file
            kwargs = {"length_scale": self.length_scale} if self.length_scale else {}
            voice.synthesize(text, w, **kwargs)
        return read_wav(buf.getvalue())

    def _voice_sample_rate(self) -> int:
        cfg = Path(str(self.voice_path) + ".json")
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            return int(json.loads(cfg.read_text())["audio"]["sample_rate"])
        return 22050

    async def _synth_binary(self, text: str) -> tuple[np.ndarray, int]:
        exe = self.binary or shutil.which("piper") or "piper"
        cmd = [exe, "--model", str(self.voice_path), "--output_raw"]
        if self.length_scale:
            cmd += ["--length_scale", f"{self.length_scale:.3f}"]
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            out, _ = await proc.communicate(text.encode("utf-8"))
        except asyncio.CancelledError:
            await _kill(proc)
            raise
        return to_float32_mono(np.frombuffer(out[: len(out) // 2 * 2], dtype="<i2")), self._voice_sample_rate()

    async def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        if self.binary is None and piper_importable():
            return await asyncio.to_thread(self._synth_python, text)
        return await self._synth_binary(text)


# ---------------------------------------------------------------------------
# kokoro (optional)
# ---------------------------------------------------------------------------
def find_kokoro_files() -> tuple[Path, Path] | None:
    """(model.onnx, voices.bin) from $VA_KOKORO_MODEL/$VA_KOKORO_VOICES or the data dir."""
    m, v = os.environ.get("VA_KOKORO_MODEL"), os.environ.get("VA_KOKORO_VOICES")
    if m and v and Path(m).is_file() and Path(v).is_file():
        return Path(m), Path(v)
    with contextlib.suppress(Exception):
        from voice_agent.config import data_dir

        d = data_dir() / "kokoro"
        models = sorted(d.glob("kokoro*.onnx"))
        voices = sorted(d.glob("voices*.bin"))
        if models and voices:
            return models[-1], voices[-1]
    return None


class KokoroTTS(_SynthTTS):
    name = "kokoro"

    def __init__(self, model_path: str | Path, voices_path: str | Path, voice: str | None = None,
                 rate: int | None = None, lang: str = "en-us") -> None:
        super().__init__()
        self.model_path = Path(model_path)
        self.voices_path = Path(voices_path)
        self.voice = voice or "af_sarah"
        self.speed = (float(rate) / DEFAULT_WPM) if rate else 1.0
        self.lang = lang
        self._kokoro: Any = None
        self._load_lock = threading.Lock()

    def _synth(self, text: str) -> tuple[np.ndarray, int]:
        with self._load_lock:
            if self._kokoro is None:
                from kokoro_onnx import Kokoro

                self._kokoro = Kokoro(str(self.model_path), str(self.voices_path))
        samples, sr = self._kokoro.create(text, voice=self.voice, speed=self.speed, lang=self.lang)
        return np.asarray(samples, dtype=np.float32), int(sr)

    async def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        return await asyncio.to_thread(self._synth, text)


# ---------------------------------------------------------------------------
# null
# ---------------------------------------------------------------------------
class NullTTS(_BaseTTS):
    """No audio output: logs what would have been spoken."""

    name = "none"

    def __init__(self, reason: str = "") -> None:
        super().__init__()
        self.reason = reason
        self.spoken: list[str] = []

    async def _speak(self, text: str) -> None:
        self.spoken.append(text)
        log.info("[tts:none] %s", text)


# ---------------------------------------------------------------------------
# Windows: SAPI (in-process through comtypes) and System.Speech through PowerShell
# ---------------------------------------------------------------------------
SVSF_ASYNC = 1
SVSF_PURGE_BEFORE_SPEAK = 2
SVSF_IS_NOT_XML = 16  # text is never parsed as SAPI XML, so it can't change voice or volume
SAPI_POLL_MS = 50
SAFT_16KHZ_16BIT_MONO = 18
SSFM_CREATE_FOR_WRITE = 3
SAPI_BASE_WPM = 180


def sapi_rate(wpm: int | None) -> int:
    """Words per minute -> SAPI / System.Speech rate (-10..10, 0 = the voice's normal speed,
    10 = about three times faster)."""
    if not wpm:
        return 0
    import math

    r = round(10 * math.log(max(1.0, float(wpm)) / SAPI_BASE_WPM) / math.log(3))
    return max(-10, min(10, int(r)))


def _ps_quote(s: str) -> str:
    """A PowerShell single-quoted string literal."""
    return "'" + s.replace("'", "''") + "'"


def _ps_select_voice(voice: str) -> str:
    """Select the first installed voice whose name contains `voice` ("Zira" -> "Microsoft Zira
    Desktop"); keep the default voice when none does."""
    pattern = _ps_quote("*" + voice.replace("*", "").replace("?", "") + "*")
    return ("$v=$s.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name } | "
            f"Where-Object {{ $_ -like {pattern} }} | Select-Object -First 1; if ($v) {{ $s.SelectVoice($v) }}")


def _create_sapi_voice() -> Any:
    import comtypes.client  # noqa: PLC0415

    return comtypes.client.CreateObject("SAPI.SpVoice")


def _com_init() -> None:
    try:
        import comtypes  # noqa: PLC0415

        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    except Exception:
        pass


SPERR_NOT_FOUND = -2147200966  # 0x8004503A: here, no audio output device to speak to


def _explain_sapi_error(e: BaseException) -> BaseException:
    """SAPI's COM errors are bare HRESULTs; name the one every machine without speakers gets."""
    code = getattr(e, "hresult", None)
    if code is None and e.args and isinstance(e.args[0], int):
        code = e.args[0]
    if code is not None and (int(code) & 0xFFFFFFFF) == (SPERR_NOT_FOUND & 0xFFFFFFFF):
        return RuntimeError("SAPI could not open an audio output device (no speakers or no audio "
                            f"endpoint on this machine; SPERR_NOT_FOUND): {e}")
    return e


class SapiTTS(_BaseTTS):
    """Windows SAPI 5 (``SAPI.SpVoice`` through comtypes): no extra download, every installed voice.

    The voice object lives on one worker thread (COM objects are apartment bound). ``Speak`` runs
    asynchronously and is polled with ``WaitUntilDone``, so a stop (or cancelling ``speak``)
    purges the queue (``SVSFPurgeBeforeSpeak``) within about 50 ms."""

    name = "sapi"

    def __init__(self, voice: str | None = None, rate: int | None = None, factory: Any = None,
                 com_init: Any = None) -> None:
        super().__init__()
        self.voice = voice
        self.rate = rate
        self._factory = factory or _create_sapi_voice
        self._com_init = com_init or _com_init
        self._jobs: "queue.Queue[Any]" = queue.Queue()
        self._thread: threading.Thread | None = None
        self._job_gen = 0
        self._stop_gen = 0
        self._ready = threading.Event()
        self._error: BaseException | None = None

    # -- worker thread
    def _ensure_thread(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._ready.clear()
            self._thread = threading.Thread(target=self._worker, name="sapi-tts", daemon=True)
            self._thread.start()
            self._ready.wait(10)

    def _configure(self, sp: Any) -> None:
        if self.rate:
            with contextlib.suppress(Exception):
                sp.Rate = sapi_rate(self.rate)
        if self.voice:
            want = self.voice.casefold()
            with contextlib.suppress(Exception):
                tokens = sp.GetVoices()
                for i in range(int(tokens.Count)):
                    token = tokens.Item(i)
                    if want in str(token.GetDescription()).casefold():
                        sp.Voice = token
                        break

    def _worker(self) -> None:
        self._com_init()
        try:
            sp = self._factory()
            self._configure(sp)
        except BaseException as e:  # noqa: BLE001 - reported to every caller
            self._error = e
            self._ready.set()
            return
        self._ready.set()
        while True:
            job = self._jobs.get()
            if job is None:
                return
            text, gen, done = job
            try:
                if gen > self._stop_gen:
                    sp.Speak(text, SVSF_ASYNC | SVSF_PURGE_BEFORE_SPEAK | SVSF_IS_NOT_XML)
                    while not sp.WaitUntilDone(SAPI_POLL_MS):
                        if gen <= self._stop_gen:
                            sp.Speak("", SVSF_ASYNC | SVSF_PURGE_BEFORE_SPEAK)
                            break
                done(None)
            except BaseException as e:  # noqa: BLE001
                done(_explain_sapi_error(e))

    # -- _BaseTTS
    async def _speak(self, text: str) -> None:
        await asyncio.to_thread(self._ensure_thread)
        if self._error is not None:
            raise RuntimeError(f"SAPI is not available: {self._error}")
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[None] = loop.create_future()

        def done(err: BaseException | None) -> None:
            def settle() -> None:
                if fut.done():
                    return
                if err is None:
                    fut.set_result(None)
                else:
                    fut.set_exception(err)
            with contextlib.suppress(RuntimeError):  # loop closed
                loop.call_soon_threadsafe(settle)

        self._job_gen += 1
        self._jobs.put((text, self._job_gen, done))
        try:
            await fut
        except asyncio.CancelledError:
            self._stop_gen = self._job_gen
            raise

    async def _stop_playback(self) -> None:
        self._stop_gen = self._job_gen

    def close(self) -> None:
        self._stop_gen = self._job_gen
        self._jobs.put(None)


class PowerShellSpeechTTS(_SubprocessTTS):
    """System.Speech through ``powershell.exe`` (no Python packages needed); text on stdin as
    UTF-8, so it is never parsed as a command. Cancelled by killing the process."""

    name = "sapi"

    def __init__(self, voice: str | None = None, rate: int | None = None, binary: str | None = None) -> None:
        super().__init__()
        self.voice = voice
        self.rate = rate
        self.binary = binary or shutil.which("powershell") or "powershell.exe"

    def script(self) -> str:
        parts = ["$ErrorActionPreference='Stop'", "[Console]::InputEncoding=[Text.Encoding]::UTF8",
                 "Add-Type -AssemblyName System.Speech",
                 "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer"]
        if self.voice:
            parts.append(_ps_select_voice(self.voice))
        if self.rate:
            parts.append(f"$s.Rate={sapi_rate(self.rate)}")
        parts.append("$s.Speak([Console]::In.ReadToEnd())")
        return "; ".join(parts)

    def build_command(self) -> list[str]:
        return [self.binary, "-NoProfile", "-NonInteractive", "-Command", self.script()]


def wav_script(voice: str | None = None, rate: int | None = None, sample_rate: int = 16000) -> str:
    """PowerShell that speaks stdin into $env:VA_TTS_OUT as a mono 16-bit WAV at `sample_rate`."""
    parts = ["$ErrorActionPreference='Stop'", "[Console]::InputEncoding=[Text.Encoding]::UTF8",
             "Add-Type -AssemblyName System.Speech",
             "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer"]
    if voice:
        parts.append(_ps_select_voice(voice))
    if rate:
        parts.append(f"$s.Rate={sapi_rate(rate)}")
    parts += [
        "$f=New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo("
        f"{int(sample_rate)},[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,"
        "[System.Speech.AudioFormat.AudioChannel]::Mono)",
        "$s.SetOutputToWaveFile($env:VA_TTS_OUT,$f)",
        "$s.Speak([Console]::In.ReadToEnd())",
        "$s.Dispose()",
    ]
    return "; ".join(parts)


def windows_speech_to_wav(text: str, path: str | Path, voice: str | None = None, rate: int | None = None,
                          *, run: Any = None, sapi_factory: Any = None, timeout_s: float = 60.0) -> Path:
    """Synthesize `text` with Windows speech into a 16 kHz mono 16-bit WAV at `path` (System.Speech
    through PowerShell; SAPI's SpFileStream through comtypes as the fallback). Raises RuntimeError."""
    import subprocess  # noqa: PLC0415

    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    runner = run or subprocess.run
    errors: list[str] = []
    ps = shutil.which("powershell") or "powershell.exe"
    try:
        env = dict(os.environ, VA_TTS_OUT=str(out))
        extra = {"creationflags": 0x08000000} if os.name == "nt" and run is None else {}  # no console window
        cp = runner([ps, "-NoProfile", "-NonInteractive", "-Command", wav_script(voice, rate)],
                    input=text.encode("utf-8"), capture_output=True, timeout=timeout_s, env=env, **extra)
        if cp.returncode == 0 and out.is_file() and out.stat().st_size > 44:
            return out
        err = cp.stderr.decode("utf-8", "replace") if isinstance(cp.stderr, bytes) else str(cp.stderr or "")
        errors.append(f"System.Speech: exit {cp.returncode}: {err.strip()[:200]}")
    except Exception as e:
        errors.append(f"System.Speech: {type(e).__name__}: {e}")
    try:
        _com_init()
        factory = sapi_factory or (lambda prog: __import__("comtypes.client").client.CreateObject(prog))
        stream = factory("SAPI.SpFileStream")
        fmt = factory("SAPI.SpAudioFormat")
        fmt.Type = SAFT_16KHZ_16BIT_MONO
        stream.Format = fmt
        stream.Open(str(out), SSFM_CREATE_FOR_WRITE, False)
        try:
            sp = factory("SAPI.SpVoice")
            if rate:
                sp.Rate = sapi_rate(rate)
            sp.AudioOutputStream = stream
            sp.Speak(text, SVSF_IS_NOT_XML)
        finally:
            stream.Close()
        if out.is_file() and out.stat().st_size > 44:
            return out
        errors.append("SAPI: the WAV came out empty")
    except Exception as e:
        errors.append(f"SAPI: {type(e).__name__}: {e}")
    raise RuntimeError("Windows speech synthesis failed: " + "; ".join(errors))
