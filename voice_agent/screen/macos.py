"""Small macOS helpers shared by screen capture and the accessibility backend.

* ``autorelease_pool()``: pyobjc autorelease pool for worker threads (asyncio.to_thread
  workers are long-lived, so autoreleased Cocoa objects would otherwise pile up).
* ``TargetTracker``: remembers the last frontmost app that is *not* the agent itself, so the
  agent never observes its own overlay window (DECISIONS D4). Re-activating that app before
  acting is the runtime's job (``actions.mac.activate_app``).

Both degrade to harmless no-ops when pyobjc is missing; nothing optional is imported at
module import time.
"""
from __future__ import annotations

import contextlib
import os
import threading
from collections.abc import Iterator


@contextlib.contextmanager
def autorelease_pool() -> Iterator[None]:
    """``objc.autorelease_pool()`` when pyobjc is importable, otherwise a no-op."""
    try:
        import objc  # noqa: PLC0415
    except Exception:
        yield
        return
    with objc.autorelease_pool():
        yield


class TargetTracker:
    """Last frontmost app that is not the agent itself (thread safe).

    "Itself" is this process (the overlay window) plus any pid added with ``add_self`` (the
    terminal a CLI turn was typed in). ``update(pid, name)`` returns True for such a pid; the
    caller should then look at ``target()`` instead."""

    def __init__(self, self_pid: int | None = None) -> None:
        self.self_pid = os.getpid() if self_pid is None else self_pid
        self._lock = threading.Lock()
        self._self_pids = {self.self_pid}
        self.pid: int | None = None
        self.name: str | None = None

    def add_self(self, pid: int) -> None:
        with self._lock:
            self._self_pids.add(int(pid))

    def is_self(self, pid: int | None) -> bool:
        return pid is not None and pid in self._self_pids

    def update(self, pid: int | None, name: str | None) -> bool:
        if self.is_self(pid):
            return True
        if pid is not None:
            with self._lock:
                self.pid, self.name = pid, name
        return False

    def target(self) -> tuple[int | None, str | None]:
        with self._lock:
            return self.pid, self.name


#: Process-wide tracker: the accessibility backend updates it on every snapshot; the runtime
#: may ``add_self`` the terminal of a CLI turn and read ``target()``.
TRACKER = TargetTracker()


def app_name(pid: int) -> str | None:
    """Localized name of the running app with this pid, or None."""
    try:
        from AppKit import NSRunningApplication  # noqa: PLC0415

        ra = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        return str(ra.localizedName()) if ra is not None else None
    except Exception:
        return None
