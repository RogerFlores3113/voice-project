"""`voice-agent` command line (DESIGN 3.10).

Exit codes for ``text``: 0 done (or awaiting a reply), 1 failed, 2 cancelled, 3 setup error.
Other commands: 0 ok, 1 problem found, 3 setup error.

Setup problems (Ollama down, a model missing, no screen access; the runtime raises SetupError
for them) end in one friendly ``setup error`` line plus a fix, exit code 3, and no traceback
unless ``-v``.
"""
from __future__ import annotations

import argparse
import asyncio
import inspect
import logging
import signal
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from voice_agent import __version__

log = logging.getLogger("voice_agent.cli")

EXIT_OK, EXIT_FAILED, EXIT_CANCELLED, EXIT_SETUP = 0, 1, 2, 3
STATUS_EXIT = {"done": EXIT_OK, "awaiting_reply": EXIT_OK, "failed": EXIT_FAILED, "cancelled": EXIT_CANCELLED}
_SETUP_ERROR_NAMES = {"SetupError", "OllamaUnavailable", "ModelMissing", "BackendUnavailable", "ValidationError"}

RuntimeFactory = Callable[[Any], Any]
FRONTMOST_WARNING = ("note: this acts on the frontmost window, which is usually this terminal. "
                     "Use --app NAME to act on another app.")


def _is_setup_error(e: BaseException) -> bool:
    if isinstance(e, (ImportError, ValueError, FileNotFoundError, PermissionError)):
        return True
    return any(c.__name__ in _SETUP_ERROR_NAMES for c in type(e).__mro__)


def _err(msg: str) -> None:
    print(msg, file=sys.stderr)


# ----------------------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", type=Path, default=argparse.SUPPRESS, metavar="PATH",
                        help="config file (default: the per-user config.toml)")
    common.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS,
                        help="log actions instead of performing them")
    common.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS, help="debug logging")

    p = argparse.ArgumentParser(prog="voice-agent", parents=[common],
                                description="Voice-driven computer-use agent on local Ollama models.")
    p.add_argument("--version", action="version", version=f"voice-agent {__version__}")
    sub = p.add_subparsers(dest="cmd", metavar="COMMAND")

    r = sub.add_parser("run", parents=[common], help="full app: hotkeys, mic, overlay, menu bar")
    r.add_argument("--no-overlay", action="store_true", help="don't show the overlay window")
    r.add_argument("--no-menubar", action="store_true", help="don't show the macOS menu bar icon")
    r.add_argument("--mode", choices=["push_to_talk", "hands_free", "wake_word", "off"], help="audio mode")
    r.add_argument("--port", type=int, help="UI port on 127.0.0.1 (default: a free port)")

    t = sub.add_parser("text", parents=[common], help="run one turn from typed text (acts on the screen)")
    t.add_argument("text", nargs="+", help="the request")
    t.add_argument("--no-speak", action="store_true", help="print the reply instead of speaking it")
    t.add_argument("--app", metavar="NAME", help="bring this app to the front first (e.g. TextEdit)")

    d = sub.add_parser("doctor", parents=[common], help="check Ollama, models, audio, permissions")
    d.add_argument("--json", action="store_true", help="machine-readable output")
    d.add_argument("--fix-permissions", action="store_true",
                   help="macOS: show the permission prompts and open the right System Settings panes")

    sub.add_parser("models", parents=[common], help="list local Ollama models and matching presets")
    sub.add_parser("skills", parents=[common], help="list saved skills")
    s = sub.add_parser("say", parents=[common], help="text-to-speech test")
    s.add_argument("text", nargs="+")
    tr = sub.add_parser("transcribe", parents=[common], help="speech-to-text test on a WAV file")
    tr.add_argument("file", type=Path)
    sub.add_parser("demo", parents=[common], help="scripted turn on a fake screen (no side effects)")
    pv = sub.add_parser("prove", parents=[common],
                        help="run the real-run proof scenarios on this desktop and keep evidence (docs/PROVING.md)")
    from voice_agent.prove.runner import add_arguments as _prove_args
    _prove_args(pv)
    c = sub.add_parser("config", parents=[common], help="print the config path, write defaults, or show config")
    c.add_argument("action", nargs="?", choices=["path", "init", "show"], default="path")
    c.add_argument("--force", action="store_true", help="overwrite an existing config on init")
    return p


# ----------------------------------------------------------------------------- helpers
def _config_path(args: argparse.Namespace) -> Path:
    from voice_agent.config import default_config_path

    return getattr(args, "config", None) or default_config_path()


def load_config(args: argparse.Namespace, warnings: list[str] | None = None) -> Any:
    """Load the config; problems that don't stop loading (unknown keys, with a did-you-mean)
    are appended to ``warnings`` (and logged)."""
    from voice_agent.config import Config

    path = getattr(args, "config", None)
    if path is not None and not Path(path).exists():
        raise FileNotFoundError(f"config file not found: {path}")
    cfg = Config.load(path, warnings=warnings)
    if getattr(args, "dry_run", False):
        cfg.agent.dry_run = True
    return cfg


def _default_runtime_factory(cfg: Any, warnings: list[str] | None = None) -> Any:
    from voice_agent.runtime import Runtime

    return Runtime(cfg, warnings=warnings) if warnings else Runtime(cfg)


def _fmt_seconds(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return ""
    return f"{seconds * 1000:.0f} ms" if seconds < 1 else f"{seconds:.1f} s"


#: StepRecord.timing keys -> short labels for the trace.
PHASES = (("observe_ms", "look"), ("model_ms", "think"), ("act_ms", "act"))


def _phase_ms(step: Any) -> dict[str, int]:
    timing = getattr(step, "timing", None)
    if not isinstance(timing, dict):
        return {}
    return {k: v for k, v in timing.items() if isinstance(v, (int, float)) and v >= 0}


def step_seconds(turn: Any) -> list[float | None]:
    """Seconds each step took: the step's recorded phase timings (or ``duration_ms``) when
    present, otherwise the time since the previous step (or the turn start) ended."""
    out: list[float | None] = []
    prev = getattr(turn, "started", None)
    for s in getattr(turn, "steps", []):
        ms = getattr(s, "duration_ms", None)
        phases = _phase_ms(s)
        ts = getattr(s, "timestamp", None)
        if phases:
            out.append(sum(phases.values()) / 1000)
        elif isinstance(ms, (int, float)):
            out.append(ms / 1000)
        elif isinstance(ts, (int, float)) and isinstance(prev, (int, float)):
            out.append(ts - prev)
        else:
            out.append(None)
        prev = ts if isinstance(ts, (int, float)) else prev
    return out


def step_timing_text(step: Any, seconds: float | None) -> str:
    """"2.4 s: look 300 ms, think 1.9 s, act 200 ms" (or just the total when phases are unknown)."""
    total = _fmt_seconds(seconds)
    phases = _phase_ms(step)
    parts = [f"{label} {_fmt_seconds(phases[key] / 1000)}" for key, label in PHASES if key in phases]
    return f"{total}: {', '.join(parts)}" if total and parts else total


def summarize_turn(result: Any) -> list[str]:
    turn = getattr(result, "turn", result)
    lines = []
    for s, secs in zip(getattr(turn, "steps", []), step_seconds(turn)):
        try:
            summary = s.action.summary()
        except Exception:
            summary = str(getattr(s.action, "kind", "?"))
        took = step_timing_text(s, secs)
        lines.append(f"{s.index:>2}. {summary}  [{s.verdict.decision}] -> {s.outcome or '-'}"
                     + (f"  ({took})" if took else ""))
    spoken = list(getattr(result, "spoken", []) or [])
    reply = getattr(turn, "reply", "") or (spoken[-1] if spoken else "")
    if reply:
        lines.append(f"Reply: {reply}")
    lines.append(f"Status: {getattr(turn, 'status', 'unknown')}")
    return lines


def _read_wav(path: Path) -> Any:
    import wave

    import numpy as np

    with wave.open(str(path), "rb") as w:
        sr, ch, width, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        raw = w.readframes(n)
    if width == 1:
        a = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128) / 128.0
    elif width == 2:
        a = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 4:
        a = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"unsupported WAV sample width: {width * 8} bits")
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    if sr != 16000 and len(a):
        new_n = int(round(len(a) * 16000 / sr))
        a = np.interp(np.linspace(0, len(a) - 1, new_n), np.arange(len(a)), a).astype(np.float32)
    return a.astype(np.float32)


# ----------------------------------------------------------------------------- commands
def cmd_run(args: argparse.Namespace, cfg: Any, factory: RuntimeFactory) -> int:
    if args.no_overlay:
        cfg.ui.overlay = False
    if args.no_menubar:
        cfg.ui.menubar = False
    if args.mode:
        cfg.audio.mode = args.mode
    if args.port is not None:
        cfg.ui.port = args.port
    rt = factory(cfg)
    return int(rt.run() or 0)


def _accepts(fn: Callable[..., Any], name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind is p.VAR_KEYWORD for p in params.values())


def cmd_text(args: argparse.Namespace, cfg: Any, factory: RuntimeFactory) -> int:
    text = " ".join(args.text).strip()
    if not text:
        _err("nothing to do: empty request")
        return EXIT_SETUP
    if args.no_speak:
        cfg.audio.tts = "none"
    app = getattr(args, "app", None)
    rt = factory(cfg)
    turn_kwargs: dict[str, Any] = {}
    if _accepts(rt.text_turn, "app"):
        # The runtime brings the app forward, re-activates it before acting, and warns about
        # acting on the frontmost window itself when no app is given.
        if app:
            turn_kwargs["app"] = app
    elif app:
        from voice_agent.doctor import SetupError

        raise SetupError("--app is not supported by this runtime", "leave out --app and focus the app yourself")
    else:
        _err(FRONTMOST_WARNING)

    async def go() -> Any:
        loop = asyncio.get_running_loop()
        try:  # Ctrl+C cancels the turn cleanly instead of killing the process mid-action
            loop.add_signal_handler(signal.SIGINT, rt.stop)
        except (NotImplementedError, RuntimeError, ValueError):
            pass
        try:
            return await rt.text_turn(text, **turn_kwargs)
        finally:
            try:
                loop.remove_signal_handler(signal.SIGINT)
            except (NotImplementedError, RuntimeError, ValueError):
                pass

    result = asyncio.run(go())
    for line in summarize_turn(result):
        print(line)
    status = getattr(getattr(result, "turn", result), "status", "failed")
    return STATUS_EXIT.get(status, EXIT_FAILED)


def cmd_doctor(args: argparse.Namespace, cfg: Any, config_warnings: list[str] | None = None) -> int:
    from voice_agent import doctor

    if getattr(args, "fix_permissions", False):
        return doctor.fix_permissions()
    rows = doctor.run_checks(cfg, config_warnings=config_warnings or [])
    print(doctor.to_json(rows) if args.json else doctor.format_table(rows))
    return doctor.exit_code(rows)


def cmd_models(cfg: Any) -> int:
    from voice_agent.config import preset_for
    from voice_agent.doctor import _default_list_models, _model_present, model_fix

    cfg.check_privacy()
    try:
        models = _default_list_models(cfg.ollama.host, cfg.privacy.allow_remote_ollama)
    except Exception as e:
        _err(f"Ollama not reachable at {cfg.ollama.host}: {e}\nStart it with `ollama serve`.")
        return EXIT_SETUP
    configured = {cfg.ollama.vision_model: "vision", **({cfg.ollama.planner_model: "planner"} if cfg.ollama.planner_model else {})}
    print(f"Ollama at {cfg.ollama.host}: {len(models)} model(s)")
    for m in sorted(models):
        p = preset_for(m)
        role = f" <- {configured[m]}" if m in configured else ""
        preset = f"preset coords={p.coords} ({p.notes})" if p else "no preset (element ids only)"
        print(f"  {m:<28} {preset}{role}")
    rc = EXIT_OK
    for name, role in configured.items():
        if not _model_present(name, models):
            print(f"  missing {role} model {name}: {model_fix(name, models, role)}")
            rc = EXIT_FAILED
    return rc


def cmd_skills(args: argparse.Namespace) -> int:
    from voice_agent.config import skills_dir
    from voice_agent.skills import SkillLibrary

    config = getattr(args, "config", None)
    d = Path(config).parent / "skills" if config else skills_dir()
    lib = SkillLibrary(d)
    lib.load()
    skills = lib.all()
    if not skills:
        print(f"No skills yet. Add Markdown files to {d} (front matter: name, triggers).")
        return EXIT_OK
    for s in skills:
        trig = ", ".join(f'"{t}"' for t in s.triggers) or "-"
        print(f"  {s.name:<24} triggers: {trig}")
    return EXIT_OK


def cmd_say(args: argparse.Namespace, cfg: Any) -> int:
    from voice_agent.audio import make_tts

    tts = make_tts(cfg.audio)
    if getattr(tts, "name", "") == "none":
        _err("no text-to-speech backend is available; run `voice-agent doctor` for the fix")
        return EXIT_FAILED
    asyncio.run(tts.speak(" ".join(args.text)))
    return EXIT_OK


def cmd_transcribe(args: argparse.Namespace, cfg: Any) -> int:
    from voice_agent.audio import make_stt

    audio = _read_wav(args.file)
    stt = make_stt(cfg.audio)
    print(asyncio.run(stt.transcribe(audio)))
    return EXIT_OK


def cmd_config(args: argparse.Namespace) -> int:
    path = _config_path(args)
    if args.action == "path":
        print(path)
        return EXIT_OK
    from voice_agent.config import Config

    if args.action == "init":
        if path.exists() and not args.force:
            _err(f"{path} already exists (use --force to overwrite)")
            return EXIT_FAILED
        Config().save(path)
        print(f"wrote defaults to {path}")
        return EXIT_OK
    import tomli_w

    cfg = Config.load(path if path.exists() else None)
    print(tomli_w.dumps(cfg.model_dump(exclude_none=True)), end="")
    return EXIT_OK


# ----------------------------------------------------------------------------- main
def _setup_message(e: BaseException) -> str:
    """`setup error: ...` plus the fix line, without repeating a hint already in the message."""
    hint = str(getattr(e, "install_hint", "") or "")
    msg = f"setup error: {e}"
    if hint and hint not in str(e):
        msg += f"\n  fix: {hint}"
    return msg


def main(argv: list[str] | None = None, *, runtime_factory: RuntimeFactory | None = None) -> int:
    """Entry point. ``runtime_factory`` replaces the real Runtime in tests."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.cmd:
        parser.print_help()
        return EXIT_OK
    factory = runtime_factory or _default_runtime_factory
    verbose = bool(getattr(args, "verbose", False))
    try:
        from voice_agent.logging_setup import setup_logging

        if args.cmd == "demo":
            setup_logging(None, verbose=verbose, to_file=False, stderr_level=logging.WARNING)
            from voice_agent.demo import run_demo
            return run_demo()
        if args.cmd == "config":
            return cmd_config(args)
        if args.cmd == "prove":
            from voice_agent.prove.runner import main as prove_main
            args.argv = list(argv if argv is not None else sys.argv[1:])
            return prove_main(args)
        config_warnings: list[str] = []
        cfg = load_config(args, config_warnings)
        if runtime_factory is None and config_warnings:
            factory = lambda c: _default_runtime_factory(c, config_warnings)  # noqa: E731
        to_file = args.cmd in ("run", "text")
        setup_logging(cfg, verbose=verbose, to_file=to_file,
                      stderr_level=None if args.cmd == "run" else logging.WARNING)
        if args.cmd == "run":
            return cmd_run(args, cfg, factory)
        if args.cmd == "text":
            return cmd_text(args, cfg, factory)
        if args.cmd == "doctor":
            return cmd_doctor(args, cfg, config_warnings)
        if args.cmd == "models":
            return cmd_models(cfg)
        if args.cmd == "skills":
            return cmd_skills(args)
        if args.cmd == "say":
            return cmd_say(args, cfg)
        if args.cmd == "transcribe":
            return cmd_transcribe(args, cfg)
    except KeyboardInterrupt:
        _err("cancelled")
        return EXIT_CANCELLED
    except Exception as e:
        if _is_setup_error(e):
            _err(_setup_message(e))
            if verbose:
                log.exception("setup error")
            return EXIT_SETUP
        _err(f"error: {type(e).__name__}: {e}")
        log.debug("unhandled error", exc_info=True)
        return EXIT_FAILED
    parser.error(f"unknown command {args.cmd}")
    return EXIT_SETUP  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
