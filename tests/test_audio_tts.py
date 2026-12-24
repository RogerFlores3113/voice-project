"""TTS command construction, stdin text, cancellation and stop() with real child processes."""
from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import types

import numpy as np
import pytest

from voice_agent.audio import tts as tts_mod
from voice_agent.audio.base import TTS
from voice_agent.audio.tts import EspeakTTS, NullTTS, PiperTTS, SayTTS, _SamplePlayer, find_piper_voice

REAL_EXEC = asyncio.create_subprocess_exec


class Spawner:
    """Replaces asyncio.create_subprocess_exec in tts.py: records the command, runs `script`."""

    def __init__(self, script):
        self.script = script
        self.cmds = []
        self.procs = []

    async def __call__(self, *cmd, **kw):
        self.cmds.append(list(cmd))
        proc = await REAL_EXEC("sh", "-c", self.script, **kw)
        self.procs.append(proc)
        return proc


@pytest.fixture
def spawn(monkeypatch):
    def install(script):
        s = Spawner(script)
        monkeypatch.setattr(tts_mod.asyncio, "create_subprocess_exec", s)
        return s

    return install


async def _wait_for(pred, timeout=3.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        if loop.time() > end:
            raise AssertionError("condition not met")
        await asyncio.sleep(0.01)


def test_say_commands():
    assert SayTTS().build_command() == ["say", "-f", "-"]
    assert SayTTS("Samantha").build_command() == ["say", "-v", "Samantha", "-f", "-"]
    assert SayTTS("Daniel", 210).build_command() == ["say", "-v", "Daniel", "-r", "210", "-f", "-"]


def test_espeak_commands():
    assert EspeakTTS(binary="espeak-ng").build_command() == ["espeak-ng", "--stdin"]
    assert EspeakTTS("en-us", 150, binary="espeak").build_command() == ["espeak", "-v", "en-us", "-s", "150", "--stdin"]


async def test_speak_sends_cleaned_text_on_stdin(spawn, tmp_path):
    out = tmp_path / "said.txt"
    s = spawn(f"cat > '{out}'")
    t = SayTTS("Alex")
    await t.speak("**Opened** [Safari](https://www.apple.com/safari/) -- see https://www.apple.com/x")
    assert s.cmds == [["say", "-v", "Alex", "-f", "-"]]
    assert out.read_text() == "Opened Safari -- see apple.com"
    # text that looks like an option is never an argument
    await t.speak("-v evil")
    assert s.cmds[-1] == ["say", "-v", "Alex", "-f", "-"]
    assert out.read_text() == "-v evil"


async def test_empty_text_spawns_nothing(spawn):
    s = spawn("true")
    t = EspeakTTS(binary="espeak-ng")
    await t.speak("")
    await t.speak("```\ncode only\n```")
    assert s.cmds == []


async def test_stop_kills_running_process(spawn):
    s = spawn("exec sleep 30")
    t = SayTTS()
    task = asyncio.create_task(t.speak("a long reply"))
    await _wait_for(lambda: t._proc is not None)
    assert t.speaking
    await t.stop()
    await asyncio.wait_for(task, 2.0)  # speak() returns once playback is killed
    assert s.procs[0].returncode is not None
    assert not t.speaking and t._proc is None
    await t.stop()  # idempotent
    await t.stop()


async def test_cancel_kills_running_process(spawn):
    s = spawn("exec sleep 30")
    t = EspeakTTS(binary="espeak-ng")
    task = asyncio.create_task(t.speak("hello there"))
    await _wait_for(lambda: t._proc is not None)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2.0)
    assert s.procs[0].returncode is not None
    await t.stop()


@pytest.mark.skipif(sys.platform == "win32",
                    reason="SayTTS is macOS-only; killing a POSIX shell's sleep is not reliable on Windows")
async def test_stop_drops_queued_speech(spawn):
    s = spawn("exec sleep 30")
    t = SayTTS()
    first = asyncio.create_task(t.speak("first"))
    await _wait_for(lambda: t._proc is not None)
    second = asyncio.create_task(t.speak("second"))
    await asyncio.sleep(0.05)
    await t.stop()
    await asyncio.wait_for(asyncio.gather(first, second), 2.0)
    assert len(s.cmds) == 1
    # later speech works again
    s.script = "true"
    await t.speak("third")
    assert len(s.cmds) == 2


async def test_sequential_speech_is_serialized(spawn, tmp_path):
    log = tmp_path / "log.txt"
    spawn(f"cat >> '{log}'; echo >> '{log}'")
    t = SayTTS()
    await asyncio.gather(t.speak("one"), t.speak("two"), t.speak("three"))
    assert log.read_text().split() == ["one", "two", "three"]


async def test_null_tts():
    t = NullTTS()
    await t.speak("# Hi\nthere")
    await t.stop()
    await t.stop()
    assert t.spoken == ["Hi. there"]


def test_protocol_conformance(tmp_path):
    for obj in (SayTTS(), EspeakTTS(binary="x"), NullTTS(), PiperTTS(tmp_path / "v.onnx")):
        assert isinstance(obj, TTS)


# ---- sample player ----------------------------------------------------------
async def test_player_subprocess_cancel_and_tempfile_cleanup(monkeypatch, tmp_path):
    made = []
    real_mkstemp = tts_mod.tempfile.mkstemp

    def mkstemp(**kw):
        fd, path = real_mkstemp(dir=tmp_path, **kw)
        made.append(path)
        return fd, path

    monkeypatch.setattr(tts_mod.tempfile, "mkstemp", mkstemp)
    monkeypatch.setattr(tts_mod, "_player_command", lambda: (["sh", "-c", "exec sleep 30", "player"], False))
    p = _SamplePlayer()
    p._sd = False  # no sounddevice
    task = asyncio.create_task(p.play(np.zeros(1600, dtype=np.float32) + 0.1, 16000))
    await _wait_for(lambda: p._proc is not None)
    proc = p._proc
    assert os.path.exists(made[0])
    await p.stop()
    await asyncio.wait_for(task, 2.0)
    assert proc.returncode is not None
    assert not os.path.exists(made[0])


async def test_player_stdin(monkeypatch, tmp_path):
    out = tmp_path / "out.wav"
    monkeypatch.setattr(tts_mod, "_player_command", lambda: (["sh", "-c", f"cat > '{out}'"], True))
    p = _SamplePlayer()
    p._sd = False
    await p.play(np.full(800, 0.25, dtype=np.float32), 22050)
    from voice_agent.audio.capture import read_wav

    audio, sr = read_wav(out)
    assert sr == 22050 and audio.size == 800 and abs(audio[0] - 0.25) < 1e-3


async def test_player_with_fake_sounddevice_cancel():
    class Stream:
        active = True

    sd = types.SimpleNamespace(played=[], stopped=0)
    sd.play = lambda s, sr: sd.played.append((s.size, sr))
    sd.get_stream = lambda: Stream
    sd.stop = lambda: setattr(sd, "stopped", sd.stopped + 1)
    p = _SamplePlayer()
    p._sd = sd
    task = asyncio.create_task(p.play(np.zeros(16000 * 10, dtype=np.float32), 16000))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sd.played == [(160000, 16000)] and sd.stopped == 1


# ---- piper ------------------------------------------------------------------
class RecordingPlayer:
    def __init__(self):
        self.played = []

    async def play(self, samples, sr):
        self.played.append((samples, sr))

    async def stop(self):
        pass


@pytest.mark.skipif(sys.platform == "win32", reason="the fake piper binary is a POSIX shell script")
async def test_piper_binary(tmp_path):
    voice = tmp_path / "v.onnx"
    voice.write_bytes(b"")
    (tmp_path / "v.onnx.json").write_text(json.dumps({"audio": {"sample_rate": 16000}}))
    fake = tmp_path / "piper"
    fake.write_text("#!/bin/sh\ncat > \"$0.args.txt\"; echo \"$@\" >> \"$0.args.txt\"; head -c 3200 /dev/zero\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    t = PiperTTS(voice, rate=350, binary=str(fake))
    t.player = RecordingPlayer()
    await t.speak("Hello *world*")
    (samples, sr), = t.player.played
    assert sr == 16000 and samples.size == 1600
    args = (tmp_path / "piper.args.txt").read_text()
    assert args.startswith("Hello world")
    assert f"--model {voice} --output_raw --length_scale 0.500" in args


async def test_piper_python_api(monkeypatch, tmp_path):
    loaded = []

    class Chunk:
        sample_rate = 22050
        audio_int16_bytes = (np.full(441, 16384, dtype="<i2")).tobytes()

    class Voice:
        @classmethod
        def load(cls, path):
            loaded.append(path)
            return cls()

        def synthesize(self, text, syn_config=None):
            self.cfg = syn_config
            return [Chunk(), Chunk()]

        def synthesize_wav(self, *a, **k):  # marks the >= 1.3 API
            raise AssertionError

    class SynthesisConfig:
        def __init__(self, length_scale=None):
            self.length_scale = length_scale

    mod = types.ModuleType("piper_tts")
    mod.PiperVoice = Voice
    mod.SynthesisConfig = SynthesisConfig
    monkeypatch.setitem(sys.modules, "piper_tts", mod)
    monkeypatch.setattr(tts_mod, "piper_importable", lambda: True)
    t = PiperTTS(tmp_path / "v.onnx")
    t.player = RecordingPlayer()
    await t.speak("one")
    await t.speak("two")
    assert len(loaded) == 1
    samples, sr = t.player.played[0]
    assert sr == 22050 and samples.size == 882 and abs(samples[0] - 0.5) < 1e-3


def test_find_piper_voice(tmp_path, monkeypatch):
    monkeypatch.delenv("VA_PIPER_VOICE", raising=False)
    assert find_piper_voice(None, search_dirs=[tmp_path]) is None
    v = tmp_path / "en_US-lessac-low.onnx"
    v.write_bytes(b"")
    assert find_piper_voice(None, search_dirs=[tmp_path]) == v
    assert find_piper_voice(str(v), search_dirs=[]) == v
    assert find_piper_voice(str(tmp_path), search_dirs=[]) == v
    monkeypatch.setenv("VA_PIPER_VOICE", str(v))
    assert find_piper_voice("Samantha", search_dirs=[]) == v
