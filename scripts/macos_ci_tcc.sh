#!/usr/bin/env bash
# Best-effort privacy (TCC) grants for the prove harness on a GitHub-hosted macOS runner.
#
# ONLY for throwaway CI machines. Hosted runners ship with SIP disabled and already grant
# Accessibility, Screen Recording and Microphone to the runner's provisioner (actions/runner-images
# configure-tccdb-macos.sh); child processes usually inherit those through TCC's "responsible
# process". This script adds the same grants for the interpreter that actually runs voice-agent,
# plus Input Monitoring and Automation (Apple Events) for TextEdit, Terminal and System Events.
# Editing TCC.db is undocumented by Apple and may stop working on a newer macOS; failures here are
# reported, never fatal. Never run this on your own Mac: use `voice-agent doctor --fix-permissions`.
#
# Usage: scripts/macos_ci_tcc.sh CLIENT_PATH [CLIENT_PATH...]
set -uo pipefail

if [ "$(uname -s)" != "Darwin" ]; then echo "macOS only" >&2; exit 0; fi
if [ "${CI:-}" != "true" ] && [ "${PROVE_ALLOW_TCC_EDIT:-}" != "1" ]; then
  echo "refusing: this edits the privacy database and is meant for CI runners only" >&2
  exit 2
fi

SYS_DB="/Library/Application Support/com.apple.TCC/TCC.db"
USER_DB="$HOME/Library/Application Support/com.apple.TCC/TCC.db"
NOW=$(date +%s)

echo "macOS $(sw_vers -productVersion); SIP: $(csrutil status 2>/dev/null | sed 's/.*: //')"

CLIENTS=()
for c in "$@" /bin/bash /bin/zsh /bin/sh /usr/bin/osascript; do
  [ -e "$c" ] || continue
  r=$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$c" 2>/dev/null || echo "$c")
  CLIENTS+=("$r")
  # framework builds re-exec into Python.app; grant that binary too
  base=$(dirname "$(dirname "$r")")
  if [ -x "$base/Resources/Python.app/Contents/MacOS/Python" ]; then
    CLIENTS+=("$base/Resources/Python.app/Contents/MacOS/Python")
  fi
done

SERVICES=(kTCCServiceAccessibility kTCCServiceScreenCapture kTCCServiceMicrophone
          kTCCServicePostEvent kTCCServiceListenEvent)
TARGETS=(com.apple.TextEdit com.apple.Terminal com.apple.systemevents com.apple.finder)

sql_for() {  # client client_type
  local client="$1" ctype="$2" s t
  for s in "${SERVICES[@]}"; do
    printf "INSERT OR REPLACE INTO access (service, client, client_type, auth_value, auth_reason, auth_version, indirect_object_identifier, flags, last_modified) VALUES ('%s','%s',%s,2,4,1,'UNUSED',0,%s);\n" \
      "$s" "$client" "$ctype" "$NOW"
  done
  for t in "${TARGETS[@]}"; do
    printf "INSERT OR REPLACE INTO access (service, client, client_type, auth_value, auth_reason, auth_version, indirect_object_identifier_type, indirect_object_identifier, flags, last_modified) VALUES ('kTCCServiceAppleEvents','%s',%s,2,4,1,0,'%s',0,%s);\n" \
      "$client" "$ctype" "$t" "$NOW"
  done
}

SQL=""
for c in "${CLIENTS[@]}"; do SQL+=$(sql_for "$c" 1); SQL+=$'\n'; done
SQL+=$(sql_for com.apple.Terminal 0)

apply() {  # label db [sudo]
  local label="$1" db="$2" pre="${3:-}"
  if [ ! -f "$db" ]; then echo "  $label: $db not found, skipped"; return; fi
  if echo "$SQL" | $pre sqlite3 "$db" 2>/tmp/tcc-err.txt; then
    echo "  $label: granted to ${#CLIENTS[@]} client(s) + Terminal"
  else
    echo "  $label: FAILED ($(head -c 300 /tmp/tcc-err.txt))"
  fi
}
echo "TCC grants for: ${CLIENTS[*]}"
apply "system TCC.db" "$SYS_DB" sudo
apply "user TCC.db" "$USER_DB"

# macOS 15+: Screen Recording also asks again monthly unless pre-approved here (runner images do
# the same for their own agent).
APPROVALS="$HOME/Library/Group Containers/group.com.apple.replayd/ScreenCaptureApprovals"
for c in "${CLIENTS[@]}"; do
  defaults write "$APPROVALS" "$c" -date "3024-01-01 00:00:00 +0000" 2>/dev/null || true
done

# Make tccd re-read the databases.
sudo killall tccd 2>/dev/null || true
killall tccd 2>/dev/null || true
echo "TCC: done (best effort; voice-agent doctor --json shows what actually took effect)"
exit 0
