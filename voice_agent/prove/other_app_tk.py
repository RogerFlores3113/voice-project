"""A tiny Tk window with one text box: the "other app" of the focus-pin scenario (S7) on Windows
(and anywhere Tk exists). It runs as its own process (``pythonw``), so the agent's focus tracker
sees a different app, and it writes its text to ``--file`` after every change, so the probe reads
what was typed into it from disk without going through the agent or accessibility.

Run: ``python -m voice_agent.prove.other_app_tk --file PATH [--title TITLE] [--geometry X,Y,W,H]``.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


def save(path: Path, text: str) -> None:
    """Write atomically (the probe may read at any moment)."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def geometry_string(geometry: str) -> str:
    """"X,Y,W,H" -> Tk's "WxH+X+Y"."""
    x, y, w, h = (int(v) for v in geometry.split(","))
    return f"{w}x{h}+{x}+{y}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True, type=Path)
    ap.add_argument("--title", default="va-other")
    ap.add_argument("--geometry", default="120,160,700,420")
    args = ap.parse_args(argv)
    import tkinter as tk  # noqa: PLC0415

    save(args.file, "")
    root = tk.Tk()
    root.title(args.title)
    root.geometry(geometry_string(args.geometry))
    text = tk.Text(root, wrap="word", font=("Segoe UI", 12))
    text.pack(fill="both", expand=True)

    def changed(_event: object = None) -> None:
        save(args.file, text.get("1.0", "end-1c"))

    text.bind("<KeyRelease>", changed)
    text.bind("<<Paste>>", lambda e: root.after(50, changed))
    root.after(300, lambda: (root.lift(), root.focus_force(), text.focus_set()))

    def poll() -> None:  # catches input that produced no key release (IME, Unicode SendInput)
        changed()
        root.after(250, poll)

    root.after(250, poll)
    root.mainloop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
