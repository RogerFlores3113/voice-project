"""voice-agent: a voice-driven local computer-use agent on Ollama."""
import sys as _sys

__version__ = "0.1.0"

if _sys.platform == "win32":
    # Per-monitor DPI awareness must be set before pyautogui, mss or pywebview touch the display
    # (the first caller wins); see voice_agent/screen/dpi.py. VA_DPI_AWARENESS=off skips it.
    try:
        from voice_agent.screen.dpi import enable_dpi_awareness as _enable_dpi

        _enable_dpi()
    except Exception:  # never fail an import over this
        pass
