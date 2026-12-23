"""A fake of ``voice_agent.screen.windows.Win32`` for the Windows tests (runs on any OS)."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class FakeWindow:
    hwnd: int
    pid: int
    title: str = ""
    cls: str = "AppWindow"
    visible: bool = True
    cloaked: bool = False
    iconic: bool = False
    ex_style: int = 0
    style: int = 0
    owner: int = 0
    thread: int = 0
    rect: tuple[int, int, int, int] = (0, 0, 800, 600)
    children: list[int] = field(default_factory=list)
    text: str = ""


class FakeWin32:
    def __init__(self, windows: list[FakeWindow] | None = None, procs: dict[int, tuple[int, str]] | None = None,
                 foreground: int = 0) -> None:
        self.wins: dict[int, FakeWindow] = {}
        self.z: list[int] = []  # front to back
        for w in windows or []:
            self.add(w)
        self.procs: dict[int, tuple[int, str]] = dict(procs or {})  # pid -> (ppid, exe)
        self.fg = foreground
        self.calls: list[tuple] = []
        self.elevated: dict[int | None, bool | None] = {None: False}
        #: Which activation strategies "work": a set of names among set_foreground / attached / alt.
        self.allow: set[str] = {"set_foreground"}
        self._attached: set[tuple[int, int]] = set()
        self._alt = False
        self.keys_sent: list[tuple[list, int]] = []
        self.affinity_ok = {0x11: True, 0x1: True}
        self.me_thread = 1

    # -- setup helpers
    def add(self, w: FakeWindow, front: bool = False) -> FakeWindow:
        self.wins[w.hwnd] = w
        if w.hwnd not in self.z:
            self.z.insert(0, w.hwnd) if front else self.z.append(w.hwnd)
        return w

    # -- windows
    def foreground(self) -> int:
        return self.fg

    def window_pid(self, hwnd: int) -> int:
        return self.wins[hwnd].pid if hwnd in self.wins else 0

    def window_thread(self, hwnd: int) -> int:
        return self.wins[hwnd].thread if hwnd in self.wins else 0

    def title(self, hwnd: int) -> str:
        return self.wins[hwnd].title if hwnd in self.wins else ""

    def class_name(self, hwnd: int) -> str:
        return self.wins[hwnd].cls if hwnd in self.wins else ""

    def is_window(self, hwnd: int) -> bool:
        return hwnd in self.wins

    def is_visible(self, hwnd: int) -> bool:
        return hwnd in self.wins and self.wins[hwnd].visible

    def is_iconic(self, hwnd: int) -> bool:
        return self.wins[hwnd].iconic

    def is_cloaked(self, hwnd: int) -> bool:
        return self.wins[hwnd].cloaked

    def style(self, hwnd: int) -> int:
        return self.wins[hwnd].style

    def ex_style(self, hwnd: int) -> int:
        return self.wins[hwnd].ex_style

    def set_ex_style(self, hwnd: int, value: int) -> bool:
        self.calls.append(("set_ex_style", hwnd, value))
        self.wins[hwnd].ex_style = value
        return True

    def owner(self, hwnd: int) -> int:
        return self.wins[hwnd].owner

    def root_owner(self, hwnd: int) -> int:
        h = hwnd
        while self.wins.get(h) and self.wins[h].owner:
            h = self.wins[h].owner
        return h

    def top_windows(self) -> list[int]:
        return list(self.z)

    def child_windows(self, hwnd: int) -> list[int]:
        return list(self.wins[hwnd].children) if hwnd in self.wins else []

    def rect(self, hwnd: int):
        return self.wins[hwnd].rect if hwnd in self.wins else None

    def move(self, hwnd: int, x: int, y: int, w: int, h: int) -> bool:
        self.calls.append(("move", hwnd, x, y, w, h))
        self.wins[hwnd].rect = (x, y, w, h)
        return True

    def _try(self, name: str, hwnd: int) -> bool:
        if name in self.allow:
            self.fg = hwnd
            return True
        return False

    def set_foreground(self, hwnd: int) -> bool:
        self.calls.append(("set_foreground", hwnd))
        if self._try("set_foreground", hwnd):
            return True
        if self._attached and self._try("attached", hwnd):
            return True
        if self._alt and self._try("alt", hwnd):
            return True
        return False

    def bring_to_top(self, hwnd: int) -> bool:
        self.calls.append(("bring_to_top", hwnd))
        return True

    def show_window(self, hwnd: int, cmd: int) -> bool:
        self.calls.append(("show_window", hwnd, cmd))
        if cmd == 9:
            self.wins[hwnd].iconic = False
        return True

    def current_thread(self) -> int:
        return self.me_thread

    def attach_thread_input(self, a: int, b: int, attach: bool) -> bool:
        self.calls.append(("attach", a, b, attach))
        if attach:
            self._attached.add((a, b))
        else:
            self._attached.discard((a, b))
        return True

    def alt_tap(self) -> None:
        self.calls.append(("alt_tap",))
        self._alt = True

    def post_close(self, hwnd: int) -> bool:
        self.calls.append(("post_close", hwnd))
        return True

    def get_text(self, hwnd: int) -> str:
        return self.wins[hwnd].text

    def set_display_affinity(self, hwnd: int, affinity: int) -> bool:
        self.calls.append(("affinity", hwnd, affinity))
        return self.affinity_ok.get(affinity, False)

    def set_topmost(self, hwnd: int) -> bool:
        self.calls.append(("topmost", hwnd))
        return True

    def send_keys(self, events, extra_info: int = 0) -> int:
        self.keys_sent.append((list(events), extra_info))
        return len(events)

    def click(self, x: int, y: int) -> int:
        self.calls.append(("click", x, y))
        return 2

    # -- processes
    def process_name(self, pid: int) -> str:
        return self.procs.get(pid, (0, ""))[1]

    def processes(self) -> dict[int, tuple[int, str]]:
        return dict(self.procs)

    def is_elevated(self, pid: int | None = None) -> bool | None:
        return self.elevated.get(pid)
