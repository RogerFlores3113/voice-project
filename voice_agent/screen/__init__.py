"""Screen layer: capture, accessibility snapshot, Observer.

Factories pick the platform backend lazily; no optional dependency (mss, pyautogui,
pyobjc, pyatspi, uiautomation) is imported at module import time.
"""
from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from voice_agent.screen.base import Accessibility, Screen
from voice_agent.screen.null import NullAccessibility

if TYPE_CHECKING:
    from voice_agent.config import Config
    from voice_agent.screen.observer import Observer

log = logging.getLogger("voice_agent.screen")

__all__ = ["Accessibility", "NullAccessibility", "Screen", "make_accessibility", "make_observer",
           "make_screen"]


def make_screen(platform: str = sys.platform) -> Screen:
    from voice_agent.screen.capture import MacScreen, MssScreen

    return MacScreen() if platform == "darwin" else MssScreen()


def make_accessibility(platform: str = sys.platform, *, web_accessibility: bool = True) -> Accessibility:
    """Platform accessibility backend, or NullAccessibility(available=False, reason=...).

    ``web_accessibility`` (macOS) lets the backend switch on Chromium/Electron web content
    accessibility when an app's tree comes back empty (see a11y_mac)."""
    if platform == "darwin":
        from voice_agent.screen import a11y_mac

        try:
            backend = a11y_mac.MacAccessibility(enable_web_accessibility=web_accessibility)
        except ImportError:
            return NullAccessibility(
                "pyobjc is not installed: pip install 'voice-agent[mac]'",
                frontmost_fn=a11y_mac.frontmost_app_workspace,
            )
        except Exception as e:
            return NullAccessibility(f"macOS accessibility failed to start: {e}",
                                     frontmost_fn=a11y_mac.frontmost_app_workspace)
        # Returned even without permission: `available` re-checks AXIsProcessTrusted on every
        # observation, so a grant made while voice-agent runs takes effect without a restart.
        backend.available  # noqa: B018  (sets backend.reason)
        return backend
    if platform.startswith("win"):
        from voice_agent.screen import windows as winmod

        def win_front() -> tuple[str | None, str | None]:  # needs no UI Automation
            info = winmod.frontmost_window()
            return (info.name, info.title or None) if info is not None else (None, None)
        try:
            from voice_agent.screen.a11y_win import WindowsAccessibility

            return WindowsAccessibility()
        except ImportError:
            return NullAccessibility("the UI Automation bindings (comtypes, uiautomation) are not installed: "
                                     "pip install 'voice-agent[windows]'", frontmost_fn=win_front)
        except Exception as e:
            return NullAccessibility(f"Windows UI Automation failed to start: {e}", frontmost_fn=win_front)
    if platform.startswith("linux"):
        try:
            from voice_agent.screen.a11y_linux import LinuxAccessibility

            return LinuxAccessibility()
        except ImportError:
            return NullAccessibility(
                "pyatspi is not installed (install your distro's python3-pyatspi / at-spi2 packages)")
        except Exception as e:
            return NullAccessibility(f"AT-SPI accessibility failed to start: {e}")
    return NullAccessibility(f"no accessibility backend for platform {platform!r}")


def make_observer(cfg: "Config", screen: Screen | None = None, a11y: Accessibility | None = None,
                  bus: Any = None, exclude_rect: Callable[[], Any] | None = None) -> "Observer":
    """Build the Observer. ``exclude_rect()`` returns the overlay frame (x, y, w, h) in screen
    points, or None; it is masked in screenshots and its elements are dropped."""
    from voice_agent.screen.observer import Observer

    if screen is None:
        screen = make_screen()
    if a11y is None:
        if cfg.screen.use_accessibility:
            a11y = make_accessibility(
                web_accessibility=bool(cfg.screen.enable_web_accessibility))
        else:
            a11y = NullAccessibility("accessibility disabled in config (screen.use_accessibility = false)")
    return Observer(screen, a11y, cfg.screen, bus=bus, exclude_rect=exclude_rect)
