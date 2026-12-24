"""Shared pytest configuration."""


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "real_audio: needs real STT/TTS models on disk; runs only with VA_REAL_AUDIO=1",
    )
    config.addinivalue_line(
        "markers",
        "real_desktop: keeps Runtime's real focus functions on a Windows/macOS host (see conftest)",
    )


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _forget_agent_posted_keys():
    """Executor tests record the keys they "post" (actions.selfkeys); a hotkey test right after
    must not see them as the agent's own presses."""
    from voice_agent.actions import selfkeys

    selfkeys.clear()
    yield
    selfkeys.clear()


@pytest.fixture(autouse=True)
def _no_real_desktop_focus(request, monkeypatch):
    """On a real Windows or macOS host, Runtime() wires the desktop's own focus functions (the app
    in front, activate an app, front window titles). Unit tests must not read or move the real
    windows of the machine running them (a CI runner shows its own console in front), so they get
    none, as on a headless Linux host. A test of that wiring itself is marked ``real_desktop``."""
    import sys

    if sys.platform not in ("win32", "darwin") or request.node.get_closest_marker("real_desktop"):
        yield
        return
    from voice_agent import runtime

    monkeypatch.setattr(runtime, "_platform_focus_fns", lambda: (None, None, None))
    monkeypatch.setattr(runtime, "_platform_title_fn", lambda: None)
    yield
