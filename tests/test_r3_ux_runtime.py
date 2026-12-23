"""Round 3: confirmation-answer wording and the hands-free "what instead?" question (UX), speech
model warm-up notices and "Ready." (owner persona), and the executor wait only before acting (QA)."""
from __future__ import annotations

import asyncio
import pytest

from voice_agent import agent as agent_mod
from voice_agent import runtime as runtime_mod
from voice_agent.actions.fake import RecordingExecutor
from voice_agent.agent import MSG_ASK_INSTEAD, MSG_EXECUTOR_BUSY, instead_line
from voice_agent.audio.fake import FakeSTT
from voice_agent.runtime import MSG_READY, MSG_STT_LOADED, MSG_STT_LOADING, MSG_STT_STILL_LOADING

try:
    from tests.test_agent_e2e import Harness, act
    from tests.test_r1_runtime_agent import Answer, ReadyBrain, ScriptedConfirmer, confirm_harness
    from tests.test_runtime_ptt import make_rt
except ImportError:  # pragma: no cover
    from test_agent_e2e import Harness, act
    from test_r1_runtime_agent import Answer, ReadyBrain, ScriptedConfirmer, confirm_harness
    from test_runtime_ptt import make_rt


# ---- "Okay, I'll ... instead." --------------------------------------------------------------
@pytest.mark.parametrize("instruction,line", [
    ("send it to Priya instead", "Okay, I'll send it to Priya instead."),
    ("change the subject to Lunch on Friday instead", "Okay, I'll change the subject to Lunch on Friday instead."),
    ("send it to my boss", "Okay, I'll send it to your boss instead."),
    ("please reply to Sam instead.", "Okay, I'll reply to Sam instead."),
    ("Forward it to me", "Okay, I'll forward it to you instead."),
    ("the subject should be Lunch", "Okay, I'll do that instead: the subject should be Lunch."),
    ("", "Okay, I'll do that instead."),
])
def test_instead_line(instruction, line):
    assert instead_line(instruction) == line


async def test_ptt_instruction_is_said_in_first_person_and_runs():
    h = confirm_harness(Answer("no", "no, send it to Priya instead", source="ptt"),
                        script=[act("click", element=4), act("done", text="Sent to Priya.")])
    res = await h.say("send it")
    assert res.spoken[0] == "Okay, I'll send it to Priya instead."
    assert h.agent.conversation[-1].user == "send it to Priya instead"  # the user's words run, not the swap


# ---- hands-free "What would you like instead?" waits for the answer --------------------------
async def test_hands_free_instruction_ends_awaiting_reply():
    h = confirm_harness(Answer("no", "no, send it to Priya instead"), script=[act("click", element=4),
                                                                             act("done", text="x")])
    res = await h.say("send it")
    assert res.turn.reply == MSG_ASK_INSTEAD and res.turn.status == "awaiting_reply"
    assert h.agent.awaiting_reply
    assert h.bus.of_type("turn_end")[-1].data["status"] == "awaiting_reply"
    assert h.executor.actions == []


async def test_next_utterance_answers_the_what_instead_question():
    h = confirm_harness(Answer("no", "no, send it to Priya instead"),
                        script=[act("click", element=4), act("say", text="Okay."), act("done", text="x")])
    await h.say("send it")
    await h.say("send it to Priya")
    last = h.rec.user_texts(len(h.rec.chats) - 1)
    assert MSG_ASK_INSTEAD in last  # the question is in the history the answer is framed by


# ---- "Type a link to <host> here?" through the agent ------------------------------------------
async def test_typed_link_prompt_through_the_agent():
    h = Harness([act("type", element=3, text="See https://docs.google.com/document/d/"
                                             "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcdEFGH/edit"),
                 act("done", text="x")])
    h.agent.confirmer = ScriptedConfirmer(Answer("no"))
    await h.say("paste the doc link")
    assert h.agent.confirmer.asked[0][0] == "Type a link to docs.google.com here? The link includes extra data."


# ---- speech model warm-up -------------------------------------------------------------------
class SlowSTT(FakeSTT):
    def __init__(self, delay: float, fail: bool = False):
        super().__init__([])
        self.delay, self.fail, self.done = delay, fail, False

    async def warmup(self):
        await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("download failed")
        self.done = True


def _timeline(rt):
    order = []
    real_say = rt._say

    async def say(text):
        order.append(("say", text))
        await real_say(text)
    rt._say = say
    return order


def _notices(rt):
    return [e.data["message"] for e in rt.bus.of_type("notice")]


async def test_ready_waits_for_the_speech_model():
    stt = SlowSTT(0.05)
    rt = make_rt(stt=False)
    rt.stt = stt
    rt.brain = ReadyBrain()
    order = _timeline(rt)
    assert await rt.startup() == []
    assert stt.done and order[-1] == ("say", MSG_READY)
    notices = _notices(rt)
    assert notices.index(MSG_STT_LOADING) < notices.index(MSG_STT_LOADED) < notices.index(MSG_READY)


async def test_ready_after_a_bounded_wait_with_a_still_loading_notice(monkeypatch):
    monkeypatch.setattr(runtime_mod, "STT_READY_WAIT_S", 0.05)
    stt = SlowSTT(1.0)
    rt = make_rt(stt=False)
    rt.stt = stt
    rt.brain = ReadyBrain()
    assert await rt.startup() == []
    assert not stt.done and rt.ready and rt.tts.spoken[-1] == MSG_READY
    notices = _notices(rt)
    assert notices.index(MSG_STT_STILL_LOADING) < notices.index(MSG_READY)
    for t in list(rt._tasks):
        t.cancel()


async def test_speech_model_failure_is_shown_and_ready_still_comes():
    rt = make_rt(stt=False)
    rt.stt = SlowSTT(0.01, fail=True)
    rt.brain = ReadyBrain()
    assert await rt.startup() == []
    assert any("Loading the speech model failed" in e.data["message"] for e in rt.bus.of_type("error"))
    assert rt.tts.spoken[-1] == MSG_READY


async def test_no_stt_means_no_speech_notices():
    rt = make_rt(stt=False)
    rt.brain = ReadyBrain()
    await rt.startup()
    assert MSG_STT_LOADING not in _notices(rt)


# ---- QA: a pure question never waits on a stuck old action ------------------------------------
class Busy(RecordingExecutor):
    def __init__(self):
        super().__init__()
        self.waits = 0

    def wait_idle(self, timeout):
        self.waits += 1
        return False


async def test_pure_question_answers_while_an_old_action_is_stuck():
    ex = Busy()
    h = Harness([act("say", text="You're in Mail.")], executor=ex)
    res = await h.say("what's on my screen?")
    assert res.turn.status == "done" and res.spoken == ["You're in Mail."]
    assert ex.waits == 0


async def test_acting_turn_waits_once_and_refuses_when_still_busy():
    ex = Busy()
    h = Harness([act("scroll", amount=1), act("done", text="ok")], executor=ex)
    res = await h.say("scroll")
    assert res.turn.reply == MSG_EXECUTOR_BUSY and ex.actions == [] and ex.waits == 1


async def test_executor_checked_only_before_the_first_action():
    class Idle(Busy):
        def wait_idle(self, timeout):
            self.waits += 1
            return True

    ex = Idle()
    h = Harness([act("scroll", amount=1), act("scroll", amount=2), act("done", text="ok")], executor=ex)
    await h.say("scroll twice")
    assert ex.waits == 1 and len(ex.actions) == 2
    assert agent_mod.EXECUTOR_IDLE_WAIT_S == 5.0
