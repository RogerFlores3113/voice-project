"""Round 1 (model loop): Qwen2.5-VL geometry, out-of-range coordinates, target descriptions,
app-name normalization and the open_app/open_url parser fixes."""
from __future__ import annotations

import pytest

from voice_agent.brain.grounding import (
    GroundingError,
    describe_target,
    ground,
    model_image_size,
    normalize_app_name,
    smart_resize,
)
from voice_agent.brain.parse import parse_decision
from voice_agent.models import Action, Observation, UIElement


@pytest.mark.parametrize("size, seen", [((1280, 831), (1232, 784)), ((1280, 832), (1232, 784)),
                                        ((1280, 800), (1260, 784)), ((560, 420), (560, 420))])
def test_smart_resize_matches_qwen25(size, seen):
    w, h = smart_resize(*size)
    assert (w, h) == seen and w % 28 == 0 and h % 28 == 0 and w * h <= 1280 * 28 * 28


def test_model_image_size_only_changes_pixels_mode():
    assert model_image_size((1280, 831), "pixels") == (1232, 784)
    assert model_image_size((1280, 831), "norm1000") == (1280, 831)
    assert model_image_size((1280, 831), "element") == (1280, 831)


def test_retina_macbook_air_pixels_land_on_target():
    # 1512x982 pt screen, sent as 1280x831, which Qwen2.5-VL sees as 1232x784.
    send = UIElement(id=1, role="button", label="Send", bbox=(1440, 940, 40, 30))  # bottom-right
    obs = Observation(screen_size=(1512, 982), image_size=(1280, 831), elements=[send])
    cx, cy = send.center
    mx, my = cx * 1232 / 1512, cy * 784 / 982  # where the model sees the centre
    (x, y), _ = ground(Action(kind="click", x=round(mx), y=round(my)), obs, "pixels")
    assert abs(x - cx) <= 2 and abs(y - cy) <= 2
    assert obs.element_at(x, y) is send


def test_norm1000_point_out_of_range_is_fed_back():
    obs = Observation(screen_size=(1440, 900), image_size=(1280, 800))
    with pytest.raises(GroundingError, match="0..1000"):
        ground(Action(kind="click", x=1280, y=500), obs, "norm1000")


@pytest.fixture
def mail() -> Observation:
    return Observation(screen_size=(1440, 900), image_size=(1280, 800), elements=[
        UIElement(id=4, role="button", label="Send", bbox=(700, 60, 60, 24)),
        UIElement(id=7, role="text field", label="To", bbox=(200, 100, 400, 30)),
        UIElement(id=9, role="button", label="", bbox=(20, 20, 24, 24)),
    ])


def test_describe_target(mail):
    assert describe_target(Action(kind="click", element=4), mail) == 'button "Send"'
    assert describe_target(Action(kind="type", element=7, text="sam"), mail) == 'text field "To"'
    assert describe_target(Action(kind="type", text="sam"), mail) == "the focused field"
    assert describe_target(Action(kind="click", element=9), mail) == "button (no label)"
    assert describe_target(Action(kind="click", element=99), mail) == "element [99] (not on screen)"
    # coordinates resolve to the element under the point
    assert describe_target(Action(kind="click", x=508, y=80), mail, "norm1000") == 'button "Send"'
    assert describe_target(Action(kind="click", x=990, y=10), mail, "norm1000") == \
        "a spot at the top-right (no element there)"
    assert "outside the image" in describe_target(Action(kind="click", x=1500, y=10), mail, "norm1000")
    assert describe_target(Action(kind="key", keys=["enter"]), mail) == ""
    assert describe_target(Action(kind="scroll", amount=3), mail) == "the pointer position"


@pytest.mark.parametrize("raw, clean", [
    ("Mail.app", "Mail"), ("mail", "Mail"), ("/Applications/Visual Studio Code.app/", "Visual Studio Code"),
    ('"Safari"', "Safari"), ("system settings", "System Settings"), ("iTerm2", "iTerm2"),
    ("TextEdit.app", "TextEdit"),
])
def test_normalize_app_name(raw, clean):
    assert normalize_app_name(raw) == clean


def _act(kind: str, text: str) -> Action:
    return parse_decision(f'{{"thought": "", "action": {{"kind": "{kind}", "text": "{text}"}}}}').action


def test_explicit_open_app_is_never_rewritten_to_a_url():
    a = _act("open_app", "Mail.app")
    assert (a.kind, a.text) == ("open_app", "Mail")
    assert _act("open_app", "gmail.com").kind == "open_app"


def test_open_synonym_with_a_site_becomes_https_url():
    a = _act("open", "gmail.com")
    assert (a.kind, a.text) == ("open_url", "https://gmail.com")
    assert _act("launch", "www.youtube.com/watch").text == "https://www.youtube.com/watch"


def test_open_synonym_with_file_or_app_name_stays_open_app():
    assert _act("open", "Safari.app").kind == "open_app"
    assert _act("open", "notes.txt").kind == "open_app"


def test_open_url_gets_a_scheme():
    assert _act("open_url", "gmail.com").text == "https://gmail.com"
    assert _act("open_url", "https://example.com/a").text == "https://example.com/a"
    assert _act("open_url", "mailto:sam@example.com").text == "mailto:sam@example.com"


@pytest.mark.parametrize("risk, expected", [("High risk: sends email", "high"), ("CRITICAL", "high"),
                                            ("medium", "low"), ("Low", "low"), ("none", "none"),
                                            ("whatever", "none")])
def test_free_text_risk(risk, expected):
    d = parse_decision(f'{{"action": {{"kind": "click", "element": 1, "risk": "{risk}"}}}}')
    assert d.action.risk == expected
