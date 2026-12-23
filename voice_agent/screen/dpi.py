"""Windows DPI awareness and the coordinate math between UI Automation, capture and input.

Why this matters: on a 125 % or 150 % display a process that is *not* DPI aware gets a
virtualized, scaled-down view of the screen (GetSystemMetrics, SetCursorPos, BitBlt all lie by
the scale factor), while UI Automation reports rectangles in physical pixels. Mixing the two
puts every click off by 25 to 50 %.

So voice-agent makes the process **per-monitor DPI aware (v2)** as early as possible
(``voice_agent/__init__.py`` calls ``enable_dpi_awareness()`` on import, before pyautogui, mss
or pywebview create anything; each of those would otherwise pick a weaker mode first, and the
first call wins). Then every layer speaks physical pixels of the virtual screen:

* mss captures physical pixels,
* pyautogui (``SetCursorPos`` / ``GetSystemMetrics``) uses physical pixels,
* UI Automation ``BoundingRectangle`` is physical,
* ``GetWindowRect`` / DWM frame bounds are physical.

``executor_divisor()`` is then 1.0 and no conversion happens. If awareness could not be set
(an embedding host already chose "unaware"), the divisor is the primary monitor's scale and
UIA rectangles are divided by it so they land in the same (logical) space pyautogui uses.

Everything here is a no-op off Windows; nothing is imported at module import time.
"""
from __future__ import annotations

import logging
import os
import sys
from typing import Any

log = logging.getLogger("voice_agent.screen")

#: DPI_AWARENESS_CONTEXT pseudo handles (windef.h).
DPI_AWARENESS_CONTEXT_UNAWARE = -1
DPI_AWARENESS_CONTEXT_SYSTEM_AWARE = -2
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE = -3
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
#: PROCESS_DPI_AWARENESS (shellscalingapi.h).
PROCESS_DPI_UNAWARE, PROCESS_SYSTEM_DPI_AWARE, PROCESS_PER_MONITOR_DPI_AWARE = 0, 1, 2
#: DPI_AWARENESS values returned by GetAwarenessFromDpiAwarenessContext.
_AWARENESS_NAMES = {0: "unaware", 1: "system", 2: "per_monitor"}
ERROR_ACCESS_DENIED = 5
MDT_EFFECTIVE_DPI = 0
MONITOR_DEFAULTTOPRIMARY = 1
BASE_DPI = 96

#: Modes in which the process sees physical pixels on the main display.
PHYSICAL_MODES = frozenset({"per_monitor_v2", "per_monitor", "system"})

_state: dict[str, Any] = {"mode": None}


def _windll() -> Any:
    import ctypes  # noqa: PLC0415

    return ctypes.windll  # type: ignore[attr-defined]


def enable_dpi_awareness(windll: Any = None, platform: str = sys.platform,
                         env: dict[str, str] | None = None) -> str | None:
    """Make this process per-monitor DPI aware (v2), falling back to v1, then system aware.

    Returns the mode now in effect ("per_monitor_v2", "per_monitor", "system", "unaware"), or
    None off Windows or when nothing could be determined. Safe to call repeatedly: the first
    successful answer is cached. ``VA_DPI_AWARENESS=off`` skips it (for embedding hosts)."""
    if not platform.startswith("win"):
        return None
    env = os.environ if env is None else env
    if (env.get("VA_DPI_AWARENESS") or "").lower() in ("off", "0", "false", "no"):
        return current_awareness(windll)
    if _state["mode"] is not None and windll is None:
        return _state["mode"]
    try:
        w = windll or _windll()
    except Exception:
        return None
    mode: str | None = None
    try:
        fn = getattr(w.user32, "SetProcessDpiAwarenessContext", None)
        if fn is not None and fn(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
            mode = "per_monitor_v2"
    except Exception as e:
        log.debug("SetProcessDpiAwarenessContext failed: %s", e)
    if mode is None:
        try:
            hr = w.shcore.SetProcessDpiAwareness(PROCESS_PER_MONITOR_DPI_AWARE)
            if hr == 0:
                mode = "per_monitor"
        except Exception as e:
            log.debug("SetProcessDpiAwareness failed: %s", e)
    if mode is None:
        try:
            if w.user32.SetProcessDPIAware():
                mode = "system"
        except Exception as e:
            log.debug("SetProcessDPIAware failed: %s", e)
    # A refusal usually means something (a manifest, an earlier call) already chose a mode.
    current = current_awareness(w)
    mode = current or mode
    _state["mode"] = mode
    if mode not in PHYSICAL_MODES:
        log.warning("This process is not DPI aware (%s); clicks are converted from physical pixels with "
                    "the display scale, which is less exact on mixed-DPI setups.", mode)
    return mode


def current_awareness(windll: Any = None) -> str | None:
    """The process's DPI awareness as a name, or None when it can't be read."""
    try:
        w = windll or _windll()
    except Exception:
        return None
    u = w.user32
    try:
        get_ctx = getattr(u, "GetThreadDpiAwarenessContext", None)
        if get_ctx is not None:
            ctx = get_ctx()
            equal = getattr(u, "AreDpiAwarenessContextsEqual", None)
            if equal is not None and equal(ctx, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
                return "per_monitor_v2"
            aw = u.GetAwarenessFromDpiAwarenessContext(ctx)
            if aw in _AWARENESS_NAMES:
                return _AWARENESS_NAMES[aw]
    except Exception as e:
        log.debug("DPI awareness context unreadable: %s", e)
    try:
        import ctypes  # noqa: PLC0415

        value = ctypes.c_int(-1)
        if w.shcore.GetProcessDpiAwareness(None, ctypes.byref(value)) == 0:
            return {0: "unaware", 1: "system", 2: "per_monitor"}.get(value.value)
    except Exception:
        pass
    return None


def system_scale(windll: Any = None) -> float:
    """Scale of the primary display (1.0 = 100 %, 1.5 = 150 %). 1.0 when unknown."""
    try:
        w = windll or _windll()
        fn = getattr(w.user32, "GetDpiForSystem", None)
        if fn is not None:
            dpi = int(fn())
            if dpi > 0:
                return dpi / BASE_DPI
    except Exception:
        pass
    return 1.0


def monitor_scale(x: int, y: int, windll: Any = None) -> float:
    """Effective scale of the monitor that contains physical point (x, y). 1.0 when unknown."""
    try:
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        w = windll or _windll()
        pt = wintypes.POINT(int(x), int(y))
        hmon = w.user32.MonitorFromPoint(pt, MONITOR_DEFAULTTOPRIMARY)
        dx, dy = ctypes.c_uint(0), ctypes.c_uint(0)
        if w.shcore.GetDpiForMonitor(hmon, MDT_EFFECTIVE_DPI, ctypes.byref(dx), ctypes.byref(dy)) == 0 and dx.value:
            return dx.value / BASE_DPI
    except Exception:
        pass
    return system_scale(windll)


def scale_percent(scale: float) -> int:
    """1.25 -> 125 (what Settings > Display shows)."""
    return int(round(scale * 100))


# ---- coordinate math (pure, tested) ---------------------------------------------------------

def divisor_for(mode: str | None, scale: float) -> float:
    """Physical pixels per executor unit. 1.0 when the process sees physical pixels (any DPI-aware
    mode), else the display scale (an unaware process gets coordinates divided by it)."""
    if mode is None or mode in PHYSICAL_MODES:
        return 1.0
    return scale if scale and scale > 0 else 1.0


def executor_divisor(windll: Any = None, platform: str = sys.platform) -> float:
    """Divisor that turns physical pixels (UIA, GetWindowRect) into pyautogui's coordinates."""
    if not platform.startswith("win"):
        return 1.0
    mode = _state["mode"] if windll is None and _state["mode"] else current_awareness(windll)
    return divisor_for(mode, system_scale(windll))


def ltrb_to_xywh(left: float, top: float, right: float, bottom: float) -> tuple[int, int, int, int]:
    """Win32 RECT (left, top, right, bottom) -> (x, y, w, h); a negative size becomes 0."""
    return (int(round(left)), int(round(top)), max(0, int(round(right - left))),
            max(0, int(round(bottom - top))))


def physical_to_executor(rect: tuple[float, float, float, float], divisor: float) -> tuple[int, int, int, int]:
    """(x, y, w, h) in physical pixels -> executor coordinates. The far edge is converted too
    (not the size), so rounding never makes adjacent controls overlap or gap."""
    x, y, w, h = rect
    if not divisor or divisor == 1.0:
        return (int(round(x)), int(round(y)), int(round(w)), int(round(h)))
    x0, y0 = x / divisor, y / divisor
    x1, y1 = (x + w) / divisor, (y + h) / divisor
    return (int(round(x0)), int(round(y0)), int(round(x1)) - int(round(x0)), int(round(y1)) - int(round(y0)))


def executor_to_physical(point: tuple[float, float], divisor: float) -> tuple[int, int]:
    """A point in executor coordinates -> physical pixels (inverse of ``physical_to_executor``)."""
    d = divisor or 1.0
    return (int(round(point[0] * d)), int(round(point[1] * d)))
