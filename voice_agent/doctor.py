"""`voice-agent doctor`: environment checks with a fix hint per line.

Every check is isolated: an exception inside one becomes a FAIL row, never a crash.

Also home to the small helpers other commands share: ``model_fix`` (the pull command plus an
already-pulled compatible vision model), ``SetupError`` and ``fix_permissions`` (`doctor --fix-permissions`: trigger the macOS
permission prompts and open the right System Settings panes).
"""
from __future__ import annotations

import asyncio
import importlib
import json
import os
import shutil
import sys
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from voice_agent.config import Config, _is_loopback_host, installed_presets

OK, WARN, FAIL = "OK", "WARN", "FAIL"
LOOPBACK_OLLAMA = "http://127.0.0.1:11434"

#: System Settings deep links (Privacy & Security panes).
SETTINGS_PANES: dict[str, str] = {
    "Accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "Screen Recording": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "Input Monitoring": "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent",
    "Microphone": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
    "Automation": "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation",
}
#: TERM_PROGRAM values -> the app macOS charges permissions to when launched from it.
TERMINAL_APPS: dict[str, str] = {
    "Apple_Terminal": "Terminal", "iTerm.app": "iTerm2", "iTerm2": "iTerm2", "vscode": "Visual Studio Code (or Cursor)",
    "WarpTerminal": "Warp", "ghostty": "Ghostty", "WezTerm": "WezTerm", "Hyper": "Hyper",
    "alacritty": "Alacritty", "kitty": "kitty", "zed": "Zed",
}
#: AVAuthorizationStatus values.
AV_STATUS = {0: "not asked yet", 1: "restricted", 2: "denied", 3: "granted"}
#: IOHIDAccessType values.
IOHID_GRANTED, IOHID_DENIED = 0, 1
FIX_ACCESS = "run `voice-agent doctor --fix-permissions`, or System Settings > Privacy & Security > {pane}: enable {app}"


@dataclass
class Check:
    name: str
    status: str
    detail: str = ""
    fix: str = ""


Importer = Callable[[str], Any]


def _default_list_models(host: str, allow_remote: bool, timeout: float = 3.0) -> list[str]:
    """List models via the brain's OllamaClient, falling back to a raw /api/tags call."""
    try:
        from voice_agent.brain.ollama import OllamaClient
    except ImportError:
        OllamaClient = None  # type: ignore[assignment]  # noqa: N806
    if OllamaClient is not None:
        client = OllamaClient(host, timeout, allow_remote=allow_remote)

        async def go() -> list[str]:
            try:
                return list(await client.list_models())
            finally:
                close = getattr(client, "aclose", None) or getattr(client, "close", None)
                if close is not None:
                    res = close()
                    if asyncio.iscoroutine(res):
                        await res
        return asyncio.run(go())
    import httpx

    r = httpx.get(host.rstrip("/") + "/api/tags", timeout=timeout)
    r.raise_for_status()
    return [m.get("name") or m.get("model") for m in r.json().get("models", [])]


def _model_present(name: str, available: list[str]) -> bool:
    if name in available:
        return True
    if ":" not in name:
        return f"{name}:latest" in available
    if name.endswith(":latest"):
        return name.removesuffix(":latest") in available
    return False


def model_fix(name: str, installed: list[str] | None, role: str = "vision") -> str:
    """`ollama pull NAME`, plus how to use an already-pulled alternative when there is one."""
    fix = f"ollama pull {name}"
    alts = [m for m in installed_presets(installed or []) if m != name] if role == "vision" else []
    alt = alts[0] if alts else None
    if alt:
        fix += f" (or use the installed {alt}: VA_OLLAMA__VISION_MODEL={alt}, or vision_model in config.toml)"
    return fix


MULTIPLEXER_HOLDER = "the terminal app that started the {mux} server (permissions follow it)"


def terminal_app(env: dict[str, str] | Any) -> str | None:
    """The app macOS attaches permissions to when voice-agent runs from a terminal.

    Inside tmux or screen, TERM_PROGRAM names the multiplexer, which is not an app in any
    permission list; iTerm2 still sets LC_TERMINAL there, otherwise the answer is generic."""
    prog = env.get("TERM_PROGRAM") or ""
    if env.get("__CFBundleIdentifier", "").startswith("com.todesktop") or env.get("CURSOR_TRACE_ID"):
        return "Cursor"
    mux = "tmux" if prog == "tmux" or env.get("TMUX") else ("screen" if env.get("STY") else "")
    if mux:
        lc = env.get("LC_TERMINAL") or ""
        return TERMINAL_APPS.get(lc) or (lc or MULTIPLEXER_HOLDER.format(mux=mux))
    return TERMINAL_APPS.get(prog) or (prog or None)


class MacNative:
    """Direct framework calls doctor makes through ctypes (no pyobjc needed). Each returns
    None when it cannot tell (not macOS, symbol missing)."""

    @staticmethod
    def _lib(name: str) -> Any:
        import ctypes
        import ctypes.util

        path = ctypes.util.find_library(name)
        return ctypes.CDLL(path) if path else None

    def listen_event_access(self) -> int | None:
        """IOHIDCheckAccess(kIOHIDRequestTypeListenEvent): 0 granted, 1 denied, 2 unknown."""
        import ctypes

        try:
            lib = self._lib("IOKit")
            if lib is None or not hasattr(lib, "IOHIDCheckAccess"):
                return None
            lib.IOHIDCheckAccess.restype = ctypes.c_uint32
            return int(lib.IOHIDCheckAccess(1))
        except Exception:
            return None

    def secure_input_enabled(self) -> bool | None:
        """Carbon IsSecureEventInputEnabled(): True while Secure Keyboard Entry hides keys."""
        try:
            lib = self._lib("Carbon")
            if lib is None or not hasattr(lib, "IsSecureEventInputEnabled"):
                return None
            return bool(lib.IsSecureEventInputEnabled())
        except Exception:
            return None


class Doctor:
    def __init__(self, cfg: Config, *, importer: Importer = importlib.import_module,
                 platform: str = sys.platform,
                 list_models: Callable[[str, bool], list[str]] | None = None,
                 which: Callable[[str], str | None] = shutil.which,
                 env: dict[str, str] | None = None, native: Any = None,
                 piper_voice: Callable[[str | None], Any] | None = None,
                 config_warnings: list[str] | None = None, win_probe: Any = None) -> None:
        self.cfg = cfg
        self.importer = importer
        self.platform = platform
        self.list_models = list_models or _default_list_models
        self.which = which
        self.env = os.environ if env is None else env
        self.native = native or MacNative()
        self.piper_voice = piper_voice or _default_piper_voice
        self.config_warnings = list(config_warnings or [])
        self.win_probe = win_probe  # Windows probes (doctor_win.WindowsProbe); tests inject a fake
        self.rows: list[Check] = []

    # -- plumbing -------------------------------------------------------------------
    def _add(self, name: str, fn: Callable[[], Check | list[Check] | None]) -> None:
        try:
            res = fn()
        except Exception as e:  # never crash doctor
            res = Check(name, FAIL, f"check crashed: {type(e).__name__}: {e}", "please report this")
        if res is None:
            return
        self.rows.extend(res if isinstance(res, list) else [res])

    def _importable(self, mod: str) -> tuple[bool, str]:
        if mod == "pyautogui" and self.importer is importlib.import_module:
            # pyautogui imports mouseinfo, which sys.exit()s on Linux without tkinter: that ended
            # `doctor` with no output on CI. Same guard the agent uses (actions/pgload.py).
            from voice_agent.actions.pgload import guard_mouseinfo  # noqa: PLC0415

            guard_mouseinfo(self.platform)
        try:
            self.importer(mod)
            return True, ""
        except BaseException as e:  # ImportError, OSError (PortAudio), Xlib display errors...
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            return False, f"{type(e).__name__}: {e}"

    @property
    def mac(self) -> bool:
        return self.platform == "darwin"

    # -- checks -----------------------------------------------------------------------
    def check_python(self) -> Check:
        v = sys.version_info
        ver = f"{v.major}.{v.minor}.{v.micro}"
        if (v.major, v.minor) >= (3, 11):
            return Check("Python", OK, ver)
        return Check("Python", FAIL, ver, "install Python 3.11 or newer")

    def check_config(self) -> list[Check]:
        """Config problems that did not stop loading (unknown keys, with a did-you-mean)."""
        fix = "edit the config file (`voice-agent config path` prints where it is)"
        if not self.config_warnings:
            return [Check("Config", OK, "no unknown keys")]
        return [Check("Config", WARN, w, fix) for w in self.config_warnings]

    def check_privacy(self) -> Check:
        try:
            self.cfg.check_privacy()
        except ValueError as e:
            return Check("Privacy (Ollama host)", FAIL, str(e), "use a local Ollama host or opt in explicitly")
        return Check("Privacy (Ollama host)", OK, "screenshots stay on this machine")

    def check_ollama(self) -> list[Check]:
        rows: list[Check] = []
        host = self.cfg.ollama.host
        remote_ok = self.cfg.privacy.allow_remote_ollama
        models: list[str] | None = None
        if not _is_loopback_host(host) and not remote_ok:
            rows.append(Check("Ollama", FAIL, f"{host} is not local and remote Ollama is not allowed; not contacted",
                              "set ollama.host to http://127.0.0.1:11434"))
        else:
            try:
                models = self.list_models(host, remote_ok)
                rows.append(Check("Ollama", OK, f"reachable at {host} ({len(models)} models)"))
            except Exception as e:
                rows.append(Check("Ollama", FAIL, f"not reachable at {host}: {type(e).__name__}: {e}",
                                  "install Ollama (ollama.com) and run `ollama serve`"))
        if host.rstrip("/") != LOOPBACK_OLLAMA:
            try:
                local = self.list_models(LOOPBACK_OLLAMA, False)
                rows.append(Check("Ollama (loopback)", OK, f"reachable at {LOOPBACK_OLLAMA} ({len(local)} models)"))
                if models is None:
                    models = local if _is_loopback_host(host) else None
            except Exception as e:
                rows.append(Check("Ollama (loopback)", WARN, f"not reachable at {LOOPBACK_OLLAMA}: {type(e).__name__}",
                                  "start Ollama locally with `ollama serve`"))
        wanted = [("vision model", self.cfg.ollama.vision_model)]
        if self.cfg.ollama.planner_model:
            wanted.append(("planner model", self.cfg.ollama.planner_model))
        for label, name in wanted:
            if models is None:
                rows.append(Check(f"Model: {name}", WARN, f"{label}: cannot check (Ollama unreachable)",
                                  f"ollama pull {name}"))
            elif _model_present(name, models):
                rows.append(Check(f"Model: {name}", OK, f"{label} pulled"))
            else:
                rows.append(Check(f"Model: {name}", FAIL, f"{label} not pulled",
                                  model_fix(name, models, "vision" if label == "vision model" else "planner")))
        return rows

    def check_stt(self) -> Check:
        a = self.cfg.audio
        if a.mode == "off":
            return Check("Speech to text", OK, "audio.mode = off (text only)")
        choice = a.stt
        if choice == "fake":
            return Check("Speech to text", WARN, "fake STT configured (tests only)", "set audio.stt = \"auto\"")
        if choice == "whispercpp":
            return Check("Speech to text", OK, f"whisper.cpp server at {a.whispercpp_url} (not probed)")
        if choice == "pocketsphinx":
            ok, err = self._importable("pocketsphinx")
            if ok:
                return Check("Speech to text", WARN, "PocketSphinx (offline, lower accuracy than whisper)",
                             "for better recognition: pip install 'voice-agent[audio]' and audio.stt = \"auto\"")
            return Check("Speech to text", FAIL, f"pocketsphinx: {err}"[:200], "pip install 'voice-agent[pocketsphinx]'")
        candidates = {"faster_whisper": ["faster_whisper"], "mlx_whisper": ["mlx_whisper"]}.get(
            choice, (["mlx_whisper", "faster_whisper"] if self.mac else ["faster_whisper"]))
        errors = []
        for mod in candidates:
            ok, err = self._importable(mod)
            if ok:
                return Check("Speech to text", OK, f"{mod} importable (model {a.stt_model})")
            errors.append(f"{mod}: {err}")
        hint = "pip install mlx-whisper" if self.mac else "pip install 'voice-agent[audio]'"
        if choice == "auto" and self._importable("pocketsphinx")[0]:
            return Check("Speech to text", WARN,
                         "no whisper backend, so auto falls back to PocketSphinx (offline, lower accuracy)",
                         f"{hint} for better recognition")
        return Check("Speech to text", FAIL, "; ".join(errors)[:200], f"{hint} (or type requests instead)")

    def check_tts(self) -> Check:
        a = self.cfg.audio
        choice = a.tts
        if choice == "none":
            return Check("Text to speech", OK, "disabled (replies are shown only)")
        options: list[tuple[str, Callable[[], bool], str]] = [
            ("say", lambda: self.mac and bool(self.which("say")), "built into macOS"),
            ("sapi", lambda: self.platform == "win32" and (self._importable("comtypes")[0] or bool(
                self.which("powershell"))), "built into Windows (pip install 'voice-agent[windows]')"),
            ("piper", self._piper_ready, "pip install 'voice-agent[piper]' and download a voice"),
            ("kokoro", lambda: self._importable("kokoro_onnx")[0], "pip install 'voice-agent[kokoro]'"),
            ("espeak", lambda: bool(self.which("espeak-ng") or self.which("espeak")), "apt install espeak-ng"),
        ]
        if choice != "auto":
            options = [o for o in options if o[0] == choice]
        for name, probe, _ in options:
            if probe():
                return Check("Text to speech", OK, f"{name} available")
        hint = options[0][2] if choice != "auto" and options else (
            "macOS `say` should exist" if self.mac else "pip install 'voice-agent[piper]' or apt install espeak-ng")
        return Check("Text to speech", WARN, f"no {choice if choice != 'auto' else ''} TTS backend found".replace("  ", " "),
                     hint + " (replies will be shown only)")

    def _piper_ready(self) -> bool:
        """Same rule as the runtime: piper counts only with an installed voice file."""
        has = self._importable("piper_tts")[0] or self._importable("piper")[0] or bool(self.which("piper"))
        if not has:
            return False
        try:
            return self.piper_voice(self.cfg.audio.tts_voice) is not None
        except Exception:
            return False

    def check_mic(self) -> Check:
        if self.cfg.audio.mode == "off":
            return Check("Microphone", OK, "audio.mode = off")
        try:
            sd = self.importer("sounddevice")
        except BaseException as e:
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            return Check("Microphone", FAIL, f"sounddevice unavailable: {type(e).__name__}: {e}"[:200],
                         "pip install 'voice-agent[audio]' (Linux also needs libportaudio2)")
        devices = sd.query_devices()
        inputs = [d for d in devices if (d.get("max_input_channels", 0) if isinstance(d, dict)
                                         else getattr(d, "max_input_channels", 0)) > 0]
        if not inputs:
            return Check("Microphone", FAIL, "no input devices found", "plug in a microphone / check OS sound settings")
        name = inputs[0].get("name", "?") if isinstance(inputs[0], dict) else "?"
        return Check("Microphone", OK, f"{len(inputs)} input device(s), e.g. {name}")

    def check_pynput(self) -> Check:
        ok, err = self._importable("pynput.keyboard")
        if ok:
            return Check("Global hotkeys (pynput)", OK, "importable")
        return Check("Global hotkeys (pynput)", WARN, err[:200],
                     "pip install 'voice-agent[desktop]' (Linux needs an X11 session); overlay buttons still work")

    def check_desktop(self) -> list[Check]:
        rows = []
        for mod, label in (("pyautogui", "Input control (pyautogui)"), ("mss", "Screen capture (mss)")):
            ok, err = self._importable(mod)
            rows.append(Check(label, OK, "importable") if ok else
                        Check(label, FAIL, err[:200], "pip install 'voice-agent[desktop]'"))
        if self.platform.startswith("linux") and not (self.env.get("DISPLAY") or self.env.get("WAYLAND_DISPLAY")):
            rows.append(Check("Display", WARN, "no DISPLAY/WAYLAND_DISPLAY: no screen to see or control",
                              "run inside a desktop session"))
        return rows

    @property
    def permission_holder(self) -> str:
        return terminal_app(self.env) or f"the app that launches voice-agent ({sys.executable})"

    def _fix(self, pane: str) -> str:
        return FIX_ACCESS.format(pane=pane, app=self.permission_holder)

    def check_permission_holder(self) -> Check | None:
        if not self.mac:
            return None
        holder = terminal_app(self.env)
        detail = (f"permissions attach to {holder}, the app voice-agent was launched from"
                  if holder else f"permissions attach to the launching app (Python: {sys.executable})")
        return Check("Permissions go to", OK, detail)

    def check_input_monitoring(self) -> Check:
        name = "Input Monitoring permission"
        ok: bool | None = None
        try:
            fn = getattr(self.importer("Quartz"), "CGPreflightListenEventAccess", None)
            if fn is not None:
                ok = bool(fn())
        except BaseException as e:
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
        if ok is None:
            access = self.native.listen_event_access()
            ok = None if access not in (IOHID_GRANTED, IOHID_DENIED) else access == IOHID_GRANTED
        if ok is None:
            return Check(name, WARN, "cannot check here (needed for the push-to-talk and kill hotkeys)",
                         self._fix("Input Monitoring"))
        if ok:
            return Check(name, OK, "granted (hotkeys can see keys)")
        return Check(name, FAIL, "not granted: push-to-talk and the kill hotkey will not work",
                     self._fix("Input Monitoring"))

    def check_mic_permission(self) -> Check | None:
        if not self.mac or self.cfg.audio.mode == "off":
            return None
        name = "Microphone permission"
        try:
            av = self.importer("AVFoundation")
            device = av.AVCaptureDevice
            status = int(device.authorizationStatusForMediaType_(getattr(av, "AVMediaTypeAudio", "soun")))
        except BaseException as e:
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            return Check(name, WARN, "cannot check (pyobjc-framework-AVFoundation missing); a denied mic "
                         "records silence", "pip install 'voice-agent[mac]'")
        label = AV_STATUS.get(status, f"status {status}")
        if status == 3:
            return Check(name, OK, label)
        if status == 0:
            return Check(name, WARN, "not asked yet: macOS asks on first use",
                         "run `voice-agent doctor --fix-permissions` to get the prompt now")
        return Check(name, FAIL, f"{label}: the mic would record silence", self._fix("Microphone"))

    def check_secure_input(self) -> Check | None:
        if not self.mac:
            return None
        on = self.native.secure_input_enabled()
        if on:
            return Check("Secure keyboard entry", WARN, "on right now: global hotkeys can't see any keys",
                         "turn off Terminal/iTerm2 > Secure Keyboard Entry, or close the password prompt")
        return None

    def check_macos_permissions(self) -> list[Check]:
        if not self.mac:
            return [Check("macOS permissions", OK, f"not applicable on {self.platform}")]
        rows = []
        try:
            appsvc = self.importer("ApplicationServices")
            trusted = bool(appsvc.AXIsProcessTrusted())
            rows.append(Check("Accessibility permission", OK if trusted else FAIL,
                              "granted" if trusted else "not granted",
                              "" if trusted else self._fix("Accessibility")))
        except BaseException as e:
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            rows.append(Check("Accessibility permission", WARN, f"cannot check: {type(e).__name__}",
                              "pip install 'voice-agent[mac]'"))
        try:
            quartz = self.importer("Quartz")
            fn = getattr(quartz, "CGPreflightScreenCaptureAccess", None)
            if fn is None:
                rows.append(Check("Screen Recording permission", WARN, "cannot check on this macOS version",
                                  "System Settings > Privacy & Security > Screen Recording"))
            else:
                ok = bool(fn())
                rows.append(Check("Screen Recording permission", OK if ok else FAIL, "granted" if ok else "not granted",
                                  "" if ok else self._fix("Screen & System Audio Recording") + ", then restart it"))
        except BaseException as e:
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            rows.append(Check("Screen Recording permission", WARN, f"cannot check: {type(e).__name__}",
                              "pip install 'voice-agent[mac]'"))
        rows.append(self.check_input_monitoring())
        rows.append(Check("Automation permission", OK,
                          "macOS asks once per target app (Mail, Music...) the first time a script runs: allow it"))
        return rows

    def check_gui(self) -> list[Check]:
        rows = []
        ok, err = self._importable("webview")
        rows.append(Check("Overlay window (pywebview)", OK, "importable") if ok else
                    Check("Overlay window (pywebview)", WARN, "not installed; the overlay opens in the browser",
                          "pip install 'voice-agent[overlay]'"))
        if self.mac:
            ok, err = self._importable("rumps")
            rows.append(Check("Menu bar (rumps)", OK, "importable") if ok else
                        Check("Menu bar (rumps)", WARN, "not installed", "pip install 'voice-agent[mac]'"))
        return rows

    def run(self) -> list[Check]:
        self.rows = []
        self._add("Python", self.check_python)
        self._add("Config", self.check_config)
        self._add("Privacy (Ollama host)", self.check_privacy)
        self._add("Ollama", self.check_ollama)
        self._add("Speech to text", self.check_stt)
        self._add("Text to speech", self.check_tts)
        self._add("Microphone", self.check_mic)
        self._add("Microphone permission", self.check_mic_permission)
        self._add("Global hotkeys (pynput)", self.check_pynput)
        self._add("Desktop control", self.check_desktop)
        self._add("Permissions go to", self.check_permission_holder)
        self._add("macOS permissions", self.check_macos_permissions)
        self._add("Secure keyboard entry", self.check_secure_input)
        self._add("GUI", self.check_gui)
        self._add("Windows", self.check_windows)
        return self.rows

    def check_windows(self) -> list[Check] | None:
        """UI Automation, DPI awareness, microphone privacy, administrator, Ollama on the GPU,
        the speech model's device, WebView2 and ffmpeg (see doctor_win)."""
        if self.platform != "win32":
            return None
        from voice_agent.doctor_win import windows_checks

        return windows_checks(self, self.win_probe)


def _default_piper_voice(voice: str | None) -> Any:
    from voice_agent.audio.tts import find_piper_voice

    return find_piper_voice(voice)


def run_checks(cfg: Config, **kwargs: Any) -> list[Check]:
    return Doctor(cfg, **kwargs).run()


def format_table(rows: list[Check]) -> str:
    w = max([len(r.name) for r in rows] + [5])
    lines = [f"{'CHECK'.ljust(w)}  STATUS  DETAIL"]
    for r in rows:
        lines.append(f"{r.name.ljust(w)}  {r.status.ljust(6)}  {r.detail}")
        if r.fix and r.status != OK:
            lines.append(f"{''.ljust(w)}          fix: {r.fix}")
    fails = sum(r.status == FAIL for r in rows)
    warns = sum(r.status == WARN for r in rows)
    lines.append(f"\n{fails} failing, {warns} warnings, {len(rows) - fails - warns} ok")
    return "\n".join(lines)


def to_json(rows: list[Check]) -> str:
    return json.dumps({"ok": not any(r.status == FAIL for r in rows), "checks": [asdict(r) for r in rows]}, indent=2)


def exit_code(rows: list[Check]) -> int:
    return 1 if any(r.status == FAIL for r in rows) else 0


# ---------------------------------------------------------------------------- errors
class SetupError(RuntimeError):
    """A setup problem the user can fix; ``install_hint`` says how (CLI exit code 3)."""

    def __init__(self, message: str, fix: str = "") -> None:
        super().__init__(message)
        self.install_hint = fix


# ---------------------------------------------------------------------------- --fix-permissions
def _open_url(url: str) -> None:
    import subprocess

    subprocess.run(["open", url], check=False, capture_output=True, timeout=10, stdin=subprocess.DEVNULL)


MIC_PROMPT_WAIT_S = 30.0


def _guarded(fn: Callable[[], Any]) -> Any:
    """fn(), or None when it raises (a missing framework or symbol)."""
    try:
        return fn()
    except BaseException as e:
        if isinstance(e, (KeyboardInterrupt, SystemExit)):
            raise
        return None


def _call(importer: Importer, module: str, fn: str, *args: Any) -> Any:
    """importer(module).fn(*args), or None when the module/function is missing or fails."""
    def go() -> Any:
        f = getattr(importer(module), fn, None)
        return None if f is None else f(*args)
    return _guarded(go)


class _Permissions:
    """Check and request each macOS permission (both return True only when granted)."""

    def __init__(self, importer: Importer, mic_wait_s: float = MIC_PROMPT_WAIT_S) -> None:
        self.importer = importer
        self.mic_wait_s = mic_wait_s

    def _ax(self, prompt: bool) -> bool:
        def go() -> bool:
            appsvc = self.importer("ApplicationServices")
            key = getattr(appsvc, "kAXTrustedCheckOptionPrompt", "AXTrustedCheckOptionPrompt")
            return bool(appsvc.AXIsProcessTrustedWithOptions({key: prompt}))
        return bool(_guarded(go))

    def _mic_status(self) -> int | None:
        def go() -> int:
            av = self.importer("AVFoundation")
            return int(av.AVCaptureDevice.authorizationStatusForMediaType_(getattr(av, "AVMediaTypeAudio", "soun")))
        return _guarded(go)

    def _request_mic(self) -> bool:
        """Ask for the microphone and wait (bounded) for the user's answer: the completion
        handler runs on a background queue, so no run loop is needed."""
        status = self._mic_status()
        if status != 0:
            return status == 3
        answered, result = threading.Event(), []

        def handler(granted: Any) -> None:
            result.append(bool(granted))
            answered.set()

        def go() -> None:
            av = self.importer("AVFoundation")
            av.AVCaptureDevice.requestAccessForMediaType_completionHandler_(
                getattr(av, "AVMediaTypeAudio", "soun"), handler)
        _guarded(go)
        answered.wait(self.mic_wait_s)
        return bool(result and result[0])

    def table(self) -> list[tuple[str, Callable[[], bool], Callable[[], bool]]]:
        """(pane, check, request) in the order they are walked."""
        return [
            ("Accessibility", lambda: self._ax(False), lambda: self._ax(True)),
            ("Screen Recording", lambda: bool(_call(self.importer, "Quartz", "CGPreflightScreenCaptureAccess")),
             lambda: bool(_call(self.importer, "Quartz", "CGRequestScreenCaptureAccess"))),
            ("Input Monitoring", lambda: bool(_call(self.importer, "Quartz", "CGPreflightListenEventAccess")),
             lambda: bool(_call(self.importer, "Quartz", "CGRequestListenEventAccess"))),
            ("Microphone", lambda: self._mic_status() == 3, self._request_mic),
        ]


def fix_permissions(*, platform: str = sys.platform, importer: Importer = importlib.import_module,
                    opener: Callable[[str], Any] = _open_url, env: dict[str, str] | None = None,
                    out: Callable[[str], Any] = print, ask: Callable[[str], str] | None = None,
                    interactive: bool | None = None, mic_wait_s: float = MIC_PROMPT_WAIT_S) -> int:
    """Walk the macOS permissions one at a time: skip granted ones, show the system prompt,
    and when it is still missing open that one System Settings pane and wait for Enter before
    re-checking (System Settings shows one pane at a time, so opening several at once would
    only leave the last). Without a terminal to answer in, only the first missing pane opens.
    Returns 0 when everything is granted, 1 otherwise (3 when not on macOS)."""
    if platform == "win32":
        from voice_agent.doctor_win import fix_permissions_windows

        return fix_permissions_windows(out=out, ask=ask or input,
                                       interactive=sys.stdin.isatty() if interactive is None else interactive,
                                       opener=None if opener is _open_url else opener)
    if platform != "darwin":
        out(f"--fix-permissions is for macOS; nothing to do on {platform}.")
        return 3
    holder = terminal_app(os.environ if env is None else env) or "the app that launches voice-agent"
    interactive = sys.stdin.isatty() if interactive is None else interactive
    ask = ask or input
    out(f"Checking permissions for {holder}.")
    missing: list[str] = []
    for pane, check, request in _Permissions(importer, mic_wait_s).table():
        if check() or request():
            out(f"  {pane}: granted")
            continue
        if missing and not interactive:
            missing.append(pane)
            continue
        out(f"  {pane}: not granted. Opening System Settings > Privacy & Security > {pane}: enable {holder}.")
        _guarded(lambda: opener(SETTINGS_PANES[pane]))
        if interactive:
            _guarded(lambda: ask("    Press Enter when it is enabled..."))
            if check():
                out(f"  {pane}: granted")
                continue
        missing.append(pane)
    if missing:
        out(f"Still missing: {', '.join(missing)}. Quit and reopen {holder} after enabling them, then run "
            "`voice-agent doctor --fix-permissions` again.")
    else:
        out(f"All checkable permissions are granted. Quit and reopen {holder} if you just enabled any.")
    return 1 if missing else 0
