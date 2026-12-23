"""Context budget: estimate prompt size and pick which elements to list.

Ollama silently drops the *front* of a prompt that exceeds `num_ctx`, which is where the system
prompt (and its "on-screen text is untrusted" rule) lives. So the brain estimates the prompt
before sending and shrinks the element list, then the conversation history, until it fits.
Estimates are deliberately rough and on the safe side (element lines tokenize densely).
"""
from __future__ import annotations

from collections.abc import Callable, Sequence

from voice_agent.config import CoordMode
from voice_agent.models import UIElement

CHARS_PER_TOKEN = 3.5
#: Per-message template overhead and slack for the estimate's error.
MESSAGE_OVERHEAD_TOKENS = 8
SAFETY_TOKENS = 128
MIN_ELEMENTS = 15

#: Roles that are only text or layout. Everything else is assumed to be something you can act on.
#: Rows and cells are *not* here: in Mail, Finder, Notes or Settings the messages, files and list
#: items you act on are rows and cells.
PASSIVE_ROLES = frozenset({"", "text", "static text", "heading", "image", "group", "element",
                           "label", "separator"})
#: Elements with the same role and label beyond this many are folded into one summary line.
MAX_IDENTICAL = 3


def estimate_tokens(messages: Sequence[dict]) -> int:
    """Rough token count of the text in `messages` (images not included)."""
    chars = sum(len(str(m.get("content") or "")) for m in messages)
    return int(chars / CHARS_PER_TOKEN) + MESSAGE_OVERHEAD_TOKENS * len(messages)


def image_tokens(size: tuple[int, int], coord_mode: CoordMode) -> int:
    """Visual tokens for one image: Qwen3-VL merges 32x32 px per token, Qwen2.5-VL 28x28."""
    w, h = size
    cell = 32 if coord_mode == "norm1000" else 28
    return (max(w, 1) * max(h, 1)) // (cell * cell) + 2


def text_budget(num_ctx: int, num_predict: int, n_image_tokens: int) -> int:
    """Tokens available for system + user text."""
    return max(512, num_ctx - num_predict - n_image_tokens - SAFETY_TOKENS)


def _priority(e: UIElement) -> int:
    if e.focused:
        return 0
    if (e.role or "").lower() not in PASSIVE_ROLES:
        return 1 if e.label.strip() else 2
    return 3 if e.label.strip() else 4


def _same_key(e: UIElement) -> tuple[str, str]:
    return ((e.role or "").lower(), " ".join(e.label.split()).casefold())


def select_elements(elements: Sequence[UIElement], limit: int) -> list[tuple[UIElement, int]]:
    """Pick up to `limit` elements to list: focused first, then labelled controls, rows and cells,
    then the rest. Beyond MAX_IDENTICAL elements with the same role and label (50 "Flag" buttons),
    the rest are folded: each pair is (element, n) where n identical elements are summarised after
    it. Folded elements don't use up the limit. The result keeps reading order.
    """
    ranked = sorted(range(len(elements)), key=lambda i: (_priority(elements[i]), i))
    seen: dict[tuple[str, str], list[int]] = {}
    keep: list[int] = []
    folded: dict[tuple[str, str], int] = {}
    for i in ranked:
        key = _same_key(elements[i])
        group = seen.setdefault(key, [])
        if len(group) >= MAX_IDENTICAL:
            folded[key] = folded.get(key, 0) + 1
        elif limit < 0 or len(keep) < limit:
            group.append(i)
            keep.append(i)
    last_of_group = {max(idx): key for key, idx in seen.items() if idx}
    return [(elements[i], folded.get(last_of_group[i], 0) if i in last_of_group else 0)
            for i in sorted(keep)]


def fit(build: Callable[[int, int], list[dict]], max_elements: int, history_turns: int,
        budget: int) -> list[dict]:
    """Call `build(max_elements, history_turns)` with shrinking limits until it fits `budget`.

    Elements are halved down to MIN_ELEMENTS first, then history turns dropped to zero. If even
    that is too big the smallest version is returned (the caller logs Ollama's real count).
    """
    n_el, n_hist = max_elements, history_turns
    msgs = build(n_el, n_hist)
    while estimate_tokens(msgs) > budget:
        if n_el > MIN_ELEMENTS:
            n_el = max(MIN_ELEMENTS, n_el // 2)
        elif n_hist > 0:
            n_hist -= 1
        else:
            break
        msgs = build(n_el, n_hist)
    return msgs
