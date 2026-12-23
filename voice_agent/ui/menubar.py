"""macOS menu bar icon (rumps, optional).

rumps runs an NSApplication loop on the main thread, which pywebview also needs. The runtime
therefore never runs both loops: when the overlay window and the menu bar are both requested
and pywebview is available, the overlay wins and the menu bar is skipped with a log line (the
overlay already has every control: Stop, talk, confirm, quit by closing). When pywebview is
missing, rumps owns the main thread and "Show overlay" opens the page in the browser.
See ``runtime.choose_gui``.
"""
from __future__ import annotations

import logging
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

log = logging.getLogger("voice_agent.ui")

INSTALL_HINT = "pip install 'voice-agent[mac]'"

STATUS_GLYPHS: dict[str, str] = {
    "idle": "◯",
    "listening": "●",
    "transcribing": "◐",
    "thinking": "…",
    "acting": "▶",
    "confirming": "?",
    "speaking": "♪",
}


def glyph_for(state: str | None, hands_free: bool = False) -> str:
    g = STATUS_GLYPHS.get(state or "idle", STATUS_GLYPHS["idle"])
    if hands_free and (state or "idle") == "idle":
        g = "◉"
    return f"VA {g}"


def load_rumps() -> Any | None:
    if sys.platform != "darwin":
        return None
    try:
        import rumps  # type: ignore[import-not-found]
    except Exception:
        return None
    return rumps


def menubar_available() -> bool:
    return load_rumps() is not None


def open_folder(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    cmd = ["open", str(path)] if sys.platform == "darwin" else (
        ["explorer", str(path)] if sys.platform == "win32" else ["xdg-open", str(path)])
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
    except Exception as e:
        log.warning("could not open %s: %s", path, e)


class MenuBarControls:
    """Callbacks the menu bar calls (from the GUI thread; the runtime marshals them)."""

    def __init__(self, *, get_status: Callable[[], tuple[str, bool]], talk: Callable[[], Any],
                 stop: Callable[[], Any], show_overlay: Callable[[], Any],
                 open_config: Callable[[], Any], quit: Callable[[], Any]) -> None:
        self.get_status = get_status
        self.talk = talk
        self.stop = stop
        self.show_overlay = show_overlay
        self.open_config = open_config
        self.quit = quit


def run_menubar(controls: MenuBarControls, rumps: Any = None) -> bool:
    """Run the menu bar app on the main thread (blocks). Returns False if rumps is unavailable."""
    rp = rumps or load_rumps()
    if rp is None:
        log.info("Menu bar disabled: rumps not available (%s, macOS only)", INSTALL_HINT)
        return False

    app = rp.App("voice-agent", title=glyph_for("idle"), quit_button=None)
    talk_item = rp.MenuItem("Talk (hands-free)")

    def _safe(fn: Callable[[], Any]) -> Callable[[Any], None]:
        def cb(_sender: Any) -> None:
            try:
                fn()
            except Exception:
                log.exception("menu action failed")
        return cb

    def _quit(_sender: Any) -> None:
        try:
            controls.quit()
        finally:
            rp.quit_application()

    talk_item.set_callback(_safe(controls.talk))
    app.menu = [
        talk_item,
        rp.MenuItem("Stop agent", callback=_safe(controls.stop)),
        rp.MenuItem("Show overlay", callback=_safe(controls.show_overlay)),
        None,
        rp.MenuItem("Open config folder", callback=_safe(controls.open_config)),
        rp.MenuItem("Quit voice-agent", callback=_quit),
    ]

    def _tick(_timer: Any) -> None:
        try:
            state, hands_free = controls.get_status()
            app.title = glyph_for(state, hands_free)
            talk_item.state = 1 if hands_free else 0
        except Exception:
            pass

    rp.Timer(_tick, 0.5).start()
    log.info("Menu bar icon running")
    app.run()
    return True
