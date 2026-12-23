"""ConfirmationBroker: asks the user yes/no by voice and overlay, whichever answers first (D2).

Flow for one ``ask_ex(prompt, detail)``:

1. a request id is created and ``confirm_request {id, prompt, detail}`` is emitted (the overlay
   shows the spoken question, the technical detail and Yes/No);
2. the prompt is spoken through TTS;
3. echo protection: listening starts only after playback has finished plus ``post_speech_s``
   (350 ms), ``flush_audio()`` (when given) drops audio captured during playback, and a
   transcript that is near-identical to the agent's own words and does not start with an
   answer word is discarded and the broker listens again;
4. the answer is parsed strictly (``safety.confirm.parse_answer``): yes / no / stop resolve at
   once; a conditional answer that carries a new instruction ("yes but change the subject")
   resolves as "unclear" with that text; any other unclear answer gets one re-ask, then
   counts as "unclear". Silence (an empty transcript) leaves the decision to the overlay or
   the timeout;
5. ``resolve(id, approved, via)`` / ``resolve_answer(id, outcome, ...)`` from the overlay or
   push-to-talk wins if it comes first;
6. no answer within ``timeout_s`` (counted from the start of the request) is "timeout";
7. ``confirm_result {id, approved, via, outcome, text, source}`` is emitted exactly once.
   ``ConfirmAnswer.source`` says which channel answered ("ptt", "overlay", "voice_handsfree",
   "timeout", "cancelled"); only ``actionable_instruction`` (deliberate answers) may run (D10).

Cancelling the awaiting task (agent stop) or ``cancel_all()`` resolves pending requests as
"cancelled". ``ask()`` keeps the old boolean API: only "yes" is True.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from voice_agent.events import EventBus
from voice_agent.safety.confirm import extra_instruction, parse_answer

log = logging.getLogger("voice_agent.confirm")

Outcome = Literal["yes", "no", "stop", "timeout", "unclear", "cancelled"]
#: Which channel answered: push-to-talk or the overlay (the user acted deliberately), the
#: broker's own automatic listen (hands-free: anyone or anything near the mic), or nobody.
Source = Literal["ptt", "overlay", "voice_handsfree", "timeout", "cancelled"]
DELIBERATE_SOURCES: frozenset[str] = frozenset({"ptt", "overlay"})
#: Words that start a real answer; a transcript starting with one is never treated as echo.
ANSWER_WORDS = frozenset({"yes", "no", "yeah", "yep", "yup", "nope", "nah", "sure", "stop",
                          "cancel", "okay", "ok"})

REASK_TEXT = "Sorry, I missed that. Please say yes or no."
POST_SPEECH_S = 0.35
ECHO_OVERLAP = 0.8
MAX_ECHOES = 2

_WORD = re.compile(r"[\w']+", re.UNICODE)


@dataclass
class ConfirmAnswer:
    outcome: Outcome
    text: str = ""
    via: str = ""
    #: A new instruction inside a redirecting answer ("no, send it to Priya instead").
    instruction: str = ""
    source: Source = "timeout"

    @property
    def approved(self) -> bool:
        return self.outcome == "yes"

    @property
    def deliberate(self) -> bool:
        """The user answered on purpose (push-to-talk or overlay), not via the open mic."""
        return self.source in DELIBERATE_SOURCES

    @property
    def actionable_instruction(self) -> str:
        """The instruction to run as a new turn, only when the answer was deliberate (D10).
        A hands-free answer's instruction must not run: background speech is not the user."""
        return self.instruction if self.deliberate else ""


def _words(text: str) -> list[str]:
    return [w.strip("'") for w in _WORD.findall(text.casefold().replace("’", "'")) if w.strip("'")]


def is_echo(heard: str, spoken: list[str]) -> bool:
    """True when a transcript is near-identical to what the agent said (speaker echo): a
    contiguous piece of it (2+ words) or 3+ words of which over 80% are its words. A transcript
    that starts with an answer word ("yes send this email") is never echo (D10)."""
    h = _words(heard)
    if not h or h[0] in ANSWER_WORDS:
        return False
    joined = " " + " ".join(h) + " "
    for text in spoken:
        s = _words(text)
        if len(h) >= 2 and joined in " " + " ".join(s) + " ":
            return True
        if len(h) >= 3 and sum(w in s for w in h) / len(h) > ECHO_OVERLAP:
            return True
    return False


def _source_for(via: str) -> Source:
    if via in ("overlay", "timeout", "cancelled"):
        return via  # type: ignore[return-value]
    return "ptt"


class ConfirmationBroker:
    def __init__(self, bus: EventBus, tts, listen: Callable[[float], Awaitable[str]] | None = None,
                 timeout_s: float = 20.0, listen_s: float = 8.0, *,
                 post_speech_s: float = POST_SPEECH_S,
                 flush_audio: Callable[[], None] | None = None) -> None:
        self.bus = bus
        self.tts = tts
        self.listen = listen
        self.timeout_s = timeout_s
        self.listen_s = listen_s
        self.post_speech_s = post_speech_s
        self.flush_audio = flush_audio
        self._pending: dict[str, asyncio.Future[ConfirmAnswer]] = {}

    @property
    def pending(self) -> list[str]:
        return list(self._pending)

    # ---- answering ------------------------------------------------------------------
    def resolve(self, request_id: str, approved: bool, via: str = "overlay") -> bool:
        """Answer a pending request yes/no. Returns False if it is unknown or already answered."""
        return self.resolve_answer(request_id, "yes" if approved else "no", via=via)

    def resolve_answer(self, request_id: str, outcome: Outcome, text: str = "",
                       via: str = "voice", source: Source | None = None) -> bool:
        """Answer with a full outcome (e.g. "stop" from push-to-talk). False if not pending.

        Called from outside (the overlay, or the runtime's push-to-talk handler) the source is
        "overlay" for via="overlay" and "ptt" otherwise; the broker's own listen passes
        source="voice_handsfree"."""
        fut = self._pending.get(request_id)
        if fut is None or fut.done():
            return False
        src: Source = source or _source_for(via)
        instruction = extra_instruction(text) if outcome in ("no", "unclear") else None
        fut.set_result(ConfirmAnswer(outcome, text, via, instruction or "", src))
        return True

    def cancel_all(self) -> None:
        for rid in list(self._pending):
            self.resolve_answer(rid, "cancelled", via="cancelled", source="cancelled")

    # ---- voice --------------------------------------------------------------------
    def _open(self, rid: str) -> bool:
        fut = self._pending.get(rid)
        return fut is not None and not fut.done()

    async def _speak(self, text: str) -> None:
        if self.tts is None:
            return
        try:
            await self.tts.speak(text)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # TTS failure must not break confirmation
            log.warning("TTS failed while confirming: %s", e)

    async def _after_speech(self) -> None:
        """Let the speaker fall silent, then drop whatever the mic caught meanwhile."""
        if self.post_speech_s > 0:
            await asyncio.sleep(self.post_speech_s)
        if self.flush_audio is not None:
            try:
                self.flush_audio()
            except Exception as e:
                log.warning("could not flush captured audio: %s", e)

    async def _hear(self) -> str | None:
        try:
            return await self.listen(self.listen_s)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("listening for a yes/no failed: %s", e)
            return None

    async def _voice(self, rid: str, prompt: str) -> None:
        await self._speak(prompt)
        if self.listen is None:
            return
        spoken, just_spoke, reasked, echoes = [prompt], True, False, 0
        while self._open(rid):
            if just_spoke:
                await self._after_speech()
                just_spoke = False
            heard = await self._hear()
            if not (heard or "").strip():
                return  # silence or failure: overlay or timeout decides
            if is_echo(heard, spoken):
                echoes += 1
                if echoes > MAX_ECHOES:
                    return
                log.info("ignored a transcript that echoes the prompt")
                continue
            outcome = parse_answer(heard)
            if outcome != "unclear" or extra_instruction(heard) or reasked:
                self.resolve_answer(rid, outcome, heard, "voice", source="voice_handsfree")
                return
            reasked = just_spoke = True
            await self._speak(REASK_TEXT)
            spoken.append(REASK_TEXT)

    # ---- asking -------------------------------------------------------------------
    async def ask_ex(self, prompt: str, detail: str = "") -> ConfirmAnswer:
        loop = asyncio.get_running_loop()
        rid = uuid.uuid4().hex[:12]
        fut: asyncio.Future[ConfirmAnswer] = loop.create_future()
        self._pending[rid] = fut
        self.bus.emit("confirm_request", id=rid, prompt=prompt, detail=detail)
        voice = asyncio.create_task(self._voice(rid, prompt))
        answer = ConfirmAnswer("timeout", via="timeout")
        try:
            answer = await asyncio.wait_for(asyncio.shield(fut), self.timeout_s)
        except TimeoutError:
            pass
        except asyncio.CancelledError:
            answer = ConfirmAnswer("cancelled", via="cancelled", source="cancelled")
            raise
        finally:
            if not fut.done():
                fut.set_result(answer)
            self._pending.pop(rid, None)
            voice.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await voice
            self.bus.emit("confirm_result", id=rid, approved=answer.approved, via=answer.via,
                          outcome=answer.outcome, text=answer.text, source=answer.source)
        return answer

    async def ask(self, prompt: str, detail: str = "") -> bool:
        return (await self.ask_ex(prompt, detail)).approved
