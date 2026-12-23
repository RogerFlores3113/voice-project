"""macOS helpers: open apps/URLs, AppleScript, Shortcuts, clipboard paste, frontmost app.

All functions are blocking (call them through ``asyncio.to_thread``) and raise
``ActionError`` with a message the model can read. Nothing here goes through a shell:
every subprocess gets an argument list.

Scripts and shortcuts run in their own process group and are polled, so a stop (the
``cancel`` event) kills them instead of letting an approved script finish after the user
pressed Stop.
"""
from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable

from voice_agent.actions.base import ActionCancelled, ActionError

APPLESCRIPT_TIMEOUT_S = 20.0
SHORTCUT_TIMEOUT_S = 60.0
OPEN_TIMEOUT_S = 15.0
POLL_S = 0.05
_MAX_OUTPUT = 500
# NSApplicationActivateIgnoringOtherApps (deprecated, ignored on macOS 14+, harmless there).
_ACTIVATE_IGNORING_OTHER_APPS = 1 << 1


def _clip(s: str | bytes | None) -> str:
    if s is None:
        return ""
    if isinstance(s, bytes):
        s = s.decode("utf-8", "replace")
    s = s.strip()
    return s if len(s) <= _MAX_OUTPUT else s[:_MAX_OUTPUT] + "..."


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, AttributeError):
        proc.kill()
    try:
        proc.communicate(timeout=2)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        pass


def _run(args: list[str], timeout: float, what: str, input_text: str | None = None,
         cancel: threading.Event | None = None) -> str:
    """Run a command, polling `cancel` every POLL_S. On cancel or timeout the whole process
    group is killed. Returns trimmed stdout; raises ActionError (ActionCancelled on cancel)."""
    if cancel is not None and cancel.is_set():
        raise ActionCancelled(f"{what}: stopped before it started")
    try:
        proc = subprocess.Popen(args, stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                start_new_session=True)
    except FileNotFoundError as e:
        raise ActionError(f"{what}: command not found ({args[0]})") from e
    except OSError as e:
        raise ActionError(f"{what}: could not start ({e})") from e
    deadline = time.monotonic() + timeout
    pending_input = input_text
    while True:
        try:
            out, err = proc.communicate(input=pending_input, timeout=POLL_S)
            break
        except subprocess.TimeoutExpired:
            pending_input = None  # communicate() keeps feeding stdin across retries
        if cancel is not None and cancel.is_set():
            _kill_group(proc)
            raise ActionCancelled(f"{what}: stopped by the user (it may have partly run)")
        if time.monotonic() >= deadline:
            _kill_group(proc)
            raise ActionError(f"{what}: timed out after {timeout:g}s")
    if proc.returncode != 0:
        msg = _clip(err) or _clip(out) or f"exit code {proc.returncode}"
        raise ActionError(f"{what} failed: {msg}")
    return _clip(out)


def open_app(name: str) -> str:
    """`open -a NAME`. Works with app names ("Mail") and bundle-ish names ("Visual Studio Code")."""
    _run(["open", "-a", name], OPEN_TIMEOUT_S, f"open app {name!r}")
    return f"opened {name}"


def open_url(url: str) -> str:
    """`open URL` (the caller validates the scheme)."""
    _run(["open", url], OPEN_TIMEOUT_S, "open url")
    return f"opened {url}"


def run_applescript(script: str, timeout: float = APPLESCRIPT_TIMEOUT_S,
                    cancel: threading.Event | None = None) -> str:
    """Run AppleScript with `osascript -e`. Returns stdout (trimmed) or "ok"."""
    if not script or not script.strip():
        raise ActionError("applescript: empty script")
    out = _run(["osascript", "-e", script], timeout, "applescript", cancel=cancel)
    return out or "ok"


def run_shortcut(name: str, timeout: float = SHORTCUT_TIMEOUT_S,
                 cancel: threading.Event | None = None) -> str:
    """Run a Shortcuts.app shortcut by name with the `shortcuts` CLI (macOS 12+)."""
    if not name or not name.strip():
        raise ActionError("shortcut: empty name")
    out = _run(["shortcuts", "run", name], timeout, f"shortcut {name!r}", cancel=cancel)
    return out or f"ran shortcut {name}"


def _utf8_env() -> dict[str, str]:
    # pbcopy/pbpaste decode by locale; apps launched outside a terminal often have no LANG,
    # which turns non-ASCII text into mojibake.
    env = dict(os.environ)
    env.setdefault("LANG", "en_US.UTF-8")
    return env


def clipboard_get() -> str | None:
    """Current clipboard text via pbpaste, or None if it cannot be read."""
    try:
        cp = subprocess.run(["pbpaste"], capture_output=True, timeout=3, env=_utf8_env())
    except (OSError, subprocess.SubprocessError):
        return None
    if cp.returncode != 0:
        return None
    return cp.stdout.decode("utf-8", "replace")


def clipboard_set(text: str) -> None:
    try:
        cp = subprocess.run(["pbcopy"], input=text.encode("utf-8"), capture_output=True, timeout=3,
                            env=_utf8_env())
    except (OSError, subprocess.SubprocessError) as e:
        raise ActionError(f"clipboard: pbcopy failed ({e})") from e
    if cp.returncode != 0:
        raise ActionError("clipboard: pbcopy failed")


def paste_text(text: str, press_paste: Callable[[], None], settle_s: float = 0.25) -> str:
    """Put `text` on the clipboard, call `press_paste()` (which presses cmd+v), then restore
    the previous clipboard text. Only plain text survives the round trip (an image on the
    clipboard is lost), which is the documented trade-off for typing non-ASCII text."""
    previous = clipboard_get()
    clipboard_set(text)
    try:
        time.sleep(0.05)
        press_paste()
        time.sleep(settle_s)  # let the target app read the pasteboard before we restore it
    finally:
        if previous is not None:
            try:
                clipboard_set(previous)
            except ActionError:
                pass
    return f"pasted {len(text)} characters"


# ---- frontmost app tracking and re-activation (DECISIONS D4, D7) --------------------------
#
# Live sources first. NSWorkspace.frontmostApplication is refreshed only by notifications on a
# main run loop: current under `voice-agent run` with a GUI (pywebview/rumps own that loop), but
# frozen at its first value in a plain CLI process. So the order is: the accessibility focused
# app (the app that receives keystrokes; needs the Accessibility permission), then the
# CoreGraphics window list (front-to-back; layer 0 = normal windows, so our status-level overlay
# is never picked), and NSWorkspace only when the runtime said a main run loop is running.

_main_run_loop = False


def set_main_run_loop(running: bool) -> None:
    """The runtime calls this when a GUI toolkit owns the AppKit main run loop."""
    global _main_run_loop
    _main_run_loop = running


def _workspace_frontmost() -> tuple[str, int] | None:
    try:
        from AppKit import NSWorkspace  # noqa: PLC0415
    except Exception:
        return None
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    if app is None:
        return None
    return str(app.localizedName() or ""), int(app.processIdentifier())


def _app_name(pid: int) -> str:
    try:
        from AppKit import NSRunningApplication  # noqa: PLC0415

        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        return str(app.localizedName() or "") if app is not None else ""
    except Exception:
        return ""


def _ax_frontmost() -> tuple[str, int] | None:
    try:
        import ApplicationServices as AS  # noqa: PLC0415
    except Exception:
        return None
    err, app = AS.AXUIElementCopyAttributeValue(AS.AXUIElementCreateSystemWide(), "AXFocusedApplication", None)
    if err != 0 or app is None:
        return None
    err, pid = AS.AXUIElementGetPid(app, None)
    if err != 0 or not pid:
        return None
    return _app_name(int(pid)), int(pid)


def _window_owners() -> list[tuple[str, int]]:
    """Owners of the on-screen normal (layer 0) windows, front to back, one entry per pid."""
    try:
        import Quartz  # noqa: PLC0415
    except Exception:
        return []
    opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    owners: list[tuple[str, int]] = []
    for info in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
        pid = info.get("kCGWindowOwnerPID")
        if int(info.get("kCGWindowLayer", 1)) == 0 and pid is not None and all(p != pid for _, p in owners):
            owners.append((str(info.get("kCGWindowOwnerName") or ""), int(pid)))
    return owners


def _window_list_frontmost() -> tuple[str, int] | None:
    owners = _window_owners()
    return owners[0] if owners else None


def frontmost_app() -> tuple[str, int] | None:
    """(localized name, pid) of the frontmost application from a live source, or None when it
    cannot be read (not macOS, pyobjc missing)."""
    sources = [_ax_frontmost, _window_list_frontmost] + ([_workspace_frontmost] if _main_run_loop else [])
    for source in sources:
        try:
            front = source()
        except Exception:
            front = None
        if front is not None:
            return front
    return None


def front_window_title(pid: int) -> str | None:
    """Title of the focused (else main) window of the app with this pid, through Accessibility;
    None when it can't be read (no permission, no window, pyobjc missing). Used to pin the window
    the gate judged (R3, security N2)."""
    try:
        import ApplicationServices as AS  # noqa: PLC0415

        app = AS.AXUIElementCreateApplication(int(pid))
        with contextlib.suppress(Exception):
            AS.AXUIElementSetMessagingTimeout(app, 0.5)
        for attr in ("AXFocusedWindow", "AXMainWindow"):
            err, win = AS.AXUIElementCopyAttributeValue(app, attr, None)
            if err == 0 and win is not None:
                err, title = AS.AXUIElementCopyAttributeValue(win, "AXTitle", None)
                return str(title) if err == 0 and title else None
    except Exception:
        return None
    return None


def app_behind(skip_pids: set[int]) -> tuple[str, int] | None:
    """The frontmost app whose pid is not in `skip_pids`, from the window list: for a CLI turn,
    the app the user was in before switching to the terminal."""
    try:
        return next((o for o in _window_owners() if o[1] not in skip_pids), None)
    except Exception:
        return None


def _running_app(name_or_pid: str | int):
    from AppKit import NSRunningApplication, NSWorkspace  # noqa: PLC0415

    if isinstance(name_or_pid, int):
        return NSRunningApplication.runningApplicationWithProcessIdentifier_(name_or_pid)
    want = name_or_pid.strip().casefold()
    for app in NSWorkspace.sharedWorkspace().runningApplications() or []:
        if str(app.localizedName() or "").casefold() == want:
            return app
    return None


def _wait_frontmost(matches: Callable[[tuple[str, int]], bool], timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while True:
        front = frontmost_app()
        if front is not None and matches(front):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_S)


def activate_app(name_or_pid: str | int, timeout_s: float = 1.0) -> bool:
    """Bring an app to the front and wait (<= timeout_s) until it is frontmost.

    Uses NSRunningApplication.activateWithOptions_ when pyobjc is available, else `open -a`
    (names only). Returns True when the app is verified frontmost, or when it was launched with
    `open -a` and frontmost cannot be read at all."""
    def matches(front: tuple[str, int]) -> bool:
        if isinstance(name_or_pid, int):
            return front[1] == name_or_pid
        return front[0].casefold() == name_or_pid.strip().casefold()

    try:
        app = _running_app(name_or_pid)
    except Exception:
        app = None
    if app is not None:
        try:
            app.activateWithOptions_(_ACTIVATE_IGNORING_OTHER_APPS)
        except Exception:
            app = None
    if app is None:
        if isinstance(name_or_pid, int):
            return False
        try:
            open_app(name_or_pid)
        except ActionError:
            return False
        if frontmost_app() is None:
            return True  # launched, but there is no way to verify
    return _wait_frontmost(matches, timeout_s)
