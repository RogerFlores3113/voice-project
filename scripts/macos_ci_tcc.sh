#!/usr/bin/env bash
# Privacy (TCC) grants for the prove harness on a GitHub-hosted macOS runner.
#
# ONLY for throwaway CI machines (hosted runners ship with SIP disabled). Never run this on your
# own Mac: allow the prompts, or use System Settings > Privacy & Security.
#
# Why it grants what it grants: macOS charges a privacy permission to the *responsible process*,
# not to the binary that asks. On a hosted runner every job process (bash, python, osascript,
# ffmpeg) is the responsibility of the runner agent, /opt/hca/hosted-compute-agent (runner-images,
# configure-tccdb-macos.sh: "keyed by the *responsible* process - on a hosted runner that is the
# agent"). The image grants that agent Accessibility, Screen Recording and Microphone, and Apple
# Events only for Finder, System Events and Safari. An Apple Event to TextEdit or Terminal then
# raises a consent dialog nobody can click, and osascript hangs until its timeout.
#
# So this script grants, to the responsible process of this shell, its ancestors, the known runner
# agents and the clients given on the command line:
#   Accessibility, Screen Recording, Microphone, PostEvent, ListenEvent (Input Monitoring)
#   Apple Events to TextEdit, Terminal, Script Editor, System Events and Finder, each row carrying
#   the target's code identity (its designated requirement compiled by csreq), as the image does.
# Rows go into both the system and the user TCC.db (Apple Events are decided by the user one).
# TCC.db is undocumented by Apple and may change (macOS 27 moves the user db, handled below).
#
# Usage:
#   scripts/macos_ci_tcc.sh CLIENT_PATH...   grant (CLIENT_PATH: python, ffmpeg, ...)
#   scripts/macos_ci_tcc.sh --dump           print what both databases hold for these services
set -uo pipefail

if [ "$(uname -s)" != "Darwin" ]; then echo "macOS only" >&2; exit 0; fi

SYS_DB="/Library/Application Support/com.apple.TCC/TCC.db"
MAJOR=$(sw_vers -productVersion | cut -d. -f1)
USER_PRE=""  # the user db belongs to the runner user: write it as that user (no root-owned -wal files)

user_db() {
  if [ "${MAJOR:-0}" -lt 27 ]; then
    echo "$HOME/Library/Application Support/com.apple.TCC/TCC.db"
    return
  fi
  # macOS 27+: the user db lives in a ProtectedSystem container; take the one tccd has open.
  local open
  open=$(sudo lsof -c tccd -Fn 2>/dev/null | sed -n 's/^n//p' \
         | grep '/ProtectedSystem/.*/com\.apple\.TCC/TCC\.db$' | sort -u | head -n1)
  if [ -n "$open" ]; then echo "$open"; return; fi
  sudo find /private/var/containers/Data/ProtectedSystem -mindepth 6 -maxdepth 6 -type f \
    -path "*/Data/Library/Application Support/com.apple.TCC/TCC.db" -print 2>/dev/null | head -n1
}
USER_DB=$(user_db)
[ "${MAJOR:-0}" -ge 27 ] && USER_PRE="sudo"

# The responsible process of this shell and every ancestor's executable (tab separated lines).
responsible_and_ancestors() {
  python3 - "$$" <<'PY' 2>/dev/null || true
import ctypes, subprocess, sys
lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
def path(pid):
    buf = ctypes.create_string_buffer(4096)
    n = lib.proc_pidpath(int(pid), buf, ctypes.c_uint32(4096))
    return buf.value[:n].decode("utf-8", "replace") if n > 0 else ""
pid = int(sys.argv[1])
try:
    f = lib.responsibility_get_pid_responsible_for_pid
    f.restype, f.argtypes = ctypes.c_int, [ctypes.c_int]
    r = f(pid)
    print(f"responsible\t{r}\t{path(r)}")
except Exception as e:
    print(f"responsible\t-1\t({e})")
seen = 0
while pid > 1 and seen < 30:
    seen += 1
    p = path(pid)
    if p:
        print(f"ancestor\t{pid}\t{p}")
    out = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    pid = int(out) if out.isdigit() else 0
PY
}

dump() {
  local q="select service, client, client_type, auth_value, auth_reason, indirect_object_identifier,
           ifnull(length(indirect_object_code_identity), 0) as io_identity_bytes
           from access where service in ('kTCCServiceAppleEvents','kTCCServiceAccessibility',
           'kTCCServiceScreenCapture','kTCCServiceMicrophone','kTCCServicePostEvent','kTCCServiceListenEvent')
           order by service, client, indirect_object_identifier;"
  echo "== responsible process / ancestors of this step's shell"
  responsible_and_ancestors
  echo "== system TCC.db ($SYS_DB)"
  sudo sqlite3 -header -separator ' | ' "$SYS_DB" "$q" 2>&1 || true
  echo "== user TCC.db (${USER_DB:-not found})"
  if [ -n "$USER_DB" ]; then $USER_PRE sqlite3 -header -separator ' | ' "$USER_DB" "$q" 2>&1 || true; fi
}

if [ "${1:-}" = "--dump" ]; then dump; exit 0; fi

if [ "${CI:-}" != "true" ] && [ "${PROVE_ALLOW_TCC_EDIT:-}" != "1" ]; then
  echo "refusing: this edits the privacy database and is meant for CI runners only" >&2
  exit 2
fi

NOW=$(date +%s)
echo "macOS $(sw_vers -productVersion); SIP: $(csrutil status 2>/dev/null | sed 's/.*: //')"
echo "user TCC.db: ${USER_DB:-not found}"

realpath_of() { python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$1" 2>/dev/null || echo "$1"; }

CLIENTS=()
add_client() {
  local c="$1" r base x
  [ -n "$c" ] && [ -e "$c" ] || return 0
  r=$(realpath_of "$c")
  for x in "${CLIENTS[@]+"${CLIENTS[@]}"}"; do [ "$x" = "$r" ] && return 0; done
  CLIENTS+=("$r")
  # framework Python builds re-exec into Python.app; grant that binary too
  base=$(dirname "$(dirname "$r")")
  if [ -x "$base/Resources/Python.app/Contents/MacOS/Python" ]; then
    add_client "$base/Resources/Python.app/Contents/MacOS/Python"
  fi
}

echo "responsible process / ancestors:"
while IFS=$'\t' read -r kind pid path; do
  echo "  $kind $pid $path"
  case "$path" in /*) add_client "$path" ;; esac
done < <(responsible_and_ancestors)
for c in /opt/hca/hosted-compute-agent /opt/hca/start_hca.sh \
         /usr/local/opt/runner/provisioner/provisioner /usr/local/opt/runner/runprovisioner.sh \
         "$@" /bin/bash /bin/zsh /bin/sh /usr/bin/osascript; do
  add_client "$c"
done

SERVICES=(kTCCServiceAccessibility kTCCServiceScreenCapture kTCCServiceMicrophone
          kTCCServicePostEvent kTCCServiceListenEvent)
TARGET_APPS=("/System/Applications/TextEdit.app" "/System/Applications/Utilities/Terminal.app"
             "/System/Applications/Utilities/Script Editor.app"
             "/System/Library/CoreServices/System Events.app" "/System/Library/CoreServices/Finder.app")

# bundle id and code identity (X'..' blob of the designated requirement, else NULL) per target
TARGET_IDS=(); TARGET_BLOBS=()
TMPREQ=$(mktemp -t tccreq)
for app in "${TARGET_APPS[@]}"; do
  [ -d "$app" ] || { echo "  target missing: $app"; continue; }
  id=$(defaults read "$app/Contents/Info" CFBundleIdentifier 2>/dev/null)
  [ -n "$id" ] || continue
  req=$(codesign -d -r- "$app" 2>&1 | sed -n 's/^designated => //p' | head -n1)
  blob=NULL
  if [ -n "$req" ] && csreq -r "=$req" -b "$TMPREQ" 2>/dev/null; then
    blob="X'$(xxd -p "$TMPREQ" | tr -d '\n')'"
  fi
  TARGET_IDS+=("$id"); TARGET_BLOBS+=("$blob")
  echo "  target $id: requirement '${req:-?}' ($([ "$blob" = NULL ] && echo 'no blob' || echo 'blob ok'))"
done
rm -f "$TMPREQ"

sql_for() {  # client client_type
  local client="$1" ctype="$2" s i
  for s in "${SERVICES[@]}"; do
    printf "INSERT OR REPLACE INTO access (service, client, client_type, auth_value, auth_reason, auth_version, indirect_object_identifier, flags, last_modified) VALUES ('%s','%s',%s,2,4,1,'UNUSED',0,%s);\n" \
      "$s" "$client" "$ctype" "$NOW"
  done
  for i in "${!TARGET_IDS[@]}"; do
    printf "INSERT OR REPLACE INTO access (service, client, client_type, auth_value, auth_reason, auth_version, indirect_object_identifier_type, indirect_object_identifier, indirect_object_code_identity, flags, last_modified) VALUES ('kTCCServiceAppleEvents','%s',%s,2,3,1,0,'%s',%s,0,%s);\n" \
      "$client" "$ctype" "${TARGET_IDS[$i]}" "${TARGET_BLOBS[$i]}" "$NOW"
  done
}

SQL=""
for c in "${CLIENTS[@]}"; do SQL+=$(sql_for "$c" 1); SQL+=$'\n'; done
SQL+=$(sql_for com.apple.Terminal 0)

FAILED=0
apply() {  # label db prefix
  local label="$1" db="$2" pre="$3" err
  if [ -z "$db" ] || ! sudo test -f "$db"; then echo "  $label: ${db:-?} not found, skipped"; FAILED=1; return; fi
  if err=$(echo "$SQL" | $pre sqlite3 "$db" 2>&1); then
    echo "  $label: granted to ${#CLIENTS[@]} client(s) + Terminal"
  else
    echo "  $label: FAILED (${err:0:300})"; FAILED=1
  fi
}
echo "TCC grants for:"; printf '  %s\n' "${CLIENTS[@]}"
apply "system TCC.db" "$SYS_DB" sudo
apply "user TCC.db" "$USER_DB" "$USER_PRE"

# macOS 15+: Screen Recording also asks again unless pre-approved per responsible process.
APPROVALS="$HOME/Library/Group Containers/group.com.apple.replayd/ScreenCaptureApprovals.plist"
mkdir -p "$(dirname "$APPROVALS")"
for c in "${CLIENTS[@]}"; do
  defaults write "$APPROVALS" "$c" -date "3024-01-01 00:00:00 +0000" 2>/dev/null || true
done
killall cfprefsd 2>/dev/null || true

# Make tccd (system and per-user) re-read the databases.
sudo killall tccd 2>/dev/null || true
killall tccd 2>/dev/null || true
sleep 1
echo "TCC: done. Verify: scripts/macos_ci_tcc.sh --dump; python -m voice_agent.prove.platform_macos --check"
exit "$FAILED"
