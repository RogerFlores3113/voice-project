"""Executor protocol: turns a grounded Action into OS input.

Stop semantics (DECISIONS D3): an executor may expose ``cancel()`` / ``reset()``. ``cancel()``
is called (from any thread) when the user stops the turn; the executor checks the flag between
sub-operations (each typed chunk, each key of a combo, each paste, each drag segment, a running
script) and raises ``ActionCancelled`` saying how far it got. ``reset()`` clears the flag; the
agent calls it when a new turn starts.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from voice_agent.models import Action


class ActionError(RuntimeError):
    """Raised when an action cannot be executed; message is shown to the model."""


class FailSafeTriggered(ActionError):
    """The pyautogui corner fail-safe fired: the user slammed the pointer into a screen corner.
    The agent treats this as a kill switch (the turn is cancelled), never as an ordinary error."""


class ActionCancelled(ActionError):
    """The action was interrupted by ``cancel()``. The message says how far it got
    (for example "stopped after typing 8 of 30 characters")."""


@runtime_checkable
class Executor(Protocol):
    async def run(self, action: Action, point: tuple[int, int] | None = None,
                  point2: tuple[int, int] | None = None) -> str:
        """Execute. `point`/`point2` are already grounded screen points (or None).
        Returns a short outcome string ("ok", "typed 12 chars", ...). Raises ActionError."""
        ...
