"""Observer: one call builds the Observation the brain sees.

capture (thread) -> logical size vs pixel size (Retina) -> downscale to max_image_side ->
mask the agent's own overlay (``exclude_rect``) with neutral gray -> fingerprint ->
accessibility snapshot (thread, concurrently) -> drop off-screen / zero-size elements and
elements under the overlay -> renumber 1..N in reading order -> draw set-of-marks -> PNG
bytes in memory.

Only the main display is captured. When the frontmost window sits on another display, the
observer says so once (a notice) instead of silently showing the model the wrong screen.

Images are never written to disk here.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import sys
import time
from collections.abc import Callable, Iterable
from typing import Any

from voice_agent.config import ScreenConfig
from voice_agent.models import Observation, UIElement
from voice_agent.screen import marks as marksmod

log = logging.getLogger("voice_agent.screen")

ROW_TOLERANCE_MIN = 6
ROW_TOLERANCE_MAX = 20
MASK_GRAY = (128, 128, 128)
#: Small on purpose (R3, ML N1): at 128x80 a 1-point caret moved a cell by more than one gray
#: level 93% of the time. Typed characters and ticks are caught by the AX value/checked terms.
FINGERPRINT_SIZE = (64, 40)
FINGERPRINT_LEVELS = 16  # gray levels kept, so codec noise doesn't count
FINGERPRINT_CHARS = 16
#: macOS menu bar height in points: left out of the fingerprint so the clock ticking isn't a change.
MENU_BAR_PT = 24
#: Overlay frames larger than this (screen points) are ignored as implausible.
MAX_EXCLUDED_SIDE = 4000
#: An observation half slower than this is logged as a warning.
SLOW_PHASE_S = 1.0
OFF_DISPLAY_NOTICE = ("The window you're using seems to be on another display. I can only see "
                      "the main display, so please move it there.")

Rect = tuple[int, int, int, int]


def scaled_size(size: tuple[int, int], max_side: int) -> tuple[int, int]:
    """Size after downscaling so the long side is <= max_side (never upscales)."""
    w, h = size
    long_side = max(w, h)
    if max_side <= 0 or long_side <= max_side:
        return (w, h)
    f = max_side / long_side
    return (max(1, round(w * f)), max(1, round(h * f)))


def clip_bbox(bbox: tuple[int, int, int, int], screen_size: tuple[int, int]) -> tuple[int, int, int, int] | None:
    """Clip to the screen; None when zero-size or entirely outside."""
    x, y, w, h = (int(round(v)) for v in bbox)
    if w <= 0 or h <= 0:
        return None
    sw, sh = screen_size
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(sw, x + w), min(sh, y + h)
    if x1 - x0 <= 0 or y1 - y0 <= 0:
        return None
    return (x0, y0, x1 - x0, y1 - y0)


def reading_order(elements: Iterable[UIElement]) -> list[UIElement]:
    """Top-to-bottom, left-to-right; elements whose tops are within a tolerance share a row."""
    items = sorted(elements, key=lambda e: (e.bbox[1], e.bbox[0]))
    rows: list[list[UIElement]] = []
    row_y = row_h = None
    for e in items:
        y, h = e.bbox[1], e.bbox[3]
        if rows and row_y is not None:
            tol = min(ROW_TOLERANCE_MAX, max(ROW_TOLERANCE_MIN, 0.5 * min(row_h, h)))
            if y - row_y <= tol:
                rows[-1].append(e)
                continue
        rows.append([e])
        row_y, row_h = y, h
    out: list[UIElement] = []
    for row in rows:
        out.extend(sorted(row, key=lambda e: (e.bbox[0], e.bbox[1])))
    return out


def normalize_elements(elements: Iterable[UIElement], screen_size: tuple[int, int],
                       max_elements: int = 300) -> list[UIElement]:
    """Drop zero-size/off-screen elements, clip to the screen, dedupe, renumber 1..N in reading order."""
    kept: list[UIElement] = []
    seen: set[tuple] = set()
    for e in elements:
        bb = clip_bbox(e.bbox, screen_size)
        if bb is None:
            continue
        key = (bb, e.role, e.label)
        if key in seen:
            continue
        seen.add(key)
        kept.append(e.model_copy(update={"bbox": bb}))
    ordered = reading_order(kept)
    if max_elements >= 0:
        ordered = ordered[:max_elements]
    return [e.model_copy(update={"id": i}) for i, e in enumerate(ordered, start=1)]


def _as_rect(value: Any) -> Rect | None:
    """A plausible (x, y, w, h) of ints, or None."""
    try:
        x, y, w, h = (int(round(float(v))) for v in value)
    except (TypeError, ValueError, OverflowError):
        return None
    if w <= 0 or h <= 0 or w > MAX_EXCLUDED_SIDE or h > MAX_EXCLUDED_SIDE:
        return None
    return (x, y, w, h)


def excluded_rects_from(source: Callable[[], Any] | None, screen_size: tuple[int, int]) -> list[Rect]:
    """Call ``source()`` (one rect, a list of rects, or None) and clip each rect to the screen."""
    if source is None:
        return []
    try:
        raw = source()
    except Exception as e:
        log.debug("exclude_rect() failed: %s", e)
        return []
    if raw is None:
        return []
    try:
        items = [raw] if _as_rect(raw) else list(raw)
    except TypeError:
        return []
    out: list[Rect] = []
    for item in items:
        rect = _as_rect(item)
        clipped = clip_bbox(rect, screen_size) if rect else None
        if clipped:
            out.append(clipped)
    return out


def mask_rects(img: Any, rects: Iterable[Rect], scale: tuple[float, float]) -> None:
    """Fill screen-point rects with neutral gray, in place (``scale`` = image px per point)."""
    from PIL import ImageDraw

    draw = ImageDraw.Draw(img)
    sx, sy = scale
    for x, y, w, h in rects:
        x0, y0 = int(x * sx), int(y * sy)
        draw.rectangle([x0, y0, max(x0, int((x + w) * sx) - 1), max(y0, int((y + h) * sy) - 1)],
                       fill=MASK_GRAY)


def fingerprint(img: Any, elements: Iterable[UIElement], skip_top_px: int = 0,
                scale: tuple[float, float] = (1.0, 1.0)) -> str:
    """Cheap "did the screen change?" hash. Equal fingerprints mean the screen (very likely) did
    not change.

    Hashes a quantized 64x40 grayscale thumbnail (the top `skip_top_px` rows, e.g. the macOS
    menu bar with its clock, are left out), the sorted element roles and labels, the focused
    element's value and every checkbox/toggle state. The last two make a typed character or a
    ticked box count as a change even when the thumbnail barely moves.

    Before thumbnailing, the focused element and any secure field are painted flat (``scale`` is
    image pixels per screen point), so a blinking caret can't flip the hash: the focused field's
    contents are hashed through its AX value instead (R3, ML N1).
    """
    elements = list(elements)
    masked = [e.bbox for e in elements if (e.focused or e.secure) and e.bbox[2] > 0 and e.bbox[3] > 0]
    if masked:
        img = img.copy()
        mask_rects(img, masked, scale)
    if 0 < skip_top_px < img.size[1]:
        img = img.crop((0, skip_top_px, img.size[0], img.size[1]))
    thumb = img.convert("L").resize(FINGERPRINT_SIZE)
    step = 256 // FINGERPRINT_LEVELS
    h = hashlib.sha1(bytes(v // step for v in thumb.tobytes()))
    for label in sorted(f"{e.role}:{e.label}" for e in elements):
        h.update(b"\0" + label.encode("utf-8", "replace"))
    for e in elements:
        if e.focused and not e.secure:
            h.update(b"\1focused:" + f"{e.role}:{e.label}={e.value or ''}".encode("utf-8", "replace"))
        if e.checked is not None:
            h.update(b"\2" + f"{e.role}:{e.label}:{e.checked}".encode("utf-8", "replace"))
    return h.hexdigest()[:FINGERPRINT_CHARS]


def _inside_any(point: tuple[int, int], rects: Iterable[Rect]) -> bool:
    px, py = point
    return any(x <= px < x + w and y <= py < y + h for x, y, w, h in rects)


def _off_display(frame: Any, raw: list[UIElement] | None, screen_size: tuple[int, int]) -> bool:
    """True when the observed window is (mostly) not on the captured main display."""
    sw, sh = screen_size
    rect = None
    if frame is not None:
        try:
            rect = tuple(float(v) for v in frame)
        except (TypeError, ValueError):
            rect = None
    if rect and len(rect) == 4 and rect[2] > 0 and rect[3] > 0:
        cx, cy = rect[0] + rect[2] / 2, rect[1] + rect[3] / 2
        return not (0 <= cx < sw and 0 <= cy < sh)
    return bool(raw) and not any(clip_bbox(e.bbox, screen_size) for e in raw)


class Observer:
    def __init__(self, screen: Any, a11y: Any, screen_cfg: ScreenConfig | None = None,
                 bus: Any = None, exclude_rect: Callable[[], Any] | None = None) -> None:
        """``exclude_rect()`` returns the agent's own overlay frame(s) in screen points
        (x, y, w, h), or None. Those pixels are masked and elements under them dropped."""
        self.screen = screen
        self.a11y = a11y
        self.cfg = screen_cfg or ScreenConfig()
        self.bus = bus
        self.exclude_rect = exclude_rect
        self._noticed: set[str] = set()
        self._window_off_display = False
        self.last_scale: float = 1.0  # captured pixels per screen point (2.0 on Retina)
        self._pid: int | None = None

    # ---- helpers ------------------------------------------------------------------
    def _notice_once(self, key: str, message: str) -> None:
        if key in self._noticed:
            return
        self._noticed.add(key)
        log.warning(message)
        if self.bus is not None:
            try:
                self.bus.emit("notice", message=message)
            except Exception:  # a broken subscriber must not break observation
                log.exception("notice emit failed")

    def _capture_sync(self):
        from PIL import Image

        png = self.screen.capture_png()
        img = Image.open(io.BytesIO(png))
        img.load()
        if img.mode != "RGB":
            img = img.convert("RGB")
        try:
            sw, sh = self.screen.size()
            sw, sh = int(sw), int(sh)
            if sw <= 0 or sh <= 0:
                raise ValueError("bad screen size")
        except Exception:
            sw, sh = img.size
        return img, (sw, sh)

    def _a11y_sync(self) -> tuple[str | None, str | None, list[UIElement] | None]:
        a = self.a11y
        self._pid = None
        if a is None:
            return None, None, []
        app = title = None
        try:
            app, title = a.frontmost()
        except Exception as e:
            log.debug("frontmost failed: %s", e)
        pid = getattr(a, "last_pid", None)
        self._pid = pid if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 else None
        if not self.cfg.use_accessibility:
            return app, title, []
        if not getattr(a, "available", False):
            reason = getattr(a, "reason", "") or "accessibility is not available"
            self._notice_once("a11y-unavailable",
                              f"Accessibility is unavailable, so I'll work from the screenshot only ({reason}).")
            return app, title, []
        try:
            els = a.snapshot(self.cfg.max_elements)
        except Exception as e:
            self._notice_once("a11y-error",
                              f"Reading the app's accessibility tree failed ({type(e).__name__}: {e}); "
                              "working from the screenshot only.")
            return app, title, None
        return app, title, list(els or [])

    def _check_display(self, raw: list[UIElement] | None, screen_size: tuple[int, int]) -> None:
        """Notice (once per occurrence) when the window is on a display we don't capture."""
        off = _off_display(getattr(self.a11y, "last_window_frame", None), raw, screen_size)
        if off and not self._window_off_display:
            log.warning(OFF_DISPLAY_NOTICE)
            if self.bus is not None:
                try:
                    self.bus.emit("notice", message=OFF_DISPLAY_NOTICE)
                except Exception:
                    log.exception("notice emit failed")
        self._window_off_display = off

    @staticmethod
    def _timed(what: str, fn: Callable[[], Any]) -> Any:
        """Run one half of an observation; a slow one is logged (it stalls every step)."""
        t0 = time.monotonic()
        try:
            return fn()
        finally:
            took = time.monotonic() - t0
            if took > SLOW_PHASE_S:
                log.warning("%s took %.1f s", what, took)

    # ---- main ---------------------------------------------------------------------
    async def observe(self) -> Observation:
        (img, screen_size), (app, title, raw) = await asyncio.gather(
            asyncio.to_thread(self._timed, "screen capture", self._capture_sync),
            asyncio.to_thread(self._timed, "accessibility snapshot", self._a11y_sync),
        )
        ts = time.time()
        pw, ph = img.size
        sw, sh = screen_size
        self.last_scale = pw / sw if sw else 1.0
        target = scaled_size((pw, ph), self.cfg.max_image_side)
        if target != (pw, ph):
            from PIL import Image

            img = img.resize(target, Image.Resampling.LANCZOS)
        iw, ih = img.size
        scale = (iw / sw, ih / sh)
        excluded = excluded_rects_from(self.exclude_rect, (sw, sh))
        if excluded:
            mask_rects(img, excluded, scale)
        elements = normalize_elements(
            (e for e in raw or [] if not _inside_any(e.center, excluded)), (sw, sh), self.cfg.max_elements)
        self._check_display(raw, (sw, sh))
        skip_top = round(MENU_BAR_PT * ih / sh) if sys.platform == "darwin" and sh else 0
        fp = fingerprint(img, elements, skip_top, scale)
        if self.cfg.draw_marks and elements:
            marksmod.draw_marks(img, elements, scale)
        buf = io.BytesIO()
        img.save(buf, format="PNG", compress_level=3)
        return Observation(
            screenshot_png=buf.getvalue(),
            screen_size=(sw, sh),
            image_size=(iw, ih),
            frontmost_app=app,
            frontmost_pid=self._pid if app else None,
            window_title=title,
            elements=elements,
            timestamp=ts,
            excluded_rects=excluded,
            fingerprint=fp,
        )
