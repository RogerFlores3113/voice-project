"""``voice-agent prove``: run the real-run scenarios and write the evidence folder.

Threads (same layout as ``Runtime.run``): the runtime's asyncio loop runs in a background thread
(``run_forever``: UI server, hotkeys, fail-safe watcher, frontmost tracker, startup checks); the
overlay window (pywebview) owns the main thread when it can be shown; the harness runs in a third
thread and submits the scenarios to the runtime loop. Without a GUI the harness runs on the main
thread.

Evidence folder: ``<out>/<timestamp>-<platform>-<planner>/`` with report.json, report.md,
env.json, events.jsonl, agent.log, video.mp4, steps/*.png, audio/*.wav (docs/PROVING.md).
Exit codes: 0 all selected scenarios passed, 1 any failed, 3 setup problem.

``--speech`` says where the spoken words come from: ``synth`` (default) synthesizes them and
plays them into the virtual microphone (``--audio device``) or hands the WAV to the recording
call (``--audio file``); ``speakers`` plays the synthesized speech out loud through the default
output so the real microphone picks it up; ``human`` prints each phrase and the person says it
into their real microphone.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import platform as pyplatform
import re
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from voice_agent.events import EventBus

log = logging.getLogger("voice_agent.prove")

EXIT_OK, EXIT_FAILED, EXIT_SETUP = 0, 1, 3
READY_TIMEOUT_S = 150.0
DEFAULT_OUT = Path("prove-evidence")


class RecordingBus(EventBus):
    """The runtime's real event bus, also appending every event to events.jsonl."""

    def __init__(self, path: Path, **kw: Any) -> None:
        super().__init__(**kw)
        self._path = path
        self._lock = threading.Lock()
        self._fh = path.open("a", encoding="utf-8")

    def emit(self, type: str, **data: Any):  # type: ignore[override]
        ev = super().emit(type, **data)
        line = json.dumps({"ts": ev.ts, "type": ev.type, "data": ev.data}, default=str)
        with self._lock:
            if not self._fh.closed:
                self._fh.write(line + "\n")
                self._fh.flush()
        return ev

    def close(self) -> None:
        with self._lock:
            self._fh.close()


OVERLAY_PAGE_WAIT_S = 20.0
OVERLAY_SETTLE_S = 1.5


def add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("--platform", default="auto", help="auto | linux | windows | macos")
    p.add_argument("--model", default="scripted", help="scripted (label-grounded script) | ollama:NAME (real model)")
    p.add_argument("--audio", default="device", choices=["device", "file", "text"],
                   help="device: through the microphone device; file: WAV into the same STT; text: no audio")
    p.add_argument("--speech", default="synth", choices=["synth", "human", "speakers"],
                   help="synth: synthesized speech into the virtual mic / file (default); speakers: synthesized "
                        "speech played out loud for a real mic; human: you say each printed phrase")
    p.add_argument("--scenarios", default="all", help="all or a list like S1,S3")
    p.add_argument("--out", type=Path, default=DEFAULT_OUT, help="evidence root folder (default ./prove-evidence)")
    p.add_argument("--record", dest="record", action="store_true", default=True, help="record video (default)")
    p.add_argument("--no-record", dest="record", action="store_false", help="don't record video")
    p.add_argument("--keep-going", action="store_true", help="run every scenario even after a failure (always on)")
    p.add_argument("--no-overlay", action="store_true", help="don't show the overlay window (S10 then fails)")
    p.add_argument("--report", nargs="+", type=Path, metavar="DIR",
                   help="merge evidence folders into the results page instead of running")
    p.add_argument("--results", type=Path, default=Path("docs/RESULTS.md"), help="results page for --report")


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-") or "x"


def prove_config(model: str, plat_name: str) -> Any:
    """Defaults plus what a harness run needs. Only documented config keys are touched."""
    from voice_agent.config import Config

    # VA_SECTION__FIELD overrides apply (the CI workflows set the model's timeouts, image size and
    # step limits this way); the harness's own settings below win over them.
    cfg = Config().with_env()
    cfg.audio.mode = "push_to_talk"
    # whisper when its model loads, else PocketSphinx (said in a notice). An explicit
    # VA_AUDIO__STT wins: macOS CI asks for faster_whisper, since mlx-whisper needs Metal, which
    # hosted macOS VMs may not have.
    cfg.audio.stt = os.environ.get("VA_AUDIO__STT", "").strip() or "auto"
    if plat_name == "linux":
        cfg.audio.tts = "espeak"
        cfg.audio.tts_voice = "mb-us2"  # mbrola: clearer speech, and the S9 transcript is readable
        cfg.audio.tts_rate = 150
    elif plat_name == "windows":
        cfg.audio.tts = "sapi"
    elif plat_name == "macos":
        # a named voice that ships with macOS: the system default can be a Siri voice that a
        # fresh machine has not downloaded (the harness's speech in uses Samantha too)
        cfg.audio.tts = "say"
        cfg.audio.tts_voice = "Samantha"
    cfg.ui.overlay = True
    cfg.ui.menubar = False
    if model.startswith("ollama:"):
        cfg.ollama.vision_model = model.split(":", 1)[1]
    return cfg


def _setup_logging(path: Path, verbose: bool) -> logging.Handler:
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(threadName)s: %(message)s"))
    handler.setLevel(logging.DEBUG if verbose else logging.INFO)
    root = logging.getLogger("voice_agent")
    root.addHandler(handler)
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    return handler


def env_json(rt: Any, plat: Any, model: str, audio: str, speech: str, cfg: Any) -> dict[str, Any]:
    from voice_agent import __version__

    info: dict[str, Any] = {"voice_agent": __version__, "python": sys.version.split()[0],
                            "python_executable": sys.executable, "platform": plat.name, "planner": model,
                            "audio_path": audio, "speech_source": speech, "real": True}
    with contextlib.suppress(Exception):
        info.update(plat.env_info())
    info["stt_backend"] = getattr(rt.stt, "name", None)
    if getattr(rt.stt, "fell_back", False):
        info["stt_fallback_reason"] = getattr(rt.stt, "reason", "")
    info["tts_backend"] = getattr(rt.tts, "name", None)
    info["tts_voice"] = cfg.audio.tts_voice
    info["mic"] = type(rt.mic).__name__ if rt.mic is not None else None
    info["hotkeys"] = {"push_to_talk": cfg.hotkeys.push_to_talk, "kill": cfg.hotkeys.kill}
    with contextlib.suppress(Exception):
        info["screen_size"] = list(rt.observer.screen.size())
    with contextlib.suppress(Exception):
        import sounddevice as sd

        devs = {"sounddevice_default": list(sd.default.device), "devices": [d["name"] for d in sd.query_devices()]}
        if isinstance(info.get("audio_devices"), dict):
            devs.update(info["audio_devices"])
        info["audio_devices"] = devs
    if model.startswith("ollama:"):
        info["ollama_host"] = cfg.ollama.host
        o, a = cfg.ollama, cfg.agent
        info["model_settings"] = {"think": o.think, "num_predict": o.num_predict, "num_ctx": o.num_ctx,
                                  "num_gpu": o.num_gpu, "request_timeout_s": o.request_timeout_s, "coords": o.coord_mode(),
                                  "max_image_side": cfg.screen.max_image_side, "max_steps": a.max_steps,
                                  "turn_timeout_s": a.turn_timeout_s}
        with contextlib.suppress(Exception):
            import httpx

            name = model.split(":", 1)[1]
            r = httpx.post(f"{cfg.ollama.host}/api/show", json={"model": name}, timeout=5, trust_env=False)
            body = r.json()
            digest = body.get("digest") or (body.get("details") or {}).get("digest")
            if not digest:  # /api/show has no digest; /api/tags lists it per model
                tags = httpx.get(f"{cfg.ollama.host}/api/tags", timeout=5, trust_env=False).json()
                digest = next((m.get("digest") for m in tags.get("models", [])
                               if name in (m.get("name"), m.get("model"))), None)
            info["model_digests"] = {name: digest}
            info["model_capabilities"] = body.get("capabilities")
            v = httpx.get(f"{cfg.ollama.host}/api/version", timeout=5, trust_env=False).json()
            info["ollama_version"] = v.get("version")
    info["os_detail"] = pyplatform.platform()
    return info


# ---------------------------------------------------------------------------- report
def write_reports(out: Path, report: dict[str, Any]) -> None:
    (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (out / "report.md").write_text(render_markdown(report), encoding="utf-8")


def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _link(e: str) -> str:
    name = Path(e.split("#")[0]).name + (("#" + e.split("#", 1)[1]) if "#" in e else "")
    return f"[{name}]({e})"


def render_markdown(report: dict[str, Any]) -> str:
    sc = report.get("scenarios", [])
    counts: dict[str, int] = {}
    for s in sc:
        counts[s["status"]] = counts.get(s["status"], 0) + 1
    planner = report.get("planner")
    lines = [
        f"# voice-agent prove: {report.get('platform')} / {planner} / audio {report.get('audio_path')}",
        "",
        f"Started {report.get('started')} UTC, took {report.get('duration_s')} s: "
        + ", ".join(f"{n} {k}" for k, n in sorted(counts.items())) + ".",
        f"Speech to text: {report.get('stt')}. Speech out: {report.get('tts')}. "
        f"Spoken words came from: {report.get('speech')}.",
        "",
        "Real run: real screen capture, accessibility tree, mouse and keyboard, microphone path, speech to "
        "text, speech output and overlay window. " + (
            "The planner is **scripted** (no vision model can run here): it emits each scenario's steps, "
            "grounded by label on the live observation." if planner == "scripted" else
            f"The planner is the real model {planner}."),
        "",
        "| id | scenario | status | evidence |",
        "|---|---|---|---|",
    ]
    for s in sc:
        ev = ", ".join(_link(e) for e in s.get("evidence", [])[:4])
        lines.append(f"| {s['id']} | {_cell(s['name'])} | **{s['status']}** | {ev} |")
    for s in sc:
        lines += ["", f"## {s['id']}: {s['name']} ({s['status']})", ""]
        if s.get("transcripts"):
            lines += ["Heard: " + "; ".join(f"“{t}”" for t in s["transcripts"]), ""]
        if s.get("checks"):
            lines += ["| check | expected | actual | ok |", "|---|---|---|---|"]
            for c in s["checks"]:
                mark = "info" if c.get("info") else ("yes" if c["ok"] else "**NO**")
                lines.append(f"| {_cell(c['what'])} | {_cell(c['expected'])} | {_cell(c['actual'])[:300]} | {mark} |")
            lines.append("")
        if s.get("notes"):
            lines += ["Notes: " + s["notes"], ""]
        if s.get("evidence"):
            lines.append("Evidence: " + ", ".join(_link(e) for e in s["evidence"]))
    if report.get("notes"):
        lines += ["", "## Run notes", ""] + [f"- {n}" for n in report["notes"]]
    lines += ["", "Files: [env.json](env.json), [events.jsonl](events.jsonl), [agent.log](agent.log)"
              + (", [video.mp4](video.mp4)" if report.get("video") else ""), "",
              f"Reproduce: `{report.get('command', '')}`", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------------------- run
async def _run_scenarios(ctx: Any, selected: list[Any]) -> list[Any]:
    from voice_agent.prove.scenarios import run_one

    results = []
    for sc in selected:
        log.info("prove: %s %s", sc.id, sc.name)
        sys.stderr.write(f"{sc.id} ...   {sc.name}\n")
        res = await run_one(ctx, sc)
        log.info("prove: %s -> %s", sc.id, res.status)
        sys.stderr.write(f"{sc.id} {res.status:5s} {sc.name}\n")
        results.append(res)
    return results


def run(args: argparse.Namespace) -> int:
    from voice_agent.prove.platform import PlatformUnavailable, get_platform
    from voice_agent.prove.scenarios import FileMic, ProveContext, select
    from voice_agent.prove.scripted import ScriptedBrain

    try:
        selected = select(args.scenarios)
        plat = get_platform(args.platform)
    except (ValueError, PlatformUnavailable) as e:
        sys.stderr.write(f"setup error: {e}\n")
        return EXIT_SETUP
    model = args.model.strip()
    if model != "scripted" and not model.startswith("ollama:"):
        sys.stderr.write("setup error: --model is scripted or ollama:NAME\n")
        return EXIT_SETUP
    planner = "scripted" if model == "scripted" else model
    speech = getattr(args, "speech", "synth")
    started = datetime.now(timezone.utc)
    out = Path(args.out).expanduser().resolve() / f"{started.strftime('%Y%m%d-%H%M%S')}-{plat.name}-{_slug(planner)}"
    out.mkdir(parents=True, exist_ok=True)
    handler = _setup_logging(out / "agent.log", bool(getattr(args, "verbose", False)))
    tmp = out / "tmp"
    tmp.mkdir(exist_ok=True)
    try:
        plat.setup(tmp)
    except PlatformUnavailable as e:
        sys.stderr.write(f"setup error: {e}\n")
        return EXIT_SETUP
    audio = args.audio
    if speech != "synth" and audio != "device":
        sys.stderr.write(f"note: --speech {speech} uses the real microphone, so --audio device\n")
        audio = "device"
    if audio == "device" and speech == "synth" and "device" not in plat.audio_paths():
        sys.stderr.write("note: no virtual microphone here, using --audio file\n")
        audio = "file"

    from voice_agent.runtime import Runtime, SetupError

    cfg = prove_config(model, plat.name)
    mic_device = getattr(plat, "mic_input_device", None)
    if audio == "device" and speech == "synth" and callable(mic_device):
        # the virtual cable's recording side (Windows); None = the default input
        cfg.audio.input_device = mic_device() or cfg.audio.input_device
    rt = Runtime(cfg)
    bus = RecordingBus(out / "events.jsonl")
    brain = ScriptedBrain() if planner == "scripted" else None
    overrides: dict[str, Any] = {"bus": bus}
    if brain is not None:
        overrides["brain"] = brain
    if audio == "file":
        overrides["mic"] = FileMic()
    try:
        rt.build(**overrides)
    except SetupError as e:
        sys.stderr.write(f"setup error: {e}\n")
        plat.teardown()
        return EXIT_SETUP
    if audio != "text" and (rt.stt is None or rt.mic is None):
        sys.stderr.write(f"setup error: speech input unavailable ({'; '.join(rt.degraded)})\n")
        plat.teardown()
        return EXIT_SETUP

    run_notes: list[str] = list(getattr(plat, "setup_notes", None) or [])  # macOS: permission probes
    if brain is not None:
        run_notes.append("Planner: scripted (no vision model can run in this environment). Perception, grounding, "
                         "gating, confirmation, speech and execution are the real agent's.")
    recorder = None
    if brain is None and rt.agent is not None and getattr(rt.agent, "brain", None) is not None:
        # Real model: record what it was shown and decided (evidence, S10) and run scenario hooks (S7).
        from voice_agent.prove.scripted import RecordingBrain

        recorder = RecordingBrain(rt.agent.brain)
        rt.agent.brain = recorder
    outcome: dict[str, Any] = {"results": [], "error": None}
    ctx = ProveContext(rt, plat, brain, audio, out, tmp, ptt_key=cfg.hotkeys.push_to_talk,
                       kill_combo=cfg.hotkeys.kill, speech=speech, recorder=recorder)

    from voice_agent.ui.overlay import overlay_available

    show_overlay = not args.no_overlay and overlay_available()
    if not show_overlay:
        run_notes.append("The overlay window was not shown (" + ("--no-overlay" if args.no_overlay else
                                                                  "pywebview unavailable") + ").")
    loop_errors: list[BaseException] = []

    def loop_main() -> None:
        try:
            asyncio.run(rt.run_forever(open_browser=False, hotkeys=True))
        except BaseException as e:  # noqa: BLE001
            loop_errors.append(e)
        finally:
            rt._ready.set()

    def harness_main() -> None:
        try:
            deadline = time.monotonic() + READY_TIMEOUT_S
            while not rt.ready and time.monotonic() < deadline and not loop_errors:
                time.sleep(0.2)
            if not rt.ready:
                errs = [e.data.get("message") for e in bus.history if e.type == "error"]
                outcome["error"] = f"the agent did not get ready ({loop_errors or errs or 'timeout'})"
                return
            if show_overlay:  # wait for the native frame so S10 sees the real overlay rect
                t_end = time.monotonic() + 10
                while rt.overlay_rect is None and time.monotonic() < t_end:
                    time.sleep(0.1)
                # The overlay's page (WebView2 on Windows) can take the keyboard focus when it
                # finishes loading, after the first scenario has put its app in front: wait for
                # the page to connect and settle before scenario 1 starts.
                t_end = time.monotonic() + OVERLAY_PAGE_WAIT_S
                while not getattr(rt, "overlay_clients", 0) and time.monotonic() < t_end:
                    time.sleep(0.2)
                time.sleep(OVERLAY_SETTLE_S)
            if args.record:
                try:
                    plat.start_recording(out / "video.mp4")
                    ctx.video_t0 = time.time()
                except Exception as e:  # noqa: BLE001
                    run_notes.append(f"Video not recorded: {e}")
            assert rt.loop is not None
            fut = asyncio.run_coroutine_threadsafe(_run_scenarios(ctx, selected), rt.loop)
            outcome["results"] = fut.result()
        except BaseException as e:  # noqa: BLE001
            outcome["error"] = f"{type(e).__name__}: {e}"
            log.exception("harness failed")
        finally:
            with contextlib.suppress(Exception):
                plat.stop_recording()
            rt.request_shutdown()
            if show_overlay:
                with contextlib.suppress(Exception):
                    import webview

                    for w in list(webview.windows):
                        w.destroy()

    loop_thread = threading.Thread(target=loop_main, name="voice-agent-loop", daemon=True)
    loop_thread.start()
    rt._ready.wait(30)
    t0 = time.monotonic()
    if show_overlay and not loop_errors and rt.url:
        harness = threading.Thread(target=harness_main, name="prove-harness", daemon=True)
        harness.start()
        from voice_agent.ui.overlay import frame_sink, run_overlay

        try:
            run_overlay(rt.url, on_closed=rt.request_shutdown, on_frame=frame_sink(rt))
        except Exception as e:  # noqa: BLE001
            run_notes.append(f"The overlay window failed: {e}")
        harness.join()
    else:
        harness_main()
    loop_thread.join(timeout=20)
    plat.teardown()

    results = outcome["results"]
    env = env_json(rt, plat, planner, audio, speech, cfg)
    (out / "env.json").write_text(json.dumps(env, indent=2, default=str), encoding="utf-8")
    run_notes.extend(dict.fromkeys(ctx.notes))
    if outcome["error"]:
        run_notes.append(f"Harness: {outcome['error']}")
    argv = getattr(args, "argv", None)
    report = {
        "platform": plat.name, "planner": planner, "audio_path": audio, "speech": speech, "real": True,
        "started": started.isoformat(timespec="seconds"), "duration_s": round(time.monotonic() - t0, 1),
        "stt": env.get("stt_backend"), "tts": env.get("tts_backend"),
        "video": (out / "video.mp4").exists(),
        "scenarios": [r.as_dict() for r in results], "notes": run_notes,
        "command": "voice-agent " + " ".join(argv) if argv else "voice-agent prove",
    }
    write_reports(out, report)
    bus.close()
    logging.getLogger("voice_agent").removeHandler(handler)
    handler.close()
    sys.stderr.write(f"evidence: {out}\n")
    if outcome["error"] and not results:
        return EXIT_SETUP
    statuses = [r.status for r in results]
    return EXIT_OK if statuses and all(s in ("pass", "skip") for s in statuses) and "pass" in statuses else EXIT_FAILED


def merge(args: argparse.Namespace) -> int:
    from voice_agent.prove import results as results_mod

    try:
        results_mod.write_results(args.report, args.results)
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"error: {e}\n")
        return EXIT_FAILED
    sys.stderr.write(f"wrote {args.results}\n")
    return EXIT_OK


def main(args: argparse.Namespace) -> int:
    if getattr(args, "report", None):
        return merge(args)
    return run(args)


def cli(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="voice-agent prove")
    add_arguments(p)
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args(argv)
    a.argv = ["prove"] + list(argv if argv is not None else sys.argv[1:])
    return main(a)


if __name__ == "__main__":  # pragma: no cover
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    sys.exit(cli())
