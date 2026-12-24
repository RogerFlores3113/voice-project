#!/usr/bin/env python3
"""Print the audio path `voice-agent prove` should use here: "device" or "file".

"device" needs a virtual microphone that the harness can play into:
  Linux    the PulseAudio source va_mic (scripts/linux_desktop_up.sh creates it)
  Windows  VB-Audio Virtual Cable ("CABLE Output" as a recording device)
  macOS    BlackHole 2ch (its input and output devices)
Anything else prints "file" (the WAV goes into the same speech to text without a device).

--require-device exits 1 instead of printing "file". -v explains the decision on stderr.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys


def _sd_devices() -> list[dict]:
    try:
        import sounddevice as sd  # type: ignore

        return [dict(d) for d in sd.query_devices()]
    except Exception as e:  # noqa: BLE001 - PortAudio missing, no audio service, ...
        print(f"sounddevice unavailable: {e}", file=sys.stderr)
        return []


def _has(devs: list[dict], needle: str, kind: str) -> bool:
    key = "max_input_channels" if kind == "in" else "max_output_channels"
    return any(needle.lower() in str(d.get("name", "")).lower() and d.get(key, 0) > 0 for d in devs)


def detect(verbose: bool = False) -> tuple[str, str]:
    plat = sys.platform
    if plat.startswith("linux"):
        if shutil.which("pactl"):
            try:
                out = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True,
                                     text=True, timeout=10, check=False).stdout
            except (OSError, subprocess.SubprocessError):
                out = ""
            if any(line.split("\t")[1:2] == ["va_mic"] for line in out.splitlines()):
                return "device", "PulseAudio source va_mic present"
            return "file", "no PulseAudio source named va_mic"
        return "file", "pactl not found"
    devs = _sd_devices()
    if verbose:
        for d in devs:
            print(f"  {d.get('name')!r} in={d.get('max_input_channels')} out={d.get('max_output_channels')}",
                  file=sys.stderr)
    if plat == "win32":
        if _has(devs, "CABLE Output", "in") and _has(devs, "CABLE Input", "out"):
            return "device", "VB-Audio Virtual Cable present"
        return "file", "no VB-Audio Virtual Cable device"
    if plat == "darwin":
        # the harness plays into "BlackHole 2ch" and the agent records it (BlackHole 16ch, when
        # present, is the speaker monitor, not the microphone)
        if _has(devs, "BlackHole 2ch", "in") and _has(devs, "BlackHole 2ch", "out"):
            return "device", "BlackHole 2ch present"
        return "file", "no BlackHole 2ch device"
    return "file", f"unknown platform {plat}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--require-device", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    path, why = detect(a.verbose)
    print(f"audio path: {path} ({why})", file=sys.stderr)
    if a.require_device and path != "device":
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
