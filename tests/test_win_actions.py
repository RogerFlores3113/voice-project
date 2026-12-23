"""Windows executor helpers (actions/windows.py) and the Windows paths of DesktopExecutor."""
from __future__ import annotations

import json
import sys

import pytest

from tests.test_actions_desktop import FakePyAutoGUI, FakePyperclip, chord
from tests.win_fakes import FakeWin32, FakeWindow
from voice_agent.actions import ActionError
from voice_agent.actions import desktop as D
from voice_agent.actions import windows as WA
from voice_agent.actions.desktop import DesktopExecutor
from voice_agent.models import Action

APPS = [{"Name": "Calculator", "AppID": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"},
        {"Name": "WhatsApp", "AppID": "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"},
        {"Name": "Word", "AppID": "Microsoft.Office.WINWORD.EXE.15"},
        {"Name": "WordPad", "AppID": "Microsoft.Windows.WordPad"},
        {"Name": "Spotify Premium", "AppID": "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"}]


@pytest.fixture
def os_calls(monkeypatch):
    calls = {"shell": [], "launch": [], "run": []}

    def shell(target, cwd=None):
        calls["shell"].append(target)
        if target in calls.get("fail_shell", ()):
            raise OSError("not found")

    class CP:
        returncode = 0
        stdout = json.dumps(APPS)
        stderr = ""

    def run(args, timeout):
        calls["run"].append(args)
        return CP()

    monkeypatch.setattr(WA, "shell_execute", shell)
    monkeypatch.setattr(WA, "launcher", lambda args: calls["launch"].append(args))
    monkeypatch.setattr(WA, "runner", run)
    monkeypatch.setattr(WA, "app_paths_reader", lambda exe: r"C:\Program Files\Google\Chrome\chrome.exe"
                        if exe.lower() == "chrome.exe" else None)
    WA._start_cache.update(at=0.0, apps=[])
    return calls


def test_parse_start_apps():
    assert WA.parse_start_apps(json.dumps(APPS))[0] == ("Calculator", "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App")
    assert WA.parse_start_apps(json.dumps(APPS[0])) == [("Calculator", APPS[0]["AppID"])]  # one app: a dict
    assert WA.parse_start_apps("not json") == []
    assert WA.parse_start_apps(json.dumps([{"Name": 3}])) == []


def test_best_start_app():
    apps = WA.parse_start_apps(json.dumps(APPS))
    assert WA.best_start_app("whatsapp", apps)[0] == "WhatsApp"
    assert WA.best_start_app("Word", apps)[0] == "Word"  # exact beats WordPad
    assert WA.best_start_app("spotify", apps)[0] == "Spotify Premium"
    assert WA.best_start_app("premium", apps)[0] == "Spotify Premium"  # whole word inside
    assert WA.best_start_app("emium", apps) is None
    assert WA.best_start_app("", apps) is None


def test_open_known_app(os_calls):
    assert WA.open_app("Notepad") == "opened Notepad"
    assert os_calls["shell"] == ["notepad.exe"]
    WA.open_app("settings")
    assert os_calls["shell"][-1] == "ms-settings:"
    assert os_calls["run"] == []  # no PowerShell lookup for known names


def test_open_store_app_through_apps_folder(os_calls):
    assert WA.open_app("WhatsApp") == "opened WhatsApp"
    (args,) = os_calls["launch"]
    assert args[0].lower().endswith("explorer.exe")
    assert args[1] == r"shell:AppsFolder\5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"
    assert os_calls["run"][0][0] == "powershell.exe"
    WA.open_app("Calculator")  # cached: PowerShell ran once
    assert len(os_calls["run"]) == 1


def test_open_app_paths_and_unknown(os_calls):
    os_calls["fail_shell"] = ()
    assert WA.open_app("chrome") == "opened chrome" or os_calls["shell"]
    with pytest.raises(ActionError, match="no installed application"):
        WA.open_app("logoff")  # never PATH / System32
    assert not any("logoff" in str(a) for a in os_calls["launch"] + os_calls["shell"])


def test_app_paths_lookup_appends_exe(monkeypatch):
    seen = []
    monkeypatch.setattr(WA, "app_paths_reader", lambda exe: seen.append(exe) or None)
    assert WA.app_paths_lookup("winword") is None
    assert seen == ["winword.exe"]


def test_known_app_failure_falls_back_to_start_menu(os_calls):
    os_calls["fail_shell"] = ("calc.exe",)
    assert WA.open_app("calculator") == "opened Calculator"
    assert os_calls["launch"]


def test_open_url_scheme_check(os_calls):
    assert WA.open_url("https://example.com") == "opened https://example.com"
    assert WA.open_url("mailto:sam@example.com")
    with pytest.raises(ActionError, match="not allowed"):
        WA.open_url("file:///C:/Windows/System32/calc.exe")
    with pytest.raises(ActionError):
        WA.open_url("ms-settings:privacy")
    assert os_calls["shell"] == ["https://example.com", "mailto:sam@example.com"]


class Board:
    def __init__(self, value="previous"):
        self.value, self.history = value, []

    def get_text(self):
        return self.value

    def set_text(self, text, private=True):
        self.value = text
        self.history.append((text, private))


def test_paste_text_restores_and_marks_private(monkeypatch):
    monkeypatch.setattr(WA.time, "sleep", lambda s: None)
    board, pressed = Board(), []
    assert WA.paste_text("héllo", lambda: pressed.append(board.value), board=board) == "pasted 5 characters"
    assert pressed == ["héllo"]
    assert board.history == [("héllo", True), ("previous", False)]  # ours is kept out of Win+V history


def test_paste_text_restores_even_when_paste_fails(monkeypatch):
    monkeypatch.setattr(WA.time, "sleep", lambda s: None)
    board = Board()

    def boom():
        raise RuntimeError("no")

    with pytest.raises(RuntimeError):
        WA.paste_text("x", boom, board=board)
    assert board.value == "previous"


def test_unicode_events_and_type_unicode():
    ev = WA.unicode_events("é😀")
    assert ev[0] == (0xE9, WA.KEYEVENTF_UNICODE) and ev[1] == (0xE9, WA.KEYEVENTF_UNICODE | WA.KEYEVENTF_KEYUP)
    assert [u for u, _ in ev[2::2]] == [0xD83D, 0xDE00]  # a surrogate pair
    sent = []
    WA.type_unicode("ü", send=lambda e: sent.append(e) or len(e))
    assert len(sent[0]) == 2
    with pytest.raises(ActionError, match="blocked"):
        WA.type_unicode("ü", send=lambda e: 0)
    WA.type_unicode("", send=lambda e: pytest.fail("nothing to send"))


def test_check_input_allowed_refuses_admin_windows():
    api = FakeWin32([FakeWindow(1, 10, "Task Manager", "TaskManagerWindow")], procs={10: (1, "Taskmgr.exe")},
                    foreground=1)
    api.elevated = {None: False, 10: True}
    from voice_agent.screen import windows as W

    W._elev.self_elevated, W._elev.by_pid = None, {}
    with pytest.raises(ActionError, match="administrator"):
        WA.check_input_allowed(api)
    api.elevated = {None: False, 10: False}
    W._elev.self_elevated, W._elev.by_pid = None, {}
    WA.check_input_allowed(api)


def test_pyperclip_fallback_board(monkeypatch):
    clip = FakePyperclip("old")
    monkeypatch.setitem(sys.modules, "pyperclip", clip)
    b = WA.PyperclipBoard()
    assert b.get_text() == "old"
    b.set_text("new")
    assert clip.value == "new"


# ---- DesktopExecutor on win32 -----------------------------------------------------------------

@pytest.fixture
def pg(monkeypatch):
    fake = FakePyAutoGUI()
    monkeypatch.setitem(sys.modules, "pyautogui", fake)
    monkeypatch.setattr(D.time, "sleep", lambda s: None)
    monkeypatch.setattr(WA.time, "sleep", lambda s: None)
    return fake


def win_ex(**over):
    ex = DesktopExecutor("win32")
    ex.win_input_check = over.get("check", lambda: None)
    return ex


async def test_windows_paste_goes_through_the_win32_clipboard(pg, monkeypatch):
    board = Board()
    monkeypatch.setattr(WA, "clipboard", lambda: board)
    out = await win_ex().run(Action(kind="type", text="line one\nline two"))
    assert out == "pasted 17 characters"
    assert pg.calls == chord("ctrl", "v")
    assert board.value == "previous"


async def test_windows_types_single_line_unicode_without_the_clipboard(pg, monkeypatch):
    sent = []
    monkeypatch.setattr(WA, "unicode_input_available", lambda: True)
    monkeypatch.setattr(WA, "type_unicode", lambda text: sent.append(text))
    monkeypatch.setattr(WA, "clipboard", lambda: pytest.fail("clipboard used"))
    out = await win_ex().run(Action(kind="type", text="café crème"))
    assert out == "typed 10 characters"
    assert sent == ["é", "è"]  # non-ASCII runs through SendInput Unicode
    assert [c[1][0] for c in pg.calls if c[0] == "write"] == ["caf", " cr", "me"]


async def test_windows_uipi_check_blocks_input_actions(pg):
    def refuse():
        raise ActionError("Task Manager runs as administrator ...")

    ex = win_ex(check=refuse)
    with pytest.raises(ActionError, match="administrator"):
        await ex.run(Action(kind="click"), (10, 10))
    with pytest.raises(ActionError, match="administrator"):
        await ex.run(Action(kind="type", text="hi"))
    assert pg.calls == []
    assert await ex.run(Action(kind="wait", amount=1)) == "waited 1 ms"  # not input


async def test_windows_open_app_and_url_routes(pg, monkeypatch):
    seen = []
    monkeypatch.setattr(WA, "open_app", lambda name: seen.append(("app", name)) or f"opened {name}")
    monkeypatch.setattr(WA, "open_url", lambda url: seen.append(("url", url)) or f"opened {url}")
    ex = win_ex()
    assert await ex.run(Action(kind="open_app", text="Notepad")) == "opened Notepad"
    assert await ex.run(Action(kind="open_url", text="https://example.com")) == "opened https://example.com"
    assert seen == [("app", "Notepad"), ("url", "https://example.com")]
    with pytest.raises(ActionError, match="not a plain application name"):
        await ex.run(Action(kind="open_app", text="calc & del C:\\"))
    with pytest.raises(ActionError, match="only available on macOS"):
        await ex.run(Action(kind="applescript", text="beep"))
    with pytest.raises(ActionError, match="only available on macOS"):
        await ex.run(Action(kind="shortcut", text="x"))


async def test_windows_cancel_and_failsafe_identical(pg):
    ex = win_ex()
    ex.cancel()
    from voice_agent.actions import ActionCancelled

    with pytest.raises(ActionCancelled):
        await ex.run(Action(kind="type", text="hello"))
    ex.reset()
    pg.fail_next = FakePyAutoGUI.FailSafeException("corner")
    from voice_agent.actions import FailSafeTriggered

    with pytest.raises(FailSafeTriggered):
        await ex.run(Action(kind="click"), (0, 0))


async def test_windows_keys_use_win_and_ctrl(pg):
    ex = win_ex()
    await ex.run(Action(kind="key", keys=["cmd", "a"]))
    await ex.run(Action(kind="key", keys=["primary", "c"]))
    await ex.run(Action(kind="key", keys=["altgr", "4"]))
    assert pg.calls == chord("win", "a") + chord("ctrl", "c") + chord("ctrl", "alt", "4")


def test_win_unicode_typable():
    assert D._win_unicode_typable("café")
    assert not D._win_unicode_typable("cafe")
    assert not D._win_unicode_typable("é\nx")
    assert not D._win_unicode_typable("é" * (D.TYPE_MAX + 1))
