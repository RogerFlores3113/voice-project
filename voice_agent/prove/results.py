"""Merge `voice-agent prove` evidence folders into the results page (docs/RESULTS.md).

The page has one row per capability and one column per platform. A cell is:

- ``proven (PLANNER, AUDIO PATH, evidence)``: a scenario that proves the capability passed in a
  real harness run. One entry per planner kind (scripted, ollama), best audio path first.
- ``failed (PLANNER, AUDIO PATH, evidence)``: the scenarios were run and none passed.
- ``not yet run``: no evidence folder covers it.

Rules (see docs/PROVING.md):

- Only real runs count: a report.json with ``"real": false`` or a planner of ``fake`` is listed
  under "Excluded" and never proves anything.
- Scripted-planner runs prove everything except "real vision model planning" and "Ollama
  local-only", which need ``planner: ollama:NAME``.
- "Speech to text" needs a run whose audio path for that scenario is ``device`` or ``file``
  (``text`` skips speech entirely).
- "Ollama local-only" also needs the recorded Ollama host (env.json) to be loopback when the
  host was recorded; a non-loopback host makes the cell fail.

Entry points: :func:`write_results` (used by ``voice-agent prove --report DIR... --results
FILE``) and ``python -m voice_agent.prove.results --report DIR... --results FILE``.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

PLATFORMS: tuple[str, ...] = ("linux", "windows", "macos")
PLATFORM_TITLES = {"linux": "Linux", "windows": "Windows", "macos": "macOS"}
_PLATFORM_ALIASES = {
    "linux": "linux", "ubuntu": "linux",
    "windows": "windows", "win32": "windows", "win": "windows",
    "macos": "macos", "darwin": "macos", "mac": "macos", "osx": "macos",
}
_AUDIO_RANK = {"device": 0, "file": 1, "text": 2}
PASS = "pass"
FAILED_STATUSES = frozenset({"fail", "error"})
NOT_YET_RUN = "not yet run"


class ReportError(ValueError):
    """A report.json that can't be read or doesn't fit the schema."""


@dataclass(frozen=True)
class Capability:
    key: str
    title: str
    scenarios: tuple[str, ...]          # any one of these passing proves it
    needs_ollama: bool = False          # planner must be ollama:NAME
    needs_audio: bool = False           # audio path must be device or file
    needs_device: bool = False          # audio must have gone through a microphone device
    needs_local_host: bool = False      # recorded Ollama host must be loopback


CAPABILITIES: tuple[Capability, ...] = (
    Capability("stt", "Speech to text drives a real action (speech -> STT -> act)", ("S1",), needs_audio=True),
    Capability("mic_device", "Microphone device path (speech recorded from an input device)", ("S1", "S3", "S8"),
               needs_audio=True, needs_device=True),
    Capability("stt_accuracy", "Speech to text accuracy (every command phrase, WER <= 0.2)", ("S8",),
               needs_audio=True),
    Capability("tts", "Text to speech (real audio out)", ("S9",)),
    Capability("screen_capture", "Screen capture", ("S2", "S10", "S1")),
    Capability("a11y_labels", "Accessibility labels", ("S10", "S1")),
    Capability("act_real_app", "Click / type in a real app", ("S1",)),
    Capability("confirm_yes", "Confirmation: yes runs the step", ("S3",)),
    Capability("confirm_no", "Confirmation: no skips the step", ("S4",)),
    Capability("confirm_silence", "Confirmation: no answer counts as no", ("S5",)),
    Capability("kill_hotkey", "Kill hotkey stops typing", ("S6",)),
    Capability("stop_in_confirm", "Stop during a confirmation leaves no side effects", ("S11",)),
    Capability("focus_pin", "Focus pin (acts only in the app it looked at)", ("S7",)),
    Capability("overlay_hidden", "Overlay hidden from the agent", ("S10",)),
    Capability("spoken_reply", "Spoken reply about the screen", ("S2",)),
    Capability("vision_planning", "Real vision model planning", ("S1", "S2", "S3"), needs_ollama=True),
    Capability("ollama_local", "Ollama local-only", ("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8",
                                                   "S9", "S10", "S11"),
               needs_ollama=True, needs_local_host=True),
)


@dataclass
class Run:
    dir: Path
    platform: str
    planner: str
    audio_path: str
    started: str
    duration_s: float
    scenarios: list[dict[str, Any]]
    env: dict[str, Any] = field(default_factory=dict)
    real: bool = True
    exclude_reason: str = ""

    @property
    def is_ollama(self) -> bool:
        return self.planner.startswith("ollama:")

    @property
    def planner_kind(self) -> str:
        return "ollama" if self.is_ollama else self.planner

    def scenario(self, sid: str) -> dict[str, Any] | None:
        for s in self.scenarios:
            if str(s.get("id", "")).upper() == sid:
                return s
        return None

    def audio_for(self, scenario: dict[str, Any]) -> str:
        return str(scenario.get("audio_path") or self.audio_path or "text").lower()

    def ollama_host(self) -> str | None:
        env = self.env or {}
        for key in ("ollama_host", "OLLAMA_HOST"):
            if isinstance(env.get(key), str):
                return env[key]
        oll = env.get("ollama")
        if isinstance(oll, dict) and isinstance(oll.get("host"), str):
            return oll["host"]
        return None

    def model_digest(self) -> str | None:
        env = self.env or {}
        digests = env.get("model_digests") or env.get("models")
        if isinstance(digests, dict):
            name = self.planner.split(":", 1)[1] if self.is_ollama else None
            val = digests.get(name) if name else None
            if val is None and len(digests) == 1:
                val = next(iter(digests.values()))
            if isinstance(val, dict):
                val = val.get("digest")
            if isinstance(val, str):
                return val
        oll = env.get("ollama")
        if isinstance(oll, dict) and isinstance(oll.get("digest"), str):
            return oll["digest"]
        return None


@dataclass(frozen=True)
class Hit:
    run: Run
    scenario_id: str
    status: str
    audio: str


def normalize_platform(name: str) -> str:
    return _PLATFORM_ALIASES.get(str(name).strip().lower(), str(name).strip().lower())


def _is_loopback(host: str) -> bool:
    url = host if "://" in host else f"http://{host}"
    h = (urlparse(url).hostname or "").strip("[]").lower()
    if h in ("localhost", "localhost.localdomain"):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def load_run(report_json: Path) -> Run:
    """Read one evidence folder. Raises ReportError for a report that does not fit the schema."""
    try:
        data = json.loads(report_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise ReportError(f"{report_json}: cannot read report.json ({e})") from e
    if not isinstance(data, dict):
        raise ReportError(f"{report_json}: report.json is not an object")
    missing = [k for k in ("platform", "planner", "scenarios") if k not in data]
    if missing:
        raise ReportError(f"{report_json}: missing {', '.join(missing)}")
    scenarios = data.get("scenarios")
    if not isinstance(scenarios, list):
        raise ReportError(f"{report_json}: scenarios is not a list")
    env: dict[str, Any] = {}
    env_path = report_json.parent / "env.json"
    if env_path.is_file():
        try:
            loaded = json.loads(env_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                env = loaded
        except (OSError, json.JSONDecodeError):
            env = {}
    run = Run(
        dir=report_json.parent,
        platform=normalize_platform(data["platform"]),
        planner=str(data["planner"]),
        audio_path=str(data.get("audio_path") or "text").lower(),
        started=str(data.get("started") or ""),
        duration_s=float(data.get("duration_s") or 0),
        scenarios=[s for s in scenarios if isinstance(s, dict)],
        env=env,
    )
    if data.get("real") is False:
        run.real, run.exclude_reason = False, "marked not real (\"real\": false)"
    elif run.planner.lower() in ("fake", "stub"):
        run.real, run.exclude_reason = False, f"planner {run.planner} is not a real run"
    elif run.platform not in PLATFORMS:
        run.real, run.exclude_reason = False, f"unknown platform {data['platform']!r}"
    return run


def find_reports(paths: Iterable[Path]) -> list[Path]:
    """report.json files in the given evidence folders (searched recursively), de-duplicated."""
    found: dict[Path, None] = {}
    for p in paths:
        p = Path(p)
        if p.is_file() and p.name == "report.json":
            found[p.resolve()] = None
        elif p.is_dir():
            for r in sorted(p.rglob("report.json")):
                found[r.resolve()] = None
    return list(found)


def load_runs(paths: Iterable[Path]) -> tuple[list[Run], list[str]]:
    runs: list[Run] = []
    problems: list[str] = []
    for r in find_reports(paths):
        try:
            runs.append(load_run(r))
        except ReportError as e:
            problems.append(str(e))
    runs.sort(key=lambda r: (r.started, str(r.dir)))
    return runs, problems


def hits_for(cap: Capability, platform: str, runs: Iterable[Run]) -> list[Hit]:
    """Every attempt (scenario result) that could count toward `cap` on `platform`."""
    out: list[Hit] = []
    for run in runs:
        if not run.real or run.platform != platform:
            continue
        if cap.needs_ollama and not run.is_ollama:
            continue
        for sid in cap.scenarios:
            sc = run.scenario(sid)
            if sc is None:
                continue
            status = str(sc.get("status", "")).lower()
            audio = run.audio_for(sc)
            if cap.needs_device and audio != "device":
                continue
            if cap.needs_audio and audio not in ("device", "file"):
                continue
            if status == PASS and cap.needs_local_host:
                host = run.ollama_host()
                if host is not None and not _is_loopback(host):
                    status = "fail"
            out.append(Hit(run, sid, status, audio))
    return out


def _link(run: Run, results_dir: Path) -> str:
    # A CI evidence folder fetched from its evidence branch carries the branch URL in .evidence_url,
    # so the page links to the copy everyone can open instead of a local path.
    url_file = run.dir / ".evidence_url"
    if url_file.is_file():
        base = url_file.read_text(encoding="utf-8").strip().rstrip("/")
        if base.startswith("https://"):
            return f"{base}/report.md"
    target = run.dir / "report.md"
    if not target.exists():
        target = run.dir / "report.json"
    try:
        rel = os.path.relpath(target, results_dir)
    except ValueError:  # different drives on Windows
        rel = str(target)
    return rel.replace(os.sep, "/")


def _best(hits: list[Hit]) -> Hit:
    """Best audio path first (device, file, text), then the most recent run."""
    newest_first = sorted(hits, key=lambda h: (h.run.started, str(h.run.dir)), reverse=True)
    return min(newest_first, key=lambda h: _AUDIO_RANK.get(h.audio, 9))


def _newest(hits: list[Hit]) -> Hit:
    return max(hits, key=lambda h: (h.run.started, str(h.run.dir)))


def _entry(h: Hit, results_dir: Path) -> str:
    return f"{h.run.planner}, {h.audio}, [evidence]({_link(h.run, results_dir)})"


def cell(cap: Capability, platform: str, runs: list[Run], results_dir: Path) -> str:
    hits = hits_for(cap, platform, runs)
    passes = [h for h in hits if h.status == PASS]
    fails = [h for h in hits if h.status in FAILED_STATUSES]
    if passes:
        kinds: dict[str, list[Hit]] = {}
        for h in passes:
            kinds.setdefault(h.run.planner_kind, []).append(h)
        order = sorted(kinds, key=lambda k: (k != "scripted", k))
        text = "<br>".join(f"proven ({_entry(_best(kinds[k]), results_dir)})" for k in order)
        if fails:
            newest_fail, newest_pass = _newest(fails), _newest(passes)
            if newest_fail.run.started > newest_pass.run.started:
                text += f"<br>latest run failed ([evidence]({_link(newest_fail.run, results_dir)}))"
        return text
    if fails:
        return f"failed ({_entry(_newest(fails), results_dir)})"
    return NOT_YET_RUN


def _md_escape(s: str) -> str:
    return s.replace("|", "\\|")


def render(runs: list[Run], results_path: Path, *, now: datetime | None = None,
           problems: list[str] | None = None) -> str:
    results_dir = Path(results_path).resolve().parent
    now = now or datetime.now(UTC)
    real = [r for r in runs if r.real]
    excluded = [r for r in runs if not r.real]
    lines = [
        "# Results",
        "",
        "Generated by `voice-agent prove --report DIR... --results docs/RESULTS.md`. Do not edit by hand:",
        "rerun the command on the evidence folders instead.",
        "",
        f"Evidence folders: {len(real)} real run(s); last generated {now.strftime('%Y-%m-%d %H:%M UTC')}.",
        "",
        "A cell says **proven** only when a scenario that proves the capability passed in a real harness",
        "run (real screen, real input, real speech path) on that platform. Each proof names the planner",
        "(`scripted` = the harness's scripted planner grounded on the live screen; `ollama:NAME` = the real",
        "vision model), the audio path (`device` = through a microphone device, `file` = WAV into the same",
        "speech to text without a device, `text` = no audio) and links to the evidence folder.",
        "Scripted runs prove everything except the two Ollama rows. Rows proven only on the `file`",
        "path never went through a microphone device: the \"Microphone device path\" row shows where",
        "that has been proven. See docs/PROVING.md and docs/CI.md.",
        "",
        "| Capability | Scenarios | " + " | ".join(PLATFORM_TITLES[p] for p in PLATFORMS) + " |",
        "|---|---|" + "---|" * len(PLATFORMS),
    ]
    for cap in CAPABILITIES:
        scen = ", ".join(cap.scenarios) if not cap.needs_local_host else "any, with an Ollama planner"
        cells = [cell(cap, p, runs, results_dir) for p in PLATFORMS]
        lines.append(f"| {_md_escape(cap.title)} | {scen} | " + " | ".join(cells) + " |")
    lines += ["", "## Runs", ""]
    if real:
        lines += ["| Started | Platform | Planner | Model digest | Audio | Passed | Evidence |",
                  "|---|---|---|---|---|---|---|"]
        for r in real:
            passed = sum(1 for s in r.scenarios if str(s.get("status", "")).lower() == PASS)
            ran = sum(1 for s in r.scenarios if str(s.get("status", "")).lower() != "skip")
            digest = (r.model_digest() or "")[:19] or "-"
            lines.append(f"| {r.started or '-'} | {PLATFORM_TITLES.get(r.platform, r.platform)} | "
                         f"{_md_escape(r.planner)} | {digest} | {r.audio_path} | {passed}/{ran} | "
                         f"[report]({_link(r, results_dir)}) |")
    else:
        lines.append("No real runs yet.")
    if excluded or problems:
        lines += ["", "## Excluded", ""]
        for r in excluded:
            lines.append(f"- [{r.dir.name}]({_link(r, results_dir)}): {r.exclude_reason}")
        for p in problems or []:
            lines.append(f"- unreadable: {p}")
    return "\n".join(lines) + "\n"


def write_results(report_dirs: Iterable[Path | str], results_path: Path | str = "docs/RESULTS.md",
                  *, now: datetime | None = None, out=None) -> int:
    """Merge evidence folders into `results_path`. Returns a CLI exit code (0 ok, 3 nothing found)."""
    out = out or sys.stdout
    dirs = [Path(d) for d in report_dirs]
    missing = [d for d in dirs if not d.exists()]
    for d in missing:
        print(f"warning: {d} does not exist", file=sys.stderr)
    runs, problems = load_runs(d for d in dirs if d.exists())
    for p in problems:
        print(f"warning: {p}", file=sys.stderr)
    if dirs and not runs:
        print("setup error: no report.json found in " + ", ".join(map(str, dirs)), file=sys.stderr)
        return 3
    results_path = Path(results_path)
    results_path.parent.mkdir(parents=True, exist_ok=True)
    results_path.write_text(render(runs, results_path, now=now, problems=problems), encoding="utf-8")
    real = sum(1 for r in runs if r.real)
    print(f"wrote {results_path} from {real} real run(s)" + (f", {len(runs) - real} excluded" if len(runs) > real else ""),
          file=out)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="voice-agent prove --report",
                                 description="Merge prove evidence folders into the results page.")
    ap.add_argument("--report", nargs="+", required=True, metavar="DIR",
                    help="evidence folders (or parents of them; searched for report.json)")
    ap.add_argument("--results", default="docs/RESULTS.md", metavar="FILE", help="page to write")
    args = ap.parse_args(argv)
    return write_results(args.report, args.results)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
