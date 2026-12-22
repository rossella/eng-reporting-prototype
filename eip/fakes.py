"""Synthetic GitHub/Jira clients that return API-shaped payloads, for demos and tests."""
import random
import re
from datetime import date, datetime, timedelta


def months_between(since, until):
    m, out = since.replace(day=1), []
    while m < until:
        out.append(m)
        m = date(m.year + m.month // 12, m.month % 12 + 1, 1)
    return out


class FakeGitHub:
    def __init__(self, cfg, since, until, per_month=14, seed=1):
        rnd, self.prs, self.reviews, self.detail = random.Random(seed), {}, {}, {}
        handles = cfg.roster
        n = 0
        for repo, m in cfg.repos.items():
            lst = []
            for month in months_between(since, until):
                for _ in range(per_month):
                    n += 1
                    merged = datetime.combine(month, datetime.min.time()) + timedelta(
                        days=rnd.randint(0, 26), hours=rnd.randint(8, 17))
                    created = merged - timedelta(hours=rnd.randint(2, 120))
                    kind = rnd.choice(["feat", "feat", "fix", "fix", "chore", "sec", "docs", None])
                    title = f"{kind}: change {n}" if kind else f"Change {n}"
                    key = f"ENG{m['team'][:2].upper()}-{rnd.randint(1, 60)}" if rnd.random() < 0.7 else None
                    team = m["team"] if rnd.random() < 0.8 else rnd.choice(list(cfg.teams))
                    team_handles = handles.get(team) or handles.get(m["team"]) or ["someone"]
                    author = rnd.choice(team_handles)
                    if key:
                        title = f"{key}: {title}"
                    pr = dict(number=n, title=title, html_url=f"https://github.com/{repo}/pull/{n}",
                              created_at=created.isoformat() + "Z", merged_at=merged.isoformat() + "Z",
                              updated_at=merged.isoformat() + "Z", user={"login": author},
                              head={"ref": f"{(key or 'topic').lower()}-branch"},
                              labels=[{"name": "bug"}] if kind == "fix" and rnd.random() < 0.3 else [])
                    lst.append(pr)
                    self.detail[(repo, n)] = dict(additions=int(rnd.lognormvariate(4, 1.3)),
                                                  deletions=int(rnd.lognormvariate(3, 1.2)))
                    revs = []
                    for t in rnd.sample(list(handles), k=min(2, len(handles))):
                        rv = rnd.choice(handles[t])
                        revs.append(dict(user={"login": rv}, state="APPROVED", body=""))
                    revs.append(dict(user={"login": "dependabot[bot]"}, state="COMMENTED", body="bump"))
                    self.reviews[(repo, n)] = revs
            lst.sort(key=lambda p: p["updated_at"], reverse=True)
            self.prs[repo] = lst

    def paginate(self, path, params=None):
        parts = path.strip("/").split("/")  # repos/org/name/pulls[/n/reviews]
        repo = f"{parts[1]}/{parts[2]}"
        if len(parts) == 4:
            yield from self.prs[repo]
        else:
            yield from self.reviews[(repo, int(parts[4]))]

    def get(self, path, params=None):
        parts = path.strip("/").split("/")
        return self.detail[(f"{parts[1]}/{parts[2]}", int(parts[4]))]


class FakeJira:
    base = "https://jira.example.com"

    def __init__(self, cfg, since, until, per_month=18, seed=2):
        rnd, self.issues = random.Random(seed), {}
        jf = cfg.settings["jira"]
        inits = list(cfg.initiative_map) or [None]
        n = 0
        for pkey, p in cfg.jira_projects.items():
            for month in months_between(since, until):
                for _ in range(per_month):
                    n += 1
                    done = datetime.combine(month, datetime.min.time()) + timedelta(
                        days=rnd.randint(0, 26), hours=rnd.randint(8, 17))
                    epic = f"{pkey}-E{rnd.randint(1, 5)}"
                    init = rnd.choice(inits)
                    if init and "-" not in init:
                        init = f"{init}-{rnd.randint(1, 9)}"
                    if epic not in self.issues:
                        self.issues[epic] = dict(key=epic, fields={"parent": {"key": init} if init and rnd.random() < 0.8 else None})
                    est = rnd.choice([None, 1, 2, 3, 5, 8])
                    wt = rnd.choice([{"value": "New work"}, {"value": "Maintenance"}, None])
                    self.issues[f"{pkey}-{n}"] = dict(key=f"{pkey}-{n}", fields={
                        "issuetype": {"name": rnd.choice(["Story", "Task", "Bug"])}, "labels": [],
                        "created": (done - timedelta(days=rnd.randint(1, 30))).isoformat() + "Z",
                        "resolutiondate": done.isoformat() + "Z", "parent": {"key": epic},
                        jf["estimate_field"]: est, jf["work_type_field"]: wt,
                        "project": pkey, "done": True})

    def search(self, jql, fields):
        if jql.startswith("key = "):
            k = jql.split("=", 1)[1].strip()
            if k in self.issues:
                yield self.issues[k]
            return
        pkey = jql.split()[2]
        lo, hi = re.findall(r'"(\d{4}-\d{2}-\d{2})"', jql)
        for i in self.issues.values():
            f = i["fields"]
            if f.get("project") == pkey and lo <= f["resolutiondate"][:10] < hi:
                yield i
