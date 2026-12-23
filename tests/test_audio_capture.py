"""MicInput with a fake sounddevice module whose callback runs on a separate thread."""
from __future__ import annotations

import asyncio
import importlib.util
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from voice_agent.audio.capture import MicInput
from voice_agent.audio.base import AudioInput
from voice_agent.config import AudioConfig

SR = 16000
FIX = Path(__file__).parent / "fixtures" / "audio"
_spec = importlib.util.spec_from_file_location("va_audio_make_fixtures_cap", FIX / "make_fixtures.py")
GEN = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(GEN)


class FakeInputStream:
    instances: list["FakeInputStream"] = []

    def __init__(self, samplerate, channels, dtype, blocksize, device, callback):
        self.kw = dict(samplerate=samplerate, channels=channels, dtype=dtype, blocksize=blocksize, device=device)
        self.callback = callback
        self.started = self.closed = False
        self.thread_ids: set[int] = set()
        FakeInputStream.instances.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.started = False

    def close(self):
        self.closed = True

    def feed(self, audio: np.ndarray, realtime: float = 0.0) -> threading.Thread:
        """Deliver `audio` in blocks from a PortAudio-like thread."""
        bs = self.kw["blocksize"]

        def run():
            self.thread_ids.add(threading.get_ident())
            for i in range(0, audio.size, bs):
                block = audio[i : i + bs].reshape(-1, 1).astype(np.float32)
                self.callback(block, block.shape[0], None, None)
                if realtime:
                    time.sleep(block.shape[0] / SR * realtime)

        th = threading.Thread(target=run, daemon=True)
        th.start()
        return th


class FakeSD:
    InputStream = FakeInputStream


async def _settle(th: threading.Thread):
    while th.is_alive():
        await asyncio.sleep(0.005)
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.fixture
def mic():
    FakeInputStream.instances.clear()
    return MicInput(AudioConfig(input_device="USB Mic", max_utterance_s=5.0, silence_ms=600), sd_module=FakeSD)


async def test_stream_params_and_close(mic):
    assert isinstance(mic, AudioInput)
    await mic.start()
    await mic.start()  # idempotent
    (st,) = FakeInputStream.instances
    assert st.kw == dict(samplerate=16000, channels=1, dtype="float32", blocksize=480, device="USB Mic")
    assert st.started
    await mic.aclose()
    assert st.closed and not mic.running
    await mic.aclose()


async def test_push_to_talk_includes_preroll(mic):
    await mic.start()
    st = FakeInputStream.instances[0]
    before = np.full(SR, 0.1, dtype=np.float32)     # 1 s before the key press
    await _settle(st.feed(before))
    released = asyncio.Event()
    rec = asyncio.create_task(mic.record_until_released(released))
    await asyncio.sleep(0.01)
    during = np.full(SR, 0.5, dtype=np.float32)     # 1 s while held
    await _settle(st.feed(during))
    released.set()
    audio = await asyncio.wait_for(rec, 2.0)
    assert threading.get_ident() not in st.thread_ids
    pre = int(0.3 * SR)
    assert audio.size == pre + SR
    assert np.allclose(audio[:pre], 0.1) and np.allclose(audio[pre:], 0.5)


async def test_push_to_talk_max_length(mic):
    mic.max_utterance_s = 0.5
    await mic.start()
    st = FakeInputStream.instances[0]
    rec = asyncio.create_task(mic.record_until_released(asyncio.Event()))  # never released
    await asyncio.sleep(0.01)
    st.feed(np.full(SR * 2, 0.2, dtype=np.float32))
    audio = await asyncio.wait_for(rec, 2.0)
    assert audio.size == SR // 2


async def test_hands_free_returns_one_utterance(mic):
    await mic.start()
    st = FakeInputStream.instances[0]
    audio = np.concatenate([GEN.noise(0.5, 0.002, 1), GEN.speechlike(1.2, 0.1, 2) + GEN.noise(1.2, 0.002, 3),
                            GEN.noise(2.0, 0.002, 4)])
    task = asyncio.create_task(mic.record_utterance(timeout_s=3.0))
    await asyncio.sleep(0.01)
    st.feed(audio, realtime=0.05)
    utt = await asyncio.wait_for(task, 5.0)
    assert 1.4 <= utt.size / SR <= 1.9
    assert mic._subscribers == []


async def test_hands_free_timeout_on_silence(mic):
    await mic.start()
    st = FakeInputStream.instances[0]
    st.feed(GEN.noise(0.2, 0.002, 5))
    t0 = time.monotonic()
    utt = await mic.record_utterance(timeout_s=0.3)
    assert utt.size == 0
    assert time.monotonic() - t0 < 1.5


async def test_hands_free_speech_that_started_before_timeout_completes(mic):
    await mic.start()
    st = FakeInputStream.instances[0]
    audio = np.concatenate([GEN.speechlike(1.0, 0.1, 6), GEN.silence(1.0)])
    task = asyncio.create_task(mic.record_utterance(timeout_s=0.2))
    await asyncio.sleep(0.01)
    st.feed(audio, realtime=0.5)  # speech outlasts the 0.2 s wait-for-speech timeout
    utt = await asyncio.wait_for(task, 5.0)
    assert utt.size / SR >= 0.9


async def test_chunks_iterator_and_callback_after_close(mic):
    await mic.start()
    st = FakeInputStream.instances[0]
    got = []

    async def consume():
        async for c in mic.chunks():
            got.append(c)
            if len(got) == 3:
                break

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.01)
    st.feed(np.zeros(480 * 5, dtype=np.float32))
    await asyncio.wait_for(task, 2.0)
    assert len(got) == 3 and all(c.size == 480 for c in got)


def test_callback_survives_closed_loop():
    m = MicInput(AudioConfig(), sd_module=FakeSD)
    loop = asyncio.new_event_loop()
    m._loop = loop
    loop.close()
    m._callback(np.zeros((480, 1), dtype=np.float32), 480, None, "input overflow")  # must not raise
    assert m.overflows == 1
