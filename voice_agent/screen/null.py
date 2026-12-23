"""NullAccessibility: used when no accessibility backend can run (missing library or permission)."""
from __future__ import annotations

from collections.abc import Callable

from voice_agent.models import UIElement


class NullAccessibility:
    """`available` is False; `reason` says why (shown to the user once, and by `doctor`).

    `frontmost_fn` optionally still reports the frontmost app name through a route that
    needs no accessibility permission (NSWorkspace on macOS)."""

    available = False

    def __init__(self, reason: str = "accessibility is not available on this platform",
                 frontmost_fn: Callable[[], tuple[str | None, str | None]] | None = None) -> None:
        self.reason = reason
        self._frontmost_fn = frontmost_fn

    def frontmost(self) -> tuple[str | None, str | None]:
        if self._frontmost_fn is not None:
            try:
                return self._frontmost_fn()
            except Exception:
                return None, None
        return None, None

    def snapshot(self, max_elements: int = 300) -> list[UIElement]:
        return []

    def __repr__(self) -> str:
        return f"NullAccessibility(reason={self.reason!r})"
