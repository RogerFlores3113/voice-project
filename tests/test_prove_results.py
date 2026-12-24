"""voice_agent.prove.results: merging evidence folders into docs/RESULTS.md."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from voice_agent.prove import results as R

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
ALL = [f"S{i}" for i in range(1, 12)]


def make_run(root: Path, name: str, *, platform="linux", planner="scripted", audio="device",
             started="2026-12-24T10:00:00Z", statuses=None, env=None, extra=None) -> Path:
    statuses = statuses if statuses is not None else {s: "pass" for s in ALL}
    d = root / name
    d.mkdir(parents=True)
    report = {
        "platform": platform, "planner": planner, "audio_path": audio, "started": started,
        "duration_s": 12.5,
        "scenarios": [
            {"id": sid, "name": sid, "status": st,
             "checks": [{"what": "x", "expected": "y", "actual": "y", "ok": st == "pass"}],
             "evidence": [f"steps/01-{sid}-1.png"], "notes": ""}
            for sid, st in statuses.items()
        ],
    }
    report.update(extra or {})
    (d / "report.json").write_text(json.dumps(report))
    (d / "report.md").write_text("# report\n")
    if env is not None:
        (d / "env.json").write_text(json.dumps(env))
    return d


def table(md: str) -> dict[str, dict[str, str]]:
    """Capability title -> {platform: cell} from the rendered page."""
    rows: dict[str, dict[str, str]] = {}
    lines = md.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("| Capability"))
    for ln in lines[start + 2:]:
        if not ln.startswith("|"):
            break
        parts = [p.strip() for p in ln.strip("|").split(" | ")]
        rows[parts[0]] = dict(zip(R.PLATFORMS, parts[2:]))
    return rows


def render(tmp_path: Path, *dirs: Path) -> dict[str, dict[str, str]]:
    out = tmp_path / "docs" / "RESULTS.md"
    assert R.write_results(list(dirs), out, now=NOW) == 0
    return table(out.read_text())


def title(key: str) -> str:
    return next(c.title for c in R.CAPABILITIES if c.key == key)


def test_empty_page_is_all_not_yet_run(tmp_path):
    md = R.render([], tmp_path / "RESULTS.md", now=NOW)
    rows = table(md)
    assert len(rows) == len(R.CAPABILITIES)
    assert all(v == R.NOT_YET_RUN for row in rows.values() for v in row.values())
    assert "No real runs yet." in md


def test_required_capability_rows_present():
    keys = {c.key for c in R.CAPABILITIES}
    assert {"stt", "tts", "screen_capture", "a11y_labels", "act_real_app", "confirm_yes",
            "confirm_no", "confirm_silence", "kill_hotkey", "focus_pin", "overlay_hidden",
            "spoken_reply", "vision_planning", "ollama_local"} <= keys


def test_scripted_run_proves_all_but_ollama_rows(tmp_path):
    ev = tmp_path / "evidence"
    make_run(ev, "20261224-linux-scripted")
    rows = render(tmp_path, ev)
    for cap in R.CAPABILITIES:
        c = rows[cap.title]
        if cap.needs_ollama:
            assert c["linux"] == R.NOT_YET_RUN, cap.key
        else:
            assert c["linux"].startswith("proven (scripted, device, [evidence]("), (cap.key, c)
        assert c["windows"] == R.NOT_YET_RUN and c["macos"] == R.NOT_YET_RUN


def test_link_is_relative_to_results_page(tmp_path):
    ev = tmp_path / "evidence"
    make_run(ev, "run1")
    rows = render(tmp_path, ev)
    assert "[evidence](../evidence/run1/report.md)" in rows[title("act_real_app")]["linux"]


def test_ollama_run_proves_vision_and_local(tmp_path):
    ev = tmp_path / "ev"
    make_run(ev, "win-ollama", platform="windows", planner="ollama:qwen3-vl:2b", audio="file",
             env={"ollama_host": "http://127.0.0.1:11434", "model_digests": {"qwen3-vl:2b": "sha256:abc123"}})
    rows = render(tmp_path, ev)
    assert rows[title("vision_planning")]["windows"].startswith("proven (ollama:qwen3-vl:2b, file,")
    assert rows[title("ollama_local")]["windows"].startswith("proven (ollama:qwen3-vl:2b, file,")
    md = (tmp_path / "docs" / "RESULTS.md").read_text()
    assert "sha256:abc123" in md


def test_remote_ollama_host_fails_local_only(tmp_path):
    ev = tmp_path / "ev"
    make_run(ev, "remote", planner="ollama:qwen3-vl:2b", env={"ollama": {"host": "http://10.0.0.5:11434"}})
    rows = render(tmp_path, ev)
    assert rows[title("ollama_local")]["linux"].startswith("failed (")
    assert rows[title("vision_planning")]["linux"].startswith("proven (")


def test_text_audio_does_not_prove_stt(tmp_path):
    ev = tmp_path / "ev"
    make_run(ev, "text-run", audio="text")
    rows = render(tmp_path, ev)
    assert rows[title("stt")]["linux"] == R.NOT_YET_RUN
    assert rows[title("act_real_app")]["linux"].startswith("proven (scripted, text,")


def test_scenario_level_audio_path_overrides_run(tmp_path):
    ev = tmp_path / "ev"
    d = make_run(ev, "mixed", audio="text", statuses={"S8": "pass"})
    data = json.loads((d / "report.json").read_text())
    for sc in data["scenarios"]:
        if sc["id"] == "S8":
            sc["audio_path"] = "file"
    (d / "report.json").write_text(json.dumps(data))
    rows = render(tmp_path, ev)
    assert rows[title("stt_accuracy")]["linux"].startswith("proven (scripted, file,")


def test_failed_and_skipped(tmp_path):
    ev = tmp_path / "ev"
    make_run(ev, "mac", platform="darwin", statuses={"S1": "fail", "S3": "error", "S4": "skip"})
    rows = render(tmp_path, ev)
    assert rows[title("act_real_app")]["macos"].startswith("failed (scripted, device, [evidence](")
    assert rows[title("confirm_yes")]["macos"].startswith("failed (")
    assert rows[title("confirm_no")]["macos"] == R.NOT_YET_RUN  # skip is not a result
    assert rows[title("kill_hotkey")]["macos"] == R.NOT_YET_RUN


def test_pass_wins_over_fail_and_notes_newer_failure(tmp_path):
    ev = tmp_path / "ev"
    make_run(ev, "a-old-pass", started="2026-12-24T09:00:00Z", statuses={"S6": "pass"})
    make_run(ev, "b-new-fail", started="2026-12-24T11:00:00Z", statuses={"S6": "fail"})
    rows = render(tmp_path, ev)
    c = rows[title("kill_hotkey")]["linux"]
    assert c.startswith("proven (scripted, device, [evidence](../ev/a-old-pass/report.md))")
    assert "latest run failed ([evidence](../ev/b-new-fail/report.md))" in c


def test_prefers_device_audio_and_lists_each_planner(tmp_path):
    ev = tmp_path / "ev"
    make_run(ev, "file-run", audio="file", started="2026-12-24T12:00:00Z")
    make_run(ev, "dev-run", audio="device", started="2026-12-24T08:00:00Z")
    make_run(ev, "oll-run", planner="ollama:qwen2.5vl:3b", audio="file")
    rows = render(tmp_path, ev)
    c = rows[title("act_real_app")]["linux"]
    parts = c.split("<br>")
    assert parts[0].startswith("proven (scripted, device, [evidence](../ev/dev-run/")
    assert parts[1].startswith("proven (ollama:qwen2.5vl:3b, file,")


def test_fake_runs_are_excluded(tmp_path):
    ev = tmp_path / "ev"
    make_run(ev, "fake1", planner="fake")
    make_run(ev, "fake2", extra={"real": False})
    out = tmp_path / "RESULTS.md"
    assert R.write_results([ev], out, now=NOW) == 0
    md = out.read_text()
    assert all(v == R.NOT_YET_RUN for row in table(md).values() for v in row.values())
    assert "## Excluded" in md and "fake1" in md and "fake2" in md


def test_unreadable_report_is_listed_not_fatal(tmp_path):
    ev = tmp_path / "ev"
    make_run(ev, "good")
    bad = ev / "bad"
    bad.mkdir()
    (bad / "report.json").write_text("{not json")
    out = tmp_path / "RESULTS.md"
    assert R.write_results([ev], out, now=NOW) == 0
    md = out.read_text()
    assert "unreadable:" in md
    assert table(md)[title("tts")]["linux"].startswith("proven (")


def test_no_reports_is_setup_error(tmp_path, capsys):
    empty = tmp_path / "nothing"
    empty.mkdir()
    out = tmp_path / "RESULTS.md"
    assert R.write_results([empty], out, now=NOW) == 3
    assert not out.exists()
    assert "no report.json" in capsys.readouterr().err


def test_three_platforms_side_by_side(tmp_path):
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    make_run(a, "l", platform="linux")
    make_run(b, "w", platform="win32", audio="file")
    make_run(c, "m", platform="macos", statuses={"S1": "fail"})
    rows = render(tmp_path, a, b, c)
    row = rows[title("act_real_app")]
    assert row["linux"].startswith("proven (scripted, device,")
    assert row["windows"].startswith("proven (scripted, file,")
    assert row["macos"].startswith("failed (")


def test_report_json_path_accepted_and_deduplicated(tmp_path):
    ev = tmp_path / "ev"
    d = make_run(ev, "r")
    runs, problems = R.load_runs([ev, d / "report.json", d])
    assert len(runs) == 1 and not problems


def test_main_cli(tmp_path):
    ev = tmp_path / "ev"
    make_run(ev, "r", platform="windows")
    out = tmp_path / "out" / "RESULTS.md"
    assert R.main(["--report", str(ev), "--results", str(out)]) == 0
    assert "proven (" in out.read_text()


def test_missing_required_keys_rejected(tmp_path):
    p = tmp_path / "report.json"
    p.write_text(json.dumps({"platform": "linux"}))
    with pytest.raises(R.ReportError, match="missing"):
        R.load_run(p)


def test_checked_in_results_page_matches_empty_render():
    """docs/RESULTS.md has exactly one row per capability (regenerated after real runs)."""
    page = Path(__file__).resolve().parents[1] / "docs" / "RESULTS.md"
    if not page.exists():
        pytest.skip("docs/RESULTS.md not generated")
    rows = table(page.read_text())
    assert set(rows) == {c.title for c in R.CAPABILITIES}


def test_evidence_url_file_makes_links_public(tmp_path):
    ev = tmp_path / "ev"
    d = make_run(ev, "ci-run")
    (d / ".evidence_url").write_text("https://github.com/o/r/tree/evidence/linux-1-1/run\n")
    rows = render(tmp_path, ev)
    assert "https://github.com/o/r/tree/evidence/linux-1-1/run/report.md" in rows[title("act_real_app")]["linux"]


def test_mic_device_needs_device_audio(tmp_path):
    ev = tmp_path / "ev"
    make_run(ev, "win-file", platform="win32", audio="file", statuses={"S1": "pass", "S3": "pass", "S8": "pass"})
    make_run(ev, "lin-dev", audio="device", statuses={"S1": "pass"})
    rows = render(tmp_path, ev)
    assert rows[title("mic_device")]["windows"] == R.NOT_YET_RUN
    assert rows[title("stt")]["windows"].startswith("proven (scripted, file,")
    assert rows[title("mic_device")]["linux"].startswith("proven (scripted, device,")
