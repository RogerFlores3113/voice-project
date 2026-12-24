"""Unit tests for the Linux fixes the real-run harness found (no X server, no AT-SPI needed)."""
import asyncio
import subprocess
import sys
import types

import numpy as np
import pytest

from voice_agent.actions import desktop as D
from voice_agent.actions import linux as L
from voice_agent.actions import pgload
from voice_agent.actions.desktop import DesktopExecutor
from voice_agent.models import Action
from tests.test_actions_desktop import FakePyAutoGUI, FakePyperclip, chord


@pytest.fixture
def pg(monkeypatch):
    fake = FakePyAutoGUI()
    monkeypatch.setitem(sys.modules, "pyautogui", fake)
    monkeypatch.setattr(D.time, "sleep", lambda s: None)
    return fake


def linux_ex(terminal=False, clipboard=True):
    ex = DesktopExecutor("linux")
    ex.front_is_terminal = lambda: terminal
    ex.clipboard_available = lambda: clipboard
    return ex


# ---- typing: stoppable, terminal-safe, works without a clipboard tool -------------------

async def test_long_single_line_ascii_is_typed_in_chunks_not_pasted(pg, monkeypatch):
    monkeypatch.setitem(sys.modules, "pyperclip", FakePyperclip())
    text = "x" * 300  # used to be pasted at > 40 characters: a stop could not land
    out = await linux_ex().run(Action(kind="type", text=text))
    assert out == "typed 300 characters"
    assert [c[0] for c in pg.calls] == ["write"] * (300 // D.TYPE_CHUNK + (1 if 300 % D.TYPE_CHUNK else 0))


async def test_stop_lands_between_chunks_of_a_long_sentence(pg, monkeypatch):
    ex = linux_ex()
    writes = []

    def write(chunk, interval):
        writes.append(chunk)
        if len(writes) == 3:
            ex.cancel()
    pg.write = write
    from voice_agent.actions.base import ActionCancelled
    with pytest.raises(ActionCancelled, match="after typing 24 of 200"):
        await ex.run(Action(kind="type", text="y" * 200))
    assert len(writes) == 3


async def test_terminal_on_linux_types_multiline_with_enter_instead_of_ctrl_v(pg, monkeypatch):
    clip = FakePyperclip()
    monkeypatch.setitem(sys.modules, "pyperclip", clip)
    out = await linux_ex(terminal=True).run(Action(kind="type", text="ls -la\necho done"))
    assert out == "typed 16 characters"
    assert ("press", ("enter",), {}) in pg.calls
    assert ("hotkeyDown",) not in [c[:1] for c in pg.calls]
    assert clip.history == []  # never touched the clipboard
    assert ("keyDown", ("ctrl",), {}) not in pg.calls


async def test_no_clipboard_tool_types_non_ascii_through_xdotool(pg, monkeypatch):
    runs = []
    monkeypatch.setattr(D.shutil, "which", lambda name: "/usr/bin/xdotool" if name == "xdotool" else None)
    monkeypatch.setattr(D.subprocess, "run", lambda args, **kw: runs.append(args) or
                        subprocess.CompletedProcess(args, 0, "", ""))
    out = await linux_ex(clipboard=False).run(Action(kind="type", text="héllo"))
    assert out == "typed 5 characters"
    assert [c for c in pg.calls if c[0] == "write"] == [("write", ("h",), {"interval": D.TYPE_INTERVAL_S}),
                                                         ("write", ("llo",), {"interval": D.TYPE_INTERVAL_S})]
    assert runs == [["/usr/bin/xdotool", "type", "--delay", "12", "--", "é"]]


async def test_linux_with_clipboard_still_pastes_multiline_into_an_editor(pg, monkeypatch):
    clip = FakePyperclip()
    monkeypatch.setitem(sys.modules, "pyperclip", clip)
    out = await linux_ex().run(Action(kind="type", text="a\nb"))
    assert out == "pasted 3 characters"
    assert pg.calls == chord("ctrl", "v")


async def test_other_platforms_never_use_the_linux_probes(pg, monkeypatch):
    monkeypatch.setitem(sys.modules, "pyperclip", FakePyperclip())
    # on a real Windows host SendInput Unicode would type "é" into whatever window is in front
    monkeypatch.setattr(D, "_win_unicode_available", lambda: False)
    ex = DesktopExecutor("win32")
    ex.front_is_terminal = lambda: pytest.fail("probed on Windows")
    assert await ex.run(Action(kind="type", text="é")) == "pasted 1 characters"


@pytest.mark.parametrize("name,expected", [("xterm", True), ("XTerm", True), ("gnome-terminal-server", True),
                                           ("konsole", True), ("mousepad", False), ("va-other", False), ("", False)])
def test_terminal_names(name, expected):
    assert D._is_terminal_name(name) is expected


# ---- pyautogui import must not exit the process ---------------------------------------

def test_guard_mouseinfo_without_tkinter(monkeypatch):
    monkeypatch.delitem(sys.modules, "mouseinfo", raising=False)
    assert pgload.guard_mouseinfo("linux", tk_available=False) is True
    assert sys.modules["mouseinfo"] is None
    with pytest.raises(ImportError):
        import mouseinfo  # noqa: F401
    monkeypatch.delitem(sys.modules, "mouseinfo", raising=False)
    assert pgload.guard_mouseinfo("linux", tk_available=True) is False
    assert pgload.guard_mouseinfo("darwin", tk_available=False) is False


def test_load_pyautogui_turns_system_exit_into_import_error(monkeypatch):
    class Exits(types.ModuleType):
        pass
    monkeypatch.delitem(sys.modules, "pyautogui", raising=False)
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *a, **k):
        if name == "pyautogui":
            raise SystemExit("NOTE: You must install tkinter")
        return real_import(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(ImportError, match="exited during import"):
        pgload.load_pyautogui()


# ---- X11 focus helpers -------------------------------------------------------------------

def test_app_name_prefers_wm_class_instance(monkeypatch):
    assert L.app_name_from(("mousepad", "Mousepad"), 12) == "mousepad"
    assert L.app_name_from(("", "XTerm"), 12) == "XTerm"
    monkeypatch.setattr(L, "proc_name", lambda pid: "python3")
    assert L.app_name_from(None, 12) == "python3"
    assert L.app_name_from(None, None) is None


def test_matcher_by_pid_and_case_insensitive_name():
    assert L.matcher(42)(("x", 42)) and not L.matcher(42)(("x", 43))
    assert L.matcher(" Mousepad ")(("mousepad", 1))


def test_activate_app_fails_closed_without_window(monkeypatch):
    monkeypatch.setattr(L, "windows", lambda: [])
    assert L.activate_app("mousepad", 0.1) is False


def test_activate_app_waits_until_front(monkeypatch):
    fronts = iter([("xterm", 2), ("mousepad", 1)])
    monkeypatch.setattr(L, "windows", lambda: [(7, ("xterm", 2), "t"), (9, ("mousepad", 1), "m")])
    asked = []
    monkeypatch.setattr(L, "_request_activate", lambda wid: asked.append(wid) or True)
    monkeypatch.setattr(L, "frontmost_app", lambda: next(fronts))
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    assert L.activate_app(1, 5.0) is True
    assert asked == [9]


def test_front_window_title_uses_active_window_of_that_pid(monkeypatch):
    monkeypatch.setattr(L, "active_window", lambda: (5, ("xterm", 3), "shell"))
    monkeypatch.setattr(L, "windows", lambda: [(5, ("xterm", 3), "shell"), (6, ("mousepad", 4), "doc - Mousepad")])
    assert L.front_window_title(3) == "shell"
    assert L.front_window_title(4) == "doc - Mousepad"
    assert L.app_behind({3}) == ("mousepad", 4)


def test_no_display_means_no_focus_source(monkeypatch):
    monkeypatch.delenv("DISPLAY", raising=False)
    assert L.x11_available() is False


# ---- AT-SPI: front window from the window manager, in-window menu bar walked --------------

class _State:
    def __init__(self, *states):
        self.states = set(states)

    def contains(self, s):
        return s in self.states


class _Node:
    def __init__(self, role, name="", children=(), states=("showing", "visible", "sensitive"), extents=(0, 0, 10, 10),
                 pid=None):
        self.role, self.name, self.children, self.states, self.extents, self.pid = role, name, list(children), states, extents, pid
        self.description = ""

    def getRoleName(self):
        return self.role

    def getState(self):
        return _State(*self.states)

    @property
    def childCount(self):
        return len(self.children)

    def getChildAtIndex(self, i):
        return self.children[i]

    def get_process_id(self):
        return self.pid

    def queryComponent(self):
        x, y, w, h = self.extents
        return types.SimpleNamespace(getExtents=lambda coords: types.SimpleNamespace(x=x, y=y, width=w, height=h))

    def queryText(self):
        raise NotImplementedError


def _fake_pyatspi(desktop):
    return types.SimpleNamespace(
        Registry=types.SimpleNamespace(getDesktop=lambda i: desktop), DESKTOP_COORDS=0,
        STATE_ACTIVE="active", STATE_SHOWING="showing", STATE_VISIBLE="visible", STATE_SENSITIVE="sensitive",
        STATE_ENABLED="enabled", STATE_FOCUSED="focused")


def _a11y(desktop, active):
    from voice_agent.screen.a11y_linux import LinuxAccessibility
    a = LinuxAccessibility.__new__(LinuxAccessibility)
    a.pyatspi = _fake_pyatspi(desktop)
    a.budget_s, a.max_depth, a.available, a.reason, a.last_pid = 2.0, 25, True, "", None
    a.active_window_fn = lambda: active
    return a


def _mousepad(pid=10, active=False):
    file_menu = _Node("menu", "File", [_Node("menu item", "Quit      ", states=("visible",),
                                             extents=(-2147483648, -2147483648, 1, 1))], extents=(400, 217, 38, 25))
    bar = _Node("menu bar", "", [file_menu], extents=(400, 217, 640, 25))
    frame = _Node("frame", "Untitled 1 - Mousepad", [bar, _Node("text", "", extents=(401, 269, 638, 425))],
                  states=("showing", "visible") + (("active",) if active else ()), extents=(399, 197, 642, 505))
    return _Node("application", "mousepad", [frame], pid=pid)


def test_frontmost_follows_the_window_manager_not_a_stale_atspi_state():
    desktop = _Node("desktop", "", [_mousepad(pid=10, active=True)])
    a = _a11y(desktop, (99, ("xterm", 20), "va$ shell"))  # xterm in front, no AT-SPI
    assert a.frontmost() == ("xterm", "va$ shell")
    assert a.last_pid == 20
    assert a.snapshot() == []  # screenshot only: never mousepad's elements


def test_menu_bar_menus_are_listed_and_closed_items_dropped():
    desktop = _Node("desktop", "", [_mousepad(pid=10)])
    a = _a11y(desktop, (5, ("mousepad", 10), "Untitled 1 - Mousepad"))
    assert a.frontmost() == ("mousepad", "Untitled 1 - Mousepad")
    assert a.last_pid == 10
    els = a.snapshot()
    labels = [(e.role, e.label) for e in els]
    assert ("menu button", "File") in labels
    assert not any("Quit" in e.label for e in els)
    assert any(e.role == "text area" for e in els)


def test_without_x11_the_atspi_active_frame_is_used():
    desktop = _Node("desktop", "", [_mousepad(pid=10, active=True)])
    a = _a11y(desktop, None)
    assert a.frontmost() == ("mousepad", "Untitled 1 - Mousepad")
    assert a.last_pid == 10


# ---- speech to text: PocketSphinx and the auto fallback ------------------------------------

class _Broken:
    name = "faster_whisper"

    async def warmup(self):
        raise OSError("cannot reach huggingface.co")

    async def transcribe(self, audio, sample_rate=16000):
        raise OSError("model not loaded")


class _Sphinx:
    name = "pocketsphinx"

    def __init__(self):
        self.warmed = False

    async def warmup(self):
        self.warmed = True

    async def transcribe(self, audio, sample_rate=16000):
        return "hello world"


def test_fallback_stt_switches_once_and_says_so():
    from voice_agent.audio.stt import FallbackSTT, PocketSphinxSTT
    notices = []
    stt = FallbackSTT(_Broken(), _Sphinx, on_notice=notices.append)
    asyncio.run(stt.warmup())
    assert stt.fell_back and stt.name == "pocketsphinx" and stt.active.warmed
    assert asyncio.run(stt.transcribe(np.zeros(1600, dtype=np.float32))) == "hello world"
    assert notices == [PocketSphinxSTT.FALLBACK_NOTICE]
    assert "huggingface" in stt.reason


def test_fallback_stt_on_first_transcription():
    from voice_agent.audio.stt import FallbackSTT
    stt = FallbackSTT(_Broken(), _Sphinx)
    assert asyncio.run(stt.transcribe(np.zeros(1600, dtype=np.float32))) == "hello world"


def test_make_stt_auto_without_whisper_uses_pocketsphinx(monkeypatch):
    import voice_agent.audio as A
    from voice_agent.audio.stt import FallbackSTT, PocketSphinxSTT
    from voice_agent.config import AudioConfig
    monkeypatch.setattr(A, "_platform", lambda: ("linux", "x86_64"))
    monkeypatch.setattr(A, "_whispercpp_alive", lambda url: False)
    monkeypatch.setattr(A, "_importable", lambda m: m == "pocketsphinx")
    stt = A.make_stt(AudioConfig())
    assert isinstance(stt, PocketSphinxSTT) and stt.notice == PocketSphinxSTT.FALLBACK_NOTICE
    monkeypatch.setattr(A, "_importable", lambda m: m in ("pocketsphinx", "faster_whisper"))
    assert isinstance(A.make_stt(AudioConfig()), FallbackSTT)
    monkeypatch.setattr(A, "_importable", lambda m: m == "faster_whisper")
    assert type(A.make_stt(AudioConfig())).__name__ == "FasterWhisperSTT"


def test_make_stt_pocketsphinx_missing(monkeypatch):
    import voice_agent.audio as A
    from voice_agent.config import AudioConfig
    monkeypatch.setattr(A, "_importable", lambda m: False)
    with pytest.raises(A.BackendUnavailable, match="pocketsphinx"):
        A.make_stt(AudioConfig(stt="pocketsphinx"))


def test_runtime_shows_the_fallback_notice(monkeypatch):
    from voice_agent.config import Config
    from voice_agent.events import EventBus
    from voice_agent.runtime import Runtime

    class Stt:
        notice = "using PocketSphinx"
        on_notice = None
    rt = Runtime(Config())
    rt.bus, rt.stt = EventBus(), Stt()
    rt._wire_stt_notices()
    assert [e.data["message"] for e in rt.bus.of_type("notice")] == ["using PocketSphinx"]
    rt.stt.on_notice("later fallback")
    assert rt.bus.of_type("notice")[-1].data["message"] == "later fallback"


def test_atspi_call_timeouts_are_bounded():
    from voice_agent.screen import a11y_linux as A
    calls = []
    assert A.set_call_timeouts(types.SimpleNamespace(setTimeout=lambda a, b: calls.append((a, b)))) is True
    assert calls == [(A.CALL_TIMEOUT_MS, A.STARTUP_TIMEOUT_MS)] and A.STARTUP_TIMEOUT_MS < 15000
    assert A.set_call_timeouts(types.SimpleNamespace()) is False


# ---- the agent's own key presses must not fire its hotkeys (X11 has no injected flag) ------------

def test_selfkeys_consumes_only_what_the_agent_just_posted():
    from voice_agent.actions import selfkeys as K
    K.expect(["esc", "ctrl", "alt", "k"], now=100.0)
    assert K.consume("esc", now=100.1) and K.consume("ctrl_l", now=100.1)
    assert not K.consume("esc", now=100.1)  # only as many as were posted
    assert not K.consume("k", now=102.0)    # expired
    K.expect_text("Hi there!", now=200.0)
    assert K.consume("shift", now=200.0) and K.consume("H", now=200.0) and K.consume("space", now=200.0)
    assert K.canonical("Return") == "enter" and K.canonical("alt_r") == "alt" and K.canonical(" ") == "space"
    assert K.key_name(types.SimpleNamespace(char="k")) == "k"
    assert K.key_name(types.SimpleNamespace(char=None, name="esc")) == "esc"


def test_hotkey_manager_ignores_keys_the_executor_posted(pg, monkeypatch):
    from tests.test_ui_hotkeys import FakeKey, FakeKeyCode, make_mgr
    mgr, events, _, lis = make_mgr()
    pg.KEYBOARD_KEYS = list(pg.KEYBOARD_KEYS) + ["k"]
    ex = DesktopExecutor("linux")
    asyncio.run(ex.run(Action(kind="key", keys=["ctrl", "alt", "k"])))
    for k in (FakeKey.ctrl, FakeKey.alt, FakeKeyCode("k")):  # what the X server echoes back
        lis.on_press(k)
    for k in (FakeKey.ctrl, FakeKey.alt, FakeKeyCode("k")):
        lis.on_release(k)
    assert events == []
    for k in (FakeKey.ctrl, FakeKey.alt, FakeKeyCode("k")):  # the user's own combo still works
        lis.on_press(k)
    assert events == ["kill"]


def test_atspi_calls_run_on_one_dedicated_thread():
    import threading as th
    from voice_agent.screen.a11y_linux import AtspiThread
    t = AtspiThread(set_context=False)
    names = {t.run(lambda: th.current_thread().name) for _ in range(5)}
    assert len(names) == 1 and next(iter(names)).startswith("atspi")


def test_walk_retries_once_after_a_call_failed():
    desktop = _Node("desktop", "", [_mousepad(pid=10)])
    a = _a11y(desktop, (5, ("mousepad", 10), "Untitled 1 - Mousepad"))
    real = a._fetch
    calls = {"n": 0}

    def flaky(acc):
        calls["n"] += 1
        if calls["n"] == 2:  # the frame's first child times out once
            raise TimeoutError("no reply")
        return real(acc)
    a._fetch = flaky
    els = a.snapshot()
    assert any(e.role == "text area" for e in els) and any(e.label == "File" for e in els)


# ---- CI: a helper app that dies on start reports why; doctor survives mouseinfo -------------

def test_window_of_fails_fast_with_the_helper_stderr(tmp_path, monkeypatch):
    from voice_agent.prove import platform_linux as PL
    from voice_agent.prove.platform import PlatformUnavailable

    plat = PL.LinuxPlatform.__new__(PL.LinuxPlatform)
    plat._procs, plat._env, plat.workdir = {}, dict(), tmp_path
    script = "import sys; sys.stderr.write(\"ValueError: Namespace Gtk not available\\n\"); sys.exit(1)"
    proc = plat._spawn("other", [sys.executable, "-c", script])
    proc.wait(10)
    monkeypatch.setattr(PL, "_run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", ""))
    with pytest.raises(PlatformUnavailable, match="exited with code 1 before showing a window: "
                                                  "ValueError: Namespace Gtk not available"):
        plat._window_of(proc.pid, timeout=5)
    assert (tmp_path / "other.stderr.log").exists()


def test_doctor_desktop_check_guards_mouseinfo_on_linux(monkeypatch):
    from voice_agent import doctor
    from voice_agent.config import Config

    seen = []
    monkeypatch.setattr(pgload, "guard_mouseinfo", lambda platform=sys.platform, tk_available=None: seen.append(platform))
    d = doctor.Doctor(Config(), platform="linux")
    monkeypatch.setitem(sys.modules, "pyautogui", types.ModuleType("pyautogui"))
    ok, _ = d._importable("pyautogui")
    assert ok and seen == ["linux"]


def test_snapshot_looks_again_when_a_fresh_app_misses_a_call(monkeypatch):
    from voice_agent.screen import a11y_linux as AL
    monkeypatch.setattr(AL.time, "sleep", lambda s: None)
    app = _mousepad(pid=10, active=True)

    class Flaky(_Node):
        fails = 1

        @property
        def childCount(self):
            if Flaky.fails:
                Flaky.fails -= 1
                raise TimeoutError("no reply within 800 ms")  # CI's first S1 observation
            return len(self.children)
    flaky = Flaky("application", "mousepad", app.children, pid=10)
    a = _a11y(_Node("desktop", "", [flaky]), (5, ("mousepad", 10), "Untitled 1 - Mousepad"))
    els = a.snapshot()
    assert Flaky.fails == 0 and any(e.role == "text area" for e in els)


def test_snapshot_does_not_retry_an_app_without_accessibility(monkeypatch):
    from voice_agent.screen import a11y_linux as AL
    sleeps = []
    monkeypatch.setattr(AL.time, "sleep", sleeps.append)
    a = _a11y(_Node("desktop", "", [_mousepad(pid=10)]), (99, ("xterm", 20), "va$"))
    assert a.snapshot() == [] and sleeps == []


def test_a_node_that_one_walk_missed_is_merged_from_another():
    # CI: the File menu's calls stalled in one whole-window walk, and the result lacked File
    desktop = _Node("desktop", "", [_mousepad(pid=10)])
    a = _a11y(desktop, (5, ("mousepad", 10), "Untitled 1 - Mousepad"))
    real, calls = a._fetch, {"file": 0, "text": 0}

    def stalls(acc):
        if acc.name == "File":
            calls["file"] += 1
            if calls["file"] <= 2:  # walk 1: the call and its immediate retry both time out
                raise TimeoutError("no reply within 800 ms")
        if acc.role == "text":
            calls["text"] += 1
            if calls["text"] >= 2:  # later walks lose the text area instead
                raise TimeoutError("no reply within 800 ms")
        return real(acc)
    a._fetch = stalls
    els = a.snapshot()
    labels = [(e.role, e.label) for e in els]
    assert ("menu button", "File") in labels and any(e.role == "text area" for e in els)
    assert [e.id for e in els] == list(range(1, len(els) + 1))


def test_a_node_whose_first_call_stalls_is_asked_again():
    desktop = _Node("desktop", "", [_mousepad(pid=10)])
    a = _a11y(desktop, (5, ("mousepad", 10), "Untitled 1 - Mousepad"))
    real, seen = a._fetch, []

    def first_call_stalls(acc):
        if acc.name == "File" and not seen:
            seen.append(acc)
            raise TimeoutError("no reply within 800 ms")
        return real(acc)
    a._fetch = first_call_stalls
    assert any(e.label == "File" for e in a.snapshot()) and a._errors == 0


def test_marker_command_is_relative_to_the_terminal_folder(tmp_path):
    from voice_agent.prove import platform_linux as PL
    from voice_agent.safety.labels import secret_kind
    plat = PL.LinuxPlatform.__new__(PL.LinuxPlatform)
    plat.workdir = tmp_path / "20261224-034920-linux-scripted" / "tmp"
    assert plat.marker_command(plat.workdir / "va_yes.txt") == "touch va_yes.txt"
    assert secret_kind("touch va_yes.txt") is None
    assert plat.marker_command(tmp_path / "x y.txt") == f"touch '{tmp_path / 'x y.txt'}'"


def test_timestamp_folder_is_not_a_card_but_grouped_cards_are():
    from voice_agent.safety.labels import secret_kind as sk
    assert sk("touch /home/runner/evidence/20261224-034920-linux-scripted/tmp/va_yes.txt") is None
    assert sk("4111 1111 1111 1111") == "a card number"
    assert sk("4111-1111-1111-1111") == "a card number"
    assert sk("3782 822463 10005") == "a card number"
    assert sk("4111111111111111") == "a card number"


def test_linux_a11y_refuses_to_start_without_a_session_bus(monkeypatch, tmp_path):
    import importlib.util

    import pytest as _pytest

    from voice_agent.screen import a11y_linux as AL
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    for var in ("DBUS_SESSION_BUS_ADDRESS", "DISPLAY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    with _pytest.raises(RuntimeError, match="D-Bus"):
        AL._check_can_start()
    (tmp_path / "bus").write_text("")
    AL._check_can_start()  # a bus socket is enough


def test_num_gpu_option_reads_from_the_environment():
    from voice_agent.config import Config
    assert Config().with_env({"VA_OLLAMA__NUM_GPU": "0"}).ollama.num_gpu == 0
    assert Config().with_env({}).ollama.num_gpu is None
