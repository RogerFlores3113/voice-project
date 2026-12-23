"""Key names: one canonical vocabulary shared by the safety gate and the executor (DESIGN 3.5, D1).

``canonical_keys`` is the single place where a model's key spelling is interpreted. The gate
matches on its output and the executor presses ``normalize_combo``, which is just the canonical
tuple mapped to pyautogui names. Because both go through the same function, a new spelling can
never make the gate see one chord while the executor presses another.

Canonical names: ``ctrl cmd alt shift fn`` (modifiers, always first, in that order), ``enter
tab esc backspace delete space up down left right home end pageup pagedown insert capslock
printscreen volumeup volumedown volumemute f1``-``f24`` ``num0``-``num9``, and single printable
characters (lower-cased).

Rules (documented because they matter for safety and predictability):

* Names are matched case-insensitively with spaces, ``_`` and ``-`` removed, so ``re_turn``,
  ``Page Up`` and ``page_down`` all resolve. Left/right variants (``lcmd``, ``ctrlleft``,
  ``rshift``, ``os``...) collapse to the plain modifier.
* ``cmd`` / ``command`` / ``meta`` / ``super`` / ``win`` / ``⌘`` mean the *physical*
  Command/Super/Windows key (``command`` on macOS, ``win`` elsewhere). There is no automatic
  remap of cmd to ctrl on Linux/Windows.
* ``primary`` (``mod``, ``cmdorctrl``...) is the platform's main shortcut modifier: cmd on
  macOS, ctrl elsewhere.
* ``altgr`` is ``alt`` on macOS and Linux; on Windows it is ``ctrl+alt`` (what Windows itself
  turns AltGr into), so ``altgr+q`` types "@" on a German layout and the gate sees ctrl+alt.
* ``return``, ``kp_enter``, ``numpad enter``, ``\\n`` and ``\\r`` are ``enter``; ``\\t`` is tab.
  (ctrl+m and ctrl+j stay as typed; the gate treats them as Enter.)
* ``delete`` on macOS is the key labelled "delete", which is Backspace; ``forward delete`` /
  ``del`` is forward delete everywhere. Elsewhere ``delete`` is forward delete.
* Unknown names raise ``UnknownKey`` (an ``ActionError`` and a ``ValueError``): the executor
  refuses them and the gate blocks them, rather than guessing.
"""
from __future__ import annotations

import re
import sys

from voice_agent.actions.base import ActionError

#: Canonical modifier order (ctrl first keeps pyautogui's historical chord order).
MODIFIERS: tuple[str, ...] = ("ctrl", "cmd", "alt", "shift", "fn")


class UnknownKey(ActionError, ValueError):
    """A key name that is not in the canonical vocabulary."""


#: Backwards-compatible name used by older callers (desktop.py catches it).
KeyNameError = UnknownKey


def _plat(platform: str | None) -> str:
    p = platform or sys.platform
    if p.startswith("darwin"):
        return "darwin"
    if p.startswith("win"):
        return "win32"
    return "linux"


_ALIASES: dict[str, str] = {
    # modifiers
    "cmd": "cmd", "command": "cmd", "meta": "cmd", "super": "cmd", "win": "cmd", "windows": "cmd",
    "⌘": "cmd", "lcmd": "cmd", "rcmd": "cmd", "cmdleft": "cmd", "cmdright": "cmd",
    "leftcmd": "cmd", "rightcmd": "cmd", "os": "cmd", "lwin": "cmd", "rwin": "cmd",
    "winleft": "cmd", "winright": "cmd", "commandleft": "cmd", "commandright": "cmd",
    "superl": "cmd", "superr": "cmd", "metal": "cmd", "metar": "cmd",
    "ctrl": "ctrl", "control": "ctrl", "ctl": "ctrl", "⌃": "ctrl", "^": "ctrl",
    "lctrl": "ctrl", "rctrl": "ctrl", "leftctrl": "ctrl", "rightctrl": "ctrl",
    "ctrlleft": "ctrl", "ctrlright": "ctrl", "ctrll": "ctrl", "ctrlr": "ctrl",
    "leftcontrol": "ctrl", "rightcontrol": "ctrl", "controlleft": "ctrl", "controlright": "ctrl",
    "alt": "alt", "option": "alt", "opt": "alt", "⌥": "alt", "altleft": "alt", "altright": "alt",
    "lalt": "alt", "ralt": "alt", "leftalt": "alt", "rightalt": "alt", "altl": "alt", "altr": "alt",
    "optionleft": "alt", "optionright": "alt", "leftoption": "alt", "rightoption": "alt",
    "altgr": "alt",
    "shift": "shift", "⇧": "shift", "lshift": "shift", "rshift": "shift", "leftshift": "shift",
    "rightshift": "shift", "shiftleft": "shift", "shiftright": "shift", "shiftl": "shift",
    "shiftr": "shift",
    "fn": "fn", "function": "fn", "globe": "fn",
    # enter and friends
    "enter": "enter", "return": "enter", "↩": "enter", "↵": "enter", "⏎": "enter", "⌤": "enter",
    "newline": "enter", "kpenter": "enter", "numpadenter": "enter", "keypadenter": "enter",
    "numenter": "enter", "linefeed": "enter", "carriagereturn": "enter",
    "esc": "esc", "escape": "esc", "⎋": "esc",
    "tab": "tab", "⇥": "tab",
    "space": "space", "spacebar": "space", "spacekey": "space",
    "backspace": "backspace", "bksp": "backspace", "back": "backspace", "⌫": "backspace",
    "forwarddelete": "delete", "fwddelete": "delete", "forwarddel": "delete", "⌦": "delete",
    "del": "delete",
    "insert": "insert", "ins": "insert",
    "capslock": "capslock", "caps": "capslock",
    # navigation
    "up": "up", "uparrow": "up", "arrowup": "up", "↑": "up",
    "down": "down", "downarrow": "down", "arrowdown": "down", "↓": "down",
    "left": "left", "leftarrow": "left", "arrowleft": "left", "←": "left",
    "right": "right", "rightarrow": "right", "arrowright": "right", "→": "right",
    "home": "home", "end": "end",
    "pageup": "pageup", "pgup": "pageup", "pagedown": "pagedown", "pgdn": "pagedown",
    "pgdown": "pagedown",
    # misc
    "printscreen": "printscreen", "prtsc": "printscreen",
    "volumeup": "volumeup", "volumedown": "volumedown", "volumemute": "volumemute",
    "mute": "volumemute",
    "plus": "+", "minus": "-", "comma": ",", "period": ".", "slash": "/",
    "backslash": "\\", "semicolon": ";", "quote": "'", "backtick": "`",
    "equals": "=", "equal": "=",
}
_PRIMARY_WORDS = frozenset({"primary", "mod", "cmdorctrl", "ctrlorcmd", "commandorcontrol", "cmdctrl"})
#: Raw single characters that mean a named key.
_CHAR_KEYS = {"\n": "enter", "\r": "enter", "\t": "tab", " ": "space"}
_F_KEY = re.compile(r"f([1-9]|1[0-9]|2[0-4])")
_NUM_KEY = re.compile(r"(?:num|numpad|keypad|kp)([0-9])")


def canonical_key(name: str, platform: str | None = None) -> str:
    """Map one key name to its canonical name. Raises UnknownKey."""
    if not isinstance(name, str) or name == "":
        raise UnknownKey(f"empty key name: {name!r}")
    if name in _CHAR_KEYS:
        return _CHAR_KEYS[name]
    raw = name.strip()
    if len(raw) == 1:
        if raw in _ALIASES:
            return _ALIASES[raw]
        if raw.isprintable():
            return raw.lower()
        raise UnknownKey(f"unknown key name: {name!r}")
    k = re.sub(r"[\s_\-]+", "", raw.lower())
    if k in _PRIMARY_WORDS:
        return "cmd" if _plat(platform) == "darwin" else "ctrl"
    if k == "delete":
        return "backspace" if _plat(platform) == "darwin" else "delete"
    if k in _ALIASES:
        return _ALIASES[k]
    if _F_KEY.fullmatch(k):
        return k
    m = _NUM_KEY.fullmatch(k)
    if m:
        return f"num{m.group(1)}"
    raise UnknownKey(f"unknown key name: {name!r}")


def split_combo(keys: list[str] | str) -> list[str]:
    """Accept ["cmd", "shift", "4"], ["cmd+shift+4"] or "cmd+shift+4"; returns raw names."""
    items = [keys] if isinstance(keys, str) else list(keys)
    out: list[str] = []
    for item in items:
        if not isinstance(item, str):
            raise UnknownKey(f"key must be a string, got {item!r}")
        s = item.strip()
        if len(s) > 1 and "+" in s:
            parts = s.split("+")
            if s.endswith("++"):  # "cmd++": a trailing empty pair means the plus key
                parts = [p for p in parts if p] + ["+"]
            out.extend(p for p in parts if p != "")
        else:
            out.append(s or item)
    return out


def _is_altgr(name: object) -> bool:
    return isinstance(name, str) and re.sub(r"[\s_\-]+", "", name.strip().lower()) in ("altgr", "altgraph")


def canonical_keys(keys: list[str] | str | None, platform: str | None = None) -> tuple[str, ...]:
    """Canonical chord: modifiers first (fixed order), then the other keys in the given order,
    without duplicates. Raises UnknownKey for an unknown name or an empty chord."""
    if keys is None:
        raise UnknownKey("no keys given")
    names: list[str] = []
    for k in split_combo(keys):
        if _plat(platform) == "win32" and _is_altgr(k):
            names += ["ctrl", "alt"]  # Windows reads ctrl+alt as AltGr (and so does the gate)
        else:
            names.append(canonical_key(k, platform))
    if not names:
        raise UnknownKey("no keys given")
    uniq = list(dict.fromkeys(names))
    mods = sorted((n for n in uniq if n in MODIFIERS), key=MODIFIERS.index)
    return tuple(mods + [n for n in uniq if n not in MODIFIERS])


def _pyautogui_name(canonical: str, platform: str | None) -> str:
    mac = _plat(platform) == "darwin"
    if canonical == "cmd":
        return "command" if mac else "win"
    if canonical == "alt":
        return "option" if mac else "alt"
    return canonical


def normalize_key(name: str, platform: str | None = None) -> str:
    """Map one key name to the pyautogui name. Raises UnknownKey (alias KeyNameError)."""
    return _pyautogui_name(canonical_key(name, platform), platform)


def normalize_combo(keys: list[str] | str, platform: str | None = None) -> list[str]:
    """The chord the executor presses: ``canonical_keys`` mapped to pyautogui names."""
    return [_pyautogui_name(c, platform) for c in canonical_keys(keys, platform)]


def primary_modifier(platform: str | None = None) -> str:
    return "command" if _plat(platform) == "darwin" else "ctrl"
