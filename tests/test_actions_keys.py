import pytest

from voice_agent.actions.keys import KeyNameError, normalize_combo, normalize_key, primary_modifier, split_combo


@pytest.mark.parametrize("name,mac,other", [
    ("cmd", "command", "win"),
    ("Command", "command", "win"),
    ("meta", "command", "win"),
    ("super", "command", "win"),
    ("win", "command", "win"),
    ("⌘", "command", "win"),
    ("primary", "command", "ctrl"),
    ("CmdOrCtrl", "command", "ctrl"),
    ("option", "option", "alt"),
    ("alt", "option", "alt"),
    ("opt", "option", "alt"),
    ("ctrl", "ctrl", "ctrl"),
    ("Control", "ctrl", "ctrl"),
    ("return", "enter", "enter"),
    ("Enter", "enter", "enter"),
    ("esc", "esc", "esc"),
    ("Escape", "esc", "esc"),
    ("ArrowUp", "up", "up"),
    ("down arrow", "down", "down"),
    ("left", "left", "left"),
    ("backspace", "backspace", "backspace"),
    ("delete", "backspace", "delete"),
    ("forward delete", "delete", "delete"),
    ("del", "delete", "delete"),
    ("Page Up", "pageup", "pageup"),
    ("page_down", "pagedown", "pagedown"),
    ("F5", "f5", "f5"),
    ("f12", "f12", "f12"),
    ("space", "space", "space"),
    (" ", "space", "space"),
    ("Tab", "tab", "tab"),
    ("A", "a", "a"),
    ("4", "4", "4"),
    ("+", "+", "+"),
])
def test_normalize_key(name, mac, other):
    assert normalize_key(name, "darwin") == mac
    assert normalize_key(name, "linux") == other
    assert normalize_key(name, "win32") == other


def test_no_implicit_cmd_to_ctrl_remap():
    assert normalize_combo(["cmd", "c"], "win32") == ["win", "c"]
    assert normalize_combo(["primary", "c"], "win32") == ["ctrl", "c"]
    assert normalize_combo(["primary", "c"], "darwin") == ["command", "c"]
    assert primary_modifier("darwin") == "command" and primary_modifier("linux") == "ctrl"


def test_combo_forms_and_order():
    assert normalize_combo(["shift", "cmd", "4"], "darwin") == ["command", "shift", "4"]
    assert normalize_combo(["cmd+shift+4"], "darwin") == ["command", "shift", "4"]
    assert normalize_combo("ctrl+alt+Delete", "linux") == ["ctrl", "alt", "delete"]
    assert normalize_combo(["cmd", "Cmd", "A"], "darwin") == ["command", "a"]
    assert split_combo(["cmd++"]) == ["cmd", "+"]
    assert normalize_combo(["cmd", "+"], "darwin") == ["command", "+"]


@pytest.mark.parametrize("bad", ["", "hyperdrive", "f99", ["cmd", "banana"], []])
def test_unknown_keys(bad):
    with pytest.raises(KeyNameError):
        if isinstance(bad, list):
            normalize_combo(bad, "darwin")
        else:
            normalize_key(bad, "darwin")
