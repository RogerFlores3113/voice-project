"""Saved skills: Markdown files with simple front matter (DESIGN 3.9).

    ---
    name: morning routine
    triggers: [good morning, start my day]
    apps: [Mail, Calendar]
    ---
    1. Open Calendar and tell me today's first meeting.
    2. ...

`triggers` and `apps` may be an inline list (`[a, "b"]`), a comma-separated string, or a YAML-style
block list (`- a` lines). No YAML dependency. A file without front matter becomes a skill named
after the file stem with no triggers.

Matching (case-insensitive, punctuation ignored, whole words): a trigger matches when it starts a
clause of the utterance, optionally after filler like "please", "hey" or "can you" ("hey, good
morning" matches; "say good morning to Sam" does not). A trigger after a negation in the same
sentence never matches ("don't check my email, just open Safari"). The longest match wins.
"run <name>", "run my <name>" and "run the <name>" also match. Anything that doesn't match is
still available to the model, which sees the skill names and can pick one with run_skill.

Files are re-read automatically when the skills folder changes.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("voice_agent.skills")

_NON_WORD = re.compile(r"[^\w]+", re.UNICODE)
_SENTENCE_SPLIT = re.compile(r"[.;!?]+")
_CLAUSE_SPLIT = re.compile(r",|:|\b(?:but|then|instead|so)\b", re.I)
#: Words allowed before a trigger at the start of a clause (in normalized form).
_FILLER = frozenset("""please pls hey hi hello ok okay so now and just can could would will you u
    i id d want like to let lets s go ahead quickly real quick for me""".split())
_NEGATION = re.compile(r"\b(?:don t|dont|do not|never|stop|no need to|not to)\b")


def _norm(text: str) -> str:
    return " ".join(_NON_WORD.sub(" ", text.casefold().replace("_", " ")).split())


@dataclass
class Skill:
    name: str
    triggers: list[str] = field(default_factory=list)
    body: str = ""
    apps: list[str] = field(default_factory=list)
    path: Path | None = None


def _strip_quotes(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def _parse_list(v: str) -> list[str]:
    v = v.strip()
    if v.startswith("[") and v.endswith("]"):
        v = v[1:-1]
    return [s for s in (_strip_quotes(p) for p in v.split(",")) if s]


def parse_front_matter(text: str) -> tuple[dict[str, str | list[str]], str]:
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text.strip()
    end = next((i for i in range(1, len(lines)) if lines[i].strip() in ("---", "...")), None)
    if end is None:
        return {}, text.strip()
    meta: dict[str, str | list[str]] = {}
    key: str | None = None
    for raw in lines[1:end]:
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        stripped = line.strip()
        if stripped.startswith("- ") and key is not None:
            cur = meta.get(key)
            items = cur if isinstance(cur, list) else ([] if not cur else _parse_list(str(cur)))
            items.append(_strip_quotes(stripped[2:]))
            meta[key] = items
            continue
        if ":" in line:
            k, _, v = line.partition(":")
            key = k.strip().lower()
            meta[key] = v.strip()
    body = "\n".join(lines[end + 1:]).strip()
    return meta, body


def parse_skill(text: str, default_name: str = "skill", path: Path | None = None) -> Skill:
    meta, body = parse_front_matter(text)

    def as_list(v: str | list[str] | None) -> list[str]:
        if v is None:
            return []
        return [s for s in v if s] if isinstance(v, list) else _parse_list(v)

    name_v = meta.get("name")
    name = _strip_quotes(name_v) if isinstance(name_v, str) and name_v.strip() else default_name
    return Skill(name=name, triggers=as_list(meta.get("triggers") or meta.get("trigger")),
                 body=body, apps=as_list(meta.get("apps")), path=path)


def _trigger_at(clause_words: list[str], trigger: list[str]) -> bool:
    """True when `trigger` occurs in the clause with only filler words before it."""
    n = len(trigger)
    for i in range(len(clause_words) - n + 1):
        if clause_words[i:i + n] == trigger:
            return all(w in _FILLER for w in clause_words[:i])
    return False


def _matches(utterance: str, trigger: str) -> bool:
    words = trigger.split()
    for sentence in _SENTENCE_SPLIT.split(utterance):
        seen = ""  # normalized text of the sentence before the current clause
        for clause in _CLAUSE_SPLIT.split(sentence):
            c = _norm(clause or "")
            if _trigger_at(c.split(), words):
                before = f"{seen} {c[: c.find(trigger)]}"
                if not _NEGATION.search(before):
                    return True
            seen = f"{seen} {c}"
    return False


class SkillLibrary:
    def __init__(self, dir: Path | str) -> None:  # noqa: A002 - contract name
        self.dir = Path(dir)
        self._skills: list[Skill] = []   # from files
        self._extra: list[Skill] = []    # added in code
        self._stamp: tuple | None = None  # folder state at the last load

    def _folder_stamp(self) -> tuple:
        try:
            return tuple(sorted((p.name, p.stat().st_mtime_ns, p.stat().st_size)
                                for p in self.dir.glob("*.md")))
        except OSError:
            return ()

    def load(self) -> list[Skill]:
        skills: list[Skill] = []
        self._stamp = self._folder_stamp()
        if self.dir.is_dir():
            for p in sorted(self.dir.glob("*.md")):
                try:
                    skills.append(parse_skill(p.read_text(encoding="utf-8"), p.stem.replace("_", " "), p))
                except (OSError, UnicodeDecodeError) as e:
                    log.warning("could not read skill %s: %s", p, e)
        self._skills = skills
        return list(skills)

    def _refresh(self) -> None:
        """Re-read the folder if a skill file was added, removed or edited since load()."""
        if self._stamp is not None and self._folder_stamp() != self._stamp:
            log.info("skills folder changed; reloading")
            self.load()

    def add(self, skill: Skill) -> None:
        self._extra.append(skill)

    def all(self) -> list[Skill]:
        self._refresh()
        return [*self._skills, *self._extra]

    def names(self) -> list[str]:
        return [s.name for s in self.all()]

    def get(self, name: str | None) -> Skill | None:
        """Case/punctuation-insensitive lookup; tolerates "my X", "the X", "X skill"."""
        if not name:
            return None
        n = _norm(name)
        stripped = re.sub(r"^(my|the) ", "", n)
        variants = [n, stripped, re.sub(r" skill$", "", stripped)]
        by_name = {_norm(s.name): s for s in self.all()}
        for v in variants:
            if v in by_name:
                return by_name[v]
        return None

    def match(self, utterance: str) -> Skill | None:
        if not _norm(utterance):
            return None
        best: tuple[int, Skill] | None = None
        for s in self.all():
            cands = [_norm(t) for t in s.triggers]
            sn = _norm(s.name)
            for prefix in ("run ", "run my ", "run the "):
                cands.append(prefix + sn)
            for c in cands:
                if c and (best is None or len(c) > best[0]) and _matches(utterance, c):
                    best = (len(c), s)
        return best[1] if best else None
