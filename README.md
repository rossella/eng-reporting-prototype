# Better reporting on engineering time: pilot (GitHub + Jira, Grafana)

Team-level reporting for the Cloud Native pilot: a **Finance** dashboard (team cost split by bucket, new work vs.
maintenance), a global **Engineering** dashboard (all teams, with a team filter and comparison) and **one dashboard per team**. No person-level data is stored or shown.
The pilot shows how the system works; numbers that depend on Jira data that does not exist yet are
**simulated and flagged** (see below).

```
 1 INGEST            2 TRANSLATE                          3 DISPLAY
 GitHub  ─┐          mapping Git repo (YAML)              Grafana
 Jira    ─┼─> work_event ─> bucket + work type ─> allocation ─> Finance dashboard
 (later: GitLab,     (anonymized   (+ pilot overlay)   quality      Engineering Manager dashboard
  OBS, build svc)     to team)
 ./run.sh ingest      ./run.sh translate                 http://localhost:3000
```

Stages are separate: `ingest` can run alone (e.g. frequently), `translate` rebuilds everything downstream
from what was ingested. Both are idempotent.

## Set up on a cloud VM (Linux, Docker + Compose)
1. Create a read-only GitHub token (fine-grained, read access to the pilot repos) and save it to a file
   outside any repo: `install -m 600 /dev/null ~/.config/eip/github_token`, then paste the token into it.
2. Have the mapping repo ready (see `examples/mapping-repo/`): a Git repo with one YAML file per team (tools and
   handles, repos, estimation method, bucket mapping) and the Finance buckets. Clone it on the VM, or give `setup.sh` its git URL (cloned to `.mapping-clone/`).
3. `./setup.sh` and answer two questions (token file path, mapping repo path/URL). It never asks for secret
   values; it checks that the token file is private, builds the image, starts Postgres and Grafana, and
   validates the mapping.
4. `./run.sh all` (ingest the last 90 days, then translate). Open Grafana (port 3000; on a remote VM use
   `ssh -L 3000:localhost:3000 <vm>`). The admin password is `GRAFANA_ADMIN_PASSWORD` in `.env`.

No tokens yet? `./setup.sh --demo` loads synthetic data into the same dashboards.

| Command | Does |
|---|---|
| `./run.sh validate` | check the mapping repo (unknown buckets, duplicate handles, repos owned twice, bad modes/methods, split sums) |
| `./run.sh ingest [--days 90] [--source github\|jira\|all]` | pull data; one transaction per repo; a failing repo is reported and the rest continue |
| `./run.sh translate` | classify, apply the pilot overlay, allocate cost, run quality checks |
| `./run.sh all` | ingest, then translate |
| `./run.sh demo --yes` | replace stored data with synthetic demo data |

## Data from a local (non-Docker) run
A local run (`python -m eip ...`) stores into the SQLite file `data/eip.db`, which Grafana cannot read. Copy it first, then load it:
```
mkdir -p backups && cp -p data/eip.db backups/eip-sqlite-$(date +%Y%m%d).db
./run.sh info --from-file /data/eip.db      # what is in it; says whether it is real or demo data
./run.sh migrate --from-file /data/eip.db   # copies the events into Postgres (same ids are replaced, nothing else is deleted)
./run.sh translate                          # rebuilds what Grafana reads
```
`./run.sh info` without a file describes the Postgres database.

## Keep or move the data
Everything is stored in Postgres (Docker volume `pgdata`), and Grafana reads it from there.
- `./db-export.sh` writes `backups/eip-<timestamp>.sql.gz` (team-level data only).
- On another machine: `./setup.sh`, then `./db-import.sh <file>`. Grafana shows the imported data right away;
  the dashboards come from the repo, so there is nothing else to copy. Copy `.env` only if you want the same
  passwords; the token and mapping repo are only needed to ingest again.
- **Before anything that replaces stored data** (`./run.sh demo`, `./setup.sh --demo`, `./db-import.sh`) a warning shows the
  number of events, asks for confirmation (`YES=1` in scripts) and saves `backups/before-<step>-<timestamp>.sql.gz`.
  Restore it with `./db-import.sh`. `docker compose down -v` is not guarded: export first.
- The volume survives restarts and `docker compose down`, but not `docker compose down -v`.

`cron.example` shows a nightly run. The mapping repo is pulled before each run (`MAPPING_PULL=0` to skip).

## Secrets and the mapping repo
- **Secrets stay in files** that you create and whose path you set (`GITHUB_TOKEN_FILE`, optional
  `JIRA_CREDENTIALS_FILE` with lines `email=` and `token=`, plus `JIRA_BASE_URL`). They are mounted
  read-only into the container, must be `chmod 600`, and are never written to `.env`, logs or the database.
- **Repos, teams and costs come only from the mapping repo** (`MAPPING_REPO`: path, or git URL with optional
  `#ref`). There is no repo list in this code. Adding a repo or a team member is a pull request there.

## What is real and what is simulated
| | Source |
|---|---|
| PRs, reviews, cycle time, size, team (via members) | **real**, from GitHub, last 90 days |
| Jira tickets, status times | **real** if Jira credentials are set |
| GitHub-to-Jira link rate | **real**: measured from Jira keys in branch/PR titles (expected to be low today) |
| Bucket for multi-product repos (`bucket_mapping.split` of a `static` team) | **simulated**, seeded and stable per PR |
| New work vs. maintenance when no label/prefix says so | **simulated**, seeded (`maintenance_share`) |
| Estimates | **simulated** sample (`estimate_sample`, default 25% of PRs) |
| Team cost | **dummy** until Finance provides it |

Simulated items are flagged (`work_type_source`, `simulated`) and both dashboards show a banner with the
simulated share. Turn the overlay off with `overlay.enabled: false` in the mapping repo's `settings.yaml`.
When Jira carries a bucket (Initiative via Parent Link), a work type and estimates, the overlay is replaced by
those fields (`classify.py` already reads them); dashboards do not change.

## How new work vs. maintenance is decided
The classifier takes the first signal that applies (`classify.py`, `github.py`):
1. **GitHub PR label:** `new-work`, `feature`, `enhancement` = new; `maintenance`, `ktlo`, `bug`, `security` = maintenance.
2. **PR title prefix** (conventional commits), if there is no label: `feat:`/`feature:` = new;
   `fix:`, `chore:`, `sec:`, `security:` = maintenance.
3. **Jira issue type** once Jira is connected (when a PR links to a Jira key).
4. **Simulated fallback** (pilot overlay): anything still unknown is assigned maintenance with probability
   `overlay.maintenance_share` (default 0.4), otherwise new, using a fixed seed so it is stable per PR.
   These items are flagged `simulated` and counted in the dashboard banner.

Many real PRs carry neither label nor prefix, so with the overlay on, a large part of the split is simulated.
It becomes real when teams label PRs or Jira supplies the type; set `overlay.enabled: false` to show
unclassified work as `unknown` instead of simulating it.

## How estimates are used
- **Allocation does not use estimates yet.** A PR weighs `log2(2 + changed lines)` (capped at 10), a substantive
  review 0.25 of its PR; Jira issues weigh `jira_weight` (0.5) against PRs once Jira is connected.
- **GitHub has no estimate in the pilot.** About 25% of PRs get a simulated estimate (1, 3, 8 by size band S/M/L,
  flagged `simulated`) so the estimate-coverage check and panels can be exercised.
- **Real estimates** come from Jira, read according to the team's `estimation.method` (points, tshirt, manual;
  see the mapping repo README). The collector does not yet read estimates written in GitHub; the recommended
  way to record them there is described in "Estimating in GitHub" in the mapping repo README.

## Adding another source
A source returns `work_event` rows (`id, source, kind, team_id, period_start, occurred_at, weight, ...`) with
the author already resolved to a team. See `eip/github.py` and `eip/jira.py`; GitLab, OBS and the internal
build service follow the same contract.

## How the numbers work
- **Evidence:** merged PRs (log-size weighted), substantive reviews (0.25 of the PR), resolved Jira issues
  (story points if set, else 1). No commit counts.
- **Bucket:** PR -> Jira initiative if linked, else repo mapping; Jira issue -> initiative via Parent Link
  (`initiative_map`), else project default. Anything else is `unmapped`, shown as its own line.
- **Cost:** per team and month, fixed cost x share of weighted work. Hours are
  `fte x hours_per_fte_month x share`: an allocation of capacity, not measured time.
- **Quality:** unmapped share, unknown work type, PR Jira-key coverage, estimate coverage, simulated share,
  cost reconciliation, freshness, team size (`eip quality`, shown on the dashboards).
- **Spot checks:** `sample-draw` writes a CSV for team leads; `sample-score` stores the agreement rate.

## Local development (no Docker)
```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
export MAPPING_REPO=examples/mapping-repo           # SQLite in data/eip.db by default
.venv/bin/python -m eip validate && .venv/bin/python -m eip demo
.venv/bin/python -m pytest
.venv/bin/python grafana/make_dashboards.py          # regenerate dashboards/*.json (one team-<id>.json per mapping-repo/teams/*.yaml; re-run when teams change)
```

## Known limits
- Not yet run against real Docker/Grafana/GitHub/Jira: the build container has none of them. The GitHub
  client is tested against a local mock API and the dashboard SQL against SQLite; the median cycle-time
  panel uses Postgres `percentile_cont`. Expect small fixes on the first real run.
- Generated or lockfile diffs are not filtered from PR size yet.
- Authors not listed in a team's GitHub `handles` are attributed to the repo's owning team.
- A git-URL mapping repo is cloned by `setup.sh` on the host (needs `git` there); the container only sees the local clone. The URL resolver in `eip` is untested here because this container has no `git`.

## Open questions the prototype does not solve
Decisions for the pilot steering group. The prototype works around each one (simulation or a documented
convention) but does not answer it.

**Estimation**
- **Label-based estimates are agreed but not read yet.** Teams will estimate with labels (`size/XS`..`size/XL`,
  `points/N`); the collector must parse them from issues and from the issues a PR closes (`Fixes #123`).
- **Estimation is not comparable across teams:** points, T-shirt and manual hours differ. Is the estimate only used
  to weight work inside a team (current design), or must it be comparable across teams?
- **Estimates vs. actuals:** nothing checks whether estimates track real effort. Cycle time is the only
  automatic measure, and it includes waiting time.
- **Estimate coverage target:** what share of issues must be estimated, and who enforces it?
- **Re-estimation and carry-over:** how to treat issues re-estimated, split or spanning several months.

**Jira and linking**
- **No Jira connection yet:** no credentials, and Jira is expected to be replaced. Until then Jira issue types,
  initiatives and estimates are simulated or absent. Which tracker will be the source of truth?
- **No reliable GitHub-to-Jira link:** the key is scanned in branch, title and body, and the expected hit rate is
  low. Needs a rule (key required in PR title, enforced by a CI check) and an owner.
- **Bucket for multi-product repos:** a repo serving several buckets is split by simulated shares. Needs a real
  signal (`bucket:<id>` label, Jira initiative, or per-path rules).
- **Initiative-to-bucket map** (`initiative_map`) is a guess until Finance and product management own it.

**Work type (new vs. maintenance)**
- **No agreed definition** of new work vs. maintenance (is a security fix or a dependency bump maintenance?).
  Finance must confirm the definition and the label convention (`new-work` / `maintenance`).
- **Unlabeled PRs are simulated** while the overlay is on (see "How new work vs. maintenance is decided").
- **Work without PRs** (design, support, on-call, management) is invisible and spreads across the existing
  shares. Is that acceptable for Finance?

**Finance**
- **Team cost is dummy** (`costs.yaml`). Finance must supply real monthly costs per team and own the file.
- **Capacity and hours:** hours are `fte x hours_per_fte_month x share`, an allocation, not measured time.
  Leave, part-time and shared engineers are not modelled. Will Workday be the FTE source?
- **Unallocated cost:** is `unmapped` an accepted line, and what share is tolerable?
- **Capitalization or audit use** is out of scope; the numbers are indicative until validated by spot checks.

**Teams and data**
- **Roster:** pilot repos and team members come from the public team list and are unverified. Teams must review
  their own YAML files; engineers missing from `handles` are attributed to the repo owner's team.
- **Works Council:** the data is team-level only, but the agreement for ingesting PR data, even anonymized,
  still has to be confirmed.
- **Other sources:** GitLab, Open Build Service and the internal build service have no collectors; how their
  events map to teams, repos and buckets is undefined.
- **PR size noise:** generated and lockfile diffs are not filtered.
- **History and retention:** the pilot loads 90 days. Retention and backfill beyond that are undecided.

**Platform**
- **Not run end to end** on real Docker, Grafana, GitHub and Jira (see Known limits).
- **Hosting, access and secrets:** where it runs, who can see which dashboards, token ownership and rotation.
- **Power BI and Aha!** (Finance and product views) are later phases; Grafana covers both for the pilot.
