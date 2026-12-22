"""Data-quality checks, stored so dashboards can show them next to the numbers."""
from collections import defaultdict
from datetime import datetime

from sqlalchemy import delete, func, insert, select

from .db import allocation, quality_check, work_event


def _status(value, threshold, higher_is_better):
    ok = value >= threshold if higher_is_better else value <= threshold
    return "ok" if ok else "warn"


def run_quality(conn, cfg, now=None):
    now, s, rows = now or datetime.utcnow(), cfg.settings, []
    keep = [r for r in conn.execute(select(quality_check)) if r.check_name == "spot_check_agreement"]
    conn.execute(delete(quality_check))
    if keep:
        conn.execute(insert(quality_check), [dict(r._mapping) for r in keep])

    def add(period, team, name, value, thr, better):
        rows.append(dict(period_start=period, team_id=team, check_name=name, value=value,
                         threshold=thr, status=_status(value, thr, better)))

    alloc = [r._mapping for r in conn.execute(select(allocation))]
    cost = defaultdict(float)
    bad, unknown = defaultdict(float), defaultdict(float)
    for a in alloc:
        k = (a["period_start"], a["team_id"])
        cost[k] += a["cost"]
        if a["target"] in ("unmapped", "unattributed"):
            bad[k] += a["cost"]
        if a["work_type"] == "unknown":
            unknown[k] += a["cost"]
    for (period, team), c in cost.items():
        add(period, team, "unmapped_share", bad[(period, team)] / c if c else 0, s["unmapped_threshold"], False)
        add(period, team, "unknown_type_share", unknown[(period, team)] / c if c else 0,
            s["unknown_type_threshold"], False)
        expected = cfg.teams[team].cost_for(period.strftime("%Y-%m"))
        add(period, team, "cost_reconciliation_diff", abs(c - expected), 0.01, False)

    prs = defaultdict(lambda: [0, 0])
    sim = defaultdict(lambda: [0, 0])
    issues = defaultdict(lambda: [0, 0])
    for e in conn.execute(select(work_event.c.kind, work_event.c.team_id, work_event.c.period_start,
                                 work_event.c.jira_key, work_event.c.estimate,
                                 work_event.c.simulated)):
        if e.kind in ("pr", "issue"):
            sim[(e.period_start, e.team_id)][0] += 1
            sim[(e.period_start, e.team_id)][1] += 1 if e.simulated else 0
        if e.kind == "pr":
            prs[(e.period_start, e.team_id)][0] += 1
            prs[(e.period_start, e.team_id)][1] += 1 if e.jira_key else 0
        elif e.kind == "issue":
            issues[(e.period_start, e.team_id)][0] += 1
            issues[(e.period_start, e.team_id)][1] += 1 if e.estimate else 0
    for (period, team), (n, k) in prs.items():
        add(period, team, "pr_jira_key_coverage", k / n, s["jira_key_threshold"], True)
    for (period, team), (n, k) in issues.items():
        add(period, team, "issue_estimate_coverage", k / n, 0.8, True)

    for (period, team), (n, k) in sim.items():
        add(period, team, "simulated_share", k / n, 0.0, False)

    last = conn.execute(select(func.max(work_event.c.collected_at))).scalar()
    if last is not None:
        if isinstance(last, str):
            last = datetime.fromisoformat(last)
        add(None, "ALL", "freshness_hours", (now - last).total_seconds() / 3600, 48, False)
    for t, n in {t: len(h) for t, h in cfg.roster.items()}.items():
        add(None, t, "team_size", n, s["min_team_size"], True)
    if rows:
        conn.execute(insert(quality_check), rows)
    return rows
