"""macOS adapter for the real-run harness: TextEdit, Terminal, Script Editor, AppleScript and
Accessibility probes, ``say`` for speech in, Quartz events for real keys, ffmpeg avfoundation for
video.

The terminal the harness itself runs in is never closed: the adapter only closes the Terminal
window it opened (by window id).

Permissions (System Settings > Privacy & Security). macOS checks them against the *responsible
process*: the app that launched the harness (Terminal, iTerm, VS Code; on a GitHub-hosted runner
the runner agent ``/opt/hca/hosted-compute-agent``), not python itself. Needed: Accessibility,
Screen Recording, Input Monitoring, Microphone, and Automation (Apple Events) for TextEdit,
Terminal, Script Editor and System Events. ``python -m voice_agent.prove.platform_macos --check``
prints the responsible process and probes each Automation target with a short timeout.

Apple Events are used where they are the only route (Terminal window ids, System Events
keystrokes). The editor and the second app also have a route without them: the document is opened
with ``open -a`` (LaunchServices) and read back through the Accessibility API, used when Automation
for that app is missing but Accessibility is granted. Both probes are independent of the agent.
A missing permission fails the scenarios that need it at once with a message that names it,
instead of hanging on a consent dialog nobody can click.

Audio: ``device`` needs a loopback input such as BlackHole: the harness plays speech into the
"BlackHole 2ch" output and the agent records the "BlackHole 2ch" input (``mic_input_device``).
Without it ``file`` is used. The speaker monitor needs a second loopback ("BlackHole 16ch") set
as the system output; without it S9 has no capture.
"""
from __future__ import annotations

import contextlib
import ctypes
import json
import os
import platform as pyplatform
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from voice_agent.prove.platform import PlatformUnavailable

SPEECH_VOICE = "Samantha"
MIC_DEVICE = "BlackHole 2ch"
SPEAKER_DEVICE = "BlackHole 16ch"
_MODIFIERS = {"ctrl": "control down", "control": "control down", "alt": "option down", "option": "option down",
              "cmd": "command down", "command": "command down", "shift": "shift down"}
#: Virtual key codes for keys sent as raw Quartz events (push-to-talk needs the right-hand ones).
KEY_CODES = {"alt_r": 61, "alt": 58, "alt_l": 58, "ctrl_r": 62, "ctrl": 59, "ctrl_l": 59, "shift": 56,
             "shift_r": 60, "cmd": 55, "cmd_r": 54, "esc": 53, "enter": 36, "f13": 105,
             "control": 59, "option": 58, "command": 55,
             # ANSI letters and digits (kVK_ANSI_*)
             "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12,
             "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23,
             "9": 25, "7": 26, "8": 28, "0": 29, "o": 31, "u": 32, "i": 34, "p": 35, "l": 37, "j": 38, "k": 40,
             "n": 45, "m": 46, "space": 49, "tab": 48}
#: Modifier key -> its CGEventFlags bit (kCGEventFlagMaskControl / Alternate / Command / Shift).
MODIFIER_FLAGS = {"ctrl": 0x40000, "ctrl_l": 0x40000, "ctrl_r": 0x40000, "control": 0x40000,
                  "alt": 0x80000, "alt_l": 0x80000, "alt_r": 0x80000, "option": 0x80000,
                  "cmd": 0x100000, "cmd_r": 0x100000, "command": 0x100000,
                  "shift": 0x20000, "shift_r": 0x20000}

#: Apps the harness sends Apple Events to: name -> bundle id (the TCC indirect object).
AUTOMATION_TARGETS = {"System Events": "com.apple.systemevents", "TextEdit": "com.apple.TextEdit",
                      "Terminal": "com.apple.Terminal", "Script Editor": "com.apple.ScriptEditor2"}
#: A harmless command per app that the app itself must answer (so it needs Automation consent).
_PROBE_COMMAND = {"System Events": "count processes", "TextEdit": "count documents",
                  "Terminal": "count windows", "Script Editor": "count documents"}
#: Seconds to wait for an Apple Event before calling it unanswered. A cold launch of TextEdit on a
#: fresh VM takes a few seconds; a pending consent dialog never answers.
PROBE_TIMEOUT_S = 12.0
#: Per-launch defaults (argument domain, nothing written to the prefs): no window restoration, no
#: Open panel at launch.
_LAUNCH_ARGS = ("-ApplePersistenceIgnoreState", "YES", "-NSShowAppCentricOpenPanelInsteadOfUntitledFile", "NO",
                # The probes compare exact text: no automatic capitalization ("hello world" became
                # "Hello world" in CI run 51479519804), spelling correction or smart substitutions.
                "-NSAutomaticCapitalizationEnabled", "NO", "-NSAutomaticSpellingCorrectionEnabled", "NO",
                "-NSAutomaticPeriodSubstitutionEnabled", "NO", "-NSAutomaticQuoteSubstitutionEnabled", "NO",
                "-NSAutomaticDashSubstitutionEnabled", "NO", "-NSAutomaticTextReplacementEnabled", "NO",
                "-CorrectSpellingAutomatically", "NO", "-SmartQuotes", "NO", "-SmartDashes", "NO",
                "-TextReplacement", "NO", "-SmartSubstitutionsEnabledInRichTextOnly", "YES")
#: Apps whose text the probes read, launched by the adapter with ``_LAUNCH_ARGS``.
TEXT_APPS = ("TextEdit", "Script Editor")


def applescript_string(text: str) -> str:
    """A double-quoted AppleScript string literal."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def keystroke_script(combo: str) -> str:
    """System Events script for a pynput combo like ``<ctrl>+<alt>+<cmd>+k``."""
    parts = [p.strip().strip("<>").lower() for p in combo.split("+") if p.strip()]
    mods = [_MODIFIERS[p] for p in parts if p in _MODIFIERS]
    keys = [p for p in parts if p not in _MODIFIERS]
    key = keys[-1] if keys else ""
    using = f" using {{{', '.join(mods)}}}" if mods else ""
    if len(key) == 1:
        return f'tell application "System Events" to keystroke {applescript_string(key)}{using}'
    code = KEY_CODES.get(key, 53)
    return f'tell application "System Events" to key code {code}{using}'


def _key_name(part: str) -> str:
    return part.strip().strip("<>").lower()


def hotkey_events(combo: str) -> list[tuple[int, bool, int, bool]]:
    """Quartz key events for a pynput combo like ``<ctrl>+<alt>+<cmd>+k``, the way a keyboard
    sends them: (key code, down, flags after the event, is a modifier). Modifiers go down in order,
    the key goes down and up with all their flags, the modifiers come up in reverse order."""
    names = [_key_name(p) for p in combo.split("+") if p.strip()]
    mods = [n for n in names if n in MODIFIER_FLAGS]
    keys = [n for n in names if n not in MODIFIER_FLAGS]
    out: list[tuple[int, bool, int, bool]] = []
    flags = 0
    for m in mods:
        flags |= MODIFIER_FLAGS[m]
        out.append((KEY_CODES[m], True, flags, True))
    for k in keys:
        if k not in KEY_CODES:
            raise ValueError(f"no key code for {k!r}")
        out += [(KEY_CODES[k], True, flags, False), (KEY_CODES[k], False, flags, False)]
    for m in reversed(mods):
        flags &= ~MODIFIER_FLAGS[m]
        out.append((KEY_CODES[m], False, flags, True))
    return out


# ---------------------------------------------------------------------------- permissions
class AutomationError(RuntimeError):
    """An Apple Event was refused (``denied``) or never answered (``no_answer``)."""

    def __init__(self, app: str | None, kind: str, detail: str) -> None:
        self.app, self.kind, self.detail = app, kind, detail
        super().__init__(detail)


def script_target(script: str) -> str | None:
    """The app a script talks to (``tell application "X"``), or None."""
    m = re.search(r'tell application "((?:[^"\\]|\\.)*)"', script)
    return m.group(1) if m else None


def classify_osascript_error(stderr: str) -> str:
    """``denied`` (-1743: Automation not allowed), ``no_answer`` (-1712: Apple Event timed out)
    or ``other``."""
    if "-1743" in stderr or "Not authorized to send Apple events" in stderr:
        return "denied"
    if "-1712" in stderr or "AppleEvent timed out" in stderr:
        return "no_answer"
    return "other"


def responsible_process(pid: int | None = None) -> tuple[int, str] | None:
    """(pid, executable) of the process macOS charges privacy permissions to for ``pid`` (this
    process by default): ``responsibility_get_pid_responsible_for_pid`` from libSystem, the same
    lookup tccd does. None off macOS or when the call is missing."""
    if sys.platform != "darwin":
        return None
    try:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        fn = lib.responsibility_get_pid_responsible_for_pid
        fn.restype, fn.argtypes = ctypes.c_int, [ctypes.c_int]
        rpid = int(fn(os.getpid() if pid is None else pid))
        if rpid <= 0:
            return None
        buf = ctypes.create_string_buffer(4096)
        n = lib.proc_pidpath(rpid, buf, ctypes.c_uint32(4096))
        return rpid, (buf.value[:n].decode("utf-8", "replace") if n > 0 else "?")
    except Exception:
        return None


def automation_help(app: str | None, kind: str, responsible: tuple[int, str] | None = None) -> str:
    """One message that says what is missing and where to grant it."""
    name = app or "the app"
    bundle = AUTOMATION_TARGETS.get(app or "", "the app")
    who = responsible[1] if responsible else "the app that launched voice-agent"
    what = {"denied": "was refused",
            "no_answer": "got no answer in time (a consent dialog nobody can click is probably waiting)"
            }.get(kind, "failed")
    return (f"Automation permission for {name} is missing: an Apple Event to {name} {what}. "
            f"macOS charges it to {who}, which needs Automation (kTCCServiceAppleEvents) for {bundle}. "
            "On your Mac: System Settings > Privacy & Security > Automation. On a hosted CI runner: "
            "scripts/macos_ci_tcc.sh.")


def osascript(script: str, timeout: float = 15.0) -> str:
    try:
        out = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout,
                             check=False)
    except subprocess.TimeoutExpired as e:
        app = script_target(script)
        raise AutomationError(app, "no_answer", automation_help(app, "no_answer", responsible_process())) from e
    if out.returncode != 0:
        err = out.stderr.strip()[:300]
        kind = classify_osascript_error(err)
        if kind != "other":
            app = script_target(script)
            raise AutomationError(app, kind, automation_help(app, kind, responsible_process()) + f" ({err})")
        raise RuntimeError(f"osascript failed: {err}")
    return out.stdout.strip()


def probe_automation(app: str, timeout: float = PROBE_TIMEOUT_S) -> str | None:
    """None when ``app`` answers an Apple Event, else why not (a full sentence)."""
    try:
        osascript(f"tell application {applescript_string(app)} to {_PROBE_COMMAND.get(app, 'count windows')}",
                  timeout=timeout)
        return None
    except AutomationError as e:
        return str(e)
    except Exception as e:  # noqa: BLE001 - app missing, osascript missing
        return f"Apple Events to {app} failed: {e}"


def app_running(app: str) -> bool:
    try:
        return subprocess.run(["pgrep", "-x", app], capture_output=True, timeout=10).returncode == 0
    except Exception:
        return False


def launch_with_args(app: str, wait_s: float = 15.0) -> str | None:
    """Start ``app`` in the background with ``_LAUNCH_ARGS`` (per-launch defaults: no automatic
    capitalization, correction or substitution, no Open panel) unless it already runs. Returns a
    note when it was already running (its own settings then apply), else None."""
    if app_running(app):
        return (f"{app} was already running, so its own text settings apply (automatic capitalization "
                "or correction can change typed text); quit it before a run for exact text probes.")
    subprocess.run(["open", "-g", "-a", app, "--args", *_LAUNCH_ARGS], check=False, timeout=30, capture_output=True)
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline and not app_running(app):
        time.sleep(0.25)
    return None


def accessibility_trusted() -> bool:
    try:
        import ApplicationServices as AS  # noqa: PLC0415

        return bool(AS.AXIsProcessTrusted())
    except Exception:
        return False


# ---------------------------------------------------------------------------- AX probe
def find_text_area(root: Any, children: Any, role: Any, max_nodes: int = 400) -> Any:
    """First node whose role is AXTextArea, breadth first. ``children(node)`` and ``role(node)``
    read the tree (pure: unit tested with dicts)."""
    queue, seen = [root], 0
    while queue and seen < max_nodes:
        node = queue.pop(0)
        seen += 1
        if role(node) == "AXTextArea":
            return node
        queue.extend(children(node) or [])
    return None


class AxDocs:
    """Open a document with LaunchServices and read it through the Accessibility API, for apps
    the harness may not send Apple Events to. Independent of the agent (its own AX calls)."""

    def __init__(self, app: str, bundle_id: str) -> None:
        self.app, self.bundle_id = app, bundle_id
        self.title: str | None = None

    @staticmethod
    def _AS() -> Any:
        import ApplicationServices as AS  # noqa: PLC0415

        return AS

    def _get(self, el: Any, attr: str) -> Any:
        try:
            err, val = self._AS().AXUIElementCopyAttributeValue(el, attr, None)
        except Exception:
            return None
        return val if err == 0 else None

    def pid(self) -> int | None:
        try:
            from AppKit import NSRunningApplication  # noqa: PLC0415

            apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_(self.bundle_id)
            return int(apps[0].processIdentifier()) if apps and len(apps) else None
        except Exception:
            return None

    def windows(self) -> list[Any]:
        pid = self.pid()
        if pid is None:
            return []
        app_el = self._AS().AXUIElementCreateApplication(pid)
        return list(self._get(app_el, "AXWindows") or [])

    def window(self) -> Any:
        """Our document's window (matched by title), else None."""
        if not self.title:
            return None
        for w in self.windows():
            if str(self._get(w, "AXTitle") or "").startswith(self.title):
                return w
        return None

    def open(self, path: Path) -> None:
        self.title = path.stem
        subprocess.run(["open", "-a", self.app, str(path), "--args", *_LAUNCH_ARGS],
                       check=True, timeout=30, capture_output=True)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if self.window() is not None:
                return
            time.sleep(0.25)
        raise PlatformUnavailable(f"{self.app} did not show {path.name} (Accessibility: "
                                  f"{'granted' if accessibility_trusted() else 'missing'})")

    def text(self) -> str:
        w = self.window()
        if w is None:
            raise RuntimeError(f"no {self.app} window titled {self.title!r}")
        area = find_text_area(w, lambda n: list(self._get(n, "AXChildren") or []),
                              lambda n: str(self._get(n, "AXRole") or ""))
        if area is None:
            raise RuntimeError(f"no text area in the {self.app} window")
        return str(self._get(area, "AXValue") or "")

    def set_frame(self, geometry: tuple[int, int, int, int]) -> None:
        AS = self._AS()
        w = self.window()
        if w is None:
            return
        x, y, wd, ht = geometry
        with contextlib.suppress(Exception):
            AS.AXUIElementSetAttributeValue(w, "AXPosition", AS.AXValueCreate(AS.kAXValueCGPointType, (x, y)))
            AS.AXUIElementSetAttributeValue(w, "AXSize", AS.AXValueCreate(AS.kAXValueCGSizeType, (wd, ht)))

    def close(self) -> None:
        """Press our window's close button (a document opened from a file autosaves: no sheet)."""
        w = self.window()
        self.title = None
        if w is None:
            return
        btn = self._get(w, "AXCloseButton")
        if btn is not None:
            with contextlib.suppress(Exception):
                self._AS().AXUIElementPerformAction(btn, "AXPress")


# ---------------------------------------------------------------------------- audio rates
def resample(audio: Any, sr_from: int, sr_to: int) -> Any:
    """Mono float32 resampling for the loopbacks (speech band only): averaging for an integer
    down factor, linear interpolation otherwise."""
    import numpy as np  # noqa: PLC0415

    a = np.asarray(audio, dtype=np.float32).reshape(-1)
    if sr_from == sr_to or not len(a):
        return a
    if sr_from > sr_to and sr_from % sr_to == 0:
        k = sr_from // sr_to
        n = len(a) // k
        return a[: n * k].reshape(n, k).mean(axis=1).astype(np.float32)
    n_out = int(round(len(a) * sr_to / sr_from))
    x_new = np.arange(n_out, dtype=np.float64) * (sr_from / sr_to)
    return np.interp(x_new, np.arange(len(a), dtype=np.float64), a).astype(np.float32)


def device_rate(sd: Any, dev: int | None, kind: str = "output") -> int:
    """The device's own sample rate. Streams opened at it make CoreAudio change nothing: a 16 kHz
    output on the BlackHole device the agent was already recording failed with "AUHAL err -10863:
    cannot do in current context" and played nothing (CI run 51479519804)."""
    try:
        return int(round(float(sd.query_devices(dev, kind)["default_samplerate"])))
    except Exception:
        return 48000


class LoopbackPlayer:
    """One output stream into the virtual mic, opened once before the agent opens its microphone
    and kept open (silence between phrases). Opening an output stream on the BlackHole device while
    the agent recorded it made CoreAudio stop the agent's input stream ("AUHAL -10863: cannot do
    in current context"), and every later phrase was silence (CI runs 51479519804, 51503366007)."""

    def __init__(self, sd: Any, device: int, rate: int) -> None:
        import threading  # noqa: PLC0415

        import numpy as np  # noqa: PLC0415

        self._np, self.rate, self.device = np, rate, device
        self._lock = threading.Lock()
        self._buf = np.zeros(0, dtype=np.float32)
        self._pos = 0
        self._done = threading.Event()
        self._done.set()
        self.stream = sd.OutputStream(samplerate=rate, channels=1, dtype="float32", device=device,
                                      callback=self._cb)
        self.stream.start()

    def _cb(self, outdata: Any, frames: int, t: Any, status: Any) -> None:
        with self._lock:
            chunk = self._buf[self._pos:self._pos + frames]
            self._pos += len(chunk)
            finished = self._pos >= len(self._buf)
        outdata.fill(0)
        outdata[: len(chunk), 0] = chunk
        if finished:
            self._done.set()

    @property
    def alive(self) -> bool:
        return bool(getattr(self.stream, "active", True))

    def play(self, samples: Any) -> None:
        """Queue ``samples`` (at ``rate``) and return once the stream has played them."""
        with self._lock:
            self._buf = self._np.asarray(samples, dtype=self._np.float32).reshape(-1)
            self._pos = 0
            self._done.clear()
        if not self._done.wait(len(self._buf) / self.rate + 5.0):
            raise RuntimeError(f"the {MIC_DEVICE} output stream stopped playing")
        time.sleep(0.15)  # the device's own buffer

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.stream.stop()
        with contextlib.suppress(Exception):
            self.stream.close()


# ---------------------------------------------------------------------------- ffmpeg
def avfoundation_screen_index(listing: str) -> str | None:
    """Index of "Capture screen 0" in ``ffmpeg -f avfoundation -list_devices true -i ""`` output.
    It is not always 1: a VM without a camera lists the screen as [0]."""
    m = re.search(r"\[(\d+)\]\s+Capture screen 0\b", listing)
    return m.group(1) if m else None


class MacPlatform:
    name = "macos"

    def __init__(self) -> None:
        self.workdir: Path | None = None
        self._terminal_window: str | None = None
        self._rec: subprocess.Popen | None = None
        self._spk: Any = None
        self._spk_path: Path | None = None
        self._spk_frames: list[Any] = []
        self._spk_rate = 16000
        self._opened_other = False
        #: app -> None (Apple Events work) or the reason they don't; empty until setup()
        self.automation: dict[str, str | None] = {}
        self.responsible: tuple[int, str] | None = None
        self.ax_trusted = False
        self._editor_ax: AxDocs | None = None
        self._other_ax: AxDocs | None = None
        self._doc_n = 0
        self._player: LoopbackPlayer | None = None
        #: what the permission probes found, for the report's run notes
        self.setup_notes: list[str] = []

    # ------------------------------------------------------------------ lifecycle
    def setup(self, workdir: Path) -> None:
        if sys.platform != "darwin":
            raise PlatformUnavailable("the macOS adapter only runs on macOS")
        for tool in ("osascript", "say", "afconvert", "screencapture"):
            if shutil.which(tool) is None:
                raise PlatformUnavailable(f"{tool} is missing")
        self.workdir = Path(workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)
        self._open_player()  # before the agent opens its microphone on the same device
        self.responsible = responsible_process()
        self.ax_trusted = accessibility_trusted()
        print(f"prove (macOS): responsible process {self.responsible}; Accessibility "
              f"{'granted' if self.ax_trusted else 'NOT granted'}", file=sys.stderr, flush=True)
        for app in TEXT_APPS:
            note = launch_with_args(app)
            if note:
                self.setup_notes.append(note)
        # Probe every Apple Events target once, with a short timeout: a missing permission then
        # fails the scenarios that need it at once (with this reason), not after a 15 s hang each.
        for app in AUTOMATION_TARGETS:
            self.automation[app] = probe_automation(app)
            print(f"prove (macOS): Apple Events to {app}: {self.automation[app] or 'ok'}", file=sys.stderr, flush=True)
        who = self.responsible[1] if self.responsible else "unknown"
        missing = [app for app, why in self.automation.items() if why]
        self.setup_notes.append(
            f"macOS permissions: responsible process {who}; Accessibility "
            f"{'granted' if self.ax_trusted else 'not granted'}; Apple Events "
            + (f"missing for {', '.join(missing)}" if missing else "allowed for every target app") + ".")
        for app in ("TextEdit", "Script Editor"):
            if app in missing and self.ax_trusted:
                self.setup_notes.append(f"{app} was opened with `open -a` and read through the Accessibility API "
                                        "(no Apple Events to it).")

    def _need(self, app: str) -> None:
        """Fail at once, with the reason, when Apple Events to ``app`` are known not to work."""
        why = self.automation.get(app)
        if why:
            raise PlatformUnavailable(why)

    def _route(self, app: str) -> str:
        """"applescript" when Apple Events to ``app`` work, else "ax" when Accessibility is granted."""
        if not self.automation.get(app):
            return "applescript"
        if self.ax_trusted:
            return "ax"
        raise PlatformUnavailable(f"{self.automation[app]} Accessibility is not granted either, so there is no "
                                  "other way to open and read the document.")

    def _new_doc(self, prefix: str, suffix: str, text: str) -> Path:
        assert self.workdir is not None
        self._doc_n += 1
        p = self.workdir / f"{prefix}-{os.getpid()}-{self._doc_n}{suffix}"
        p.write_text(text, encoding="utf-8")
        return p

    def teardown(self) -> None:
        self.stop_recording()
        self.stop_speaker_capture()
        if self._player is not None:
            self._player.close()
            self._player = None
        with contextlib.suppress(Exception):
            self.close_editor()
        with contextlib.suppress(Exception):
            self.close_terminal()
        with contextlib.suppress(Exception):
            self.close_other_app()

    # ------------------------------------------------------------------ editor (TextEdit)
    def open_editor(self, text: str = "") -> None:
        if self._route("TextEdit") == "ax":
            with contextlib.suppress(Exception):
                self.close_editor()
            self._editor_ax = AxDocs("TextEdit", AUTOMATION_TARGETS["TextEdit"])
            self._editor_ax.open(self._new_doc("editor", ".txt", text))
        else:
            osascript('tell application "TextEdit"\nactivate\nclose every document saving no\n'
                      f'make new document with properties {{text:{applescript_string(text)}}}\nend tell')
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with contextlib.suppress(Exception):
                if self.editor_text().rstrip("\n") == text.rstrip("\n") and self._front() == "TextEdit":
                    break
            time.sleep(0.2)
        else:
            raise PlatformUnavailable("TextEdit did not come up with the document")
        self.move_editor((40, 60, 900, 640))
        time.sleep(0.5)

    def _front(self) -> str:
        if not self.automation.get("System Events"):
            with contextlib.suppress(Exception):
                return osascript('tell application "System Events" to get name of first process '
                                 'whose frontmost is true', timeout=PROBE_TIMEOUT_S)
        from AppKit import NSWorkspace  # noqa: PLC0415

        ra = NSWorkspace.sharedWorkspace().frontmostApplication()
        return str(ra.localizedName()) if ra is not None else ""

    def editor_text(self) -> str:
        if self._editor_ax is not None:
            return self._editor_ax.text()
        return osascript('tell application "TextEdit" to get text of front document')

    def editor_app_name(self) -> str:
        return "TextEdit"

    def close_editor(self) -> None:
        if self._editor_ax is not None:
            ax, self._editor_ax = self._editor_ax, None
            ax.close()
            return
        if not self.automation.get("TextEdit"):
            osascript('tell application "TextEdit" to close every document saving no')

    def move_editor(self, geometry: tuple[int, int, int, int]) -> None:
        if self._editor_ax is not None:
            self._editor_ax.set_frame(geometry)
            return
        x, y, w, h = geometry
        with contextlib.suppress(Exception):
            osascript(f'tell application "TextEdit" to set bounds of front window to {{{x}, {y}, {x + w}, {y + h}}}')

    def activate(self, key: str) -> None:
        app = {"editor": "TextEdit", "terminal": "Terminal", "other": "Script Editor"}.get(key, key)
        if self.automation.get(app):
            subprocess.run(["open", "-a", app], check=False, timeout=15, capture_output=True)  # LaunchServices
            return
        osascript(f'tell application {applescript_string(app)} to activate')

    # ------------------------------------------------------------------ terminal
    def open_terminal(self) -> None:
        self._need("Terminal")  # window ids and `do script` exist only through Apple Events
        wid = osascript('tell application "Terminal"\nactivate\nset t to do script ""\n'
                        'delay 0.5\nreturn id of front window\nend tell')
        self._terminal_window = wid
        with contextlib.suppress(Exception):
            osascript(f'tell application "Terminal" to set bounds of (first window whose id is {wid}) '
                      'to {40, 60, 940, 660}')
        time.sleep(0.8)

    def marker_command(self, marker: Path) -> str:
        return f"touch {shlex.quote(str(marker))}"

    def close_terminal(self) -> None:
        wid, self._terminal_window = self._terminal_window, None
        if wid:
            osascript(f'tell application "Terminal" to close (every window whose id is {wid}) saving no')

    # ------------------------------------------------------------------ other app (S7)
    def bring_other_app_to_front(self) -> str:
        if self._route("Script Editor") == "ax":
            self._other_ax = AxDocs("Script Editor", AUTOMATION_TARGETS["Script Editor"])
            self._other_ax.open(self._new_doc("other", ".applescript", ""))
        else:
            osascript('tell application "Script Editor"\nactivate\nmake new document\nend tell')
        self._opened_other = True
        time.sleep(0.5)
        return "Script Editor"

    def other_app_text(self) -> str | None:
        if not self._opened_other:
            return None
        try:
            if self._other_ax is not None:
                return self._other_ax.text()
            return osascript('tell application "Script Editor" to get text of front document')
        except Exception:
            return None

    def close_other_app(self) -> None:
        if self._opened_other:
            self._opened_other = False
            if self._other_ax is not None:
                ax, self._other_ax = self._other_ax, None
                ax.close()
                return
            osascript('tell application "Script Editor" to close front document saving no')

    # ------------------------------------------------------------------ keys, mouse, overlay
    # Real key events, posted at the HID level like a keyboard's, carrying the harness tag in
    # kCGEventSourceUserData. pynput flags every posted event as injected (it has a source pid),
    # and the agent ignores injected keys (its own typing); the tag tells the agent's hotkey
    # listener that these play the user's keyboard (ui/hotkeys.py, HARNESS_TAG), like the
    # dwExtraInfo tag on Windows. Untagged, the kill combo and push-to-talk never fired (CI run
    # 51479519804).
    def _post_key(self, code: int, down: bool, flags: int, modifier: bool) -> None:
        import Quartz  # noqa: PLC0415

        from voice_agent.ui.hotkeys import HARNESS_TAG  # noqa: PLC0415

        ev = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        if modifier:
            Quartz.CGEventSetType(ev, Quartz.kCGEventFlagsChanged)
        Quartz.CGEventSetFlags(ev, flags)
        Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGEventSourceUserData, HARNESS_TAG)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)

    def send_hotkey(self, combo: str) -> None:
        for code, down, flags, modifier in hotkey_events(combo):
            self._post_key(code, down, flags, modifier)
            time.sleep(0.04)

    def _key_event(self, key: str, down: bool) -> None:
        name = _key_name(key)
        code = KEY_CODES.get(name)
        if code is None:
            raise ValueError(f"no key code for {key!r}")
        modifier = name in MODIFIER_FLAGS
        self._post_key(code, down, MODIFIER_FLAGS.get(name, 0) if (modifier and down) else 0, modifier)

    def key_down(self, key: str) -> None:
        self._key_event(key, True)

    def key_up(self, key: str) -> None:
        self._key_event(key, False)

    def click(self, x: int, y: int) -> None:
        import Quartz  # noqa: PLC0415

        for kind in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
            ev = Quartz.CGEventCreateMouseEvent(None, kind, (x, y), Quartz.kCGMouseButtonLeft)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
            time.sleep(0.05)

    def overlay_window_rect(self) -> tuple[int, int, int, int] | None:
        import Quartz  # noqa: PLC0415

        infos = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID)
        for info in infos or []:
            if int(info.get("kCGWindowOwnerPID", -1)) != os.getpid():
                continue
            b = info.get("kCGWindowBounds") or {}
            w, h = int(b.get("Width", 0)), int(b.get("Height", 0))
            if w > 100 and h > 100:
                return int(b.get("X", 0)), int(b.get("Y", 0)), w, h
        return None

    # ------------------------------------------------------------------ recording
    def _screen_device(self) -> str:
        try:
            out = subprocess.run(["ffmpeg", "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
                                 capture_output=True, text=True, timeout=20, check=False)
            idx = avfoundation_screen_index(out.stderr + out.stdout)
        except Exception:
            idx = None
        return idx if idx is not None else "Capture screen 0"

    def start_recording(self, path: Path) -> None:
        if shutil.which("ffmpeg") is None:
            raise PlatformUnavailable("ffmpeg is not installed (brew install ffmpeg)")
        dev = self._screen_device()
        log_path = path.with_name("ffmpeg.log")
        with open(log_path, "wb") as log:
            self._rec = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", "-f", "avfoundation", "-framerate",
                                          "10", "-capture_cursor", "1", "-pixel_format", "uyvy422",
                                          "-i", f"{dev}:none", "-c:v", "libx264", "-preset", "ultrafast",
                                          "-pix_fmt", "yuv420p", str(path)],
                                         stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log)
        time.sleep(2.0)
        if self._rec.poll() is not None:
            code, self._rec = self._rec.returncode, None
            tail = log_path.read_text(errors="replace").strip()[-400:]
            raise RuntimeError(f"ffmpeg (avfoundation screen {dev!r}) exited with {code}: {tail or 'no output'} "
                               "(Screen Recording permission for the responsible process?)")

    def stop_recording(self) -> None:
        rec, self._rec = self._rec, None
        if rec is None or rec.poll() is not None:
            return
        with contextlib.suppress(Exception):
            assert rec.stdin is not None
            rec.stdin.write(b"q")
            rec.stdin.close()
        try:
            rec.wait(15)
        except subprocess.TimeoutExpired:
            rec.kill()

    # ------------------------------------------------------------------ audio
    def synthesize(self, text: str, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        aiff = path.with_suffix(".aiff")
        subprocess.run(["say", "-v", SPEECH_VOICE, "-o", str(aiff), text], check=True, timeout=30)
        subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(aiff), str(path)],
                       check=True, timeout=30)
        with contextlib.suppress(OSError):
            aiff.unlink()
        return path

    def _device(self, name: str, kind: str) -> int | None:
        try:
            import sounddevice as sd  # noqa: PLC0415

            for i, d in enumerate(sd.query_devices()):
                if name.casefold() in str(d["name"]).casefold() and d[f"max_{kind}_channels"] > 0:
                    return i
        except Exception:
            return None
        return None

    def audio_paths(self) -> list[str]:
        ok = self._device(MIC_DEVICE, "output") is not None and self._device(MIC_DEVICE, "input") is not None
        return ["device", "file"] if ok else ["file"]

    def mic_input_device(self) -> str | None:
        """The input the agent must record on the "device" path (``audio.input_device``): the
        recording side of the loopback the harness plays into, by its full name. Without it the
        agent records the default input (on a hosted runner "Apple Virtual Sound Device": pure
        digital silence)."""
        idx = self._device(MIC_DEVICE, "input")
        if idx is None:
            return None
        try:
            import sounddevice as sd  # noqa: PLC0415

            return str(sd.query_devices(idx)["name"])
        except Exception:
            return None

    def play_to_mic(self, wav: Path) -> None:
        from voice_agent.audio.capture import read_wav  # noqa: PLC0415

        a, sr = read_wav(wav)
        if self._player is None or not self._player.alive:
            if self._player is not None:
                self._player.close()
                self._player = None
            self._open_player()
        if self._player is None:
            raise PlatformUnavailable(f"no {MIC_DEVICE} output to play into")
        self._player.play(resample(a, sr, self._player.rate))

    def _open_player(self) -> None:
        dev = self._device(MIC_DEVICE, "output")
        if dev is None:
            return
        try:
            import sounddevice as sd  # noqa: PLC0415

            self._player = LoopbackPlayer(sd, dev, device_rate(sd, dev, "output"))
        except Exception as e:  # noqa: BLE001 - reported when a phrase is played
            print(f"prove (macOS): could not open the {MIC_DEVICE} output: {e}", file=sys.stderr, flush=True)
            self._player = None

    def play_to_speakers(self, wav: Path) -> None:
        subprocess.run(["afplay", str(wav)], check=False, timeout=60)

    def start_speaker_capture(self, path: Path) -> bool:
        dev = self._device(SPEAKER_DEVICE, "input")
        if dev is None:
            return False
        import sounddevice as sd  # noqa: PLC0415

        self._spk_frames = []
        self._spk_path = path
        self._spk_rate = device_rate(sd, dev, "input")

        try:
            chans = max(1, int(sd.query_devices(dev)["max_input_channels"]))
        except Exception:
            chans = 1

        def cb(indata: Any, frames: int, t: Any, status: Any) -> None:
            # macOS routes the system output to whichever loopback channels its speaker setup says
            # (CI: only the third of BlackHole 16ch's, ci-logs/audio-selftest.json in run
            # 51503366007): keep the loudest channel of each block
            idx = int(abs(indata).sum(axis=0).argmax())
            self._spk_frames.append(indata[:, idx].astype("float32"))
        self._spk = sd.InputStream(samplerate=self._spk_rate, channels=chans, dtype="float32", device=dev,
                                   callback=cb)
        self._spk.start()
        return True

    def stop_speaker_capture(self) -> Path | None:
        spk, self._spk = self._spk, None
        if spk is None:
            return None
        spk.stop()
        spk.close()
        import numpy as np  # noqa: PLC0415

        from voice_agent.audio.capture import wav_bytes  # noqa: PLC0415

        audio = np.concatenate(self._spk_frames) if self._spk_frames else np.zeros(0, dtype=np.float32)
        audio = resample(audio, self._spk_rate, 16000)
        assert self._spk_path is not None
        self._spk_path.parent.mkdir(parents=True, exist_ok=True)
        self._spk_path.write_bytes(wav_bytes(audio))
        return self._spk_path

    def env_info(self) -> dict:
        def run(cmd: list[str]) -> str:
            try:
                return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.strip()
            except Exception:
                return ""
        routes = {}
        for app in ("TextEdit", "Script Editor"):
            try:
                routes[app] = self._route(app)
            except PlatformUnavailable:
                routes[app] = "unavailable"
        return {"os": f"macOS {pyplatform.mac_ver()[0]}", "machine": pyplatform.machine(),
                "editor": "TextEdit", "terminal": "Terminal", "speech_in": f"say -v {SPEECH_VOICE}",
                "audio_devices": {"mic_loopback": MIC_DEVICE, "speaker_loopback": SPEAKER_DEVICE,
                                  "agent_input": self.mic_input_device()},
                "responsible_process": list(self.responsible) if self.responsible else None,
                "accessibility_trusted": self.ax_trusted,
                "automation": {app: (why or "ok") for app, why in self.automation.items()},
                "probe_routes": routes,
                "sw_vers": run(["sw_vers", "-productVersion"])}


def check(timeout: float = PROBE_TIMEOUT_S) -> dict[str, Any]:
    """What ``--check`` prints: the responsible process, Accessibility, each Automation target.
    TextEdit and Script Editor are started the way the harness starts them (``launch_with_args``)."""
    for app in TEXT_APPS:
        launch_with_args(app)
    return {"responsible_process": responsible_process(), "accessibility_trusted": accessibility_trusted(),
            "automation": {app: (probe_automation(app, timeout) or "ok") for app in AUTOMATION_TARGETS}}


def audio_selftest(seconds: float = 4.0) -> dict[str, Any]:
    """Diagnostics for the two loopbacks, independent of the agent: ``say`` to the default output
    recorded on the speaker monitor (peak per channel), and speech played into the virtual mic
    recorded on its input."""
    import tempfile  # noqa: PLC0415

    import numpy as np  # noqa: PLC0415
    import sounddevice as sd  # noqa: PLC0415

    plat = MacPlatform()
    plat._open_player()  # like the harness: before anything records the virtual mic
    res: dict[str, Any] = {"default_devices": list(sd.default.device), "devices": [
        f"{i}: {d['name']} in={d['max_input_channels']} out={d['max_output_channels']}"
        for i, d in enumerate(sd.query_devices())]}

    def record(name: str, play: Any) -> dict[str, Any]:
        dev = plat._device(name, "input")
        if dev is None:
            return {"error": f"no input device {name}"}
        ch = int(sd.query_devices(dev)["max_input_channels"])
        rate = device_rate(sd, dev, "input")
        rec = sd.rec(int(seconds * rate), samplerate=rate, channels=ch, dtype="float32", device=dev)
        time.sleep(0.3)
        try:
            play()
        except Exception as e:  # noqa: BLE001
            return {"error": f"playback failed: {e}"}
        sd.wait()
        peaks = np.abs(rec).max(axis=0)
        return {"device": dev, "peak_per_channel": [round(float(p), 4) for p in peaks]}

    def say(*voice: str) -> Any:
        def run() -> None:
            out = subprocess.run(["say", *voice, "audio check"], capture_output=True, text=True, timeout=20)
            if out.returncode:
                raise RuntimeError(out.stderr.strip()[:200] or f"exit {out.returncode}")
        return run

    res[f"say_{SPEECH_VOICE}_on_{SPEAKER_DEVICE}"] = record(SPEAKER_DEVICE, say("-v", SPEECH_VOICE))
    res[f"say_default_voice_on_{SPEAKER_DEVICE}"] = record(SPEAKER_DEVICE, say())
    with tempfile.TemporaryDirectory() as d:
        wav = plat.synthesize("audio check", Path(d) / "check.wav")
        res["afplay_on_" + SPEAKER_DEVICE] = record(
            SPEAKER_DEVICE, lambda: subprocess.run(["afplay", str(wav)], check=True, timeout=20))
        # (sd.rec above is sounddevice's one convenience stream: sd.play would stop it)
        res["play_to_mic_on_" + MIC_DEVICE] = record(MIC_DEVICE, lambda: plat.play_to_mic(wav))
        plat.teardown()
    return res


def main(argv: list[str] | None = None) -> int:
    import argparse  # noqa: PLC0415

    ap = argparse.ArgumentParser(description="macOS privacy check for the prove harness")
    ap.add_argument("--check", action="store_true", help="probe Apple Events and Accessibility, print JSON")
    ap.add_argument("--audio-selftest", action="store_true", help="check both BlackHole loopbacks, print JSON")
    ap.add_argument("--timeout", type=float, default=PROBE_TIMEOUT_S)
    a = ap.parse_args(argv)
    if a.audio_selftest:
        print(json.dumps(audio_selftest(), indent=2))
        return 0
    if not a.check:
        ap.print_help()
        return 2
    res = check(a.timeout)
    print(json.dumps(res, indent=2))
    return 0 if all(v == "ok" for v in res["automation"].values()) and res["accessibility_trusted"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
