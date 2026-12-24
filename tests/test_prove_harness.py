"""Unit tests for the real-run harness's non-OS logic: scripted planner, WER, keyword checks,
the file-path microphone, scenario selection, results and the report writer."""
import asyncio
import json
from pathlib import Path

import numpy as np
import pytest

from voice_agent.models import Observation, StepRecord, Turn, UIElement, Verdict, Action
from voice_agent.prove import scenarios as S
from voice_agent.prove.platform import PlatformUnavailable, current_platform_name, get_platform
from voice_agent.prove.platform_linux import _xdotool_combo
from voice_agent.prove.runner import RecordingBus, add_arguments, render_markdown, write_reports
from voice_agent.prove.scripted import (
    GroundingFailed, Script, ScriptedBrain, contains_keywords, find_element, word_error_rate,
)


def obs(*els):
    return Observation(elements=list(els), frontmost_app="mousepad")


EDITOR = UIElement(id=8, role="text area", label="", bbox=(401, 269, 638, 425), value="the quick brown fox",
                   focused=True)
FILE = UIElement(id=1, role="menu button", label="File", bbox=(400, 217, 38, 25))
FILTER = UIElement(id=2, role="menu button", label="Filetype", bbox=(500, 217, 38, 25))


# ---- WER and key words ----------------------------------------------------------------------

@pytest.mark.parametrize("ref,hyp,wer", [
    ("type hello world in the editor", "type hello world in the editor", 0.0),
    ("what does the document say", "what does the documents say", 0.2),
    ("type hello world in the editor", "hi hello world to get the door", 4 / 6),
    ("say hello", "", 1.0),
    ("Say, Hello!", "say hello", 0.0),
])
def test_word_error_rate(ref, hyp, wer):
    assert word_error_rate(ref, hyp) == pytest.approx(wer)


def test_keywords_allow_inflection_but_not_absence():
    assert contains_keywords("what does the documents say", ["document"]) == []
    assert contains_keywords("hi hello world to get the door", ["hello world"]) == []
    assert contains_keywords("hello there world", ["hello world"]) == ["hello world"]
    assert contains_keywords("create the final proof know", ["proof", "no"]) == ["no"]


# ---- grounding on the live observation -----------------------------------------------------

def test_find_element_exact_label_beats_prefix():
    assert find_element(obs(FILTER, FILE), "File", "menu button").id == 1
    assert find_element(obs(FILTER), "file", "menu button").id == 2  # prefix
    assert find_element(obs(FILE, EDITOR), role="text area").id == 8
    with pytest.raises(GroundingFailed, match="“Save” button"):
        find_element(obs(FILE), "Save", "button")


def test_to_action_grounds_click_to_the_real_element_id():
    a = ScriptedBrain.to_action({"click": {"label": "File", "role": "menu button"}}, obs(EDITOR, FILE))
    assert (a.kind, a.element) == ("click", 1)
    a = ScriptedBrain.to_action({"type": {"text": "hi", "into": {"role": "text area"}}}, obs(EDITOR))
    assert (a.kind, a.text, a.element) == ("type", "hi", 8)
    assert ScriptedBrain.to_action({"key": ["enter"]}, obs()).keys == ["enter"]
    say = ScriptedBrain.to_action({"say": {"value_of": {"role": "text area"}, "template": "It says: {value}."}},
                                  obs(EDITOR))
    assert say.text == "It says: the quick brown fox."
    lst = ScriptedBrain.to_action({"say": {"list_roles": ["menu button"], "template": "{items}"}}, obs(FILE, FILTER))
    assert lst.text == "File, Filetype"
    with pytest.raises(ValueError):
        ScriptedBrain.to_action({"fly": 1}, obs())


def _run(brain, turn, o):
    return asyncio.run(brain.decide(o, [], turn))


def test_scripted_brain_walks_the_script_and_records_observations():
    b = ScriptedBrain()
    b.load(Script("S1", "type hello world", ["hello world"], [{"click": {"role": "text area"}}, {"type": "hello world"}]))
    t = Turn(user="hi hello world to get the door")
    o = obs(EDITOR)
    kinds = []
    for _ in range(3):
        d = _run(b, t, o)
        kinds.append(d.action.kind)
        t.steps.append(StepRecord(index=len(t.steps), action=d.action, verdict=Verdict(decision="allow"), outcome="ok"))
    assert kinds == ["click", "type", "done"]
    assert [r.index for r in b.records] == [0, 1, 2] and b.records[0].obs is o
    assert b.heard == [("S1", "hi hello world to get the door")]


def test_scripted_brain_refuses_a_misheard_command():
    b = ScriptedBrain()
    b.load(Script("S7", "type focus test", ["focus"], [{"type": "focus test"}]))
    d = _run(b, Turn(user="but the locus"), obs())
    assert d.action.kind == "say" and "didn't catch" in d.action.text
    assert "lacks" in b.records[-1].note


def test_scripted_brain_stops_after_a_failed_step_and_on_grounding_failure():
    b = ScriptedBrain()
    b.load(Script("S1", "x", [], [{"type": "a"}, {"click": {"label": "Nope"}}]))
    t = Turn(user="x")
    _run(b, t, obs())
    t.steps.append(StepRecord(index=0, action=Action(kind="type", text="a"), verdict=Verdict(decision="allow"),
                              outcome="error: boom"))
    d = _run(b, t, obs())
    assert d.action.kind == "say" and "boom" in d.action.text
    b.load(Script("S1", "x", [], [{"click": {"label": "Nope"}}]))
    t2 = Turn(user="x")
    for _ in range(3):  # looks again three times (the element may not be on screen yet)
        d = _run(b, t2, obs(FILE))
        assert d.action.kind == "wait" and d.action.amount == 1000
    d = _run(b, t2, obs(FILE))
    assert d.action.kind == "say" and "couldn't find" in d.action.text


def test_scripted_brain_grounds_once_the_element_appears():
    b = ScriptedBrain()
    b.load(Script("S1", "x", [], [{"click": {"label": "File"}}, {"type": "a"}]))
    t = Turn(user="x")
    assert _run(b, t, obs()).action.kind == "wait"
    d = _run(b, t, obs(FILE))
    assert d.action.kind == "click"
    assert _run(b, t, obs(FILE)).action.kind == "type"


def test_on_decide_hook_runs_with_the_step_index():
    seen = []

    async def hook(o, i):
        seen.append(i)
    b = ScriptedBrain()
    b.load(Script("S7", "x", [], [{"wait": 1}, {"wait": 1}], on_decide=hook))
    t = Turn(user="x")
    _run(b, t, obs())
    _run(b, t, obs())
    assert seen == [0, 1]


def test_check_ready_has_no_model_problems():
    assert asyncio.run(ScriptedBrain().check_ready()) == []


# ---- file-path microphone --------------------------------------------------------------------

def test_file_mic_serves_push_to_talk_and_the_confirmation_listen():
    async def go():
        mic = S.FileMic()
        mic.feed(np.ones(160, dtype=np.float32))
        released = asyncio.Event()
        released.set()
        ptt = await mic.record_until_released(released)
        empty = await mic.record_utterance(timeout_s=0.05)
        later = asyncio.get_running_loop().call_later(0.05, mic.feed, np.full(80, 0.5, dtype=np.float32))
        heard = await mic.record_utterance(timeout_s=2)
        later.cancel()
        return ptt, empty, heard
    ptt, empty, heard = asyncio.run(go())
    assert ptt.size == 160 and empty.size == 0 and heard.size == 80


def test_file_mic_reports_a_waiting_listener():
    async def go():
        mic = S.FileMic()
        before = await mic.wait_listener(0.05)  # nobody records: False
        task = asyncio.ensure_future(mic.record_utterance(timeout_s=2))
        during = await mic.wait_listener(1)
        mic.feed(np.ones(40, dtype=np.float32))
        got = await task
        after = await mic.wait_listener(0.05)
        return before, during, got.size, after
    assert asyncio.run(go()) == (False, True, 40, False)


@pytest.mark.parametrize("synth_s", [0.0, 0.3])
def test_confirmation_answer_reaches_the_broker_listen(synth_s):
    """The S4 failure: the answer WAV came after the broker's listen window and was heard as part
    of the next request instead. The harness hands it over while the broker listens."""
    from voice_agent.confirm_broker import ConfirmationBroker
    from voice_agent.events import EventBus

    class FailingTTS:  # a runner without speakers: speaking fails at once
        speaking = False

        async def speak(self, text):
            raise RuntimeError("no audio output device")

    async def go():
        mic = S.FileMic()

        async def listen(secs):
            audio = await mic.record_utterance(timeout_s=secs)
            return "no" if audio.size else ""
        broker = ConfirmationBroker(EventBus(), FailingTTS(), listen, timeout_s=3, listen_s=1.0,
                                    flush_audio=mic.discard_buffered)

        async def harness():
            await asyncio.sleep(synth_s)  # the answer was synthesized before the question
            assert await mic.wait_listener(2)
            mic.feed(np.ones(160, dtype=np.float32))
        h = asyncio.ensure_future(harness())
        answer = await broker.ask_ex("Run this command?")
        await h
        return answer.outcome, mic._items
    outcome, left = asyncio.run(go())
    assert outcome == "no" and left == []


# ---- scenario selection, results ---------------------------------------------------------------

def test_select_scenarios():
    assert [s.id for s in S.select("all")] == [f"S{i}" for i in range(1, 12)]
    assert [s.id for s in S.select("s1, S10")] == ["S1", "S10"]
    with pytest.raises(ValueError, match="S99"):
        S.select("S1,S99")


def test_result_status_ignores_info_checks():
    r = S.ScenarioResult("S1", "x", status="running")
    r.check("stt", "a", "b", False, info=True)
    r.check("probe", "a", "a", True)
    r.finish()
    assert r.status == "pass"
    r.check("probe2", "a", "b", False)
    r.status = "running"
    r.finish()
    assert r.status == "fail"
    empty = S.ScenarioResult("S2", "x", status="running")
    empty.finish()
    assert empty.status == "fail"  # no decisive check never passes


def test_s8_phrases_are_the_scenarios_own_command_phrases():
    assert "type hello world in the editor" in S.STT_PHRASES and len(S.STT_PHRASES) == 5


def test_long_paragraph_is_typed_not_pasted():
    from voice_agent.actions.desktop import _needs_paste
    assert not _needs_paste(S.LONG_PARAGRAPH)  # the kill hotkey can only stop typed text


def test_overlap_and_gray_fraction():
    import io

    from PIL import Image
    assert S._overlap((0, 0, 10, 10), (5, 5, 10, 10)) == pytest.approx(0.25)
    img = Image.new("RGB", (200, 100), (0, 0, 0))
    img.paste((128, 128, 128), (100, 0, 200, 100))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    o = Observation(screenshot_png=buf.getvalue(), screen_size=(400, 200), image_size=(200, 100))
    assert S._gray_fraction(o, (200, 0, 200, 200)) == pytest.approx(1.0)
    assert S._gray_fraction(o, (0, 0, 200, 200)) == pytest.approx(0.0)


# ---- runner: bus recording, report, CLI ----------------------------------------------------------

def test_recording_bus_writes_every_event(tmp_path):
    bus = RecordingBus(tmp_path / "events.jsonl")
    bus.emit("notice", message="hello")
    bus.emit("state", state="idle")
    bus.close()
    bus.emit("state", state="after close")  # never raises
    lines = [json.loads(x) for x in (tmp_path / "events.jsonl").read_text().splitlines()]
    assert [e["type"] for e in lines] == ["notice", "state"]


def test_report_files_follow_the_schema(tmp_path):
    r = S.ScenarioResult("S1", "voice in", status="running", audio_path="device", transcripts=["hello world"])
    r.check("probe", "hello world", "hello world", True)
    r.evidence = ["steps/01-S1-1.png", "video.mp4#t=3"]
    r.finish()
    report = {"platform": "linux", "planner": "scripted", "audio_path": "device", "real": True,
              "started": "2026-12-23T00:00:00+00:00", "duration_s": 1.0, "scenarios": [r.as_dict()],
              "notes": ["n"], "command": "voice-agent prove", "video": True, "stt": "pocketsphinx", "tts": "espeak"}
    write_reports(tmp_path, report)
    data = json.loads((tmp_path / "report.json").read_text())
    s = data["scenarios"][0]
    assert {"id", "name", "status", "checks", "evidence", "notes"} <= set(s)
    assert s["checks"][0] == {"what": "probe", "expected": "hello world", "actual": "hello world", "ok": True}
    md = (tmp_path / "report.md").read_text()
    assert "| S1 | voice in | **pass** |" in md and "[video.mp4#t=3](video.mp4#t=3)" in md and "scripted" in md
    from voice_agent.prove.results import load_run
    run = load_run(tmp_path / "report.json")  # the CI results merger reads it
    assert run.real and run.platform == "linux"


def test_markdown_escapes_pipes():
    md = render_markdown({"scenarios": [{"id": "S1", "name": "a|b", "status": "fail", "checks": [], "evidence": []}]})
    assert "a\\|b" in md


def test_prove_cli_options():
    import argparse
    p = argparse.ArgumentParser()
    add_arguments(p)
    a = p.parse_args([])
    assert (a.model, a.audio, a.speech, a.scenarios, a.out, a.record) == (
        "scripted", "device", "synth", "all", Path("prove-evidence"), True)
    a = p.parse_args(["--speech", "human", "--no-record", "--report", "x", "y"])
    assert a.speech == "human" and not a.record and a.report == [Path("x"), Path("y")]


def test_cli_lists_prove(capsys):
    from voice_agent.cli import build_parser
    p = build_parser()
    a = p.parse_args(["prove", "--model", "ollama:qwen3-vl:8b", "--scenarios", "S1"])
    assert a.cmd == "prove" and a.model == "ollama:qwen3-vl:8b"


def test_cli_prove_report_merges(tmp_path, monkeypatch):
    from voice_agent import cli
    from voice_agent.prove import results
    called = {}
    monkeypatch.setattr(results, "write_results", lambda dirs, out: called.update(dirs=dirs, out=out))
    assert cli.main(["prove", "--report", str(tmp_path), "--results", str(tmp_path / "R.md")]) == 0
    assert called == {"dirs": [tmp_path], "out": tmp_path / "R.md"}


# ---- platform selection ------------------------------------------------------------------------

def test_platform_names():
    assert current_platform_name("linux") == "linux"
    assert current_platform_name("darwin") == "macos"
    assert current_platform_name("win32") == "windows"
    with pytest.raises(PlatformUnavailable):
        current_platform_name("sunos5")
    with pytest.raises(PlatformUnavailable):
        get_platform("amiga")
    assert get_platform("linux").name == "linux"
    assert get_platform("macos").name == "macos"


@pytest.mark.parametrize("combo,expected", [("<ctrl>+<alt>+k", "ctrl+alt+k"), ("ctrl_r", "Control_R"),
                                            ("<ctrl>+<alt>+<cmd>+k", "ctrl+alt+super+k")])
def test_xdotool_combo(combo, expected):
    assert _xdotool_combo(combo) == expected


def test_macos_key_codes_and_osascript_quoting():
    from voice_agent.prove import platform_macos as M
    assert M.applescript_string('say "hi" \\ there') == '"say \\"hi\\" \\\\ there"'
    assert M.keystroke_script("<ctrl>+<alt>+<cmd>+k") == (
        'tell application "System Events" to keystroke "k" using {control down, option down, command down}')


def test_prove_config_per_platform():
    from voice_agent.prove.runner import prove_config
    lin = prove_config("scripted", "linux")
    assert (lin.audio.tts, lin.audio.tts_voice, lin.audio.stt, lin.audio.mode) == ("espeak", "mb-us2", "auto",
                                                                                   "push_to_talk")
    assert prove_config("scripted", "windows").audio.tts == "sapi"
    assert prove_config("ollama:qwen3-vl:8b", "macos").ollama.vision_model == "qwen3-vl:8b"
