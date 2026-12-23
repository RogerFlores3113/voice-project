"""Robust extraction of a Decision from model output.

Handles code fences, <think> blocks, trailing prose, single quotes, trailing commas, a missing
`action` wrapper, `"action": "click"` with fields at the top level, and common field/kind
synonyms that small models drift into.
"""
from __future__ import annotations

import ast
import json
import re
from typing import Any

from voice_agent.brain.grounding import normalize_app_name
from voice_agent.models import Action, Decision


class ParseError(ValueError):
    """The model output could not be turned into one valid action."""


KIND_SYNONYMS: dict[str, str] = {
    # click family
    "left_click": "click", "leftclick": "click", "tap": "click", "click_element": "click",
    "press_button": "click", "select": "click", "mouse_click": "click",
    "doubleclick": "double_click", "dblclick": "double_click", "double": "double_click",
    "rightclick": "right_click", "context_click": "right_click", "secondary_click": "right_click",
    # keyboard
    "press": "key", "hotkey": "key", "keypress": "key", "key_press": "key", "keys": "key",
    "press_key": "key", "keyboard": "key", "key_combo": "key", "shortcut_key": "key",
    "type_text": "type", "input": "type", "write": "type", "enter_text": "type", "input_text": "type",
    "typing": "type",
    # pointer
    "hover": "move", "mouse_move": "move", "move_mouse": "move", "move_to": "move",
    "drag_and_drop": "drag", "draganddrop": "drag", "swipe": "drag",
    "scroll_down": "scroll", "scroll_up": "scroll",
    # apps / urls
    "open": "open_app", "launch": "open_app", "open_application": "open_app", "launch_app": "open_app",
    "start_app": "open_app", "switch_app": "open_app", "activate": "open_app",
    "navigate": "open_url", "goto": "open_url", "go_to": "open_url", "go_to_url": "open_url",
    "open_link": "open_url", "browse": "open_url", "visit": "open_url", "url": "open_url",
    "script": "applescript", "osascript": "applescript", "apple_script": "applescript",
    "run_shortcut": "shortcut", "shortcuts": "shortcut",
    "sleep": "wait", "pause": "wait", "delay": "wait",
    # speech / control
    "answer": "say", "respond": "say", "response": "say", "speak": "say", "tell": "say",
    "message": "say", "reply": "say", "talk": "say", "inform": "say",
    "question": "ask", "clarify": "ask", "ask_user": "ask", "ask_question": "ask",
    "finish": "done", "finished": "done", "complete": "done", "completed": "done", "end": "done",
    "stop": "done", "task_complete": "done", "terminate": "done", "success": "done",
    "skill": "run_skill", "runskill": "run_skill", "use_skill": "run_skill",
}

VALID_KINDS = frozenset({
    "click", "double_click", "right_click", "type", "key", "scroll", "drag", "move",
    "open_app", "open_url", "applescript", "shortcut", "wait", "say", "ask", "done", "run_skill",
})

_KIND_FIELDS = ("kind", "type", "action", "action_type", "name", "command", "tool", "op")
_ELEMENT_FIELDS = ("element", "element_id", "elementid", "id", "mark", "mark_id", "target", "index",
                   "element_index", "som", "som_id")
_POINT_FIELDS = ("coordinate", "coordinates", "point", "position", "coords", "xy", "location",
                 "start", "from", "start_coordinate")
_END_FIELDS = ("end", "to", "end_point", "end_coordinate", "coordinate2", "target_coordinate")
_TEXT_FIELDS = ("text", "value", "content", "message", "query", "app", "app_name", "application",
                "url", "link", "script", "skill", "skill_name", "summary", "question", "answer",
                "response", "string", "input", "name")
_KEY_FIELDS = ("keys", "key", "hotkey", "combo", "combination", "shortcut", "key_combo")
_AMOUNT_FIELDS = ("amount", "clicks", "delta", "scroll_amount", "ms", "milliseconds", "duration_ms")
_REASON_FIELDS = ("reason", "why", "explanation", "rationale", "description")
_THOUGHT_FIELDS = ("thought", "thoughts", "thinking", "reasoning", "analysis", "plan")

_URL_LIKE = re.compile(r"^(https?://|www\.)|^[\w-]+(\.[\w-]+)+(/\S*)?$", re.I)
_HAS_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:", re.I)
#: Names that look like "word.ext" but are apps or files, never web addresses.
_NOT_A_SITE = re.compile(
    r"\.(app|exe|txt|md|rtf|pdf|docx?|xlsx?|pptx?|pages|numbers|key|csv|json|ya?ml|py|js|ts|sh|"
    r"png|jpe?g|gif|heic|svg|mov|mp[34]|m4a|wav|zip|dmg|pkg)$", re.I)
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.S | re.I)
_FENCE = re.compile(r"```(?:json|JSON|javascript)?\s*(.*?)```", re.S)


# ---- JSON extraction ---------------------------------------------------
def _balanced_objects(text: str) -> list[str]:
    out: list[str] = []
    depth = 0
    start = -1
    in_str: str | None = None
    esc = False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in ('"', "'") and depth > 0:
            in_str = ch
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0:
                out.append(text[start:i + 1])
    if depth > 0 and start >= 0:  # truncated output: try closing it
        out.append(text[start:] + "}" * depth)
    return out


def _loads_lenient(s: str) -> Any:
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass
    fixed = re.sub(r",\s*([}\]])", r"\1", s)  # trailing commas
    try:
        return json.loads(fixed)
    except json.JSONDecodeError:
        pass
    py = re.sub(r"\btrue\b", "True", fixed)
    py = re.sub(r"\bfalse\b", "False", py)
    py = re.sub(r"\bnull\b", "None", py)
    try:
        return ast.literal_eval(py)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return None


def extract_json(text: str) -> dict:
    if not text or not text.strip():
        raise ParseError("empty reply")
    t = _THINK_BLOCK.sub("", text).strip()
    candidates: list[str] = []
    for m in _FENCE.finditer(t):
        candidates.append(m.group(1).strip())
    candidates.append(t)
    for c in candidates:
        val = _loads_lenient(c)
        if isinstance(val, dict):
            return val
        if isinstance(val, list) and val and isinstance(val[0], dict):
            return val[0]
        for obj in _balanced_objects(c):
            val = _loads_lenient(obj)
            if isinstance(val, dict):
                return val
    raise ParseError("no JSON object found in the reply")


# ---- field normalization -----------------------------------------------
def _first(d: dict, fields: tuple[str, ...]) -> Any:
    for f in fields:
        if f in d and d[f] not in (None, ""):
            return d[f]
    return None


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        m = re.search(r"-?\d+(?:\.\d+)?", v)
        return float(m.group(0)) if m else None
    return None


def _int(v: Any) -> int | None:
    n = _num(v)
    return int(round(n)) if n is not None else None


def _point(v: Any) -> tuple[float, float] | None:
    if isinstance(v, dict):
        x, y = _num(v.get("x")), _num(v.get("y"))
        return (x, y) if x is not None and y is not None else None
    if isinstance(v, str):
        nums = re.findall(r"-?\d+(?:\.\d+)?", v)
        v = [float(n) for n in nums]
    if isinstance(v, (list, tuple)):
        if len(v) == 4 and all(_num(a) is not None for a in v):  # bbox x1,y1,x2,y2 -> center
            x1, y1, x2, y2 = (_num(a) for a in v)
            return ((x1 + x2) / 2, (y1 + y2) / 2)  # type: ignore[operator]
        if len(v) >= 2:
            x, y = _num(v[0]), _num(v[1])
            return (x, y) if x is not None and y is not None else None
    return None


def parse_keys(v: Any) -> list[str] | None:
    if v is None:
        return None
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        if "+" in s and s != "+":
            parts = [p for p in s.split("+")]
            parts = [p if p else "+" for p in parts if p is not None]
        elif " " in s:
            parts = s.split()
        elif "-" in s and len(s) > 1 and not s.startswith("-"):
            parts = s.split("-")
        else:
            parts = [s]
    elif isinstance(v, (list, tuple)):
        parts = []
        for p in v:
            sub = parse_keys(p) if isinstance(p, str) and ("+" in p and p != "+") else [str(p)]
            parts.extend(sub or [])
    else:
        return None
    out = [p.strip().lower() for p in parts if p and p.strip()]
    return out or None


def _kind(raw: Any, d: dict) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ParseError("the action has no kind")
    k = raw.strip().lower().replace("-", "_").replace(" ", "_")
    if k in VALID_KINDS:
        kind = k
    elif k in KIND_SYNONYMS:
        kind = KIND_SYNONYMS[k]
    else:
        raise ParseError(f"unknown action kind {raw!r}")
    # A synonym like "open"/"launch" with a web address means open_url. An explicit open_app is
    # never rewritten (Qwen writes "Safari.app" all the time).
    if kind == "open_app" and k != "open_app":
        txt = _first(d, ("url", "link", "text", "app", "app_name", "application", "name", "value"))
        if isinstance(txt, str) and _looks_like_site(txt.strip()):
            kind = "open_url"
    if k in ("scroll_up", "scroll_down") and "direction" not in d:
        d["direction"] = k.split("_")[1]
    return kind


def _looks_like_site(t: str) -> bool:
    return bool(t) and " " not in t and bool(_URL_LIKE.search(t)) and not _NOT_A_SITE.search(t)


def _clean_target_text(kind: str, text: str) -> str:
    """open_app: tidy the app name; open_url: add https:// to a bare domain like "gmail.com"."""
    t = text.strip()
    if kind == "open_app":
        return normalize_app_name(t) or t
    if kind == "open_url" and not _HAS_SCHEME.match(t) and _looks_like_site(t):
        return "https://" + t
    return text


def _risk(raw: object) -> str:
    """Map the model's risk to none/low/high; free text like "High risk: sends email" counts."""
    r = str(raw or "none").strip().lower()
    if any(w in r for w in ("high", "critical", "severe", "danger")):
        return "high"
    if any(w in r for w in ("low", "medium", "moderate")):
        return "low"
    return "none"


def normalize_action(d: dict) -> Action:
    d = dict(d)
    kind = _kind(_first(d, _KIND_FIELDS), d)
    a: dict[str, Any] = {"kind": kind}

    el = _first(d, _ELEMENT_FIELDS)
    if isinstance(el, dict):
        el = _first(el, ("id", "element", "index"))
    if el is not None and not (isinstance(el, str) and kind == "type" and not re.search(r"\d", el)):
        el_i = _int(el)
        if el_i is not None:
            a["element"] = el_i

    x, y = _num(d.get("x")), _num(d.get("y"))
    if x is None or y is None:
        pt = _point(_first(d, _POINT_FIELDS))
        if pt:
            x, y = pt
    if x is not None and y is not None:
        a["x"], a["y"] = x, y
    x2, y2 = _num(d.get("x2")), _num(d.get("y2"))
    if x2 is None or y2 is None:
        pt2 = _point(_first(d, _END_FIELDS))
        if pt2:
            x2, y2 = pt2
    if x2 is not None and y2 is not None:
        a["x2"], a["y2"] = x2, y2

    text_fields = _TEXT_FIELDS
    if kind in ("say", "ask", "done"):
        text_fields = ("text", "message", "content", "answer", "response", "question", "summary", "value",
                       "reply", "speech")
    text = _first(d, tuple(f for f in text_fields if f not in _KIND_FIELDS or f == "name"))
    if text is not None and not isinstance(text, (dict, list)):
        a["text"] = _clean_target_text(kind, str(text))

    keys = parse_keys(_first(d, _KEY_FIELDS))
    if kind == "key" and not keys and a.get("text"):
        keys = parse_keys(a["text"])
    if keys:
        a["keys"] = keys

    amount = _int(_first(d, _AMOUNT_FIELDS))
    if amount is None and kind == "wait":
        secs = _num(_first(d, ("seconds", "secs", "duration", "time")))
        if secs is not None:
            amount = int(secs * 1000)
    if kind == "scroll":
        direction = str(d.get("direction") or "").lower()
        if amount is None:
            amount = 5 if direction else None
        if amount is not None and direction in ("up", "left"):
            amount = -abs(amount)
        elif amount is not None and direction in ("down", "right"):
            amount = abs(amount)
    if amount is not None:
        a["amount"] = amount

    reason = _first(d, _REASON_FIELDS)
    if isinstance(reason, str):
        a["reason"] = reason.strip()
    a["risk"] = _risk(d.get("risk"))

    _require(a)
    try:
        return Action.model_validate(a)
    except Exception as e:  # pydantic ValidationError
        raise ParseError(f"invalid action: {e}") from e


def _require(a: dict) -> None:
    k = a["kind"]
    if k in ("type", "say", "ask", "open_app", "open_url", "applescript", "shortcut", "run_skill") \
            and not (a.get("text") or "").strip():
        if not (k == "type" and a.get("text") == " "):
            raise ParseError(f"a {k} action needs a non-empty 'text'")
    if k == "key" and not a.get("keys"):
        raise ParseError("a key action needs 'keys', e.g. [\"cmd\", \"c\"]")
    if k == "drag" and ("x2" not in a or "y2" not in a):
        raise ParseError("a drag action needs an end point 'x2' and 'y2'")


def parse_decision(text: str) -> Decision:
    obj = extract_json(text)
    thought = _first(obj, _THOUGHT_FIELDS)
    thought = thought if isinstance(thought, str) else ""
    act: Any = obj.get("action")
    if act is None and isinstance(obj.get("actions"), list) and obj["actions"]:
        act = obj["actions"][0]
    if isinstance(act, list) and act:
        act = act[0]
    if isinstance(act, dict):
        action_dict = act
        # fields the model put at the top level next to a nested action
        for k, v in obj.items():
            if k not in ("action", "actions", *_THOUGHT_FIELDS) and k not in action_dict:
                action_dict = {**action_dict, k: v}
    elif isinstance(act, str):
        action_dict = {k: v for k, v in obj.items() if k not in _THOUGHT_FIELDS}
        action_dict["kind"] = act
        action_dict.pop("action", None)
    elif act is None and _first(obj, ("kind", "type", "action_type")) is not None:
        action_dict = {k: v for k, v in obj.items() if k not in _THOUGHT_FIELDS}
    else:
        raise ParseError("the reply has no 'action'")
    return Decision(thought=thought.strip(), action=normalize_action(action_dict))
