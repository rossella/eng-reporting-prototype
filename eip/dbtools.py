"""Inspect a database and copy ingested events from a local SQLite file into the configured database."""
import os
from pathlib import Path

from sqlalchemy import create_engine, delete, func, insert, inspect, select

from .db import get_engine, work_event


def sqlite_engine(path):
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"SQLite file not found: {path}")
    return create_engine(f"sqlite:///file:{p.resolve()}?mode=ro&uri=true")


def default_sqlite_file():
    for c in ("/data/eip.db", "data/eip.db"):
        if Path(c).is_file():
            return c
    return "data/eip.db"


def info(engine, label):
    lines = [f"database: {label}"]
    if "work_event" not in inspect(engine).get_table_names():
        return lines + ["  no work_event table (empty database)"]
    we = work_event.c
    with engine.connect() as c:
        total = c.execute(select(func.count()).select_from(work_event)).scalar()
        lines.append(f"  work events: {total}")
        if not total:
            return lines
        for src, kind, n, first, last in c.execute(
                select(we.source, we.kind, func.count(), func.min(we.occurred_at), func.max(we.occurred_at))
                .group_by(we.source, we.kind).order_by(we.source, we.kind)):
            lines.append(f"  {src}/{kind}: {n} ({str(first)[:10]} .. {str(last)[:10]})")
        refs = c.execute(select(we.ref).where(we.kind == "pr").group_by(we.ref).order_by(func.count().desc())).scalars().all()
        lines.append("  repos: " + ", ".join(r for r in refs if r) if refs else "  repos: none")
        teams = c.execute(select(we.team_id, func.count()).group_by(we.team_id).order_by(func.count().desc())).all()
        lines.append("  teams: " + ", ".join(f"{t} ({n})" for t, n in teams))
        demo = sum(1 for r in refs if (r or "").startswith("example-org/"))
        lines.append("  => looks like DEMO data (example-org/* repos)" if refs and demo == len(refs)
                     else "  => real data (repos are not example-org/*)" if refs else "  => no PRs stored")
    return lines


def migrate(src_engine, dst_engine=None, chunk=500):
    """Copy work_event rows (by id, replacing the same ids only). Derived tables are rebuilt by `translate`."""
    dst_engine = dst_engine or get_engine()
    src_cols = {c["name"] for c in inspect(src_engine).get_columns("work_event")}
    cols = [c for c in work_event.c if c.name in src_cols]
    copied = 0
    with src_engine.connect() as s, dst_engine.begin() as d:
        rows = s.execute(select(*cols)).mappings().all()
        for i in range(0, len(rows), chunk):
            batch = [dict(r) for r in rows[i:i + chunk]]
            d.execute(delete(work_event).where(work_event.c.id.in_([r["id"] for r in batch])))
            d.execute(insert(work_event), batch)
            copied += len(batch)
    return copied, sorted(c.name for c in work_event.c if c.name not in src_cols)


def target_label():
    url = os.environ.get("EIP_DATABASE_URL", "sqlite:///data/eip.db")
    return url.split("@")[-1] if "@" in url else url
