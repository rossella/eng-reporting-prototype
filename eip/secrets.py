"""Secrets are read from files whose path the operator sets. Values are never printed or put in .env."""
import os
import stat


class SecretError(Exception):
    pass


def read_secret_file(path, what="secret"):
    if not path:
        raise SecretError(f"{what}: no file path configured")
    try:
        st = os.stat(path)
    except OSError as e:
        raise SecretError(f"{what}: cannot read file {path}: {e.strerror}") from None
    if stat.S_ISCHR(st.st_mode):  # /dev/null mounted by compose when nothing is configured
        raise SecretError(f"{what}: not configured (set the file path in .env)")
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise SecretError(f"{what}: {path} is accessible by group/others; run chmod 600 {path}")
    with open(path) as f:
        value = f.read().strip()
    if not value:
        raise SecretError(f"{what}: {path} is empty")
    return value


def github_token(env=None):
    env = os.environ if env is None else env
    return read_secret_file(env.get("GITHUB_TOKEN_FILE"), "GitHub token")


def jira_credentials(env=None):
    """Returns (base_url, email, token) or None if Jira is not configured.
    File format: lines `email=...` and `token=...` (and optionally `base_url=...`)."""
    env = os.environ if env is None else env
    path = env.get("JIRA_CREDENTIALS_FILE")
    if not path:
        return None
    if not os.path.exists(path) or stat.S_ISCHR(os.stat(path).st_mode):
        return None
    raw = read_secret_file(path, "Jira credentials")
    kv = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line and not line.startswith("#"))
    base = env.get("JIRA_BASE_URL") or kv.get("base_url")
    if not (base and kv.get("email") and kv.get("token")):
        raise SecretError("Jira credentials: need JIRA_BASE_URL (or base_url=) plus email= and token= in the file")
    return base, kv["email"].strip(), kv["token"].strip()
