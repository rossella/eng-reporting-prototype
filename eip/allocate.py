"""Allocation engine: fixed team cost split by weighted work share per bucket and work type."""
from collections import defaultdict
from datetime import date

from sqlalchemy import delete, insert, select

from .db import allocation, allocation_pl, work_event


def _norm(d):
    t = sum(d.values())
    return {k: v / t for k, v in d.items()} if t > 0 else {}


def team_shares(evts, jira_weight):
    """Blend Jira share and PR/review share; either alone if the other is absent."""
    jira, pr = defaultdict(float), defaultdict(float)
    for e in evts:
        (jira if e["source"] == "jira" else pr)[(e["target"], e["work_type"])] += e["weight"]
    j, p = _norm(jira), _norm(pr)
    if j and p:
        out = defaultdict(float)
        for k, v in j.items():
            out[k] += jira_weight * v
        for k, v in p.items():
            out[k] += (1 - jira_weight) * v
        return dict(out), "jira+pr"
    if j:
        return j, "jira-only"
    if p:
        return p, "pr-only"
    return {}, None


def _confidence(shares, fallback):
    if fallback:
        return "low"
    unmapped = sum(v for (t, _), v in shares.items() if t in ("unmapped", "unattributed"))
    unknown = sum(v for (_, w), v in shares.items() if w == "unknown")
    if unmapped <= 0.10 and unknown <= 0.20:
        return "high"
    return "medium" if unmapped <= 0.30 else "low"


def _add_month(d, n):
    m = d.month - 1 + n
    return date(d.year + m // 12, m % 12 + 1, 1)


def compute_allocation(events, cfg):
    """events: dicts with classification. Returns (allocation rows, finance rows)."""
    if not events:
        return [], []
    by = defaultdict(list)
    for e in events:
        by[(e["team_id"], e["period_start"])].append(e)
    lo, hi = min(e["period_start"] for e in events), max(e["period_start"] for e in events)
    months, m = [], lo
    while m <= hi:
        months.append(m)
        m = _add_month(m, 1)
    rows, history = [], defaultdict(list)  # history[team] = [(month, shares)] of real months
    for team in cfg.teams.values():
        for month in months:
            shares, method = team_shares(by.get((team.id, month), []), cfg.settings["jira_weight"])
            fallback = False
            if not shares:
                prior = [s for mo, s in history[team.id] if _add_month(mo, 3) >= month][-3:]
                if prior:
                    acc = defaultdict(float)
                    for s in prior:
                        for k, v in s.items():
                            acc[k] += v / len(prior)
                    shares, method, fallback = dict(acc), "fallback-3m", True
                else:
                    shares, method, fallback = {("unattributed", "unknown"): 1.0}, "unattributed", True
            else:
                history[team.id].append((month, shares))
            cost = team.cost_for(month.strftime("%Y-%m"))
            hours = team.fte * cfg.settings["hours_per_fte_month"]
            conf = _confidence(shares, fallback)
            for (tgt, wt), sh in shares.items():
                rows.append(dict(period_start=month, team_id=team.id, target=tgt, work_type=wt,
                                 share=sh, cost=cost * sh, hours=hours * sh, method=method,
                                 confidence=conf, is_fallback=fallback))
    return rows, split_pools(rows, cfg)


def split_pools(rows, cfg):
    agg = defaultdict(lambda: [0.0, 0.0])
    for r in rows:
        a = agg[(r["period_start"], r["target"], r["work_type"])]
        a[0] += r["cost"]
        a[1] += r["hours"]
    out = []
    for (period, tgt, wt), (cost, hours) in agg.items():
        keys = cfg.pool_keys.get(tgt)
        if keys:
            for prod, k in keys.items():
                out.append(dict(period_start=period, bucket_id=prod, source_pool=tgt, work_type=wt,
                                cost=cost * k, hours=hours * k))
        else:
            out.append(dict(period_start=period, bucket_id=tgt, source_pool=None, work_type=wt,
                            cost=cost, hours=hours))
    return out


def run_allocation(conn, cfg):
    cols = [c for c in work_event.c]
    events = [dict(r._mapping) for r in conn.execute(select(*cols).where(work_event.c.target.is_not(None)))]
    rows, pl = compute_allocation(events, cfg)
    conn.execute(delete(allocation))
    conn.execute(delete(allocation_pl))
    if rows:
        conn.execute(insert(allocation), rows)
    if pl:
        conn.execute(insert(allocation_pl), pl)
    return len(rows)
