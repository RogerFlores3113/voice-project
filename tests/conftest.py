"""Shared pytest configuration."""


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "real_audio: needs real STT/TTS models on disk; runs only with VA_REAL_AUDIO=1",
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
