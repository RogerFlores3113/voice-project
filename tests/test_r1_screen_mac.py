"""Round-1 macOS AX fixes, driven by a fake pyobjc ApplicationServices / AppKit.

The fakes follow pyobjc's out-parameter convention ((err, value) tuples) and AX error codes."""
import sys
import time
import types

import pytest

from voice_agent.screen import a11y_mac as M
from voice_agent.screen import macos

CANNOT_COMPLETE, UNSUPPORTED = -25204, -25205
SELF_PID, MAIL_PID, SLACK_PID = 4242, 100, 200


class V:  # stands in for AXValueRef (type name contains "AXValue")
    pass


class AXValueRef(V):
    def __init__(self, t, v):
        self.t, self.v = t, v


class El:
    def __init__(self, attrs, pid=MAIL_PID, hang=0.0):
        self.attrs, self.pid, self.hang = attrs, pid, hang


def pt(x, y):
    return AXValueRef(1, types.SimpleNamespace(x=x, y=y))


def sz(w, h):
    return AXValueRef(2, types.SimpleNamespace(width=w, height=h))


def btn(title, x, y, w=80, h=24, role="AXButton", **kw):
    return El({"AXRole": role, "AXTitle": title, "AXPosition": pt(x, y), "AXSize": sz(w, h), **kw})


def window(children, x=0, y=25, w=900, h=700, title="New Message"):
    return El({"AXRole": "AXWindow", "AXTitle": title, "AXPosition": pt(x, y), "AXSize": sz(w, h),
               "AXChildren": children})


def app(win, pid=MAIL_PID):
    return El({"AXRole": "AXApplication", "AXFocusedWindow": win}, pid=pid)


@pytest.fixture
def ax(monkeypatch):
    """Install fake ApplicationServices + AppKit; returns a namespace to steer them."""
    state = types.SimpleNamespace(focused=None, apps={}, set_attrs=[], calls=0, after_set=None,
                                  bundles={SLACK_PID: ("com.tinyspeck.slackmacgap", "/Applications/Slack.app")})
    names = {SELF_PID: "Python", MAIL_PID: "Mail", SLACK_PID: "Slack"}
    system = El({"AXRole": "AXSystemWide"}, pid=0)

    fake = types.ModuleType("ApplicationServices")
    fake.kAXTrustedCheckOptionPrompt = "p"
    fake.kAXValueCGPointType, fake.kAXValueCGSizeType, fake.kAXValueCGRectType = 1, 2, 3
    state.trusted = True
    fake.AXIsProcessTrustedWithOptions = lambda o: state.trusted
    fake.AXUIElementCreateSystemWide = lambda: system
    fake.AXUIElementCreateApplication = lambda pid: state.apps.get(pid) or El({"AXRole": "AXApplication"}, pid)
    fake.AXUIElementSetMessagingTimeout = lambda el, t: 0
    fake.AXUIElementGetPid = lambda el, _: (0, el.pid)

    def set_attr(el, attr, value):
        state.set_attrs.append((el.pid, attr, value))
        if state.after_set:
            state.after_set()
        return 0

    fake.AXUIElementSetAttributeValue = set_attr

    def touch(el):
        state.calls += 1
        if el.hang:
            time.sleep(el.hang)
            return True
        return False

    def copy(el, attr, _):
        if touch(el):
            return CANNOT_COMPLETE, None
        if el is system and attr == "AXFocusedApplication":
            return (0, state.focused) if state.focused else (CANNOT_COMPLETE, None)
        return (0, el.attrs[attr]) if attr in el.attrs else (UNSUPPORTED, None)

    def multi(el, attrs, opts, _):
        if touch(el):
            return CANNOT_COMPLETE, None
        return 0, [el.attrs.get(a, AXValueRef(5, UNSUPPORTED)) for a in attrs]

    fake.AXUIElementCopyAttributeValue = copy
    fake.AXUIElementCopyMultipleAttributeValues = multi
    fake.AXValueGetType = lambda v: v.t
    fake.AXValueGetValue = lambda v, t, _: (v.t == t, v.v)

    appkit = types.ModuleType("AppKit")

    class RA:
        def __init__(self, pid):
            self.pid = pid

        def localizedName(self):
            return names.get(self.pid, "?")

        def processIdentifier(self):
            return self.pid

        def bundleIdentifier(self):
            return state.bundles.get(self.pid, ("", ""))[0]

        def bundleURL(self):
            path = state.bundles.get(self.pid, ("", ""))[1]
            return types.SimpleNamespace(path=lambda: path) if path else None

    appkit.NSRunningApplication = types.SimpleNamespace(runningApplicationWithProcessIdentifier_=RA)
    appkit.NSWorkspace = types.SimpleNamespace(sharedWorkspace=lambda: types.SimpleNamespace(
        frontmostApplication=lambda: RA(state.focused.pid if state.focused else MAIL_PID)))
    monkeypatch.setitem(sys.modules, "ApplicationServices", fake)
    monkeypatch.setitem(sys.modules, "AppKit", appkit)
    state.tracker = macos.TargetTracker(self_pid=SELF_PID)
    monkeypatch.setattr(macos, "TRACKER", state.tracker)
    monkeypatch.setattr(M, "WEB_AX_SETTLE_S", 0.0)
    monkeypatch.setattr(M, "_dir_exists", lambda p: p.replace("\\", "/").startswith("/Applications/Slack.app/"))
    return state


def make(ax, **kw):
    return M.MacAccessibility(tracker=ax.tracker, **kw)


def test_own_overlay_is_never_observed(ax):
    mail_win = window([btn("Send", 20, 60), btn("Discard", 120, 60)])
    ax.apps[MAIL_PID] = app(mail_win)
    ax.focused = ax.apps[MAIL_PID]
    mac = make(ax)
    assert mac.frontmost() == ("Mail", "New Message")
    overlay = window([btn("Stop", 1150, 80), btn("Yes", 1150, 400)], x=1128, y=48, w=360, h=480,
                     title="voice-agent")
    ax.focused = app(overlay, pid=SELF_PID)
    labels = [e.label for e in mac.snapshot()]
    assert labels == ["Send", "Discard"]
    assert mac.frontmost() == ("Mail", "New Message")
    assert ax.tracker.target() == (MAIL_PID, "Mail")


def test_own_overlay_with_no_previous_app_gives_nothing(ax):
    ax.focused = app(window([btn("Stop", 1150, 80)]), pid=SELF_PID)
    mac = make(ax)
    assert mac.snapshot() == []


def test_workspace_fallback_skips_own_process(ax):
    ax.tracker.update(MAIL_PID, "Mail")
    ax.focused = El({}, pid=SELF_PID)
    assert M.frontmost_app_workspace() == ("Mail", None)


def test_shallow_tree_switches_on_web_accessibility_once_per_pid(ax):
    content = [btn("Send message", 300, 600), btn("Huddle", 700, 40)]
    win = window([btn("", 10, 30, 12, 12)], title="Slack")
    ax.apps[SLACK_PID] = ax.focused = app(win, pid=SLACK_PID)
    ax.after_set = lambda: win.attrs.__setitem__("AXChildren", win.attrs["AXChildren"] + content)
    mac = make(ax)
    labels = [e.label for e in mac.snapshot()]
    assert "Send message" in labels
    # Slack is Electron: only AXManualAccessibility (AXEnhancedUserInterface is for Chromium)
    assert [(p, a, v) for p, a, v in ax.set_attrs] == [(SLACK_PID, "AXManualAccessibility", True)]
    ax.after_set = None
    mac.snapshot()
    assert len(ax.set_attrs) == 1  # tried once per pid


def test_empty_web_area_triggers_web_accessibility(ax):
    many = [btn(f"Tool {i}", 10 + 40 * i, 30, 30, 20) for i in range(10)]
    ax.focused = app(window(many + [El({"AXRole": "AXWebArea", "AXChildren": []})], title="Gmail"), pid=SLACK_PID)
    make(ax).snapshot()
    assert ax.set_attrs and ax.set_attrs[0][1] == "AXManualAccessibility"


def test_web_accessibility_can_be_disabled(ax):
    ax.focused = app(window([]), pid=SLACK_PID)
    make(ax, enable_web_accessibility=False).snapshot()
    assert ax.set_attrs == []


def test_hung_subtree_does_not_blow_the_budget(ax):
    web = El({"AXRole": "AXWebArea"}, hang=0.2)
    ax.focused = app(window([btn("Send", 20, 60), web, btn("Cancel", 120, 60)]))
    mac = make(ax, budget_s=1.0, enable_web_accessibility=False)
    t = time.monotonic()
    labels = [e.label for e in mac.snapshot()]
    assert time.monotonic() - t < 0.6  # one timeout for the hung node, not 13
    assert labels == ["Send", "Cancel"]


def test_hung_app_respects_budget(ax):
    win = window([btn(f"B{i}", 10 * i, 60) for i in range(20)])
    for c in win.attrs["AXChildren"]:
        c.hang = 0.05
    ax.focused = app(win)
    mac = make(ax, budget_s=0.3, enable_web_accessibility=False)
    t = time.monotonic()
    mac.snapshot()
    assert time.monotonic() - t < 0.5


def _table(n_rows, visible=None):
    rows = [El({"AXRole": "AXRow", "AXPosition": pt(0, 100 + 20 * i), "AXSize": sz(600, 20),
                "AXChildren": [btn(f"Message {i}", 0, 100 + 20 * i, 600, 20, role="AXCell", AXValue=f"Message {i}")]})
            for i in range(n_rows)]
    attrs = {"AXRole": "AXTable", "AXPosition": pt(0, 100), "AXSize": sz(600, 600), "AXChildren": rows}
    if visible is not None:
        attrs["AXVisibleRows"] = rows[visible[0]:visible[1]]
    table = El(attrs)
    return El({"AXRole": "AXScrollArea", "AXPosition": pt(0, 100), "AXSize": sz(600, 600), "AXChildren": [table]})


def test_big_table_reads_visible_rows_only(ax):
    toolbar = El({"AXRole": "AXGroup", "AXChildren": [btn("Reply", 700, 40)]})
    ax.focused = app(window([_table(3000, visible=(0, 30)), toolbar]))
    mac = make(ax, enable_web_accessibility=False)
    els = mac.snapshot()
    labels = [e.label for e in els]
    assert "Reply" in labels and "Message 0" in labels and "Message 29" in labels
    assert ax.calls < 200


def test_big_table_without_visible_rows_is_sampled_not_dropped(ax):
    toolbar = El({"AXRole": "AXGroup", "AXChildren": [btn("Reply", 700, 40)]})
    ax.focused = app(window([_table(3000), toolbar]))
    els = make(ax, enable_web_accessibility=False).snapshot()
    labels = [e.label for e in els]
    assert "Reply" in labels and "Message 0" in labels
    assert ax.calls <= M.MAX_CHILDREN_PER_NODE * 2 + 50


def test_window_frame_recorded(ax):
    ax.focused = app(window([btn("Send", -1700, 60)], x=-1920, y=0, w=1200, h=800))
    mac = make(ax, enable_web_accessibility=False)
    mac.snapshot()
    assert mac.last_window_frame == (-1920, 0, 1200, 800)


# ---- macos helpers -------------------------------------------------------------------------

def test_target_tracker():
    t = macos.TargetTracker(self_pid=1)
    assert t.update(1, "Python") is True and t.target() == (None, None)
    assert t.update(5, "Mail") is False and t.target() == (5, "Mail")
    assert t.update(None, None) is False and t.target() == (5, "Mail")


def test_target_tracker_extra_self_pids():
    t = macos.TargetTracker(self_pid=1)
    t.add_self(77)  # e.g. the terminal a CLI turn was typed in
    assert t.update(77, "Terminal") is True and t.target() == (None, None)
    with macos.autorelease_pool():
        pass


def test_late_accessibility_grant_is_picked_up_without_restart(ax):
    from voice_agent.screen import make_accessibility

    ax.trusted = False
    ax.focused = app(window([btn("Send", 20, 60)]))
    backend = make_accessibility("darwin")
    assert backend.available is False and "Accessibility" in backend.reason
    ax.trusted = True
    assert backend.available is True
    assert [e.label for e in backend.snapshot()] == ["Send"]
