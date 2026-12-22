"""Storage. Postgres in the compose stack, SQLite for local runs and tests."""
import os

from sqlalchemy import (Boolean, Column, Date, DateTime, Float, MetaData, String, Table,
                        create_engine, delete, insert)

metadata = MetaData()

team = Table("team", metadata,
             Column("id", String, primary_key=True), Column("name", String),
             Column("fte", Float), Column("currency", String))
bucket = Table("bucket", metadata,
               Column("id", String, primary_key=True), Column("name", String),
               Column("group_name", String), Column("kind", String))

# No person-level fields exist in any table, by design.
work_event = Table(
    "work_event", metadata,
    Column("id", String, primary_key=True),
    Column("source", String), Column("kind", String),  # kind: pr | review | issue
    Column("team_id", String), Column("ref", String), Column("url", String),
    Column("period_start", Date), Column("occurred_at", DateTime),
    Column("size_band", String), Column("weight", Float), Column("estimate", Float),
    Column("cycle_hours", Float), Column("jira_key", String), Column("parent_id", String),
    Column("issue_target", String), Column("issue_target_source", String),
    Column("type_hint", String), Column("label_target", String),
    Column("target", String), Column("target_source", String), Column("work_type", String),
    Column("work_type_source", String), Column("simulated", Boolean),  # simulated = set by the pilot overlay
    Column("collected_at", DateTime),
)

allocation = Table(
    "allocation", metadata,
    Column("period_start", Date), Column("team_id", String), Column("target", String),
    Column("work_type", String), Column("share", Float), Column("cost", Float),
    Column("hours", Float), Column("method", String), Column("confidence", String),
    Column("is_fallback", Boolean),
)

# Finance view: pools split to products by the quarterly key where one exists.
allocation_pl = Table(
    "allocation_pl", metadata,
    Column("period_start", Date), Column("bucket_id", String), Column("source_pool", String),
    Column("work_type", String), Column("cost", Float), Column("hours", Float),
)

quality_check = Table(
    "quality_check", metadata,
    Column("period_start", Date), Column("team_id", String), Column("check_name", String),
    Column("value", Float), Column("threshold", Float), Column("status", String),
)

sample_item = Table(
    "sample_item", metadata,
    Column("sample_id", String), Column("quarter", String), Column("event_id", String),
    Column("assigned_target", String), Column("assigned_type", String),
    Column("confirmed_target", String), Column("confirmed_type", String),
    Column("agreed", Boolean),
)


def get_engine(url=None):
    url = url or os.environ.get("EIP_DATABASE_URL", "sqlite:///data/eip.db")
    if url.startswith("sqlite:///") and ":memory:" not in url:
        os.makedirs(os.path.dirname(url[len("sqlite:///"):]) or ".", exist_ok=True)
    eng = create_engine(url)
    metadata.create_all(eng)
    return eng


def sync_dims(conn, cfg):
    conn.execute(delete(team))
    conn.execute(delete(bucket))
    for t in cfg.teams.values():
        conn.execute(insert(team).values(id=t.id, name=t.name, fte=t.fte, currency=t.currency))
    for b in cfg.buckets.values():
        conn.execute(insert(bucket).values(id=b.id, name=b.name, group_name=b.group, kind=b.kind))
    conn.execute(insert(bucket).values(id="unmapped", name="Unmapped", group_name="Unmapped", kind="none"))
    conn.execute(insert(bucket).values(id="unattributed", name="Unattributed", group_name="Unmapped", kind="none"))


def save_events(conn, events):
    ids = [e["id"] for e in events]
    for i in range(0, len(ids), 500):
        conn.execute(delete(work_event).where(work_event.c.id.in_(ids[i:i + 500])))
    if events:
        cols = {c.name for c in work_event.c}
        conn.execute(insert(work_event), [{k: e.get(k) for k in cols} for e in events])
