"""Windows rows of `voice-agent doctor` and `doctor --fix-permissions` on Windows."""
from __future__ import annotations

from voice_agent import doctor
from voice_agent import doctor_win as DW
from voice_agent.config import Config


class Probe:
    def __init__(self, **over):
        self.over = over
        self.opened: list[str] = []
        self.consents = list(over.get("consents", [over.get("consent", {"device": "Allow", "user": "Allow",
                                                                           "desktop_apps": "Allow"})]))

    def uia(self):
        return self.over.get("uia", (True, "UIAutomationCore ready (root: Desktop 1)"))

    def dpi(self):
        return self.over.get("dpi", ("per_monitor_v2", 1.5))

    def mic_consent(self):
        return self.consents.pop(0) if len(self.consents) > 1 else self.consents[0]

    def elevated(self):
        return self.over.get("elevated", False)

    def ollama_ps(self, host):
        if "ps_error" in self.over:
            raise self.over["ps_error"]
        return self.over.get("ps", [{"name": "qwen3-vl:8b", "size": 6e9, "size_vram": 6e9}])

    def webview2_version(self):
        return self.over.get("webview2", "131.0.2903.70")

    def whisper_device(self, pref):
        return self.over.get("device", ("cuda", "float16", "1 CUDA GPU(s)"))

    def open_uri(self, uri):
        self.opened.append(uri)


def rows(probe, cfg=None, importable=("faster_whisper",), which=lambda b: r"C:\ffmpeg\bin\ffmpeg.exe"):
    def importer(name):
        if name in importable:
            return object()
        raise ImportError(name)

    return {r.name: r for r in doctor.run_checks(cfg or Config(), importer=importer, platform="win32",
                                                  list_models=lambda h, r: ["qwen3-vl:8b"], which=which, env={},
                                                  win_probe=probe)}


def test_all_good():
    by = rows(Probe())
    assert by["UI Automation"].status == "OK"
    assert by["DPI awareness"].status == "OK" and "150%" in by["DPI awareness"].detail
    assert by["Microphone privacy"].status == "OK"
    assert by["Administrator"].status == "OK" and "administrator" in by["Administrator"].detail
    assert by["Ollama GPU"].status == "OK" and "100% on the GPU" in by["Ollama GPU"].detail
    assert by["Speech to text device"].detail.startswith("CUDA (float16)")
    assert by["WebView2 runtime"].status == "OK"
    assert by["ffmpeg"].status == "OK"
    assert by["macOS permissions"].status == "OK"  # "not applicable on win32"


def test_problems_have_fixes():
    by = rows(Probe(uia=(False, "comtypes not importable"), dpi=("unaware", 1.25),
                    consent={"device": "Allow", "user": "Allow", "desktop_apps": "Deny"},
                    ps=[{"name": "qwen3-vl:8b", "size": 6e9, "size_vram": 0}], webview2=None,
                    device=("cpu", "int8", "CUDA GPU found but these libraries are missing: cudnn64_9.dll")),
              which=lambda b: None)
    assert by["UI Automation"].status == "FAIL" and "voice-agent[windows]" in by["UI Automation"].fix
    assert by["DPI awareness"].status == "WARN" and "125%" in by["DPI awareness"].detail
    mic = by["Microphone privacy"]
    assert mic.status == "FAIL" and "Let desktop apps access your microphone" in mic.detail
    assert "--fix-permissions" in mic.fix
    assert by["Ollama GPU"].status == "WARN" and "CPU" in by["Ollama GPU"].detail
    assert by["Speech to text device"].status == "WARN" and "nvidia-cudnn-cu12" in by["Speech to text device"].fix
    assert by["WebView2 runtime"].status == "WARN"
    assert by["ffmpeg"].status == "WARN" and "winget" in by["ffmpeg"].fix
    for r in by.values():
        if r.status != "OK":
            assert r.fix, r.name


def test_probe_crash_is_a_warn_row():
    class Broken(Probe):
        def mic_consent(self):
            raise OSError("registry unavailable")

    by = rows(Broken())
    assert by["Microphone privacy"].status == "WARN" and by["Microphone privacy"].fix


def test_rows_skipped_when_not_relevant():
    cfg = Config()
    cfg.audio.mode = "off"
    cfg.ui.overlay = False
    by = rows(Probe(), cfg)
    assert "Microphone privacy" not in by and "Speech to text device" not in by and "WebView2 runtime" not in by
    assert "Ollama GPU" not in rows(Probe(), Config(ollama={"host": "http://10.0.0.5:11434"}))
    assert "UI Automation" not in {r.name for r in doctor.run_checks(Config(), platform="linux",
                                                                       list_models=lambda h, r: [], env={})}


def test_mic_status():
    assert DW.mic_status({"device": "Allow", "user": "Allow", "desktop_apps": "Allow"})[0] == "ok"
    assert DW.mic_status({"device": "Deny", "user": "Allow", "desktop_apps": "Allow"})[0] == "denied"
    assert DW.mic_status({"device": None, "user": None, "desktop_apps": None})[0] == "unknown"


def test_gpu_status():
    assert DW.gpu_status([])[0] == "idle"
    assert DW.gpu_status([{"name": "m", "size": 10, "size_vram": 5}])[0] == "warn"
    assert "50%" in DW.gpu_status([{"name": "m", "size": 10, "size_vram": 5}])[1]
    assert DW.gpu_status([{"name": "a", "size": 10, "size_vram": 0}, {"name": "b", "size": 10, "size_vram": 10}],
                         wanted="b")[0] == "ok"
    assert DW.gpu_status([{"name": "m"}])[0] == "warn"


def test_ollama_unreachable_row():
    by = rows(Probe(ps_error=ConnectionError("refused")))
    assert by["Ollama GPU"].status == "WARN" and "ollama serve" in by["Ollama GPU"].fix


def test_tts_row_sapi():
    by = rows(Probe(), importable=("faster_whisper", "comtypes"))
    assert by["Text to speech"].status == "OK" and "sapi" in by["Text to speech"].detail


def test_fix_permissions_windows_opens_microphone_settings():
    out: list[str] = []
    p = Probe(consents=[{"device": "Allow", "user": "Allow", "desktop_apps": "Deny"},
                        {"device": "Allow", "user": "Allow", "desktop_apps": "Allow"}])
    rc = DW.fix_permissions_windows(out=out.append, probe=p, ask=lambda s: "", interactive=True)
    assert rc == 0 and p.opened == [DW.MIC_SETTINGS_URI]
    assert any("Let desktop apps access your microphone" in line for line in out)


def test_fix_permissions_windows_still_denied_and_already_ok():
    p = Probe(consent={"device": "Deny", "user": "Allow", "desktop_apps": "Allow"})
    assert DW.fix_permissions_windows(out=lambda s: None, probe=p, interactive=False) == 1
    assert p.opened == [DW.MIC_SETTINGS_URI]
    ok = Probe()
    assert DW.fix_permissions_windows(out=lambda s: None, probe=ok) == 0 and ok.opened == []


def test_doctor_fix_permissions_dispatches_on_win32(monkeypatch):
    seen = {}

    def fake(**kw):
        seen.update(kw)
        return 0

    monkeypatch.setattr(DW, "fix_permissions_windows", fake)
    assert doctor.fix_permissions(platform="win32", out=lambda s: None, interactive=False) == 0
    assert seen["opener"] is None and seen["interactive"] is False
