"""Translation layer: assign every event a bucket (target) and a work type (new | maintenance | unknown)."""


def classify(events, cfg):
    issues = {e["jira_key"]: e for e in events if e["kind"] == "issue"}
    prs = {e["id"]: e for e in events if e["kind"] == "pr"}

    def from_repo(e):
        m = cfg.repos.get(e["ref"])
        return (m["target"], "repo") if m else ("unmapped", "none")

    def pr_target(e):
        if e.get("label_target"):
            return e["label_target"], "label"
        m = cfg.repos.get(e["ref"])
        if m and m.get("mode") == "static":  # static rule: the repo alone decides
            return m["target"], "repo"
        issue = issues.get(e.get("jira_key"))
        if issue and issue.get("issue_target_source") == "initiative":
            return issue["issue_target"], "jira-link"
        tgt, src = from_repo(e)
        if tgt != "unmapped":
            return tgt, src
        if issue and issue.get("issue_target"):
            return issue["issue_target"], "jira-project"
        return "unmapped", "none"

    for e in events:
        if e["kind"] == "issue":
            e["target"] = e.get("issue_target") or "unmapped"
            e["target_source"] = {"initiative": "jira-initiative", "project": "jira-project"}.get(
                e.get("issue_target_source"), "none")
            e["work_type"] = e.get("type_hint") or "unknown"
        elif e["kind"] == "pr":
            e["target"], e["target_source"] = pr_target(e)
            issue = issues.get(e.get("jira_key"))
            jt = issue.get("type_hint") if issue else None
            e["work_type"] = jt if jt and jt != "unknown" else (e.get("type_hint") or "unknown")
    for e in events:
        if e["kind"] == "review":
            parent = prs.get(e["parent_id"])
            e["target"] = parent["target"] if parent else from_repo(e)[0]
            e["target_source"] = parent["target_source"] if parent else "repo"
            e["work_type"] = parent["work_type"] if parent else "unknown"
    return events
