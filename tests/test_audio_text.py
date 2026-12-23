"""Speech text cleaning and transcript normalization."""
from __future__ import annotations

import pytest

from voice_agent.audio.text import clean_for_speech, normalize_transcript, url_domain


@pytest.mark.parametrize(
    "src,expected",
    [
        ("**Done!** I opened _Safari_.", "Done! I opened Safari."),
        ("See [the docs](https://docs.python.org/3/library/asyncio.html) for more.", "See the docs for more."),
        ("Go to https://www.example.com/path?q=1.", "Go to example.com."),
        ("Visit www.github.com/foo/bar, then wait", "Visit github.com, then wait"),
        ("<https://news.ycombinator.com/item?id=1>", "news.ycombinator.com"),
        ("# Results\n- one\n- two\n", "Results. one. two."),
        ("1. Open Mail\n2. Click Send", "1. Open Mail. 2. Click Send."),
        ("Run `ls -la` now", "Run ls -la now"),
        ("Here:\n```python\nprint('hi')\n```\nDone.", "Here: Done."),
        ("> quoted text", "quoted text"),
        ("a   b\n\n\tc", "a b c"),
        ("| Name | Size |\n|---|---|\n| a.txt | 3 KB |", "Name, Size. a.txt, 3 KB."),
        ("![logo](http://x.com/a.png) Hello", "logo Hello"),
        ("snake_case_name stays", "snake_case_name stays"),
        ("2 * 3 * 4 = 24", "2 * 3 * 4 = 24"),
        ("", ""),
        (None, ""),
    ],
)
def test_clean_for_speech(src, expected):
    assert clean_for_speech(src) == expected


def test_clean_for_speech_truncates_at_sentence():
    text = "First sentence here. Second sentence is a bit longer. Third."
    assert clean_for_speech(text, max_chars=30) == "First sentence here."
    assert clean_for_speech(text, max_chars=45) == "First sentence here. Second sentence is a..."


def test_url_domain():
    assert url_domain("https://www.apple.com/mac/") == "apple.com"
    assert url_domain("www.bbc.co.uk") == "bbc.co.uk"


@pytest.mark.parametrize(
    "raw,level,expected",
    [
        ("  open   safari  ", 0.1, "open safari"),
        ("[BLANK_AUDIO]", None, ""),
        ("Thanks for watching!", 0.1, ""),
        ("Thank you for watching.", None, ""),
        ("Subtitles by the Amara.org community", 0.1, ""),
        ("(music)", 0.1, ""),
        ("♪ ♪", 0.1, ""),
        ("Thank you.", 0.001, ""),
        ("you", 0.001, ""),
        ("Thank you.", 0.1, "Thank you."),     # real speech: keep
        ("you", None, "you"),                  # unknown level: keep ambiguous words
        ("Yes.", 0.001, "Yes."),               # a confirmation is never dropped
        ("[Music] open mail", 0.1, "open mail"),
        ("you you you you", 0.001, ""),
        ("open notes , please", 0.1, "open notes, please"),
        ("", 0.1, ""),
        (None, 0.1, ""),
    ],
)
def test_normalize_transcript(raw, level, expected):
    assert normalize_transcript(raw, audio_level=level) == expected
