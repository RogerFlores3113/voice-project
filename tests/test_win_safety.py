"""Safety tiers for Windows apps (process names as Windows reports them) and the AltGr key."""
from __future__ import annotations

import pytest

from voice_agent.actions.keys import canonical_keys, normalize_combo
from voice_agent.models import Action, Observation, UIElement
from voice_agent.safety.gate import SafetyGate


def obs(app: str, title: str = "", elements=None) -> Observation:
    return Observation(frontmost_app=app, window_title=title, elements=elements or [], screen_size=(1920, 1080),
                       image_size=(1920, 1080))


GATE = SafetyGate(platform="win32")


def decide(action: Action, o: Observation) -> str:
    return GATE.check(action, o).decision


ENTER = Action(kind="key", keys=["enter"])


@pytest.mark.parametrize("app", ["WindowsTerminal", "WindowsTerminal.exe", "powershell", "pwsh", "cmd",
                                 "conhost", "OpenConsole", "powershell_ise", "mintty", "wsl"])
def test_terminals_confirm_enter_and_paste(app):
    o = obs(app, "Administrator: Windows PowerShell")
    assert decide(ENTER, o) == "confirm"
    assert decide(Action(kind="key", keys=["ctrl", "v"]), o) == "confirm"


@pytest.mark.parametrize("app", ["Code", "devenv", "regedit", "Taskmgr", "mmc", "SystemSettings", "Settings",
                                 "Registry Editor", "Task Manager", "Visual Studio", "Control Panel", "msconfig"])
def test_power_apps(app):
    o = obs(app)
    assert decide(Action(kind="key", keys=["ctrl", "enter"]), o) == "confirm"
    assert decide(Action(kind="key", keys=["f5"]), o) == "confirm"
    assert GATE.check(Action(kind="open_app", text=app), obs("explorer")).decision == "confirm"


@pytest.mark.parametrize("app", ["OUTLOOK", "olk", "HxOutlook", "ms-teams", "Teams", "slack", "Discord",
                                 "WhatsApp", "WhatsApp.Root", "Telegram", "Signal", "Mail"])
def test_comms_apps_confirm_send(app):
    o = obs(app)
    assert decide(Action(kind="key", keys=["ctrl", "enter"]), o) == "confirm"
    assert decide(Action(kind="key", keys=["alt", "s"]), o) == "confirm"


def test_plain_enter_in_new_outlook_body_does_not_ask():
    body = UIElement(id=1, role="text area", label="Message body", bbox=(0, 0, 500, 300), focused=True)
    assert decide(ENTER, obs("olk", "Untitled - Message", [body])) == "allow"
    assert decide(ENTER, obs("ms-teams", "Chat", [body])) == "confirm"


ROW = UIElement(id=1, role="cell", label="report.docx", bbox=(0, 0, 400, 20), focused=True)


@pytest.mark.parametrize("keys", [["delete"], ["shift", "delete"], ["ctrl", "d"], ["ctrl", "delete"]])
def test_explorer_deletes_confirm(keys):
    assert decide(Action(kind="key", keys=keys), obs("explorer", "Documents", [ROW])) == "confirm"


def test_explorer_rename_field_is_not_a_delete():
    rename = UIElement(id=1, role="text field", label="Name", bbox=(0, 0, 200, 20), focused=True)
    assert decide(Action(kind="key", keys=["ctrl", "d"]), obs("explorer", "Documents", [rename])) == "allow"
    assert decide(Action(kind="key", keys=["delete"]), obs("explorer", "Documents", [rename])) == "allow"
    assert decide(Action(kind="key", keys=["ctrl", "d"]), obs("Notepad", "notes.txt - Notepad")) == "allow"


def test_notepad_is_an_ordinary_app():
    assert decide(ENTER, obs("Notepad", "notes.txt - Notepad")) == "allow"
    assert decide(Action(kind="type", text="hello world"), obs("notepad")) == "allow"


def test_altgr_is_ctrl_alt_on_windows_only():
    assert canonical_keys(["altgr", "q"], "win32") == ("ctrl", "alt", "q")
    assert canonical_keys("AltGr+e", "win32") == ("ctrl", "alt", "e")
    assert canonical_keys(["alt_gr", "e"], "linux") == ("alt", "e")
    assert normalize_combo(["altgr", "q"], "win32") == ["ctrl", "alt", "q"]
    # the gate sees what is pressed (ctrl+alt): stricter, so AltGr+D in Explorer still asks (ctrl+D is inside it)
    assert decide(Action(kind="key", keys=["altgr", "d"]), obs("explorer", "x", [ROW])) == "confirm"
