#!/usr/bin/env bash
# Save the database (all ingested and derived data) to one file, to keep it or move it to another machine.
#   ./db-export.sh [file]      default: backups/eip-<timestamp>.sql.gz
# The dump contains only team-level data (authors are resolved to teams at ingest and never stored).
set -euo pipefail
cd "$(dirname "$0")"
[ -f .env ] || { echo "error: .env missing; run ./setup.sh first" >&2; exit 1; }
out=${1:-backups/eip-$(date +%Y%m%d-%H%M%S).sql.gz}
mkdir -p "$(dirname "$out")"
docker compose up -d --wait postgres
umask 077
docker compose exec -T postgres pg_dump -U eip --clean --if-exists --no-owner eip | gzip > "$out"
[ -s "$out" ] || { rm -f "$out"; echo "error: export failed" >&2; exit 1; }
echo "exported to $out ($(du -h "$out" | cut -f1))"
