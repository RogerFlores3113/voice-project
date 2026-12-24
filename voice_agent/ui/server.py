"""Local FastAPI server for the overlay: page, websocket event stream + commands, small REST API.

Security model (the agent can click and type on the user's machine, so other local web pages
must not be able to drive it):

* The runtime binds only to a loopback address.
* A per-run random token is required on the websocket and every ``/api`` route, compared in
  constant time. The overlay page itself carries no secret; the token arrives in its URL.
* The ``Origin`` header must be absent (native clients, curl) or a loopback origin on this
  server's port. A page on any other origin is rejected even if it somehow had the token.
* The ``Host`` header must be a loopback name (defeats DNS-rebinding).
* Pages are served with a strict CSP and ``frame-ancestors 'none'`` so the Yes button
  cannot be click-jacked inside another page's iframe.
* Authentication runs before request bodies are parsed (no schema leaks to unauthenticated
  callers), and ``approved`` must be a real JSON boolean.

The overlay reports its own window frame (``{"type": "frame", x, y, w, h}`` in screen points);
it is validated and stored on ``rt.overlay_rect`` so the observer can mask the overlay out of
screenshots and the gate can refuse clicks on it.
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import math
import secrets
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field, StrictBool

log = logging.getLogger("voice_agent.ui")

STATIC_DIR = Path(__file__).parent / "static"
LOOPBACK_NAMES = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
HISTORY_ON_CONNECT = 50
MAX_UTTERANCE_CHARS = 2000
STATES = ("idle", "listening", "transcribing", "thinking", "acting", "confirming", "speaking")
#: Strings longer than this are cut in UI frames (a 1 MB `say` must not become a 1 MB frame).
MAX_UI_STRING = 4000
#: Overlay frame bounds (screen points): coordinates are clamped, sizes capped.
MAX_COORD = 32000
MAX_FRAME_SIDE = 4000


# ---------------------------------------------------------------------------- helpers
def new_token() -> str:
    return secrets.token_urlsafe(24)


def _cut(s: str, limit: int | None) -> str:
    if limit is None or len(s) <= limit:
        return s
    return s[: limit - 1] + "…"


def jsonable(obj: Any, _depth: int = 0, max_str: int | None = None) -> Any:
    """Convert event payloads to JSON-safe values. Bytes (e.g. screenshots) are never sent;
    strings are cut at ``max_str`` characters when given."""
    if _depth > 12:
        return _cut(str(obj), max_str)
    if isinstance(obj, str):
        return _cut(obj, max_str)
    if obj is None or isinstance(obj, (bool, int)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return f"<{len(obj)} bytes>"
    if isinstance(obj, BaseModel):
        return jsonable({k: getattr(obj, k) for k in type(obj).model_fields}, _depth + 1, max_str)
    if isinstance(obj, dict):
        return {str(k): jsonable(v, _depth + 1, max_str) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [jsonable(v, _depth + 1, max_str) for v in obj]
    return _cut(str(obj), max_str)


def event_to_json(ev: Any) -> dict[str, Any]:
    return {"type": getattr(ev, "type", "notice"),
            "data": jsonable(getattr(ev, "data", {}), max_str=MAX_UI_STRING),
            "ts": getattr(ev, "ts", 0.0)}


def parse_frame(msg: dict[str, Any]) -> tuple[int, int, int, int] | None:
    """Validate an overlay ``frame`` message: finite numbers, coordinates clamped to
    +-MAX_COORD, sizes clamped to 1..MAX_FRAME_SIDE. None when invalid."""
    vals = []
    for key in ("x", "y", "w", "h"):
        v = msg.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            return None
        vals.append(int(round(v)))
    x, y, w, h = vals
    if w <= 0 or h <= 0:
        return None
    clamp = lambda v, lo, hi: max(lo, min(hi, v))  # noqa: E731
    return (clamp(x, -MAX_COORD, MAX_COORD), clamp(y, -MAX_COORD, MAX_COORD),
            clamp(w, 1, MAX_FRAME_SIDE), clamp(h, 1, MAX_FRAME_SIDE))


def _pending_confirms(rt: Any, history: list[Any]) -> list[dict[str, Any]]:
    """Open confirmation requests: prompt/detail from the bus history, but the broker's own
    ``pending`` list is the source of truth when it has one (history is capped)."""
    seen: dict[str, dict[str, Any]] = {}
    for ev in history:
        t, d = ev.type, ev.data or {}
        if t == "confirm_request" and d.get("id") is not None:
            seen[str(d["id"])] = {"id": str(d["id"]), "prompt": str(d.get("prompt", "")),
                                  "detail": str(d.get("detail", "") or "")}
        elif t == "confirm_result" and d.get("id") is not None:
            seen.pop(str(d["id"]), None)
        elif t == "turn_end":
            seen.clear()
    ids = getattr(getattr(rt, "broker", None), "pending", None)
    if not isinstance(ids, (list, tuple)):
        return list(seen.values())
    return [seen.get(str(i)) or {"id": str(i), "prompt": "", "detail": ""} for i in ids]


def snapshot_state(rt: Any) -> dict[str, Any]:
    """Current UI-relevant state, derived from the bus history (works with any runtime-like)."""
    bus = rt.bus
    history = list(getattr(bus, "history", []))
    state = "idle"
    transcript = ""
    for ev in history:
        t, d = ev.type, ev.data or {}
        if t == "state" and d.get("state"):
            state = str(d["state"])
        elif t == "transcript":
            transcript = str(d.get("text", ""))
    pending = _pending_confirms(rt, history)
    agent = getattr(rt, "agent", None)
    busy = bool(getattr(agent, "busy", False)) if agent is not None else False
    snap = {
        "state": state,
        "busy": busy,
        "transcript": _cut(transcript, MAX_UI_STRING),
        "pending_confirm": pending[-1] if pending else None,
        "mode": getattr(rt, "mode", None),
        "hands_free": bool(getattr(rt, "hands_free", False)),
        "mic": bool(getattr(rt, "mic_available", True)),
    }
    extra = getattr(rt, "ui_state", None)
    if callable(extra):
        try:
            snap.update(extra() or {})
        except Exception:  # pragma: no cover - defensive
            log.exception("ui_state() failed")
    return snap


def _host_name(value: str | None) -> str:
    if not value:
        return ""
    v = value.strip().lower()
    if v.startswith("["):  # [::1]:8080
        return v[: v.find("]") + 1] if "]" in v else v
    return v.rsplit(":", 1)[0] if v.count(":") == 1 else v


def _maybe_schedule(result: Any) -> Any:
    """Allow runtime methods to be plain functions or coroutines (scheduled, not awaited)."""
    if inspect.iscoroutine(result):
        return asyncio.ensure_future(result)
    return result


class UtteranceIn(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_UTTERANCE_CHARS)


class ConfirmIn(BaseModel):
    id: str
    approved: StrictBool


class MicIn(BaseModel):
    action: str


# ---------------------------------------------------------------------------- app
def create_app(rt: Any, token: str, port: int | None = None,
               extra_hosts: tuple[str, ...] = ()) -> FastAPI:
    """Build the FastAPI app.

    ``rt`` exposes ``agent``, ``bus``, ``broker``, ``submit_utterance(text)``, ``stop()`` and
    optionally ``ptt_press()``, ``ptt_release()``, ``toggle_listening()``.
    ``port`` is the server's real port (used for the Origin check); when None the port the
    request arrived on is used.
    """
    if not token or len(token) < 16:
        raise ValueError("a token of at least 16 characters is required")
    app = FastAPI(title="voice-agent", docs_url=None, redoc_url=None, openapi_url=None)
    allowed_hosts = LOOPBACK_NAMES | {h.lower() for h in extra_hosts}
    app.state.runtime = rt

    def server_port(scope: dict[str, Any]) -> int | None:
        if port:
            return port
        srv = scope.get("server")
        return int(srv[1]) if srv and srv[1] else None

    def token_ok(candidate: str | None) -> bool:
        return bool(candidate) and secrets.compare_digest(str(candidate).encode(), token.encode())

    def origin_ok(origin: str | None, scope: dict[str, Any]) -> bool:
        if origin is None or origin == "":
            return True
        try:
            u = urlparse(origin)
        except ValueError:
            return False
        if u.scheme not in ("http", "https") or not u.hostname:
            return False  # includes Origin: null (sandboxed iframes, file://)
        host = u.hostname.lower()
        if host not in LOOPBACK_NAMES and f"[{host}]" not in LOOPBACK_NAMES:
            return False
        want = server_port(scope)
        got = u.port or (443 if u.scheme == "https" else 80)
        return want is None or got == want

    def host_ok(host_header: str | None) -> bool:
        return _host_name(host_header) in allowed_hosts

    def extract_token(headers: Any, query: Any) -> str | None:
        tok = query.get("token") or headers.get("x-va-token")
        auth = headers.get("authorization") or ""
        if not tok and auth.lower().startswith("bearer "):
            tok = auth[7:].strip()
        return tok

    def guard(request: Request) -> None:
        if not host_ok(request.headers.get("host")):
            raise HTTPException(status_code=403, detail="bad host")
        if not origin_ok(request.headers.get("origin"), request.scope):
            raise HTTPException(status_code=403, detail="bad origin")
        if not token_ok(extract_token(request.headers, request.query_params)):
            raise HTTPException(status_code=401, detail="bad or missing token")

    def security_headers(resp: Response, request: Request) -> Response:
        host = request.headers.get("host", "127.0.0.1")
        resp.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            f"connect-src 'self' ws://{host}; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        )
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # --- commands shared by REST and WS -------------------------------------------
    def do_utterance(text: Any) -> dict[str, Any]:
        t = str(text or "").strip()
        if not t:
            return {"ok": False, "error": "empty utterance"}
        if len(t) > MAX_UTTERANCE_CHARS:
            return {"ok": False, "error": "utterance too long"}
        _maybe_schedule(rt.submit_utterance(t))
        return {"ok": True}

    def do_stop() -> dict[str, Any]:
        _maybe_schedule(rt.stop())
        return {"ok": True}

    def do_confirm(req_id: Any, approved: Any) -> dict[str, Any]:
        if req_id is None or not isinstance(approved, bool):
            return {"ok": False, "error": "confirm needs id and approved (bool)"}
        broker = getattr(rt, "broker", None)
        if broker is None:
            return {"ok": False, "error": "no confirmation broker"}
        res = broker.resolve(str(req_id), approved, via="overlay")
        return {"ok": bool(res)} if res is not None else {"ok": True}

    def do_frame(msg: dict[str, Any]) -> dict[str, Any]:
        if getattr(rt, "overlay_frame_native", False):
            return {"ok": True, "ignored": "the native window frame is used"}
        rect = parse_frame(msg)
        if rect is None:
            return {"ok": False, "error": "frame needs finite x, y and positive w, h"}
        try:
            rt.overlay_rect = rect
        except AttributeError:
            return {"ok": False, "error": "runtime does not track the overlay frame"}
        return {"ok": True}

    def do_quit() -> dict[str, Any]:
        fn = getattr(rt, "request_shutdown", None)
        if fn is None:
            return {"ok": False, "error": "quit is not available"}
        _maybe_schedule(fn())
        return {"ok": True}

    def do_mic(action: Any) -> dict[str, Any]:
        name = {"press": "ptt_press", "release": "ptt_release", "toggle": "toggle_listening"}.get(str(action))
        if name is None:
            return {"ok": False, "error": "mic action must be press, release or toggle"}
        fn = getattr(rt, name, None)
        if fn is None:
            return {"ok": False, "error": "microphone control not available"}
        _maybe_schedule(fn())
        return {"ok": True}

    # --- routes ------------------------------------------------------------------
    @app.get("/")
    async def index(request: Request) -> Response:
        if not host_ok(request.headers.get("host")):
            raise HTTPException(status_code=403, detail="bad host")
        return security_headers(FileResponse(STATIC_DIR / "overlay.html", media_type="text/html"), request)

    @app.get("/static/{name}")
    async def static(name: str, request: Request) -> Response:
        if not host_ok(request.headers.get("host")):
            raise HTTPException(status_code=403, detail="bad host")
        allowed = {"overlay.css": "text/css", "overlay.js": "text/javascript"}
        if name not in allowed:
            raise HTTPException(status_code=404)
        return security_headers(FileResponse(STATIC_DIR / name, media_type=allowed[name]), request)

    # Dependencies run before the body is parsed, so unauthenticated callers get 401/403,
    # never a 422 describing the schema.
    authed = [Depends(guard)]

    @app.get("/api/state", dependencies=authed)
    async def api_state() -> JSONResponse:
        return JSONResponse(snapshot_state(rt))

    @app.post("/api/utterance", dependencies=authed)
    async def api_utterance(body: UtteranceIn) -> JSONResponse:
        res = do_utterance(body.text)
        return JSONResponse(res, status_code=200 if res["ok"] else 400)

    @app.post("/api/stop", dependencies=authed)
    async def api_stop() -> JSONResponse:
        return JSONResponse(do_stop())

    @app.post("/api/confirm", dependencies=authed)
    async def api_confirm(body: ConfirmIn) -> JSONResponse:
        res = do_confirm(body.id, body.approved)
        return JSONResponse(res, status_code=200 if res["ok"] else 409)

    @app.post("/api/mic", dependencies=authed)
    async def api_mic(body: MicIn) -> JSONResponse:
        res = do_mic(body.action)
        return JSONResponse(res, status_code=200 if res["ok"] else 400)

    @app.post("/api/quit", dependencies=authed)
    async def api_quit() -> JSONResponse:
        res = do_quit()
        return JSONResponse(res, status_code=200 if res["ok"] else 400)

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        if (not host_ok(ws.headers.get("host")) or not origin_ok(ws.headers.get("origin"), ws.scope)
                or not token_ok(extract_token(ws.headers, ws.query_params))):
            await ws.close(code=1008)
            return
        await ws.accept()
        with contextlib.suppress(Exception):  # the harness waits for the page before scenario 1
            rt.overlay_clients = getattr(rt, "overlay_clients", 0) + 1
        bus = rt.bus
        # subscribe and copy history with no await in between: no gaps, no duplicates
        queue = bus.subscribe()
        history = list(getattr(bus, "history", []))[-HISTORY_ON_CONNECT:]
        try:
            await ws.send_json({"type": "hello", "data": {
                "state": jsonable(snapshot_state(rt), max_str=MAX_UI_STRING),
                "history": [event_to_json(e) for e in history]}})

            async def pump() -> None:
                while True:
                    ev = await queue.get()
                    await ws.send_json(event_to_json(ev))

            async def commands() -> None:
                while True:
                    try:
                        msg = await ws.receive_json()
                    except (ValueError, KeyError):
                        await ws.send_json({"type": "ack", "ok": False, "error": "invalid JSON"})
                        continue
                    await ws.send_json(handle_command(msg))

            tasks = [asyncio.create_task(pump()), asyncio.create_task(commands())]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                exc = t.exception()
                if exc and not isinstance(exc, (WebSocketDisconnect, RuntimeError)):
                    log.debug("websocket task ended: %r", exc)
        except WebSocketDisconnect:
            pass
        finally:
            bus.unsubscribe(queue)

    def handle_command(msg: Any) -> dict[str, Any]:
        if not isinstance(msg, dict):
            return {"type": "ack", "ok": False, "error": "command must be an object"}
        kind = msg.get("type")
        try:
            if kind == "utterance":
                res = do_utterance(msg.get("text"))
            elif kind == "stop":
                res = do_stop()
            elif kind == "confirm":
                res = do_confirm(msg.get("id"), msg.get("approved"))
            elif kind == "mic":
                res = do_mic(msg.get("action"))
            elif kind == "mic_toggle":
                res = do_mic("toggle")
            elif kind == "frame":
                res = do_frame(msg)
            elif kind == "quit":
                res = do_quit()
            elif kind == "ping":
                res = {"ok": True}
            else:
                res = {"ok": False, "error": f"unknown command {kind!r}"}
        except Exception as e:  # a bad command must not drop the socket
            log.exception("command %r failed", kind)
            res = {"ok": False, "error": str(e)}
        return {"type": "ack", "cmd": kind, **res}

    return app
