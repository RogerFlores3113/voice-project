"""Logging: stderr + rotating file under data_dir()/logs.

Never logs screenshots (bytes are summarised), and redacts typed text, secrets and the UI
token unless ``debug.log_typed_text`` is on (secrets and the token are redacted always).
Tracebacks go to the log file; stderr shows them only with ``-v``.
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import re
import sys
from pathlib import Path
from typing import Any

LOGGER_NAME = "voice_agent"
_MARK = "_voice_agent_handler"

_TYPED_PATTERNS = [
    # text='...' / text="..." (repr of Action) and "text": "..." (JSON)
    re.compile(r"""(\btext\s*=\s*)(['"])(?:\\.|(?!\2).)*\2"""),
    re.compile(r"""(["']text["']\s*:\s*)(["'])(?:\\.|(?!\2).)*\2"""),
]
_SECRET_PATTERNS = [
    re.compile(r"(\btoken=)[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\b(?:\d[ -]?){13,19}\b"),                      # card-number-like digit runs
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),                       # SSN shape
    re.compile(r"\b(?:sk|pk|rk|ghp|gho|xox[abp])[-_][A-Za-z0-9_\-]{10,}\b"),  # API key shapes
]


def redact(message: str, log_typed_text: bool = False) -> str:
    out = message
    if not log_typed_text:
        for p in _TYPED_PATTERNS:
            out = p.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]{m.group(2)}", out)
    for p in _SECRET_PATTERNS:
        if p.groups:
            out = p.sub(lambda m: f"{m.group(1)}[redacted]", out)
        else:
            out = p.sub("[redacted]", out)
    return out


def _scrub_arg(a: Any) -> Any:
    if isinstance(a, (bytes, bytearray, memoryview)):
        return f"<{len(a)} bytes>"
    return a


class RedactFilter(logging.Filter):
    def __init__(self, log_typed_text: bool = False) -> None:
        super().__init__()
        self.log_typed_text = log_typed_text

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if record.args:
                if isinstance(record.args, dict):
                    record.args = {k: _scrub_arg(v) for k, v in record.args.items()}
                else:
                    record.args = tuple(_scrub_arg(a) for a in record.args)
            msg = record.getMessage()
        except Exception:
            return True
        record.msg = redact(msg, self.log_typed_text)
        record.args = None
        return True


class BriefFormatter(logging.Formatter):
    """Formats without tracebacks (the one-line message is enough on a terminal)."""

    def format(self, record: logging.LogRecord) -> str:
        saved = record.exc_info, record.exc_text, record.stack_info
        record.exc_info = record.exc_text = record.stack_info = None
        try:
            return super().format(record)
        finally:
            record.exc_info, record.exc_text, record.stack_info = saved


def setup_logging(cfg: Any = None, *, verbose: bool = False, to_file: bool = True,
                  log_dir: Path | None = None, stderr_level: int | None = None) -> Path | None:
    """Configure the ``voice_agent`` logger. Idempotent. Returns the log file path (or None)."""
    level_name = "DEBUG" if verbose else str(getattr(getattr(cfg, "debug", None), "log_level", "INFO") or "INFO")
    level = getattr(logging, level_name.upper(), logging.INFO)
    log_typed = bool(getattr(getattr(cfg, "debug", None), "log_typed_text", False))

    logger = logging.getLogger(LOGGER_NAME)
    for h in list(logger.handlers):
        if getattr(h, _MARK, False):
            logger.removeHandler(h)
            h.close()
    logger.setLevel(level)
    logger.propagate = False
    fmt_cls = logging.Formatter if verbose else BriefFormatter
    fmt = fmt_cls("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S")
    flt = RedactFilter(log_typed)

    err = logging.StreamHandler(sys.stderr)
    err.setFormatter(fmt)
    err.addFilter(flt)
    if stderr_level is not None and not verbose:
        err.setLevel(stderr_level)
    setattr(err, _MARK, True)
    logger.addHandler(err)

    # uvicorn's access log would print request URLs including ?token=: keep it quiet and redacted.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.setLevel(logging.WARNING if not verbose else logging.INFO)
        if not any(isinstance(f, RedactFilter) for f in lg.filters):
            lg.addFilter(flt)

    path: Path | None = None
    if to_file:
        try:
            if log_dir is None:
                from voice_agent.config import data_dir
                log_dir = data_dir() / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(log_dir, 0o700)
            except OSError:
                pass
            path = log_dir / "voice-agent.log"
            fh = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
            fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
            fh.addFilter(flt)
            setattr(fh, _MARK, True)
            logger.addHandler(fh)
        except OSError as e:
            logger.warning("file logging disabled: %s", e)
            path = None
    return path
