"""Round 1 (model loop): Brain and OllamaClient behaviour that the reviews asked for.

Uses a small httpx.MockTransport that returns full Ollama responses, so tests can set
`thinking`, `done_reason` and metrics, which the shared stub does not.
"""
from __future__ import annotations

import io
import json
from typing import Any

import httpx
import pytest
from PIL import Image

from voice_agent.brain import STUCK_STOP_AT, STUCK_WARN_AT, Brain
from voice_agent.brain.ollama import OllamaClient, OllamaError
from voice_agent.config import Config
from voice_agent.models import Action, Observation, StepRecord, Turn, UIElement, Verdict


class FakeOllama:
    """Scripted Ollama: each /api/chat pops a reply (dict = full response, str = content)."""

    def __init__(self, replies: list[Any] = (), models: list[str] = ("qwen3-vl:8b",),
                 show: dict[str, list[str]] | None = None, down: bool = False) -> None:
        self.replies = list(replies)
        self.models = list(models)
        self.show = show
        self.down = down
        self.requests: list[dict] = []

    @property
    def chats(self) -> list[dict]:
        return [r["json"] for r in self.requests if r["path"] == "/api/chat"]

    def text(self, i: int = -1) -> str:
        return "\n".join(m["content"] for m in self.chats[i]["messages"] if m["role"] == "user")

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        body = json.loads(request.content) if request.content else None
        self.requests.append({"path": request.url.path, "json": body})
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": m} for m in self.models]})
        if request.url.path == "/api/show":
            if self.show is None:
                return httpx.Response(404, json={"error": "not found"})
            return httpx.Response(200, json={"capabilities": self.show.get(body["model"], [])})
        reply = self.replies.pop(0) if self.replies else _say("done")
        if callable(reply):
            reply = reply(body)
        if isinstance(reply, httpx.Response):
            return reply
        if isinstance(reply, str):
            reply = {"message": {"role": "assistant", "content": reply}, "done_reason": "stop"}
        return httpx.Response(200, json={"model": body["model"], "done": True, **reply})


def _say(text: str) -> str:
    return json.dumps({"thought": "", "action": {"kind": "say", "text": text}})


def _act(**action: Any) -> str:
    return json.dumps({"thought": "", "action": action})


def make(fake: FakeOllama, **ollama: Any) -> Brain:
    cfg = Config()
    for k, v in ollama.items():
        setattr(cfg.ollama, k, v)
    return Brain(cfg, OllamaClient(transport=httpx.MockTransport(fake.handler)), platform="darwin")


def png(size: tuple[int, int]) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 200, 200)).save(buf, format="PNG")
    return buf.getvalue()


ELEMENTS = [UIElement(id=1, role="button", label="Compose", bbox=(10, 10, 80, 24)),
            UIElement(id=2, role="button", label="Send", bbox=(700, 60, 60, 24))]


def obs(fp: str = "", **kw: Any) -> Observation:
    base = dict(screenshot_png=b"\x89PNGfake", screen_size=(1440, 900), image_size=(1280, 800),
                frontmost_app="Mail", window_title="Inbox", elements=ELEMENTS, fingerprint=fp)
    base.update(kw)
    return Observation(**base)


def record(turn: Turn, action: Action, outcome: str = "ok") -> None:
    turn.steps.append(StepRecord(index=len(turn.steps), action=action,
                                 verdict=Verdict(decision="allow"), outcome=outcome))


# ---- client ------------------------------------------------------------------------
async def test_chat_never_returns_thinking_as_content():
    fake = FakeOllama([{"message": {"role": "assistant", "content": "", "thinking": 'Option A {"kind": "click"}'},
                        "done_reason": "stop"}])
    c = OllamaClient(transport=httpx.MockTransport(fake.handler))
    assert await c.chat("m", [{"role": "user", "content": "x"}]) == ""


async def test_chat_full_metrics():
    fake = FakeOllama([{"message": {"role": "assistant", "content": "hi"}, "done_reason": "length",
                        "prompt_eval_count": 1200, "eval_count": 40, "total_duration": 2_500_000_000}])
    r = await OllamaClient(transport=httpx.MockTransport(fake.handler)).chat_full("m", [], think=False)
    assert (r.content, r.done_reason, r.prompt_tokens, r.output_tokens, r.total_ms) == ("hi", "length", 1200, 40, 2500)
    assert fake.chats[0]["think"] is False


async def test_capabilities():
    fake = FakeOllama(show={"qwen3-vl:8b": ["completion", "vision"]})
    c = OllamaClient(transport=httpx.MockTransport(fake.handler))
    assert await c.capabilities("qwen3-vl:8b") == {"completion", "vision"}
    assert await OllamaClient(transport=httpx.MockTransport(FakeOllama().handler)).capabilities("x") is None


# ---- think / output cap / unusable replies ---------------------------------------------------
async def test_decide_sends_think_false_and_output_cap():
    fake = FakeOllama([_say("Hi.")])
    brain = make(fake)
    await brain.decide(obs(), [], Turn(user="hi"))
    req = fake.chats[0]
    assert req["think"] is False and req["options"]["num_predict"] == 512
    assert req["keep_alive"] == "30m"
    assert brain.last_stats["model"] == "qwen3-vl:8b" and "total_ms" in brain.last_stats


async def test_reasoning_only_reply_is_retried_not_parsed():
    thinking = 'Option A: {"thought":"","action":{"kind":"click","element":1}} no wait'
    fake = FakeOllama([{"message": {"role": "assistant", "content": "", "thinking": thinking}, "done_reason": "stop"},
                       _act(kind="click", element=2)])
    d = await make(fake).decide(obs(), [], Turn(user="send it"))
    assert d.action.element == 2  # the draft in the reasoning (element 1) was never used
    assert "hidden reasoning" in fake.chats[1]["messages"][-1]["content"]


async def test_cut_off_reply_is_retried():
    fake = FakeOllama([{"message": {"role": "assistant", "content": '{"thought": "very long'}, "done_reason": "length"},
                       _say("Done.")])
    d = await make(fake).decide(obs(), [], Turn(user="hi"))
    assert d.action.kind == "say"
    assert "cut off" in fake.chats[1]["messages"][-1]["content"]


async def test_model_without_thinking_support_falls_back():
    fake = FakeOllama([httpx.Response(400, json={"error": '"llava" does not support thinking'}),
                       _say("Hi."), _say("Again.")])
    brain = make(fake)
    assert (await brain.decide(obs(), [], Turn(user="hi"))).action.text == "Hi."
    assert fake.chats[0]["think"] is False and "think" not in fake.chats[1]
    await brain.decide(obs(), [], Turn(user="hi"))
    assert "think" not in fake.chats[2]  # remembered


async def test_other_errors_are_not_swallowed():
    fake = FakeOllama([httpx.Response(500, json={"error": "out of memory"})])
    with pytest.raises(OllamaError, match="out of memory"):
        await make(fake).decide(obs(), [], Turn(user="hi"))


# ---- coordinates and image -----------------------------------------------------------------
async def test_pixels_mode_sends_the_size_the_model_sees():
    fake = FakeOllama([_say("ok")])
    brain = make(fake, vision_model="qwen2.5vl:7b")
    await brain.decide(obs(screenshot_png=png((1280, 831)), image_size=(1280, 831)), [], Turn(user="hi"))
    import base64
    sent = Image.open(io.BytesIO(base64.b64decode(fake.chats[0]["messages"][-1]["images"][0])))
    assert sent.size == (1232, 784)
    assert "Attached screenshot: 1232x784 px." in fake.text()


async def test_norm1000_prompt_never_mentions_pixel_size():
    fake = FakeOllama([_say("ok")])
    await make(fake).decide(obs(screenshot_png=png((1280, 800))), [], Turn(user="hi"))
    assert "1280x800" not in fake.text() and " px" not in fake.text()
    assert "0..1000" in fake.chats[0]["messages"][0]["content"]


async def test_schema_is_narrowed_to_this_step():
    fake = FakeOllama([_say("ok"), _say("ok")])
    brain = make(fake)
    await brain.decide(obs(), [], Turn(user="hi"))
    action = fake.chats[0]["format"]["properties"]["action"]["properties"]
    assert action["element"]["enum"] == [1, 2]
    assert "run_skill" not in action["kind"]["enum"] and "applescript" in action["kind"]["enum"]
    brain.platform = "linux"
    await brain.decide(obs(), [], Turn(user="hi"), skill_names=["tidy"])
    kinds = fake.chats[1]["format"]["properties"]["action"]["properties"]["kind"]["enum"]
    assert "applescript" not in kinds and "shortcut" not in kinds and "run_skill" in kinds


# ---- step history ------------------------------------------------------------------
async def test_history_names_targets_and_screen_changes():
    fake = FakeOllama([_act(kind="click", element=2), _act(kind="click", element=2), _say("ok")])
    brain = make(fake)
    turn = Turn(user="send it")
    d1 = await brain.decide(obs("A"), [], turn)
    record(turn, d1.action)
    # the screen changed and the ids were renumbered: Send is now [5]
    renumbered = [ELEMENTS[0], UIElement(id=5, role="button", label="Send", bbox=(700, 60, 60, 24))]
    d2 = await brain.decide(obs("B", elements=renumbered), [], turn)
    assert d2.action.element == 2  # stale id the model reused; it isn't [2] any more
    record(turn, d2.action, "error: There is no element [2] on the screen")
    await brain.decide(obs("B", elements=renumbered), [], turn)
    text = fake.text(2)
    assert '1. click button "Send" -> ok, screen changed' in text
    assert "2. click element [2] (not on screen) -> FAILED" in text
    assert "click [2]" not in text


async def test_unknown_fingerprint_says_nothing_about_the_screen():
    fake = FakeOllama([_act(kind="click", element=1), _say("ok")])
    brain = make(fake)
    turn = Turn(user="x")
    record(turn, (await brain.decide(obs(""), [], turn)).action)
    await brain.decide(obs(""), [], turn)
    assert '1. click button "Compose" -> ok\n' in fake.text(1) + "\n"


async def test_earlier_turns_have_no_ids():
    fake = FakeOllama([_act(kind="click", element=2), _say("ok")])
    brain = make(fake)
    prev = Turn(user="send it")
    record(prev, (await brain.decide(obs("A"), [], prev)).action)
    prev.reply, prev.status = "Sent.", "done"
    await brain.decide(obs("B"), [prev], Turn(user="thanks"))
    turn_part = fake.chats[1]["messages"][1]["content"]
    assert 'Actions: click button "Send" (ok)' in turn_part and "[2]" not in turn_part


async def test_repeat_guard_warns_then_signals_stop():
    fake = FakeOllama([_act(kind="click", element=1)] * 6)
    brain = make(fake)
    turn = Turn(user="open it")
    for i in range(STUCK_STOP_AT + 1):
        d = await brain.decide(obs("same"), [], turn)
        assert brain.repeat_streak(turn) == i  # checked right after decide(), as the agent does
        assert ("Warning: you did" in fake.text()) == (i >= STUCK_WARN_AT)
        record(turn, d.action)
    assert 'Warning: you did the same step (click button "Compose") 5 times in a row' in fake.text()


async def test_repeat_streak_resets_when_the_screen_changes():
    fake = FakeOllama([_act(kind="click", element=1)] * 4)
    brain = make(fake)
    turn = Turn(user="x")
    for fp in ("a", "a", "b", "b"):
        record(turn, (await brain.decide(obs(fp), [], turn)).action)
    assert brain.repeat_streak(turn) == 0  # the last step's after-screen is unknown yet
    await brain.decide(obs("b"), [], turn)
    assert brain.repeat_streak(turn) == 2  # steps 3-4; step 2 changed the screen


# ---- prompt rules -----------------------------------------------------------------
async def test_decline_ends_the_task_in_prompt():
    fake = FakeOllama([_say("ok")])
    turn = Turn(user="send it")
    record(turn, Action(kind="click", element=2), "declined: the user said no")
    await make(fake).decide(obs(), [], turn)
    system, text = fake.chats[0]["messages"][0]["content"], fake.text()
    assert "choose another way" not in system
    assert "the task ends" in system and "Only continue if the user gives a new instruction" in system
    assert "DECLINED by the user (not done). The task ends here" in text


def test_spoken_style_rules():
    from voice_agent.brain.prompts import system_prompt
    sp = system_prompt("norm1000", "darwin")
    assert "under 25 words" in sp and "no key names or code" in sp and "Sam Lee or Sam Park?" in sp


async def test_answer_to_question_is_not_repeated():
    fake = FakeOllama([_say("ok")])
    prev = Turn(user="email Sam", reply="Which Sam?", status="awaiting_reply")
    await make(fake).decide(obs(), [prev], Turn(user="Sam Lee"))
    assert fake.text().count("Which Sam?") == 1


# ---- budget -------------------------------------------------------------------------
async def test_prompt_is_trimmed_to_fit_num_ctx():
    many = [UIElement(id=i, role="link", label=f"A fairly long web link label number {i} " * 2,
                      bbox=(0, i, 10, 1)) for i in range(1, 301)]
    many[200] = many[200].model_copy(update={"focused": True, "role": "text field", "label": "Search"})
    fake = FakeOllama([_say("ok")])
    brain = make(fake, num_ctx=4096)
    brain.cfg.screen.prompt_max_elements = 300
    history = [Turn(user=f"question {i}", reply="x" * 400, status="done") for i in range(6)]
    await brain.decide(obs(elements=many, screenshot_png=png((1280, 800))), history, Turn(user="hi"))
    msgs = fake.chats[0]["messages"]
    chars = sum(len(m["content"]) for m in msgs)
    assert chars / 3.5 < 4096 - 512 - 1000  # room for output and the image
    text = fake.text()
    assert "[201] text field \"Search\" (focused)" in text  # the focused field survives
    assert "more not listed" in text
    assert "You are a voice assistant" in msgs[0]["content"]  # system prompt intact


async def test_prompt_element_cap_from_config():
    many = [UIElement(id=i, role="button", label=f"b{i}", bbox=(0, i, 10, 1)) for i in range(1, 200)]
    fake = FakeOllama([_say("ok")])
    await make(fake).decide(obs(elements=many), [], Turn(user="hi"))
    assert "(+79 more not listed)" in fake.text()


# ---- two-model mode -----------------------------------------------------------------
async def test_planner_is_not_told_it_sees_a_screenshot():
    fake = FakeOllama(["Mail inbox. Send [2].", _act(kind="click", element=2)])
    await make(fake, planner_model="qwen3:14b").decide(obs(), [], Turn(user="send"))
    planner = fake.chats[1]
    system = planner["messages"][0]["content"]
    assert "you see a screenshot" not in system and "You cannot see their screen" in system
    assert "attached image" not in system
    assert not any(m.get("images") for m in planner["messages"])


async def test_description_is_reused_while_the_screen_is_unchanged():
    fake = FakeOllama(["Mail inbox.", _act(kind="scroll", amount=3), _say("ok"), "Other screen.", _say("ok")])
    brain = make(fake, planner_model="qwen3:14b")
    turn = Turn(user="x")
    record(turn, (await brain.decide(obs("A"), [], turn)).action)
    await brain.decide(obs("A"), [], turn)
    assert len(fake.chats) == 3  # describe, plan, plan (no second describe)
    await brain.decide(obs("B"), [], turn)
    assert len(fake.chats) == 5 and brain.last_description == "Other screen."


# ---- warm-up and readiness ------------------------------------------------------------
async def test_warmup_loads_with_keep_alive_and_num_ctx():
    fake = FakeOllama(['{"ignored": 1}', '{"ignored": 2}'])
    brain = make(fake, planner_model="qwen3:14b", keep_alive=-1)
    assert await brain.warmup() is True
    loads = fake.chats
    assert [r["model"] for r in loads] == ["qwen3-vl:8b", "qwen3:14b"]
    assert all(r["messages"] == [] and r["keep_alive"] == -1 and r["options"] == {"num_ctx": 8192}
               for r in loads)


async def test_warmup_respects_config():
    fake = FakeOllama()
    assert await make(fake, warmup=False).warmup() is False and fake.requests == []
    assert await make(fake, warmup=False).warmup(force=True) is True


async def test_check_ready_ok():
    assert await make(FakeOllama(show={"qwen3-vl:8b": ["vision"]})).check_ready() == []


async def test_check_ready_ollama_down():
    problems = await make(FakeOllama(down=True)).check_ready()
    assert len(problems) == 1 and "ollama serve" in problems[0]


async def test_check_ready_missing_model_suggests_installed_preset():
    problems = await make(FakeOllama(models=["qwen2.5vl:7b", "llava:7b"])).check_ready()
    assert len(problems) == 1
    assert "Run: ollama pull qwen3-vl:8b" in problems[0]
    assert "VA_OLLAMA__VISION_MODEL=qwen2.5vl:7b" in problems[0]


async def test_check_ready_missing_planner_and_text_only_vision_model():
    fake = FakeOllama(models=["qwen3-vl:8b"], show={"qwen3-vl:8b": ["completion"]})
    problems = await make(fake, planner_model="qwen3:14b").check_ready()
    assert any("can't read images" in p for p in problems)
    assert any("ollama pull qwen3:14b" in p and "VA_OLLAMA" not in p for p in problems)
