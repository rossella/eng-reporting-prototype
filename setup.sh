#!/usr/bin/env bash
# One-time (and idempotent) setup on a Linux VM with Docker + Compose.
#   ./setup.sh           interactive: asks only for file paths, never for secret values
#   ./setup.sh --demo    also load synthetic demo data (no token needed); replaces stored data after a warning + backup
set -euo pipefail
cd "$(dirname "$0")"

die() { echo "error: $*" >&2; exit 1; }
say() { echo "==> $*"; }

command -v docker >/dev/null || die "docker not found; install Docker Engine first"
docker compose version >/dev/null 2>&1 || die "docker compose plugin not found"

[ -f .env ] || cp .env.example .env
get() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- || true; }
set_kv() {
  if grep -qE "^$1=" .env; then
    local tmp; tmp=$(mktemp)
    awk -v k="$1" -v v="$2" 'BEGIN{FS=OFS="="} $1==k{print k"="v; next} {print}' .env > "$tmp" && cat "$tmp" > .env && rm -f "$tmp"
  else
    echo "$1=$2" >> .env
  fi
}
ask() { # ask VAR "prompt" : prompts only when empty and a terminal is attached
  local cur; cur=$(get "$1")
  if [ -z "$cur" ] && [ -t 0 ]; then
    read -r -p "$2: " cur
    set_kv "$1" "$cur"
  fi
  printf '%s' "$cur"
}
rand() { if command -v openssl >/dev/null; then openssl rand -hex 16; else head -c16 /dev/urandom | od -An -tx1 | tr -d ' \n'; fi; }
private_file() { # must exist and not be readable by group/others
  [ -f "$1" ] || die "$2: file not found: $1"
  local perm; perm=$(stat -c %a "$1")
  [ $(( 0$perm & 077 )) -eq 0 ] || die "$2: $1 has mode $perm; run: chmod 600 $1"
}

DEMO=0; [ "${1:-}" = "--demo" ] && DEMO=1

[ -n "$(get POSTGRES_PASSWORD)" ] || set_kv POSTGRES_PASSWORD "$(rand)"
[ -n "$(get GRAFANA_ADMIN_PASSWORD)" ] || set_kv GRAFANA_ADMIN_PASSWORD "$(rand)"
set_kv EIP_UID "$(id -u)"
set_kv EIP_GID "$(id -g)"

if [ "$DEMO" = 0 ]; then
  tok=$(ask GITHUB_TOKEN_FILE "Path to your GitHub token file (chmod 600)")
  [ -n "$tok" ] || die "GITHUB_TOKEN_FILE is required (set it in .env or run interactively)"
  private_file "$(realpath "$tok")" "GitHub token"
  set_kv GITHUB_TOKEN_FILE "$(realpath "$tok")"

  repo=$(ask MAPPING_REPO "Mapping repo: local path or git URL")
  [ -n "$repo" ] || die "MAPPING_REPO is required"
  case "$repo" in
    *://*|git@*)
      command -v git >/dev/null || die "git is needed to clone $repo"
      url=${repo%%#*}; ref=""; [[ "$repo" == *#* ]] && ref=${repo#*#}
      if [ -d .mapping-clone/.git ]; then git -C .mapping-clone fetch -q origin; else git clone -q "$url" .mapping-clone; fi
      if [ -n "$ref" ]; then git -C .mapping-clone checkout -q "$ref"; else git -C .mapping-clone pull -q --ff-only || true; fi
      set_kv MAPPING_REPO_PATH "$PWD/.mapping-clone" ;;
    *) [ -d "$repo" ] || die "mapping repo directory not found: $repo"
       set_kv MAPPING_REPO_PATH "$(realpath "$repo")" ;;
  esac

  jira=$(get JIRA_CREDENTIALS_FILE)
  if [ -n "$jira" ]; then
    private_file "$(realpath "$jira")" "Jira credentials"
    set_kv JIRA_CREDENTIALS_FILE "$(realpath "$jira")"
    set_kv JIRA_IN_CONTAINER /run/secrets/jira
    [ -n "$(get JIRA_BASE_URL)" ] || die "JIRA_BASE_URL is required with JIRA_CREDENTIALS_FILE"
  fi
fi

say "Building the ingestion image"
docker compose build eip
say "Starting Postgres and Grafana"
docker compose up -d --wait postgres grafana
if [ "$DEMO" = 1 ]; then
  ./confirm-replace.sh demo
  say "Loading synthetic demo data"
  docker compose run --rm -T eip demo --yes
else
  say "Validating the mapping repo"
  docker compose run --rm -T eip validate
fi

say "Ready"
echo "Grafana:   http://localhost:3000   (user admin, password in .env: GRAFANA_ADMIN_PASSWORD)"
echo "On a remote VM: ssh -L 3000:localhost:3000 <vm>   then open the URL above"
echo "Next:      ./run.sh ingest    then   ./run.sh translate     (or ./run.sh all)"
