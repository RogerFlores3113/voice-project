"""Real Windows API checks. Skipped off Windows; on a Windows CI runner (windows-latest) or a PC they
run against the real user32 / UI Automation / SAPI / clipboard, so the ctypes and COM plumbing is
exercised for real, not only the logic around it."""
from __future__ import annotations

import ctypes
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="needs real Windows")


def test_dpi_awareness_is_physical():
    import voice_agent  # noqa: F401  (importing the package sets it)
    from voice_agent.screen import dpi

    assert dpi.current_awareness() in dpi.PHYSICAL_MODES
    assert dpi.executor_divisor() == 1.0
    assert dpi.system_scale() >= 1.0


def test_sendinput_struct_sizes():
    from ctypes import wintypes

    from voice_agent.screen.windows import Win32

    w = Win32.__new__(Win32)
    w.ct, w.wt = ctypes, wintypes
    INPUT, KEYBDINPUT, MOUSEINPUT = w._input_struct()  # noqa: N806
    if struct.calcsize("P") == 8:
        assert ctypes.sizeof(INPUT) == 40 and ctypes.sizeof(MOUSEINPUT) == 32 and ctypes.sizeof(KEYBDINPUT) == 24
    else:
        assert ctypes.sizeof(INPUT) == 28


def test_process_table_and_ancestors():
    from voice_agent.screen import windows as W

    api = W.get_api()
    table = api.processes()
    assert os.getpid() in table
    assert table[os.getpid()][1].lower().startswith("python")
    assert W.stem(api.process_name(os.getpid())).lower().startswith("python")
    chain = W.ancestor_pids()
    assert os.getpid() not in chain
    assert all(table.get(p, (0, ""))[1].lower() != "explorer.exe" for p in chain)
    assert W.self_elevated() in (True, False)


def test_clipboard_roundtrip_and_restore():
    from voice_agent.actions import windows as WA

    cb = WA.Clipboard()
    before = cb.get_text()
    try:
        cb.set_text("va-test café ✓", private=True)
        assert cb.get_text() == "va-test café ✓"
    finally:
        if before is not None:
            cb.set_text(before, private=False)


@pytest.fixture
def notepad(tmp_path):
    from voice_agent.screen import windows as W

    doc = tmp_path / "va-real-uia.txt"
    doc.write_text("hello from uia", encoding="utf-8")
    proc = subprocess.Popen([os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "notepad.exe"),
                             str(doc)])
    hwnd = None
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and not hwnd:
        wins = W.windows_of(title_contains="va-real-uia")
        hwnd = wins[0] if wins else None
        time.sleep(0.2)
    if not hwnd:
        proc.kill()
        pytest.skip("Notepad's window did not appear (no interactive desktop?)")
    yield hwnd
    pid = W.get_api().window_pid(hwnd)
    subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
    proc.kill()


def test_uia_reads_notepad(notepad):
    from voice_agent.screen import a11y_win as A
    from voice_agent.screen import windows as W

    acc = A.WindowsAccessibility()
    walk = A._Walk(time.monotonic() + 5.0)
    els = acc._walk_hwnd(acc._client(), notepad, "Notepad", 300, walk)
    assert els, "UI Automation returned no elements for Notepad"
    texts = [(e.role, e.label, e.value) for e in els]
    assert any("hello from uia" in (e.value or "") or "hello from uia" in e.label for e in els), texts
    assert any(e.role in ("menu item", "button", "tab") for e in els), texts
    app = W.resolve_app(notepad)
    assert app is not None and app[0].lower() == "notepad"


def test_activation_brings_notepad_forward(notepad):
    from voice_agent.screen import windows as W

    ok = W.activate_window(notepad, timeout_s=3.0)
    front = W.frontmost_window()
    if not ok:
        pytest.skip(f"foreground lock held by {front}")  # reported, not hidden: see the skip reason
    assert front is not None and front.name.lower() == "notepad"
    assert W.front_window_title(front.pid) and "va-real-uia" in W.front_window_title(front.pid)


def test_prove_probe_reads_notepad(notepad):
    from voice_agent.prove.platform_windows import UiaProbe, WindowsPlatform

    p = WindowsPlatform()
    p._hwnds["editor"] = notepad
    assert "hello from uia" in p.editor_text()
    assert UiaProbe().document_text(notepad) is not None or p._edit_child(notepad)


def test_sapi_synthesizes_a_16khz_wav(tmp_path):
    import wave

    from voice_agent.audio.tts import windows_speech_to_wav

    try:
        out = windows_speech_to_wav("type hello world", tmp_path / "s.wav")
    except RuntimeError as e:
        pytest.skip(f"no Windows speech voice installed here: {e}")
    with wave.open(str(out), "rb") as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1 and w.getnframes() > 8000


def test_doctor_windows_rows_run(tmp_path):
    from voice_agent import doctor
    from voice_agent.config import Config

    rows = {r.name: r for r in doctor.run_checks(Config(), list_models=lambda h, r: [])}
    for name in ("UI Automation", "DPI awareness", "Administrator", "ffmpeg"):
        assert name in rows
    assert rows["UI Automation"].status == "OK", rows["UI Automation"].detail
    assert rows["DPI awareness"].status == "OK", rows["DPI awareness"].detail


def test_hotkey_vk_names_cover_the_defaults():
    from voice_agent.config import HotkeyConfig
    from voice_agent.prove.platform_windows import combo_events, key_to_vk

    cfg = HotkeyConfig()
    assert key_to_vk(cfg.push_to_talk)[0] == 0xA3  # right Ctrl
    assert len(combo_events(cfg.kill)) == 6
    assert Path(sys.executable).exists()
