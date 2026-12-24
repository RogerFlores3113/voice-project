"""The harness checks that the agent's mic stream delivers audio before it speaks into it."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from voice_agent.prove.scenarios import ProveContext


class FakeMic:
    def __init__(self, deliver_after_reopens: int) -> None:
        self.reopens = 0
        self.forced: list[bool] = []
        self.deliver_after = deliver_after_reopens
        self.queues: list[asyncio.Queue] = []

    async def ensure_alive(self, force: bool = False) -> bool:
        self.forced.append(force)
        if force:
            self.reopens += 1
            return True
        return False

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        if self.reopens >= self.deliver_after:
            q.put_nowait(b"chunk")
        self.queues.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.queues.remove(q)


def _ctx(mic: FakeMic) -> SimpleNamespace:
    return SimpleNamespace(rt=SimpleNamespace(mic=mic), notes=[])


def test_mic_flowing_does_nothing_more_when_audio_arrives():
    mic = FakeMic(deliver_after_reopens=0)
    ctx = _ctx(mic)
    assert asyncio.run(ProveContext.mic_flowing(ctx, timeout=0.05)) is True
    assert mic.forced == [False] and mic.queues == [] and ctx.notes == []


def test_mic_flowing_reopens_a_silent_stream():
    mic = FakeMic(deliver_after_reopens=1)
    ctx = _ctx(mic)
    assert asyncio.run(ProveContext.mic_flowing(ctx, timeout=0.05)) is True
    assert mic.forced == [False, True] and mic.reopens == 1 and ctx.notes == []


def test_mic_flowing_notes_a_mic_that_stays_silent():
    mic = FakeMic(deliver_after_reopens=99)
    ctx = _ctx(mic)
    assert asyncio.run(ProveContext.mic_flowing(ctx, timeout=0.05)) is False
    assert mic.queues == [] and len(ctx.notes) == 1


def test_mic_flowing_skips_mics_without_a_stream():
    ctx = SimpleNamespace(rt=SimpleNamespace(mic=object()), notes=[])
    assert asyncio.run(ProveContext.mic_flowing(ctx, timeout=0.05)) is True
