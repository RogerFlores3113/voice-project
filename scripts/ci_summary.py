#!/usr/bin/env python3
"""Write a GitHub job summary from `voice-agent prove` evidence folders.

Usage: ci_summary.py --evidence DIR [--results FILE] [--title TEXT] [--exit NAME=CODE ...]

Appends to $GITHUB_STEP_SUMMARY when set, else prints to stdout. Stdlib only, so it runs even
when the voice-agent install failed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

MAX_REPORT_CHARS = 60_000      # GitHub caps a step summary at 1 MiB; keep each report short
EXIT_MEANING = {"0": "all selected scenarios passed", "1": "some scenarios failed",
                "3": "setup problem", "": "did not run"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--evidence", required=True, type=Path)
    ap.add_argument("--results", type=Path)
    ap.add_argument("--title", default="voice-agent prove")
    ap.add_argument("--exit", action="append", default=[], metavar="NAME=CODE")
    a = ap.parse_args()

    out: list[str] = [f"## {a.title}", ""]
    if a.exit:
        out += ["| run | exit | meaning |", "|---|---|---|"]
        for item in a.exit:
            name, _, code = item.partition("=")
            out.append(f"| {name} | {code or '-'} | {EXIT_MEANING.get(code, 'unexpected')} |")
        out.append("")
    reports = sorted(a.evidence.rglob("report.json")) if a.evidence.is_dir() else []
    if not reports:
        out.append("No evidence folder was produced (the harness did not get far enough to write one).")
    for rj in reports:
        d = rj.parent
        try:
            data = json.loads(rj.read_text(encoding="utf-8"))
            sc = data.get("scenarios", [])
            passed = sum(1 for s in sc if s.get("status") == "pass")
            ran = sum(1 for s in sc if s.get("status") != "skip")
            out.append(f"### {d.name}: {passed}/{ran} passed "
                       f"(planner {data.get('planner')}, audio {data.get('audio_path')})")
        except (OSError, ValueError) as e:
            out.append(f"### {d.name}: unreadable report.json ({e})")
        md = d / "report.md"
        if md.is_file():
            text = md.read_text(encoding="utf-8", errors="replace")
            if len(text) > MAX_REPORT_CHARS:
                text = text[:MAX_REPORT_CHARS] + "\n\n(cut; the full report.md is in the artifact)\n"
            out += ["<details><summary>report.md</summary>", "", text, "", "</details>", ""]
    if a.results and a.results.is_file():
        out += ["### Results page for this job", "", a.results.read_text(encoding="utf-8"), ""]
    out.append("Evidence (screenshots, video, audio, events, logs) is in this run's artifacts.")
    text = "\n".join(out) + "\n"
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as f:
            f.write(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
