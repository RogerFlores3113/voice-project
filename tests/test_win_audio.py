"""Windows speech: SAPI TTS, the PowerShell System.Speech fallback, WAV synthesis, and the
faster-whisper device choice (CUDA float16 / CPU int8)."""
from __future__ import annotations

import asyncio
import sys
import threading
import types
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from voice_agent import audio as audio_pkg
from voice_agent.audio import BackendUnavailable, make_stt, make_tts
from voice_agent.audio import stt as S
from voice_agent.audio import tts as T
from voice_agent.config import AudioConfig


class FakeVoice:
    """SAPI.SpVoice: Speak(async) then WaitUntilDone polls; `lasts` polls until done."""

    def __init__(self, lasts: int = 3) -> None:
        self.lasts = lasts
        self.spoken: list[tuple[str, int]] = []
        self.Rate = 0
        self.Voice = None
        self._left = 0
        self.purged = threading.Event()

    def Speak(self, text, flags):  # noqa: N802
        self.spoken.append((text, flags))
        if flags & T.SVSF_PURGE_BEFORE_SPEAK and text == "":
            self._left = 0
            self.purged.set()
        else:
            self._left = self.lasts

    def WaitUntilDone(self, ms):  # noqa: N802
        if self._left <= 0:
            return True
        self._left -= 1
        import time

        time.sleep(ms / 1000)
        return self._left <= 0

    def GetVoices(self):  # noqa: N802
        names = ("Microsoft David Desktop - English (United States)",
                 "Microsoft Zira Desktop - English (United States)")
        tokens = [SimpleNamespace(GetDescription=lambda n=n: n) for n in names]
        return SimpleNamespace(Count=len(tokens), Item=lambda i: tokens[i])


def test_sapi_rate():
    assert T.sapi_rate(None) == 0
    assert T.sapi_rate(180) == 0
    assert T.sapi_rate(540) == 10
    assert T.sapi_rate(60) == -10
    assert 0 < T.sapi_rate(220) < 5


async def test_sapi_speaks_and_waits():
    voice = FakeVoice(lasts=2)
    tts = T.SapiTTS(factory=lambda: voice, com_init=lambda: None)
    await tts.speak("Ready.")
    assert voice.spoken[0][0] == "Ready."
    assert voice.spoken[0][1] == T.SVSF_ASYNC | T.SVSF_PURGE_BEFORE_SPEAK | T.SVSF_IS_NOT_XML
    tts.close()


async def test_sapi_stop_purges_quickly():
    voice = FakeVoice(lasts=10_000)
    tts = T.SapiTTS(factory=lambda: voice, com_init=lambda: None)
    task = asyncio.create_task(tts.speak("a very long reply that goes on and on"))
    await asyncio.sleep(0.2)
    await tts.stop()
    await asyncio.wait_for(task, 2.0)
    assert voice.purged.is_set()
    tts.close()


async def test_sapi_cancel_purges():
    voice = FakeVoice(lasts=10_000)
    tts = T.SapiTTS(factory=lambda: voice, com_init=lambda: None)
    task = asyncio.create_task(tts.speak("long"))
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(voice.purged.wait, 2.0)
    tts.close()


async def test_sapi_voice_and_rate_selection():
    voice = FakeVoice(lasts=0)
    tts = T.SapiTTS(voice="zira", rate=250, factory=lambda: voice, com_init=lambda: None)
    await tts.speak("hi")
    assert "Zira" in voice.Voice.GetDescription() and voice.Rate == T.sapi_rate(250)
    tts.close()


async def test_sapi_unavailable_raises_clearly():
    def broken():
        raise OSError("class not registered")

    tts = T.SapiTTS(factory=broken, com_init=lambda: None)
    with pytest.raises(RuntimeError, match="SAPI is not available"):
        await tts.speak("hi")


async def test_sapi_without_an_audio_device_says_so():
    class NoSpeakers(FakeVoice):
        def Speak(self, text, flags):  # noqa: N802
            raise OSError(-2147200966, None, (None, None, None, 0, None))  # what comtypes raised in CI

    tts = T.SapiTTS(factory=NoSpeakers, com_init=lambda: None)
    with pytest.raises(RuntimeError, match="no audio output device|audio output device"):
        await tts.speak("hi")
    tts.close()
    assert T._explain_sapi_error(ValueError("other")).args == ("other",)


def test_powershell_tts_command_reads_text_from_stdin():
    t = T.PowerShellSpeechTTS(voice="Zi'ra", rate=200, binary="powershell.exe")
    cmd = t.build_command()
    assert cmd[:4] == ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"]
    script = cmd[4]
    assert "[Console]::In.ReadToEnd()" in script and "UTF8" in script
    assert "'*Zi''ra*'" in script and f"$s.Rate={T.sapi_rate(200)}" in script
    assert T.PowerShellSpeechTTS().name == "sapi"


def test_wav_script():
    s = T.wav_script("David", 160)
    assert "SpeechAudioFormatInfo(16000," in s and "Mono" in s and "$env:VA_TTS_OUT" in s


def _write_wav(path: Path, seconds: float = 0.5, sr: int = 16000) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.sin(np.arange(int(sr * seconds)) / 5) * 8000).astype("<i2").tobytes())


def test_windows_speech_to_wav_via_powershell(tmp_path):
    out = tmp_path / "a.wav"
    seen = {}

    def run(cmd, input, capture_output, timeout, env):
        seen.update(cmd=cmd, input=input, out=env["VA_TTS_OUT"])
        _write_wav(Path(env["VA_TTS_OUT"]))
        return SimpleNamespace(returncode=0, stderr=b"")

    assert T.windows_speech_to_wav("type hello world", out, run=run) == out
    assert seen["input"] == b"type hello world" and seen["out"] == str(out)


def test_windows_speech_to_wav_falls_back_to_sapi_file_stream(tmp_path):
    out = tmp_path / "b.wav"

    def run(cmd, **kw):
        return SimpleNamespace(returncode=1, stderr=b"System.Speech missing")

    objs = {}

    class Stream:
        def Open(self, path, mode, events):  # noqa: N802
            objs["path"] = path

        def Close(self):  # noqa: N802
            _write_wav(Path(objs["path"]))

    class Voice:
        Rate = 0
        AudioOutputStream = None

        def Speak(self, text, flags):  # noqa: N802
            objs["text"] = text

    def factory(prog):
        return {"SAPI.SpFileStream": Stream, "SAPI.SpAudioFormat": SimpleNamespace, "SAPI.SpVoice": Voice}[prog]()

    assert T.windows_speech_to_wav("hello", out, run=run, sapi_factory=factory) == out
    assert objs["text"] == "hello"


def test_windows_speech_to_wav_reports_both_failures(tmp_path):
    def run(cmd, **kw):
        raise OSError("no powershell")

    def factory(prog):
        raise OSError("no SAPI")

    with pytest.raises(RuntimeError, match="no powershell.*no SAPI"):
        T.windows_speech_to_wav("x", tmp_path / "c.wav", run=run, sapi_factory=factory)


def test_make_tts_on_windows(monkeypatch):
    monkeypatch.setattr(audio_pkg, "_platform", lambda: ("win32", "amd64"))
    monkeypatch.setattr(audio_pkg, "_importable", lambda m: m == "comtypes")
    assert isinstance(make_tts(AudioConfig(tts="auto")), T.SapiTTS)
    assert isinstance(make_tts(AudioConfig(tts="sapi")), T.SapiTTS)
    monkeypatch.setattr(audio_pkg, "_importable", lambda m: False)
    monkeypatch.setattr(audio_pkg, "_which", lambda b: r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
                        if b.startswith("powershell") else None)
    assert isinstance(make_tts(AudioConfig(tts="auto")), T.PowerShellSpeechTTS)


def test_make_tts_sapi_off_windows(monkeypatch):
    monkeypatch.setattr(audio_pkg, "_platform", lambda: ("linux", "x86_64"))
    with pytest.raises(BackendUnavailable, match="sapi"):
        make_tts(AudioConfig(tts="sapi"))


# ---- faster-whisper device -----------------------------------------------------------------------

def test_pick_whisper_device():
    assert S.pick_whisper_device("auto", "win32", count=lambda: 1, libs=lambda: (True, [])) == \
        ("cuda", "float16", "1 CUDA GPU(s)")
    dev, ct, why = S.pick_whisper_device("auto", "win32", count=lambda: 1, libs=lambda: (False, ["cudnn64_9.dll"]))
    assert (dev, ct) == ("cpu", "int8") and "cudnn64_9.dll" in why
    assert S.pick_whisper_device("auto", "win32", count=lambda: 0)[:2] == ("cpu", "int8")
    assert S.pick_whisper_device("auto", "darwin", count=lambda: 1)[:2] == ("cpu", "int8")
    assert S.pick_whisper_device("cpu", "win32", count=lambda: 1)[:2] == ("cpu", "int8")
    assert S.pick_whisper_device("cuda", "win32", count=lambda: 0)[:2] == ("cuda", "float16")


def test_cuda_libs_loadable():
    def loader(name):
        if "cudnn" in name:
            raise OSError("missing")

    ok, missing = S.cuda_libs_loadable("win32", loader=loader)
    assert not ok and missing == ["cudnn64_9.dll"]
    assert S.cuda_libs_loadable("linux", loader=lambda n: None) == (True, [])


def test_make_stt_uses_the_picked_device(monkeypatch):
    monkeypatch.setattr(audio_pkg, "_importable", lambda m: m == "faster_whisper")
    monkeypatch.setattr(S, "pick_whisper_device", lambda pref: ("cuda", "float16", "test"))
    st = make_stt(AudioConfig(stt="faster_whisper"))
    assert (st.device, st.compute_type) == ("cuda", "float16")


def _fake_faster_whisper(monkeypatch, fail_on: str):
    loads = []

    class WhisperModel:
        def __init__(self, name, device, compute_type, download_root=None, cpu_threads=0):
            loads.append((device, compute_type))
            if device == "cuda" and fail_on == "load":
                raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
            self.device = device

        def transcribe(self, audio, **kw):
            if self.device == "cuda" and fail_on == "run":
                raise RuntimeError("Could not load library cudnn_ops64_9.dll")
            return iter([SimpleNamespace(text=" hello world")]), None

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=WhisperModel))
    return loads


@pytest.mark.parametrize("fail_on", ["load", "run"])
async def test_cuda_failure_falls_back_to_cpu(monkeypatch, fail_on):
    loads = _fake_faster_whisper(monkeypatch, fail_on)
    st = S.FasterWhisperSTT("small.en", device="cuda", compute_type="float16")
    audio = (np.sin(np.arange(16000) / 3) * 0.3).astype(np.float32)
    assert "hello world" in (await st.transcribe(audio)).lower()
    assert loads[0] == ("cuda", "float16") and loads[-1] == ("cpu", "int8")
    assert (st.device, st.compute_type) == ("cpu", "int8")


async def test_non_cuda_errors_are_not_swallowed(monkeypatch):
    class WhisperModel:
        def __init__(self, *a, **k):
            raise ValueError("model not found")

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=WhisperModel))
    st = S.FasterWhisperSTT("nope", device="cuda", compute_type="float16")
    with pytest.raises(ValueError):
        await st.warmup()
