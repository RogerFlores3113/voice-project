"""Round-1 overlay window settings (macOS native tweaks through pywebview), with fakes."""
from types import SimpleNamespace

from voice_agent.ui import overlay


class NSWindow:
    def __init__(self):
        self.calls = []

    def setSharingType_(self, v):
        self.calls.append(("sharing", v))

    def setCollectionBehavior_(self, v):
        self.calls.append(("spaces", v))


class NSApp:
    def __init__(self):
        self.policy = None

    def setActivationPolicy_(self, v):
        self.policy = v


def test_apply_mac_window_settings():
    win, app = NSWindow(), NSApp()
    assert overlay.apply_mac_window_settings(win, app) == ["sharing", "spaces", "accessory"]
    assert ("sharing", overlay.NS_WINDOW_SHARING_NONE) in win.calls
    behaviour = dict(win.calls)["spaces"]
    assert behaviour & overlay.NS_COLLECTION_CAN_JOIN_ALL_SPACES
    assert behaviour & overlay.NS_COLLECTION_FULLSCREEN_AUXILIARY
    assert app.policy == overlay.NS_ACTIVATION_POLICY_ACCESSORY


def test_apply_mac_window_settings_is_best_effort():
    assert overlay.apply_mac_window_settings(object(), None) == []


def test_ns_window_unwraps_holder():
    win = NSWindow()
    assert overlay._ns_window(win) is win
    assert overlay._ns_window(SimpleNamespace(window=win)) is win


def test_configure_native_window(monkeypatch):
    win = NSWindow()
    waited = []
    window = SimpleNamespace(native=win, events=SimpleNamespace(shown=SimpleNamespace(wait=waited.append)))
    monkeypatch.setattr(overlay, "_on_main_thread", lambda fn: fn())
    overlay.configure_native_window(window, platform="linux")
    assert win.calls == []  # native settings are macOS only
    overlay.configure_native_window(window, platform="darwin")
    assert waited == [overlay.SHOWN_WAIT_S] * 2
    assert [c[0] for c in win.calls] == ["sharing", "spaces"]


def test_run_overlay_passes_configure_hook_to_start():
    started = {}

    class Hooks(list):
        def __iadd__(self, fn):
            self.append(fn)
            return self

    class FakeWebview:
        screens = []

        def create_window(self, title, url, **kw):
            return SimpleNamespace(events=SimpleNamespace(closed=Hooks()))

        def start(self, func=None, args=None, debug=False):
            started.update(func=func, args=args)

    assert overlay.run_overlay("http://127.0.0.1:5/?token=x", webview=FakeWebview())
    assert started["func"].func is overlay.configure_native_window and started["args"] is not None
    assert started["func"].keywords == {"on_frame": None}


def test_window_rect_and_watch_frame_report_changes_only():
    win = SimpleNamespace(x=1000, y=48, width=360, height=480)
    assert overlay.window_rect(win) == (1000, 48, 360, 480)
    assert overlay.window_rect(SimpleNamespace(x=1, y=1, width=0, height=5)) is None
    assert overlay.window_rect(object()) is None
    seen, stop, ticks = [], __import__("threading").Event(), []

    def sleep(_):
        ticks.append(1)
        if len(ticks) == 2:
            win.x = 200
        if len(ticks) == 4:
            stop.set()

    overlay.watch_frame(win, seen.append, stop=stop, sleep=sleep)
    assert seen == [(1000, 48, 360, 480), (200, 48, 360, 480)]


def test_frame_sink_marks_the_frame_native():
    rt = SimpleNamespace(overlay_rect=None)
    overlay.frame_sink(rt)((1, 2, 3, 4))
    assert rt.overlay_rect == (1, 2, 3, 4) and rt.overlay_frame_native is True


def test_run_overlay_wires_on_frame():
    started = {}

    class FakeWebview:
        screens = []

        def create_window(self, title, url, **kw):
            return SimpleNamespace(events=SimpleNamespace())

        def start(self, func=None, args=None, debug=False):
            started.update(func=func)

    sink = lambda r: None  # noqa: E731
    overlay.run_overlay("http://127.0.0.1:5/?token=x", webview=FakeWebview(), on_frame=sink)
    assert started["func"].keywords == {"on_frame": sink}
