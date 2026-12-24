"""Windows hotkeys (pynput quirks, harness-tagged events), the overlay window settings, and the
runtime's Windows focus wiring (focus pin functions, CLI terminal pids, UIPI notice)."""
from __future__ import annotations

import enum
from types import SimpleNamespace

import pytest

from tests.win_fakes import FakeWin32, FakeWindow
from voice_agent.config import HotkeyConfig
from voice_agent.screen import windows as W
from voice_agent.ui import hotkeys as hk
from voice_agent.ui import overlay as ov


# ---- hotkeys -------------------------------------------------------------------------------

class Key(enum.Enum):
    ctrl = "ctrl"
    ctrl_l = "ctrl_l"
    ctrl_r = "ctrl_r"
    alt = "alt"
    alt_l = "alt_l"
    alt_gr = "alt_gr"
    esc = "esc"


NORMAL = {Key.ctrl_l: Key.ctrl, Key.ctrl_r: Key.ctrl, Key.alt_l: Key.alt, Key.alt_gr: Key.alt}


class KeyCode:
    def __init__(self, char=None, vk=None):
        self.char, self.vk = char, vk

    @classmethod
    def from_char(cls, c):
        return cls(char=c)

    def __eq__(self, other):
        if not isinstance(other, KeyCode):
            return False
        if self.char is not None and other.char is not None:
            return self.char == other.char
        return self.vk == other.vk

    def __hash__(self):
        return hash(self.char or self.vk)


class HotKey:
    def __init__(self, keys, on_activate):
        self.keys, self.on_activate, self.down = list(keys), on_activate, []

    @staticmethod
    def parse(s):
        out = []
        for part in s.split("+"):
            out.append(Key[part[1:-1]] if part.startswith("<") else KeyCode.from_char(part))
        return out

    def press(self, key):
        if key in self.keys and key not in self.down:
            self.down.append(key)
            if all(k in self.down for k in self.keys):
                self.on_activate()

    def release(self, key):
        if key in self.down:
            self.down.remove(key)


class Listener:
    last = None

    def __init__(self, on_press, on_release, **kw):
        self.on_press, self.on_release, self.kw = on_press, on_release, kw
        Listener.last = self
        self.daemon = False

    def start(self):
        pass

    def stop(self):
        pass

    def canonical(self, key):  # like pynput: char keys lower-cased, modifiers normalized
        if isinstance(key, KeyCode) and key.char is not None:
            return KeyCode.from_char(key.char.lower())
        return NORMAL.get(key, key)


KB = SimpleNamespace(Key=Key, KeyCode=KeyCode, HotKey=HotKey, Listener=Listener)


class Loop:
    def call_soon_threadsafe(self, cb):
        cb()


def manager(platform="win32"):
    events = []
    cfg = HotkeyConfig(push_to_talk="ctrl_r", kill="<ctrl>+<alt>+k", triple_esc_stops=True)
    mgr = hk.HotkeyManager(cfg, Loop(), on_ptt_press=lambda: events.append("ptt"),
                           on_ptt_release=lambda: events.append("ptt_up"), on_kill=lambda: events.append("kill"),
                           keyboard=KB, platform=platform)
    assert mgr.start()
    return mgr, events, Listener.last


def hook(lis, key, tag, up=False):
    """What pynput's Windows hook does first for every event: run the filter (vkCode, dwExtraInfo)."""
    lis.kw["win32_event_filter"](0x101 if up else 0x100,
                                 SimpleNamespace(dwExtraInfo=tag, vkCode=getattr(key, "vk", None)))


def press_kill(lis, mgr, char, tag=None):
    for k in (Key.ctrl_l, Key.alt_l, KeyCode(char=char, vk=0x4B)):
        if tag is not None:
            hook(lis, k, tag)
        lis.on_press(k, tag is not None)


def test_win_vk_char():
    assert hk.win_vk_char(KeyCode(char=None, vk=0x4B), KB).char == "k"
    assert hk.win_vk_char(KeyCode(char="\x0b", vk=0x4B), KB).char == "k"
    assert hk.win_vk_char(KeyCode(char=None, vk=0x31), KB).char == "1"
    same = KeyCode(char="k", vk=0x4B)
    assert hk.win_vk_char(same, KB) is same
    other = KeyCode(char=None, vk=0x70)  # F1: left alone
    assert hk.win_vk_char(other, KB) is other
    assert hk.win_vk_char(Key.ctrl, KB) is Key.ctrl


@pytest.mark.parametrize("char", [None, "\x0b"])
def test_ctrl_alt_k_fires_on_windows(char):
    mgr, events, lis = manager()
    assert "win32_event_filter" in lis.kw
    press_kill(lis, mgr, char)
    assert events == ["kill"]


def test_ctrl_alt_k_with_control_char_does_not_fire_without_the_fix():
    mgr, events, lis = manager(platform="linux")
    assert "win32_event_filter" not in lis.kw
    press_kill(lis, mgr, "\x0b")
    assert events == []


def test_injected_events_ignored_unless_tagged():
    mgr, events, lis = manager()
    press_kill(lis, mgr, "k", tag=0)  # our own pyautogui presses carry no tag
    lis.on_press(Key.ctrl_r, True)
    assert events == []
    mgr2, events2, lis2 = manager()
    press_kill(lis2, mgr2, "k", tag=hk.HARNESS_TAG)  # the proof harness's keyboard
    assert events2 == ["kill"]
    hook(lis2, Key.ctrl_r, hk.HARNESS_TAG)
    lis2.on_press(Key.ctrl_r, True)
    hook(lis2, Key.ctrl_r, hk.HARNESS_TAG, up=True)
    lis2.on_release(Key.ctrl_r, True)
    assert events2 == ["kill", "ptt", "ptt_up"]


def test_tag_follows_its_own_event_while_the_agent_types():
    """pynput runs the filter in the hook and the callbacks later, from a queue: the agent's own
    (untagged) typing is hooked in between the harness's keys. Each tag must stay with its event."""
    mgr, events, lis = manager()
    combo = [Key.ctrl_l, Key.alt_l, KeyCode(char=None, vk=0x4B)]
    typed = [KeyCode(char=c, vk=ord(c.upper())) for c in "abc"]
    queue = []
    for harness, agent in zip(combo, typed):  # hook order: harness key, agent key, ...
        hook(lis, harness, hk.HARNESS_TAG)
        queue.append(harness)
        hook(lis, agent, 0)
        queue.append(agent)
    for k in queue:  # the message loop then runs the callbacks in the same order
        lis.on_press(k, True)
    assert events == ["kill"]


def test_agent_keys_are_not_taken_for_the_harness():
    mgr, events, lis = manager()
    hook(lis, Key.ctrl_l, hk.HARNESS_TAG)  # a tagged ctrl is pending...
    for k in (Key.alt_l, KeyCode(char=None, vk=0x4B)):  # ...but alt+k come from the agent
        hook(lis, k, 0)
    for k in (Key.ctrl_l, Key.alt_l, KeyCode(char=None, vk=0x4B)):
        lis.on_press(k, True)
    assert events == []


def test_stale_tags_expire():
    clock = [0.0]
    cfg = HotkeyConfig(push_to_talk="ctrl_r", kill="<ctrl>+<alt>+k", triple_esc_stops=True)
    events = []
    mgr = hk.HotkeyManager(cfg, Loop(), on_ptt_press=lambda: events.append("ptt"), keyboard=KB,
                           platform="win32", clock=lambda: clock[0])
    assert mgr.start()
    lis = Listener.last
    hook(lis, Key.ctrl_r, hk.HARNESS_TAG)  # its callback never ran (pynput could not map it)
    clock[0] += hk.TAG_TTL_S + 1
    lis.on_press(Key.ctrl_r, True)  # a later, untagged injected ctrl_r: the agent's own
    assert events == []


def test_filter_never_suppresses():
    mgr, _, lis = manager()
    assert lis.kw["win32_event_filter"](0x100, SimpleNamespace(dwExtraInfo=5)) is True
    assert lis.kw["win32_event_filter"](0x100, object()) is True and mgr._last_extra == 0


# ---- overlay ------------------------------------------------------------------------------

def overlay_api(pid=4242):
    api = FakeWin32([FakeWindow(42, pid, "voice-agent overlay", "WindowsForms10.Window", ex_style=W.WS_EX_APPWINDOW,
                                rect=(1500, 48, 540, 720))], procs={pid: (1, "python.exe")}, foreground=42)
    return api


def test_apply_win_window_settings():
    api = overlay_api()
    applied = ov.apply_win_window_settings(42, api)
    assert applied == ["exclude_from_capture", "toolwindow", "topmost"]
    ex = api.wins[42].ex_style
    assert ex & W.WS_EX_TOOLWINDOW and not ex & W.WS_EX_APPWINDOW
    assert ("affinity", 42, W.WDA_EXCLUDEFROMCAPTURE) in api.calls
    hides = [c for c in api.calls if c[0] == "show_window"]
    assert hides == [("show_window", 42, ov.SW_HIDE), ("show_window", 42, ov.SW_SHOWNOACTIVATE)]


def test_old_windows_gets_black_capture_instead():
    api = overlay_api()
    api.affinity_ok = {W.WDA_EXCLUDEFROMCAPTURE: False, W.WDA_MONITOR: True}
    assert ov.apply_win_window_settings(42, api)[0] == "capture_black"


def test_configure_windows_window_reports_the_native_frame(monkeypatch):
    import os

    api = overlay_api(pid=os.getpid())
    frames = []
    started = []

    class T:
        def __init__(self, target, args, daemon, name):
            started.append((target, args))

        def start(self):
            target, args = started[-1]
            geo, cb = args
            cb(ov.window_rect(geo))  # one poll

    monkeypatch.setattr(ov.threading, "Thread", T)
    hwnd = ov.configure_windows_window(SimpleNamespace(title="voice-agent overlay"), frames.append, api=api)
    assert hwnd == 42
    assert frames == [(1500, 48, 540, 720)]
    assert api.wins[42].ex_style & W.WS_EX_TOOLWINDOW


def test_find_overlay_hwnd_waits_for_the_window():
    api = FakeWin32([], procs={4242: (1, "python.exe")})
    t = {"now": 0.0}

    def sleep(s):
        t["now"] += s
        if t["now"] > 0.25 and 42 not in api.wins:
            api.add(FakeWindow(42, 4242, "voice-agent overlay"))

    assert ov.find_overlay_hwnd("voice-agent overlay", api, pid=4242, sleep=sleep, clock=lambda: t["now"]) == 42
    assert ov.find_overlay_hwnd("missing", api, pid=4242, wait_s=0.2, sleep=sleep, clock=lambda: t["now"]) is None


def test_hwnd_geometry_raises_when_gone():
    api = overlay_api()
    geo = ov.HwndGeometry(42, api)
    assert (geo.x, geo.y, geo.width, geo.height) == (1500, 48, 540, 720)
    del api.wins[42]
    assert ov.window_rect(geo) is None


def test_run_overlay_asks_for_edgechromium_on_windows(monkeypatch):
    calls = {}

    class WV:
        screens = [SimpleNamespace(width=1920, height=1080)]

        def create_window(self, title, url, **kw):
            return SimpleNamespace(events=SimpleNamespace(closed=[]), title=title)

        def start(self, func=None, args=None, gui=None, debug=False):
            calls.update(gui=gui)

    monkeypatch.setattr(ov.sys, "platform", "win32")
    ov.run_overlay("http://127.0.0.1:1/?t=x", webview=WV())
    assert calls["gui"] == "edgechromium"
    monkeypatch.setattr(ov.sys, "platform", "linux")
    ov.run_overlay("http://127.0.0.1:1/?t=x", webview=WV())
    assert calls["gui"] is None


# ---- runtime wiring -------------------------------------------------------------------------

@pytest.mark.real_desktop
def test_platform_focus_fns_on_windows(monkeypatch):
    from voice_agent import runtime

    monkeypatch.setattr(runtime.sys, "platform", "win32")
    front, activate, behind = runtime._platform_focus_fns()
    assert (front, activate, behind) == (W.frontmost_app, W.activate_app, W.app_behind)
    assert runtime._platform_title_fn() is W.front_window_title


async def test_register_cli_terminal_on_windows(monkeypatch):
    from voice_agent import runtime
    from voice_agent.config import Config
    from voice_agent.screen.macos import TRACKER

    monkeypatch.setattr(runtime.sys, "platform", "win32")
    monkeypatch.setattr(W, "ancestor_pids", lambda: [7001, 7002])
    rt = runtime.Runtime(Config())
    rt._frontmost_fn = lambda: ("WindowsTerminal", 7002)
    await rt._register_cli_terminal()
    assert {7001, 7002} <= rt._self_pids
    assert TRACKER.is_self(7001)


async def test_uipi_notice_once_per_process(monkeypatch):
    from voice_agent import runtime
    from voice_agent.config import Config

    monkeypatch.setattr(runtime.sys, "platform", "win32")
    monkeypatch.setattr(W, "input_blocked", lambda pid: pid == 99)
    rt = runtime.Runtime(Config())
    notices = []
    rt.bus = SimpleNamespace(emit=lambda kind, **kw: notices.append(kw.get("message")))
    rt._frontmost_fn = lambda: ("Taskmgr", 99)
    await rt.note_frontmost()
    await rt.note_frontmost()
    rt._frontmost_fn = lambda: ("Notepad", 5)
    await rt.note_frontmost()
    assert len(notices) == 1 and "Taskmgr runs as administrator" in notices[0]
    assert rt.target_app == "Notepad"


def test_mic_silence_message_names_the_windows_switch():
    from voice_agent import runtime

    assert "Let desktop apps access your microphone" in runtime.MSG_MIC_SILENCE_WIN


def test_affinity_retried_on_the_gui_thread():
    api = overlay_api()
    api.affinity_ok = {}
    ran = []

    def on_gui(fn):
        ran.append(fn)
        api.affinity_ok = {W.WDA_EXCLUDEFROMCAPTURE: True}
        return fn()

    assert ov.apply_win_window_settings(42, api, on_gui)[0] == "exclude_from_capture"
    assert len(ran) == 1


def test_native_hwnd():
    win = SimpleNamespace(native=SimpleNamespace(Handle=SimpleNamespace(ToInt64=lambda: 1234)))
    assert ov.native_hwnd(win) == 1234
    assert ov.native_hwnd(SimpleNamespace(native=SimpleNamespace(Handle=99))) == 99
    assert ov.native_hwnd(SimpleNamespace()) is None
    assert ov.gui_thread_runner(SimpleNamespace(native=None)) is None
