"""SkillLibrary: front matter parsing and matching."""
from __future__ import annotations

from pathlib import Path

from voice_agent.skills import Skill, SkillLibrary, parse_front_matter, parse_skill


def write(d: Path, name: str, text: str) -> None:
    (d / name).write_text(text, encoding="utf-8")


def test_parse_inline_lists():
    s = parse_skill('---\nname: Morning Routine\ntriggers: [good morning, "start my day"]\napps: Mail, Calendar\n---\n1. Open Calendar.\n')
    assert s.name == "Morning Routine"
    assert s.triggers == ["good morning", "start my day"]
    assert s.apps == ["Mail", "Calendar"]
    assert s.body == "1. Open Calendar."


def test_parse_block_lists_and_comments():
    meta, body = parse_front_matter("---\n# comment\nname: x\ntriggers:\n  - one\n  - 'two'\n---\nbody")
    assert meta == {"name": "x", "triggers": ["one", "two"]} and body == "body"


def test_no_front_matter():
    s = parse_skill("Just do the thing.", default_name="thing")
    assert s.name == "thing" and s.triggers == [] and s.body == "Just do the thing."


def test_unclosed_front_matter_is_body():
    s = parse_skill("---\nname: x\nno end", default_name="d")
    assert s.name == "d" and "name: x" in s.body


def test_library_load_match_get(tmp_path):
    write(tmp_path, "morning.md", "---\nname: morning routine\ntriggers: [good morning, start my day]\n---\nCheck mail.")
    write(tmp_path, "standup_notes.md", "Open Notes and make a standup note.")
    write(tmp_path, "ignored.txt", "not a skill")
    lib = SkillLibrary(tmp_path)
    skills = lib.load()
    assert sorted(s.name for s in skills) == ["morning routine", "standup notes"]
    assert lib.match("Good morning!").name == "morning routine"
    assert lib.match("hey, START my day please").name == "morning routine"
    assert lib.match("run my morning routine").name == "morning routine"
    assert lib.match("Run standup notes now").name == "standup notes"
    assert lib.match("run the standup notes skill").name == "standup notes"
    assert lib.match("what's on my screen") is None
    assert lib.match("") is None
    assert lib.get("Morning Routine").name == "morning routine"
    assert lib.get("my morning routine").name == "morning routine"
    assert lib.get("standup notes skill").name == "standup notes"
    assert lib.get("nope") is None and lib.get(None) is None


def test_longest_trigger_wins(tmp_path):
    lib = SkillLibrary(tmp_path)
    lib.add(Skill("short", ["email"], "a", []))
    lib.add(Skill("long", ["email my boss"], "b", []))
    assert lib.match("please email my boss the report").name == "long"
    assert lib.match("email Sam").name == "short"


def test_trigger_whole_words(tmp_path):
    lib = SkillLibrary(tmp_path)
    lib.add(Skill("hi", ["hi"], "x", []))
    assert lib.match("this is it") is None
    assert lib.match("hi there") is not None


def test_missing_dir(tmp_path):
    lib = SkillLibrary(tmp_path / "nope")
    assert lib.load() == [] and lib.all() == []
