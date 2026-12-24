"""SafetyGate: confirm/block rules and false-positive guards."""
from __future__ import annotations

import pytest

from voice_agent.config import SafetyConfig
from voice_agent.models import Action, Observation, UIElement
from voice_agent.safety.gate import SafetyGate, risky_label, secret_kind


def obs_with(*elements: UIElement, app: str | None = "Mail", title: str | None = None) -> Observation:
    return Observation(frontmost_app=app, window_title=title, elements=list(elements))


def btn(id_: int, label: str, role: str = "button", **kw) -> UIElement:
    return UIElement(id=id_, role=role, label=label, bbox=(10 * id_, 10, 50, 20), **kw)


@pytest.fixture
def gate() -> SafetyGate:
    return SafetyGate(SafetyConfig())


# ---- risky labels -------------------------------------------------------
@pytest.mark.parametrize("label", [
    "Send", "Send email", "Post", "Publish", "Submit", "Pay", "Buy now",
    "Purchase", "Checkout", "Place order", "Transfer", "Delete", "Delete Account", "Remove",
    "Erase", "Move to Trash", "Empty Trash", "Uninstall", "Sign Out", "Log out", "Unsubscribe",
    "Accept", "I agree", "Confirm", "Book", "Reserve", "Donate", "Subscribe", "Send ⌘↵",
    "Enviar", "Envoyer", "Löschen", "Supprimer", "Jetzt kaufen", "Acquista", "送信", "删除",
    "Trash",
])
def test_risky_labels(label):
    assert risky_label(label, "button") is not None


@pytest.mark.parametrize("label,role", [
    ("Sender", "button"), ("Sent", "row"), ("Order history", "link"), ("Sort order", "pop up button"),
    ("Posts", "tab"), ("Format", "menu bar item"), ("Shared with me", "link"),
    ("Payment methods", "link"), ("Subscribers", "tab"), ("Bookmarks", "button"),
    ("Trash", "row"), ("Confirm password", "text field"), ("Send", "text field"),
    ("How to delete your Google account safely in five easy steps", "link"),
    ("Re: can you send me the report before the Friday meeting please", "row"),
    ("Inbox", "row"), ("Compose", "button"), ("New Message", "button"), ("", "button"),
    # D1: opening a draft or a menu is not outward; the later Send is gated
    ("Reply", "button"), ("Reply All", "button"), ("Share", "button"), ("Share…", "menu item"),
    ("Forward", "button"), ("Accept all", "button"), ("Accept cookies", "button"),
    ("Don't Allow", "button"),
])
def test_not_risky_labels(label, role):
    assert risky_label(label, role) is None


def test_long_button_starting_with_verb_is_risky():
    assert risky_label("Delete this conversation and all of its messages forever", "button") == "delete"


def test_extra_risky_labels():
    g = SafetyGate(SafetyConfig(extra_risky_labels=["Ship it"]))
    v = g.check(Action(kind="click", element=1), obs_with(btn(1, "Ship it")))
    assert v.decision == "confirm"


# ---- clicks -----------------------------------------------------------------
def test_click_send_confirms_with_natural_prompt(gate):
    v = gate.check(Action(kind="click", element=1), obs_with(btn(1, "Send")))
    assert v.decision == "confirm" and v.risk == "high"
    assert v.prompt == "Click Send in Mail?"
    assert "Send" in v.detail and "click" in v.detail


def test_click_by_coordinates_finds_element_under_point(gate):
    o = obs_with(btn(1, "Delete Account"))
    x, y = o.elements[0].center
    v = gate.check(Action(kind="click", x=0.1, y=0.1), o, point=(x, y))
    assert v.decision == "confirm" and "Delete Account" in v.prompt


def test_click_harmless_allowed(gate):
    v = gate.check(Action(kind="click", element=1), obs_with(btn(1, "Compose")))
    assert v.decision == "allow" and v.risk == "low"


def test_model_high_risk_confirms(gate):
    v = gate.check(Action(kind="click", element=1, risk="high", reason="publishes the doc"),
                   obs_with(btn(1, "Continue")))
    assert v.decision == "confirm"
    assert v.prompt == "Click Continue in Mail?" and any("model" in r for r in v.reasons)


def test_model_low_risk_never_lowers(gate):
    v = gate.check(Action(kind="click", element=1, risk="none"), obs_with(btn(1, "Send")))
    assert v.decision == "confirm"


def test_terminal_kinds_allowed(gate):
    for k in ("say", "ask", "done"):
        assert gate.check(Action(kind=k, text="hi", risk="high"), obs_with()).decision == "allow"


# ---- keys ---------------------------------------------------------------------
@pytest.mark.parametrize("keys", [["enter"], ["return"], ["cmd", "enter"], ["command", "return"],
                                  ["ctrl", "enter"], ["cmd", "shift", "d"], ["primary", "enter"]])
def test_send_keys_in_comms_app(gate, keys):
    v = gate.check(Action(kind="key", keys=keys), obs_with(app="Slack"))
    assert v.decision == "confirm" and "Slack" in v.prompt


def test_enter_in_gmail_browser_title(gate):
    v = gate.check(Action(kind="key", keys=["enter"]),
                   obs_with(app="Google Chrome", title="Inbox (3) - me@example.com - Gmail"))
    assert v.decision == "confirm"


def test_enter_outside_comms_allowed(gate):
    v = gate.check(Action(kind="key", keys=["enter"]), obs_with(app="TextEdit", title="Untitled"))
    assert v.decision == "allow"


def test_enter_in_terminal_confirms(gate):
    v = gate.check(Action(kind="key", keys=["return"]), obs_with(app="Terminal"))
    assert v.decision == "confirm"


@pytest.mark.parametrize("keys", [["cmd", "backspace"], ["command", "delete"], ["cmd", "alt", "backspace"],
                                  ["cmd", "shift", "delete"], ["shift", "delete"]])
def test_destructive_combos(gate, keys):
    assert gate.check(Action(kind="key", keys=keys), obs_with(app="Finder")).decision == "confirm"


def test_plain_shortcuts_allowed(gate):
    for keys in (["cmd", "c"], ["cmd", "n"], ["backspace"], ["tab"]):
        assert gate.check(Action(kind="key", keys=keys), obs_with(app="Finder")).decision == "allow"


# ---- typing --------------------------------------------------------------------
def test_type_into_secure_field_blocked(gate):
    o = obs_with(UIElement(id=1, role="secure text field", label="", focused=True, secure=True))
    v = gate.check(Action(kind="type", text="hunter2"), o)
    assert v.decision == "block"


def test_type_into_password_labelled_field_blocked(gate):
    o = obs_with(btn(1, "Password", role="text field"))
    v = gate.check(Action(kind="type", text="abc", element=1), o, point=o.elements[0].center)
    assert v.decision == "block"


@pytest.mark.parametrize("text,kind", [
    ("4111 1111 1111 1111", "card"), ("my ssn is 123-45-6789", "SSN"),
    ("sk-abcdefghijklmnopqrstuvwxyz123456", "API key"), ("AKIAABCDEFGHIJKLMNOP", "API key"),
    ("the password is tiger", "password"), ("token a8f9c0d1e2b3a4f5c6d7e8f9a0b1c2d3e4f5", "token"),
])
def test_secret_text_confirms(gate, text, kind):
    assert secret_kind(text) is not None
    v = gate.check(Action(kind="type", text=text), obs_with(app="Notes"))
    assert v.decision == "confirm"


@pytest.mark.parametrize("text", [
    "Hi Sam, see you at 3pm.", "Order #12345 shipped", "call me at 555-123-4567",
    "https://example.com/a/very/long/path/with/segments/abcdefghijklmnop", "1234 5678",
    "supercalifragilisticexpialidocious_is_a_long_word",
])
def test_ordinary_text_not_secret(gate, text):
    assert secret_kind(text) is None
    assert gate.check(Action(kind="type", text=text), obs_with(app="Notes")).decision == "allow"


@pytest.mark.parametrize("text", [
    # the Windows proof run's marker command (a long folder name inside a backslash path)
    r"New-Item -ItemType File 'D:\a\voice-project\voice-project\evidence\20261224-022424-windows-scripted"
    r"\tmp\va_yes.txt'",
    "touch /home/runner/work/20261224-022424-linux-ollama-qwen3-vl-4b-instruct/tmp/va_yes.txt",
    "cd 20261224-022424-windows-ollama-qwen3-vl-4b",
    "git checkout feature-add-the-windows-terminal-fallback-2026",
])
def test_paths_and_names_are_not_tokens(text):
    assert secret_kind(text) is None


@pytest.mark.parametrize("text", [
    "550e8400-e29b-41d4-a716-446655440000",
    "eyJhbGciOiJIUzI1NiJ9-abc123def456ghi789jkl012mno345",
    "key:Zx8_kL2-pQ9rT4vW7yB1nM3cF6hJ0aSd",
    "export TOKEN=a8f9c0d1e2b3a4f5c6d7e8f9a0b1c2d3e4f5",
])
def test_token_shapes_still_detected(text):
    assert secret_kind(text) == "an access token"


def test_type_newline_in_comms_confirms(gate):
    assert gate.check(Action(kind="type", text="on my way\n"), obs_with(app="Messages")).decision == "confirm"
    assert gate.check(Action(kind="type", text="on my way"), obs_with(app="Messages")).decision == "allow"


# ---- scripts / urls / apps --------------------------------------------------------
def test_applescript_always_confirms(gate):
    v = gate.check(Action(kind="applescript", text='tell application "Music" to play'), obs_with())
    assert v.decision == "confirm" and v.prompt == "Run a script that controls Music?"
    assert 'tell application "Music" to play' in v.detail


@pytest.mark.parametrize("script", [
    'do shell script "ls"', 'do  shell   script "whoami"', "sudo something",
    'tell app "Finder" to do shell script "rm -rf ~"', "rm -rf /tmp/x",
    'tell application "System Events" to keystroke "my password"',
])
def test_applescript_blocked(gate, script):
    assert gate.check(Action(kind="applescript", text=script), obs_with()).decision == "block"


def test_applescript_disabled_blocks():
    g = SafetyGate(SafetyConfig(allow_applescript=False))
    assert g.check(Action(kind="applescript", text="beep"), obs_with()).decision == "block"


def test_shortcut_confirms(gate):
    v = gate.check(Action(kind="shortcut", text="Morning"), obs_with())
    assert v.decision == "confirm" and "Morning" in v.prompt


@pytest.mark.parametrize("url,decision", [
    # D1: plain public http(s) is allowed; local servers, data in the address, mailto confirm;
    # every other scheme is blocked.
    ("https://example.com", "allow"), ("example.com/page", "allow"),
    ("http://localhost:8080", "confirm"), ("http://127.0.0.1:3000/x", "confirm"),
    ("javascript:alert(1)", "block"), ("file:///etc/passwd", "block"),
])
def test_open_url(gate, url, decision):
    assert gate.check(Action(kind="open_url", text=url), obs_with()).decision == decision


def test_open_url_disabled_blocks_remote():
    g = SafetyGate(SafetyConfig(allow_open_url=False))
    assert g.check(Action(kind="open_url", text="https://example.com"), obs_with()).decision == "block"


def test_open_app_scroll_wait_allowed(gate):
    for a in (Action(kind="open_app", text="Safari"), Action(kind="scroll", amount=3),
              Action(kind="wait", amount=100), Action(kind="move", x=1, y=1)):
        assert gate.check(a, obs_with()).decision == "allow"


def test_extra_comms_app():
    g = SafetyGate(SafetyConfig(extra_comms_apps=["Beeper"]))
    assert g.check(Action(kind="key", keys=["enter"]), obs_with(app="Beeper")).decision == "confirm"


def test_prompt_without_app(gate):
    v = gate.check(Action(kind="click", element=1), obs_with(btn(1, "Delete"), app=None))
    assert v.prompt == "Click Delete?"
