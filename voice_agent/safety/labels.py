"""Text normalization for the gate: risky UI labels and secret-looking typed text.

Pure functions, no I/O. ``risky_label`` implements the policy documented in patterns.py.
"""
from __future__ import annotations

import re
import unicodedata

from voice_agent.safety import patterns as P

_NON_WORD = re.compile(r"[^\w]+", re.UNICODE)
#: Characters dropped from spoken/displayed labels (format chars, symbols such as ⌘↵, icons).
_DISPLAY_DROP = frozenset({"Cf", "Co", "Cs", "So", "Sk", "Sm"})


def _strip_format(text: str) -> str:
    """NFKC, then delete format characters (zero-width, bidi controls, soft hyphen)."""
    t = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in t if unicodedata.category(ch) != "Cf")


def normalize(text: str | None) -> str:
    """NFKC, format characters deleted, casefold, punctuation -> spaces, collapsed whitespace."""
    if not text:
        return ""
    t = _strip_format(text).casefold().replace("…", " ")
    return " ".join(_NON_WORD.sub(" ", t).split())


def skeleton(norm: str) -> str:
    """Map look-alike letters to Latin and drop accents, for confusable matching."""
    mapped = "".join(P.HOMOGLYPHS.get(ch, ch) for ch in norm)
    decomposed = unicodedata.normalize("NFKD", mapped)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def display_label(text: str | None, n: int = 40) -> str:
    """A label fit to speak or show: no format chars or symbols/icons, collapsed, shortened."""
    if not text:
        return ""
    t = unicodedata.normalize("NFKC", text)
    t = "".join(" " if unicodedata.category(ch) in _DISPLAY_DROP else ch for ch in t)
    return shorten(t, n)


def shorten(text: str, n: int = 40) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def has_word(norm: str, word: str) -> bool:
    return f" {word} " in f" {norm} "


def is_text_entry(role: str | None) -> bool:
    r = normalize(role)
    return r in P.TEXT_ENTRY_ROLES or "text field" in r or "search" in r or "secure" in r


def _forms(label: str) -> list[str]:
    norm = normalize(label)
    skel = skeleton(norm)
    return [norm] if skel == norm else [norm, skel]


def _terms(words) -> set[str]:
    out = set()
    for w in words:
        n = normalize(w)
        out.add(n)
        out.add(skeleton(n))
    return out


_RISKY_WORDS = _terms(P.RISKY_WORDS)
_RISKY_PHRASES = sorted(_terms(P.RISKY_PHRASES), key=len, reverse=True)
_BUTTON_ONLY = _terms(P.BUTTON_ONLY_WORDS)


def _benign(norm: str) -> bool:
    if norm in P.BENIGN_LABELS or "cookie" in norm:
        return True
    return any(norm == lead or norm.startswith(lead + " ") for lead in P.BENIGN_LEADS)


def _match_phrase(norm: str, scope: str) -> str | None:
    for phrase in _RISKY_PHRASES:
        if scope == "anywhere" and has_word(norm, phrase):
            return phrase
        if scope == "start" and (norm == phrase or norm.startswith(phrase + " ")):
            return phrase
    return None


def _match_word(words: list[str], scope: str) -> str | None:
    if scope == "start":
        return words[0] if words and words[0] in _RISKY_WORDS else None
    return next((w for w in words if w in _RISKY_WORDS), None)


def _scope(n_words: int, role_n: str) -> str | None:
    """Where a risky term may sit in a label of this length on this role."""
    if n_words <= P.MAX_CTA_WORDS:
        return "anywhere"
    if role_n in P.BUTTON_ROLES and n_words <= P.MAX_BUTTON_WORDS:
        return "anywhere"
    if role_n in P.BUTTONISH_ROLES:
        return "start"
    return None


def risky_label(label: str | None, role: str | None = None,
                extra: list[str] | tuple[str, ...] = ()) -> str | None:
    """Return the matched risky term for a label, or None. See patterns.py for the rules."""
    if not label or is_text_entry(role):
        return None
    forms = _forms(label)
    if not forms[0] or _benign(forms[0]):
        return None
    flat = _strip_format(label)
    for sub in P.SUBSTRING_RISKY:
        if sub in flat:
            return sub
    role_n = normalize(role)
    for norm in forms:
        words = norm.split()
        scope = _scope(len(words), role_n)
        if scope is None:
            continue
        for term in extra:
            e = normalize(term)
            if e and ((scope == "anywhere" and has_word(norm, e)) or norm.startswith(e)):
                return e
        hit = _match_phrase(norm, scope) or _match_word(words, scope)
        if hit:
            return hit
        if role_n in P.BUTTONISH_ROLES and len(words) <= P.MAX_CTA_WORDS:
            hit = next((w for w in words if w in _BUTTON_ONLY), None)
            if hit:
                return hit
    return None


def is_trash_label(label: str | None) -> bool:
    norm = normalize(label)
    return bool(norm) and (norm in P.TRASH_LABELS or skeleton(norm) in P.TRASH_LABELS)


# ---- secrets -------------------------------------------------------------------------
def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def secret_kind(text: str | None) -> str | None:
    """Describe what secret the text looks like (e.g. "a card number"), or None."""
    if not text:
        return None
    flat = _strip_format(text)
    for m in P.CARD_CANDIDATE.finditer(flat):
        digits = re.sub(r"\D", "", m.group(0))
        groups = [g for g in re.split(r"[ \-.]", m.group(0)) if g]
        if len(groups) > 1 and any(not 4 <= len(g) <= 6 for g in groups):
            # Cards are written in groups of 4 to 6 (4-4-4-4, Amex 4-6-5). A date and time such
            # as "20261224-034920" in a folder name is not a card, even when it passes Luhn.
            continue
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            return "a card number"
    for label, pat in P.SECRET_PATTERNS:
        if pat.search(flat):
            return label
    for m in P.OPAQUE_TOKEN.finditer(flat):
        tok = m.group(0)
        if re.search(r"\d", tok) and re.search(r"[A-Za-z]", tok) and not _is_slug(tok):
            return "an access token"
    return None


def _is_slug(tok: str) -> bool:
    """Words joined by "-" or "_" (a folder, file or branch name), not random characters. A UUID's
    hex groups and a base64 run's pieces are rarely plain words, so those still count as tokens."""
    chunks = [c for c in re.split(r"[-_]+", tok) if c]
    if len(chunks) < P.SLUG_MIN_CHUNKS:
        return False
    words = sum(1 for c in chunks if P.SLUG_WORD.fullmatch(c))
    long_lower = sum(1 for c in chunks if len(c) >= 4 and c.isalpha() and c.islower())
    return words * 2 >= len(chunks) or long_lower >= 2
