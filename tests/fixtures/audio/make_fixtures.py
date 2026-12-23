"""Generate the synthetic audio fixtures used by tests/test_audio_*.py (deterministic).

Run: python3 tests/fixtures/audio/make_fixtures.py
"""
from __future__ import annotations

import io
import wave
from pathlib import Path

import numpy as np

SR = 16000
HERE = Path(__file__).resolve().parent


def noise(seconds: float, level: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return (rng.standard_normal(int(SR * seconds)) * level).astype(np.float32)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(SR * seconds), dtype=np.float32)


def speechlike(seconds: float, level: float = 0.1, seed: int = 0, f0: float = 140.0) -> np.ndarray:
    """Harmonic tone with a syllable-rate (~5 Hz) envelope and short consonant-like dips."""
    rng = np.random.default_rng(seed)
    n = int(SR * seconds)
    t = np.arange(n) / SR
    vibrato = 1.0 + 0.03 * np.sin(2 * np.pi * 3.0 * t)
    phase = 2 * np.pi * f0 * np.cumsum(vibrato) / SR
    voiced = sum((0.7 ** k) * np.sin((k + 1) * phase) for k in range(12))
    syll = 0.2  # seconds per syllable
    pos = (t % syll) / syll
    env = 0.25 + 0.75 * np.sin(np.pi * pos) ** 2           # never fully silent inside a word
    fric = rng.standard_normal(n) * 0.15
    sig = voiced * env + fric * (1 - env)
    # 15 ms fade in/out
    k = int(SR * 0.015)
    ramp = np.linspace(0, 1, k)
    sig[:k] *= ramp
    sig[-k:] *= ramp[::-1]
    sig = sig / np.sqrt(np.mean(sig ** 2)) * level
    return sig.astype(np.float32)


def click(ms: float = 60, level: float = 0.5) -> np.ndarray:
    n = int(SR * ms / 1000)
    return (np.hanning(n) * level * np.sign(np.sin(np.arange(n)))).astype(np.float32)


def mix(*parts: np.ndarray) -> np.ndarray:
    return np.concatenate(parts).astype(np.float32)


def bed(audio: np.ndarray, level: float, seed: int) -> np.ndarray:
    return (audio + noise(audio.size / SR, level, seed)).astype(np.float32)


def fixtures() -> dict[str, tuple[np.ndarray, int]]:
    """name -> (audio, expected number of speech segments)."""
    return {
        "silence_2s.wav": (silence(2.0), 0),
        "noise_low_3s.wav": (noise(3.0, 0.003, 1), 0),
        "speech_one.wav": (bed(mix(silence(0.6), speechlike(1.2, 0.1, 2), silence(1.2)), 0.002, 3), 1),
        "speech_two.wav": (bed(mix(silence(0.5), speechlike(1.0, 0.1, 4), silence(1.5),
                                   speechlike(0.8, 0.08, 5, f0=180), silence(1.2)), 0.002, 6), 2),
        "speech_short_gap.wav": (bed(mix(silence(0.5), speechlike(0.6, 0.1, 7), silence(0.4),
                                         speechlike(0.6, 0.1, 8), silence(1.2)), 0.002, 9), 1),
        "click.wav": (bed(mix(silence(1.0), click(), silence(1.5)), 0.002, 10), 0),
        "noisy_speech.wav": (bed(mix(silence(2.0), speechlike(1.0, 0.3, 11), silence(1.5)), 0.03, 12), 1),
    }


def write_wav(path: Path, audio: np.ndarray, sr: int = SR) -> None:
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    path.write_bytes(buf.getvalue())


def main(out: Path = HERE) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, (audio, _) in fixtures().items():
        p = out / name
        write_wav(p, audio)
        paths.append(p)
    return paths


if __name__ == "__main__":
    for p in main():
        print(p)
