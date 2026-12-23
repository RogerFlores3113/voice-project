"""Turn an action's target (element id or model-space coordinates) into screen points.

Coordinate spaces:
- ``norm1000``: 0..1000 on both axes of the image (Qwen3-VL). Independent of image size.
- ``pixels``: pixels of the image *as the model saw it*. Qwen2.5-VL's processor (inside Ollama)
  resizes every image to a 28-pixel grid within a pixel budget, so the brain sends exactly that
  size (see `model_image_size`) and grounding divides by the same size.
- ``element``: the model should use element ids; stray x/y are read as pixels of the image.

Out-of-range coordinates raise GroundingError (fed back to the model) instead of being clamped
to the screen edge, where they would hit the Dock or a hot corner.
"""
from __future__ import annotations

import math

from voice_agent.config import CoordMode
from voice_agent.models import POINTER_KINDS, Action, Observation, UIElement

Point = tuple[int, int]

#: Qwen2.5-VL vision geometry as used by Ollama's processor: 14 px patches merged 2x2. This is
#: fixed inside Ollama, so it is a constant here rather than a setting that could drift from it.
QWEN_FACTOR = 28
QWEN_MIN_PIXELS = 56 * 56
QWEN_MAX_PIXELS = 1280 * 28 * 28  # 1,003,520


class GroundingError(ValueError):
    """The action's target can't be located on screen; message is fed back to the model."""


# ---- image geometry --------------------------------------------------------------------
def smart_resize(width: int, height: int, factor: int = QWEN_FACTOR,
                 min_pixels: int = QWEN_MIN_PIXELS, max_pixels: int = QWEN_MAX_PIXELS) -> tuple[int, int]:
    """Qwen2.5-VL's resize rule: both sides multiples of `factor`, area within the budget."""
    h_bar = max(factor, round(height / factor) * factor)
    w_bar = max(factor, round(width / factor) * factor)
    if h_bar * w_bar > max_pixels:
        beta = math.sqrt((height * width) / max_pixels)
        h_bar = max(factor, math.floor(height / beta / factor) * factor)
        w_bar = max(factor, math.floor(width / beta / factor) * factor)
    elif h_bar * w_bar < min_pixels:
        beta = math.sqrt(min_pixels / (height * width))
        h_bar = math.ceil(height * beta / factor) * factor
        w_bar = math.ceil(width * beta / factor) * factor
    return (w_bar, h_bar)


def model_image_size(image_size: tuple[int, int], coord_mode: CoordMode) -> tuple[int, int]:
    """Size of the image in the model's coordinate space (what the brain sends in pixels mode)."""
    w, h = image_size
    if coord_mode == "pixels" and w > 0 and h > 0:
        return smart_resize(w, h)
    return (w, h)


# ---- coordinates -> screen points -----------------------------------------------------------
def _check_range(x: float, y: float, w: float, h: float, scale: str) -> None:
    if not (0 <= x <= w and 0 <= y <= h):
        raise GroundingError(
            f"The point ({x:g}, {y:g}) is outside the image: x must be within 0..{w:g} and y within "
            f"0..{h:g} ({scale}). Use an element id or a point inside the image."
        )


def _to_screen(x: float, y: float, obs: Observation, coord_mode: CoordMode) -> Point:
    sw, sh = obs.screen_size
    is_int = float(x).is_integer() and float(y).is_integer()
    if 0 <= x <= 1 and 0 <= y <= 1 and not is_int:
        # Fractions of the screen: no supported convention uses them, but small models drift there.
        return clamp((x * sw, y * sh), obs)
    if coord_mode == "norm1000":
        _check_range(x, y, 1000, 1000, "the 0..1000 scale")
        return clamp((x / 1000.0 * sw, y / 1000.0 * sh), obs)
    # "pixels" of the image the model saw; "element" mode falls back to image pixels too.
    iw, ih = model_image_size(obs.image_size if all(obs.image_size) else obs.screen_size, coord_mode)
    _check_range(x, y, iw, ih, "pixels of the image")
    return clamp((x * sw / iw, y * sh / ih), obs)


def clamp(p: tuple[float, float], obs: Observation) -> Point:
    sw, sh = obs.screen_size
    x = min(max(int(round(p[0])), 0), max(sw - 1, 0))
    y = min(max(int(round(p[1])), 0), max(sh - 1, 0))
    return (x, y)


def ground(action: Action, obs: Observation, coord_mode: CoordMode) -> tuple[Point | None, Point | None]:
    """Return (point, point2) in screen points.

    Pointer actions need a target, except scroll (None = scroll at the current pointer).
    `type` may carry a target (the executor clicks it first); otherwise None.
    An element id wins over coordinates when both are given. Drag ends at x2/y2.
    """
    kind = action.kind
    if kind not in POINTER_KINDS and kind != "type":
        return (None, None)

    point: Point | None = None
    if action.element is not None:
        el = obs.element(action.element)
        if el is None:
            known = ", ".join(str(e.id) for e in obs.elements[:20]) or "none"
            raise GroundingError(
                f"There is no element [{action.element}] on the screen (known ids: {known}). "
                "Use an id from the element list."
            )
        point = clamp(el.center, obs)
    elif action.x is not None and action.y is not None:
        point = _to_screen(action.x, action.y, obs, coord_mode)
    elif kind in ("scroll", "type"):
        point = None
    else:
        raise GroundingError(f"A {kind} action needs an element id or x/y coordinates.")

    point2: Point | None = None
    if kind == "drag":
        if action.x2 is None or action.y2 is None:
            raise GroundingError("A drag action needs an end point (x2, y2).")
        point2 = _to_screen(action.x2, action.y2, obs, coord_mode)
    return (point, point2)


# ---- human-readable targets ----------------------------------------------------------------
def element_phrase(el: UIElement) -> str:
    """`button "Send"`, or `button (no label)` for an unlabeled element."""
    label = " ".join(el.label.split()).replace('"', "'")
    if len(label) > 60:
        label = label[:59] + "…"
    role = el.role or "element"
    return f'{role} "{label}"' if label else f"{role} (no label)"


def _region(p: Point, obs: Observation) -> str:
    sw, sh = obs.screen_size
    col = ("left", "middle", "right")[min(2, p[0] * 3 // max(sw, 1))]
    row = ("top", "middle", "bottom")[min(2, p[1] * 3 // max(sh, 1))]
    if row == col == "middle":
        return "the centre"
    return f"the {row}-{col}"


def describe_target(action: Action, obs: Observation, coord_mode: CoordMode = "norm1000") -> str:
    """What a pointer or type action is aimed at, in words, using `obs` (the screen it was chosen on).

    Examples: `button "Send"`, `text field "To"`, `a spot at the top-right (no element there)`,
    `the focused field`. Returns "" for kinds without a screen target (key, open_app, say...).
    Element ids are renumbered on every observation, so this is what step history should show.
    """
    kind = action.kind
    if kind not in POINTER_KINDS and kind != "type":
        return ""
    el = obs.element(action.element)
    if el is None and action.element is not None:
        return f"element [{action.element}] (not on screen)"
    if el is None and action.x is not None and action.y is not None:
        try:
            p = _to_screen(action.x, action.y, obs, coord_mode)
        except GroundingError:
            return f"({action.x:g}, {action.y:g}) outside the image"
        el = obs.element_at(*p)
        if el is None:
            return f"a spot at {_region(p, obs)} (no element there)"
    if el is not None:
        return element_phrase(el)
    return "the focused field" if kind == "type" else "the pointer position"


def normalize_app_name(name: str) -> str:
    """Clean an app name the model wrote: "/Applications/Mail.app" or "mail.app" -> "Mail".

    Strips quotes, folders and a trailing ".app"; collapses spaces; capitalises an all-lowercase
    name word by word. Callers comparing app names should still compare case-insensitively.
    """
    s = name.strip().strip("\"'").replace("\\", "/").rstrip("/")
    s = s.rsplit("/", 1)[-1]
    if s.lower().endswith(".app"):
        s = s[:-4]
    s = " ".join(s.split())
    if s == s.lower():
        s = " ".join(w[:1].upper() + w[1:] for w in s.split(" "))
    return s
