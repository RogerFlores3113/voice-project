"""doctor: every check returns rows, never raises, even with everything missing."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from voice_agent import doctor
from voice_agent.config import Config


def missing(name: str):
    raise ImportError(f"No module named {name!r}")


def down(host: str, remote: bool):
    raise ConnectionError("connection refused")


@pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
def test_everything_missing_gives_rows_not_exceptions(platform: str) -> None:
    rows = doctor.run_checks(Config(), importer=missing, platform=platform, list_models=down,
                             which=lambda _: None, env={})
    assert rows and all(isinstance(r, doctor.Check) for r in rows)
    assert {r.status for r in rows} <= {"OK", "WARN", "FAIL"}
    by = {r.name: r for r in rows}
    assert by["Ollama"].status == "FAIL" and "ollama serve" in by["Ollama"].fix
    assert by["Model: qwen3-vl:8b"].status == "WARN"
    assert by["Speech to text"].status == "FAIL"
    assert by["Microphone"].status == "FAIL"
    assert by["Global hotkeys (pynput)"].status == "WARN"
    assert by["Overlay window (pywebview)"].status == "WARN"
    for r in rows:
        if r.status != "OK":
            assert r.fix, f"{r.name} has no fix hint"
    if platform == "darwin":
        assert by["Accessibility permission"].status == "WARN"
        assert by["Screen Recording permission"].status == "WARN"
        assert "Input Monitoring" in by["Input Monitoring permission"].fix
        assert "Menu bar (rumps)" in by
    out = json.loads(doctor.to_json(rows))
    assert out["ok"] is False and len(out["checks"]) == len(rows)
    assert "fix:" in doctor.format_table(rows)
    assert doctor.exit_code(rows) == 1


def test_weird_import_errors_are_contained() -> None:
    def explode(name: str):
        raise OSError("PortAudio library not found")

    rows = doctor.run_checks(Config(), importer=explode, platform="linux", list_models=down,
                             which=lambda _: None, env={})
    assert any(r.name == "Microphone" and "PortAudio" in r.detail for r in rows)


def test_a_crashing_check_becomes_a_fail_row(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor.Doctor, "check_tts", lambda self: 1 / 0)
    rows = doctor.run_checks(Config(), importer=missing, platform="linux", list_models=down, env={})
    crashed = [r for r in rows if r.name == "Text to speech"]
    assert crashed and crashed[0].status == "FAIL" and "ZeroDivisionError" in crashed[0].detail


def test_healthy_mac() -> None:
    mods = {
        "ApplicationServices": SimpleNamespace(AXIsProcessTrusted=lambda: True),
        "Quartz": SimpleNamespace(CGPreflightScreenCaptureAccess=lambda: True),
        "sounddevice": SimpleNamespace(query_devices=lambda: [{"name": "MacBook Mic", "max_input_channels": 1},
                                                              {"name": "Speakers", "max_input_channels": 0}]),
    }

    def importer(name: str):
        return mods.get(name, SimpleNamespace())

    cfg = Config()
    cfg.ollama.planner_model = "qwen3:14b"
    rows = doctor.run_checks(cfg, importer=importer, platform="darwin",
                             list_models=lambda h, r: ["qwen3-vl:8b", "qwen3:14b"],
                             which=lambda b: "/usr/bin/say" if b == "say" else None, env={})
    by = {r.name: r for r in rows}
    assert by["Accessibility permission"].status == "OK"
    assert by["Screen Recording permission"].status == "OK"
    assert by["Microphone"].status == "OK" and "MacBook Mic" in by["Microphone"].detail
    assert by["Model: qwen3:14b"].status == "OK"
    assert by["Text to speech"].detail == "say available"
    assert by["Input Monitoring permission"].status == "WARN"  # can't be checked


def test_permissions_denied_and_model_not_pulled() -> None:
    mods = {"ApplicationServices": SimpleNamespace(AXIsProcessTrusted=lambda: False),
            "Quartz": SimpleNamespace(CGPreflightScreenCaptureAccess=lambda: False),
            "sounddevice": SimpleNamespace(query_devices=lambda: [])}
    rows = doctor.run_checks(Config(), importer=lambda n: mods.get(n, SimpleNamespace()), platform="darwin",
                             list_models=lambda h, r: ["llama3:8b"], which=lambda b: None, env={})
    by = {r.name: r for r in rows}
    assert by["Accessibility permission"].status == "FAIL"
    assert by["Screen Recording permission"].status == "FAIL"
    assert by["Microphone"].status == "FAIL"
    assert by["Model: qwen3-vl:8b"].status == "FAIL" and by["Model: qwen3-vl:8b"].fix == "ollama pull qwen3-vl:8b"


def test_remote_ollama_not_contacted_without_opt_in() -> None:
    cfg = Config()
    cfg.ollama.host = "http://10.1.2.3:11434"
    contacted: list[str] = []

    def lm(host: str, remote: bool):
        contacted.append(host)
        raise ConnectionError("down")

    rows = doctor.run_checks(cfg, importer=missing, platform="linux", list_models=lm, env={})
    assert "http://10.1.2.3:11434" not in contacted
    by = {r.name: r for r in rows}
    assert by["Privacy (Ollama host)"].status == "FAIL"
    assert by["Ollama"].status == "FAIL"
    assert "Ollama (loopback)" in by
