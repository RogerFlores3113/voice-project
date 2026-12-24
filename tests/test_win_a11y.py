"""Windows UI Automation backend (screen/a11y_win.py) with a fake UIA client and a fake Win32."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.win_fakes import FakeWin32, FakeWindow
from voice_agent.screen import a11y_mac as M
from voice_agent.screen import a11y_win as A
from voice_agent.screen import windows as W
from voice_agent.screen.macos import TargetTracker


class NotSupported:  # what UIA returns for an unsupported property (a COM IUnknown)
    pass


NS = NotSupported()


class Node:
    def __init__(self, ctype: int, name: str = "", rect=(0, 0, 10, 10), kids=None, props=None) -> None:
        self.p = {A.P_CONTROL_TYPE: ctype, A.P_NAME: name, A.P_OFFSCREEN: False, A.P_ENABLED: True,
                  A.P_HAS_FOCUS: False, A.P_IS_PASSWORD: False, A.P_VALUE: NS, A.P_TOGGLE_STATE: NS,
                  A.P_IS_TOGGLE_AVAILABLE: False, A.P_SELECTED: NS, A.P_LEGACY_NAME: "",
                  A.P_HELP_TEXT: "", A.P_LEGACY_DESCRIPTION: "", A.P_VALUE_READONLY: NS,
                  A.P_LEGACY_VALUE: NS}
        x, y, w, h = rect
        self.p[A.P_BOUNDING_RECT] = SimpleNamespace(left=x, top=y, right=x + w, bottom=y + h)
        self.p.update(props or {})
        self.kids = list(kids or [])

    def GetCachedPropertyValue(self, pid):  # noqa: N802
        return self.p.get(pid, NS)


class FakeClient:
    def __init__(self, roots: dict[int, Node]) -> None:
        self.roots = roots
        self.refreshed: list[Node] = []

    def element_from_handle(self, hwnd):
        return self.roots.get(hwnd)

    def refresh(self, node):
        self.refreshed.append(node)
        return node

    @staticmethod
    def props(node):
        return dict(node.p)

    @staticmethod
    def children(node):
        return list(node.kids)


def B(name, rect, **kw):  # noqa: N802
    return Node(50000, name, rect, **kw)


def win(kids, rect=(0, 0, 1000, 800)):
    return Node(50032, "notes.txt - Notepad", rect, kids)


def make(api, roots, tracker=None, divisor=1.0, settle_s=0.0):
    client = FakeClient(roots)
    acc = A.WindowsAccessibility(client_factory=lambda: client, api=api, tracker=tracker or TargetTracker(self_pid=1),
                                 divisor=lambda: divisor, settle_s=settle_s)
    return acc, client


def notepad_api(**kw):
    return FakeWin32([FakeWindow(10, 100, "notes.txt - Notepad", "Notepad", **kw)],
                     procs={100: (1, "Notepad.exe")}, foreground=10)


# ---- pure translation ---------------------------------------------------------------------------

def test_short_type():
    assert A.short_type(50000) == "Button"
    assert A.short_type("ButtonControl") == "Button"
    assert A.short_type("Edit") == "Edit"
    assert A.short_type(True) == ""
    assert A.short_type(99999) == ""


@pytest.mark.parametrize("value,expected", [
    (SimpleNamespace(left=10, top=20, right=110, bottom=70), (10, 20, 100, 50)),
    ((10.0, 20.0, 100.0, 50.0), (10, 20, 100, 50)),  # the VARIANT form: left, top, width, height
    ((0, 0, 0, 0), None),
    (None, None), ("x", None), ((1, 2), None),
])
def test_rect_from(value, expected):
    assert A.rect_from(value) == expected


def test_toggle_button_checkbox_radio_tab():
    t = A.uia_to_ax("Button", "Bold", toggle=1, toggle_available=True, rect=(0, 0, 10, 10))
    assert (t["AXRole"], t["AXSubrole"], t["AXValue"]) == ("AXCheckBox", "AXToggle", 1)
    assert M.friendly_role(t["AXRole"], t["AXSubrole"]) == "toggle"
    plain = A.uia_to_ax("Button", "OK")
    assert plain["AXRole"] == "AXButton" and plain["AXValue"] is None
    cb = A.uia_to_ax("CheckBox", "Wrap", toggle=0)
    assert cb["AXValue"] == 0
    mixed = A.uia_to_ax("CheckBox", "All", toggle=A.TOGGLE_INDETERMINATE)
    assert mixed["AXValue"] is None
    rb = A.uia_to_ax("RadioButton", "Small", selected=True)
    assert rb["AXValue"] == 1
    tab = A.uia_to_ax("TabItem", "General", selected=False)
    assert M.friendly_role(tab["AXRole"], tab["AXSubrole"]) == "tab" and tab["AXValue"] == 0


def test_password_and_web_document_and_skipped_subtrees():
    pw = A.uia_to_ax("Edit", "Password", value="hunter2", password=True)
    assert pw["AXSubrole"] == "AXSecureTextField" and pw["AXValue"] is None
    doc = A.uia_to_ax("Document", "Inbox - Gmail", value="https://mail.google.com", value_readonly=True,
                      children=["x"])
    assert doc["AXRole"] == "AXWebArea" and M.friendly_role(doc["AXRole"], None) is None
    editable = A.uia_to_ax("Document", "Text editor", value="hello", value_readonly=False)
    assert editable["AXRole"] == "AXTextArea" and editable["AXValue"] == "hello"
    sb = A.uia_to_ax("ScrollBar", "Vertical", children=["a", "b"])
    assert sb["AXRole"] is None and sb["AXChildren"] == []
    assert A.uia_to_ax("Pane", "x", children=["a"])["AXChildren"] == ["a"]  # containers are walked


def test_labels_fall_back_to_legacy_and_help():
    d = A.uia_to_ax("Button", "", legacy_name="Send", rect=(0, 0, 5, 5))
    assert M.choose_label(d, "button") == "Send"
    d = A.uia_to_ax("Button", "", help_text="Attach a file", rect=(0, 0, 5, 5))
    assert M.choose_label(d, "button") == "Attach a file"
    d = A.uia_to_ax("Button", "", legacy_description="Close tab", rect=(0, 0, 5, 5))
    assert M.choose_label(d, "button") == "Close tab"


def test_props_to_ax_ignores_not_supported_markers():
    n = Node(50004, "To", (0, 0, 200, 20), props={A.P_VALUE: "sam@example.com", A.P_HAS_FOCUS: True})
    ax = A.props_to_ax(n.p, [])
    assert ax["AXValue"] == "sam@example.com" and ax["AXFocused"] is True
    assert ax["AXPosition"] == (0, 0) and ax["AXSize"] == (200, 20)
    n2 = Node(50004, "Search", (0, 0, 200, 20), props={A.P_VALUE: NS, A.P_LEGACY_VALUE: "cats"})
    assert A.props_to_ax(n2.p, [])["AXValue"] == "cats"
    cb = Node(50002, "Remember me", props={A.P_TOGGLE_STATE: 1})
    assert A.props_to_ax(cb.p, [])["AXValue"] == 1
    junk = Node(NS, "x")  # a broken element
    assert A.props_to_ax(junk.p, [])["AXRole"] is None


def test_is_chromium_class():
    assert A.is_chromium_class("Chrome_WidgetWin_1")
    assert not A.is_chromium_class("Notepad")
    assert not A.is_chromium_class(None)


# ---- the backend -----------------------------------------------------------------------------

def test_snapshot_reads_the_foreground_window():
    api = notepad_api()
    root = win([
        Node(50010, "Application", (0, 30, 1000, 20), [Node(50011, "File", (0, 30, 40, 20)),
                                                      Node(50011, "Edit", (40, 30, 40, 20))]),
        Node(50004, "Text editor", (0, 60, 1000, 700), props={A.P_VALUE: "hello world", A.P_HAS_FOCUS: True}),
        Node(50014, "Vertical", (980, 60, 20, 700), [B("Line up", (980, 60, 20, 20))]),
        Node(50020, "Ln 1, Col 12", (0, 770, 200, 20)),
    ])
    acc, _ = make(api, {10: root})
    assert acc.frontmost() == ("Notepad", "notes.txt - Notepad")
    assert acc.last_pid == 100
    els = acc.snapshot()
    got = [(e.role, e.label) for e in els]
    # menu bar entries open a menu: "menu button", as the Linux backend names the same entries
    assert ("menu button", "File") in got and ("menu button", "Edit") in got
    field = next(e for e in els if e.role == "text field")
    assert field.value == "hello world" and field.focused and field.app == "Notepad"
    assert ("text", "Ln 1, Col 12") in got
    assert not any(lbl == "Line up" for _, lbl in got)  # scroll bar parts are skipped
    assert [e.id for e in els] == list(range(1, len(els) + 1))
    assert acc.last_window_frame == (0, 0, 800, 600)


def test_only_menu_bar_entries_are_menu_buttons():
    api = notepad_api()
    open_menu = Node(50009, "File", (0, 50, 200, 100), [Node(50011, "Save", (0, 50, 200, 20)),
                                                       Node(50011, "Exit", (0, 70, 200, 20))])
    root = win([Node(50010, "Application", (0, 30, 1000, 20), [Node(50011, "File", (0, 30, 40, 20))]),
                open_menu])
    acc, _ = make(api, {10: root})
    got = [(e.role, e.label) for e in acc.snapshot()]
    assert ("menu button", "File") in got
    assert ("menu item", "Save") in got and ("menu item", "Exit") in got


def test_offscreen_list_rows_are_not_read():
    api = notepad_api()
    rows = [Node(50007, f"Message {i}", (0, 100 + 20 * i, 400, 20), props={A.P_OFFSCREEN: i >= 5}) for i in range(500)]
    root = win([Node(50008, "Inbox", (0, 100, 400, 100), rows)])
    acc, client = make(api, {10: root})
    els = acc.snapshot()
    assert [e.label for e in els] == [f"Message {i}" for i in range(5)]
    assert sum(1 for n in client.refreshed if n in rows) == 5  # one round trip per visible row only


def test_password_field_is_secure_without_value():
    api = notepad_api()
    root = win([Node(50004, "Password", (10, 10, 200, 20), props={A.P_IS_PASSWORD: True, A.P_VALUE: "secret"})])
    acc, _ = make(api, {10: root})
    (el,) = acc.snapshot()
    assert el.secure and el.value is None and "secret" not in el.label


def test_checked_states_reach_the_elements():
    api = notepad_api()
    root = win([Node(50002, "Word wrap", (10, 10, 100, 20), props={A.P_TOGGLE_STATE: 1}),
                Node(50013, "Small", (10, 40, 100, 20), props={A.P_SELECTED: False})])
    acc, _ = make(api, {10: root})
    by = {e.label.split(" (")[0]: e for e in acc.snapshot()}
    assert by["Word wrap"].checked is True and by["Small"].checked is False


def test_physical_rects_are_divided_for_an_unaware_process():
    api = notepad_api()
    root = win([B("Save", (300, 150, 75, 30))], rect=(0, 0, 1500, 1200))
    acc, _ = make(api, {10: root}, divisor=1.5)
    (el,) = acc.snapshot()
    assert el.bbox == (200, 100, 50, 20)
    assert acc.last_window_frame == (0, 0, 533, 400)


def test_overlay_in_front_reads_the_last_other_app():
    api = notepad_api()
    api.add(FakeWindow(20, 1, "voice-agent overlay", "WinFormsForm"), front=True)
    api.procs[1] = (0, "python.exe")
    tracker = TargetTracker(self_pid=1)
    root = win([B("Save", (10, 10, 50, 20))])
    acc, client = make(api, {10: root, 20: win([B("STOP", (0, 0, 50, 20))])}, tracker=tracker)
    acc.frontmost()  # Notepad in front: remembered
    api.fg = 20  # now the overlay (our pid 1) is in front
    assert acc.frontmost() == ("Notepad", "notes.txt - Notepad")
    labels = [e.label for e in acc.snapshot()]
    assert labels == ["Save"] and "STOP" not in labels


def test_overlay_in_front_with_no_target_reads_nothing():
    api = FakeWin32([FakeWindow(20, 1, "voice-agent overlay")], procs={1: (0, "python.exe")}, foreground=20)
    acc, _ = make(api, {20: win([B("STOP", (0, 0, 50, 20))])})
    assert acc.frontmost() == (None, None)
    assert acc.snapshot() == []


def test_popup_menu_above_the_window_is_read():
    api = notepad_api()
    api.add(FakeWindow(11, 100, "", "#32768", style=W.WS_POPUP, rect=(50, 60, 150, 200)), front=True)
    root = win([B("Save", (10, 10, 50, 20))])
    menu = Node(50009, "Context", (50, 60, 150, 200), [Node(50011, "Delete", (50, 60, 150, 20))])
    acc, _ = make(api, {10: root, 11: menu})
    labels = {e.label for e in acc.snapshot()}
    assert labels == {"Save", "Delete"}


def test_chromium_window_is_reread_once_when_shallow():
    api = FakeWin32([FakeWindow(10, 700, "Inbox - Slack", "Chrome_WidgetWin_1")], procs={700: (1, "slack.exe")},
                    foreground=10)
    shallow = win([Node(50030, "Slack", (0, 0, 1000, 800), props={A.P_VALUE_READONLY: True})])
    full = win([Node(50030, "Slack", (0, 0, 1000, 800), [B("Send", (900, 700, 60, 30))],
                     props={A.P_VALUE_READONLY: True})])
    calls = {"n": 0}

    class Client(FakeClient):
        def element_from_handle(self, hwnd):
            calls["n"] += 1
            return shallow if calls["n"] == 1 else full

    client = Client({})
    acc = A.WindowsAccessibility(client_factory=lambda: client, api=api, tracker=TargetTracker(self_pid=1),
                                 divisor=lambda: 1.0, settle_s=0.0)
    assert [e.label for e in acc.snapshot()] == ["Send"]
    assert calls["n"] == 2
    acc.snapshot()
    assert calls["n"] == 3  # the next snapshot reads once: never a second retry for the same process
    assert 700 in acc._web_retried


def test_time_budget_stops_the_walk(monkeypatch):
    api = notepad_api()
    root = win([B(f"b{i}", (i, 10, 5, 5)) for i in range(200)])
    acc, _ = make(api, {10: root})
    acc.budget_s = -1.0  # already expired
    assert acc.snapshot() == []


def test_factory_returns_null_without_comtypes(monkeypatch):
    import sys

    from voice_agent.screen import make_accessibility

    monkeypatch.setitem(sys.modules, "comtypes", None)
    a = make_accessibility("win32")
    assert a.available is False and "voice-agent[windows]" in a.reason
