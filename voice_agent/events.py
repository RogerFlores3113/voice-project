"""In-process async event bus. The UI server, logs and tests subscribe to it."""
from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any, Literal

from pydantic import BaseModel, Field

EventType = Literal[
    "state",          # data: {"state": idle|listening|transcribing|thinking|acting|confirming|speaking}
    "transcript",     # data: {"text": str, "final": bool}
    "turn_start",     # data: {"user": str}
    "step",           # data: {"index", "thought", "action", "verdict"}
    "step_result",    # data: {"index", "outcome"}
    "confirm_request",  # data: {"id": str, "prompt": str}
    "confirm_result",   # data: {"id": str, "approved": bool, "via": str}
    "say",            # data: {"text": str}
    "turn_end",       # data: {"status": str, "reply": str}
    "error",          # data: {"message": str}
    "notice",         # data: {"message": str}  one-off info (e.g. accessibility unavailable)
]


class Event(BaseModel):
    type: EventType
    data: dict[str, Any] = Field(default_factory=dict)
    ts: float = Field(default_factory=time.time)


class EventBus:
    """Fan-out pub/sub. Slow subscribers drop oldest events rather than blocking the agent."""

    def __init__(self, maxsize: int = 500) -> None:
        self._subs: set[asyncio.Queue[Event]] = set()
        self._maxsize = maxsize
        self.history: list[Event] = []  # last N events, for late subscribers / tests
        self._history_max = 200

    def emit(self, type: EventType, **data: Any) -> Event:
        ev = Event(type=type, data=data)
        self.history.append(ev)
        if len(self.history) > self._history_max:
            del self.history[: len(self.history) - self._history_max]
        for q in list(self._subs):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(ev)
        return ev

    def subscribe(self) -> asyncio.Queue[Event]:
        q: asyncio.Queue[Event] = asyncio.Queue(maxsize=self._maxsize)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[Event]) -> None:
        self._subs.discard(q)

    async def stream(self) -> AsyncIterator[Event]:
        q = self.subscribe()
        try:
            while True:
                yield await q.get()
        finally:
            self.unsubscribe(q)

    def of_type(self, type: EventType) -> list[Event]:
        return [e for e in self.history if e.type == type]
