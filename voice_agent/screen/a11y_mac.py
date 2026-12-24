"""macOS accessibility (AX) snapshot via pyobjc (ApplicationServices / HIServices).

Layout:
* Pure helpers (`friendly_role`, `choose_label`, `should_keep`, `collect`) operate on plain
  dicts of AX attributes so they can be unit-tested without a Mac.
* `MacAccessibility` does the real AX calls: frontmost app through the system-wide
  element's AXFocusedApplication (live even without a running NSRunLoop, unlike
  NSWorkspace.frontmostApplication, which is the fallback), focused window
  (AXFocusedWindow -> AXMainWindow -> first AXWindows), then a breadth-first walk over
  AXChildren with a depth limit, a node cap, a per-message timeout (0.5 s, so a hung app
  cannot freeze us) and an overall wall-clock budget (1.5 s) that is checked between nodes
  *and* between the per-attribute fallback reads.

Behaviour worth knowing:
* Our own process (the overlay window) is never observed: when it is frontmost, the app the
  user was in before (``macos.TRACKER``) is read instead.
* Tables, outlines and lists are walked through AXVisibleRows / AXVisibleChildren, so a
  3000-row message list costs a screenful of rows, not the whole budget.
* Chromium/Electron apps (Chrome, Slack, VS Code...) only expose their web content after
  AXManualAccessibility (Electron and Chromium) / AXEnhancedUserInterface (Chromium browsers
  only: it changes how a Cocoa app animates) is set on the app element. This happens once per
  pid, only for Chromium/Electron apps (bundle id or Electron framework) whose tree came back
  shallow, or for any app showing an empty AXWebArea; then the tree is re-read
  (``enable_web_accessibility``, default on). The pids changed are remembered and
  ``restore_web_accessibility()`` turns the switches off again at shutdown. These are the only
  writes to other apps.
"""
from __future__ import annotations

import logging
import os
import re
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from voice_agent.models import UIElement
from voice_agent.screen import macos

log = logging.getLogger("voice_agent.screen")

PERMISSION_HINT = (
    "Accessibility permission not granted: System Settings > Privacy & Security > "
    "Accessibility, enable the app that launched voice-agent (Terminal, iTerm2, VS Code...; "
    "permissions attach to the launching app), then restart voice-agent"
)

ROLE_MAP: dict[str, str] = {
    "AXButton": "button",
    "AXTextField": "text field",
    "AXTextArea": "text area",
    "AXSecureTextField": "secure text field",
    "AXCheckBox": "checkbox",
    "AXRadioButton": "radio button",
    "AXPopUpButton": "pop-up button",
    "AXComboBox": "combo box",
    "AXMenuItem": "menu item",
    "AXMenuButton": "menu button",
    "AXMenuBarItem": "menu bar item",
    "AXLink": "link",
    "AXSlider": "slider",
    "AXIncrementor": "stepper",
    "AXDisclosureTriangle": "disclosure triangle",
    "AXColorWell": "color well",
    "AXDockItem": "dock item",
    "AXCell": "cell",
    "AXRow": "row",
    "AXStaticText": "text",
    "AXHeading": "heading",
}

SUBROLE_MAP: dict[str, str] = {
    "AXSearchField": "search field",
    "AXSecureTextField": "secure text field",
    "AXTabButton": "tab",
    "AXSwitch": "switch",
    "AXToggle": "toggle",
    "AXCloseButton": "close button",
    "AXMinimizeButton": "minimize button",
    "AXZoomButton": "zoom button",
    "AXFullScreenButton": "full screen button",
    "AXSortButton": "sort button",
}

TEXT_ROLES = {"text", "heading"}
CONTENT_ROLES = {"cell", "row"}
TEXT_ENTRY_ROLES = {"text field", "text area", "search field", "combo box"}
CHECKABLE_ROLES = {"checkbox", "radio button", "switch", "toggle", "tab"}
#: Subtrees never walked by the window walk (the app's menu bar titles are added separately by
#: ``_menu_bar_items``; closed menus are not in the tree anyway).
SKIP_SUBTREE_ROLES = {"AXMenuBar"}
#: Containers that clip their children (scrolled-out content is not visible).
CLIPPING_ROLES = {"AXScrollArea", "AXWindow", "AXSheet", "AXDrawer"}

MAX_LABEL = 80
#: Menu bar titles read per observation at most, and the time they may take.
MAX_MENU_BAR_ITEMS = 16
MENU_BAR_BUDGET_S = 0.3
MAX_STATIC_TEXT = 100
#: Children enqueued per node at most. Long lists are read through their visible rows first
#: (``LIST_VISIBLE_ATTR``); this cap only bounds lists that cannot report them.
MAX_CHILDREN_PER_NODE = 200
#: Container role -> attribute listing only the rows/children currently on screen.
LIST_VISIBLE_ATTR: dict[str, str] = {
    "AXTable": "AXVisibleRows",
    "AXOutline": "AXVisibleRows",
    "AXList": "AXVisibleChildren",
    "AXBrowser": "AXVisibleColumns",
}

ATTRS: tuple[str, ...] = (
    "AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXValue", "AXPlaceholderValue",
    "AXHelp", "AXEnabled", "AXFocused", "AXPosition", "AXSize", "AXChildren", "AXHidden",
)

Rect = tuple[float, float, float, float]  # x, y, w, h


# ---- pure helpers -----------------------------------------------------------------------

def friendly_role(ax_role: str | None, subrole: str | None = None, parent_role: str | None = None) -> str | None:
    """Map an AX role (+ subrole, parent role) to a short lowercase role, or None if uninteresting."""
    if not ax_role:
        return None
    base = ROLE_MAP.get(ax_role)
    if base is None:
        return None
    if subrole and subrole in SUBROLE_MAP:
        return SUBROLE_MAP[subrole]
    if ax_role == "AXRadioButton" and parent_role == "AXTabGroup":
        return "tab"
    return base


def is_secure(ax_role: str | None, subrole: str | None) -> bool:
    return ax_role == "AXSecureTextField" or subrole == "AXSecureTextField"


def _clean(s: Any, limit: int = MAX_LABEL) -> str:
    if s is None or isinstance(s, bool):
        return ""
    if not isinstance(s, str):
        return ""
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s


def choose_label(attrs: dict[str, Any], role: str | None) -> str:
    """Accessible name plus a short value summary.

    Name: AXTitle, AXDescription, AXPlaceholderValue, AXHelp (first non-empty).
    Value: text for text entries / static text; checked state for checkables.
    A secure field never exposes its value."""
    ax_role, subrole = attrs.get("AXRole"), attrs.get("AXSubrole")
    name = ""
    for key in ("AXTitle", "AXDescription", "AXPlaceholderValue", "AXHelp"):
        name = _clean(attrs.get(key))
        if name:
            break
    if is_secure(ax_role, subrole):
        return name
    raw_value = attrs.get("AXValue")
    if role in CHECKABLE_ROLES and isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
        state = "checked" if raw_value else "unchecked"
        if role == "tab":
            state = "selected" if raw_value else ""
        return f"{name} ({state})".strip() if state else name
    value = _clean(raw_value, MAX_STATIC_TEXT if role in TEXT_ROLES else MAX_LABEL)
    if role in TEXT_ROLES:
        return value or name
    if role in TEXT_ENTRY_ROLES:
        if name and value and value != name:
            return _clean(f"{name}: {value}")
        return name or value
    return name or value


#: Longest field value kept on an element (the label already carries a short summary).
MAX_VALUE = 200
_STATE_FIELDS = frozenset({"value", "checked"}) & set(UIElement.model_fields)


def element_state(attrs: dict[str, Any], role: str | None) -> dict[str, Any]:
    """Optional UIElement ``value`` (text of an editable field) and ``checked`` (checkable
    controls) from AX attributes. A secure field exposes neither. Only fields the model defines
    are returned, so this works with older models too."""
    if is_secure(attrs.get("AXRole"), attrs.get("AXSubrole")):
        return {}
    raw = attrs.get("AXValue")
    state: dict[str, Any] = {}
    if role in CHECKABLE_ROLES and isinstance(raw, (int, float)):
        state["checked"] = bool(raw)
    if role in TEXT_ENTRY_ROLES and isinstance(raw, str):
        value = _clean(raw, MAX_VALUE)
        name = next((n for n in (_clean(attrs.get(k)) for k in ("AXTitle", "AXDescription")) if n), "")
        if value and value != name:
            state["value"] = value
    return {k: v for k, v in state.items() if k in _STATE_FIELDS}


def should_keep(role: str | None, label: str, raw_text_len: int = 0) -> bool:
    if role is None:
        return False
    if role in TEXT_ROLES:
        return bool(label) and raw_text_len <= MAX_STATIC_TEXT
    if role in CONTENT_ROLES:
        return bool(label)
    return True  # interactive: keep even unlabeled icon buttons (the mark makes them clickable)


def rect_intersection(a: Rect, b: Rect) -> Rect | None:
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    if x1 - x0 <= 0 or y1 - y0 <= 0:
        return None
    return (x0, y0, x1 - x0, y1 - y0)


def frame_of(attrs: dict[str, Any]) -> Rect | None:
    pos, size = attrs.get("AXPosition"), attrs.get("AXSize")
    if not pos or not size:
        return None
    try:
        x, y = float(pos[0]), float(pos[1])
        w, h = float(size[0]), float(size[1])
    except (TypeError, ValueError, IndexError):
        return None
    return (x, y, w, h)


def collect(root: Any, fetch: Callable[[Any], dict[str, Any]], *, max_elements: int = 300,
            max_depth: int = 25, max_nodes: int = 4000, deadline: float | None = None,
            clock: Callable[[], float] = time.monotonic, app: str | None = None,
            clip: Rect | None = None,
            visible_children: Callable[[Any, str], list[Any] | None] | None = None,
            max_children: int = MAX_CHILDREN_PER_NODE) -> list[UIElement]:
    """Breadth-first walk from `root`. `fetch(node)` returns a dict of AX attributes
    (see ATTRS; AXPosition/AXSize as (x, y)/(w, h) tuples, AXChildren as a list).

    For list-like containers (``LIST_VISIBLE_ATTR``) `visible_children(node, attr)` is asked
    for the on-screen rows; when it returns None the first `max_children` children are used.

    Interactive elements are preferred over static text when the cap is hit; the result
    keeps the walk order and has provisional ids 1..N (the Observer renumbers in reading order)."""
    queue: deque[tuple[Any, int, str | None, str, Rect | None]] = deque([(root, 0, None, "", clip)])
    interactive: list[tuple[int, UIElement]] = []
    texts: list[tuple[int, UIElement]] = []
    visited = 0
    order = 0
    while queue:
        if deadline is not None and clock() > deadline:
            log.debug("AX walk stopped by time budget after %d nodes", visited)
            break
        if visited >= max_nodes or len(interactive) >= max_elements:
            break
        node, depth, parent_role, parent_label, clip_rect = queue.popleft()
        visited += 1
        try:
            attrs = fetch(node) or {}
        except Exception as e:  # one bad node (e.g. app went away) must not end the walk
            log.debug("AX fetch failed: %s", e)
            continue
        ax_role = attrs.get("AXRole")
        if ax_role in SKIP_SUBTREE_ROLES or attrs.get("AXHidden") is True:
            continue
        frame = frame_of(attrs)
        visible = frame
        if frame is not None and frame[2] > 0 and frame[3] > 0 and clip_rect is not None:
            visible = rect_intersection(frame, clip_rect)
            if visible is None:
                continue  # entirely clipped: its children are not visible either
        role = friendly_role(ax_role, attrs.get("AXSubrole"), parent_role)
        label = choose_label(attrs, role) if role else ""
        raw_val = attrs.get("AXValue")
        raw_len = len(raw_val) if isinstance(raw_val, str) else 0
        keep = should_keep(role, label, raw_len)
        if keep and role in TEXT_ROLES and label and label == parent_label:
            keep = False  # a cell/button's own text child repeats its label
        if keep and visible is not None and visible[2] > 0 and visible[3] > 0:
            order += 1
            el = UIElement(
                id=order,
                role=role or "",
                label=label,
                bbox=tuple(int(round(v)) for v in visible),  # type: ignore[arg-type]
                app=app,
                enabled=attrs.get("AXEnabled") is not False,
                focused=attrs.get("AXFocused") is True,
                secure=is_secure(ax_role, attrs.get("AXSubrole")),
                **element_state(attrs, role),
            )
            (texts if role in TEXT_ROLES else interactive).append((order, el))
        if depth >= max_depth:
            continue
        child_clip = clip_rect
        if ax_role in CLIPPING_ROLES and frame is not None and frame[2] > 0 and frame[3] > 0:
            child_clip = visible if visible is not None else frame
        children = _children_of(node, attrs, visible_children)
        for child in children[:max_children]:
            queue.append((child, depth + 1, ax_role, label if role else parent_label, child_clip))
    chosen = interactive[:max_elements]
    room = max_elements - len(chosen)
    if room > 0:
        chosen += texts[:room]
    chosen.sort(key=lambda t: t[0])
    return [el.model_copy(update={"id": i}) for i, (_, el) in enumerate(chosen, start=1)]


def _children_of(node: Any, attrs: dict[str, Any],
                 visible_children: Callable[[Any, str], list[Any] | None] | None) -> list[Any]:
    visible_attr = LIST_VISIBLE_ATTR.get(attrs.get("AXRole") or "")
    if visible_attr and visible_children is not None:
        try:
            rows = visible_children(node, visible_attr)
        except Exception as e:
            log.debug("visible children read failed: %s", e)
            rows = None
        if rows is not None:
            return list(rows)
    return list(attrs.get("AXChildren") or ())


# ---- real AX ----------------------------------------------------------------------------

def _import_ax():
    import ApplicationServices as AS  # noqa: PLC0415

    return AS


def is_trusted(prompt: bool = False) -> bool:
    """AXIsProcessTrustedWithOptions. prompt=True shows the system dialog."""
    try:
        AS = _import_ax()
    except ImportError:
        return False
    try:
        key = getattr(AS, "kAXTrustedCheckOptionPrompt", "AXTrustedCheckOptionPrompt")
        return bool(AS.AXIsProcessTrustedWithOptions({key: bool(prompt)}))
    except Exception:
        try:
            return bool(AS.AXIsProcessTrusted())
        except Exception:
            return False


def request_permission() -> bool:
    """Prompt the user to grant Accessibility permission; returns the current state."""
    return is_trusted(prompt=True)


def frontmost_app_workspace() -> tuple[str | None, str | None]:
    """Frontmost app name through NSWorkspace (no Accessibility permission needed; no title)."""
    try:
        from AppKit import NSWorkspace  # noqa: PLC0415

        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return None, None
        pid, name = int(app.processIdentifier()), str(app.localizedName())
    except Exception:
        return None, None
    if macos.TRACKER.update(pid, name):  # our own overlay: report the user's app instead
        return macos.TRACKER.target()[1], None
    return name, None


#: AX error codes (HIServices AXError.h).
AX_ERR_ILLEGAL_ARGUMENT = -25201
AX_ERR_CANNOT_COMPLETE = -25204
AX_ERR_ATTRIBUTE_UNSUPPORTED = -25205
#: Batch-read errors that mean "this element can't do a batch read": retry one by one.
#: Anything else (notably kAXErrorCannotComplete after the messaging timeout) means the app is
#: busy, and one-by-one reads would only wait out the timeout again for every attribute.
BATCH_FALLBACK_ERRORS = frozenset({AX_ERR_ILLEGAL_ARGUMENT, AX_ERR_ATTRIBUTE_UNSUPPORTED})
#: A tree with at most this many kept elements counts as "shallow" (web content not exposed).
SHALLOW_TREE = 4
#: Chromium builds its tree asynchronously after the web-accessibility switch is set.
WEB_AX_SETTLE_S = 0.3
MANUAL_AX = "AXManualAccessibility"
ENHANCED_UI = "AXEnhancedUserInterface"
#: Bundle id prefixes of Chromium browsers (the only apps that get AXEnhancedUserInterface).
CHROMIUM_BUNDLES = ("com.google.Chrome", "org.chromium.Chromium", "com.brave.Browser",
                    "com.microsoft.edgemac", "company.thebrowser.Browser", "com.vivaldi.Vivaldi",
                    "com.operasoftware.Opera")
ELECTRON_FRAMEWORK = "Contents/Frameworks/Electron Framework.framework"


def _dir_exists(path: str) -> bool:
    return os.path.isdir(path)


def web_app_kind(bundle_id: str | None, bundle_path: str | None) -> str | None:
    """"chromium", "electron" or None, from an app's bundle id and bundle path."""
    if bundle_id and bundle_id.startswith(CHROMIUM_BUNDLES):
        return "chromium"
    if bundle_path and _dir_exists(os.path.join(bundle_path, ELECTRON_FRAMEWORK)):
        return "electron"
    return None


def web_ax_attrs(kind: str | None, empty_web_area: bool) -> tuple[str, ...]:
    """Which switches to set: none unless the app is Chromium/Electron or shows an empty web
    area; AXEnhancedUserInterface only for Chromium browsers."""
    if kind == "chromium":
        return (MANUAL_AX, ENHANCED_UI)
    if kind == "electron" or empty_web_area:
        return (MANUAL_AX,)
    return ()


class _Walk:
    """Per-snapshot bookkeeping: the deadline, and whether an empty web area was seen."""

    def __init__(self, deadline: float) -> None:
        self.deadline = deadline
        self.empty_web_area = False
        self.slow = False

    def expired(self) -> bool:
        return time.monotonic() > self.deadline


class MacAccessibility:
    def __init__(self, messaging_timeout_s: float = 0.5, budget_s: float = 1.5, max_depth: int = 25,
                 include_menu_bar: bool = True, enable_web_accessibility: bool = True,
                 tracker: macos.TargetTracker | None = None) -> None:
        self.AS = _import_ax()  # ImportError -> the factory falls back to NullAccessibility
        self.messaging_timeout_s = messaging_timeout_s
        self.budget_s = budget_s
        self.max_depth = max_depth
        #: Add the frontmost app's menu bar titles (File, Edit...): on macOS they sit at the top of
        #: the screen, outside the window, and they are what Linux and Windows editors show in-window.
        self.include_menu_bar = include_menu_bar
        self.enable_web_accessibility = enable_web_accessibility
        self.tracker = tracker or macos.TRACKER
        self.reason = ""
        #: Frame (x, y, w, h, global screen points) of the window read by the last snapshot.
        self.last_window_frame: Rect | None = None
        #: pid of the app read by the last frontmost() (None when unknown).
        self.last_pid: int | None = None
        self._system = None
        self._web_ax_tried: set[int] = set()
        #: pid -> (app element, switches we turned on), for restore_web_accessibility().
        self._web_ax_changed: dict[int, tuple[Any, tuple[str, ...]]] = {}
        self._kinds: dict[int, str | None] = {}

    # -- permission
    @property
    def available(self) -> bool:
        ok = is_trusted(False)
        self.reason = "" if ok else PERMISSION_HINT
        return ok

    # -- low level
    def _system_wide(self):
        if self._system is None:
            self._system = self.AS.AXUIElementCreateSystemWide()
            try:
                self.AS.AXUIElementSetMessagingTimeout(self._system, self.messaging_timeout_s)
            except Exception:
                pass
        return self._system

    def _get(self, el, attr: str):
        try:
            err, val = self.AS.AXUIElementCopyAttributeValue(el, attr, None)
        except Exception:
            return None
        return val if err == 0 else None

    def _convert(self, v: Any) -> Any:
        """AXValueRef -> python tuples; AX error placeholders -> None; NSArray -> list."""
        if v is None:
            return None
        AS = self.AS
        if "AXValue" in type(v).__name__:
            try:
                t = AS.AXValueGetType(v)
                if t == AS.kAXValueCGPointType:
                    ok, p = AS.AXValueGetValue(v, AS.kAXValueCGPointType, None)
                    return (p.x, p.y) if ok else None
                if t == AS.kAXValueCGSizeType:
                    ok, s = AS.AXValueGetValue(v, AS.kAXValueCGSizeType, None)
                    return (s.width, s.height) if ok else None
                if t == AS.kAXValueCGRectType:
                    ok, r = AS.AXValueGetValue(v, AS.kAXValueCGRectType, None)
                    return (r.origin.x, r.origin.y, r.size.width, r.size.height) if ok else None
            except Exception:
                return None
            return None  # kAXValueAXErrorType / ranges: not needed
        return v

    def _batch(self, el) -> tuple[int | None, Any]:
        """(error, values) of one AXUIElementCopyMultipleAttributeValues call; error None
        means the call itself is not usable (e.g. not bridged), so read one by one."""
        try:
            err, values = self.AS.AXUIElementCopyMultipleAttributeValues(el, list(ATTRS), 0, None)
        except Exception:
            return None, None
        return err, values

    def _fetch(self, el, walk: _Walk | None = None) -> dict[str, Any]:
        err, values = self._batch(el)
        if err is not None and err != 0 and err not in BATCH_FALLBACK_ERRORS:
            if walk is not None:
                walk.slow = True  # app busy: skip this node rather than wait 13 more timeouts
            return {}
        if err != 0 or values is None:
            values = []
            for a in ATTRS:
                if walk is not None and walk.expired():
                    break
                values.append(self._get(el, a))
        out: dict[str, Any] = {}
        for name, raw in zip(ATTRS, values):
            if name == "AXChildren":
                out[name] = self._as_list(raw)
            else:
                out[name] = self._convert(raw)
        if walk is not None and out.get("AXRole") == "AXWebArea" and not out.get("AXChildren"):
            walk.empty_web_area = True
        return out

    @staticmethod
    def _as_list(raw: Any) -> list[Any]:
        if raw is None or "AXValue" in type(raw).__name__:
            return []
        try:
            return list(raw)
        except TypeError:
            return []

    def _visible_children(self, el, attr: str) -> list[Any] | None:
        val = self._get(el, attr)
        return None if val is None else self._as_list(val)

    def _pid_of(self, app_el) -> int | None:
        try:
            err, pid = self.AS.AXUIElementGetPid(app_el, None)
        except Exception:
            return None
        return int(pid) if err == 0 else None

    def _focused_app(self):
        """(AXUIElement of the app to observe, its name, its pid).

        That is the frontmost app, unless the frontmost app is this process (the overlay):
        then it is the last other app that was frontmost (``tracker``), or nothing."""
        AS = self.AS
        app_el = self._get(self._system_wide(), "AXFocusedApplication")
        name = pid = None
        if app_el is not None:
            pid = self._pid_of(app_el)
            name = macos.app_name(pid) if pid is not None else None
            if name is None:
                t = self._get(app_el, "AXTitle")
                name = str(t) if t else None
        else:
            try:
                from AppKit import NSWorkspace  # noqa: PLC0415

                ra = NSWorkspace.sharedWorkspace().frontmostApplication()
                if ra is not None:
                    pid = int(ra.processIdentifier())
                    app_el = AS.AXUIElementCreateApplication(pid)
                    name = str(ra.localizedName())
            except Exception:
                app_el = None
        if self.tracker.update(pid, name):
            app_el, name, pid = self._target_app()
        if app_el is not None:
            try:
                AS.AXUIElementSetMessagingTimeout(app_el, self.messaging_timeout_s)
            except Exception:
                pass
        return app_el, name, pid

    def _target_app(self):
        """The remembered non-self app, as (element, name, pid), or (None, None, None)."""
        pid, name = self.tracker.target()
        if pid is None:
            return None, None, None
        try:
            return self.AS.AXUIElementCreateApplication(pid), name, pid
        except Exception:
            return None, None, None

    def _window(self, app_el):
        for attr in ("AXFocusedWindow", "AXMainWindow"):
            w = self._get(app_el, attr)
            if w is not None:
                return w
        wins = self._get(app_el, "AXWindows")
        try:
            return list(wins)[0] if wins else None
        except Exception:
            return None

    def _window_frame(self, win) -> Rect | None:
        attrs = {a: self._convert(self._get(win, a)) for a in ("AXPosition", "AXSize")}
        return frame_of(attrs)

    def _app_kind(self, pid: int) -> str | None:
        if pid not in self._kinds:
            kind = None
            try:
                from AppKit import NSRunningApplication  # noqa: PLC0415

                ra = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
                if ra is not None:
                    url = ra.bundleURL()
                    kind = web_app_kind(str(ra.bundleIdentifier() or ""), str(url.path()) if url else None)
            except Exception as e:
                log.debug("bundle lookup for pid %s failed: %s", pid, e)
            self._kinds[pid] = kind
        return self._kinds[pid]

    def _set(self, el: Any, attr: str, value: bool) -> bool:
        try:
            err = self.AS.AXUIElementSetAttributeValue(el, attr, value)
        except Exception as e:
            log.debug("setting %s failed: %s", attr, e)
            return False
        return err in (0, None)

    def _enable_web_accessibility(self, app_el, pid: int | None, elements: list[UIElement],
                                  walk: _Walk) -> bool:
        """Turn on web content accessibility once per pid when it is warranted (see
        ``web_ax_attrs``). True when a switch was just turned on (re-read the tree)."""
        if not self.enable_web_accessibility or pid is None or pid in self._web_ax_tried or walk.slow:
            return False
        kind = self._app_kind(pid)
        shallow = len(elements) <= SHALLOW_TREE
        attrs = web_ax_attrs(kind if shallow or walk.empty_web_area else None, walk.empty_web_area)
        if not attrs:
            return False
        self._web_ax_tried.add(pid)
        done = tuple(a for a in attrs if self._set(app_el, a, True))
        if done:
            self._web_ax_changed[pid] = (app_el, done)
            log.info("Asked app pid %s to expose its web content to accessibility (%s)", pid, ", ".join(done))
        return bool(done)

    def restore_web_accessibility(self) -> int:
        """Turn off every switch this backend turned on (call at shutdown). Returns how many apps
        were restored; an app that has quit since is simply skipped."""
        restored = 0
        for pid, (app_el, attrs) in list(self._web_ax_changed.items()):
            if all(self._set(app_el, a, False) for a in attrs):
                restored += 1
            self._web_ax_changed.pop(pid, None)
        return restored

    def _walk_window(self, win, name: str | None, max_elements: int, walk: _Walk) -> list[UIElement]:
        return collect(win, lambda n: self._fetch(n, walk), max_elements=max_elements,
                       max_depth=self.max_depth, deadline=walk.deadline, app=name,
                       visible_children=self._visible_children)

    def _menu_bar_items(self, app_el, name: str | None, room: int) -> list[UIElement]:
        """The app's menu bar titles (a dozen batched reads), within their own small budget so a
        busy app cannot make every observation slower."""
        walk = _Walk(time.monotonic() + MENU_BAR_BUDGET_S)
        bar = self._get(app_el, "AXMenuBar")
        items = []
        for child in list(self._get(bar, "AXChildren") or [])[:MAX_MENU_BAR_ITEMS] if bar is not None else []:
            if walk.expired() or walk.slow:
                break
            attrs = self._fetch(child, walk)
            frame = frame_of(attrs)
            role = friendly_role(attrs.get("AXRole"), attrs.get("AXSubrole"))
            if role and frame and frame[2] > 0 and frame[3] > 0:
                items.append(UIElement(id=0, role=role, label=choose_label(attrs, role),
                                       bbox=tuple(int(round(v)) for v in frame), app=name))  # type: ignore[arg-type]
        return items[:room]

    # -- protocol
    def frontmost(self) -> tuple[str | None, str | None]:
        """(app name, front window title). Also sets ``last_pid`` (None when unknown), which the
        observer puts on the Observation for the focus pin."""
        self.last_pid = None
        try:
            app_el, name, pid = self._focused_app()
        except Exception:
            return frontmost_app_workspace()
        if app_el is None:
            return frontmost_app_workspace()
        self.last_pid = pid
        title = None
        win = self._window(app_el)
        if win is not None:
            t = self._get(win, "AXTitle")
            title = str(t) if t else None
        return name, title

    def snapshot(self, max_elements: int = 300) -> list[UIElement]:
        with macos.autorelease_pool():
            return self._snapshot(max_elements)

    def _snapshot(self, max_elements: int) -> list[UIElement]:
        walk = _Walk(time.monotonic() + self.budget_s)
        self.last_window_frame = None
        app_el, name, pid = self._focused_app()
        if app_el is None:
            return []
        elements: list[UIElement] = []
        win = self._window(app_el)
        if win is not None:
            self.last_window_frame = self._window_frame(win)
            elements = self._walk_window(win, name, max_elements, walk)
            if self._enable_web_accessibility(app_el, pid, elements, walk):
                time.sleep(max(0.0, min(WEB_AX_SETTLE_S, walk.deadline - time.monotonic())))
                walk = _Walk(walk.deadline)
                elements = self._walk_window(win, name, max_elements, walk) or elements
        if self.include_menu_bar and len(elements) < max_elements:
            elements = elements + self._menu_bar_items(app_el, name, max_elements - len(elements))
        from voice_agent.screen.observer import reading_order  # noqa: PLC0415

        return [e.model_copy(update={"id": i}) for i, e in enumerate(reading_order(elements), start=1)]
