"""Audio fakes for tests: scripted transcripts, recorded speech, canned input."""
from __future__ import annotations

import asyncio
from collections import deque

import numpy as np

from voice_agent.audio.base import SAMPLE_RATE


class FakeSTT:
    """Returns queued transcripts in order (or a fixed mapping by audio length)."""

    name = "fake"

    def __init__(self, transcripts: list[str] | None = None) -> None:
        self.queue: deque[str] = deque(transcripts or [])
        self.calls = 0
        self.warmed = False

    def push(self, text: str) -> None:
        self.queue.append(text)

    async def transcribe(self, audio: np.ndarray, sample_rate: int = SAMPLE_RATE) -> str:
        self.calls += 1
        return self.queue.popleft() if self.queue else ""

    async def warmup(self) -> None:
        self.warmed = True


class RecordingTTS:
    name = "recording"

    def __init__(self, delay_s: float = 0.0) -> None:
        self.spoken: list[str] = []
        self.stopped = 0
        self.delay_s = delay_s

    async def speak(self, text: str) -> None:
        self.spoken.append(text)
        if self.delay_s:
            await asyncio.sleep(self.delay_s)

    async def stop(self) -> None:
        self.stopped += 1


class FakeAudioInput:
    """Each record call returns the next queued buffer (silence when empty)."""

    def __init__(self, buffers: list[np.ndarray] | None = None) -> None:
        self.buffers: deque[np.ndarray] = deque(buffers or [])
        self.calls = 0

    def _next(self) -> np.ndarray:
        self.calls += 1
        return self.buffers.popleft() if self.buffers else np.zeros(SAMPLE_RATE // 2, dtype=np.float32)

    async def record_until_released(self, released: asyncio.Event) -> np.ndarray:
        await released.wait()
        return self._next()

    async def record_utterance(self, timeout_s: float = 10.0) -> np.ndarray:
        return self._next()
