"""Round-1 hotkey fixes: the agent's own (injected) key events are ignored."""
from tests.test_ui_hotkeys import FakeKey, FakeKeyCode, make_mgr
from voice_agent.config import HotkeyConfig
from voice_agent.ui import hotkeys as hk


def test_injected_esc_presses_never_kill():
    mgr, events, _, lis = make_mgr()
    for _ in range(3):
        lis.on_press(FakeKey.esc, True)
        lis.on_release(FakeKey.esc, True)
    assert events == []
    for _ in range(3):
        lis.on_press(FakeKey.esc, False)
    assert events == ["kill"]


def test_injected_modifiers_do_not_arm_the_kill_combo_or_ptt():
    mgr, events, _, lis = make_mgr()
    lis.on_press(FakeKey.ctrl, True)
    lis.on_press(FakeKey.alt, True)
    lis.on_press(FakeKeyCode("k"))
    lis.on_press(FakeKey.ctrl_r, True)
    assert events == []


def test_kill_available():
    mgr, *_ = make_mgr()
    assert mgr.kill_available
    mgr.stop()
    assert not mgr.kill_available
    cfg = HotkeyConfig(push_to_talk="ctrl_r", kill="", triple_esc_stops=False)
    mgr2, *_ = make_mgr(cfg)
    assert not mgr2.kill_available
    assert hk.HotkeyManager(cfg, loop=None).kill_available is False
