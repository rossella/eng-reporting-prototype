"""Spot-check sampling: draw random closed items, collect team-lead confirmations, score agreement."""
import csv
import random
import uuid
from datetime import date, datetime

from sqlalchemy import delete, insert, select, update

from .db import quality_check, sample_item, work_event

FIELDS = ["sample_id", "event_id", "url", "team_id", "assigned_target", "assigned_type",
          "confirmed_target", "confirmed_type"]


def _quarter_range(q):  # "2026-Q1"
    y, n = int(q[:4]), int(q[-1])
    start = date(y, 3 * (n - 1) + 1, 1)
    end = date(y + (n == 4), (3 * n) % 12 + 1, 1)
    return start, end


def draw(conn, quarter, n, out_path, seed=None):
    start, end = _quarter_range(quarter)
    rows = list(conn.execute(select(work_event).where(
        work_event.c.kind.in_(("pr", "issue")), work_event.c.period_start >= start,
        work_event.c.period_start < end)))
    picks = random.Random(seed).sample(rows, min(n, len(rows)))
    sid = uuid.uuid4().hex[:8]
    with open(out_path, "w", newline="") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        for r in picks:
            w.writerow(dict(sample_id=sid, event_id=r.id, url=r.url, team_id=r.team_id,
                            assigned_target=r.target, assigned_type=r.work_type))
            conn.execute(insert(sample_item).values(
                sample_id=sid, quarter=quarter, event_id=r.id,
                assigned_target=r.target, assigned_type=r.work_type))
    return sid, len(picks)


def score(conn, csv_path):
    """Blank confirmed fields count as agreement; rows with both blank are unreviewed and skipped."""
    agreed = total = 0
    sid = quarter = None
    with open(csv_path, newline="") as f:
        for r in csv.DictReader(f):
            ct, cw = r["confirmed_target"].strip(), r["confirmed_type"].strip()
            if not ct and not cw:
                continue
            ok = (not ct or ct == r["assigned_target"]) and (not cw or cw == r["assigned_type"])
            total += 1
            agreed += ok
            sid = r["sample_id"]
            conn.execute(update(sample_item).where(
                sample_item.c.sample_id == r["sample_id"], sample_item.c.event_id == r["event_id"]
            ).values(confirmed_target=ct or None, confirmed_type=cw or None, agreed=ok))
    if total == 0:
        return None
    rate = agreed / total
    conn.execute(delete(quality_check).where(quality_check.c.check_name == "spot_check_agreement",
                                             quality_check.c.team_id == f"sample:{sid}"))
    conn.execute(insert(quality_check).values(
        period_start=date.today().replace(day=1), team_id=f"sample:{sid}",
        check_name="spot_check_agreement", value=rate, threshold=0.8,
        status="ok" if rate >= 0.8 else "warn"))
    return rate, total
