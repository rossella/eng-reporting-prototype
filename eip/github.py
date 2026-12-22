"""GitHub collector: merged PRs and substantive reviews, anonymized to team level."""
import math
import re
from datetime import datetime, timezone

import requests

from . import http
from .anonymize import Roster

PREFIX_TYPE = {"feat": "new", "feature": "new", "fix": "maintenance", "chore": "maintenance",
               "sec": "maintenance", "security": "maintenance"}
LABEL_TYPE = {"new-work": "new", "feature": "new", "enhancement": "new",
              "maintenance": "maintenance", "ktlo": "maintenance", "bug": "maintenance",
              "security": "maintenance"}


def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)


def size_weight(lines: int):
    """Logarithmic size band so huge generated diffs do not dominate."""
    w = min(10.0, math.log2(2 + max(lines, 0)))
    return ("S" if lines < 50 else "M" if lines < 500 else "L"), w


def find_jira_keys(pr, linking) -> list:
    fields = {"branch": pr["head"]["ref"], "title": pr["title"], "body": pr.get("body") or ""}
    rx = re.compile(linking["key_pattern"])
    return rx.findall(" ".join(fields[f] for f in linking["scan"] if f in fields))


def bucket_from_labels(labels, cfg):
    prefix = cfg.settings["linking"]["bucket_label_prefix"]
    if not prefix:
        return None
    for label in labels:
        if label.lower().startswith(prefix.lower()):
            b = label[len(prefix):].strip().lower()
            if b in cfg.buckets:
                return b
    return None


def type_hint(title: str, labels) -> str:
    for label in labels:
        if label.lower() in LABEL_TYPE:
            return LABEL_TYPE[label.lower()]
    m = re.match(r"\s*([a-z]+)(\([^)]*\))?!?:", title.lower())
    return PREFIX_TYPE.get(m.group(1), "unknown") if m else "unknown"


class GitHubClient:
    def __init__(self, token, base="https://api.github.com"):
        self.base = base.rstrip("/")
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})

    def get(self, path, params=None):
        return http.request(self.s, "GET", self.base + path, params=params).json()

    def paginate(self, path, params=None):
        url, params = self.base + path, dict(params or {}, per_page=100)
        while url:
            r = http.request(self.s, "GET", url, params=params)
            yield from r.json()
            url, params = r.links.get("next", {}).get("url"), None


def collect_github(client, cfg, since, until, now=None):
    """since inclusive, until exclusive (dates). Returns work events with no identities."""
    return [e for _, evs in iter_github(client, cfg, since, until, now) for e in evs]


def iter_github(client, cfg, since, until, now=None):
    """Yields (repo, events) one repo at a time so ingestion can save and resume per repo."""
    roster, now = Roster(cfg.roster), now or datetime.utcnow()
    for repo, m in cfg.repos.items():
        events = []
        for pr in client.paginate(f"/repos/{repo}/pulls",
                                  {"state": "closed", "sort": "updated", "direction": "desc"}):
            if pr.get("merged_at") is None:
                if parse_ts(pr["updated_at"]).date() < since:
                    break
                continue
            merged = parse_ts(pr["merged_at"])
            if merged.date() < since:
                if parse_ts(pr["updated_at"]).date() < since:
                    break
                continue
            if merged.date() >= until:
                continue
            login = (pr.get("user") or {}).get("login") or "ghost"
            if Roster.is_bot(login):
                continue
            detail = client.get(f"/repos/{repo}/pulls/{pr['number']}")
            lines = detail.get("additions", 0) + detail.get("deletions", 0)
            band, w = size_weight(lines)
            labels = [x["name"] for x in pr.get("labels", [])]
            keys = find_jira_keys(pr, cfg.settings["linking"])
            label_target = bucket_from_labels(labels, cfg)
            eid = f"gh:{repo}#{pr['number']}"
            events.append(dict(
                id=eid, source="github", kind="pr", ref=repo, url=pr["html_url"],
                team_id=roster.team_of(login) or m["team"],  # unknown author: repo owner
                period_start=merged.date().replace(day=1), occurred_at=merged,
                size_band=band, weight=w,
                cycle_hours=(merged - parse_ts(pr["created_at"])).total_seconds() / 3600,
                jira_key=keys[0] if keys else None,
                type_hint=type_hint(pr["title"], labels), label_target=label_target, collected_at=now))
            reviewer_teams = {}
            for rv in client.paginate(f"/repos/{repo}/pulls/{pr['number']}/reviews"):
                rl = (rv.get("user") or {}).get("login")
                substantive = rv.get("state") in ("APPROVED", "CHANGES_REQUESTED") or (rv.get("body") or "").strip()
                rt = roster.team_of(rl)
                if rl and rl != login and not Roster.is_bot(rl) and substantive and rt:
                    reviewer_teams[rt] = True
            for rt in reviewer_teams:
                events.append(dict(
                    id=f"ghr:{repo}#{pr['number']}:{rt}", source="github", kind="review", ref=repo,
                    url=pr["html_url"], team_id=rt, period_start=merged.date().replace(day=1),
                    occurred_at=merged, size_band=band, weight=w * cfg.settings["review_weight"],
                    jira_key=keys[0] if keys else None, parent_id=eid, collected_at=now))
        yield repo, events
