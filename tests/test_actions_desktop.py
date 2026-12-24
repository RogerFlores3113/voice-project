import subprocess
import sys
import types

import pytest

from voice_agent.actions import ActionError, FailSafeTriggered, make_executor
from voice_agent.actions import desktop as D
from voice_agent.actions import mac as macmod
from voice_agent.actions.desktop import DesktopExecutor, find_desktop_entry, validate_app_name, validate_url
from voice_agent.actions.fake import RecordingExecutor
from voice_agent.config import Config
from voice_agent.models import Action

KEYS = ["enter", "esc", "tab", "space", "backspace", "delete", "up", "down", "left", "right", "command",
        "option", "ctrl", "alt", "shift", "win", "a", "c", "v", "4", "f5", "pageup", "pagedown", "+"]


class FakePyAutoGUI(types.ModuleType):
    class FailSafeException(Exception):
        pass

    def __init__(self):
        super().__init__("pyautogui")
        self.calls = []
        self.FAILSAFE = False
        self.PAUSE = 0.1
        self.KEYBOARD_KEYS = KEYS
        self.fail_next = None

    def _rec(self, name):
        def f(*a, **k):
            if self.fail_next:
                exc, self.fail_next = self.fail_next, None
                raise exc
            self.calls.append((name, a, k))
        return f

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return self._rec(name)


class FakePyperclip(types.ModuleType):
    def __init__(self, initial="previous clipboard"):
        super().__init__("pyperclip")
        self.value = initial
        self.history = []

    def paste(self):
        return self.value

    def copy(self, text):
        self.value = text
        self.history.append(text)


@pytest.fixture
def pg(monkeypatch):
    fake = FakePyAutoGUI()
    monkeypatch.setitem(sys.modules, "pyautogui", fake)
    monkeypatch.setattr(D.time, "sleep", lambda s: None)
    monkeypatch.setattr(macmod.time, "sleep", lambda s: None)
    return fake


@pytest.fixture
def clip(monkeypatch):
    fake = FakePyperclip()
    monkeypatch.setitem(sys.modules, "pyperclip", fake)
    return fake


def names(pg):
    return [c[0] for c in pg.calls]


def chord(*keys):
    """pyautogui calls for a chord pressed key by key (released in reverse)."""
    return [("keyDown", (k,), {}) for k in keys] + [("keyUp", (k,), {}) for k in reversed(keys)]


class FakePopen:
    """subprocess.Popen stand-in: records argv, returns scripted (returncode, stdout, stderr)."""

    runs: list = []
    result = (0, "", "")
    raise_timeout = False

    def __init__(self, args, **kw):
        self.args = args
        self.kw = kw
        self.pid = 4242
        FakePopen.runs.append(self)

    def communicate(self, input=None, timeout=None):
        if FakePopen.raise_timeout:
            raise subprocess.TimeoutExpired(self.args, timeout)
        self.returncode, out, err = FakePopen.result
        return out, err

    def kill(self):
        self.returncode = -9


@pytest.fixture
def popen(monkeypatch):
    FakePopen.runs, FakePopen.result, FakePopen.raise_timeout = [], (0, "", ""), False
    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    monkeypatch.setattr(macmod.os, "killpg", lambda pid, sig: None, raising=False)
    return FakePopen


def test_make_executor():
    cfg = Config()
    assert isinstance(make_executor(cfg), DesktopExecutor)
    cfg.agent.dry_run = True
    ex = make_executor(cfg)
    assert isinstance(ex, RecordingExecutor) and ex.log_actions


def test_construction_does_not_import_pyautogui(monkeypatch):
    monkeypatch.setitem(sys.modules, "pyautogui", None)
    DesktopExecutor()  # must not raise


async def test_missing_pyautogui_is_action_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "pyautogui", None)
    with pytest.raises(ActionError, match="pyautogui is not available"):
        await DesktopExecutor("linux").run(Action(kind="click", element=1), (10, 10))


async def test_pointer_actions(pg):
    ex = DesktopExecutor("linux")
    assert await ex.run(Action(kind="click", element=1), (100.4, 200.6)) == "clicked at (100, 201)"
    await ex.run(Action(kind="double_click", element=1), (5, 6))
    await ex.run(Action(kind="right_click", element=1), (7, 8))
    await ex.run(Action(kind="move", x=1, y=2), (9, 10))
    await ex.run(Action(kind="drag", x=1, y=2, x2=3, y2=4), (11, 12), (13, 14))
    assert pg.FAILSAFE is True and pg.PAUSE == 0.05
    assert pg.calls[0] == ("click", (100, 201), {})
    assert names(pg)[:4] == ["click", "doubleClick", "rightClick", "moveTo"]
    assert names(pg)[4:] == ["moveTo", "mouseDown"] + ["moveTo"] * D.DRAG_STEPS + ["mouseUp"]
    assert pg.calls[-2][1][:2] == (13, 14)


@pytest.mark.parametrize("kind", ["click", "double_click", "right_click", "move", "drag"])
async def test_pointer_without_point_rejected(pg, kind):
    with pytest.raises(ActionError, match="needs a target point"):
        await DesktopExecutor("linux").run(Action(kind=kind))
    assert pg.calls == []


async def test_drag_needs_end(pg):
    with pytest.raises(ActionError, match="end point"):
        await DesktopExecutor("linux").run(Action(kind="drag"), (1, 1))


@pytest.mark.parametrize("platform,unit", [("linux", 1), ("darwin", 3), ("win32", 120)])
async def test_scroll_sign_conversion(pg, platform, unit):
    ex = DesktopExecutor(platform)
    await ex.run(Action(kind="scroll", amount=5), (100, 200))  # +down
    await ex.run(Action(kind="scroll", amount=-2))             # -up, no point
    await ex.run(Action(kind="scroll"))                        # default 3 down
    assert pg.calls[0] == ("scroll", (-5 * unit, 100, 200), {})
    assert pg.calls[1] == ("scroll", (2 * unit,), {})
    assert pg.calls[2] == ("scroll", (-3 * unit,), {})


async def test_type_short_ascii_uses_write(pg, clip):
    out = await DesktopExecutor("linux").run(Action(kind="type", text="hello"))
    assert out == "typed 5 characters"
    assert pg.calls == [("write", ("hello",), {"interval": D.TYPE_INTERVAL_S})]
    assert clip.history == []


@pytest.mark.parametrize("text", ["x" * 401, "héllo", "line one\nline two", "日本語"])
async def test_type_paste_path_restores_clipboard_generic(pg, clip, text):
    out = await DesktopExecutor("linux").run(Action(kind="type", text=text))
    assert out == f"pasted {len(text)} characters"
    assert clip.history == [text, "previous clipboard"]
    assert clip.value == "previous clipboard"
    assert pg.calls == chord("ctrl", "v")


@pytest.mark.skipif(sys.platform == "win32",
                    reason="on real Windows non-ASCII text goes through SendInput, not the clipboard")
async def test_paste_restores_clipboard_even_if_paste_fails(pg, clip):
    pg.fail_next = RuntimeError("x11 gone")
    with pytest.raises(ActionError, match="x11 gone"):
        await DesktopExecutor("win32").run(Action(kind="type", text="ü"))
    assert clip.value == "previous clipboard"


async def test_type_paste_on_mac_uses_pbcopy_and_cmd_v(pg, monkeypatch):
    runs = []

    def fake_run(args, **kw):
        runs.append((args, kw.get("input")))
        out = b"old clip" if args == ["pbpaste"] else b""
        return subprocess.CompletedProcess(args, 0, stdout=out, stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    out = await DesktopExecutor("darwin").run(Action(kind="type", text="naïve café"))
    assert out == "pasted 10 characters"
    assert [r[0] for r in runs] == [["pbpaste"], ["pbcopy"], ["pbcopy"]]
    assert runs[1][1] == "naïve café".encode()
    assert runs[2][1] == b"old clip"
    assert pg.calls == chord("command", "v")


async def test_type_empty_rejected(pg):
    with pytest.raises(ActionError):
        await DesktopExecutor("linux").run(Action(kind="type", text=""))


async def test_keys(pg):
    ex = DesktopExecutor("darwin")
    assert await ex.run(Action(kind="key", keys=["Return"])) == "pressed enter"
    assert await ex.run(Action(kind="key", keys=["shift", "cmd", "4"])) == "pressed command+shift+4"
    assert pg.calls[0] == ("press", ("enter",), {})
    assert pg.calls[1:] == chord("command", "shift", "4")
    with pytest.raises(ActionError, match="unknown key"):
        await ex.run(Action(kind="key", keys=["warp"]))
    with pytest.raises(ActionError, match="unknown key"):
        await ex.run(Action(kind="key", keys=["f9"]))  # valid name, not in this pyautogui's key list
    with pytest.raises(ActionError):
        await ex.run(Action(kind="key", keys=[]))


async def test_failsafe_mapping(pg):
    ex = DesktopExecutor("linux")
    pg.fail_next = pg.FailSafeException("corner")
    with pytest.raises(FailSafeTriggered, match=r"fail-safe triggered \(mouse in a screen corner\): stopped"):
        await ex.run(Action(kind="click", element=1), (1, 1))
    assert ex.failsafe_tripped is True
    ex.clear_failsafe()
    assert ex.failsafe_tripped is False


async def test_other_exceptions_become_action_errors(pg):
    pg.fail_next = OSError("display lost")
    with pytest.raises(ActionError, match="display lost"):
        await DesktopExecutor("linux").run(Action(kind="click", element=1), (1, 1))


@pytest.mark.parametrize("kind", ["say", "ask", "done", "run_skill"])
async def test_terminal_kinds_not_executed(pg, kind):
    with pytest.raises(ActionError, match="not executed"):
        await DesktopExecutor("linux").run(Action(kind=kind, text="hi"))
    assert pg.calls == []


@pytest.mark.parametrize("url", ["https://example.com/x?q=1", "http://localhost:8080", "mailto:sam@example.com"])
def test_validate_url_ok(url):
    assert validate_url(url) == url


@pytest.mark.parametrize("url", ["file:///etc/passwd", "javascript:alert(1)", "data:text/html,hi",
                                 "ftp://example.com", "example.com", "https://", "-a Terminal",
                                 "vbscript:x", "smb://server/share", "", None, "https://ok.com\nfoo",
                                 "https://evil.example\\@accounts.google.com/", "https://user@evil.example/",
                                 "https://a.com/x y"])
def test_validate_url_rejects(url):
    with pytest.raises(ActionError):
        validate_url(url)


async def test_open_url_per_platform(monkeypatch, popen):
    monkeypatch.setattr(D.shutil, "which", lambda n: f"/usr/bin/{n}")
    await DesktopExecutor("darwin").run(Action(kind="open_url", text="https://example.com"))
    await DesktopExecutor("linux").run(Action(kind="open_url", text="https://example.com"))
    assert [r.args for r in popen.runs] == [["open", "https://example.com"], ["/usr/bin/xdg-open", "https://example.com"]]
    with pytest.raises(ActionError, match="not allowed"):
        await DesktopExecutor("darwin").run(Action(kind="open_url", text="file:///Users/me"))
    assert len(popen.runs) == 2


async def test_open_app_mac_and_errors(popen):
    ex = DesktopExecutor("darwin")
    assert await ex.run(Action(kind="open_app", text="Mail")) == "opened Mail"
    assert await ex.run(Action(kind="open_app", text="Visual Studio Code.app")) == "opened Visual Studio Code"
    assert [r.args for r in popen.runs] == [["open", "-a", "Mail"], ["open", "-a", "Visual Studio Code"]]
    assert popen.runs[0].kw["start_new_session"] is True and popen.runs[0].kw["stdin"] == subprocess.DEVNULL
    popen.result = (1, "", "Unable to find application named 'Nope'")
    with pytest.raises(ActionError, match="Unable to find application"):
        await ex.run(Action(kind="open_app", text="Nope"))


@pytest.mark.parametrize("bad", ["", "/Applications/Calculator.app/../x", "-n Terminal", "calc & del *",
                                 "a;rm -rf ~", "$(whoami)"])
def test_validate_app_name_rejects(bad):
    with pytest.raises(ActionError):
        validate_app_name(bad)


def test_find_desktop_entry(tmp_path):
    apps = tmp_path / "applications"
    apps.mkdir()
    (apps / "org.gnome.TextEditor.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Text Editor\nGenericName=Editor\nExec=gnome-text-editor\n")
    (apps / "firefox.desktop").write_text("[Desktop Entry]\nType=Application\nName=Firefox Web Browser\n")
    (apps / "hidden.desktop").write_text("[Desktop Entry]\nType=Application\nName=Hidden\nNoDisplay=true\n")
    (apps / "broken.desktop").write_text("not an ini file")
    assert find_desktop_entry("text editor", [apps]) == "org.gnome.TextEditor.desktop"
    assert find_desktop_entry("Firefox", [apps]) == "firefox.desktop"
    assert find_desktop_entry("Hidden", [apps]) is None
    assert find_desktop_entry("Nothing", [apps]) is None


async def test_open_app_linux(monkeypatch, popen):
    monkeypatch.setattr(D, "find_desktop_entry", lambda name: "firefox.desktop" if name == "Firefox" else None)
    monkeypatch.setattr(D.shutil, "which", lambda n: "/usr/bin/gtk-launch" if n == "gtk-launch" else None)
    ex = DesktopExecutor("linux")
    assert await ex.run(Action(kind="open_app", text="Firefox")) == "opened Firefox"
    assert [r.args for r in popen.runs] == [["/usr/bin/gtk-launch", "firefox.desktop"]]
    with pytest.raises(ActionError, match="no installed application"):
        await ex.run(Action(kind="open_app", text="rm"))


async def test_applescript_and_shortcut(popen):
    popen.result = (0, "result\n", "")
    ex = DesktopExecutor("darwin")
    assert await ex.run(Action(kind="applescript", text='tell application "Mail" to activate')) == "result"
    assert await ex.run(Action(kind="shortcut", text="Morning")) == "result"
    runs = popen.runs
    assert runs[0].args == ["osascript", "-e", 'tell application "Mail" to activate']
    assert runs[1].args == ["shortcuts", "run", "Morning"]
    for plat in ("linux", "win32"):
        with pytest.raises(ActionError, match="only available on macOS"):
            await DesktopExecutor(plat).run(Action(kind="applescript", text="beep"))
        with pytest.raises(ActionError, match="only available on macOS"):
            await DesktopExecutor(plat).run(Action(kind="shortcut", text="x"))
    assert len(runs) == 2


async def test_applescript_errors(monkeypatch, popen):
    popen.raise_timeout = True
    with pytest.raises(ActionError, match="timed out after 0.2s"):
        macmod.run_applescript("delay 99", timeout=0.2)
    popen.raise_timeout = False
    popen.result = (1, "", "execution error: -1728")
    with pytest.raises(ActionError, match="-1728"):
        await DesktopExecutor("darwin").run(Action(kind="applescript", text="bad"))
    with pytest.raises(ActionError, match="empty"):
        await DesktopExecutor("darwin").run(Action(kind="applescript", text="  "))


async def test_wait_is_capped(monkeypatch):
    slept = []

    async def fake_sleep(s):
        slept.append(s)

    monkeypatch.setattr(D.asyncio, "sleep", fake_sleep)
    ex = DesktopExecutor("linux")
    await ex.run(Action(kind="wait", amount=250))
    await ex.run(Action(kind="wait", amount=60_000))
    await ex.run(Action(kind="wait", amount=-5))
    await ex.run(Action(kind="wait"))
    assert slept == [0.25, 10.0, 0.0, 1.0]
