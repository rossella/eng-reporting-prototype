"""Jira collector: resolved issues per team (project owner), initiative resolved via parent links."""
from datetime import datetime

import requests

from . import http
from .github import parse_ts


class JiraClient:
    def __init__(self, base_url, email, token):
        self.base = base_url.rstrip("/")
        self.s = requests.Session()
        self.s.auth = (email, token)

    def search(self, jql, fields):
        body, token = {"jql": jql, "fields": fields, "maxResults": 100}, None
        while True:
            if token:
                body["nextPageToken"] = token
            data = http.request(self.s, "POST", f"{self.base}/rest/api/3/search/jql", json=body).json()
            yield from data.get("issues", [])
            token = data.get("nextPageToken")
            if not token:
                return


def jira_work_type(fields, settings):
    jf = settings["jira"]
    val = fields.get(jf["work_type_field"])
    name = (val.get("value") if isinstance(val, dict) else val) or ""
    if name.lower() in jf["work_type_values"]:
        return jf["work_type_values"][name.lower()]
    labels = [x.lower() for x in fields.get("labels") or []]
    if "maintenance" in labels or "ktlo" in labels:
        return "maintenance"
    if "new-work" in labels:
        return "new"
    if (fields.get("issuetype") or {}).get("name", "").lower() == "bug":
        return "maintenance"
    return "unknown"


def resolve_initiative(client, cfg, parent_key, cache):
    """Walk the parent chain until a key (or its project key) is in initiative_map."""
    key = parent_key
    for _ in range(5):
        if not key:
            return None
        for k in (key, key.rsplit("-", 1)[0]):
            if k in cfg.initiative_map:
                return cfg.initiative_map[k]
        if key not in cache:
            found = list(client.search(f"key = {key}", ["parent"]))
            cache[key] = ((found[0]["fields"].get("parent") or {}).get("key")) if found else None
        key = cache[key]
    return None


def normalize_estimate(raw, method, settings):
    """Team estimation method -> a number: points as is, T-shirt via settings.tshirt_points, manual = hours."""
    if raw in (None, ""):
        return None
    if method == "tshirt":
        raw = raw.get("value") if isinstance(raw, dict) else raw
        return float(settings["tshirt_points"].get(str(raw).strip().upper(), 0)) or None
    try:
        return float(raw) or None
    except (TypeError, ValueError):
        return None


def collect_jira(client, cfg, since, until, now=None):
    now, cache, events = now or datetime.utcnow(), {}, []
    jf = cfg.settings["jira"]
    fields = ["summary", "issuetype", "labels", "created", "resolutiondate", "parent",
              jf["estimate_field"], jf["work_type_field"]]
    for pkey, p in cfg.jira_projects.items():
        jql = (f'project = {pkey} AND statusCategory = Done AND resolutiondate >= "{since}" '
               f'AND resolutiondate < "{until}"')
        for issue in client.search(jql, fields):
            f = issue["fields"]
            if not f.get("resolutiondate"):
                continue
            done = parse_ts(f["resolutiondate"])
            est = normalize_estimate(f.get(jf["estimate_field"]), cfg.teams[p["team"]].estimation["method"], cfg.settings)
            tgt = resolve_initiative(client, cfg, (f.get("parent") or {}).get("key"), cache)
            events.append(dict(
                id=f"jira:{issue['key']}", source="jira", kind="issue", team_id=p["team"], ref=pkey,
                url=f"{getattr(client, 'base', '')}/browse/{issue['key']}",
                period_start=done.date().replace(day=1), occurred_at=done,
                weight=float(est) if est else 1.0, estimate=float(est) if est else None,
                cycle_hours=(done - parse_ts(f["created"])).total_seconds() / 3600,
                jira_key=issue["key"],
                issue_target=tgt or p.get("default_target"),
                issue_target_source="initiative" if tgt else ("project" if p.get("default_target") else None),
                type_hint=jira_work_type(f, cfg.settings), collected_at=now))
    return events
