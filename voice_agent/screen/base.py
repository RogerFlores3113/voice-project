"""Screen and accessibility protocols."""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from voice_agent.models import UIElement


@runtime_checkable
class Screen(Protocol):
    def size(self) -> tuple[int, int]:
        """Logical size of the primary display in points (what pyautogui uses)."""
        ...

    def capture_png(self) -> bytes:
        """Full-resolution PNG of the primary display."""
        ...


@runtime_checkable
class Accessibility(Protocol):
    available: bool

    def frontmost(self) -> tuple[str | None, str | None]:
        """(app name, window title) of the frontmost window."""
        ...

    def snapshot(self, max_elements: int = 300) -> list[UIElement]:
        """Interactive/visible elements of the frontmost window, ids assigned 1..N in reading order."""
        ...
