"""logging_setup: redaction, no screenshot bytes, rotating file in the data dir."""
from __future__ import annotations

import logging

import pytest

from voice_agent.config import Config
from voice_agent.logging_setup import redact, setup_logging


@pytest.fixture(autouse=True)
def restore_logging():
    """setup_logging() reconfigures the shared 'voice_agent' logger; undo it so other tests' caplog works."""
    import logging as _logging

    names = ("voice_agent", "uvicorn", "uvicorn.error", "uvicorn.access")
    saved = {n: (_logging.getLogger(n).handlers[:], _logging.getLogger(n).filters[:],
                 _logging.getLogger(n).level, _logging.getLogger(n).propagate) for n in names}
    yield
    for n, (handlers, filters, level, propagate) in saved.items():
        lg = _logging.getLogger(n)
        for h in lg.handlers[:]:
            if h not in handlers:
                lg.removeHandler(h)
                h.close()
        lg.filters[:] = filters
        lg.setLevel(level)
        lg.propagate = propagate


def test_redact_typed_text_and_secrets() -> None:
    s = "Action(kind='type', text='my secret note') token=abcdefghijklmnop card 4111 1111 1111 1111"
    out = redact(s)
    assert "my secret note" not in out and "text='[redacted]'" in out
    assert "abcdefghijklmnop" not in out and "4111" not in out
    assert '"text": "[redacted]"' in redact('{"kind": "type", "text": "hello"}')
    assert "hello" in redact('{"text": "hello"}', log_typed_text=True)
    assert "sk-abcdefghijklmnop" not in redact("key sk-abcdefghijklmnop", log_typed_text=True)


def test_setup_logging_file_and_filter(tmp_path) -> None:
    cfg = Config()
    path = setup_logging(cfg, log_dir=tmp_path / "logs")
    assert path is not None and path.parent == tmp_path / "logs"
    log = logging.getLogger("voice_agent.test")
    log.info("typed %s", "text='hunter2'")
    log.info("screenshot %s", b"\x89PNG" * 50)
    for h in logging.getLogger("voice_agent").handlers:
        h.flush()
    content = path.read_text()
    assert "hunter2" not in content and "<200 bytes>" in content and "PNG" not in content
    # idempotent: a second call does not duplicate handlers
    n = len(logging.getLogger("voice_agent").handlers)
    setup_logging(cfg, log_dir=tmp_path / "logs")
    assert len(logging.getLogger("voice_agent").handlers) == n
    setup_logging(cfg, to_file=False)


def test_log_typed_text_opt_in(tmp_path) -> None:
    cfg = Config()
    cfg.debug.log_typed_text = True
    path = setup_logging(cfg, log_dir=tmp_path)
    logging.getLogger("voice_agent.test").info("typed text='visible'")
    for h in logging.getLogger("voice_agent").handlers:
        h.flush()
    assert "visible" in path.read_text()
    setup_logging(cfg, to_file=False)
