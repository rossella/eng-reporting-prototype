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
[ $# -gt 0 ] || { sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 1; }

path=$(grep -E '^MAPPING_REPO_PATH=' .env | tail -1 | cut -d= -f2- || true)
if [ "${MAPPING_PULL:-1}" = 1 ] && [ "$1" != demo ] && [ -n "$path" ] && [ -d "$path/.git" ] && command -v git >/dev/null; then
  git -C "$path" pull -q --ff-only 2>/dev/null || echo "warning: could not update the mapping repo, using the current checkout" >&2
fi
exec docker compose run --rm -T eip "$@"
