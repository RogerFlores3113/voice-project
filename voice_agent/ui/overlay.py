"""Floating always-on-top overlay window (pywebview), with a browser fallback.

pywebview's GUI loop must own the main thread (mandatory on macOS/Cocoa), so
``run_overlay`` blocks the calling thread until the window closes. The runtime runs the asyncio
agent + server in a background thread when the overlay is shown (see ``runtime.Runtime.run``).

On macOS the native window is adjusted once it exists (``configure_native_window``):
* accessory activation policy: no "Python" Dock icon or Cmd+Tab entry;
* visible on every Space and over full-screen apps;
* ``sharingType = none``: the overlay is left out of screen captures, so the agent does not
  see (or click) its own panel. The observer also masks the frame the page reports, as a
  second line of defence (and for platforms without this switch).
Clicking the overlay still makes it the key window; the runtime re-activates the user's app
before acting (DECISIONS D4).

On Windows (``configure_windows_window``) pywebview runs on EdgeChromium (WebView2), and the
native HWND gets ``SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)`` (left out of every screen
capture, ours included), ``WS_EX_TOOLWINDOW`` (no taskbar button, no Alt-Tab entry) and
``HWND_TOPMOST``; its frame comes from ``GetWindowRect`` in physical pixels.

The overlay's frame (masked in screenshots, never clicked) is read from pywebview's own window
geometry when ``run_overlay(on_frame=...)`` is given (``frame_sink(rt)`` builds that callback);
the page's JavaScript report (``window.screenX``...) is then ignored, because inside an embedded
WKWebView those values may be stale.
"""
from __future__ import annotations

import functools
import inspect
import logging
import sys
import threading
import time
import webbrowser
from collections.abc import Callable
from typing import Any

log = logging.getLogger("voice_agent.ui")

WIDTH, HEIGHT = 360, 480
MARGIN_X, MARGIN_Y = 24, 48
INSTALL_HINT = "pip install 'voice-agent[overlay]'"

# AppKit constants (kept here so nothing imports AppKit at module import time).
NS_ACTIVATION_POLICY_ACCESSORY = 1
NS_WINDOW_SHARING_NONE = 0
NS_COLLECTION_CAN_JOIN_ALL_SPACES = 1 << 0
NS_COLLECTION_STATIONARY = 1 << 4
NS_COLLECTION_FULLSCREEN_AUXILIARY = 1 << 8
SHOWN_WAIT_S = 10.0
FRAME_POLL_S = 1.0
Rect = tuple[int, int, int, int]


def load_webview() -> Any | None:
    try:
        import webview  # type: ignore[import-not-found]
    except Exception:
        return None
    return webview


def overlay_available() -> bool:
    return load_webview() is not None


def overlay_url(url: str) -> str:
    """Mark the URL so the page knows it runs in the transparent overlay window."""
    return url + ("&" if "?" in url else "?") + "overlay=1"


def top_right_position(screen_w: int | None, screen_h: int | None,
                       width: int = WIDTH, height: int = HEIGHT) -> tuple[int | None, int | None]:
    if not screen_w:
        return None, None
    x = max(0, int(screen_w) - width - MARGIN_X)
    y = MARGIN_Y if not screen_h or int(screen_h) > height + MARGIN_Y else 0
    return x, y


def open_in_browser(url: str, *, hint: bool = True) -> bool:
    if hint:
        log.warning("pywebview is not installed; opening the overlay in your browser instead. "
                    "For a floating always-on-top window: %s", INSTALL_HINT)
    try:
        return bool(webbrowser.open(url, new=1))
    except Exception as e:  # pragma: no cover - depends on the desktop
        log.warning("could not open a browser (%s). Open this URL yourself: %s", e, url.split("?")[0])
        return False


def _on_main_thread(fn: Callable[[], Any]) -> None:
    """Run ``fn`` on the Cocoa main thread (AppKit objects must only be touched there)."""
    try:
        from PyObjCTools import AppHelper  # noqa: PLC0415

        AppHelper.callAfter(fn)
    except Exception:
        fn()


def _ns_window(native: Any) -> Any:
    """pywebview's ``window.native`` is the NSWindow, or an object holding it as ``.window``."""
    if native is not None and not hasattr(native, "setSharingType_"):
        native = getattr(native, "window", native)
    return native


def apply_mac_window_settings(ns_window: Any, ns_app: Any = None) -> list[str]:
    """Apply the overlay's macOS window settings. Returns the names of the settings applied;
    each one is independent and best effort."""
    applied: list[str] = []
    steps = [
        ("sharing", lambda: ns_window.setSharingType_(NS_WINDOW_SHARING_NONE)),
        ("spaces", lambda: ns_window.setCollectionBehavior_(
            NS_COLLECTION_CAN_JOIN_ALL_SPACES | NS_COLLECTION_STATIONARY | NS_COLLECTION_FULLSCREEN_AUXILIARY)),
    ]
    if ns_app is not None:
        steps.append(("accessory", lambda: ns_app.setActivationPolicy_(NS_ACTIVATION_POLICY_ACCESSORY)))
    for name, step in steps:
        try:
            step()
            applied.append(name)
        except Exception as e:
            log.debug("overlay window setting %s failed: %s", name, e)
    return applied


def window_rect(window: Any) -> Rect | None:
    """pywebview's window geometry (top-left screen points) as (x, y, w, h), or None."""
    try:
        rect = tuple(int(round(float(getattr(window, k)))) for k in ("x", "y", "width", "height"))
    except (AttributeError, TypeError, ValueError):
        return None
    return rect if rect[2] > 0 and rect[3] > 0 else None  # type: ignore[return-value]


def frame_sink(rt: Any) -> Callable[[Rect], None]:
    """Callback for ``run_overlay(on_frame=...)``: stores the native frame on ``rt.overlay_rect``
    and marks it native so the server ignores the page's own (JavaScript) frame reports."""
    def sink(rect: Rect) -> None:
        rt.overlay_frame_native = True
        rt.overlay_rect = rect
    return sink


def watch_frame(window: Any, on_frame: Callable[[Rect], Any], *, stop: threading.Event | None = None,
                interval_s: float = FRAME_POLL_S, sleep: Callable[[float], Any] = time.sleep) -> None:
    """Report the window's frame now and whenever it changes (moves have no event), until
    ``stop`` is set or the window goes away. Runs in a daemon thread."""
    last: Rect | None = None
    while stop is None or not stop.is_set():
        rect = window_rect(window)
        if rect is not None and rect != last:
            last = rect
            try:
                on_frame(rect)
            except Exception as e:
                log.debug("overlay frame callback failed: %s", e)
        sleep(interval_s)


def configure_native_window(window: Any, platform: str = sys.platform,
                            on_frame: Callable[[Rect], Any] | None = None) -> None:
    """Runs in pywebview's start() worker thread once the GUI loop is up: native window
    settings (macOS) and, when ``on_frame`` is given, the frame watcher (any platform)."""
    shown = getattr(getattr(window, "events", None), "shown", None)
    if shown is not None and hasattr(shown, "wait"):
        shown.wait(SHOWN_WAIT_S)
    if platform == "win32":
        configure_windows_window(window, on_frame)
        return
    if on_frame is not None:
        threading.Thread(target=watch_frame, args=(window, on_frame), daemon=True,
                         name="overlay-frame").start()
    if platform != "darwin":
        return

    def apply() -> None:
        try:
            from AppKit import NSApplication  # noqa: PLC0415

            ns_app = NSApplication.sharedApplication()
        except Exception:
            ns_app = None
        applied = apply_mac_window_settings(_ns_window(getattr(window, "native", None)), ns_app)
        log.info("Overlay window settings applied: %s", ", ".join(applied) or "none")

    _on_main_thread(apply)


# ---- Windows ---------------------------------------------------------------------------------------

SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
FIND_WINDOW_WAIT_S = 5.0


class HwndGeometry:
    """``x / y / width / height`` of a native window from GetWindowRect (physical pixels, which is
    the executor's space on a per-monitor DPI aware process), shaped like a pywebview window so
    ``watch_frame`` can poll it."""

    def __init__(self, hwnd: int, api: Any) -> None:
        self.hwnd, self.api = hwnd, api

    def _rect(self) -> tuple[int, int, int, int]:
        r = self.api.rect(self.hwnd) if self.api.is_window(self.hwnd) else None
        if not r:
            raise AttributeError("window gone")
        return r

    x = property(lambda self: self._rect()[0])
    y = property(lambda self: self._rect()[1])
    width = property(lambda self: self._rect()[2])
    height = property(lambda self: self._rect()[3])


def native_hwnd(window: Any) -> int | None:
    """pywebview's WinForms form handle (``window.native.Handle``), when it is reachable."""
    try:
        handle = window.native.Handle
        for attr in ("ToInt64", "ToInt32"):
            fn = getattr(handle, attr, None)
            if fn is not None:
                return int(fn()) or None
        return int(handle) or None
    except Exception:
        return None


def gui_thread_runner(window: Any) -> Callable[[Callable[[], Any]], Any] | None:
    """Run a callable on the overlay's own GUI thread (WinForms ``Control.Invoke`` through
    pythonnet), for Win32 calls that may insist on the window's thread. None when unavailable."""
    form = getattr(window, "native", None)
    if form is None or not hasattr(form, "Invoke"):
        return None
    try:
        from System import Action  # type: ignore[import-not-found]  # noqa: PLC0415
    except Exception:
        return None

    def run(fn: Callable[[], Any]) -> Any:
        box: list[Any] = []
        form.Invoke(Action(lambda: box.append(fn())))
        return box[0] if box else None
    return run


def apply_win_window_settings(hwnd: int, api: Any,
                              on_gui_thread: Callable[[Callable[[], Any]], Any] | None = None) -> list[str]:
    """The overlay's Windows settings, each best effort:

    * ``exclude_from_capture``: SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) (Windows 10 2004+)
      leaves the window out of every capture, including ours (mss, BitBlt) and screen recordings;
      on older Windows WDA_MONITOR makes it black in captures instead (``capture_black``). The
      observer masks the frame either way.
    * ``toolwindow``: WS_EX_TOOLWINDOW instead of WS_EX_APPWINDOW, so it has no taskbar button and
      no Alt-Tab entry (the window is hidden and re-shown without activation for that to apply).
    * ``topmost``: HWND_TOPMOST without activating it.
    """
    from voice_agent.screen import windows as winmod  # noqa: PLC0415

    applied: list[str] = []

    def affinity(value: int) -> bool:
        if api.set_display_affinity(hwnd, value):
            return True
        if on_gui_thread is not None:  # some builds only accept it from the window's own thread
            return bool(on_gui_thread(lambda: api.set_display_affinity(hwnd, value)))
        return False

    try:
        if affinity(winmod.WDA_EXCLUDEFROMCAPTURE):
            applied.append("exclude_from_capture")
        elif affinity(winmod.WDA_MONITOR):
            applied.append("capture_black")
    except Exception as e:
        log.debug("SetWindowDisplayAffinity failed: %s", e)
    try:
        ex = api.ex_style(hwnd)
        want = (ex | winmod.WS_EX_TOOLWINDOW) & ~winmod.WS_EX_APPWINDOW
        if want != ex:
            api.show_window(hwnd, SW_HIDE)
            api.set_ex_style(hwnd, want)
            api.show_window(hwnd, SW_SHOWNOACTIVATE)
        applied.append("toolwindow")
    except Exception as e:
        log.debug("overlay tool-window style failed: %s", e)
    try:
        if api.set_topmost(hwnd):
            applied.append("topmost")
    except Exception as e:
        log.debug("overlay topmost failed: %s", e)
    return applied


def find_overlay_hwnd(title: str, api: Any, pid: int | None = None, *, wait_s: float = FIND_WINDOW_WAIT_S,
                      sleep: Callable[[float], Any] = time.sleep,
                      clock: Callable[[], float] = time.monotonic) -> int | None:
    """Our own top-level window with this title (pywebview creates it asynchronously)."""
    from voice_agent.screen import windows as winmod  # noqa: PLC0415

    import os  # noqa: PLC0415

    deadline = clock() + wait_s
    while True:
        hwnd = winmod.find_window(title, os.getpid() if pid is None else pid, api)
        if hwnd or clock() >= deadline:
            return hwnd
        sleep(0.1)


def configure_windows_window(window: Any, on_frame: Callable[[Rect], Any] | None = None,
                             api: Any = None) -> int | None:
    """Find the overlay's HWND, apply ``apply_win_window_settings`` and report the native frame
    (GetWindowRect) to ``on_frame`` whenever it changes. Returns the HWND (None when not found)."""
    from voice_agent.screen import windows as winmod  # noqa: PLC0415

    w = api or winmod.get_api()
    title = getattr(window, "title", None) or DEFAULT_TITLE
    hwnd = native_hwnd(window)
    if not hwnd or not w.is_window(hwnd):
        hwnd = find_overlay_hwnd(title, w)
    if not hwnd:
        log.warning("Overlay window not found by title; it may show up in screenshots (it is still masked)")
        if on_frame is not None:  # fall back to pywebview's own geometry
            threading.Thread(target=watch_frame, args=(window, on_frame), daemon=True,
                             name="overlay-frame").start()
        return None
    applied = apply_win_window_settings(hwnd, w, gui_thread_runner(window))
    log.info("Overlay window settings applied: %s", ", ".join(applied) or "none")
    if "exclude_from_capture" not in applied:
        log.warning("The overlay could not be excluded from screen captures (needs Windows 10 2004+); "
                    "it is masked in the agent's screenshots instead")
    if on_frame is not None:
        threading.Thread(target=watch_frame, args=(HwndGeometry(hwnd, w), on_frame), daemon=True,
                         name="overlay-frame").start()
    return hwnd


DEFAULT_TITLE = "voice-agent overlay"


def run_overlay(url: str, *, title: str = "voice-agent overlay", on_closed: Callable[[], Any] | None = None,
                webview: Any = None, debug: bool = False,
                on_frame: Callable[[Rect], Any] | None = None) -> bool:
    """Show the overlay window and block until it closes (main thread!).

    Returns False (without blocking) when pywebview is unavailable; the caller decides on the
    browser fallback.
    """
    wv = webview or load_webview()
    if wv is None:
        return False
    sw = sh = None
    try:
        screens = getattr(wv, "screens", None) or []
        if screens:
            sw, sh = screens[0].width, screens[0].height
    except Exception:  # screens needs a GUI backend on some platforms
        pass
    x, y = top_right_position(sw, sh)
    kwargs: dict[str, Any] = dict(
        width=WIDTH, height=HEIGHT, min_size=(300, 420),
        frameless=True, on_top=True, resizable=True,
        # Drag only by the header (`pywebview-drag-region` class) so buttons and the text box
        # behave normally; easy_drag would make the whole window a drag handle.
        easy_drag=False,
        transparent=True,  # honoured on macOS; elsewhere the dark panel background shows
        background_color="#16181D",
    )
    if x is not None:
        kwargs.update(x=x, y=y)
    try:
        window = wv.create_window(title, overlay_url(url), **kwargs)
    except TypeError:  # older pywebview without some kwargs
        for k in ("transparent", "background_color", "min_size", "easy_drag"):
            kwargs.pop(k, None)
        window = wv.create_window(title, overlay_url(url), **kwargs)
    if on_closed is not None:
        try:
            window.events.closed += on_closed
        except Exception:
            log.debug("pywebview window has no closed event; relying on start() returning")
    log.info("Overlay window opened (pywebview)")
    extra: dict[str, Any] = {}
    if sys.platform == "win32" and _start_takes(wv.start, "gui"):
        extra["gui"] = "edgechromium"  # never the legacy MSHTML (IE) engine: the page needs a modern one
    if _start_takes_func(wv.start):
        wv.start(functools.partial(configure_native_window, on_frame=on_frame), window, debug=debug, **extra)
    else:
        wv.start(debug=debug, **extra)
    return True


def _start_takes(start: Callable[..., Any], name: str) -> bool:
    try:
        params = inspect.signature(start).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind == p.VAR_KEYWORD for p in params.values())


def _start_takes_func(start: Callable[..., Any]) -> bool:
    """pywebview's ``start(func, args, ...)``; very old or fake versions lack those parameters."""
    try:
        params = inspect.signature(start).parameters
    except (TypeError, ValueError):
        return False
    return "func" in params or len([p for p in params.values()
                                     if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]) >= 2
