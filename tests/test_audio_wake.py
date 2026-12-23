"""Wake word wrapper with a fake openWakeWord model and a fake mic."""
from __future__ import annotations

import asyncio

import numpy as np

from voice_agent.audio.base import WakeWord
from voice_agent.audio.wake import NoWake, OpenWakeWord


class FakeMic:
    def __init__(self, chunks):
        self._chunks = chunks
        self.closed = False

    async def chunks(self):
        try:
            for c in self._chunks:
                await asyncio.sleep(0)
                yield c
            await asyncio.Event().wait()
        finally:
            self.closed = True


class FakeModel:
    def __init__(self, name):
        self.name = name
        self.frames = []
        self.resets = 0

    def predict(self, frame):
        assert frame.dtype == np.int16 and frame.size == 1280
        self.frames.append(frame)
        level = float(np.abs(frame).mean()) / 32767
        return {self.name: min(1.0, level * 2)}

    def reset(self):
        self.resets += 1


async def test_openwakeword_triggers_on_score():
    quiet = [np.zeros(480, dtype=np.float32)] * 10
    loud = [np.full(480, 0.6, dtype=np.float32)] * 6
    mic = FakeMic(quiet + loud)
    models = []

    def factory(name):
        models.append(FakeModel(name))
        return models[-1]

    w = OpenWakeWord(mic, model="hey_jarvis", threshold=0.8, model_factory=factory)
    assert isinstance(w, WakeWord)
    await asyncio.wait_for(w.wait(), 2.0)
    (m,) = models
    assert m.name == "hey_jarvis" and m.resets == 1 and w.last_score >= 0.8
    assert mic.closed


async def test_openwakeword_below_threshold_keeps_waiting():
    mic = FakeMic([np.full(1280, 0.2, dtype=np.float32)] * 5)
    w = OpenWakeWord(mic, threshold=0.9, model_factory=FakeModel)
    task = asyncio.create_task(w.wait())
    await asyncio.sleep(0.1)
    assert not task.done()
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    assert 0 < w.last_score < 0.9


async def test_nowake_returns_immediately():
    assert isinstance(NoWake(), WakeWord)
    await asyncio.wait_for(NoWake().wait(), 0.1)
