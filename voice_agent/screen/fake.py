"""Fakes for tests and demos: no real screen is touched."""
from __future__ import annotations

import io
from collections.abc import Iterable

from voice_agent.models import Observation, UIElement


def blank_png(size: tuple[int, int] = (1440, 900), color: str = "white") -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


class FakeScreen:
    def __init__(self, png: bytes | None = None, size: tuple[int, int] = (1440, 900)) -> None:
        self._size = size
        self._png = png or blank_png(size)

    def size(self) -> tuple[int, int]:
        return self._size

    def capture_png(self) -> bytes:
        return self._png

    def set_png(self, png: bytes) -> None:
        self._png = png


class FakeAccessibility:
    def __init__(self, app: str | None = None, title: str | None = None,
                 elements: Iterable[UIElement] = (), available: bool = True) -> None:
        self.available = available
        self.app, self.title = app, title
        self.elements = list(elements)

    def frontmost(self) -> tuple[str | None, str | None]:
        return self.app, self.title

    def snapshot(self, max_elements: int = 300) -> list[UIElement]:
        return self.elements[:max_elements] if self.available else []


class ScriptedObserver:
    """Returns observations from a list, repeating the last one. Counts calls."""

    def __init__(self, observations: list[Observation]) -> None:
        assert observations, "need at least one observation"
        self.observations = list(observations)
        self.calls = 0

    async def observe(self) -> Observation:
        obs = self.observations[min(self.calls, len(self.observations) - 1)]
        self.calls += 1
        return obs
