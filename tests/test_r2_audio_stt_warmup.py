"""Round-2 (D14): every STT backend has an async warmup() that loads its model up front."""
from __future__ import annotations

import inspect
import sys
import threading
import types

import pytest

from tests.test_audio_stt import _server, fake_fw  # noqa: F401  (fixture)
from voice_agent.audio import stt as S
from voice_agent.audio.fake import FakeSTT

BACKENDS = [S.FasterWhisperSTT, S.MlxWhisperSTT, S.WhisperCppSTT, FakeSTT]


@pytest.mark.parametrize("cls", BACKENDS)
def test_every_backend_has_an_async_warmup(cls):
    assert inspect.iscoroutinefunction(cls.warmup)


async def test_faster_whisper_warmup_loads_once(fake_fw):
    s = S.FasterWhisperSTT("small.en")
    await s.warmup()
    await s.warmup()
    assert len(fake_fw.init) == 1 and fake_fw.transcribe == []


async def test_mlx_warmup_runs_one_silent_inference_off_the_loop(monkeypatch):
    calls = []

    def transcribe(audio, **kw):
        calls.append((audio.size, float(abs(audio).max()), kw["path_or_hf_repo"], threading.get_ident()))
        return {"text": ""}

    mod = types.ModuleType("mlx_whisper")
    mod.transcribe = transcribe
    monkeypatch.setitem(sys.modules, "mlx_whisper", mod)
    await S.MlxWhisperSTT("small.en").warmup()
    ((size, peak, repo, tid),) = calls
    assert size == 16000 and peak == 0.0 and repo == "mlx-community/whisper-small.en-mlx"
    assert tid != threading.get_ident()


async def test_mlx_warmup_propagates_a_missing_library(monkeypatch):
    monkeypatch.setitem(sys.modules, "mlx_whisper", None)
    with pytest.raises(ImportError):
        await S.MlxWhisperSTT().warmup()


async def test_whispercpp_warmup_reaches_the_server():
    transport, reqs = _server(text="")
    await S.WhisperCppSTT(transport=transport).warmup()
    assert len(reqs) == 1 and reqs[0].url.path == "/inference"


async def test_fake_warmup():
    f = FakeSTT()
    await f.warmup()
    assert f.warmed
