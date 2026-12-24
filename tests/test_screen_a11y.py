import sys
import types

import pytest

from voice_agent.screen import NullAccessibility, make_accessibility
from voice_agent.screen import a11y_mac as M
from voice_agent.screen.a11y_linux import atspi_to_ax
from voice_agent.screen.a11y_win import uia_to_ax


# ---- pure helpers ------------------------------------------------------------------

@pytest.mark.parametrize("role,sub,parent,expected", [
    ("AXButton", None, None, "button"),
    ("AXTextField", "AXSearchField", None, "search field"),
    ("AXTextField", "AXSecureTextField", None, "secure text field"),
    ("AXSecureTextField", None, None, "secure text field"),
    ("AXRadioButton", None, "AXTabGroup", "tab"),
    ("AXRadioButton", "AXTabButton", None, "tab"),
    ("AXRadioButton", None, "AXRadioGroup", "radio button"),
    ("AXCheckBox", "AXSwitch", None, "switch"),
    ("AXButton", "AXCloseButton", None, "close button"),
    ("AXPopUpButton", None, None, "pop-up button"),
    ("AXMenuItem", None, None, "menu item"),
    ("AXLink", None, None, "link"),
    ("AXStaticText", None, None, "text"),
    ("AXGroup", None, None, None),
    ("AXScrollArea", None, None, None),
    (None, None, None, None),
])
def test_friendly_role(role, sub, parent, expected):
    assert M.friendly_role(role, sub, parent) == expected


def test_choose_label_priorities():
    assert M.choose_label({"AXRole": "AXButton", "AXTitle": "Send", "AXDescription": "send"}, "button") == "Send"
    assert M.choose_label({"AXRole": "AXButton", "AXTitle": "", "AXDescription": "Back"}, "button") == "Back"
    assert M.choose_label({"AXRole": "AXButton", "AXHelp": "Compose"}, "button") == "Compose"
    # text field: name + value, placeholder as name
    assert M.choose_label({"AXRole": "AXTextField", "AXDescription": "To", "AXValue": "sam@x.com"},
                          "text field") == "To: sam@x.com"
    assert M.choose_label({"AXRole": "AXTextField", "AXPlaceholderValue": "Search"}, "search field") == "Search"
    # static text: the value is the text
    assert M.choose_label({"AXRole": "AXStaticText", "AXValue": "  Hello\n world "}, "text") == "Hello world"
    # checkbox state
    assert M.choose_label({"AXRole": "AXCheckBox", "AXTitle": "Remember me", "AXValue": 1}, "checkbox") \
        == "Remember me (checked)"
    assert M.choose_label({"AXRole": "AXRadioButton", "AXTitle": "General", "AXValue": 0}, "tab") == "General"
    # long values are truncated
    long = M.choose_label({"AXRole": "AXTextArea", "AXValue": "x" * 500}, "text area")
    assert len(long) <= M.MAX_LABEL and long.endswith("…")
    # non-string junk is ignored
    assert M.choose_label({"AXRole": "AXButton", "AXTitle": 5, "AXDescription": True}, "button") == ""


def test_secure_field_never_exposes_value():
    attrs = {"AXRole": "AXTextField", "AXSubrole": "AXSecureTextField", "AXDescription": "Password",
             "AXValue": "hunter2"}
    assert M.is_secure("AXTextField", "AXSecureTextField")
    assert M.choose_label(attrs, "secure text field") == "Password"


def test_should_keep():
    assert M.should_keep("button", "")  # unlabeled icon buttons are kept
    assert not M.should_keep(None, "x")
    assert M.should_keep("text", "Inbox", 5)
    assert not M.should_keep("text", "", 0)
    assert not M.should_keep("text", "x" * 99, 500)  # long paragraphs are skipped
    assert not M.should_keep("cell", "")
    assert M.should_keep("cell", "Q4 report.pdf")


# ---- collect over a fake AX tree -----------------------------------------------------

class Node:
    def __init__(self, role, frame=None, children=(), **attrs):
        self.attrs = {"AXRole": role, **attrs}
        if frame:
            x, y, w, h = frame
            self.attrs["AXPosition"], self.attrs["AXSize"] = (x, y), (w, h)
        self.attrs["AXChildren"] = list(children)


def fetch(n):
    return n.attrs


def window_tree():
    return Node("AXWindow", (0, 0, 800, 600), [
        Node("AXToolbar", (0, 0, 800, 50), [
            Node("AXButton", (10, 10, 60, 30), AXTitle="Send"),
            Node("AXButton", (80, 10, 30, 30), AXDescription="Attach", AXEnabled=False),
        ]),
        Node("AXTextField", (10, 60, 400, 24), AXDescription="To", AXValue="", AXFocused=True),
        Node("AXTextField", (10, 90, 400, 24), AXSubrole="AXSecureTextField", AXDescription="Password",
             AXValue="secret"),
        Node("AXScrollArea", (0, 120, 800, 200), [
            Node("AXCell", (0, 120, 800, 20), [Node("AXStaticText", (5, 120, 100, 20), AXValue="Row 1")],
                 AXDescription="Row 1"),
            Node("AXStaticText", (5, 150, 100, 20), AXValue="Visible text"),
            Node("AXButton", (5, 500, 100, 20), AXTitle="Scrolled out"),  # outside the scroll area
        ]),
        Node("AXMenuBar", (0, 0, 800, 22), [Node("AXMenuBarItem", (0, 0, 40, 22), AXTitle="File")]),
        Node("AXGroup", (0, 330, 800, 100), [Node("AXButton", (10, 340, 0, 20), AXTitle="Zero")],
             AXHidden=False),
        Node("AXGroup", (0, 440, 800, 100), [Node("AXButton", (10, 450, 50, 20), AXTitle="Hidden")],
             AXHidden=True),
    ])


def test_collect_filters_and_maps():
    out = M.collect(window_tree(), fetch, app="Mail", clip=(0, 0, 1440, 900))
    labels = [(e.role, e.label) for e in out]
    assert ("button", "Send") in labels
    assert ("button", "Attach") in labels
    assert ("text field", "To") in labels
    assert ("secure text field", "Password") in labels
    assert ("cell", "Row 1") in labels
    assert ("text", "Visible text") in labels
    # cell's own text child is deduped, scrolled-out / hidden / zero-size / menu bar dropped
    assert ("text", "Row 1") not in labels
    for gone in ("Scrolled out", "Hidden", "Zero", "File"):
        assert all(lbl != gone for _, lbl in labels)
    attach = next(e for e in out if e.label == "Attach")
    assert attach.enabled is False
    to = next(e for e in out if e.label == "To")
    assert to.focused is True and to.app == "Mail"
    pw = next(e for e in out if e.label == "Password")
    assert pw.secure is True
    assert [e.id for e in out] == list(range(1, len(out) + 1))


def test_collect_prefers_interactive_when_capped():
    kids = [Node("AXStaticText", (0, i * 10, 50, 10), AXValue=f"t{i}") for i in range(10)]
    kids += [Node("AXButton", (100, i * 10, 50, 10), AXTitle=f"b{i}") for i in range(3)]
    root = Node("AXWindow", (0, 0, 500, 500), kids)
    out = M.collect(root, fetch, max_elements=5)
    assert sum(e.role == "button" for e in out) == 3
    assert len(out) == 5


def test_collect_respects_depth_time_and_errors():
    deep = Node("AXButton", (0, 0, 10, 10), AXTitle="deep")
    for _ in range(30):
        deep = Node("AXGroup", (0, 0, 100, 100), [deep])
    assert M.collect(deep, fetch, max_depth=25) == []
    assert len(M.collect(deep, fetch, max_depth=40)) == 1

    ticks = iter(range(100))
    out = M.collect(window_tree(), fetch, deadline=2, clock=lambda: next(ticks))
    assert len(out) <= 2

    class Bad:
        pass

    root = Node("AXWindow", (0, 0, 100, 100), [Bad(), Node("AXButton", (1, 1, 10, 10), AXTitle="ok")])

    def flaky(n):
        if isinstance(n, Bad):
            raise RuntimeError("kAXErrorCannotComplete")
        return n.attrs

    assert [e.label for e in M.collect(root, flaky)] == ["ok"]


def test_rect_helpers():
    assert M.rect_intersection((0, 0, 10, 10), (5, 5, 10, 10)) == (5, 5, 5, 5)
    assert M.rect_intersection((0, 0, 10, 10), (20, 20, 5, 5)) is None
    assert M.frame_of({"AXPosition": (1, 2), "AXSize": (3, 4)}) == (1.0, 2.0, 3.0, 4.0)
    assert M.frame_of({"AXPosition": None}) is None


# ---- linux / windows translators -------------------------------------------------------

def test_atspi_translation_feeds_collect():
    pw = atspi_to_ax("password text", name="Password", text="secret", extents=(10, 40, 100, 20))
    assert pw["AXRole"] == "AXSecureTextField" and pw["AXValue"] is None
    btn = atspi_to_ax("push button", name="OK", extents=(10, 10, 50, 20))
    hidden = atspi_to_ax("push button", name="Ghost", extents=(10, 70, 50, 20), showing=False)
    root = atspi_to_ax("frame", name="Win", extents=(0, 0, 400, 300), children=[btn, pw, hidden])
    out = M.collect(root, lambda d: d)
    assert [(e.role, e.label, e.secure) for e in out] == [("button", "OK", False),
                                                         ("secure text field", "Password", True)]
    assert atspi_to_ax("page tab", name="General")["AXSubrole"] == "AXTabButton"
    assert atspi_to_ax("filler")["AXRole"] is None


def test_uia_translation():
    d = uia_to_ax("EditControl", name="Password", value="x", rect=(0, 0, 10, 10), password=True)
    assert d["AXSubrole"] == "AXSecureTextField" and d["AXValue"] is None
    t = uia_to_ax("TextControl", name="Hello", rect=(0, 0, 10, 10))
    assert M.choose_label(t, "text") == "Hello"
    b = uia_to_ax("ButtonControl", name="Save", rect=(5, 5, 40, 20), offscreen=True)
    assert b["AXHidden"] is True
    out = M.collect(uia_to_ax("WindowControl", rect=(0, 0, 100, 100),
                              children=[uia_to_ax("ButtonControl", name="Save", rect=(5, 5, 40, 20))]),
                    lambda d: d)
    assert [(e.role, e.label) for e in out] == [("button", "Save")]


# ---- factory fallbacks ------------------------------------------------------------------

def test_make_accessibility_mac_without_pyobjc(monkeypatch):
    monkeypatch.setitem(sys.modules, "ApplicationServices", None)  # import raises ImportError
    a = make_accessibility("darwin")
    assert isinstance(a, NullAccessibility) and a.available is False
    assert "pyobjc" in a.reason


def test_make_accessibility_mac_permission_missing(monkeypatch):
    fake = types.ModuleType("ApplicationServices")
    fake.kAXTrustedCheckOptionPrompt = "AXTrustedCheckOptionPrompt"
    calls = []

    def trusted(opts):
        calls.append(opts)
        return False

    fake.AXIsProcessTrustedWithOptions = trusted
    monkeypatch.setitem(sys.modules, "ApplicationServices", fake)
    a = make_accessibility("darwin")
    assert a.available is False  # re-checked on every observation: a late grant is picked up
    assert a.reason.startswith("Accessibility permission not granted")
    assert "Privacy & Security > Accessibility" in a.reason
    assert calls and calls[0] == {"AXTrustedCheckOptionPrompt": False}  # never prompts by default
    M.request_permission()
    assert calls[-1] == {"AXTrustedCheckOptionPrompt": True}


def test_make_accessibility_linux_and_windows_without_libs(monkeypatch):
    monkeypatch.setitem(sys.modules, "pyatspi", None)
    monkeypatch.setitem(sys.modules, "uiautomation", None)
    monkeypatch.setitem(sys.modules, "comtypes", None)  # installed on a real Windows host
    lin = make_accessibility("linux")
    win = make_accessibility("win32")
    assert not lin.available and "pyatspi" in lin.reason
    assert not win.available and "uiautomation" in win.reason
    assert make_accessibility("sunos5").available is False
    assert lin.snapshot() == [] and lin.frontmost() == (None, None)


def test_null_accessibility_frontmost_fn():
    n = NullAccessibility("x", frontmost_fn=lambda: ("Mail", None))
    assert n.frontmost() == ("Mail", None)

    def boom():
        raise RuntimeError

    assert NullAccessibility("x", frontmost_fn=boom).frontmost() == (None, None)


def test_mac_backend_with_fake_ax_module(monkeypatch):
    """Drive MacAccessibility end to end against a fake ApplicationServices module."""
    tree = window_tree()
    app_el = object()
    system = object()

    fake = types.ModuleType("ApplicationServices")
    fake.kAXTrustedCheckOptionPrompt = "p"
    fake.AXIsProcessTrustedWithOptions = lambda o: True
    fake.AXUIElementCreateSystemWide = lambda: system
    fake.AXUIElementSetMessagingTimeout = lambda el, t: 0
    fake.AXUIElementGetPid = lambda el, _: (1, 0)  # error -> name from AXTitle

    def copy(el, attr, _):
        if el is system and attr == "AXFocusedApplication":
            return 0, app_el
        if el is app_el and attr == "AXFocusedWindow":
            return 0, tree
        if el is app_el and attr == "AXTitle":
            return 0, "Mail"
        if isinstance(el, Node):
            v = el.attrs.get(attr)
            return (0, v) if v is not None else (-25212, None)
        return -25212, None

    fake.AXUIElementCopyAttributeValue = copy

    def multi(el, attrs, opts, _):
        raise TypeError("not bridged")  # exercise the single-attribute fallback

    fake.AXUIElementCopyMultipleAttributeValues = multi
    monkeypatch.setitem(sys.modules, "ApplicationServices", fake)
    monkeypatch.setitem(sys.modules, "AppKit", None)

    mac = make_accessibility("darwin")
    assert isinstance(mac, M.MacAccessibility) and mac.available
    tree.attrs["AXTitle"] = "New Message"
    assert mac.frontmost() == ("Mail", "New Message")
    els = mac.snapshot(50)
    labels = [e.label for e in els]
    assert "Send" in labels and "To" in labels and "File" not in labels
    assert [e.id for e in els] == list(range(1, len(els) + 1))
    assert all(e.app == "Mail" for e in els)
