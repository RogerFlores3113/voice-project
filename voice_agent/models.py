"""Core data models shared by every layer. See docs/DESIGN.md section 3.2."""
from __future__ import annotations

import time
from typing import Literal

from pydantic import BaseModel, Field

Risk = Literal["none", "low", "high"]
RISK_ORDER: dict[str, int] = {"none": 0, "low": 1, "high": 2}

ActionKind = Literal[
    "click", "double_click", "right_click", "type", "key", "scroll", "drag", "move",
    "open_app", "open_url", "applescript", "shortcut", "wait",
    "say", "ask", "done", "run_skill",
]

#: Actions that end the turn (spoken to the user, nothing executed).
TERMINAL_KINDS: frozenset[str] = frozenset({"say", "ask", "done"})
#: Actions that point at something on screen.
POINTER_KINDS: frozenset[str] = frozenset({"click", "double_click", "right_click", "move", "drag", "scroll"})


def max_risk(a: Risk, b: Risk) -> Risk:
    return a if RISK_ORDER[a] >= RISK_ORDER[b] else b


class UIElement(BaseModel):
    id: int
    role: str = ""
    label: str = ""
    bbox: tuple[int, int, int, int] = (0, 0, 0, 0)  # x, y, w, h in screen points
    app: str | None = None
    enabled: bool = True
    focused: bool = False
    secure: bool = False  # password / secure text field
    #: Current text of an editable field (AXValue), when it differs from the label. Never filled
    #: for secure fields. Used for the change fingerprint and shown to the model.
    value: str | None = None
    #: State of a checkbox / switch / toggle / radio button; None when not checkable.
    checked: bool | None = None

    @property
    def center(self) -> tuple[int, int]:
        x, y, w, h = self.bbox
        return (x + w // 2, y + h // 2)

    def contains(self, x: float, y: float) -> bool:
        bx, by, bw, bh = self.bbox
        return bx <= x <= bx + bw and by <= y <= by + bh


class Observation(BaseModel):
    screenshot_png: bytes | None = None
    screen_size: tuple[int, int] = (1440, 900)
    image_size: tuple[int, int] = (1440, 900)
    frontmost_app: str | None = None
    #: pid of the observed app when the accessibility backend knows it (the focus pin compares it).
    frontmost_pid: int | None = None
    window_title: str | None = None
    elements: list[UIElement] = Field(default_factory=list)
    timestamp: float = Field(default_factory=time.time)
    #: Screen-point rects (x, y, w, h) that belong to the agent itself (overlay). Masked in the
    #: screenshot; pointer actions inside them are blocked by the gate.
    excluded_rects: list[tuple[int, int, int, int]] = Field(default_factory=list)
    #: Cheap hash of the downscaled screenshot + element labels, to detect "screen unchanged".
    fingerprint: str = ""

    def element(self, element_id: int | None) -> UIElement | None:
        if element_id is None:
            return None
        for e in self.elements:
            if e.id == element_id:
                return e
        return None

    def element_at(self, x: float, y: float) -> UIElement | None:
        """Smallest element containing the point (screen points)."""
        hits = [e for e in self.elements if e.contains(x, y)]
        if not hits:
            return None
        return min(hits, key=lambda e: e.bbox[2] * e.bbox[3])


class Action(BaseModel):
    kind: ActionKind
    element: int | None = None
    x: float | None = None
    y: float | None = None
    x2: float | None = None
    y2: float | None = None
    text: str | None = None
    keys: list[str] | None = None
    amount: int | None = None
    reason: str = ""
    risk: Risk = "none"

    def summary(self) -> str:
        """Short human description used in the overlay, logs and confirmation prompts."""
        k = self.kind
        if k in ("say", "ask", "done"):
            return f"{k}: {self.text or ''}".strip()
        if k == "type":
            return f"type {len(self.text or '')} characters"
        if k == "key":
            return "press " + "+".join(self.keys or [])
        if k in ("open_app", "open_url", "shortcut", "run_skill"):
            return f"{k.replace('_', ' ')} {self.text or ''}".strip()
        if k == "applescript":
            return "run an AppleScript"
        if k == "scroll":
            return f"scroll {self.amount or 0}"
        if k == "wait":
            return f"wait {self.amount or 0} ms"
        target = f"element {self.element}" if self.element is not None else f"({self.x}, {self.y})"
        return f"{k.replace('_', ' ')} {target}"


class Decision(BaseModel):
    thought: str = ""
    action: Action


class Verdict(BaseModel):
    decision: Literal["allow", "confirm", "block"]
    risk: Risk = "none"
    reasons: list[str] = Field(default_factory=list)
    prompt: str = ""  # spoken question when decision == "confirm": natural, short, outcome-focused
    detail: str = ""  # technical detail for the overlay (keys, script excerpt, url)


class StepRecord(BaseModel):
    index: int
    thought: str = ""
    action: Action
    verdict: Verdict
    outcome: str = ""  # "ok", "declined", "blocked", "error: ...", "cancelled"
    timing: dict[str, int] = Field(default_factory=dict)  # ms per phase: observe, think, act...
    timestamp: float = Field(default_factory=time.time)


class Turn(BaseModel):
    user: str
    reply: str = ""
    steps: list[StepRecord] = Field(default_factory=list)
    status: Literal["running", "done", "awaiting_reply", "failed", "cancelled"] = "running"
    skill: str | None = None
    started: float = Field(default_factory=time.time)


class TurnResult(BaseModel):
    turn: Turn
    spoken: list[str] = Field(default_factory=list)
