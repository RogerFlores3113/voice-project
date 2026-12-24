"""Runtime wiring with fakes: push-to-talk flow, barge-in, stop, supersede, fail-safe, server startup."""
from __future__ import annotations

import asyncio
import os
import stat
import threading

import httpx
import numpy as np
import pytest

from voice_agent.audio.fake import FakeAudioInput, FakeSTT, RecordingTTS
from voice_agent.config import Config
from voice_agent.events import EventBus
from voice_agent.models import Turn, TurnResult
from voice_agent.runtime import Runtime, choose_gui

SPEECH = np.full(16000, 0.1, dtype=np.float32)  # 1 s of "speech"


class FakeAgent:
    def __init__(self, bus: EventBus, block: bool = False) -> None:
        self.bus = bus
        self.handled: list[str] = []
        self.stops: list[str] = []
        self.block = block
        self._running = 0
        self._release = asyncio.Event()
        self.state = "idle"
        self.conversation: list[Turn] = []

    @property
    def busy(self) -> bool:
        return self._running > 0

    def stop(self, reason: str = "user") -> None:
        self.stops.append(reason)
        self._release.set()

    async def handle_utterance(self, text: str) -> TurnResult:
        self._running += 1
        try:
            self.handled.append(text)
            self.bus.emit("state", state="thinking")
            if self.block:
                await self._release.wait()
                self._release = asyncio.Event()
                status = "cancelled"
            else:
                status = "done"
            self.bus.emit("state", state="idle")
            return TurnResult(turn=Turn(user=text, status=status, reply="ok"))
        finally:
            self._running -= 1


class FakeBroker:
    def __init__(self) -> None:
        self.resolved: list[tuple[str, bool, str]] = []
        self.cancelled = 0

    def resolve(self, request_id: str, approved: bool, via: str = "overlay") -> bool:
        self.resolved.append((request_id, approved, via))
        return True

    def cancel_all(self) -> None:
        self.cancelled += 1


def make_rt(transcripts: list[str] | None = None, *, mic=True, stt=True, block=False, **kw) -> Runtime:
    cfg = Config()
    cfg.audio.mode = "push_to_talk"
    bus = EventBus()
    rt = Runtime(cfg)
    rt.build(bus=bus, agent=FakeAgent(bus, block=block), tts=RecordingTTS(), broker=FakeBroker(), skills=None,
             stt=FakeSTT(transcripts or []) if stt else None,
             mic=FakeAudioInput([SPEECH] * 5) if mic else None, **kw)
    return rt


def states(rt: Runtime) -> list[str]:
    return [e.data["state"] for e in rt.bus.of_type("state")]


async def test_ptt_records_transcribes_and_submits() -> None:
    rt = make_rt(["open notes"])
    rt.ptt_press()
    await asyncio.sleep(0)
    assert rt.state == "listening"
    rt.ptt_release()
    await rt.wait_idle()
    assert rt.agent.handled == ["open notes"]
    assert states(rt)[:3] == ["listening", "transcribing", "thinking"]
    tr = rt.bus.of_type("transcript")
    assert tr and tr[-1].data == {"text": "open notes", "final": True}


async def test_second_press_while_recording_is_ignored() -> None:
    rt = make_rt(["hello"])
    rt.ptt_press()
    rt.ptt_press()
    rt.ptt_release()
    await rt.wait_idle()
    assert rt.mic.calls == 1 and rt.agent.handled == ["hello"]


async def test_barge_in_stops_tts_when_speaking() -> None:
    rt = make_rt(["never mind"])
    rt.bus.emit("state", state="speaking")
    rt.ptt_press()
    await asyncio.sleep(0.01)
    assert rt.tts.stopped == 1
    rt.ptt_release()
    await rt.wait_idle()
    assert rt.agent.handled == ["never mind"]


async def test_no_barge_in_when_idle() -> None:
    rt = make_rt(["x"])
    rt.ptt_press()
    rt.ptt_release()
    await rt.wait_idle()
    assert rt.tts.stopped == 0


async def test_empty_transcript_goes_back_to_idle() -> None:
    rt = make_rt([""])
    rt.ptt_press()
    rt.ptt_release()
    await rt.wait_idle()
    assert rt.agent.handled == []
    assert rt.state == "idle"
    assert any("didn't catch" in e.data["message"] for e in rt.bus.of_type("notice"))


async def test_no_mic_emits_notice_and_does_not_crash() -> None:
    rt = make_rt(mic=False)
    rt.attach_loop()
    rt.ptt_press()
    rt.ptt_release()
    await rt.wait_idle()
    assert any("microphone" in e.data["message"].lower() for e in rt.bus.of_type("notice"))
    assert not rt.mic_available


async def test_stop_during_recording_discards_audio() -> None:
    rt = make_rt(["delete everything"])
    rt.ptt_press()
    await asyncio.sleep(0)
    rt.stop()
    await rt.wait_idle()
    assert rt.agent.handled == []
    assert rt.broker.cancelled >= 1
    await asyncio.sleep(0)
    assert rt.tts.stopped >= 1
    assert rt.state == "idle"


async def test_ptt_while_confirming_answers_the_confirmation() -> None:
    rt = make_rt(["yes"])
    rt.bus.emit("confirm_request", id="r1", prompt="I'm about to click Send. Should I go ahead?")
    rt.bus.emit("state", state="confirming")
    rt.ptt_press()
    rt.ptt_release()
    await rt.wait_idle()
    assert rt.broker.resolved == [("r1", True, "voice")]
    assert rt.agent.handled == []  # not started as a new turn


async def test_ptt_unclear_answer_while_confirming_is_no() -> None:
    rt = make_rt(["hmm maybe later"])
    rt.bus.emit("confirm_request", id="r2", prompt="Send?")
    rt.bus.emit("state", state="confirming")
    rt.ptt_press()
    rt.ptt_release()
    await rt.wait_idle()
    assert rt.broker.resolved == [("r2", False, "voice")]


async def test_stop_calls_agent_broker_and_tts() -> None:
    rt = make_rt()
    rt.attach_loop()
    rt.stop()
    await asyncio.sleep(0)
    assert rt.agent.stops == ["user"] and rt.broker.cancelled == 1 and rt.tts.stopped == 1


async def test_new_utterance_supersedes_running_turn() -> None:
    rt = make_rt(block=True)
    first = rt.submit_utterance("write a long essay")
    await asyncio.sleep(0.01)
    assert rt.busy
    rt.agent.block = False
    second = rt.submit_utterance("actually, stop and open mail")
    await asyncio.wait_for(asyncio.gather(first, second), 5)
    assert rt.agent.stops == ["superseded"]
    assert rt.agent.handled == ["write a long essay", "actually, stop and open mail"]
    assert second.result().turn.status == "done"


async def test_calls_from_other_threads_are_marshalled() -> None:
    rt = make_rt()
    rt.attach_loop()
    t = threading.Thread(target=rt.submit_utterance, args=("from the hotkey thread",))
    t.start()
    t.join()
    for _ in range(50):
        await asyncio.sleep(0.01)
        if rt.agent.handled:
            break
    await rt.wait_idle()
    assert rt.agent.handled == ["from the hotkey thread"]


async def test_failsafe_attribute_triggers_kill_switch() -> None:
    class Exec:
        failsafe_tripped = False
        cleared = 0

        def clear_failsafe(self) -> None:
            self.cleared += 1
            self.failsafe_tripped = False

    rt = make_rt(executor=Exec())
    rt.attach_loop()
    task = asyncio.ensure_future(rt._watch_failsafe())
    await asyncio.sleep(0.05)
    rt.executor.failsafe_tripped = True
    for _ in range(40):
        await asyncio.sleep(0.05)
        if rt.agent.stops:
            break
    task.cancel()
    assert rt.agent.stops and "fail-safe" in rt.agent.stops[0]
    assert rt.executor.cleared == 1
    assert any("kill switch" in e.data["message"] for e in rt.bus.of_type("notice"))


async def test_unhandled_failsafe_error_event_triggers_kill_switch() -> None:
    rt = make_rt()
    rt.attach_loop()
    task = asyncio.ensure_future(rt._watch_failsafe())
    await asyncio.sleep(0.01)
    rt.bus.emit("error", message="fail-safe", failsafe=True, handled=True)  # the agent dealt with it
    await asyncio.sleep(0.1)
    assert rt.agent.stops == []
    rt.bus.emit("error", message="fail-safe", failsafe=True)
    for _ in range(20):
        await asyncio.sleep(0.02)
        if rt.agent.stops:
            break
    task.cancel()
    assert rt.agent.stops


async def test_confirm_listener_records_and_transcribes() -> None:
    rt = make_rt(["yes, go ahead"])
    assert await rt._listen(3.0) == "yes, go ahead"
    rt2 = make_rt(mic=False)
    assert await rt2._listen(3.0) == ""


async def test_hands_free_loop_submits() -> None:
    rt = make_rt(["what's on my screen"])
    rt.set_hands_free(True)
    for _ in range(100):
        await asyncio.sleep(0.01)
        if rt.agent.handled:
            break
    rt.set_hands_free(False)
    await rt.wait_idle()
    assert rt.agent.handled[0] == "what's on my screen"


async def test_text_turn_uses_agent() -> None:
    rt = make_rt()
    res = await rt.text_turn("open safari")
    assert res.turn.status == "done" and rt.agent.handled == ["open safari"]


def test_build_degrades_to_text_only_when_audio_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    import voice_agent.audio as audio

    def unavailable(*a, **k):
        raise RuntimeError("no speech backend here")

    monkeypatch.setattr(audio, "make_stt", unavailable, raising=False)
    monkeypatch.setattr(audio, "make_input", lambda *a, **k: None, raising=False)
    cfg = Config()
    bus = EventBus()
    rt = Runtime(cfg).build(bus=bus, agent=FakeAgent(bus), tts=RecordingTTS(), broker=FakeBroker(), skills=None)
    assert rt.stt is None and rt.mic is None and not rt.mic_available
    assert any("text-only" in e.data["message"] for e in bus.of_type("notice"))


def test_check_privacy_runs_before_anything() -> None:
    cfg = Config()
    cfg.ollama.host = "http://10.0.0.5:11434"
    rt = Runtime(cfg)
    with pytest.raises(ValueError):
        asyncio.run(rt.text_turn("hi"))
    assert rt.agent is None


@pytest.mark.parametrize("args,expected", [
    ((True, True, True, True), ("webview", False)),
    ((True, False, True, False), ("webview", False)),
    ((True, True, False, True), ("menubar", True)),
    ((False, True, True, True), ("menubar", False)),
    ((True, True, False, False), ("none", True)),
    ((False, False, False, False), ("none", False)),
])
def test_choose_gui(args, expected) -> None:
    assert choose_gui(*args) == expected


async def test_run_forever_serves_loopback_and_writes_ui_json(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VA_DATA_DIR", str(tmp_path))
    rt = make_rt()
    rt.cfg.audio.mode = "off"
    task = asyncio.ensure_future(rt.run_forever(hotkeys=False))
    for _ in range(100):
        await asyncio.sleep(0.05)
        if rt._ready.is_set() or task.done():
            break
    assert not task.done(), task.exception() if task.done() else None
    ui = tmp_path / "ui.json"
    assert ui.exists()
    if os.name == "posix":  # Windows has no owner-only mode bits (the file lives in the user's profile)
        assert stat.S_IMODE(os.stat(ui).st_mode) == 0o600
    assert rt.url.startswith("http://127.0.0.1:") and rt.token in rt.url
    base = rt.url.split("/?")[0]
    async with httpx.AsyncClient() as c:
        assert (await c.get(base + "/api/state")).status_code == 401
        r = await c.get(base + "/api/state", headers={"X-VA-Token": rt.token})
        assert r.status_code == 200 and r.json()["state"] in ("idle", "thinking")
        r = await c.post(base + "/api/utterance", headers={"X-VA-Token": rt.token, "Origin": "http://evil.example"},
                         json={"text": "hi"})
        assert r.status_code == 403
        r = await c.post(base + "/api/utterance", headers={"X-VA-Token": rt.token}, json={"text": "open notes"})
        assert r.status_code == 200
    await rt.wait_idle()
    assert rt.agent.handled == ["open notes"]
    rt.request_shutdown()
    await asyncio.wait_for(task, 10)
    assert not ui.exists()  # token file removed on exit
