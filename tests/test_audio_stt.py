"""STT backends with faked engines (no models downloaded)."""
from __future__ import annotations

import sys
import threading
import types

import httpx
import numpy as np
import pytest

from voice_agent.audio import stt as stt_mod
from voice_agent.audio.capture import read_wav
from voice_agent.audio.stt import (
    FasterWhisperSTT,
    MlxWhisperSTT,
    WhisperCppSTT,
    is_loopback_url,
    language_for,
    mlx_repo_for,
    whispercpp_alive,
)

SR = 16000
RNG = np.random.default_rng(0)
SPEECH = (np.sin(2 * np.pi * 220 * np.arange(SR) / SR) * 0.2).astype(np.float32)
QUIET = (RNG.standard_normal(SR) * 0.001).astype(np.float32)
SILENT = np.zeros(SR, dtype=np.float32)


@pytest.mark.parametrize(
    "url,ok",
    [
        ("http://127.0.0.1:8178", True),
        ("http://localhost:8178/", True),
        ("https://[::1]:8178", True),
        ("http://127.5.5.5", True),
        ("http://192.168.0.2:8178", False),
        ("http://example.com", False),
        ("http://localhost.evil.com", False),
        ("ftp://127.0.0.1", False),
        ("127.0.0.1:8178", False),
        ("", False),
    ],
)
def test_is_loopback_url(url, ok):
    assert is_loopback_url(url) is ok


def test_language_and_repo_mapping():
    assert language_for("small.en") == "en"
    assert language_for("distil-small.en") == "en"
    assert language_for("mlx-community/whisper-base.en-mlx") == "en"
    assert language_for("small") is None
    assert language_for("large-v3") is None
    assert mlx_repo_for("small.en") == "mlx-community/whisper-small.en-mlx"
    assert mlx_repo_for("large-v3-turbo") == "mlx-community/whisper-large-v3-turbo"
    assert mlx_repo_for("me/custom") == "me/custom"


# ---- faster-whisper ----------------------------------------------------------
@pytest.fixture
def fake_fw(monkeypatch):
    calls = types.SimpleNamespace(init=[], transcribe=[], threads=[], text=" Open Safari,   and search. ")

    class Seg:
        def __init__(self, text):
            self.text = text

    class WhisperModel:
        def __init__(self, name, **kw):
            calls.init.append((name, kw))

        def transcribe(self, audio, **kw):
            calls.transcribe.append((audio, kw))
            calls.threads.append(threading.get_ident())
            return iter([Seg(calls.text), Seg(" ")]), object()

    mod = types.ModuleType("faster_whisper")
    mod.WhisperModel = WhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", mod)
    return calls


async def test_faster_whisper_lazy_load_once_and_options(fake_fw):
    s = FasterWhisperSTT("small.en")
    assert fake_fw.init == []  # lazy
    assert await s.transcribe(SPEECH) == "Open Safari, and search."
    assert await s.transcribe(SPEECH) == "Open Safari, and search."
    assert len(fake_fw.init) == 1
    name, kw = fake_fw.init[0]
    assert name == "small.en" and kw["device"] == "cpu" and kw["compute_type"] == "int8"
    audio, opts = fake_fw.transcribe[0]
    assert audio.dtype == np.float32
    assert opts["vad_filter"] is True and opts["language"] == "en" and opts["beam_size"] <= 5
    assert threading.get_ident() not in fake_fw.threads  # ran in a worker thread


async def test_faster_whisper_multilingual_and_resample(fake_fw):
    s = FasterWhisperSTT("small")
    stereo48 = np.stack([np.tile(SPEECH, 3)] * 2, axis=1)
    await s.transcribe(stereo48, sample_rate=48000)
    audio, opts = fake_fw.transcribe[0]
    assert opts["language"] is None
    assert audio.ndim == 1 and abs(audio.size - SR) <= 1


async def test_faster_whisper_skips_silence_and_drops_hallucinations(fake_fw):
    s = FasterWhisperSTT("tiny.en")
    assert await s.transcribe(SILENT) == ""
    assert await s.transcribe(np.zeros(100, dtype=np.float32) + 0.3) == ""  # too short
    assert fake_fw.transcribe == []
    fake_fw.text = "Thank you."
    assert await s.transcribe(QUIET) == ""
    assert await s.transcribe(SPEECH) == "Thank you."
    fake_fw.text = "[BLANK_AUDIO]"
    assert await s.transcribe(SPEECH) == ""


async def test_mlx_whisper(monkeypatch):
    seen = {}

    def transcribe(audio, **kw):
        seen.update(kw)
        return {"text": "  hello   there "}

    mod = types.ModuleType("mlx_whisper")
    mod.transcribe = transcribe
    monkeypatch.setitem(sys.modules, "mlx_whisper", mod)
    s = MlxWhisperSTT("base.en")
    assert await s.transcribe(SPEECH) == "hello there"
    assert seen["path_or_hf_repo"] == "mlx-community/whisper-base.en-mlx" and seen["language"] == "en"


# ---- whisper.cpp ---------------------------------------------------------------
def _server(text="  Open   Mail ", status=200, body=None):
    reqs = []

    def handler(request: httpx.Request) -> httpx.Response:
        reqs.append(request)
        if body is not None:
            return httpx.Response(status, json=body)
        return httpx.Response(status, json={"text": text})

    return httpx.MockTransport(handler), reqs


async def test_whispercpp_posts_wav_to_inference():
    transport, reqs = _server()
    s = WhisperCppSTT("http://127.0.0.1:8178/", transport=transport)
    assert await s.transcribe(SPEECH) == "Open Mail"
    (req,) = reqs
    assert req.method == "POST" and str(req.url) == "http://127.0.0.1:8178/inference"
    body = req.content
    assert b'name="file"' in body and b"RIFF" in body and b"WAVE" in body
    assert b'name="response_format"' in body
    wav = body[body.index(b"RIFF"):]
    audio, sr = read_wav(wav[: 44 + SR * 2])
    assert sr == SR and audio.size == SR


async def test_whispercpp_silence_not_sent_and_errors():
    transport, reqs = _server()
    s = WhisperCppSTT("http://localhost:8178", transport=transport)
    assert await s.transcribe(SILENT) == ""
    assert reqs == []
    transport, _ = _server(body={"error": "failed to read WAV"})
    with pytest.raises(RuntimeError, match="whisper.cpp"):
        await WhisperCppSTT(transport=transport).transcribe(SPEECH)
    transport, _ = _server(status=500, body={"x": 1})
    with pytest.raises(httpx.HTTPStatusError):
        await WhisperCppSTT(transport=transport).transcribe(SPEECH)


def test_whispercpp_refuses_remote():
    with pytest.raises(ValueError):
        WhisperCppSTT("http://whisper.example.com:8178")


def test_whispercpp_alive_never_touches_remote(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network call to a non-loopback host")

    monkeypatch.setattr(httpx, "get", boom)
    assert whispercpp_alive("http://8.8.8.8:8178") is False


def test_whispercpp_alive_local_closed_port():
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    assert whispercpp_alive(f"http://127.0.0.1:{port}", timeout_s=0.3) is False


def test_stt_satisfies_protocol():
    from voice_agent.audio.base import STT

    for obj in (FasterWhisperSTT(), MlxWhisperSTT(), WhisperCppSTT()):
        assert isinstance(obj, STT)
    assert stt_mod.SKIP_LEVEL < 0.001
