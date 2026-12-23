"""Hotkey logic with an injected fake pynput (pynput itself is not needed)."""
from __future__ import annotations

import enum
from types import SimpleNamespace

import pytest

from voice_agent.config import HotkeyConfig
from voice_agent.ui import hotkeys as hk


class FakeKey(enum.Enum):
    alt = "alt"
    alt_r = "alt_r"
    ctrl = "ctrl"
    ctrl_r = "ctrl_r"
    cmd = "cmd"
    shift = "shift"
    esc = "esc"
    f13 = "f13"


class FakeKeyCode:
    def __init__(self, char: str) -> None:
        self.char = char

    @classmethod
    def from_char(cls, c: str) -> "FakeKeyCode":
        return cls(c)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, FakeKeyCode) and other.char == self.char

    def __hash__(self) -> int:
        return hash(self.char)

    def __repr__(self) -> str:
        return f"KeyCode({self.char!r})"


class FakeHotKey:
    def __init__(self, keys, on_activate) -> None:
        self.keys, self.on_activate, self.down = set(keys), on_activate, set()

    @staticmethod
    def parse(s: str):
        out = []
        for part in s.split("+"):
            if part.startswith("<") and part.endswith(">"):
                out.append(FakeKey[part[1:-1]])
            elif len(part) == 1:
                out.append(FakeKeyCode.from_char(part))
            else:
                raise ValueError(part)
        return out

    def press(self, key) -> None:
        if key in self.keys and key not in self.down:
            self.down.add(key)
            if self.down == self.keys:
                self.on_activate()

    def release(self, key) -> None:
        self.down.discard(key)


class FakeListener:
    instances: list["FakeListener"] = []

    def __init__(self, on_press, on_release) -> None:
        self.on_press, self.on_release = on_press, on_release
        self.started = self.stopped = False
        FakeListener.instances.append(self)

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def canonical(self, key):
        return key


KB = SimpleNamespace(Key=FakeKey, KeyCode=FakeKeyCode, HotKey=FakeHotKey, Listener=FakeListener)


class ImmediateLoop:
    """Stands in for asyncio's call_soon_threadsafe: records and runs callbacks."""

    def __init__(self) -> None:
        self.posted = 0

    def call_soon_threadsafe(self, cb, *args):
        self.posted += 1
        cb(*args)


# ---------------------------------------------------------------- pure parsing
def test_parse_key_names_and_chars() -> None:
    assert hk.parse_key("alt_r", KB) is FakeKey.alt_r
    assert hk.parse_key("<ctrl_r>", KB) is FakeKey.ctrl_r
    assert hk.parse_key("F13", KB) is FakeKey.f13
    assert hk.parse_key("`", KB) == FakeKeyCode("`")
    assert hk.parse_key("K", KB) == FakeKeyCode("k")
    with pytest.raises(ValueError):
        hk.parse_key("hyper_left", KB)
    with pytest.raises(ValueError):
        hk.parse_key("", KB)


def test_parse_hotkey() -> None:
    assert hk.parse_hotkey("<ctrl>+<alt>+k", KB) == [FakeKey.ctrl, FakeKey.alt, FakeKeyCode("k")]
    assert hk.parse_hotkey(" <ctrl>+<alt>+<cmd>+k ", KB)[2] is FakeKey.cmd
    with pytest.raises(ValueError):
        hk.parse_hotkey("", KB)


def test_same_key() -> None:
    assert hk.same_key(FakeKeyCode("A"), FakeKeyCode("a"))
    assert not hk.same_key(FakeKey.alt, FakeKey.alt_r)
    assert not hk.same_key(None, FakeKey.alt)


def test_triple_esc_detector_window() -> None:
    d = hk.TripleEscDetector(window_s=1.2)
    assert not d.press(0.0) and not d.press(0.5)
    assert d.press(1.1)  # third within 1.2 s
    assert not d.press(1.2)  # reset after firing
    d2 = hk.TripleEscDetector(window_s=1.2)
    assert not d2.press(0.0) and not d2.press(0.7)
    assert not d2.press(1.5)  # first press fell out of the window
    assert d2.press(1.6)


# ---------------------------------------------------------------- manager
def make_mgr(cfg: HotkeyConfig | None = None, t: list[float] | None = None):
    events: list[str] = []
    clock = iter(t or [i * 0.1 for i in range(100)])
    loop = ImmediateLoop()
    mgr = hk.HotkeyManager(cfg or HotkeyConfig(push_to_talk="ctrl_r", kill="<ctrl>+<alt>+k"), loop,
                           on_ptt_press=lambda: events.append("press"),
                           on_ptt_release=lambda: events.append("release"),
                           on_kill=lambda: events.append("kill"), keyboard=KB, clock=lambda: next(clock))
    assert mgr.start()
    return mgr, events, loop, FakeListener.instances[-1]


def test_ptt_press_release_ignores_key_repeat() -> None:
    mgr, events, loop, lis = make_mgr()
    lis.on_press(FakeKey.ctrl_r)
    lis.on_press(FakeKey.ctrl_r)  # OS key repeat
    lis.on_press(FakeKey.ctrl_r)
    lis.on_release(FakeKey.ctrl_r)
    lis.on_release(FakeKey.ctrl_r)  # stray release
    assert events == ["press", "release"]
    assert loop.posted == 2  # everything goes through call_soon_threadsafe


def test_kill_combo() -> None:
    mgr, events, _, lis = make_mgr()
    for k in (FakeKey.ctrl, FakeKey.alt, FakeKeyCode("k")):
        lis.on_press(k)
    assert events == ["kill"]
    for k in (FakeKey.ctrl, FakeKey.alt, FakeKeyCode("k")):
        lis.on_release(k)


def test_triple_esc_kills_when_enabled() -> None:
    mgr, events, _, lis = make_mgr()
    for _ in range(3):
        lis.on_press(FakeKey.esc)
        lis.on_release(FakeKey.esc)
    assert events == ["kill"]


def test_triple_esc_disabled() -> None:
    cfg = HotkeyConfig(push_to_talk="ctrl_r", kill="<ctrl>+<alt>+k", triple_esc_stops=False)
    mgr, events, _, lis = make_mgr(cfg)
    for _ in range(3):
        lis.on_press(FakeKey.esc)
    assert events == []


def test_char_ptt_key_and_bad_kill_combo_degrades() -> None:
    cfg = HotkeyConfig(push_to_talk="`", kill="<nonsense>+k")
    mgr, events, _, lis = make_mgr(cfg)
    lis.on_press(FakeKeyCode("`"))
    lis.on_release(FakeKeyCode("`"))
    assert events == ["press", "release"]
    assert mgr._kill_hotkey is None


def test_callback_errors_do_not_escape() -> None:
    loop = ImmediateLoop()

    def boom():
        raise RuntimeError("boom")

    mgr = hk.HotkeyManager(HotkeyConfig(push_to_talk="ctrl_r", kill="<ctrl>+<alt>+k"), loop,
                           on_ptt_press=boom, keyboard=KB)
    mgr.start()
    FakeListener.instances[-1].on_press(FakeKey.ctrl_r)  # must not raise


def test_stop_stops_listener() -> None:
    mgr, _, _, lis = make_mgr()
    mgr.stop()
    assert lis.stopped and not mgr.started


def test_missing_pynput_warns_and_returns_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hk, "load_keyboard", lambda: None)
    mgr = hk.HotkeyManager(HotkeyConfig(), ImmediateLoop())
    assert mgr.start() is False


def test_load_keyboard_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real = builtins.__import__

    def fake_import(name, *a, **kw):
        if name.startswith("pynput"):
            raise ImportError("this platform is not supported: no X display")
        return real(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert hk.load_keyboard() is None
