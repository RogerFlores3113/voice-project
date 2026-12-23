"""Overlay static files: no external resources, required controls present; overlay/menubar helpers."""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from voice_agent.ui import menubar, overlay

STATIC = Path(__file__).resolve().parents[1] / "voice_agent" / "ui" / "static"
FILES = ["overlay.html", "overlay.css", "overlay.js"]


@pytest.mark.parametrize("name", FILES)
def test_no_external_references(name: str) -> None:
    text = (STATIC / name).read_text(encoding="utf-8")
    assert not re.search(r"https?://", text, re.I), f"{name} references an external URL"
    assert "//cdn" not in text and "fonts.googleapis" not in text
    assert "@import" not in text


def test_html_has_required_controls_and_accessibility() -> None:
    html = (STATIC / "overlay.html").read_text(encoding="utf-8")
    for el_id in ("status", "transcript", "current", "log", "confirm", "confirm-yes", "confirm-no",
                  "stop", "mic", "text-input"):
        assert f'id="{el_id}"' in html, el_id
    assert html.count('aria-live="polite"') >= 3
    assert "pywebview-drag-region" in html
    for btn in re.findall(r"<button[^>]*>", html):
        assert "aria-label=" in btn, btn
    # only same-origin assets
    assert re.findall(r'(?:src|href)="([^"]+)"', html) == ["/static/overlay.css", "/static/overlay.js"]


def test_js_safety_behaviours() -> None:
    js = (STATIC / "overlay.js").read_text(encoding="utf-8")
    assert '"Escape"' in js  # Esc stops
    assert 'e.key === "Enter") { e.preventDefault(); }' in js  # Enter on Yes does not approve
    assert "els.no.focus()" in js  # No gets focus, never Yes
    assert "YES_ARM_MS" in js
    assert "scheduleReconnect" in js and "backoff" in js
    assert "/api/stop" in js  # Stop falls back to REST when the socket is down
    assert "innerHTML" not in js  # event text is always set as text, never HTML


def test_overlay_position_and_url() -> None:
    assert overlay.top_right_position(1440, 900) == (1440 - 360 - 24, 48)
    assert overlay.top_right_position(None, None) == (None, None)
    assert overlay.overlay_url("http://127.0.0.1:1/?token=a") == "http://127.0.0.1:1/?token=a&overlay=1"


def test_run_overlay_with_fake_webview() -> None:
    created: dict = {}

    class Events:
        def __init__(self) -> None:
            self.closed = Hooks()

    class Hooks(list):
        def __iadd__(self, fn):  # pywebview event syntax
            self.append(fn)
            return self

    class FakeWebview:
        screens = [SimpleNamespace(width=1920, height=1080)]

        def create_window(self, title, url, **kw):
            created.update(title=title, url=url, **kw)
            return SimpleNamespace(events=Events())

        def start(self, debug=False):
            created["started"] = True

    assert overlay.run_overlay("http://127.0.0.1:5/?token=x", webview=FakeWebview(), on_closed=lambda: None)
    assert created["on_top"] is True and created["frameless"] is True and created["resizable"] is True
    assert created["x"] == 1920 - 360 - 24 and created["started"]
    assert created["url"].endswith("overlay=1")


def test_run_overlay_without_pywebview_returns_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overlay, "load_webview", lambda: None)
    assert overlay.run_overlay("http://127.0.0.1:5/") is False


def test_browser_fallback_logs_hint(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    opened: list[str] = []
    monkeypatch.setattr(overlay.webbrowser, "open", lambda url, new=0: opened.append(url) or True)
    with caplog.at_level("WARNING", logger="voice_agent.ui"):
        logger = __import__("logging").getLogger("voice_agent")
        prop = logger.propagate
        logger.propagate = True
        try:
            assert overlay.open_in_browser("http://127.0.0.1:5/?token=x")
        finally:
            logger.propagate = prop
    assert opened == ["http://127.0.0.1:5/?token=x"]
    assert "voice-agent[overlay]" in caplog.text


def test_menubar_glyphs_and_fake_rumps() -> None:
    assert menubar.glyph_for("listening") == "VA ●"
    assert menubar.glyph_for("bogus") == "VA ◯"
    assert menubar.glyph_for("idle", hands_free=True) == "VA ◉"

    calls: list[str] = []

    class Item:
        def __init__(self, title, callback=None):
            self.title, self.callback, self.state = title, callback, 0

        def set_callback(self, cb):
            self.callback = cb

    class App:
        def __init__(self, name, title=None, quit_button=None):
            self.title, self.menu = title, []

        def run(self):
            calls.append("run")

    class Timer:
        def __init__(self, fn, interval):
            self.fn = fn

        def start(self):
            calls.append("timer")

    fake = SimpleNamespace(App=App, MenuItem=Item, Timer=Timer, quit_application=lambda: calls.append("quit_app"))
    controls = menubar.MenuBarControls(
        get_status=lambda: ("thinking", False), talk=lambda: calls.append("talk"),
        stop=lambda: calls.append("stop"), show_overlay=lambda: calls.append("show"),
        open_config=lambda: calls.append("config"), quit=lambda: calls.append("quit"))
    assert menubar.run_menubar(controls, rumps=fake) is True
    assert calls == ["timer", "run"]


def test_menubar_unavailable_off_mac(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(menubar.sys, "platform", "linux")
    assert menubar.load_rumps() is None
    ctl = menubar.MenuBarControls(get_status=lambda: ("idle", False), talk=print, stop=print,
                                  show_overlay=print, open_config=print, quit=print)
    assert menubar.run_menubar(ctl) is False
