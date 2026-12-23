"""canonical_keys: one vocabulary for the gate and the executor (D1)."""
from __future__ import annotations

import pytest

from voice_agent.actions.base import ActionError
from voice_agent.actions.keys import (
    KeyNameError,
    UnknownKey,
    canonical_keys,
    normalize_combo,
)


@pytest.mark.parametrize("keys,expected", [
    (["lcmd", "shift", "d"], ("cmd", "shift", "d")),
    (["rcmd", "return"], ("cmd", "enter")),
    (["cmdleft", "enter"], ("cmd", "enter")),
    (["^", "enter"], ("ctrl", "enter")),
    (["re_turn"], ("enter",)),
    (["en-ter"], ("enter",)),
    (["lctrl", "enter"], ("ctrl", "enter")),
    (["os", "backspace"], ("cmd", "backspace")),
    (["Command", "Option", "Shift", "fn", "Backspace"], ("cmd", "alt", "shift", "fn", "backspace")),
    (["kp_enter"], ("enter",)),
    (["numpad enter"], ("enter",)),
    (["\n"], ("enter",)),
    (["\r"], ("enter",)),
    (["\t"], ("tab",)),
    ("shift+cmd+4", ("cmd", "shift", "4")),
    (["meta", "A"], ("cmd", "a")),
    (["Page Up"], ("pageup",)),
    (["F24"], ("f24",)),
    (["ctrl", "m"], ("ctrl", "m")),
    (["cmd", "Cmd", "c"], ("cmd", "c")),
])
def test_canonical_keys(keys, expected):
    assert canonical_keys(keys, "darwin") == expected


def test_delete_is_platform_specific():
    assert canonical_keys(["cmd", "delete"], "darwin") == ("cmd", "backspace")
    assert canonical_keys(["ctrl", "delete"], "linux") == ("ctrl", "delete")
    assert canonical_keys(["forward delete"], "darwin") == ("delete",)
    assert canonical_keys(["del"], "darwin") == ("delete",)


def test_primary_follows_platform():
    assert canonical_keys(["primary", "c"], "darwin") == ("cmd", "c")
    assert canonical_keys(["primary", "c"], "win32") == ("ctrl", "c")


@pytest.mark.parametrize("bad", [["hyperdrive"], ["cmd", "banana"], ["f25"], [], None, ["\x07"], [""]])
def test_unknown_keys_raise(bad):
    with pytest.raises(UnknownKey):
        canonical_keys(bad, "darwin")


def test_unknown_key_is_action_error_and_value_error():
    assert issubclass(UnknownKey, ActionError) and issubclass(UnknownKey, ValueError)
    assert KeyNameError is UnknownKey
    with pytest.raises(ActionError):
        normalize_combo(["cmd", "warp9"], "darwin")


def test_executor_presses_exactly_the_canonical_chord():
    """Whatever the spelling, the gate's chord and the pressed chord name the same keys."""
    for keys in (["lcmd", "shift", "d"], ["^", "enter"], ["re_turn"], ["os", "delete"]):
        canon = canonical_keys(keys, "darwin")
        pressed = normalize_combo(keys, "darwin")
        mapping = {"cmd": "command", "alt": "option"}
        assert pressed == [mapping.get(k, k) for k in canon]
