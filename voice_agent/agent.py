"""Agent: the per-turn observe -> think -> gate -> confirm -> act loop (DESIGN 3.4).

Concurrency model
-----------------
* One turn at a time. If `handle_utterance` is called while a turn is running, the running turn
  is stopped first (as if Stop was pressed). Utterances that pile up while a turn winds down are
  coalesced: only the newest one runs, older ones return a "cancelled" result without calling
  the model. A bare "stop" / "cancel" / "never mind" utterance just stops.
* Each turn's body runs in its own asyncio task. `stop()` cancels that task, which interrupts
  whatever it is awaiting (the model request, a confirmation, speech, the settle delay) and
  resolves pending confirmations as "no". `stop()` is thread safe: from another thread (a hotkey
  listener) it hops onto the agent's loop with `call_soon_threadsafe`.
* Hard stop (DECISIONS D3): an executor call runs as its own task behind `asyncio.shield`. On a
  stop the executor's `cancel()` flag is set (it checks it between typed chunks, keys, drag
  segments, running scripts) and the turn waits (bounded) for the OS action to really end before
  it is marked cancelled, so a stopped turn never keeps typing into the next one. The step is
  recorded as "interrupted: ..." so the history says how far it got.
* The pyautogui corner fail-safe (`FailSafeTriggered`) is a kill: the turn ends as cancelled
  with a spoken explanation, in every mode (run, text, demo).

Confirmation semantics (DECISIONS D2, D10): yes runs the step; a stop word ends the turn ("Okay,
stopped."); no, timeout and unclear end the turn with a short acknowledgement. A new instruction
in the answer ("no, send it to Bob instead") runs only when the user answered deliberately (push-
to-talk or the overlay): it is said first ("Okay, I'll send it to Bob instead.") and then runs as a
new, normally gated turn. Heard by the hands-free listen, it ends the turn with "What would you like
instead?", waiting for the answer (status awaiting_reply).

Focus pin (D7): right before every executor call the runtime's `pin_focus` checks that the app in
front is the one the gate judged (re-activating it once); otherwise nothing runs and the turn ends.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from voice_agent.actions.base import ActionError, FailSafeTriggered
from voice_agent.brain.grounding import GroundingError, ground
from voice_agent.brain.ollama import ModelMissing, OllamaError, OllamaUnavailable
from voice_agent.brain.parse import ParseError
from voice_agent.config import Config
from voice_agent.events import EventBus
from voice_agent.safety.patterns import LINE_BREAKS as P_LINE_BREAKS
from voice_agent.models import (
    POINTER_KINDS,
    TERMINAL_KINDS,
    Action,
    Decision,
    Observation,
    StepRecord,
    Turn,
    TurnResult,
    Verdict,
)

log = logging.getLogger("voice_agent.agent")

STOP_WORDS = frozenset({
    "stop", "cancel", "never mind", "nevermind", "stop it", "stop that", "cancel that",
    "forget it", "abort", "halt", "quit it", "stop stop", "ok stop", "okay stop", "no stop",
    "please stop", "stop please", "kill it",
})

MSG_STEP_LIMIT = "Sorry, that took more steps than I'm allowed, so I stopped."
MSG_TIMEOUT = "Sorry, that took too long, so I stopped."
MSG_ERRORS = "Sorry, I kept running into problems, so I stopped."
MSG_UNAVAILABLE = "I can't reach Ollama. Is it running? You can start it with ollama serve."
MSG_DONE = "Done."
MSG_DECLINED = "Okay, I won't do that."
MSG_STOPPED = "Okay, stopped."
MSG_FAILSAFE = "Stopped: you moved the mouse to a screen corner."
MSG_CRASH = "Sorry, something went wrong."
MSG_SCREEN_PERMISSION = ("I can't see your screen. Give the app you started me from Screen Recording "
                         "permission in System Settings, then restart it.")
MSG_SCREEN_SETUP = "I can't see your screen: screen capture isn't set up here. The details are on screen."
MSG_SCREEN_FAILED = "I couldn't look at your screen, so I stopped."
MSG_FOCUS_CHANGED = "I stopped because a different app came to the front."
MSG_ASK_INSTEAD = "Okay, I didn't do that. What would you like instead?"
MSG_EXECUTOR_BUSY = "I'm still finishing the last action, so I didn't start this one. Try again in a moment."

#: Seconds to wait for an interrupted OS action to notice the stop and return.
EXEC_GRACE_S = 2.0
#: How long a new turn waits for a stopped action that outlived the grace period (D11).
EXECUTOR_IDLE_WAIT_S = 5.0
#: Confirmation answers that may carry a new instruction: the user deliberately spoke or typed (D10).
DELIBERATE_SOURCES = frozenset({"ptt", "overlay"})
#: Most typed text kept for the per-turn typing buffer.
TYPED_BUFFER_MAX = 4000
#: Kinds that leave the keyboard focus (and the typing buffer) alone.
_KEEPS_FOCUS = frozenset({"scroll", "move", "wait"})
#: How many times a step is re-gated because the window title changed before it ran (R3 N2).
MAX_REGATES = 2
#: Upper bound for a closing line (timeout or crash apology), so a wedged TTS can't hold the turn lock.
TAIL_SPEECH_MAX_S = 6.0
#: An unanswered "ask" stops framing the next utterance as its answer after this long.
AWAIT_REPLY_TTL_S = 120.0
try:  # repeat guard (DECISIONS D5): the brain counts identical no-effect steps; we stop the turn
    from voice_agent.brain import STUCK_STOP_AT
except ImportError:  # pragma: no cover - older brain
    STUCK_STOP_AT = 5

FocusPin = Callable[[str | None, int | None], Awaitable[tuple[bool, str | None]]]
#: Reads the title of the front window of the app in front (None when it can't be read).
FrontTitle = Callable[[], Awaitable[str | None]]


class Observer(Protocol):
    async def observe(self) -> Observation: ...


class _TurnOver(Exception):
    """Internal: the turn has ended (reply and status already set)."""


def _norm_utterance(text: str) -> str:
    return " ".join(re.sub(r"[^\w' ]+", " ", text.casefold()).split())


def is_stop_utterance(text: str) -> bool:
    return _norm_utterance(text) in STOP_WORDS


# ---- "no, do X instead": new instruction carried by a confirmation answer --------------------
_LEAD_WORDS = frozenset({
    "no", "nope", "nah", "wait", "actually", "hold", "on", "hmm", "um", "uh", "well", "yes", "yeah",
    "but", "ok", "okay", "please", "sorry", "rather", "instead", "not", "that",
})
_NEGATIONS = frozenset({"not", "don't", "dont", "never", "no", "nope", "do", "won't", "can't", "cannot"})
_NOT_INSTRUCTIONS = frozenset({
    "i changed my mind", "changed my mind", "leave it", "that's fine", "thats fine", "thanks", "thank you",
    "no thanks", "not now", "maybe later", "later", "forget it",
})
_REDIRECT_LEAD = frozenset({"no", "nope", "nah", "wait", "actually"})


def extract_new_instruction(answer: str | None) -> str | None:
    """Return the new instruction inside a confirmation answer, or None for a plain no.

    Counts only when the user redirects: the answer starts with no/nope/wait/actually or contains
    "instead"/"rather", and what follows the leading interjections has at least two words and no
    negation. "no, don't send it" -> None; "no, send it to Bob instead" -> "send it to Bob instead".
    """
    if not answer:
        return None
    words = _norm_utterance(answer).split()
    if not words:
        return None
    redirect = words[0] in _REDIRECT_LEAD or "instead" in words or "rather" in words
    i = 0
    while i < len(words) and words[i] in _LEAD_WORDS:
        i += 1
    rest = words[i:]
    if not redirect or len(rest) < 2 or any(w in _NEGATIONS for w in rest):
        return None
    if " ".join(rest) in _NOT_INSTRUCTIONS:
        return None
    tail = answer.strip().split()
    # keep the user's own casing and punctuation for the remainder when the split lines up
    return " ".join(tail[-len(rest):]) if len(tail) >= len(rest) else " ".join(rest)


#: First words that make an instruction a simple imperative ("send it to Bob" -> "I'll send it to Bob").
_IMPERATIVE_VERBS = frozenset({
    "add", "archive", "ask", "attach", "bcc", "book", "call", "cc", "change", "check", "click", "close",
    "copy", "create", "delete", "draft", "edit", "email", "fill", "find", "fix", "forward", "go", "invite",
    "leave", "look", "make", "mark", "message", "move", "open", "paste", "pick", "play", "press", "print",
    "put", "read", "remove", "rename", "reply", "save", "schedule", "scroll", "search", "select", "send",
    "set", "share", "show", "sign", "start", "switch", "take", "tell", "text", "turn", "type", "undo",
    "update", "use", "write",
})
#: Spoken copy only: the user's own pronouns turned around ("send it to my boss" -> "your boss").
_PRONOUN_SWAP = {
    "i": "you", "me": "you", "my": "your", "mine": "yours", "myself": "yourself", "i'm": "you're",
    "im": "you're", "i've": "you've", "i'll": "you'll", "i'd": "you'd", "am": "are",
}


def _swap_pronouns(text: str) -> str:
    def one(m: re.Match) -> str:
        word = m.group(0)
        swapped = _PRONOUN_SWAP.get(word.casefold().replace("’", "'"))
        if swapped is None:
            return word
        return swapped.capitalize() if word[:1].isupper() and word.casefold() != "i" else swapped
    return re.sub(r"[A-Za-z]+(?:['’][A-Za-z]+)?", one, text)


def instead_line(instruction: str) -> str:
    """What the agent says before running a new instruction from a confirmation answer (R3 UX):
    "Okay, I'll send it to Bob instead." for a simple imperative, otherwise
    "Okay, I'll do that instead: <instruction>." Pronouns are turned around for speech only."""
    text = " ".join((instruction or "").split()).rstrip(" .!?,;:")
    text = re.sub(r"(?i)^(please|just|can you|could you|would you)\s+", "", text)
    text = re.sub(r"(?i)[\s,]+(instead|instead please|please instead|please)$", "", text).rstrip(" .!?,;:")
    if not text:
        return "Okay, I'll do that instead."
    spoken = _swap_pronouns(text)
    first = text.split()[0].casefold()
    if first in _IMPERATIVE_VERBS:
        return f"Okay, I'll {spoken[:1].lower() + spoken[1:]} instead."
    return f"Okay, I'll do that instead: {spoken}."


_MD_FENCE = re.compile(r"```.*?```", re.S)
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MD_EMPH = re.compile(r"(\*\*|__|\*|_|~~|`)(?=\S)(.+?)(?<=\S)\1")
_MD_PREFIX = re.compile(r"^\s{0,3}(#{1,6}\s+|[-*+•]\s+|\d+[.)]\s+|>\s?)", re.M)


def clean_speech(text: str | None) -> str:
    """Make model text speakable: drop code, markdown markers and list bullets."""
    if not text:
        return ""
    t = _MD_FENCE.sub(" ", text)
    t = _MD_LINK.sub(r"\1", t)
    t = _MD_PREFIX.sub("", t)
    for _ in range(2):
        t = _MD_EMPH.sub(r"\2", t)
    t = t.replace("`", "").replace("**", "").replace("#", " ")
    lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
    out = ""
    for ln in lines:
        if out and out[-1] not in ".!?:;,":
            out += "."
        out += (" " if out else "") + ln
    return " ".join(out.split())


def spoken_model_name(model: str) -> str:
    """'qwen3-vl:8b' -> 'qwen3-vl 8b' (the tag colon reads badly aloud)."""
    return model.replace(":", " ")


def friendly_observe_error(e: BaseException) -> tuple[str, str, bool]:
    """(spoken line, overlay detail, is_setup_problem) for a failed screen observation."""
    names = {c.__name__ for c in type(e).__mro__}
    detail = str(e)
    hint = getattr(e, "install_hint", "")
    if hint and hint not in detail:
        detail = f"{detail} ({hint})"
    if "ScreenPermissionError" in names or isinstance(e, PermissionError):
        return MSG_SCREEN_PERMISSION, detail, True
    if names & {"ScreenCaptureError", "BackendUnavailable"} or isinstance(e, ImportError):
        return MSG_SCREEN_SETUP, detail, True
    return MSG_SCREEN_FAILED, f"{type(e).__name__}: {detail}", False


PREVIEW_CHARS = 200


def _secret_kind(text: str) -> str | None:
    try:
        from voice_agent.safety.labels import secret_kind
    except ImportError:  # pragma: no cover
        return None
    return secret_kind(text)


def _ms(t0: float) -> int:
    return int(round((time.monotonic() - t0) * 1000))


@dataclass
class _Ctx:
    """Per-turn loop state."""
    turn: Turn
    history: list[Turn]
    coord_mode: Any
    skill_text: str | None = None
    errors: int = 0
    last_error: str = ""
    timing: dict[str, int] = field(default_factory=dict)
    #: Text typed into one field since the last focus change, click, Enter or other key (R3,
    #: security N1), and that field's (role, bbox). The gate judges URLs typed in pieces whole.
    typed: str = ""
    typed_field: tuple | None = None
    #: Set once the executor was found idle for this turn (checked before the first action only,
    #: so a pure question never waits on a stuck old action; R3 QA).
    executor_ready: bool = False


class Agent:
    def __init__(self, cfg: Config, brain: Any, observer: Observer, executor: Any, gate: Any,
                 bus: EventBus, tts: Any, confirmer: Any, skills: Any = None) -> None:
        self.cfg = cfg
        self.brain = brain
        self.observer = observer
        self.executor = executor
        self.gate = gate
        self.bus = bus
        self.tts = tts
        self.confirmer = confirmer
        self.skills = skills
        self.state: str = "idle"
        self.conversation: list[Turn] = []
        self.current: Turn | None = None
        #: Focus pin (D7), awaited before every executor call with the app the gate judged
        #: (name, pid): returns (ok, name of the app actually in front). The runtime implements it
        #: (re-activating the judged app once); None skips the check.
        self.pin_focus: FocusPin | None = None
        #: Window pin (R3, security N2): right before acting, the front window's title is read
        #: again; when it differs from the one the gate judged, the screen is observed again and
        #: the same action re-gated (a tab that navigated to a mail compose page gets the comms
        #: rules). None skips the check.
        self.front_title: FrontTitle | None = None
        #: Friendly description of the last setup failure (screen capture, Ollama, model), if any.
        self.last_setup_error: str | None = None
        self._lock: asyncio.Lock | None = None
        self._task: asyncio.Task | None = None
        self._tail: asyncio.Future | None = None
        self._tts_stop: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_reason: str | None = None
        self._spoken: list[str] = []
        self._gen = 0
        self._followup: str | None = None
        self._last_end = 0.0
        self._step_started = 0.0
        self._turn_started = 0.0

    # ---- public API -----------------------------------------------------
    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def awaiting_reply(self) -> bool:
        return (bool(self.conversation) and self.conversation[-1].status == "awaiting_reply"
                and time.monotonic() - self._last_end < AWAIT_REPLY_TTL_S)

    def stop(self, reason: str = "user") -> None:
        """Cancel the current turn. Safe to call from any thread."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._do_stop(reason)
        else:
            loop.call_soon_threadsafe(self._do_stop, reason)

    async def handle_utterance(self, text: str) -> TurnResult:
        """Run one turn. A newer call made while this one waits for the lock wins: this one then
        returns a cancelled result without calling the model."""
        self._loop = asyncio.get_running_loop()
        if self._lock is None:
            self._lock = asyncio.Lock()
        self._gen += 1
        gen = self._gen
        if self.busy or self._tail is not None:
            self._do_stop("new utterance")
        async with self._lock:
            if gen != self._gen:
                return TurnResult(turn=Turn(user=(text or "").strip(), status="cancelled"))
            result = await self._handle(text)
            while self._followup and gen == self._gen:
                text, self._followup = self._followup, None
                result = await self._handle(text, keep_spoken=True)
            self._followup = None
            return result

    # ---- stop -----------------------------------------------------------------
    def _do_stop(self, reason: str) -> None:
        if self.busy and self._task is not None:
            self._stop_reason = reason
            self._task.cancel()
            self._cancel_executor()
        if self._tail is not None and not self._tail.done():
            self._tail.cancel()
        if self.confirmer is not None:
            with contextlib.suppress(Exception):
                self.confirmer.cancel_all()
        self._stop_tts()

    def _cancel_executor(self) -> None:
        cancel = getattr(self.executor, "cancel", None)
        if callable(cancel):
            with contextlib.suppress(Exception):
                cancel()

    async def _executor_ready(self) -> bool:
        """Before a turn's first action (not at turn start, R3): wait (bounded) until a stopped action that outlived the grace period
        has really ended, then give the executor a fresh cancel generation (D11). False when the old
        action is still running; the new turn must then not act."""
        wait_idle = getattr(self.executor, "wait_idle", None)
        if callable(wait_idle) and not await asyncio.to_thread(wait_idle, EXECUTOR_IDLE_WAIT_S):
            log.warning("the previous action is still running after %ss", EXECUTOR_IDLE_WAIT_S)
            return False
        reset = getattr(self.executor, "reset", None)
        if callable(reset):
            with contextlib.suppress(Exception):
                reset()
        return True

    def _stop_tts(self) -> None:
        """Ask TTS to stop; at most one stop request is in flight (stop() may be spammed)."""
        if self.tts is None or self._loop is None:
            return
        if self._tts_stop is not None and not self._tts_stop.done():
            return
        with contextlib.suppress(Exception):
            self._tts_stop = self._loop.create_task(self._safe_tts_stop())

    async def _safe_tts_stop(self) -> None:
        with contextlib.suppress(Exception):
            await self.tts.stop()

    # ---- speech / state -------------------------------------------------------
    def _set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.bus.emit("state", state=state)

    async def _speak(self, text: str) -> None:
        text = clean_speech(text)
        if not text:
            return
        self._set_state("speaking")
        self._spoken.append(text)
        self.bus.emit("say", text=text)
        if self.tts is None:
            return
        try:
            await self.tts.speak(text)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("TTS failed: %s", e)
            self.bus.emit("error", message=f"Speech output failed: {e}")

    async def _speak_tail(self, text: str) -> None:
        """Speak a closing line outside the turn task. stop() can cut it, and a TTS that never
        returns cannot hold the turn lock for more than TAIL_SPEECH_MAX_S."""
        tail = asyncio.ensure_future(self._speak(text))
        self._tail = tail
        try:
            done, _ = await asyncio.wait({tail}, timeout=TAIL_SPEECH_MAX_S)
            if not done:
                log.warning("speech did not finish within %ss; giving up on it", TAIL_SPEECH_MAX_S)
                tail.cancel()
        except asyncio.CancelledError:
            tail.cancel()
            raise
        finally:
            self._tail = None
        if tail.done() and not tail.cancelled():
            tail.exception()  # retrieved; _speak already logs failures

    # ---- turn bookkeeping --------------------------------------------------------
    async def _handle(self, text: str, keep_spoken: bool = False) -> TurnResult:
        text = (text or "").strip()
        if not keep_spoken:
            self._spoken = []
        self._stop_reason = None
        self.last_setup_error = None
        if self.conversation and self.conversation[-1].status == "awaiting_reply" and not self.awaiting_reply:
            self.conversation[-1].status = "done"  # stale question: don't treat this as its answer
        turn = Turn(user=text)
        self.current = turn
        self.bus.emit("turn_start", user=text)

        if not text or is_stop_utterance(text):
            if self.awaiting_reply:
                self.conversation[-1].status = "cancelled"
            turn.status = "cancelled"
            self.bus.emit("turn_end", status=turn.status, reply="")
            self._set_state("idle")
            self.current = None
            return TurnResult(turn=turn, spoken=[])

        self._turn_started = time.monotonic()
        task = asyncio.create_task(self._run_turn(turn, list(self.conversation)))
        self._task = task
        try:
            await self._supervise(task, turn)
        finally:
            self._finish(turn)
        return TurnResult(turn=turn, spoken=list(self._spoken))

    def _finish(self, turn: Turn) -> None:
        if turn.status == "running":
            turn.status = "cancelled"
        self.conversation.append(turn)
        keep = max(self.cfg.agent.history_turns, 1)
        if len(self.conversation) > keep:
            del self.conversation[: len(self.conversation) - keep]
        self.bus.emit("turn_end", status=turn.status, reply=turn.reply, duration_ms=_ms(self._turn_started))
        self._set_state("idle")
        self._task = None
        self.current = None
        self._last_end = time.monotonic()

    async def _supervise(self, task: asyncio.Task, turn: Turn) -> None:
        """Wait for the turn task within the turn timeout and translate how it ended."""
        timeout = self.cfg.agent.turn_timeout_s
        try:
            done, _ = await asyncio.wait({task}, timeout=timeout if timeout and timeout > 0 else None)
        except asyncio.CancelledError:
            self._stop_reason = self._stop_reason or "cancelled"
            task.cancel()
            self._cancel_executor()
            await self._drain(task)
            raise
        timed_out = not done
        if timed_out:
            self._stop_reason = "timeout"
            task.cancel()
            self._cancel_executor()
            await self._drain(task)
        if task.cancelled():
            if timed_out:
                turn.status = "failed"
                turn.reply = MSG_TIMEOUT
                await self._speak_tail(MSG_TIMEOUT)
            elif turn.reply and turn.status in ("done", "awaiting_reply"):
                log.info("turn interrupted after its reply (%s); keeping status %s", self._stop_reason, turn.status)
            else:
                turn.status = "cancelled"
                log.info("turn cancelled (%s)", self._stop_reason or "cancelled")
        elif task.exception() is not None:
            exc = task.exception()
            log.error("turn crashed: %s: %s", type(exc).__name__, exc, exc_info=exc)
            turn.status = "failed"
            turn.reply = MSG_CRASH
            self.bus.emit("error", message=f"{type(exc).__name__}: {exc}")
            await self._speak_tail(MSG_CRASH)

    @staticmethod
    async def _drain(task: asyncio.Task) -> None:
        """Wait until a cancelled turn task has wound down (it waits, bounded, for its in-flight
        OS action). A cancel of the waiter itself is held until then and re-raised."""
        interrupted = False
        while not task.done():
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError:
                interrupted = True
                task.cancel()
        if not task.cancelled():
            task.exception()  # mark retrieved
        if interrupted:
            raise asyncio.CancelledError

    # ---- events / records ----------------------------------------------------------
    def _describe_target(self, action: Action, obs: Observation, coord_mode: Any) -> str:
        """What a pointer/type action is aimed at, in words ('button "Send"')."""
        try:
            from voice_agent.brain import grounding
            describe = getattr(grounding, "describe_target", None)
            if describe is not None:
                return describe(action, obs, coord_mode)
        except Exception:
            log.debug("describe_target failed", exc_info=True)
        if action.kind not in POINTER_KINDS and action.kind != "type":
            return ""
        el = obs.element(action.element)
        if el is None:
            return ""
        return f'{el.role or "element"} "{el.label}"' if el.label else f"{el.role or 'element'} (no label)"

    @staticmethod
    def _summary(action: Action, target: str) -> str:
        """Readable step line for the overlay: 'Click button "Send"' instead of 'click element 4'."""
        if not target or not (action.kind in POINTER_KINDS or action.kind == "type"):
            return action.summary()
        verb = (f"type {len(action.text or '')} characters into" if action.kind == "type"
                else action.kind.replace("_", " "))
        line = f"{verb} {target}"
        return line[:1].upper() + line[1:]

    def _emit_step(self, index: int, decision: Decision, verdict: Verdict, target: str = "",
                   timing: dict[str, int] | None = None) -> None:
        action = decision.action
        dump = action.model_dump()
        if action.kind == "type" and not self.cfg.debug.log_typed_text:
            dump["text"] = f"<{len(action.text or '')} chars>"
        self.bus.emit("step", index=index, thought=decision.thought, action=dump,
                      verdict=verdict.model_dump(), reason=action.reason,
                      summary=self._summary(action, target), target=target, timing=dict(timing or {}),
                      stats=self._brain_stats(), duration_ms=self._step_ms(),
                      preview=self._preview(action, verdict))

    @staticmethod
    def _preview(action: Action, verdict: Verdict) -> str:
        """What a type step will type, for the local overlay (D12): shown even when logs redact it,
        masked when it looks like a secret (same test as the gate)."""
        if action.kind != "type" or not action.text:
            return ""
        kind = _secret_kind(action.text)
        if kind or any(r.startswith("typed text looks like") for r in verdict.reasons):
            return f"(hidden: looks like {kind or 'a secret'})"
        text = " ".join(action.text.split())
        return text if len(text) <= PREVIEW_CHARS else text[:PREVIEW_CHARS - 1] + "…"

    def _record(self, turn: Turn, index: int, decision: Decision, verdict: Verdict, outcome: str,
                timing: dict[str, int] | None = None) -> None:
        rec = StepRecord(index=index, thought=decision.thought, action=decision.action,
                         verdict=verdict, outcome=outcome)
        if timing and "timing" in StepRecord.model_fields:
            rec.timing = dict(timing)  # type: ignore[attr-defined]
        turn.steps.append(rec)
        self.bus.emit("step_result", index=index, outcome=outcome, timing=dict(timing or {}),
                      duration_ms=self._step_ms())

    def _brain_stats(self) -> dict[str, Any]:
        """The brain's per-step model stats (timings, token counts), when it reports them."""
        stats = getattr(self.brain, "last_stats", None)
        return dict(stats) if isinstance(stats, dict) else {}

    def _step_ms(self) -> int:
        ctx_start = self._step_started
        return _ms(ctx_start) if ctx_start else 0

    async def _fail(self, turn: Turn, message: str, status: str = "failed") -> None:
        turn.status = status  # type: ignore[assignment]
        turn.reply = message
        await self._speak(message)

    async def _end(self, turn: Turn, message: str, status: str = "failed") -> None:
        """Speak a final line and end the turn."""
        await self._fail(turn, message, status)
        raise _TurnOver

    async def _error(self, ctx: _Ctx, final: str = MSG_ERRORS) -> None:
        """Count a failed step; end the turn when too many failed in a row."""
        ctx.errors += 1
        if ctx.errors >= self.cfg.agent.max_consecutive_errors:
            if ctx.last_error:
                self.bus.emit("error", message=f"Last problem: {ctx.last_error}")
            await self._end(ctx.turn, final)

    def _skill_names(self) -> Sequence[str]:
        if self.skills is None:
            return ()
        try:
            return [s.name for s in self.skills.all()]
        except Exception:
            return ()

    # ---- the loop ----------------------------------------------------------------------
    async def _run_turn(self, turn: Turn, history: list[Turn]) -> None:
        ctx = _Ctx(turn=turn, history=history, coord_mode=self.cfg.ollama.coord_mode())
        answering = bool(history) and history[-1].status == "awaiting_reply"
        if self.skills is not None and not answering:
            skill = self.skills.match(turn.user)
            if skill is not None:
                ctx.skill_text = skill.body
                turn.skill = skill.name
                self.bus.emit("notice", message=f"Running skill: {skill.name}")
        try:
            for index in range(self.cfg.agent.max_steps):
                await self._step(ctx, index)
            log.info("step limit reached (last error: %s)", ctx.last_error)
            await self._fail(turn, MSG_STEP_LIMIT)
        except _TurnOver:
            return

    async def _step(self, ctx: _Ctx, index: int) -> None:
        self._set_state("thinking")
        ctx.timing = {}
        self._step_started = t0 = time.monotonic()
        obs = await self._observe(ctx)
        ctx.timing["observe_ms"] = _ms(t0)

        t0 = time.monotonic()
        decision = await self._decide_or_error(ctx, obs, index)
        ctx.timing["model_ms"] = _ms(t0)
        if decision is None:
            return
        await self._check_stuck(ctx)
        action = decision.action

        if action.kind == "run_skill":
            await self._load_skill(ctx, index, decision)
            return

        point = point2 = None
        target = self._describe_target(action, obs, ctx.coord_mode)
        if action.kind in POINTER_KINDS or action.kind == "type":
            try:
                point, point2 = ground(action, obs, ctx.coord_mode)
            except GroundingError as e:
                verdict = Verdict(decision="allow")
                self._emit_step(index, decision, verdict, target, ctx.timing)
                ctx.last_error = str(e)
                self._record(ctx.turn, index, decision, verdict, f"error: {e}", ctx.timing)
                await self._error(ctx)
                return

        self._sync_typing(ctx, action, obs, point)
        verdict = self._gate(ctx, action, obs, point, point2)
        self._emit_step(index, decision, verdict, target, ctx.timing)
        if verdict.decision == "block":
            reason = "; ".join(verdict.reasons[:2]) or "not allowed"
            ctx.last_error = f"blocked: {reason}"
            self._record(ctx.turn, index, decision, verdict, f"blocked: {reason}", ctx.timing)
            await self._error(ctx, "I stopped because the next step isn't allowed: "
                              + (verdict.reasons[0] if verdict.reasons else "it's blocked") + ".")
            return
        if verdict.decision == "confirm":
            await self._confirm(ctx, index, decision, verdict)
            if not await self._still_same_target(ctx, index, decision, verdict, obs, point):
                return

        if action.kind in TERMINAL_KINDS:
            text = clean_speech(action.text) or (MSG_DONE if action.kind == "done" else "")
            ctx.turn.reply = text
            ctx.turn.status = "awaiting_reply" if action.kind == "ask" else "done"
            self._record(ctx.turn, index, decision, verdict, "ok", ctx.timing)
            await self._speak(text)
            raise _TurnOver

        await self._act(ctx, index, decision, verdict, obs, point, point2)

    async def _act(self, ctx: _Ctx, index: int, decision: Decision, verdict: Verdict, obs: Observation,
                   point: tuple[int, int] | None, point2: tuple[int, int] | None) -> None:
        action = decision.action
        self._set_state("acting")
        t0 = time.monotonic()
        if action.kind == "wait":
            await asyncio.sleep(min(max(action.amount or 0, 0), 10_000) / 1000)
            outcome = "ok"
        else:
            if not ctx.executor_ready:
                if not await self._executor_ready():
                    self.bus.emit("error", message="The previous action is still running.")
                    self._record(ctx.turn, index, decision, verdict,
                                 "skipped: the previous action is still running", ctx.timing)
                    await self._end(ctx.turn, MSG_EXECUTOR_BUSY)
                ctx.executor_ready = True
            checked = await self._recheck_window(ctx, index, decision, verdict, obs, point, point2)
            if checked is None:
                return
            verdict, obs = checked
            self._set_state("acting")
            outcome = await self._execute(ctx, index, decision, verdict, obs, point, point2)
            self._note_typing(ctx, action, obs, point)
        ctx.timing["act_ms"] = _ms(t0)
        self._record(ctx.turn, index, decision, verdict, outcome, ctx.timing)
        if outcome.startswith("error"):
            ctx.last_error = outcome
            await self._error(ctx)
        else:
            ctx.errors = 0
        if self.cfg.agent.settle_ms > 0:
            await asyncio.sleep(self.cfg.agent.settle_ms / 1000)

    # ---- typing buffer (R3, security N1) ------------------------------------------------
    @staticmethod
    def _field_key(action: Action, obs: Observation, point: tuple[int, int] | None) -> tuple | None:
        """Identity of the field a `type` goes into: its role and box (labels can carry the
        value, so they change while typing)."""
        el = obs.element(action.element) if point is not None else None
        el = el or next((e for e in obs.elements if e.focused), None)
        return (el.role, tuple(el.bbox)) if el is not None else None

    def _sync_typing(self, ctx: _Ctx, action: Action, obs: Observation, point: tuple[int, int] | None) -> None:
        """Before gating a `type`: forget the buffer when the text goes into another field."""
        if action.kind != "type" or not ctx.typed:
            return
        key = self._field_key(action, obs, point)
        if key is not None and ctx.typed_field is not None and key != ctx.typed_field:
            ctx.typed, ctx.typed_field = "", None

    def _note_typing(self, ctx: _Ctx, action: Action, obs: Observation, point: tuple[int, int] | None) -> None:
        """After an action ran: a `type` adds to the buffer (only what follows its last line
        break, since Enter ends the address); clicks, keys and other focus changers reset it."""
        if action.kind == "type":
            text = ctx.typed + (action.text or "")
            parts = P_LINE_BREAKS.split(text)
            ctx.typed = parts[-1][-TYPED_BUFFER_MAX:]
            ctx.typed_field = self._field_key(action, obs, point) or ctx.typed_field
        elif action.kind not in _KEEPS_FOCUS:
            ctx.typed, ctx.typed_field = "", None

    def _gate(self, ctx: _Ctx, action: Action, obs: Observation, point: tuple[int, int] | None,
              point2: tuple[int, int] | None) -> Verdict:
        """The gate's verdict; a `type` also passes the text typed into the field so far."""
        typed = ctx.typed if action.kind == "type" else ""
        if typed:
            try:
                return self.gate.check(action, obs, point, point2, typed_so_far=typed)
            except TypeError as e:
                if "typed_so_far" not in str(e):
                    raise
        return self.gate.check(action, obs, point, point2)

    # ---- window pin (R3, security N2) ---------------------------------------------------
    async def _read_title(self) -> str | None:
        hook = self.front_title
        if hook is None:
            return None
        try:
            title = await hook()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug("could not read the front window title: %s", e)
            return None
        return title if isinstance(title, str) else None

    async def _recheck_window(self, ctx: _Ctx, index: int, decision: Decision, verdict: Verdict,
                              obs: Observation, point: tuple[int, int] | None,
                              point2: tuple[int, int] | None) -> tuple[Verdict, Observation] | None:
        """Right before acting: if the app is the judged one but its front window's title changed
        (a tab navigated while the model thought), look again and re-gate the same action on the
        fresh screen; a new confirmation is asked when the fresh verdict needs one the user hasn't
        given. An action aimed at a point can't be re-aimed, so it is skipped and the model looks
        again. Returns the verdict and observation to act on, or None when the step is over."""
        if self.front_title is None:
            return verdict, obs
        action = decision.action
        for _ in range(MAX_REGATES + 1):
            if not obs.window_title:
                return verdict, obs
            await self._pin(ctx, index, decision, verdict, obs)
            title = await self._read_title()
            if title is None or " ".join(title.split()) == " ".join(obs.window_title.split()):
                return verdict, obs
            log.info("the front window changed from %r to %r before acting; checking again",
                     obs.window_title, title)
            self.bus.emit("notice", message=f"The window changed to “{title}”, so I'm checking that step again.")
            if point is not None or point2 is not None:
                outcome = (f"error: the window changed (now “{title}”) before acting, so nothing was done; "
                           "look at the screen again")
                ctx.last_error = outcome
                self._record(ctx.turn, index, decision, verdict, outcome, ctx.timing)
                await self._error(ctx)
                return None
            fresh = await self._observe(ctx)
            fresh_verdict = self._gate(ctx, action, fresh, point, point2)
            if fresh_verdict.decision == "block":
                reason = "; ".join(fresh_verdict.reasons[:2]) or "not allowed"
                ctx.last_error = f"blocked: {reason}"
                self._record(ctx.turn, index, decision, fresh_verdict, f"blocked: {reason}", ctx.timing)
                await self._error(ctx, "I stopped because the next step isn't allowed: "
                                  + (fresh_verdict.reasons[0] if fresh_verdict.reasons else "it's blocked") + ".")
                return None
            if fresh_verdict.decision == "confirm":
                already = verdict.decision == "confirm" and verdict.prompt == fresh_verdict.prompt
                if not already:
                    await self._confirm(ctx, index, decision, fresh_verdict)
                verdict = fresh_verdict
            obs = fresh
        outcome = "error: the window kept changing, so nothing was done; look at the screen again"
        ctx.last_error = outcome
        self._record(ctx.turn, index, decision, verdict, outcome, ctx.timing)
        await self._error(ctx)
        return None

    async def _observe(self, ctx: _Ctx) -> Observation:
        try:
            return await self.observer.observe()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            spoken, detail, setup = friendly_observe_error(e)
            log.warning("screen observation failed: %s", detail)
            log.debug("observation traceback", exc_info=True)
            if setup:
                self.last_setup_error = detail
            self.bus.emit("error", message=detail)
            await self._end(ctx.turn, spoken)
            raise  # unreachable: _end raises

    async def _decide_or_error(self, ctx: _Ctx, obs: Observation, index: int) -> Decision | None:
        """Ask the model. Errors are recorded and counted; None means 'go to the next step'."""
        try:
            return await self._decide(obs, ctx.history, ctx.turn, ctx.skill_text)
        except ParseError as e:
            ctx.last_error = f"invalid reply: {e}"
            placeholder = Decision(thought="", action=Action(kind="wait", amount=0, reason="unusable model reply"))
            self._record(ctx.turn, index, placeholder, Verdict(decision="allow"), f"error: {ctx.last_error}",
                         ctx.timing)
            await self._error(ctx)
        except ModelMissing as e:
            self.last_setup_error = str(e)
            self.bus.emit("error", message=str(e))
            await self._end(ctx.turn, f"I need the {spoken_model_name(e.model)} model. Run ollama pull {e.model}.")
        except OllamaUnavailable as e:
            self.last_setup_error = str(e)
            self.bus.emit("error", message=str(e))
            await self._end(ctx.turn, MSG_UNAVAILABLE)
        except OllamaError as e:
            ctx.last_error = str(e)
            self.bus.emit("error", message=str(e))
            await self._error(ctx)
        return None

    async def _decide(self, obs: Observation, history: list[Turn], turn: Turn,
                      skill_text: str | None) -> Decision:
        names = self._skill_names()
        if names:
            try:
                return await self.brain.decide(obs, history, turn, skill_text, skill_names=names)
            except TypeError as e:
                if "skill_names" not in str(e):
                    raise
        return await self.brain.decide(obs, history, turn, skill_text)

    async def _load_skill(self, ctx: _Ctx, index: int, decision: Decision) -> None:
        action = decision.action
        verdict = Verdict(decision="allow")
        self._emit_step(index, decision, verdict, "", ctx.timing)
        skill = self.skills.get(action.text) if self.skills is not None else None
        if skill is None:
            ctx.last_error = f"there is no saved skill named {action.text!r}"
            self._record(ctx.turn, index, decision, verdict, f"error: {ctx.last_error}", ctx.timing)
            await self._error(ctx)
            return
        ctx.skill_text = skill.body
        ctx.turn.skill = skill.name
        self._record(ctx.turn, index, decision, verdict, f"ok: loaded skill {skill.name}; follow it", ctx.timing)

    # ---- confirmation -----------------------------------------------------------------
    async def _ask(self, verdict: Verdict) -> tuple[str, str, str, str]:
        """(outcome, new instruction or "", via, source) from the confirmer: `ask_ex` when it has
        one (the broker may extract the instruction itself; otherwise it is read from the answer
        text), else the plain yes/no `ask`. A missing `source` counts as hands-free (fails closed)."""
        c = self.confirmer
        if c is None:
            return "no", "", "", ""
        ask_ex = getattr(c, "ask_ex", None)
        if callable(ask_ex):
            ans = await ask_ex(verdict.prompt, detail=verdict.detail)
            outcome = str(getattr(ans, "outcome", "no") or "no")
            if hasattr(ans, "instruction"):
                instruction = str(ans.instruction or "")
            else:
                instruction = extract_new_instruction(str(getattr(ans, "text", "") or "")) or ""
            if outcome not in ("no", "unclear"):
                instruction = ""
            source = str(getattr(ans, "source", "voice_handsfree") or "voice_handsfree")
            return outcome, instruction, str(getattr(ans, "via", "") or ""), source
        ok = await c.ask(verdict.prompt)
        return ("yes" if ok else "no"), "", "", ""

    async def _confirm(self, ctx: _Ctx, index: int, decision: Decision, verdict: Verdict) -> None:
        """Ask for confirmation. Returns on yes; every other answer ends the turn (D2)."""
        self._set_state("confirming")
        outcome, instruction, via, source = await self._ask(verdict)
        if outcome == "yes":
            return
        turn = ctx.turn
        if outcome == "stop":
            self._record(turn, index, decision, verdict, "declined: the user said stop", ctx.timing)
            await self._end(turn, MSG_STOPPED, status="cancelled")
        if outcome == "cancelled":
            self._record(turn, index, decision, verdict, "declined: the confirmation was cancelled", ctx.timing)
            turn.status = "cancelled"
            raise _TurnOver
        if instruction and source in DELIBERATE_SOURCES:
            # D10: runs as a new turn through the normal gate (never pre-approved), said out loud first.
            self._record(turn, index, decision, verdict,
                         f"declined: the user said no and asked instead: {instruction}", ctx.timing)
            self._followup = instruction
            self.bus.emit("notice", message=f"New instruction: {instruction}")
            await self._end(turn, instead_line(instruction), status="done")
        if instruction:
            # Hands-free / wake-word answers are not a command channel (D10): nothing else runs.
            self._record(turn, index, decision, verdict,
                         f"declined: the user said no (an instruction heard via {source} was not acted on)",
                         ctx.timing)
            # A real question: the next utterance is its answer and the overlay shows its waiting card.
            await self._end(turn, MSG_ASK_INSTEAD, status="awaiting_reply")
        why = {"timeout": "no answer", "unclear": "unclear answer"}.get(outcome, "the user said no")
        self._record(turn, index, decision, verdict, f"declined: {why}" + (f" (via {via})" if via else ""),
                     ctx.timing)
        await self._end(turn, MSG_DECLINED, status="done")

    async def _still_same_target(self, ctx: _Ctx, index: int, decision: Decision, verdict: Verdict,
                                 obs: Observation, point: tuple[int, int] | None) -> bool:
        """After a confirmation (which can take many seconds) look again: the element under the
        approved point must still be the one that was gated, in the same app, or nothing is
        clicked. (Every kind is also focus-pinned right before it runs.)"""
        action = decision.action
        if action.kind not in POINTER_KINDS or action.kind == "scroll" or point is None:
            return True
        before = obs.element_at(*point) or obs.element(action.element)
        if before is None:
            return True
        await self._pin(ctx, index, decision, verdict, obs)
        fresh = await self._observe(ctx)
        now = fresh.element_at(*point)
        same_app = (fresh.frontmost_app or "").casefold() == (obs.frontmost_app or "").casefold()
        if same_app and now is not None and (now.label, now.role) == (before.label, before.role):
            return True
        outcome = ("error: the screen changed while waiting for the answer, so nothing was clicked; "
                   "look at the screen again")
        ctx.last_error = outcome
        self._record(ctx.turn, index, decision, verdict, outcome, ctx.timing)
        await self._error(ctx)
        return False

    # ---- execution -------------------------------------------------------------------
    async def _pin(self, ctx: _Ctx, index: int, decision: Decision, verdict: Verdict,
                   obs: Observation) -> None:
        """Focus pin (D7): the app in front must be the one the gate judged (the runtime re-activates
        it once if needed). Otherwise nothing runs: the step is recorded as skipped and the turn
        ends. A hook that fails counts as a mismatch (fail closed)."""
        hook = self.pin_focus
        if hook is None:
            return
        try:
            ok, front = await hook(obs.frontmost_app, getattr(obs, "frontmost_pid", None))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("could not check the app in front: %s", e)
            ok, front = False, None
        if ok:
            return
        self._record(ctx.turn, index, decision, verdict,
                     f"skipped: the app in front changed to {front or 'an unknown app'}", ctx.timing)
        await self._end(ctx.turn, MSG_FOCUS_CHANGED)

    async def _execute(self, ctx: _Ctx, index: int, decision: Decision, verdict: Verdict, obs: Observation,
                       point: tuple[int, int] | None, point2: tuple[int, int] | None) -> str:
        """Run the action on the executor; returns the outcome string. A stop waits for the OS
        action to end (bounded) and records it as interrupted; a fail-safe ends the turn."""
        action = decision.action
        await self._pin(ctx, index, decision, verdict, obs)
        inner = asyncio.ensure_future(self.executor.run(action, point, point2))
        try:
            result = await asyncio.shield(inner)
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if me is not None and me.cancelling():
                await self._interrupted(ctx, index, decision, verdict, inner)
                raise
            return "error: the action was interrupted"  # the executor cancelled itself
        except FailSafeTriggered:
            await self._failsafe(ctx, index, decision, verdict)
            raise  # unreachable: _failsafe raises
        except ActionError as e:
            if getattr(self.executor, "failsafe_tripped", False) is True:
                await self._failsafe(ctx, index, decision, verdict)
            return f"error: {e}"
        except Exception as e:
            if type(e).__name__ == "FailSafeException":
                await self._failsafe(ctx, index, decision, verdict)
            log.exception("executor failed")
            return f"error: {type(e).__name__}: {e}"
        if getattr(self.executor, "failsafe_tripped", False) is True:
            await self._failsafe(ctx, index, decision, verdict)
        return f"ok: {result}" if result and result != "ok" else "ok"

    async def _interrupted(self, ctx: _Ctx, index: int, decision: Decision, verdict: Verdict,
                           inner: asyncio.Future) -> None:
        """The turn was stopped while an OS action ran: wait for it to end and record honestly
        how far it got. An executor with ``cancel()`` (OS work in a worker thread) is signalled and
        awaited; a plain coroutine executor is cancelled like any other awaitable."""
        if callable(getattr(self.executor, "cancel", None)):
            self._cancel_executor()
        else:
            inner.cancel()
        deadline = time.monotonic() + EXEC_GRACE_S
        while not inner.done() and time.monotonic() < deadline:
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({inner}, timeout=max(0.0, deadline - time.monotonic()))
        if not inner.done():
            log.warning("the interrupted action did not end within %ss", EXEC_GRACE_S)
            inner.cancel()
            outcome = "interrupted: still running when the user stopped"
        elif inner.cancelled():
            outcome = "interrupted: stopped by the user"
        elif inner.exception() is not None:
            outcome = f"interrupted: {inner.exception()}"
        else:
            outcome = f"interrupted: it finished before the stop took effect ({inner.result()})"
        self._record(ctx.turn, index, decision, verdict, outcome, ctx.timing)

    async def _failsafe(self, ctx: _Ctx, index: int, decision: Decision, verdict: Verdict) -> None:
        """Corner fail-safe = kill switch: record, clear the executor flag, end the turn."""
        self._record(ctx.turn, index, decision, verdict, "cancelled: fail-safe triggered", ctx.timing)
        clear = getattr(self.executor, "clear_failsafe", None)
        if callable(clear):
            with contextlib.suppress(Exception):
                clear()
        self._stop_reason = "fail-safe"
        self.bus.emit("error", message="Stopped by the fail-safe: the mouse hit a screen corner.",
                      failsafe=True, handled=True)
        await self._end(ctx.turn, MSG_FAILSAFE, status="cancelled")

    # ---- repeat guard (DECISIONS D5) ---------------------------------------------------
    async def _check_stuck(self, ctx: _Ctx) -> None:
        """Right after decide(): ask the brain whether the turn is stuck (identical repeats with no
        visible effect, or several steps in a row that changed nothing; the model was already
        warned). If so, end the turn with a spoken explanation. Older brains only expose
        ``repeat_streak``."""
        reason = self._stuck_reason(ctx.turn)
        if reason:
            ctx.last_error = reason
            self.bus.emit("error", message=f"Stuck: {reason}.")
            spoken = ("I kept typing the same thing, so I stopped. Please check the text."
                      if "typed" in reason else
                      "I seem to be stuck: what I'm doing isn't changing the screen, so I stopped.")
            await self._end(ctx.turn, spoken)

    def _stuck_reason(self, turn: Turn) -> str | None:
        try:
            stop_reason = getattr(self.brain, "stop_reason", None)
            if callable(stop_reason):
                reason = stop_reason(turn)
                return reason if isinstance(reason, str) and reason else None
            streak_fn = getattr(self.brain, "repeat_streak", None)
            if callable(streak_fn) and (n := int(streak_fn(turn))) >= STUCK_STOP_AT:
                return f"the same step had no visible effect {n} times"
        except Exception:
            log.debug("stuck check failed", exc_info=True)
        return None
