"""Runtime: builds the object graph from Config and wires audio, hotkeys, server and UI.

Threading model
---------------
* One asyncio loop runs the agent, the uvicorn server, audio loops and watchdogs.
* GUI toolkits (pywebview, rumps) must own the **main** thread (Cocoa requires it). When a GUI
  is shown, ``Runtime.run`` starts the asyncio loop in a background thread and runs the GUI loop
  on the main thread; closing the overlay / choosing Quit shuts the loop down.
* Without a GUI (or with the browser fallback), the asyncio loop runs on the main thread.
* pynput's hotkey listener has its own thread; callbacks reach the loop via
  ``call_soon_threadsafe``. Every public control method (``submit_utterance``, ``stop``,
  ``ptt_press``, ``ptt_release``, ``toggle_listening``, ``kill``) marshals itself onto the loop
  when called from another thread, so GUI and hotkey code can call them directly.

Target app and focus pin (DECISIONS D4, D7): the runtime remembers the last frontmost app that is
not ourselves (this process, plus the terminal of a CLI turn). Right before every executor call
the agent awaits ``pin_focus(app, pid)`` with the app the gate judged: the live frontmost app is
read, and if it is ourselves or a different app, the judged app is re-activated once (<= 1 s). If
it still isn't in front, the agent does not act (fail closed). The pin also compares the pid, and
``front_title()`` lets the agent re-read the front window's title: when the tab or window changed
since the gate judged it, the agent observes again and re-gates the same action (R3). ``voice-agent text`` acts on
``--app NAME`` or else on the app behind the terminal; the terminal itself is never a target.

Startup (DECISIONS D6, D14): ``run_forever`` brings the server up, then checks Ollama, the models
(``brain.check_ready()``) and the screen, loads the vision model, and only then says "Ready"
(or reports the warm-up failure); problems are spoken once and shown in the overlay. STT warms
up in the background with notices ("Loading the speech model…"), and "Ready" also waits for it,
at most STT_READY_WAIT_S, after which a notice says speech is still loading (R3).

GUI choice when both overlay and menu bar are requested: pywebview and rumps each want to run
the NSApplication loop on the main thread and do not share it reliably, so we never run both.
The overlay window wins (it carries every control: Stop, talk, Yes/No, typing) and the menu bar
is skipped with a log line. If pywebview is missing, rumps runs on the main thread and the
overlay opens in the default browser. See ``choose_gui``.
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from voice_agent.config import Config, _is_loopback_host, config_dir, data_dir, skills_dir

log = logging.getLogger("voice_agent.runtime")

MIN_AUDIO_S = 0.15
_MISSING = object()
#: Background loops that are restarted (with backoff) when they crash.
CRITICAL_RESTARTS = 5
FRONTMOST_POLL_S = 0.5
ACTIVATE_TIMEOUT_S = 1.0
FAILSAFE_GRACE_S = 0.5
WARMUP_TIMEOUT_S = 180.0
#: "Ready." waits at most this long for the speech model (a first run may still be downloading it).
STT_READY_WAIT_S = 60.0
MSG_READY = "Ready."
MSG_STT_LOADING = "Loading the speech model…"
MSG_STT_LOADED = "Speech model loaded."
MSG_STT_STILL_LOADING = ("The speech model is still loading (the first run downloads it), so speech may "
                         "not work for a bit. You can type in the overlay meanwhile.")
MSG_MIC_SILENCE = ("The microphone recorded pure silence. Check microphone permission for your terminal app "
                   "in System Settings > Privacy & Security > Microphone.")
MSG_MIC_SILENCE_WIN = ("The microphone recorded pure silence. Check Settings > Privacy & security > Microphone: "
                       "\"Microphone access\" and \"Let desktop apps access your microphone\" must be on "
                       "(`voice-agent doctor --fix-permissions` opens that page).")
MAX_PARENT_DEPTH = 12


class SetupError(RuntimeError):
    """The object graph could not be built (missing module, bad config, privacy violation)."""


class _NullTTS:
    name = "none"

    async def speak(self, text: str) -> None:
        log.info("(tts off) %s", text)

    async def stop(self) -> None:
        return None


def _platform_focus_fns() -> tuple[Callable[[], Any] | None, Callable[..., bool] | None,
                                   Callable[[set[int]], Any] | None]:
    """(frontmost_app, activate_app, app_behind) for this platform; Nones where unsupported."""
    if sys.platform.startswith("linux"):
        from voice_agent.actions import linux
        if not linux.x11_available():  # Wayland without XWayland: no live source
            return None, None, None
        return linux.frontmost_app, linux.activate_app, linux.app_behind
    if sys.platform == "win32":
        from voice_agent.screen import windows as winmod
        return winmod.frontmost_app, winmod.activate_app, winmod.app_behind
    if sys.platform != "darwin":
        return None, None, None
    from voice_agent.actions import mac
    return mac.frontmost_app, mac.activate_app, mac.app_behind


def _platform_title_fn() -> Callable[[int], str | None] | None:
    """Front-window title of a pid for this platform (macOS Accessibility, X11 EWMH), or None."""
    if sys.platform.startswith("linux"):
        from voice_agent.actions import linux
        return linux.front_window_title if linux.x11_available() else None
    if sys.platform == "win32":
        from voice_agent.screen import windows as winmod
        return winmod.front_window_title
    if sys.platform != "darwin":
        return None
    from voice_agent.actions import mac
    return mac.front_window_title


def _is_mac() -> bool:
    return sys.platform == "darwin"


def _ppid_of(pid: int) -> int | None:
    """Parent pid of ``pid`` via ``ps`` (macOS/Linux); None when unknown."""
    try:
        out = subprocess.run(["ps", "-o", "ppid=", "-p", str(int(pid))], capture_output=True, text=True,
                             timeout=1.0, check=False)
        return int(out.stdout.strip())
    except Exception:
        return None


def parent_pids(ppid_fn: Callable[[int], int | None] = _ppid_of, max_depth: int = MAX_PARENT_DEPTH) -> list[int]:
    """Our ancestor pids (shell, terminal app, ...), nearest first, stopping before launchd/init."""
    chain: list[int] = []
    cur: int | None = os.getppid()
    while cur is not None and cur > 1 and cur not in chain and len(chain) < max_depth:
        chain.append(cur)
        cur = ppid_fn(cur)
    return chain


def kill_hotkey_off_reason(hotkeys: Any, hotkeys_cfg: Any) -> str:
    """Why the kill switch is not armed, phrased to follow "The kill hotkey is off because"."""
    if not getattr(hotkeys, "started", False):
        return ("global hotkeys could not start (pynput is missing, or the terminal lacks Accessibility / "
                "Input Monitoring permission)")
    if getattr(hotkeys_cfg, "kill", ""):
        return f"the kill combo {hotkeys_cfg.kill!r} could not be set up and triple-Esc is disabled"
    return "no kill combo is configured and triple-Esc is disabled"


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _spoken_problem(message: str) -> str:
    """A short spoken line for a readiness problem reported as text (the detail goes on screen)."""
    m = re.search(r"ollama pull ([\w.:/-]+)", message)
    if m:
        model = m.group(1).rstrip(".`'\"")
        line = f"I need the {model.replace(':', ' ')} model. Run ollama pull {model}"
        alt = re.search(r"use ([\w.:/-]+), which you already have", message)
        if alt:
            name = alt.group(1).rstrip(".,")
            return f"{line}, or switch to {name.replace(':', ' ')}, which you already have. The details are on screen."
        return line + "."
    low = message.lower()
    if "reach" in low or "unavailable" in low or "connect" in low or "not running" in low:
        from voice_agent.agent import MSG_UNAVAILABLE
        return MSG_UNAVAILABLE
    return message.split(". ")[0][:160]


class _NullBroker:
    """Used only when the confirm_broker module is missing and an agent was injected (tests)."""

    def resolve(self, request_id: str, approved: bool, via: str = "overlay") -> bool:
        return False

    def cancel_all(self) -> None:
        return None

    async def ask(self, prompt: str) -> bool:
        return False


class _ConfirmerAdapter:
    """Hands the broker to the Agent whether it calls ``confirmer.ask(p)`` or ``confirmer(p)``."""

    def __init__(self, broker: Any) -> None:
        self._broker = broker

    async def ask(self, prompt: str) -> bool:
        return bool(await self._broker.ask(prompt))

    def __getattr__(self, name: str) -> Any:  # ask_ex, resolve, cancel_all, pending...
        return getattr(self._broker, name)

    async def __call__(self, prompt: str) -> bool:
        return await self.ask(prompt)


def choose_gui(overlay: bool, menubar: bool, has_webview: bool, has_rumps: bool) -> tuple[str, bool]:
    """Return (gui, open_browser). gui is "webview", "menubar" or "none"."""
    if overlay and has_webview:
        if menubar and has_rumps:
            log.info("Overlay and menu bar both requested: showing the overlay window only "
                     "(pywebview and rumps cannot share the main thread reliably).")
        return "webview", False
    if menubar and has_rumps:
        return "menubar", overlay
    return "none", overlay


def _audio_len_s(audio: Any, sample_rate: int = 16000) -> float:
    try:
        return float(len(audio)) / sample_rate
    except TypeError:
        return 0.0


class Runtime:
    def __init__(self, cfg: Config, warnings: list[str] | None = None) -> None:
        self.cfg = cfg
        #: Config load warnings (unknown keys...), shown as overlay notices once the bus exists.
        self.config_warnings: list[str] = list(warnings or [])
        self.bus: Any = None
        self.agent: Any = None
        self.broker: Any = None
        self.brain: Any = None
        self.observer: Any = None
        self.executor: Any = None
        self.gate: Any = None
        self.tts: Any = None
        self.stt: Any = None
        self.mic: Any = None
        self.wake: Any = None
        self.skills: Any = None
        self.mode: str = cfg.audio.mode
        self.degraded: list[str] = []

        self.token: str = ""
        #: Notice that stays on the overlay (kill hotkey off...); also sent in the hello state.
        self.persistent_notice: str = ""
        self.port: int | None = None
        self.url: str | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.hotkeys: Any = None
        self.hands_free = False

        self._built = False
        self._turn_task: asyncio.Task[Any] | None = None
        self._rec_task: asyncio.Task[Any] | None = None
        self._released: asyncio.Event | None = None
        self._discard_recording = False
        self._hf_task: asyncio.Task[Any] | None = None
        self._wake_task: asyncio.Task[Any] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._shutdown: asyncio.Event | None = None
        self._ready = threading.Event()
        self._last_kill = 0.0
        self._last_state = "idle"
        self._ui_json: Path | None = None

        # D4: the app the agent acts on, and which processes count as "ourselves".
        self.own_pid = os.getpid()
        self.target_app: str | None = None
        self.target_pid: int | None = None
        self.overlay_rect: tuple[int, int, int, int] | None = None  # set by the UI server
        self.overlay_frame_native: bool = False  # True once pywebview reports the native frame
        self._self_pids: set[int] = {self.own_pid}
        self._frontmost_fn, self._activate_fn, self._app_behind_fn = _platform_focus_fns()
        self._title_fn = _platform_title_fn()
        self.ready = False

    # ------------------------------------------------------------------ build
    def build(self, *, audio_input: bool = True, **overrides: Any) -> "Runtime":
        """Create every component. Any component can be injected via keyword (tests):
        bus, tts, stt, mic, wake, broker, skills, agent, brain, observer, executor, gate."""
        from voice_agent.events import EventBus

        cfg = self.cfg
        self.bus = overrides.get("bus") or self.bus or EventBus()
        for warning in self.config_warnings:
            self.bus.emit("notice", message=f"Config: {warning}")
        self.tts = overrides["tts"] if "tts" in overrides else self._make_tts()

        want_audio = audio_input and cfg.audio.mode != "off"
        self.stt = overrides["stt"] if "stt" in overrides else (self._make("stt", "make_stt") if want_audio else None)
        self.mic = overrides["mic"] if "mic" in overrides else (self._make("microphone", "make_input") if want_audio else None)
        if "wake" in overrides:
            self.wake = overrides["wake"]
        elif want_audio and cfg.audio.mode == "wake_word" and self.mic is not None:
            self.wake = self._make("wake word", "make_wake", mic=self.mic)  # share one mic stream
        self._wire_stt_notices()
        if want_audio and (self.stt is None or self.mic is None):
            self.bus.emit("notice", message="Speech input is unavailable (" + "; ".join(self.degraded or ["no backend"])
                          + "). Running text-only: type your request in the overlay.")
        if cfg.audio.mode == "wake_word" and want_audio and self.wake is None and self.mic is not None:
            self.bus.emit("notice", message="Wake word unavailable; use push-to-talk instead.")

        self.broker = overrides.get("broker") or self._make_broker(injected_agent="agent" in overrides)
        self.skills = overrides["skills"] if "skills" in overrides else self._make_skills()

        if "agent" in overrides:
            self.agent = overrides["agent"]
            for k in ("brain", "observer", "executor", "gate"):
                if k in overrides:
                    setattr(self, k, overrides[k])
            if hasattr(self.agent, "pin_focus") and self.agent.pin_focus is None:
                self.agent.pin_focus = self.pin_focus
            if hasattr(self.agent, "front_title") and self.agent.front_title is None and self._title_fn:
                self.agent.front_title = self.front_title
        else:
            self._make_agent(overrides)
        self._built = True
        return self

    def _wire_stt_notices(self) -> None:
        """Show which speech-to-text fallback is in use (auto -> PocketSphinx), now or when the
        whisper model fails to load later."""
        notice = getattr(self.stt, "notice", None)
        if isinstance(notice, str) and notice:
            self.bus.emit("notice", message=notice)
        if self.stt is not None and hasattr(self.stt, "on_notice") and self.stt.on_notice is None:
            self.stt.on_notice = lambda m: self.bus.emit("notice", message=m)

    def _make_tts(self) -> Any:
        try:
            from voice_agent.audio import make_tts
            return make_tts(self.cfg.audio)
        except Exception as e:
            log.warning("text-to-speech unavailable (%s); replies will only be shown", e)
            self.degraded.append(f"tts: {e}")
            return _NullTTS()

    def _make(self, label: str, factory: str, **kwargs: Any) -> Any:
        try:
            import voice_agent.audio as audio_mod
            fn = getattr(audio_mod, factory)
            try:
                obj = fn(self.cfg.audio, **kwargs)
            except (AttributeError, TypeError):
                obj = fn(self.cfg)  # factory that takes the full Config
            if obj is None:
                self.degraded.append(f"{label}: not available")
            return obj
        except Exception as e:  # BackendUnavailable, ImportError, device errors...
            hint = getattr(e, "install_hint", None)
            msg = f"{label}: {e}" + (f" ({hint})" if hint else "")
            log.warning("%s unavailable: %s", label, msg)
            self.degraded.append(msg)
            return None

    def _make_broker(self, injected_agent: bool) -> Any:
        listen = self._listen if (self.mic is not None and self.stt is not None) else None
        try:
            from voice_agent.confirm_broker import ConfirmationBroker
        except ImportError as e:
            if injected_agent:
                return _NullBroker()
            raise SetupError(f"confirmation broker not available: {e}") from e
        args = (self.bus, self.tts, listen, self.cfg.safety.confirm_timeout_s)
        try:  # flush_audio drops what the mic heard while the prompt played (echo, D2)
            return ConfirmationBroker(*args, listen_s=self.cfg.audio.confirm_listen_s,
                                      flush_audio=self._flush_mic)
        except TypeError:  # older broker signature
            return ConfirmationBroker(*args)

    def _flush_mic(self) -> None:
        """Drop buffered microphone audio (the pre-roll still holds the spoken prompt)."""
        discard = getattr(self.mic, "discard_buffered", None)
        if callable(discard):
            discard()

    def _make_skills(self) -> Any:
        try:
            from voice_agent.skills import SkillLibrary
            lib = SkillLibrary(skills_dir())
            lib.load()
            return lib
        except Exception as e:
            log.info("skills unavailable: %s", e)
            return None

    def _make_agent(self, overrides: dict[str, Any]) -> None:
        cfg = self.cfg
        try:
            from voice_agent.agent import Agent
            from voice_agent.safety.gate import SafetyGate

            if "brain" in overrides:
                self.brain = overrides["brain"]
            else:
                from voice_agent.brain import make_brain
                self.brain = make_brain(cfg)
            if "observer" in overrides:
                self.observer = overrides["observer"]
            else:
                self.observer = self._make_observer()
            if "executor" in overrides:
                self.executor = overrides["executor"]
            else:
                from voice_agent.actions import make_executor
                self.executor = make_executor(cfg)
            self.gate = overrides.get("gate") or SafetyGate(cfg.safety)
        except ImportError as e:
            raise SetupError(f"a required module is missing: {e}") from e
        except ValueError as e:
            raise SetupError(str(e)) from e
        self.agent = Agent(cfg, self.brain, self.observer, self.executor, self.gate, self.bus,
                           self.tts, _ConfirmerAdapter(self.broker), skills=self.skills)
        self.agent.pin_focus = self.pin_focus
        if self._title_fn is not None:  # only where the window title can be read live (macOS)
            self.agent.front_title = self.front_title

    def _make_observer(self) -> Any:
        from voice_agent.screen import make_observer
        try:  # the overlay is masked out of screenshots (D4)
            return make_observer(self.cfg, bus=self.bus, exclude_rect=lambda: self.overlay_rect)
        except TypeError:  # observer factory without exclude_rect
            return make_observer(self.cfg, bus=self.bus)

    # ------------------------------------------------------------------ state helpers
    @property
    def state(self) -> str:
        hist = getattr(self.bus, "history", None) or []
        for ev in reversed(hist):
            if ev.type == "state" and ev.data.get("state"):
                self._last_state = str(ev.data["state"])
                return self._last_state
        return self._last_state

    @property
    def mic_available(self) -> bool:
        return self.mic is not None and self.stt is not None

    @property
    def busy(self) -> bool:
        if self._turn_task is not None and not self._turn_task.done():
            return True
        return bool(getattr(self.agent, "busy", False))

    def ui_state(self) -> dict[str, Any]:
        st: dict[str, Any] = {"degraded": list(self.degraded), "busy": self.busy}
        if self.persistent_notice:
            st["notice"] = self.persistent_notice
        return st

    def _emit_state(self, state: str) -> None:
        if self.bus is not None:
            self.bus.emit("state", state=state)

    def _spawn(self, coro: Any, name: str = "") -> asyncio.Task[Any]:
        """Start a background task that is tracked, and whose crash is logged and shown."""
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(lambda t: self._task_done(t, name))
        return task

    def _task_done(self, task: asyncio.Task[Any], name: str) -> None:
        self._tasks.discard(task)
        if task.cancelled() or task.exception() is None:
            return
        exc = task.exception()
        log.error("background task %s crashed: %s", name or task, exc, exc_info=exc)
        if self.bus is not None:
            self.bus.emit("error", message=f"{name or 'background task'} stopped: {type(exc).__name__}: {exc}")

    def _spawn_critical(self, factory: Callable[[], Any], name: str) -> asyncio.Task[Any]:
        """Run a loop that must keep running (watchdogs, listening loops): restarted with backoff
        when it crashes, up to CRITICAL_RESTARTS times."""
        async def supervised() -> None:
            failures = 0
            while True:
                try:
                    await factory()
                    return
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    failures += 1
                    log.error("%s crashed (%d/%d): %s", name, failures, CRITICAL_RESTARTS, e, exc_info=True)
                    if failures > CRITICAL_RESTARTS:
                        self.bus.emit("error", message=f"{name} stopped after repeated errors: {e}")
                        self._on_loop_dead(name)
                        return
                    self.bus.emit("error", message=f"{name} hit an error and was restarted: {e}")
                    await asyncio.sleep(min(2 ** (failures - 1), 30))
        return self._spawn(supervised(), name)

    def _on_loop_dead(self, name: str) -> None:
        if name == "hands-free listening":
            self.hands_free = False
            self.bus.emit("notice", message="Hands-free listening is off because of repeated errors.")
            if not self.busy:
                self._emit_state("idle")

    def _elsewhere(self) -> bool:
        """True when called from a thread other than the runtime loop's (must marshal)."""
        if self.loop is None or self.loop.is_closed():
            return False
        try:
            return asyncio.get_running_loop() is not self.loop
        except RuntimeError:
            return True

    def call_threadsafe(self, fn: Callable[..., Any], *args: Any) -> None:
        if self._elsewhere():
            assert self.loop is not None
            self.loop.call_soon_threadsafe(fn, *args)
        else:
            fn(*args)

    def attach_loop(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self.loop = loop or asyncio.get_running_loop()

    # ------------------------------------------------------------------ turns
    def submit_utterance(self, text: str) -> asyncio.Task[Any] | None:
        if self._elsewhere():
            self.call_threadsafe(self.submit_utterance, text)
            return None
        if self.loop is None:
            self.attach_loop()
        text = (text or "").strip()
        if not text:
            return None
        prev = self._turn_task
        task = self._spawn(self._run_turn(text, prev), "turn")
        self._turn_task = task
        return task

    async def _run_turn(self, text: str, prev: asyncio.Task[Any] | None) -> Any:
        """Stop-then-run. Only the newest submission runs: one that was overtaken while it waited
        for its predecessor returns None without starting a turn (D3: latest wins)."""
        if prev is not None and not prev.done():
            # stop-then-run: cancel the running turn cooperatively, wait for it to wind down
            try:
                self.agent.stop("superseded")
            except Exception:
                log.exception("agent.stop failed")
            self._cancel_confirms()
            try:
                await asyncio.wait_for(asyncio.shield(prev), timeout=10)
            except asyncio.CancelledError:
                me = asyncio.current_task()
                if me is not None and me.cancelling():
                    raise  # we were cancelled ourselves, not just the previous turn
            except Exception:  # previous turn's outcome is irrelevant here
                pass
        if self._turn_task is not asyncio.current_task():
            log.info("dropping an utterance that a newer one replaced")
            return None
        try:
            return await self.agent.handle_utterance(text)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("turn failed")
            self.bus.emit("error", message=f"turn failed: {e}")
            self._emit_state("idle")
            return None

    async def wait_idle(self, timeout: float = 10.0) -> None:
        """Wait until recording and the current turn have finished (tests, CLI)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            pending = [t for t in (self._rec_task, self._turn_task) if t is not None and not t.done()]
            if not pending:
                return
            await asyncio.wait(pending, timeout=max(0.0, deadline - time.monotonic()))
        raise TimeoutError("runtime did not become idle")

    async def text_turn(self, text: str, app: str | None = None, *, kill_switch: bool = True) -> Any:
        """One typed turn (CLI ``text``): no mic and no UI.

        Checks Ollama and the models first (SetupError with a friendly message, before the screen
        is touched). ``app`` names the app to act on: it is brought to the front first and
        re-activated before input actions if the terminal takes focus back. The kill hotkey is
        armed while the turn acts on the real desktop, and the corner fail-safe stops the turn
        (handled by the agent). A failed turn caused by a setup problem (screen capture, model)
        raises SetupError so the CLI exits with code 3."""
        self.cfg.check_privacy()
        self.attach_loop()
        if not self._built:
            self.build(audio_input=False)
        problems = await self._model_problems()
        if problems:
            raise SetupError(problems[0][1])
        acts_for_real = not self.cfg.agent.dry_run
        await self._register_cli_terminal()
        if app:
            await self._target_cli_app(app)
        elif acts_for_real:
            await self._target_app_behind_terminal()
        hotkeys = self._arm_kill_switch() if (kill_switch and acts_for_real) else None
        try:
            result = await self.agent.handle_utterance(text)
        finally:
            if hotkeys is not None:
                with contextlib.suppress(Exception):
                    hotkeys.stop()
        setup_error = getattr(self.agent, "last_setup_error", None)
        status = getattr(getattr(result, "turn", None), "status", None)
        if setup_error and status == "failed":
            raise SetupError(setup_error)
        return result

    async def _register_cli_terminal(self) -> None:
        """macOS CLI turn: mark the terminal (frontmost app now, plus our parent process chain) as
        "ourselves" in the accessibility tracker, so AX snapshots skip it like the overlay."""
        windows = sys.platform == "win32"
        if not (_is_mac() or windows):
            return
        try:
            from voice_agent.screen.macos import TRACKER

            if windows:  # stops before explorer.exe / service hosts (screen.windows.CHAIN_STOP)
                from voice_agent.screen import windows as winmod
                pids = set(await asyncio.to_thread(winmod.ancestor_pids))
            else:
                pids = set(await asyncio.to_thread(parent_pids))
            if self._frontmost_fn is not None:
                front = await asyncio.to_thread(self._frontmost_fn)
                if front is not None and front[1] is not None:
                    pids.add(int(front[1]))
            pids.discard(os.getpid())
            self._self_pids.update(pids)  # never a target, never acted on (D7)
            for pid in sorted(pids):
                TRACKER.add_self(pid)
            log.debug("CLI terminal pids skipped by accessibility snapshots: %s", sorted(pids))
        except Exception as e:
            log.debug("could not register the terminal as our own window: %s", e)

    async def _target_cli_app(self, app: str) -> None:
        """--app NAME: the terminal is "ourselves" (registered above); activate NAME, target it."""
        if self._activate_fn is None:
            log.warning("--app is only supported on macOS here; acting on the frontmost window")
            return
        front = await asyncio.to_thread(self._frontmost_fn) if self._frontmost_fn else None
        if front is not None:
            self._self_pids.add(front[1])
        ok = await asyncio.to_thread(self._activate_fn, app, ACTIVATE_TIMEOUT_S)
        if not ok:
            raise SetupError(f"couldn't bring {app} to the front; is it installed and spelled as in the Dock?")
        self.target_app, self.target_pid = app, None
        await self.note_frontmost()

    async def _target_app_behind_terminal(self) -> None:
        """`text` without --app (D7): act on the last app in front that isn't ourselves or the
        terminal, never on the terminal. No such app -> SetupError."""
        if self._frontmost_fn is None or self._activate_fn is None:
            log.warning("voice-agent text acts on the frontmost window, which is probably this terminal. "
                        "Pass --app NAME to choose the app.")
            return
        front = await asyncio.to_thread(self._frontmost_fn)
        if front is not None:
            self._self_pids.add(front[1])  # the terminal the command was typed in
        behind = await asyncio.to_thread(self._app_behind_fn, set(self._self_pids)) if self._app_behind_fn else None
        if behind is None:
            raise SetupError("Say which app to act on with --app NAME")
        log.warning("acting on %s (the app behind this terminal); pass --app NAME to choose another", behind[0])
        if not await asyncio.to_thread(self._activate_fn, behind[1], ACTIVATE_TIMEOUT_S):
            raise SetupError(f"couldn't bring {behind[0]} to the front; say which app to act on with --app NAME")
        self.target_app, self.target_pid = behind

    def _arm_kill_switch(self) -> Any:
        """Start the global kill hotkey for a CLI turn; None when hotkeys are unavailable."""
        try:
            from voice_agent.ui.hotkeys import HotkeyManager
            assert self.loop is not None
            hk = HotkeyManager(self.cfg.hotkeys, self.loop, on_kill=lambda: self.kill("hotkey"))
            return hk if hk.start() else None
        except Exception as e:
            log.info("kill hotkey unavailable for this turn: %s", e)
            return None

    # ------------------------------------------------------------------ target app (D4)
    async def note_frontmost(self) -> tuple[str, int] | None:
        """Read the frontmost app; when it is not ourselves, it becomes the target."""
        if self._frontmost_fn is None:
            return None
        try:
            front = await asyncio.to_thread(self._frontmost_fn)
        except Exception as e:
            log.debug("frontmost app unreadable: %s", e)
            return None
        if front is not None and front[1] not in self._self_pids:
            self.target_app, self.target_pid = front[0], front[1]
            if sys.platform == "win32":
                self._uipi_notice(front)
        return front

    def _uipi_notice(self, front: tuple[str, int]) -> None:
        """Windows: say once per process when the app in front runs as administrator and we do
        not (UIPI drops our input there and the hotkeys go deaf while it is in front)."""
        noticed = self.__dict__.setdefault("_uipi_noticed", set())
        if front[1] in noticed:
            return
        try:
            from voice_agent.screen import windows as winmod
            blocked = winmod.input_blocked(front[1])
        except Exception:
            return
        if blocked:
            noticed.add(front[1])
            if self.bus is not None:
                self.bus.emit("notice", message=winmod.UIPI_MESSAGE.format(app=front[0] or "The app in front"))

    def _is_judged(self, front: tuple[str, int], app: str | None, pid: int | None) -> bool:
        """Is `front` the app the gate judged? Ourselves (overlay, CLI terminal) never is."""
        name, fpid = front
        if fpid in self._self_pids:
            return False
        if pid is not None:
            return fpid == pid
        if not app:
            return True  # the observation didn't know the app; the gate treats that as unknown
        return (name or "").casefold() == app.casefold()

    async def pin_focus(self, app: str | None, pid: int | None = None) -> tuple[bool, str | None]:
        """Agent hook (D7), awaited right before every executor call with the app the gate
        judged. Returns (ok, name of the app in front). Re-activates the judged app once when
        something else (or our own overlay) is in front; fails closed when that doesn't work. When
        the frontmost app can't be read at all (not macOS), the check is skipped."""
        front = await self.note_frontmost()
        if front is None:
            return True, None
        if self._is_judged(front, app, pid):
            return True, front[0]
        target = pid if pid is not None else (app or self.target_pid or self.target_app)
        if target is None or self._activate_fn is None:
            return False, front[0]
        await asyncio.to_thread(self._activate_fn, target, ACTIVATE_TIMEOUT_S)
        front = await self.note_frontmost()
        if front is not None and self._is_judged(front, app, pid):
            return True, front[0]
        shown = front[0] if front else None
        self.bus.emit("notice", message=f"{app or 'The app'} isn't in front any more ({shown or 'unknown'} is).")
        return False, shown

    async def front_title(self) -> str | None:
        """Agent hook (R3, security N2): the title of the front window of the app in front, read
        live right before acting, or None when it can't be read (then the check is skipped)."""
        if self._title_fn is None or self._frontmost_fn is None:
            return None
        try:
            front = await asyncio.to_thread(self._frontmost_fn)
            if front is None or front[1] in self._self_pids:
                return None
            return await asyncio.to_thread(self._title_fn, front[1])
        except Exception as e:
            log.debug("front window title unreadable: %s", e)
            return None

    async def _track_frontmost(self) -> None:
        while True:
            await self.note_frontmost()
            await asyncio.sleep(FRONTMOST_POLL_S)

    # ------------------------------------------------------------------ stop / kill
    def _cancel_confirms(self) -> None:
        try:
            if self.broker is not None:
                self.broker.cancel_all()
        except Exception:
            log.exception("broker.cancel_all failed")

    def stop(self, reason: str = "user") -> None:
        if self._elsewhere():
            self.call_threadsafe(self.stop, reason)
            return
        try:
            if self.agent is not None:
                self.agent.stop(reason)
        except Exception:
            log.exception("agent.stop failed")
        self._cancel_confirms()
        if self._rec_task is not None and not self._rec_task.done() and self._released is not None:
            self._discard_recording = True
            self._released.set()
        if self.tts is not None:
            try:
                self._spawn(self.tts.stop())
            except RuntimeError:  # no running loop (sync caller before start)
                pass
        if self.bus is not None and not self.busy:
            self._emit_state("idle")

    def kill(self, reason: str = "kill switch") -> None:
        if self._elsewhere():
            self.call_threadsafe(self.kill, reason)
            return
        now = time.monotonic()
        if now - self._last_kill < 1.0:
            return
        self._last_kill = now
        log.warning("Kill switch (%s): stopping the agent", reason)
        self.stop(reason)
        if self.bus is not None:
            self.bus.emit("notice", message=f"Stopped by the kill switch ({reason}).")

    # ------------------------------------------------------------------ audio: push-to-talk
    def ptt_press(self) -> None:
        if self._elsewhere():
            self.call_threadsafe(self.ptt_press)
            return
        if self.loop is None:
            self.attach_loop()
        if not self.mic_available:
            self.bus.emit("notice", message="No microphone or speech-to-text available; type your request instead.")
            return
        if self._rec_task is not None and not self._rec_task.done():
            if self._released is not None and self._released.is_set():
                self.bus.emit("notice", message="Still working on what you just said.")
            return
        state = self.state
        if state == "speaking" or getattr(self.tts, "speaking", False):
            self._spawn(self.tts.stop())  # barge-in
        answering = state == "confirming"
        self._released = asyncio.Event()
        self._discard_recording = False
        self._emit_state("listening")
        self._rec_task = self._spawn(self._ptt_record(self._released, answering), "push-to-talk")

    def ptt_release(self) -> None:
        if self._elsewhere():
            self.call_threadsafe(self.ptt_release)
            return
        if self._released is not None:
            self._released.set()

    async def _ptt_record(self, released: asyncio.Event, answering_confirm: bool) -> None:
        try:
            audio = await self.mic.record_until_released(released)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("recording failed")
            self.bus.emit("error", message=f"recording failed: {e}")
            self._emit_state(self._resting_state())
            return
        if self._discard_recording:
            self._emit_state(self._resting_state())
            return
        if self._is_digital_silence(audio):
            log.warning("push-to-talk recording is pure digital silence (microphone permission?)")
            self.bus.emit("notice", message=MSG_MIC_SILENCE_WIN if sys.platform == "win32" else MSG_MIC_SILENCE)
            self._emit_state(self._resting_state())
            return
        text = await self._transcribe(audio)
        if not text:
            self._emit_state(self._resting_state())
            return
        if answering_confirm and self._answer_confirm(text):
            return
        self.submit_utterance(text)

    @staticmethod
    def _is_digital_silence(audio: Any) -> bool:
        if audio is None:
            return False
        try:
            from voice_agent.audio.capture import is_digital_silence

            return bool(is_digital_silence(audio))
        except Exception:
            return False

    async def _transcribe(self, audio: Any) -> str:
        if audio is None or _audio_len_s(audio) < MIN_AUDIO_S:
            return ""
        self._emit_state("transcribing")
        try:
            text = (await self.stt.transcribe(audio) or "").strip()
        except Exception as e:
            log.exception("transcription failed")
            self.bus.emit("error", message=f"transcription failed: {e}")
            return ""
        if not text:
            self.bus.emit("notice", message="I didn't catch that.")
            return ""
        self.bus.emit("transcript", text=text, final=True)
        return text

    def _resting_state(self) -> str:
        """The state to show after a push-to-talk that led nowhere: whatever the agent is doing."""
        if self._pending_confirm_id() is not None:
            return "confirming"
        if bool(getattr(self.agent, "busy", False)):
            return str(getattr(self.agent, "state", "thinking") or "thinking")
        return "idle"

    def _pending_confirm_id(self) -> str | None:
        """The open confirmation request: the broker is the source of truth; the event history is
        a fallback for brokers that don't expose ``pending``."""
        pending = getattr(self.broker, "pending", None)
        if isinstance(pending, (list, tuple)):
            return str(pending[-1]) if pending else None
        from voice_agent.ui.server import snapshot_state
        snap = snapshot_state(self).get("pending_confirm")
        return snap["id"] if snap else None

    def _answer_confirm(self, text: str) -> bool:
        """PTT while a confirmation is pending: the words answer it instead of starting a new
        turn (D2). Yes approves; a stop word ends the whole turn; anything else is no, and a
        "no, do X instead" also submits X as the next request. Returns True when handled."""
        rid = self._pending_confirm_id()
        if rid is None:
            return False
        resolve_answer = getattr(self.broker, "resolve_answer", None)
        if callable(resolve_answer):
            # The broker carries the full outcome (yes/no/stop/unclear) and any new instruction
            # to the agent, which ends the turn on "stop" and runs "no, do X instead" as X.
            from voice_agent.safety.confirm import parse_answer
            outcome = parse_answer(text)
            try:  # push-to-talk is a deliberate answer: its instruction may run (D10)
                resolve_answer(rid, outcome, text, via="voice", source="ptt")
            except TypeError:  # broker without `source`
                resolve_answer(rid, outcome, text)
            return True
        from voice_agent.agent import MSG_STOPPED, extract_new_instruction, is_stop_utterance
        try:
            from voice_agent.safety.confirm import parse_yes_no
            verdict = parse_yes_no(text)
        except ImportError:
            low = text.lower().strip(" .!")
            verdict = True if low in ("yes", "yes please", "do it", "confirm") else None
        if is_stop_utterance(text) or verdict not in (True, False, None):  # parse_yes_no's STOP
            self.stop("user said stop")
            self._spawn(self._say(MSG_STOPPED), "speech")
            return True
        self.broker.resolve(rid, verdict is True, via="voice")
        instruction = extract_new_instruction(text) if verdict is not True else None
        if instruction:
            self.submit_utterance(instruction)
        return True

    async def _say(self, text: str) -> None:
        if self.tts is not None:
            await self.tts.speak(text)

    async def _listen(self, timeout_s: float | None = None) -> str:
        """Confirmation listener for the broker: record one utterance and transcribe it."""
        if self.mic is None or self.stt is None:
            return ""
        secs = self.cfg.audio.confirm_listen_s if timeout_s is None else min(timeout_s, self.cfg.audio.confirm_listen_s)
        try:
            audio = await self.mic.record_utterance(timeout_s=secs)
            if audio is None or _audio_len_s(audio) < MIN_AUDIO_S:
                return ""
            text = (await self.stt.transcribe(audio) or "").strip()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("confirmation listen failed: %s", e)
            return ""
        if text:
            self.bus.emit("transcript", text=text, final=True)
        return text

    # ------------------------------------------------------------------ audio: hands-free & wake word
    def toggle_listening(self) -> None:
        if self._elsewhere():
            self.call_threadsafe(self.toggle_listening)
            return
        self.set_hands_free(not self.hands_free)

    def set_hands_free(self, on: bool) -> None:
        if self.loop is None:
            self.attach_loop()
        if on and not self.mic_available:
            self.bus.emit("notice", message="Hands-free listening needs a microphone and speech-to-text.")
            return
        self.hands_free = on
        if on and (self._hf_task is None or self._hf_task.done()):
            self._hf_task = self._spawn_critical(self._hands_free_loop, "hands-free listening")
        elif not on and self._hf_task is not None:
            self._hf_task.cancel()
            self._hf_task = None
            if not self.busy:
                self._emit_state("idle")
        self.bus.emit("notice", message=f"Hands-free listening {'on' if on else 'off'}.")

    async def _hands_free_loop(self) -> None:
        while self.hands_free:
            if self.busy or self.state in ("confirming", "speaking"):
                await asyncio.sleep(0.2)
                continue
            try:
                self._emit_state("listening")
                audio = await self.mic.record_utterance(timeout_s=self.cfg.audio.max_utterance_s)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.bus.emit("error", message=f"listening failed: {e}")
                await asyncio.sleep(1.0)
                continue
            if not self.hands_free:
                break
            text = await self._transcribe(audio)
            if not text:
                await asyncio.sleep(0.05)
                continue
            task = self.submit_utterance(text)
            if task is not None:
                await asyncio.wait([task])

    async def _wake_loop(self) -> None:
        while True:
            try:
                await self.wake.wait()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.bus.emit("error", message=f"wake word failed: {e}")
                await asyncio.sleep(2.0)
                continue
            if self.state == "speaking":
                self._spawn(self.tts.stop())
            self._emit_state("listening")
            try:
                audio = await self.mic.record_utterance(timeout_s=self.cfg.audio.max_utterance_s)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.bus.emit("error", message=f"listening failed: {e}")
                continue
            text = await self._transcribe(audio)
            if text:
                task = self.submit_utterance(text)
                if task is not None:
                    await asyncio.wait([task])
            else:
                self._emit_state("idle")

    # ------------------------------------------------------------------ watchdogs
    async def _watch_failsafe(self) -> None:
        """Backstop kill switch for the pyautogui corner fail-safe. The agent handles the
        fail-safe itself (FailSafeTriggered ends the turn and clears the flag); this only fires
        when the executor's flag stays set for FAILSAFE_GRACE_S (nobody handled it) or an
        unhandled ``error`` event says ``failsafe``."""
        q = self.bus.subscribe()
        since: float | None = None
        try:
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=0.25)
                except asyncio.TimeoutError:
                    ev = None
                now = time.monotonic()
                if getattr(self.executor, "failsafe_tripped", False) is True:
                    since = now if since is None else since
                else:
                    since = None
                tripped = since is not None and now - since >= FAILSAFE_GRACE_S
                if ev is not None and ev.type == "error":
                    d = ev.data or {}
                    tripped = tripped or (d.get("failsafe") is True and not d.get("handled"))
                if tripped:
                    since = None
                    with contextlib.suppress(Exception):
                        clear = getattr(self.executor, "clear_failsafe", None)
                        if clear is not None:
                            clear()
                        else:
                            self.executor.failsafe_tripped = False
                    self.kill("pyautogui fail-safe")
        finally:
            self.bus.unsubscribe(q)

    # ------------------------------------------------------------------ startup readiness (D6)
    async def startup(self) -> list[str]:
        """Check Ollama, the models and the screen, warm up, then say "Ready" (or the first
        problem). Returns the problems' overlay details (empty when ready)."""
        self.bus.emit("notice", message="Getting ready: checking Ollama, the model and the screen…")
        problems = await self._model_problems()
        if not problems:
            problems = await self._screen_problems()
        if problems:
            for _, detail in problems:
                self.bus.emit("error", message=detail)
            await self._say_safely(problems[0][0])
            return [d for _, d in problems]
        stt_task = self._warm_stt()
        started = time.monotonic()
        await self._warm_model()
        await self._wait_stt(stt_task, STT_READY_WAIT_S - (time.monotonic() - started))
        self.ready = True
        log.info("voice-agent ready")
        self.bus.emit("notice", message=MSG_READY)
        await self._say_safely(MSG_READY)
        return []

    async def _say_safely(self, text: str) -> None:
        try:
            await self._say(text)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("could not speak %r: %s", text, e)

    async def _model_problems(self) -> list[tuple[str, str]]:
        """[(spoken line, overlay detail)] for Ollama / model problems. Uses ``brain.check_ready()``
        when the brain has it, else ``client.ensure_model`` for the vision and planner models."""
        check = getattr(self.brain, "check_ready", None)
        if callable(check):
            try:
                messages = await _maybe_await(check())
            except Exception as e:
                messages = [str(e)]
            return [(_spoken_problem(m), m) for m in messages or []]
        ensure = getattr(getattr(self.brain, "client", None), "ensure_model", None)
        if not callable(ensure):
            return []
        from voice_agent.agent import MSG_UNAVAILABLE, spoken_model_name
        from voice_agent.brain.ollama import ModelMissing, OllamaUnavailable
        models = [self.cfg.ollama.vision_model] + ([self.cfg.ollama.planner_model] if self.cfg.ollama.planner_model else [])
        problems: list[tuple[str, str]] = []
        for model in models:
            try:
                await ensure(model)
            except OllamaUnavailable as e:
                return [(MSG_UNAVAILABLE, str(e))]
            except ModelMissing as e:
                problems.append((f"I need the {spoken_model_name(model)} model. Run ollama pull {model}.", str(e)))
            except Exception as e:
                problems.append((f"I couldn't check the {spoken_model_name(model)} model.", f"{type(e).__name__}: {e}"))
        return problems

    async def _screen_problems(self) -> list[tuple[str, str]]:
        """One observation up front, so a missing Screen Recording permission is reported now
        rather than on the first request."""
        if self.observer is None:
            return []
        from voice_agent.agent import friendly_observe_error
        try:
            await self.observer.observe()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            spoken, detail, _ = friendly_observe_error(e)
            return [(spoken, detail)]
        return []

    async def _warm_model(self) -> None:
        """Load the vision model before saying Ready (D14). A failure is reported (spoken and on
        screen) and only makes the first request slower; brain.warmup honours ollama.warmup."""
        warmup = getattr(self.brain, "warmup", None)
        if not callable(warmup) or not getattr(self.cfg.ollama, "warmup", True):
            return
        self.bus.emit("notice", message="Loading the model into memory…")
        try:
            loaded = await asyncio.wait_for(_maybe_await(warmup()), WARMUP_TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("model warm-up failed: %s", e)
            self.bus.emit("error", message=f"Loading the model failed: {e}")
            await self._say_safely("I couldn't load the model yet, so the first request will be slow.")
            return
        if loaded is not False:
            self.bus.emit("notice", message="Model loaded.")

    def _warm_stt(self) -> asyncio.Task[Any] | None:
        """Load the speech model in the background, with notices (R3); returns the task."""
        warmup = getattr(self.stt, "warmup", None)
        if not callable(warmup):
            return None

        async def run() -> None:
            self.bus.emit("notice", message=MSG_STT_LOADING)
            try:
                if inspect.iscoroutinefunction(warmup):
                    await warmup()
                else:
                    await asyncio.to_thread(warmup)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("speech-to-text warm-up failed: %s", e)
                self.bus.emit("error", message=f"Loading the speech model failed: {e}")
                return
            self.bus.emit("notice", message=MSG_STT_LOADED)
        return self._spawn(run(), "speech-to-text warm-up")

    async def _wait_stt(self, task: asyncio.Task[Any] | None, timeout_s: float) -> None:
        """Before "Ready.": wait (bounded) for the speech model; past the bound, say why speech
        may not work yet and carry on."""
        if task is None or task.done():
            return
        await asyncio.wait({task}, timeout=max(0.0, timeout_s))
        if not task.done():
            log.warning("speech model still loading after %.0f s", STT_READY_WAIT_S)
            self.bus.emit("notice", message=MSG_STT_STILL_LOADING)

    # ------------------------------------------------------------------ server / ui.json
    def _bind_socket(self) -> socket.socket:
        host = self.cfg.ui.host
        if not _is_loopback_host(f"http://{host}"):
            raise SetupError("ui.host must be a loopback address")
        bind_host = "127.0.0.1" if host in ("localhost", "localhost.localdomain") else host.strip("[]")
        family = socket.AF_INET6 if ":" in bind_host else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((bind_host, int(self.cfg.ui.port or 0)))
        sock.listen(64)
        sock.setblocking(False)
        self.port = int(sock.getsockname()[1])
        url_host = f"[{bind_host}]" if family == socket.AF_INET6 else bind_host
        self.url = f"http://{url_host}:{self.port}/?token={self.token}"
        return sock

    @property
    def display_url(self) -> str:
        """The overlay URL without its ``?token=``: safe to print and log. The full URL goes only
        to the overlay window / browser and into ui.json (0600)."""
        return (self.url or "").split("?", 1)[0]

    def make_server(self) -> tuple[Any, socket.socket]:
        import uvicorn

        from voice_agent.ui.server import create_app, new_token

        self.token = self.token or new_token()
        sock = self._bind_socket()
        app = create_app(self, self.token, port=self.port)
        config = uvicorn.Config(app, log_level="warning", access_log=False, lifespan="off")
        return uvicorn.Server(config), sock

    def write_ui_json(self) -> Path:
        d = data_dir()
        d.mkdir(parents=True, exist_ok=True)
        p = d / "ui.json"
        payload = json.dumps({"url": self.url, "port": self.port, "token": self.token, "pid": os.getpid()})
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.chmod(p, 0o600)
        self._ui_json = p
        return p

    def _start_hotkeys(self) -> None:
        from voice_agent.ui.hotkeys import HotkeyManager

        assert self.loop is not None
        self.hotkeys = HotkeyManager(self.cfg.hotkeys, self.loop, on_ptt_press=self.ptt_press,
                                     on_ptt_release=self.ptt_release, on_kill=lambda: self.kill("hotkey"))
        if not self.hotkeys.start():
            self.bus.emit("notice", message="Global hotkeys are off; use the overlay's mic and Stop buttons.")
        if not getattr(self.hotkeys, "kill_available", False):
            reason = kill_hotkey_off_reason(self.hotkeys, self.cfg.hotkeys)
            log.warning("The kill hotkey is off because %s", reason)
            self.persistent_notice = (f"The kill hotkey is off because {reason}. To stop the agent, use the "
                                      "overlay's Stop button or move the mouse to a screen corner.")
            self.bus.emit("notice", message=self.persistent_notice, persistent=True)

    # ------------------------------------------------------------------ main loops
    def request_shutdown(self, *_: Any) -> None:
        loop, ev = self.loop, self._shutdown
        if loop is None or ev is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(ev.set)
        except RuntimeError:
            pass

    async def run_forever(self, *, open_browser: bool = False, hotkeys: bool = True) -> None:
        """Server + hotkeys + audio loops until shutdown. The GUI (if any) runs elsewhere."""
        self.cfg.check_privacy()
        self.attach_loop()
        if not self._built:
            self.build()
        self._shutdown = asyncio.Event()
        server, sock = self.make_server()
        server_task = self._spawn(server.serve(sockets=[sock]))
        try:
            for _ in range(200):
                if server.started or server_task.done():
                    break
                await asyncio.sleep(0.05)
            if server_task.done():
                server_task.result()
                raise SetupError("UI server exited during startup")
            self.write_ui_json()
            if hotkeys:
                self._start_hotkeys()
            if self.mode == "hands_free":
                self.set_hands_free(True)
            elif self.mode == "wake_word" and self.wake is not None and self.mic_available:
                self._wake_task = self._spawn_critical(self._wake_loop, "wake word listening")
            self._spawn_critical(self._watch_failsafe, "fail-safe watcher")
            if self._frontmost_fn is not None:
                self._spawn_critical(self._track_frontmost, "frontmost app tracker")
            log.info("voice-agent overlay: %s", self.display_url)
            sys.stderr.write(f"voice-agent overlay: {self.display_url} (access token in {self._ui_json})\n")
            self._ready.set()
            self._spawn(self.startup(), "startup checks")
            if open_browser and self.url:
                from voice_agent.ui.overlay import open_in_browser
                open_in_browser(self.url, hint=self.cfg.ui.overlay)
            stop_wait = asyncio.ensure_future(self._shutdown.wait())
            await asyncio.wait([server_task, stop_wait], return_when=asyncio.FIRST_COMPLETED)
            stop_wait.cancel()
        finally:
            await self._cleanup(server, server_task)

    async def _cleanup(self, server: Any, server_task: asyncio.Task[Any]) -> None:
        try:
            self.stop("shutdown")
        except Exception:
            pass
        if self.hotkeys is not None:
            self.hotkeys.stop()
        # Undo AXManualAccessibility / AXEnhancedUserInterface we set on Chromium/Electron apps.
        restore = getattr(getattr(self.observer, "a11y", None), "restore_web_accessibility", None)
        if callable(restore):
            try:
                await asyncio.to_thread(restore)
            except Exception:  # noqa: BLE001 - best effort at shutdown
                log.debug("restoring web accessibility failed", exc_info=True)
        server.should_exit = True
        try:
            await asyncio.wait_for(asyncio.shield(server_task), timeout=5)
        except BaseException:  # noqa: BLE001
            pass
        for t in list(self._tasks):
            if t is not server_task and not t.done():
                t.cancel()
        if self._ui_json is not None:
            try:
                self._ui_json.unlink()
            except OSError:
                pass

    def _thread_main(self, open_browser: bool, errors: list[BaseException]) -> None:
        try:
            asyncio.run(self.run_forever(open_browser=open_browser))
        except BaseException as e:  # noqa: BLE001 - reported to the main thread
            errors.append(e)
        finally:
            self._ready.set()

    def run(self) -> int:
        """Blocking entry for ``voice-agent run``. Picks who owns the main thread."""
        self.cfg.check_privacy()
        from voice_agent.ui.menubar import menubar_available
        from voice_agent.ui.overlay import overlay_available

        gui, open_browser = choose_gui(self.cfg.ui.overlay, self.cfg.ui.menubar and sys.platform == "darwin",
                                       overlay_available(), menubar_available())
        if self.cfg.ui.overlay and gui != "webview":
            log.info("pywebview not installed: overlay opens in the browser (pip install 'voice-agent[overlay]')")
        if gui == "none":
            try:
                asyncio.run(self.run_forever(open_browser=open_browser))
            except KeyboardInterrupt:
                pass
            return 0

        if not self._built:
            self.build()  # fail fast on the main thread with a clear error
        errors: list[BaseException] = []
        t = threading.Thread(target=self._thread_main, args=(open_browser, errors),
                             name="voice-agent-loop", daemon=True)
        t.start()
        self._ready.wait(timeout=30)
        if errors:
            raise errors[0]
        if _is_mac():  # the GUI owns the AppKit main run loop: NSWorkspace stays current (D7)
            from voice_agent.actions import mac
            mac.set_main_run_loop(True)
        try:
            if gui == "webview":
                from voice_agent.ui.overlay import frame_sink, run_overlay
                run_overlay(self.url or "", on_closed=self.request_shutdown, on_frame=frame_sink(self))
            else:
                from voice_agent.ui.menubar import MenuBarControls, open_folder, run_menubar
                from voice_agent.ui.overlay import open_in_browser
                run_menubar(MenuBarControls(
                    get_status=lambda: (self.state, self.hands_free),
                    talk=self.toggle_listening,
                    stop=self.stop,
                    show_overlay=lambda: open_in_browser(self.url or "", hint=False),
                    open_config=lambda: open_folder(config_dir()),
                    quit=self.request_shutdown,
                ))
        except KeyboardInterrupt:
            pass
        finally:
            self.request_shutdown()
            t.join(timeout=10)
        if errors and not isinstance(errors[0], KeyboardInterrupt):
            raise errors[0]
        return 0
