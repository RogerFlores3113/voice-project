import io

import pytest
from PIL import Image

from voice_agent.config import Config, ScreenConfig
from voice_agent.events import EventBus
from voice_agent.models import UIElement
from voice_agent.screen import NullAccessibility, make_observer
from voice_agent.screen.fake import FakeAccessibility, FakeScreen
from voice_agent.screen.marks import place_label
from voice_agent.screen.observer import (
    Observer,
    clip_bbox,
    normalize_elements,
    reading_order,
    scaled_size,
)


def png(size, color="white"):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def el(i, bbox, label="x", role="button"):
    return UIElement(id=i, role=role, label=label, bbox=bbox)


def decode(b):
    return Image.open(io.BytesIO(b)).convert("RGB")


def test_scaled_size():
    assert scaled_size((2880, 1800), 1280) == (1280, 800)
    assert scaled_size((1440, 900), 1280) == (1280, 800)
    assert scaled_size((900, 1440), 1280) == (800, 1280)
    assert scaled_size((1000, 600), 1280) == (1000, 600)  # never upscales
    assert scaled_size((1000, 600), 0) == (1000, 600)


async def test_retina_downscale_and_sizes():
    screen = FakeScreen(png((2880, 1800)), size=(1440, 900))
    obs = await Observer(screen, None, ScreenConfig(draw_marks=False)).observe()
    assert obs.screen_size == (1440, 900)
    assert obs.image_size == (1280, 800)
    assert decode(obs.screenshot_png).size == (1280, 800)


async def test_retina_scale_recorded_and_small_screen_not_upscaled():
    screen = FakeScreen(png((2560, 1600)), size=(1280, 800))
    o = Observer(screen, None, ScreenConfig(max_image_side=1600, draw_marks=False))
    obs = await o.observe()
    assert o.last_scale == 2.0
    assert obs.image_size == (1600, 1000)
    screen2 = FakeScreen(png((1024, 768)), size=(1024, 768))
    obs2 = await Observer(screen2, None, ScreenConfig()).observe()
    assert obs2.image_size == (1024, 768)


async def test_screen_size_failure_falls_back_to_capture_size():
    class BadSize(FakeScreen):
        def size(self):
            raise RuntimeError("no display")

    obs = await Observer(BadSize(png((800, 600)), size=(1, 1)), None, ScreenConfig()).observe()
    assert obs.screen_size == (800, 600)


async def test_marks_change_pixels_at_mapped_location():
    a11y = FakeAccessibility("Mail", "New Message", [el(1, (700, 400, 100, 40), "Send")])
    screen = FakeScreen(png((2880, 1800)), size=(1440, 900))
    plain = await Observer(screen, a11y, ScreenConfig(draw_marks=False)).observe()
    marked = await Observer(screen, a11y, ScreenConfig(draw_marks=True)).observe()
    assert plain.elements == marked.elements
    a, b = decode(plain.screenshot_png), decode(marked.screenshot_png)
    assert a.tobytes() != b.tobytes()
    # element top-left (700, 400) pt -> image px (700*1280/1440, 400*800/900) = (622, 356)
    tag = b.crop((622, 356, 634, 366))
    assert tag.getextrema() != ((255, 255),) * 3
    # far from any element nothing is drawn
    assert b.crop((10, 10, 200, 200)).getextrema() == ((255, 255),) * 3
    assert marked.frontmost_app == "Mail" and marked.window_title == "New Message"


async def test_reading_order_and_renumbering():
    # given out of order, ids arbitrary; second row has slight y jitter
    els = [
        el(9, (500, 102, 80, 20), "C"),
        el(3, (100, 100, 80, 24), "A"),
        el(7, (300, 105, 80, 20), "B"),
        el(1, (100, 200, 80, 20), "D"),
        el(2, (50, 300, 80, 20), "E"),
    ]
    obs = await Observer(FakeScreen(png((1440, 900))), FakeAccessibility("X", None, els),
                         ScreenConfig()).observe()
    assert [e.label for e in obs.elements] == ["A", "B", "C", "D", "E"]
    assert [e.id for e in obs.elements] == [1, 2, 3, 4, 5]


def test_reading_order_row_tolerance_separates_rows():
    rows = reading_order([el(1, (300, 100, 50, 20), "r1b"), el(2, (10, 125, 50, 20), "r2a"),
                          el(3, (10, 101, 50, 20), "r1a")])
    assert [e.label for e in rows] == ["r1a", "r1b", "r2a"]


async def test_offscreen_and_zero_size_dropped_and_partial_clipped():
    els = [
        el(1, (100, 100, 50, 20), "ok"),
        el(2, (2000, 100, 50, 20), "right of screen"),
        el(3, (100, -80, 50, 40), "above screen"),
        el(4, (100, 300, 0, 20), "zero width"),
        el(5, (1420, 500, 60, 20), "partly off"),
        el(6, (-30, 600, 60, 20), "partly left"),
    ]
    obs = await Observer(FakeScreen(png((1440, 900))), FakeAccessibility("X", None, els),
                         ScreenConfig()).observe()
    labels = [e.label for e in obs.elements]
    assert labels == ["ok", "partly off", "partly left"]
    assert obs.elements[1].bbox == (1420, 500, 20, 20)
    assert obs.elements[2].bbox == (0, 600, 30, 20)


def test_clip_bbox_and_max_elements_and_dedupe():
    assert clip_bbox((10, 10, 5, 5), (100, 100)) == (10, 10, 5, 5)
    assert clip_bbox((100, 10, 5, 5), (100, 100)) is None
    els = [el(i, (10 * i, 10, 5, 5), f"e{i}") for i in range(1, 8)] + [el(99, (10, 10, 5, 5), "e1")]
    out = normalize_elements(els, (1000, 1000), max_elements=3)
    assert [e.label for e in out] == ["e1", "e2", "e3"]
    assert [e.id for e in out] == [1, 2, 3]


async def test_a11y_failure_degrades_with_one_notice():
    class Broken(FakeAccessibility):
        def snapshot(self, max_elements=300):
            raise RuntimeError("AX timeout")

    bus = EventBus()
    o = Observer(FakeScreen(png((1440, 900))), Broken("Slack", "general"), ScreenConfig(), bus=bus)
    obs1 = await o.observe()
    obs2 = await o.observe()
    assert obs1.elements == [] and obs2.elements == []
    assert obs1.frontmost_app == "Slack"
    notices = bus.of_type("notice")
    assert len(notices) == 1
    assert "AX timeout" in notices[0].data["message"]


async def test_frontmost_failure_is_tolerated():
    class NoFront(FakeAccessibility):
        def frontmost(self):
            raise OSError("boom")

    obs = await Observer(FakeScreen(png((1440, 900))), NoFront(elements=[el(1, (1, 1, 10, 10))]),
                         ScreenConfig()).observe()
    assert obs.frontmost_app is None and len(obs.elements) == 1


async def test_unavailable_a11y_notice_once_and_disabled_config():
    bus = EventBus()
    null = NullAccessibility("Accessibility permission not granted: System Settings")
    o = Observer(FakeScreen(png((1440, 900))), null, ScreenConfig(), bus=bus)
    await o.observe()
    await o.observe()
    msgs = [e.data["message"] for e in bus.of_type("notice")]
    assert len(msgs) == 1 and "permission not granted" in msgs[0]

    bus2 = EventBus()
    a11y = FakeAccessibility("X", None, [el(1, (1, 1, 10, 10))])
    obs = await Observer(FakeScreen(png((1440, 900))), a11y, ScreenConfig(use_accessibility=False),
                         bus=bus2).observe()
    assert obs.elements == [] and obs.frontmost_app == "X"
    assert bus2.of_type("notice") == []


async def test_max_elements_from_config():
    els = [el(i, (10 * i, 10, 5, 5)) for i in range(1, 50)]
    obs = await Observer(FakeScreen(png((1440, 900))), FakeAccessibility(elements=els),
                         ScreenConfig(max_elements=10)).observe()
    assert len(obs.elements) == 10


def test_make_observer_uses_given_parts():
    cfg = Config()
    s, a = FakeScreen(), FakeAccessibility()
    o = make_observer(cfg, screen=s, a11y=a)
    assert o.screen is s and o.a11y is a and o.cfg is cfg.screen


def test_place_label_avoids_overlap():
    placed = []
    r1 = place_label((100, 100, 200, 120), (20, 14), placed, (1280, 800))
    placed.append(r1)
    r2 = place_label((100, 100, 180, 118), (20, 14), placed, (1280, 800))
    assert r1 == (100, 100, 120, 114)
    assert r2 != r1
    # clamped inside the image
    r3 = place_label((1275, 795, 1280, 800), (20, 14), [], (1280, 800))
    assert r3[2] <= 1280 and r3[3] <= 800


def test_observer_never_writes_files(tmp_path, monkeypatch):
    import builtins

    monkeypatch.chdir(tmp_path)
    real_open = builtins.open

    def guarded(file, mode="r", *a, **k):
        if any(m in mode for m in "wax"):
            raise AssertionError(f"observer opened {file!r} for writing")
        return real_open(file, mode, *a, **k)

    monkeypatch.setattr(builtins, "open", guarded)
    import asyncio

    obs = asyncio.run(Observer(FakeScreen(png((400, 300))),
                               FakeAccessibility(elements=[el(1, (5, 5, 50, 20))]), ScreenConfig()).observe())
    assert obs.screenshot_png and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("bad", [None])
async def test_no_a11y_object(bad):
    obs = await Observer(FakeScreen(png((300, 200))), bad, ScreenConfig()).observe()
    assert obs.elements == [] and obs.frontmost_app is None
