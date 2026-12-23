"""Round-2 macOS AX: web accessibility only for Chromium/Electron (or an empty web area), the
changed pids are restored at shutdown, and elements carry value/checked state."""
from tests.test_r1_screen_mac import MAIL_PID, app, ax, btn, make, window  # noqa: F401  (ax: fixture)
from voice_agent.screen import a11y_mac as M

CHROME_PID = 300


def test_native_app_with_a_small_window_is_left_alone(ax):
    ax.focused = app(window([btn("Send", 20, 60)], title="New Message"), pid=MAIL_PID)  # Mail compose
    make(ax).snapshot()
    assert ax.set_attrs == []


def test_chromium_gets_both_switches_and_restore_turns_them_off(ax):
    ax.bundles[CHROME_PID] = ("com.google.Chrome", "/Applications/Google Chrome.app")
    chrome = app(window([btn("", 10, 30, 12, 12)], title="Gmail"), pid=CHROME_PID)
    ax.focused = chrome
    mac = make(ax)
    mac.snapshot()
    assert ax.set_attrs == [(CHROME_PID, "AXManualAccessibility", True),
                            (CHROME_PID, "AXEnhancedUserInterface", True)]
    assert mac.restore_web_accessibility() == 1
    assert ax.set_attrs[2:] == [(CHROME_PID, "AXManualAccessibility", False),
                                (CHROME_PID, "AXEnhancedUserInterface", False)]
    assert mac.restore_web_accessibility() == 0  # nothing left to restore


def test_empty_web_area_in_any_app_gets_manual_accessibility_only(ax):
    many = [btn(f"Tool {i}", 10 + 40 * i, 30, 30, 20) for i in range(10)]
    from tests.test_r1_screen_mac import El

    ax.focused = app(window(many + [El({"AXRole": "AXWebArea", "AXChildren": []})]), pid=MAIL_PID)
    make(ax).snapshot()
    assert [a for _, a, _ in ax.set_attrs] == ["AXManualAccessibility"]


def test_web_app_kind():
    assert M.web_app_kind("com.google.Chrome.canary", None) == "chromium"
    assert M.web_app_kind("com.brave.Browser", "/x") == "chromium"
    assert M.web_app_kind("com.apple.mail", "/System/Applications/Mail.app") is None
    assert M.web_ax_attrs(None, False) == ()
    assert M.web_ax_attrs("electron", False) == ("AXManualAccessibility",)


def test_elements_carry_value_and_checked(ax):
    ax.focused = app(window([
        btn("To", 20, 60, role="AXTextField", AXValue="sam@example.com"),
        btn("Subject", 20, 100, role="AXTextField", AXValue=""),
        btn("Bold", 20, 140, role="AXCheckBox", AXValue=1),
        btn("Password", 20, 180, role="AXTextField", AXSubrole="AXSecureTextField", AXValue="hunter2"),
        btn("Send", 20, 220),
    ]))
    by = {e.label.split(":")[0].split(" (")[0]: e for e in make(ax, enable_web_accessibility=False).snapshot()}
    assert by["To"].value == "sam@example.com" and by["To"].checked is None
    assert by["Subject"].value is None
    assert by["Bold"].checked is True
    assert by["Password"].value is None and by["Password"].checked is None
    assert by["Send"].value is None and by["Send"].checked is None


def test_element_state_pure():
    assert M.element_state({"AXRole": "AXCheckBox", "AXValue": 0}, "checkbox") == {"checked": False}
    assert M.element_state({"AXRole": "AXTextField", "AXTitle": "Hi", "AXValue": "Hi"}, "text field") == {}
    assert M.element_state({"AXRole": "AXSecureTextField", "AXValue": "x"}, "secure text field") == {}
