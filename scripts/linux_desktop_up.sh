#!/usr/bin/env bash
# Bring up the headless Linux desktop the prove harness runs against, the same way the dev
# container does:
#   Xvfb :99 (1440x900x24) + openbox, a D-Bus session with the AT-SPI bus, and PulseAudio with
#   two null sinks: va_speaker (default output; its .monitor is what the agent said) and
#   va_micfeed (the harness plays speech here) remapped to the source va_mic (default input,
#   the agent's microphone).
# Idempotent: pieces that are already up are left alone.
#
# Usage: scripts/linux_desktop_up.sh [ENV_FILE]
# Writes `export VAR=...` lines to ENV_FILE (default: $TMPDIR/prove-desktop.env) for `source`, and
# appends the same variables to $GITHUB_ENV when running in GitHub Actions.
set -euo pipefail

ENV_FILE="${1:-${TMPDIR:-/tmp}/prove-desktop.env}"
DISPLAY_NUM="${PROVE_DISPLAY:-:99}"
GEOMETRY="${PROVE_SCREEN:-1440x900x24}"
LOG_DIR="${PROVE_LOG_DIR:-${TMPDIR:-/tmp}/prove-desktop}"
mkdir -p "$LOG_DIR"

export DISPLAY="${DISPLAY:-$DISPLAY_NUM}"

display_ok() { xdpyinfo -display "$DISPLAY" >/dev/null 2>&1 || xdotool getdisplaygeometry >/dev/null 2>&1; }

# 1. X server
if ! display_ok; then
  export DISPLAY="$DISPLAY_NUM"
  if ! display_ok; then
    echo "starting Xvfb $DISPLAY $GEOMETRY"
    nohup Xvfb "$DISPLAY" -screen 0 "$GEOMETRY" -nolisten tcp >"$LOG_DIR/xvfb.log" 2>&1 &
    for _ in $(seq 1 50); do display_ok && break; sleep 0.2; done
    display_ok || { echo "Xvfb did not start; see $LOG_DIR/xvfb.log" >&2; exit 3; }
  fi
fi

# 2. D-Bus session + AT-SPI
if [ -z "${DBUS_SESSION_BUS_ADDRESS:-}" ]; then
  eval "$(dbus-launch --sh-syntax)"
  echo "started a D-Bus session"
fi
export DBUS_SESSION_BUS_ADDRESS
export GTK_MODULES="${GTK_MODULES:-gail:atk-bridge}"
export NO_AT_BRIDGE=0
export ACCESSIBILITY_ENABLED=1
export QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1
if command -v gsettings >/dev/null 2>&1; then
  gsettings set org.gnome.desktop.interface toolkit-accessibility true >/dev/null 2>&1 || true
fi
ATSPI_LAUNCHER=""
for c in /usr/libexec/at-spi-bus-launcher /usr/lib/at-spi2-core/at-spi-bus-launcher; do
  [ -x "$c" ] && ATSPI_LAUNCHER="$c" && break
done
if [ -n "$ATSPI_LAUNCHER" ] && ! pgrep -u "$(id -u)" -f "at-spi-bus-launcher" >/dev/null 2>&1; then
  nohup "$ATSPI_LAUNCHER" --launch-immediately >"$LOG_DIR/atspi.log" 2>&1 &
  sleep 0.5
fi
# (at-spi-bus-launcher starts at-spi2-registryd itself when a client first asks.)

# 3. Window manager
if ! pgrep -u "$(id -u)" -x openbox >/dev/null 2>&1; then
  nohup openbox >"$LOG_DIR/openbox.log" 2>&1 &
  sleep 0.5
fi

# 4. PulseAudio: speaker sink, mic feed sink, and the virtual mic source
if ! pactl info >/dev/null 2>&1; then
  pulseaudio --start --exit-idle-time=-1 --system=false --log-target=file:"$LOG_DIR/pulse.log" \
    || pulseaudio -D --exit-idle-time=-1 --system=false
  for _ in $(seq 1 50); do pactl info >/dev/null 2>&1 && break; sleep 0.2; done
fi
pactl info >/dev/null 2>&1 || { echo "PulseAudio did not start; see $LOG_DIR/pulse.log" >&2; exit 3; }
has_sink() { pactl list short sinks | awk '{print $2}' | grep -qx "$1"; }
has_source() { pactl list short sources | awk '{print $2}' | grep -qx "$1"; }
has_sink va_speaker || pactl load-module module-null-sink sink_name=va_speaker \
  sink_properties=device.description=va_speaker >/dev/null
has_sink va_micfeed || pactl load-module module-null-sink sink_name=va_micfeed \
  sink_properties=device.description=va_micfeed >/dev/null
has_source va_mic || pactl load-module module-remap-source source_name=va_mic \
  master=va_micfeed.monitor source_properties=device.description=va_mic >/dev/null
pactl set-default-sink va_speaker
pactl set-default-source va_mic

# 5. Export for later steps
VARS=(DISPLAY DBUS_SESSION_BUS_ADDRESS GTK_MODULES NO_AT_BRIDGE ACCESSIBILITY_ENABLED QT_LINUX_ACCESSIBILITY_ALWAYS_ON)
: >"$ENV_FILE"
for v in "${VARS[@]}"; do
  printf 'export %s=%q\n' "$v" "${!v}" >>"$ENV_FILE"
  if [ -n "${GITHUB_ENV:-}" ]; then printf '%s=%s\n' "$v" "${!v}" >>"$GITHUB_ENV"; fi
done

echo "desktop up: DISPLAY=$DISPLAY, $(xdotool getdisplaygeometry 2>/dev/null || echo '?') ;" \
  "sinks: $(pactl list short sinks | awk '{print $2}' | tr '\n' ' ');" \
  "default source: $(pactl get-default-source 2>/dev/null || echo va_mic)"
echo "env written to $ENV_FILE"
