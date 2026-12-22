import json
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path

import pytest
from sqlalchemy import select, text

from eip import sampling
from eip.allocate import compute_allocation, team_shares
from eip.anonymize import Roster
from eip.classify import classify
from eip.cli import pipeline
from eip.config import load_config, validate
from eip.db import get_engine, quality_check, sample_item
from eip.fakes import FakeGitHub, FakeJira
from eip.github import collect_github, size_weight, type_hint
from eip.jira import collect_jira

ROOT = Path(__file__).resolve().parent.parent
SINCE, UNTIL = date(2026, 1, 1), date(2026, 4, 1)


@pytest.fixture
def cfg():
    return load_config(ROOT / "examples" / "mapping-repo")


@pytest.fixture
def demo_db(cfg, tmp_path):
    eng = get_engine(f"sqlite:///{tmp_path}/t.db")
    pipeline(eng, cfg, FakeGitHub(cfg, SINCE, UNTIL), FakeJira(cfg, SINCE, UNTIL), SINCE, UNTIL)
    return eng


def ev(**k):
    base = dict(source="github", kind="pr", team_id="cn-storage", ref="example-org/longhorn",
                period_start=date(2026, 1, 1), weight=1.0, jira_key=None, type_hint="unknown")
    return {**base, **k}


def test_config_valid(cfg):
    assert validate(cfg) == []


def test_config_catches_bad_mapping(cfg):
    cfg.repos["x/y"] = {"repo": "x/y", "team": "nope", "target": "nope"}
    cfg.pool_keys["pool-build"] = {"rancher": 0.5}
    assert len(validate(cfg)) == 3


def test_size_weight_is_logarithmic_and_capped():
    assert size_weight(10)[0] == "S" and size_weight(100)[0] == "M" and size_weight(5000)[0] == "L"
    assert size_weight(10**9)[1] == 10.0
    assert size_weight(1000)[1] < 2 * size_weight(100)[1]


def test_type_hint_prefix_and_label():
    assert type_hint("feat(ui): x", []) == "new"
    assert type_hint("sec: fix cve", []) == "maintenance"
    assert type_hint("whatever", ["KTLO"]) == "maintenance"
    assert type_hint("whatever", []) == "unknown"


def test_classify_links_pr_to_jira_and_reviews_inherit(cfg):
    issue = ev(id="jira:A-1", source="jira", kind="issue", jira_key="A-1", ref="ENGCS",
               issue_target="pool-security", issue_target_source="initiative", type_hint="maintenance")
    pr = ev(id="gh:1", jira_key="A-1", type_hint="new")
    unlinked = ev(id="gh:2")
    unknown_repo = ev(id="gh:3", ref="other/repo")
    review = ev(id="ghr:1", kind="review", parent_id="gh:1")
    classify([issue, pr, unlinked, unknown_repo, review], cfg)
    assert (pr["target"], pr["work_type"], pr["target_source"]) == ("pool-security", "maintenance", "jira-link")
    assert (unlinked["target"], unlinked["target_source"]) == ("virtualization", "repo")
    assert unknown_repo["target"] == "unmapped"
    assert (review["target"], review["work_type"]) == ("pool-security", "maintenance")


def test_team_shares_blends_jira_and_pr():
    evts = [ev(source="jira", kind="issue", target="a", work_type="new", weight=3),
            ev(target="b", work_type="new", weight=1)]
    shares, method = team_shares(evts, 0.5)
    assert method == "jira+pr" and shares[("a", "new")] == pytest.approx(0.5)
    assert sum(shares.values()) == pytest.approx(1)


def test_allocation_reconciles_and_flags_fallback(cfg):
    events = [ev(target="rancher", work_type="new", team_id="cn-provisioning"),
              ev(target="rancher", work_type="maintenance", team_id="cn-provisioning",
                 period_start=date(2026, 3, 1))]
    rows, _ = compute_allocation(events, cfg)
    for team in cfg.teams.values():
        for m in range(1, 4):
            period = date(2026, m, 1)
            total = sum(r["cost"] for r in rows if r["team_id"] == team.id and r["period_start"] == period)
            assert total == pytest.approx(team.cost_for(period.strftime("%Y-%m")))
    feb = [r for r in rows if r["team_id"] == "cn-provisioning" and r["period_start"] == date(2026, 2, 1)]
    assert all(r["is_fallback"] and r["method"] == "fallback-3m" and r["confidence"] == "low" for r in feb)
    storage_jan = [r for r in rows if r["team_id"] == "cn-storage" and r["period_start"] == date(2026, 1, 1)]
    assert storage_jan[0]["target"] == "unattributed"


def test_pool_split_uses_quarterly_key(cfg):
    events = [ev(target="pool-appcatalog", work_type="new", team_id="cn-platform")]
    _, pl = compute_allocation(events, cfg)
    split = {r["bucket_id"]: r["cost"] for r in pl if r["source_pool"] == "pool-appcatalog"
             and r["work_type"] == "new"}
    assert sum(split.values()) == pytest.approx(62000)
    assert split["rancher"] / split["suse-ai"] == pytest.approx(1.5)


def test_no_identity_is_persisted(cfg, demo_db):
    handles = {h for hs in cfg.roster.values() for h in hs}
    with demo_db.connect() as c:
        tables = [r[0] for r in c.execute(text("select name from sqlite_master where type='table'"))]
        for t in tables:
            for row in c.execute(text(f"select * from {t}")):
                blob = " ".join(str(v).lower() for v in row)
                assert not any(h in blob for h in handles), t


def test_bots_and_unknown_authors(cfg):
    gh = FakeGitHub(cfg, SINCE, UNTIL, per_month=3)
    events = collect_github(gh, cfg, SINCE, UNTIL)
    assert all(not Roster.is_bot(e.get("team_id")) for e in events)
    assert {e["team_id"] for e in events} <= set(cfg.teams)


def test_collectors_respect_date_window(cfg):
    gh = collect_github(FakeGitHub(cfg, SINCE, UNTIL), cfg, date(2026, 2, 1), date(2026, 3, 1))
    jr = collect_jira(FakeJira(cfg, SINCE, UNTIL), cfg, date(2026, 2, 1), date(2026, 3, 1))
    assert gh and jr
    assert all(date(2026, 2, 1) <= e["occurred_at"].date() < date(2026, 3, 1) for e in gh + jr)


def test_jira_initiative_resolution(cfg):
    jr = collect_jira(FakeJira(cfg, SINCE, UNTIL), cfg, SINCE, UNTIL)
    assert {e["issue_target_source"] for e in jr} >= {"initiative"}
    assert all(e["issue_target"] in cfg.buckets for e in jr if e["issue_target"])


def test_pipeline_outputs_and_quality(demo_db):
    with demo_db.connect() as c:
        names = {r[0] for r in c.execute(select(quality_check.c.check_name))}
    assert {"unmapped_share", "cost_reconciliation_diff", "pr_jira_key_coverage", "freshness_hours",
            "team_size"} <= names


def test_sampling_roundtrip(demo_db, tmp_path):
    f = tmp_path / "s.csv"
    with demo_db.begin() as c:
        sid, n = sampling.draw(c, "2026-Q1", 20, str(f), seed=7)
    assert n == 20
    import csv
    rows = list(csv.DictReader(open(f)))
    for i, r in enumerate(rows):
        if i < 10:  # 8 agree, 2 disagree
            r["confirmed_target"] = r["assigned_target"] if i < 8 else "wrong"
    with open(f, "w", newline="") as fh:
        w = csv.DictWriter(fh, rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    with demo_db.begin() as c:
        rate, total = sampling.score(c, str(f))
    assert (rate, total) == (0.8, 10)
    with demo_db.connect() as c:
        assert c.execute(select(sample_item.c.agreed).where(sample_item.c.agreed.is_(False))).fetchall()


def test_dashboard_queries_execute(demo_db):
    """Run every dashboard query against the demo DB (Grafana macros substituted)."""
    d = ROOT / "grafana" / "dashboards"
    files = [d / "finance.json", d / "engineering-manager.json", sorted(d.glob("team-*.json"))[0]]
    n = 0
    with demo_db.connect() as c:
        for f in files:
            for p in json.loads(f.read_text())["panels"]:
                sql = p["targets"][0]["rawSql"]
                sql = re.sub(r"\$__timeFilter\([^)]*\)", "1=1", sql).replace("$team", "'cn-storage'")
                sql = re.sub(r"team_id = '[^']+'", "team_id = 'cn-storage'", sql)
                sql = re.sub(r"percentile_cont\(0\.5\) WITHIN GROUP \(ORDER BY ([\w.]+)\)", r"AVG(\1)", sql)
                rows = c.execute(text(sql)).fetchall()
                assert rows, p["title"]
                n += 1
    assert n >= 20
