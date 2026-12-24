"""Windows accessibility via UI Automation (UIAutomationCore through comtypes).

Same shape as ``a11y_mac``: UIA elements are translated into the AX-shaped attribute dicts that
``a11y_mac.collect`` understands, so filtering, clipping, the element cap, the time budget and
labels are shared with macOS.

How a snapshot is read:

* **Which window.** The foreground window (``screen.windows.frontmost_window``; UWP frame
  windows are resolved to the real app). When the foreground window is our own process (the
  overlay) or a pid the runtime marked as ours (the CLI's terminal), the front window of the
  last other app (``macos.TRACKER``, shared with macOS) is read instead (D4).
* **One round trip per node.** Each node is read with ``BuildUpdatedCache`` and a cache request
  for the properties below, scope element + children, filtered to the control view: one
  cross-process call per visited node instead of about fifteen property reads, which matters
  for Chromium/Electron trees. UIA's own connection and transaction timeouts (1 s, through
  ``IUIAutomation2``) keep a hung app from freezing us; the wall-clock budget (1.5 s) is
  checked between nodes.
* **Labels and values.** Name, then LegacyIAccessible Name, HelpText, LegacyIAccessible
  Description. Values from the Value pattern (LegacyIAccessible Value as fallback) for edits,
  combo boxes and editable documents; never for password fields (``IsPassword``). Checked
  state from the Toggle pattern (check boxes and toggle buttons) or SelectionItem.IsSelected
  (radio buttons, tabs).
* **Virtualized lists.** Lists, trees, grids and tables only descend into children that are
  not ``IsOffscreen`` (rows scrolled away cost no round trip), capped at
  ``MAX_CHILDREN_PER_NODE``. Rows a virtualizing list never realized are not in the tree at
  all, which is right: they are not on screen.
* **Coordinates.** ``BoundingRectangle`` is in physical pixels. The process is per-monitor
  DPI aware (``screen.dpi``), so that is also pyautogui's space; otherwise rectangles are
  divided by the display scale (``dpi.executor_divisor``).
* **Popups.** Context menus, combo drop-downs and flyouts are separate top-level popup windows
  of the same process; up to ``MAX_POPUPS`` above the main window are read too.
* **Chromium / Electron** (window class ``Chrome_WidgetWin_*``: Chrome, Edge, VS Code, Slack,
  Discord, Teams...) build their web accessibility tree lazily, when a UIA client first asks.
  When such a window comes back nearly empty (or with an empty web document), it is re-read
  once per process after a short settle. No setting of the other app is changed, so unlike
  macOS there is nothing to restore. Web documents (read-only Document controls) are
  containers, not text areas.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

from voice_agent.models import UIElement
from voice_agent.screen import dpi as dpimod
from voice_agent.screen import macos
from voice_agent.screen import windows as winmod
from voice_agent.screen.a11y_mac import collect

log = logging.getLogger("voice_agent.screen")

# ---- UIA ids (UIAutomationClient.h) -------------------------------------------------------------
CONTROL_TYPES: dict[int, str] = {
    50000: "Button", 50001: "Calendar", 50002: "CheckBox", 50003: "ComboBox", 50004: "Edit",
    50005: "Hyperlink", 50006: "Image", 50007: "ListItem", 50008: "List", 50009: "Menu",
    50010: "MenuBar", 50011: "MenuItem", 50012: "ProgressBar", 50013: "RadioButton",
    50014: "ScrollBar", 50015: "Slider", 50016: "Spinner", 50017: "StatusBar", 50018: "Tab",
    50019: "TabItem", 50020: "Text", 50021: "ToolBar", 50022: "ToolTip", 50023: "Tree",
    50024: "TreeItem", 50025: "Custom", 50026: "Group", 50027: "Thumb", 50028: "DataGrid",
    50029: "DataItem", 50030: "Document", 50031: "SplitButton", 50032: "Window", 50033: "Pane",
    50034: "Header", 50035: "HeaderItem", 50036: "Table", 50037: "TitleBar", 50038: "Separator",
    50039: "SemanticZoom", 50040: "AppBar",
}
P_BOUNDING_RECT = 30001
P_PROCESS_ID = 30002
P_CONTROL_TYPE = 30003
P_NAME = 30005
P_HAS_FOCUS = 30008
P_ENABLED = 30010
P_AUTOMATION_ID = 30011
P_CLASS_NAME = 30012
P_HELP_TEXT = 30013
P_IS_PASSWORD = 30019
P_OFFSCREEN = 30022
P_FRAMEWORK = 30024
P_IS_TOGGLE_AVAILABLE = 30041
P_IS_VALUE_AVAILABLE = 30043
P_VALUE = 30045
P_VALUE_READONLY = 30046
P_SELECTED = 30079
P_TOGGLE_STATE = 30086
P_LEGACY_NAME = 30092
P_LEGACY_VALUE = 30093
P_LEGACY_DESCRIPTION = 30094
PROPERTY_IDS: tuple[int, ...] = (
    P_BOUNDING_RECT, P_PROCESS_ID, P_CONTROL_TYPE, P_NAME, P_HAS_FOCUS, P_ENABLED, P_AUTOMATION_ID,
    P_CLASS_NAME, P_HELP_TEXT, P_IS_PASSWORD, P_OFFSCREEN, P_FRAMEWORK, P_IS_TOGGLE_AVAILABLE,
    P_IS_VALUE_AVAILABLE, P_VALUE, P_VALUE_READONLY, P_SELECTED, P_TOGGLE_STATE, P_LEGACY_NAME,
    P_LEGACY_VALUE, P_LEGACY_DESCRIPTION,
)
TREE_SCOPE_ELEMENT, TREE_SCOPE_CHILDREN, TREE_SCOPE_DESCENDANTS = 1, 2, 4
AUTOMATION_ELEMENT_MODE_FULL = 1
TOGGLE_OFF, TOGGLE_ON, TOGGLE_INDETERMINATE = 0, 1, 2
UIA_TIMEOUT_MS = 1000

#: UIA control type -> (AX role, AX subrole). Types not listed (Pane, Group, Custom, Image,
#: ToolBar, StatusBar, MenuBar, AppBar...) are containers: not kept, but walked.
UIA_ROLES: dict[str, tuple[str | None, str | None]] = {
    "Button": ("AXButton", None),
    "SplitButton": ("AXMenuButton", None),
    "HeaderItem": ("AXButton", "AXSortButton"),
    "Edit": ("AXTextField", None),
    "Document": ("AXTextArea", None),
    "CheckBox": ("AXCheckBox", None),
    "RadioButton": ("AXRadioButton", None),
    "ComboBox": ("AXComboBox", None),
    "MenuItem": ("AXMenuItem", None),
    "Hyperlink": ("AXLink", None),
    "TabItem": ("AXRadioButton", "AXTabButton"),
    "Tab": ("AXTabGroup", None),
    "ListItem": ("AXCell", None),
    "DataItem": ("AXCell", None),
    "TreeItem": ("AXRow", None),
    "Text": ("AXStaticText", None),
    "Slider": ("AXSlider", None),
    "Spinner": ("AXIncrementor", None),
    "Window": ("AXWindow", None),
    "List": ("AXList", None),
    "Tree": ("AXOutline", None),
    "DataGrid": ("AXTable", None),
    "Table": ("AXTable", None),
}
#: A MenuItem right inside a MenuBar (File, Edit, ...) opens a menu: a "menu button", the role the
#: Linux backend gives the same entries (AT-SPI "menu"), not a "menu item" of an open menu.
MENU_BAR_ITEM_ROLE = "AXMenuButton"
#: Control types whose current value is read (never for password fields).
VALUE_TYPES = {"Edit", "ComboBox", "Document"}
#: Subtrees that are never useful to the model (scroll bar arrows, thumbs, tooltips).
SKIP_SUBTREE_TYPES = frozenset({"ScrollBar", "Thumb", "ToolTip"})
#: Containers whose off-screen children are dropped before they are read (virtualized lists).
LIST_TYPES = frozenset({"List", "Tree", "DataGrid", "Table"})
#: Window classes of Chromium / Electron / CEF hosts.
CHROMIUM_CLASSES = ("Chrome_WidgetWin_", "CefBrowserWindow")
#: A tree with at most this many kept elements counts as "shallow" (web content not built yet).
SHALLOW_TREE = 4
WEB_SETTLE_S = 0.3
MAX_CHILDREN_PER_NODE = 200
MAX_POPUPS = 3


def short_type(control_type: Any) -> str:
    """50000 / "ButtonControl" / "Button" -> "Button"."""
    if isinstance(control_type, bool):
        return ""
    if isinstance(control_type, int):
        return CONTROL_TYPES.get(control_type, "")
    s = str(control_type or "")
    return s[:-7] if s.endswith("Control") and len(s) > 7 else s


def uia_to_ax(control_type: Any, name: str = "", help_text: str = "", value: str | None = None,
              rect: tuple[int, int, int, int] | None = None, offscreen: bool = False,
              enabled: bool = True, focused: bool = False, password: bool = False,
              children: list | None = None, *, toggle: int | None = None, selected: bool | None = None,
              legacy_name: str = "", legacy_description: str = "", value_readonly: bool | None = None,
              toggle_available: bool = False) -> dict[str, Any]:
    """UIA properties -> the AX attribute dict ``a11y_mac.collect`` reads. ``rect`` is (x, y, w, h)."""
    ctype = short_type(control_type)
    ax_role, subrole = UIA_ROLES.get(ctype, (None, None))
    skip = ctype in SKIP_SUBTREE_TYPES
    if ctype == "Edit" and password:
        subrole = "AXSecureTextField"
    if ctype == "Document" and value_readonly is True:
        ax_role, subrole = "AXWebArea", None  # a web page or read-only viewer: a container
    if ctype == "Button" and toggle_available and toggle is not None:
        ax_role, subrole = "AXCheckBox", "AXToggle"  # a toggle button
    title = name or legacy_name or None
    ax_value: Any
    if password:
        ax_value = None
    elif ctype == "Text":
        ax_value = name or legacy_name or None
        title = None  # its name is the text itself
    elif ax_role == "AXCheckBox":
        ax_value = None if toggle in (None, TOGGLE_INDETERMINATE) else int(toggle == TOGGLE_ON)
    elif ctype in ("RadioButton", "TabItem"):
        ax_value = None if selected is None else int(bool(selected))
    else:
        ax_value = value
    d: dict[str, Any] = {
        "AXRole": None if skip else ax_role,
        "AXSubrole": subrole,
        "AXTitle": title,
        "AXDescription": legacy_description or None,
        "AXHelp": help_text or None,
        "AXValue": ax_value,
        "AXEnabled": enabled,
        "AXFocused": focused,
        "AXHidden": offscreen,
        "AXChildren": [] if skip else (children or []),
    }
    if rect is not None:
        x, y, w, h = rect
        d["AXPosition"], d["AXSize"] = (x, y), (w, h)
    return d


def rect_from(value: Any) -> tuple[int, int, int, int] | None:
    """A UIA bounding rectangle -> (x, y, w, h). Accepts a RECT-like object (left, top, right,
    bottom: ``CachedBoundingRectangle``, the uiautomation package's Rect) or the VARIANT form,
    a 4-sequence (left, top, width, height). An empty rect (off screen) gives None."""
    if value is None:
        return None
    if hasattr(value, "left") and hasattr(value, "right"):
        try:
            x, y, w, h = dpimod.ltrb_to_xywh(float(value.left), float(value.top), float(value.right),
                                            float(value.bottom))
        except (TypeError, ValueError):
            return None
    else:
        try:
            vals = [float(v) for v in value]
        except (TypeError, ValueError):
            return None
        if len(vals) != 4:
            return None
        x, y, w, h = (int(round(v)) for v in vals)
    return (x, y, w, h) if w > 0 and h > 0 else None


def _prim(v: Any) -> Any:
    """UIA's "not supported" marker (an IUnknown) and other COM objects -> None."""
    return v if isinstance(v, (str, int, float, bool, tuple, list)) else None


def _text(v: Any) -> str:
    v = _prim(v)
    return v if isinstance(v, str) else ""


def _int(v: Any) -> int | None:
    v = _prim(v)
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _flag(v: Any) -> bool | None:
    v = _prim(v)
    return bool(v) if isinstance(v, (bool, int)) else None


def props_to_ax(props: dict[int, Any], children: list[Any]) -> dict[str, Any]:
    """Cached UIA property values (by property id) -> AX dict."""
    raw_type = props.get(P_CONTROL_TYPE)
    ctype = short_type(raw_type if isinstance(raw_type, (int, str)) else None)
    password = bool(_flag(props.get(P_IS_PASSWORD)))
    value: str | None = None
    if ctype in VALUE_TYPES and not password:
        value = _text(props.get(P_VALUE)) or _text(props.get(P_LEGACY_VALUE)) or None
    toggle_available = bool(_flag(props.get(P_IS_TOGGLE_AVAILABLE)))
    toggle = _int(props.get(P_TOGGLE_STATE)) if (toggle_available or ctype == "CheckBox") else None
    rect_raw = props.get(P_BOUNDING_RECT)
    return uia_to_ax(
        ctype, _text(props.get(P_NAME)), _text(props.get(P_HELP_TEXT)), value,
        rect_from(rect_raw if hasattr(rect_raw, "left") else _prim(rect_raw)),
        offscreen=bool(_flag(props.get(P_OFFSCREEN))),
        enabled=_flag(props.get(P_ENABLED)) is not False,
        focused=bool(_flag(props.get(P_HAS_FOCUS))),
        password=password, children=children,
        toggle=toggle, selected=_flag(props.get(P_SELECTED)),
        legacy_name=_text(props.get(P_LEGACY_NAME)),
        legacy_description=_text(props.get(P_LEGACY_DESCRIPTION)),
        value_readonly=_flag(props.get(P_VALUE_READONLY)),
        toggle_available=toggle_available,
    )


def is_chromium_class(class_name: str | None) -> bool:
    return bool(class_name) and str(class_name).startswith(CHROMIUM_CLASSES)


def _process_name(pid: int) -> str | None:
    """Process name without ``.exe`` (kept for older callers)."""
    try:
        return winmod.stem(winmod.get_api().process_name(pid)) or None
    except Exception:
        return None


# ---- the COM client ------------------------------------------------------------------------------

def _uia_module() -> Any:
    import comtypes.client  # noqa: PLC0415

    return comtypes.client.GetModule("UIAutomationCore.dll")


class UiaClient:
    """One IUIAutomation per thread (COM objects are apartment bound; the Observer reads from
    asyncio worker threads, each initialized for the multithreaded apartment here)."""

    def __init__(self) -> None:
        import comtypes  # noqa: PLC0415  (ImportError -> NullAccessibility)
        import comtypes.client  # noqa: PLC0415

        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except OSError:
            pass  # this thread already has an apartment (e.g. an STA main thread): fine
        self.mod = _uia_module()
        clsid = getattr(self.mod, "CUIAutomation8", None) or self.mod.CUIAutomation
        try:
            self.uia = comtypes.client.CreateObject(clsid, interface=self.mod.IUIAutomation)
        except Exception:
            self.uia = comtypes.client.CreateObject(self.mod.CUIAutomation, interface=self.mod.IUIAutomation)
        self._set_timeouts()
        self.cache = self._cache_request()

    def _set_timeouts(self) -> None:
        iface = getattr(self.mod, "IUIAutomation2", None)
        if iface is None:
            return
        try:
            u2 = self.uia.QueryInterface(iface)
            u2.ConnectionTimeout = UIA_TIMEOUT_MS
            u2.TransactionTimeout = UIA_TIMEOUT_MS
        except Exception as e:
            log.debug("UIA timeouts not set: %s", e)

    def _cache_request(self) -> Any:
        cr = self.uia.CreateCacheRequest()
        for pid in PROPERTY_IDS:
            try:
                cr.AddProperty(pid)
            except Exception:
                pass
        cr.TreeScope = TREE_SCOPE_ELEMENT | TREE_SCOPE_CHILDREN
        for attr, value in (("TreeFilter", getattr(self.uia, "ControlViewCondition", None)),
                            ("AutomationElementMode", AUTOMATION_ELEMENT_MODE_FULL)):
            try:
                if value is not None:
                    setattr(cr, attr, value)
            except Exception:
                pass
        return cr

    def element_from_handle(self, hwnd: int) -> Any:
        return self.uia.ElementFromHandle(hwnd)

    def refresh(self, el: Any) -> Any:
        """The element with its own and its children's properties cached (one round trip)."""
        return el.BuildUpdatedCache(self.cache)

    @staticmethod
    def props(el: Any) -> dict[int, Any]:
        out: dict[int, Any] = {}
        for pid in PROPERTY_IDS:
            try:
                out[pid] = el.GetCachedPropertyValue(pid)
            except Exception:
                out[pid] = None
        try:  # the typed accessor gives a RECT (left, top, right, bottom)
            out[P_BOUNDING_RECT] = el.CachedBoundingRectangle
        except Exception:
            pass
        return out

    @staticmethod
    def children(cached: Any) -> list[Any]:
        try:
            arr = cached.GetCachedChildren()
        except Exception:
            return []
        if arr is None:
            return []
        try:
            return [arr.GetElement(i) for i in range(int(arr.Length))]
        except Exception:
            return []


class _Walk:
    def __init__(self, deadline: float) -> None:
        self.deadline = deadline
        self.empty_web_area = False
        self.nodes = 0
        #: Children of a MenuBar (File, Edit, ...), by id; the objects are kept so ids stay unique.
        self.menu_bar_items: dict[int, Any] = {}


class WindowsAccessibility:
    """Accessibility backend for Windows. ``client_factory``, ``api`` (the Win32 layer of
    ``screen.windows``) and ``divisor`` are injectable for tests."""

    def __init__(self, budget_s: float = 1.5, max_depth: int = 25, *, client_factory: Any = None,
                 api: Any = None, tracker: macos.TargetTracker | None = None,
                 divisor: Any = None, settle_s: float = WEB_SETTLE_S) -> None:
        if client_factory is None:
            import comtypes  # noqa: F401, PLC0415  (ImportError -> NullAccessibility)
        self._factory = client_factory or UiaClient
        self.api = api
        self.budget_s = budget_s
        self.max_depth = max_depth
        self.tracker = tracker or macos.TRACKER
        self.settle_s = settle_s
        self._divisor = divisor  # callable -> float; default dpi.executor_divisor
        self.available = True
        self.reason = ""
        #: pid / hwnd of the app and window read by the last frontmost() or snapshot().
        self.last_pid: int | None = None
        self.last_hwnd: int | None = None
        #: Frame (x, y, w, h, executor coordinates) of the window read last.
        self.last_window_frame: tuple[int, int, int, int] | None = None
        self._local = threading.local()
        self._web_retried: set[int] = set()
        self._lock = threading.Lock()

    # -- plumbing
    def _client(self) -> Any:
        c = getattr(self._local, "client", None)
        if c is None:
            c = self._factory()
            self._local.client = c
        return c

    def _w(self) -> Any:
        return winmod._a(self.api)

    def divisor(self) -> float:
        if self._divisor is not None:
            return float(self._divisor())
        return dpimod.executor_divisor()

    def _target(self) -> winmod.WindowInfo | None:
        """The window to observe: the foreground window, or (when that is ourselves) the front
        window of the last other app."""
        w = self._w()
        info = winmod.frontmost_window(w)
        if info is not None and not self.tracker.update(info.pid, info.name):
            return info
        pid, name = self.tracker.target()
        if pid is None or w is None:
            return None
        wins = winmod.windows_of(pid=pid, api=w) or winmod.windows_of(pid=pid, api=w, allow_owned=True)
        if not wins:
            return None
        return winmod.WindowInfo(wins[0], name or "", pid, w.title(wins[0]))

    def _frame(self, hwnd: int) -> tuple[int, int, int, int] | None:
        w = self._w()
        try:
            r = w.rect(hwnd) if w is not None else None
        except Exception:
            r = None
        return dpimod.physical_to_executor(r, self.divisor()) if r else None

    # -- protocol
    def frontmost(self) -> tuple[str | None, str | None]:
        """(app name, window title); sets ``last_pid`` (put on the Observation for the focus pin)."""
        self.last_pid = None
        info = self._target()
        if info is None:
            return None, None
        self.last_pid, self.last_hwnd = info.pid, info.hwnd
        return info.name or None, info.title or None

    def snapshot(self, max_elements: int = 300) -> list[UIElement]:
        walk = _Walk(time.monotonic() + self.budget_s)
        self.last_window_frame = None
        info = self._target()
        if info is None:
            return []
        self.last_pid, self.last_hwnd = info.pid, info.hwnd
        self.last_window_frame = self._frame(info.hwnd)
        client = self._client()
        elements = self._walk_hwnd(client, info.hwnd, info.name, max_elements, walk)
        if self._should_retry_web(info, elements, walk):
            time.sleep(max(0.0, min(self.settle_s, walk.deadline - time.monotonic())))
            retry = _Walk(walk.deadline)
            elements = self._walk_hwnd(client, info.hwnd, info.name, max_elements, retry) or elements
        for popup in self._popups(info):
            room = max_elements - len(elements)
            if room <= 0 or time.monotonic() > walk.deadline:
                break
            elements += self._walk_hwnd(client, popup, info.name, room, walk)
        return self._finish(elements, max_elements)

    # -- internals
    def _fetch(self, client: Any, walk: _Walk):
        def fetch(node: Any) -> dict[str, Any]:
            walk.nodes += 1
            cached = client.refresh(node)
            props = client.props(cached)
            kids = client.children(cached)
            raw_type = props.get(P_CONTROL_TYPE)
            ctype = short_type(raw_type if isinstance(raw_type, (int, str)) else None)
            if ctype in LIST_TYPES:
                kids = [k for k in kids if not self._offscreen(k)][:MAX_CHILDREN_PER_NODE]
            attrs = props_to_ax(props, kids)
            if ctype == "MenuBar":
                walk.menu_bar_items.update((id(k), k) for k in kids)
            elif ctype == "MenuItem" and id(node) in walk.menu_bar_items and attrs.get("AXRole"):
                attrs["AXRole"] = MENU_BAR_ITEM_ROLE
            if attrs.get("AXRole") == "AXWebArea" and not kids:
                walk.empty_web_area = True
            return attrs
        return fetch

    @staticmethod
    def _offscreen(el: Any) -> bool:
        try:
            return bool(_flag(el.GetCachedPropertyValue(P_OFFSCREEN)))
        except Exception:
            return False

    def _walk_hwnd(self, client: Any, hwnd: int, name: str | None, max_elements: int,
                   walk: _Walk) -> list[UIElement]:
        try:
            root = client.element_from_handle(hwnd)
        except Exception as e:
            log.debug("ElementFromHandle(%s) failed: %s", hwnd, e)
            return []
        if root is None:
            return []
        return collect(root, self._fetch(client, walk), max_elements=max_elements,
                       max_depth=self.max_depth, deadline=walk.deadline, app=name or None,
                       max_children=MAX_CHILDREN_PER_NODE)

    def _should_retry_web(self, info: winmod.WindowInfo, elements: list[UIElement], walk: _Walk) -> bool:
        if info.pid in self._web_retried or time.monotonic() >= walk.deadline:
            return False
        w = self._w()
        try:
            cls = w.class_name(info.hwnd) if w is not None else ""
        except Exception:
            cls = ""
        if not is_chromium_class(cls):
            return False
        if len(elements) > SHALLOW_TREE and not walk.empty_web_area:
            return False
        with self._lock:
            self._web_retried.add(info.pid)
        log.info("%s had not exposed its web content yet; reading it again", info.name)
        return True

    def _popups(self, info: winmod.WindowInfo) -> list[int]:
        """Popup windows (menus, drop-downs, flyouts) of the same app above its main window."""
        w = self._w()
        if w is None:
            return []
        out: list[int] = []
        try:
            for hwnd in w.top_windows():
                if hwnd == info.hwnd or len(out) >= MAX_POPUPS:
                    break  # Z order: only windows above the main one
                try:
                    if w.window_pid(hwnd) != info.pid or not w.is_visible(hwnd) or w.is_cloaked(hwnd):
                        continue
                    if not w.style(hwnd) & winmod.WS_POPUP:
                        continue
                    r = w.rect(hwnd)
                    if r and r[2] > 0 and r[3] > 0:
                        out.append(hwnd)
                except Exception:
                    continue
        except Exception as e:
            log.debug("popup scan failed: %s", e)
        return out

    def _finish(self, elements: list[UIElement], max_elements: int) -> list[UIElement]:
        d = self.divisor()
        if d != 1.0:
            elements = [e.model_copy(update={"bbox": dpimod.physical_to_executor(e.bbox, d)}) for e in elements]
        from voice_agent.screen.observer import reading_order  # noqa: PLC0415

        ordered = reading_order(elements)[:max_elements]
        return [e.model_copy(update={"id": i}) for i, e in enumerate(ordered, start=1)]


def uia_available() -> tuple[bool, str]:
    """(ok, detail) for doctor: comtypes importable and UIAutomationCore usable on this thread."""
    try:
        import comtypes  # noqa: F401, PLC0415
    except Exception as e:
        return False, f"comtypes not importable: {type(e).__name__}: {e}"
    try:
        client = UiaClient()
        root = client.uia.GetRootElement()
        name = root.CurrentName if root is not None else ""
        return True, f"UIAutomationCore ready (root: {name or 'desktop'})"
    except Exception as e:
        return False, f"UIAutomationCore failed: {type(e).__name__}: {e}"
