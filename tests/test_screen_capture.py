import io
import sys
import types

import pytest
from PIL import Image

from voice_agent.screen import make_screen
from voice_agent.screen.capture import (
    MacScreen,
    MssScreen,
    ScreenCaptureError,
    ScreenPermissionError,
    looks_blank,
)


def png(size, color):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def test_looks_blank():
    assert looks_blank(png((200, 100), "black"))
    assert not looks_blank(png((200, 100), (40, 70, 140)))
    img = Image.new("RGB", (200, 100), "black")
    img.paste((255, 255, 255), (10, 10, 60, 30))
    assert not looks_blank(img)


def test_make_screen_platforms():
    assert isinstance(make_screen("darwin"), MacScreen)
    assert isinstance(make_screen("linux"), MssScreen)
    assert isinstance(make_screen("win32"), MssScreen)


@pytest.fixture
def fake_mss(monkeypatch):
    calls = {"grabs": []}

    class Shot:
        size = (4, 2)
        rgb = bytes([10, 20, 30] * 8)

    class Sct:
        monitors = [{"left": 0, "top": 0, "width": 3000, "height": 1000},
                    {"left": 0, "top": 0, "width": 1440, "height": 900}]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def grab(self, mon):
            calls["grabs"].append(mon)
            return Shot()

    mss = types.ModuleType("mss")
    mss.mss = Sct
    tools = types.ModuleType("mss.tools")

    def to_png(rgb, size, level=6, output=None):
        img = Image.frombytes("RGB", size, rgb)
        b = io.BytesIO()
        img.save(b, format="PNG")
        return b.getvalue()

    tools.to_png = to_png
    mss.tools = tools
    monkeypatch.setitem(sys.modules, "mss", mss)
    monkeypatch.setitem(sys.modules, "mss.tools", tools)
    monkeypatch.setitem(sys.modules, "pyautogui", None)  # no display
    return calls


def test_mss_screen_primary_monitor(fake_mss):
    s = MssScreen()
    assert s.size() == (1440, 900)
    data = s.capture_png()
    assert Image.open(io.BytesIO(data)).size == (4, 2)
    assert fake_mss["grabs"][0]["width"] == 1440


def test_mss_missing_gives_clear_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "mss", None)
    with pytest.raises(ScreenCaptureError, match="voice-agent\\[desktop\\]"):
        MssScreen().capture_png()


def test_mac_screen_permission_denied(monkeypatch, fake_mss):
    quartz = types.ModuleType("Quartz")
    quartz.CGPreflightScreenCaptureAccess = lambda: False
    monkeypatch.setitem(sys.modules, "Quartz", quartz)
    with pytest.raises(ScreenPermissionError, match="Screen Recording"):
        MacScreen().capture_png()


def test_mac_screen_falls_back_to_mss_and_detects_black(monkeypatch, fake_mss):
    monkeypatch.setitem(sys.modules, "Quartz", None)  # no pyobjc
    s = MacScreen()
    assert s.size() == (1440, 900)
    assert Image.open(io.BytesIO(s.capture_png())).size == (4, 2)

    import voice_agent.screen.capture as cap

    monkeypatch.setattr(cap.MssScreen, "capture_png", lambda self: png((100, 60), "black"))
    with pytest.raises(ScreenPermissionError, match="black"):
        MacScreen().capture_png()


def test_mac_screen_quartz_path(monkeypatch, fake_mss):
    quartz = types.ModuleType("Quartz")
    quartz.CGPreflightScreenCaptureAccess = lambda: True
    quartz.CGMainDisplayID = lambda: 1

    class Size:
        width, height = 1512, 982

    class Bounds:
        size = Size()

    quartz.CGDisplayBounds = lambda did: Bounds()
    quartz.CGDisplayCreateImage = lambda did: "cgimage"
    monkeypatch.setitem(sys.modules, "Quartz", quartz)
    import voice_agent.screen.capture as cap

    monkeypatch.setattr(cap, "cgimage_to_png", lambda image: png((3024, 1964), "black"))
    s = MacScreen()
    assert s.size() == (1512, 982)
    # permission confirmed by preflight: a black frame is a real black screen, not an error
    assert Image.open(io.BytesIO(s.capture_png())).size == (3024, 1964)
