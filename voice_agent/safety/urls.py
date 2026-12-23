"""open_url analysis for the gate (D1).

* http/https to a public host is allowed when the query + fragment is short (<= 80 chars) and
  carries no obvious data blob (a base64-ish run over 40 chars, or an email address).
  Otherwise it is confirmed, with "the link carries data" in the prompt.
* The URL is parsed the way a browser does: surrounding and embedded whitespace/control
  characters are removed and backslashes become slashes before parsing, so
  ``https://evil.example\\@accounts.google.com`` is seen as evil.example. A URL that needed
  that normalization, or that carries user info (``user@host``), is confirmed.
* Loopback and private-network hosts are confirmed (local web apps may act on a GET).
* mailto is confirmed (it composes mail). Every other scheme is blocked.
"""
from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from voice_agent.safety import patterns as P

_SCHEME = re.compile(r"^([a-z][a-z0-9+.\-]*):", re.IGNORECASE)
_CONTROL_OR_SPACE = re.compile(r"[\s\x00-\x1f\x7f]+")
_EMBEDDED_URL = re.compile(r"\b[a-z][a-z0-9+.\-]*://[^\s<>\"']+", re.IGNORECASE)
_BARE_DOMAIN_PATH = re.compile(
    r"^(?:(?:[\w-]+\.)+[a-z]{2,}|localhost|\d{1,3}(?:\.\d{1,3}){3})(?::\d+)?/\S*$", re.IGNORECASE)
_IPV4ISH = re.compile(r"[0-9a-fx.]+")


@dataclass(frozen=True)
class UrlCheck:
    decision: str  # "allow" | "confirm" | "block"
    reason: str = ""
    spoken: str = ""
    #: What the link points at, for prompts about *typing* it ("Type a link to {target} here?").
    target: str = ""

    def typed_spoken(self) -> str:
        """The question for typing this link into a field (R3 UX): nothing is opened yet, so
        "Type a link to example.com here? The link includes extra data." rather than "Open ...?"."""
        if not self.target:
            return self.spoken
        _, _, tail = self.spoken.partition("?")
        return f"Type a link to {self.target} here?{tail}"


def browser_normalize(url: str) -> str:
    """Strip whitespace and control characters and turn backslashes into slashes."""
    return _CONTROL_OR_SPACE.sub("", url or "").replace("\\", "/")


def _with_scheme(url: str) -> tuple[str, str]:
    """Return (scheme, url-with-scheme). "example.com:8080/x" and "example.com" are https."""
    m = _SCHEME.match(url)
    if m and not url[m.end():m.end() + 1].isdigit():  # "host:8080" is a port, not a scheme
        return m.group(1).lower(), url
    if url.startswith("//"):
        return "https", "https:" + url
    return "https", "https://" + url


def _parse_ip(h: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """An IP address as a browser reads the host, including octal/hex/decimal IPv4 forms
    ("0177.0.0.1", "2130706433", "0x7f.1"), which WHATWG URL parsing accepts."""
    try:
        return ipaddress.ip_address(h)
    except ValueError:
        pass
    if _IPV4ISH.fullmatch(h) and any(c.isdigit() for c in h):
        try:
            return ipaddress.IPv4Address(socket.inet_aton(h))
        except OSError:
            return None
    return None


def _host_kind(host: str) -> str:
    """"loopback", "private" or "public"."""
    h = host.strip("[]").lower().rstrip(".")
    if h in P.LOCAL_HOSTS or h.endswith(".localhost"):
        return "loopback"
    if h.endswith((".local", ".lan", ".internal")):
        return "private"
    ip = _parse_ip(h)
    if ip is None:
        return "public"
    if ip.is_loopback or ip.is_unspecified:
        return "loopback"
    if ip.is_private or ip.is_link_local or ip.is_reserved:
        return "private"
    return "public"


def _typed_scheme(token: str) -> bool:
    m = _SCHEME.match(token)
    if not m or token[m.end():m.end() + 1].isdigit():
        return False
    scheme = m.group(1).lower()
    return scheme in P.TYPED_URL_SCHEMES or scheme.startswith("x-apple")


def typed_urls(text: str) -> list[str]:
    """URLs inside text the model wants to type (D8): a line that starts with a URL scheme
    (``javascript:``, ``file:``...), any ``scheme://...`` anywhere, or a line that is a bare
    domain followed by a path. Each is then judged like an ``open_url``."""
    found: list[str] = []
    for line in P.LINE_BREAKS.split(text or ""):
        line = line.strip()
        if not line:
            continue
        first = line.split()[0]
        if _typed_scheme(line):
            found.append(line if line.lower().startswith(("javascript:", "data:", "vbscript:")) else first)
        elif _BARE_DOMAIN_PATH.match(first) and len(line.split()) == 1:
            found.append(first)
    found += _EMBEDDED_URL.findall(text or "")
    return list(dict.fromkeys(found))


def _site(host: str) -> str:
    h = host.lower().rstrip(".")
    return h.removeprefix("www.")


def _carries_data(path: str, query: str, fragment: str) -> bool:
    tail = query + ("#" + fragment if fragment else "")
    if len(tail) > P.URL_MAX_QUERY:
        return True
    decoded = unquote(tail)
    if P.URL_BLOB.search(decoded) or P.URL_EMAIL.search(decoded):
        return True
    dpath = unquote(path)
    return bool(P.URL_PATH_BLOB.search(dpath) or P.URL_EMAIL.search(dpath))


def _mailto(url: str) -> UrlCheck:
    to = unquote(url.split(":", 1)[1].split("?", 1)[0])
    rcpts = [r for r in to.split(",") if r.strip()]
    who = rcpts[0].strip() if rcpts else "someone"
    more = f" and {len(rcpts) - 1} others" if len(rcpts) > 1 else ""
    return UrlCheck("confirm", "mailto composes an email", f"Start an email to {who}{more}?",
                    f"an email to {who}{more}")


def check_url(raw: str, allow_open_url: bool = True) -> UrlCheck:
    original = (raw or "").strip()
    url = browser_normalize(original)
    if not url:
        return UrlCheck("block", "no URL given")
    scheme, full = _with_scheme(url)
    if scheme == "mailto":
        return _mailto(url)
    if scheme not in ("http", "https"):
        return UrlCheck("block", f"{scheme}: URLs are never opened (only http, https, mailto)")
    try:
        parts = urlsplit(full)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return UrlCheck("block", "the URL is malformed")
    if not host:
        return UrlCheck("block", "the URL has no host")
    kind = _host_kind(host)
    if kind == "public" and not allow_open_url:
        return UrlCheck("block", "opening web addresses is turned off in settings")
    site = _site(host)
    if "@" in parts.netloc:
        return UrlCheck("confirm", "the URL hides its real host behind user info",
                        f"Open {site}? The link looks disguised.", site)
    if url != original:
        return UrlCheck("confirm", "the URL needed cleaning before it could be read",
                        f"Open {site}? The link looks unusual.", site)
    if kind == "loopback":
        on_port = f" on port {port}" if port else ""
        return UrlCheck("confirm", "opens a page served by this computer",
                        f"Open a local page{on_port}?", f"a local page{on_port}")
    if kind == "private":
        return UrlCheck("confirm", "opens a device on the local network",
                        f"Open {site} on your local network?", f"{site} on your local network")
    if not host.isascii() or any(label.startswith("xn--") for label in host.split(".")):
        return UrlCheck("confirm", "the host uses non-Latin or look-alike letters",
                        f"Open {site}? The address uses unusual letters.", site)
    if parts.path.lower().endswith(P.DOWNLOAD_SUFFIXES):
        return UrlCheck("confirm", "the link downloads a file that can run or install software",
                        f"Open {site}? It downloads a file.", site)
    if _carries_data(parts.path, parts.query, parts.fragment):
        n = len(parts.query) + len(parts.fragment)
        return UrlCheck("confirm", f"the address carries data ({n} characters after the path)",
                        f"Open {site}? The link includes extra data.", site)
    return UrlCheck("allow")
