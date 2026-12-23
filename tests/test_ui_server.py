"""UI server: token, origin/host checks, websocket hello + streaming + command routing."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from voice_agent.events import EventBus
from voice_agent.ui.server import create_app, jsonable, snapshot_state

TOKEN = "t" * 32
PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
WS = f"ws://127.0.0.1:{PORT}/ws"  # TestClient ignores base_url for websockets


class FakeBroker:
    def __init__(self) -> None:
        self.resolved: list[tuple[str, bool, str]] = []
        self.known = {"abc"}

    def resolve(self, request_id: str, approved: bool, via: str = "overlay") -> bool:
        self.resolved.append((request_id, approved, via))
        return request_id in self.known

    def cancel_all(self) -> None:
        pass


class FakeRuntime:
    def __init__(self) -> None:
        self.bus = EventBus()
        self.agent = SimpleNamespace(busy=False, state="idle")
        self.broker = FakeBroker()
        self.utterances: list[str] = []
        self.stops = 0
        self.mic: list[str] = []
        self.mode = "push_to_talk"

    def submit_utterance(self, text: str) -> None:
        self.utterances.append(text)
        self.bus.emit("turn_start", user=text)

    def stop(self) -> None:
        self.stops += 1
        self.bus.emit("state", state="idle")

    def ptt_press(self) -> None:
        self.mic.append("press")
        self.bus.emit("state", state="listening")

    def ptt_release(self) -> None:
        self.mic.append("release")


@pytest.fixture()
def rt() -> FakeRuntime:
    return FakeRuntime()


@pytest.fixture()
def client(rt: FakeRuntime) -> TestClient:
    return TestClient(create_app(rt, TOKEN, port=PORT), base_url=BASE)


def auth(**extra: str) -> dict[str, str]:
    return {"X-VA-Token": TOKEN, **extra}


# ---------------------------------------------------------------- page
def test_index_served_without_token_with_strict_headers(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert "voice-agent" in r.text and "/static/overlay.js" in r.text
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert client.get("/static/overlay.js").status_code == 200
    assert client.get("/static/overlay.css").headers["content-type"].startswith("text/css")
    assert client.get("/static/../server.py").status_code == 404
    assert client.get("/static/secret.py").status_code == 404


def test_create_app_requires_real_token(rt: FakeRuntime) -> None:
    with pytest.raises(ValueError):
        create_app(rt, "short")


# ---------------------------------------------------------------- token
@pytest.mark.parametrize("headers,query", [({}, ""), ({"X-VA-Token": "wrong" * 8}, ""), ({}, "?token=nope")])
def test_api_requires_token(client: TestClient, headers: dict, query: str) -> None:
    assert client.get("/api/state" + query, headers=headers).status_code == 401
    assert client.post("/api/stop" + query, headers=headers).status_code == 401
    assert client.post("/api/utterance" + query, headers=headers, json={"text": "hi"}).status_code == 401
    assert client.post("/api/confirm" + query, headers=headers, json={"id": "abc", "approved": True}).status_code == 401


def test_token_via_query_header_or_bearer(client: TestClient) -> None:
    assert client.get(f"/api/state?token={TOKEN}").status_code == 200
    assert client.get("/api/state", headers=auth()).status_code == 200
    assert client.get("/api/state", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


# ---------------------------------------------------------------- origin / host
@pytest.mark.parametrize("origin", [
    "http://evil.example", "http://127.0.0.1:9999", "null", "file://", "http://localhost.evil.com:8765",
    "chrome-extension://abc",
])
def test_bad_origin_rejected(client: TestClient, origin: str) -> None:
    r = client.post("/api/stop", headers=auth(Origin=origin))
    assert r.status_code == 403


@pytest.mark.parametrize("origin", [f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}", f"http://[::1]:{PORT}"])
def test_loopback_origin_on_our_port_allowed(client: TestClient, rt: FakeRuntime, origin: str) -> None:
    assert client.post("/api/stop", headers=auth(Origin=origin)).status_code == 200
    assert rt.stops == 1


def test_non_loopback_host_rejected(rt: FakeRuntime) -> None:
    c = TestClient(create_app(rt, TOKEN, port=PORT), base_url="http://attacker.example:8765")
    assert c.get("/").status_code == 403
    assert c.get("/api/state", headers=auth()).status_code == 403
    with pytest.raises(WebSocketDisconnect):  # DNS-rebinding style Host
        with c.websocket_connect(f"ws://attacker.example:{PORT}/ws?token={TOKEN}") as ws:
            ws.receive_json()


# ---------------------------------------------------------------- REST commands
def test_rest_commands_routed(client: TestClient, rt: FakeRuntime) -> None:
    r = client.post("/api/utterance", headers=auth(), json={"text": "  open notes  "})
    assert r.status_code == 200 and rt.utterances == ["open notes"]
    assert client.post("/api/utterance", headers=auth(), json={"text": ""}).status_code == 422
    assert client.post("/api/utterance", headers=auth(), json={"text": "x" * 5000}).status_code == 422
    r = client.post("/api/confirm", headers=auth(), json={"id": "abc", "approved": True})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert rt.broker.resolved == [("abc", True, "overlay")]
    r = client.post("/api/confirm", headers=auth(), json={"id": "gone", "approved": False})
    assert r.status_code == 409
    assert client.post("/api/mic", headers=auth(), json={"action": "press"}).status_code == 200
    assert client.post("/api/mic", headers=auth(), json={"action": "explode"}).status_code == 400
    assert rt.mic == ["press"]


def test_state_reports_pending_confirmation(client: TestClient, rt: FakeRuntime) -> None:
    rt.bus.emit("state", state="confirming")
    rt.bus.emit("confirm_request", id="abc", prompt="I'm about to click Send. Should I go ahead?")
    s = client.get("/api/state", headers=auth()).json()
    assert s["state"] == "confirming"
    assert s["pending_confirm"] == {"id": "abc", "prompt": "I'm about to click Send. Should I go ahead?",
                                    "detail": ""}
    rt.bus.emit("confirm_result", id="abc", approved=False, via="overlay")
    assert client.get("/api/state", headers=auth()).json()["pending_confirm"] is None


# ---------------------------------------------------------------- websocket
def test_ws_rejects_missing_token_and_bad_origin(client: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(WS) as ws:
            ws.receive_json()
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(WS + "?token=" + "x" * 32) as ws:
            ws.receive_json()
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"{WS}?token={TOKEN}", headers={"Origin": "http://evil.example"}) as ws:
            ws.receive_json()


def test_ws_hello_has_state_and_last_50_events(client: TestClient, rt: FakeRuntime) -> None:
    for i in range(70):
        rt.bus.emit("notice", message=f"n{i}")
    rt.bus.emit("state", state="thinking")
    with client.websocket_connect(f"{WS}?token={TOKEN}", headers={"Origin": BASE}) as ws:
        hello = ws.receive_json()
    assert hello["type"] == "hello"
    assert hello["data"]["state"]["state"] == "thinking"
    hist = hello["data"]["history"]
    assert len(hist) == 50
    assert hist[-1] == {"type": "state", "data": {"state": "thinking"}, "ts": hist[-1]["ts"]}
    assert hist[0]["data"]["message"] == "n21"


def _recv(ws, n: int) -> list[dict]:
    return [ws.receive_json() for _ in range(n)]


def test_ws_commands_routed_and_events_streamed(client: TestClient, rt: FakeRuntime) -> None:
    with client.websocket_connect(f"{WS}?token={TOKEN}") as ws:
        assert ws.receive_json()["type"] == "hello"

        ws.send_json({"type": "utterance", "text": "what's on my screen?"})
        msgs = _recv(ws, 2)  # ack + the turn_start event the fake runtime emits
        assert {"type": "ack", "cmd": "utterance", "ok": True} in msgs
        ev = next(m for m in msgs if m["type"] == "turn_start")
        assert ev["data"] == {"user": "what's on my screen?"}
        assert rt.utterances == ["what's on my screen?"]

        ws.send_json({"type": "confirm", "id": "abc", "approved": False})
        assert ws.receive_json() == {"type": "ack", "cmd": "confirm", "ok": True}
        assert rt.broker.resolved[-1] == ("abc", False, "overlay")

        ws.send_json({"type": "confirm", "id": "abc", "approved": "yes"})  # not a bool: refused
        assert ws.receive_json()["ok"] is False

        ws.send_json({"type": "mic", "action": "press"})
        msgs = _recv(ws, 2)
        assert any(m.get("type") == "state" and m["data"]["state"] == "listening" for m in msgs)
        ws.send_json({"type": "mic", "action": "release"})
        assert ws.receive_json()["ok"] is True
        assert rt.mic == ["press", "release"]

        ws.send_json({"type": "stop"})
        msgs = _recv(ws, 2)
        assert {"type": "ack", "cmd": "stop", "ok": True} in msgs
        assert rt.stops == 1

        ws.send_json({"type": "launch_missiles"})
        bad = ws.receive_json()
        assert bad["ok"] is False and "unknown" in bad["error"]
        ws.send_json(["not", "an", "object"])
        assert ws.receive_json()["ok"] is False
        ws.send_json({"type": "utterance", "text": "   "})
        assert ws.receive_json()["ok"] is False
        assert rt.utterances == ["what's on my screen?"]


def test_ws_mic_unavailable_on_runtime_without_ptt(rt: FakeRuntime) -> None:
    class NoMic(FakeRuntime):
        ptt_press = None  # type: ignore[assignment]

    c = TestClient(create_app(NoMic(), TOKEN, port=PORT), base_url=BASE)
    with c.websocket_connect(f"{WS}?token={TOKEN}") as ws:
        ws.receive_json()
        ws.send_json({"type": "mic", "action": "press"})
        assert ws.receive_json()["ok"] is False


def test_coroutine_runtime_methods_are_scheduled(rt: FakeRuntime) -> None:
    calls: list[str] = []

    class AsyncRT(FakeRuntime):
        async def submit_utterance(self, text: str) -> None:  # type: ignore[override]
            calls.append(text)

    c = TestClient(create_app(AsyncRT(), TOKEN, port=PORT), base_url=BASE)
    with c.websocket_connect(f"{WS}?token={TOKEN}") as ws:
        ws.receive_json()
        ws.send_json({"type": "utterance", "text": "hi"})
        assert ws.receive_json()["ok"] is True
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["ok"] is True
    assert calls == ["hi"]


def test_jsonable_never_ships_bytes() -> None:
    from voice_agent.models import Action, Observation

    data = {"obs": Observation(screenshot_png=b"\x89PNG" * 100), "action": Action(kind="type", text="hi"),
            "t": (1, 2), "s": {3}}
    out = jsonable(data)
    assert out["obs"]["screenshot_png"] == "<400 bytes>"
    assert out["action"]["kind"] == "type"
    assert out["t"] == [1, 2] and out["s"] == [3]


def test_snapshot_defaults(rt: FakeRuntime) -> None:
    s = snapshot_state(rt)
    assert s["state"] == "idle" and s["pending_confirm"] is None and s["busy"] is False
