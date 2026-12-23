"""The OS adapter contract of the real-run harness (docs/PROVING.md, "Platform adapter").

Scenarios talk to the agent only through the real ``Runtime`` and to the operating system only
through a ``ProvePlatform``: launching the editor and terminal, probing their contents without
the agent (AT-SPI / UI Automation / AppleScript / files), sending real OS key events, recording
the screen, synthesizing speech and playing it into a virtual microphone.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Protocol, runtime_checkable

PLATFORM_NAMES = ("linux", "windows", "macos")


class PlatformUnavailable(RuntimeError):
    """The adapter can't run here (missing tool, no display, wrong OS). A setup problem: exit 3."""


@runtime_checkable
class ProvePlatform(Protocol):
    name: str  # "linux" | "windows" | "macos"

    def setup(self, workdir: Path) -> None:
        """One-time: check tools, create temp dirs. Raises PlatformUnavailable."""

    def teardown(self) -> None:
        """Kill everything this adapter started."""

    def open_editor(self, text: str = "") -> None:
        """Launch the text editor with an empty document (or one holding ``text``), bring it to
        the front and wait until it is ready."""

    def editor_text(self) -> str:
        """Probe: the document's current text, read WITHOUT the agent."""

    def editor_app_name(self) -> str:
        """The editor's name as the agent's frontmost tracker reports it."""

    def close_editor(self) -> None:
        """Close the editor without saving."""

    def open_terminal(self) -> None: ...

    def marker_command(self, marker: Path) -> str:
        """Shell command that creates ``marker`` (touch / New-Item)."""

    def close_terminal(self) -> None: ...

    def bring_other_app_to_front(self) -> str:
        """Open or activate a different app's window; returns its name."""

    def other_app_text(self) -> str | None:
        """Probe: text typed into the other app (None when it can't be read)."""

    def send_hotkey(self, combo: str) -> None:
        """Real OS-level key events for a pynput-style combo like ``<ctrl>+<alt>+k``."""

    def overlay_window_rect(self) -> tuple[int, int, int, int] | None:
        """Probe the real overlay window: (x, y, w, h) in screen points, or None."""

    def start_recording(self, path: Path) -> None: ...

    def stop_recording(self) -> None: ...

    def synthesize(self, text: str, path: Path) -> Path:
        """16 kHz mono WAV of the phrase."""

    def audio_paths(self) -> list[str]:
        """Supported audio paths, of "device" and "file"."""

    def play_to_mic(self, wav: Path) -> None:
        """"device" path: play into the virtual microphone; returns when playback finished."""

    def start_speaker_capture(self, path: Path) -> bool: ...

    def stop_speaker_capture(self) -> Path | None: ...

    def env_info(self) -> dict: ...


def current_platform_name(platform: str = sys.platform) -> str:
    if platform.startswith("linux"):
        return "linux"
    if platform.startswith("win"):
        return "windows"
    if platform == "darwin":
        return "macos"
    raise PlatformUnavailable(f"no prove adapter for platform {platform!r}")


def get_platform(name: str = "auto") -> ProvePlatform:
    """The adapter for ``name`` ("auto" picks this OS)."""
    key = current_platform_name() if name in ("", "auto", None) else name.strip().lower()
    if key == "linux":
        from voice_agent.prove.platform_linux import LinuxPlatform

        return LinuxPlatform()
    if key == "macos":
        from voice_agent.prove.platform_macos import MacPlatform

        return MacPlatform()
    if key == "windows":
        try:
            from voice_agent.prove.platform_windows import WindowsPlatform
        except ImportError as e:
            raise PlatformUnavailable(f"the Windows adapter is not available: {e}") from e
        return WindowsPlatform()
    raise PlatformUnavailable(f"unknown platform {name!r} (use one of {', '.join(PLATFORM_NAMES)} or auto)")
