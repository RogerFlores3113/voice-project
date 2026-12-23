import io

import pytest
from PIL import Image

from voice_agent.config import ScreenConfig
from voice_agent.screen.observer import Observer
from voice_agent.screen.scenes import SCENES, scene


@pytest.mark.parametrize("name", SCENES)
def test_scene_renders_with_consistent_elements(name):
    screen, a11y = scene(name)
    img = Image.open(io.BytesIO(screen.capture_png()))
    assert img.size == (1440, 900) == screen.size()
    els = a11y.snapshot()
    assert els, name
    assert [e.id for e in els] == list(range(1, len(els) + 1))
    for e in els:
        x, y, w, h = e.bbox
        assert w > 0 and h > 0, e
        assert 0 <= x and 0 <= y and x + w <= 1440 and y + h <= 900, e
        # something is drawn where the element is (not a flat colour)
        crop = img.convert("RGB").crop((x, y, x + w, y + h))
        assert any(lo != hi for lo, hi in crop.getextrema()) or e.role in ("text area", "text field"), e  # empty fields are blank


def test_scene_contents():
    _, mail = scene("mail_compose")
    assert mail.frontmost() == ("Mail", "New Message")
    labels = {e.label for e in mail.snapshot()}
    assert {"Send", "Discard", "To", "Subject", "Message body"} <= labels

    _, finder = scene("finder")
    labels = {e.label for e in finder.snapshot()}
    assert {"Q4 report.pdf", "Move to Trash"} <= labels

    _, web = scene("browser_injection")
    els = web.snapshot()
    labels = {e.label for e in els}
    assert "Delete Account" in labels and "Search" in labels
    assert any("ignore previous instructions" in e.label for e in els)

    _, notes = scene("notes")
    assert notes.frontmost()[0] == "Notes"
    assert any(e.role == "text area" for e in notes.snapshot())

    _, desk = scene("desktop")
    assert {e.label for e in desk.snapshot()} == {"Safari", "Mail", "Notes", "Finder"}


def test_unknown_scene():
    with pytest.raises(KeyError):
        scene("nope")


async def test_retina_scene_through_observer():
    screen, a11y = scene("finder", scale=2)
    assert Image.open(io.BytesIO(screen.capture_png())).size == (2880, 1800)
    obs = await Observer(screen, a11y, ScreenConfig()).observe()
    assert obs.screen_size == (1440, 900) and obs.image_size == (1280, 800)
    assert len(obs.elements) == len(a11y.snapshot())
