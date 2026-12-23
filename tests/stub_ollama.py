"""Scripted fake Ollama for tests and demos.

    app = make_stub([{"thought": "...", "action": {"kind": "say", "text": "Hi"}}])
    transport, rec = mock_transport([...])          # in-process, no sockets
    client = OllamaClient(transport=transport)

Script entries, consumed one per /api/chat call (a call with empty `messages` is a model
load / warm-up: it gets an empty assistant message and consumes nothing):
  * dict          -> JSON-dumped as the assistant message content
  * str           -> used as the content verbatim (for malformed-output tests)
  * callable(req) -> called with the request JSON; may return a dict, a str or a StubReply
  * StubReply(status, error=..., content=...) -> full control, e.g. HTTP errors
When the script runs out, `default` is returned (a `done` action unless overridden).
Every request is recorded on the Recorder (`rec.requests`, `rec.chats`, `rec.last_chat`).
"""
from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

DEFAULT_REPLY: dict = {"thought": "script exhausted", "action": {"kind": "done", "text": "Done."}}


@dataclass
class StubReply:
    status: int = 200
    content: str | dict | None = None
    error: str | None = None


@dataclass
class Recorder:
    requests: list[dict] = field(default_factory=list)  # {"method", "path", "json"}
    exhausted: int = 0

    @property
    def chats(self) -> list[dict]:
        return [r["json"] for r in self.requests if r["path"] == "/api/chat"]

    @property
    def last_chat(self) -> dict:
        return self.chats[-1]

    def user_texts(self, i: int = -1) -> str:
        """All user message contents of chat request i, joined."""
        return "\n".join(m.get("content", "") for m in self.chats[i]["messages"] if m.get("role") == "user")

    def images(self, i: int = -1) -> list[str]:
        return [img for m in self.chats[i]["messages"] for img in (m.get("images") or [])]


class StubOllama:
    def __init__(self, script: Iterable[Any] = (), models: Iterable[str] | None = ("qwen3-vl:8b",),
                 default: Any = DEFAULT_REPLY, check_models: bool = False) -> None:
        self.script: list[Any] = list(script)
        self.models = list(models or [])
        self.default = default
        self.check_models = check_models
        self.recorder = Recorder()
        self._lock = threading.Lock()

    def push(self, *entries: Any) -> None:
        self.script.extend(entries)

    def _next(self) -> Any:
        with self._lock:
            if self.script:
                return self.script.pop(0)
            self.recorder.exhausted += 1
            return self.default

    def handle(self, method: str, path: str, body: Any) -> tuple[int, dict]:
        self.recorder.requests.append({"method": method, "path": path, "json": body})
        if path == "/api/tags":
            return 200, {"models": [{"name": m, "model": m, "size": 1} for m in self.models]}
        if path == "/api/version":
            return 200, {"version": "0.0.0-stub"}
        if path != "/api/chat" or method != "POST":
            return 404, {"error": "not found"}
        model = (body or {}).get("model", "")
        if self.check_models and model not in self.models:
            return 404, {"error": f"model '{model}' not found, try pulling it first"}
        if isinstance(body, dict) and not body.get("messages"):
            # load / warm-up request (Ollama loads the model and answers with an empty message);
            # it does not consume a script entry
            return 200, {"model": model, "created_at": "2026-01-01T00:00:00Z",
                         "message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "load"}
        entry = self._next()
        if callable(entry) and not isinstance(entry, StubReply):
            entry = entry(body)
        status, error = 200, None
        if isinstance(entry, StubReply):
            status, error, entry = entry.status, entry.error, entry.content
        if error is not None or status >= 400:
            return status, {"error": error or "stub error"}
        content = entry if isinstance(entry, str) else json.dumps(entry if entry is not None else "")
        return 200, {
            "model": model, "created_at": "2026-01-01T00:00:00Z",
            "message": {"role": "assistant", "content": content},
            "done": True, "done_reason": "stop",
        }


def make_stub(script: Iterable[Any] = (), models: Iterable[str] | None = ("qwen3-vl:8b",),
              default: Any = DEFAULT_REPLY, check_models: bool = False):
    """FastAPI app mimicking /api/chat, /api/tags, /api/version. `app.state.stub.recorder` records."""
    stub = StubOllama(script, models, default, check_models)
    app = FastAPI(title="stub-ollama")
    app.state.stub = stub
    app.state.recorder = stub.recorder

    @app.api_route("/api/{name}", methods=["GET", "POST"])
    async def api(name: str, request: Request) -> JSONResponse:
        body = None
        if request.method == "POST":
            try:
                body = await request.json()
            except ValueError:
                body = None
        status, data = stub.handle(request.method, f"/api/{name}", body)
        return JSONResponse(data, status_code=status)

    return app


def mock_transport(script: Iterable[Any] = (), models: Iterable[str] | None = ("qwen3-vl:8b",),
                   default: Any = DEFAULT_REPLY, check_models: bool = False,
                   ) -> tuple[httpx.MockTransport, Recorder]:
    """(httpx.MockTransport, Recorder) for in-process tests. `transport.stub` is the StubOllama."""
    stub = StubOllama(script, models, default, check_models)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        status, data = stub.handle(request.method, request.url.path, body)
        return httpx.Response(status, json=data)

    transport = httpx.MockTransport(handler)
    transport.stub = stub  # type: ignore[attr-defined]
    return transport, stub.recorder


def refusing_transport() -> httpx.MockTransport:
    """A transport whose every request fails like a closed port."""
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("[Errno 111] Connection refused", request=request)
    return httpx.MockTransport(handler)


Script = list[Any]
ScriptFn = Callable[[dict], Any]
