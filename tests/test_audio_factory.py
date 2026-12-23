"""Backend selection in voice_agent.audio factories, with importability/platform faked."""
from __future__ import annotations

import subprocess
import sys
import types

import pytest

import voice_agent.audio as audio
from voice_agent.audio import BackendUnavailable, make_input, make_stt, make_tts, make_wake
from voice_agent.audio import stt as stt_mod
from voice_agent.audio import tts as tts_mod
from voice_agent.audio.fake import FakeSTT
from voice_agent.config import AudioConfig, Config


@pytest.fixture
def env(monkeypatch):
    """Control what looks installed: env.mods, env.bins, env.plat, env.alive."""
    state = types.SimpleNamespace(mods=set(), bins=set(), plat=("linux", "x86_64"), alive=False,
                                  probed=[], voice=None)
    monkeypatch.setattr(audio, "_importable", lambda m: m in state.mods)
    monkeypatch.setattr(audio, "_which", lambda b: f"/usr/bin/{b}" if b in state.bins else None)
    monkeypatch.setattr(audio, "_platform", lambda: state.plat)

    def alive(url):
        state.probed.append(url)
        return state.alive

    monkeypatch.setattr(audio, "_whispercpp_alive", alive)
    monkeypatch.setattr(tts_mod, "find_piper_voice", lambda configured=None, search_dirs=None: state.voice)
    return state


# ---- STT -------------------------------------------------------------------
def test_auto_prefers_mlx_on_apple_silicon(env):
    env.plat = ("darwin", "arm64")
    env.mods = {"mlx_whisper", "faster_whisper"}
    s = make_stt(AudioConfig())
    assert isinstance(s, stt_mod.MlxWhisperSTT)
    assert s.repo == "mlx-community/whisper-small.en-mlx"


def test_auto_falls_back_to_faster_whisper_on_mac_without_mlx(env):
    env.plat = ("darwin", "arm64")
    env.mods = {"faster_whisper"}
    assert isinstance(make_stt(AudioConfig()), stt_mod.FasterWhisperSTT)


def test_auto_ignores_mlx_on_intel_and_linux(env):
    env.mods = {"mlx_whisper", "faster_whisper"}
    for plat in [("linux", "x86_64"), ("darwin", "x86_64"), ("linux", "aarch64")]:
        env.plat = plat
        assert isinstance(make_stt(AudioConfig()), stt_mod.FasterWhisperSTT)


def test_auto_uses_whispercpp_server_when_alive(env):
    env.alive = True
    s = make_stt(AudioConfig(whispercpp_url="http://localhost:9000"))
    assert isinstance(s, stt_mod.WhisperCppSTT)
    assert s.url == "http://localhost:9000"


def test_auto_never_probes_remote_whispercpp(env):
    env.alive = True
    with pytest.raises(BackendUnavailable):
        make_stt(AudioConfig(whispercpp_url="http://10.0.0.5:8178"))
    assert env.probed == []


def test_auto_nothing_available(env):
    with pytest.raises(BackendUnavailable) as ei:
        make_stt(AudioConfig())
    assert "pip install 'voice-agent[audio]'" in ei.value.install_hint
    assert env.probed == ["http://127.0.0.1:8178"]
    env.plat = ("darwin", "arm64")
    with pytest.raises(BackendUnavailable) as ei:
        make_stt(AudioConfig())
    assert "pip install 'voice-agent[mac]'" in ei.value.install_hint


def test_explicit_backends(env):
    with pytest.raises(BackendUnavailable) as ei:
        make_stt(AudioConfig(stt="faster_whisper"))
    assert ei.value.install_hint == "pip install 'voice-agent[audio]'"
    assert ei.value.name == "faster-whisper"
    assert "voice-agent[audio]" in str(ei.value)

    env.mods = {"faster_whisper"}
    s = make_stt(AudioConfig(stt="faster_whisper", stt_model="base"))
    assert isinstance(s, stt_mod.FasterWhisperSTT) and s.language is None

    with pytest.raises(BackendUnavailable):
        make_stt(AudioConfig(stt="mlx_whisper"))  # linux
    env.plat = ("darwin", "arm64")
    with pytest.raises(BackendUnavailable) as ei:
        make_stt(AudioConfig(stt="mlx_whisper"))
    assert ei.value.install_hint == "pip install 'voice-agent[mac]'"

    assert isinstance(make_stt(AudioConfig(stt="fake")), FakeSTT)
    assert isinstance(make_stt(AudioConfig(stt="whispercpp")), stt_mod.WhisperCppSTT)


@pytest.mark.parametrize("url", ["http://192.168.1.10:8178", "https://example.com", "http://0.0.0.0:8178",
                                 "file:///tmp/x", "http://127.0.0.1.evil.com:8178"])
def test_explicit_whispercpp_refuses_non_loopback(env, url):
    with pytest.raises(ValueError, match="loopback"):
        make_stt(AudioConfig(stt="whispercpp", whispercpp_url=url))


def test_factories_accept_full_config(env):
    env.mods = {"faster_whisper"}
    assert isinstance(make_stt(Config()), stt_mod.FasterWhisperSTT)
    assert isinstance(make_tts(Config()), tts_mod.NullTTS)


# ---- TTS -------------------------------------------------------------------
def test_tts_auto_say_on_macos(env):
    env.plat = ("darwin", "arm64")
    env.bins = {"say", "espeak-ng"}
    t = make_tts(AudioConfig(tts_voice="Samantha", tts_rate=190))
    assert isinstance(t, tts_mod.SayTTS)
    assert t.build_command() == ["say", "-v", "Samantha", "-r", "190", "-f", "-"]


def test_tts_auto_piper_when_voice_found(env, tmp_path):
    env.mods = {"piper_tts"}
    env.voice = tmp_path / "en_US-lessac-low.onnx"
    t = make_tts(AudioConfig())
    assert isinstance(t, tts_mod.PiperTTS) and t.binary is None
    env.mods = set()
    env.bins = {"piper"}
    t = make_tts(AudioConfig())
    assert isinstance(t, tts_mod.PiperTTS) and t.binary == "/usr/bin/piper"


def test_tts_auto_piper_without_voice_falls_to_espeak(env):
    env.mods = {"piper"}
    env.bins = {"espeak"}
    t = make_tts(AudioConfig(tts_voice="Samantha"))
    assert isinstance(t, tts_mod.EspeakTTS)
    assert t.voice is None  # a `say` voice name is not passed to espeak
    assert t.build_command() == ["/usr/bin/espeak", "--stdin"]


def test_tts_auto_never_crashes(env):
    t = make_tts(AudioConfig())
    assert isinstance(t, tts_mod.NullTTS)
    env.plat = ("darwin", "arm64")  # mac without `say` on PATH
    assert isinstance(make_tts(AudioConfig()), tts_mod.NullTTS)


def test_tts_explicit(env, tmp_path):
    assert isinstance(make_tts(AudioConfig(tts="none")), tts_mod.NullTTS)
    with pytest.raises(BackendUnavailable):
        make_tts(AudioConfig(tts="say"))
    with pytest.raises(BackendUnavailable) as ei:
        make_tts(AudioConfig(tts="piper"))
    assert ei.value.install_hint == "pip install 'voice-agent[piper]'"
    env.mods = {"piper_tts"}
    with pytest.raises(BackendUnavailable) as ei:
        make_tts(AudioConfig(tts="piper"))
    assert ei.value.name == "piper voice"
    with pytest.raises(BackendUnavailable) as ei:
        make_tts(AudioConfig(tts="kokoro"))
    assert ei.value.install_hint == "pip install 'voice-agent[kokoro]'"
    with pytest.raises(BackendUnavailable):
        make_tts(AudioConfig(tts="espeak"))
    env.bins = {"espeak-ng"}
    t = make_tts(AudioConfig(tts="espeak", tts_voice="en-us", tts_rate=160))
    assert t.build_command() == ["/usr/bin/espeak-ng", "-v", "en-us", "-s", "160", "--stdin"]


# ---- input / wake ----------------------------------------------------------
def test_make_input_none_without_sounddevice(env):
    assert make_input(AudioConfig()) is None
    assert make_input(AudioConfig(mode="off")) is None


def test_make_input_with_sounddevice(env, monkeypatch):
    from voice_agent.audio.capture import MicInput

    env.mods = {"sounddevice"}
    monkeypatch.setitem(sys.modules, "sounddevice", types.ModuleType("sounddevice"))
    mic = make_input(AudioConfig(input_device=3, max_utterance_s=12))
    assert isinstance(mic, MicInput)
    assert mic.device == 3 and mic.max_utterance_s == 12


def test_make_input_portaudio_missing(env, monkeypatch):
    env.mods = {"sounddevice"}
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *a, **k):
        if name == "sounddevice":
            raise OSError("PortAudio library not found")
        return real_import(name, *a, **k)

    monkeypatch.delitem(sys.modules, "sounddevice", raising=False)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert make_input(AudioConfig()) is None


def test_make_wake(env):
    from voice_agent.audio.wake import OpenWakeWord

    assert make_wake(AudioConfig()) is None
    with pytest.raises(BackendUnavailable) as ei:
        make_wake(AudioConfig(mode="wake_word"))
    assert ei.value.install_hint == "pip install 'voice-agent[wake]'"
    env.mods = {"openwakeword"}
    with pytest.raises(BackendUnavailable):  # no mic available
        make_wake(AudioConfig(mode="wake_word"))
    w = make_wake(AudioConfig(mode="wake_word", wake_word="alexa"), mic=object(), threshold=0.7)
    assert isinstance(w, OpenWakeWord) and w.model_name == "alexa" and w.threshold == 0.7


def test_import_loads_no_optional_dependency():
    code = (
        "import sys, voice_agent.audio as a\n"
        "from voice_agent.audio import capture, stt, tts, wake, text, fake\n"
        "from voice_agent.config import AudioConfig\n"
        "a.make_tts(AudioConfig(tts='none'))\n"
        "opt = ['sounddevice', 'faster_whisper', 'ctranslate2', 'mlx_whisper', 'piper', 'piper_tts',\n"
        "       'kokoro_onnx', 'openwakeword', 'onnxruntime']\n"
        "print(','.join(m for m in opt if m in sys.modules))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""
