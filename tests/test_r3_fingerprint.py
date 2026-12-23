"""Round 3 (ML N1): a blinking caret must not count as a screen change, a typed character must.

The focused element (and any secure field) is painted flat before the 64x40 thumbnail is hashed;
its contents take part through the AX value instead.
"""
from __future__ import annotations

import io

import pytest
from PIL import Image, ImageDraw

from stub_ollama import mock_transport
from voice_agent.actions.fake import RecordingExecutor
from voice_agent.agent import Agent
from voice_agent.audio.fake import RecordingTTS
from voice_agent.brain import make_brain
from voice_agent.config import Config
from voice_agent.events import EventBus
from voice_agent.models import UIElement
from voice_agent.safety.gate import SafetyGate
from voice_agent.screen import make_observer
from voice_agent.screen.observer import FINGERPRINT_SIZE, fingerprint
from voice_agent.screen.scenes import scene

FIELD = (200, 100, 400, 30)  # x, y, w, h in screen points


def base(scale: int = 1, size: tuple[int, int] = (800, 500)) -> Image.Image:
    img = Image.new("RGB", (size[0] * scale, size[1] * scale), (240, 240, 240))
    x, y, w, h = (v * scale for v in FIELD)
    ImageDraw.Draw(img).rectangle((x, y, x + w, y + h), outline=(0, 0, 0))
    return img


def with_caret(img: Image.Image, x_pt: int, scale: int) -> Image.Image:
    out = img.copy()
    ImageDraw.Draw(out).line((x_pt * scale, (FIELD[1] + 6) * scale, x_pt * scale, (FIELD[1] + 24) * scale),
                             fill=(0, 0, 0), width=scale)
    return out


def field(**kw) -> UIElement:
    return UIElement(**{"id": 1, "role": "text field", "label": "To", "bbox": FIELD, **kw})


def test_thumbnail_back_to_64x40():
    assert FINGERPRINT_SIZE == (64, 40)


@pytest.mark.parametrize("scale", [1, 2])
def test_caret_in_the_focused_field_never_flips_the_fingerprint(scale):
    img = base(scale)
    els = [field(focused=True, value="")]
    fp = fingerprint(img, els, scale=(scale, scale))
    flips = [x for x in range(FIELD[0] + 2, FIELD[0] + FIELD[2] - 2, 3)
             if fingerprint(with_caret(img, x, scale), els, scale=(scale, scale)) != fp]
    assert flips == []


def test_caret_in_an_unfocused_field_rarely_flips_at_64x40():
    """No AX focus (e.g. web content without a tree): the small thumbnail keeps flips rare."""
    img = base(size=(1280, 831))  # observer images are downscaled to about 1280 wide
    els = [field(focused=False)]
    fp = fingerprint(img, els)
    xs = range(FIELD[0] + 2, FIELD[0] + FIELD[2] - 2, 2)
    flips = sum(fingerprint(with_caret(img, x, 1), els) != fp for x in xs)
    assert flips / len(xs) < 0.15


def test_typed_character_still_changes_through_the_value_hash():
    img = base()
    fp = fingerprint(img, [field(focused=True, value="")])
    assert fingerprint(img, [field(focused=True, value="s")]) != fp


def test_secure_field_is_masked_and_its_value_ignored():
    img = base()
    pw = field(label="Password", secure=True, focused=True)
    fp = fingerprint(img, [pw])
    dots = img.copy()
    ImageDraw.Draw(dots).text((FIELD[0] + 10, FIELD[1] + 8), "••••••", fill=(0, 0, 0))
    assert fingerprint(dots, [pw.model_copy(update={"value": "abc"})]) == fp


def test_change_outside_the_focused_field_still_counts():
    img = base()
    els = [field(focused=True)]
    other = img.copy()
    ImageDraw.Draw(other).rectangle((500, 300, 700, 450), fill=(20, 20, 20))
    assert fingerprint(other, els) != fingerprint(img, els)


def test_tiny_and_empty_boxes_do_not_crash():
    img = base()
    fingerprint(img, [field(focused=True, bbox=(5, 5, 0, 0)), field(id=2, secure=True, bbox=(9, 9, 1, 1))],
                scale=(0.5, 0.5))


# ---- the whole agent: ml.md's caret script, with the To field focused --------------------------
class _FocusedA11y:
    """Wraps a scene's accessibility: the To field is focused and holds `value`."""

    def __init__(self, inner):
        self.inner = inner
        self.value = ""
        self.available = True

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def frontmost(self):
        return self.inner.frontmost()

    def snapshot(self, max_elements: int = 300):
        out = []
        for e in self.inner.snapshot(max_elements):
            if e.label == "To":
                e = e.model_copy(update={"focused": True, "value": self.value})
            out.append(e)
        return out


class _TypingExecutor(RecordingExecutor):
    def __init__(self, a11y: _FocusedA11y):
        super().__init__()
        self.a11y = a11y

    async def run(self, action, point=None, point2=None):
        if action.kind == "type":
            self.a11y.value += action.text or ""
        return await super().run(action, point, point2)


def _caret_frames(screen):
    png = screen.capture_png()
    im = Image.open(io.BytesIO(png)).convert("RGB")
    on = im.copy()
    ImageDraw.Draw(on).line((420, 124, 420, 140), fill=(0, 0, 0), width=1)  # ml.md's caret
    buf = io.BytesIO()
    on.save(buf, "PNG")
    frames = [png, buf.getvalue()]
    n = {"i": 0}

    def cap():
        n["i"] += 1
        return frames[n["i"] % 2]

    screen.capture_png = cap


async def _run(script):
    cfg = Config()
    cfg.agent.dry_run = True
    cfg.agent.settle_ms = 0
    transport, rec = mock_transport(script, models=["qwen3-vl:8b"])
    brain = make_brain(cfg, transport=transport)
    screen, a11y = scene("mail_compose")
    _caret_frames(screen)
    focused = _FocusedA11y(a11y)
    observer = make_observer(cfg, screen, focused)
    agent = Agent(cfg, brain, observer, _TypingExecutor(focused), SafetyGate(cfg.safety), EventBus(),
                  RecordingTTS(), None)
    res = await agent.handle_utterance("put the cursor in the To field")
    return res, rec


def _last_steps(rec) -> str:
    msg = rec.requests[-1]["json"]["messages"][-1]["content"]
    return msg[msg.find("Steps so far"):]


@pytest.mark.parametrize("mode", ["same", "alternate"])
async def test_noop_steps_read_unchanged_with_a_blinking_caret(mode):
    if mode == "same":
        script = [{"thought": "click To", "action": {"kind": "click", "element": 6}}] * 8
    else:
        script = [{"thought": "a", "action": {"kind": "click", "element": 6}},
                  {"thought": "b", "action": {"kind": "click", "element": 8}}] * 13
    res, rec = await _run(script)
    assert res.turn.status == "failed"
    assert "stuck" in res.spoken[-1]
    assert len(res.turn.steps) <= 6
    steps = _last_steps(rec)
    assert "screen changed" not in steps


async def test_typed_character_reads_changed_with_a_blinking_caret():
    script = [{"thought": "type", "action": {"kind": "type", "text": "s"}},
              {"thought": "done", "action": {"kind": "done", "text": "Done."}}]
    res, rec = await _run(script)
    assert res.turn.status == "done"
    assert "screen changed" in _last_steps(rec)
