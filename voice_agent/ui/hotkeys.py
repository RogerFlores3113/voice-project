"""Global hotkeys via pynput: push-to-talk, kill combo, triple-Esc.

pynput's Listener runs in its own thread. Every callback is marshalled to the asyncio loop
with ``loop.call_soon_threadsafe`` so agent code never runs on the hook thread.

macOS: pynput needs Input Monitoring (and Accessibility) permission for the terminal or app
that launched voice-agent. Without it the listener starts but never sees keys; ``voice-agent
doctor`` reports this. Secure Input (a focused password field, Terminal's "Secure Keyboard
Entry", a password manager prompt) also hides keys from every listener while it is on.

Key events the agent itself posts (pyautogui) arrive with pynput's ``injected`` flag and are
ignored, so the agent's own Esc presses never count toward triple-Esc or the kill combo. When pynput is missing (or cannot load, e.g. no X display) we log a
clear warning and the app keeps running with the overlay controls.

Windows: pynput needs no permission. Defaults are right Ctrl for push-to-talk and ctrl+alt+K
for the kill combo (``win_vk_char`` makes Ctrl-modified letters match). The low-level hook does
not see keys while a window of an administrator process is in front (UIPI) unless voice-agent
itself runs as administrator; the runtime says so when such a window comes forward.
"""
from __future__ import annotations

import asyncio
import collections
import logging
import sys
import threading
import time
from collections.abc import Callable
from types import ModuleType
from typing import Any

log = logging.getLogger("voice_agent.hotkeys")

INSTALL_HINT = "pip install 'voice-agent[desktop]'"
#: Windows: SendInput marks every synthetic key event as injected, and injected events are
#: ignored (they are usually our own pyautogui presses, which carry dwExtraInfo 0). Key events
#: carrying this dwExtraInfo tag come from the proof harness (``prove/platform_windows.py``)
#: playing the part of the user's keyboard, and are handled like real key presses. macOS: the same
#: value in kCGEventSourceUserData (``prove/platform_macos.py``, read by ``_darwin_intercept``). (A program
#: that can inject input could type into any app anyway, so this opens nothing new.)
HARNESS_TAG = 0x56414B31  # "VAK1"
#: pynput's Windows hook only *queues* each event (the filter runs in the hook, the callbacks run
#: later from the listener's message loop), so a tag must be matched to its own event, not read
#: from "the last event seen": while the agent types, its untagged keys are hooked in between.
#: Tagged events wait here per (virtual key, key up) until their callback runs, at most this long.
TAG_TTL_S = 2.0
WM_KEYUP, WM_SYSKEYUP = 0x0101, 0x0105
VK_PACKET = 0xE7


def load_keyboard() -> ModuleType | None:
    """Return ``pynput.keyboard`` or None (never raises)."""
    try:
        from pynput import keyboard  # type: ignore[import-not-found]
    except Exception as e:  # ImportError, or Xlib/display errors on headless Linux
        log.warning("Global hotkeys disabled: pynput unavailable (%s). Install with %s; "
                    "the overlay's Stop and mic buttons still work.", e, INSTALL_HINT)
        return None
    return keyboard


def parse_key(name: str, keyboard: Any) -> Any:
    """Turn a config key name into a pynput key.

    Accepts pynput ``Key`` member names (``alt_r``, ``ctrl_r``, ``f13``), the same wrapped in
    angle brackets (``<alt_r>``), or a single character (``"`"``).
    """
    raw = (name or "").strip()
    if not raw:
        raise ValueError("empty key name")
    inner = raw[1:-1] if raw.startswith("<") and raw.endswith(">") and len(raw) > 2 else raw
    if len(inner) == 1:
        return keyboard.KeyCode.from_char(inner.lower())
    member = getattr(keyboard.Key, inner.lower(), None)
    if member is None:
        raise ValueError(f"unknown key name {name!r} (use a pynput Key name like alt_r, ctrl_r, f13, or one character)")
    return member


def parse_hotkey(combo: str, keyboard: Any) -> list[Any]:
    """Parse a pynput HotKey string like ``<ctrl>+<alt>+k`` into its key list."""
    if not combo or not combo.strip():
        raise ValueError("empty hotkey")
    try:
        return list(keyboard.HotKey.parse(combo.strip()))
    except (KeyError, ValueError, AttributeError, TypeError) as e:
        raise ValueError(f"cannot parse hotkey {combo!r}: {e} (format: <ctrl>+<alt>+k)") from e


def same_key(a: Any, b: Any) -> bool:
    """Compare pynput keys; characters compare case-insensitively."""
    if a is None or b is None:
        return False
    ca, cb = getattr(a, "char", None), getattr(b, "char", None)
    if ca is not None and cb is not None:
        return str(ca).lower() == str(cb).lower()
    return a == b


def is_esc(key: Any, keyboard: Any) -> bool:
    return same_key(key, getattr(keyboard.Key, "esc", None))


def win_vk_char(key: Any, keyboard: Any) -> Any:
    """Windows: with Ctrl (or AltGr) held, pynput reports a letter or digit with ``char`` None or
    a control character ("\x0b" for ctrl+k), so a ``<ctrl>+<alt>+k`` HotKey never matches. Map
    such keys back to the plain character from their virtual-key code (A-Z, 0-9)."""
    vk = getattr(key, "vk", None)
    char = getattr(key, "char", None)
    if not isinstance(vk, int) or not (0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A):
        return key
    if char is not None and len(str(char)) == 1 and ord(str(char)) >= 32:
        return key
    try:
        return keyboard.KeyCode.from_char(chr(vk).lower())
    except Exception:
        return key


def _posted_by_agent(key: Any) -> bool:
    """A press the agent's own executor just posted (see ``actions.selfkeys``)."""
    try:
        from voice_agent.actions import selfkeys  # noqa: PLC0415

        return selfkeys.consume(selfkeys.key_name(key))
    except Exception:  # pragma: no cover - never break the hook thread
        return False


def _ax_trusted() -> bool:
    try:
        import ApplicationServices as AS  # noqa: PLC0415

        return bool(AS.AXIsProcessTrusted())
    except Exception:
        return False


def _darwin_user_data(event: Any) -> int | None:
    """kCGEventSourceUserData of a Quartz event (the harness tag on macOS), or None."""
    try:
        import Quartz  # noqa: PLC0415

        return int(Quartz.CGEventGetIntegerValueField(event, Quartz.kCGEventSourceUserData))
    except Exception:
        return None


def _accepts(cls: Any, name: str) -> bool:
    """Does ``cls(...)`` take keyword ``name`` (directly or through ``**kwargs``)?"""
    import inspect  # noqa: PLC0415

    try:
        params = inspect.signature(cls).parameters
    except (TypeError, ValueError):
        return True  # can't tell (C extension): pynput's Listener does take it
    return name in params or any(p.kind == p.VAR_KEYWORD for p in params.values())


class TripleEscDetector:
    """Fires when Esc is pressed ``count`` times within ``window_s`` seconds. Pure logic."""

    def __init__(self, window_s: float = 1.2, count: int = 3,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.window_s = window_s
        self.count = count
        self.clock = clock
        self._presses: list[float] = []

    def press(self, now: float | None = None) -> bool:
        t = self.clock() if now is None else now
        self._presses = [p for p in self._presses if t - p <= self.window_s]
        self._presses.append(t)
        if len(self._presses) >= self.count:
            self._presses.clear()
            return True
        return False

    def reset(self) -> None:
        self._presses.clear()


class HotkeyManager:
    """Owns the pynput listener. ``keyboard`` can be injected (tests use a fake module)."""

    def __init__(self, hotkeys_cfg: Any, loop: asyncio.AbstractEventLoop, *,
                 on_ptt_press: Callable[[], Any] | None = None,
                 on_ptt_release: Callable[[], Any] | None = None,
                 on_kill: Callable[[], Any] | None = None,
                 keyboard: Any = None,
                 clock: Callable[[], float] = time.monotonic,
                 platform: str = sys.platform) -> None:
        self.cfg = hotkeys_cfg
        self.loop = loop
        self.on_ptt_press = on_ptt_press
        self.on_ptt_release = on_ptt_release
        self.on_kill = on_kill
        self._keyboard = keyboard
        self._listener: Any = None
        self._ptt_key: Any = None
        self._ptt_down = False
        self._kill_hotkey: Any = None
        self._esc = TripleEscDetector(clock=clock)
        self.started = False
        self.platform = platform
        self._last_extra = 0  # Windows: dwExtraInfo of the last key event the hook saw
        self._clock = clock
        self._tags: dict[tuple[int | None, bool], collections.deque[float]] = {}
        self._tag_lock = threading.Lock()
        #: macOS: injected key callbacks of the event being handled, waiting for the intercept
        #: (which runs right after them, on the same tap thread) to read the event's tag
        self._darwin_pending: list[tuple[Any, bool]] = []
        self.darwin_tags = False

    # -- setup ---------------------------------------------------------------
    def _setup_keys(self, kb: Any) -> None:
        try:
            self._ptt_key = parse_key(self.cfg.push_to_talk, kb) if self.cfg.push_to_talk else None
        except ValueError as e:
            log.warning("push-to-talk hotkey disabled: %s", e)
            self._ptt_key = None
        try:
            keys = parse_hotkey(self.cfg.kill, kb) if self.cfg.kill else []
            self._kill_hotkey = kb.HotKey(keys, self._fire_kill) if keys else None
        except ValueError as e:
            log.warning("kill hotkey disabled: %s", e)
            self._kill_hotkey = None

    def start(self) -> bool:
        kb = self._keyboard or load_keyboard()
        if kb is None:
            return False
        self._keyboard = kb
        self._setup_keys(kb)
        kwargs: dict[str, Any] = {}
        if self.platform == "win32" and _accepts(kb.Listener, "win32_event_filter"):
            kwargs["win32_event_filter"] = self._win32_filter
        elif self.platform == "darwin" and _accepts(kb.Listener, "darwin_intercept") and _ax_trusted():
            # An intercept makes pynput's event tap an active one, which needs Accessibility (the
            # agent needs it anyway); without it the listen-only tap is kept and tags are not read.
            kwargs["darwin_intercept"] = self._darwin_intercept
            self.darwin_tags = True
        try:
            self._listener = kb.Listener(on_press=self._on_press, on_release=self._on_release, **kwargs)
            self._listener.daemon = True
            self._listener.start()
        except Exception as e:
            log.warning("Global hotkeys disabled: could not start keyboard listener (%s). On macOS, "
                        "grant Input Monitoring and Accessibility to your terminal/app.", e)
            self._listener = None
            return False
        self.started = True
        log.info("Hotkeys: push-to-talk=%s kill=%s triple-esc=%s",
                 self.cfg.push_to_talk, self.cfg.kill, self.cfg.triple_esc_stops)
        return True

    def stop(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:  # pragma: no cover - best effort
                pass
        self._listener = None
        self.started = False

    # -- marshalling -----------------------------------------------------------
    def _post(self, cb: Callable[[], Any] | None) -> None:
        if cb is None:
            return
        try:
            self.loop.call_soon_threadsafe(cb)
        except RuntimeError:  # loop closed during shutdown
            pass

    def _fire_kill(self) -> None:
        self._post(self.on_kill)

    def _canonical(self, key: Any) -> Any:
        if self.platform == "win32" and self._keyboard is not None:
            key = win_vk_char(key, self._keyboard)
        if self._listener is not None and hasattr(self._listener, "canonical"):
            try:
                return self._listener.canonical(key)
            except Exception:
                return key
        return key

    def _win32_filter(self, msg: Any, data: Any) -> bool:
        """pynput's Windows hook filter: note harness-tagged events (by virtual key and direction,
        see ``TAG_TTL_S``), suppress nothing."""
        try:
            self._last_extra = int(getattr(data, "dwExtraInfo", 0) or 0)
        except (TypeError, ValueError):
            self._last_extra = 0
        if self._last_extra == HARNESS_TAG:
            vk = getattr(data, "vkCode", None)
            key = (int(vk) if isinstance(vk, int) else None, msg in (WM_KEYUP, WM_SYSKEYUP))
            now = self._clock()
            with self._tag_lock:
                self._tags.setdefault(key, collections.deque()).append(now)
        return True

    @staticmethod
    def _vk_of(key: Any) -> int | None:
        vk = getattr(key, "vk", None)
        if vk is None:
            vk = getattr(getattr(key, "value", None), "vk", None)
        if vk is None and getattr(key, "char", None) is not None:
            return VK_PACKET  # a unicode packet (pynput reports it with a char, no vk)
        return vk if isinstance(vk, int) else None

    def _take_tag(self, key: Any, up: bool) -> bool:
        """Was this (injected) event sent by the proof harness? Consumes its tag."""
        if self.platform != "win32":
            return False
        now = self._clock()
        with self._tag_lock:
            for k in list(self._tags):
                q = self._tags[k]
                while q and now - q[0] > TAG_TTL_S:
                    q.popleft()
                if not q:
                    del self._tags[k]
            q = self._tags.get((self._vk_of(key), up))
            if q:
                q.popleft()
                return True
        return False

    # -- listener callbacks (pynput thread) ---------------------------------------
    @property
    def kill_available(self) -> bool:
        """True when a kill switch (combo or triple-Esc) is armed on a running listener."""
        return self.started and (self._kill_hotkey is not None or bool(self.cfg.triple_esc_stops))

    def _darwin_intercept(self, event_type: Any, event: Any) -> Any:
        """pynput (macOS) calls this right after the callbacks for ``event``, on the tap thread.
        Injected events carrying ``HARNESS_TAG`` in kCGEventSourceUserData come from the proof
        harness playing the user's keyboard: handle the callbacks held back for them."""
        pending, self._darwin_pending = self._darwin_pending, []
        if pending and _darwin_user_data(event) == HARNESS_TAG:
            for key, up in pending:
                if up:
                    self._release(key)
                else:
                    self._press(key)
        return event

    def _on_press(self, key: Any, injected: bool = False) -> None:
        if injected and self.darwin_tags:
            self._darwin_pending.append((key, False))  # decided by _darwin_intercept
            return
        if injected and not self._take_tag(key, False):  # posted by us (pyautogui), not the user
            return
        if not injected and _posted_by_agent(key):  # X11: XTEST events carry no injected flag
            return
        self._press(key)

    def _press(self, key: Any) -> None:
        try:
            if self._ptt_key is not None and same_key(key, self._ptt_key):
                if not self._ptt_down:  # ignore OS key-repeat
                    self._ptt_down = True
                    self._post(self.on_ptt_press)
            if self._kill_hotkey is not None:
                self._kill_hotkey.press(self._canonical(key))
            if self.cfg.triple_esc_stops and is_esc(key, self._keyboard):
                if self._esc.press():
                    self._fire_kill()
        except Exception:  # never let an exception kill the hook thread
            log.exception("hotkey press handler failed")

    def _on_release(self, key: Any, injected: bool = False) -> None:
        if injected and self.darwin_tags:
            self._darwin_pending.append((key, True))
            return
        if injected and not self._take_tag(key, True):
            return
        self._release(key)

    def _release(self, key: Any) -> None:
        try:
            if self._ptt_key is not None and same_key(key, self._ptt_key) and self._ptt_down:
                self._ptt_down = False
                self._post(self.on_ptt_release)
            if self._kill_hotkey is not None:
                self._kill_hotkey.release(self._canonical(key))
        except Exception:
            log.exception("hotkey release handler failed")
