"""RecordingExecutor: records actions instead of touching the OS (tests, --dry-run, demo)."""
from __future__ import annotations

import logging

from voice_agent.actions.base import ActionError
from voice_agent.models import Action

log = logging.getLogger("voice_agent")


class RecordingExecutor:
    def __init__(self, fail_kinds: set[str] | None = None, log_actions: bool = False) -> None:
        self.actions: list[tuple[Action, tuple[int, int] | None, tuple[int, int] | None]] = []
        self.fail_kinds = fail_kinds or set()
        self.log_actions = log_actions

    async def run(self, action: Action, point: tuple[int, int] | None = None,
                  point2: tuple[int, int] | None = None) -> str:
        if action.kind in self.fail_kinds:
            raise ActionError(f"simulated failure for {action.kind}")
        self.actions.append((action, point, point2))
        if self.log_actions:
            log.info("[dry-run] %s at %s", action.summary(), point)
        return "ok (dry run)"

    @property
    def kinds(self) -> list[str]:
        return [a.kind for a, _, _ in self.actions]
