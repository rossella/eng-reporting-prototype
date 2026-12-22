import os
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import func, select

from eip import cli, http, secrets
from eip.config import load_config, resolve_mapping_dir, validate
from eip.db import get_engine, quality_check, work_event
from eip.fakes import FakeGitHub
from eip.overlay import apply_overlay

ROOT = Path(__file__).resolve().parent.parent
MAPPING = ROOT / "examples" / "mapping-repo"
SINCE, UNTIL = date(2026, 1, 1), date(2026, 4, 1)


def secret_file(tmp_path, text, mode=0o600):
    f = tmp_path / "s"
    f.write_text(text)
    f.chmod(mode)
    return str(f)


def test_secret_file_must_be_private_and_is_not_leaked(tmp_path):
    ok = secret_file(tmp_path, "ghp_supersecret\n")
    assert secrets.github_token({"GITHUB_TOKEN_FILE": ok}) == "ghp_supersecret"
    open_file = secret_file(tmp_path, "ghp_supersecret", 0o644)
    with pytest.raises(secrets.SecretError) as e:
        secrets.github_token({"GITHUB_TOKEN_FILE": open_file})
    assert "ghp_supersecret" not in str(e.value) and "chmod 600" in str(e.value)
    with pytest.raises(secrets.SecretError):
        secrets.github_token({})


def test_jira_credentials_optional_and_parsed(tmp_path):
    assert secrets.jira_credentials({}) is None
    f = secret_file(tmp_path, "email=a@b.c\ntoken=t0k\n")
    assert secrets.jira_credentials({"JIRA_CREDENTIALS_FILE": f, "JIRA_BASE_URL": "https://x.atlassian.net"}) == (
        "https://x.atlassian.net", "a@b.c", "t0k")
    with pytest.raises(secrets.SecretError):
        secrets.jira_credentials({"JIRA_CREDENTIALS_FILE": f})  # no base url


class Resp:
    def __init__(self, status, headers=None):
        self.status_code, self.headers = status, headers or {}


class Sess:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), 0

    def request(self, *a, **k):
        self.calls += 1
        return self.responses.pop(0)


def test_http_retries_and_honours_rate_limit():
    waits = []
    s = Sess(Resp(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1060"}), Resp(502), Resp(200))
    assert http.request(s, "GET", "u", sleep=waits.append, clock=lambda: 1000).status_code == 200
    assert waits == [61.0, 2 ** 1]  # reset wait, then backoff for the 5xx (attempt 1)
    with pytest.raises(http.HttpError) as e:
        http.request(Sess(Resp(404)), "GET", "u", sleep=waits.append)
    assert "404" in str(e.value)
    with pytest.raises(http.HttpError):
        http.request(Sess(*[Resp(500)] * 3), "GET", "u", retries=2, sleep=lambda s: None)


def test_mapping_repo_local_and_git_url(tmp_path, monkeypatch):
    monkeypatch.delenv("MAPPING_REPO", raising=False)
    assert resolve_mapping_dir(str(MAPPING)) == MAPPING
    with pytest.raises(ValueError):
        resolve_mapping_dir("nonsense")
    with pytest.raises(ValueError):
        resolve_mapping_dir(None)
    if not shutil.which("git"):
        pytest.skip("git not installed")
    src = tmp_path / "src"
    subprocess.run(["cp", "-r", str(MAPPING), str(src)], check=True)
    git = ["git", "-C", str(src), "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(src)], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "x"], check=True)
    d = resolve_mapping_dir(f"file://{src}#main", cache_dir=tmp_path / "cache")
    assert validate(load_config(d)) == []


def test_validation_catches_duplicate_member_and_bad_split():
    cfg = load_config(MAPPING)
    cfg.roster["cn-storage"].append("alice-cp")
    cfg.repos["example-org/fleet"]["split"] = {"rancher": 0.5}
    errs = validate(cfg)
    assert any("alice-cp" in e for e in errs) and any("split" in e for e in errs)


def test_overlay_is_deterministic_flagged_and_keeps_real_values():
    cfg = load_config(MAPPING)
    cfg.repos["example-org/fleet"]["split"] = {"rancher": 0.7, "cn-lts": 0.3}

    def make():
        pr = [dict(id=f"gh:{i}", kind="pr", ref="example-org/fleet", target="rancher", target_source="repo",
                   work_type="unknown" if i % 2 else "new", size_band="M") for i in range(200)]
        rv = [dict(id="r", kind="review", parent_id="gh:1", target="x", target_source="x", work_type="x")]
        return pr + rv

    a, b = apply_overlay(make(), cfg), apply_overlay(make(), cfg)
    assert a == b
    assert {e["target"] for e in a if e["kind"] == "pr"} == {"rancher", "cn-lts"}
    assert all(e["work_type"] == "new" and e["work_type_source"] == "real" for e in a if e["id"] in ("gh:0", "gh:2"))
    assert all(e["simulated"] for e in a if e["id"] == "gh:1")
    assert 0.6 < sum(e["target"] == "rancher" for e in a if e["kind"] == "pr") / 200 < 0.8
    assert a[-1]["target"] == a[1]["target"]  # review follows its PR
    cfg.settings["overlay"]["enabled"] = False
    off = apply_overlay(make(), cfg)
    assert not any(e["simulated"] for e in off) and all(e["target"] == "rancher" for e in off[:-1])


def test_ingest_is_resumable_per_repo_and_idempotent(tmp_path):
    cfg = load_config(MAPPING)
    eng = get_engine(f"sqlite:///{tmp_path}/t.db")

    class Flaky(FakeGitHub):
        def paginate(self, path, params=None):
            if "longhorn" in path:
                raise http.HttpError("GET longhorn: HTTP 404")
            return super().paginate(path, params)

    failures = cli.ingest(eng, cfg, Flaky(cfg, SINCE, UNTIL), None, SINCE, UNTIL)
    assert len(failures) == 1 and "longhorn" in failures[0]
    with eng.connect() as c:
        refs = {r[0] for r in c.execute(select(work_event.c.ref).distinct())}
        n = c.execute(select(func.count()).select_from(work_event)).scalar()
    assert refs == {"example-org/fleet", "example-org/charts"}
    cli.ingest(eng, cfg, Flaky(cfg, SINCE, UNTIL), None, SINCE, UNTIL)
    with eng.connect() as c:
        assert c.execute(select(func.count()).select_from(work_event)).scalar() == n


def test_translate_reports_simulated_share(tmp_path):
    cfg = load_config(MAPPING)
    eng = get_engine(f"sqlite:///{tmp_path}/t.db")
    cli.ingest(eng, cfg, FakeGitHub(cfg, SINCE, UNTIL), None, SINCE, UNTIL)
    cli.translate(eng, cfg)
    with eng.connect() as c:
        vals = [r[0] for r in c.execute(select(quality_check.c.value).where(quality_check.c.check_name == "simulated_share"))]
    assert vals and max(vals) > 0


def test_cli_requires_mapping_repo_and_token(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("MAPPING_REPO", raising=False)
    assert cli.main(["validate"]) == 2
    monkeypatch.setenv("MAPPING_REPO", str(MAPPING))
    monkeypatch.setenv("EIP_DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.delenv("GITHUB_TOKEN_FILE", raising=False)
    assert cli.main(["validate"]) == 0
    assert cli.main(["ingest", "--source", "github"]) == 2
    assert "GitHub token" in capsys.readouterr().out


def test_github_client_against_local_api(tmp_path):
    """The real HTTP client: pagination via Link header, a rate-limit retry, anonymization, token redaction."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from eip.github import GitHubClient, collect_github

    seen = {"limited": False, "auth": set()}

    def pr(n, author, merged="2026-02-10T10:00:00Z"):
        return {"number": n, "title": f"feat: change {n}", "state": "closed", "merged_at": merged,
                "created_at": "2026-02-09T10:00:00Z", "updated_at": merged, "html_url": f"https://x/{n}",
                "user": {"login": author}, "labels": [], "head": {"ref": f"ENGCS-{n}-branch"}}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, body, headers=None, code=200):
            self.send_response(code)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def do_GET(self):
            seen["auth"].add(self.headers.get("Authorization"))
            path = self.path.split("?")[0]
            base = f"http://127.0.0.1:{self.server.server_port}"
            if path == "/repos/example-org/longhorn/pulls":
                if "page=2" in self.path:
                    return self.send([pr(2, "frank-cs")])
                if not seen["limited"]:
                    seen["limited"] = True
                    return self.send({}, {"Retry-After": "0"}, 429)
                return self.send([pr(1, "erin-cs"), pr(3, "dependabot[bot]")],
                                 {"Link": f'<{base}/repos/example-org/longhorn/pulls?page=2>; rel="next"'})
            if path.endswith("/reviews"):
                return self.send([{"user": {"login": "gina-cs"}, "state": "APPROVED"}])
            if "/pulls/" in path:
                return self.send({"additions": 30, "deletions": 5})
            self.send({}, code=404)

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        cfg = load_config(MAPPING)
        cfg.repos = {"example-org/longhorn": cfg.repos["example-org/longhorn"]}
        events = collect_github(GitHubClient("TOKEN123", f"http://127.0.0.1:{srv.server_port}"), cfg, SINCE, UNTIL)
    finally:
        srv.shutdown()
    prs = [e for e in events if e["kind"] == "pr"]
    assert {e["id"] for e in prs} == {"gh:example-org/longhorn#1", "gh:example-org/longhorn#2"}  # bot skipped
    assert all(e["team_id"] == "cn-storage" and e["jira_key"] == f"ENGCS-{e['id'][-1]}" for e in prs)
    assert seen["limited"] and seen["auth"] == {"Bearer TOKEN123"}
    assert "TOKEN123" not in json.dumps(events, default=str)


def test_linking_keys_and_bucket_labels():
    from eip.classify import classify
    from eip.github import bucket_from_labels, find_jira_keys

    cfg = load_config(MAPPING)
    pr = {"head": {"ref": "fix-it"}, "title": "Fix crash", "body": "Relates to ENGCS-42"}
    assert find_jira_keys(pr, cfg.settings["linking"]) == ["ENGCS-42"]
    narrow = {**cfg.settings["linking"], "scan": ["branch", "title"]}
    assert find_jira_keys(pr, narrow) == []
    assert bucket_from_labels(["bug", "Bucket:Rancher"], cfg) == "rancher"
    assert bucket_from_labels(["bucket:nope"], cfg) is None
    ev = [dict(id="gh:x#1", kind="pr", ref="example-org/longhorn", jira_key=None, label_target="rancher")]
    assert classify(ev, cfg)[0]["target_source"] == "label"


def _team_repo(tmp_path, **override):
    import shutil
    d = tmp_path / "m"
    shutil.copytree(MAPPING, d)
    for name, text in override.items():
        (d / "teams" / f"{name}.yaml").write_text(text)
    return d


def test_team_files_modes_and_estimation(tmp_path):
    cfg = load_config(MAPPING)
    assert cfg.repos["example-org/longhorn"]["mode"] == "jira_link"
    assert cfg.jira_projects["ENGCS"]["team"] == "cn-storage"
    assert cfg.teams["cn-platform"].estimation["method"] == "points"
    assert validate(cfg) == []

    bad = _team_repo(tmp_path, **{
        "cn-storage": "id: other\nname: X\nfte: 1\nbucket_mapping: {mode: static, target: rancher}\n",
        "cn-platform": "id: cn-platform\nname: P\nfte: 1\nestimation: {method: hours}\n"
                       "tools: [{tool: github, handles: [alice-cp], repos: [example-org/fleet]}]\n"
                       "bucket_mapping: {mode: guess}\n",
        "extra": "id: extra\nname: E\nfte: 1\nbucket_mapping: {mode: static, target: rancher}\n"})
    errs = validate(load_config(bad))
    assert any("must match the file name" in e for e in errs)
    assert any("estimation.method" in e for e in errs)
    assert any("mode must be" in e for e in errs)
    assert any("alice-cp" in e for e in errs) and any("owned by both" in e for e in errs)
    assert any("no monthly_cost" in e for e in errs)


def test_static_rule_wins_over_jira_link_and_estimates_normalise():
    from eip.classify import classify
    from eip.jira import normalize_estimate

    cfg = load_config(MAPPING)
    cfg.repos["example-org/fleet"]["mode"] = "static"
    cfg.repos["example-org/fleet"]["target"] = "pool-build"
    ev = [dict(id="gh:a#1", kind="pr", ref="example-org/fleet", jira_key="ENGCP-1"),
          dict(id="jira:ENGCP-1", kind="issue", ref="ENGCP", jira_key="ENGCP-1", issue_target="rancher",
               issue_target_source="initiative")]
    assert classify(ev, cfg)[0]["target"] == "pool-build"
    s = cfg.settings
    assert normalize_estimate("m", "tshirt", s) == 3.0 and normalize_estimate("XXL", "tshirt", s) is None
    assert normalize_estimate(5, "points", s) == 5.0 and normalize_estimate("x", "manual", s) is None


def test_info_and_migrate_from_sqlite(tmp_path, capsys, monkeypatch):
    src = tmp_path / "old.db"
    monkeypatch.setenv("EIP_DATABASE_URL", f"sqlite:///{src}")
    assert cli.main(["demo"]) == 0
    capsys.readouterr()
    assert cli.main(["info", "--from-file", str(src)]) == 0
    out = capsys.readouterr().out
    assert "DEMO data" in out and "github/pr" in out

    dst = tmp_path / "new.db"
    monkeypatch.setenv("EIP_DATABASE_URL", f"sqlite:///{dst}")
    assert cli.main(["migrate", "--from-file", str(src)]) == 0
    assert cli.main(["migrate", "--from-file", str(src)]) == 0  # repeatable, no duplicates
    capsys.readouterr()
    cli.main(["info"])
    n_dst = int(capsys.readouterr().out.split("work events: ")[1].split()[0])
    with get_engine(f"sqlite:///{src}").connect() as c:
        assert n_dst == c.execute(select(func.count()).select_from(work_event)).scalar()
    assert cli.main(["migrate", "--from-file", str(tmp_path / "missing.db")]) == 2
