#!/usr/bin/env bash
# Run the real-run proof on this Linux machine or dev container (Xvfb desktop, PulseAudio
# virtual mic, mousepad, xterm), the same way .github/workflows/prove-linux.yml does.
#
#   scripts/prove_linux_here.sh                      # scripted planner, plus Ollama if it is running
#   scripts/prove_linux_here.sh --model qwen3-vl:2b  # pick the Ollama model
#   scripts/prove_linux_here.sh --no-ollama --scenarios S1,S8
#   scripts/prove_linux_here.sh --install-deps --install-ollama   # apt packages / official Ollama script
#
# Writes evidence to prove-evidence/<session>/ and a results page next to it. Sends nothing anywhere.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

MODEL=""
SCENARIOS="all"
AUDIO="auto"
RUN_OLLAMA="auto"
INSTALL_DEPS=0
INSTALL_OLLAMA=0
VENV="${PROVE_VENV:-$ROOT/.venv-prove}"

usage() { sed -n '2,11p' "$0"; }
while [ $# -gt 0 ]; do
  case "$1" in
    --model) MODEL="$2"; shift 2 ;;
    --scenarios) SCENARIOS="$2"; shift 2 ;;
    --audio) AUDIO="$2"; shift 2 ;;
    --no-ollama) RUN_OLLAMA="no"; shift ;;
    --install-deps) INSTALL_DEPS=1; shift ;;
    --install-ollama) INSTALL_OLLAMA=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage; exit 2 ;;
  esac
done

say() { printf '\n== %s\n' "$*"; }

if [ "$INSTALL_DEPS" = 1 ]; then
  say "System packages"
  bash "$ROOT/scripts/linux_install_deps.sh"
fi

say "Desktop, accessibility bus, virtual audio"
bash "$ROOT/scripts/linux_desktop_up.sh" "${TMPDIR:-/tmp}/prove-desktop.env"
# shellcheck disable=SC1091
. "${TMPDIR:-/tmp}/prove-desktop.env"

say "Python environment ($VENV)"
# pyatspi comes from apt and is built for the system interpreter: use the Python that can import it.
PY=""
for cand in python3.12 python3 python3.13 python3.11; do
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c "import gi, pyatspi" >/dev/null 2>&1; then
    PY="$cand"; break
  fi
done
if [ -z "$PY" ]; then
  echo "No Python here can import pyatspi. Install python3-pyatspi (or rerun with --install-deps)." >&2
  exit 3
fi
echo "using $($PY --version) ($(command -v "$PY"))"
if [ ! -x "$VENV/bin/python" ]; then
  "$PY" -m venv --system-site-packages "$VENV"
fi
# shellcheck disable=SC1091
. "$VENV/bin/activate"
python -m pip install -q -U pip
python -m pip install -q -e ".[desktop,audio,pocketsphinx,dev,prove]"
voice-agent --version
if ! voice-agent prove --help >/dev/null 2>&1; then
  echo "This checkout has no 'voice-agent prove' command yet; update the code first." >&2
  exit 3
fi

if [ "$INSTALL_OLLAMA" = 1 ] && ! command -v ollama >/dev/null 2>&1; then
  say "Installing Ollama (official script)"
  curl -fsSL https://ollama.com/install.sh | sh
fi
if [ "$RUN_OLLAMA" != "no" ] && command -v ollama >/dev/null 2>&1 \
    && ! python "$ROOT/scripts/ollama_models.py" wait --timeout 3 >/dev/null 2>&1; then
  say "Starting ollama serve"
  nohup ollama serve >"${TMPDIR:-/tmp}/prove-ollama.log" 2>&1 &
  python "$ROOT/scripts/ollama_models.py" wait --timeout 60 || true
fi
if [ "$RUN_OLLAMA" != "no" ] && python "$ROOT/scripts/ollama_models.py" wait --timeout 3 >/dev/null 2>&1; then
  python "$ROOT/scripts/ollama_models.py" list
  if [ -z "$MODEL" ]; then
    MODEL="$(python "$ROOT/scripts/ollama_models.py" best || true)"
  fi
  if [ -z "$MODEL" ]; then
    echo "No vision model installed; pulling qwen3-vl:2b (CPU friendly, 1.9 GB)."
    MODEL="$(python "$ROOT/scripts/ollama_models.py" ensure qwen3-vl:2b --fallback qwen2.5vl:3b | tail -n1)"
  else
    MODEL="$(python "$ROOT/scripts/ollama_models.py" ensure "$MODEL" | tail -n1)"
  fi
  RUN_OLLAMA="yes"
else
  [ "$RUN_OLLAMA" = "no" ] || echo "Ollama is not running here: only the scripted run (use --install-ollama to add it)."
  RUN_OLLAMA="no"
fi

if [ "$AUDIO" = "auto" ]; then AUDIO="$(python "$ROOT/scripts/detect_audio_path.py")"; fi

SESSION="$(date -u +%Y%m%dT%H%M%SZ)-linux"
OUT="$ROOT/prove-evidence/$SESSION"
mkdir -p "$OUT"
export VA_OLLAMA__REQUEST_TIMEOUT_S="${VA_OLLAMA__REQUEST_TIMEOUT_S:-900}"
export VA_SCREEN__MAX_IMAGE_SIDE="${VA_SCREEN__MAX_IMAGE_SIDE:-768}"
export VA_DEBUG__LOG_LEVEL="${VA_DEBUG__LOG_LEVEL:-DEBUG}"

say "voice-agent doctor"
voice-agent doctor --json >"$OUT/doctor.json" || true

say "prove --model scripted --audio $AUDIO"
set +e
voice-agent prove --model scripted --audio "$AUDIO" --scenarios "$SCENARIOS" --out "$OUT" --record --keep-going
S_CODE=$?
R_CODE="not run"
if [ "$RUN_OLLAMA" = "yes" ]; then
  say "prove --model ollama:$MODEL --audio $AUDIO"
  VA_OLLAMA__VISION_MODEL="$MODEL" voice-agent prove --model "ollama:$MODEL" --audio "$AUDIO" \
    --scenarios "$SCENARIOS" --out "$OUT" --record --keep-going
  R_CODE=$?
fi
set -e

voice-agent prove --report "$OUT" --results "$OUT/RESULTS-linux.md" 2>/dev/null \
  || python -m voice_agent.prove.results --report "$OUT" --results "$OUT/RESULTS-linux.md" || true

say "Done"
echo "scripted exit: $S_CODE   ollama exit: $R_CODE   (0 = all passed, 1 = some failed, 3 = setup problem)"
echo "evidence: $OUT"
[ "$S_CODE" = 0 ] && { [ "$R_CODE" = 0 ] || [ "$R_CODE" = "not run" ]; }
