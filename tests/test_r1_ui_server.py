"""Round-1 server fixes: overlay frame, quit, auth before body parsing, strict booleans,
bounded UI frames and the broker as the source of truth for pending confirmations."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.test_ui_server import BASE, PORT, TOKEN, WS, FakeRuntime, auth
from voice_agent.ui.server import MAX_UI_STRING, create_app, parse_frame, snapshot_state


class FrameRuntime(FakeRuntime):
    def __init__(self) -> None:
        super().__init__()
        self.overlay_rect = None
        self.shutdowns = 0

    def request_shutdown(self) -> None:
        self.shutdowns += 1


@pytest.fixture()
def rt() -> FrameRuntime:
    return FrameRuntime()


@pytest.fixture()
def client(rt: FrameRuntime) -> TestClient:
    return TestClient(create_app(rt, TOKEN, port=PORT), base_url=BASE)


def ws_url() -> str:
    return f"{WS}?token={TOKEN}"


def test_parse_frame_validates_and_clamps():
    assert parse_frame({"x": 1000.4, "y": 48, "w": 360, "h": 480}) == (1000, 48, 360, 480)
    assert parse_frame({"x": -1e9, "y": 0, "w": 99999, "h": 10}) == (-32000, 0, 4000, 10)
    for bad in ({"x": "1", "y": 0, "w": 1, "h": 1}, {"x": True, "y": 0, "w": 1, "h": 1},
                {"x": 0, "y": 0, "w": 0, "h": 1}, {"x": float("nan"), "y": 0, "w": 1, "h": 1},
                {"x": 0, "y": 0, "w": 1}):
        assert parse_frame(bad) is None, bad


def test_frame_command_stores_overlay_rect(client: TestClient, rt: FrameRuntime):
    with client.websocket_connect(ws_url()) as ws:
        ws.receive_json()  # hello
        ws.send_json({"type": "frame", "x": 1000, "y": 48, "w": 360, "h": 480})
        assert ws.receive_json() == {"type": "ack", "cmd": "frame", "ok": True}
        ws.send_json({"type": "frame", "x": "evil", "y": 0, "w": 1, "h": 1})
        assert ws.receive_json()["ok"] is False
    assert rt.overlay_rect == (1000, 48, 360, 480)


def test_frame_command_with_a_runtime_that_does_not_track_it():
    class Slotted:
        __slots__ = ("bus", "agent", "broker")

    from tests.test_ui_server import FakeRuntime as Plain

    plain = Plain()
    rt = Slotted()
    rt.bus, rt.agent, rt.broker = plain.bus, plain.agent, plain.broker
    c = TestClient(create_app(rt, TOKEN, port=PORT), base_url=BASE)
    with c.websocket_connect(ws_url()) as ws:
        ws.receive_json()
        ws.send_json({"type": "frame", "x": 1, "y": 1, "w": 10, "h": 10})
        assert ws.receive_json()["ok"] is False


def test_quit_over_rest_and_websocket(client: TestClient, rt: FrameRuntime):
    assert client.post("/api/quit", headers=auth()).json() == {"ok": True}
    with client.websocket_connect(ws_url()) as ws:
        ws.receive_json()
        ws.send_json({"type": "quit"})
        assert ws.receive_json()["ok"] is True
    assert rt.shutdowns == 2


def test_auth_runs_before_body_parsing(client: TestClient):
    r = client.post("/api/confirm", json={"nonsense": 1})
    assert r.status_code == 401 and "approved" not in r.text
    assert client.post("/api/utterance", content=b"not json").status_code == 401
    assert client.post("/api/quit").status_code == 401


def test_confirm_requires_a_real_boolean(client: TestClient, rt: FrameRuntime):
    for approved in ("true", 1, "yes"):
        r = client.post("/api/confirm", headers=auth(), json={"id": "abc", "approved": approved})
        assert r.status_code == 422, approved
    assert rt.broker.resolved == []
    assert client.post("/api/confirm", headers=auth(), json={"id": "abc", "approved": True}).status_code == 200


def test_hello_and_events_cut_huge_strings(client: TestClient, rt: FrameRuntime):
    rt.bus.emit("say", text="x" * 1_000_000)
    with client.websocket_connect(ws_url()) as ws:
        hello = ws.receive_json()
        said = [e for e in hello["data"]["history"] if e["type"] == "say"][0]
        assert len(said["data"]["text"]) == MAX_UI_STRING
        rt.bus.emit("notice", message="y" * 50_000)
        ev = ws.receive_json()
        assert ev["type"] == "notice" and len(ev["data"]["message"]) == MAX_UI_STRING


def test_pending_confirmation_comes_from_the_broker_and_carries_detail(rt: FrameRuntime):
    rt.bus.emit("confirm_request", id="r1", prompt="Send this email to Sam?", detail="cmd+enter in Mail")
    rt.broker.pending = ["r1"]
    assert snapshot_state(rt)["pending_confirm"] == {"id": "r1", "prompt": "Send this email to Sam?",
                                                     "detail": "cmd+enter in Mail"}
    rt.broker.pending = []  # answered: the broker knows even if history never saw a result
    assert snapshot_state(rt)["pending_confirm"] is None
    rt.broker.pending = ["old"]  # request fell out of the capped history
    assert snapshot_state(rt)["pending_confirm"] == {"id": "old", "prompt": "", "detail": ""}


def test_js_frames_are_ignored_once_the_native_frame_is_known(client, rt):
    rt.overlay_frame_native, rt.overlay_rect = True, (900, 40, 360, 480)
    with client.websocket_connect(ws_url()) as ws:
        ws.receive_json()
        ws.send_json({"type": "frame", "x": 0, "y": 0, "w": 360, "h": 480})
        assert ws.receive_json()["ok"] is True
    assert rt.overlay_rect == (900, 40, 360, 480)
