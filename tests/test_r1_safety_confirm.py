"""Round-1 confirmation semantics (D2): strict answers, stop, new instructions, echo protection."""
from __future__ import annotations

import asyncio
import time

import pytest

from voice_agent.audio.fake import RecordingTTS
from voice_agent.confirm_broker import (
    REASK_TEXT,
    ConfirmAnswer,
    ConfirmationBroker,
    is_echo,
)
from voice_agent.events import EventBus
from voice_agent.safety.confirm import extra_instruction, parse_answer, parse_yes_no


# ---- parse_answer ----------------------------------------------------------------------
@pytest.mark.parametrize("text", [
    "not okay", "that's not correct", "absolutely not", "of course not", "certainly not",
    "definitely not", "no way", "don't", "not yet", "yes... actually no",
    "I said okay to the other thing, not this", "no, send it to Priya instead", "don't you dare",
    "nah", "never", "yes, no", "shouldn't you check first",
])
def test_any_negation_is_no(text):
    assert parse_answer(text) == "no"
    assert parse_yes_no(text) is False


@pytest.mark.parametrize("text", ["stop", "Stop!", "cancel", "abort", "never mind", "kill it",
                                  "no, stop", "cancel that please", "forget it"])
def test_stop_words(text):
    assert parse_answer(text) == "stop"
    assert parse_yes_no(text) is False


@pytest.mark.parametrize("text", [
    "yes but change the subject", "yes, though", "sure, but fix the typo in the subject first",
    "ok send it to Sam Park instead", "only if it's to Sam", "wait", "hmm", "hmm yes",
    "go ahead?", "Should I go ahead?", "what?", "yes I like it", "ok google", "yes to Sam Lee",
    "I'm not sure", "I don't know", "maybe", "Click Send in Mail?", "click send in mail",
    "send this message in slack", "Thank you.",
])
def test_hedges_conditions_questions_and_chatter_are_unclear(text):
    assert parse_answer(text) == "unclear"
    assert parse_yes_no(text) is None


@pytest.mark.parametrize("text", ["yes", "Yes.", "yeah go ahead", "sure, send it", "do it please",
                                  "ok", "okay, go for it", "yep", "absolutely", "sounds good",
                                  "yes delete it", "uh huh", "that's right"])
def test_clear_yes(text):
    assert parse_answer(text) == "yes"


@pytest.mark.parametrize("text,instruction", [
    ("no, send it to Priya instead", "send it to Priya"),
    ("yes but change the subject to Q4 numbers", "change the subject to Q4 numbers"),
    ("ok send it to Sam Park instead", "send it to Sam Park"),
    ("nope, use the work account", "use the work account"),
])
def test_extra_instruction(text, instruction):
    assert extra_instruction(text) == instruction


@pytest.mark.parametrize("text", ["no", "absolutely not", "don't do it", "not now", "no thanks",
                                  "I'm not sure", "what did you say?", "yes", "nope, not yet", "stop"])
def test_no_instruction(text):
    assert extra_instruction(text) is None


# ---- echo detection ----------------------------------------------------------------------
def test_is_echo():
    prompt = "Send this message in Slack?"
    assert is_echo("send this message in slack", [prompt])
    assert is_echo("message in slack", [prompt])
    assert is_echo("say yes or no", [REASK_TEXT])
    assert not is_echo("yes", [prompt, REASK_TEXT])
    assert not is_echo("yes send it", [prompt])
    assert not is_echo("no", [REASK_TEXT])


# ---- broker -------------------------------------------------------------------------------
def scripted_listen(answers: list[str], log: list | None = None):
    async def listen(seconds: float) -> str:
        if log is not None:
            log.append(("listen", time.monotonic()))
        return answers.pop(0) if answers else ""
    return listen


class TimedTTS(RecordingTTS):
    def __init__(self, log: list) -> None:
        super().__init__()
        self.log = log

    async def speak(self, text: str) -> None:
        await super().speak(text)
        self.log.append(("spoke", time.monotonic()))


def broker(answers, *, timeout_s=3.0, **kw) -> tuple[ConfirmationBroker, EventBus, RecordingTTS]:
    bus, tts = EventBus(), RecordingTTS()
    kw.setdefault("post_speech_s", 0)
    return ConfirmationBroker(bus, tts, scripted_listen(list(answers)), timeout_s, **kw), bus, tts


@pytest.mark.parametrize("answer,outcome", [("yes", "yes"), ("no", "no"), ("stop", "stop"),
                                            ("absolutely not", "no")])
async def test_ask_ex_outcomes(answer, outcome):
    b, bus, _ = broker([answer])
    res = await b.ask_ex("Send this email in Mail?", "keys cmd+shift+d")
    assert isinstance(res, ConfirmAnswer) and res.outcome == outcome and res.via == "voice"
    assert res.text == answer
    assert bus.of_type("confirm_request")[0].data["detail"] == "keys cmd+shift+d"
    assert bus.of_type("confirm_result")[0].data["outcome"] == outcome


async def test_stop_makes_ask_false():
    b, _, _ = broker(["stop"])
    assert await b.ask("Send?") is False


async def test_no_with_new_instruction_carries_it():
    b, _, _ = broker(["no, send it to Priya instead"])
    res = await b.ask_ex("Send this email in Mail?")
    assert res.outcome == "no" and res.instruction == "send it to Priya"


async def test_conditional_yes_is_unclear_with_instruction_and_no_reask():
    b, _, tts = broker(["sure, but fix the typo in the subject first"])
    res = await b.ask_ex("Send this email in Mail?")
    assert res.outcome == "unclear" and res.instruction.startswith("fix the typo")
    assert tts.spoken == ["Send this email in Mail?"]


async def test_unclear_twice_is_unclear():
    b, _, tts = broker(["huh", "hmm"])
    res = await b.ask_ex("Send?")
    assert res.outcome == "unclear" and tts.spoken == ["Send?", REASK_TEXT]


async def test_echo_of_prompt_is_ignored_then_real_answer_counts():
    b, _, _ = broker(["Send this email in Mail?", "no"])
    res = await b.ask_ex("Send this email in Mail?")
    assert res.outcome == "no"


async def test_echo_alone_never_approves():
    b, _, _ = broker(["send this email in mail", "this email in mail"], timeout_s=0.3)
    res = await b.ask_ex("Send this email in Mail?")
    assert res.outcome == "timeout"


async def test_listening_starts_after_speech_plus_delay_and_flushes_audio():
    log: list = []
    flushed: list = []
    bus = EventBus()
    b = ConfirmationBroker(bus, TimedTTS(log), scripted_listen(["yes"], log), timeout_s=3,
                           post_speech_s=0.35, flush_audio=lambda: flushed.append(time.monotonic()))
    assert (await b.ask_ex("Delete Q4 report.pdf?")).outcome == "yes"
    spoke = next(t for k, t in log if k == "spoke")
    listened = next(t for k, t in log if k == "listen")
    assert listened - spoke >= 0.34
    assert flushed and spoke < flushed[0] <= listened


async def test_resolve_answer_from_push_to_talk():
    bus = EventBus()
    b = ConfirmationBroker(bus, RecordingTTS(), None, timeout_s=3)

    async def answer_stop():
        while not bus.of_type("confirm_request"):
            await asyncio.sleep(0.005)
        rid = bus.of_type("confirm_request")[0].data["id"]
        assert b.resolve_answer(rid, "stop", "stop", via="voice") is True
        assert b.resolve(rid, True) is False

    task = asyncio.create_task(answer_stop())
    res = await b.ask_ex("Send?")
    await task
    assert res.outcome == "stop" and res.via == "voice"


async def test_overlay_yes_and_timeout_and_cancel_outcomes():
    bus = EventBus()
    b = ConfirmationBroker(bus, RecordingTTS(), None, timeout_s=0.05)
    assert (await b.ask_ex("Send?")).outcome == "timeout"
    b.timeout_s = 5
    t = asyncio.create_task(b.ask_ex("Send?"))
    await asyncio.sleep(0.01)
    b.cancel_all()
    assert (await t).outcome == "cancelled"
