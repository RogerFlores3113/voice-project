"""macOS adapter for the real-run harness: TextEdit, Terminal, Script Editor, AppleScript probes,
``say`` for speech in, Quartz events for real keys, ffmpeg avfoundation for video.

Not runnable in the Linux container this was written in: every call is a documented AppleScript,
Quartz or command-line tool call, and the pure helpers (quoting, key scripts) are unit tested.
The terminal the harness itself runs in is never closed: the adapter only closes the Terminal
window it opened (by window id).

Permissions (System Settings > Privacy & Security, for the app that launches the harness):
Accessibility, Screen Recording, Input Monitoring, Microphone, and Automation for TextEdit,
Terminal, Script Editor and System Events.

Audio: ``device`` needs a loopback input such as BlackHole (the harness plays speech into the
"BlackHole" output and the agent's microphone must be set to the BlackHole input, audio.input_device);
without it ``file`` is used. The speaker monitor needs a second loopback ("BlackHole 16ch") set
as the system output; without it S9 has no capture.
"""
from __future__ import annotations

import contextlib
import os
import platform as pyplatform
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
             "shift_r": 60, "cmd": 55, "cmd_r": 54, "esc": 53, "enter": 36, "f13": 105}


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


def osascript(script: str, timeout: float = 15.0) -> str:
    out = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout, check=False)
    if out.returncode != 0:
        raise RuntimeError(f"osascript failed: {out.stderr.strip()[:300]}")
    return out.stdout.strip()


class MacPlatform:
    name = "macos"

    def __init__(self) -> None:
        self.workdir: Path | None = None
        self._terminal_window: str | None = None
        self._rec: subprocess.Popen | None = None
        self._spk: Any = None
        self._spk_path: Path | None = None
        self._spk_frames: list[Any] = []
        self._opened_other = False

    # ------------------------------------------------------------------ lifecycle
    def setup(self, workdir: Path) -> None:
        if sys.platform != "darwin":
            raise PlatformUnavailable("the macOS adapter only runs on macOS")
        for tool in ("osascript", "say", "afconvert", "screencapture"):
            if shutil.which(tool) is None:
                raise PlatformUnavailable(f"{tool} is missing")
        self.workdir = Path(workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)
        try:
            osascript('tell application "System Events" to get name of first process whose frontmost is true')
        except Exception as e:
            raise PlatformUnavailable(f"AppleScript / Automation is not allowed for this terminal ({e})") from e

    def teardown(self) -> None:
        self.stop_recording()
        self.stop_speaker_capture()
        with contextlib.suppress(Exception):
            self.close_editor()
        with contextlib.suppress(Exception):
            self.close_terminal()
        with contextlib.suppress(Exception):
            self.close_other_app()

    # ------------------------------------------------------------------ editor (TextEdit)
    def open_editor(self, text: str = "") -> None:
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
        return osascript('tell application "System Events" to get name of first process whose frontmost is true')

    def editor_text(self) -> str:
        return osascript('tell application "TextEdit" to get text of front document')

    def editor_app_name(self) -> str:
        return "TextEdit"

    def close_editor(self) -> None:
        osascript('tell application "TextEdit" to close every document saving no')

    def move_editor(self, geometry: tuple[int, int, int, int]) -> None:
        x, y, w, h = geometry
        with contextlib.suppress(Exception):
            osascript(f'tell application "TextEdit" to set bounds of front window to {{{x}, {y}, {x + w}, {y + h}}}')

    def activate(self, key: str) -> None:
        app = {"editor": "TextEdit", "terminal": "Terminal", "other": "Script Editor"}.get(key, key)
        osascript(f'tell application {applescript_string(app)} to activate')

    # ------------------------------------------------------------------ terminal
    def open_terminal(self) -> None:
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
        osascript('tell application "Script Editor"\nactivate\nmake new document\nend tell')
        self._opened_other = True
        time.sleep(0.5)
        return "Script Editor"

    def other_app_text(self) -> str | None:
        if not self._opened_other:
            return None
        try:
            return osascript('tell application "Script Editor" to get text of front document')
        except Exception:
            return None

    def close_other_app(self) -> None:
        if self._opened_other:
            self._opened_other = False
            osascript('tell application "Script Editor" to close front document saving no')

    # ------------------------------------------------------------------ keys, mouse, overlay
    def send_hotkey(self, combo: str) -> None:
        osascript(keystroke_script(combo))

    def _key_event(self, key: str, down: bool) -> None:
        import Quartz  # noqa: PLC0415

        code = KEY_CODES.get(key.strip().strip("<>").lower())
        if code is None:
            raise ValueError(f"no key code for {key!r}")
        ev = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)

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
    def start_recording(self, path: Path) -> None:
        if shutil.which("ffmpeg") is None:
            raise PlatformUnavailable("ffmpeg is not installed (brew install ffmpeg)")
        self._rec = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", "-f", "avfoundation", "-framerate", "10",
                                      "-capture_cursor", "1", "-i", "1:none", "-c:v", "libx264", "-preset",
                                      "ultrafast", "-pix_fmt", "yuv420p", str(path)],
                                     stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.0)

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
        return ["device", "file"] if self._device(MIC_DEVICE, "output") is not None else ["file"]

    def play_to_mic(self, wav: Path) -> None:
        import sounddevice as sd  # noqa: PLC0415

        from voice_agent.audio.capture import read_wav  # noqa: PLC0415

        a, sr = read_wav(wav)
        sd.play(a, sr, device=self._device(MIC_DEVICE, "output"))
        sd.wait()

    def play_to_speakers(self, wav: Path) -> None:
        subprocess.run(["afplay", str(wav)], check=False, timeout=60)

    def start_speaker_capture(self, path: Path) -> bool:
        dev = self._device(SPEAKER_DEVICE, "input")
        if dev is None:
            return False
        import sounddevice as sd  # noqa: PLC0415

        self._spk_frames = []
        self._spk_path = path

        def cb(indata: Any, frames: int, t: Any, status: Any) -> None:
            self._spk_frames.append(indata[:, 0].copy())
        self._spk = sd.InputStream(samplerate=16000, channels=1, dtype="float32", device=dev, callback=cb)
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
        return {"os": f"macOS {pyplatform.mac_ver()[0]}", "machine": pyplatform.machine(),
                "editor": "TextEdit", "terminal": "Terminal", "speech_in": f"say -v {SPEECH_VOICE}",
                "audio_devices": {"mic_loopback": MIC_DEVICE, "speaker_loopback": SPEAKER_DEVICE},
                "sw_vers": run(["sw_vers", "-productVersion"])}
