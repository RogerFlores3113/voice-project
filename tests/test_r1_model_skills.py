"""Round 1 (model loop): skill triggers don't fire on negated or embedded mentions; hot reload."""
from __future__ import annotations

import os

import pytest

from voice_agent.skills import Skill, SkillLibrary


@pytest.fixture
def lib(tmp_path) -> SkillLibrary:
    lib = SkillLibrary(tmp_path)
    lib.add(Skill("inbox check", ["check my email"], "x", []))
    lib.add(Skill("morning routine", ["good morning", "start my day"], "x", []))
    lib.add(Skill("focus", ["focus"], "x", []))
    return lib


@pytest.mark.parametrize("utterance", [
    "don't check my email, just open Safari",
    "dont check my email",
    "do not check my email today",
    "never check my email without asking",
    "stop, good morning",
    "no need to check my email",
    "tell it not to check my email",
])
def test_negated_triggers_do_not_fire(lib, utterance):
    assert lib.match(utterance) is None


@pytest.mark.parametrize("utterance", [
    "say good morning to Sam on Slack",
    "what's the focus mode setting in this app?",
    "open Safari and check my email",
])
def test_embedded_mentions_do_not_fire(lib, utterance):
    assert lib.match(utterance) is None


@pytest.mark.parametrize("utterance, name", [
    ("check my email", "inbox check"),
    ("Please check my email.", "inbox check"),
    ("hey, can you check my email?", "inbox check"),
    ("I want to check my email", "inbox check"),
    ("Good morning!", "morning routine"),
    ("okay, good morning", "morning routine"),
    ("I don't know. Good morning!", "morning routine"),  # negation in another sentence
    ("check my email but don't reply", "inbox check"),    # negation after the trigger
    ("could you run my morning routine", "morning routine"),
    ("focus", "focus"),
])
def test_triggers_at_the_start_of_a_clause_fire(lib, utterance, name):
    assert lib.match(utterance).name == name


def test_skills_reload_when_files_change(tmp_path):
    (tmp_path / "a.md").write_text("---\nname: alpha\ntriggers: [do alpha]\n---\nA")
    lib = SkillLibrary(tmp_path)
    lib.load()
    lib.add(Skill("in code", ["code thing"], "c", []))
    assert lib.names() == ["alpha", "in code"]

    (tmp_path / "b.md").write_text("---\nname: beta\ntriggers: [do beta]\n---\nB")
    assert lib.match("do beta").name == "beta"           # new file picked up

    p = tmp_path / "a.md"
    p.write_text("---\nname: alpha\ntriggers: [do alpha now please]\n---\nA2 longer")
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    assert lib.get("alpha").body == "A2 longer"        # edit picked up

    (tmp_path / "b.md").unlink()
    assert lib.get("beta") is None                       # removal picked up
    assert lib.get("in code") is not None                # skills added in code survive reloads


def test_library_never_loaded_does_not_touch_disk(tmp_path):
    lib = SkillLibrary(tmp_path)
    (tmp_path / "a.md").write_text("A")
    assert lib.all() == []
