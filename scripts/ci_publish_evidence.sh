#!/usr/bin/env bash
# Publish a CI evidence folder to its own branch (evidence/<platform>-<run>-<attempt>) so it can be
# read with plain git (artifact downloads need a browser or blob-storage access). Also prints every
# report.md and the tails of the logs into the job log.
# Usage: scripts/ci_publish_evidence.sh <evidence-dir> <platform>
set -uo pipefail
dir="${1:?evidence dir}"; platform="${2:?platform}"
branch="evidence/${platform}-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}"
[ -d "$dir" ] || { echo "no evidence folder at $dir"; exit 0; }

echo "::group::report.md files"
find "$dir" -name report.md -print -exec cat {} \; 2>/dev/null
echo "::endgroup::"
echo "::group::log tails"
find "$dir" \( -name 'agent.log' -o -name 'ollama*.log' -o -name '*.txt' \) -print 2>/dev/null | while read -r f; do
  echo "----- $f"; tail -n 60 "$f"
done
echo "::endgroup::"

[ -n "${GITHUB_TOKEN:-}" ] || { echo "GITHUB_TOKEN not set; not publishing"; exit 0; }
tmp="$(mktemp -d)"
cp -R "$dir"/. "$tmp"/ 2>/dev/null || true
# Keep the branch small: drop anything over 40 MB.
find "$tmp" -type f -size +40M -print -delete 2>/dev/null || true
cd "$tmp" || exit 0
git init -q
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git checkout -q -b "$branch"
git add -A
git commit -q -m "Evidence from ${GITHUB_WORKFLOW:-prove} run ${GITHUB_RUN_ID:-local} on ${platform}" || { echo "nothing to publish"; exit 0; }
url="https://x-access-token:${GITHUB_TOKEN}@github.com/${GITHUB_REPOSITORY}.git"
if git push -q --force "$url" "HEAD:refs/heads/$branch"; then
  echo "evidence published to branch $branch"
  echo "Evidence branch: \`$branch\`" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
else
  echo "could not push evidence branch $branch"
fi
exit 0
