"""Audio protocols. Implementations live in capture.py, stt.py, tts.py, wake.py."""
from __future__ import annotations

from typing import Protocol, runtime_checkable

import numpy as np

SAMPLE_RATE = 16000


@runtime_checkable
class STT(Protocol):
    name: str

    async def transcribe(self, audio: np.ndarray, sample_rate: int = SAMPLE_RATE) -> str:
        """Mono float32 audio in [-1, 1] -> text. Must not send audio off the machine."""
        ...

    # Backends also provide ``async warmup() -> None`` (load the model now); it is not part of
    # the runtime-checkable protocol so minimal test doubles still qualify.


@runtime_checkable
class TTS(Protocol):
    name: str

    async def speak(self, text: str) -> None:
        """Speak text. Must be cancellable: cancelling the awaiting task stops playback."""
        ...

    async def stop(self) -> None:
        """Stop any current playback immediately (barge-in / kill switch)."""
        ...


@runtime_checkable
class AudioInput(Protocol):
    async def record_until_released(self, released: "asyncio.Event") -> np.ndarray:  # noqa: F821
        """Push-to-talk: record from now until `released` is set. Returns float32 mono @16k."""
        ...

    async def record_utterance(self, timeout_s: float = 10.0) -> np.ndarray:
        """Hands-free: wait for speech, return audio once trailing silence is detected."""
        ...


@runtime_checkable
class WakeWord(Protocol):
    async def wait(self) -> None:
        """Return when the wake word is heard."""
        ...
