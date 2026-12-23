"""Round-1 observer fixes: overlay masking, own elements dropped, fingerprint, off-display notice."""
import io

from PIL import Image

from voice_agent.config import Config, ScreenConfig
from voice_agent.models import UIElement
from voice_agent.screen import make_observer
from voice_agent.screen.fake import FakeAccessibility, FakeScreen, blank_png
from voice_agent.screen.observer import (
    MASK_GRAY,
    OFF_DISPLAY_NOTICE,
    Observer,
    excluded_rects_from,
    fingerprint,
)

OVERLAY = (1000, 50, 360, 480)


class Bus:
    def __init__(self):
        self.events = []

    def emit(self, kind, **data):
        self.events.append((kind, data))

    def notices(self):
        return [d["message"] for k, d in self.events if k == "notice"]


def el(i, label, x, y, w=80, h=24, role="button"):
    return UIElement(id=i, role=role, label=label, bbox=(x, y, w, h))


def pixel(obs, x, y):
    img = Image.open(io.BytesIO(obs.screenshot_png)).convert("RGB")
    return img.getpixel((x, y))


def no_marks():
    return ScreenConfig(draw_marks=False)


async def test_overlay_rect_is_masked_and_its_elements_dropped():
    a11y = FakeAccessibility("Mail", "Inbox", [el(1, "Send", 20, 60), el(2, "Yes", 1100, 400)])
    obs = await Observer(FakeScreen(size=(1440, 900)), a11y, ScreenConfig(draw_marks=False, max_image_side=1440),
                         exclude_rect=lambda: OVERLAY).observe()
    assert obs.excluded_rects == [OVERLAY]
    assert pixel(obs, 1100, 200) == MASK_GRAY
    assert pixel(obs, 500, 500) == (255, 255, 255)
    assert [e.label for e in obs.elements] == ["Send"]


async def test_mask_follows_retina_downscale():
    screen = FakeScreen(png=blank_png((2880, 1800)), size=(1440, 900))
    obs = await Observer(screen, FakeAccessibility(), no_marks(), exclude_rect=lambda: OVERLAY).observe()
    assert obs.image_size == (1280, 800)
    f = 1280 / 1440
    assert pixel(obs, int(1100 * f), int(200 * f)) == MASK_GRAY
    assert pixel(obs, int(900 * f), int(200 * f)) == (255, 255, 255)


def test_excluded_rects_validation_and_clipping():
    size = (1440, 900)
    assert excluded_rects_from(None, size) == []
    assert excluded_rects_from(lambda: None, size) == []
    assert excluded_rects_from(lambda: (1300, 800, 360, 480), size) == [(1300, 800, 140, 100)]
    assert excluded_rects_from(lambda: [(0, 0, 10, 10), (5000, 0, 10, 10)], size) == [(0, 0, 10, 10)]
    assert excluded_rects_from(lambda: ("a", 1, 2, 3), size) == []
    assert excluded_rects_from(lambda: (0, 0, 0, 10), size) == []
    assert excluded_rects_from(lambda: (0, 0, 99999, 10), size) == []  # implausible size
    assert excluded_rects_from(lambda: 7, size) == []

    def boom():
        raise RuntimeError("no overlay yet")

    assert excluded_rects_from(boom, size) == []


def test_fingerprint_stable_under_noise_but_tracks_changes():
    base = Image.new("RGB", (640, 400), "white")
    noisy = base.copy()
    noisy.putpixel((10, 10), (254, 254, 254))
    changed = base.copy()
    changed.paste((0, 0, 0), (100, 100, 300, 200))
    els = [el(1, "Send", 0, 0)]
    fp = fingerprint(base, els)
    assert len(fp) == 16
    assert fingerprint(noisy, els) == fp
    assert fingerprint(changed, els) != fp
    assert fingerprint(base, [el(1, "Sent", 0, 0)]) != fp
    assert fingerprint(base, list(reversed(els + [el(2, "A", 5, 5)]))) == fingerprint(base, els + [el(2, "A", 5, 5)])


async def test_observation_fingerprint_filled_and_ignores_marks():
    a11y = FakeAccessibility("Mail", "x", [el(1, "Send", 20, 60)])
    o1 = await Observer(FakeScreen(), a11y, ScreenConfig(draw_marks=True)).observe()
    o2 = await Observer(FakeScreen(), a11y, ScreenConfig(draw_marks=False)).observe()
    assert o1.fingerprint and o1.fingerprint == o2.fingerprint


class FramedA11y(FakeAccessibility):
    last_window_frame = None


async def test_off_display_window_notice_once_per_occurrence():
    bus = Bus()
    a11y = FramedA11y("Mail", "New Message", [el(1, "Send", -1700, 60)])
    a11y.last_window_frame = (-1920, 0, 1200, 800)
    obs = Observer(FakeScreen(size=(1440, 900)), a11y, no_marks(), bus=bus)
    await obs.observe()
    await obs.observe()
    assert bus.notices() == [OFF_DISPLAY_NOTICE]
    a11y.last_window_frame = (0, 25, 900, 700)
    a11y.elements = [el(1, "Send", 20, 60)]
    await obs.observe()
    a11y.last_window_frame = (1600, 0, 800, 600)
    await obs.observe()
    assert bus.notices() == [OFF_DISPLAY_NOTICE, OFF_DISPLAY_NOTICE]


async def test_off_display_detected_from_elements_without_frame():
    bus = Bus()
    a11y = FakeAccessibility("Mail", "x", [el(1, "Send", 2000, 60), el(2, "Discard", 2100, 60)])
    await Observer(FakeScreen(size=(1440, 900)), a11y, no_marks(), bus=bus).observe()
    assert bus.notices() == [OFF_DISPLAY_NOTICE]
    bus2 = Bus()
    await Observer(FakeScreen(), FakeAccessibility("Finder", "x", []), no_marks(), bus=bus2).observe()
    assert bus2.notices() == []


async def test_elements_all_under_overlay_are_not_reported_as_off_display():
    bus = Bus()
    a11y = FakeAccessibility("Python", "voice-agent", [el(1, "Stop", 1100, 100)])
    await Observer(FakeScreen(), a11y, no_marks(), bus=bus, exclude_rect=lambda: OVERLAY).observe()
    assert bus.notices() == []


def test_make_observer_wires_exclude_rect():
    fn = lambda: OVERLAY  # noqa: E731
    obs = make_observer(Config(), screen=FakeScreen(), a11y=FakeAccessibility(), exclude_rect=fn)
    assert obs.exclude_rect is fn
