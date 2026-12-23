"""Agent loop details: limits, feedback of blocked/error outcomes, skills, superseding, speech cleaning."""
from __future__ import annotations

import asyncio

import pytest

from voice_agent.actions.base import ActionError
from voice_agent.actions.fake import RecordingExecutor
from voice_agent.agent import (
    MSG_ERRORS,
    MSG_STEP_LIMIT,
    MSG_TIMEOUT,
    MSG_UNAVAILABLE,
    clean_speech,
    is_stop_utterance,
)
from voice_agent.brain.ollama import OllamaClient
from voice_agent.models import Observation, UIElement
from voice_agent.skills import Skill, SkillLibrary

try:
    from tests.stub_ollama import StubReply, refusing_transport
    from tests.test_agent_e2e import Harness, SlowExecutor, act
except ImportError:  # pragma: no cover
    from stub_ollama import StubReply, refusing_transport
    from test_agent_e2e import Harness, SlowExecutor, act


def password_screen() -> Observation:
    return Observation(frontmost_app="Safari", elements=[
        UIElement(id=1, role="secure text field", label="Password", bbox=(0, 0, 100, 20), focused=True, secure=True)])


async def test_blocked_is_fed_back_and_not_executed():
    h = Harness([act("type", text="hunter2"), act("say", text="Please type your password yourself.")],
                observations=[password_screen()])
    res = await h.say("log me in")
    assert h.executor.actions == []
    assert res.turn.steps[0].outcome.startswith("blocked:")
    assert "BLOCKED by safety rules" in h.rec.user_texts(1)
    assert res.turn.status == "done"


async def test_grounding_error_is_fed_back():
    h = Harness([act("click", element=42), act("click", element=4, risk="none"),
                 act("done", text="ok")], voice=["yes"])
    res = await h.say("click send")
    assert res.turn.steps[0].outcome.startswith("error: There is no element [42]")
    assert "FAILED (There is no element [42]" in h.rec.user_texts(1)
    assert h.executor.kinds == ["click"]


async def test_executor_error_recorded_and_continues():
    h = Harness([act("scroll", amount=3), act("done", text="Done scrolling.")],
                executor=RecordingExecutor(fail_kinds={"scroll"}))
    res = await h.say("scroll down")
    assert res.turn.steps[0].outcome == "error: simulated failure for scroll"
    assert res.turn.status == "done"


async def test_consecutive_executor_errors_end_turn():
    h = Harness([act("scroll", amount=3)] * 5, executor=RecordingExecutor(fail_kinds={"scroll"}),
                max_consecutive_errors=2)
    res = await h.say("scroll")
    assert res.turn.status == "failed" and res.spoken == [MSG_ERRORS] and len(res.turn.steps) == 2


async def test_error_counter_resets_after_success():
    h = Harness([act("click", element=99), act("click", element=99), act("click", element=1),
                 act("click", element=99), act("click", element=99), act("done", text="ok")],
                max_consecutive_errors=3)
    res = await h.say("click around")
    assert res.turn.status == "done"


async def test_max_steps():
    h = Harness([act("scroll", amount=1)] * 10, max_steps=3)
    res = await h.say("keep scrolling")
    assert res.turn.status == "failed" and res.spoken == [MSG_STEP_LIMIT]
    assert h.executor.kinds == ["scroll"] * 3


async def test_turn_timeout():
    h = Harness([act("open_app", text="Mail")], executor=SlowExecutor(), turn_timeout_s=0.1)
    res = await h.say("open mail")
    assert res.turn.status == "failed" and res.turn.reply == MSG_TIMEOUT
    assert h.tts.spoken == [MSG_TIMEOUT]


async def test_settle_delay(monkeypatch):
    h = Harness([act("scroll", amount=1), act("done", text="ok")], settle_ms=250)
    sleeps = []
    real_sleep = asyncio.sleep

    async def fake_sleep(s, *a, **k):
        sleeps.append(s)
        await real_sleep(0)

    monkeypatch.setattr("voice_agent.agent.asyncio.sleep", fake_sleep)
    await h.say("scroll")
    assert 0.25 in sleeps


async def test_wait_action_does_not_hit_executor():
    h = Harness([act("wait", amount=1), act("done", text="ok")])
    res = await h.say("wait a bit")
    assert h.executor.actions == [] and res.turn.steps[0].outcome == "ok"


@pytest.mark.parametrize("word", ["stop", "Cancel.", "never mind", "Stop!"])
async def test_stop_utterance_skips_model(word):
    h = Harness([act("say", text="should not be used")])
    res = await h.say(word)
    assert res.turn.status == "cancelled" and h.rec.chats == [] and h.tts.spoken == []
    assert h.agent.conversation == []


async def test_stop_utterance_clears_awaiting_reply():
    h = Harness([act("ask", text="Which file?"), act("say", text="Hello.")])
    await h.say("open the file")
    assert h.agent.awaiting_reply
    await h.say("never mind")
    assert not h.agent.awaiting_reply
    await h.say("hello")
    assert "You asked" not in h.rec.user_texts(1)


async def test_new_utterance_supersedes_running_turn():
    ex = SlowExecutor()
    h = Harness([act("open_app", text="Safari"), act("say", text="It's 3pm.")], executor=ex)
    first = asyncio.create_task(h.say("open safari"))
    await asyncio.wait_for(ex.started.wait(), 2)
    second = await asyncio.wait_for(h.say("what time is it"), 2)
    r1 = await first
    assert r1.turn.status == "cancelled"
    assert second.turn.status == "done" and second.spoken == ["It's 3pm."]
    assert [t.status for t in h.agent.conversation] == ["cancelled", "done"]


async def test_skill_trigger_injects_body(tmp_path):
    lib = SkillLibrary(tmp_path)
    lib.add(Skill("morning routine", ["good morning"], "Open Calendar and read my first meeting.", []))
    h = Harness([act("done", text="Your first meeting is at 9.")], skills=lib)
    res = await h.say("Good morning!")
    assert res.turn.skill == "morning routine"
    assert "Open Calendar and read my first meeting." in h.rec.user_texts(0)


async def test_run_skill_action(tmp_path):
    lib = SkillLibrary(tmp_path)
    lib.add(Skill("tidy desktop", [], "Move screenshots into the Screenshots folder.", []))
    h = Harness([act("run_skill", text="tidy desktop"), act("done", text="Tidied.")], skills=lib)
    res = await h.say("can you clean up my desktop")
    assert "Saved skills (use run_skill with the name): tidy desktop" in h.rec.user_texts(0)
    assert "Move screenshots into the Screenshots folder." in h.rec.user_texts(1)
    assert res.turn.skill == "tidy desktop" and res.turn.steps[0].outcome.startswith("ok: loaded skill")


async def test_run_unknown_skill_is_error(tmp_path):
    h = Harness([act("run_skill", text="nope"), act("done", text="ok")], skills=SkillLibrary(tmp_path))
    res = await h.say("run nope")
    assert res.turn.steps[0].outcome.startswith("error: there is no saved skill")


async def test_ollama_unavailable_ends_turn():
    h = Harness([])
    h.brain.client = OllamaClient(transport=refusing_transport())
    res = await h.say("hi")
    assert res.turn.status == "failed" and res.spoken == [MSG_UNAVAILABLE]
    assert h.bus.of_type("error")


async def test_model_missing_ends_turn():
    h = Harness([StubReply(404, error="model 'qwen3-vl:8b' not found")])
    res = await h.say("hi")
    assert res.turn.status == "failed" and "ollama pull qwen3-vl:8b" in res.spoken[0]


async def test_transient_ollama_error_counts_as_error():
    h = Harness([StubReply(500, error="busy"), act("done", text="ok")])
    res = await h.say("hi")
    assert res.turn.status == "done"


async def test_failsafe_cancels_turn():
    class FailSafeException(Exception):
        pass

    class CornerExecutor(RecordingExecutor):
        async def run(self, action, point=None, point2=None):
            raise FailSafeException("mouse in corner")

    h = Harness([act("scroll", amount=1)] * 3, executor=CornerExecutor())
    res = await h.say("scroll")
    assert res.turn.status == "cancelled"


async def test_action_error_message_reaches_model():
    class Picky(RecordingExecutor):
        async def run(self, action, point=None, point2=None):
            raise ActionError("Safari is not installed")

    h = Harness([act("open_app", text="Safari"), act("say", text="Safari isn't installed.")], executor=Picky())
    await h.say("open safari")
    assert "FAILED (Safari is not installed)" in h.rec.user_texts(1)


async def test_state_sequence_with_confirm():
    h = Harness([act("click", element=4), act("done", text="Sent.")], voice=["yes"])
    await h.say("send")
    assert h.states() == ["thinking", "confirming", "acting", "thinking", "speaking", "idle"]


async def test_crash_in_observer_fails_turn():
    class Broken:
        async def observe(self):
            raise RuntimeError("screen recording permission missing")

    h = Harness([act("done", text="ok")])
    h.agent.observer = Broken()
    res = await h.say("hi")
    assert res.turn.status == "failed" and h.bus.of_type("error")
    assert h.agent.state == "idle" and not h.agent.busy


@pytest.mark.parametrize("src,expected", [
    ("**Done!** I opened `Safari`.", "Done! I opened Safari."),
    ("# Summary\n- one\n- two", "Summary. one. two"),
    ("See [the docs](https://x.y) now", "See the docs now"),
    ("Here:\n```py\nprint(1)\n```\nok", "Here: ok"),
    ("", ""),
])
def test_clean_speech(src, expected):
    assert clean_speech(src) == expected


def test_is_stop_utterance():
    assert is_stop_utterance("Stop.") and is_stop_utterance("never mind")
    assert not is_stop_utterance("stop the music in Spotify")
