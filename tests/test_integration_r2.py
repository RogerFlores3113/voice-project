"""Round-2 integration: web accessibility config, kill-hotkey notice, CLI terminal pids,
token-free printed URL, digital-silence push-to-talk notice."""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from types import SimpleNamespace

import numpy as np
import pytest

import voice_agent.runtime as runtime_mod
import voice_agent.screen as screen_pkg
from tests.test_r1_ui_overlay_js import NODE, msg
from tests.test_r1_ui_overlay_js import run as run_js
from tests.test_runtime_ptt import make_rt
from voice_agent.audio.fake import FakeAudioInput
from voice_agent.config import Config, HotkeyConfig
from voice_agent.screen import macos
from voice_agent.screen.fake import FakeScreen


# ---------------------------------------------------------------- 1. enable_web_accessibility
def test_web_accessibility_defaults_on_and_loads_from_toml(tmp_path) -> None:
    assert Config().screen.enable_web_accessibility is True
    p = tmp_path / "config.toml"
    p.write_text("[screen]\nenable_web_accessibility = false\n", encoding="utf-8")
    warnings: list[str] = []
    cfg = Config.load(p, env={}, warnings=warnings)
    assert cfg.screen.enable_web_accessibility is False
    assert not any("enable_web_accessibility" in w for w in warnings)


@pytest.mark.parametrize("value", [True, False])
def test_make_observer_passes_web_accessibility_to_backend(monkeypatch, value) -> None:
    seen: list[bool] = []

    def fake_make_accessibility(platform=None, *, web_accessibility=True):
        seen.append(web_accessibility)
        return screen_pkg.NullAccessibility("test")

    monkeypatch.setattr(screen_pkg, "make_accessibility", fake_make_accessibility)
    cfg = Config()
    cfg.screen.enable_web_accessibility = value
    screen_pkg.make_observer(cfg, screen=FakeScreen())
    assert seen == [value]


# ---------------------------------------------------------------- 2. kill hotkey notice
class FakeHotkeys:
    def __init__(self, started: bool, kill: bool) -> None:
        self._started, self._kill, self.started = started, kill, False

    def start(self) -> bool:
        self.started = self._started
        return self._started

    @property
    def kill_available(self) -> bool:
        return self.started and self._kill

    def stop(self) -> None:
        self.started = False


def _start_with(monkeypatch, fake: FakeHotkeys, hotkeys_cfg: HotkeyConfig | None = None):
    import voice_agent.ui.hotkeys as hk

    monkeypatch.setattr(hk, "HotkeyManager", lambda *a, **k: fake)
    rt = make_rt()
    if hotkeys_cfg is not None:
        rt.cfg.hotkeys = hotkeys_cfg
    rt.attach_loop()
    rt._start_hotkeys()
    return rt


def _kill_notices(rt):
    return [e.data for e in rt.bus.of_type("notice") if "kill hotkey is off" in e.data.get("message", "")]


async def test_kill_hotkey_unavailable_emits_persistent_notice_and_logs(monkeypatch, caplog) -> None:
    caplog.set_level(logging.WARNING, logger="voice_agent")
    cfg = HotkeyConfig(push_to_talk="alt_r", kill="", triple_esc_stops=False)
    rt = _start_with(monkeypatch, FakeHotkeys(started=True, kill=False), cfg)
    notices = _kill_notices(rt)
    assert len(notices) == 1 and notices[0]["persistent"] is True
    m = notices[0]["message"]
    assert "no kill combo is configured" in m and "Stop button" in m and "screen corner" in m
    assert rt.ui_state()["notice"] == m
    assert any("kill hotkey is off" in r.getMessage() for r in caplog.records)


async def test_hotkeys_failing_to_start_also_reports_kill_off(monkeypatch) -> None:
    rt = _start_with(monkeypatch, FakeHotkeys(started=False, kill=False))
    notices = _kill_notices(rt)
    assert len(notices) == 1 and "could not start" in notices[0]["message"]


async def test_no_kill_notice_when_kill_switch_armed(monkeypatch) -> None:
    rt = _start_with(monkeypatch, FakeHotkeys(started=True, kill=True))
    assert _kill_notices(rt) == [] and "notice" not in rt.ui_state()


def test_kill_off_reason_names_unparsable_combo() -> None:
    hk = SimpleNamespace(started=True)
    cfg = HotkeyConfig(push_to_talk="alt_r", kill="<ctrl>+<bogus>", triple_esc_stops=False)
    assert "'<ctrl>+<bogus>' could not be set up" in runtime_mod.kill_hotkey_off_reason(hk, cfg)


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_overlay_keeps_persistent_notice_after_temporary_ones() -> None:
    res = run_js([{"op": "open"}, msg("notice", message="Kill hotkey off", persistent=True),
                  msg("notice", message="Model loaded.")])
    assert res["notice"] == "Model loaded."
    res = run_js([{"op": "open"}, msg("notice", message="Kill hotkey off", persistent=True),
                  msg("notice", message="Model loaded."), {"op": "timers"}])
    assert res["notice"] == "Kill hotkey off"


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_overlay_shows_persistent_notice_from_hello_state_and_replay() -> None:
    hello = {"op": "msg", "data": {"type": "hello", "data": {"history": [], "state": {"notice": "Kill off"}}}}
    assert run_js([{"op": "open"}, hello])["notice"] == "Kill off"
    replay = {"op": "msg", "data": {"type": "hello", "data": {"history": [
        {"type": "notice", "data": {"message": "old temporary"}},
        {"type": "notice", "data": {"message": "Kill off", "persistent": True}}], "state": {}}}}
    assert run_js([{"op": "open"}, replay])["notice"] == "Kill off"


# ---------------------------------------------------------------- 3. CLI terminal pids
def test_parent_pids_walks_until_init(monkeypatch) -> None:
    monkeypatch.setattr(os, "getppid", lambda: 500)
    tree = {500: 400, 400: 300, 300: 1}
    assert runtime_mod.parent_pids(tree.get) == [500, 400, 300]
    assert runtime_mod.parent_pids(lambda p: p) == [500]  # cycles stop
    assert runtime_mod.parent_pids(lambda p: None) == [500]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows registers its own ancestor pids "
                    "(test_win_ui_runtime.test_register_cli_terminal_on_windows)")
async def test_text_turn_registers_terminal_pids_on_macos(monkeypatch) -> None:
    tracker = macos.TargetTracker(self_pid=1)
    monkeypatch.setattr(macos, "TRACKER", tracker)
    monkeypatch.setattr(runtime_mod, "_is_mac", lambda: True)
    monkeypatch.setattr(runtime_mod, "parent_pids", lambda: [4242, 4241])
    rt = make_rt()
    rt._frontmost_fn = lambda: ("Terminal", 777)
    await rt.text_turn("open safari")
    assert all(tracker.is_self(p) for p in (777, 4242, 4241))
    assert rt.agent.handled == ["open safari"]


async def test_terminal_registration_skipped_off_macos_and_errors_swallowed(monkeypatch) -> None:
    tracker = macos.TargetTracker(self_pid=1)
    monkeypatch.setattr(macos, "TRACKER", tracker)
    monkeypatch.setattr(runtime_mod, "_is_mac", lambda: False)
    monkeypatch.setattr(runtime_mod, "parent_pids", lambda: [4242])
    rt = make_rt()
    await rt.text_turn("x")
    assert not tracker.is_self(4242)

    def boom():
        raise OSError("ps missing")

    monkeypatch.setattr(runtime_mod, "_is_mac", lambda: True)
    monkeypatch.setattr(runtime_mod, "parent_pids", boom)
    res = await rt.text_turn("y")
    assert res.turn.status == "done"


# ---------------------------------------------------------------- 4. token never printed
async def test_printed_and_logged_url_has_no_token(tmp_path, monkeypatch, capsys, caplog) -> None:
    caplog.set_level(logging.INFO, logger="voice_agent")
    monkeypatch.setenv("VA_DATA_DIR", str(tmp_path))
    opened: list[str] = []
    from voice_agent.ui import overlay

    monkeypatch.setattr(overlay, "open_in_browser", lambda url, hint=True: opened.append(url) or True)
    rt = make_rt()
    rt.cfg.audio.mode = "off"
    task = asyncio.ensure_future(rt.run_forever(hotkeys=False, open_browser=True))
    for _ in range(100):
        await asyncio.sleep(0.05)
        if rt._ready.is_set() or task.done():
            break
    try:
        assert rt.token and rt.token in rt.url
        assert "token" not in rt.display_url and rt.display_url == rt.url.split("?")[0]
        err = capsys.readouterr().err
        assert "voice-agent overlay:" in err and rt.token not in err and "?token=" not in err
        assert "ui.json" in err
        assert not any(rt.token in r.getMessage() for r in caplog.records)
        assert opened == [rt.url]  # the browser still gets the full URL
        assert rt.token in (tmp_path / "ui.json").read_text()
    finally:
        rt.request_shutdown()
        await asyncio.wait_for(task, 10)


# ---------------------------------------------------------------- 5. digital silence
async def test_ptt_digital_silence_emits_notice_and_skips_stt() -> None:
    rt = make_rt(["should not be used"])
    rt.mic = FakeAudioInput([np.zeros(16000, dtype=np.float32)])
    rt.ptt_press()
    rt.ptt_release()
    await rt.wait_idle()
    assert rt.stt.calls == 0 and rt.agent.handled == []
    expected = runtime_mod.MSG_MIC_SILENCE_WIN if sys.platform == "win32" else runtime_mod.MSG_MIC_SILENCE
    assert any(e.data["message"] == expected for e in rt.bus.of_type("notice"))
    assert "Privacy & Security > Microphone" in runtime_mod.MSG_MIC_SILENCE
    assert rt.state == "idle"


async def test_ptt_quiet_but_not_digital_silence_still_transcribed() -> None:
    rt = make_rt(["hello"])
    rt.mic = FakeAudioInput([np.full(16000, 1e-4, dtype=np.float32)])
    rt.ptt_press()
    rt.ptt_release()
    await rt.wait_idle()
    assert rt.stt.calls == 1 and rt.agent.handled == ["hello"]
    assert not any(e.data["message"] == runtime_mod.MSG_MIC_SILENCE for e in rt.bus.of_type("notice"))
