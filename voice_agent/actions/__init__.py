"""Action layer. `make_executor(cfg)` picks the real desktop executor or the dry-run recorder.

No optional dependency (pyautogui, pyperclip, pyobjc) is imported here.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from voice_agent.actions.base import ActionCancelled, ActionError, Executor, FailSafeTriggered

if TYPE_CHECKING:
    from voice_agent.config import Config

__all__ = ["ActionCancelled", "ActionError", "Executor", "FailSafeTriggered", "make_executor"]


def make_executor(cfg: "Config") -> Executor:
    if cfg.agent.dry_run:
        from voice_agent.actions.fake import RecordingExecutor

        return RecordingExecutor(log_actions=True)
    from voice_agent.actions.desktop import DesktopExecutor

    return DesktopExecutor()
