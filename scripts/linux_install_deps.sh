#!/usr/bin/env bash
# Install the system packages the Linux prove harness needs (Ubuntu 24.04 / Debian-like).
# Reproduces the dev container: Xvfb, openbox, PulseAudio, mousepad, xterm, espeak-ng + mbrola-us2,
# AT-SPI (python3-pyatspi comes from apt only; it is not on PyPI), xdotool/wmctrl, ffmpeg, PortAudio.
# GTK 3 and WebKit2 introspection data (gir1.2-gtk-3.0, gir1.2-webkit2-4.1): python3-gi alone does not
# pull them with --no-install-recommends, and without them the S7 "other app" (a GTK window) dies on
# start and pywebview cannot open the overlay window (S10).
set -euo pipefail

SUDO=""
if [ "$(id -u)" -ne 0 ]; then SUDO="sudo"; fi
export DEBIAN_FRONTEND=noninteractive

# mbrola voices live in multiverse on Ubuntu.
if command -v add-apt-repository >/dev/null 2>&1; then
  $SUDO add-apt-repository -y multiverse >/dev/null 2>&1 || true
fi
$SUDO apt-get update -q

PKGS=(
  xvfb x11-utils xdotool wmctrl openbox
  dbus-x11 at-spi2-core libatk-adaptor libatk-bridge2.0-0 gir1.2-atspi-2.0 python3-pyatspi python3-gi
  gir1.2-gtk-3.0 gir1.2-webkit2-4.1 python3-gi-cairo
  pulseaudio pulseaudio-utils libportaudio2
  mousepad xterm
  espeak-ng mbrola mbrola-us2
  ffmpeg
  python3-venv python3-dev
)
$SUDO apt-get install -y -q --no-install-recommends "${PKGS[@]}" || {
  echo "full install failed; retrying without the mbrola voices (espeak-ng's own voice still works)" >&2
  NO_MBROLA=()
  for p in "${PKGS[@]}"; do case "$p" in mbrola*) ;; *) NO_MBROLA+=("$p") ;; esac; done
  $SUDO apt-get install -y -q --no-install-recommends "${NO_MBROLA[@]}"
}
echo "system packages ready"
