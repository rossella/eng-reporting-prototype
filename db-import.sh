#!/usr/bin/env bash
# Load a file made by ./db-export.sh into this machine's database. Replaces the data currently stored.
#   ./setup.sh           (once, on the new machine; use --demo or skip ingest)
#   ./db-import.sh backups/eip-20261222-141500.sql.gz
# Grafana reads the same database, so the dashboards show the imported data right away.
set -euo pipefail
cd "$(dirname "$0")"
[ $# -eq 1 ] && [ -f "$1" ] || { echo "usage: ./db-import.sh <file.sql.gz>" >&2; exit 1; }
[ -f .env ] || { echo "error: .env missing; run ./setup.sh first" >&2; exit 1; }
if [ -t 0 ] && [ "${YES:-0}" != 1 ]; then
  read -r -p "This replaces the data in the local database. Continue? [y/N] " ok
  [ "$ok" = y ] || { echo "aborted"; exit 1; }
fi
docker compose up -d --wait postgres
gunzip -c "$1" | docker compose exec -T postgres psql -q -v ON_ERROR_STOP=1 -U eip -d eip >/dev/null
echo "imported $1; open Grafana at http://localhost:3000"
