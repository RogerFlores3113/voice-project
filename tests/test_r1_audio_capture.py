"""Round-1 mic fixes: a stalled stream can't hang record_utterance, bounded subscriber queues,
pre-roll control and the "digital silence" (denied macOS mic) warning."""
from __future__ import annotations

import asyncio
import logging
import time

import numpy as np
import pytest

from tests.test_audio_capture import GEN, SR, FakeInputStream, FakeSD, _settle
from voice_agent.audio import capture as C
from voice_agent.config import AudioConfig


@pytest.fixture
def mic():
    FakeInputStream.instances.clear()
    return C.MicInput(AudioConfig(max_utterance_s=5.0, silence_ms=600), sd_module=FakeSD)


async def test_stream_stalling_mid_speech_raises_instead_of_hanging(mic, monkeypatch):
    monkeypatch.setattr(C, "STALL_S", 0.3)
    await mic.start()
    st = FakeInputStream.instances[0]
    task = asyncio.create_task(mic.record_utterance(timeout_s=1.0))
    await asyncio.sleep(0.01)
    await _settle(st.feed(GEN.speechlike(0.5, 0.1, 7)))  # speech, then the device goes away
    t0 = time.monotonic()
    with pytest.raises(C.MicStalled):
        await asyncio.wait_for(task, 3.0)
    assert time.monotonic() - t0 < 1.5
    assert mic._subscribers == []


async def test_endless_speech_is_cut_at_max_length(mic):
    mic.max_utterance_s = 0.6
    await mic.start()
    st = FakeInputStream.instances[0]
    task = asyncio.create_task(mic.record_utterance(timeout_s=1.0))
    await asyncio.sleep(0.01)
    st.feed(GEN.speechlike(3.0, 0.1, 8), realtime=0.3)
    utt = await asyncio.wait_for(task, 4.0)
    assert 0 < utt.size / SR <= 1.0


async def test_subscriber_queue_is_bounded(mic, monkeypatch):
    monkeypatch.setattr(C, "SUBSCRIBER_QUEUE_MAX", 5)
    q = mic.subscribe()
    for i in range(20):
        mic._on_chunk(np.full(10, i, dtype=np.float32))
    assert q.qsize() == 5
    assert q.get_nowait()[0] == 15  # oldest dropped


async def test_pre_roll_can_be_skipped_and_discarded(mic):
    await mic.start()
    st = FakeInputStream.instances[0]
    await _settle(st.feed(GEN.speechlike(0.3, 0.1, 9)))  # e.g. the tail of our own TTS
    assert mic.pre_roll().size > 0
    mic.discard_buffered()
    assert mic.pre_roll().size == 0
    await _settle(st.feed(GEN.speechlike(0.3, 0.1, 10)))
    utt = await mic.record_utterance(timeout_s=0.2, pre_roll=False)
    assert utt.size == 0  # nothing new was said after the call started


async def test_digital_silence_is_reported(mic, caplog):
    assert C.is_digital_silence(np.zeros(100, dtype=np.float32))
    assert not C.is_digital_silence(np.zeros(0, dtype=np.float32))
    assert not C.is_digital_silence(np.full(10, 1e-6, dtype=np.float32))
    await mic.start()
    st = FakeInputStream.instances[0]
    released = asyncio.Event()
    rec = asyncio.create_task(mic.record_until_released(released))
    await asyncio.sleep(0.01)
    await _settle(st.feed(np.zeros(SR // 2, dtype=np.float32)))
    released.set()
    with caplog.at_level(logging.WARNING, logger="voice_agent"):
        await asyncio.wait_for(rec, 2.0)
    assert any("digital silence" in r.message for r in caplog.records)
