"""Round-1 CLI and doctor fixes: friendly setup errors (exit 3), --app, per-step timing, model
suggestions, new macOS permission checks and `doctor --fix-permissions`."""
from __future__ import annotations

from types import SimpleNamespace


from tests.test_cli_main import FakeRuntime, factory, isolated_dirs, restore_logging  # noqa: F401
from voice_agent import cli, doctor
from voice_agent.config import Config
from voice_agent.models import Action, StepRecord, Turn, Verdict


def up(*models):
    return lambda host, remote: list(models)


def down(host, remote):
    raise ConnectionError("refused")


def test_text_setup_problem_is_one_friendly_line_and_exit_3(capsys):
    err = doctor.SetupError("cannot capture the screen: no display", "run inside a desktop session")
    assert cli.main(["text", "--dry-run", "what's on my screen"], runtime_factory=factory(exc=err)) == 3
    err = capsys.readouterr().err
    assert err.strip().splitlines()[-2:] == ["setup error: cannot capture the screen: no display",
                                        "  fix: run inside a desktop session"]
    assert "Traceback" not in err


def test_setup_hint_is_not_repeated():
    e = doctor.SetupError("mss is not installed: pip install x", "pip install x")
    assert cli._setup_message(e) == "setup error: mss is not installed: pip install x"


def test_text_warns_about_the_frontmost_window(capsys):
    assert cli.main(["text", "hi"], runtime_factory=factory()) == 0
    assert "frontmost window" in capsys.readouterr().err


class AppRuntime(FakeRuntime):
    async def text_turn(self, text, app=None):
        self.app = app
        return await super().text_turn(text)


def test_app_is_passed_to_a_runtime_that_accepts_it(capsys):
    assert cli.main(["text", "--app", "TextEdit", "type hello"], runtime_factory=AppRuntime) == 0
    assert FakeRuntime.last.app == "TextEdit"
    assert "frontmost window" not in capsys.readouterr().err


def test_app_with_a_runtime_that_cannot_target_apps_is_a_setup_error(capsys):
    assert cli.main(["text", "--app", "TextEdit", "hi"], runtime_factory=factory()) == 3
    assert "--app is not supported" in capsys.readouterr().err


def test_trace_shows_per_step_timing():
    t0 = 1000.0
    steps = [StepRecord(index=0, action=Action(kind="click", element=1), verdict=Verdict(decision="allow"),
                        outcome="ok", timestamp=t0 + 2.5),
             StepRecord(index=1, action=Action(kind="done", text="ok"), verdict=Verdict(decision="allow"),
                        outcome="ok", timestamp=t0 + 2.9)]
    lines = cli.summarize_turn(Turn(user="x", steps=steps, started=t0, status="done"))
    assert lines[0].endswith("(2.5 s)") and lines[1].endswith("(400 ms)")
    rec = SimpleNamespace(index=0, action=Action(kind="wait"), verdict=Verdict(decision="allow"), outcome="ok",
                          duration_ms=1234, timestamp=None)
    assert cli.summarize_turn(SimpleNamespace(steps=[rec], started=None))[0].endswith("(1.2 s)")


def test_skills_honours_config_dir(tmp_path, capsys):
    cfg_dir = tmp_path / "elsewhere"
    (cfg_dir / "skills").mkdir(parents=True)
    (cfg_dir / "config.toml").write_text("")
    (cfg_dir / "skills" / "standup.md").write_text("---\nname: standup\ntriggers: [write my standup]\n---\nx\n")
    assert cli.main(["--config", str(cfg_dir / "config.toml"), "skills"]) == 0
    assert "standup" in capsys.readouterr().out


def test_say_without_a_backend_fails(monkeypatch, capsys):
    import voice_agent.audio as audio

    monkeypatch.setattr(audio, "make_tts", lambda cfg: SimpleNamespace(name="none"))
    assert cli.main(["say", "hello"]) == 1


def test_doctor_fix_permissions_flag(monkeypatch, capsys):
    monkeypatch.setattr(doctor, "fix_permissions", lambda: 0)
    assert cli.main(["doctor", "--fix-permissions"]) == 0


# ---------------------------------------------------------------- doctor
def test_model_fix_suggests_an_installed_preset():
    assert doctor.model_fix("qwen3-vl:8b", ["llava:13b", "qwen2.5vl:7b"]).startswith(
        "ollama pull qwen3-vl:8b (or use the installed qwen2.5vl:7b")
    assert doctor.model_fix("qwen3-vl:8b", ["llava:13b"]) == "ollama pull qwen3-vl:8b"
    assert doctor.model_fix("qwen3:14b", ["qwen2.5vl:7b"], role="planner") == "ollama pull qwen3:14b"


def test_config_warnings_reach_doctor(tmp_path, monkeypatch, capsys):
    bad = tmp_path / "config.toml"
    bad.write_text('[ollama]\nvison_model = "qwen2.5vl:7b"\n')
    monkeypatch.setattr(doctor, "_default_list_models", lambda host, remote, timeout=3.0: [])
    cli.main(["--config", str(bad), "doctor", "--json"])
    import json

    checks = json.loads(capsys.readouterr().out)["checks"]
    config_rows = [c for c in checks if c["name"] == "Config"]
    assert config_rows and config_rows[0]["status"] == "WARN" and "vision_model" in config_rows[0]["detail"]


class Native:
    def __init__(self, listen=None, secure=None):
        self.listen, self.secure = listen, secure

    def listen_event_access(self):
        return self.listen

    def secure_input_enabled(self):
        return self.secure


def mac_rows(mods, native=None, env=None):
    rows = doctor.run_checks(Config(), importer=lambda n: mods.get(n, SimpleNamespace()), platform="darwin",
                             list_models=up("qwen2.5vl:7b"), which=lambda b: None,
                             env=env if env is not None else {"TERM_PROGRAM": "iTerm.app"},
                             native=native or Native())
    return {r.name: r for r in rows}


def av(status):
    return SimpleNamespace(AVMediaTypeAudio="soun",
                           AVCaptureDevice=SimpleNamespace(authorizationStatusForMediaType_=lambda m: status))


def test_doctor_mac_input_monitoring_and_mic_permission():
    by = mac_rows({"Quartz": SimpleNamespace(CGPreflightListenEventAccess=lambda: False), "AVFoundation": av(2)})
    assert by["Input Monitoring permission"].status == "FAIL"
    assert "iTerm2" in by["Input Monitoring permission"].fix and "--fix-permissions" in by["Input Monitoring permission"].fix
    assert by["Microphone permission"].status == "FAIL" and "silence" in by["Microphone permission"].detail
    by = mac_rows({"AVFoundation": av(3)}, native=Native(listen=doctor.IOHID_GRANTED))
    assert by["Input Monitoring permission"].status == "OK"
    assert by["Microphone permission"].status == "OK"
    by = mac_rows({"AVFoundation": av(0)})
    assert by["Microphone permission"].status == "WARN" and "not asked" in by["Microphone permission"].detail
    assert by["Permissions go to"].detail.startswith("permissions attach to iTerm2")
    assert by["Model: qwen3-vl:8b"].fix.endswith("vision_model in config.toml)")


def test_doctor_secure_input_warning():
    assert "Secure keyboard entry" not in mac_rows({}, native=Native(secure=False))
    assert mac_rows({}, native=Native(secure=True))["Secure keyboard entry"].status == "WARN"


def test_doctor_tts_piper_needs_a_voice():
    cfg = Config()
    cfg.audio.tts = "piper"
    rows = doctor.run_checks(cfg, importer=lambda n: SimpleNamespace(), platform="linux", list_models=down,
                             which=lambda b: None, env={}, piper_voice=lambda v: None)
    assert {r.name: r for r in rows}["Text to speech"].status == "WARN"
    rows = doctor.run_checks(cfg, importer=lambda n: SimpleNamespace(), platform="linux", list_models=down,
                             which=lambda b: None, env={}, piper_voice=lambda v: "/voices/en.onnx")
    assert {r.name: r for r in rows}["Text to speech"].status == "OK"


def test_terminal_app_detection():
    assert doctor.terminal_app({"TERM_PROGRAM": "Apple_Terminal"}) == "Terminal"
    assert doctor.terminal_app({"TERM_PROGRAM": "vscode", "CURSOR_TRACE_ID": "x"}) == "Cursor"
    assert doctor.terminal_app({}) is None


def test_stderr_shows_no_traceback_unless_verbose(tmp_path, capsys):
    import logging

    from voice_agent.logging_setup import setup_logging

    log = logging.getLogger("voice_agent.test")
    for verbose in (False, True):
        setup_logging(None, verbose=verbose, to_file=False)
        try:
            raise RuntimeError("boom")
        except RuntimeError:
            log.exception("turn failed")
        err = capsys.readouterr().err
        assert "turn failed" in err
        assert ("Traceback" in err) is verbose


def test_trace_shows_phase_timing():
    step = StepRecord(index=0, action=Action(kind="click", element=1), verdict=Verdict(decision="allow"),
                      outcome="ok", timing={"observe_ms": 300, "model_ms": 1900, "act_ms": 200})
    line = cli.summarize_turn(Turn(user="x", steps=[step], status="done"))[0]
    assert line.endswith("(2.4 s: look 300 ms, think 1.9 s, act 200 ms)")


def test_runtime_setup_error_is_exit_3_without_traceback(capsys):
    from voice_agent.runtime import SetupError

    assert cli.main(["text", "hi"], runtime_factory=factory(exc=SetupError("couldn't bring Foo to the front"))) == 3
    err = capsys.readouterr().err
    assert "setup error: couldn't bring Foo to the front" in err and "Traceback" not in err


def test_config_warnings_reach_the_runtime(tmp_path, monkeypatch):
    import voice_agent.runtime as runtime

    seen = {}

    class R(FakeRuntime):
        def __init__(self, cfg, warnings=None):
            super().__init__(cfg)
            seen["warnings"] = warnings

    monkeypatch.setattr(runtime, "Runtime", R)
    bad = tmp_path / "config.toml"
    bad.write_text('[ollama]\nvison_model = "x"\n')
    assert cli.main(["--config", str(bad), "text", "hi"]) == 0
    assert seen["warnings"] and "vision_model" in seen["warnings"][0]
