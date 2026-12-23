"""Optional real round trip: piper speaks, faster-whisper transcribes it back.

Runs only with VA_REAL_AUDIO=1 and models on disk:
  VA_PIPER_VOICE    path to a piper .onnx voice (default /home/claude/models/piper/en_US-lessac-low.onnx)
  VA_WHISPER_MODEL  faster-whisper model dir or name (default /home/claude/models/faster-whisper-tiny.en)
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.real_audio,
    pytest.mark.skipif(os.environ.get("VA_REAL_AUDIO") != "1", reason="set VA_REAL_AUDIO=1 to run"),
]

VOICE = Path(os.environ.get("VA_PIPER_VOICE", "/home/claude/models/piper/en_US-lessac-low.onnx"))
WHISPER = os.environ.get("VA_WHISPER_MODEL", "/home/claude/models/faster-whisper-tiny.en")


async def test_piper_to_faster_whisper_round_trip():
    pytest.importorskip("faster_whisper")
    if not VOICE.is_file():
        pytest.skip(f"piper voice not found at {VOICE}")
    from voice_agent.audio.capture import resample
    from voice_agent.audio.stt import FasterWhisperSTT
    from voice_agent.audio.tts import PiperTTS

    phrase = "open safari and search for the weather"
    piper = PiperTTS(VOICE)
    samples, sr = await piper.synthesize(phrase)
    assert samples.size > sr * 0.5
    stt = FasterWhisperSTT(WHISPER, beam_size=1)
    stt.language = "en"
    text = await stt.transcribe(resample(samples, sr, 16000))
    words = re.sub(r"[^a-z ]", "", text.lower()).split()
    print("transcript:", text)
    for w in ("open", "safari", "search", "weather"):
        assert w in words, text
