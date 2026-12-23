"""Import pyautogui without letting it end the process.

pyautogui imports ``mouseinfo`` at import time. On Linux, mouseinfo calls ``sys.exit()`` when
tkinter is missing (it is not installed on many desktops and CI images), and ``SystemExit`` is
not an ``Exception``: the first click or screen-size probe silently ended the whole agent.
MouseInfo is a separate debugging GUI the agent never uses, so when tkinter can't be imported
we mark mouseinfo as unavailable (``sys.modules["mouseinfo"] = None`` makes ``import mouseinfo``
raise ImportError, which pyautogui already handles).
"""
from __future__ import annotations

import importlib.util
import sys
from typing import Any


def _tk_available() -> bool:
    try:
        return importlib.util.find_spec("tkinter") is not None and _tk_imports()
    except (ImportError, ValueError):
        return False


def _tk_imports() -> bool:
    try:
        import tkinter  # noqa: F401, PLC0415
    except Exception:
        return False
    return True


def guard_mouseinfo(platform: str = sys.platform, tk_available: Any = None) -> bool:
    """Make ``import mouseinfo`` fail cleanly when it would exit the process. True if guarded."""
    if not platform.startswith("linux") or "mouseinfo" in sys.modules:
        return False
    ok = _tk_available() if tk_available is None else bool(tk_available)
    if ok:
        return False
    sys.modules["mouseinfo"] = None  # type: ignore[assignment]
    return True


def load_pyautogui() -> Any:
    """``import pyautogui`` with the mouseinfo guard. Raises ImportError / display errors as usual."""
    guard_mouseinfo()
    try:
        import pyautogui  # noqa: PLC0415
    except SystemExit as e:  # any other library that exits on import: report, don't die
        raise ImportError(f"pyautogui exited during import: {e}") from None
    return pyautogui
