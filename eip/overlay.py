"""Pilot overlay: simulates what Jira will provide once it carries buckets and work types.

Jira has no bucket field and is not linked to GitHub yet. Items without a real classification get a
deterministic (seeded, stable per item) bucket / work type / estimate and are flagged `simulated`.
Real values are never overwritten. Replace this step with real Jira fields later; dashboards stay unchanged.
"""
import hashlib


def _u(seed, item_id, salt):
    h = hashlib.sha256(f"{seed}|{item_id}|{salt}".encode()).digest()
    return int.from_bytes(h[:8], "big") / 2**64


def _pick(split, u):
    acc = 0.0
    items = sorted(split.items())
    for bucket, share in items:
        acc += share
        if u < acc:
            return bucket
    return items[-1][0]


ESTIMATE_BY_BAND = {"S": 1.0, "M": 3.0, "L": 8.0}


def apply_overlay(events, cfg):
    o = cfg.settings.get("overlay") or {}
    for e in events:
        e["simulated"] = False
        e["work_type_source"] = "real" if e.get("work_type") not in (None, "unknown") else "none"
    if not o.get("enabled"):
        return events
    seed = o.get("seed", 0)
    prs = {}
    for e in events:
        if e["kind"] != "pr":
            continue
        prs[e["id"]] = e
        split = (cfg.repos.get(e["ref"]) or {}).get("split")
        if split and e.get("target_source") == "repo":
            e["target"], e["target_source"], e["simulated"] = _pick(split, _u(seed, e["id"], "bucket")), "simulated", True
        if e.get("work_type") == "unknown":
            maint = _u(seed, e["id"], "type") < o.get("maintenance_share", 0.4)
            e["work_type"], e["work_type_source"], e["simulated"] = ("maintenance" if maint else "new"), "simulated", True
        if e.get("estimate") is None and _u(seed, e["id"], "est") < o.get("estimate_sample", 0.25):
            e["estimate"], e["simulated"] = ESTIMATE_BY_BAND.get(e.get("size_band"), 3.0), True
    for e in events:
        if e["kind"] == "review" and e.get("parent_id") in prs:
            p = prs[e["parent_id"]]
            e["target"], e["target_source"] = p["target"], p["target_source"]
            e["work_type"], e["work_type_source"], e["simulated"] = p["work_type"], p["work_type_source"], p["simulated"]
    return events
