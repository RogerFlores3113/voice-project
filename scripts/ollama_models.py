#!/usr/bin/env python3
"""Small, stdlib-only helper for the prove scripts and CI: talk to the LOCAL Ollama server.

Subcommands:
  wait [--timeout S]                 wait until the server answers
  list [--json]                      installed models and whether each can see images
  best                               print the best installed vision model (empty if none)
  ensure MODEL [--fallback M ...]    pull MODEL if missing (then the fallbacks); print the one ready
  check-vision MODEL                 exit 0 if MODEL reports the "vision" capability

Only ever talks to the Ollama host on this machine (OLLAMA_HOST must be loopback); proxies are
bypassed. Pulls go through the `ollama` CLI, which downloads from the Ollama registry. Nothing
else leaves the machine.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

# Best first. voice-agent presets (good grounding) lead; then other multimodal families
# (vision only counts if /api/show says so).
PREFERRED = [
    "qwen3-vl:8b",
    "qwen3-vl:30b",
    "qwen2.5vl:7b",
    "qwen3-vl:4b",
    "gemma3:12b",
    "mistral-small3.2:24b",
    "qwen2.5vl:3b",
    "qwen3-vl:2b",
    "llama3.2-vision:11b",
]
RECOMMENDED = "qwen3-vl:8b"


def host() -> str:
    h = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").strip()
    if "://" not in h:
        h = "http://" + h
    u = urlparse(h)
    name = (u.hostname or "127.0.0.1").strip("[]")
    if name in ("0.0.0.0", "::"):
        name = "127.0.0.1"
    try:
        loop = name == "localhost" or ipaddress.ip_address(name).is_loopback
    except ValueError:
        loop = False
    if not loop:
        sys.exit(f"refusing: OLLAMA_HOST={h} is not this machine (voice-agent proves local-only use)")
    return f"{u.scheme}://{name}:{u.port or 11434}"


_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def api(path: str, body: dict | None = None, timeout: float = 30.0) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(host() + path, data=data, method="POST" if data else "GET",
                                 headers={"Content-Type": "application/json"})
    with _opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode() or "{}")


def alive() -> str | None:
    try:
        return api("/api/version", timeout=3).get("version", "?")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def installed() -> list[str]:
    return [m.get("name") or m.get("model") for m in api("/api/tags").get("models", [])]


def show(model: str) -> dict:
    try:
        return api("/api/show", {"model": model}, timeout=60)
    except (urllib.error.URLError, OSError, ValueError):
        return {}


def has_vision(info: dict) -> bool:
    caps = info.get("capabilities")
    if isinstance(caps, list):
        return "vision" in caps
    # older servers: a projector in the model info means it takes images
    return bool(info.get("projector_info")) or any(".vision." in k for k in (info.get("model_info") or {}))


def describe() -> list[dict]:
    out = []
    for name in installed():
        info = show(name)
        d = info.get("details") or {}
        out.append({"name": name, "vision": has_vision(info), "capabilities": info.get("capabilities") or [],
                    "size": d.get("parameter_size", ""), "quant": d.get("quantization_level", "")})
    return out


def _norm(name: str) -> str:
    return name if ":" in name else name + ":latest"


def rank(models: list[dict]) -> list[str]:
    vis = [m["name"] for m in models if m["vision"]]
    order = {_norm(p): i for i, p in enumerate(PREFERRED)}
    return sorted(vis, key=lambda n: (order.get(_norm(n), len(order)), n))


def cmd_wait(a) -> int:
    end = time.monotonic() + a.timeout
    while time.monotonic() < end:
        v = alive()
        if v:
            print(f"ollama {v} at {host()}")
            return 0
        time.sleep(1)
    print(f"Ollama did not answer at {host()} within {a.timeout:.0f}s", file=sys.stderr)
    return 3


def cmd_list(a) -> int:
    if not alive():
        print(f"Ollama is not running at {host()}", file=sys.stderr)
        return 3
    models = describe()
    if a.json:
        print(json.dumps(models, indent=2))
        return 0
    if not models:
        print("(no models installed)")
    for m in models:
        tag = "vision" if m["vision"] else "text only"
        print(f"  {m['name']:<32} {m['size']:>8} {m['quant']:<8} {tag}")
    return 0


def cmd_best(a) -> int:
    if not alive():
        return 3
    ranked = rank(describe())
    print(ranked[0] if ranked else "")
    return 0 if ranked else 1


def _pull(model: str) -> bool:
    exe = shutil.which("ollama")
    if exe:
        return subprocess.call([exe, "pull", model]) == 0
    try:  # no CLI on PATH: use the API (non-streaming)
        r = api("/api/pull", {"model": model, "stream": False}, timeout=7200)
        return r.get("status") == "success"
    except (urllib.error.URLError, OSError, ValueError) as e:
        print(f"pull {model} failed: {e}", file=sys.stderr)
        return False


def cmd_ensure(a) -> int:
    if not alive():
        print(f"Ollama is not running at {host()}", file=sys.stderr)
        return 3
    have = {_norm(n) for n in installed()}
    for m in [a.model, *a.fallback]:
        if not m:
            continue
        if _norm(m) in have or _pull(m):
            if not has_vision(show(m)):
                print(f"warning: {m} does not report the vision capability", file=sys.stderr)
            print(m)
            return 0
        print(f"could not pull {m}; trying the next one", file=sys.stderr)
    return 3


def cmd_check_vision(a) -> int:
    return 0 if has_vision(show(a.model)) else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("wait")
    w.add_argument("--timeout", type=float, default=60)
    w.set_defaults(fn=cmd_wait)
    li = sub.add_parser("list")
    li.add_argument("--json", action="store_true")
    li.set_defaults(fn=cmd_list)
    sub.add_parser("best").set_defaults(fn=cmd_best)
    e = sub.add_parser("ensure")
    e.add_argument("model")
    e.add_argument("--fallback", nargs="*", default=[])
    e.set_defaults(fn=cmd_ensure)
    c = sub.add_parser("check-vision")
    c.add_argument("model")
    c.set_defaults(fn=cmd_check_vision)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
