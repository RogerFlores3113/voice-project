"""The Windows proof adapter (prove/platform_windows.py) with a fake Win32, processes and audio."""
from __future__ import annotations

import sys
import types
import wave
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import numpy as np
import pytest

from tests.win_fakes import FakeWin32, FakeWindow
from voice_agent.prove import platform_windows as PW
from voice_agent.prove.platform import PlatformUnavailable, ProvePlatform
from voice_agent.ui.hotkeys import HARNESS_TAG


def test_key_to_vk_and_combo_events():
    assert PW.key_to_vk("ctrl_r") == (0xA3, True)
    assert PW.key_to_vk("<alt>") == (0x12, False)
    assert PW.key_to_vk("k") == (0x4B, False)
    assert PW.key_to_vk("F13") == (0x7C, False)
    with pytest.raises(ValueError):
        PW.key_to_vk("hyper")
    ev = PW.combo_events("<ctrl>+<alt>+k")
    assert ev == [(0x11, False, False), (0x12, False, False), (0x4B, False, False),
                  (0x4B, True, False), (0x12, True, False), (0x11, True, False)]
    with pytest.raises(ValueError):
        PW.combo_events("+")


def test_helpers():
    assert PW.ps_quote("it's") == "'it''s'"
    assert PW.normalize_newlines("a\r\nb\rc\n") == "a\nb\nc\n"
    assert PW.button_matches("Do&n't Save") and PW.button_matches("Don\u2019t save")
    assert not PW.button_matches("Save")
    cmd = PW.gdigrab_command(Path("v.mp4"), "CABLE Output (VB-Audio Virtual Cable)")
    assert cmd[cmd.index("-f") + 1] == "gdigrab" and "audio=CABLE Output (VB-Audio Virtual Cable)" in cmd
    assert "dshow" not in PW.gdigrab_command(Path("v.mp4"))


DEVICES_CABLE = [
    {"name": "Microphone (Realtek(R) Audio)", "max_input_channels": 2, "max_output_channels": 0, "hostapi": 0},
    {"name": "CABLE Input (VB-Audio Virtual C", "max_input_channels": 0, "max_output_channels": 2, "hostapi": 0},
    {"name": "CABLE Output (VB-Audio Virtual Cable)", "max_input_channels": 2, "max_output_channels": 0, "hostapi": 1},
    {"name": "CABLE Input (VB-Audio Virtual Cable)", "max_input_channels": 0, "max_output_channels": 2, "hostapi": 2},
    {"name": "Stereo Mix (Realtek(R) Audio)", "max_input_channels": 2, "max_output_channels": 0, "hostapi": 0},
]
HOSTAPIS = [{"name": "MME"}, {"name": "Windows DirectSound"}, {"name": "Windows WASAPI"}]


def test_pick_devices():
    r = PW.pick_devices(DEVICES_CABLE, HOSTAPIS)
    assert r["mode"] == "cable" and r["play"] == 1  # MME resamples 16 kHz itself
    assert r["record_name"] == "CABLE Output (VB-Audio Virtual Cable)" and r["loopback"] == 4
    mix_only = [DEVICES_CABLE[0], DEVICES_CABLE[4]]
    r = PW.pick_devices(mix_only, HOSTAPIS)
    assert r["mode"] == "stereo_mix" and r["record_name"].startswith("Stereo Mix")
    assert PW.pick_devices([DEVICES_CABLE[0]], HOSTAPIS)["mode"] is None
    assert PW.pick_devices([], None)["mode"] is None


def test_pad_wav(tmp_path):
    src = tmp_path / "in.wav"
    with wave.open(str(src), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(22050)
        w.writeframes((np.ones(22050) * 1000).astype("<i2").tobytes())
    out = PW.pad_wav(src, tmp_path / "out.wav")
    with wave.open(str(out), "rb") as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1
        assert abs(w.getnframes() / 16000 - (1.0 + PW.LEAD_SILENCE_S + PW.TAIL_SILENCE_S)) < 0.01


# ---- the adapter end to end with fakes ---------------------------------------------------------

class Proc:
    next_pid = 9000

    def __init__(self, cmd, **kw):
        self.cmd, self.kw = cmd, kw
        Proc.next_pid += 1
        self.pid = Proc.next_pid
        self.alive = True
        self.stdin = SimpleNamespace(write=lambda b: None, flush=lambda: None, close=lambda: None)

    def poll(self):
        return None if self.alive else 0

    def kill(self):
        self.alive = False

    def wait(self, t=None):
        self.alive = False
        return 0


class Uia:
    def __init__(self, api):
        self.api = api
        self.invoked = []

    def document_text(self, hwnd):
        return self.api.wins[hwnd].text if hwnd in self.api.wins else None

    def invoke_button(self, hwnd, wanted=PW.DONT_SAVE):
        self.invoked.append(hwnd)
        # pressing "Don't save" closes the Notepad window
        for h in list(self.api.wins):
            if "va-editor" in self.api.wins[h].title:
                del self.api.wins[h]
                self.api.z.remove(h)
        return True


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


class World:
    """A fake Windows desktop where launched programs open windows."""

    def __init__(self, classic=True):
        self.api = FakeWin32([], procs={1: (0, "explorer.exe")})
        self.api.allow = {"set_foreground"}
        self.classic = classic
        self.procs: list[Proc] = []
        self.runs: list[list[str]] = []
        self.next_hwnd = 100

    def hwnd(self):
        self.next_hwnd += 1
        return self.next_hwnd

    def popen(self, cmd, **kw):
        p = Proc(cmd, **kw)
        self.procs.append(p)
        exe = PureWindowsPath(cmd[0]).name.lower()
        if exe == "notepad.exe":
            doc = Path(cmd[1])
            h, child = self.hwnd(), self.hwnd()
            title = f"{doc.name} - Notepad"
            self.api.add(FakeWindow(h, p.pid, title, "Notepad", children=[child] if self.classic else [],
                                    text="" if self.classic else doc.read_text(encoding="utf-8")), front=True)
            self.api.add(FakeWindow(child, p.pid, "", "Edit", visible=True, text=doc.read_text(encoding="utf-8"),
                                    owner=h))
            self.api.procs[p.pid] = (1, "notepad.exe" if self.classic else "Notepad.exe")
        elif exe in ("conhost.exe", "powershell.exe"):
            self.api.add(FakeWindow(self.hwnd(), p.pid, PW.TERMINAL_TITLE, "ConsoleWindowClass"), front=True)
            self.api.procs[p.pid] = (1, "powershell.exe")
        elif exe == "explorer.exe":
            self.api.add(FakeWindow(self.hwnd(), 1, PureWindowsPath(cmd[1]).name or Path(cmd[1]).name,
                                    "CabinetWClass"), front=True)
        elif "pythonw" in exe or "python" in exe:
            self.api.add(FakeWindow(self.hwnd(), p.pid, PW.OTHER_TITLE, "TkTopLevel"), front=True)
            self.api.procs[p.pid] = (1, "pythonw.exe")
            Path(cmd[cmd.index("--file") + 1]).write_text("", encoding="utf-8")
        return p

    def run(self, cmd, timeout=15.0, **kw):
        self.runs.append(cmd)
        return SimpleNamespace(returncode=0, stdout="", stderr="")


class SD:
    def __init__(self, devices=DEVICES_CABLE):
        self.devices = devices
        self.played = []

    def query_devices(self):
        return self.devices

    def query_hostapis(self):
        return HOSTAPIS

    def play(self, data, sr, device=None, blocking=False):
        self.played.append((len(data), sr, device, blocking))


@pytest.fixture
def plat(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "comtypes", types.ModuleType("comtypes"))
    world = World()
    clock = FakeClock()
    p = PW.WindowsPlatform(api=world.api, run=world.run, popen=world.popen, sd=SD(), uia=Uia(world.api),
                           which=lambda b: rf"C:\Windows\System32\{b}", sleep=clock.sleep, clock=clock,
                           platform="win32")
    p.setup(tmp_path)
    p.world = world  # type: ignore[attr-defined]
    return p


def test_is_a_prove_platform(plat):
    assert isinstance(plat, ProvePlatform) and plat.name == "windows"


def test_setup_refuses_off_windows(tmp_path):
    with pytest.raises(PlatformUnavailable, match="only runs on Windows"):
        PW.WindowsPlatform(platform="linux").setup(tmp_path)


def test_setup_needs_comtypes(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "comtypes", None)
    p = PW.WindowsPlatform(api=FakeWin32(), which=lambda b: "x", platform="win32")
    with pytest.raises(PlatformUnavailable, match="comtypes"):
        p.setup(tmp_path)


def test_editor_open_probe_close_classic(plat):
    plat.open_editor("the quick brown fox")
    assert plat.editor_text() == "the quick brown fox"
    assert plat.editor_app_name() == "notepad"
    hwnd = plat._hwnds["editor"]
    assert plat.world.api.fg == hwnd
    assert ("move", hwnd, *PW.EDITOR_GEOMETRY) in plat.world.api.calls
    plat.world.api.wins[plat._edit_child(hwnd)].text = "the quick brown fox\r\nhello world"
    assert plat.editor_text() == "the quick brown fox\nhello world"
    plat.close_editor()
    assert ("post_close", hwnd) in plat.world.api.calls
    assert plat.uia.invoked  # the "save changes?" prompt was answered with Don't save
    assert hwnd not in plat.world.api.wins


def test_each_scenario_gets_a_fresh_document(plat):
    plat.open_editor("")
    first = plat._doc
    plat.open_editor("")
    assert plat._doc != first and plat._doc.name == f"{PW.DOC_PREFIX}2.txt"


def test_windows11_notepad_closes_only_our_tab(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "comtypes", types.ModuleType("comtypes"))
    world = World(classic=False)
    clock = FakeClock()
    p = PW.WindowsPlatform(api=world.api, run=world.run, popen=world.popen, sd=SD(), uia=Uia(world.api),
                           which=lambda b: b, sleep=clock.sleep, clock=clock, platform="win32")
    p.setup(tmp_path)
    p.open_editor("hello")
    assert p.editor_text() == "hello" and p.editor_app_name() == "Notepad"
    hwnd = p._hwnds["editor"]
    p.close_editor()
    sent = world.api.keys_sent[-1][0]
    assert sent == [(0x11, False, False), (0x57, False, False), (0x57, True, False), (0x11, True, False)]  # ctrl+W
    assert ("post_close", hwnd) not in world.api.calls


def test_editor_never_ready_is_a_setup_problem(plat):
    plat._uia = SimpleNamespace(document_text=lambda h: None, invoke_button=lambda h, w=None: False)
    plat.world.classic = False
    with pytest.raises(PlatformUnavailable, match="could not be read"):
        plat.open_editor("x")


def test_terminal_and_marker(plat):
    plat.open_terminal()
    proc = plat._procs["terminal"]
    assert Path(proc.cmd[0]).name.lower() in ("conhost.exe", "powershell.exe")
    script = proc.cmd[-1]
    assert "WindowTitle='va-terminal'" in script and str(plat.markers) in script
    assert plat.marker_command(plat.markers / "va_yes.txt") == "New-Item -ItemType File 'va_yes.txt'"
    assert plat.marker_command(Path(r"C:\other dir\it's.txt")).endswith("'C:\\other dir\\it''s.txt'")
    plat.close_terminal()
    assert any(r[:3] == ["taskkill", "/F", "/T"] for r in plat.world.runs)


def _with_conhost(plat):
    plat.exists = lambda path: True
    return plat


def test_terminal_is_a_classic_console_without_inherited_std_handles(plat):
    _with_conhost(plat).open_terminal()
    proc = plat._procs["terminal"]
    assert PureWindowsPath(proc.cmd[0]).name.lower() == "conhost.exe"
    assert PureWindowsPath(proc.cmd[1]).name.lower() == "powershell.exe"
    assert not {"stdin", "stdout", "stderr"} & set(proc.kw)  # see _spawn_console
    assert plat.terminal_launch == "conhost" and plat.terminal_notes == []
    plat.close_terminal()
    assert ["taskkill", "/F", "/T", "/PID", str(proc.pid)] in plat.world.runs


def test_terminal_falls_back_when_conhost_exits_at_once(plat):
    _with_conhost(plat)
    real = plat.world.popen

    def popen(cmd, **kw):
        if PureWindowsPath(cmd[0]).name.lower() == "conhost.exe":
            p = Proc(cmd, **kw)
            p.alive = False  # gone before any window showed up
            plat.world.procs.append(p)
            return p
        return real(cmd, **kw)
    plat._popen_fn = popen
    plat.open_terminal()
    proc = plat._procs["terminal"]
    assert PureWindowsPath(proc.cmd[0]).name.lower() == "powershell.exe"
    assert proc.kw["creationflags"] == PW.CREATE_NEW_CONSOLE
    assert plat.terminal_launch == "new console"
    assert any("conhost: the process exited with code 0" in n for n in plat.terminal_notes)


def test_terminal_that_never_shows_reports_every_attempt(plat):
    _with_conhost(plat)

    def popen(cmd, **kw):
        p = Proc(cmd, **kw)
        plat.world.procs.append(p)
        return p  # runs, but never opens a window
    plat._popen_fn = popen
    with pytest.raises(PlatformUnavailable) as e:
        plat.open_terminal()
    msg = str(e.value)
    assert "conhost: no window titled 'va-terminal'" in msg and "new console: no window" in msg
    assert sum(1 for r in plat.world.runs if r[:3] == ["taskkill", "/F", "/T"]) >= 2  # both killed


def test_terminal_in_windows_terminal_is_closed_by_window_not_by_killing_it(plat):
    world = plat.world
    wt_pid = 7777
    world.api.procs[wt_pid] = (1, "WindowsTerminal.exe")

    def popen(cmd, **kw):  # the default terminal hosts the new console
        p = Proc(cmd, **kw)
        world.procs.append(p)
        world.api.add(FakeWindow(world.hwnd(), wt_pid, PW.TERMINAL_TITLE, "CASCADIA_HOSTING_WINDOW_CLASS"),
                      front=True)
        return p
    plat._popen_fn = popen
    plat.open_terminal()
    hwnd = plat._hwnds["terminal"]
    plat.close_terminal()
    assert ["taskkill", "/F", "/T", "/PID", str(wt_pid)] not in world.runs
    assert ("post_close", hwnd) in world.api.calls


def test_a_stale_terminal_window_is_not_taken_for_the_new_one(plat):
    world = plat.world
    world.api.procs[5555] = (1, "conhost.exe")
    world.api.add(FakeWindow(world.hwnd(), 5555, PW.TERMINAL_TITLE, "ConsoleWindowClass"))
    plat.open_terminal()
    assert world.api.window_pid(plat._hwnds["terminal"]) == plat._procs["terminal"].pid


def test_other_app_and_its_text(plat, monkeypatch):
    monkeypatch.setattr(plat, "_tk_available", lambda: True)
    name = plat.bring_other_app_to_front()
    assert name == "pythonw"
    assert plat.world.api.fg == plat._hwnds["other"]
    plat._other_file.write_text("typed by mistake", encoding="utf-8")
    assert plat.other_app_text() == "typed by mistake"
    plat.close_other_app()
    assert "other" not in plat._procs


def test_other_app_falls_back_to_explorer(plat, monkeypatch):
    monkeypatch.setattr(plat, "_tk_available", lambda: False)
    assert plat.bring_other_app_to_front() == "explorer"
    assert plat.other_app_text() is None
    hwnd = plat._hwnds["other"]
    plat.close_other_app()
    assert ("post_close", hwnd) in plat.world.api.calls


def test_hotkeys_are_tagged(plat):
    plat.send_hotkey("<ctrl>+<alt>+k")
    events, tag = plat.world.api.keys_sent[-1]
    assert tag == HARNESS_TAG and events[0] == (0x11, False, False)
    plat.key_down("ctrl_r")
    plat.key_up("ctrl_r")
    assert plat.world.api.keys_sent[-2][0] == [(0xA3, False, True)]
    assert plat.world.api.keys_sent[-1][0] == [(0xA3, True, True)]


def test_blocked_send_input_is_reported(plat):
    plat.world.api.send_keys = lambda events, extra_info=0: 0
    with pytest.raises(PlatformUnavailable, match="SendInput"):
        plat.send_hotkey("<ctrl>+<alt>+k")


def test_overlay_rect_and_click(plat):
    import os

    assert plat.overlay_window_rect() is None
    plat.world.api.add(FakeWindow(500, os.getpid(), PW.OVERLAY_TITLE, rect=(1500, 48, 540, 720)))
    assert plat.overlay_window_rect() == (1500, 48, 540, 720)
    plat.click(1600, 60)
    assert ("click", 1600, 60) in plat.world.api.calls


def test_audio_paths_and_mic(plat, tmp_path):
    assert plat.audio_paths() == ["device", "file"]
    assert plat.mic_input_device() == "CABLE Output (VB-Audio Virtual Cable)"
    wav = tmp_path / "x.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * 1600)
    plat.play_to_mic(wav)
    assert plat._sd.played == [(1600, 16000, 1, True)]
    bare = PW.WindowsPlatform(sd=SD([DEVICES_CABLE[0]]), api=FakeWin32(), platform="win32")
    assert bare.audio_paths() == ["file"] and bare.mic_input_device() is None
    with pytest.raises(PlatformUnavailable, match="virtual microphone"):
        bare.play_to_mic(wav)


def test_speaker_capture_with_stereo_mix(plat, tmp_path):
    frames = []

    class Stream:
        def __init__(self, device, channels, samplerate, dtype, callback):
            self.cb = callback
            frames.append(device)

        def start(self):
            self.cb(np.ones((1600, 1), np.float32) * 0.1, 1600, None, None)

        def stop(self):
            pass

        def close(self):
            pass

    plat._sd.InputStream = Stream
    assert plat.start_speaker_capture(tmp_path / "out.wav") is True
    assert frames == [4]  # Stereo Mix
    out = plat.stop_speaker_capture()
    assert out is not None and out.stat().st_size > 44


def test_speaker_capture_unavailable(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "soundcard", None)
    p = PW.WindowsPlatform(sd=SD([DEVICES_CABLE[0]]), api=FakeWin32(), platform="win32")
    assert p.start_speaker_capture(tmp_path / "o.wav") is False
    assert p.stop_speaker_capture() is None


def _fake_soundcard(fail=None):
    class Rec:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def record(self, numframes):
            import time as _t
            _t.sleep(0.01)
            return np.full((numframes, 1), 0.1, dtype=np.float32)

    def get_microphone(id, include_loopback=False):
        if fail:
            raise RuntimeError(fail)
        assert include_loopback and id == "Speakers (Scream (WDM))"
        return SimpleNamespace(recorder=lambda samplerate, channels: Rec())
    mod = types.ModuleType("soundcard")
    mod.default_speaker = lambda: SimpleNamespace(name="Speakers (Scream (WDM))")
    mod.get_microphone = get_microphone
    return mod


def test_speaker_capture_through_wasapi_loopback(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "soundcard", _fake_soundcard())
    p = PW.WindowsPlatform(sd=SD([]), api=FakeWin32(), platform="win32")
    assert p.start_speaker_capture(tmp_path / "o.wav") is True
    import time as _t
    _t.sleep(0.1)
    out = p.stop_speaker_capture()
    assert out is not None and out.stat().st_size > 44


def test_speaker_capture_reports_why_it_failed(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "soundcard", _fake_soundcard(fail="no default speaker"))
    p = PW.WindowsPlatform(sd=SD([]), api=FakeWin32(), platform="win32")
    assert p.start_speaker_capture(tmp_path / "o.wav") is False
    assert "no default speaker" in p.speaker_capture_error


def test_synthesize_pads_the_sapi_wav(plat, tmp_path, monkeypatch):
    def fake_tts(text, path, voice=None, rate=None, *, run=None, **kw):
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\x10\x00" * 16000)
        return Path(path)

    import voice_agent.audio.tts as T

    monkeypatch.setattr(T, "windows_speech_to_wav", fake_tts)
    out = plat.synthesize("type hello world", tmp_path / "audio" / "S1-in.wav")
    with wave.open(str(out), "rb") as w:
        assert w.getframerate() == 16000 and w.getnframes() > 16000
    assert not (tmp_path / "audio" / "S1-in.raw.wav").exists()


def test_recording_falls_back_to_video_only(plat, tmp_path):
    starts = []

    def popen(cmd, **kw):
        p = Proc(cmd, **kw)
        p.alive = "dshow" not in cmd  # ffmpeg exits at once when the audio device can't be opened
        starts.append(cmd)
        return p

    plat._popen_fn = popen
    plat.start_recording(tmp_path / "video.mp4")
    assert len(starts) == 2 and "dshow" in starts[0] and "dshow" not in starts[1]
    assert plat._rec is not None
    plat.stop_recording()
    assert plat._rec is None


def test_env_info_and_teardown(plat):
    plat.open_editor("x")
    info = plat.env_info()
    assert info["editor"] == "Notepad (classic)" and info["audio_route"] == "cable"
    assert "CABLE Output (VB-Audio Virtual Cable)" in info["audio_devices"]
    plat.teardown()
    assert not plat._procs


def test_other_app_tk_helpers(tmp_path):
    from voice_agent.prove import other_app_tk as O

    assert O.geometry_string("120,160,700,420") == "700x420+120+160"
    f = tmp_path / "t.txt"
    O.save(f, "héllo")
    assert f.read_text(encoding="utf-8") == "héllo" and not (tmp_path / "t.txt.tmp").exists()


def test_get_platform_picks_windows():
    from voice_agent.prove.platform import get_platform

    assert isinstance(get_platform("windows"), PW.WindowsPlatform)
