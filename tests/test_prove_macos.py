"""macOS prove adapter: permission probes, fail-fast routes, ffmpeg device, audio input (pure parts;
the real calls run on the macOS CI runner)."""
from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path

import pytest

from voice_agent.prove import platform_macos as M
from voice_agent.prove.platform import PlatformUnavailable


def test_script_target_and_error_classes():
    assert M.script_target('tell application "TextEdit"\nactivate\nend tell') == "TextEdit"
    assert M.script_target('tell application "Script Editor" to count documents') == "Script Editor"
    assert M.script_target("return 1") is None
    assert M.classify_osascript_error("execution error: Not authorized to send Apple events to TextEdit. (-1743)") \
        == "denied"
    assert M.classify_osascript_error("execution error: TextEdit got an error: AppleEvent timed out. (-1712)") \
        == "no_answer"
    assert M.classify_osascript_error("syntax error: Expected end of line (-2741)") == "other"


def test_osascript_timeout_is_a_named_permission_problem(monkeypatch):
    def fake_run(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
    monkeypatch.setattr(M.subprocess, "run", fake_run)
    monkeypatch.setattr(M, "responsible_process", lambda pid=None: (77, "/opt/hca/hosted-compute-agent"))
    with pytest.raises(M.AutomationError) as ei:
        M.osascript('tell application "Terminal" to count windows', timeout=1)
    e = ei.value
    assert (e.app, e.kind) == ("Terminal", "no_answer")
    msg = str(e)
    assert "Automation permission for Terminal is missing" in msg
    assert "/opt/hca/hosted-compute-agent" in msg and "com.apple.Terminal" in msg


def test_osascript_denied_and_other_errors(monkeypatch):
    def run(stderr):
        return lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", stderr)
    monkeypatch.setattr(M, "responsible_process", lambda pid=None: None)
    monkeypatch.setattr(M.subprocess, "run", run("Not authorized to send Apple events to TextEdit. (-1743)"))
    with pytest.raises(M.AutomationError) as ei:
        M.osascript('tell application "TextEdit" to count documents')
    assert ei.value.kind == "denied" and "the app that launched voice-agent" in str(ei.value)
    monkeypatch.setattr(M.subprocess, "run", run("some other failure"))
    with pytest.raises(RuntimeError) as ei2:
        M.osascript('tell application "TextEdit" to count documents')
    assert not isinstance(ei2.value, M.AutomationError)


def test_probe_automation(monkeypatch):
    monkeypatch.setattr(M, "osascript", lambda script, timeout=0: "3")
    assert M.probe_automation("TextEdit") is None

    def refuse(script, timeout=0):
        raise M.AutomationError("TextEdit", "denied", "Automation permission for TextEdit is missing")
    monkeypatch.setattr(M, "osascript", refuse)
    assert "TextEdit is missing" in M.probe_automation("TextEdit")


def test_responsible_process_off_macos():
    if sys.platform != "darwin":
        assert M.responsible_process() is None


@pytest.mark.parametrize("listing,expected", [
    ("[AVFoundation indev @ 0x1] AVFoundation video devices:\n"
     "[AVFoundation indev @ 0x1] [0] FaceTime HD Camera\n[AVFoundation indev @ 0x1] [1] Capture screen 0\n"
     "[AVFoundation indev @ 0x1] AVFoundation audio devices:\n[AVFoundation indev @ 0x1] [0] BlackHole 2ch", "1"),
    ("[AVFoundation indev @ 0x2] AVFoundation video devices:\n[AVFoundation indev @ 0x2] [0] Capture screen 0\n"
     "[AVFoundation indev @ 0x2] AVFoundation audio devices:\n", "0"),
    ("no devices", None),
])
def test_avfoundation_screen_index(listing, expected):
    assert M.avfoundation_screen_index(listing) == expected


def test_find_text_area_breadth_first():
    tree = {"role": "AXWindow", "kids": [
        {"role": "AXToolbar", "kids": []},
        {"role": "AXScrollArea", "kids": [{"role": "AXTextArea", "value": "hello", "kids": []}]},
    ]}
    found = M.find_text_area(tree, lambda n: n["kids"], lambda n: n["role"])
    assert found["value"] == "hello"
    assert M.find_text_area({"role": "AXWindow", "kids": []}, lambda n: n["kids"], lambda n: n["role"]) is None


def _plat(automation: dict, ax: bool) -> M.MacPlatform:
    p = M.MacPlatform()
    p.automation = dict(automation)
    p.ax_trusted = ax
    return p


def test_terminal_fails_fast_without_apple_events(monkeypatch):
    def no_call(*a, **k):
        raise AssertionError("osascript must not run when the permission is known to be missing")
    monkeypatch.setattr(M, "osascript", no_call)
    p = _plat({"Terminal": "Automation permission for Terminal is missing: ..."}, ax=True)
    with pytest.raises(PlatformUnavailable, match="Automation permission for Terminal"):
        p.open_terminal()


def test_editor_route(monkeypatch, tmp_path):
    assert _plat({"TextEdit": None}, ax=False)._route("TextEdit") == "applescript"
    assert _plat({}, ax=False)._route("TextEdit") == "applescript"  # before setup: unchanged behaviour
    assert _plat({"TextEdit": "missing"}, ax=True)._route("TextEdit") == "ax"
    with pytest.raises(PlatformUnavailable, match="Accessibility is not granted either"):
        _plat({"TextEdit": "missing"}, ax=False)._route("TextEdit")


def test_editor_ax_route_opens_a_file_and_reads_it_back(monkeypatch, tmp_path):
    opened: list[Path] = []
    state = {"text": ""}

    class FakeAx:
        def __init__(self, app, bundle_id):
            self.app, self.bundle_id = app, bundle_id

        def open(self, path):
            opened.append(path)
            state["text"] = path.read_text()

        def text(self):
            return state["text"]

        def set_frame(self, geometry):
            pass

        def close(self):
            state["text"] = ""

    def no_osascript(*a, **k):
        raise AssertionError("no Apple Events to TextEdit on the AX route")
    monkeypatch.setattr(M, "AxDocs", FakeAx)
    monkeypatch.setattr(M, "osascript", no_osascript)
    monkeypatch.setattr(M.time, "sleep", lambda s: None)
    p = _plat({"TextEdit": "missing", "System Events": "missing"}, ax=True)
    p.workdir = tmp_path
    monkeypatch.setattr(p, "_front", lambda: "TextEdit")
    p.open_editor("the quick brown fox")
    assert opened and opened[0].suffix == ".txt" and opened[0].parent == tmp_path
    assert p.editor_text() == "the quick brown fox"
    p.close_editor()
    assert p._editor_ax is None


def test_hotkey_events_like_a_keyboard():
    ev = M.hotkey_events("<ctrl>+<alt>+<cmd>+k")
    assert ev == [(59, True, 0x40000, True), (58, True, 0xC0000, True), (55, True, 0x1C0000, True),
                  (40, True, 0x1C0000, False), (40, False, 0x1C0000, False),
                  (55, False, 0xC0000, True), (58, False, 0x40000, True), (59, False, 0, True)]
    assert M.hotkey_events("esc") == [(53, True, 0, False), (53, False, 0, False)]
    with pytest.raises(ValueError):
        M.hotkey_events("<ctrl>+%")


def test_send_hotkey_and_ptt_post_tagged_events(monkeypatch):
    posted = []
    monkeypatch.setattr(M.MacPlatform, "_post_key", lambda self, *a: posted.append(a))
    monkeypatch.setattr(M.time, "sleep", lambda s: None)
    p = M.MacPlatform()
    p.send_hotkey("<ctrl>+k")
    assert posted == [(59, True, 0x40000, True), (40, True, 0x40000, False), (40, False, 0x40000, False),
                      (59, False, 0, True)]
    posted.clear()
    p.key_down("alt_r")
    p.key_up("alt_r")
    assert posted == [(61, True, 0x80000, True), (61, False, 0, True)]


def test_mic_input_device_names_the_loopback_input(monkeypatch):
    devices = [{"name": "Apple Virtual Sound Device", "max_input_channels": 2, "max_output_channels": 0},
               {"name": "Apple Virtual Sound Device", "max_input_channels": 0, "max_output_channels": 2},
               {"name": "BlackHole 2ch", "max_input_channels": 2, "max_output_channels": 2},
               {"name": "BlackHole 16ch", "max_input_channels": 16, "max_output_channels": 16}]
    fake = types.SimpleNamespace(query_devices=lambda i=None: devices if i is None else devices[i])
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    p = M.MacPlatform()
    assert p.mic_input_device() == "BlackHole 2ch"
    assert p.audio_paths() == ["device", "file"]
    assert p._device(M.SPEAKER_DEVICE, "input") == 3
    fake2 = types.SimpleNamespace(query_devices=lambda i=None: devices[:2] if i is None else devices[i])
    monkeypatch.setitem(sys.modules, "sounddevice", fake2)
    assert p.mic_input_device() is None and p.audio_paths() == ["file"]


def test_start_recording_reports_an_ffmpeg_that_exits(monkeypatch, tmp_path):
    class DeadProc:
        returncode = 1

        def poll(self):
            return 1

    def fake_popen(cmd, stdin=None, stdout=None, stderr=None):
        assert cmd[cmd.index("-i") + 1] == "0:none"
        stderr.write(b"Input/output error: screen capture not permitted\n")
        return DeadProc()
    monkeypatch.setattr(M.shutil, "which", lambda t: "/usr/bin/" + t)
    monkeypatch.setattr(M.MacPlatform, "_screen_device", lambda self: "0")
    monkeypatch.setattr(M.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(M.time, "sleep", lambda s: None)
    p = M.MacPlatform()
    with pytest.raises(RuntimeError, match="screen capture not permitted"):
        p.start_recording(tmp_path / "video.mp4")
    assert (tmp_path / "ffmpeg.log").exists() and p._rec is None


def test_prove_config_honours_explicit_stt(monkeypatch):
    from voice_agent.prove.runner import prove_config
    monkeypatch.delenv("VA_AUDIO__STT", raising=False)
    assert prove_config("scripted", "macos").audio.stt == "auto"
    monkeypatch.setenv("VA_AUDIO__STT", "faster_whisper")
    assert prove_config("scripted", "macos").audio.stt == "faster_whisper"


def test_check_cli_exit_code(monkeypatch, capsys):
    monkeypatch.setattr(M, "check", lambda timeout=0: {"responsible_process": None, "accessibility_trusted": True,
                                                       "automation": {"TextEdit": "ok", "Terminal": "missing"}})
    assert M.main(["--check"]) == 1
    assert '"Terminal": "missing"' in capsys.readouterr().out
    monkeypatch.setattr(M, "check", lambda timeout=0: {"responsible_process": None, "accessibility_trusted": True,
                                                       "automation": {"TextEdit": "ok"}})
    assert M.main(["--check"]) == 0


def test_hotkeys_darwin_tag_lets_harness_keys_through(monkeypatch):
    """macOS: injected keys are ignored unless the event carries HARNESS_TAG (read by the intercept
    pynput calls right after the callbacks for the same event)."""
    import asyncio

    from voice_agent.ui import hotkeys as H

    fired = []

    class Cfg:
        push_to_talk, kill, triple_esc_stops = "alt_r", "", False

    class KB:
        Key = types.SimpleNamespace(alt_r="alt_r", esc="esc")

        class HotKey:
            def __init__(self, keys, cb):
                pass

        class Listener:
            def __init__(self, on_press=None, on_release=None, darwin_intercept=None):
                self.kw = darwin_intercept
                self.daemon = False

            def start(self):
                pass

    loop = asyncio.new_event_loop()
    try:
        monkeypatch.setattr(H, "_ax_trusted", lambda: True)
        monkeypatch.setattr(H, "parse_key", lambda name, kb: name)
        monkeypatch.setattr(H, "same_key", lambda a, b: a == b)
        m = H.HotkeyManager(Cfg(), loop, on_ptt_press=lambda: fired.append("press"),
                            on_ptt_release=lambda: fired.append("release"), keyboard=KB, platform="darwin")
        m._post = lambda cb: cb() if cb else None
        assert m.start() and m.darwin_tags and m._listener.kw == m._darwin_intercept
        monkeypatch.setattr(H, "_darwin_user_data", lambda ev: ev)
        m._on_press("alt_r", True)          # the agent's own posted key: no tag
        m._darwin_intercept(None, 0)
        assert fired == []
        m._on_press("alt_r", True)          # the harness's key
        m._darwin_intercept(None, H.HARNESS_TAG)
        m._on_release("alt_r", True)
        m._darwin_intercept(None, H.HARNESS_TAG)
        assert fired == ["press", "release"]
        m._on_press("alt_r", False)         # a real keyboard: unchanged
        assert fired == ["press", "release", "press"]
    finally:
        loop.close()


def test_resample_and_device_rate():
    import numpy as np
    a = np.sin(np.linspace(0, 20, 1600)).astype(np.float32)
    up = M.resample(a, 16000, 48000)
    assert len(up) == 4800 and abs(float(up[3]) - float(a[1])) < 1e-6
    down = M.resample(up, 48000, 16000)
    assert len(down) == 1600 and float(np.abs(down - a).max()) < 0.02
    assert len(M.resample(a, 16000, 44100)) == 4410
    assert M.resample(a, 16000, 16000) is not None
    sd = types.SimpleNamespace(query_devices=lambda dev, kind=None: {"default_samplerate": 48000.0})
    assert M.device_rate(sd, 3) == 48000
    assert M.device_rate(types.SimpleNamespace(), 3) == 48000


def test_play_to_mic_uses_one_persistent_output_at_the_device_rate(monkeypatch, tmp_path):
    import threading

    import numpy as np

    from voice_agent.audio.capture import wav_bytes
    wav = tmp_path / "x.wav"
    wav.write_bytes(wav_bytes(np.full(1600, 0.5, dtype=np.float32)))
    opened, heard = [], []

    class FakeOut:
        def __init__(self, samplerate, channels, dtype, device, callback):
            self.kw = dict(samplerate=samplerate, device=device)
            self.cb, self.active, self.stopped = callback, True, threading.Event()
            opened.append(self)

        def start(self):
            def run():
                while not self.stopped.is_set():
                    out = np.zeros((480, 1), dtype=np.float32)
                    self.cb(out, 480, None, None)
                    heard.append(out[:, 0].copy())
                    time.sleep(0.001)
            threading.Thread(target=run, daemon=True).start()

        def stop(self):
            self.stopped.set()

        def close(self):
            self.active = False

    devices = [{"name": "BlackHole 2ch", "max_input_channels": 2, "max_output_channels": 2,
                "default_samplerate": 48000.0}]
    fake = types.SimpleNamespace(query_devices=lambda i=None, kind=None: devices if i is None else devices[i],
                                 OutputStream=FakeOut)
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    import time
    p = M.MacPlatform()
    p.workdir = tmp_path
    p._open_player()
    p.play_to_mic(wav)
    p.play_to_mic(wav)
    assert len(opened) == 1 and opened[0].kw == {"samplerate": 48000, "device": 0}
    total = np.concatenate(heard)
    assert int((total > 0.4).sum()) == 2 * 4800  # both phrases, resampled to 48 kHz
    p.teardown()
    assert opened[0].stopped.is_set()


def test_mic_input_reopens_a_stream_that_stopped_by_itself():
    import asyncio

    import numpy as np

    from voice_agent.audio.capture import MicInput

    streams = []

    class Stream:
        def __init__(self, samplerate, channels, dtype, blocksize, device, callback, finished_callback):
            self.cb, self.fin, self.active = callback, finished_callback, False
            streams.append(self)

        def start(self):
            self.active = True

        def stop(self):
            self.active = False
            self.fin()

        def close(self):
            pass

    async def main():
        mic = MicInput(types.SimpleNamespace(input_device="BlackHole 2ch"),
                       sd_module=types.SimpleNamespace(InputStream=Stream))
        await mic.start()
        streams[0].active = False
        streams[0].fin()  # CoreAudio stopped it (AUHAL -10863)
        released = asyncio.Event()
        rec = asyncio.create_task(mic.record_until_released(released))
        await asyncio.sleep(0.05)
        assert len(streams) == 2 and mic.restarts == 1
        block = np.full((512, 1), 0.3, dtype=np.float32)
        streams[1].cb(block, 512, None, None)
        streams[1].active = False
        streams[1].fin()  # dies again mid-phrase: reopened without waiting for the next phrase
        await asyncio.sleep(0.4)
        assert len(streams) == 3
        streams[2].cb(block, 512, None, None)
        await asyncio.sleep(0.01)
        released.set()
        audio = await rec
        assert float(audio.max()) == pytest.approx(0.3) and int((audio > 0.2).sum()) == 1024
        await mic.aclose()
        assert mic.restarts == 2  # our own close is not a death

    asyncio.run(main())