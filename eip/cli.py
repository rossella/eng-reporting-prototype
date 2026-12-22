"""CLI: validate | ingest | translate | all | demo | classify | allocate | quality | sample-draw | sample-score

ingest    pull from GitHub/Jira into work_event (anonymized to team), per repo, safe to re-run
translate map to buckets and work types (plus the pilot overlay), then allocate cost and run quality checks
all       ingest, then translate
"""
import argparse
import os
import sys
from datetime import date, datetime, timedelta

from sqlalchemy import delete, func, select

from . import dbtools, sampling, secrets
from .allocate import run_allocation
from .classify import classify
from .config import load_config, resolve_mapping_dir, validate
from .db import get_engine, save_events, sync_dims, work_event
from .fakes import FakeGitHub, FakeJira
from .github import GitHubClient, iter_github
from .jira import JiraClient, collect_jira
from .overlay import apply_overlay
from .quality import run_quality

EXAMPLE_MAPPING = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "examples", "mapping-repo")


def d(s):
    return date.fromisoformat(s)


def log(msg):
    print(msg, flush=True)


def _classify_stored(conn, cfg):
    events = [dict(r._mapping) for r in conn.execute(select(work_event))]
    classify(events, cfg)
    apply_overlay(events, cfg)
    save_events(conn, events)


def ingest(engine, cfg, gh, jira, since, until):
    """Saves each repo in its own transaction, so a failure keeps what was already ingested."""
    failures = []
    with engine.begin() as conn:
        sync_dims(conn, cfg)
    if gh is not None:
        for repo, events in _safe_repos(gh, cfg, since, until, failures):
            with engine.begin() as conn:
                save_events(conn, events)
            log(f"github {repo}: {len(events)} events")
    if jira is not None:
        try:
            events = collect_jira(jira, cfg, since, until)
            with engine.begin() as conn:
                save_events(conn, events)
            log(f"jira: {len(events)} events")
        except Exception as e:  # keep going; report at the end
            failures.append(f"jira: {e}")
    for f in failures:
        log(f"FAILED {f}")
    return failures


def _safe_repos(gh, cfg, since, until, failures):
    """Like iter_github, but one failing repo does not stop the others."""
    for repo in list(cfg.repos):
        sub = type(cfg)(**{**cfg.__dict__, "repos": {repo: cfg.repos[repo]}})
        try:
            yield from iter_github(gh, sub, since, until)
        except Exception as e:
            failures.append(f"github {repo}: {e}")


def translate(engine, cfg):
    with engine.begin() as conn:
        sync_dims(conn, cfg)
        _classify_stored(conn, cfg)
        run_allocation(conn, cfg)
        return run_quality(conn, cfg)


def pipeline(engine, cfg, gh, jira, since, until):
    ingest(engine, cfg, gh, jira, since, until)
    return translate(engine, cfg)


def _window(a):
    until = a.until or date.today() + timedelta(days=1)
    since = a.since or (until - timedelta(days=a.days))
    return since, until


def _clients(a):
    gh = jira = None
    if a.source in ("github", "all"):
        gh = GitHubClient(secrets.github_token(), os.environ.get("GITHUB_API", "https://api.github.com"))
    if a.source in ("jira", "all"):
        creds = secrets.jira_credentials()
        if creds:
            jira = JiraClient(*creds)
        elif a.source == "jira":
            raise secrets.SecretError("Jira credentials: JIRA_CREDENTIALS_FILE is not set")
        else:
            log("jira: not configured (JIRA_CREDENTIALS_FILE unset), skipped")
    return gh, jira


def main(argv=None):
    p = argparse.ArgumentParser(prog="eip")
    p.add_argument("cmd", choices=["validate", "ingest", "translate", "all", "demo", "classify", "allocate",
                                   "quality", "sample-draw", "sample-score", "info", "migrate"])
    p.add_argument("--from-file", help="info/migrate: a local SQLite file (default data/eip.db)")
    p.add_argument("--since", type=d)
    p.add_argument("--until", type=d)
    p.add_argument("--days", type=int, default=90, help="window length when --since is not given")
    p.add_argument("--source", choices=["github", "jira", "all"], default="all")
    p.add_argument("--quarter")
    p.add_argument("-n", type=int, default=100)
    p.add_argument("--seed", type=int)
    p.add_argument("--file", default="data/sample.csv")
    p.add_argument("--yes", action="store_true", help="demo: confirm replacing all stored data")
    a = p.parse_args(argv)
    if a.cmd in ("info", "migrate"):
        try:
            src = dbtools.sqlite_engine(a.from_file or dbtools.default_sqlite_file()) if (
                a.cmd == "migrate" or a.from_file) else None
            if a.cmd == "info":
                print("\n".join(dbtools.info(src or get_engine(), a.from_file or dbtools.target_label())))
                return 0
            n, missing = dbtools.migrate(src)
        except (ValueError, OSError) as e:
            print(f"error: {e}")
            return 2
        print(f"copied {n} work events into {dbtools.target_label()}; next: ./run.sh translate")
        if missing:
            print(f"note: the file predates columns {missing}; they are empty until the next ingest")
        return 0
    try:
        cfg = load_config(EXAMPLE_MAPPING if a.cmd == "demo" else resolve_mapping_dir())
    except (ValueError, OSError) as e:
        print(f"error: {e}")
        return 2
    errs = validate(cfg)
    if a.cmd == "validate":
        print("\n".join(errs) or f"mapping ok: {len(cfg.teams)} teams, {len(cfg.repos)} repos, {len(cfg.buckets)} buckets")
        return 1 if errs else 0
    if errs:
        print("\n".join(errs))
        return 1
    engine = get_engine()
    if a.cmd in ("ingest", "all"):
        since, until = _window(a)
        try:
            gh, jira = _clients(a)
        except secrets.SecretError as e:
            print(f"error: {e}")
            return 2
        log(f"window {since} .. {until}, {len(cfg.repos)} repos from the mapping repo")
        failures = ingest(engine, cfg, gh, jira, since, until)
        if a.cmd == "all":
            translate(engine, cfg)
            log("translated")
        return 1 if failures else 0
    if a.cmd == "demo":
        since, until = a.since or date(2026, 1, 1), a.until or date(2026, 7, 1)
        with engine.connect() as c:
            existing = c.execute(select(func.count()).select_from(work_event)).scalar()
        if existing and not a.yes:
            print(f"error: demo replaces all {existing} stored work events; re-run with --yes")
            return 2
        with engine.begin() as conn:
            conn.execute(delete(work_event))
        pipeline(engine, cfg, FakeGitHub(cfg, since, until), FakeJira(cfg, since, until), since, until)
        return 0
    if a.cmd == "translate":
        translate(engine, cfg)
        log("translated")
        return 0
    with engine.begin() as conn:
        if a.cmd == "classify":
            _classify_stored(conn, cfg)
        elif a.cmd == "allocate":
            run_allocation(conn, cfg)
        elif a.cmd == "quality":
            run_quality(conn, cfg)
        elif a.cmd == "sample-draw":
            print(*sampling.draw(conn, a.quarter, a.n, a.file, a.seed))
        elif a.cmd == "sample-score":
            print(sampling.score(conn, a.file))
    return 0


if __name__ == "__main__":
    sys.exit(main())
