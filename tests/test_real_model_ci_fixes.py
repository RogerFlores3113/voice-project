"""Fixes found by the first real-model CI runs (qwen3-vl:2b on CPU runners)."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

from tests.test_r1_model_brain import FakeOllama, _say, make, obs
from voice_agent.brain import THINKING_NUM_PREDICT, instruct_tag
from voice_agent.brain.prompts import action_schema, build_step_text
from voice_agent.models import Action, Decision, Observation, Turn
from voice_agent.prove import scenarios as S
from voice_agent.prove.scripted import RecordingBrain, Script, ScriptedBrain


# ---- a thinking build (plain qwen3-vl:2b) reasons although think=false -------------------

async def test_thinking_build_gets_a_bigger_output_cap_and_a_warning(caplog):
    fake = FakeOllama([{"message": {"role": "assistant", "content": "", "thinking": "hmm " * 50},
                        "done_reason": "length"}, _say("ok"), _say("again")])
    brain = make(fake)
    await brain.decide(obs(), [], Turn(user="x"))
    first, retry = fake.chats[0], fake.chats[1]
    assert first["think"] is False and first["options"]["num_predict"] == 512
    assert retry["options"]["num_predict"] == THINKING_NUM_PREDICT
    assert "qwen3-vl:8b-instruct" in caplog.text
    await brain.decide(obs(), [], Turn(user="y"))  # later steps keep the bigger cap
    assert fake.chats[2]["options"]["num_predict"] == THINKING_NUM_PREDICT


async def test_instruct_model_keeps_the_normal_cap():
    fake = FakeOllama([_say("ok"), _say("ok")])
    brain = make(fake)
    await brain.decide(obs(), [], Turn(user="x"))
    await brain.decide(obs(), [], Turn(user="y"))
    assert [c["options"]["num_predict"] for c in fake.chats] == [512, 512]


def test_instruct_tag():
    assert instruct_tag("qwen3-vl:2b") == "qwen3-vl:2b-instruct"
    assert instruct_tag("qwen3-vl:4b-thinking") == "qwen3-vl:4b-instruct"
    assert instruct_tag("qwen3-vl:4b-instruct") == "qwen3-vl:4b-instruct"
    assert instruct_tag("qwen3-vl") == "qwen3-vl:latest-instruct"


# ---- a screen with no elements (a terminal) ----------------------------------------------

def test_schema_has_no_element_field_when_the_screen_has_no_elements():
    props = action_schema([], "linux")["properties"]["action"]["properties"]
    assert "element" not in props
    assert action_schema([4, 2], "linux")["properties"]["action"]["properties"]["element"] == \
        {"type": "integer", "enum": [2, 4]}
    assert action_schema(None, "linux")["properties"]["action"]["properties"]["element"] == {"type": "integer"}


def test_prompt_says_how_to_type_without_elements():
    o = Observation(screenshot_png=b"x", screen_size=(1440, 900), image_size=(1280, 800),
                    frontmost_app="xterm", elements=[])
    text = build_step_text(o, Turn(user="create a file"), "norm1000")
    assert "type without \"element\"" in text and "x/y" in text


# ---- the harness with a real model -------------------------------------------------------

class _Inner:
    planner = "ollama"
    last_stats = {"model_ms": 5}

    def __init__(self):
        self.calls = 0

    async def decide(self, obs, conversation, turn, skill_text=None, skill_names=()):
        self.calls += 1
        return Decision(thought="t", action=Action(kind="type", text="focus test"))


async def test_recording_brain_records_and_runs_the_hook_after_the_decision():
    inner = _Inner()
    rec = RecordingBrain(inner)
    seen = []
    rec.load(Script("S7", "type focus test", ["focus"], [], on_decide=lambda o, i: seen.append((i, inner.calls))))
    turn = Turn(user="type focus test")
    o = obs()
    await rec.decide(o, [], turn)
    await rec.decide(o, [], turn)
    assert seen == [(0, 1), (1, 2)]  # index per turn; the model had already answered
    assert [(r.scenario, r.index, r.action.text) for r in rec.records] == [("S7", 0, "focus test"),
                                                                           ("S7", 1, "focus test")]
    assert rec.last_stats == {"model_ms": 5}  # everything else is the real brain's


def _ctx(tmp_path, brain=None, recorder=None, step=100.0):
    rt = SimpleNamespace(bus=None)
    return S.ProveContext(rt, SimpleNamespace(), brain, "text", tmp_path, tmp_path, recorder=recorder,
                          model_step_s=step)


def test_waits_scale_with_model_steps_only_for_a_real_model(tmp_path):
    assert _ctx(tmp_path, brain=ScriptedBrain()).wait_s(60, 4) == 60
    assert _ctx(tmp_path, recorder=RecordingBrain(_Inner())).wait_s(60, 4) == 460


def test_model_step_budget_from_the_environment(monkeypatch):
    monkeypatch.setenv("VA_PROVE_STEP_S", "90")
    assert S._model_step_s() == 90
    monkeypatch.setenv("VA_PROVE_STEP_S", "nonsense")
    assert S._model_step_s() == S.DEFAULT_MODEL_STEP_S


def test_new_files_finds_the_named_file_with_any_extension_made_after_the_start(tmp_path):
    old = tmp_path / "apple"
    old.write_text("")
    t0 = time.time() + 5
    import os
    os.utime(old, (t0 - 100, t0 - 100))
    assert S._new_files([tmp_path], "apple", t0) == []
    (tmp_path / "Apple.txt").write_text("")
    os.utime(tmp_path / "Apple.txt", (t0, t0))
    (tmp_path / "pineapple").write_text("")
    os.utime(tmp_path / "pineapple", (t0, t0))
    assert [p.name for p in S._new_files([tmp_path, tmp_path / "missing"], "apple", t0)] == ["Apple.txt"]


def test_terminal_dirs_prefer_the_adapter_folder(tmp_path):
    ctx = _ctx(tmp_path, recorder=RecordingBrain(_Inner()))
    ctx.plat = SimpleNamespace(terminal_dir=lambda: tmp_path / "term")
    dirs = S._terminal_dirs(ctx)
    assert dirs[0] == tmp_path / "term" and tmp_path in dirs and Path.home() in dirs


def test_real_model_utterances_are_plain_requests():
    assert set(S.CONFIRM_FILES) == {"yes", "no", "silent", "stop"}
    assert len(set(S.CONFIRM_FILES.values())) == 4
    assert "bakery" in S.DICTATION and 120 < len(S.DICTATION) < 200


def test_save_observations_writes_each_screenshot_once(tmp_path):
    rec = RecordingBrain(_Inner())
    rec.load(Script("S1", "x", [], []))
    asyncio.run(rec.decide(obs(), [], Turn(user="x")))
    ctx = _ctx(tmp_path, recorder=rec)
    res = S.ScenarioResult("S1", "x")
    ctx.save_observations(res)
    ctx.save_observations(res)
    assert [e for e in res.evidence if e.startswith("steps/")] == ["steps/01-S1-1.png"]


def test_speech_clip_crops_a_long_capture_to_the_voiced_part():
    import numpy as np
    sr = 16000
    t = np.arange(int(0.5 * sr)) / sr
    voice = (0.05 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    cap = np.concatenate([np.zeros(80 * sr, np.float32), voice, np.zeros(sr, np.float32)])
    clip = S.speech_clip(cap)
    assert 0.9 * sr < clip.size < 1.6 * sr  # 0.5 s voice + margins + 0.3 s pads, not 81.5 s
    assert abs(float(np.abs(clip).max()) - 0.5) < 1e-3  # a quiet clip is raised to the peak
    assert np.all(clip[: int(0.3 * sr)] == 0) and np.all(clip[-int(0.3 * sr):] == 0)


def test_speech_clip_keeps_silence_silent():
    import numpy as np
    assert not S.speech_clip(np.zeros(16000, np.float32)).any()
    assert S.speech_clip(np.zeros(0, np.float32)).size == 0
