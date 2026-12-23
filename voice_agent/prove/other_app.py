"""A tiny GTK window with one editable text view: the "other app" of the focus-pin scenario (S7)
on Linux. It is a separate process with its own program name (``va-other``), so the agent's
focus tracker sees a different app, and its text is readable through AT-SPI by the probe.

Run: ``python -m voice_agent.prove.other_app [--title TITLE] [--geometry X,Y,W,H]``.
"""
from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="Other app")
    ap.add_argument("--geometry", default="80,520,600,300")
    args = ap.parse_args(argv)
    import gi  # noqa: PLC0415

    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk  # noqa: PLC0415

    GLib.set_prgname("va-other")
    GLib.set_application_name("va-other")
    x, y, w, h = (int(v) for v in args.geometry.split(","))
    win = Gtk.Window(title=args.title)
    win.set_wmclass("va-other", "Va-other")
    win.set_default_size(w, h)
    win.move(x, y)
    view = Gtk.TextView()
    view.get_accessible().set_name("other app text")
    scroll = Gtk.ScrolledWindow()
    scroll.add(view)
    win.add(scroll)
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    view.grab_focus()
    Gtk.main()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
