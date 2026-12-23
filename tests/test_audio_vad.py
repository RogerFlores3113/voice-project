"""VAD, segmenter, ring buffer and audio helpers (pure numpy, no microphone)."""
from __future__ import annotations

import importlib.util
import tempfile
from pathlib import Path

import numpy as np
import pytest

from voice_agent.audio.capture import (
    EnergyVAD,
    RingBuffer,
    Segmenter,
    read_wav,
    resample,
    rms,
    segment,
    speech_level,
    to_float32_mono,
    wav_bytes,
)

FIX = Path(__file__).parent / "fixtures" / "audio"
SR = 16000


def _gen():
    spec = importlib.util.spec_from_file_location("va_audio_make_fixtures", FIX / "make_fixtures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GEN = _gen()
EXPECTED = {name: n for name, (_a, n) in GEN.fixtures().items()}


# Generated WAVs live in a temp cache, not the repo: some synced folders re-encode audio files.
OUT = Path(tempfile.gettempdir()) / "voice-agent-audio-fixtures"


def load(name: str) -> np.ndarray:
    p = OUT / name
    if not p.exists():
        OUT.mkdir(parents=True, exist_ok=True)
        GEN.main(OUT)
    audio, sr = read_wav(p)
    assert sr == SR
    return audio


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_fixture_segment_counts(name):
    segs = segment(load(name), SR, EnergyVAD(threshold=0.015))
    assert len(segs) == EXPECTED[name]
    for s in segs:
        assert s.dtype == np.float32
        assert s.size / SR >= 0.25


def test_single_utterance_has_preroll_and_tail():
    (seg,) = segment(load("speech_one.wav"), SR)
    # 1.2 s of speech + 300 ms pre-roll + ~200 ms tail
    assert 1.5 <= seg.size / SR <= 1.9


def test_two_utterances_durations():
    a, b = segment(load("speech_two.wav"), SR)
    assert 1.2 <= a.size / SR <= 1.7
    assert 1.0 <= b.size / SR <= 1.5


def test_short_gap_is_one_utterance_but_long_silence_splits():
    audio = load("speech_short_gap.wav")
    assert len(segment(audio, SR)) == 1
    # with a tiny silence window the 400 ms gap ends the utterance
    assert len(segment(audio, SR, silence_ms=300)) == 2


def test_click_is_not_speech_but_lower_min_speech_keeps_it():
    audio = load("click.wav")
    assert segment(audio, SR) == []
    assert len(segment(audio, SR, min_speech_ms=30)) == 1


def test_adaptive_noise_floor_raises_threshold():
    vad = EnergyVAD(threshold=0.015)
    noisy = GEN.noise(2.0, 0.03, 99)
    flags = vad.frames(noisy)
    assert not any(flags)  # 0.03 noise is above the static threshold but adapts away
    assert vad.effective_threshold > 0.06
    loud = GEN.speechlike(0.6, 0.3, 1)
    assert sum(vad.frames(loud)) > 5


def test_static_threshold_respected_in_quiet():
    vad = EnergyVAD(threshold=0.05)
    assert segment(GEN.speechlike(1.0, 0.03, 1), SR, vad) == []
    vad2 = EnergyVAD(threshold=0.01)
    assert len(segment(np.concatenate([GEN.silence(0.3), GEN.speechlike(1.0, 0.03, 1), GEN.silence(1.2)]),
                       SR, vad2)) == 1


def test_max_length_splits_long_speech():
    long = np.concatenate([GEN.silence(0.3), GEN.speechlike(5.0, 0.1, 3), GEN.silence(1.2)])
    segs = segment(long, SR, max_len_s=2.0)
    assert len(segs) >= 2
    assert all(s.size / SR <= 2.0 + 1e-6 for s in segs)


def test_streaming_matches_batch():
    audio = load("speech_two.wav")
    batch = segment(audio, SR)
    seg = Segmenter(EnergyVAD())
    rng = np.random.default_rng(0)
    out, i = [], 0
    while i < audio.size:
        n = int(rng.integers(1, 2000))
        out += seg.push(audio[i : i + n])
        i += n
    out += seg.flush()
    assert len(out) == len(batch)
    for a, b in zip(out, batch):
        np.testing.assert_allclose(a, b)


def test_flush_emits_unfinished_utterance():
    audio = np.concatenate([GEN.silence(0.3), GEN.speechlike(1.0, 0.1, 5)])  # no trailing silence
    seg = Segmenter(EnergyVAD())
    assert seg.push(audio) == []
    assert seg.active
    (u,) = seg.flush()
    assert u.size / SR >= 1.0


def test_resampled_input():
    audio = load("speech_one.wav")
    up = resample(audio, SR, 48000)
    assert abs(up.size - audio.size * 3) <= 1
    segs = segment(up, 48000)
    assert len(segs) == 1 and 1.4 <= segs[0].size / SR <= 2.0


def test_empty_audio():
    assert segment(np.zeros(0, dtype=np.float32), SR) == []
    assert rms(np.zeros(0)) == 0.0
    assert speech_level(np.zeros(0)) == 0.0


def test_speech_level_distinguishes_silence():
    assert speech_level(load("silence_2s.wav")) < 1e-4
    assert speech_level(load("noise_low_3s.wav")) < 0.005
    assert speech_level(load("speech_one.wav")) > 0.05


def test_ring_buffer_wraparound():
    rb = RingBuffer(10)
    assert rb.last(5).size == 0
    rb.write(np.arange(4, dtype=np.float32))
    np.testing.assert_array_equal(rb.last(), [0, 1, 2, 3])
    rb.write(np.arange(4, 12, dtype=np.float32))
    assert len(rb) == 10
    np.testing.assert_array_equal(rb.last(), np.arange(2, 12))
    np.testing.assert_array_equal(rb.last(3), [9, 10, 11])
    rb.write(np.arange(100, 125, dtype=np.float32))  # bigger than capacity
    np.testing.assert_array_equal(rb.last(), np.arange(115, 125))
    rb.clear()
    assert len(rb) == 0


def test_wav_roundtrip_and_conversions():
    a = GEN.speechlike(0.5, 0.2, 1)
    b, sr = read_wav(wav_bytes(a, SR))
    assert sr == SR and b.size == a.size
    np.testing.assert_allclose(a, b, atol=1e-4)
    i16 = (a * 32767).astype(np.int16)
    np.testing.assert_allclose(to_float32_mono(i16), a, atol=1e-4)
    stereo = np.stack([a, a], axis=1)
    np.testing.assert_allclose(to_float32_mono(stereo), a, atol=1e-6)
    assert to_float32_mono(np.array([2.0, -3.0])).tolist() == [1.0, -1.0]
