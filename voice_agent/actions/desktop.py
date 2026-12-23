"""DesktopExecutor: real mouse/keyboard via pyautogui, app/url launching per platform.

pyautogui and pyperclip are imported lazily on first use (importing pyautogui without a
display raises), so constructing a DesktopExecutor is always safe.

Conventions:
* `point` / `point2` are grounded screen points (the space pyautogui uses).
* scroll: positive `amount` scrolls DOWN (model convention); pyautogui uses positive = up,
  so the sign is flipped. One model "click" is one wheel notch: 1 X11 button press on
  Linux, 3 line units on macOS (pyautogui's mac unit is a single line), 120 wheel-delta
  units on Windows (pyautogui passes the raw delta to mouse_event).
* type: single-line ASCII up to TYPE_MAX (400) characters goes through pyautogui.write in chunks
  of TYPE_CHUNK characters (a stop lands between chunks, so the kill hotkey really stops a long
  sentence); anything longer, non-ASCII, or containing newlines/tabs is pasted through the
  clipboard (and the previous clipboard text is restored). On Linux the text is typed key by key
  instead when the window in front is a terminal (terminals don't paste on ctrl+v, and xterm has
  no clipboard paste key at all) or when no clipboard tool (xclip/xsel/wl-clipboard) exists;
  non-ASCII then goes through ``xdotool type`` and a newline is an Enter press (already gated). Pasting multi-line text keeps a newline
  from acting as an Enter press, which in chat apps would send the message without
  passing the safety gate's Enter-in-comms-app check.
* Stop (DECISIONS D3): see ``DesktopExecutor``; the corner fail-safe raises FailSafeTriggered.
"""
from __future__ import annotations

import asyncio
import configparser
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from voice_agent.actions import keys as keymod
from voice_agent.actions import selfkeys
from voice_agent.actions.base import ActionCancelled, ActionError, FailSafeTriggered
from voice_agent.models import POINTER_KINDS, Action

#: Longest single-line ASCII text typed key by key (stoppable between chunks); longer is pasted.
TYPE_MAX = 400
PASTE_THRESHOLD = TYPE_MAX  # old name
TYPE_INTERVAL_S = 0.01
TYPE_CHUNK = 8  # characters per pyautogui.write call: bounds the latency of a stop
DRAG_STEPS = 8
DRAG_DURATION_S = 0.4
MAX_WAIT_MS = 10_000
ALLOWED_URL_SCHEMES = ("http", "https", "mailto")
NOT_EXECUTED_KINDS = frozenset({"say", "ask", "done", "run_skill"})
SCROLL_UNITS = {"darwin": 3, "win32": 120, "linux": 1}
# App names: letters/digits (any script), spaces and a few punctuation marks. No shell
# metacharacters, no path separators, no leading dash (would read as an option).
_APP_NAME_RE = re.compile(r"^[^\W_][\w .'()+-]{0,79}$")


def _plat(platform: str) -> str:
    if platform.startswith("darwin"):
        return "darwin"
    if platform.startswith("win"):
        return "win32"
    return "linux"


def validate_url(url: str | None) -> str:
    """Allow only http(s) with a host, and mailto. Raises ActionError otherwise."""
    if not url or not isinstance(url, str):
        raise ActionError("open_url: no URL given")
    u = url.strip()
    if any(ch in u for ch in "\r\n\t\x00 \\") or u.startswith("-"):
        # a backslash is read as "/" by browsers but not by urlparse: the shown host could lie
        raise ActionError("open_url: malformed URL")
    parsed = urlparse(u)
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_URL_SCHEMES:
        shown = scheme or "(none)"
        raise ActionError(f"open_url: scheme {shown!r} is not allowed (only http, https, mailto)")
    if scheme in ("http", "https") and not parsed.netloc:
        raise ActionError("open_url: URL has no host")
    if "@" in parsed.netloc:
        raise ActionError("open_url: URLs with user info (user@host) are not opened; they disguise the real host")
    if scheme == "mailto" and not parsed.path:
        raise ActionError("open_url: mailto URL has no address")
    return u


def validate_app_name(name: str | None) -> str:
    if not name or not isinstance(name, str):
        raise ActionError("open_app: no app name given")
    n = name.strip()
    if n.lower().endswith(".app"):
        n = n[:-4].strip()
    if not _APP_NAME_RE.match(n):
        raise ActionError(f"open_app: {name!r} is not a plain application name")
    return n


#: Windows: action kinds that send input (checked against UIPI before they run).
WIN_INPUT_KINDS = frozenset({"click", "double_click", "right_click", "move", "drag", "scroll", "type", "key"})


def _win_unicode_typable(text: str) -> bool:
    """Windows types single-line non-ASCII text (up to TYPE_MAX) with SendInput Unicode events."""
    return not text.isascii() and len(text) <= TYPE_MAX and not any(c in text for c in "\n\r\t\u2028\u2029")


def _win_unicode_available() -> bool:
    from voice_agent.actions import windows as winact  # noqa: PLC0415

    return winact.unicode_input_available()


def _win_input_check() -> None:
    from voice_agent.actions import windows as winact  # noqa: PLC0415

    winact.check_input_allowed()


def _needs_paste(text: str) -> bool:
    return len(text) > TYPE_MAX or not text.isascii() or any(c in text for c in "\n\r\t")


def _is_terminal_name(name: str | None) -> bool:
    from voice_agent.safety.patterns import TERMINAL_APPS  # noqa: PLC0415

    n = (name or "").casefold().replace("-", " ")
    return bool(n) and (n in TERMINAL_APPS or n.endswith("terminal") or n.endswith("term")
                        or n.startswith("gnome terminal"))


def _linux_front_is_terminal() -> bool:
    try:
        from voice_agent.actions import linux  # noqa: PLC0415

        front = linux.frontmost_app()
    except Exception:
        return False
    return front is not None and _is_terminal_name(front[0])


def _clipboard_available() -> bool:
    try:
        import pyperclip  # noqa: PLC0415

        pyperclip.paste()
        return True
    except Exception:
        return False


# ---- Linux desktop-file lookup ------------------------------------------------------

def _xdg_app_dirs() -> list[Path]:
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    data_dirs = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    dirs = [Path(data_home)] + [Path(d) for d in data_dirs if d]
    dirs.append(Path("/var/lib/flatpak/exports/share"))
    dirs.append(Path.home() / ".local/share/flatpak/exports/share")
    return [d / "applications" for d in dirs]


def find_desktop_entry(name: str, dirs: list[Path] | None = None) -> str | None:
    """Return the desktop-file id (e.g. "org.gnome.Nautilus.desktop") whose Name, GenericName
    or file stem matches `name` case-insensitively. Exact Name matches win."""
    want = name.strip().lower()
    best: tuple[int, str] | None = None
    for d in dirs if dirs is not None else _xdg_app_dirs():
        if not d.is_dir():
            continue
        for f in sorted(d.rglob("*.desktop")):
            desktop_id = str(f.relative_to(d)).replace(os.sep, "-")
            cp = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                cp.read(f, encoding="utf-8")
                entry = cp["Desktop Entry"]
            except (configparser.Error, KeyError, UnicodeDecodeError, OSError):
                continue
            if entry.get("NoDisplay", "false").lower() == "true" or entry.get("Type", "Application") != "Application":
                continue
            names = [entry.get("Name", "")] + [v for k, v in entry.items() if k.startswith("name[")]
            score = None
            if any(n.strip().lower() == want for n in names if n):
                score = 0
            elif f.stem.lower() == want or f.stem.lower().split(".")[-1] == want:
                score = 1
            elif entry.get("GenericName", "").strip().lower() == want:
                score = 2
            if score is not None and (best is None or score < best[0]):
                best = (score, desktop_id)
    return best[1] if best else None


class DesktopExecutor:
    """Executes grounded actions on the real desktop.

    Every OS action runs in one worker thread under ``self._lock`` (a threading lock), so two
    actions can never drive the keyboard or mouse at the same time, even when the awaiting task
    of the first one was cancelled.

    Cancel generations (D11): each action captures the current cancel token when it is started;
    ``cancel()`` sets it and the worker checks it between sub-operations. ``reset()`` does not
    clear a token: it starts a new generation, so an action that outlived the agent's grace
    period stays cancelled even after the next turn begins. ``wait_idle()`` lets that turn wait
    (bounded) for it to let go of the lock.
    """

    def __init__(self, platform: str = sys.platform, pause_s: float = 0.05) -> None:
        self.platform = _plat(platform)
        self.pause_s = pause_s
        self.failsafe_tripped = False
        self._pg: Any = None
        self._cancel = threading.Event()   # current generation's token
        self._active = threading.local()   # the token of the action running in this worker thread
        self._lock = threading.Lock()

    # ---- lazy backends -------------------------------------------------------------
    @property
    def pg(self) -> Any:
        if self._pg is None:
            try:
                from voice_agent.actions.pgload import load_pyautogui  # noqa: PLC0415

                pyautogui = load_pyautogui()  # mouseinfo would sys.exit() without tkinter
            except Exception as e:  # ImportError, or Xlib/display errors on import
                raise ActionError(
                    "pyautogui is not available (install voice-agent[desktop]; needs a display): "
                    f"{type(e).__name__}: {e}"
                ) from e
            pyautogui.FAILSAFE = True
            pyautogui.PAUSE = self.pause_s
            self._pg = pyautogui
        return self._pg

    def clear_failsafe(self) -> None:
        self.failsafe_tripped = False

    # ---- stop -------------------------------------------------------------------------
    def cancel(self) -> None:
        """Interrupt the running action (and anything started in this generation) at its next
        checkpoint. Thread safe."""
        self._cancel.set()

    def reset(self) -> None:
        """Start a new cancel generation for the next actions; earlier ones stay cancelled."""
        if self._cancel.is_set():
            self._cancel = threading.Event()

    def wait_idle(self, timeout: float) -> bool:
        """Block until no action holds the lock (True), or `timeout` seconds pass (False)."""
        if not self._lock.acquire(timeout=max(0.0, timeout)):
            return False
        self._lock.release()
        return True

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def _token(self) -> threading.Event:
        return getattr(self._active, "token", None) or self._cancel

    def _checkpoint(self, progress: str = "") -> None:
        if self._token().is_set():
            raise ActionCancelled("stopped by the user" + (f" {progress}" if progress else ""))

    # ---- entry point --------------------------------------------------------------
    async def run(self, action: Action, point: tuple[int, int] | None = None,
                  point2: tuple[int, int] | None = None) -> str:
        kind = action.kind
        if kind in NOT_EXECUTED_KINDS:
            raise ActionError(f"{kind} is not executed by the desktop executor")
        if kind in POINTER_KINDS and kind != "scroll" and point is None:
            raise ActionError(f"{kind} needs a target point (element id or coordinates)")
        if kind == "drag" and point2 is None:
            raise ActionError("drag needs an end point")
        if kind == "wait":
            return await self._wait(action)
        handler = getattr(self, f"_do_{kind}", None)
        if handler is None:
            raise ActionError(f"unsupported action: {kind}")
        token = self._cancel  # this action's generation, fixed now (not when the thread gets the lock)
        return await asyncio.to_thread(self._run_locked, kind, handler, action, point, point2, token)

    def _run_locked(self, kind: str, handler: Callable[..., str], action: Action,
                    point: tuple[int, int] | None, point2: tuple[int, int] | None,
                    token: threading.Event) -> str:
        with self._lock:
            self._active.token = token
            try:
                self._checkpoint("before it started")
                if self.platform == "win32" and kind in WIN_INPUT_KINDS:
                    self.win_input_check()  # an administrator window would drop our input (UIPI)
                return handler(action, point, point2)
            except ActionError:
                raise
            except Exception as e:
                if type(e).__name__ == "FailSafeException":
                    self.failsafe_tripped = True
                    raise FailSafeTriggered("fail-safe triggered (mouse in a screen corner): stopped") from e
                raise ActionError(f"{kind} failed: {type(e).__name__}: {e}") from e
            finally:
                self._active.token = None

    async def _wait(self, action: Action) -> str:
        ms = 1000 if action.amount is None else max(0, int(action.amount))
        ms = min(ms, MAX_WAIT_MS)
        await asyncio.sleep(ms / 1000)
        return f"waited {ms} ms"

    # ---- pointer --------------------------------------------------------------------
    @staticmethod
    def _xy(p: tuple[int, int]) -> tuple[int, int]:
        return int(round(p[0])), int(round(p[1]))

    def _do_click(self, action: Action, point, point2) -> str:
        x, y = self._xy(point)
        self.pg.click(x, y)
        return f"clicked at ({x}, {y})"

    def _do_double_click(self, action: Action, point, point2) -> str:
        x, y = self._xy(point)
        self.pg.doubleClick(x, y)
        return f"double-clicked at ({x}, {y})"

    def _do_right_click(self, action: Action, point, point2) -> str:
        x, y = self._xy(point)
        self.pg.rightClick(x, y)
        return f"right-clicked at ({x}, {y})"

    def _do_move(self, action: Action, point, point2) -> str:
        x, y = self._xy(point)
        self.pg.moveTo(x, y, 0.15)
        return f"moved to ({x}, {y})"

    def _do_drag(self, action: Action, point, point2) -> str:
        """mouseDown / stepped moveTo / mouseUp (more reliable than dragTo on macOS). The move is
        split into DRAG_STEPS segments with a cancel check between them; the button is always
        released, also when stopped midway."""
        x, y = self._xy(point)
        x2, y2 = self._xy(point2)
        pg = self.pg
        pg.moveTo(x, y)
        pg.mouseDown(button="left")
        try:
            for i in range(1, DRAG_STEPS + 1):
                self._checkpoint("mid-drag (the mouse button was released)")
                pg.moveTo(round(x + (x2 - x) * i / DRAG_STEPS), round(y + (y2 - y) * i / DRAG_STEPS),
                          DRAG_DURATION_S / DRAG_STEPS)
        finally:
            pg.mouseUp(button="left")
        return f"dragged from ({x}, {y}) to ({x2}, {y2})"

    def _do_scroll(self, action: Action, point, point2) -> str:
        amount = 3 if action.amount is None else int(action.amount)
        if amount == 0:
            return "scrolled 0"
        units = -amount * SCROLL_UNITS[self.platform]  # model: +down; pyautogui: +up
        if point is not None:
            x, y = self._xy(point)
            self.pg.scroll(units, x, y)
        else:
            self.pg.scroll(units)
        return f"scrolled {'down' if amount > 0 else 'up'} {abs(amount)}"

    # ---- keyboard -----------------------------------------------------------------
    def _key_names(self, keys: list[str]) -> list[str]:
        """Validate with the shared canonical key table (DECISIONS D1: one function for the
        gate and the executor) and map to pyautogui names. Unknown keys are an ActionError."""
        unknown = tuple(c for c in (getattr(keymod, "KeyNameError", None), getattr(keymod, "UnknownKey", None)) if c)
        try:
            canonical = getattr(keymod, "canonical_keys", None)
            if canonical is not None:
                canonical(keys)
            names = keymod.normalize_combo(keys, self.platform)
        except unknown as e:
            raise ActionError(str(e) if "unknown key" in str(e).lower() else f"unknown key: {e}") from e
        self._check_keys(names)
        return names

    def _check_keys(self, names: list[str]) -> None:
        pg = self.pg
        known = getattr(pg, "KEYBOARD_KEYS", None)
        bad = [n for n in names if known and n not in known]
        if self.platform == "darwin":
            # pyautogui's mac table maps some valid names to None and then silently does nothing.
            mapping = getattr(getattr(pg, "platformModule", None), "keyboardMapping", None)
            if isinstance(mapping, dict):
                bad += [n for n in names if n not in bad and mapping.get(n) is None]
        if bad:
            raise ActionError(f"unknown key(s): {', '.join(bad)}")

    def _hotkey(self, names: list[str]) -> None:
        """Press a chord key by key with a cancel check between key-downs; whatever was
        pressed is released (in reverse order) even when stopped or failing midway."""
        pg = self.pg
        pressed: list[str] = []
        try:
            for name in names:
                self._checkpoint("before finishing the key combination (nothing was sent)")
                selfkeys.expect([name])  # X11: our own keys must not fire our hotkeys
                pg.keyDown(name)
                pressed.append(name)
        finally:
            for name in reversed(pressed):
                pg.keyUp(name)

    def _do_key(self, action: Action, point, point2) -> str:
        if not action.keys:
            raise ActionError("key needs at least one key name")
        names = self._key_names(action.keys)
        if len(names) == 1:
            selfkeys.expect(names)
            self.pg.press(names[0])
        else:
            self._hotkey(names)
        return "pressed " + "+".join(names)

    def _press_paste(self) -> None:
        self._hotkey([keymod.primary_modifier(self.platform), "v"])

    def _paste_generic(self, text: str) -> str:
        try:
            import pyperclip  # noqa: PLC0415
        except Exception as e:
            raise ActionError(f"pyperclip is not available for pasting text: {e}") from e
        try:
            previous = pyperclip.paste()
        except Exception:
            previous = None
        try:
            pyperclip.copy(text)
        except Exception as e:
            raise ActionError(f"could not set the clipboard: {e}") from e
        try:
            time.sleep(0.05)
            self._press_paste()
            time.sleep(0.25)
        finally:
            if previous is not None:
                try:
                    pyperclip.copy(previous)
                except Exception:
                    pass
        return f"pasted {len(text)} characters"

    def _paste(self, text: str) -> str:
        if self.platform == "darwin":
            from voice_agent.actions import mac  # noqa: PLC0415

            return mac.paste_text(text, self._press_paste)
        if self.platform == "win32":  # Win32 clipboard, kept out of Clipboard History (Win+V)
            from voice_agent.actions import windows as winact  # noqa: PLC0415

            return winact.paste_text(text, self._press_paste)
        return self._paste_generic(text)

    #: Linux probes, replaceable in tests: is a terminal in front / can we use the clipboard?
    front_is_terminal: Callable[[], bool] = staticmethod(_linux_front_is_terminal)
    #: Windows: raises ActionError when an elevated window is in front (replaceable in tests).
    win_input_check: Callable[[], None] = staticmethod(_win_input_check)
    clipboard_available: Callable[[], bool] = staticmethod(_clipboard_available)

    def _keys_only(self) -> bool:
        """Linux: type key by key even text that would be pasted (see the module docstring)."""
        if self.platform != "linux":
            return False
        return self.front_is_terminal() or not self.clipboard_available()

    def _do_type(self, action: Action, point, point2) -> str:
        text = action.text
        if not text:
            raise ActionError("type needs text")
        if self.platform == "win32" and _win_unicode_typable(text) and _win_unicode_available():
            return self._type_keys(text)  # SendInput Unicode: no clipboard, any keyboard layout
        if _needs_paste(text) and not self._keys_only():
            return self._paste(text)
        return self._type_keys(text)

    def _type_keys(self, text: str) -> str:
        """Key by key in chunks with a stop check between them; a newline is Enter and a tab is
        Tab; non-ASCII runs go through xdotool (Linux)."""
        pg = self.pg
        done = 0
        for run in re.findall(r"\r\n|[\r\n\t]|[ -~]+|[^ -~\r\n\t]+", text):
            if run in ("\r\n", "\n", "\r", "\t"):
                self._checkpoint(f"after typing {done} of {len(text)} characters")
                selfkeys.expect(["tab" if run == "\t" else "enter"])
                pg.press("tab" if run == "\t" else "enter")
            elif run.isascii():
                for i in range(0, len(run), TYPE_CHUNK):
                    self._checkpoint(f"after typing {done + i} of {len(text)} characters")
                    selfkeys.expect_text(run[i:i + TYPE_CHUNK])
                    pg.write(run[i:i + TYPE_CHUNK], interval=TYPE_INTERVAL_S)
            else:
                for i in range(0, len(run), TYPE_CHUNK):
                    self._checkpoint(f"after typing {done + i} of {len(text)} characters")
                    self._type_unicode(run[i:i + TYPE_CHUNK])
            done += len(run)
        return f"typed {len(text)} characters"

    def _type_unicode(self, text: str) -> None:
        if self.platform == "win32":
            from voice_agent.actions import windows as winact  # noqa: PLC0415

            winact.type_unicode(text)
            return
        tool = shutil.which("xdotool") if self.platform == "linux" else None
        if tool is None:
            raise ActionError("typing non-ASCII text needs the clipboard (install xclip or xsel) or xdotool")
        cp = subprocess.run([tool, "type", "--delay", "12", "--", text], capture_output=True, text=True,
                            timeout=30)
        if cp.returncode != 0:
            raise ActionError(f"xdotool type failed: {(cp.stderr or '').strip()[:200]}")

    # ---- apps, urls, scripts ----------------------------------------------------------
    def _do_open_app(self, action: Action, point, point2) -> str:
        name = validate_app_name(action.text)
        if self.platform == "darwin":
            from voice_agent.actions import mac  # noqa: PLC0415

            return mac.open_app(name)
        if self.platform == "win32":  # known names, the Start menu, App Paths; never a shell
            from voice_agent.actions import windows as winact  # noqa: PLC0415

            return winact.open_app(name)
        desktop_id = find_desktop_entry(name)
        if desktop_id is None:
            raise ActionError(f"open app: no installed application named {name!r} was found")
        launcher = shutil.which("gtk-launch")
        if launcher:
            args = [launcher, desktop_id]
        elif shutil.which("gio"):
            path = next((d / desktop_id for d in _xdg_app_dirs() if (d / desktop_id).exists()), None)
            if path is None:
                raise ActionError(f"open app: could not locate {desktop_id}")
            args = ["gio", "launch", str(path)]
        else:
            raise ActionError("open app: neither gtk-launch nor gio is installed")
        try:
            subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        except OSError as e:
            raise ActionError(f"open app {name!r} failed: {e}") from e
        return f"opened {name}"

    def _do_open_url(self, action: Action, point, point2) -> str:
        url = validate_url(action.text)
        if self.platform == "darwin":
            from voice_agent.actions import mac  # noqa: PLC0415

            return mac.open_url(url)
        if self.platform == "win32":
            from voice_agent.actions import windows as winact  # noqa: PLC0415

            return winact.open_url(url)
        opener = shutil.which("xdg-open")
        if not opener:
            raise ActionError("open url: xdg-open is not installed")
        try:
            subprocess.Popen([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        except OSError as e:
            raise ActionError(f"open url failed: {e}") from e
        return f"opened {url}"

    def _do_applescript(self, action: Action, point, point2) -> str:
        if self.platform != "darwin":
            raise ActionError("applescript is only available on macOS")
        from voice_agent.actions import mac  # noqa: PLC0415

        return mac.run_applescript(action.text or "", cancel=self._token())

    def _do_shortcut(self, action: Action, point, point2) -> str:
        if self.platform != "darwin":
            raise ActionError("Shortcuts are only available on macOS")
        from voice_agent.actions import mac  # noqa: PLC0415

        return mac.run_shortcut(action.text or "", cancel=self._token())
