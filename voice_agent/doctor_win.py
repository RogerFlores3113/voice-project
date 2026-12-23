"""Windows rows for `voice-agent doctor` and the Windows branch of `doctor --fix-permissions`.

Windows has no TCC-style permission prompts for input or screen capture. What can stop
voice-agent instead:

* the microphone privacy switches (Settings > Privacy & security > Microphone: "Microphone
  access" and "Let desktop apps access your microphone"); when off, desktop apps record silence;
* UI Automation (comtypes) missing, which leaves the agent with screenshots only;
* DPI awareness not in effect (clicks off by the display scale);
* running without administrator rights next to an administrator window (UIPI);
* Ollama running the model on the CPU instead of the GPU;
* the WebView2 runtime missing (the overlay window needs it), ffmpeg missing (screen recording
  in ``voice-agent prove``).

Every probe is a method of ``WindowsProbe`` so tests can replace it.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

MIC_CONSENT_KEY = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
MIC_SETTINGS_URI = "ms-settings:privacy-microphone"
WEBVIEW2_CLIENT = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
WEBVIEW2_KEYS = (
    ("HKLM", rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_CLIENT}"),
    ("HKLM", rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_CLIENT}"),
    ("HKCU", rf"Software\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_CLIENT}"),
)
FIX_MIC = ("Settings > Privacy & security > Microphone: turn on \"Microphone access\" and \"Let desktop "
           "apps access your microphone\" (`voice-agent doctor --fix-permissions` opens the page)")


#: Fix hints for rows whose probe itself failed.
CANNOT_CHECK_FIX = {
    "UI Automation": "pip install 'voice-agent[windows]'",
    "DPI awareness": "pip install 'voice-agent[windows]' and run on Windows 10 1703 or newer",
    "Microphone privacy": FIX_MIC,
    "Administrator": "nothing to do unless you need to control administrator windows",
    "Ollama GPU": "check `ollama ps` by hand: the PROCESSOR column should say 100% GPU",
    "Speech to text device": "pip install 'voice-agent[audio]'",
    "WebView2 runtime": "install the Microsoft Edge WebView2 Runtime if the overlay opens in the browser",
    "ffmpeg": "winget install Gyan.FFmpeg",
}


class WindowsProbe:
    """Real probes (registry, ctypes, HTTP). Each returns plain data; errors propagate to the
    caller, which turns them into a WARN row."""

    def uia(self) -> tuple[bool, str]:
        from voice_agent.screen.a11y_win import uia_available  # noqa: PLC0415

        return uia_available()

    def dpi(self) -> tuple[str | None, float]:
        from voice_agent.screen import dpi  # noqa: PLC0415

        mode = dpi.enable_dpi_awareness()  # cached: already done when voice_agent was imported
        return mode, dpi.system_scale()

    @staticmethod
    def _reg(hive: str, path: str, value: str = "Value") -> str | None:
        import winreg  # noqa: PLC0415

        root = winreg.HKEY_LOCAL_MACHINE if hive == "HKLM" else winreg.HKEY_CURRENT_USER
        try:
            with winreg.OpenKey(root, path) as k:
                v, _ = winreg.QueryValueEx(k, value)
                return str(v)
        except OSError:
            return None

    def mic_consent(self) -> dict[str, str | None]:
        """The three switches: device-wide, this user, desktop (non-packaged) apps."""
        return {
            "device": self._reg("HKLM", MIC_CONSENT_KEY),
            "user": self._reg("HKCU", MIC_CONSENT_KEY),
            "desktop_apps": self._reg("HKCU", MIC_CONSENT_KEY + r"\NonPackaged"),
        }

    def elevated(self) -> bool | None:
        from voice_agent.screen import windows as winmod  # noqa: PLC0415

        return winmod.self_elevated()

    def ollama_ps(self, host: str, timeout: float = 3.0) -> list[dict[str, Any]]:
        import httpx  # noqa: PLC0415

        r = httpx.get(host.rstrip("/") + "/api/ps", timeout=timeout, trust_env=False)
        r.raise_for_status()
        models = r.json().get("models") or []
        return [m for m in models if isinstance(m, dict)]

    def webview2_version(self) -> str | None:
        for hive, path in WEBVIEW2_KEYS:
            v = self._reg(hive, path, "pv")
            if v and v != "0.0.0.0":
                return v
        return None

    def whisper_device(self, pref: str) -> tuple[str, str, str]:
        from voice_agent.audio.stt import pick_whisper_device  # noqa: PLC0415

        return pick_whisper_device(pref)

    def open_uri(self, uri: str) -> None:
        os.startfile(uri)  # type: ignore[attr-defined]


def mic_status(consent: dict[str, str | None]) -> tuple[str, str]:
    """("ok" | "denied" | "unknown", detail) from the three consent values."""
    labels = {"device": "Microphone access (this device)", "user": "Microphone access",
              "desktop_apps": "Let desktop apps access your microphone"}
    denied = [labels[k] for k, v in consent.items() if (v or "").lower() == "deny"]
    if denied:
        return "denied", "off: " + ", ".join(denied) + " (desktop apps then record silence)"
    if all(v is None for v in consent.values()):
        return "unknown", "privacy settings not found (older Windows: allowed by default)"
    return "ok", "desktop apps may use the microphone"


def gpu_status(models: list[dict[str, Any]], wanted: str | None = None) -> tuple[str, str, str]:
    """(status, detail, fix) from Ollama's /api/ps. status is "ok", "warn" or "idle"."""
    if not models:
        return "idle", "no model is loaded right now (run once, then check again: `ollama ps`)", ""
    pick = next((m for m in models if wanted and str(m.get("name") or m.get("model")) == wanted), models[0])
    name = pick.get("name") or pick.get("model") or "model"
    size = float(pick.get("size") or 0)
    vram = float(pick.get("size_vram") or 0)
    if size <= 0:
        return "warn", f"{name}: Ollama did not report its size", ""
    share = vram / size
    if share <= 0.01:
        return ("warn", f"{name} runs on the CPU (0% on the GPU): every step will be slow",
                "update the NVIDIA driver and restart Ollama; `ollama ps` should show 100% GPU")
    if share < 0.99:
        return ("warn", f"{name} is only {share:.0%} on the GPU (it does not fit in VRAM)",
                "use a smaller model or a lower ollama.num_ctx, or close other GPU apps")
    return "ok", f"{name} is 100% on the GPU", ""


def windows_checks(doc: Any, probe: Any = None) -> list[Any]:
    """Doctor rows that only exist on Windows. ``doc`` is the running ``doctor.Doctor``."""
    from voice_agent.doctor import FAIL, OK, WARN, Check  # noqa: PLC0415

    p = probe or WindowsProbe()
    rows: list[Any] = []

    def guarded(name: str, fn: Callable[[], Any]) -> None:
        try:
            res = fn()
        except Exception as e:
            res = Check(name, WARN, f"cannot check: {type(e).__name__}: {e}"[:200],
                        CANNOT_CHECK_FIX.get(name, "run `voice-agent doctor -v` and report the error"))
        if res is not None:
            rows.append(res)

    def uia() -> Any:
        ok, detail = p.uia()
        return Check("UI Automation", OK if ok else FAIL, detail,
                     "" if ok else "pip install 'voice-agent[windows]' (comtypes); without it the agent "
                     "works from screenshots only")

    def dpi_row() -> Any:
        mode, scale = p.dpi()
        pct = int(round(scale * 100))
        if mode in ("per_monitor_v2", "per_monitor", "system"):
            return Check("DPI awareness", OK, f"{mode} (display scale {pct}%): screenshots, buttons and clicks "
                         "share physical pixels")
        return Check("DPI awareness", WARN, f"{mode or 'unknown'} (display scale {pct}%): clicks are converted "
                     "with the scale", "do not set VA_DPI_AWARENESS=off; start voice-agent directly, not "
                     "through a launcher that forces DPI compatibility")

    def mic() -> Any:
        if doc.cfg.audio.mode == "off":
            return None
        state, detail = mic_status(p.mic_consent())
        status = {"ok": OK, "denied": FAIL, "unknown": WARN}[state]
        return Check("Microphone privacy", status, detail, "" if state == "ok" else FIX_MIC)

    def admin() -> Any:
        elev = p.elevated()
        if elev:
            return Check("Administrator", OK, "running as administrator: every window can be controlled")
        return Check("Administrator", OK, "not elevated: windows of apps running as administrator (Task "
                     "Manager, an admin terminal) can't be clicked or typed in, and the hotkeys go quiet "
                     "while one is in front; voice-agent says so when it happens")

    def gpu() -> Any:
        from voice_agent.config import _is_loopback_host  # noqa: PLC0415

        host = doc.cfg.ollama.host
        if not _is_loopback_host(host) and not doc.cfg.privacy.allow_remote_ollama:
            return None
        try:
            models = p.ollama_ps(host)
        except Exception as e:
            return Check("Ollama GPU", WARN, f"cannot read {host}/api/ps: {type(e).__name__}",
                         "start Ollama (`ollama serve` or the Ollama app)")
        state, detail, fix = gpu_status(models, doc.cfg.ollama.vision_model)
        return Check("Ollama GPU", WARN if state == "warn" else OK, detail, fix)

    def stt_device() -> Any:
        a = doc.cfg.audio
        if a.mode == "off" or a.stt not in ("auto", "faster_whisper"):
            return None
        if not doc._importable("faster_whisper")[0]:
            return None
        device, compute, why = p.whisper_device(getattr(a, "stt_device", "auto") or "auto")
        if device == "cuda":
            return Check("Speech to text device", OK, f"CUDA ({compute}): {why}")
        fix = ""
        if "missing" in why:
            fix = "pip install nvidia-cublas-cu12 nvidia-cudnn-cu12 (CUDA 12 cuBLAS + cuDNN 9) to use the GPU"
        return Check("Speech to text device", OK if not fix else WARN, f"CPU ({compute}): {why}", fix)

    def webview2() -> Any:
        if not doc.cfg.ui.overlay:
            return None
        v = p.webview2_version()
        if v:
            return Check("WebView2 runtime", OK, f"version {v} (the overlay window uses it)")
        return Check("WebView2 runtime", WARN, "not found: the overlay opens in the browser instead",
                     "install the Microsoft Edge WebView2 Runtime (preinstalled on Windows 11)")

    def ffmpeg() -> Any:
        path = doc.which("ffmpeg")
        if path:
            return Check("ffmpeg", OK, f"{path} (screen recording for `voice-agent prove`)")
        return Check("ffmpeg", WARN, "not found: `voice-agent prove` runs without a screen recording",
                     "winget install Gyan.FFmpeg (then open a new terminal)")

    for name, fn in (("UI Automation", uia), ("DPI awareness", dpi_row), ("Microphone privacy", mic),
                     ("Administrator", admin), ("Ollama GPU", gpu), ("Speech to text device", stt_device),
                     ("WebView2 runtime", webview2), ("ffmpeg", ffmpeg)):
        guarded(name, fn)
    return rows


def fix_permissions_windows(*, out: Callable[[str], Any] = print, probe: Any = None,
                            ask: Callable[[str], str] | None = None, interactive: bool = False,
                            opener: Callable[[str], Any] | None = None) -> int:
    """Windows has one switch that matters: microphone access for desktop apps. Report it, open
    Settings > Privacy & security > Microphone when it is off (or unknown), and re-check after
    Enter in a terminal. Returns 0 when the microphone is allowed, 1 otherwise."""
    p = probe or WindowsProbe()
    open_fn = opener or p.open_uri
    out("Windows does not ask for screen, keyboard or accessibility permissions; only the microphone "
        "has privacy switches.")
    try:
        state, detail = mic_status(p.mic_consent())
    except Exception as e:
        state, detail = "unknown", f"cannot read the settings ({type(e).__name__})"
    if state == "ok":
        out(f"  Microphone: {detail}.")
        return 0
    out(f"  Microphone: {detail}. Opening Settings > Privacy & security > Microphone: turn on "
        "\"Microphone access\" and \"Let desktop apps access your microphone\".")
    try:
        open_fn(MIC_SETTINGS_URI)
    except Exception as e:
        out(f"  Could not open Settings ({e}); open it yourself: Start > Settings > Privacy & security > Microphone.")
    if interactive and ask is not None:
        try:
            ask("    Press Enter when both are on...")
        except (EOFError, KeyboardInterrupt):
            pass
        try:
            state, detail = mic_status(p.mic_consent())
        except Exception:
            state = "unknown"
        if state == "ok":
            out("  Microphone: allowed.")
            return 0
    return 0 if state == "unknown" else 1
