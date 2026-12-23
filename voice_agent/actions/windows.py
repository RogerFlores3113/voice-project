"""Windows helpers for the desktop executor: open apps and URLs, the clipboard, Unicode typing,
and the UIPI (administrator window) check.

All functions are blocking (call them through ``asyncio.to_thread``) and raise ``ActionError``
with a message the model can read. Nothing goes through a shell: ``cmd /c start`` is never
used, so app names can't smuggle shell syntax.

* ``open_app(name)``: a short table of well-known names (Notepad, Calculator, Settings...),
  then the Start menu's own list (``Get-StartApps``, which covers desktop and Store apps) launched
  through ``explorer.exe shell:AppsFolder\\<AppID>``, then an executable registered under App
  Paths ("chrome", "winword"). PATH and System32 are never searched with a model-given name,
  so a name like "logoff" can't run a system tool.
* ``open_url(url)``: only http, https and mailto (checked again here), through ``ShellExecute``.
* ``paste_text``: puts text on the clipboard marked to stay out of Clipboard History (Win+V) and
  the cloud clipboard (``ExcludeClipboardContentFromMonitorProcessing`` /
  ``CanIncludeInClipboardHistory = 0``), presses the paste key, then restores the previous
  text. As on macOS, only text survives the round trip (an image on the clipboard is lost).
* ``type_unicode``: types any text with ``SendInput(KEYEVENTF_UNICODE)``, independent of the
  keyboard layout and without the clipboard; the executor uses it for single-line non-ASCII.
* ``check_input_allowed()``: refuses input when the window in front belongs to an elevated
  process and we are not elevated (Windows would silently drop the input).
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

from voice_agent.actions.base import ActionError

log = logging.getLogger("voice_agent.actions")

ALLOWED_URL_SCHEMES = ("http", "https", "mailto")
START_APPS_TTL_S = 120.0
POWERSHELL_TIMEOUT_S = 20.0
CLIPBOARD_RETRIES = 10
CREATE_NO_WINDOW = 0x08000000

#: Well-known names -> what to launch (an executable on PATH / App Paths, or a URI).
KNOWN_APPS: dict[str, str] = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe", "calc": "calc.exe",
    "paint": "mspaint.exe", "mspaint": "mspaint.exe",
    "file explorer": "explorer.exe", "explorer": "explorer.exe", "windows explorer": "explorer.exe",
    "settings": "ms-settings:", "windows settings": "ms-settings:",
    "task manager": "taskmgr.exe", "taskmgr": "taskmgr.exe",
    "command prompt": "cmd.exe", "cmd": "cmd.exe",
    "powershell": "powershell.exe", "windows powershell": "powershell.exe", "pwsh": "pwsh.exe",
    "windows terminal": "wt.exe", "terminal": "wt.exe",
    "registry editor": "regedit.exe", "regedit": "regedit.exe",
    "control panel": "control.exe",
    "snipping tool": "ms-screenclip:",
    "microsoft edge": "msedge", "edge": "msedge",
    "google chrome": "chrome", "chrome": "chrome",
    "firefox": "firefox", "mozilla firefox": "firefox",
    "word": "winword", "microsoft word": "winword",
    "excel": "excel", "microsoft excel": "excel",
    "powerpoint": "powerpnt", "microsoft powerpoint": "powerpnt",
    "outlook": "outlook", "microsoft outlook": "outlook", "classic outlook": "outlook",
    "new outlook": "olk", "outlook (new)": "olk",
    "visual studio code": "code", "vs code": "code", "vscode": "code", "code": "code",
}


# ---- process plumbing (replaceable in tests) -----------------------------------------------------

def _run(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                          creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
                          stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")


def _popen(args: list[str]) -> Any:
    return subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL, close_fds=True)


def _system32() -> str:
    root = os.environ.get("SystemRoot") or os.environ.get("windir") or r"C:\Windows"
    return os.path.join(root, "System32")


def _shell_execute(target: str, cwd: str | None = None) -> None:
    """ShellExecuteW(open, target) from `cwd` (System32 by default). Raises OSError."""
    import ctypes  # noqa: PLC0415

    shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    rc = shell32.ShellExecuteW(None, "open", target, None, cwd or _system32(), 1)
    if rc is None or int(rc) <= 32:  # documented: > 32 means success
        raise OSError(f"ShellExecute returned {rc}")


# Indirections so tests can replace them without touching subprocess / ctypes.
runner: Callable[[list[str], float], Any] = _run
launcher: Callable[[list[str]], Any] = _popen
shell_execute: Callable[..., None] = _shell_execute


# ---- open_app ------------------------------------------------------------------------------------

_start_cache: dict[str, Any] = {"at": 0.0, "apps": []}
_start_lock = threading.Lock()


def parse_start_apps(raw: str) -> list[tuple[str, str]]:
    """``Get-StartApps | ConvertTo-Json`` output -> [(name, AppID)]. A single app is a dict."""
    try:
        data = json.loads(raw or "[]")
    except ValueError:
        return []
    if isinstance(data, dict):
        data = [data]
    out = []
    for item in data if isinstance(data, list) else []:
        if isinstance(item, dict):
            name, app_id = item.get("Name"), item.get("AppID")
            if isinstance(name, str) and isinstance(app_id, str) and name and app_id:
                out.append((name, app_id))
    return out


def start_apps(refresh: bool = False) -> list[tuple[str, str]]:
    """The Start menu's apps (desktop shortcuts and Store apps), cached for a couple of minutes."""
    with _start_lock:
        if not refresh and _start_cache["apps"] and time.monotonic() - _start_cache["at"] < START_APPS_TTL_S:
            return list(_start_cache["apps"])
    try:
        cp = runner(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                     "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                     "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"],
                    POWERSHELL_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as e:
        log.debug("Get-StartApps failed: %s", e)
        return []
    apps = parse_start_apps(getattr(cp, "stdout", "") or "") if getattr(cp, "returncode", 1) == 0 else []
    with _start_lock:
        _start_cache.update(at=time.monotonic(), apps=apps)
    return apps


def best_start_app(name: str, apps: list[tuple[str, str]]) -> tuple[str, str] | None:
    """Exact name (case-insensitive), then a name starting with it, then one containing it as a
    whole word. Shorter names win ties ("Word" over "WordPad" for a prefix "wor")."""
    want = " ".join(name.split()).casefold()
    if not want:
        return None
    exact = [a for a in apps if a[0].casefold() == want]
    if exact:
        return exact[0]
    prefix = sorted((a for a in apps if a[0].casefold().startswith(want + " ") or
                     a[0].casefold().startswith(want)), key=lambda a: len(a[0]))
    if prefix:
        return prefix[0]
    word = re.compile(r"\b" + re.escape(want) + r"\b")
    contains = sorted((a for a in apps if word.search(a[0].casefold())), key=lambda a: len(a[0]))
    return contains[0] if contains else None


def _launch_app_id(app_id: str) -> None:
    launcher([os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "explorer.exe"),
              f"shell:AppsFolder\\{app_id}"])


def open_app(name: str) -> str:
    """Open an app by name (validated by the executor). Raises ActionError when nothing matches."""
    key = " ".join(name.split()).casefold()
    target = KNOWN_APPS.get(key)
    if target is not None:
        try:
            shell_execute(target)  # an executable on PATH / App Paths, or a fixed ms-settings: URI
            return f"opened {name}"
        except OSError as e:
            log.debug("known app %s via %s failed: %s; trying the Start menu", name, target, e)
    match = best_start_app(name, start_apps())
    if match is not None:
        try:
            _launch_app_id(match[1])
        except OSError as e:
            raise ActionError(f"open app {name!r} failed: {e}") from e
        return f"opened {match[0]}"
    path = app_paths_lookup(name)  # registered apps only ("chrome", "winword", "notepad++")
    if path is None:
        raise ActionError(f"open app: no installed application named {name!r} was found")
    try:
        launcher([path])
    except OSError as e:
        raise ActionError(f"open app {name!r} failed: {e}") from e
    return f"opened {name}"


def _read_app_paths(exe: str) -> str | None:
    import winreg  # noqa: PLC0415

    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe}") as k:
                value, _ = winreg.QueryValueEx(k, "")
                if isinstance(value, str) and value.strip():
                    return os.path.expandvars(value.strip().strip('"'))
        except OSError:
            continue
    return None


#: Registry reader (replaceable in tests).
app_paths_reader: Callable[[str], str | None] = _read_app_paths


def app_paths_lookup(name: str) -> str | None:
    """The executable registered under App Paths for `name` (``name.exe``), or None. Unlike PATH
    or ShellExecute's search this never reaches System32 tools such as logoff.exe."""
    exe = name.strip()
    if not exe.lower().endswith(".exe"):
        exe += ".exe"
    try:
        return app_paths_reader(exe)
    except Exception:
        return None


# ---- open_url -----------------------------------------------------------------------------------

def open_url(url: str) -> str:
    """Open an http(s) or mailto URL with its default handler."""
    scheme = urlparse(url).scheme.lower()
    if scheme not in ALLOWED_URL_SCHEMES:
        raise ActionError(f"open_url: scheme {scheme or '(none)'!r} is not allowed (only http, https, mailto)")
    try:
        shell_execute(url)
    except OSError as e:
        raise ActionError(f"open url failed: {e}") from e
    return f"opened {url}"


# ---- clipboard ----------------------------------------------------------------------------------

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


class Clipboard:
    """Win32 clipboard through ctypes. ``get_text`` / ``set_text`` raise ActionError."""

    def __init__(self) -> None:
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        self.ct, self.wt = ctypes, wintypes
        self.u = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        self.u.OpenClipboard.argtypes = [wintypes.HWND]
        self.u.GetClipboardData.restype = wintypes.HANDLE
        self.u.GetClipboardData.argtypes = [wintypes.UINT]
        self.u.SetClipboardData.restype = wintypes.HANDLE
        self.u.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        self.u.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
        self.u.RegisterClipboardFormatW.restype = wintypes.UINT
        self.u.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        self.k.GlobalAlloc.restype = wintypes.HGLOBAL
        self.k.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        self.k.GlobalLock.restype = ctypes.c_void_p
        self.k.GlobalLock.argtypes = [wintypes.HGLOBAL]
        self.k.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        self.k.GlobalFree.argtypes = [wintypes.HGLOBAL]

    def _open(self) -> None:
        for _ in range(CLIPBOARD_RETRIES):  # another app may hold it for a moment
            if self.u.OpenClipboard(None):
                return
            time.sleep(0.02)
        raise ActionError("the clipboard is busy (another app has it open)")

    def get_text(self) -> str | None:
        if not self.u.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return None
        self._open()
        try:
            h = self.u.GetClipboardData(CF_UNICODETEXT)
            if not h:
                return None
            p = self.k.GlobalLock(h)
            if not p:
                return None
            try:
                return self.ct.wstring_at(p)
            finally:
                self.k.GlobalUnlock(h)
        finally:
            self.u.CloseClipboard()

    def _alloc(self, data: bytes) -> Any:
        h = self.k.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h:
            raise ActionError("could not allocate clipboard memory")
        p = self.k.GlobalLock(h)
        self.ct.memmove(p, data, len(data))
        self.k.GlobalUnlock(h)
        return h

    def set_text(self, text: str, private: bool = True) -> None:
        """Replace the clipboard with `text`. ``private`` keeps it out of Clipboard History and
        the cloud clipboard."""
        self._open()
        try:
            self.u.EmptyClipboard()
            h = self._alloc((text + "\0").encode("utf-16-le"))
            if not self.u.SetClipboardData(CF_UNICODETEXT, h):
                self.k.GlobalFree(h)
                raise ActionError("could not set the clipboard")
            if private:
                for fmt, payload in (("ExcludeClipboardContentFromMonitorProcessing", b"\0\0\0\0"),
                                     ("CanIncludeInClipboardHistory", b"\0\0\0\0"),
                                     ("CanUploadToCloudClipboard", b"\0\0\0\0")):
                    try:
                        cf = self.u.RegisterClipboardFormatW(fmt)
                        if cf:
                            hp = self._alloc(payload)
                            if not self.u.SetClipboardData(cf, hp):
                                self.k.GlobalFree(hp)
                    except Exception as e:  # the text is set; privacy flags are best effort
                        log.debug("clipboard flag %s not set: %s", fmt, e)
        finally:
            self.u.CloseClipboard()


class PyperclipBoard:
    """pyperclip fallback with the same interface (used only when the Win32 API can't be loaded)."""

    @staticmethod
    def _mod() -> Any:
        try:
            import pyperclip  # noqa: PLC0415
        except Exception as e:
            raise ActionError(f"no clipboard is available for pasting text: {e}") from e
        return pyperclip

    def get_text(self) -> str | None:
        try:
            return self._mod().paste()
        except ActionError:
            raise
        except Exception:
            return None

    def set_text(self, text: str, private: bool = True) -> None:
        try:
            self._mod().copy(text)
        except ActionError:
            raise
        except Exception as e:
            raise ActionError(f"could not set the clipboard: {e}") from e


_clipboard: Any = None


def clipboard() -> Any:
    """The Win32 clipboard, or the pyperclip fallback when the Win32 API can't be loaded."""
    global _clipboard
    if _clipboard is None:
        try:
            return_value: Any = Clipboard()
        except Exception as e:
            log.debug("Win32 clipboard unavailable (%s); using pyperclip", e)
            return PyperclipBoard()
        _clipboard = return_value
    return _clipboard


def unicode_input_available() -> bool:
    """True when SendInput can be called (always on Windows)."""
    import ctypes  # noqa: PLC0415

    return hasattr(ctypes, "windll")


def paste_text(text: str, press_paste: Callable[[], None], settle_s: float = 0.25,
               board: Any = None) -> str:
    """Put `text` on the clipboard (kept out of Clipboard History), call `press_paste()`
    (ctrl+v), then restore the previous clipboard text."""
    cb = board or clipboard()
    try:
        previous = cb.get_text()
    except ActionError:
        previous = None
    cb.set_text(text, private=True)
    try:
        time.sleep(0.05)
        press_paste()
        time.sleep(settle_s)  # let the target app read the clipboard before we restore it
    finally:
        if previous is not None:
            try:
                cb.set_text(previous, private=False)
            except ActionError:
                pass
    return f"pasted {len(text)} characters"


# ---- Unicode typing -----------------------------------------------------------------------------

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004


def unicode_events(text: str) -> list[tuple[int, int]]:
    """(UTF-16 code unit, flags) pairs for SendInput: a down and an up per unit (characters
    outside the BMP become surrogate pairs, which is what KEYEVENTF_UNICODE expects)."""
    data = text.encode("utf-16-le")
    out: list[tuple[int, int]] = []
    for i in range(0, len(data), 2):
        unit = int.from_bytes(data[i:i + 2], "little")
        out += [(unit, KEYEVENTF_UNICODE), (unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)]
    return out


def type_unicode(text: str, send: Callable[[list[tuple[int, int]]], int] | None = None) -> None:
    """Type `text` with SendInput(KEYEVENTF_UNICODE). Raises ActionError when input was blocked."""
    events = unicode_events(text)
    if not events:
        return
    sender = send or _send_unicode
    sent = sender(events)
    if sent != len(events):
        raise ActionError("Windows blocked the typed input (is an administrator window or the lock "
                          "screen in front?)")


def _send_unicode(events: list[tuple[int, int]]) -> int:
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    arr = (INPUT * len(events))()
    for i, (unit, flags) in enumerate(events):
        arr[i].type = 1  # INPUT_KEYBOARD
        arr[i].u.ki = KEYBDINPUT(0, unit, flags, 0, 0)
    return int(ctypes.windll.user32.SendInput(len(events), arr, ctypes.sizeof(INPUT)))  # type: ignore[attr-defined]


# ---- UIPI ---------------------------------------------------------------------------------------

def check_input_allowed(api: Any = None) -> None:
    """Raise ActionError when the window in front belongs to an elevated process and this
    process is not elevated: Windows (UIPI) would drop the click or key without an error."""
    from voice_agent.screen import windows as winmod  # noqa: PLC0415

    info = winmod.frontmost_window(api)
    if info is not None and winmod.input_blocked(info.pid, api):
        raise ActionError(winmod.UIPI_MESSAGE.format(app=info.name or "The window in front"))
