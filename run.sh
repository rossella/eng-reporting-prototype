#!/usr/bin/env bash
# Runs one eip command in the container. Stages are separate so ingestion can run on its own:
#   ./run.sh validate
#   ./run.sh ingest [--days 90] [--source github|jira|all]
#   ./run.sh translate
#   ./run.sh all [--days 90]
#   ./run.sh demo --yes
# Updates the mapping repo (git pull) first unless MAPPING_PULL=0.
set -euo pipefail
cd "$(dirname "$0")"
[ -f .env ] || { echo "error: .env missing; run ./setup.sh first" >&2; exit 1; }
mkdir -p data   # mounted read-only into the container for `migrate`
[ $# -gt 0 ] || { sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 1; }

# A local MAPPING_REPO is re-resolved on every run, so a stale MAPPING_REPO_PATH in .env cannot be mounted
repo=$(grep -E '^MAPPING_REPO=' .env | tail -1 | cut -d= -f2- || true)
case "$repo" in
  ""|*://*|git@*) ;;
  *) [ -d "$repo" ] || { echo "error: MAPPING_REPO directory not found: $repo" >&2; exit 1; }
     export MAPPING_REPO_PATH=$(realpath "$repo") ;;
esac
path=${MAPPING_REPO_PATH:-$(grep -E '^MAPPING_REPO_PATH=' .env | tail -1 | cut -d= -f2- || true)}
if [ "${MAPPING_PULL:-1}" = 1 ] && [ "$1" != demo ] && [ -n "$path" ] && [ -d "$path/.git" ] && command -v git >/dev/null; then
  git -C "$path" pull -q --ff-only 2>/dev/null || echo "warning: could not update the mapping repo, using the current checkout" >&2
fi
if [ "$1" = demo ]; then
  ./confirm-replace.sh demo || exit 1
  set -- "$@" --yes
fi
exec docker compose run --rm -T eip "$@"
