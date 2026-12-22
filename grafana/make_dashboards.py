"""Generates the provisioned Grafana dashboards: Finance, Engineering (all teams) and one per team.
Run: python grafana/make_dashboards.py [mapping-repo dir]   (teams are read from <dir>/teams/*.yaml)"""
import json
from pathlib import Path

DS = {"type": "grafana-postgresql-datasource", "uid": "eip-pg"}
OUT = Path(__file__).parent / "dashboards"
_id = 0


def panel(title, sql, kind, x, y, w, h, fmt="time_series", stack=True, unit=None):
    global _id
    _id += 1
    p = {"id": _id, "title": title, "type": kind, "datasource": DS,
         "gridPos": {"x": x, "y": y, "w": w, "h": h},
         "targets": [{"refId": "A", "datasource": DS, "format": fmt, "rawQuery": True,
                      "editorMode": "code", "rawSql": sql}],
         "fieldConfig": {"defaults": {"unit": unit} if unit else {}, "overrides": []}, "options": {}}
    if kind in ("timeseries", "barchart") and stack:
        p["fieldConfig"]["defaults"].update({"custom": {"stacking": {"mode": "normal"}, "drawStyle": "bars",
                                                          "fillOpacity": 80}})
    if kind == "piechart":
        p["options"] = {"legend": {"displayMode": "table", "placement": "right"}}
    return p


def badge(x_team_filter=""):
    """Always-visible banner: how much of the classification comes from the pilot overlay, not from Jira."""
    sql = ("SELECT COALESCE(AVG(value), 0) AS \"Simulated classification\" FROM quality_check "
           f"WHERE check_name = 'simulated_share' AND period_start IS NOT NULL{x_team_filter}")
    p = panel("Share of PRs with simulated bucket / work type / estimate (pilot overlay, not Jira)", sql, "stat",
              0, 0, 24, 4, fmt="table", unit="percentunit")
    p["options"] = {"colorMode": "background", "graphMode": "none", "textMode": "value_and_name"}
    p["fieldConfig"]["defaults"].update({"thresholds": {"mode": "absolute", "steps": [
        {"color": "green", "value": None}, {"color": "orange", "value": 0.01}]}})
    return p


def dash(uid, title, panels, variables=None):
    for p in panels:
        p["gridPos"]["y"] += 4
    return {"uid": uid, "title": title, "schemaVersion": 39, "version": 1, "editable": True,
            "time": {"from": "now-6M", "to": "now"}, "tags": ["eip"], "panels": panels,
            "templating": {"list": variables or []}, "refresh": ""}


finance = dash("eip-finance", "Finance: engineering cost by bucket", [
    badge(),
    panel("Cost per bucket per month", "SELECT p.period_start AS time, b.name AS metric, SUM(p.cost) AS value "
          "FROM allocation_pl p JOIN bucket b ON b.id = p.bucket_id WHERE $__timeFilter(p.period_start) "
          "GROUP BY 1, 2 ORDER BY 1", "timeseries", 0, 0, 12, 9, unit="currencyEUR"),
    panel("New work vs. maintenance (cost)", "SELECT period_start AS time, work_type AS metric, SUM(cost) AS value "
          "FROM allocation_pl WHERE $__timeFilter(period_start) GROUP BY 1, 2 ORDER BY 1",
          "timeseries", 12, 0, 12, 9, unit="currencyEUR"),
    panel("Cost and hours per bucket (selected range)",
          "SELECT b.group_name AS \"Group\", b.name AS \"Bucket\", "
          "ROUND(SUM(CASE WHEN p.work_type = 'new' THEN p.cost ELSE 0 END)) AS \"New work cost\", "
          "ROUND(SUM(CASE WHEN p.work_type = 'maintenance' THEN p.cost ELSE 0 END)) AS \"Maintenance cost\", "
          "ROUND(SUM(CASE WHEN p.work_type = 'unknown' THEN p.cost ELSE 0 END)) AS \"Unclassified cost\", "
          "ROUND(SUM(p.cost)) AS \"Total cost\", ROUND(SUM(p.hours)) AS \"Work hours\" "
          "FROM allocation_pl p JOIN bucket b ON b.id = p.bucket_id WHERE $__timeFilter(p.period_start) "
          "GROUP BY 1, 2 ORDER BY 1, 2", "table", 0, 9, 16, 9, fmt="table"),
    panel("Confidence of the numbers (share of cost)",
          "SELECT confidence AS metric, SUM(cost) AS value FROM allocation "
          "WHERE $__timeFilter(period_start) GROUP BY 1", "piechart", 16, 9, 8, 9, fmt="table"),
    panel("Data quality: warnings per check",
          "SELECT check_name AS \"Check\", SUM(CASE WHEN status = 'warn' THEN 1 ELSE 0 END) AS \"Warnings\", "
          "COUNT(*) AS \"Evaluated\" FROM quality_check GROUP BY 1 ORDER BY 2 DESC",
          "table", 0, 18, 24, 7, fmt="table"),
])

team_var = {"name": "team", "label": "Team", "type": "query", "datasource": DS, "multi": True,
            "includeAll": True, "refresh": 1,
            "query": "SELECT name AS __text, id AS __value FROM team ORDER BY 1",
            "current": {"selected": True, "text": "All", "value": "$__all"}}


def team_panels(f, af):
    """Engineering panels for a team filter. f filters unaliased tables, af the aliased `a` (allocation)."""
    return [
        badge(f" AND {f}"),
        panel("Where the team's time goes (hours per bucket)",
              "SELECT a.period_start AS time, b.name AS metric, SUM(a.hours) AS value FROM allocation a "
              f"JOIN bucket b ON b.id = a.target WHERE {af} AND $__timeFilter(a.period_start) "
              "GROUP BY 1, 2 ORDER BY 1", "timeseries", 0, 0, 12, 9),
        panel("New work vs. maintenance (hours)",
              "SELECT period_start AS time, work_type AS metric, SUM(hours) AS value FROM allocation "
              f"WHERE {f} AND $__timeFilter(period_start) GROUP BY 1, 2 ORDER BY 1",
              "timeseries", 12, 0, 12, 9),
        panel("Median PR cycle time (hours)",
              "SELECT period_start AS time, percentile_cont(0.5) WITHIN GROUP (ORDER BY cycle_hours) AS \"Median cycle time\" "
              f"FROM work_event WHERE kind = 'pr' AND {f} AND $__timeFilter(period_start) "
              "GROUP BY 1 ORDER BY 1", "timeseries", 0, 9, 12, 8, stack=False, unit="h"),
        panel("Hygiene: mapping, Jira keys, estimates",
              "SELECT period_start AS time, check_name AS metric, AVG(value) AS value FROM quality_check "
              "WHERE check_name IN ('unmapped_share', 'unknown_type_share', 'pr_jira_key_coverage', 'issue_estimate_coverage') "
              f"AND period_start IS NOT NULL AND {f} AND $__timeFilter(period_start) "
              "GROUP BY 1, 2 ORDER BY 1", "timeseries", 12, 9, 12, 8, stack=False, unit="percentunit"),
        panel("Merged PRs per month (throughput)",
              "SELECT period_start AS time, COUNT(*) AS \"Merged PRs\" FROM work_event WHERE kind = 'pr' "
              f"AND {f} AND $__timeFilter(period_start) GROUP BY 1 ORDER BY 1",
              "timeseries", 0, 17, 12, 8, stack=False),
        panel("Work by bucket and type (selected range)",
              "SELECT b.name AS \"Bucket\", a.work_type AS \"Type\", ROUND(SUM(a.hours)) AS \"Hours\" FROM allocation a "
              f"JOIN bucket b ON b.id = a.target WHERE {af} AND $__timeFilter(a.period_start) "
              "GROUP BY 1, 2 ORDER BY 3 DESC", "table", 12, 17, 12, 8, fmt="table"),
    ]


# Global engineering dashboard: all teams side by side, with a team filter
global_panels = team_panels("team_id IN ($team)", "a.team_id IN ($team)")
global_panels.append(panel(
    "Team comparison (selected range)",
    "SELECT t.name AS \"Team\", COUNT(*) AS \"Merged PRs\", "
    "ROUND(CAST(percentile_cont(0.5) WITHIN GROUP (ORDER BY w.cycle_hours) AS numeric), 1) AS \"Median cycle (h)\" "
    "FROM work_event w JOIN team t ON t.id = w.team_id "
    "WHERE w.kind = 'pr' AND w.team_id IN ($team) AND $__timeFilter(w.period_start) GROUP BY 1 ORDER BY 2 DESC",
    "table", 0, 25, 24, 8, fmt="table"))
em = dash("eip-em", "Engineering: all teams", global_panels, [team_var])


def team_dashboard(tid, name):
    return dash(f"eip-team-{tid}", f"Team: {name}", team_panels(f"team_id = '{tid}'", f"a.team_id = '{tid}'"))


def load_teams():
    import sys
    import yaml
    base = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent.parent / "mapping-repo"
    teams_dir = base / "teams"
    out = []
    for f in sorted(teams_dir.glob("*.yaml")):
        d = yaml.safe_load(f.read_text()) or {}
        if d.get("id"):
            out.append((d["id"], d.get("name", d["id"])))
    return out


OUT.mkdir(exist_ok=True)
for old in OUT.glob("team-*.json"):
    old.unlink()
for name, d in (("finance", finance), ("engineering-manager", em)):
    (OUT / f"{name}.json").write_text(json.dumps(d, indent=2))
teams = load_teams()
for tid, name in teams:
    (OUT / f"team-{tid}.json").write_text(json.dumps(team_dashboard(tid, name), indent=2))
print(f"dashboards written: finance, engineering (all teams), {len(teams)} team dashboards")
