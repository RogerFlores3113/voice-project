"""Run the real overlay.js under a small DOM shim in Node (skipped when node is missing)."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "voice_agent" / "ui" / "static"
HARNESS = ROOT / "tests" / "js" / "overlay_harness.js"
NODE = shutil.which("node")
TOKEN = "t" * 32

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


def run(scenario: list[dict], search: str = f"?token={TOKEN}&overlay=1") -> dict:
    out = subprocess.run([NODE, str(HARNESS), str(STATIC), search], input=json.dumps(scenario),
                         capture_output=True, text=True, timeout=30, check=True)
    return json.loads(out.stdout)


def msg(kind: str, **data) -> dict:
    return {"op": "msg", "data": {"type": kind, "data": data}}


def frames(res: dict) -> list[dict]:
    return [m for m in res["sent"] if m.get("type") == "frame"]


def test_token_is_stripped_from_the_address_bar():
    assert run([])["replaced"] == ["/?overlay=1"]


def test_overlay_reports_its_frame_on_open_and_when_moved():
    res = run([{"op": "open"}, {"op": "interval"},
               {"op": "move", "frame": {"screenX": 200, "screenY": 60}}, {"op": "interval"}])
    assert frames(res) == [
        {"type": "frame", "x": 1000, "y": 48, "w": 360, "h": 480},
        {"type": "frame", "x": 200, "y": 60, "w": 360, "h": 480},
    ]


def test_browser_tab_does_not_report_a_frame():
    assert frames(run([{"op": "open"}, {"op": "interval"}], search=f"?token={TOKEN}")) == []


def test_confirm_card_shows_prompt_and_collapsible_detail():
    res = run([{"op": "open"}, msg("confirm_request", id="a1", prompt="Send this email to Sam?",
                                   detail="key: cmd+enter in Mail")])
    assert res["confirm"] == {"hidden": False, "prompt": "Send this email to Sam?", "detailHidden": False,
                              "detail": "key: cmd+enter in Mail"}
    res = run([{"op": "open"}, msg("confirm_request", id="a2", prompt="Delete Q4 report.pdf?")])
    assert res["confirm"]["detailHidden"] is True


def test_step_rows_show_duration_and_skip_spoken_steps():
    res = run([
        {"op": "open"},
        msg("turn_start", user="send it"),
        msg("step", index=0, summary="Click \u201cSend\u201d", action={"kind": "click"}, verdict={"decision": "allow"}),
        msg("step_result", index=0, outcome="ok", duration_ms=1234),
        msg("step", index=1, action={"kind": "say", "text": "Sent."}, verdict={"decision": "allow"}),
        msg("step_result", index=1, outcome="ok", action={"kind": "say"}),
        msg("say", text="Sent."),
    ])
    assert res["rows"][1] == "0 | Click \u201cSend\u201d | ok | 1.2 s"
    assert not any("say:" in r for r in res["rows"])
    assert res["rows"][-1] == "Sent."


def test_typed_text_preview_is_shown():
    res = run([{"op": "open"}, msg("step", index=0, summary="Type in Notes", preview="eggs",
                                   action={"kind": "type"}, verdict={"decision": "allow"})])
    assert res["current"]["preview"] == "\u201ceggs\u201d" and res["current"]["previewHidden"] is False


def test_waiting_for_answer_and_stopped_states():
    res = run([{"op": "open"}, msg("turn_end", status="awaiting_reply", reply="Which Sam?"), msg("state", state="idle")])
    assert res["pillState"] == "waiting" and res["current"]["label"] == "Waiting for your answer"
    assert res["current"]["summary"] == "Which Sam?" and res["current"]["hidden"] is False
    res = run([{"op": "open"}, msg("state", state="acting"), msg("turn_end", status="cancelled"),
               msg("state", state="idle")])
    assert res["pillState"] == "stopped"
    res = run([{"op": "open"}, msg("turn_end", status="cancelled"), msg("state", state="idle"), {"op": "timers"}])
    assert res["pillState"] == "idle" and res["busy"] is False


def test_listening_clears_the_old_transcript_and_stop_grows_when_busy():
    res = run([{"op": "open"}, msg("transcript", text="old request", final=True), msg("state", state="listening")])
    assert res["transcript"] == "Listening\u2026" and res["busy"] is True


def test_quit_button_sends_quit():
    res = run([{"op": "open"}, {"op": "click", "id": "quit"}])
    assert {"type": "quit"} in res["sent"]


def test_step_result_never_invents_a_row():
    res = run([{"op": "open"}, msg("turn_start", user="hi"),
               msg("step", index=0, action={"kind": "say", "text": "Hi"}, verdict={"decision": "allow"}),
               msg("step_result", index=0, outcome="ok"),
               msg("step_result", index=7, outcome="ok"),
               msg("say", text="Hi")])
    assert res["rows"] == ["\u201chi\u201d", "Hi"]


def test_duration_from_timing_phases():
    res = run([{"op": "open"},
               msg("step", index=0, summary="Click \u201cSend\u201d", action={"kind": "click"}, verdict={"decision": "allow"}),
               msg("step_result", index=0, outcome="ok", timing={"observe_ms": 300, "model_ms": 1900, "act_ms": 200})])
    assert res["rows"][0].endswith("| ok | 2.4 s")


async def test_real_agent_events_render_without_phantom_rows():
    """Feed the bus events of a real Agent turn (type, then a spoken reply) to overlay.js."""
    from voice_agent.actions.fake import RecordingExecutor
    from voice_agent.agent import Agent
    from voice_agent.audio.fake import RecordingTTS
    from voice_agent.brain import Brain
    from voice_agent.config import Config
    from voice_agent.demo import ScriptedOllamaClient
    from voice_agent.events import EventBus
    from voice_agent.safety.gate import SafetyGate
    from voice_agent.screen import make_observer
    from voice_agent.screen.scenes import scene

    script = [{"thought": "", "action": {"kind": "type", "text": "eggs", "reason": "add the item"}},
              {"thought": "", "action": {"kind": "say", "text": "Added eggs."}}]
    cfg = Config()
    cfg.agent.settle_ms = 0
    bus, tts = EventBus(), RecordingTTS()

    async def never(prompt: str) -> bool:
        return False

    screen, a11y = scene("notes")
    agent = Agent(cfg, Brain(cfg, ScriptedOllamaClient(script)), make_observer(cfg, screen, a11y),
                  RecordingExecutor(), SafetyGate(cfg.safety), bus, tts, never)
    await agent.handle_utterance("add eggs to my list")
    events = [{"op": "msg", "data": {"type": e.type, "data": json.loads(json.dumps(e.data, default=str))}}
              for e in bus.history]
    res = run([{"op": "open"}, *events])
    step_rows = [r for r in res["rows"] if r[:1].isdigit()]
    assert len(step_rows) == 1 and "| ok" in step_rows[0]
    assert res["rows"][-1].startswith("Added eggs.") or "Added eggs." in res["rows"]
    type_step = next(e for e in bus.history if e.type == "step" and e.data["action"]["kind"] == "type")
    if "preview" in type_step.data:  # emitted by the agent (D12)
        res = run([{"op": "open"}, events[[e.type for e in bus.history].index("step")]])
        assert "eggs" in res["current"]["preview"]


def test_a_zero_zero_frame_is_not_reported():
    res = run([{"op": "move", "frame": {"screenX": 0, "screenY": 0}}, {"op": "open"}, {"op": "interval"}])
    assert frames(res) == []
