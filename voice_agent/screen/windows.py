"""Windows window and process helpers: frontmost app, the app behind, reliable activation.

The Windows counterpart of the frontmost-app half of ``actions/mac.py`` plus ``screen/macos.py``:

* ``frontmost_app() -> (name, pid)``, ``frontmost_window()`` (adds title and hwnd),
  ``front_window_title(pid)``, ``app_behind(skip_pids)`` and ``activate_app(name_or_pid)``,
  wired into the runtime's focus pin (D7) and target tracking (D4) the same way as on macOS.
* The process-wide ``TRACKER`` is the same ``TargetTracker`` the macOS code uses (it is plain
  Python), so the CLI's terminal pids registered by the runtime are skipped here too.

Windows quirks handled here:

* **UWP / packaged apps** (Calculator, Settings, Photos...) show their window through
  ``ApplicationFrameHost.exe``. The real app is the child ``Windows.UI.Core.CoreWindow`` with a
  different pid; ``resolve_app`` reports that process (``CalculatorApp``, ``SystemSettings``).
* **Cloaked windows** (suspended UWP apps, other virtual desktops) are "visible" to
  ``IsWindowVisible`` but not on screen; ``DwmGetWindowAttribute(DWMWA_CLOAKED)`` filters them.
* **SetForegroundWindow restrictions**: a background process may not steal focus. Activation
  tries, in order: plain ``SetForegroundWindow``; ``AttachThreadInput`` to the foreground
  thread with ``BringWindowToTop``; and the double Alt tap (AutoHotkey's trick: any key event
  unlocks the foreground lock, and tapping Alt twice leaves no menu activated). A minimized
  window is restored first. Success is verified by reading the foreground window again.
* **UIPI**: a window of an elevated (administrator) process ignores input from a non-elevated
  agent, and global hotkeys do not see keys while it is in front. ``input_blocked(pid)`` says
  when that is the case so the executor and runtime can say so instead of failing silently.

App names are process names without ``.exe`` ("Notepad", "WindowsTerminal", "olk", "Code"),
which is also what the safety patterns list. Nothing is imported at module import time; every
function takes an optional ``api`` (``Win32`` or a test fake).
"""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from voice_agent.screen.macos import TRACKER, TargetTracker  # noqa: F401  (shared tracker)

log = logging.getLogger("voice_agent.screen")

FRAME_HOST = "applicationframehost"
#: Window classes that are never an app window (desktop, taskbar, IME helpers...).
SHELL_CLASSES = frozenset({
    "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow",
    "IME", "MSCTFIME UI", "tooltips_class32", "Windows.UI.Core.CoreWindow", "ForegroundStaging",
    "MultitaskingViewFrame", "XamlExplorerHostIslandWindow", "TopLevelWindowForOverflowXamlIsland",
})
#: Processes where the parent chain of a CLI turn stops (the shell, services, session hosts).
CHAIN_STOP = frozenset({
    "explorer.exe", "svchost.exe", "services.exe", "wininit.exe", "winlogon.exe", "sihost.exe",
    "runtimebroker.exe", "userinit.exe", "smss.exe", "csrss.exe", "system", "dllhost.exe",
})
MAX_CHAIN = 12
POLL_S = 0.05

WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000
WS_POPUP = 0x80000000
SW_RESTORE = 9
SW_SHOW = 5
GW_OWNER = 4
GA_ROOTOWNER = 3
GWL_STYLE = -16
GWL_EXSTYLE = -20
WM_CLOSE = 0x0010
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
VK_MENU = 0x12
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION = 20
ERROR_ACCESS_DENIED = 5
TH32CS_SNAPPROCESS = 0x00000002
WDA_NONE = 0x0
WDA_MONITOR = 0x1
WDA_EXCLUDEFROMCAPTURE = 0x11
HWND_TOPMOST = -1
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_FRAMECHANGED = 0x0001, 0x0002, 0x0010, 0x0020


def stem(exe: str | None) -> str:
    """"C:\\...\\Notepad.exe" -> "Notepad"."""
    n = (exe or "").replace("/", "\\").rsplit("\\", 1)[-1]
    return n[:-4] if n.lower().endswith(".exe") else n


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    name: str
    pid: int
    title: str


# ---- the native API ----------------------------------------------------------------------------

class Win32:
    """Thin ctypes wrapper over the user32/kernel32/dwmapi/advapi32 calls used here. Every method
    swallows errors and returns a neutral value; tests replace the whole object with a fake."""

    def __init__(self) -> None:
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        self.ct = ctypes
        self.wt = wintypes
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        self.advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
        try:
            self.dwmapi = ctypes.WinDLL("dwmapi")  # type: ignore[attr-defined]
        except OSError:
            self.dwmapi = None
        u, k, w = self.user32, self.kernel32, wintypes
        self.WNDENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        u.GetForegroundWindow.restype = w.HWND
        u.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
        u.GetWindowThreadProcessId.restype = w.DWORD
        u.GetWindowTextLengthW.argtypes = [w.HWND]
        u.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
        u.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
        u.IsWindowVisible.argtypes = [w.HWND]
        u.IsIconic.argtypes = [w.HWND]
        u.IsWindow.argtypes = [w.HWND]
        u.GetWindow.argtypes = [w.HWND, w.UINT]
        u.GetWindow.restype = w.HWND
        u.GetAncestor.argtypes = [w.HWND, w.UINT]
        u.GetAncestor.restype = w.HWND
        u.EnumWindows.argtypes = [self.WNDENUMPROC, w.LPARAM]
        u.EnumChildWindows.argtypes = [w.HWND, self.WNDENUMPROC, w.LPARAM]
        u.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
        u.SetForegroundWindow.argtypes = [w.HWND]
        u.BringWindowToTop.argtypes = [w.HWND]
        u.ShowWindow.argtypes = [w.HWND, ctypes.c_int]
        u.AttachThreadInput.argtypes = [w.DWORD, w.DWORD, w.BOOL]
        u.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
        u.SendMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
        u.SendMessageW.restype = ctypes.c_ssize_t
        u.SetWindowDisplayAffinity.argtypes = [w.HWND, w.DWORD]
        u.SetWindowPos.argtypes = [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.UINT]
        u.MoveWindow.argtypes = [w.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.BOOL]
        u.IsZoomed.argtypes = [w.HWND]
        self._get_long = getattr(u, "GetWindowLongPtrW", None) or u.GetWindowLongW
        self._set_long = getattr(u, "SetWindowLongPtrW", None) or u.SetWindowLongW
        self._get_long.argtypes = [w.HWND, ctypes.c_int]
        self._get_long.restype = ctypes.c_ssize_t
        self._set_long.argtypes = [w.HWND, ctypes.c_int, ctypes.c_ssize_t]
        self._set_long.restype = ctypes.c_ssize_t
        k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        k.OpenProcess.restype = w.HANDLE
        k.CloseHandle.argtypes = [w.HANDLE]
        k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
        k.GetCurrentThreadId.restype = w.DWORD
        self.advapi32.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
        self.advapi32.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD,
                                                      ctypes.POINTER(w.DWORD)]

    # -- windows
    @staticmethod
    def _h(hwnd: Any) -> int:
        return int(hwnd or 0)

    def foreground(self) -> int:
        return self._h(self.user32.GetForegroundWindow())

    def window_pid(self, hwnd: int) -> int:
        pid = self.wt.DWORD(0)
        self.user32.GetWindowThreadProcessId(hwnd, self.ct.byref(pid))
        return int(pid.value)

    def window_thread(self, hwnd: int) -> int:
        return int(self.user32.GetWindowThreadProcessId(hwnd, None))

    def title(self, hwnd: int) -> str:
        n = self.user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return ""
        buf = self.ct.create_unicode_buffer(n + 1)
        self.user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value

    def class_name(self, hwnd: int) -> str:
        buf = self.ct.create_unicode_buffer(256)
        self.user32.GetClassNameW(hwnd, buf, 256)
        return buf.value

    def is_window(self, hwnd: int) -> bool:
        return bool(self.user32.IsWindow(hwnd))

    def is_visible(self, hwnd: int) -> bool:
        return bool(self.user32.IsWindowVisible(hwnd))

    def is_iconic(self, hwnd: int) -> bool:
        return bool(self.user32.IsIconic(hwnd))

    def is_cloaked(self, hwnd: int) -> bool:
        if self.dwmapi is None:
            return False
        val = self.wt.DWORD(0)
        try:
            hr = self.dwmapi.DwmGetWindowAttribute(self.wt.HWND(hwnd), DWMWA_CLOAKED, self.ct.byref(val),
                                                   self.ct.sizeof(val))
        except Exception:
            return False
        return hr == 0 and val.value != 0

    def style(self, hwnd: int) -> int:
        return int(self._get_long(hwnd, GWL_STYLE)) & 0xFFFFFFFF

    def ex_style(self, hwnd: int) -> int:
        return int(self._get_long(hwnd, GWL_EXSTYLE)) & 0xFFFFFFFF

    def set_ex_style(self, hwnd: int, value: int) -> bool:
        self.ct.set_last_error(0)
        prev = self._set_long(hwnd, GWL_EXSTYLE, value)
        return prev != 0 or self.ct.get_last_error() == 0

    def owner(self, hwnd: int) -> int:
        return self._h(self.user32.GetWindow(hwnd, GW_OWNER))

    def root_owner(self, hwnd: int) -> int:
        return self._h(self.user32.GetAncestor(hwnd, GA_ROOTOWNER)) or hwnd

    def _enum(self, parent: int | None = None) -> list[int]:
        out: list[int] = []

        def cb(h: Any, _lp: Any) -> bool:
            out.append(self._h(h))
            return True
        proc = self.WNDENUMPROC(cb)
        if parent is None:
            self.user32.EnumWindows(proc, 0)
        else:
            self.user32.EnumChildWindows(parent, proc, 0)
        return out

    def top_windows(self) -> list[int]:
        """Top-level windows, front to back (EnumWindows enumerates in Z order)."""
        return self._enum()

    def child_windows(self, hwnd: int) -> list[int]:
        return self._enum(parent=hwnd)

    def rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        """Visible frame (x, y, w, h) in physical pixels: DWM's extended frame bounds (without the
        invisible resize borders of Windows 10/11), else GetWindowRect."""
        r = self.wt.RECT()
        ok = False
        if self.dwmapi is not None:
            try:
                ok = self.dwmapi.DwmGetWindowAttribute(self.wt.HWND(hwnd), DWMWA_EXTENDED_FRAME_BOUNDS,
                                                       self.ct.byref(r), self.ct.sizeof(r)) == 0
            except Exception:
                ok = False
        if not ok and not self.user32.GetWindowRect(hwnd, self.ct.byref(r)):
            return None
        return (r.left, r.top, r.right - r.left, r.bottom - r.top)

    def set_foreground(self, hwnd: int) -> bool:
        return bool(self.user32.SetForegroundWindow(hwnd))

    def bring_to_top(self, hwnd: int) -> bool:
        return bool(self.user32.BringWindowToTop(hwnd))

    def show_window(self, hwnd: int, cmd: int) -> bool:
        return bool(self.user32.ShowWindow(hwnd, cmd))

    def current_thread(self) -> int:
        return int(self.kernel32.GetCurrentThreadId())

    def attach_thread_input(self, a: int, b: int, attach: bool) -> bool:
        return bool(self.user32.AttachThreadInput(a, b, attach))

    def post_close(self, hwnd: int) -> bool:
        return bool(self.user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))

    def get_text(self, hwnd: int) -> str:
        """WM_GETTEXT: the full text of an edit control (classic Notepad's "Edit" child)."""
        n = int(self.user32.SendMessageW(hwnd, WM_GETTEXTLENGTH, 0, 0))
        if n <= 0:
            return ""
        buf = self.ct.create_unicode_buffer(n + 1)
        self.user32.SendMessageW(hwnd, WM_GETTEXT, n + 1, self.ct.cast(buf, self.ct.c_void_p).value)
        return buf.value

    def set_display_affinity(self, hwnd: int, affinity: int) -> bool:
        return bool(self.user32.SetWindowDisplayAffinity(hwnd, affinity))

    def set_topmost(self, hwnd: int) -> bool:
        return bool(self.user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                             SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED))

    def move(self, hwnd: int, x: int, y: int, w: int, h: int) -> bool:
        """MoveWindow in physical pixels (restores a maximized window first)."""
        if self.user32.IsZoomed(hwnd):
            self.user32.ShowWindow(hwnd, SW_RESTORE)
        return bool(self.user32.MoveWindow(hwnd, int(x), int(y), int(w), int(h), True))

    # -- input
    def click(self, x: int, y: int) -> int:
        """A real left click at physical point (x, y): SetCursorPos + SendInput down/up."""
        INPUT, _, MOUSEINPUT = self._input_struct()  # noqa: N806
        self.user32.SetCursorPos(int(x), int(y))
        arr = (INPUT * 2)()
        for i, flag in enumerate((MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)):
            arr[i].type = INPUT_MOUSE
            arr[i].u.mi = MOUSEINPUT(0, 0, 0, flag, 0, 0)
        return int(self.user32.SendInput(2, arr, self.ct.sizeof(INPUT)))

    def _input_struct(self) -> Any:
        ct, w = self.ct, self.wt

        class KEYBDINPUT(ct.Structure):
            _fields_ = [("wVk", w.WORD), ("wScan", w.WORD), ("dwFlags", w.DWORD), ("time", w.DWORD),
                        ("dwExtraInfo", ct.c_size_t)]

        class MOUSEINPUT(ct.Structure):
            _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("mouseData", w.DWORD), ("dwFlags", w.DWORD),
                        ("time", w.DWORD), ("dwExtraInfo", ct.c_size_t)]

        class HARDWAREINPUT(ct.Structure):
            _fields_ = [("uMsg", w.DWORD), ("wParamL", w.WORD), ("wParamH", w.WORD)]

        class _U(ct.Union):
            _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]

        class INPUT(ct.Structure):
            _fields_ = [("type", w.DWORD), ("u", _U)]
        return INPUT, KEYBDINPUT, MOUSEINPUT

    def send_keys(self, events: list[tuple[int, bool, bool]], extra_info: int = 0) -> int:
        """SendInput key events: (virtual key, key_up, extended). Returns how many were sent."""
        INPUT, KEYBDINPUT, _ = self._input_struct()  # noqa: N806
        arr = (INPUT * len(events))()
        for i, (vk, up, ext) in enumerate(events):
            flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if ext else 0)
            scan = int(self.user32.MapVirtualKeyW(vk, 0)) & 0xFF
            arr[i].type = INPUT_KEYBOARD
            arr[i].u.ki = KEYBDINPUT(vk, scan, flags, 0, extra_info)
        return int(self.user32.SendInput(len(events), arr, self.ct.sizeof(INPUT)))

    def zero_mouse_move(self) -> int:
        INPUT, _, MOUSEINPUT = self._input_struct()  # noqa: N806
        arr = (INPUT * 1)()
        arr[0].type = INPUT_MOUSE
        arr[0].u.mi = MOUSEINPUT(0, 0, 0, MOUSEEVENTF_MOVE, 0, 0)
        return int(self.user32.SendInput(1, arr, self.ct.sizeof(INPUT)))

    def alt_tap(self) -> None:
        """Tap (left) Alt twice: unlocks SetForegroundWindow and leaves no menu activated (the
        second tap closes the menu mode the first one opened). Not the extended (right) Alt, which
        is AltGr on many layouts."""
        events = [(VK_MENU, False, False), (VK_MENU, True, False)] * 2
        self.send_keys(events)

    def ensure_queue(self) -> None:
        """Give this thread a message queue (AttachThreadInput fails for a thread without one)."""
        msg = self.wt.MSG()
        self.user32.PeekMessageW(self.ct.byref(msg), None, 0, 0, 0)  # PM_NOREMOVE

    # -- processes
    def process_path(self, pid: int) -> str:
        h = self.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return ""
        try:
            buf = self.ct.create_unicode_buffer(1024)
            size = self.wt.DWORD(1024)
            if self.kernel32.QueryFullProcessImageNameW(h, 0, buf, self.ct.byref(size)):
                return buf.value
        finally:
            self.kernel32.CloseHandle(h)
        return ""

    def process_name(self, pid: int) -> str:
        path = self.process_path(pid)
        if path:
            return path.replace("/", "\\").rsplit("\\", 1)[-1]
        return self.processes().get(pid, (0, ""))[1]

    def processes(self) -> dict[int, tuple[int, str]]:
        """pid -> (parent pid, exe name) from a Toolhelp snapshot."""
        ct, w = self.ct, self.wt

        class PROCESSENTRY32W(ct.Structure):
            _fields_ = [("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("th32ProcessID", w.DWORD),
                        ("th32DefaultHeapID", ct.c_size_t), ("th32ModuleID", w.DWORD),
                        ("cntThreads", w.DWORD), ("th32ParentProcessID", w.DWORD),
                        ("pcPriClassBase", w.LONG), ("dwFlags", w.DWORD), ("szExeFile", w.WCHAR * 260)]
        k = self.kernel32
        k.CreateToolhelp32Snapshot.restype = w.HANDLE
        snap = k.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        out: dict[int, tuple[int, str]] = {}
        if not snap or snap == w.HANDLE(-1).value:
            return out
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ct.sizeof(PROCESSENTRY32W)
            ok = k.Process32FirstW(snap, ct.byref(entry))
            while ok:
                out[int(entry.th32ProcessID)] = (int(entry.th32ParentProcessID), entry.szExeFile)
                ok = k.Process32NextW(snap, ct.byref(entry))
        finally:
            k.CloseHandle(snap)
        return out

    def is_elevated(self, pid: int | None = None) -> bool | None:
        """Token elevation of `pid` (this process when None). True when the token cannot even be
        opened (that is what an elevated process looks like from a non-elevated one); None when
        the process itself cannot be opened."""
        k, a, w, ct = self.kernel32, self.advapi32, self.wt, self.ct
        if pid is None:
            k.GetCurrentProcess.restype = w.HANDLE
            h, close = k.GetCurrentProcess(), False
        else:
            h, close = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid), True
            if not h:
                return None
        try:
            tok = w.HANDLE()
            if not a.OpenProcessToken(h, TOKEN_QUERY, ct.byref(tok)):
                return True if ct.get_last_error() == ERROR_ACCESS_DENIED else None
            try:
                elev = w.DWORD(0)
                size = w.DWORD(0)
                if not a.GetTokenInformation(tok, TOKEN_ELEVATION, ct.byref(elev), ct.sizeof(elev), ct.byref(size)):
                    return None
                return bool(elev.value)
            finally:
                k.CloseHandle(tok)
        finally:
            if close:
                k.CloseHandle(h)


_api: Any = None
_api_lock = threading.Lock()


def get_api() -> Any:
    """The shared ``Win32`` instance (created on first use; raises off Windows)."""
    global _api
    with _api_lock:
        if _api is None:
            _api = Win32()
        return _api


def set_api(api: Any) -> None:
    """Replace the native API (tests)."""
    global _api
    with _api_lock:
        _api = api


def _a(api: Any) -> Any | None:
    if api is not None:
        return api
    if not sys.platform.startswith("win"):
        return _api  # a fake installed with set_api, or None
    try:
        return get_api()
    except Exception as e:
        log.debug("Win32 API unavailable: %s", e)
        return None


# ---- pure logic on top of the API -------------------------------------------------------------

def resolve_app(hwnd: int, api: Any = None) -> tuple[str, int] | None:
    """(process name without .exe, pid) of the app that owns `hwnd`. A UWP frame window
    (ApplicationFrameHost) is resolved to the app process inside it."""
    w = _a(api)
    if w is None or not hwnd:
        return None
    try:
        pid = w.window_pid(hwnd)
        if not pid:
            return None
        name = stem(w.process_name(pid))
        if name.casefold() == FRAME_HOST:
            for child in w.child_windows(hwnd):
                cpid = w.window_pid(child)
                if cpid and cpid != pid:
                    return stem(w.process_name(cpid)) or name, cpid
        return name, pid
    except Exception as e:
        log.debug("resolve_app(%s) failed: %s", hwnd, e)
        return None


def is_app_window(hwnd: int, api: Any = None, *, allow_owned: bool = False) -> bool:
    """A window a user would call an app window: visible, not cloaked, not a tool window, with a
    title, not part of the shell. Owned windows (dialogs) only with ``allow_owned``."""
    w = _a(api)
    if w is None or not hwnd:
        return False
    try:
        if not w.is_visible(hwnd) or w.is_cloaked(hwnd):
            return False
        if w.class_name(hwnd) in SHELL_CLASSES:
            return False
        ex = w.ex_style(hwnd)
        if ex & WS_EX_TOOLWINDOW and not ex & WS_EX_APPWINDOW:
            return False
        if not allow_owned and w.owner(hwnd):
            return False
        return bool(w.title(hwnd))
    except Exception:
        return False


def frontmost_window(api: Any = None) -> WindowInfo | None:
    """The foreground window with its resolved app, or None (no foreground window: the desktop
    is being switched, a secure desktop such as UAC is up, or not Windows)."""
    w = _a(api)
    if w is None:
        return None
    try:
        hwnd = w.foreground()
        if not hwnd:
            return None
        app = resolve_app(hwnd, w)
        if app is None:
            return None
        return WindowInfo(hwnd, app[0], app[1], w.title(hwnd))
    except Exception as e:
        log.debug("frontmost_window failed: %s", e)
        return None


def frontmost_app(api: Any = None) -> tuple[str, int] | None:
    """(name, pid) of the foreground app, or None when it cannot be read."""
    info = frontmost_window(api)
    return (info.name, info.pid) if info is not None else None


def windows_of(pid: int | None = None, name: str | None = None, api: Any = None, *,
               allow_owned: bool = False, title_contains: str | None = None) -> list[int]:
    """App windows (front to back) of a pid, or of a process name / title suffix ("Notepad" also
    matches "notes.txt - Notepad")."""
    w = _a(api)
    if w is None:
        return []
    want = (name or "").strip().casefold()
    want_title = (title_contains or "").casefold()
    out = []
    for hwnd in w.top_windows():
        if not is_app_window(hwnd, w, allow_owned=allow_owned):
            continue
        app = resolve_app(hwnd, w)
        if app is None:
            continue
        title = w.title(hwnd)
        if want_title and want_title not in title.casefold():
            continue
        if pid is not None and app[1] != pid:
            continue
        if want and app[0].casefold() != want and not title.casefold().endswith(" - " + want) \
                and title.casefold() != want:
            continue
        out.append(hwnd)
    return out


def front_window_title(pid: int, api: Any = None) -> str | None:
    """Title of the foreground window when it belongs to `pid`, else of that app's front-most
    window; None when it has none. Used by the focus pin to notice a changed tab or window."""
    w = _a(api)
    if w is None:
        return None
    info = frontmost_window(w)
    if info is not None and info.pid == pid:
        return info.title or None
    wins = windows_of(pid=pid, api=w)
    return (w.title(wins[0]) or None) if wins else None


def app_behind(skip_pids: set[int], api: Any = None) -> tuple[str, int] | None:
    """The front-most app window whose app is not in `skip_pids`: for a CLI turn, the app the
    user was in before switching to the terminal."""
    w = _a(api)
    if w is None:
        return None
    try:
        for hwnd in w.top_windows():
            if not is_app_window(hwnd, w):
                continue
            app = resolve_app(hwnd, w)
            if app is not None and app[1] not in skip_pids and w.window_pid(hwnd) not in skip_pids:
                return app
    except Exception as e:
        log.debug("app_behind failed: %s", e)
    return None


def find_window(title: str, pid: int | None = None, api: Any = None, *, exact: bool = True) -> int | None:
    """First top-level window (visible or not) with this title, optionally of this pid."""
    w = _a(api)
    if w is None:
        return None
    for hwnd in w.top_windows():
        try:
            t = w.title(hwnd)
            if (t == title if exact else title.casefold() in t.casefold()) and \
                    (pid is None or w.window_pid(hwnd) == pid):
                return hwnd
        except Exception:
            continue
    return None


def _is_front(w: Any, hwnd: int, pid: int | None) -> bool:
    fg = w.foreground()
    if not fg:
        return False
    if fg == hwnd or w.root_owner(fg) == hwnd:
        return True
    if pid is not None:
        app = resolve_app(fg, w)
        return app is not None and app[1] == pid
    return False


def activate_window(hwnd: int, api: Any = None, *, timeout_s: float = 1.0,
                    sleep: Callable[[float], Any] = time.sleep,
                    clock: Callable[[], float] = time.monotonic) -> bool:
    """Bring `hwnd` to the foreground despite the foreground lock, and verify it.

    Strategies, each followed by a short wait for the foreground to change: SetForegroundWindow;
    AttachThreadInput to the foreground (and target) thread + BringWindowToTop +
    SetForegroundWindow; a double Alt tap + SetForegroundWindow. A minimized window is restored
    first. Returns True once the window (or a dialog it owns) is in front."""
    w = _a(api)
    if w is None or not hwnd:
        return False
    try:
        if not w.is_window(hwnd):
            return False
        target_pid = resolve_app(hwnd, w)
        pid = target_pid[1] if target_pid else None
        if w.is_iconic(hwnd):
            w.show_window(hwnd, SW_RESTORE)
        elif not w.is_visible(hwnd):
            w.show_window(hwnd, SW_SHOW)
        if _is_front(w, hwnd, pid):
            return True

        def attached() -> None:
            ensure = getattr(w, "ensure_queue", None)
            if ensure is not None:
                ensure()
            me = w.current_thread()
            fg = w.foreground()
            fg_thread = w.window_thread(fg) if fg else 0
            target_thread = w.window_thread(hwnd)
            pairs = [t for t in {fg_thread, target_thread} if t and t != me]
            done = [t for t in pairs if w.attach_thread_input(me, t, True)]
            try:
                w.bring_to_top(hwnd)
                w.set_foreground(hwnd)
            finally:
                for t in done:
                    w.attach_thread_input(me, t, False)

        def alt_trick() -> None:
            w.alt_tap()
            w.set_foreground(hwnd)

        strategies: list[tuple[str, Callable[[], Any]]] = [
            ("SetForegroundWindow", lambda: w.set_foreground(hwnd)),
            ("AttachThreadInput", attached),
            ("Alt tap", alt_trick),
        ]
        deadline = clock() + max(0.05, timeout_s)
        per_try = max(0.05, timeout_s / len(strategies))
        for name, strategy in strategies:
            try:
                strategy()
            except Exception as e:
                log.debug("activation via %s failed: %s", name, e)
            until = min(deadline, clock() + per_try)
            while True:
                if _is_front(w, hwnd, pid):
                    log.debug("activated window %s via %s", hwnd, name)
                    return True
                if clock() >= until:
                    break
                sleep(POLL_S)
            if clock() >= deadline:
                break
        return _is_front(w, hwnd, pid)
    except Exception as e:
        log.debug("activate_window(%s) failed: %s", hwnd, e)
        return False


def activate_app(name_or_pid: str | int, timeout_s: float = 1.0, api: Any = None, *,
                 launch: Callable[[str], Any] | None = None,
                 sleep: Callable[[float], Any] = time.sleep,
                 clock: Callable[[], float] = time.monotonic) -> bool:
    """Bring an app (by pid or process/app name) to the front and verify it, like
    ``actions.mac.activate_app``. A name with no window is launched (``open_app``) and its
    first window is waited for (at most a few seconds)."""
    w = _a(api)
    if w is None:
        return False
    if isinstance(name_or_pid, int):
        wins = windows_of(pid=name_or_pid, api=w) or windows_of(pid=name_or_pid, api=w, allow_owned=True)
    else:
        wins = windows_of(name=name_or_pid, api=w)
    if wins:
        return activate_window(wins[0], w, timeout_s=timeout_s, sleep=sleep, clock=clock)
    if isinstance(name_or_pid, int):
        return False
    if launch is None:
        from voice_agent.actions import windows as winact  # noqa: PLC0415

        launch = winact.open_app
    try:
        launch(name_or_pid)
    except Exception as e:
        log.debug("launching %s failed: %s", name_or_pid, e)
        return False
    deadline = clock() + max(timeout_s, LAUNCH_WAIT_S)
    while clock() < deadline:
        wins = windows_of(name=name_or_pid, api=w)
        if wins:
            return activate_window(wins[0], w, timeout_s=timeout_s, sleep=sleep, clock=clock)
        sleep(0.1)
    return False


LAUNCH_WAIT_S = 5.0


def ancestor_pids(api: Any = None, start: int | None = None, max_depth: int = MAX_CHAIN) -> list[int]:
    """Our ancestors (shell, terminal...), nearest first, stopping before the Windows shell or a
    service host (explorer.exe, svchost.exe...), so Explorer itself never counts as "ourselves"."""
    w = _a(api)
    if w is None:
        return []
    try:
        table = w.processes()
    except Exception:
        return []
    chain: list[int] = []
    cur = table.get(os.getpid() if start is None else start, (0, ""))[0]
    while cur and cur not in chain and len(chain) < max_depth:
        entry = table.get(cur)
        if entry is None or entry[1].casefold() in CHAIN_STOP:
            break
        chain.append(cur)
        cur = entry[0]
    return chain


class _ElevationCache:
    def __init__(self) -> None:
        self.self_elevated: bool | None = None
        self.by_pid: dict[int, bool | None] = {}


_elev = _ElevationCache()


def input_blocked(pid: int | None, api: Any = None, cache: _ElevationCache | None = None) -> bool:
    """True when `pid` runs elevated (as administrator) and this process does not: Windows (UIPI)
    then drops our clicks and keys into its windows, and global hotkeys go deaf while it is in
    front. False when unknown."""
    if not pid:
        return False
    w = _a(api)
    if w is None:
        return False
    c = cache or _elev
    try:
        if c.self_elevated is None:
            c.self_elevated = bool(w.is_elevated(None))
        if c.self_elevated:
            return False
        if pid not in c.by_pid:
            c.by_pid[pid] = w.is_elevated(pid)
        return c.by_pid[pid] is True
    except Exception:
        return False


def self_elevated(api: Any = None) -> bool | None:
    w = _a(api)
    if w is None:
        return None
    try:
        return w.is_elevated(None)
    except Exception:
        return None


UIPI_MESSAGE = ("{app} runs as administrator, and Windows does not let a program without administrator "
                "rights click or type in it (or hear the hotkeys while it is in front). Run voice-agent "
                "as administrator for that app, or use the overlay's Stop.")
