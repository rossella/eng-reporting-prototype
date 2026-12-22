"""Configuration loading and validation (the Git-resident mapping repo)."""
import hashlib
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import yaml

DEFAULT_SETTINGS = {
    "hours_per_fte_month": 140,
    "min_team_size": 3,
    "jira_weight": 0.5,
    "review_weight": 0.25,
    "unmapped_threshold": 0.10,
    "jira_key_threshold": 0.90,
    "unknown_type_threshold": 0.20,
    "linking": {"scan": ["branch", "title", "body"], "key_pattern": r"\b([A-Z][A-Z0-9_]+-\d+)\b",
                "bucket_label_prefix": "bucket:"},
    "tshirt_points": {"XS": 1, "S": 2, "M": 3, "L": 5, "XL": 8},
    "overlay": {"enabled": False, "seed": 0, "maintenance_share": 0.4, "estimate_sample": 0.25},
    "jira": {
        "estimate_field": "customfield_10016",
        "work_type_field": "customfield_10200",
        "work_type_values": {"new work": "new", "maintenance": "maintenance"},
    },
}


@dataclass
class Team:
    id: str
    name: str
    fte: float
    monthly_cost: float
    currency: str = "EUR"
    cost_overrides: dict = field(default_factory=dict)
    estimation: dict = field(default_factory=lambda: {"method": "points"})
    tools: dict = field(default_factory=dict)  # tool -> {"handles": [...], "repos": [...]}; handles never persisted

    def cost_for(self, period: str) -> float:
        return float(self.cost_overrides.get(period, self.monthly_cost))


ESTIMATION_METHODS = {"points", "tshirt", "manual"}


@dataclass
class Bucket:
    id: str
    name: str
    group: str
    kind: str  # product | pool


@dataclass
class Config:
    settings: dict
    teams: dict
    buckets: dict
    repos: dict  # "org/name" -> {team, target}
    jira_projects: dict  # "KEY" -> {team, default_target}
    initiative_map: dict  # Jira key or project key -> bucket id
    pool_keys: dict  # pool bucket id -> {product bucket id: share}
    roster: dict  # team id -> [GitHub handles]; held in memory, never persisted
    load_errors: list = field(default_factory=list)


def _load(path: Path):
    with open(path) as f:
        return yaml.safe_load(f) or {}


def resolve_mapping_dir(spec=None, cache_dir=None):
    """MAPPING_REPO is a local path, or a git URL optionally followed by #ref (cloned into a cache)."""
    spec = spec or os.environ.get("MAPPING_REPO")
    if not spec:
        raise ValueError("MAPPING_REPO is not set: point it at the Git repo with the mapping and team composition")
    if os.path.isdir(spec):
        return Path(spec)
    url, _, ref = spec.partition("#")
    if not ("://" in url or url.startswith("git@")):
        raise ValueError(f"MAPPING_REPO {spec!r} is neither a directory nor a git URL")
    root = Path(cache_dir or os.environ.get("EIP_CACHE_DIR", Path.home() / ".cache" / "eip"))
    dest = root / ("mapping-" + hashlib.sha1(url.encode()).hexdigest()[:10])
    try:
        if (dest / ".git").exists():
            subprocess.run(["git", "-C", str(dest), "fetch", "--quiet", "origin"], check=True, capture_output=True)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "clone", "--quiet", url, str(dest)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(dest), "checkout", "--quiet", ref or "origin/HEAD"], check=True, capture_output=True)
        if not ref:
            subprocess.run(["git", "-C", str(dest), "reset", "--quiet", "--hard", "origin/HEAD"], check=True, capture_output=True)
    except FileNotFoundError:
        raise ValueError("git is not installed; clone the mapping repo and set MAPPING_REPO to its path") from None
    except subprocess.CalledProcessError as e:
        raise ValueError(f"cannot fetch mapping repo {url}: {e.stderr.decode(errors='replace').strip()}") from None
    return dest


def load_config(config_dir=None) -> Config:
    d = Path(config_dir) if config_dir else resolve_mapping_dir()
    s = _load(d / "settings.yaml") if (d / "settings.yaml").exists() else {}
    settings = {**DEFAULT_SETTINGS, **s}
    for k in ("jira", "overlay", "linking"):
        settings[k] = {**DEFAULT_SETTINGS[k], **(s.get(k) or {})}
    for required in ("buckets.yaml", "costs.yaml", "teams"):
        if not (d / required).exists():
            raise ValueError(f"mapping repo {d} has no {required}: expected buckets.yaml, costs.yaml and teams/*.yaml")
    buckets_doc = _load(d / "buckets.yaml")
    buckets = {b["id"]: Bucket(b["id"], b["name"], b["group"], b["kind"]) for b in buckets_doc.get("buckets", [])}
    costs_doc = _load(d / "costs.yaml")
    costs, default_currency = costs_doc.get("teams") or {}, costs_doc.get("currency", "EUR")
    teams, repos, jira_projects, roster, errors = {}, {}, {}, {}, []
    for path in sorted((d / "teams").glob("*.y*ml")):
        t = _load(path)
        tid = t.get("id")
        if tid != path.stem:
            errors.append(f"{path.name}: id {tid!r} must match the file name")
            continue
        tools = {}
        for entry in t.get("tools") or []:
            tools[entry["tool"].lower()] = {"handles": list(entry.get("handles") or []),
                                            "repos": list(entry.get("repos") or [])}
        cost = costs.get(tid)
        if cost is None or "monthly_cost" not in cost:
            errors.append(f"team {tid}: no monthly_cost in costs.yaml")
            cost = {"monthly_cost": 0}
        est = {"method": "points", **(t.get("estimation") or {})}
        teams[tid] = Team(tid, t["name"], float(t["fte"]), float(cost["monthly_cost"]),
                          cost.get("currency", default_currency),
                          {str(k): v for k, v in (cost.get("overrides") or {}).items()}, est, tools)
        if tools.get("github", {}).get("handles"):
            roster[tid] = tools["github"]["handles"]
        bm = t.get("bucket_mapping") or {}
        mode = bm.get("mode")
        overrides = bm.get("repos") or {}
        for repo in tools.get("github", {}).get("repos", []):
            entry = {"repo": repo, "team": tid, "mode": mode}
            if mode == "static":
                o = overrides.get(repo)
                entry["target"] = (o if isinstance(o, str) else (o or {}).get("target")) or bm.get("target")
                entry["split"] = (o or {}).get("split") if isinstance(o, dict) else bm.get("split")
            else:
                entry["target"] = bm.get("fallback") or "unmapped"
            repos[repo] = entry
        for key in bm.get("jira_projects") or []:
            jira_projects[key] = {"key": key, "team": tid,
                                  "default_target": bm.get("fallback") if mode == "jira_link" else bm.get("target")}
        if mode not in ("static", "jira_link"):
            errors.append(f"team {tid}: bucket_mapping.mode must be 'static' or 'jira_link', got {mode!r}")
        if est["method"] not in ESTIMATION_METHODS:
            errors.append(f"team {tid}: estimation.method must be one of {sorted(ESTIMATION_METHODS)}")
    cfg = Config(
        settings=settings, teams=teams, buckets=buckets, repos=repos, jira_projects=jira_projects,
        initiative_map=buckets_doc.get("initiative_map") or {},
        pool_keys=buckets_doc.get("pool_keys") or {}, roster=roster,
    )
    errors += [f"costs.yaml: unknown team {k}" for k in costs if k not in teams]
    cfg.load_errors = errors
    return cfg


def validate(cfg: Config) -> list:
    errs = list(cfg.load_errors)
    for r in cfg.repos.values():
        if r["team"] not in cfg.teams:
            errs.append(f"repo {r['repo']}: unknown team {r['team']}")
        if r["target"] not in cfg.buckets and not (r.get("mode") == "jira_link" and r["target"] == "unmapped"):
            errs.append(f"repo {r['repo']}: unknown target {r['target']}")
    for p in cfg.jira_projects.values():
        if p["team"] not in cfg.teams:
            errs.append(f"jira project {p['key']}: unknown team {p['team']}")
        if p.get("default_target") and p["default_target"] not in cfg.buckets:
            errs.append(f"jira project {p['key']}: unknown default_target {p['default_target']}")
    for k, b in cfg.initiative_map.items():
        if b not in cfg.buckets:
            errs.append(f"initiative_map {k}: unknown bucket {b}")
    for pool, keys in cfg.pool_keys.items():
        if cfg.buckets.get(pool) is None or cfg.buckets[pool].kind != "pool":
            errs.append(f"pool_keys {pool}: not a pool bucket")
        if abs(sum(keys.values()) - 1) > 1e-6:
            errs.append(f"pool_keys {pool}: shares must sum to 1")
        for b in keys:
            if b not in cfg.buckets or cfg.buckets[b].kind != "product":
                errs.append(f"pool_keys {pool}: {b} is not a product bucket")
    seen, owners = {}, {}
    for t, team in cfg.teams.items():
        for tool, entry in team.tools.items():
            for h in entry["handles"]:
                k = (tool, h.lower())
                if k in seen and seen[k] != t:
                    errs.append(f"{tool} handle {h}: listed in both {seen[k]} and {t}")
                seen[k] = t
            for repo in entry["repos"]:
                if tool == "github" and owners.setdefault(repo, t) != t:
                    errs.append(f"repo {repo}: owned by both {owners[repo]} and {t}")
    split_sum = {r["repo"]: sum(r["split"].values()) for r in cfg.repos.values() if r.get("split")}
    for repo, total in split_sum.items():
        if abs(total - 1) > 1e-6:
            errs.append(f"repo {repo}: split shares must sum to 1")
        for b in cfg.repos[repo]["split"]:
            if b not in cfg.buckets:
                errs.append(f"repo {repo}: split has unknown bucket {b}")
    return errs
