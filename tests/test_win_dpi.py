"""DPI awareness and the physical/logical coordinate math (screen/dpi.py)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from voice_agent.screen import dpi


class FakeUser32:
    def __init__(self, ctx_ok=True, aware_ok=True, current="per_monitor_v2", sys_dpi=144):
        self.ctx_ok, self.aware_ok, self.current, self.sys_dpi = ctx_ok, aware_ok, current, sys_dpi
        self.calls = []

    def SetProcessDpiAwarenessContext(self, ctx):  # noqa: N802
        self.calls.append(("ctx", ctx))
        return 1 if self.ctx_ok else 0

    def SetProcessDPIAware(self):  # noqa: N802
        self.calls.append(("system",))
        return 1 if self.aware_ok else 0

    def GetThreadDpiAwarenessContext(self):  # noqa: N802
        return "CTX"

    def AreDpiAwarenessContextsEqual(self, a, b):  # noqa: N802
        return self.current == "per_monitor_v2" and b == dpi.DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2

    def GetAwarenessFromDpiAwarenessContext(self, ctx):  # noqa: N802
        return {"unaware": 0, "system": 1, "per_monitor": 2, "per_monitor_v2": 2}[self.current]

    def GetDpiForSystem(self):  # noqa: N802
        return self.sys_dpi


class FakeShcore:
    def __init__(self, hr=0):
        self.hr = hr
        self.calls = []

    def SetProcessDpiAwareness(self, v):  # noqa: N802
        self.calls.append(v)
        return self.hr


@pytest.fixture(autouse=True)
def _keep_state():
    saved = dict(dpi._state)
    yield
    dpi._state.clear()
    dpi._state.update(saved)


def windll(**kw):
    return SimpleNamespace(user32=FakeUser32(**kw), shcore=FakeShcore())


def test_per_monitor_v2_first():
    w = windll()
    assert dpi.enable_dpi_awareness(w, platform="win32", env={}) == "per_monitor_v2"
    assert w.user32.calls == [("ctx", dpi.DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)]
    assert w.shcore.calls == []


def test_falls_back_to_shcore_then_system():
    w = windll(ctx_ok=False, current="per_monitor")
    assert dpi.enable_dpi_awareness(w, platform="win32", env={}) == "per_monitor"
    assert w.shcore.calls == [dpi.PROCESS_PER_MONITOR_DPI_AWARE]
    w2 = SimpleNamespace(user32=FakeUser32(ctx_ok=False, current="system"), shcore=FakeShcore(hr=-1))
    assert dpi.enable_dpi_awareness(w2, platform="win32", env={}) == "system"
    assert ("system",) in w2.user32.calls


def test_refusal_reports_the_mode_already_in_effect():
    # a manifest made the process system aware before us: every call fails, the read wins
    w = SimpleNamespace(user32=FakeUser32(ctx_ok=False, aware_ok=False, current="system"), shcore=FakeShcore(hr=-1))
    assert dpi.enable_dpi_awareness(w, platform="win32", env={}) == "system"


def test_noop_off_windows_and_opt_out():
    assert dpi.enable_dpi_awareness(windll(), platform="linux") is None
    w = windll(current="unaware")
    assert dpi.enable_dpi_awareness(w, platform="win32", env={"VA_DPI_AWARENESS": "off"}) == "unaware"
    assert w.user32.calls == []  # nothing was set


def test_scale_and_divisor():
    w = windll(sys_dpi=120)
    assert dpi.system_scale(w) == 1.25
    assert dpi.scale_percent(1.25) == 125
    assert dpi.divisor_for("per_monitor_v2", 1.5) == 1.0
    assert dpi.divisor_for("system", 1.5) == 1.0
    assert dpi.divisor_for("unaware", 1.5) == 1.5
    assert dpi.divisor_for(None, 2.0) == 1.0
    assert dpi.executor_divisor(platform="linux") == 1.0
    assert dpi.executor_divisor(windll(current="unaware", sys_dpi=144), platform="win32") == 1.5


def test_ltrb_to_xywh():
    assert dpi.ltrb_to_xywh(10, 20, 110, 70) == (10, 20, 100, 50)
    assert dpi.ltrb_to_xywh(10, 20, 5, 10) == (10, 20, 0, 0)


@pytest.mark.parametrize("scale", [1.25, 1.5, 1.75, 2.0])
def test_physical_to_executor_keeps_adjacent_controls_adjacent(scale):
    # three buttons side by side, 37 physical pixels wide each
    rects = [(100 + 37 * i, 50, 37, 25) for i in range(3)]
    out = [dpi.physical_to_executor(r, scale) for r in rects]
    for a, b in zip(out, out[1:]):
        assert a[0] + a[2] == b[0]  # no gap, no overlap after rounding
    # the centre of a converted rect maps back inside the physical rect
    for (px, py, pw, ph), (x, y, w, h) in zip(rects, out):
        cx, cy = dpi.executor_to_physical((x + w / 2, y + h / 2), scale)
        assert px <= cx <= px + pw and py <= cy <= py + ph


def test_physical_to_executor_identity_at_100_percent():
    assert dpi.physical_to_executor((10.4, 20.6, 30, 40), 1.0) == (10, 21, 30, 40)
    assert dpi.physical_to_executor((300, 150, 75, 30), 1.5) == (200, 100, 50, 20)
