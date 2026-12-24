"""Round 2 (model loop, D13): no-progress guard, element folding, richer fingerprint, planner limits."""
from __future__ import annotations

import httpx
from PIL import Image, ImageDraw

from tests.test_r1_model_brain import ELEMENTS, FakeOllama, _act, _say, make, obs, record
from voice_agent.brain import NO_PROGRESS_STOP_AT, NO_PROGRESS_WARN_AT
from voice_agent.brain.budget import select_elements
from voice_agent.brain.prompts import element_line, render_elements
from voice_agent.config import Config
from voice_agent.models import Turn, UIElement
from voice_agent.screen.observer import FINGERPRINT_SIZE, fingerprint


# ---- no-progress guard ------------------------------------------------------------
async def test_alternating_no_op_steps_warn_then_stop():
    to = UIElement(id=3, role="text field", label="To", bbox=(200, 100, 400, 30))
    els = [*ELEMENTS, to]
    fake = FakeOllama([_act(kind="click", element=1 if i % 2 else 3) for i in range(8)])
    brain = make(fake)
    turn = Turn(user="x")
    for i in range(NO_PROGRESS_STOP_AT + 1):
        d = await brain.decide(obs("same", elements=els), [], turn)
        assert brain.repeat_streak(turn) == min(i, 1)  # never the same step twice in a row
        assert brain.no_progress_streak(turn) == i
        assert ("did not change the screen. What you are trying" in fake.text()) == (i >= NO_PROGRESS_WARN_AT)
        assert (brain.stop_reason(turn) is not None) == (i >= NO_PROGRESS_STOP_AT)
        if i == NO_PROGRESS_STOP_AT:
            assert "did not change the screen" in brain.stop_reason(turn)
        record(turn, d.action)


async def test_stop_reason_for_identical_repeats_comes_first():
    fake = FakeOllama([_act(kind="click", element=1)] * 6)
    brain = make(fake)
    turn = Turn(user="x")
    for _ in range(5):
        record(turn, (await brain.decide(obs("same"), [], turn)).action)
    await brain.decide(obs("same"), [], turn)
    assert brain.stop_reason(turn).startswith("the same step had no visible effect 5 times")


async def test_progress_resets_the_no_progress_streak():
    fake = FakeOllama([_act(kind="click", element=i % 2 + 1) for i in range(5)])
    brain = make(fake)
    turn = Turn(user="x")
    for fp in ("a", "a", "a", "b", "b"):
        record(turn, (await brain.decide(obs(fp), [], turn)).action)
    assert brain.no_progress_streak(turn) == 0  # step 4's effect isn't known yet
    await brain.decide(obs("b"), [], turn)
    assert brain.no_progress_streak(turn) == 2 and brain.stop_reason(turn) is None


# ---- element trimming -----------------------------------------------------------------
def dense_mail() -> list[UIElement]:
    els = [UIElement(id=0, role="button", label="Flag", bbox=(600, 80 + i * 17, 14, 14)) for i in range(50)]
    els += [UIElement(id=0, role="row", label=f"Sender {i} - Re: numbers", bbox=(200, 80 + i * 17, 380, 16))
            for i in range(70)]
    els += [UIElement(id=0, role="button", label=f"Tool {i}", bbox=(300 + i * 34, 40, 28, 24)) for i in range(14)]
    els.sort(key=lambda e: (e.bbox[1], e.bbox[0]))
    return [e.model_copy(update={"id": i}) for i, e in enumerate(els, 1)]


def test_identical_elements_are_folded_and_rows_kept():
    lines, unlisted = render_elements(dense_mail(), 120)
    text = "\n".join(lines)
    assert text.count('button "Flag"') == 4  # three listed plus the summary line
    assert '(+47 more identical button "Flag")' in text
    assert sum(1 for line in lines if " row " in line) == 70  # every message row is listed
    assert unlisted == 0  # 3 flags + 47 folded + 70 rows + 14 tools, within 120 listed


def test_folding_does_not_use_up_the_limit():
    picked = select_elements(dense_mail(), 20)
    assert len(picked) == 20
    assert sum(n for _, n in picked) == 47


def test_focused_duplicate_is_kept():
    els = [UIElement(id=i, role="button", label="Flag", bbox=(0, i * 20, 10, 10), focused=(i == 9))
           for i in range(1, 10)]
    kept = [e.id for e, _ in select_elements(els, 120)]
    assert 9 in kept and len(kept) == 3


def test_value_and_checked_shown_but_never_for_secure_fields():
    assert element_line(UIElement(id=1, role="text field", label="To", value="sam")) == '[1] text field "To" = "sam"'
    assert element_line(UIElement(id=2, role="checkbox", label="Remember me", checked=True)) == \
        '[2] checkbox "Remember me" (checked)'
    assert "hunter2" not in element_line(UIElement(id=3, role="text field", label="Password",
                                                  value="hunter2", secure=True))


# ---- fingerprint ---------------------------------------------------------------------------
def screen() -> Image.Image:
    img = Image.new("RGB", (1280, 831), (240, 240, 240))
    ImageDraw.Draw(img).rectangle((200, 100, 600, 130), outline=(0, 0, 0))
    return img


def test_fingerprint_counts_typed_text_and_ticks():
    img = screen()
    to = UIElement(id=1, role="text field", label="To", focused=True, value="")
    box = UIElement(id=2, role="checkbox", label="Remember", checked=False)
    fp = fingerprint(img, [to, box])
    assert fingerprint(img, [to.model_copy(update={"value": "s"}), box]) != fp
    assert fingerprint(img, [to, box.model_copy(update={"checked": True})]) != fp
    # an unfocused field's value and a secure field's value don't take part
    assert fingerprint(img, [to.model_copy(update={"focused": False, "value": "x"}), box]) == \
        fingerprint(img, [to.model_copy(update={"focused": False}), box])
    pw = UIElement(id=3, role="text field", label="Password", focused=True, secure=True)
    assert fingerprint(img, [pw.model_copy(update={"value": "a"})]) == fingerprint(img, [pw])


def test_fingerprint_ignores_the_menu_bar_strip():
    a, b = screen(), screen()
    ImageDraw.Draw(b).rectangle((1150, 0, 1270, 18), fill=(0, 0, 0))  # the clock changed
    assert fingerprint(a, [], skip_top_px=20) == fingerprint(b, [], skip_top_px=20)
    assert fingerprint(a, []) != fingerprint(b, [])


def test_fingerprint_thumbnail_size():
    # R3 (ML N1) went back to 64x40: typed text and ticks are caught by the AX terms instead
    assert FINGERPRINT_SIZE == (64, 40)


# ---- planner limits ---------------------------------------------------------------------
def test_planner_defaults():
    o = Config().ollama
    assert o.planner_num_predict == 1024 and o.planner_think is None


async def test_planner_uses_its_own_think_and_output_cap():
    fake = FakeOllama(["Mail inbox.", _act(kind="click", element=1)])
    await make(fake, planner_model="gpt-oss:20b").decide(obs(), [], Turn(user="x"))
    describe, planner = fake.chats
    assert describe["think"] is False and describe["options"]["num_predict"] == 320
    assert "think" not in planner and planner["options"]["num_predict"] == 1024


async def test_think_support_is_tracked_per_model():
    fake = FakeOllama(["Mail inbox.",
                       httpx.Response(400, json={"error": "qwen3:14b does not support thinking"}),
                       _act(kind="scroll", amount=2), "Other.", _say("ok")])
    brain = make(fake, planner_model="qwen3:14b", planner_think="low")
    turn = Turn(user="x")
    record(turn, (await brain.decide(obs("A"), [], turn)).action)
    await brain.decide(obs("B"), [], turn)
    planner_calls = [c for c in fake.chats if c["model"] == "qwen3:14b"]
    vision_calls = [c for c in fake.chats if c["model"] == "qwen3-vl:8b"]
    assert planner_calls[0]["think"] == "low" and all("think" not in c for c in planner_calls[1:])
    assert all(c["think"] is False for c in vision_calls)  # the vision model keeps think=false


async def test_length_cut_while_thinking_gets_its_own_correction():
    fake = FakeOllama([{"message": {"role": "assistant", "content": "", "thinking": "hmm " * 50},
                        "done_reason": "length"}, _say("ok")])
    await make(fake).decide(obs(), [], Turn(user="x"))
    assert "while thinking" in fake.chats[1]["messages"][-1]["content"]


# ---- retype guard (small models retype a finished request) ---------------------------
async def test_typing_the_same_text_again_warns_then_stops():
    from voice_agent.brain import RETYPE_STOP_AT, RETYPE_WARN_AT
    fake = FakeOllama([_act(kind="type", element=1, text="hello world") for _ in range(RETYPE_STOP_AT + 2)])
    brain = make(fake)
    turn = Turn(user="type hello world")
    for i in range(RETYPE_STOP_AT + 1):
        d = await brain.decide(obs(f"screen {i}"), [], turn)  # each step changes the screen
        assert brain.retype_streak(turn) == i
        assert ("you typed the same text" in fake.text()) == (i >= RETYPE_WARN_AT)
        assert (brain.stop_reason(turn) is not None) == (i >= RETYPE_STOP_AT)
        record(turn, d.action)


async def test_different_text_is_not_a_retype():
    fake = FakeOllama([_act(kind="type", element=1, text=f"line {i}") for i in range(4)])
    brain = make(fake)
    turn = Turn(user="x")
    for i in range(4):
        record(turn, (await brain.decide(obs(f"screen {i}"), [], turn)).action)
    assert brain.retype_streak(turn) == 1
    assert "you typed the same text" not in fake.text()
