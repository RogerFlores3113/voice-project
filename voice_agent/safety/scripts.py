"""AppleScript analysis for the gate (D1): what to block, and a plain-language summary.

AppleScript is always confirmed. On top of that, fragments that reach a shell, run other code
or synthesize keystrokes are blocked outright. Matching runs on a normalized script so simple
obfuscation (string concatenation, ``¬`` line continuations, odd spacing or quotes) does not
hide them. This is a heuristic second line; the confirmation is the real protection.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from voice_agent.safety import patterns as P
from voice_agent.safety.urls import check_url

DETAIL_CHARS = 300
#: What a script does, for the spoken prompt (first match wins; matched on the normalized script).
OUTCOMES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bempty (?:the )?trash\b"), "empties the Trash"),
    (re.compile(r"\b(?:delete|erase)\b"), "deletes things"),
    (re.compile(r"make new outgoing message|\bsend\b"), "sends a message"),
    (re.compile(r"\bopen location\b"), "opens a web page"),
    (re.compile(r"\bmove\b"), "moves things"),
    (re.compile(r"set the clipboard"), "changes the clipboard"),
    (re.compile(r"\bopen\b"), "opens files"),
)
_OPEN_LOCATION = re.compile(r'open\s+location\s+"([^"]*)"', re.IGNORECASE)


@dataclass(frozen=True)
class ScriptCheck:
    blocked: list[str] = field(default_factory=list)
    apps: list[str] = field(default_factory=list)  # apps the script tells, in order
    outcome: str = ""  # what it does, e.g. "deletes things"

    def spoken(self) -> str:
        """Short question for the ear: what the script does and where, never the code."""
        where = ", ".join(self.apps[:-1]) + (" and " if len(self.apps) > 1 else "") + \
            (self.apps[-1] if self.apps else "")
        if self.outcome:
            return f"Run a script that {self.outcome}{' in ' + where if where else ''}?"
        return f"Run a script that controls {where}?" if where else "Run an AppleScript?"


def normalize_script(script: str) -> str:
    """Lower-case, join ``"a" & "b"`` concatenations, drop quotes and ``¬`` continuations,
    collapse whitespace."""
    s = unicodedata.normalize("NFKC", script).casefold().replace("’", "'")
    s = re.sub(r"¬[ \t]*\r?\n", " ", s)
    s = re.sub(r"[\"“”]\s*&\s*[\"“”]", "", s)  # "do sh" & "ell script" -> "do shell script"
    s = re.sub(r"[\"“”`]", " ", s).replace("¬", " ")
    return " ".join(s.split())


def check_applescript(script: str) -> ScriptCheck:
    norm = normalize_script(script or "")
    blocked = [f"AppleScript contains {label}, which is never run"
               for label, pat in P.APPLESCRIPT_BLOCKED if pat.search(norm)]
    if P.APPLESCRIPT_KEYSTROKE.search(norm):
        if P.APPLESCRIPT_SYSTEM_EVENTS.search(norm):
            blocked.append("AppleScript sends keystrokes through System Events, which is never run")
        elif P.PASSWORD_WORDS.search(norm):
            blocked.append("AppleScript types a password with keystroke")
    for url in _OPEN_LOCATION.findall(script or ""):
        res = check_url(url)
        if res.decision == "block":
            blocked.append(f"AppleScript opens an address that is never opened ({res.reason})")
    apps = list(dict.fromkeys(m.strip() for m in P.APPLESCRIPT_TELL.findall(script or "")))
    outcome = next((what for pat, what in OUTCOMES if pat.search(norm)), "")
    return ScriptCheck(blocked=blocked, apps=apps, outcome=outcome)


def script_detail(script: str) -> str:
    text = (script or "").strip()
    excerpt = text if len(text) <= DETAIL_CHARS else text[:DETAIL_CHARS] + "…"
    return f"AppleScript ({len(text)} characters):\n{excerpt}"
