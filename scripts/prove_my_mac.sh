#!/usr/bin/env bash
# Prove voice-agent on YOUR Mac with a real local vision model and your real microphone.
#
#   scripts/prove_my_mac.sh                     # interactive: picks your best vision model
#   scripts/prove_my_mac.sh --model qwen3-vl:8b --speech human --scenarios all
#
# What it does: makes/refreshes .venv, installs voice-agent[mac], checks Ollama and lists which
# installed models can see images, then runs
#   voice-agent prove --model scripted ...            (no model; proves perception and actions)
#   voice-agent prove --model ollama:<model> --audio device ...   (your mic for the speech scenarios)
# and zips the evidence into ONE file whose path it prints at the end.
#
# It never sends anything anywhere. The zip holds screenshots, a screen recording and audio of
# the test windows (TextEdit, Terminal); look through it before you share it.
#
# While it runs it opens TextEdit and Terminal windows, types, and presses the kill hotkey:
# keep your hands off the keyboard and mouse unless it asks you to speak.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

MODEL=""
SCENARIOS="all"
SPEECH=""          # human | speakers | virtual | file
SKIP_SCRIPTED=0
ASSUME_YES=0
VENV="$ROOT/.venv"

usage() { sed -n '2,16p' "$0"; }
while [ $# -gt 0 ]; do
  case "$1" in
    --model) MODEL="$2"; shift 2 ;;
    --scenarios) SCENARIOS="$2"; shift 2 ;;
    --speech) SPEECH="$2"; shift 2 ;;
    --skip-scripted) SKIP_SCRIPTED=1; shift ;;
    -y|--yes) ASSUME_YES=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage; exit 2 ;;
  esac
done

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
ask() {  # ask "question" default -> echoes the answer
  local q="$1" def="$2" ans=""
  if [ "$ASSUME_YES" = 1 ] || [ ! -t 0 ]; then echo "$def"; return; fi
  read -r -p "$q [$def]: " ans </dev/tty || true
  echo "${ans:-$def}"
}

[ "$(uname -s)" = "Darwin" ] || { echo "This script is for macOS. On Windows use scripts/prove_my_pc.ps1." >&2; exit 2; }

say "Python environment ($VENV)"
PY=""
for cand in python3.12 python3.13 python3.11 python3; do
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; raise SystemExit(sys.version_info < (3, 11))'; then
    PY="$cand"; break
  fi
done
[ -n "$PY" ] || { echo "Need Python 3.11+ (brew install python@3.12)." >&2; exit 3; }
if command -v uv >/dev/null 2>&1; then
  [ -x "$VENV/bin/python" ] || uv venv --python "$PY" "$VENV"
  # shellcheck disable=SC1091
  . "$VENV/bin/activate"
  uv pip install -q -e '.[mac,prove]'
else
  [ -x "$VENV/bin/python" ] || "$PY" -m venv "$VENV"
  # shellcheck disable=SC1091
  . "$VENV/bin/activate"
  python -m pip install -q -U pip
  python -m pip install -q -e '.[mac,prove]'
fi
voice-agent --version
if ! voice-agent prove --help >/dev/null 2>&1; then
  echo "This checkout has no 'voice-agent prove' command yet; pull the latest code first." >&2
  exit 3
fi
HELP="$(voice-agent prove --help 2>&1 || true)"

say "Ollama"
om() { python "$ROOT/scripts/ollama_models.py" "$@"; }
if ! om wait --timeout 3 >/dev/null 2>&1; then
  if [ -d /Applications/Ollama.app ]; then
    echo "Starting the Ollama app..."; open -a Ollama
  elif command -v ollama >/dev/null 2>&1; then
    echo "Starting ollama serve..."; nohup ollama serve >/tmp/prove-ollama.log 2>&1 &
  else
    echo "Ollama is not installed. Get it from https://ollama.com/download (or: brew install ollama), then rerun." >&2
    exit 3
  fi
  om wait --timeout 60 || { echo "Ollama did not start." >&2; exit 3; }
fi
echo "Installed models (vision = can see images, from /api/show capabilities):"
om list
BEST="$(om best || true)"
if [ -z "$MODEL" ]; then
  if [ -z "$BEST" ]; then
    echo
    echo "None of your installed models can see images."
    echo "Recommended: qwen3-vl:8b (about 6 GB, voice-agent's default)."
    if [ "$(ask 'Pull qwen3-vl:8b now? (y/n)' y)" = "y" ]; then
      ollama pull qwen3-vl:8b
      BEST="qwen3-vl:8b"
    else
      echo "A vision model is needed for the real-model run." >&2
      exit 3
    fi
  fi
  MODEL="$(ask 'Model to prove with' "$BEST")"
fi
om check-vision "$MODEL" || echo "warning: $MODEL does not report the vision capability; the run will likely fail."

say "Permissions"
echo "macOS grants Accessibility, Screen Recording, Input Monitoring and Microphone to the terminal"
echo "app you run this from (doctor's 'Permissions go to' line names it)."
voice-agent doctor || true
if [ "$(ask 'Walk through missing permissions now with voice-agent doctor --fix-permissions? (y/n)' n)" = "y" ]; then
  voice-agent doctor --fix-permissions || true
  echo "If you just granted something, quit and reopen this terminal app, then rerun the script."
fi

say "Speech"
VIRTUAL="$(python "$ROOT/scripts/detect_audio_path.py" 2>/dev/null || echo file)"
echo "How should the spoken commands reach your microphone in the real-model run?"
echo "  human     you read each phrase aloud when it is shown (best proof of your real mic)"
echo "  speakers  the Mac says each phrase through its speakers and your mic picks it up"
[ "$VIRTUAL" = "device" ] && echo "  virtual   played into BlackHole (no room audio)"
echo "  file      no microphone: the WAV goes straight into speech to text"
[ -n "$SPEECH" ] || SPEECH="$(ask 'Choice' human)"
case "$SPEECH" in
  human|speakers) REAL_AUDIO="device" ;;
  virtual) REAL_AUDIO="device" ;;
  file) REAL_AUDIO="file" ;;
  *) echo "unknown speech choice: $SPEECH" >&2; exit 2 ;;
esac
SPEECH_ARGS=()
if [ "$SPEECH" = "human" ] || [ "$SPEECH" = "speakers" ]; then
  if grep -q -- "--speech" <<<"$HELP"; then
    SPEECH_ARGS=(--speech "$SPEECH")
  elif [ "$VIRTUAL" = "device" ]; then
    echo "This harness version cannot use your real mic yet (no --speech option); using BlackHole instead."
  else
    echo "This harness version cannot use your real mic yet (no --speech option) and there is no"
    echo "BlackHole device; the real-model run uses the file path instead."
    REAL_AUDIO="file"
  fi
fi
SCRIPTED_AUDIO="$VIRTUAL"   # the scripted run never needs you to speak

SESSION="$(date -u +%Y%m%dT%H%M%SZ)-macos"
OUT="$ROOT/prove-evidence/$SESSION"
mkdir -p "$OUT"
export VA_DEBUG__LOG_LEVEL="${VA_DEBUG__LOG_LEVEL:-DEBUG}"
export VA_OLLAMA__REQUEST_TIMEOUT_S="${VA_OLLAMA__REQUEST_TIMEOUT_S:-300}"
voice-agent doctor --json >"$OUT/doctor.json" 2>/dev/null || true
om list --json >"$OUT/ollama-models.json" 2>/dev/null || true

echo
echo "Next: the harness takes over TextEdit and Terminal. Hands off the keyboard and mouse."
[ "$(ask 'Start? (y/n)' y)" = "y" ] || exit 0

S_CODE="not run"
set +e
if [ "$SKIP_SCRIPTED" = 0 ]; then
  say "prove --model scripted --audio $SCRIPTED_AUDIO"
  voice-agent prove --model scripted --audio "$SCRIPTED_AUDIO" --scenarios "$SCENARIOS" --out "$OUT" --record --keep-going
  S_CODE=$?
fi
say "prove --model ollama:$MODEL --audio $REAL_AUDIO ${SPEECH_ARGS[*]:-}"
[ "$SPEECH" = "human" ] && echo "Read each phrase aloud when the harness shows it."
VA_OLLAMA__VISION_MODEL="$MODEL" voice-agent prove --model "ollama:$MODEL" --audio "$REAL_AUDIO" \
  ${SPEECH_ARGS[@]+"${SPEECH_ARGS[@]}"} --scenarios "$SCENARIOS" --out "$OUT" --record --keep-going
R_CODE=$?
set -e

voice-agent prove --report "$OUT" --results "$OUT/RESULTS-macos.md" 2>/dev/null \
  || python -m voice_agent.prove.results --report "$OUT" --results "$OUT/RESULTS-macos.md" || true

ZIP="$ROOT/prove-evidence/$SESSION.zip"
( cd "$ROOT/prove-evidence" && ditto -c -k --keepParent "$SESSION" "$ZIP" )

say "Done"
echo "scripted exit: $S_CODE   ollama exit: $R_CODE   (0 = all passed, 1 = some failed, 3 = setup problem)"
echo "Nothing was sent anywhere. Look through the zip, then send back this one file:"
echo
echo "  $ZIP"
