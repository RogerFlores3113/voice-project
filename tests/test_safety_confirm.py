"""Strict yes/no parsing and the ConfirmationBroker."""
from __future__ import annotations

import asyncio

import pytest

from voice_agent.audio.fake import RecordingTTS
from voice_agent.confirm_broker import REASK_TEXT, ConfirmationBroker
from voice_agent.events import EventBus
from voice_agent.safety.confirm import parse_yes_no


@pytest.mark.parametrize("text", [
    "yes", "Yes.", "yeah go ahead", "yep", "sure, send it", "do it", "confirm", "please do",
    "OK", "okay", "go ahead", "Yes please!", "absolutely", "sounds good", "yup, do it",
])
def test_yes(text):
    assert parse_yes_no(text) is True


@pytest.mark.parametrize("text", [
    "no", "No.", "nope", "don't", "do not send it", "stop", "cancel",
    "not yet", "yes... actually no", "yeah no", "no, don't do it", "never mind", "Don’t",
])
def test_no(text):
    assert parse_yes_no(text) is False


@pytest.mark.parametrize("text", [
    "", "   ", None, "maybe", "what?", "huh", "I'm not sure", "I think so", "what did you say",
    "probably yes", "the weather is nice",
    # D2: waiting is a hedge, not a no (the broker re-asks)
    "wait", "hold on",
])
def test_unclear(text):
    assert parse_yes_no(text) is None


def test_no_false_yes_from_substrings():
    # "yesterday" / "sureness" / "okayish" must not read as yes
    assert parse_yes_no("yesterday") is None
    assert parse_yes_no("knock knock") is None


# ---- broker ------------------------------------------------------------------
def make_listen(answers: list[str], delay: float = 0.0):
    calls: list[float] = []

    async def listen(seconds: float) -> str:
        calls.append(seconds)
        if delay:
            await asyncio.sleep(delay)
        return answers.pop(0) if answers else ""

    listen.calls = calls  # type: ignore[attr-defined]
    return listen


async def test_voice_yes():
    bus, tts = EventBus(), RecordingTTS()
    b = ConfirmationBroker(bus, tts, make_listen(["yeah go ahead"]), timeout_s=2)
    assert await b.ask("Click Send in Mail?", "click element 2 button 'Send'") is True
    assert tts.spoken == ["Click Send in Mail?"]
    req, res = bus.of_type("confirm_request"), bus.of_type("confirm_result")
    assert len(req) == 1 and len(res) == 1
    assert req[0].data["detail"] == "click element 2 button 'Send'"
    assert res[0].data == {"id": req[0].data["id"], "approved": True, "via": "voice",
                           "outcome": "yes", "text": "yeah go ahead", "source": "voice_handsfree"}
    assert b.pending == []


async def test_voice_no():
    bus = EventBus()
    b = ConfirmationBroker(bus, RecordingTTS(), make_listen(["no"]), timeout_s=2)
    assert await b.ask("Send?") is False
    assert bus.of_type("confirm_result")[0].data["via"] == "voice"


async def test_voice_unclear_then_no():
    bus, tts = EventBus(), RecordingTTS()
    listen = make_listen(["what?", "nope"])
    b = ConfirmationBroker(bus, tts, listen, timeout_s=2)
    assert await b.ask("Send?") is False
    assert tts.spoken == ["Send?", REASK_TEXT]
    assert len(listen.calls) == 2


async def test_voice_unclear_twice_is_no():
    bus = EventBus()
    b = ConfirmationBroker(bus, RecordingTTS(), make_listen(["maybe", "hmm"]), timeout_s=2)
    assert await b.ask("Send?") is False
    assert bus.of_type("confirm_result")[0].data == {**bus.of_type("confirm_result")[0].data,
                                                     "approved": False, "via": "voice"}


async def test_voice_unclear_then_yes():
    b = ConfirmationBroker(EventBus(), RecordingTTS(), make_listen(["huh?", "yes"]), timeout_s=2)
    assert await b.ask("Send?") is True


async def test_overlay_wins_if_first():
    bus = EventBus()
    b = ConfirmationBroker(bus, RecordingTTS(), make_listen(["no"], delay=0.5), timeout_s=3)

    async def click_yes():
        while not bus.of_type("confirm_request"):
            await asyncio.sleep(0.005)
        rid = bus.of_type("confirm_request")[0].data["id"]
        assert b.resolve(rid, True, "overlay") is True
        assert b.resolve(rid, False, "overlay") is False  # already answered

    clicker = asyncio.create_task(click_yes())
    assert await b.ask("Send?") is True
    await clicker
    assert bus.of_type("confirm_result")[0].data["via"] == "overlay"


async def test_timeout_is_no():
    bus = EventBus()
    b = ConfirmationBroker(bus, RecordingTTS(), None, timeout_s=0.05)
    assert await b.ask("Send?") is False
    assert bus.of_type("confirm_result")[0].data["via"] == "timeout"


async def test_silence_waits_for_timeout():
    bus = EventBus()
    b = ConfirmationBroker(bus, RecordingTTS(), make_listen([""]), timeout_s=0.1)
    assert await b.ask("Send?") is False
    assert bus.of_type("confirm_result")[0].data["via"] == "timeout"


async def test_cancel_all_and_task_cancel():
    bus = EventBus()
    b = ConfirmationBroker(bus, RecordingTTS(), None, timeout_s=5)
    t = asyncio.create_task(b.ask("Delete?"))
    await asyncio.sleep(0.01)
    b.cancel_all()
    assert await t is False
    assert bus.of_type("confirm_result")[-1].data["via"] == "cancelled"

    t2 = asyncio.create_task(b.ask("Delete?"))
    await asyncio.sleep(0.01)
    t2.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t2
    assert bus.of_type("confirm_result")[-1].data == {**bus.of_type("confirm_result")[-1].data,
                                                      "approved": False, "via": "cancelled"}
    assert b.pending == []


async def test_resolve_unknown_id():
    b = ConfirmationBroker(EventBus(), RecordingTTS(), None, timeout_s=1)
    assert b.resolve("nope", True) is False


async def test_tts_failure_does_not_break():
    class BadTTS:
        name = "bad"

        async def speak(self, text):
            raise RuntimeError("no audio device")

        async def stop(self):
            pass

    b = ConfirmationBroker(EventBus(), BadTTS(), make_listen(["yes"]), timeout_s=1)
    assert await b.ask("Send?") is True
