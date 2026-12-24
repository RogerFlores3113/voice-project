"""Linux accessibility via AT-SPI (pyatspi). Best effort.

The active frame (STATE_ACTIVE) of any registered application is walked; AT-SPI nodes are
translated into the AX-shaped attribute dicts that `a11y_mac.collect` understands, so the
filtering, clipping, caps and time budget are shared with the macOS backend.

Under Wayland many toolkits report window-relative or zero extents; elements then fall
outside the screen and are dropped by the Observer (the agent keeps working from the
screenshot).

Which window is "in front" comes from the window manager (EWMH ``_NET_ACTIVE_WINDOW`` via
``actions.linux``) when X11 is available: AT-SPI's STATE_ACTIVE is only set by toolkits that
speak AT-SPI, so with a terminal like xterm in front the old scan found nothing (or a stale
frame of another app). The AT-SPI application is matched to the active window by pid; an app
without AT-SPI is still reported by name, pid and title (its elements are then empty and the
agent works from the screenshot). ``last_pid`` carries the pid to the focus pin.

The in-window menu bar is walked (on macOS the menu bar is a separate, opt-in tree, so the
shared walker skips AXMenuBar): on Linux it holds the app's File/Edit/... menus. Closed menus'
items are not SHOWING and are dropped with their subtrees.
"""
from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
from typing import Any

from voice_agent.models import UIElement
from voice_agent.screen.a11y_mac import collect

log = logging.getLogger("voice_agent.screen")

#: AT-SPI role name -> (AX role, AX subrole)
ATSPI_ROLES: dict[str, tuple[str, str | None]] = {
    "push button": ("AXButton", None),
    "button": ("AXButton", None),
    "toggle button": ("AXCheckBox", "AXToggle"),
    "check box": ("AXCheckBox", None),
    "radio button": ("AXRadioButton", None),
    "entry": ("AXTextField", None),
    "text": ("AXTextArea", None),
    "password text": ("AXSecureTextField", None),
    "spin button": ("AXIncrementor", None),
    "combo box": ("AXComboBox", None),
    "menu item": ("AXMenuItem", None),
    "check menu item": ("AXMenuItem", None),
    "radio menu item": ("AXMenuItem", None),
    "menu": ("AXMenuButton", None),
    "link": ("AXLink", None),
    "page tab": ("AXRadioButton", "AXTabButton"),
    "list item": ("AXCell", None),
    "table cell": ("AXCell", None),
    "tree item": ("AXRow", None),
    "slider": ("AXSlider", None),
    "label": ("AXStaticText", None),
    "static": ("AXStaticText", None),
    "heading": ("AXHeading", None),
    "menu bar": ("AXGroup", None),  # walked: the in-window menu bar holds File/Edit/... (see module doc)
    "scroll pane": ("AXScrollArea", None),
    "viewport": ("AXScrollArea", None),
    "frame": ("AXWindow", None),
    "dialog": ("AXWindow", None),
}

TEXT_VALUE_ROLES = {"entry", "text", "label", "static", "heading", "combo box", "spin button"}


def atspi_to_ax(role_name: str, name: str = "", description: str = "", text: str | None = None,
                extents: tuple[int, int, int, int] | None = None, showing: bool = True,
                enabled: bool = True, focused: bool = False, children: list | None = None) -> dict[str, Any]:
    ax_role, subrole = ATSPI_ROLES.get((role_name or "").lower(), (None, None))
    d: dict[str, Any] = {
        "AXRole": ax_role,
        "AXSubrole": subrole,
        "AXTitle": name or None,
        "AXDescription": description or None,
        "AXValue": text if ax_role != "AXSecureTextField" else None,
        "AXEnabled": enabled,
        "AXFocused": focused,
        "AXHidden": not showing,
        "AXChildren": children or [],
    }
    if extents is not None:
        x, y, w, h = extents
        d["AXPosition"], d["AXSize"] = (x, y), (w, h)
    return d


class AtspiThread:
    """Runs every AT-SPI call on one dedicated thread whose own GLib main context libatspi uses.

    libatspi dispatches D-Bus replies through a GLib main context (the default one unless told
    otherwise) and is not thread safe. When the agent shows its overlay, GTK runs the default
    context on the main thread, and the observer's AT-SPI calls came from asyncio worker threads:
    replies were dispatched on the GTK thread instead, the caller waited for its timeout, and
    snapshots came back empty or without the document (the real-run harness's S1/S6/S7 failures;
    reproduced: 7 of 24 snapshots incomplete with a GTK loop running, 0 with this thread)."""

    def __init__(self, set_context: bool = True) -> None:
        from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

        self._set_context = set_context
        self._ex = ThreadPoolExecutor(max_workers=1, thread_name_prefix="atspi", initializer=self._init)
        self.context_set = False

    def _init(self) -> None:
        if not self._set_context:
            return
        try:
            import gi  # noqa: PLC0415

            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi, GLib  # noqa: PLC0415

            ctx = GLib.MainContext.new()
            ctx.push_thread_default()
            Atspi.set_main_context(ctx)
            self.context_set = True
        except Exception as e:  # noqa: BLE001 - old libatspi: still serialized on one thread
            log.debug("could not give AT-SPI its own main context: %s", e)

    def run(self, fn: Any, *args: Any) -> Any:
        return self._ex.submit(fn, *args).result()


_THREAD: AtspiThread | None = None
_THREAD_LOCK = threading.Lock()


def atspi_thread() -> AtspiThread:
    global _THREAD
    with _THREAD_LOCK:
        if _THREAD is None:
            _THREAD = AtspiThread()
        return _THREAD


def _import_pyatspi() -> Any:
    import pyatspi  # noqa: PLC0415  (ImportError -> factory uses NullAccessibility)

    set_call_timeouts(pyatspi)
    return pyatspi


def _check_can_start() -> None:
    """Raise before touching libatspi when it cannot work: libatspi aborts the whole process (not
    an exception) when it finds no D-Bus session bus, so check for pyatspi and a bus first."""
    import importlib.util  # noqa: PLC0415

    try:
        spec = importlib.util.find_spec("pyatspi")
    except (ImportError, ValueError):  # ValueError: sys.modules["pyatspi"] is None
        spec = None
    if spec is None:
        raise ImportError("No module named 'pyatspi'")
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if not (os.environ.get("DBUS_SESSION_BUS_ADDRESS") or os.environ.get("DISPLAY")
            or (runtime and os.path.exists(os.path.join(runtime, "bus")))):
        raise RuntimeError("no D-Bus session bus (DBUS_SESSION_BUS_ADDRESS is not set)")


class LinuxAccessibility:
    def __init__(self, budget_s: float | None = None, max_depth: int = 25, thread: AtspiThread | None = None) -> None:
        if thread is None:
            _check_can_start()
        self._thread = thread or atspi_thread()
        self.pyatspi = self._thread.run(_import_pyatspi)
        self.budget_s = DEFAULT_BUDGET_S if budget_s is None else budget_s
        self.max_depth = max_depth
        self.available = True
        self.reason = ""
        #: pid of the app reported by the last frontmost() (the focus pin compares it).
        self.last_pid: int | None = None
        #: Reads the window manager's active window: (window id, (app, pid), title) or None.
        self.active_window_fn = _x11_active_window

    def _apps(self) -> list[Any]:
        desktop = self.pyatspi.Registry.getDesktop(0)
        out = []
        for i in range(desktop.childCount):
            with contextlib.suppress(Exception):
                app = desktop.getChildAtIndex(i)
                if app is not None:
                    out.append(app)
        return out

    def _frame_of(self, app: Any, title: str | None) -> Any:
        """The app's active frame, else the one titled like the active X window, else the first
        showing frame."""
        P = self.pyatspi
        frames = []
        try:
            count = app.childCount
        except Exception:  # the app did not answer in time: no frame this time (the walk looks again)
            return None
        for j in range(count):
            with contextlib.suppress(Exception):
                win = app.getChildAtIndex(j)
                if win is not None:
                    frames.append(win)
        for pick in (lambda w: w.getState().contains(P.STATE_ACTIVE),
                     lambda w: bool(title) and (w.name or "") == title,
                     lambda w: w.getState().contains(P.STATE_SHOWING)):
            for win in frames:
                with contextlib.suppress(Exception):
                    if pick(win):
                        return win
        return None

    def _resolve(self) -> tuple[Any, Any, str | None, int | None, str | None]:
        """(AT-SPI app or None, frame or None, app name, pid, title) of the window in front."""
        act = None
        with contextlib.suppress(Exception):
            act = self.active_window_fn() if self.active_window_fn is not None else None
        if act is None:  # no X11 (Wayland): AT-SPI's own notion of the active frame
            app, win = self._active()
            if win is None:
                return None, None, None, None, None
            return app, win, app.name or None, _app_pid(app), win.name or None
        _, (name, pid), title = act
        for app in self._apps():
            if _app_pid(app) == pid:
                win = self._frame_of(app, title)
                if win is not None:
                    return app, win, app.name or name, pid, title or win.name or None
        return None, None, name, pid, title  # no AT-SPI (xterm...): screenshot only

    def _active(self) -> tuple[Any, Any]:
        """(application, active frame) or (None, None), from AT-SPI states alone."""
        P = self.pyatspi
        desktop = P.Registry.getDesktop(0)
        for i in range(desktop.childCount):
            try:
                app = desktop.getChildAtIndex(i)
                if app is None:
                    continue
                for j in range(app.childCount):
                    win = app.getChildAtIndex(j)
                    if win is not None and win.getState().contains(P.STATE_ACTIVE):
                        return app, win
            except Exception:
                continue
        return None, None

    def _fetch(self, acc) -> dict[str, Any]:
        P = self.pyatspi
        role_name = acc.getRoleName() or ""
        state = acc.getState()
        extents = None
        try:
            e = acc.queryComponent().getExtents(P.DESKTOP_COORDS)
            extents = (int(e.x), int(e.y), int(e.width), int(e.height))
        except Exception:
            pass
        text = None
        if role_name.lower() in TEXT_VALUE_ROLES:
            try:
                t = acc.queryText()
                text = t.getText(0, min(t.characterCount, 200))
            except Exception:
                text = None
        children = []
        try:
            n = min(acc.childCount, 500)
            children = [acc.getChildAtIndex(k) for k in range(n)]
            children = [c for c in children if c is not None]
        except Exception:
            pass
        return atspi_to_ax(
            role_name, acc.name or "", acc.description or "", text, extents,
            showing=state.contains(P.STATE_SHOWING) and state.contains(P.STATE_VISIBLE),
            enabled=state.contains(P.STATE_SENSITIVE) or state.contains(P.STATE_ENABLED),
            focused=state.contains(P.STATE_FOCUSED), children=children,
        )

    def frontmost(self) -> tuple[str | None, str | None]:
        thread = getattr(self, "_thread", None)
        return thread.run(self._frontmost) if thread is not None else self._frontmost()

    def snapshot(self, max_elements: int = 300) -> list[UIElement]:
        thread = getattr(self, "_thread", None)
        return thread.run(self._snapshot, max_elements) if thread is not None else self._snapshot(max_elements)

    def _frontmost(self) -> tuple[str | None, str | None]:
        self.last_pid = None
        try:
            _, _, name, pid, title = self._resolve()
        except Exception:
            return None, None
        self.last_pid = pid
        return name, title

    def _snapshot(self, max_elements: int = 300) -> list[UIElement]:
        """Walk the front window. A node whose call failed (an app that didn't answer in time)
        drops its whole subtree, so when that happened and time is left the walk runs once more;
        the walks' elements are merged, so a node one walk missed (CI lost mousepad's File menu to
        such stalls) is still listed when another walk read it."""
        deadline = time.monotonic() + self.budget_s
        self._deadline = deadline
        best: list[UIElement] = []
        for _attempt in range(3):
            app, win, name, pid, _ = self._resolve()
            if win is None:
                # The front window's app is on the accessibility bus but did not answer (an app
                # that registered seconds ago can miss one call; CI's first scenario came back with
                # no elements this way): look again while time is left. An app that has no AT-SPI
                # at all (xterm) has no `app` here and is not retried.
                if app is None and not self._registered(pid, name):
                    return best
                if time.monotonic() >= deadline - 0.4:
                    return best
                log.debug("front window of %s (pid %s) not readable yet; looking again", name, pid)
                time.sleep(0.2)
                continue
            self._errors = 0
            els = collect(win, self._counting_fetch, max_elements=max_elements, max_depth=self.max_depth,
                          deadline=deadline, app=name)
            best = _merge(best, els) if self._errors or len(els) < len(best) else els
            if (not self._errors and best) or time.monotonic() >= deadline - 0.2:
                break
            log.debug("AT-SPI walk had %d failed calls (%d elements); walking again", self._errors, len(els))
        return best

    def _registered(self, pid: int | None, name: str | None) -> bool:
        """Whether the front window's app (by pid, else by name) is on the accessibility bus,
        though its calls may still fail."""
        want = (name or "").casefold()
        for app in self._apps():
            if pid is not None and _app_pid(app) == pid:
                return True
            with contextlib.suppress(Exception):
                if want and (app.name or "").casefold() == want:
                    return True
        return False

    def _counting_fetch(self, acc: Any) -> dict[str, Any]:
        """One node's attributes. A call that timed out is asked once more right away: the app
        usually finished the slow first answer meanwhile (a freshly opened mousepad lost its File
        menu this way in CI when both whole-window walks hit the same stall)."""
        try:
            return self._fetch(acc)
        except Exception as first:
            if time.monotonic() >= getattr(self, "_deadline", float("inf")) - 0.2:
                self._errors = getattr(self, "_errors", 0) + 1
                raise
            log.debug("AT-SPI call failed (%s); asking that node again", first)
        try:
            return self._fetch(acc)
        except Exception:
            self._errors = getattr(self, "_errors", 0) + 1
            raise


#: libatspi's per-call timeouts (ms). Its default for an app registered in the last 15 s is to
#: wait up to 15 s for each reply: a freshly opened editor that didn't answer one call stalled an
#: observation for 14 s, and the snapshot then came back without the document (seen in the
#: harness's S2/S6). Every call is bounded to the normal 0.8 s here, and the walk's budget
#: (DEFAULT_BUDGET_S) leaves room for one such stall plus the rest of the window.
CALL_TIMEOUT_MS = 800
STARTUP_TIMEOUT_MS = 800
DEFAULT_BUDGET_S = 2.5


def _merge(a: list[UIElement], b: list[UIElement]) -> list[UIElement]:
    """Elements of two walks of the same window, each once (same role, label and box), in the
    first walk's order with the second's extras after; ids renumbered 1..N."""
    seen: set[tuple[str, str, tuple]] = set()
    out: list[UIElement] = []
    for e in [*a, *b]:
        key = (e.role, e.label, tuple(e.bbox))
        if key not in seen:
            seen.add(key)
            out.append(e)
    return [e.model_copy(update={"id": i}) for i, e in enumerate(out, start=1)]


def set_call_timeouts(pyatspi: Any) -> bool:
    try:
        pyatspi.setTimeout(CALL_TIMEOUT_MS, STARTUP_TIMEOUT_MS)
        return True
    except Exception as e:  # older pyatspi without setTimeout
        log.debug("could not set AT-SPI timeouts: %s", e)
        return False


def _app_pid(app: Any) -> int | None:
    try:
        pid = int(app.get_process_id())
    except Exception:
        return None
    return pid if pid > 0 else None


def _x11_active_window() -> Any:
    from voice_agent.actions import linux  # noqa: PLC0415

    return linux.active_window()
