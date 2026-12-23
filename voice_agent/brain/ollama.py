"""Async Ollama client: /api/chat (non-streaming, JSON-schema output, images) and /api/tags."""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from typing import Any

import httpx

from voice_agent.config import _is_loopback_host


class OllamaError(RuntimeError):
    """Any failure talking to Ollama."""


class OllamaUnavailable(OllamaError):
    """Ollama is not reachable (not running, wrong host/port)."""


class ModelMissing(OllamaError):
    """The requested model is not installed locally."""

    def __init__(self, model: str, detail: str = "") -> None:
        self.model = model
        msg = f"The model {model!r} is not installed in Ollama. Run `ollama pull {model}` to get it."
        if detail:
            msg += f" ({detail})"
        super().__init__(msg)


@dataclass(frozen=True)
class ChatReply:
    """One /api/chat answer. `content` is the answer; `thinking` is never parsed as one."""

    content: str
    thinking: str = ""
    done_reason: str = ""             # "stop", "length" (hit num_predict), "load"...
    prompt_tokens: int | None = None  # prompt_eval_count
    output_tokens: int | None = None  # eval_count
    total_ms: float | None = None     # total_duration


def _ms(ns: Any) -> float | None:
    return ns / 1e6 if isinstance(ns, (int, float)) else None


def _b64(img: bytes | str) -> str:
    if isinstance(img, str):
        return img  # already base64
    return base64.b64encode(img).decode("ascii")


def _same_model(a: str, b: str) -> bool:
    def norm(n: str) -> str:
        return n if ":" in n else f"{n}:latest"
    return norm(a) == norm(b)


class OllamaClient:
    def __init__(self, host: str = "http://127.0.0.1:11434", timeout_s: float = 120.0,
                 allow_remote: bool = False, transport: httpx.AsyncBaseTransport | None = None) -> None:
        if not allow_remote and not _is_loopback_host(host):
            raise ValueError(
                f"Ollama host {host!r} is not on this machine, so screenshots would leave your "
                "computer. Set privacy.allow_remote_ollama = true to allow it."
            )
        self.host = host.rstrip("/")
        self.timeout_s = timeout_s
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    # ---- plumbing -----------------------------------------------------
    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            # trust_env=False: never route screenshots through a proxy from the environment.
            self._client = httpx.AsyncClient(base_url=self.host, timeout=self.timeout_s,
                                             transport=self._transport, trust_env=False)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _request(self, method: str, path: str, model: str | None = None,
                       json_body: dict | None = None, timeout: float | None = None) -> dict[str, Any]:
        try:
            resp = await self._http().request(method, path, json=json_body,
                                              timeout=timeout or self.timeout_s)
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise OllamaUnavailable(
                f"Can't reach Ollama at {self.host}. Is Ollama running? Start it with `ollama serve`. ({e})"
            ) from e
        except httpx.TimeoutException as e:
            raise OllamaError(f"Ollama did not answer within {timeout or self.timeout_s:.0f} s.") from e
        except httpx.HTTPError as e:
            raise OllamaError(f"Error talking to Ollama at {self.host}: {e}") from e
        try:
            data = resp.json()
        except (json.JSONDecodeError, ValueError):
            data = {"error": resp.text[:300]}
        err = data.get("error") if isinstance(data, dict) else None
        if resp.status_code == 404 or (err and "not found" in str(err).lower() and model):
            if model:
                raise ModelMissing(model, str(err or ""))
            raise OllamaError(f"Ollama endpoint {path} not found (is this really Ollama?)")
        if resp.status_code >= 400 or err:
            raise OllamaError(f"Ollama returned HTTP {resp.status_code}: {err or resp.text[:300]}")
        if not isinstance(data, dict):
            raise OllamaError("Ollama returned an unexpected response")
        return data

    # ---- API -----------------------------------------------------------
    async def chat(self, model: str, messages: list[dict], images: list[bytes] | None = None,
                   format_schema: dict | None = None, options: dict | None = None,
                   keep_alive: str | int | None = None, timeout: float | None = None,
                   think: bool | str | None = None) -> str:
        """Send a non-streaming chat request; returns the assistant message content ("" when the
        model only produced reasoning). See `chat_full` for the arguments."""
        reply = await self.chat_full(model, messages, images=images, format_schema=format_schema,
                                     options=options, keep_alive=keep_alive, timeout=timeout, think=think)
        return reply.content

    async def chat_full(self, model: str, messages: list[dict], images: list[bytes] | None = None,
                        format_schema: dict | None = None, options: dict | None = None,
                        keep_alive: str | int | None = None, timeout: float | None = None,
                        think: bool | str | None = None) -> ChatReply:
        """Send a non-streaming chat request; returns the reply with Ollama's metrics.

        `images` are attached to the last user message. Messages may also carry their own
        `images` (bytes or base64 strings), which are encoded as needed. `think` is passed as is
        (False turns reasoning off on models that think by default).
        """
        msgs: list[dict] = []
        for m in messages:
            m2 = dict(m)
            if m2.get("images"):
                m2["images"] = [_b64(i) for i in m2["images"]]
            msgs.append(m2)
        if images:
            idx = next((i for i in range(len(msgs) - 1, -1, -1) if msgs[i].get("role") == "user"), None)
            if idx is None:
                msgs.append({"role": "user", "content": "", "images": []})
                idx = len(msgs) - 1
            msgs[idx]["images"] = list(msgs[idx].get("images") or []) + [_b64(i) for i in images]
        payload: dict[str, Any] = {"model": model, "messages": msgs, "stream": False}
        if format_schema is not None:
            payload["format"] = format_schema
        if options:
            payload["options"] = options
        if keep_alive is not None:
            payload["keep_alive"] = keep_alive
        if think is not None:
            payload["think"] = think
        data = await self._request("POST", "/api/chat", model=model, json_body=payload, timeout=timeout)
        msg = data.get("message")
        if not isinstance(msg, dict) or "content" not in msg:
            raise OllamaError("Ollama's reply had no message content")
        return ChatReply(
            content=str(msg.get("content") or ""),
            thinking=str(msg.get("thinking") or ""),
            done_reason=str(data.get("done_reason") or ""),
            prompt_tokens=data.get("prompt_eval_count"),
            output_tokens=data.get("eval_count"),
            total_ms=_ms(data.get("total_duration")),
        )

    async def load(self, model: str, keep_alive: str | int | None = None,
                   options: dict | None = None) -> None:
        """Load `model` into memory without generating (a chat request with no messages)."""
        payload: dict[str, Any] = {"model": model, "messages": [], "stream": False}
        if keep_alive is not None:
            payload["keep_alive"] = keep_alive
        if options:
            payload["options"] = options
        await self._request("POST", "/api/chat", model=model, json_body=payload)

    async def capabilities(self, model: str) -> set[str] | None:
        """Model capabilities from /api/show ("vision", "thinking", ...), or None if unknown
        (older Ollama, or the endpoint failed)."""
        try:
            data = await self._request("POST", "/api/show", json_body={"model": model})
        except OllamaUnavailable:
            raise
        except OllamaError:
            return None
        caps = data.get("capabilities")
        return {str(c) for c in caps} if isinstance(caps, list) else None

    async def list_models(self) -> list[str]:
        data = await self._request("GET", "/api/tags")
        return [m.get("name") or m.get("model", "") for m in data.get("models", []) if isinstance(m, dict)]

    async def ensure_model(self, name: str) -> None:
        models = await self.list_models()
        if not any(_same_model(name, m) for m in models):
            raise ModelMissing(name)
