"""Windows adapter for the real-run harness (docs/PROVING.md, "Platform adapter").

* editor: Notepad, opened on a fresh file per scenario (``docs/va-editor-N.txt``) so it is found
  by its title. Classic Notepad (Windows 10, Server 2022 runners) and the tabbed Windows 11
  Notepad both work: Windows 11 may open the file as a tab in an existing window; the title
  then shows our tab, and closing uses ctrl+W (close tab) instead of WM_CLOSE.
* probe: classic Notepad's ``Edit`` child through ``WM_GETTEXT``; otherwise UI Automation
  (Value pattern, then Text pattern) on the largest Document/Edit control, through a fresh
  IUIAutomation (not the agent's accessibility code).
* terminal: Windows PowerShell in a classic console (``conhost.exe powershell.exe``, so Windows
  Terminal, when it is the default terminal, does not take it over), titled ``va-terminal`` and
  started in the marker folder; the marker command is ``New-Item -ItemType File '<name>'``. It is
  started with no inherited standard handles (see ``_spawn_console``); if that window does not
  come up, PowerShell is started in a new console of the default terminal instead, and the report
  notes say why.
* other app (S7): ``voice_agent.prove.other_app_tk`` under pythonw (its text is written to a file
  on every change); Explorer on the work folder when Tk is missing.
* keys: ``SendInput`` with dwExtraInfo = ``ui.hotkeys.HARNESS_TAG``. Windows marks every
  synthetic event as injected and the agent ignores injected keys (its own pyautogui presses);
  the tag is how the hotkey listener tells the harness's "keyboard" from the agent's.
* speech in: System.Speech (SAPI) straight to a 16 kHz mono WAV, padded with silence.
* audio path "device" only with a virtual cable: VB-Audio Virtual Cable (play into "CABLE
  Input", the agent records "CABLE Output": ``mic_input_device()`` names it for
  ``audio.input_device``), or "Stereo Mix" (play to the speakers, record Stereo Mix). Else "file".
* speech out capture: "Stereo Mix" through sounddevice, else WASAPI loopback of the default
  speakers through the ``soundcard`` package when installed.
* video: ``ffmpeg -f gdigrab``. The overlay is excluded from captures
  (``WDA_EXCLUDEFROMCAPTURE``), so it is not in the video either; its window is probed directly.

Everything that touches the OS goes through injectable callables (``api`` = the Win32 layer of
``screen.windows``, ``run`` / ``popen``, ``sd``, ``uia``), so the logic is unit tested on Linux.
"""
from __future__ import annotations

import contextlib
import os
import platform as pyplatform
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from voice_agent.prove.platform import PlatformUnavailable

EDITOR_GEOMETRY = (20, 40, 1000, 640)
TERMINAL_GEOMETRY = (20, 40, 1000, 600)
OTHER_GEOMETRY = (120, 160, 700, 420)
TERMINAL_TITLE = "va-terminal"
OTHER_TITLE = "va-other"
OVERLAY_TITLE = "voice-agent overlay"
DOC_PREFIX = "va-editor-"
SPEECH_RATE_WPM = 160
LEAD_SILENCE_S, TAIL_SILENCE_S = 0.3, 0.4
CREATE_NEW_CONSOLE = 0x00000010
CREATE_NO_WINDOW = 0x08000000
TERMINAL_TIMEOUT_S = 20.0  # a cold Windows PowerShell can take several seconds to run -Command
EXIT_GRACE_S = 3.0
DONT_SAVE = ("don't save", "dont save", "do not save", "nicht speichern", "ne pas enregistrer",
             "no guardar", "non salvare", "niet opslaan", "não salvar")
CABLE_PLAY, CABLE_RECORD = "cable input", "cable output"
STEREO_MIX = "stereo mix"

#: pynput-style key names -> (virtual key, extended).
VK: dict[str, tuple[int, bool]] = {
    "ctrl": (0x11, False), "ctrl_l": (0xA2, False), "ctrl_r": (0xA3, True),
    "alt": (0x12, False), "alt_l": (0xA4, False), "alt_r": (0xA5, True), "alt_gr": (0xA5, True),
    "shift": (0x10, False), "shift_l": (0xA0, False), "shift_r": (0xA1, False),
    "cmd": (0x5B, True), "cmd_l": (0x5B, True), "cmd_r": (0x5C, True), "win": (0x5B, True),
    "super": (0x5B, True),
    "esc": (0x1B, False), "escape": (0x1B, False), "enter": (0x0D, False), "return": (0x0D, False),
    "space": (0x20, False), "tab": (0x09, False), "backspace": (0x08, False), "delete": (0x2E, True),
    "insert": (0x2D, True), "home": (0x24, True), "end": (0x23, True), "page_up": (0x21, True),
    "page_down": (0x22, True), "up": (0x26, True), "down": (0x28, True), "left": (0x25, True),
    "right": (0x27, True), "caps_lock": (0x14, False), "menu": (0x5D, True), "pause": (0x13, False),
    "print_screen": (0x2C, True), "num_lock": (0x90, True),
}


def key_to_vk(name: str) -> tuple[int, bool]:
    """One pynput-style key name ("ctrl_r", "<alt>", "k", "f13") -> (virtual key, extended)."""
    k = name.strip().strip("<>").lower()
    if k in VK:
        return VK[k]
    if len(k) == 1 and ("a" <= k <= "z" or "0" <= k <= "9"):
        return ord(k.upper()), False
    if k.startswith("f") and k[1:].isdigit() and 1 <= int(k[1:]) <= 24:
        return 0x70 + int(k[1:]) - 1, False
    raise ValueError(f"unknown key {name!r}")


def combo_events(combo: str) -> list[tuple[int, bool, bool]]:
    """"<ctrl>+<alt>+k" -> SendInput events (vk, key_up, extended): downs in order, ups reversed."""
    keys = [key_to_vk(p) for p in combo.split("+") if p.strip()]
    if not keys:
        raise ValueError(f"empty hotkey {combo!r}")
    return [(vk, False, ext) for vk, ext in keys] + [(vk, True, ext) for vk, ext in reversed(keys)]


def _console_startupinfo() -> Any:
    """A STARTUPINFO that shows the window and carries no standard handles (None off Windows)."""
    si_cls = getattr(subprocess, "STARTUPINFO", None)
    if si_cls is None:
        return None
    si = si_cls()
    si.dwFlags = getattr(subprocess, "STARTF_USESHOWWINDOW", 1)
    si.wShowWindow = 1  # SW_SHOWNORMAL
    return si


def ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def button_matches(name: str, wanted: tuple[str, ...] = DONT_SAVE) -> bool:
    n = name.replace("&", "").replace("\u2019", "'").strip().casefold()
    return n in wanted


def pick_devices(devices: list[dict[str, Any]], hostapis: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Choose the virtual-mic route from sounddevice's device list.

    Returns {"mode": "cable" | "stereo_mix" | None, "play": index | None, "record_name": str | None,
    "loopback": index | None}. VB-Cable wins (clean, no speaker leak); Stereo Mix plays to the
    default output and records its mix. MME/DirectSound devices are preferred for playback because
    they resample 16 kHz themselves (WASAPI shared mode would need the device's own rate)."""
    names = {i: str(d.get("name", "")) for i, d in enumerate(devices)}
    apis = [str(h.get("name", "")) for h in (hostapis or [])]

    def api_name(d: dict[str, Any]) -> str:
        i = d.get("hostapi", -1)
        return apis[i] if isinstance(i, int) and 0 <= i < len(apis) else ""
    api_of = {i: api_name(d) for i, d in enumerate(devices)}

    def rank(i: int) -> int:
        api = api_of.get(i, "")
        return 0 if "MME" in api else 1 if "DirectSound" in api else 2

    outs = [i for i, d in enumerate(devices) if d.get("max_output_channels", 0) > 0]
    ins = [i for i, d in enumerate(devices) if d.get("max_input_channels", 0) > 0]
    cable_out = sorted((i for i in outs if CABLE_PLAY in names[i].casefold()), key=rank)
    cable_in = sorted((i for i in ins if CABLE_RECORD in names[i].casefold()), key=rank)
    mix = sorted((i for i in ins if STEREO_MIX in names[i].casefold()), key=rank)
    route: dict[str, Any] = {"mode": None, "play": None, "record_name": None, "loopback": mix[0] if mix else None}
    if cable_out and cable_in:
        route.update(mode="cable", play=cable_out[0], record_name=names[cable_in[0]])
    elif mix:
        route.update(mode="stereo_mix", play=None, record_name=names[mix[0]])
    return route


def gdigrab_command(path: Path, audio_device: str | None = None, framerate: int = 8) -> list[str]:
    cmd = ["ffmpeg", "-loglevel", "error", "-y", "-f", "gdigrab", "-framerate", str(framerate),
           "-draw_mouse", "1", "-i", "desktop"]
    if audio_device:
        cmd += ["-f", "dshow", "-i", f"audio={audio_device}"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    if audio_device:
        cmd += ["-c:a", "aac", "-b:a", "64k"]
    return cmd + [str(path)]


def pad_wav(src: Path, dst: Path, lead_s: float = LEAD_SILENCE_S, tail_s: float = TAIL_SILENCE_S,
            sample_rate: int = 16000) -> Path:
    """Resample to 16 kHz mono and add silence before and after (helps VAD and the first word)."""
    import numpy as np  # noqa: PLC0415

    from voice_agent.audio.capture import read_wav, resample, wav_bytes  # noqa: PLC0415

    audio, sr = read_wav(src)
    audio = resample(audio, sr, sample_rate)
    out = np.concatenate([np.zeros(int(lead_s * sample_rate), np.float32), audio,
                          np.zeros(int(tail_s * sample_rate), np.float32)])
    dst.write_bytes(wav_bytes(out, sample_rate))
    return dst


# ---- UI Automation probe (independent of the agent) -------------------------------------------

class UiaProbe:
    """A fresh IUIAutomation per thread: reads a document's text and invokes buttons."""

    TREE_DESCENDANTS = 4
    CONTROL_TYPE = 30003
    NAME = 30005
    DOCUMENT, EDIT, BUTTON = 50030, 50004, 50000
    INVOKE, VALUE, TEXT = 10000, 10002, 10014

    def __init__(self) -> None:
        self._local = threading.local()

    def _client(self) -> tuple[Any, Any]:
        c = getattr(self._local, "c", None)
        if c is None:
            import comtypes  # noqa: PLC0415
            import comtypes.client  # noqa: PLC0415

            with contextlib.suppress(OSError):
                comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
            mod = comtypes.client.GetModule("UIAutomationCore.dll")
            uia = comtypes.client.CreateObject(mod.CUIAutomation, interface=mod.IUIAutomation)
            c = self._local.c = (mod, uia)
        return c

    def document_text(self, hwnd: int) -> str | None:
        mod, uia = self._client()
        root = uia.ElementFromHandle(hwnd)
        cond = uia.CreateOrCondition(uia.CreatePropertyCondition(self.CONTROL_TYPE, self.DOCUMENT),
                                     uia.CreatePropertyCondition(self.CONTROL_TYPE, self.EDIT))
        arr = root.FindAll(self.TREE_DESCENDANTS, cond)
        best, area = None, -1
        for i in range(int(arr.Length) if arr is not None else 0):
            el = arr.GetElement(i)
            r = el.CurrentBoundingRectangle
            a = max(0, r.right - r.left) * max(0, r.bottom - r.top)
            if a > area:
                best, area = el, a
        if best is None:
            return None
        with contextlib.suppress(Exception):
            pat = best.GetCurrentPattern(self.VALUE)
            if pat is not None:
                return str(pat.QueryInterface(mod.IUIAutomationValuePattern).CurrentValue or "")
        with contextlib.suppress(Exception):
            pat = best.GetCurrentPattern(self.TEXT)
            if pat is not None:
                return str(pat.QueryInterface(mod.IUIAutomationTextPattern).DocumentRange.GetText(-1) or "")
        return None

    def invoke_button(self, hwnd: int, wanted: tuple[str, ...] = DONT_SAVE) -> bool:
        mod, uia = self._client()
        root = uia.ElementFromHandle(hwnd)
        arr = root.FindAll(self.TREE_DESCENDANTS, uia.CreatePropertyCondition(self.CONTROL_TYPE, self.BUTTON))
        for i in range(int(arr.Length) if arr is not None else 0):
            el = arr.GetElement(i)
            if button_matches(str(el.CurrentName or ""), wanted):
                pat = el.GetCurrentPattern(self.INVOKE)
                if pat is not None:
                    pat.QueryInterface(mod.IUIAutomationInvokePattern).Invoke()
                    return True
        return False


# ---- the adapter --------------------------------------------------------------------------------

class WindowsPlatform:
    name = "windows"

    def __init__(self, *, api: Any = None, run: Callable[..., Any] | None = None,
                 popen: Callable[..., Any] | None = None, sd: Any = None, uia: Any = None,
                 which: Callable[[str], str | None] = shutil.which,
                 sleep: Callable[[float], Any] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 platform: str = sys.platform, exists: Callable[[str], bool] = os.path.exists) -> None:
        self._api = api
        self._run_fn = run
        self._popen_fn = popen
        self._sd = sd
        self._uia = uia
        self.which = which
        self.sleep = sleep
        self.clock = clock
        self.platform = platform
        self.exists = exists
        self.terminal_launch: str | None = None
        self.terminal_notes: list[str] = []
        self._terminal_window_is_new = False
        self.workdir: Path | None = None
        self.docs: Path | None = None
        self.markers: Path | None = None
        self._procs: dict[str, Any] = {}
        self._hwnds: dict[str, int] = {}
        self._doc_n = 0
        self._doc: Path | None = None
        self._preexisting: set[int] = set()
        self._other_file: Path | None = None
        self._rec: Any = None
        self._spk: Any = None
        self._spk_path: Path | None = None
        self._spk_frames: list[Any] = []
        self._route: dict[str, Any] | None = None
        self.speaker_capture_error: str | None = None

    # ------------------------------------------------------------------ plumbing
    @property
    def api(self) -> Any:
        if self._api is None:
            from voice_agent.screen import windows as winmod  # noqa: PLC0415

            self._api = winmod.get_api()
        return self._api

    @property
    def uia(self) -> Any:
        if self._uia is None:
            self._uia = UiaProbe()
        return self._uia

    def _run(self, cmd: list[str], timeout: float = 15.0, **kw: Any) -> Any:
        if self._run_fn is not None:
            return self._run_fn(cmd, timeout=timeout, **kw)
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False,
                              creationflags=CREATE_NO_WINDOW, **kw)

    def _popen(self, cmd: list[str], **kw: Any) -> Any:
        if self._popen_fn is not None:
            return self._popen_fn(cmd, **kw)
        return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)

    def _sounddevice(self) -> Any:
        if self._sd is None:
            try:
                import sounddevice as sd  # noqa: PLC0415

                self._sd = sd
            except (ImportError, OSError):
                self._sd = False
        return self._sd or None

    @staticmethod
    def _system32() -> str:
        return os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32")

    def _wait(self, pred: Callable[[], Any], timeout: float, step: float = 0.1) -> Any:
        deadline = self.clock() + timeout
        while True:
            try:
                got = pred()
            except Exception:
                got = None
            if got:
                return got
            if self.clock() >= deadline:
                return None
            self.sleep(step)

    def _windows(self, *, title_contains: str | None = None, pid: int | None = None) -> list[int]:
        from voice_agent.screen import windows as winmod  # noqa: PLC0415

        return winmod.windows_of(pid=pid, api=self.api, title_contains=title_contains)

    def _activate_hwnd(self, hwnd: int) -> bool:
        from voice_agent.screen import windows as winmod  # noqa: PLC0415

        return winmod.activate_window(hwnd, self.api, timeout_s=2.0, sleep=self.sleep, clock=self.clock)

    def _kill_tree(self, pid: int) -> None:
        with contextlib.suppress(Exception):
            self._run(["taskkill", "/F", "/T", "/PID", str(int(pid))], timeout=10)

    def _notepad_pids(self) -> set[int]:
        from voice_agent.screen import windows as winmod  # noqa: PLC0415

        out = set()
        for hwnd in self._windows():
            app = winmod.resolve_app(hwnd, self.api)
            if app and app[0].casefold() == "notepad":
                out.add(app[1])
        return out

    # ------------------------------------------------------------------ lifecycle
    def setup(self, workdir: Path) -> None:
        if not self.platform.startswith("win"):
            raise PlatformUnavailable("the Windows adapter only runs on Windows")
        from voice_agent.screen import dpi  # noqa: PLC0415

        dpi.enable_dpi_awareness()
        notepad = os.path.join(self._system32(), "notepad.exe")
        if not os.path.exists(notepad) and not self.which("notepad.exe"):
            raise PlatformUnavailable("Notepad (notepad.exe) is not installed")
        if not self.which("powershell.exe") and not self.which("powershell"):
            raise PlatformUnavailable("Windows PowerShell is not on PATH")
        try:
            import comtypes  # noqa: F401, PLC0415
        except ImportError as e:
            raise PlatformUnavailable(f"comtypes is not importable ({e}): pip install 'voice-agent[windows]'") from e
        self.workdir = Path(workdir)
        self.docs = self.workdir / "docs"
        self.markers = self.workdir / "markers"
        for d in (self.docs, self.markers):
            d.mkdir(parents=True, exist_ok=True)
        self._preexisting = self._notepad_pids()

    def teardown(self) -> None:
        self.stop_recording()
        self.stop_speaker_capture()
        with contextlib.suppress(Exception):
            self.close_editor()
        with contextlib.suppress(Exception):
            self.close_terminal()
        with contextlib.suppress(Exception):
            self.close_other_app()
        for key, proc in list(self._procs.items()):
            with contextlib.suppress(Exception):
                if proc.poll() is None:
                    self._kill_tree(proc.pid)
            self._procs.pop(key, None)

    # ------------------------------------------------------------------ editor
    def _notepad_exe(self) -> str:
        path = os.path.join(self._system32(), "notepad.exe")
        return path if os.path.exists(path) else (self.which("notepad.exe") or "notepad.exe")

    def _edit_child(self, hwnd: int) -> int | None:
        """Classic Notepad's text box (an ``Edit`` child window); None for Windows 11 Notepad."""
        with contextlib.suppress(Exception):
            for child in self.api.child_windows(hwnd):
                if self.api.class_name(child) == "Edit":
                    return child
        return None

    def open_editor(self, text: str = "") -> None:
        assert self.docs is not None, "setup() first"
        self.close_editor()
        self._doc_n += 1
        stem = f"{DOC_PREFIX}{self._doc_n}"
        doc = self.docs / f"{stem}.txt"
        doc.write_text(text, encoding="utf-8")
        self._doc = doc
        self._procs["editor"] = self._popen([self._notepad_exe(), str(doc)])
        hwnd = self._wait(lambda: next(iter(self._windows(title_contains=stem)), None), 15.0)
        if not hwnd:
            raise PlatformUnavailable(f"Notepad did not open {doc.name}")
        self._hwnds["editor"] = hwnd
        with contextlib.suppress(Exception):
            self.api.move(hwnd, *EDITOR_GEOMETRY)
        self._activate_hwnd(hwnd)
        want = normalize_newlines(text).rstrip("\n")

        def ready() -> bool:
            got = self._editor_text_or_none()
            return got is not None and normalize_newlines(got).rstrip("\n") == want
        if self._wait(ready, 10.0) is None:
            raise PlatformUnavailable("Notepad's document could not be read (UI Automation / WM_GETTEXT)")
        self._activate_hwnd(hwnd)
        self.sleep(0.4)

    def _editor_text_or_none(self) -> str | None:
        hwnd = self._hwnds.get("editor")
        if not hwnd:
            return None
        edit = self._edit_child(hwnd)
        if edit:
            return self.api.get_text(edit)
        return self.uia.document_text(hwnd)

    def editor_text(self) -> str:
        try:
            got = self._editor_text_or_none()
        except Exception:
            got = None
        return normalize_newlines(got) if got is not None else ""

    def editor_app_name(self) -> str:
        from voice_agent.screen import windows as winmod  # noqa: PLC0415

        hwnd = self._hwnds.get("editor")
        app = winmod.resolve_app(hwnd, self.api) if hwnd else None
        return app[0] if app else "Notepad"

    def close_editor(self) -> None:
        hwnd = self._hwnds.pop("editor", None)
        proc = self._procs.pop("editor", None)
        if not hwnd or not self.api.is_window(hwnd):
            return
        pid = self.api.window_pid(hwnd)
        classic = self._edit_child(hwnd) is not None
        if classic:
            self.api.post_close(hwnd)
        else:  # Windows 11: close only our tab (the window may hold the user's tabs too)
            self._activate_hwnd(hwnd)
            self.api.send_keys([(0x11, False, False), (0x57, False, False), (0x57, True, False),
                                (0x11, True, False)], extra_info=0)
        stem = self._doc.stem if self._doc else DOC_PREFIX

        def closed() -> bool:
            return not any(stem in self.api.title(h) for h in self._windows(pid=pid))

        if self._wait(closed, 1.0, 0.1):
            return
        for h in self._windows(pid=pid) + [hwnd]:  # the "save changes?" prompt
            with contextlib.suppress(Exception):
                if self.uia.invoke_button(h):
                    break
        if self._wait(closed, 3.0, 0.1):
            return
        if pid not in self._preexisting:
            self._kill_tree(pid)
        elif proc is not None:
            with contextlib.suppress(Exception):
                proc.kill()

    def move_editor(self, geometry: tuple[int, int, int, int]) -> None:
        hwnd = self._hwnds.get("editor")
        if hwnd:
            self.api.move(hwnd, *geometry)
            self.sleep(0.4)

    def activate(self, key: str) -> None:
        hwnd = self._hwnds.get(key)
        if hwnd:
            self._activate_hwnd(hwnd)

    # ------------------------------------------------------------------ terminal
    def _spawn_console(self, cmd: list[str], **kw: Any) -> Any:
        """Start a program that owns a console window. No standard handles are passed down: a
        redirected stdin/stdout reaches conhost and PowerShell otherwise (Python sets
        STARTF_USESTDHANDLES whenever one handle is redirected), and then PowerShell reads its
        commands from the inherited stdin (EOF on a CI runner: it exits at once) or conhost takes
        the handles for a pseudoconsole and shows no window."""
        si = _console_startupinfo()
        if si is not None:
            kw["startupinfo"] = si
        if self._popen_fn is not None:
            return self._popen_fn(cmd, **kw)
        return subprocess.Popen(cmd, close_fds=True, **kw)  # noqa: S603

    def _terminal_launchers(self, ps: list[str]) -> list[tuple[str, list[str], dict[str, Any]]]:
        """(label, command, Popen kwargs) to try in order: a classic console through conhost.exe
        (so Windows Terminal, when it is the default terminal, does not take it over), then
        PowerShell in a new console of the default terminal (conhost or Windows Terminal)."""
        out: list[tuple[str, list[str], dict[str, Any]]] = []
        conhost = os.path.join(self._system32(), "conhost.exe")
        if self.exists(conhost):
            out.append(("conhost", [conhost] + ps, {"cwd": str(self.markers)}))
        out.append(("new console", ps, {"cwd": str(self.markers), "creationflags": CREATE_NEW_CONSOLE}))
        return out

    def _await_terminal(self, proc: Any, ignore: set[int], timeout: float) -> tuple[int | None, str]:
        """Wait for a window titled ``TERMINAL_TITLE`` (PowerShell sets it once it runs our command);
        (hwnd, "") or (None, why)."""
        t0 = self.clock()
        deadline = t0 + timeout
        exited: tuple[int, float] | None = None
        while True:
            for h in self._windows(title_contains=TERMINAL_TITLE):
                if h not in ignore:
                    return h, ""
            code = proc.poll() if proc is not None else None
            if code is not None and exited is None:
                # it may have handed the console to the default terminal: give that a moment
                exited = (code, self.clock() - t0)
                deadline = min(deadline, self.clock() + EXIT_GRACE_S)
            if self.clock() >= deadline and exited is not None:
                return None, f"the process exited with code {exited[0]} after {exited[1]:.1f} s"
            if self.clock() >= deadline:
                titles = []
                with contextlib.suppress(Exception):
                    titles = [self.api.title(h) for h in self._windows(pid=proc.pid)]
                seen = f"; its windows: {titles}" if titles else "; it has no window"
                return None, f"no window titled {TERMINAL_TITLE!r} after {timeout:.0f} s{seen}"
            self.sleep(0.2)

    def open_terminal(self) -> None:
        assert self.markers is not None, "setup() first"
        self.close_terminal()
        script = (f"$Host.UI.RawUI.WindowTitle={ps_quote(TERMINAL_TITLE)}; "
                  f"Set-Location -LiteralPath {ps_quote(str(self.markers))}; "
                  "function prompt { 'va> ' }")
        ps = [self._powershell_exe(), "-NoLogo", "-NoProfile", "-NoExit", "-ExecutionPolicy", "Bypass",
              "-Command", script]
        before = set(self._windows())
        stale = set(self._windows(title_contains=TERMINAL_TITLE))  # a window a killed run left behind
        self.terminal_notes = []
        tried: list[str] = []
        for label, cmd, kw in self._terminal_launchers(ps):
            try:
                proc = self._spawn_console(cmd, **kw)
            except OSError as e:
                tried.append(f"{label}: {e}")
                continue
            hwnd, why = self._await_terminal(proc, stale, TERMINAL_TIMEOUT_S)
            if hwnd:
                self._procs["terminal"] = proc
                self._hwnds["terminal"] = hwnd
                self._terminal_window_is_new = hwnd not in before
                self.terminal_launch = label
                break
            tried.append(f"{label}: {why}")
            if proc.poll() is None:
                self._kill_tree(proc.pid)
        else:
            raise PlatformUnavailable("the PowerShell window did not appear (" + "; ".join(tried) + ")")
        if tried:
            self.terminal_notes = [f"terminal: {t}" for t in tried] + [f"terminal: opened via {label}"]
        with contextlib.suppress(Exception):
            self.api.move(hwnd, *TERMINAL_GEOMETRY)
        self._activate_hwnd(hwnd)
        self.sleep(1.0)  # the prompt

    def _powershell_exe(self) -> str:
        path = os.path.join(self._system32(), "WindowsPowerShell", "v1.0", "powershell.exe")
        return path if self.exists(path) else "powershell.exe"

    def marker_command(self, marker: Path) -> str:
        target = marker.name if self.markers is not None and marker.parent == self.markers else str(marker)
        return f"New-Item -ItemType File {ps_quote(target)}"

    def close_terminal(self) -> None:
        """Kill our PowerShell (and conhost). The window's own process is killed only when it is
        ours: in Windows Terminal it is WindowsTerminal.exe, which may hold other tabs; that tab
        or window is closed with WM_CLOSE instead."""
        hwnd = self._hwnds.pop("terminal", None)
        proc = self._procs.pop("terminal", None)
        if proc is not None:
            self._kill_tree(proc.pid)
        if not hwnd or not self.api.is_window(hwnd):
            return
        pid = self.api.window_pid(hwnd)
        if proc is not None and pid == proc.pid:
            return
        from voice_agent.screen import windows as winmod  # noqa: PLC0415

        app = winmod.resolve_app(hwnd, self.api)
        if app and app[0].casefold() in ("conhost", "powershell", "openconsole"):
            self._kill_tree(pid)
        elif self._wait(lambda: not self.api.is_window(hwnd), 2.0, 0.1) is None \
                and self._terminal_window_is_new:  # never close a terminal window we did not open
            with contextlib.suppress(Exception):
                self.api.post_close(hwnd)

    # ------------------------------------------------------------------ other app (S7)
    def _tk_available(self) -> bool:
        import importlib.util  # noqa: PLC0415

        return importlib.util.find_spec("tkinter") is not None

    def _pythonw(self) -> str:
        exe = Path(sys.executable)
        w = exe.with_name("pythonw.exe")
        return str(w) if w.exists() else str(exe)

    def bring_other_app_to_front(self) -> str:
        from voice_agent.screen import windows as winmod  # noqa: PLC0415

        assert self.workdir is not None, "setup() first"
        hwnd = self._hwnds.get("other")
        if not hwnd or not self.api.is_window(hwnd):
            if self._tk_available():
                self._other_file = self.workdir / "other-app.txt"
                geo = ",".join(str(v) for v in OTHER_GEOMETRY)
                self._procs["other"] = self._popen([self._pythonw(), "-m", "voice_agent.prove.other_app_tk",
                                                    "--file", str(self._other_file), "--title", OTHER_TITLE,
                                                    "--geometry", geo])
                hwnd = self._wait(lambda: next(iter(self._windows(title_contains=OTHER_TITLE)), None), 15.0)
            else:
                self._other_file = None
                self._popen([os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "explorer.exe"),
                             str(self.workdir)])
                hwnd = self._wait(lambda: next(iter(self._windows(title_contains=self.workdir.name)), None), 15.0)
            if not hwnd:
                raise PlatformUnavailable("the other app's window did not appear")
            self._hwnds["other"] = hwnd
        self._activate_hwnd(hwnd)
        app = winmod.resolve_app(hwnd, self.api)
        return app[0] if app else OTHER_TITLE

    def other_app_text(self) -> str | None:
        if self._other_file is None:
            return None
        try:
            return self._other_file.read_text(encoding="utf-8")
        except OSError:
            return None

    def close_other_app(self) -> None:
        hwnd = self._hwnds.pop("other", None)
        proc = self._procs.pop("other", None)
        if proc is not None:
            self._kill_tree(proc.pid)
        elif hwnd and self.api.is_window(hwnd):
            self.api.post_close(hwnd)

    # ------------------------------------------------------------------ keys, mouse, overlay
    def _send(self, events: list[tuple[int, bool, bool]]) -> None:
        from voice_agent.ui.hotkeys import HARNESS_TAG  # noqa: PLC0415

        sent = self.api.send_keys(events, extra_info=HARNESS_TAG)
        if sent != len(events):
            raise PlatformUnavailable(f"SendInput delivered {sent} of {len(events)} key events "
                                      "(an administrator window or the lock screen is in front?)")

    def send_hotkey(self, combo: str) -> None:
        self._send(combo_events(combo))

    def key_down(self, key: str) -> None:
        vk, ext = key_to_vk(key)
        self._send([(vk, False, ext)])

    def key_up(self, key: str) -> None:
        vk, ext = key_to_vk(key)
        self._send([(vk, True, ext)])

    def click(self, x: int, y: int) -> None:
        self.api.click(int(x), int(y))

    def overlay_window_rect(self) -> tuple[int, int, int, int] | None:
        """Probe: the window titled "voice-agent overlay" of this process (physical pixels)."""
        from voice_agent.screen import windows as winmod  # noqa: PLC0415

        hwnd = winmod.find_window(OVERLAY_TITLE, os.getpid(), self.api)
        if not hwnd or not self.api.is_visible(hwnd):
            return None
        r = self.api.rect(hwnd)
        return tuple(int(v) for v in r) if r and r[2] > 0 and r[3] > 0 else None  # type: ignore[return-value]

    # ------------------------------------------------------------------ recording
    def start_recording(self, path: Path) -> None:
        self.stop_recording()
        if not self.which("ffmpeg"):
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        audio = self._audio_route().get("record_name")
        for device in ([audio, None] if audio else [None]):
            rec = self._popen(gdigrab_command(path, device), stdin=subprocess.PIPE)
            self.sleep(1.0)
            if rec.poll() is None:
                self._rec = rec
                return
        self._rec = None

    def stop_recording(self) -> None:
        rec, self._rec = self._rec, None
        if rec is None or rec.poll() is not None:
            return
        with contextlib.suppress(Exception):
            rec.stdin.write(b"q")
            rec.stdin.flush()
            rec.stdin.close()
        try:
            rec.wait(15)
        except subprocess.TimeoutExpired:
            rec.kill()

    # ------------------------------------------------------------------ audio
    def synthesize(self, text: str, path: Path) -> Path:
        from voice_agent.audio.tts import windows_speech_to_wav  # noqa: PLC0415

        path.parent.mkdir(parents=True, exist_ok=True)
        raw = path.with_suffix(".raw.wav")
        try:
            windows_speech_to_wav(text, raw, rate=SPEECH_RATE_WPM,
                                  run=(lambda cmd, **kw: self._run(cmd, **kw)) if self._run_fn else None)
            pad_wav(raw, path)
        except Exception as e:
            raise PlatformUnavailable(f"could not synthesize speech for {text!r}: {e}") from e
        finally:
            with contextlib.suppress(OSError):
                raw.unlink()
        return path

    def _audio_route(self) -> dict[str, Any]:
        if self._route is None:
            sd = self._sounddevice()
            route: dict[str, Any] = {"mode": None, "play": None, "record_name": None, "loopback": None}
            if sd is not None:
                with contextlib.suppress(Exception):
                    route = pick_devices(list(sd.query_devices()), list(sd.query_hostapis()))
            self._route = route
        return self._route

    def audio_paths(self) -> list[str]:
        return ["device", "file"] if self._audio_route().get("mode") else ["file"]

    def mic_input_device(self) -> str | None:
        """The input device the agent must record from on the "device" path (``audio.input_device``):
        "CABLE Output (VB-Audio Virtual Cable)" or the Stereo Mix device; None without one."""
        return self._audio_route().get("record_name")

    def play_to_mic(self, wav: Path) -> None:
        from voice_agent.audio.capture import read_wav  # noqa: PLC0415

        sd = self._sounddevice()
        route = self._audio_route()
        if sd is None or not route.get("mode"):
            raise PlatformUnavailable("no virtual microphone (install VB-Audio Virtual Cable or enable Stereo Mix)")
        audio, sr = read_wav(wav)
        sd.play(audio, sr, device=route.get("play"), blocking=True)

    def start_speaker_capture(self, path: Path) -> bool:
        self.stop_speaker_capture()
        route = self._audio_route()
        sd = self._sounddevice()
        idx = route.get("loopback")
        if sd is None or idx is None or route.get("mode") == "stereo_mix":
            # Stereo Mix is the agent's microphone in that mode, so it can't also be the monitor
            return self._start_soundcard_capture(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._spk_frames = []
        self._spk_path = path

        def callback(indata: Any, frames: int, t: Any, status: Any) -> None:
            self._spk_frames.append(indata.copy())

        try:
            stream = sd.InputStream(device=idx, channels=1, samplerate=16000, dtype="float32", callback=callback)
            stream.start()
        except Exception:
            return self._start_soundcard_capture(path)
        self._spk = ("sd", stream)
        return True

    def _start_soundcard_capture(self, path: Path) -> bool:
        """WASAPI loopback of the default speakers through the optional ``soundcard`` package
        (``pip install 'voice-agent[prove]'``). Every soundcard call runs on the recording thread,
        a fresh thread: soundcard initializes COM itself when it is first imported and treats
        CoInitializeEx's S_FALSE ("this thread already has COM", true of the harness's worker
        threads, which use UI Automation) as an error, "Error 0x100000001" in the first CI run.
        False when nothing can be recorded, with the reason in ``speaker_capture_error``."""
        import importlib.util  # noqa: PLC0415

        if "soundcard" not in sys.modules and importlib.util.find_spec("soundcard") is None:
            self.speaker_capture_error = "the soundcard package is not installed (pip install 'voice-agent[prove]')"
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        self._spk_frames = []
        self._spk_path = path
        stop, ready = threading.Event(), threading.Event()
        state: dict[str, Any] = {}

        def loop() -> None:
            try:
                import soundcard as sc  # noqa: PLC0415  (first import: on this COM-free thread)
            except Exception as e:
                state["error"] = f"the soundcard package is not importable ({e})"
                ready.set()
                return
            try:
                speaker = sc.default_speaker()
                mic = sc.get_microphone(id=str(speaker.name), include_loopback=True)
                with mic.recorder(samplerate=16000, channels=1) as rec:
                    state["device"] = str(speaker.name)
                    ready.set()
                    while not stop.is_set():
                        self._spk_frames.append(rec.record(numframes=1600))
            except Exception as e:  # no speakers, no loopback, a device that went away
                state["error"] = f"{type(e).__name__}: {e}"
            finally:
                ready.set()
        t = threading.Thread(target=loop, name="speaker-capture", daemon=True)
        t.start()
        ready.wait(10)
        if "device" not in state:
            stop.set()
            self.speaker_capture_error = state.get("error") or "the loopback recorder did not start"
            return False
        self.speaker_capture_error = None
        self._spk = ("soundcard", (stop, t))
        return True

    def stop_speaker_capture(self) -> Path | None:
        spk, self._spk = self._spk, None
        if spk is None:
            return None
        kind, handle = spk
        with contextlib.suppress(Exception):
            if kind == "sd":
                handle.stop()
                handle.close()
            else:
                handle[0].set()
                handle[1].join(3)
        path = self._spk_path
        if path is None or not self._spk_frames:
            return None
        import numpy as np  # noqa: PLC0415

        from voice_agent.audio.capture import wav_bytes  # noqa: PLC0415

        audio = np.concatenate([np.asarray(f, dtype=np.float32).reshape(-1) for f in self._spk_frames])
        path.write_bytes(wav_bytes(audio, 16000))
        return path if path.stat().st_size > 44 else None

    # ------------------------------------------------------------------ env
    def env_info(self) -> dict:
        from voice_agent.screen import dpi  # noqa: PLC0415
        from voice_agent.screen import windows as winmod  # noqa: PLC0415

        def first_line(cmd: list[str]) -> str:
            try:
                out = self._run(cmd, timeout=10)
            except Exception:
                return ""
            text = (getattr(out, "stdout", "") or getattr(out, "stderr", "") or "").strip()
            return text.splitlines()[0] if text else ""

        hwnd = self._hwnds.get("editor")
        flavor = None
        if hwnd:
            flavor = "classic" if self._edit_child(hwnd) else "windows11"
        route = self._audio_route()
        devices: list[str] = []
        sd = self._sounddevice()
        if sd is not None:
            with contextlib.suppress(Exception):
                devices = [str(d.get("name")) for d in sd.query_devices()]
        scale = dpi.system_scale()
        return {
            "os": f"{pyplatform.system()} {pyplatform.release()} ({pyplatform.version()})",
            "edition": first_line(["powershell.exe", "-NoProfile", "-Command",
                                   "(Get-CimInstance Win32_OperatingSystem).Caption"]),
            "dpi_awareness": dpi.current_awareness(),
            "display_scale": f"{round(scale * 100)}%",
            "elevated": winmod.self_elevated(),
            "editor": f"Notepad ({flavor or 'not opened yet'})",
            "terminal": f"Windows PowerShell ({self.terminal_launch or 'conhost first, then a new console'})",
            "speech_in": f"System.Speech (SAPI), rate {SPEECH_RATE_WPM} wpm, 16 kHz",
            "audio_route": route.get("mode") or "none (file path only)",
            "mic_input_device": route.get("record_name"),
            "audio_devices": devices,
            "gpu": first_line(["nvidia-smi", "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"]),
            "ffmpeg": first_line(["ffmpeg", "-version"]) if self.which("ffmpeg") else None,
        }


Platform = WindowsPlatform
