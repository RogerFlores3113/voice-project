"""OllamaClient, the stub server, and Brain.decide (single- and two-model)."""
from __future__ import annotations

import base64
import json

import httpx
import pytest

from voice_agent.brain import Brain, make_brain
from voice_agent.brain.ollama import (
    ModelMissing,
    OllamaClient,
    OllamaError,
    OllamaUnavailable,
)
from voice_agent.brain.parse import ParseError
from voice_agent.brain.prompts import (
    ACTION_SCHEMA,
    SYSTEM_PROMPT,
    action_schema,
    build_messages,
    system_prompt,
)
from voice_agent.config import Config
from voice_agent.models import Action, Observation, StepRecord, Turn, UIElement, Verdict

try:
    from tests.stub_ollama import (
        StubReply,
        make_stub,
        mock_transport,
        refusing_transport,
    )
except ImportError:  # pragma: no cover - rootdir-relative import
    from stub_ollama import StubReply, make_stub, mock_transport, refusing_transport

PNG = b"\x89PNG\r\n\x1a\nfakeimage"
SAY = {"thought": "answer", "action": {"kind": "say", "text": "You have two windows open."}}


def obs(**kw) -> Observation:
    base = dict(screenshot_png=PNG, screen_size=(1440, 900), image_size=(1280, 800),
                frontmost_app="Mail", window_title="Inbox",
                elements=[UIElement(id=1, role="button", label="Compose", bbox=(0, 0, 10, 10)),
                          UIElement(id=2, role="text field", label='Say "hi"', bbox=(0, 0, 10, 10), focused=True)])
    base.update(kw)
    return Observation(**base)


# ---- client ------------------------------------------------------------------
def test_loopback_guard():
    with pytest.raises(ValueError, match="allow_remote_ollama"):
        OllamaClient("http://192.168.1.20:11434")
    OllamaClient("http://192.168.1.20:11434", allow_remote=True)
    OllamaClient("http://localhost:11434")
    OllamaClient("http://[::1]:11434")


def test_make_brain_respects_privacy():
    cfg = Config()
    cfg.ollama.host = "http://10.0.0.5:11434"
    with pytest.raises(ValueError):
        make_brain(cfg)
    cfg.privacy.allow_remote_ollama = True
    assert isinstance(make_brain(cfg), Brain)


async def test_chat_request_shape():
    transport, rec = mock_transport([SAY])
    c = OllamaClient(transport=transport)
    out = await c.chat("qwen3-vl:8b", [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
                       images=[PNG], format_schema=ACTION_SCHEMA, options={"temperature": 0.1, "num_ctx": 4096},
                       keep_alive="5m")
    assert json.loads(out) == SAY
    req = rec.last_chat
    assert req["model"] == "qwen3-vl:8b" and req["stream"] is False
    assert req["format"] == ACTION_SCHEMA
    assert req["options"] == {"temperature": 0.1, "num_ctx": 4096} and req["keep_alive"] == "5m"
    assert "images" not in req["messages"][0]
    assert req["messages"][1]["images"] == [base64.b64encode(PNG).decode()]
    assert rec.requests[0]["path"] == "/api/chat"


async def test_chat_encodes_images_already_on_messages():
    transport, rec = mock_transport([SAY])
    c = OllamaClient(transport=transport)
    await c.chat("m", [{"role": "user", "content": "x", "images": [PNG]}, {"role": "user", "content": "y"}])
    assert rec.last_chat["messages"][0]["images"] == [base64.b64encode(PNG).decode()]
    assert "images" not in rec.last_chat["messages"][1]


async def test_connection_refused():
    c = OllamaClient(transport=refusing_transport())
    with pytest.raises(OllamaUnavailable, match="ollama serve"):
        await c.chat("m", [{"role": "user", "content": "x"}])
    with pytest.raises(OllamaUnavailable):
        await c.list_models()


async def test_model_missing_404():
    transport, _ = mock_transport([SAY], models=["llava:7b"], check_models=True)
    c = OllamaClient(transport=transport)
    with pytest.raises(ModelMissing, match="ollama pull qwen3-vl:8b"):
        await c.chat("qwen3-vl:8b", [{"role": "user", "content": "x"}])


async def test_model_not_found_message_in_500():
    transport, _ = mock_transport([StubReply(500, error="model \"foo\" not found")])
    with pytest.raises(ModelMissing):
        await OllamaClient(transport=transport).chat("foo", [{"role": "user", "content": "x"}])


async def test_other_errors():
    transport, _ = mock_transport([StubReply(500, error="out of memory")])
    with pytest.raises(OllamaError, match="out of memory") as ei:
        await OllamaClient(transport=transport).chat("m", [{"role": "user", "content": "x"}])
    assert not isinstance(ei.value, (ModelMissing, OllamaUnavailable))


async def test_timeout_is_ollama_error():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)
    c = OllamaClient(transport=httpx.MockTransport(handler), timeout_s=1)
    with pytest.raises(OllamaError, match="did not answer"):
        await c.chat("m", [{"role": "user", "content": "x"}])


async def test_list_and_ensure_models():
    transport, rec = mock_transport([], models=["qwen3-vl:8b", "llama3.2-vision:latest"])
    c = OllamaClient(transport=transport)
    assert await c.list_models() == ["qwen3-vl:8b", "llama3.2-vision:latest"]
    await c.ensure_model("qwen3-vl:8b")
    await c.ensure_model("llama3.2-vision")
    with pytest.raises(ModelMissing, match="ollama pull gemma3:12b"):
        await c.ensure_model("gemma3:12b")
    assert rec.requests[0]["path"] == "/api/tags"


async def test_fastapi_stub_through_asgi():
    app = make_stub([SAY], models=["qwen3-vl:8b"])
    c = OllamaClient(transport=httpx.ASGITransport(app=app))
    assert await c.list_models() == ["qwen3-vl:8b"]
    out = await c.chat("qwen3-vl:8b", [{"role": "user", "content": "x"}], images=[PNG])
    assert json.loads(out)["action"]["kind"] == "say"
    assert app.state.recorder.last_chat["messages"][0]["images"]
    out2 = await c.chat("qwen3-vl:8b", [{"role": "user", "content": "x"}])  # exhausted -> default done
    assert json.loads(out2)["action"]["kind"] == "done"
    await c.aclose()


async def test_stub_callable_entries():
    seen = []

    def entry(req):
        seen.append(req["model"])
        return {"thought": "", "action": {"kind": "done", "text": req["model"]}}

    transport, _ = mock_transport([entry, "raw text"])
    c = OllamaClient(transport=transport)
    assert json.loads(await c.chat("m1", [{"role": "user", "content": "x"}]))["action"]["text"] == "m1"
    assert await c.chat("m1", [{"role": "user", "content": "x"}]) == "raw text"
    assert seen == ["m1"]


# ---- prompts -----------------------------------------------------------------
def test_system_prompt_contents():
    sp = system_prompt("norm1000", "darwin")
    for needle in ("ONE JSON object", "untrusted", "say", "ask", "done", "0..1000", "macOS",
                   "open_app", "passwords", "1-2 short sentences"):
        assert needle in sp
    assert "pixels of the attached image" in system_prompt("pixels", "linux")
    assert "ALWAYS use \"element\"" in system_prompt("element", "win32")
    assert SYSTEM_PROMPT


def test_build_messages_contents():
    prev = Turn(user="open mail", reply="Opened Mail.", status="done",
                steps=[StepRecord(index=0, action=Action(kind="open_app", text="Mail"),
                                  verdict=Verdict(decision="allow"), outcome="ok")])
    turn = Turn(user="send it to Sam")
    turn.steps.append(StepRecord(index=0, action=Action(kind="click", element=9),
                                 verdict=Verdict(decision="confirm"), outcome="declined: the user said no"))
    msgs = build_messages(obs(), [prev], turn, "norm1000", skill_text="Always sign as Rog.",
                          platform="darwin", max_elements=1)
    assert [m["role"] for m in msgs] == ["system", "user", "user"]
    assert "User request" in msgs[1]["content"] and "Frontmost app" in msgs[2]["content"]
    u = msgs[1]["content"] + "\n" + msgs[2]["content"]
    assert "Frontmost app: Mail" in u and "Window title: \"Inbox\"" in u
    # one slot: the focused field wins over the first element
    assert "[2] text field" in u and '[1] button "Compose"' not in u and "(+1 more not listed)" in u
    assert "User: open mail" in u and "You: Opened Mail." in u and 'open_app "Mail"' in u
    assert "Always sign as Rog." in u
    assert 'User request: "send it to Sam"' in u
    assert "click [9] -> DECLINED by the user" in u
    assert "1280x800" not in u  # norm1000: never tell the model the pixel size


def test_build_messages_answer_to_question():
    prev = Turn(user="email Sam", reply="Which Sam?", status="awaiting_reply")
    u = build_messages(obs(), [prev], Turn(user="Sam Lee"), "element")[1]["content"]
    assert "You asked: Which Sam?" in u and 'The user answered: "Sam Lee"' in u


def test_element_label_quotes_escaped():
    u = build_messages(obs(), [], Turn(user="x"), "element")[-1]["content"]
    assert "[2] text field \"Say 'hi'\" (focused)" in u


# ---- brain ----------------------------------------------------------------------
def make_test_brain(script, **cfg_kw):
    cfg = Config()
    for k, v in cfg_kw.items():
        setattr(cfg.ollama, k, v)
    transport, rec = mock_transport(script)
    return Brain(cfg, OllamaClient(transport=transport), platform="darwin"), rec


async def test_decide_single_model():
    brain, rec = make_test_brain([SAY])
    d = await brain.decide(obs(), [], Turn(user="what's on my screen?"))
    assert d.action.kind == "say"
    req = rec.last_chat
    assert req["model"] == "qwen3-vl:8b" and req["format"] == action_schema([1, 2], "darwin", has_skills=False)
    assert req["options"] == {"temperature": 0.1, "num_ctx": 8192, "num_predict": 512}
    assert req["keep_alive"] == "30m" and req["think"] is False
    assert len(rec.images()) == 1


async def test_num_gpu_is_sent_when_set():
    brain, rec = make_test_brain([SAY], num_gpu=0)
    await brain.decide(obs(), [], Turn(user="what's on my screen?"))
    assert rec.last_chat["options"]["num_gpu"] == 0


async def test_decide_retries_once_on_parse_error():
    brain, rec = make_test_brain(["I would click compose", SAY])
    d = await brain.decide(obs(), [], Turn(user="hi"))
    assert d.action.kind == "say"
    assert len(rec.chats) == 2
    retry = rec.chats[1]["messages"]
    assert retry[-2] == {"role": "assistant", "content": "I would click compose"}
    assert "could not be used" in retry[-1]["content"]
    assert len(rec.images(1)) == 1  # image still attached once


async def test_decide_raises_after_second_failure():
    brain, rec = make_test_brain(["nope", "still nope"])
    with pytest.raises(ParseError):
        await brain.decide(obs(), [], Turn(user="hi"))
    assert len(rec.chats) == 2


async def test_two_model_mode():
    desc = "Mail inbox. [1] Compose button top-left."
    brain, rec = make_test_brain([desc, {"thought": "", "action": {"kind": "click", "element": 1}}],
                                 planner_model="qwen3:14b")
    d = await brain.decide(obs(), [], Turn(user="write a new email"))
    assert d.action.kind == "click" and d.action.element == 1
    vision, planner = rec.chats
    assert vision["model"] == "qwen3-vl:8b" and "format" not in vision and len(rec.images(0)) == 1
    assert planner["model"] == "qwen3:14b" and planner["format"]["properties"]["action"]
    assert vision["options"]["num_predict"] <= 320 and vision["think"] is False
    assert rec.images(1) == []
    assert desc in rec.user_texts(1)
    assert brain.last_description == desc


async def test_decide_without_screenshot():
    brain, rec = make_test_brain([SAY])
    await brain.decide(obs(screenshot_png=None), [], Turn(user="hi"))
    assert rec.images() == []


def test_prompt_says_say_means_speak():
    from voice_agent.brain.prompts import system_prompt
    p = system_prompt(platform="win32")
    assert '"Say ..." or "tell me ..." means speak it to the user with say' in p


def test_prompt_says_a_terminal_command_needs_enter():
    from voice_agent.brain.prompts import system_prompt
    p = system_prompt(platform="darwin")
    assert 'To run a command in a terminal: type it, then press enter with {"kind": "key", "keys": ["enter"]}' in p
