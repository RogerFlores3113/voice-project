"""`voice-agent demo`: one scripted turn with no side effects on the machine.

Uses a scripted in-process stand-in for Ollama (no network), the fake "mail_compose" scene
(no real screen), a RecordingExecutor (no input events), a printing TTS (no audio) and an
auto-"no" confirmer. Nothing is written to disk.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

DEFAULT_UTTERANCE = "Reply to Sam that I'm running five minutes late, and send it."

#: What the scripted "model" answers, one entry per brain call (the last one repeats).
DEMO_SCRIPT: list[dict[str, Any]] = [
    {"thought": "The compose window is open with the body focused. I'll write the reply.",
     "action": {"kind": "type", "text": "Hi Sam, I'm running about five minutes late. See you soon!",
                "reason": "write the reply in the message body", "risk": "low"}},
    {"thought": "The reply is written. Sending is outward, so it needs the user's yes.",
     "action": {"kind": "key", "keys": ["cmd", "enter"], "reason": "send the email", "risk": "high"}},
    {"thought": "The user declined sending. Stop and tell them.",
     "action": {"kind": "say", "text": "I wrote the reply to Sam but didn't send it, since you said no.",
                "reason": "report back"}},
]


class ScriptedOllamaClient:
    """Duck-typed stand-in for ``brain.ollama.OllamaClient``: scripted replies, no network."""

    def __init__(self, script: list[dict[str, Any]] | None = None, models: list[str] | None = None) -> None:
        self.script = list(script or DEMO_SCRIPT)
        self.models = list(models or ["qwen3-vl:8b"])
        self.requests: list[dict[str, Any]] = []
        self.host = "stub://scripted"

    async def chat(self, model: str, messages: list[dict[str, Any]], images: list[bytes] | None = None,
                   format_schema: dict[str, Any] | None = None, options: dict[str, Any] | None = None,
                   keep_alive: str | None = None, **_: Any) -> str:
        n_images = len(images or []) + sum(len(m.get("images") or []) for m in messages if isinstance(m, dict))
        self.requests.append({"model": model, "n_messages": len(messages), "n_images": n_images,
                              "schema": format_schema is not None})
        reply = self.script[min(len(self.requests) - 1, len(self.script) - 1)]
        return json.dumps(reply)

    async def list_models(self) -> list[str]:
        return list(self.models)

    async def ensure_model(self, name: str) -> None:
        return None

    async def aclose(self) -> None:
        return None


class _ScriptedBrain:
    """Fallback when the brain package is not importable: same script, parsed directly."""

    def __init__(self, script: list[dict[str, Any]]) -> None:
        self.script = script
        self.calls = 0

    async def decide(self, obs: Any, conversation: Any, turn: Any, skill_text: str | None = None) -> Any:
        from voice_agent.models import Decision

        d = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        return Decision.model_validate(d)


class _MiniObserver:
    def __init__(self, screen: Any, a11y: Any) -> None:
        self.screen, self.a11y = screen, a11y

    async def observe(self) -> Any:
        from voice_agent.models import Observation

        app, title = self.a11y.frontmost()
        size = self.screen.size()
        return Observation(screenshot_png=self.screen.capture_png(), screen_size=size, image_size=size,
                           frontmost_app=app, window_title=title, elements=self.a11y.snapshot())


class _AutoNoConfirmer:
    def __init__(self, bus: Any, tts: Any) -> None:
        self.bus, self.tts, self.n = bus, tts, 0

    async def ask(self, prompt: str) -> bool:
        self.n += 1
        rid = f"demo-{self.n}"
        self.bus.emit("confirm_request", id=rid, prompt=prompt)
        await self.tts.speak(prompt)
        self.bus.emit("confirm_result", id=rid, approved=False, via="demo")
        return False

    async def __call__(self, prompt: str) -> bool:
        return await self.ask(prompt)

    def resolve(self, request_id: str, approved: bool, via: str = "overlay") -> bool:
        return False

    def cancel_all(self) -> None:
        return None


def _scene() -> tuple[Any, Any, str]:
    try:
        from voice_agent.screen.scenes import scene
        screen, a11y = scene("mail_compose")
        return screen, a11y, "mail_compose scene"
    except Exception:
        from voice_agent.models import UIElement
        from voice_agent.screen.fake import FakeAccessibility, FakeScreen

        els = [UIElement(id=1, role="text field", label="To", bbox=(100, 120, 600, 28), app="Mail"),
               UIElement(id=2, role="text field", label="Subject", bbox=(100, 160, 600, 28), app="Mail"),
               UIElement(id=3, role="text area", label="Message body", bbox=(100, 200, 800, 400), app="Mail",
                         focused=True),
               UIElement(id=4, role="button", label="Send", bbox=(860, 70, 60, 30), app="Mail")]
        return FakeScreen(), FakeAccessibility("Mail", "Re: Lunch", els), "blank fake screen"


async def run_demo_async(out: Callable[[str], Any] = print, utterance: str = DEFAULT_UTTERANCE,
                         script: list[dict[str, Any]] | None = None) -> int:
    from voice_agent.actions.fake import RecordingExecutor
    from voice_agent.audio.fake import RecordingTTS
    from voice_agent.config import Config
    from voice_agent.events import EventBus

    script = script or DEMO_SCRIPT
    cfg = Config()  # defaults only: never reads or writes the user's config
    cfg.agent.dry_run = True
    cfg.agent.settle_ms = 0
    cfg.ui.overlay = cfg.ui.menubar = False

    class PrintingTTS(RecordingTTS):
        async def speak(self, text: str) -> None:
            await super().speak(text)
            out(f"  [speaks] {text}")

    bus = EventBus()
    tts = PrintingTTS()
    executor = RecordingExecutor()
    screen, a11y, scene_name = _scene()
    client = ScriptedOllamaClient(script)

    try:
        from voice_agent.brain import Brain
        brain: Any = Brain(cfg, client)
        brain_name = "Brain + scripted Ollama stand-in"
    except ImportError:
        brain = _ScriptedBrain(script)
        brain_name = "scripted brain (brain package not installed)"
    try:
        from voice_agent.screen import make_observer
        observer: Any = make_observer(cfg, screen, a11y)
    except ImportError:
        observer = _MiniObserver(screen, a11y)

    async def auto_no(_timeout: float | None = None) -> str:
        out("  [hears] no")
        return "no"

    try:
        from voice_agent.confirm_broker import ConfirmationBroker
        confirmer: Any = ConfirmationBroker(bus, tts, auto_no, 3.0)
    except ImportError:
        confirmer = _AutoNoConfirmer(bus, tts)
    try:
        from voice_agent.agent import Agent
        from voice_agent.safety.gate import SafetyGate
    except ImportError as e:
        out(f"demo unavailable: {e}")
        return 3
    agent = Agent(cfg, brain, observer, executor, SafetyGate(cfg.safety), bus, tts, confirmer)

    out(f"voice-agent demo ({scene_name}; {brain_name}; dry run, no side effects)")
    out(f'You: "{utterance}"')
    result = await asyncio.wait_for(agent.handle_utterance(utterance), timeout=60)
    turn = result.turn
    from voice_agent.cli import step_seconds, step_timing_text

    out("\nStep trace:")
    for s, secs in zip(turn.steps, step_seconds(turn)):
        took = step_timing_text(s, secs)
        out(f"  {s.index:>2}. {s.action.summary():<40} verdict={s.verdict.decision:<7} outcome={s.outcome or '-'}"
            + (f"  ({took})" if took else ""))
        if s.action.reason:
            out(f"      why: {s.action.reason}")
        if s.verdict.decision == "confirm" and s.verdict.prompt:
            out(f"      asked: {s.verdict.prompt}")
    out(f"\nExecuted (recorded, not performed): {', '.join(executor.kinds) or 'nothing'}")
    out(f"Spoken: {len(tts.spoken)} line(s); model calls: {len(client.requests) if brain_name.startswith('Brain') else brain.calls}")
    out(f"Turn status: {turn.status}" + (f"; reply: {turn.reply}" if turn.reply else ""))
    return 0 if turn.status in ("done", "awaiting_reply") else 1


def run_demo(out: Callable[[str], Any] = print, utterance: str = DEFAULT_UTTERANCE) -> int:
    return asyncio.run(run_demo_async(out, utterance))
