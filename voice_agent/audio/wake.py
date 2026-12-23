"""Wake word detection: openWakeWord on the shared mic stream (optional), and NoWake."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

OWW_FRAME = 1280  # 80 ms at 16 kHz, what openWakeWord expects


class NoWake:
    """No wake word gating: `wait()` returns at once (always awake)."""

    name = "none"

    async def wait(self) -> None:
        return None


class OpenWakeWord:
    """openWakeWord detector reading chunks from a :class:`~voice_agent.audio.capture.MicInput`.

    The model is loaded lazily (in a worker thread) on the first `wait()`.
    """

    name = "openwakeword"

    def __init__(self, mic: Any, model: str = "hey_jarvis", threshold: float = 0.5,
                 model_factory: Any = None) -> None:
        self.mic = mic
        self.model_name = model
        self.threshold = float(threshold)
        self._model_factory = model_factory
        self._model: Any = None
        self.last_score = 0.0

    def _load(self) -> Any:
        if self._model is None:
            if self._model_factory is not None:
                self._model = self._model_factory(self.model_name)
            else:
                from openwakeword.model import Model

                try:
                    self._model = Model(wakeword_models=[self.model_name], inference_framework="onnx")
                except Exception:
                    # first run: fetch the bundled pretrained models, then retry
                    import openwakeword.utils

                    openwakeword.utils.download_models([self.model_name])
                    self._model = Model(wakeword_models=[self.model_name], inference_framework="onnx")
        return self._model

    def _score(self, frame_i16: np.ndarray) -> float:
        scores = self._model.predict(frame_i16)
        if not scores:
            return 0.0
        return float(max(scores.values()))

    async def wait(self) -> None:
        await asyncio.to_thread(self._load)
        buf = np.zeros(0, dtype=np.float32)
        chunks = self.mic.chunks()
        try:
            async for chunk in chunks:
                buf = np.concatenate([buf, chunk])
                while buf.size >= OWW_FRAME:
                    frame, buf = buf[:OWW_FRAME], buf[OWW_FRAME:]
                    pcm = (np.clip(frame, -1.0, 1.0) * 32767).astype(np.int16)
                    score = await asyncio.to_thread(self._score, pcm)
                    self.last_score = score
                    if score >= self.threshold:
                        reset = getattr(self._model, "reset", None)
                        if callable(reset):
                            reset()
                        log.info("wake word %s (score %.2f)", self.model_name, score)
                        return
        finally:
            await chunks.aclose()
