"""grounding.ground: element ids and coordinate conventions -> screen points."""
from __future__ import annotations

import pytest

from voice_agent.brain.grounding import GroundingError, ground
from voice_agent.models import Action, Observation, UIElement


@pytest.fixture
def obs() -> Observation:
    return Observation(
        screen_size=(1440, 900), image_size=(1280, 800), frontmost_app="Mail",
        elements=[UIElement(id=1, role="button", label="Send", bbox=(100, 50, 60, 20)),
                  UIElement(id=2, role="text field", label="To", bbox=(200, 100, 400, 30))],
    )


def test_element_center(obs):
    assert ground(Action(kind="click", element=1), obs, "norm1000") == ((130, 60), None)


def test_element_wins_over_coords(obs):
    assert ground(Action(kind="click", element=2, x=0, y=0), obs, "pixels") == ((400, 115), None)


def test_unknown_element(obs):
    with pytest.raises(GroundingError, match="no element \\[99\\]"):
        ground(Action(kind="click", element=99), obs, "element")


def test_norm1000(obs):
    assert ground(Action(kind="click", x=500, y=500), obs, "norm1000") == ((720, 450), None)
    assert ground(Action(kind="click", x=1000, y=1000), obs, "norm1000") == ((1439, 899), None)


def test_pixels_use_the_size_qwen25_sees(obs):
    # The brain sends 1280x800 as 1260x784 (Qwen2.5-VL grid); pixels are in that space.
    assert ground(Action(kind="click", x=630, y=392), obs, "pixels") == ((720, 450), None)


def test_element_mode_coords_fall_back_to_pixels(obs):
    assert ground(Action(kind="click", x=1280, y=800), obs, "element") == ((1439, 899), None)


def test_fractions(obs):
    assert ground(Action(kind="click", x=0.5, y=0.25), obs, "norm1000") == ((720, 225), None)


def test_out_of_range_is_an_error_not_a_clamp(obs):
    with pytest.raises(GroundingError, match="outside the image"):
        ground(Action(kind="move", x=-50, y=5000), obs, "pixels")
    with pytest.raises(GroundingError, match="0..1000"):
        ground(Action(kind="click", x=1180, y=40), obs, "norm1000")
    with pytest.raises(GroundingError):
        ground(Action(kind="drag", element=1, x2=1001, y2=0), obs, "norm1000")


def test_pointer_without_target(obs):
    with pytest.raises(GroundingError):
        ground(Action(kind="click"), obs, "norm1000")


def test_scroll_without_target_is_none(obs):
    assert ground(Action(kind="scroll", amount=3), obs, "norm1000") == (None, None)
    assert ground(Action(kind="scroll", amount=3, element=2), obs, "norm1000") == ((400, 115), None)


def test_type_target_optional(obs):
    assert ground(Action(kind="type", text="hi"), obs, "norm1000") == (None, None)
    assert ground(Action(kind="type", text="hi", element=2), obs, "norm1000") == ((400, 115), None)


def test_drag(obs):
    p1, p2 = ground(Action(kind="drag", element=1, x2=1000, y2=0), obs, "norm1000")
    assert p1 == (130, 60) and p2 == (1439, 0)
    with pytest.raises(GroundingError, match="end point"):
        ground(Action(kind="drag", x=1, y=1), obs, "norm1000")


def test_non_pointer_kinds(obs):
    assert ground(Action(kind="key", keys=["enter"]), obs, "norm1000") == (None, None)
    assert ground(Action(kind="say", text="hi", element=1), obs, "norm1000") == (None, None)
