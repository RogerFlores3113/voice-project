"""Text helpers for audio: cleaning replies for speech and normalizing transcripts."""
from __future__ import annotations

import re
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# text -> speech
# ---------------------------------------------------------------------------
_TRAIL_PUNCT = ".,;:!?)]}'\""
_URL_RE = re.compile(r"(?:\bhttps?://|\bwww\.)[^\s<>()\[\]{}\"'`]+", re.IGNORECASE)


def url_domain(url: str) -> str:
    """'https://www.example.com/a?b' -> 'example.com'."""
    u = url if "://" in url else "http://" + url
    host = (urlparse(u).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host or url


def _shorten_url(m: re.Match[str]) -> str:
    url = m.group(0)
    trail = ""
    while url and url[-1] in _TRAIL_PUNCT:
        trail = url[-1] + trail
        url = url[:-1]
    return url_domain(url) + trail


def clean_for_speech(text: str | None, max_chars: int | None = None) -> str:
    """Strip markdown, shorten URLs to their domain, collapse whitespace.

    Code blocks are dropped (reading code aloud helps nobody). List items and headings end
    with a period so they are spoken as separate phrases.
    """
    if not text:
        return ""
    t = text.replace("\r\n", "\n").replace("\r", "\n")
    t = re.sub(r"```.*?(```|$)", " ", t, flags=re.DOTALL)             # fenced code
    t = re.sub(r"<(https?://[^>\s]+)>", r"\1", t)                      # <autolinks>
    t = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", t)                    # images -> alt text
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)                     # [text](url) -> text
    t = re.sub(r"\[([^\]]+)\]\[[^\]]*\]", r"\1", t)                    # [text][ref]
    t = re.sub(r"</?[A-Za-z][^>]*>", " ", t)                           # html tags
    t = re.sub(r"`([^`]*)`", r"\1", t)                                 # inline code
    t = _URL_RE.sub(_shorten_url, t)

    lines: list[str] = []
    for raw in t.split("\n"):
        line = raw.strip()
        if not line:
            lines.append("")
            continue
        if re.fullmatch(r"[-*_=\s]{3,}", line) or re.fullmatch(r"\|?[\s:|-]+\|[\s:|-]*", line):
            continue                                                   # rules, table separators
        marker = False
        m = re.match(r"^#{1,6}\s+(.*)$", line)
        if m:
            line, marker = m.group(1).rstrip("#").strip(), True
        line = re.sub(r"^(>\s?)+", "", line)
        m = re.match(r"^[-*+•]\s+(\[[ xX]\]\s+)?(.*)$", line)
        if m:
            line, marker = m.group(2), True
        elif re.match(r"^\d+[.)]\s+", line):
            marker = True
        if "|" in line and line.count("|") >= 2:
            cells = [c.strip() for c in line.strip("|").split("|")]
            line, marker = ", ".join(c for c in cells if c), True
        line = re.sub(r"(\*\*|__|~~)(.+?)\1", r"\2", line)
        line = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"\1", line)
        line = re.sub(r"(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])", r"\1", line)
        line = line.strip()
        if marker and line and line[-1] not in ".!?:;,":
            line += "."
        if line:
            lines.append(line)

    t = " ".join(lines)
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"\s+([.,!?;:])", r"\1", t)
    if max_chars and len(t) > max_chars:
        cut = t[:max_chars]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        t = cut[: end + 1] if end > max_chars // 2 else cut.rsplit(" ", 1)[0] + "..."
    return t


# ---------------------------------------------------------------------------
# transcript normalization
# ---------------------------------------------------------------------------
#: Level (95th percentile frame RMS) under which audio is treated as silence.
SILENCE_LEVEL = 0.005

_NON_SPEECH_RE = re.compile(
    r"\[[^\]]*\]"                                                     # [BLANK_AUDIO], [Music]
    r"|\((?:[^)]*\b(?:music|applause|silence|blank|inaudible|laugh\w*|noise|sigh\w*|cough\w*)\b[^)]*)\)"
    r"|[♪♫]+",
    re.IGNORECASE,
)

#: Phrases whisper produces on silence or noise; dropped whenever they are the whole transcript.
ALWAYS_HALLUCINATIONS = frozenset({
    "thanks for watching", "thank you for watching", "thanks for watching and see you next time",
    "thank you so much for watching", "please subscribe", "subscribe to my channel",
    "like and subscribe", "dont forget to like and subscribe", "see you in the next video",
    "thank you for listening", "thanks for listening",
})
_ALWAYS_PREFIXES = ("subtitles by", "subtitled by", "transcribed by", "transcription by", "captions by")

#: Short phrases that are real speech sometimes; dropped only when the audio was near silent.
SILENCE_HALLUCINATIONS = frozenset({
    "you", "thank you", "thanks", "thank you very much", "bye", "bye bye", "okay", "ok", "so",
    "uh", "um", "hmm", "mm", "oh", "the end", "i", "yeah",
})


def _key(text: str) -> str:
    k = re.sub(r"[^\w\s]", "", text.lower())
    return re.sub(r"\s+", " ", k).strip()


def normalize_transcript(text: str | None, audio_level: float | None = None,
                         silence_level: float = SILENCE_LEVEL) -> str:
    """Clean whisper output: strip, collapse whitespace, drop non-speech markers and the
    usual hallucinations. `audio_level` is :func:`capture.speech_level` of the input (None
    when unknown, in which case only the unambiguous hallucinations are dropped)."""
    if not text:
        return ""
    t = _NON_SPEECH_RE.sub(" ", text)
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"\s+([.,!?;:])", r"\1", t)
    key = _key(t)
    if not key:
        return ""
    if key in ALWAYS_HALLUCINATIONS or key.startswith(_ALWAYS_PREFIXES):
        return ""
    if audio_level is not None and audio_level < silence_level and key in SILENCE_HALLUCINATIONS:
        return ""
    # whisper sometimes loops one short phrase ("you you you you")
    words = key.split()
    if len(words) >= 4 and len(set(words)) == 1 and audio_level is not None and audio_level < silence_level:
        return ""
    return t
