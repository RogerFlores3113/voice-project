"""Independent AT-SPI probe, run as its own process by the Linux harness adapter:
``python -m voice_agent.prove.atspi_probe PID`` prints ``{"text": ...}`` with the text of the
first showing, editable text widget of that process (``null`` when there is none).

A separate process keeps the probe independent of the agent (it shares no code or connection
with the agent's accessibility layer) and keeps its AT-SPI calls off the agent's threads
(libatspi is not thread safe).
"""
from __future__ import annotations

import json
import sys
from typing import Any


def find_text(acc: Any, pyatspi: Any, depth: int = 0) -> Any:
    if acc is None or depth > 30:
        return None
    try:
        st = acc.getState()
        if acc.getRoleName() == "text" and st.contains(pyatspi.STATE_EDITABLE) and st.contains(pyatspi.STATE_SHOWING):
            return acc
        for i in range(acc.childCount):
            found = find_text(acc.getChildAtIndex(i), pyatspi, depth + 1)
            if found is not None:
                return found
    except Exception:
        return None
    return None


def text_of(pid: int) -> str | None:
    import pyatspi

    desktop = pyatspi.Registry.getDesktop(0)
    for i in range(desktop.childCount):
        try:
            app = desktop.getChildAtIndex(i)
            if app is None or app.get_process_id() != pid:
                continue
        except Exception:
            continue
        node = find_text(app, pyatspi)
        if node is not None:
            t = node.queryText()
            return t.getText(0, t.characterCount)
    return None


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    print(json.dumps({"text": text_of(int(args[0]))}))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
