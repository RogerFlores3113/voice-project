"""Speech to text backends. All local: nothing leaves the machine.

Optional libraries (faster_whisper, mlx_whisper) are imported lazily on first use.
Every backend has an ``async warmup()`` that the runtime runs in the background at startup, so
the first push-to-talk does not pay for a model download or load.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import threading
from typing import Any
from urllib.parse import urlparse

import numpy as np

from voice_agent.audio.base import SAMPLE_RATE
from voice_agent.audio.capture import resample, speech_level, to_float32_mono, wav_bytes
from voice_agent.audio.text import normalize_transcript

log = logging.getLogger(__name__)

#: Below this level the input is digital silence and inference is skipped.
SKIP_LEVEL = 1e-4
MIN_SAMPLES = SAMPLE_RATE // 10  # 100 ms


def is_loopback_url(url: str) -> bool:
    """True only for http(s) URLs whose host is localhost or a loopback IP."""
    try:
        p = urlparse(url)
    except ValueError:
        return False
    if p.scheme not in ("http", "https"):
        return False
    host = (p.hostname or "").strip("[]").lower()
    if host in ("localhost", "localhost.localdomain"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def language_for(model: str) -> str | None:
    """English-only whisper models ('small.en', 'distil-small.en', '.../whisper-base.en-mlx')."""
    name = model.rstrip("/").rsplit("/", 1)[-1].lower()
    for suffix in ("-mlx", "-int8", "-q4", "-q8", "-ct2"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
    return "en" if name.endswith(".en") else None


def prepare(audio: np.ndarray, sample_rate: int) -> np.ndarray:
    a = to_float32_mono(audio)
    if sample_rate != SAMPLE_RATE:
        a = resample(a, sample_rate, SAMPLE_RATE)
    return np.ascontiguousarray(a, dtype=np.float32)


class _WhisperBase:
    name = "whisper"

    async def transcribe(self, audio: np.ndarray, sample_rate: int = SAMPLE_RATE) -> str:
        a = prepare(audio, sample_rate)
        level = speech_level(a)
        if a.size < MIN_SAMPLES or level < SKIP_LEVEL:
            return ""
        raw = await self._infer(a)
        return normalize_transcript(raw, audio_level=level)

    async def _infer(self, audio: np.ndarray) -> str:  # pragma: no cover - abstract
        raise NotImplementedError

    async def warmup(self) -> None:
        """Load (and download, the first time) the model now. Raises on failure."""
        raise NotImplementedError  # pragma: no cover - every backend overrides it


class FasterWhisperSTT(_WhisperBase):
    """faster-whisper (CTranslate2). Model loaded lazily, once, on first transcription."""

    name = "faster_whisper"

    def __init__(self, model: str = "small.en", device: str = "cpu", compute_type: str | None = None,
                 beam_size: int = 2, download_root: str | None = None, cpu_threads: int = 0) -> None:
        self.model_name = model
        self.device = device
        self.compute_type = compute_type or ("int8" if device == "cpu" else "default")
        self.beam_size = beam_size
        self.download_root = download_root
        self.cpu_threads = cpu_threads
        self.language = language_for(model)
        self._model: Any = None
        self._lock = threading.Lock()

    def _load(self) -> Any:
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                log.info("loading faster-whisper model %s (%s, %s)", self.model_name, self.device,
                         self.compute_type)
                try:
                    self._model = WhisperModel(self.model_name, device=self.device,
                                               compute_type=self.compute_type,
                                               download_root=self.download_root,
                                               cpu_threads=self.cpu_threads)
                except Exception as e:
                    if self.device != "cuda" or not _is_cuda_error(e):
                        raise
                    self._fall_back_to_cpu(e)
                    self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8",
                                               download_root=self.download_root,
                                               cpu_threads=self.cpu_threads)
            return self._model

    def _fall_back_to_cpu(self, error: BaseException) -> None:
        log.warning("faster-whisper could not use the GPU (%s); using the CPU (int8) instead. "
                    "On Windows install the CUDA 12 cuBLAS and cuDNN 9 libraries "
                    "(pip install nvidia-cublas-cu12 nvidia-cudnn-cu12) to use the GPU.",
                    str(error)[:200])
        self.device, self.compute_type = "cpu", "int8"

    def _run(self, audio: np.ndarray) -> str:
        try:
            return self._transcribe_once(audio)
        except Exception as e:  # a CUDA library that only loads at the first inference
            if self.device != "cuda" or not _is_cuda_error(e):
                raise
            with self._lock:
                self._fall_back_to_cpu(e)
                self._model = None
            return self._transcribe_once(audio)

    def _transcribe_once(self, audio: np.ndarray) -> str:
        model = self._load()
        segments, _info = model.transcribe(
            audio,
            beam_size=self.beam_size,
            language=self.language,
            vad_filter=True,
            condition_on_previous_text=False,
        )
        return " ".join(s.text.strip() for s in segments)

    async def _infer(self, audio: np.ndarray) -> str:
        return await asyncio.to_thread(self._run, audio)

    async def warmup(self) -> None:
        await asyncio.to_thread(self._load)


def mlx_repo_for(model: str) -> str:
    if "/" in model:
        return model
    if model.startswith("large-v3-turbo") or model == "turbo":
        return "mlx-community/whisper-large-v3-turbo"
    return f"mlx-community/whisper-{model}-mlx"


class MlxWhisperSTT(_WhisperBase):
    """mlx-whisper on Apple Silicon."""

    name = "mlx_whisper"

    def __init__(self, model: str = "small.en") -> None:
        self.model_name = model
        self.repo = mlx_repo_for(model)
        self.language = language_for(model)
        self._lock = threading.Lock()  # mlx is not reentrant across threads

    def _run(self, audio: np.ndarray) -> str:
        import mlx_whisper

        with self._lock:
            out = mlx_whisper.transcribe(audio, path_or_hf_repo=self.repo, language=self.language,
                                         condition_on_previous_text=False)
        return str(out.get("text", "")) if isinstance(out, dict) else str(out)

    async def _infer(self, audio: np.ndarray) -> str:
        return await asyncio.to_thread(self._run, audio)

    async def warmup(self) -> None:
        """One inference on a second of silence: mlx_whisper downloads the weights the first
        time and keeps the loaded model in its own cache, which transcribe() then reuses."""
        await asyncio.to_thread(self._run, np.zeros(SAMPLE_RATE, dtype=np.float32))


class WhisperCppSTT(_WhisperBase):
    """whisper.cpp's HTTP server (examples/server) on this machine: POST WAV to /inference."""

    name = "whispercpp"

    def __init__(self, url: str = "http://127.0.0.1:8178", timeout_s: float = 60.0,
                 transport: Any = None) -> None:
        if not is_loopback_url(url):
            raise ValueError(
                f"whispercpp_url {url!r} is not a loopback address. Audio must not leave this "
                "machine; run the whisper.cpp server on 127.0.0.1."
            )
        self.url = url.rstrip("/")
        self.timeout_s = timeout_s
        self._transport = transport  # tests inject httpx.MockTransport

    async def _infer(self, audio: np.ndarray) -> str:
        import httpx

        files = {"file": ("audio.wav", wav_bytes(audio, SAMPLE_RATE), "audio/wav")}
        data = {"response_format": "json", "temperature": "0.0"}
        async with httpx.AsyncClient(timeout=self.timeout_s, transport=self._transport,
                                     follow_redirects=False, trust_env=False) as client:
            r = await client.post(f"{self.url}/inference", files=files, data=data)
            r.raise_for_status()
            try:
                body = r.json()
            except ValueError:
                return r.text
        if isinstance(body, dict):
            if "error" in body and "text" not in body:
                raise RuntimeError(f"whisper.cpp server error: {body['error']}")
            return str(body.get("text", ""))
        return str(body)

    async def warmup(self) -> None:
        """Half a second of silence through the server: checks it is up and loads its model."""
        await self._infer(np.zeros(SAMPLE_RATE // 2, dtype=np.float32))


def whispercpp_alive(url: str, timeout_s: float = 0.5) -> bool:
    """Does a local whisper.cpp server answer at `url`? Never probes non-loopback hosts."""
    if not is_loopback_url(url):
        return False
    try:
        import httpx

        httpx.get(url, timeout=timeout_s, trust_env=False)
        return True
    except Exception:
        return False


class PocketSphinxSTT(_WhisperBase):
    """CMU PocketSphinx with its bundled US English model: fully offline, no download, small and
    fast, but much less accurate than whisper (a general n-gram language model; short commands
    starting with an unusual word are often misheard). It is the fallback when no whisper
    backend or model is available, and the speech-to-text the Linux proof harness uses where
    model downloads are blocked."""

    name = "pocketsphinx"
    #: Shown once when "auto" had to fall back to this backend.
    FALLBACK_NOTICE = ("Speech to text is using PocketSphinx (offline, lower accuracy) because no whisper "
                       "model is available. Install faster-whisper and let it download its model for "
                       "better recognition.")

    def __init__(self, hmm: str | None = None, lm: str | None = None, dict_path: str | None = None) -> None:
        self.hmm, self.lm, self.dict_path = hmm, lm, dict_path
        self._decoder: Any = None
        self._lock = threading.Lock()

    def _load(self) -> Any:
        with self._lock:
            if self._decoder is None:
                from pocketsphinx import Decoder

                kwargs: dict[str, Any] = {"samprate": SAMPLE_RATE, "loglevel": "FATAL"}
                for key, value in (("hmm", self.hmm), ("lm", self.lm), ("dict", self.dict_path)):
                    if value:
                        kwargs[key] = value
                self._decoder = Decoder(**kwargs)
            return self._decoder

    def _run(self, audio: np.ndarray) -> str:
        pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
        decoder = self._load()
        with self._lock:  # one utterance at a time per decoder
            decoder.start_utt()
            decoder.process_raw(pcm, full_utt=True)
            decoder.end_utt()
            hyp = decoder.hyp()
        return hyp.hypstr if hyp is not None else ""

    async def _infer(self, audio: np.ndarray) -> str:
        return await asyncio.to_thread(self._run, audio)

    async def warmup(self) -> None:
        await asyncio.to_thread(self._load)


class FallbackSTT:
    """``stt = "auto"``: a whisper backend first; when it can't load its model (not installed,
    download blocked, offline first run) switch to ``fallback()`` (PocketSphinx) and say so once
    through ``on_notice``. Transcription never raises for a model that failed to load."""

    def __init__(self, primary: Any, fallback: Any, on_notice: Any = None) -> None:
        self.primary = primary
        self._make_fallback = fallback
        self.on_notice = on_notice
        self.active: Any = primary
        self.fell_back = False
        self.reason = ""

    @property
    def name(self) -> str:
        return str(getattr(self.active, "name", "stt"))

    def _switch(self, e: BaseException) -> None:
        if self.fell_back:
            return
        self.reason = f"{type(e).__name__}: {e}"
        log.warning("%s could not load (%s); falling back to PocketSphinx", getattr(self.primary, "name", "stt"),
                    self.reason)
        self.active = self._make_fallback()
        self.fell_back = True
        if self.on_notice is not None:
            try:
                self.on_notice(PocketSphinxSTT.FALLBACK_NOTICE)
            except Exception:  # pragma: no cover - a broken notice sink must not break speech
                log.debug("fallback notice failed", exc_info=True)

    async def warmup(self) -> None:
        if not self.fell_back:
            try:
                await self.primary.warmup()
                return
            except Exception as e:
                self._switch(e)
        await self.active.warmup()

    async def transcribe(self, audio: np.ndarray, sample_rate: int = SAMPLE_RATE) -> str:
        if not self.fell_back:
            try:
                return await self.primary.transcribe(audio, sample_rate)
            except Exception as e:
                self._switch(e)
        return await self.active.transcribe(audio, sample_rate)


# ---- faster-whisper device choice (CUDA float16 on an NVIDIA GPU, else CPU int8) ----------------

#: DLLs faster-whisper's CTranslate2 (4.5+) needs for CUDA on Windows: cuBLAS 12 and cuDNN 9.
WIN_CUDA_DLLS = ("cublas64_12.dll", "cudnn64_9.dll")
LINUX_CUDA_LIBS = ("libcublas.so.12", "libcudnn.so.9")
_CUDA_WORDS = ("cuda", "cublas", "cudnn", "cufft", "nvrtc", "gpu")


def _is_cuda_error(e: BaseException) -> bool:
    msg = f"{type(e).__name__}: {e}".lower()
    return any(w in msg for w in _CUDA_WORDS)


def cuda_device_count() -> int:
    """CUDA devices CTranslate2 can see (0 when ctranslate2 or a driver is missing)."""
    try:
        import ctranslate2  # noqa: PLC0415

        return int(ctranslate2.get_cuda_device_count())
    except Exception:
        return 0


def register_nvidia_dll_dirs(platform: str | None = None) -> list[str]:
    """Windows: add the DLL folders of the pip ``nvidia-*-cu12`` packages (``site-packages/nvidia/
    <lib>/bin``) to the DLL search path, so CTranslate2 finds cuBLAS and cuDNN installed with pip.
    Returns the folders added."""
    import os  # noqa: PLC0415
    import sys  # noqa: PLC0415

    if not (platform or sys.platform).startswith("win") or not hasattr(os, "add_dll_directory"):
        return []
    added: list[str] = []
    import site  # noqa: PLC0415

    roots = list(dict.fromkeys([*getattr(site, "getsitepackages", lambda: [])(), site.getusersitepackages()]))
    for root in roots:
        base = os.path.join(root, "nvidia")
        if not os.path.isdir(base):
            continue
        for lib in sorted(os.listdir(base)):
            d = os.path.join(base, lib, "bin")
            if os.path.isdir(d):
                try:
                    os.add_dll_directory(d)
                    os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
                    added.append(d)
                except OSError:
                    continue
    return added


def cuda_libs_loadable(platform: str | None = None, loader: Any = None) -> tuple[bool, list[str]]:
    """Can the CUDA math libraries be loaded? (ok, missing names). A missing cuDNN otherwise
    aborts the whole process at the first transcription on Windows, so it is checked up front."""
    import ctypes  # noqa: PLC0415
    import sys  # noqa: PLC0415

    plat = platform or sys.platform
    names = WIN_CUDA_DLLS if plat.startswith("win") else LINUX_CUDA_LIBS
    load = loader or (getattr(ctypes, "WinDLL", None) if plat.startswith("win") else ctypes.CDLL)
    if load is None:
        return False, list(names)
    if plat.startswith("win") and loader is None:
        register_nvidia_dll_dirs(plat)
    missing = []
    for name in names:
        try:
            load(name)
        except OSError:
            missing.append(name)
    return not missing, missing


def pick_whisper_device(pref: str = "auto", platform: str | None = None,
                        count: Any = None, libs: Any = None) -> tuple[str, str, str]:
    """(device, compute_type, why) for faster-whisper. "auto": CUDA with float16 when a CUDA GPU
    is visible and its libraries load (a recent NVIDIA GPU runs small.en in well under a second), else the
    CPU with int8. "cuda" is honoured even without the checks (errors fall back at load time)."""
    import sys  # noqa: PLC0415

    plat = platform or sys.platform
    if pref == "cpu":
        return "cpu", "int8", "audio.stt_device = cpu"
    if pref == "cuda":
        return "cuda", "float16", "audio.stt_device = cuda"
    if plat == "darwin":
        return "cpu", "int8", "macOS has no CUDA"
    n = (count or cuda_device_count)()
    if n <= 0:
        return "cpu", "int8", "no CUDA GPU visible to CTranslate2"
    ok, missing = (libs or (lambda: cuda_libs_loadable(plat)))()
    if not ok:
        return "cpu", "int8", "CUDA GPU found but these libraries are missing: " + ", ".join(missing)
    return "cuda", "float16", f"{n} CUDA GPU(s)"
