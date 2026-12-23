"""Windows frontmost app, the app behind, activation, UIPI (screen/windows.py) with a fake Win32."""
from __future__ import annotations

import pytest

from tests.win_fakes import FakeWin32, FakeWindow
from voice_agent.screen import windows as W


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


def desktop() -> FakeWin32:
    api = FakeWin32(
        [
            FakeWindow(1, 100, "notes.txt - Notepad", "Notepad", thread=11),
            FakeWindow(2, 200, "Windows PowerShell", "ConsoleWindowClass", thread=22),
            FakeWindow(3, 300, "Calculator", "ApplicationFrameWindow", children=[31], thread=33),
            FakeWindow(31, 301, "Calculator", "Windows.UI.Core.CoreWindow"),
            FakeWindow(4, 400, "", "Shell_TrayWnd"),
            FakeWindow(5, 500, "Settings", "ApplicationFrameWindow", cloaked=True),
            FakeWindow(6, 600, "tip", "tooltips_class32", ex_style=W.WS_EX_TOOLWINDOW),
            FakeWindow(7, 100, "Save As", "#32770", owner=1),
        ],
        procs={100: (1, "Notepad.exe"), 200: (9, "powershell.exe"), 300: (1, "ApplicationFrameHost.exe"),
               301: (1, "CalculatorApp.exe"), 400: (1, "explorer.exe"), 500: (1, "ApplicationFrameHost.exe"),
               600: (1, "x.exe"), 9: (4000, "WindowsTerminal.exe"), 4000: (1, "explorer.exe")},
        foreground=1,
    )
    return api


def test_stem():
    assert W.stem(r"C:\Windows\System32\notepad.exe") == "notepad"
    assert W.stem("WindowsTerminal.EXE") == "WindowsTerminal"
    assert W.stem("") == ""


def test_resolve_app_and_uwp_frame_host():
    api = desktop()
    assert W.resolve_app(1, api) == ("Notepad", 100)
    assert W.resolve_app(3, api) == ("CalculatorApp", 301)  # not ApplicationFrameHost
    assert W.resolve_app(0, api) is None
    assert W.resolve_app(999, api) is None


def test_frontmost_window_and_app():
    api = desktop()
    info = W.frontmost_window(api)
    assert info == W.WindowInfo(1, "Notepad", 100, "notes.txt - Notepad")
    assert W.frontmost_app(api) == ("Notepad", 100)
    api.fg = 3
    assert W.frontmost_app(api) == ("CalculatorApp", 301)
    api.fg = 0  # UAC / desktop switch
    assert W.frontmost_window(api) is None


def test_is_app_window_filters():
    api = desktop()
    assert W.is_app_window(1, api)
    assert not W.is_app_window(4, api)  # taskbar
    assert not W.is_app_window(5, api)  # cloaked
    assert not W.is_app_window(6, api)  # tool window
    assert not W.is_app_window(7, api)  # owned dialog
    assert W.is_app_window(7, api, allow_owned=True)


def test_windows_of_by_name_title_and_pid():
    api = desktop()
    assert W.windows_of(name="notepad", api=api) == [1]
    assert W.windows_of(name="CalculatorApp", api=api) == [3]
    assert W.windows_of(pid=200, api=api) == [2]
    assert W.windows_of(title_contains="NOTES", api=api) == [1]
    assert W.windows_of(name="Settings", api=api) == []  # cloaked


def test_app_behind_skips_ourselves():
    api = desktop()
    assert W.app_behind({100}, api) == ("powershell", 200)
    assert W.app_behind({100, 200}, api) == ("CalculatorApp", 301)
    assert W.app_behind({100, 200, 301}, api) is None


def test_front_window_title():
    api = desktop()
    assert W.front_window_title(100, api) == "notes.txt - Notepad"
    assert W.front_window_title(200, api) == "Windows PowerShell"
    assert W.front_window_title(12345, api) is None


def test_activate_plain_set_foreground():
    api, clock = desktop(), Clock()
    assert W.activate_window(2, api, sleep=clock.sleep, clock=clock)
    assert api.fg == 2


def test_activate_needs_attach_thread_input():
    api, clock = desktop(), Clock()
    api.allow = {"attached"}
    assert W.activate_window(2, api, sleep=clock.sleep, clock=clock)
    attaches = [c for c in api.calls if c[0] == "attach"]
    assert ("attach", 1, 11, True) in attaches and ("attach", 1, 11, False) in attaches  # detached again
    assert ("bring_to_top", 2) in api.calls


def test_activate_falls_back_to_alt_tap():
    api, clock = desktop(), Clock()
    api.allow = {"alt"}
    assert W.activate_window(2, api, timeout_s=1.0, sleep=clock.sleep, clock=clock)
    assert ("alt_tap",) in api.calls


def test_activate_fails_closed_and_restores_minimized():
    api, clock = desktop(), Clock()
    api.allow = set()
    api.wins[2].iconic = True
    assert not W.activate_window(2, api, timeout_s=0.5, sleep=clock.sleep, clock=clock)
    assert ("show_window", 2, W.SW_RESTORE) in api.calls
    assert api.fg == 1
    assert not W.activate_window(999, api)


def test_activate_counts_an_owned_dialog_as_the_app():
    api, clock = desktop(), Clock()
    api.fg = 7  # Notepad's Save As dialog is in front
    assert W.activate_window(1, api, sleep=clock.sleep, clock=clock)
    assert not [c for c in api.calls if c[0] == "set_foreground"]


def test_activate_app_by_pid_name_and_launch():
    api, clock = desktop(), Clock()
    assert W.activate_app(200, api=api, sleep=clock.sleep, clock=clock)
    assert W.activate_app("notepad", api=api, sleep=clock.sleep, clock=clock) and api.fg == 1
    assert not W.activate_app(4242, api=api, sleep=clock.sleep, clock=clock)
    launched = []

    def launch(name):
        launched.append(name)
        api.add(FakeWindow(8, 800, "Untitled - Paint", "MSPaintApp"), front=True)
        api.procs[800] = (1, "mspaint.exe")

    assert W.activate_app("mspaint", api=api, launch=launch, sleep=clock.sleep, clock=clock)
    assert launched == ["mspaint"] and api.fg == 8

    def launch_nothing(name):
        return None

    assert not W.activate_app("ghost", api=api, launch=launch_nothing, sleep=clock.sleep, clock=clock)


def test_ancestor_pids_stop_at_explorer():
    api = desktop()
    api.procs.update({50: (200, "python.exe")})
    assert W.ancestor_pids(api, start=50) == [200, 9]  # powershell, WindowsTerminal; not explorer


def test_input_blocked_uipi():
    api = desktop()
    api.elevated = {None: False, 200: True, 100: False}
    cache = W._ElevationCache()
    assert W.input_blocked(200, api, cache)
    assert not W.input_blocked(100, api, cache)
    assert not W.input_blocked(None, api, cache)
    api.elevated = {None: True, 200: True}
    assert not W.input_blocked(200, api, W._ElevationCache())  # we are admin too
    assert "administrator" in W.UIPI_MESSAGE.format(app="Task Manager")


def test_find_window():
    api = desktop()
    assert W.find_window("Calculator", api=api) == 3
    assert W.find_window("Calculator", pid=301, api=api) == 31
    assert W.find_window("powershell", api=api, exact=False) == 2
    assert W.find_window("nope", api=api) is None


def test_functions_are_safe_without_an_api(monkeypatch):
    monkeypatch.setattr(W, "_api", None)
    if not W.sys.platform.startswith("win"):
        assert W.frontmost_app() is None
        assert W.app_behind(set()) is None
        assert W.activate_app("Notepad") is False
        assert W.ancestor_pids() == []
        assert W.input_blocked(5) is False


def test_set_api_is_used(monkeypatch):
    api = desktop()
    monkeypatch.setattr(W, "_api", None)
    W.set_api(api)
    try:
        if not W.sys.platform.startswith("win"):
            assert W.frontmost_app() == ("Notepad", 100)
    finally:
        W.set_api(None)


@pytest.mark.parametrize("pid,expected", [(301, True)])
def test_is_front_by_pid(pid, expected):
    api = desktop()
    api.fg = 3
    assert W._is_front(api, 31, pid) is expected
