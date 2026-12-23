"""CLI parsing, exit codes and config commands, with a FakeRuntime (no real agent/Ollama)."""
from __future__ import annotations

import json
import sys
import types

import pytest

from voice_agent import cli
from voice_agent.models import Action, StepRecord, Turn, TurnResult, Verdict


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("VA_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("VA_DATA_DIR", str(tmp_path / "data"))
    for k in list(__import__("os").environ):
        if k.startswith("VA_") and "__" in k:
            monkeypatch.delenv(k)
    return tmp_path


@pytest.fixture(autouse=True)
def restore_logging():
    """setup_logging() reconfigures the shared 'voice_agent' logger; undo it so other tests' caplog works."""
    import logging as _logging

    names = ("voice_agent", "uvicorn", "uvicorn.error", "uvicorn.access")
    saved = {n: (_logging.getLogger(n).handlers[:], _logging.getLogger(n).filters[:],
                 _logging.getLogger(n).level, _logging.getLogger(n).propagate) for n in names}
    yield
    for n, (handlers, filters, level, propagate) in saved.items():
        lg = _logging.getLogger(n)
        for h in lg.handlers[:]:
            if h not in handlers:
                lg.removeHandler(h)
                h.close()
        lg.filters[:] = filters
        lg.setLevel(level)
        lg.propagate = propagate


class FakeRuntime:
    last: "FakeRuntime | None" = None

    def __init__(self, cfg, status: str = "done", exc: BaseException | None = None) -> None:
        self.cfg, self.status, self.exc = cfg, status, exc
        self.texts: list[str] = []
        self.ran = False
        FakeRuntime.last = self

    async def text_turn(self, text: str) -> TurnResult:
        self.texts.append(text)
        if self.exc:
            raise self.exc
        steps = [StepRecord(index=0, thought="", action=Action(kind="click", element=4, reason="open"),
                            verdict=Verdict(decision="allow"), outcome="ok"),
                 StepRecord(index=1, thought="", action=Action(kind="key", keys=["cmd", "enter"]),
                            verdict=Verdict(decision="confirm", risk="high"), outcome="declined")]
        return TurnResult(turn=Turn(user=text, status=self.status, steps=steps, reply="I didn't send it."),
                          spoken=["I didn't send it."])

    def stop(self) -> None:
        pass

    def run(self) -> int:
        self.ran = True
        return 0


def factory(status: str = "done", exc: BaseException | None = None):
    return lambda cfg: FakeRuntime(cfg, status, exc)


# ---------------------------------------------------------------- parsing
def test_global_flags_before_or_after_subcommand() -> None:
    p = cli.build_parser()
    a = p.parse_args(["--dry-run", "-v", "text", "open", "notes"])
    assert a.cmd == "text" and a.dry_run and a.verbose and a.text == ["open", "notes"]
    b = p.parse_args(["text", "open", "notes", "--dry-run", "--config", "x.toml"])
    assert b.dry_run and str(b.config) == "x.toml"
    c = p.parse_args(["doctor", "--json"])
    assert c.json and not getattr(c, "dry_run", False)
    d = p.parse_args(["config", "init", "--force"])
    assert d.action == "init" and d.force


def test_no_command_prints_help(capsys: pytest.CaptureFixture) -> None:
    assert cli.main([]) == 0
    assert "voice-agent" in capsys.readouterr().out


# ---------------------------------------------------------------- text exit codes
@pytest.mark.parametrize("status,code", [("done", 0), ("awaiting_reply", 0), ("failed", 1), ("cancelled", 2)])
def test_text_exit_codes(status: str, code: int, capsys: pytest.CaptureFixture) -> None:
    assert cli.main(["text", "reply", "to", "sam"], runtime_factory=factory(status)) == code
    out = capsys.readouterr().out
    assert "click element 4" in out and "[confirm] -> declined" in out
    assert "Reply: I didn't send it." in out and f"Status: {status}" in out
    assert FakeRuntime.last.texts == ["reply to sam"]


@pytest.mark.parametrize("exc", [
    ValueError("ollama.host 'http://10.0.0.5' is not on this machine"),
    ImportError("No module named 'voice_agent.agent'"),
    type("OllamaUnavailable", (RuntimeError,), {})("Can't reach Ollama"),
    type("SetupError", (RuntimeError,), {})("broken"),
])
def test_text_setup_errors_exit_3(exc: BaseException, capsys: pytest.CaptureFixture) -> None:
    assert cli.main(["text", "hi"], runtime_factory=factory(exc=exc)) == 3
    assert "setup error" in capsys.readouterr().err


def test_text_unexpected_error_exit_1(capsys: pytest.CaptureFixture) -> None:
    assert cli.main(["text", "hi"], runtime_factory=factory(exc=RuntimeError("kaboom"))) == 1


def test_dry_run_and_no_speak_reach_the_runtime() -> None:
    assert cli.main(["text", "hi", "--dry-run", "--no-speak"], runtime_factory=factory()) == 0
    cfg = FakeRuntime.last.cfg
    assert cfg.agent.dry_run is True and cfg.audio.tts == "none"


def test_missing_config_file_is_setup_error(tmp_path, capsys: pytest.CaptureFixture) -> None:
    assert cli.main(["--config", str(tmp_path / "nope.toml"), "text", "hi"], runtime_factory=factory()) == 3


def test_invalid_config_is_setup_error(tmp_path, capsys: pytest.CaptureFixture) -> None:
    bad = tmp_path / "bad.toml"
    bad.write_text('[ui]\nhost = "0.0.0.0"\n')
    assert cli.main(["--config", str(bad), "text", "hi"], runtime_factory=factory()) == 3


def test_run_applies_overrides() -> None:
    assert cli.main(["run", "--no-overlay", "--no-menubar", "--mode", "off", "--port", "8899"],
                    runtime_factory=factory()) == 0
    rt = FakeRuntime.last
    assert rt.ran and not rt.cfg.ui.overlay and not rt.cfg.ui.menubar
    assert rt.cfg.audio.mode == "off" and rt.cfg.ui.port == 8899


# ---------------------------------------------------------------- config
def test_config_path_init_show(isolated_dirs, capsys: pytest.CaptureFixture) -> None:
    assert cli.main(["config"]) == 0
    path = capsys.readouterr().out.strip()
    assert path.endswith("config.toml") and str(isolated_dirs) in path
    assert cli.main(["config", "init"]) == 0
    assert (isolated_dirs / "cfg" / "config.toml").exists()
    capsys.readouterr()
    assert cli.main(["config", "init"]) == 1
    assert "already exists" in capsys.readouterr().err
    assert cli.main(["config", "init", "--force"]) == 0
    capsys.readouterr()
    assert cli.main(["config", "show"]) == 0
    assert 'vision_model = "qwen3-vl:8b"' in capsys.readouterr().out


# ---------------------------------------------------------------- doctor / models / skills
def test_doctor_json(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    from voice_agent import doctor

    monkeypatch.setattr(doctor, "_default_list_models", lambda host, remote, timeout=3.0: ["qwen3-vl:8b"])
    code = cli.main(["doctor", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert {c["status"] for c in data["checks"]} <= {"OK", "WARN", "FAIL"}
    assert code == (0 if data["ok"] else 1)
    assert any(c["name"] == "Model: qwen3-vl:8b" and c["status"] == "OK" for c in data["checks"])


def test_models_lists_presets(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    from voice_agent import doctor

    monkeypatch.setattr(doctor, "_default_list_models", lambda host, remote, timeout=3.0: ["qwen3-vl:8b", "llava:7b"])
    assert cli.main(["models"]) == 0
    out = capsys.readouterr().out
    assert "qwen3-vl:8b" in out and "norm1000" in out and "<- vision" in out and "llava:7b" in out


def test_models_unreachable_exit_3(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    from voice_agent import doctor

    def down(*a, **k):
        raise ConnectionError("refused")

    monkeypatch.setattr(doctor, "_default_list_models", down)
    assert cli.main(["models"]) == 3


def test_skills_lists(isolated_dirs, capsys: pytest.CaptureFixture) -> None:
    pytest.importorskip("voice_agent.skills")
    assert cli.main(["skills"]) == 0
    assert "No skills yet" in capsys.readouterr().out
    d = isolated_dirs / "cfg" / "skills"
    d.mkdir(parents=True)
    (d / "morning.md").write_text("---\nname: morning routine\ntriggers: [good morning]\n---\nOpen Mail.\n")
    assert cli.main(["skills"]) == 0
    assert "morning routine" in capsys.readouterr().out


def test_transcribe_reads_wav(tmp_path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    import wave

    import numpy as np

    import voice_agent.audio as audio

    path = tmp_path / "a.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes((np.zeros((44100, 2)) + 1000).astype("<i2").tobytes())
    seen = {}

    class STT:
        async def transcribe(self, a, sample_rate=16000):
            seen["n"] = len(a)
            return "hello there"

    monkeypatch.setattr(audio, "make_stt", lambda cfg=None: STT(), raising=False)
    assert cli.main(["transcribe", str(path)]) == 0
    assert capsys.readouterr().out.strip() == "hello there"
    assert abs(seen["n"] - 16000) <= 1


# ---------------------------------------------------------------- demo
def _install_fake_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Minimal turn loop so the demo can be tested without the real agent/safety modules."""
    agent_mod = types.ModuleType("voice_agent.agent")

    class Agent:
        def __init__(self, cfg, brain, observer, executor, gate, bus, tts, confirmer, skills=None):
            self.__dict__.update(locals())

        async def handle_utterance(self, text):
            turn = Turn(user=text)
            for i in range(5):
                obs = await self.observer.observe()
                d = await self.brain.decide(obs, [], turn)
                v = self.gate.check(d.action, obs)
                if d.action.kind in ("say", "done"):
                    await self.tts.speak(d.action.text or "")
                    turn.steps.append(StepRecord(index=i, action=d.action, verdict=v, outcome="ok"))
                    turn.status, turn.reply = "done", d.action.text or ""
                    break
                if v.decision == "confirm" and not await self.confirmer.ask(v.prompt):
                    turn.steps.append(StepRecord(index=i, action=d.action, verdict=v, outcome="declined"))
                    continue
                await self.executor.run(d.action)
                turn.steps.append(StepRecord(index=i, action=d.action, verdict=v, outcome="ok"))
            return TurnResult(turn=turn)

    gate_mod = types.ModuleType("voice_agent.safety.gate")

    class SafetyGate:
        def __init__(self, cfg):
            pass

        def check(self, action, obs, point=None):
            if action.risk == "high":
                return Verdict(decision="confirm", risk="high", prompt=f"I'm about to {action.summary()}. OK?")
            return Verdict(decision="allow")

    agent_mod.Agent = Agent
    gate_mod.SafetyGate = SafetyGate
    monkeypatch.setitem(sys.modules, "voice_agent.agent", agent_mod)
    monkeypatch.setitem(sys.modules, "voice_agent.safety.gate", gate_mod)


def test_demo_with_fake_agent_has_no_side_effects(isolated_dirs, monkeypatch, capsys) -> None:
    _install_fake_agent(monkeypatch)
    assert cli.main(["demo"]) == 0
    out = capsys.readouterr().out
    assert "Step trace:" in out and "press cmd+enter" in out and "declined" in out
    assert "Executed (recorded, not performed): type" in out
    assert "[hears] no" in out
    assert not (isolated_dirs / "data").exists() and not (isolated_dirs / "cfg").exists()


def test_demo_with_real_modules(isolated_dirs, capsys) -> None:
    pytest.importorskip("voice_agent.agent")
    pytest.importorskip("voice_agent.safety.gate")
    assert cli.main(["demo"]) == 0
    out = capsys.readouterr().out
    assert "verdict=confirm" in out and "Turn status: done" in out
    assert not (isolated_dirs / "data").exists()
