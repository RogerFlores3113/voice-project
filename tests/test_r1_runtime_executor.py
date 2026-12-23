"""Round-1 fixes in the executor: hard stop (cancel flag, chunked typing, chord release, drag
release, script kill), the executor lock, FailSafeTriggered, canonical/unknown keys, and the macOS
frontmost/activate helpers."""
from __future__ import annotations

import asyncio
import subprocess
import sys
import threading
import time
import types

import pytest

from voice_agent.actions import ActionCancelled, ActionError, FailSafeTriggered
from voice_agent.actions import desktop as D
from voice_agent.actions import keys as keymod
from voice_agent.actions import mac as macmod
from voice_agent.actions.desktop import DesktopExecutor
from voice_agent.models import Action

try:
    from tests.test_actions_desktop import FakePyAutoGUI
except ImportError:  # pragma: no cover
    from test_actions_desktop import FakePyAutoGUI


class SlowPyAutoGUI(FakePyAutoGUI):
    """Each call takes `delay` seconds in the worker thread and records overlap."""

    def __init__(self, delay: float = 0.03):
        super().__init__()
        self.delay = delay
        self.active = 0
        self.max_active = 0
        self.first_call = threading.Event()

    def _rec(self, name):
        inner = super()._rec(name)

        def f(*a, **k):
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.first_call.set()
            try:
                time.sleep(self.delay)
                return inner(*a, **k)
            finally:
                self.active -= 1
        return f


@pytest.fixture
def slow_pg(monkeypatch):
    fake = SlowPyAutoGUI()
    monkeypatch.setitem(sys.modules, "pyautogui", fake)
    return fake


async def _cancel_when_started(ex: DesktopExecutor, pg: SlowPyAutoGUI) -> None:
    await asyncio.to_thread(pg.first_call.wait, 2)
    ex.cancel()


async def test_typing_is_chunked_and_stops_between_chunks(slow_pg):
    ex = DesktopExecutor("linux")
    text = "a" * 40  # <= TYPE_MAX: typed, not pasted
    stopper = asyncio.ensure_future(_cancel_when_started(ex, slow_pg))
    with pytest.raises(ActionCancelled, match=r"after typing \d+ of 40 characters"):
        await ex.run(Action(kind="type", text=text))
    await stopper
    writes = [c for c in slow_pg.calls if c[0] == "write"]
    assert 1 <= len(writes) < 40 // D.TYPE_CHUNK
    assert all(len(c[1][0]) <= D.TYPE_CHUNK for c in writes)


async def test_reset_allows_the_next_action(slow_pg):
    ex = DesktopExecutor("linux")
    ex.cancel()
    with pytest.raises(ActionCancelled, match="before it started"):
        await ex.run(Action(kind="click", element=1), (1, 1))
    assert slow_pg.calls == []
    ex.reset()
    assert await ex.run(Action(kind="click", element=1), (1, 1)) == "clicked at (1, 1)"


async def test_chord_stopped_midway_releases_pressed_keys(slow_pg):
    ex = DesktopExecutor("darwin")
    stopper = asyncio.ensure_future(_cancel_when_started(ex, slow_pg))
    with pytest.raises(ActionCancelled, match="nothing was sent"):
        await ex.run(Action(kind="key", keys=["cmd", "shift", "4"]))
    await stopper
    downs = [c[1][0] for c in slow_pg.calls if c[0] == "keyDown"]
    ups = [c[1][0] for c in slow_pg.calls if c[0] == "keyUp"]
    assert downs and len(downs) < 3 and ups == list(reversed(downs))


async def test_drag_stopped_midway_releases_the_button(slow_pg):
    ex = DesktopExecutor("linux")
    stopper = asyncio.ensure_future(_cancel_when_started(ex, slow_pg))
    with pytest.raises(ActionCancelled, match="mouse button was released"):
        await ex.run(Action(kind="drag", x=0, y=0, x2=1, y2=1), (0, 0), (500, 500))
    await stopper
    names = [c[0] for c in slow_pg.calls]
    assert names[-1] == "mouseUp" and names.count("moveTo") < 1 + D.DRAG_STEPS


async def test_lock_prevents_two_actions_overlapping(slow_pg):
    ex = DesktopExecutor("linux")
    await asyncio.gather(ex.run(Action(kind="type", text="abcdefghijklmnop")),
                         ex.run(Action(kind="type", text="0123456789abcdef")))
    assert slow_pg.max_active == 1
    typed = "".join(c[1][0] for c in slow_pg.calls if c[0] == "write")
    assert typed in ("abcdefghijklmnop0123456789abcdef", "0123456789abcdefabcdefghijklmnop")


async def test_cancelled_await_does_not_let_the_next_action_interleave(slow_pg):
    """Cancelling the awaiting task leaves the worker running; the lock still serialises."""
    ex = DesktopExecutor("linux")
    first = asyncio.ensure_future(ex.run(Action(kind="type", text="A" * 40)))
    await asyncio.to_thread(slow_pg.first_call.wait, 2)
    first.cancel()
    await ex.run(Action(kind="type", text="B" * 16))
    typed = "".join(c[1][0] for c in slow_pg.calls if c[0] == "write")
    assert typed == "A" * 40 + "B" * 16  # no BABABA interleaving


async def test_failsafe_raises_dedicated_error(monkeypatch):
    fake = FakePyAutoGUI()
    monkeypatch.setitem(sys.modules, "pyautogui", fake)
    fake.fail_next = fake.FailSafeException("corner")
    ex = DesktopExecutor("linux")
    with pytest.raises(FailSafeTriggered):
        await ex.run(Action(kind="type", text="hi"))
    assert ex.failsafe_tripped and issubclass(FailSafeTriggered, ActionError)


async def test_unknown_keys_rejected_through_canonical_table(monkeypatch):
    fake = FakePyAutoGUI()
    monkeypatch.setitem(sys.modules, "pyautogui", fake)
    seen = []

    def strict(keys, *a, **k):
        seen.append(list(keys))
        raise keymod.KeyNameError("unknown key name: 'hyper'")

    monkeypatch.setattr(keymod, "canonical_keys", strict, raising=False)
    with pytest.raises(ActionError, match="unknown key"):
        await DesktopExecutor("linux").run(Action(kind="key", keys=["hyper", "a"]))
    assert seen == [["hyper", "a"]] and fake.calls == []


async def test_mac_rejects_keys_pyautogui_cannot_press(monkeypatch):
    fake = FakePyAutoGUI()
    fake.KEYBOARD_KEYS = fake.KEYBOARD_KEYS + ["printscreen"]
    fake.platformModule = types.SimpleNamespace(keyboardMapping={"printscreen": None, "enter": 36})
    monkeypatch.setitem(sys.modules, "pyautogui", fake)
    with pytest.raises(ActionError, match="printscreen"):
        await DesktopExecutor("darwin").run(Action(kind="key", keys=["printscreen"]))
    assert await DesktopExecutor("darwin").run(Action(kind="key", keys=["enter"])) == "pressed enter"


# ---- scripts are killed on stop ------------------------------------------------------------
def test_run_kills_a_running_script_on_cancel():
    cancel = threading.Event()
    threading.Timer(0.2, cancel.set).start()
    t0 = time.monotonic()
    with pytest.raises(ActionCancelled, match="may have partly run"):
        macmod._run([sys.executable, "-c", "import time; time.sleep(10)"], 30, "applescript", cancel=cancel)
    assert time.monotonic() - t0 < 3


def test_run_times_out_and_returns_output():
    with pytest.raises(ActionError, match="timed out after 0.3s"):
        macmod._run([sys.executable, "-c", "import time; time.sleep(10)"], 0.3, "applescript")
    assert macmod._run([sys.executable, "-c", "print('hi')"], 10, "x") == "hi"
    assert macmod._run([sys.executable, "-c", "import sys; print(sys.stdin.read())"], 10, "x",
                       input_text="piped") == "piped"


async def test_executor_passes_its_cancel_flag_to_applescript(monkeypatch):
    got = {}

    def fake_run_applescript(script, timeout=20.0, cancel=None):
        got["cancel"] = cancel
        return "ok"

    monkeypatch.setattr(macmod, "run_applescript", fake_run_applescript)
    ex = DesktopExecutor("darwin")
    await ex.run(Action(kind="applescript", text="beep"))
    assert got["cancel"] is ex._cancel


# ---- frontmost app / activation (fake AppKit) ------------------------------------------------
class FakeRunningApp:
    def __init__(self, name, pid, workspace):
        self.name, self.pid, self.ws = name, pid, workspace

    def localizedName(self):
        return self.name

    def processIdentifier(self):
        return self.pid

    def activateWithOptions_(self, opts):
        self.ws.front = self
        return True


class FakeWorkspace:
    def __init__(self):
        self.apps = []
        self.front = None

    def frontmostApplication(self):
        return self.front

    def runningApplications(self):
        return self.apps


@pytest.fixture
def appkit(monkeypatch):
    ws = FakeWorkspace()
    ws.apps = [FakeRunningApp("Mail", 101, ws), FakeRunningApp("Python", 202, ws)]
    ws.front = ws.apps[1]
    mod = types.ModuleType("AppKit")
    mod.NSWorkspace = types.SimpleNamespace(sharedWorkspace=lambda: ws)
    mod.NSRunningApplication = types.SimpleNamespace(
        runningApplicationWithProcessIdentifier_=lambda pid: next((a for a in ws.apps if a.pid == pid), None))
    monkeypatch.setitem(sys.modules, "AppKit", mod)
    monkeypatch.setitem(sys.modules, "ApplicationServices", None)
    monkeypatch.setitem(sys.modules, "Quartz", None)
    monkeypatch.setattr(macmod, "_main_run_loop", True)  # NSWorkspace is only trusted with a run loop
    return ws


def test_frontmost_app_reads_workspace(appkit):
    assert macmod.frontmost_app() == ("Python", 202)


def test_activate_app_by_pid_and_name(appkit):
    assert macmod.activate_app(101, timeout_s=0.2) is True
    assert macmod.frontmost_app() == ("Mail", 101)
    appkit.front = appkit.apps[1]
    assert macmod.activate_app("mail", timeout_s=0.2) is True
    assert macmod.activate_app(999, timeout_s=0.1) is False


def test_activate_app_falls_back_to_open_a(monkeypatch):
    monkeypatch.setitem(sys.modules, "AppKit", None)
    monkeypatch.setitem(sys.modules, "Quartz", None)
    runs = []
    monkeypatch.setattr(macmod, "_run", lambda args, timeout, what, **kw: runs.append(args) or "")
    assert macmod.frontmost_app() is None
    assert macmod.activate_app("Notes") is True  # launched; cannot verify without pyobjc
    assert runs == [["open", "-a", "Notes"]]
    monkeypatch.setattr(macmod, "_run", lambda *a, **k: (_ for _ in ()).throw(ActionError("nope")))
    assert macmod.activate_app("Nope") is False


def test_window_list_fallback(monkeypatch):
    monkeypatch.setitem(sys.modules, "AppKit", None)
    q = types.ModuleType("Quartz")
    q.kCGWindowListOptionOnScreenOnly, q.kCGWindowListExcludeDesktopElements, q.kCGNullWindowID = 1, 16, 0
    q.CGWindowListCopyWindowInfo = lambda opts, wid: [
        {"kCGWindowLayer": 25, "kCGWindowOwnerName": "Python", "kCGWindowOwnerPID": 202},  # overlay level
        {"kCGWindowLayer": 0, "kCGWindowOwnerName": "Safari", "kCGWindowOwnerPID": 303},
    ]
    monkeypatch.setitem(sys.modules, "Quartz", q)
    assert macmod.frontmost_app() == ("Safari", 303)


def test_subprocesses_get_no_stdin_and_own_session(monkeypatch):
    seen = {}

    class P:
        pid = 1
        returncode = 0

        def __init__(self, args, **kw):
            seen.update(kw)

        def communicate(self, input=None, timeout=None):
            return "", ""

    monkeypatch.setattr(subprocess, "Popen", P)
    macmod.run_shortcut("Morning")
    assert seen["stdin"] == subprocess.DEVNULL and seen["start_new_session"] is True


def fake_quartz(windows):
    q = types.ModuleType("Quartz")
    q.kCGWindowListOptionOnScreenOnly, q.kCGWindowListExcludeDesktopElements, q.kCGNullWindowID = 1, 16, 0
    q.CGWindowListCopyWindowInfo = lambda opts, wid: windows
    return q


def test_stale_workspace_is_ignored_without_a_run_loop(appkit, monkeypatch):
    """N3: in the CLI there is no AppKit run loop, so NSWorkspace stays frozen on the terminal."""
    monkeypatch.setattr(macmod, "_main_run_loop", False)
    monkeypatch.setitem(sys.modules, "Quartz", fake_quartz(
        [{"kCGWindowLayer": 0, "kCGWindowOwnerName": "TextEdit", "kCGWindowOwnerPID": 404}]))
    assert macmod.frontmost_app() == ("TextEdit", 404)


def test_accessibility_focused_app_is_the_first_source(appkit, monkeypatch):
    focused = object()
    ax = types.ModuleType("ApplicationServices")
    ax.AXUIElementCreateSystemWide = lambda: "system"
    ax.AXUIElementCopyAttributeValue = lambda el, attr, _: (0, focused) if attr == "AXFocusedApplication" else (1, None)
    ax.AXUIElementGetPid = lambda el, _: (0, 101)
    monkeypatch.setitem(sys.modules, "ApplicationServices", ax)
    assert macmod.frontmost_app() == ("Mail", 101)


def test_app_behind_skips_the_terminal(monkeypatch):
    monkeypatch.setitem(sys.modules, "Quartz", fake_quartz([
        {"kCGWindowLayer": 0, "kCGWindowOwnerName": "Terminal", "kCGWindowOwnerPID": 555},
        {"kCGWindowLayer": 0, "kCGWindowOwnerName": "Terminal", "kCGWindowOwnerPID": 555},
        {"kCGWindowLayer": 0, "kCGWindowOwnerName": "Notes", "kCGWindowOwnerPID": 606},
    ]))
    assert macmod.app_behind({555}) == ("Notes", 606)
    assert macmod.app_behind({555, 606}) is None


async def test_cancel_survives_reset_while_an_old_action_outlives_the_grace(monkeypatch):
    """D11 / QA N2: stop, the agent's grace expires, the next turn resets; the old action makes no
    further progress and the new one waits for the lock."""
    pg = SlowPyAutoGUI(delay=0.4)
    monkeypatch.setitem(sys.modules, "pyautogui", pg)
    ex = DesktopExecutor("linux")
    old = asyncio.ensure_future(ex.run(Action(kind="drag", x=0, y=0, x2=1, y2=1), (0, 0), (800, 800)))
    await asyncio.to_thread(pg.first_call.wait, 2)
    ex.cancel()
    ex.reset()  # a new turn begins while the old drag is still inside a slow sub-step
    assert ex.wait_idle(0.01) is False
    with pytest.raises(ActionCancelled):
        await old
    moves_after_cancel = [c for c in pg.calls if c[0] == "moveTo"]
    assert len(moves_after_cancel) <= 2 and pg.calls[-1][0] == "mouseUp"
    assert ex.wait_idle(1.0) is True
    pg.delay = 0
    assert await ex.run(Action(kind="click", element=1), (5, 5)) == "clicked at (5, 5)"
