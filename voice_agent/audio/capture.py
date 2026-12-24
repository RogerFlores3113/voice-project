"""Microphone capture and an energy-based voice activity detector.

The VAD and segmenter are pure numpy so they can be tested without a microphone.
``sounddevice`` is imported only when a :class:`MicInput` stream is opened.
"""
from __future__ import annotations

import contextlib
import asyncio
import io
import logging
import wave
from collections import deque
from typing import Any, AsyncIterator

import numpy as np

from voice_agent.audio.base import SAMPLE_RATE

log = logging.getLogger(__name__)

PRE_ROLL_MS = 300
#: Chunks a subscriber may fall behind before the oldest are dropped (~10 s at 32 ms chunks).
SUBSCRIBER_QUEUE_MAX = 300
#: Once speech has started, this long without any chunk means the stream died (device
#: unplugged, PortAudio error): record_utterance raises MicStalled instead of waiting forever.
STALL_S = 1.0
#: Push-to-talk: with no chunk for this long, check whether the stream stopped by itself.
STREAM_CHECK_S = 0.25


class MicStalled(RuntimeError):
    """The microphone stopped delivering audio in the middle of an utterance."""


def is_digital_silence(audio: np.ndarray) -> bool:
    """True for a non-empty recording of exact zeros: on macOS that is what a microphone
    returns when Microphone permission is denied (no error is raised)."""
    a = np.asarray(audio)
    return a.size > 0 and not np.any(a)
FRAME_MS = 30


# ---------------------------------------------------------------------------
# small numpy helpers (shared by stt/tts)
# ---------------------------------------------------------------------------
def to_float32_mono(audio: np.ndarray) -> np.ndarray:
    """Any int/float, mono/multichannel array -> float32 mono in [-1, 1]."""
    a = np.asarray(audio)
    if a.ndim == 2:
        # (frames, channels) is the sounddevice layout; tolerate (channels, frames)
        a = a.mean(axis=1) if a.shape[0] >= a.shape[1] else a.mean(axis=0)
    elif a.ndim > 2:
        a = a.reshape(-1)
    if a.dtype.kind == "i":
        a = a.astype(np.float32) / float(np.iinfo(a.dtype).max)
    elif a.dtype.kind == "u":
        info = np.iinfo(a.dtype)
        a = (a.astype(np.float32) - (info.max + 1) / 2) / ((info.max + 1) / 2)
    a = a.astype(np.float32, copy=False)
    return np.clip(a, -1.0, 1.0)


def resample(audio: np.ndarray, sr_in: int, sr_out: int = SAMPLE_RATE) -> np.ndarray:
    """Linear-interpolation resampler (good enough for speech recognition input)."""
    if sr_in == sr_out or audio.size == 0:
        return audio.astype(np.float32, copy=False)
    n_out = int(round(audio.size * sr_out / sr_in))
    x_old = np.linspace(0.0, 1.0, num=audio.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=n_out, endpoint=False)
    return np.interp(x_new, x_old, audio).astype(np.float32)


def rms(audio: np.ndarray) -> float:
    if audio.size == 0:
        return 0.0
    a = audio.astype(np.float64, copy=False)
    return float(np.sqrt(np.mean(a * a)))


def frame_rms(audio: np.ndarray, sample_rate: int = SAMPLE_RATE, frame_ms: int = FRAME_MS) -> np.ndarray:
    n = max(1, int(sample_rate * frame_ms / 1000))
    usable = (audio.size // n) * n
    if usable == 0:
        return np.array([rms(audio)], dtype=np.float64)
    frames = audio[:usable].astype(np.float64).reshape(-1, n)
    return np.sqrt(np.mean(frames * frames, axis=1))


def speech_level(audio: np.ndarray, sample_rate: int = SAMPLE_RATE) -> float:
    """Loudness of the loud parts (95th percentile frame RMS). Near 0 means silence."""
    if audio.size == 0:
        return 0.0
    return float(np.percentile(frame_rms(audio, sample_rate), 95))


def wav_bytes(audio: np.ndarray, sample_rate: int = SAMPLE_RATE) -> bytes:
    """float32 mono -> 16-bit PCM WAV bytes (in memory, never touches disk)."""
    pcm = (np.clip(to_float32_mono(audio), -1.0, 1.0) * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def read_wav(src: Any) -> tuple[np.ndarray, int]:
    """Path, bytes or file object of a PCM WAV -> (float32 mono, sample_rate)."""
    if isinstance(src, (bytes, bytearray)):
        src = io.BytesIO(src)
    with wave.open(src if not hasattr(src, "__fspath__") else str(src), "rb") as w:
        sr = w.getframerate()
        ch = w.getnchannels()
        width = w.getsampwidth()
        raw = w.readframes(w.getnframes())
    dtype = {1: np.uint8, 2: "<i2", 4: "<i4"}.get(width)
    if dtype is None:
        raise ValueError(f"unsupported WAV sample width: {width}")
    a = np.frombuffer(raw, dtype=dtype)
    if ch > 1:
        a = a.reshape(-1, ch)
    return to_float32_mono(a), sr


# ---------------------------------------------------------------------------
# VAD and segmentation (pure)
# ---------------------------------------------------------------------------
class EnergyVAD:
    """Frame-level speech detector: RMS above max(threshold, noise_floor * ratio).

    The noise floor adapts: it drops quickly to quieter frames, rises at a moderate rate on
    non-speech frames and very slowly during speech, so a steady fan or hum eventually stops
    counting as speech while normal pauses between words keep the floor low.
    """

    def __init__(
        self,
        threshold: float = 0.015,
        sample_rate: int = SAMPLE_RATE,
        frame_ms: int = FRAME_MS,
        noise_ratio: float = 3.0,
        fall_rate: float = 0.2,
        rise_rate: float = 0.05,
        rise_rate_speech: float = 0.002,
    ) -> None:
        self.threshold = float(threshold)
        self.sample_rate = sample_rate
        self.frame_ms = frame_ms
        self.frame_len = max(1, int(sample_rate * frame_ms / 1000))
        self.noise_ratio = noise_ratio
        self.fall_rate = fall_rate
        self.rise_rate = rise_rate
        self.rise_rate_speech = rise_rate_speech
        self.noise_floor: float | None = None

    def reset(self) -> None:
        self.noise_floor = None

    @property
    def effective_threshold(self) -> float:
        floor = self.noise_floor or 0.0
        return max(self.threshold, floor * self.noise_ratio)

    def is_speech(self, frame: np.ndarray) -> bool:
        r = rms(frame)
        if self.noise_floor is None:
            self.noise_floor = min(r, self.threshold)
        speech = r > self.effective_threshold
        f = self.noise_floor
        if r < f:
            f += self.fall_rate * (r - f)
        else:
            f += (self.rise_rate_speech if speech else self.rise_rate) * (r - f)
        self.noise_floor = f
        return speech

    def frames(self, audio: np.ndarray) -> list[bool]:
        """Classify every full frame of `audio` (stateful: updates the noise floor)."""
        n = self.frame_len
        return [self.is_speech(audio[i : i + n]) for i in range(0, audio.size - n + 1, n)]


class Segmenter:
    """Streaming utterance segmenter on top of an :class:`EnergyVAD`.

    An utterance starts at the first speech frame (plus `pre_roll_ms` of audio before it) and
    ends after `silence_ms` of continuous non-speech, keeping `tail_ms` after the last speech
    frame. Utterances with less than `min_speech_ms` of speech frames (clicks, bumps) are
    dropped. An utterance reaching `max_len_s` is emitted as is.
    """

    def __init__(
        self,
        vad: EnergyVAD,
        silence_ms: int = 900,
        min_speech_ms: int = 250,
        pre_roll_ms: int = PRE_ROLL_MS,
        tail_ms: int = 200,
        max_len_s: float = 30.0,
    ) -> None:
        self.vad = vad
        fm = vad.frame_ms
        self.frame_len = vad.frame_len
        self.silence_frames = max(1, int(np.ceil(silence_ms / fm)))
        self.min_speech_frames = max(1, int(np.ceil(min_speech_ms / fm)))
        self.tail_frames = max(0, int(round(tail_ms / fm)))
        self.max_frames = max(1, int(max_len_s * 1000 / fm))
        self._preroll: deque[np.ndarray] = deque(maxlen=max(0, int(round(pre_roll_ms / fm))) or None)
        self._preroll_n = max(0, int(round(pre_roll_ms / fm)))
        self._pending = np.zeros(0, dtype=np.float32)
        self._reset_active()

    def _reset_active(self) -> None:
        self.active = False
        self._frames: list[np.ndarray] = []
        self._speech = 0
        self._silence_run = 0
        self._last_speech = -1

    def push(self, audio: np.ndarray) -> list[np.ndarray]:
        out: list[np.ndarray] = []
        a = np.asarray(audio, dtype=np.float32).reshape(-1)
        buf = np.concatenate([self._pending, a]) if self._pending.size else a
        n = self.frame_len
        i = 0
        while i + n <= buf.size:
            self._frame(buf[i : i + n], out)
            i += n
        self._pending = buf[i:].copy()
        return out

    def flush(self) -> list[np.ndarray]:
        out: list[np.ndarray] = []
        if self.active:
            if self._pending.size:
                self._frames.append(self._pending)
            self._finish(out)
        self._pending = np.zeros(0, dtype=np.float32)
        return out

    def _frame(self, frame: np.ndarray, out: list[np.ndarray]) -> None:
        speech = self.vad.is_speech(frame)
        if not self.active:
            if speech:
                self.active = True
                self._frames = list(self._preroll) + [frame]
                self._preroll.clear()
                self._speech = 1
                self._silence_run = 0
                self._last_speech = len(self._frames) - 1
            elif self._preroll_n:
                self._preroll.append(frame)
            return
        self._frames.append(frame)
        if speech:
            self._speech += 1
            self._silence_run = 0
            self._last_speech = len(self._frames) - 1
        else:
            self._silence_run += 1
        if self._silence_run >= self.silence_frames or len(self._frames) >= self.max_frames:
            self._finish(out)

    def _finish(self, out: list[np.ndarray]) -> None:
        frames = self._frames
        if self._speech >= self.min_speech_frames and frames:
            end = min(len(frames), self._last_speech + 1 + self.tail_frames)
            out.append(np.concatenate(frames[:end]).astype(np.float32, copy=False))
        trailing = frames[-self._preroll_n :] if self._preroll_n else []
        self._reset_active()
        self._preroll.clear()
        for f in trailing:
            self._preroll.append(f)


def segment(
    audio: np.ndarray,
    sr: int = SAMPLE_RATE,
    vad: EnergyVAD | None = None,
    *,
    silence_ms: int = 900,
    min_speech_ms: int = 250,
    pre_roll_ms: int = PRE_ROLL_MS,
    max_len_s: float = 30.0,
) -> list[np.ndarray]:
    """Split a recording into speech segments (float32 mono). Pure function of its inputs.

    Audio at another sample rate is resampled to 16 kHz first; segments are 16 kHz.
    """
    a = to_float32_mono(audio)
    if sr != SAMPLE_RATE:
        a = resample(a, sr, SAMPLE_RATE)
    v = vad if vad is not None else EnergyVAD(sample_rate=SAMPLE_RATE)
    seg = Segmenter(v, silence_ms=silence_ms, min_speech_ms=min_speech_ms, pre_roll_ms=pre_roll_ms,
                    max_len_s=max_len_s)
    return seg.push(a) + seg.flush()


# ---------------------------------------------------------------------------
# ring buffer
# ---------------------------------------------------------------------------
class RingBuffer:
    """Fixed-capacity float32 sample ring buffer."""

    def __init__(self, capacity: int) -> None:
        self.capacity = int(capacity)
        self._buf = np.zeros(self.capacity, dtype=np.float32)
        self._pos = 0
        self._filled = 0

    def __len__(self) -> int:
        return self._filled

    def write(self, chunk: np.ndarray) -> None:
        c = np.asarray(chunk, dtype=np.float32).reshape(-1)
        if c.size >= self.capacity:
            self._buf[:] = c[-self.capacity :]
            self._pos = 0
            self._filled = self.capacity
            return
        end = self._pos + c.size
        if end <= self.capacity:
            self._buf[self._pos : end] = c
        else:
            k = self.capacity - self._pos
            self._buf[self._pos :] = c[:k]
            self._buf[: c.size - k] = c[k:]
        self._pos = end % self.capacity
        self._filled = min(self.capacity, self._filled + c.size)

    def last(self, n: int | None = None) -> np.ndarray:
        n = self._filled if n is None else max(0, min(int(n), self._filled))
        if n == 0:
            return np.zeros(0, dtype=np.float32)
        start = (self._pos - n) % self.capacity
        if start + n <= self.capacity:
            return self._buf[start : start + n].copy()
        return np.concatenate([self._buf[start:], self._buf[: (start + n) - self.capacity]])

    def clear(self) -> None:
        self._pos = 0
        self._filled = 0


# ---------------------------------------------------------------------------
# microphone
# ---------------------------------------------------------------------------
class MicInput:
    """sounddevice microphone at 16 kHz mono float32.

    The stream stays open once started so a short pre-roll is always available (the first
    syllable said while pressing the hotkey is not lost). PortAudio calls the callback on its
    own thread; chunks are handed to the event loop with ``loop.call_soon_threadsafe``.
    """

    def __init__(self, cfg: Any = None, *, sd_module: Any = None, vad: EnergyVAD | None = None,
                 blocksize: int | None = None) -> None:
        audio_cfg = getattr(cfg, "audio", cfg)
        self.device = getattr(audio_cfg, "input_device", None)
        self.max_utterance_s = float(getattr(audio_cfg, "max_utterance_s", 30.0))
        self.silence_ms = int(getattr(audio_cfg, "silence_ms", 900))
        threshold = float(getattr(audio_cfg, "vad_threshold", 0.015))
        self.sample_rate = SAMPLE_RATE
        self.blocksize = blocksize or int(SAMPLE_RATE * FRAME_MS / 1000)
        self.vad = vad or EnergyVAD(threshold=threshold, sample_rate=SAMPLE_RATE)
        self._sd = sd_module
        self._stream: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ring = RingBuffer(SAMPLE_RATE * 2)
        self._subscribers: list[asyncio.Queue[np.ndarray]] = []
        self.overflows = 0
        #: set from PortAudio's thread when the stream stops by itself (see ``_on_finished``)
        self._died = False
        self._closing = False
        self.restarts = 0

    # -- stream lifecycle -------------------------------------------------
    @property
    def running(self) -> bool:
        return self._stream is not None

    async def start(self) -> None:
        if self._stream is not None:
            return
        if self._sd is None:
            import sounddevice as sd  # optional dependency, imported only here

            self._sd = sd
        self._loop = asyncio.get_running_loop()
        kw = dict(samplerate=self.sample_rate, channels=1, dtype="float32", blocksize=self.blocksize,
                  device=self.device, callback=self._callback)
        try:
            stream = self._sd.InputStream(finished_callback=self._on_finished, **kw)
        except TypeError:  # a stand-in without finished_callback
            stream = self._sd.InputStream(**kw)
        self._died = False
        stream.start()
        self._stream = stream

    def _on_finished(self) -> None:
        # PortAudio thread. CoreAudio can stop an input stream by itself: macOS stops it when the
        # device is reconfigured under it ("AUHAL -10863: cannot do in current context" when
        # another stream opens on the same device), after which it delivers nothing at all.
        if not self._closing:
            self._died = True

    @property
    def stream_dead(self) -> bool:
        st = self._stream
        return st is not None and (self._died or getattr(st, "active", True) is False)

    async def ensure_alive(self, force: bool = False) -> bool:
        """Reopen a stream that stopped by itself (or, with ``force``, one that is open but
        delivers nothing). True when it was reopened."""
        if self._stream is None or not (force or self.stream_dead):
            return False
        log.warning("The microphone stream (%s) stopped by itself (the device was reconfigured); "
                    "reopening it.", self.device or "default input")
        old, self._stream = self._stream, None
        self._closing = True
        try:
            with contextlib.suppress(Exception):
                old.stop()
            with contextlib.suppress(Exception):
                old.close()
        finally:
            self._closing = False
        self.restarts += 1
        await self.start()
        return True

    async def aclose(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            self._closing = True
            try:
                stream.stop()
            finally:
                stream.close()
                self._closing = False

    def _callback(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:
        # PortAudio thread: copy and hand off, nothing else.
        if status:
            self.overflows += 1
        chunk = np.array(indata, dtype=np.float32, copy=True).reshape(-1) if np.ndim(indata) == 1 \
            else np.array(indata[:, 0], dtype=np.float32, copy=True)
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._on_chunk, chunk)
        except RuntimeError:  # loop closed during shutdown
            pass

    def _on_chunk(self, chunk: np.ndarray) -> None:
        self._ring.write(chunk)
        for q in list(self._subscribers):
            if q.full():  # a slow consumer loses its oldest audio, memory stays bounded
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(chunk)

    def subscribe(self) -> asyncio.Queue[np.ndarray]:
        q: asyncio.Queue[np.ndarray] = asyncio.Queue(maxsize=SUBSCRIBER_QUEUE_MAX)
        self._subscribers.append(q)
        return q

    def discard_buffered(self) -> None:
        """Forget the pre-roll ring (e.g. audio captured while our own TTS was playing)."""
        self._ring.clear()

    def unsubscribe(self, q: asyncio.Queue[np.ndarray]) -> None:
        if q in self._subscribers:
            self._subscribers.remove(q)

    async def chunks(self) -> AsyncIterator[np.ndarray]:
        """Live chunks for consumers such as the wake word detector."""
        await self.start()
        q = self.subscribe()
        try:
            while True:
                yield await q.get()
        finally:
            self.unsubscribe(q)

    def pre_roll(self, ms: int = PRE_ROLL_MS) -> np.ndarray:
        return self._ring.last(int(self.sample_rate * ms / 1000))

    # -- recording ---------------------------------------------------------
    async def record_until_released(self, released: asyncio.Event) -> np.ndarray:
        """Push-to-talk: pre-roll + everything until `released` is set (capped at max length).
        A stream that stops by itself meanwhile is reopened (``ensure_alive``)."""
        await self.ensure_alive()
        await self.start()
        q = self.subscribe()
        parts = [self.pre_roll(PRE_ROLL_MS)]
        total = parts[0].size
        cap = int(self.max_utterance_s * self.sample_rate)
        try:
            while not released.is_set() and total < cap:
                get = asyncio.ensure_future(q.get())
                rel = asyncio.ensure_future(released.wait())
                try:
                    done, _ = await asyncio.wait({get, rel}, timeout=STREAM_CHECK_S,
                                                 return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for t in (get, rel):
                        if not t.done():
                            t.cancel()
                if not done:
                    await self.ensure_alive()
                    continue
                if get in done and not get.cancelled():
                    chunk = get.result()
                    parts.append(chunk)
                    total += chunk.size
            # let in-flight callbacks land, then drain
            await asyncio.sleep(0)
            while not q.empty() and total < cap:
                chunk = q.get_nowait()
                parts.append(chunk)
                total += chunk.size
        finally:
            self.unsubscribe(q)
        audio = (np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32))[:cap]
        self._warn_if_silent(audio)
        return audio

    def _warn_if_silent(self, audio: np.ndarray) -> None:
        if is_digital_silence(audio):
            log.warning("The microphone (%s) recorded pure digital silence: Microphone permission is denied "
                        "for the app that launched voice-agent (macOS, `voice-agent doctor`), or the input is a "
                        "device nothing plays into (audio.input_device).", self.device or "default input")

    async def record_utterance(self, timeout_s: float = 10.0, *, pre_roll: bool = True) -> np.ndarray:
        """Hands-free: wait up to `timeout_s` for speech to start, return it once trailing
        silence is heard. Returns an empty array when nobody spoke.

        Bounded in every case: once speech starts, the utterance ends at `max_utterance_s`
        (plus a second of slack), and a stream that stops delivering chunks for `STALL_S`
        raises MicStalled. ``pre_roll=False`` skips the buffered audio from before the call
        (use it right after our own speech, so the agent never hears itself)."""
        await self.ensure_alive()
        await self.start()
        q = self.subscribe()
        seg = Segmenter(self.vad, silence_ms=self.silence_ms, max_len_s=self.max_utterance_s)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        speech_deadline: float | None = None
        try:
            found = seg.push(self.pre_roll(PRE_ROLL_MS)) if pre_roll else []
            while not found:
                now = loop.time()
                if seg.active:
                    if speech_deadline is None:
                        speech_deadline = now + self.max_utterance_s + 1.0
                    if now >= speech_deadline:
                        flushed = seg.flush()
                        return flushed[0] if flushed else np.zeros(0, dtype=np.float32)
                    remaining = min(STALL_S, speech_deadline - now)
                else:
                    remaining = deadline - now
                    if remaining <= 0:
                        return np.zeros(0, dtype=np.float32)
                try:
                    chunk = await asyncio.wait_for(q.get(), remaining)
                except TimeoutError:
                    if seg.active and loop.time() < (speech_deadline or 0):
                        raise MicStalled(f"no audio from the microphone for {STALL_S:g} s") from None
                    continue
                found = seg.push(chunk)
            return found[0]
        finally:
            self.unsubscribe(q)
