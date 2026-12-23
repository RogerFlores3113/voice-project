"""Screen capture backends: MssScreen (everywhere) and MacScreen (Quartz via pyobjc, mss fallback).

`size()` is the logical size in points (pyautogui's coordinate space); `capture_png()` is
the full-resolution capture in pixels (2x the points on Retina). The Observer reconciles
the two. Nothing is written to disk.
"""
from __future__ import annotations

import io
import logging
import sys

from voice_agent.screen.macos import autorelease_pool

log = logging.getLogger("voice_agent.screen")

SCREEN_RECORDING_HINT = (
    "Screen Recording permission not granted: System Settings > Privacy & Security > "
    "Screen & System Audio Recording, enable the app that launched voice-agent (Terminal, "
    "iTerm2, VS Code...; permissions attach to the launching app), then quit and reopen it. "
    "`voice-agent doctor --fix-permissions` opens the right pane."
)
MSS_HINT = "mss is not installed: pip install 'voice-agent[desktop]'"


class ScreenCaptureError(RuntimeError):
    """The screen could not be captured."""


class ScreenPermissionError(ScreenCaptureError):
    """The OS refused the capture (macOS Screen Recording permission)."""


def looks_blank(png_or_image) -> bool:
    """True when a capture is (almost) uniformly black, which is what macOS returns in some
    versions when Screen Recording permission is missing."""
    from PIL import Image, ImageStat

    img = png_or_image
    if isinstance(img, (bytes, bytearray)):
        img = Image.open(io.BytesIO(img))
    small = img.convert("L").resize((64, 40))
    st = ImageStat.Stat(small)
    lo, hi = st.extrema[0]
    return hi <= 12 or (st.mean[0] < 8 and st.stddev[0] < 2)


def _pyautogui_size() -> tuple[int, int] | None:
    try:
        from voice_agent.actions.pgload import load_pyautogui  # noqa: PLC0415

        pyautogui = load_pyautogui()  # raises without a display; that's fine
        w, h = pyautogui.size()
        return int(w), int(h)
    except Exception:
        return None


class MssScreen:
    """mss capture of one monitor (1 = primary in mss numbering, 0 = all monitors)."""

    def __init__(self, monitor_index: int = 1) -> None:
        self.monitor_index = monitor_index

    def _import(self):
        try:
            import mss  # noqa: PLC0415
            import mss.tools  # noqa: PLC0415
        except ImportError as e:
            raise ScreenCaptureError(MSS_HINT) from e
        return mss

    def _monitor(self, sct) -> dict:
        mons = sct.monitors
        if self.monitor_index < len(mons):
            return mons[self.monitor_index]
        return mons[0]

    def size(self) -> tuple[int, int]:
        s = _pyautogui_size()
        if s:
            return s
        mss = self._import()
        with mss.mss() as sct:  # a fresh instance per call: mss handles are thread-bound
            m = self._monitor(sct)
            return int(m["width"]), int(m["height"])

    def capture_png(self) -> bytes:
        mss = self._import()
        try:
            with mss.mss() as sct:
                shot = sct.grab(self._monitor(sct))
                return mss.tools.to_png(shot.rgb, shot.size, level=1)
        except ScreenCaptureError:
            raise
        except Exception as e:
            raise ScreenCaptureError(f"screen capture failed: {type(e).__name__}: {e}") from e


def screen_recording_allowed() -> bool | None:
    """macOS: CGPreflightScreenCaptureAccess() (10.15+). None when it cannot be determined."""
    try:
        import Quartz  # noqa: PLC0415

        fn = getattr(Quartz, "CGPreflightScreenCaptureAccess", None)
        return bool(fn()) if fn is not None else None
    except Exception:
        return None


def request_screen_recording_permission() -> bool | None:
    """Shows the macOS permission prompt (once per app); returns the current state."""
    try:
        import Quartz  # noqa: PLC0415

        fn = getattr(Quartz, "CGRequestScreenCaptureAccess", None)
        return bool(fn()) if fn is not None else None
    except Exception:
        return None


def cgimage_to_png(image) -> bytes:
    """Encode a CGImage as PNG in memory with ImageIO."""
    import Quartz  # noqa: PLC0415
    from Foundation import NSMutableData  # noqa: PLC0415

    data = NSMutableData.alloc().init()  # owned, not autoreleased
    dest = Quartz.CGImageDestinationCreateWithData(data, "public.png", 1, None)
    if dest is None:
        raise ScreenCaptureError("could not create a PNG encoder (ImageIO)")
    Quartz.CGImageDestinationAddImage(dest, image, None)
    if not Quartz.CGImageDestinationFinalize(dest):
        raise ScreenCaptureError("PNG encoding failed (ImageIO)")
    return bytes(data)


class MacScreen:
    """Primary display via Quartz (CGDisplayCreateImage, then CGWindowListCreateImage),
    falling back to mss when pyobjc is missing or the APIs are unavailable (both are
    deprecated in recent macOS SDKs in favour of ScreenCaptureKit, but still work)."""

    def __init__(self) -> None:
        self._mss = MssScreen()

    def size(self) -> tuple[int, int]:
        try:
            import Quartz  # noqa: PLC0415

            b = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
            return int(b.size.width), int(b.size.height)
        except Exception:
            s = _pyautogui_size()
            return s if s else self._mss.size()

    def _quartz_image(self):
        import Quartz  # noqa: PLC0415

        did = Quartz.CGMainDisplayID()
        image = None
        try:
            image = Quartz.CGDisplayCreateImage(did)
        except Exception as e:  # symbol missing on very new SDKs
            log.debug("CGDisplayCreateImage unavailable: %s", e)
        if image is None:
            try:
                image = Quartz.CGWindowListCreateImage(
                    Quartz.CGDisplayBounds(did),
                    Quartz.kCGWindowListOptionOnScreenOnly,
                    Quartz.kCGNullWindowID,
                    Quartz.kCGWindowImageDefault,
                )
            except Exception as e:
                log.debug("CGWindowListCreateImage unavailable: %s", e)
        return image

    def capture_png(self) -> bytes:
        # Worker threads have no autorelease pool of their own; drain one per capture.
        with autorelease_pool():
            return self._capture_png()

    def _capture_png(self) -> bytes:
        allowed = screen_recording_allowed()
        if allowed is False:
            raise ScreenPermissionError(SCREEN_RECORDING_HINT)
        png: bytes | None = None
        try:
            image = self._quartz_image()
            if image is not None:
                png = cgimage_to_png(image)
        except ImportError:
            png = None
        except ScreenCaptureError:
            raise
        except Exception as e:
            log.debug("Quartz capture failed, falling back to mss: %s", e)
            png = None
        if png is None:
            png = self._mss.capture_png()
        # Without a preflight answer, a black frame is the tell-tale of a missing permission.
        if allowed is None and looks_blank(png):
            raise ScreenPermissionError(SCREEN_RECORDING_HINT + " (the capture came back black)")
        return png


def default_screen(platform: str = sys.platform):
    return MacScreen() if platform == "darwin" else MssScreen()
