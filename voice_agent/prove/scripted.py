"""Scripted planner for the real-run harness (``voice-agent prove --model scripted``).

It stands in for the vision model ONLY. Everything around it is real: the Observer captures the
real screen and reads the real accessibility tree, the gate judges, the broker asks and listens
on the real microphone, the executor drives the real mouse and keyboard. Evidence produced with
it is tagged ``planner: scripted``.

A scenario loads a :class:`Script`: the utterance it expects, the key words the transcript must
contain for the planner to act (so a misheard command fails visibly instead of being acted on
blindly), and the steps. Steps are grounded on the LIVE observation by label and role, like a
model reading the set-of-marks list: ``{"click": {"label": "File", "role": "menu button"}}``
becomes a click on that element's real id, with the coordinates the accessibility tree reported.

Step forms:
    {"click": {"label": "...", "role": "..."}}            (also "double_click", "right_click")
    {"type": "text"} | {"type": {"text": "...", "into": {"label": ..., "role": ...}}}
    {"key": ["ctrl", "s"]}
    {"wait": 500}
    {"say": "text"}
    {"say": {"value_of": {"role": "text area"}, "template": "The document says: {value}"}}
    {"say": {"list_roles": ["button", "menu button"], "template": "I can see: {items}."}}
    {"done": "text"}

Every call to :meth:`ScriptedBrain.decide` is recorded (observation, transcript, step, action)
so the harness can save the exact screenshot the planner was given.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from voice_agent.models import Action, Decision, Observation, Turn, UIElement

PLANNER_NAME = "scripted"
_INPUT_KINDS = {"click", "double_click", "right_click"}


def normalize_words(text: str) -> list[str]:
    return re.sub(r"[^\w' ]+", " ", (text or "").casefold().replace("’", "'")).split()


def word_error_rate(reference: str, hypothesis: str) -> float:
    """Word-level Levenshtein distance / reference length (case and punctuation ignored)."""
    ref, hyp = normalize_words(reference), normalize_words(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return prev[-1] / len(ref)


def _phrase_in(phrase: list[str], words: list[str]) -> bool:
    """Contiguous match where each transcript word equals or extends the key word ("document"
    matches "documents"), so an inflection the recognizer added doesn't hide the request."""
    n = len(phrase)
    return n > 0 and any(all(words[i + j].startswith(phrase[j]) for j in range(n))
                         for i in range(len(words) - n + 1))


def contains_keywords(transcript: str, keywords: list[str]) -> list[str]:
    """The key words (or phrases) missing from the transcript."""
    words = normalize_words(transcript)
    return [k for k in keywords if not _phrase_in(normalize_words(k), words)]


class GroundingFailed(LookupError):
    pass


def find_element(obs: Observation, label: str | None = None, role: str | None = None) -> UIElement:
    """The element whose role and label match: exact label first, then prefix, then substring."""
    cands = [e for e in obs.elements if not role or e.role.casefold() == role.casefold()]
    if label:
        want = label.casefold().strip()
        for test in (lambda lab: lab == want, lambda lab: lab.startswith(want), lambda lab: want in lab):
            hits = [e for e in cands if test((e.label or "").casefold().strip())]
            if hits:
                return hits[0]
        cands = []
    if not cands:
        desc = " ".join(p for p in (f"“{label}”" if label else "", role or "element") if p)
        raise GroundingFailed(f"I couldn't find the {desc} on the screen.")
    return min(cands, key=lambda e: (not e.focused, e.id))


@dataclass
class Script:
    scenario: str
    expect: str
    keywords: list[str]
    steps: list[dict[str, Any]]
    #: Harness hook, called with (observation, step index) right after the agent observed and
    #: before the decision goes back (S7 brings another app to the front here).
    on_decide: Callable[[Observation, int], Any] | None = None


@dataclass
class DecideRecord:
    scenario: str
    turn: str
    index: int
    obs: Observation
    action: Action
    note: str = ""
    ts: float = field(default_factory=time.time)
    saved: bool = False  # its screenshot is already in steps/


REGROUND_TRIES = 3
REGROUND_WAIT_MS = 1000


class ScriptedBrain:
    """The Brain interface the Agent uses (``decide``, ``check_ready``), driven by a Script."""

    planner = PLANNER_NAME

    def __init__(self) -> None:
        self.script: Script | None = None
        self.records: list[DecideRecord] = []
        self._progress: dict[int, int] = {}
        self._regrounds: dict[tuple[int, int], int] = {}
        self.heard: list[tuple[str, str]] = []  # (scenario, transcript) per new turn

    def load(self, script: Script | None) -> None:
        self.script = script
        self._progress.clear()
        self._regrounds.clear()

    async def check_ready(self) -> list[str]:
        return []

    def _decision(self, scenario: str, turn: Turn, index: int, obs: Observation, action: Action,
                  note: str = "") -> Decision:
        self.records.append(DecideRecord(scenario, turn.user, index, obs, action, note))
        return Decision(thought=f"scripted step {index}" + (f": {note}" if note else ""), action=action)

    async def decide(self, obs: Observation, conversation: list[Turn], turn: Turn,
                     skill_text: str | None = None, skill_names: Any = None) -> Decision:
        script = self.script
        key = id(turn)
        index = self._progress.get(key, 0)
        self._progress[key] = index + 1
        sid = script.scenario if script else "-"
        if index == 0:
            self.heard.append((sid, turn.user))
        if script is None:
            return self._decision(sid, turn, index, obs, Action(kind="say", text="I have no script for that."),
                                  "no script loaded")
        if script.on_decide is not None:
            result = script.on_decide(obs, index)
            if hasattr(result, "__await__"):
                await result
        if index == 0:
            missing = contains_keywords(turn.user, script.keywords)
            if missing:
                return self._decision(sid, turn, index, obs,
                                      Action(kind="say", text=f"Sorry, I didn't catch that. I heard: {turn.user}"),
                                      f"transcript lacks {missing}")
        last = turn.steps[-1] if turn.steps else None
        if last is not None and (last.outcome or "").startswith(("error", "blocked")):
            return self._decision(sid, turn, index, obs,
                                  Action(kind="say", text=f"I ran into a problem: {last.outcome}"), "previous step failed")
        if index >= len(script.steps):
            return self._decision(sid, turn, index, obs, Action(kind="done", text="Done."), "script finished")
        try:
            action = self.to_action(script.steps[index], obs)
        except GroundingFailed as e:
            # A window that just opened can be on screen before its accessibility tree is (seen
            # with Windows Notepad): look again a few times, as a real model would, then give up.
            tries = self._regrounds.get((key, index), 0)
            if tries < REGROUND_TRIES:
                self._regrounds[(key, index)] = tries + 1
                self._progress[key] = index  # same step again after the wait
                return self._decision(sid, turn, index, obs, Action(kind="wait", amount=REGROUND_WAIT_MS,
                                                                    reason="element not on screen yet"),
                                      f"grounding failed, looking again ({tries + 1}/{REGROUND_TRIES})")
            return self._decision(sid, turn, index, obs, Action(kind="say", text=str(e)), "grounding failed")
        return self._decision(sid, turn, index, obs, action)

    # ------------------------------------------------------------------ step -> action
    @staticmethod
    def to_action(step: dict[str, Any], obs: Observation) -> Action:
        if len(step) != 1:
            raise ValueError(f"a step has exactly one key: {step!r}")
        (kind, arg), = step.items()
        reason = f"scripted {kind}"
        if kind in _INPUT_KINDS:
            el = find_element(obs, arg.get("label"), arg.get("role"))
            return Action(kind=kind, element=el.id, reason=f"{reason} {el.role} {el.label!r}")
        if kind == "type":
            if isinstance(arg, str):
                return Action(kind="type", text=arg, reason=reason)
            into = arg.get("into")
            el = find_element(obs, into.get("label"), into.get("role")) if into else None
            return Action(kind="type", text=arg["text"], element=el.id if el else None, reason=reason)
        if kind == "key":
            return Action(kind="key", keys=list(arg), reason=reason)
        if kind == "wait":
            return Action(kind="wait", amount=int(arg), reason=reason)
        if kind in ("say", "done"):
            return Action(kind=kind, text=ScriptedBrain._speech(arg, obs), reason=reason)
        raise ValueError(f"unknown scripted step {kind!r}")

    @staticmethod
    def _speech(arg: Any, obs: Observation) -> str:
        if isinstance(arg, str):
            return arg
        template = arg.get("template", "{value}")
        if "value_of" in arg:
            sel = arg["value_of"]
            el = find_element(obs, sel.get("label"), sel.get("role"))
            value = " ".join((el.value if el.value is not None else el.label or "").split())
            return template.format(value=value or "nothing")
        if "list_roles" in arg:
            roles = {r.casefold() for r in arg["list_roles"]}
            labels = [e.label for e in obs.elements if e.role.casefold() in roles and e.label]
            items = ", ".join(dict.fromkeys(labels)) or "none"
            return template.format(items=items)
        raise ValueError(f"unknown say form {arg!r}")


class RecordingBrain:
    """Wraps a real planner (the Ollama ``Brain``) for the harness without changing what it decides.

    It records every observation and decision the way :class:`ScriptedBrain` does, so a real-model
    run saves the exact screenshots the model was given and S10 can inspect the observation, and it
    runs a scenario's ``on_decide`` hook right after the model has decided and before the agent acts
    (S7 brings another app to the front there). Everything else is forwarded to the wrapped brain.
    """

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.records: list[DecideRecord] = []
        self.scenario = "-"
        self.on_decide: Callable[[Observation, int], Any] | None = None
        self._progress: dict[int, int] = {}

    def load(self, script: Script | None) -> None:
        """A scenario's script: only its id and hook are used (the model plans on its own)."""
        self.scenario = script.scenario if script else "-"
        self.on_decide = script.on_decide if script else None
        self._progress.clear()

    async def decide(self, obs: Observation, conversation: list[Turn], turn: Turn,
                     skill_text: str | None = None, skill_names: Any = ()) -> Decision:
        key = id(turn)
        index = self._progress.get(key, 0)
        self._progress[key] = index + 1
        decision = await self.inner.decide(obs, conversation, turn, skill_text, skill_names)
        self.records.append(DecideRecord(self.scenario, turn.user, index, obs, decision.action,
                                         f"model: {decision.thought}"[:300]))
        hook = self.on_decide
        if hook is not None:
            result = hook(obs, index)
            if hasattr(result, "__await__"):
                await result
        return decision

    def __getattr__(self, name: str) -> Any:  # check_ready, warmup, last_stats, stop_reason...
        return getattr(self.inner, name)
