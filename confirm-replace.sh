#!/usr/bin/env bash
# Called before any step that replaces the stored data (demo load, database import).
#   ./confirm-replace.sh <action>
# If events are stored: warns with the count, asks for confirmation (YES=1 to skip the question), and saves a
# backup to backups/before-<action>-<timestamp>.sql.gz first. Exits non-zero to abort the caller.
set -euo pipefail
cd "$(dirname "$0")"
action=${1:?usage: ./confirm-replace.sh <action>}
docker compose up -d --wait postgres >/dev/null
n=$(docker compose exec -T postgres psql -U eip -d eip -Atc "select count(*) from work_event" 2>/dev/null || echo 0)
n=${n:-0}
[ "$n" -gt 0 ] || exit 0
echo "WARNING: the $action step will REPLACE the $n work events currently stored in the database." >&2
echo "         A backup is saved first to backups/ (restore it with ./db-import.sh)." >&2
if [ "${YES:-0}" != 1 ]; then
  [ -t 0 ] || { echo "error: not a terminal; re-run with YES=1 to confirm" >&2; exit 1; }
  read -r -p "Continue? [y/N] " ok
  [ "$ok" = y ] || { echo "aborted, nothing changed" >&2; exit 1; }
fi
./db-export.sh "backups/before-$action-$(date +%Y%m%d-%H%M%S).sql.gz" >&2
