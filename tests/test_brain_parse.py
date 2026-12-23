"""parse_decision: tolerant JSON extraction and model-drift mapping."""
from __future__ import annotations

import pytest

from voice_agent.brain.parse import ParseError, parse_decision, parse_keys


def test_clean_json():
    d = parse_decision('{"thought": "send button", "action": {"kind": "click", "element": 14, "reason": "send it", "risk": "high"}}')
    assert d.thought == "send button"
    assert d.action.kind == "click" and d.action.element == 14
    assert d.action.reason == "send it" and d.action.risk == "high"


def test_code_fence_and_prose():
    text = 'Sure! Here is my answer:\n```json\n{"thought": "t", "action": {"kind": "say", "text": "Hello"}}\n```\nHope that helps.'
    d = parse_decision(text)
    assert d.action.kind == "say" and d.action.text == "Hello"


def test_trailing_prose_without_fence():
    d = parse_decision('{"thought": "x", "action": {"kind": "done", "text": "All set."}} I am done now.')
    assert d.action.kind == "done" and d.action.text == "All set."


def test_think_block_is_ignored():
    d = parse_decision('<think>{"kind": "click"} maybe</think>{"thought": "", "action": {"kind": "key", "keys": ["cmd", "n"]}}')
    assert d.action.kind == "key" and d.action.keys == ["cmd", "n"]


def test_single_quotes_and_trailing_comma():
    d = parse_decision("{'thought': 'ok', 'action': {'kind': 'type', 'text': 'hi there', 'element': 3,},}")
    assert d.action.kind == "type" and d.action.text == "hi there" and d.action.element == 3


def test_python_literals():
    d = parse_decision("{'thought': 'x', 'action': {'kind': 'click', 'element': 2, 'risk': None}}")
    assert d.action.risk == "none"


def test_missing_action_wrapper():
    d = parse_decision('{"kind": "click", "element": 5, "thought": "the OK button"}')
    assert d.action.kind == "click" and d.action.element == 5 and d.thought == "the OK button"


def test_action_as_string_with_top_level_fields():
    d = parse_decision('{"thought": "t", "action": "click", "element_id": 7}')
    assert d.action.kind == "click" and d.action.element == 7


def test_coordinate_list():
    d = parse_decision('{"action": "click", "coordinate": [500, 250]}')
    assert (d.action.x, d.action.y) == (500, 250) and d.action.element is None


def test_coordinate_dict_and_strings():
    d = parse_decision('{"action": {"kind": "click", "point": {"x": "12", "y": "34.5"}}}')
    assert (d.action.x, d.action.y) == (12, 34.5)


def test_bbox_becomes_center():
    d = parse_decision('{"action": {"kind": "click", "bbox": [100, 100, 200, 300]}}'.replace("bbox", "coordinates"))
    assert (d.action.x, d.action.y) == (150, 200)


def test_element_as_string():
    d = parse_decision('{"action": {"kind": "click", "element": "[14]"}}')
    assert d.action.element == 14


@pytest.mark.parametrize("raw,expected", [
    ("cmd+c", ["cmd", "c"]),
    ("Command+Shift+4", ["command", "shift", "4"]),
    ("ctrl c", ["ctrl", "c"]),
    ("cmd-v", ["cmd", "v"]),
    ("enter", ["enter"]),
    (["cmd", "shift", "t"], ["cmd", "shift", "t"]),
    (["cmd+c"], ["cmd", "c"]),
    ("-", ["-"]),
])
def test_parse_keys(raw, expected):
    assert parse_keys(raw) == expected


def test_keys_string_in_action():
    d = parse_decision('{"action": {"kind": "key", "keys": "cmd+c"}}')
    assert d.action.keys == ["cmd", "c"]


@pytest.mark.parametrize("kind,expected", [
    ("press", "key"), ("hotkey", "key"), ("open", "open_app"), ("launch", "open_app"),
    ("answer", "say"), ("respond", "say"), ("finish", "done"), ("complete", "done"),
    ("left_click", "click"), ("doubleclick", "double_click"), ("right-click", "right_click"),
    ("navigate", "open_url"), ("question", "ask"), ("Type", "type"), ("CLICK", "click"),
])
def test_kind_synonyms(kind, expected):
    fields = {
        "key": '"keys": ["enter"]', "open_app": '"text": "Safari"', "say": '"text": "hi"',
        "done": '"text": "ok"', "click": '"element": 1', "double_click": '"element": 1',
        "right_click": '"element": 1', "open_url": '"text": "https://example.com"',
        "ask": '"text": "which one?"', "type": '"text": "x"',
    }[expected]
    d = parse_decision(f'{{"action": {{"kind": "{kind}", {fields}}}}}')
    assert d.action.kind == expected


def test_press_with_key_field():
    d = parse_decision('{"action": {"kind": "press", "key": "Return"}}')
    assert d.action.kind == "key" and d.action.keys == ["return"]


def test_open_with_url_becomes_open_url():
    d = parse_decision('{"action": {"kind": "open", "text": "https://news.ycombinator.com"}}')
    assert d.action.kind == "open_url"
    d2 = parse_decision('{"action": {"kind": "open", "app": "Mail"}}')
    assert d2.action.kind == "open_app" and d2.action.text == "Mail"


def test_say_with_message_field():
    d = parse_decision('{"thought": "", "action": {"kind": "answer", "message": "Your inbox is empty."}}')
    assert d.action.kind == "say" and d.action.text == "Your inbox is empty."


def test_scroll_direction():
    d = parse_decision('{"action": {"kind": "scroll", "direction": "up", "amount": 3}}')
    assert d.action.amount == -3
    d2 = parse_decision('{"action": {"kind": "scroll_down"}}')
    assert d2.action.kind == "scroll" and d2.action.amount == 5


def test_wait_seconds():
    d = parse_decision('{"action": {"kind": "sleep", "seconds": 1.5}}')
    assert d.action.kind == "wait" and d.action.amount == 1500


def test_drag_from_to():
    d = parse_decision('{"action": {"kind": "drag", "from": [1, 2], "to": [30, 40]}}')
    assert (d.action.x, d.action.y, d.action.x2, d.action.y2) == (1, 2, 30, 40)


def test_risk_mapping():
    assert parse_decision('{"action": {"kind": "click", "element": 1, "risk": "MEDIUM"}}').action.risk == "low"
    assert parse_decision('{"action": {"kind": "click", "element": 1, "risk": "critical"}}').action.risk == "high"
    assert parse_decision('{"action": {"kind": "click", "element": 1, "risk": "weird"}}').action.risk == "none"


def test_actions_list_takes_first():
    d = parse_decision('{"thought": "t", "actions": [{"kind": "click", "element": 1}, {"kind": "click", "element": 2}]}')
    assert d.action.element == 1


def test_truncated_json_is_closed():
    d = parse_decision('{"thought": "t", "action": {"kind": "click", "element": 9')
    assert d.action.element == 9


@pytest.mark.parametrize("bad", [
    "", "   ", "I will click the send button.", "[1, 2, 3]",
    '{"thought": "no action here"}',
    '{"action": {"kind": "teleport", "element": 1}}',
    '{"action": {"kind": "type"}}',
    '{"action": {"kind": "key"}}',
    '{"action": {"kind": "say"}}',
    '{"action": {"kind": "drag", "x": 1, "y": 2}}',
])
def test_parse_errors(bad):
    with pytest.raises(ParseError):
        parse_decision(bad)


def test_done_without_text_is_ok():
    d = parse_decision('{"action": {"kind": "done"}}')
    assert d.action.kind == "done"
