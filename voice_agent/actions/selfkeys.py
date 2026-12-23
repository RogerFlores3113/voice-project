"""Keys the agent itself is about to post, so the global hotkey listener can ignore them.

On macOS and Windows pynput flags events the process posted itself (``injected``). On X11 it
can't: pyautogui posts through XTEST, which arrives like a real keyboard (``send_event`` is
false), so the agent's own Esc presses counted toward triple-Esc and its own ctrl+alt+k fired the
kill switch, stopping the turn it was running (found by the real-run harness).

The executor calls :func:`expect` with the key names right before posting them; the hotkey
listener calls :func:`consume` for every press, which removes and returns True for a matching
expected key posted within ``WINDOW_S``. A key the user presses that the agent did not just post
(the kill combo's ctrl and alt while the agent types letters) is never consumed.
"""
from __future__ import annotations

import threading
import time
from collections import deque

WINDOW_S = 1.0
_ALIASES = {"return": "enter", "escape": "esc", "control": "ctrl", "option": "alt", "command": "cmd",
            "win": "cmd", "super": "cmd", "meta": "cmd", " ": "space", "\n": "enter", "\r": "enter",
            "\t": "tab", "ctrlleft": "ctrl", "ctrlright": "ctrl", "altleft": "alt", "altright": "alt",
            "shiftleft": "shift", "shiftright": "shift", "winleft": "cmd", "winright": "cmd", "del": "delete",
            "alt_gr": "alt"}
_SHIFTED = set('~!@#$%^&*()_+{}|:"<>?')

_lock = threading.Lock()
_expected: deque[tuple[str, float]] = deque()


def canonical(name: str) -> str:
    n = str(name)
    if len(n) != 1:
        n = n.lower()
        for suffix in ("_l", "_r"):
            if n.endswith(suffix) and len(n) > 2:
                n = n[: -len(suffix)]
    else:
        n = n.lower()
    return _ALIASES.get(n, n)


def _prune(now: float) -> None:
    while _expected and now - _expected[0][1] > WINDOW_S:
        _expected.popleft()


def expect(names: list[str] | tuple[str, ...], now: float | None = None) -> None:
    t = time.monotonic() if now is None else now
    with _lock:
        _prune(t)
        _expected.extend((canonical(n), t) for n in names)


def expect_text(text: str, now: float | None = None) -> None:
    """Keys pyautogui.write presses for ``text`` (a shift for capitals and shifted symbols)."""
    names: list[str] = []
    for ch in text:
        if ch.isupper() or ch in _SHIFTED:
            names.append("shift")
        names.append(ch)
    expect(names, now)


def consume(name: str | None, now: float | None = None) -> bool:
    if not name:
        return False
    t = time.monotonic() if now is None else now
    key = canonical(name)
    with _lock:
        _prune(t)
        for i, (n, _) in enumerate(_expected):
            if n == key:
                del _expected[i]
                return True
    return False


def clear() -> None:
    with _lock:
        _expected.clear()


def key_name(key: object) -> str | None:
    """A pynput key's name for matching: its character, else its Key member name."""
    char = getattr(key, "char", None)
    if char:
        return str(char)
    name = getattr(key, "name", None)
    return str(name) if name else None
