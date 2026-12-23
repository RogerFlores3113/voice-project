"""SafetyGate: rule-based risk for each action, max'd with the model's own risk (DESIGN 3.5, D1).

The gate does not care *why* the model wants to act. A risky action needs the user's yes no
matter what the screen (or a skill, or the model) says. Risk is decided mainly by *context*:

* comms apps (mail, chat, webmail/chat browser windows): Enter and send chords confirm, and so
  do clicks on targets with no readable label;
* terminals: Enter (and ctrl+m / ctrl+j / ctrl+o), pasting and multi-line typing confirm;
* other power apps (script hosts, IDEs, system tools): opening them, Enter, run shortcuts and
  multi-line typing confirm, and unlabeled clicks confirm;
* everywhere: clicks on risky labels, destructive key chords, drags onto the Trash, secrets in
  typed text, AppleScript, Shortcuts, and URLs that carry data or leave the public web.

Keys are read with ``actions.keys.canonical_keys``, the same function the executor uses, and
matched as *subsets* (cmd+shift+fn+enter still contains enter). Unknown key names are blocked.
Pointer actions inside ``obs.excluded_rects`` (the agent's own overlay) are blocked.

``Verdict.prompt`` is a short spoken question about the outcome ("Send this message in
Slack?"), never key chords or code; ``Verdict.detail`` carries the technical detail for the
overlay. The gate is pure and fast: no I/O.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, replace

from voice_agent.actions.keys import UnknownKey, canonical_keys
from voice_agent.config import SafetyConfig
from voice_agent.models import (
    POINTER_KINDS,
    TERMINAL_KINDS,
    Action,
    Observation,
    Risk,
    UIElement,
    Verdict,
    max_risk,
)
from voice_agent.safety import patterns as P
from voice_agent.safety.labels import (
    display_label,
    has_word,
    is_text_entry,
    is_trash_label,
    normalize,
    risky_label,
    secret_kind,
    shorten,
)
from voice_agent.safety.scripts import check_applescript, script_detail
from voice_agent.safety.urls import check_url, typed_urls

__all__ = ["Context", "SafetyGate", "normalize", "risky_label", "secret_kind"]

Point = tuple[int, int]
_CLICK_KINDS = frozenset({"click", "double_click", "right_click"})
_VERBS = {"click": "Click", "double_click": "Double-click", "right_click": "Right-click",
          "drag": "Drag", "move": "Move to"}
#: The model's own "high" is ignored for these: they change nothing.
_IGNORE_MODEL_RISK = frozenset({"scroll", "move", "wait"})
_MODIFIERS = frozenset({"ctrl", "cmd", "alt", "shift", "fn"})
#: Screen points from an edge where the Dock (and its Trash) can sit.
DOCK_BAND = 80
TYPED_DETAIL_CHARS = 120


@dataclass(frozen=True)
class Context:
    """What kind of place the action happens in (the context tiers of D1)."""

    app: str
    comms: bool = False
    email: bool = False
    terminal: bool = False
    power: bool = False
    file_manager: bool = False
    row_delete: bool = False      # Backspace on a selected row deletes it (Notes, Photos...)
    overlay_tab: bool = False     # a browser tab showing the assistant's own overlay
    focused: UIElement | None = None
    has_elements: bool = False
    screen_size: Point = (1440, 900)

    @property
    def in_app(self) -> str:
        return f" in {self.app}" if self.app else ""

    @property
    def unknown(self) -> bool:
        """The app in front is not known (e.g. our own window was frontmost with no target)."""
        return not self.app

    @property
    def search_focused(self) -> bool:
        f = self.focused
        return f is not None and ("search" in normalize(f.role) or "search" in normalize(f.label))

    @property
    def editing_text(self) -> bool:
        return self.focused is not None and is_text_entry(self.focused.role)


@dataclass(frozen=True)
class _Rule:
    """Result of one rule: its risk, the spoken question when high, and any block reasons."""

    risk: Risk = "low"
    reason: str = ""
    spoken: str = ""
    detail: str = ""
    blocks: tuple[str, ...] = ()


_LOW = _Rule()


def _high(reason: str, spoken: str, detail: str = "") -> _Rule:
    return _Rule("high", reason, spoken, detail)


def _block(*reasons: str) -> _Rule:
    return _Rule("high", blocks=tuple(reasons))


def _app_name(name: str | None) -> str:
    """"/Applications/Mail.app" or '"mail.app"' -> "Mail"-style display name (same cleaning as
    ``brain.grounding.normalize_app_name``; comparisons then go through ``normalize``, which
    casefolds)."""
    n = (name or "").strip().strip("\"'").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    if n.lower().endswith((".app", ".exe")):
        n = n[:-4]
    return " ".join(n.split())


def _matches_app(app_n: str, names: frozenset[str]) -> bool:
    """Whole name, "microsoft <name>", or a prefix followed by a space ("pycharm ce")."""
    app_n = app_n.removeprefix("microsoft ")
    return app_n in names or any(app_n.startswith(n + " ") for n in names)


def _title_has(title_n: str, words: frozenset[str]) -> bool:
    return any(has_word(title_n, w) for w in words)


def _in_rect(point: Point, rect: tuple[int, int, int, int]) -> bool:
    x, y, w, h = rect
    return x <= point[0] <= x + w and y <= point[1] <= y + h


def _near_edge(point: Point, size: Point) -> bool:
    x, y = point
    w, h = size
    return x <= DOCK_BAND or y >= h - DOCK_BAND or x >= w - DOCK_BAND


def _contains_any(keys: set[str], combos: tuple[frozenset[str], ...]) -> bool:
    return any(c <= keys for c in combos)


def _rank(rule: _Rule | None) -> int:
    """0 allow, 1 confirm, 2 block."""
    if rule is None:
        return 0
    if rule.blocks:
        return 2
    return 1 if rule.risk == "high" else 0


def _stricter(a: _Rule | None, b: _Rule | None) -> _Rule | None:
    return b if _rank(b) > _rank(a) else a


def _typed_excerpt(text: str) -> str:
    one_line = P.LINE_BREAKS.sub(" ⏎ ", text)
    return f"text ({len(text)} characters): {shorten(one_line, TYPED_DETAIL_CHARS)}"


class SafetyGate:
    def __init__(self, cfg: SafetyConfig | None = None, platform: str | None = None) -> None:
        self.cfg = cfg or SafetyConfig()
        self.platform = platform or sys.platform
        self._comms = P.COMMS_APPS | {normalize(a) for a in self.cfg.extra_comms_apps}

    # ---- context ------------------------------------------------------------------
    def context(self, obs: Observation) -> Context:
        app = _app_name(obs.frontmost_app)
        app_n, title_n = normalize(app), normalize(obs.window_title)
        comms_title = _title_has(title_n, P.COMMS_TITLE_WORDS)
        comms = _matches_app(app_n, self._comms) or comms_title
        email = _matches_app(app_n, P.EMAIL_APPS) or (comms_title and _title_has(title_n, P.EMAIL_TITLE_WORDS))
        editor = _matches_app(app_n, P.POWER_APPS)
        terminal = (_matches_app(app_n, P.TERMINAL_APPS) or _title_has(title_n, P.TERMINAL_TITLE_WORDS)
                    or (editor and _title_has(title_n, P.EDITOR_SHELL_TITLE_WORDS)))
        power = terminal or editor or _title_has(title_n, P.POWER_TITLE_WORDS)
        return Context(
            app=app, comms=comms, email=email, terminal=terminal, power=power,
            file_manager=_matches_app(app_n, P.FILE_MANAGERS),
            row_delete=_matches_app(app_n, P.ROW_DELETE_APPS),
            overlay_tab=_matches_app(app_n, P.BROWSERS) and title_n in P.OVERLAY_TITLES,
            focused=next((e for e in obs.elements if e.focused), None),
            has_elements=bool(obs.elements), screen_size=tuple(obs.screen_size),
        )

    @staticmethod
    def target_element(action: Action, obs: Observation, point: Point | None) -> UIElement | None:
        if action.element is not None:
            el = obs.element(action.element)
            if el is not None:
                return el
        if point is not None:
            return obs.element_at(*point)
        return None

    # ---- main entry ---------------------------------------------------------------
    def check(self, action: Action, obs: Observation, point: Point | None = None,
              point2: Point | None = None, typed_so_far: str = "") -> Verdict:
        """Judge one action against the observation it was chosen on.

        ``typed_so_far``: text the agent already typed into the same field during this turn
        (since the last focus change, click, Enter or other key). For a ``type`` action it is put
        in front of the new text for the URL, scheme and secret rules, so a URL typed in pieces
        ("javascript", ":alert(1)") is judged whole (R3, security N1). The gate stays pure: the
        agent keeps the buffer."""
        if action.kind in TERMINAL_KINDS:
            return Verdict(decision="allow", risk="none")
        ctx = self.context(obs)
        detail = self._detail(action, obs, ctx, point, point2)
        rule = self._rule(action, obs, ctx, point, point2, typed_so_far)
        if rule.blocks:
            return Verdict(decision="block", risk="high", reasons=list(rule.blocks), detail=detail)
        model: Risk = "none" if action.kind in _IGNORE_MODEL_RISK else action.risk
        risk = max_risk(rule.risk, model)
        if risk != "high":
            return Verdict(decision="allow", risk=risk, detail=detail)
        if rule.risk != "high":
            why = f" ({shorten(action.reason, 60)})" if action.reason else ""
            rule = _high(f"model rated this high risk{why}", self._generic_question(action, obs, ctx, point))
        full_detail = detail + (f"\n{rule.detail}" if rule.detail else "")
        return Verdict(decision="confirm", risk="high", reasons=[rule.reason], prompt=rule.spoken,
                       detail=full_detail)

    def _rule(self, action: Action, obs: Observation, ctx: Context, point: Point | None,
              point2: Point | None, typed_so_far: str = "") -> _Rule:
        kind = action.kind
        aims = kind in POINTER_KINDS or (kind == "type" and point is not None)
        if aims and self._hits_excluded(action, obs, point, point2):
            return _block("that spot is the assistant's own window; act on the app behind it")
        if ctx.overlay_tab and (kind in POINTER_KINDS or kind in ("key", "type")):
            return _block("the window in front is the assistant's own overlay; act on the app behind it")
        if kind in _CLICK_KINDS:
            return self._click(action, obs, ctx, point)
        if kind == "drag":
            return self._drag(action, obs, ctx, point, point2)
        if kind == "type":
            return self._type(action, obs, ctx, point, typed_so_far)
        handler = {
            "key": self._key, "type": self._type, "applescript": self._applescript,
            "shortcut": self._shortcut, "open_url": self._open_url, "open_app": self._open_app,
        }.get(kind)
        if handler is None:  # scroll, move, wait, run_skill
            return _Rule("none")
        return handler(action, obs, ctx, point)

    # ---- pointer ------------------------------------------------------------------
    @staticmethod
    def _hits_excluded(action: Action, obs: Observation, point: Point | None,
                       point2: Point | None) -> bool:
        rects = getattr(obs, "excluded_rects", None) or []
        if not rects:
            return False
        points = [p for p in (point, point2) if p is not None]
        if not points and action.element is not None and obs.element(action.element) is not None:
            points.append(obs.element(action.element).center)
        return any(_in_rect(p, r) for p in points for r in rects)

    def _risky(self, el: UIElement | None) -> str | None:
        return risky_label(el.label, el.role, self.cfg.extra_risky_labels) if el is not None else None

    def _click(self, action: Action, obs: Observation, ctx: Context, point: Point | None) -> _Rule:
        verb = _VERBS[action.kind]
        el = self.target_element(action, obs, point)
        term = self._risky(el)
        if term:
            return _high(f"target label {el.label!r} matches risky term {term!r}",
                         f"{verb} {display_label(el.label)}{ctx.in_app}?")
        if el is not None and self._dialog_warns(obs, el):
            return _high(f"{el.label!r} confirms a dialog that warns about deleting or paying",
                         f"{verb} {display_label(el.label)}{ctx.in_app}? The window warns about it.")
        runs = self._runs_code(el, verb, ctx) if ctx.power else None
        if runs is not None:
            return runs
        if ctx.file_manager and action.kind == "double_click" and self._opens_executable(el):
            return _high(f"opening {el.label!r} runs a program or script",
                         f"Open {display_label(el.label)}? It runs a program.")
        if (ctx.comms or ctx.power) and self._unlabeled(el):
            return _high("the target has no readable label in a messaging or power app",
                         f"{verb} an unlabeled button{ctx.in_app}?")
        return _LOW

    @staticmethod
    def _runs_code(el: UIElement | None, verb: str, ctx: Context) -> _Rule | None:
        """Clicking a Run/Play control in a power app, or Paste in a terminal (D9)."""
        if el is None or is_text_entry(el.role):
            return None
        label = display_label(el.label) or "Run"
        norm = normalize(el.label)
        words = norm.split()
        if any(g in (el.label or "") for g in P.RUN_GLYPHS) or norm in P.RUN_LABEL_PHRASES or \
                (words and words[0] in P.RUN_LABEL_WORDS and len(words) <= 4) or \
                (len(words) <= P.RUN_LABEL_MAX_WORDS and P.RUN_ANYWHERE_WORDS & set(words)):
            return _high(f"{el.label!r} runs code in a power app", f"{verb} {label}{ctx.in_app}? It runs code.")
        if ctx.terminal and words and words[0] in P.PASTE_LABEL_WORDS:
            return _high(f"{el.label!r} pastes into a terminal, which can run commands",
                         f"Paste into {ctx.app or 'the terminal'}? It could run commands.")
        return None

    @staticmethod
    def _opens_executable(el: UIElement | None) -> bool:
        if el is None:
            return False
        name = (el.label or "").strip().lower()
        if name.endswith(P.EXECUTABLE_SUFFIXES):
            return True
        n = normalize(name)
        return bool(n) and (_matches_app(n, P.TERMINAL_APPS) or n in P.POWER_APPS)

    @staticmethod
    def _unlabeled(el: UIElement | None) -> bool:
        return el is None or (not normalize(el.label) and not is_text_entry(el.role))

    @staticmethod
    def _dialog_warns(obs: Observation, el: UIElement) -> bool:
        if normalize(el.label) not in P.DIALOG_AFFIRMATIVES:
            return False
        return any(normalize(e.role) in P.STATIC_TEXT_ROLES and P.DIALOG_DANGER.search(normalize(e.label))
                   for e in obs.elements if e is not el)

    def _drag(self, action: Action, obs: Observation, ctx: Context, point: Point | None,
              point2: Point | None) -> _Rule:
        start = self.target_element(action, obs, point)
        if self._risky(start):
            return _high(f"drags {start.label!r}, a risky control",
                         f"Drag {display_label(start.label)}{ctx.in_app}?")
        if point2 is None:
            return _high("the drop point is unknown", f"Drag this{ctx.in_app}?")
        drop = obs.element_at(*point2)
        if drop is not None:
            if is_trash_label(drop.label):
                return _high(f"drops onto {drop.label!r}, which deletes",
                             f"Move this to {display_label(drop.label)}?")
            if self._risky(drop):
                return _high(f"drops onto {drop.label!r}, a risky target",
                             f"Drag onto {display_label(drop.label)}{ctx.in_app}?")
            return _LOW
        if _near_edge(point2, ctx.screen_size):
            return _high("drops at the screen edge, where the Dock and its Trash are",
                         "Drag this to the Dock? It might be the Trash.")
        return _LOW

    # ---- keyboard -----------------------------------------------------------------
    def _key(self, action: Action, obs: Observation, ctx: Context, point: Point | None) -> _Rule:
        try:
            names = canonical_keys(action.keys, self.platform)
        except UnknownKey as e:
            return _block(f"{e}; use standard key names such as cmd, shift, enter, a")
        rule = self._chord(set(names), ctx)
        if "enter" in names:
            # Enter opens whatever the focused field holds now (an address bar, however the
            # text got there: typed out of order, pasted, autocompleted). Judge it like open_url.
            f = ctx.focused
            value = "" if f is None or f.secure else (f.value or "")
            if value:
                rule = _stricter(rule, self._typed_url(value)) or rule
        return rule

    def _chord(self, keys: set[str], ctx: Context) -> _Rule:
        """Risk of pressing this canonical chord in this context."""
        mods = keys & _MODIFIERS
        enterish = "enter" in keys or _contains_any(keys, P.TERMINAL_ENTER_COMBOS[:2])
        if not mods and keys <= {"enter", "space"} and self._risky(ctx.focused):
            return _high(f"Enter/Space presses the focused {ctx.focused.label!r} button",
                         f"Press {display_label(ctx.focused.label)}{ctx.in_app}?")
        if ctx.unknown and (enterish or _contains_any(keys, P.TERMINAL_ENTER_COMBOS + P.RUN_COMBOS
                                                      + P.PASTE_COMBOS)):
            return _high("the app in front is unknown, so Enter or a run/paste key could do anything",
                         "Press this key? I can't tell which app is in front.")
        if ctx.terminal:
            if enterish or _contains_any(keys, P.TERMINAL_ENTER_COMBOS):
                return _high("Enter in a terminal runs a command", f"Run this command{ctx.in_app}?")
            if _contains_any(keys, P.PASTE_COMBOS):
                return _high("pasting into a terminal can run commands",
                             f"Paste into {ctx.app or 'the terminal'}? It could run commands.")
        elif ctx.power and (enterish or _contains_any(keys, P.RUN_COMBOS)) and \
                not (ctx.search_focused and not mods):
            return _high("Enter or a run shortcut in a power app can run code", f"Run this{ctx.in_app}?")
        if ctx.comms and self._sends(keys, mods, enterish, ctx):
            what = "email" if ctx.email else "message"
            return _high("this key usually sends in a messaging app", f"Send this {what}{ctx.in_app}?")
        if self._destructive(keys, ctx):
            return _high("this key chord deletes things", f"Delete the selected items{ctx.in_app}?")
        return _LOW

    @staticmethod
    def _sends(keys: set[str], mods: set[str], enterish: bool, ctx: Context) -> bool:
        if _contains_any(keys, P.SEND_COMBOS):
            return True
        if not enterish or mods == {"shift"}:  # shift+Enter is a new line in chat apps
            return False
        if mods:
            return True
        if ctx.search_focused:
            return False
        # Plain Enter in a mail client's body or header field only adds a line or moves on.
        return not (ctx.email and ctx.editing_text)

    @staticmethod
    def _destructive(keys: set[str], ctx: Context) -> bool:
        if ctx.editing_text:  # deleting text in a field, not files or messages
            return False
        if {"shift", "delete"} <= keys:
            return True
        if ctx.email and _contains_any(keys, P.WEBMAIL_DELETE_KEYS) and len(keys) <= 2:
            return True  # Gmail's "#" deletes the selected conversation
        if ctx.file_manager and _contains_any(keys, P.FILE_MANAGER_DELETE_COMBOS):
            return True  # Explorer's ctrl+D sends the selection to the Recycle Bin
        if not keys & {"backspace", "delete"}:
            return False
        if keys <= {"backspace", "delete"}:  # bare key: deletes a selected row in some apps
            on_row = ctx.focused is not None and normalize(ctx.focused.role) in P.ROW_ROLES
            return on_row and (ctx.comms or ctx.row_delete)
        return "cmd" in keys or ("ctrl" in keys and ctx.file_manager)

    # ---- typing -------------------------------------------------------------------
    def _type(self, action: Action, obs: Observation, ctx: Context, point: Point | None,
              typed_so_far: str = "") -> _Rule:
        text = action.text or ""
        el = self.target_element(action, obs, point)
        for cand in (el, ctx.focused):
            if cand is not None and (cand.secure or "secure" in normalize(cand.role)
                                     or P.PASSWORD_WORDS.search(cand.label or "")):
                return _block(f"typing into a password field ({cand.label or cand.role!s}) is never allowed")
        into = f" into {display_label(el.label)}" if el is not None and el.label else ""
        secret = secret_kind(text)
        if not secret and typed_so_far and not secret_kind(typed_so_far):
            secret = secret_kind(typed_so_far + text)  # a secret typed in pieces
        if secret:
            return _high(f"typed text looks like {secret}", f"Type what looks like {secret}{into}{ctx.in_app}?")
        url_rule = self._typed_url(text)
        # The same field's earlier text this turn, and its current value as the app reports it:
        # a URL typed in pieces is judged whole. A prefix only counts when it makes things
        # stricter than the prefix alone (which was judged, or was already there, before).
        field = el if el is not None and point is not None else (ctx.focused or el)
        value = "" if field is None or field.secure else (field.value or "")
        for prefix in dict.fromkeys(p for p in (typed_so_far, value) if p):
            url_rule = _stricter(url_rule, self._prefixed_url(prefix, text))
        if url_rule is not None:
            return url_rule
        if P.LINE_BREAKS.search(text):
            # The executor types into the real keyboard focus, so judge Enter there first.
            return self._typed_enter(replace(ctx, focused=ctx.focused or el), text)
        return _LOW

    def _prefixed_url(self, prefix: str, text: str) -> _Rule | None:
        """The URL rule for ``prefix + text`` when it is stricter than for ``prefix`` alone."""
        whole = self._typed_url(prefix + text)
        if whole is None or _rank(whole) <= _rank(self._typed_url(prefix)):
            return None
        return whole

    def _typed_url(self, text: str) -> _Rule | None:
        """Typed URLs are judged like open_url, as if Enter follows (D8): typing into an
        address bar is opening the address. The question says "type a link" (R3 UX)."""
        for url in typed_urls(text):
            res = check_url(url, self.cfg.allow_open_url)
            if res.decision == "block":
                return _block(f"the typed text is an address that is never opened ({res.reason})")
            if res.decision == "confirm":
                return _high(f"the typed text is an address: {res.reason}", res.typed_spoken())
        return None

    def _typed_enter(self, ctx: Context, text: str) -> _Rule:
        """Typed text with a line break is gated as typing followed by Enter (D1)."""
        enter = self._chord({"enter"}, ctx)
        if enter.risk != "high":
            return _LOW
        if ctx.terminal:
            spoken = f"Run this command{ctx.in_app}?"
        elif ctx.unknown:
            spoken = "Type this and press Return? I can't tell which app is in front."
        elif ctx.power:
            spoken = f"Type and run this{ctx.in_app}?"
        elif ctx.comms:
            spoken = f"Type and send this {'email' if ctx.email else 'message'}{ctx.in_app}?"
        else:
            spoken = enter.spoken
        return _high(f"the typed text has a line break, which presses Enter: {enter.reason}", spoken)

    # ---- scripts, urls, apps ------------------------------------------------------
    def _applescript(self, action: Action, obs: Observation, ctx: Context, point: Point | None) -> _Rule:
        script = action.text or ""
        check = check_applescript(script)
        blocks = list(check.blocked)
        if not self.cfg.allow_applescript:
            blocks.insert(0, "AppleScript is turned off in settings")
        if blocks:
            return _block(*blocks)
        return _high("AppleScript can do anything", check.spoken(), script_detail(script))

    def _shortcut(self, action: Action, obs: Observation, ctx: Context, point: Point | None) -> _Rule:
        name = display_label(action.text, 60) or "a"
        return _high("Shortcuts can do anything", f"Run your {name} shortcut?")

    def _open_url(self, action: Action, obs: Observation, ctx: Context, point: Point | None) -> _Rule:
        res = check_url(action.text or "", self.cfg.allow_open_url)
        if res.decision == "block":
            return _block(res.reason)
        if res.decision == "confirm":
            return _high(res.reason, res.spoken)
        return _LOW

    def _open_app(self, action: Action, obs: Observation, ctx: Context, point: Point | None) -> _Rule:
        name = _app_name(action.text)
        n = normalize(name)
        if _matches_app(n, P.TERMINAL_APPS) or _matches_app(n, P.POWER_APPS):
            return _high(f"{name} can run commands or change system settings",
                         f"Open {display_label(name)}?")
        return _LOW

    # ---- wording ------------------------------------------------------------------
    def _generic_question(self, action: Action, obs: Observation, ctx: Context,
                          point: Point | None) -> str:
        """Spoken question when only the model's own risk asks for a confirmation."""
        kind = action.kind
        if kind in _VERBS:
            el = self.target_element(action, obs, point)
            label = display_label(el.label) if el is not None else ""
            return f"{_VERBS[kind]} {label or 'that spot'}{ctx.in_app}?"
        if kind == "type":
            text = action.text or ""
            short = display_label(text, 30)
            if text and short == " ".join(text.split()) and not secret_kind(text):
                return f"Type “{short}”{ctx.in_app}?"
            return f"Type this text{ctx.in_app}?"
        if kind == "key":
            return f"Press this shortcut{ctx.in_app}?"
        if kind == "open_app":
            return f"Open {display_label(_app_name(action.text)) or 'that app'}?"
        return f"Do this step{ctx.in_app}?"

    def _detail(self, action: Action, obs: Observation, ctx: Context, point: Point | None,
                point2: Point | None) -> str:
        """Technical one-liner for the overlay (not spoken)."""
        kind = action.kind
        where = f" in {ctx.app}" if ctx.app else ""
        if kind in POINTER_KINDS:
            el = self.target_element(action, obs, point)
            target = f" {el.role or 'element'} {el.label!r}" if el is not None else ""
            ids = f" element {action.element}" if action.element is not None else ""
            pts = f" at {point}" if point else ""
            pts += f" to {point2}" if point2 else ""
            return f"{kind}{ids}{target}{pts}{where}"
        if kind == "key":
            try:
                pressed = "+".join(canonical_keys(action.keys, self.platform))
            except UnknownKey:
                pressed = "?"
            return f"keys {'+'.join(action.keys or [])} (presses {pressed}){where}"
        if kind == "type":
            if secret_kind(action.text):
                return f"type {len(action.text or '')} characters (hidden: looks like a secret){where}"
            return f"type {_typed_excerpt(action.text or '')}{where}"
        if kind == "applescript":
            return "applescript"
        if kind == "open_url":
            return f"open url {action.text or ''}"
        return action.summary() + where
