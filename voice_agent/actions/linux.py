"""Linux (X11) focus helpers for the focus pin (D7): frontmost app, activate, app behind, title.

The live source is the EWMH window manager hints on the root window (``_NET_ACTIVE_WINDOW``,
``_NET_CLIENT_LIST_STACKING``) plus each client's ``_NET_WM_PID``, ``WM_CLASS`` and
``_NET_WM_NAME``, read through python-xlib (a pynput dependency). Activation asks the window
manager with a ``_NET_ACTIVE_WINDOW`` client message (source indication 2 = pager/tool, which
window managers honour without focus-stealing prevention) and falls back to
``xdotool windowactivate``.

The app name is the client's WM_CLASS instance (GTK sets it to the program name, which is also
the AT-SPI application name: "mousepad"), else ``/proc/PID/comm``. Every function returns None /
False instead of raising when there is no X display (Wayland without XWayland, headless).

python-xlib Display objects are not thread safe, so each call opens its own short connection.
"""
from __future__ import annotations

import contextlib
import logging
import os
import shutil
import subprocess
import time
from collections.abc import Callable, Iterator
from typing import Any

log = logging.getLogger("voice_agent.actions.linux")

Front = tuple[str, int]


@contextlib.contextmanager
def _display() -> Iterator[Any]:
    from Xlib import display as xdisplay  # noqa: PLC0415

    d = xdisplay.Display()
    try:
        yield d
    finally:
        with contextlib.suppress(Exception):
            d.close()


def _prop(d: Any, win: Any, name: str, kind: Any = None) -> Any:
    from Xlib import X  # noqa: PLC0415

    atom = d.intern_atom(name)
    try:
        p = win.get_full_property(atom, X.AnyPropertyType if kind is None else kind)
    except Exception:
        return None
    return None if p is None else p.value


def _window_ids(d: Any, name: str) -> list[int]:
    value = _prop(d, d.screen().root, name)
    return [int(w) for w in value] if value is not None else []


def _active_id(d: Any) -> int | None:
    ids = _window_ids(d, "_NET_ACTIVE_WINDOW")
    return ids[0] if ids and ids[0] else None


def _pid(d: Any, wid: int) -> int | None:
    value = _prop(d, d.create_resource_object("window", wid), "_NET_WM_PID")
    try:
        return int(value[0]) if value is not None and len(value) else None
    except (TypeError, ValueError):
        return None


def proc_name(pid: int) -> str | None:
    try:
        with open(f"/proc/{int(pid)}/comm", encoding="utf-8") as f:
            return f.read().strip() or None
    except OSError:
        return None


def app_name_from(wm_class: tuple[str, str] | None, pid: int | None) -> str | None:
    """WM_CLASS instance (program name), else its class, else the process name."""
    if wm_class:
        instance, klass = wm_class
        if instance:
            return instance
        if klass:
            return klass
    return proc_name(pid) if pid else None


def _wm_class(d: Any, wid: int) -> tuple[str, str] | None:
    try:
        cls = d.create_resource_object("window", wid).get_wm_class()
    except Exception:
        return None
    return (cls[0] or "", cls[1] or "") if cls else None


def _title(d: Any, wid: int) -> str | None:
    win = d.create_resource_object("window", wid)
    value = _prop(d, win, "_NET_WM_NAME", d.intern_atom("UTF8_STRING"))
    if value is None:
        with contextlib.suppress(Exception):
            value = win.get_wm_name()
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    return str(value) if value else None


def _owner(d: Any, wid: int) -> Front | None:
    pid = _pid(d, wid)
    name = app_name_from(_wm_class(d, wid), pid)
    if pid is None or not name:
        return None
    return name, pid


def active_window() -> tuple[int, Front, str | None] | None:
    """(window id, (app name, pid), title) of the active window, or None."""
    try:
        with _display() as d:
            wid = _active_id(d)
            if wid is None:
                return None
            owner = _owner(d, wid)
            return (wid, owner, _title(d, wid)) if owner else None
    except Exception as e:
        log.debug("active window unreadable: %s", e)
        return None


def frontmost_app() -> Front | None:
    """(app name, pid) of the active window from the window manager, or None."""
    act = active_window()
    return act[1] if act else None


def stacking(d: Any) -> list[int]:
    """Client windows, topmost first."""
    ids = _window_ids(d, "_NET_CLIENT_LIST_STACKING") or _window_ids(d, "_NET_CLIENT_LIST")
    return list(reversed(ids))


def windows() -> list[tuple[int, Front, str | None]]:
    """[(window id, (app, pid), title)] for client windows, topmost first."""
    try:
        with _display() as d:
            out = []
            for wid in stacking(d):
                owner = _owner(d, wid)
                if owner:
                    out.append((wid, owner, _title(d, wid)))
            return out
    except Exception as e:
        log.debug("window list unreadable: %s", e)
        return []


def app_behind(skip_pids: set[int]) -> Front | None:
    """The topmost app whose pid is not in ``skip_pids`` (the app behind our terminal)."""
    return next((owner for _, owner, _ in windows() if owner[1] not in skip_pids), None)


def front_window_title(pid: int) -> str | None:
    """Title of the active window when it belongs to ``pid``, else of its topmost window."""
    act = active_window()
    if act is not None and act[1][1] == pid:
        return act[2]
    return next((title for _, owner, title in windows() if owner[1] == pid), None)


def matcher(name_or_pid: str | int) -> Callable[[Front], bool]:
    if isinstance(name_or_pid, int):
        return lambda front: front[1] == name_or_pid
    want = name_or_pid.strip().casefold()
    return lambda front: front[0].casefold() == want


def _request_activate(wid: int) -> bool:
    """Ask the window manager to activate ``wid`` (EWMH client message), else xdotool."""
    try:
        from Xlib import X  # noqa: PLC0415
        from Xlib.protocol import event  # noqa: PLC0415

        with _display() as d:
            root = d.screen().root
            win = d.create_resource_object("window", wid)
            ev = event.ClientMessage(window=win, client_type=d.intern_atom("_NET_ACTIVE_WINDOW"),
                                     data=(32, [2, X.CurrentTime, 0, 0, 0]))
            root.send_event(ev, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
            d.flush()
            return True
    except Exception as e:
        log.debug("EWMH activate failed: %s", e)
    tool = shutil.which("xdotool")
    if tool is None:
        return False
    try:
        return subprocess.run([tool, "windowactivate", str(wid)], capture_output=True, timeout=2.0,
                              check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def activate_app(name_or_pid: str | int, timeout_s: float = 1.0) -> bool:
    """Bring the topmost window of an app (by name or pid) to the front and wait (<= timeout_s)
    until it is the active window. False when no such window exists or it didn't come forward."""
    matches = matcher(name_or_pid)
    target = next((wid for wid, owner, _ in windows() if matches(owner)), None)
    if target is None:
        return False
    deadline = time.monotonic() + max(0.0, timeout_s)
    asked_xdotool = False
    _request_activate(target)
    while True:
        front = frontmost_app()
        if front is not None and matches(front):
            return True
        if time.monotonic() >= deadline:
            return False
        if not asked_xdotool and time.monotonic() >= deadline - timeout_s / 2 and shutil.which("xdotool"):
            asked_xdotool = True  # some WMs ignore the client message from a non-pager
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run(["xdotool", "windowactivate", str(target)], capture_output=True,
                               timeout=1.0, check=False)
        time.sleep(0.05)


def x11_available() -> bool:
    if not os.environ.get("DISPLAY"):
        return False
    try:
        with _display():
            return True
    except Exception:
        return False
