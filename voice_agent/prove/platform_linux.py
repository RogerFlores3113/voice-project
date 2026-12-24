"""Linux adapter for the real-run harness: X11 (Xvfb or a real session) + openbox or any EWMH
window manager, AT-SPI, PulseAudio.

* editor: mousepad, started with private XDG dirs and the in-memory GSettings backend so no
  session-restore dialog or saved state from another run shows up;
* terminal: xterm running ``bash --norc``;
* other app (S7): ``voice_agent.prove.other_app``, a GTK text window named ``va-other``;
* probes: AT-SPI through pyatspi directly (not the agent's accessibility code), files on disk;
* keys: ``xdotool key`` (real XTEST events through the X server, like a keyboard);
* speech in: ``espeak-ng -v mb-us2`` (mbrola) resampled to 16 kHz with ffmpeg, played with
  ``paplay`` into the null sink ``va_micfeed`` whose monitor is the default source ``va_mic``;
* speech out capture: ``parec`` on ``va_speaker.monitor`` (the default sink's monitor);
* video: ``ffmpeg -f x11grab`` plus both audio monitors mixed in.
"""
from __future__ import annotations

import contextlib
import json
import os
import platform as pyplatform
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from voice_agent.prove.platform import PlatformUnavailable

EDITOR_GEOMETRY = (20, 40, 1000, 640)
TERMINAL_GEOMETRY = (20, 40, 1000, 600)
OTHER_GEOMETRY = (120, 160, 700, 420)
SPEECH_VOICE = "mb-us2"
SPEECH_WPM = 140
MIC_SINK = "va_micfeed"
SPEAKER_MONITOR = "va_speaker.monitor"
REQUIRED_TOOLS = ("xdotool", "wmctrl", "mousepad", "xterm", "espeak-ng", "ffmpeg", "paplay", "parec", "pactl")


def _argv0(proc: subprocess.Popen) -> str:
    args = proc.args if isinstance(proc.args, list) else [str(proc.args)]
    return " ".join(str(a) for a in args[:3])


def _stderr_tail(proc: subprocess.Popen, limit: int = 600) -> str:
    """The last ``limit`` characters of a spawned helper's stderr log, one line."""
    path = getattr(proc, "va_stderr_path", None)
    if path is None:
        return ""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return " | ".join(line.strip() for line in text.strip().splitlines())[-limit:]


def _run(cmd: list[str], timeout: float = 10.0, **kw: Any) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False, **kw)


def _xdotool_combo(combo: str) -> str:
    """pynput ``<ctrl>+<alt>+k`` -> xdotool ``ctrl+alt+k``."""
    names = {"cmd": "super", "super": "super", "win": "super", "ctrl": "ctrl", "alt": "alt", "shift": "shift",
             "ctrl_l": "Control_L", "ctrl_r": "Control_R", "alt_l": "Alt_L", "alt_r": "Alt_R",
             "shift_l": "Shift_L", "shift_r": "Shift_R", "esc": "Escape", "enter": "Return"}
    parts = []
    for raw in combo.split("+"):
        p = raw.strip().strip("<>").lower()
        if not p:
            continue
        parts.append(names.get(p, p))
    return "+".join(parts)


class LinuxPlatform:
    name = "linux"

    def __init__(self) -> None:
        self.workdir: Path | None = None
        self._procs: dict[str, subprocess.Popen] = {}
        self._rec: subprocess.Popen | None = None
        self._spk: subprocess.Popen | None = None
        self._spk_path: Path | None = None
        self._env: dict[str, str] = dict(os.environ)

    # ------------------------------------------------------------------ lifecycle
    def setup(self, workdir: Path) -> None:
        if not os.environ.get("DISPLAY"):
            raise PlatformUnavailable("DISPLAY is not set: start an X server (Xvfb) and a window manager first")
        missing = [t for t in REQUIRED_TOOLS if shutil.which(t) is None]
        if missing:
            raise PlatformUnavailable("missing tools: " + ", ".join(missing))
        try:
            import pyatspi  # noqa: F401, PLC0415
        except ImportError as e:
            raise PlatformUnavailable(f"pyatspi is not importable ({e}); install python3-pyatspi") from e
        if _run(["wmctrl", "-m"]).returncode != 0:
            raise PlatformUnavailable("no EWMH window manager is running (start openbox)")
        self.workdir = Path(workdir)
        (self.workdir / "home").mkdir(parents=True, exist_ok=True)
        app_env = dict(os.environ)
        base = self.workdir / "home"
        app_env.update({"XDG_CONFIG_HOME": str(base / "config"), "XDG_DATA_HOME": str(base / "data"),
                        "XDG_CACHE_HOME": str(base / "cache"), "GSETTINGS_BACKEND": "memory",
                        "NO_AT_BRIDGE": "0", "GTK_MODULES": os.environ.get("GTK_MODULES", "gail:atk-bridge")})
        self._env = app_env

    def teardown(self) -> None:
        self.stop_recording()
        self.stop_speaker_capture()
        for key in list(self._procs):
            self._kill(key)

    def _spawn(self, key: str, cmd: list[str], cwd: Path | None = None) -> subprocess.Popen:
        self._kill(key)
        # stderr goes to a log next to the evidence so a helper app that dies on start says why
        log_dir = self.workdir if self.workdir is not None else Path(tempfile.gettempdir())
        err_path = log_dir / f"{key}.stderr.log"
        with open(err_path, "wb") as err:
            proc = subprocess.Popen(cmd, env=self._env, cwd=cwd, stdout=subprocess.DEVNULL, stderr=err,
                                    start_new_session=True)
        proc.va_stderr_path = err_path  # type: ignore[attr-defined]
        self._procs[key] = proc
        return proc

    def _kill(self, key: str) -> None:
        proc = self._procs.pop(key, None)
        if proc is None or proc.poll() is not None:
            return
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(3)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(3)

    def pids(self) -> dict[str, int]:
        return {k: p.pid for k, p in self._procs.items() if p.poll() is None}

    # ------------------------------------------------------------------ windows
    def _window_of(self, pid: int, timeout: float = 10.0) -> str:
        """wmctrl window id of the first mapped window of ``pid`` (waits for it).

        Fails at once, with the end of the process's stderr, when the process has exited.
        """
        proc = next((p for p in self._procs.values() if p.pid == pid), None)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if proc is not None and proc.poll() is not None:
                raise PlatformUnavailable(f"pid {pid} ({_argv0(proc)}) exited with code {proc.returncode} before "
                                          f"showing a window: {_stderr_tail(proc) or 'no stderr'}")
            out = _run(["wmctrl", "-lp"]).stdout
            for line in out.splitlines():
                parts = line.split(None, 4)
                if len(parts) >= 3 and parts[2] == str(pid):
                    return parts[0]
            time.sleep(0.1)
        raise PlatformUnavailable(f"no window appeared for pid {pid}")

    def _place(self, wid: str, geometry: tuple[int, int, int, int]) -> None:
        x, y, w, h = geometry
        _run(["wmctrl", "-i", "-r", wid, "-e", f"0,{x},{y},{w},{h}"])

    def _activate(self, wid: str) -> None:
        _run(["wmctrl", "-i", "-a", wid])
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            out = _run(["xdotool", "getactivewindow"]).stdout.strip()
            if out and int(out) == int(wid, 16):
                return
            time.sleep(0.05)

    def move_editor(self, geometry: tuple[int, int, int, int]) -> None:
        proc = self._procs.get("editor")
        if proc is not None:
            wid = self._window_of(proc.pid)
            self._place(wid, geometry)
            time.sleep(0.4)

    def activate(self, key: str) -> None:
        proc = self._procs.get(key)
        if proc is not None:
            self._activate(self._window_of(proc.pid))

    # ------------------------------------------------------------------ AT-SPI probe
    def _text_of(self, key: str, timeout: float = 5.0) -> str | None:
        """The process's editable text, read by ``prove.atspi_probe`` in a separate process."""
        proc = self._procs.get(key)
        if proc is None or proc.poll() is not None:
            return None
        deadline = time.monotonic() + timeout
        while True:
            try:
                out = _run([sys.executable, "-m", "voice_agent.prove.atspi_probe", str(proc.pid)], timeout=15)
                text = json.loads(out.stdout.strip().splitlines()[-1]).get("text") if out.stdout.strip() else None
            except (OSError, subprocess.SubprocessError, ValueError, IndexError):
                text = None
            if text is not None:
                return text
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.2)

    # ------------------------------------------------------------------ editor
    def open_editor(self, text: str = "") -> None:
        assert self.workdir is not None
        args = ["mousepad", "--disable-server"]
        if text:
            doc = self.workdir / "document.txt"
            doc.write_text(text, encoding="utf-8")
            args.append(str(doc))
        proc = self._spawn("editor", args, cwd=self.workdir)
        wid = self._window_of(proc.pid)
        self._place(wid, EDITOR_GEOMETRY)
        self._activate(wid)
        # ready = AT-SPI exposes the document with the expected text
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            got = self._text_of("editor", timeout=0.5)
            if got is not None and got.rstrip("\n") == text.rstrip("\n"):
                break
            time.sleep(0.2)
        else:
            raise PlatformUnavailable("mousepad's document did not show up in AT-SPI (is at-spi2 running?)")
        time.sleep(0.5)

    def editor_text(self) -> str:
        got = self._text_of("editor")
        return got if got is not None else ""

    def editor_app_name(self) -> str:
        return "mousepad"

    def close_editor(self) -> None:
        self._kill("editor")

    # ------------------------------------------------------------------ terminal
    def open_terminal(self) -> None:
        assert self.workdir is not None
        x, y, w, h = TERMINAL_GEOMETRY
        rc = self.workdir / "bashrc"
        rc.write_text("PS1='va$ '\n", encoding="utf-8")
        proc = self._spawn("terminal", ["xterm", "-T", "va-terminal", "-fa", "Monospace", "-fs", "12",
                                        "-e", "bash", "--noprofile", "--rcfile", str(rc), "-i"],
                           cwd=self.workdir)
        wid = self._window_of(proc.pid)
        self._place(wid, (x, y, w, h))
        self._activate(wid)
        time.sleep(0.8)  # bash prompt

    def marker_command(self, marker: Path) -> str:
        # Relative to the terminal's folder when possible: the absolute evidence path holds the
        # run's timestamp (".../20261224-034920-linux-scripted/..."), and some timestamps pass the
        # gate's card-number check, which then asked a second question the scenario did not answer.
        if self.workdir is not None and marker.parent == self.workdir:
            return f"touch {shlex.quote(marker.name)}"
        return f"touch {shlex.quote(str(marker))}"

    def terminal_dir(self) -> Path | None:
        """The terminal's working folder (a command's relative paths land here)."""
        return self.workdir

    def close_terminal(self) -> None:
        self._kill("terminal")

    # ------------------------------------------------------------------ other app (S7)
    def bring_other_app_to_front(self) -> str:
        proc = self._procs.get("other")
        if proc is None or proc.poll() is not None:
            geo = ",".join(str(v) for v in OTHER_GEOMETRY)
            proc = self._spawn("other", [sys.executable, "-m", "voice_agent.prove.other_app",
                                         "--title", "Other app", "--geometry", geo])
        wid = self._window_of(proc.pid)
        self._place(wid, OTHER_GEOMETRY)
        self._activate(wid)
        return "va-other"

    def other_app_text(self) -> str | None:
        return self._text_of("other", timeout=2.0)

    def close_other_app(self) -> None:
        self._kill("other")

    # ------------------------------------------------------------------ keys, overlay
    def send_hotkey(self, combo: str) -> None:
        _run(["xdotool", "key", "--clearmodifiers", _xdotool_combo(combo)])

    def key_down(self, key: str) -> None:
        _run(["xdotool", "keydown", _xdotool_combo(key)])

    def key_up(self, key: str) -> None:
        _run(["xdotool", "keyup", _xdotool_combo(key)])

    def overlay_window_rect(self) -> tuple[int, int, int, int] | None:
        """Probe: the window titled "voice-agent overlay" owned by this process, from the X server."""
        out = _run(["wmctrl", "-lpG"]).stdout
        for line in out.splitlines():
            parts = line.split(None, 7)
            if len(parts) >= 8 and parts[2] == str(os.getpid()) and "voice-agent" in parts[7]:
                geo = _run(["xdotool", "getwindowgeometry", "--shell", str(int(parts[0], 16))]).stdout
                vals = dict(kv.split("=", 1) for kv in geo.split() if "=" in kv)
                with contextlib.suppress(KeyError, ValueError):
                    return int(vals["X"]), int(vals["Y"]), int(vals["WIDTH"]), int(vals["HEIGHT"])
                return int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6])
        return None

    def click(self, x: int, y: int) -> None:
        """A real mouse click through the X server (the harness pressing an overlay button)."""
        _run(["xdotool", "mousemove", str(int(x)), str(int(y)), "click", "1"])

    # ------------------------------------------------------------------ recording
    def start_recording(self, path: Path) -> None:
        size = _run(["xdpyinfo"]).stdout
        dims = "1440x900"
        for line in size.splitlines():
            if "dimensions:" in line:
                dims = line.split()[1]
                break
        cmd = ["ffmpeg", "-loglevel", "error", "-y",
               "-f", "x11grab", "-framerate", "8", "-video_size", dims, "-i", os.environ.get("DISPLAY", ":0"),
               "-f", "pulse", "-i", SPEAKER_MONITOR, "-f", "pulse", "-i", f"{MIC_SINK}.monitor",
               "-filter_complex", "[1:a][2:a]amix=inputs=2:duration=longest[a]",
               "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "64k", str(path)]
        self._rec = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
        time.sleep(1.0)

    def stop_recording(self) -> None:
        rec, self._rec = self._rec, None
        if rec is None or rec.poll() is not None:
            return
        with contextlib.suppress(Exception):
            assert rec.stdin is not None
            rec.stdin.write(b"q")
            rec.stdin.flush()
            rec.stdin.close()
        try:
            rec.wait(15)
        except subprocess.TimeoutExpired:
            rec.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                rec.wait(5)
            if rec.poll() is None:
                rec.kill()

    # ------------------------------------------------------------------ audio
    def synthesize(self, text: str, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = path.with_suffix(".raw.wav")
        r = _run(["espeak-ng", "-v", SPEECH_VOICE, "-s", str(SPEECH_WPM), "-w", str(raw), text], timeout=30)
        if r.returncode != 0:  # mbrola voice missing: plain espeak (worse recognition)
            _run(["espeak-ng", "-s", str(SPEECH_WPM), "-w", str(raw), text], timeout=30)
        _run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(raw), "-af", "adelay=300:all=1,apad=pad_dur=0.4",
              "-ar", "16000", "-ac", "1", str(path)], timeout=30)
        with contextlib.suppress(OSError):
            raw.unlink()
        if not path.exists():
            raise PlatformUnavailable(f"could not synthesize speech for {text!r}")
        return path

    def audio_paths(self) -> list[str]:
        sinks = _run(["pactl", "list", "short", "sinks"]).stdout
        return ["device", "file"] if MIC_SINK in sinks else ["file"]

    def play_to_mic(self, wav: Path) -> None:
        _run(["paplay", "-d", MIC_SINK, str(wav)], timeout=60)

    def start_speaker_capture(self, path: Path) -> bool:
        self.stop_speaker_capture()
        if SPEAKER_MONITOR.split(".")[0] not in _run(["pactl", "list", "short", "sinks"]).stdout:
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        self._spk_path = path
        self._spk = subprocess.Popen(["parec", "-d", SPEAKER_MONITOR, "--file-format=wav", "--rate=16000",
                                      "--channels=1", "--format=s16le", str(path)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        # parec needs a moment to connect: only return once samples are being written, or the
        # start of the agent's reply is missing from the capture
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            with contextlib.suppress(OSError):
                if path.stat().st_size > 44 + 3200:  # header + 0.1 s of audio
                    return True
            time.sleep(0.05)
        return self._spk.poll() is None

    def stop_speaker_capture(self) -> Path | None:
        spk, self._spk = self._spk, None
        if spk is None:
            return None
        time.sleep(0.3)
        spk.send_signal(signal.SIGINT)
        try:
            spk.wait(5)
        except subprocess.TimeoutExpired:
            spk.kill()
            spk.wait(3)
        path = self._spk_path
        return path if path is not None and path.exists() and path.stat().st_size > 44 else None

    # ------------------------------------------------------------------ env
    def env_info(self) -> dict:
        def first_line(cmd: list[str]) -> str:
            try:
                out = _run(cmd)
            except (OSError, subprocess.SubprocessError):
                return ""
            text = (out.stdout or out.stderr or "").strip()
            return text.splitlines()[0] if text else ""

        info: dict[str, Any] = {
            "os": f"{pyplatform.system()} {pyplatform.release()}",
            "distro": _os_release(),
            "display": os.environ.get("DISPLAY"),
            "window_manager": first_line(["wmctrl", "-m"]).replace("Name: ", ""),
            "screen": next((ln.split()[1] for ln in _run(["xdpyinfo"]).stdout.splitlines() if "dimensions:" in ln), ""),
            "editor": first_line(["mousepad", "--version"]),
            "terminal": first_line(["xterm", "-version"]),
            "speech_in": f"espeak-ng -v {SPEECH_VOICE} -s {SPEECH_WPM} ({first_line(['espeak-ng', '--version'])})",
            "pulseaudio": first_line(["pactl", "--version"]),
            "audio_devices": {"mic_sink": MIC_SINK, "mic_source": "va_mic (= va_micfeed.monitor)",
                              "speaker_monitor": SPEAKER_MONITOR},
            "ffmpeg": first_line(["ffmpeg", "-version"]),
        }
        return info


def _os_release() -> str:
    with contextlib.suppress(OSError):
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                return json.loads(line.split("=", 1)[1]) if line.split("=", 1)[1].startswith('"') else line.split("=", 1)[1]
    return ""
