"""Set-of-mark drawing: a thin outline around each element and a small numbered tag.

Coordinates of elements are screen points; `scale` maps them to image pixels
(image_px = point * scale). Tags are placed at the element's top-left; when that spot
collides with an already placed tag a few cheap alternatives are tried (above, left,
top-right, bottom-left) and the least-overlapping one is used.
"""
from __future__ import annotations

from collections.abc import Iterable
from functools import lru_cache

from voice_agent.models import UIElement

# Saturated backgrounds that stay readable against both light and dark UIs.
PALETTE: tuple[tuple[int, int, int], ...] = (
    (230, 25, 75),    # red
    (0, 110, 230),    # blue
    (20, 150, 60),    # green
    (200, 90, 0),     # orange
    (145, 30, 180),   # purple
    (0, 140, 150),    # teal
    (190, 20, 140),   # magenta
    (90, 90, 90),     # grey
)

Rect = tuple[int, int, int, int]  # x0, y0, x1, y1 (exclusive)


@lru_cache(maxsize=32)
def get_font(size: int):
    from PIL import ImageFont

    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


def text_color_for(bg: tuple[int, int, int]) -> tuple[int, int, int]:
    r, g, b = bg
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    return (0, 0, 0) if lum > 150 else (255, 255, 255)


def _overlap(a: Rect, b: Rect) -> int:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0


def _clamp(r: Rect, W: int, H: int) -> Rect:
    w, h = r[2] - r[0], r[3] - r[1]
    x0 = min(max(0, r[0]), max(0, W - w))
    y0 = min(max(0, r[1]), max(0, H - h))
    return (x0, y0, x0 + w, y0 + h)


def place_label(elem: Rect, size: tuple[int, int], placed: list[Rect], image_size: tuple[int, int]) -> Rect:
    """Pick a tag rectangle near `elem` (image px) avoiding `placed` tags where possible."""
    ex0, ey0, ex1, ey1 = elem
    lw, lh = size
    W, H = image_size
    candidates = [
        (ex0, ey0),              # inside, top-left
        (ex0, ey0 - lh),         # above, left-aligned
        (ex0 - lw, ey0),         # to the left
        (ex1 - lw, ey0),         # inside, top-right
        (ex0, ey1 - lh),         # inside, bottom-left
        (ex1, ey0),              # to the right
    ]
    best: Rect | None = None
    best_cost = None
    for cx, cy in candidates:
        r = _clamp((cx, cy, cx + lw, cy + lh), W, H)
        cost = sum(_overlap(r, p) for p in placed)
        if cost == 0:
            return r
        if best_cost is None or cost < best_cost:
            best, best_cost = r, cost
    assert best is not None
    return best


def draw_marks(img, elements: Iterable[UIElement], scale: tuple[float, float],
               font_size: int | None = None, outline: bool = True):
    """Draw marks onto the PIL image in place and return it."""
    from PIL import ImageDraw

    W, H = img.size
    if font_size is None:
        font_size = max(10, min(18, round(12 * max(W, H) / 1280)))
    font = get_font(font_size)
    draw = ImageDraw.Draw(img)
    sx, sy = scale
    placed: list[Rect] = []
    pad_x, pad_y = 3, 1
    for el in elements:
        x, y, w, h = el.bbox
        ex0, ey0 = int(round(x * sx)), int(round(y * sy))
        ex1, ey1 = int(round((x + w) * sx)), int(round((y + h) * sy))
        if ex1 <= ex0 or ey1 <= ey0:
            continue
        color = PALETTE[(el.id - 1) % len(PALETTE)]
        if outline:
            draw.rectangle((ex0, ey0, ex1 - 1, ey1 - 1), outline=color, width=1)
        text = str(el.id)
        tb = draw.textbbox((0, 0), text, font=font)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        lw, lh = tw + 2 * pad_x, th + 2 * pad_y + 1
        r = place_label((ex0, ey0, ex1, ey1), (lw, lh), placed, (W, H))
        placed.append(r)
        draw.rectangle((r[0], r[1], r[2] - 1, r[3] - 1), fill=color)
        draw.text((r[0] + pad_x - tb[0], r[1] + pad_y - tb[1]), text, font=font,
                  fill=text_color_for(color))
    return img
