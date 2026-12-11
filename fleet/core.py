"""JOPS records, the secret store, and the unattended tool loop.

Secrets are encrypted with a bootstrap key the host injects. This module never
writes a .env file and never places secret values into a shell environment.
"""

from __future__ import annotations

import base64
import hashlib
import json
from contextlib import contextmanager
import os
import re
import shlex
import threading
import time
import sqlite3
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from cryptography.fernet import Fernet

STAGES = ("opened", "in_progress", "pull_request", "deployed", "closed")
CODER_ATTEMPTS = 3
PROTECTED_BRANCHES = frozenset({
    "main", "master", "develop", "development", "release", "releases",
})
GIT_WRITE = frozenset({
    "commit", "push", "merge", "rebase", "reset", "cherry-pick", "revert", "pull", "am",
})
SECRET_ENV_MARKERS = ("SECRET", "TOKEN", "PASSWORD", "KEY", "CREDENTIAL")


def _fernet(bootstrap_key: str) -> Fernet:
    digest = hashlib.sha256(bootstrap_key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def check_git_command(command: str, branch: str | None) -> str | None:
    """Return an error when a shell command would write a protected branch."""
    for segment in re.split(r"&&|\|\||;|\n", command):
        tokens = segment.split()
        if not tokens:
            continue
        if tokens[0] != "git" or len(tokens) < 2:
            continue
        sub = tokens[1]
        if sub in GIT_WRITE and branch in PROTECTED_BRANCHES:
            return f"Blocked: git {sub} while HEAD is on protected branch {branch}."
        if sub == "push":
            for token in tokens[2:]:
                dest = token.split(":")[-1]
                if dest in PROTECTED_BRANCHES:
                    return f"Blocked: git push targets protected branch {dest}."
        if sub == "checkout" and any(t in PROTECTED_BRANCHES for t in tokens[2:]):
            # Creating or switching is allowed. Commits on the protected branch are not.
            continue
    return None


def _check_written_file(target: Path) -> str | None:
    """Return an error if a written file is corrupt."""
    if target.suffix != ".py":
        return None
    import ast
    try:
        ast.parse(target.read_text())
    except SyntaxError as exc:
        return f"Blocked: the written file has a syntax error and was reverted. {exc}"
    return None


class MemoryGitHub:
    """Issue and pull-request stand-in used when no GitHub token is stored."""

    def __init__(self):
        self.issues = []
        self.comments = []
        self.pulls = []
        self.merges = []
        self.deleted = []
        self._n = 0

    def create_issue(self, repo: str, title: str, body: str) -> dict:
        self._n += 1
        issue = {"number": self._n, "repo": repo, "title": title, "body": body, "state": "open"}
        self.issues.append(issue)
        return issue

    def comment(self, repo: str, number: int, body: str) -> dict:
        row = {"repo": repo, "number": number, "body": body}
        self.comments.append(row)
        return row

    def close_issue(self, repo: str, number: int) -> dict:
        for issue in self.issues:
            if issue["repo"] == repo and issue["number"] == number:
                issue["state"] = "closed"
                return issue
        return {"number": number, "state": "closed"}

    def open_pull(self, repo: str, title: str, head: str, base: str, body: str) -> dict:
        for pull in self.pulls:
            if pull["repo"] == repo and pull["head"] == head:
                return pull
        self._n += 1
        pull = {"number": self._n, "repo": repo, "title": title, "head": head, "base": base, "body": body}
        self.pulls.append(pull)
        return pull

    def update_issue(self, repo: str, number: int, body: str) -> dict:
        for issue in self.issues:
            if issue["repo"] == repo and issue["number"] == number:
                issue["body"] = body
                return issue
        return {"number": number, "body": body}

    def merge_pull(self, repo: str, number: int) -> dict:
        self.merges.append({"repo": repo, "number": number})
        return {"merged": True, "sha": "abc123", "number": number}

    def delete_branch(self, repo: str, branch: str) -> dict:
        if not str(branch).startswith("jops/issue-"):
            return {"deleted": False, "error": "refused"}
        self.deleted.append({"repo": repo, "branch": branch})
        return {"deleted": True, "branch": branch}

    def list_issues(self, repo: str, state: str = "open") -> list:
        return [
            issue for issue in self.issues
            if issue["repo"] == repo and (state == "all" or issue.get("state") == state)
        ]


class LiveGitHub:
    def __init__(self, token: str):
        self.token = token

    def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        data = None if payload is None else json.dumps(payload).encode()
        req = urllib.request.Request(
            f"https://api.github.com{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "User-Agent": "JOPS",
            },
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode()
            return json.loads(raw) if raw else {}

    def create_issue(self, repo: str, title: str, body: str) -> dict:
        data = self._request("POST", f"/repos/{repo}/issues", {"title": title, "body": body})
        return {"number": data["number"], "repo": repo, "title": title, "body": body, "state": data.get("state", "open")}

    def comment(self, repo: str, number: int, body: str) -> dict:
        self._request("POST", f"/repos/{repo}/issues/{number}/comments", {"body": body})
        return {"repo": repo, "number": number, "body": body}

    def close_issue(self, repo: str, number: int) -> dict:
        self._request("PATCH", f"/repos/{repo}/issues/{number}", {"state": "closed"})
        return {"number": number, "state": "closed"}

    def open_pull(self, repo: str, title: str, head: str, base: str, body: str) -> dict:
        owner = repo.split("/", 1)[0]
        head_ref = urllib.parse.quote(f"{owner}:{head}", safe=":")
        try:
            existing = self._request("GET", f"/repos/{repo}/pulls?state=open&head={head_ref}")
        except urllib.error.HTTPError:
            existing = []
        if isinstance(existing, list):
            for row in existing:
                if (row.get("head") or {}).get("ref") == head:
                    return {
                        "number": row.get("number"),
                        "repo": repo,
                        "title": row.get("title") or title,
                        "head": head,
                        "base": base,
                        "html_url": row.get("html_url"),
                    }
        try:
            data = self._request("POST", f"/repos/{repo}/pulls", {
                "title": title, "head": head, "base": base, "body": body,
            })
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:500]
            return {"number": None, "error": f"GitHub refused the pull request (HTTP {exc.code}). {detail}"}
        return {"number": data.get("number"), "repo": repo, "title": title, "head": head, "base": base, "html_url": data.get("html_url")}

    def update_issue(self, repo: str, number: int, body: str) -> dict:
        data = self._request("PATCH", f"/repos/{repo}/issues/{number}", {"body": body})
        return {"number": data.get("number", number), "body": body}

    def merge_pull(self, repo: str, number: int) -> dict:
        try:
            data = self._request("PUT", f"/repos/{repo}/pulls/{number}/merge", {"merge_method": "squash"})
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:500]
            return {"merged": False, "sha": None, "number": number, "error": f"HTTP {exc.code}: {detail}"}
        return {"merged": bool(data.get("merged")), "sha": data.get("sha"), "number": number, "error": ""}

    def delete_branch(self, repo: str, branch: str) -> dict:
        """Remove a finished fix branch. Anything other than a jops issue branch is refused."""
        if not str(branch).startswith("jops/issue-"):
            return {"deleted": False, "error": "refused"}
        ref = urllib.parse.quote(branch, safe="")
        try:
            self._request("DELETE", f"/repos/{repo}/git/refs/heads/{ref}")
        except urllib.error.HTTPError as exc:
            if exc.code in {404, 422}:
                return {"deleted": True, "branch": branch}
            detail = exc.read().decode(errors="replace")[:300]
            return {"deleted": False, "error": f"HTTP {exc.code}: {detail}"}
        return {"deleted": True, "branch": branch}

    def issue_comments(self, repo: str, number: int) -> list:
        try:
            data = self._request("GET", f"/repos/{repo}/issues/{number}/comments?per_page=20")
        except urllib.error.HTTPError:
            return []
        if not isinstance(data, list):
            return []
        return [{"body": row.get("body") or ""} for row in data if isinstance(row, dict)]

    def pull_commits(self, repo: str, number: int) -> list:
        try:
            data = self._request("GET", f"/repos/{repo}/pulls/{number}/commits?per_page=10")
        except urllib.error.HTTPError:
            return []
        if not isinstance(data, list):
            return []
        return [((row.get("commit") or {}).get("message") or "").split("\n", 1)[0] for row in data if isinstance(row, dict)]

    def pull_files(self, repo: str, number: int) -> list:
        try:
            data = self._request("GET", f"/repos/{repo}/pulls/{number}/files?per_page=20")
        except urllib.error.HTTPError:
            return []
        if not isinstance(data, list):
            return []
        return [
            {"filename": row.get("filename") or "", "patch": (row.get("patch") or "")[:2000]}
            for row in data if isinstance(row, dict)
        ]

    def list_issues(self, repo: str, state: str = "open") -> list:
        if state not in {"open", "closed", "all"}:
            state = "open"
        data = self._request("GET", f"/repos/{repo}/issues?state={state}&per_page=30")
        if not isinstance(data, list):
            return []
        return [
            {"number": row.get("number"), "title": row.get("title"), "state": row.get("state")}
            for row in data
            if isinstance(row, dict) and "pull_request" not in row
        ]


class Fleet:
    def __init__(self, db_path: str | Path, bootstrap_key: str, github=None):
        if not bootstrap_key or not str(bootstrap_key).strip():
            raise RuntimeError("JOPS_BOOTSTRAP_KEY is required. This service does not write a .env file.")
        self.db_path = str(db_path)
        self.fernet = _fernet(bootstrap_key.strip())
        self._github_override = github
        self._memory_github = MemoryGitHub()
        self._model_lock = threading.Lock()
        self._init_db()

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS apps (
                  id TEXT PRIMARY KEY,
                  record TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS agents (
                  id TEXT PRIMARY KEY,
                  app_id TEXT NOT NULL,
                  record TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS skills (
                  name TEXT PRIMARY KEY,
                  instructions TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS secrets (
                  name TEXT PRIMARY KEY,
                  ciphertext TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS issues (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  app_id TEXT NOT NULL,
                  github_number INTEGER,
                  repo TEXT,
                  title TEXT NOT NULL,
                  body TEXT NOT NULL,
                  stage TEXT NOT NULL,
                  business_id TEXT,
                  user_id TEXT,
                  email TEXT,
                  workflow TEXT,
                  step TEXT,
                  work_item_id TEXT
                );
                CREATE TABLE IF NOT EXISTS emails (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  issue_id INTEGER NOT NULL,
                  to_addr TEXT,
                  stage TEXT NOT NULL,
                  body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS qa_runs (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  app_id TEXT NOT NULL,
                  issue_id INTEGER,
                  passed INTEGER NOT NULL,
                  output TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS deploys (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  app_id TEXT NOT NULL,
                  issue_id INTEGER,
                  target TEXT NOT NULL,
                  status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS credential_checks (
                  name TEXT PRIMARY KEY,
                  title TEXT NOT NULL,
                  status TEXT NOT NULL,
                  detail TEXT NOT NULL,
                  checked_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS console_messages (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  scope TEXT NOT NULL,
                  role TEXT NOT NULL,
                  body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS skill_files (
                  skill_name TEXT NOT NULL,
                  path TEXT NOT NULL,
                  content TEXT NOT NULL,
                  PRIMARY KEY (skill_name, path)
                );
                CREATE TABLE IF NOT EXISTS chat_sessions (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  agent_id TEXT NOT NULL,
                  title TEXT NOT NULL,
                  pinned INTEGER NOT NULL DEFAULT 0,
                  origin TEXT NOT NULL DEFAULT 'chat',
                  messages TEXT NOT NULL DEFAULT '[]',
                  is_running INTEGER NOT NULL DEFAULT 0,
                  app_id TEXT
                );
                CREATE TABLE IF NOT EXISTS session_artifacts (
                  session_id INTEGER NOT NULL,
                  filename TEXT NOT NULL,
                  content TEXT NOT NULL,
                  PRIMARY KEY (session_id, filename)
                );
                CREATE TABLE IF NOT EXISTS webhooks (
                  id TEXT PRIMARY KEY,
                  name TEXT NOT NULL,
                  agent_id TEXT NOT NULL,
                  enabled INTEGER NOT NULL,
                  instructions TEXT NOT NULL,
                  token_hash TEXT NOT NULL,
                  created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS webhook_deliveries (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  webhook_id TEXT NOT NULL,
                  received_at TEXT NOT NULL,
                  status TEXT NOT NULL,
                  body TEXT NOT NULL,
                  detail TEXT NOT NULL,
                  session_id INTEGER
                );
                CREATE TABLE IF NOT EXISTS slack_seen (
                  app_id TEXT NOT NULL,
                  channel TEXT NOT NULL,
                  ts TEXT NOT NULL,
                  verdict TEXT NOT NULL,
                  PRIMARY KEY (app_id, channel, ts)
                );
                CREATE TABLE IF NOT EXISTS llm_calls (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  ts REAL NOT NULL,
                  model TEXT NOT NULL,
                  agent_id TEXT,
                  tokens_in INTEGER,
                  tokens_out INTEGER
                );
                """
            )
            _ensure_session_columns(conn)
            _ensure_issue_columns(conn)

    def put_secret(self, name: str, value: str) -> None:
        if name.strip() in {".env", ".env.local"} or name.endswith(".env"):
            raise RuntimeError("Refusing to store a secret under a .env name.")
        token = self.fernet.encrypt(value.encode()).decode()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO secrets(name, ciphertext) VALUES(?, ?) ON CONFLICT(name) DO UPDATE SET ciphertext=excluded.ciphertext",
                (name, token),
            )

    def get_secret(self, name: str) -> str | None:
        with self._conn() as conn:
            row = conn.execute("SELECT ciphertext FROM secrets WHERE name=?", (name,)).fetchone()
        if not row:
            return None
        return self.fernet.decrypt(row["ciphertext"].encode()).decode()

    def delete_secret(self, name: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM secrets WHERE name=?", (name,))

    def secret_names(self) -> set[str]:
        with self._conn() as conn:
            return {r["name"] for r in conn.execute("SELECT name FROM secrets")}

    def scrub_env(self, base: dict | None = None) -> dict:
        """Environment for agent bash. Secret values and secret-looking variables are removed."""
        source = dict(os.environ if base is None else base)
        names = self.secret_names()
        values = {self.get_secret(name) for name in names}
        values.discard(None)
        cleaned = {}
        for key, value in source.items():
            upper = key.upper()
            # Git injects GIT_CONFIG_KEY_* for its own -c flags. Those are not app secrets.
            if upper.startswith(("GIT_", "SSH_")):
                cleaned[key] = value
                continue
            if key in names or any(marker in upper for marker in SECRET_ENV_MARKERS):
                continue
            if value in values:
                continue
            cleaned[key] = value
        cleaned["PATH"] = source.get("PATH", "/usr/bin:/bin")
        return cleaned

    def save_app(self, record: dict) -> dict:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO apps(id, record) VALUES(?, ?) ON CONFLICT(id) DO UPDATE SET record=excluded.record",
                (record["id"], json.dumps(record)),
            )
        return record

    def get_app(self, app_id: str) -> dict:
        with self._conn() as conn:
            row = conn.execute("SELECT record FROM apps WHERE id=?", (app_id,)).fetchone()
        if not row:
            raise KeyError(app_id)
        return json.loads(row["record"])

    def save_agent(self, record: dict) -> dict:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO agents(id, app_id, record) VALUES(?, ?, ?) ON CONFLICT(id) DO UPDATE SET record=excluded.record, app_id=excluded.app_id",
                (record["id"], record["app_id"], json.dumps(record)),
            )
        return record

    def get_agent(self, agent_id: str) -> dict:
        with self._conn() as conn:
            row = conn.execute("SELECT record FROM agents WHERE id=?", (agent_id,)).fetchone()
        if not row:
            raise KeyError(agent_id)
        return json.loads(row["record"])

    def delete_agent(self, agent_id: str) -> bool:
        with self._conn() as conn:
            conn.execute("DELETE FROM agents WHERE id=?", (agent_id,))
            return conn.total_changes > 0

    def save_skill(self, name: str, instructions: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO skills(name, instructions) VALUES(?, ?) ON CONFLICT(name) DO UPDATE SET instructions=excluded.instructions",
                (name, instructions),
            )

    def _github_for_app(self, app: dict):
        if self._github_override is not None:
            return self._github_override
        from fleet.vault import platform_secret
        token = self.get_secret(app.get("github_token_secret") or "") or platform_secret(self, "github_token")
        if token:
            return LiveGitHub(token)
        return self._memory_github

    def _catalog_step(self, app: dict, workflow: str, step: str) -> dict | None:
        for item in app.get("steps") or []:
            if item["workflow"] == workflow and item["step"] == step:
                return item
        return None

    def report_issue(self, app_id: str, title: str, body: str, *, business_id=None, user_id=None,
                     email=None, workflow=None, step=None, work_item_id=None) -> dict:
        app = self.get_app(app_id)
        repo = app.get("github_repo") or _repo_from_remote(app.get("git_remote", ""))
        gh = self._github_for_app(app)
        remote = gh.create_issue(repo, title, body)
        with self._conn() as conn:
            cur = conn.execute(
                """INSERT INTO issues(app_id, github_number, repo, title, body, stage, business_id, user_id, email, workflow, step, work_item_id)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (app_id, remote.get("number"), repo, title, body, "opened", business_id, user_id, email, workflow, step, work_item_id),
            )
            issue_id = cur.lastrowid
        issue = self.get_issue(issue_id)
        self._email_stage(issue, "opened")
        return issue

    def set_problem(self, issue_id: int, text: str) -> None:
        with self._conn() as conn:
            conn.execute("UPDATE issues SET problem=? WHERE id=?", ((text or "").strip(), issue_id))

    def set_resolution(self, issue_id: int, kind: str, text: str) -> None:
        body = f"{kind}\n{(text or '').strip()}".strip()
        with self._conn() as conn:
            conn.execute("UPDATE issues SET resolution=? WHERE id=?", (body, issue_id))

    def _remember_problem(self, issue_id: int) -> None:
        issue = self.get_issue(issue_id)
        if (issue.get("problem") or "").strip():
            return
        text = explain_problem(self, issue.get("body") or "")
        if text:
            self.set_problem(issue_id, text)

    def get_issue(self, issue_id: int) -> dict:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM issues WHERE id=?", (issue_id,)).fetchone()
        if not row:
            raise KeyError(issue_id)
        return dict(row)

    def list_issues(self, app_id: str, business_id: str, user_id: str) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM issues WHERE app_id=? AND business_id=? AND user_id=? ORDER BY id",
                (app_id, business_id, user_id),
            ).fetchall()
        return [dict(r) for r in rows]

    def comment_issue(self, issue_id: int, body: str, *, business_id=None, user_id=None) -> dict:
        issue = self.get_issue(issue_id)
        if business_id is not None and (issue["business_id"] != business_id or issue["user_id"] != user_id):
            raise PermissionError("That issue belongs to another customer.")
        app = self.get_app(issue["app_id"])
        if issue["github_number"]:
            self._github_for_app(app).comment(issue["repo"], issue["github_number"], body)
        return {"issue_id": issue_id, "body": body}

    def set_stage(self, issue_id: int, stage: str) -> dict:
        if stage not in STAGES:
            raise ValueError(f"Unknown stage {stage}")
        with self._conn() as conn:
            conn.execute("UPDATE issues SET stage=? WHERE id=?", (stage, issue_id))
        issue = self.get_issue(issue_id)
        self._email_stage(issue, stage)
        if stage == "closed" and issue["github_number"]:
            app = self.get_app(issue["app_id"])
            self._github_for_app(app).close_issue(issue["repo"], issue["github_number"])
        return issue

    def _email_stage(self, issue: dict, stage: str) -> None:
        words = {
            "opened": "We opened an issue and started on it.",
            "in_progress": "We are working on this now.",
            "pull_request": "A fix is up for review.",
            "deployed": "The fix has been released.",
            "closed": "This issue is closed.",
        }
        number = issue["github_number"] or issue["id"]
        body = f"Issue #{number}: {words[stage]}"
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO emails(issue_id, to_addr, stage, body) VALUES(?,?,?,?)",
                (issue["id"], issue.get("email"), stage, body),
            )
        resend = self.get_secret("resend_api_key")
        to_addr = issue.get("email")
        if resend and to_addr:
            payload = json.dumps({
                "from": "Rivet <noreply@myrivet.io>",
                "to": [to_addr],
                "subject": f"Issue #{number} is {stage.replace('_', ' ')}",
                "text": body,
            }).encode()
            req = urllib.request.Request(
                "https://api.resend.com/emails",
                data=payload,
                method="POST",
                headers={"Authorization": f"Bearer {resend}", "Content-Type": "application/json"},
            )
            try:
                urllib.request.urlopen(req, timeout=15).read()
            except urllib.error.URLError:
                pass

    def emails_for(self, issue_id: int) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM emails WHERE issue_id=? ORDER BY id", (issue_id,)).fetchall()
        return [dict(r) for r in rows]

    def ingest_log(self, line: dict) -> dict:
        app = self.get_app(line["app_id"])
        step = self._catalog_step(app, line.get("workflow", ""), line.get("step", ""))
        if line.get("outcome") != "failed" or step is None:
            return {"opened": False}
        title = f"{line['workflow']}: {line['step']} failed"
        body = step["failure"] + "\n\n" + json.dumps(line)
        issue = self.report_issue(
            line["app_id"], title, body,
            business_id=line.get("businessId"),
            user_id=line.get("userId"),
            email=line.get("email"),
            workflow=line.get("workflow"),
            step=line.get("step"),
            work_item_id=str(line.get("workItemId") or "") or None,
        )
        return {"opened": True, "issue": issue}

    def current_branch(self, cwd: str) -> str | None:
        try:
            out = subprocess.run(
                ["bash", "-lc", "git branch --show-current"],
                cwd=cwd, capture_output=True, text=True, timeout=10, env=self.scrub_env(),
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if out.returncode != 0:
            return None
        return out.stdout.strip() or None

    def shell_env(self) -> dict:
        """Scrubbed environment plus a deploy-key path. The key material is not an env value."""
        env = self.scrub_env()
        key = self.get_secret("deploy_key")
        if not key:
            return env
        path = Path(self.db_path).resolve().parent / "deploy_key"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(key if key.endswith("\n") else key + "\n")
        path.chmod(0o600)
        env["GIT_SSH_COMMAND"] = f"ssh -i {path} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"
        return env

    def bash(self, command: str, cwd: str) -> dict:
        branch = self.current_branch(cwd)
        blocked = check_git_command(command, branch)
        if blocked:
            return {"ok": False, "output": blocked}
        proc = subprocess.run(
            ["bash", "-lc", command],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=120,
            env=self.shell_env(),
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        return {"ok": proc.returncode == 0, "output": output, "code": proc.returncode}

    def file_editor(self, workspace: str, command: str, path: str, **kwargs) -> dict:
        root = Path(workspace).resolve()
        target = (root / path).resolve() if not Path(path).is_absolute() else Path(path).resolve()
        if root not in target.parents and target != root:
            raise PermissionError("Path is outside the workspace.")
        if command == "view":
            if target.is_dir():
                names = sorted(p.name for p in target.iterdir() if not p.name.startswith("."))
                return {"ok": True, "output": "\n".join(names)}
            text = target.read_text()
            start = kwargs.get("view_start")
            end = kwargs.get("view_end")
            if start or end:
                lines = text.splitlines()
                lo = max(int(start or 1), 1)
                hi = min(int(end or len(lines)), len(lines))
                return {"ok": True, "output": "\n".join(f"{n}|{lines[n - 1]}" for n in range(lo, hi + 1))}
            return {"ok": True, "output": text}
        if command == "create":
            if target.exists():
                raise FileExistsError(str(target))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(kwargs.get("file_text") or "")
            error = _check_written_file(target)
            if error:
                target.unlink()
                return {"ok": False, "output": error}
            return {"ok": True, "output": f"created {target}"}
        text = target.read_text()
        if command == "str_replace":
            old = kwargs["old_str"]
            if text.count(old) != 1:
                raise ValueError("old_str must match exactly once")
            target.write_text(text.replace(old, kwargs.get("new_str") or "", 1))
            error = _check_written_file(target)
            if error:
                target.write_text(text)
                return {"ok": False, "output": error}
            return {"ok": True, "output": "replaced"}
        if command == "insert":
            lines = text.splitlines(keepends=True)
            idx = int(kwargs["insert_line"])
            lines.insert(idx, kwargs.get("new_str") or "")
            target.write_text("".join(lines))
            error = _check_written_file(target)
            if error:
                target.write_text(text)
                return {"ok": False, "output": error}
            return {"ok": True, "output": "inserted"}
        raise ValueError(f"Unknown file_editor command {command}")

    def execute_tool(self, name: str, tool_input: dict, agent: dict) -> dict:
        """Run one tool call. Skill loads and skill_resource go first, then the registry."""
        from fleet.loop import dispatch
        return dispatch(self, name, tool_input, agent)

    def _github_tool(self, app: dict, tool_input: dict) -> dict:
        action = (tool_input.get("action") or "").strip()
        repo = app.get("github_repo") or _repo_from_remote(app.get("git_remote", ""))
        github = self._github_for_app(app)
        if action == "list":
            return {"ok": True, "issues": github.list_issues(repo, tool_input.get("state") or "open")}
        if action == "create":
            title = (tool_input.get("title") or "").strip()
            if not title:
                return {"ok": False, "output": "create needs a title."}
            issue = self.report_issue(app["id"], title, tool_input.get("body") or "")
            return {"ok": True, "issue": {"id": issue["id"], "number": issue.get("github_number"), "title": issue["title"]}}
        if action == "comment":
            body = tool_input.get("body") or ""
            if tool_input.get("issue_id"):
                self.comment_issue(int(tool_input["issue_id"]), body)
                return {"ok": True}
            number = tool_input.get("number")
            if number is None:
                return {"ok": False, "output": "comment needs issue_id or number."}
            github.comment(repo, int(number), body)
            return {"ok": True}
        if action == "close":
            if tool_input.get("issue_id"):
                self.set_stage(int(tool_input["issue_id"]), "closed")
                return {"ok": True}
            number = tool_input.get("number")
            if number is None:
                return {"ok": False, "output": "close needs issue_id or number."}
            github.close_issue(repo, int(number))
            return {"ok": True, "closed": int(number)}
        if action == "open_pr":
            if not tool_input.get("title") or not tool_input.get("head"):
                return {"ok": False, "output": "open_pr needs title and head."}
            try:
                pull = github.open_pull(
                    repo,
                    tool_input["title"],
                    tool_input["head"],
                    tool_input.get("base") or app.get("default_branch") or "main",
                    tool_input.get("body") or "",
                )
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode(errors="replace")[:500]
                return {"ok": False, "output": f"GitHub refused the pull request (HTTP {exc.code}). {detail}"}
            if pull.get("error") or not pull.get("number"):
                return {"ok": False, "output": pull.get("error") or "GitHub did not return a pull request."}
            return {"ok": True, "pull": pull}
        if action == "work":
            issue_id = tool_input.get("issue_id")
            if issue_id is None and tool_input.get("number") is not None:
                with self._conn() as conn:
                    row = conn.execute(
                        "SELECT id FROM issues WHERE app_id=? AND github_number=?",
                        (app["id"], int(tool_input["number"])),
                    ).fetchone()
                if not row:
                    return {"ok": False, "output": "No local issue with that GitHub number."}
                issue_id = row["id"]
            if issue_id is None:
                return {"ok": False, "output": "work needs issue_id or number."}
            return self.run_coder(int(issue_id))
        return {"ok": False, "output": "action must be list, create, comment, close, open_pr, or work."}

    def run_agent(self, agent_id: str, message: str, scripted_calls: list[dict] | None = None, app_id: str | None = None) -> dict:
        agent = self.get_agent(agent_id)
        if app_id:
            agent = dict(agent, app_id=app_id)
        calls = []
        if scripted_calls is not None:
            for call in scripted_calls:
                calls.append({
                    "name": call["name"],
                    "input": call.get("input") or {},
                    "result": self.execute_tool(call["name"], call.get("input") or {}, agent),
                })
            return {"message": message, "calls": calls}
        key = self.get_secret("ANTHROPIC_API_KEY") or self.get_secret("anthropic_api_key")
        if not key:
            return {"message": message, "calls": [], "error": "No model key stored. Pass scripted tool calls or store anthropic_api_key."}
        import uuid
        outcome = self.continue_transcript(
            agent,
            [{"id": str(uuid.uuid4()), "role": "user", "content": message}],
            key,
        )
        return {"message": outcome.get("message") or "", "calls": [], "error": outcome.get("error"), "messages": outcome["messages"]}

    def continue_transcript(self, agent: dict, transcript: list, api_key: str) -> dict:
        """Run QRT's tool loop on a stored transcript. The caller has already appended the new user message."""
        from fleet.loop import build_turn
        from fleet.turn import apply_model_turn, assistant_text, close_open_tools, messages_for_model
        from fleet.vault import redact, user_variables

        system, tools = build_turn(self, agent)
        secrets = list(user_variables(self).values())
        working = list(transcript)

        def execute(name, tool_input):
            return self.execute_tool(name, tool_input, agent)

        def scrub(text):
            return redact(text, secrets)

        max_rounds = 16
        for _ in range(max_rounds):
            try:
                data = self._anthropic(
                    system, tools, messages_for_model(working), api_key,
                    model=agent.get("model") or "claude-sonnet-5-5",
                    max_tokens=int(agent.get("max_tokens") or 2048),
                    agent_id=agent.get("id"),
                )
            except Exception as exc:
                note = f"The model call failed: {exc}"
                working = close_open_tools(working, note)
                return {"messages": working, "message": note, "error": str(exc)}
            working, again = apply_model_turn(working, data.get("content") or [], data.get("stop_reason"), execute, scrub)
            if not again:
                if working:
                    _scrub_text(working[-1], scrub)
                text = assistant_text(working[-1]) if working else ""
                return {"messages": working, "message": text}
        working = close_open_tools(working, f"Stopped after {max_rounds} tool rounds.")
        return {"messages": working, "message": f"Stopped after {max_rounds} tool rounds.", "error": "Max iterations reached"}

    def _check_llm_budget(self) -> str | None:
        """Return an error string if the LLM call budget is exceeded, else None."""
        now = time.time()
        hourly_limit = int(self.get_secret("LLM_HOURLY_LIMIT") or 100)
        daily_limit = int(self.get_secret("LLM_DAILY_LIMIT") or 1000)
        with self._conn() as conn:
            hour_count = conn.execute(
                "SELECT COUNT(*) FROM llm_calls WHERE ts > ?", (now - 3600,)
            ).fetchone()[0]
            day_count = conn.execute(
                "SELECT COUNT(*) FROM llm_calls WHERE ts > ?", (now - 86400,)
            ).fetchone()[0]
        if hour_count >= hourly_limit:
            return f"LLM budget exceeded: {hour_count} calls in the last hour (limit {hourly_limit}). Calls are paused until the window resets."
        if day_count >= daily_limit:
            return f"LLM budget exceeded: {day_count} calls in the last 24h (limit {daily_limit}). Calls are paused until the window resets."
        return None

    def _record_llm_call(self, model: str, agent_id: str | None, usage: dict | None) -> None:
        tokens_in = (usage or {}).get("input_tokens")
        tokens_out = (usage or {}).get("output_tokens")
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO llm_calls(ts, model, agent_id, tokens_in, tokens_out) VALUES(?,?,?,?,?)",
                (time.time(), model, agent_id, tokens_in, tokens_out),
            )

    def llm_usage(self) -> dict:
        """Current LLM usage stats for the console."""
        now = time.time()
        with self._conn() as conn:
            hour = conn.execute("SELECT COUNT(*), COALESCE(SUM(tokens_in),0), COALESCE(SUM(tokens_out),0) FROM llm_calls WHERE ts > ?", (now - 3600,)).fetchone()
            day = conn.execute("SELECT COUNT(*), COALESCE(SUM(tokens_in),0), COALESCE(SUM(tokens_out),0) FROM llm_calls WHERE ts > ?", (now - 86400,)).fetchone()
        return {
            "hourly": {"calls": hour[0], "tokens_in": hour[1], "tokens_out": hour[2], "limit": int(self.get_secret("LLM_HOURLY_LIMIT") or 100)},
            "daily": {"calls": day[0], "tokens_in": day[1], "tokens_out": day[2], "limit": int(self.get_secret("LLM_DAILY_LIMIT") or 1000)},
        }

    def _anthropic(self, system: str, tools: list, messages: list, api_key: str, model: str = "claude-sonnet-5-5", max_tokens: int = 2048, agent_id: str | None = None) -> dict:
        budget_error = self._check_llm_budget()
        if budget_error:
            raise RuntimeError(budget_error)
        # Sonnet 4.5 retired on the Claude API on 2026-11-30. A request for it is a 404.
        model = {
            "claude-sonnet-4-5": "claude-sonnet-5-5",
            "claude-sonnet-4-5-20250929": "claude-sonnet-5-5",
        }.get(model, model)
        body = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": messages,
            "output_config": {"effort": "medium"},
        }
        if tools:
            body["tools"] = tools
        data = json.dumps(body).encode()
        del body
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=data,
            method="POST",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2026-10-21",
                "Content-Type": "application/json",
            },
        )
        with self._model_lock, urllib.request.urlopen(req, timeout=120) as resp:
            result = json.loads(resp.read().decode())
        self._record_llm_call(model, agent_id, result.get("usage"))
        return result

    def run_qa(self, app_id: str, issue_id: int | None = None) -> dict:
        app = self.get_app(app_id)
        command = app.get("suite_command")
        directory = suite_directory(app)
        if not command:
            result = {"passed": False, "output": "No suite_command on this app."}
        elif not directory:
            result = {"passed": False, "output": "QA did not run. This product has no checkout on this machine."}
        else:
            from fleet.vault import redact, user_variables

            granted = user_variables(self)
            env = self.scrub_env()
            env.update(granted)
            proc = subprocess.run(
                ["bash", "-c", f"cd {shlex.quote(directory)} && {command}"],
                cwd=directory,
                capture_output=True,
                text=True,
                timeout=600,
                env=env,
            )
            output = redact((proc.stdout or "") + (proc.stderr or ""), list(granted.values()))
            result = {"passed": proc.returncode == 0, "output": output}
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO qa_runs(app_id, issue_id, passed, output) VALUES(?,?,?,?)",
                (app_id, issue_id, 1 if result["passed"] else 0, result["output"]),
            )
        return result

    def _note_coder_stopped(self, app_id: str, issue_id: int, output: str) -> None:
        """A passing suite with nothing to merge must not look like a resume forever."""
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO qa_runs(app_id, issue_id, passed, output) VALUES(?,?,?,?)",
                (app_id, issue_id, 0, output),
            )

    def latest_qa_passed(self, app_id: str, issue_id: int) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT passed FROM qa_runs WHERE app_id=? AND issue_id=? ORDER BY id DESC LIMIT 1",
                (app_id, issue_id),
            ).fetchone()
        return bool(row and row["passed"])

    def deploy(self, app_id: str, issue_id: int, commit_id: str | None = None) -> dict:
        if not self.latest_qa_passed(app_id, issue_id):
            return {"ok": False, "output": "Deploy blocked until QA passes for this issue."}
        from fleet.vault import platform_secret
        app = self.get_app(app_id)
        target = app.get("deploy_target") or "none"
        status = "recorded"
        if target == "netlify":
            token = platform_secret(self, "netlify_token")
            from fleet.credentials import netlify_site_keys
            keys = netlify_site_keys(app.get("deploy_site") or "")
            site = keys[0] if keys else ""
            if token and site:
                status = _post_json(
                    f"https://api.netlify.com/api/v1/sites/{urllib.parse.quote(site)}/builds",
                    {"Authorization": f"Bearer {token}"},
                )
        elif target == "render":
            token = platform_secret(self, "render_token")
            from fleet.credentials import render_service_id
            service = app.get("deploy_service") or render_service_id(self, app)
            if token and service:
                payload = {"clearCache": "do_not_clear"}
                if commit_id:
                    payload["commitId"] = commit_id
                status = _post_json(
                    f"https://api.render.com/v1/services/{service}/deploys",
                    {"Authorization": f"Bearer {token}"},
                    payload,
                )
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO deploys(app_id, issue_id, target, status) VALUES(?,?,?,?)",
                (app_id, issue_id, target, status),
            )
        return {"ok": True, "target": target, "status": status}

    def run_coder(self, issue_id: int, private_context: str | None = None) -> dict:
        """Work a GitHub issue with the same tools the model loop uses. Deploy only after QA passes."""
        issue = self.get_issue(issue_id)
        app = self.get_app(issue["app_id"])
        agent = self.get_agent(app["coder_agent"])
        self._remember_problem(issue_id)
        issue = self.get_issue(issue_id)
        self.set_stage(issue_id, "in_progress")
        self.comment_issue(issue_id, "Started on this issue.")
        workspace = app.get("checkout")
        branch = f"jops/issue-{issue['github_number'] or issue_id}"
        base = app.get("default_branch") or "main"
        if workspace:
            from fleet.vault import platform_secret
            cut = cut_issue_branch(workspace, branch, base, platform_secret(self, "github_token"))
            if not cut["ok"]:
                self.comment_issue(issue_id, "Could not cut a branch from the remote. No edit was started.\n\n" + cut["output"][-500:])
                return {"issue_id": issue_id, "deployed": False, "qa": {"passed": False, "output": cut["output"]}}
        prompt = _coder_prompt(issue, private_context)
        qa = {"passed": False, "output": "QA did not run."}
        edited = {}
        for attempt in range(CODER_ATTEMPTS):
            if app.get("coder_edits") and (self.get_secret("ANTHROPIC_API_KEY") or self.get_secret("anthropic_api_key")):
                try:
                    edited = self.run_agent(agent["id"], prompt, app_id=app["id"])
                except Exception as exc:
                    edited = {"error": str(exc)}
                if edited.get("error") and attempt + 1 == CODER_ATTEMPTS:
                    self.comment_issue(issue_id, "The coder stopped before it finished.\n\n" + str(edited["error"])[:1500])
            qa = self.run_qa(app["id"], issue_id)
            if not qa["passed"]:
                if _coder_can_retry(self, app, attempt):
                    self.comment_issue(issue_id, "QA failed. The coder gets another pass.")
                    prompt = _coder_retry_prompt(issue, "QA failed. Fix the branch and commit.\n\n" + (qa.get("output") or "")[-4000:])
                    continue
                self.comment_issue(issue_id, "QA failed. Deploy was not run.\n\n" + (qa.get("output") or "")[-2000:])
                return {"issue_id": issue_id, "deployed": False, "qa": qa}
            if workspace and app.get("coder_edits"):
                from fleet.vault import platform_secret
                commit_worktree(workspace, branch)
                ahead = branch_commit_count(workspace, branch, base)
                if not ahead["ok"] or ahead["count"] == 0:
                    if _coder_can_retry(self, app, attempt):
                        self.comment_issue(issue_id, "QA passed and there is no commit. The coder gets another pass.")
                        prompt = _coder_retry_prompt(issue, "QA passed. You have not committed a change. Make the change and commit it on this branch.")
                        continue
                    said = (edited.get("message") or "").strip()
                    if issue.get("step") == "preflight_failed":
                        note = (
                            "QA passed. The pre-flight failure is still open. "
                            "No code change was committed. Renew the credential named in the check, "
                            "or change the recovery code."
                        )
                        if said:
                            note += "\n\n" + said[:1500]
                        self._note_coder_stopped(app["id"], issue_id, note)
                        self.comment_issue(issue_id, note)
                        self.set_resolution(issue_id, "human", note)
                        return {"issue_id": issue_id, "deployed": False, "qa": qa}
                    note = (
                        "QA passed. The coder made no commit. "
                        "The current code already covers this issue, so it is closed."
                    )
                    if said:
                        note += "\n\n" + said[:1500]
                    self._note_coder_stopped(app["id"], issue_id, note)
                    self.comment_issue(issue_id, note)
                    self.set_resolution(issue_id, "closed", note)
                    drop_issue_branch(workspace, branch, base)
                    self.set_stage(issue_id, "closed")
                    return {"issue_id": issue_id, "deployed": False, "qa": qa, "closed": True}
                pushed = _git(Path(workspace), ["push", "-u", "origin", branch], platform_secret(self, "github_token"))
                if not pushed["ok"]:
                    note = "The branch did not push, so nothing was merged.\n\n" + pushed["output"][-500:]
                    self._note_coder_stopped(app["id"], issue_id, note)
                    self.comment_issue(issue_id, note)
                    return {"issue_id": issue_id, "deployed": False, "qa": qa}
            break
        pull = self.execute_tool("github_issue", {
            "action": "open_pr",
            "title": issue["title"],
            "head": branch,
            "base": base,
            "body": f"Fixes #{issue['github_number']}" if issue["github_number"] else issue["body"],
        }, agent)
        self.set_stage(issue_id, "pull_request")
        commit_id = None
        material = ""
        if app.get("coder_edits"):
            opened_pull = pull.get("pull") or {}
            number = opened_pull.get("number")
            if not pull.get("ok") or not number:
                self.comment_issue(issue_id, "The branch was not opened as a pull request, so nothing was deployed.")
                return {"issue_id": issue_id, "deployed": False, "qa": qa, "pull": pull}
            repo = app.get("github_repo") or _repo_from_remote(app.get("git_remote", ""))
            merged = {"merged": False, "error": "The pull request was not merged."}
            updated = False
            stale_tries = 0
            while stale_tries < 4:
                try:
                    merged = self._github_for_app(app).merge_pull(repo, int(number))
                except Exception as exc:
                    merged = {"merged": False, "error": str(exc)}
                if merged.get("merged"):
                    break
                if merge_is_stale(merged) and stale_tries < 3:
                    stale_tries += 1
                    time.sleep(3)
                    continue
                if updated or not workspace:
                    break
                updated = True
                self.comment_issue(issue_id, "The pull request conflicts with the default branch. Updating the branch and trying again.")
                brought = bring_base_into_branch(workspace, branch, base, platform_secret(self, "github_token"))
                if brought.get("conflicts"):
                    resolved = self._resolve_conflicts(agent, issue, workspace, brought)
                    if not resolved["ok"]:
                        note = "The pull request did not merge. The branch still conflicts with the default branch.\n\n" + resolved["output"][-1500:]
                        self._note_coder_stopped(app["id"], issue_id, note)
                        self.comment_issue(issue_id, note)
                        return {"issue_id": issue_id, "deployed": False, "qa": qa, "pull": pull}
                elif not brought["ok"]:
                    note = "The pull request did not merge, and the branch could not take the default branch.\n\n" + brought["output"][-1500:]
                    self._note_coder_stopped(app["id"], issue_id, note)
                    self.comment_issue(issue_id, note)
                    return {"issue_id": issue_id, "deployed": False, "qa": qa, "pull": pull}
                pushed = _git(Path(workspace), ["push", "origin", branch], platform_secret(self, "github_token"))
                if not pushed["ok"]:
                    note = "The updated branch did not push, so nothing was merged.\n\n" + pushed["output"][-500:]
                    self._note_coder_stopped(app["id"], issue_id, note)
                    self.comment_issue(issue_id, note)
                    return {"issue_id": issue_id, "deployed": False, "qa": qa, "pull": pull}
                qa = self.run_qa(app["id"], issue_id)
                if not qa["passed"]:
                    self.comment_issue(issue_id, "QA failed after updating the branch. Deploy was not run.\n\n" + (qa.get("output") or "")[-2000:])
                    return {"issue_id": issue_id, "deployed": False, "qa": qa, "pull": pull}
            if not merged.get("merged"):
                note = "The pull request did not merge, so nothing was deployed.\n\n" + str(merged.get("error") or "")[:1500]
                self._note_coder_stopped(app["id"], issue_id, note)
                self.comment_issue(issue_id, note)
                return {"issue_id": issue_id, "deployed": False, "qa": qa, "pull": pull}
            commit_id = merged.get("sha")
            if workspace:
                material = change_material(workspace, branch, base)
            removed = self._github_for_app(app).delete_branch(repo, branch)
            if not removed.get("deleted"):
                self.comment_issue(issue_id, "The merged branch was not deleted.\n\n" + str(removed.get("error") or "")[:500])
            if workspace:
                drop_issue_branch(workspace, branch, base)
        deployed = self.deploy(app["id"], issue_id, commit_id)
        if not deployed["ok"]:
            self.comment_issue(issue_id, deployed["output"])
            return {"issue_id": issue_id, "deployed": False, "qa": qa, "pull": pull}
        self.set_stage(issue_id, "deployed")
        opened = (pull.get("pull") or {})
        link = opened.get("html_url") or f"pull #{opened.get('number')}"
        resolution = explain_change(self, material)
        if resolution:
            self.set_resolution(issue_id, "changed", resolution)
        note = f"QA passed and the deploy finished. {link}"
        if resolution:
            note += "\n\n" + resolution
        self.comment_issue(issue_id, note)
        self.set_stage(issue_id, "closed")
        return {"issue_id": issue_id, "deployed": True, "qa": qa, "pull": pull}

    def _resolve_conflicts(self, agent: dict, issue: dict, workspace: str, brought: dict) -> dict:
        """Ask the coder to clear merge markers. Leave the checkout usable either way."""
        if not (self.get_secret("ANTHROPIC_API_KEY") or self.get_secret("anthropic_api_key")):
            _git(Path(workspace), ["merge", "--abort"])
            return {"ok": False, "output": brought.get("conflicts") or "conflict"}
        brief = conflict_brief(workspace, brought.get("conflicts") or "")
        try:
            self.run_agent(agent["id"], _coder_retry_prompt(
                issue,
                "The branch conflicts with the default branch. Resolve every conflict marker in these files. "
                "Keep both fixes when each one is still needed. Commit the resolution on this branch.\n\n" + brief,
            ), app_id=issue.get("app_id"))
        except Exception as exc:
            _git(Path(workspace), ["merge", "--abort"])
            return {"ok": False, "output": str(exc)}
        if conflicted_files(workspace):
            _git(Path(workspace), ["merge", "--abort"])
            return {"ok": False, "output": brought.get("conflicts") or "conflict markers remain"}
        return {"ok": True, "output": ""}


def resume_pytest_blocked(fleet: Fleet) -> list[dict]:
    """Run the coder again for issues that stopped because pytest was not installed."""
    pending = []
    with fleet._conn() as conn:
        rows = conn.execute(
            "SELECT id FROM issues WHERE stage IN ('in_progress', 'pull_request') ORDER BY id"
        ).fetchall()
        for row in rows:
            qa = conn.execute(
                "SELECT passed, output FROM qa_runs WHERE issue_id=? ORDER BY id DESC LIMIT 1",
                (row["id"],),
            ).fetchone()
            if not qa:
                continue
            output = qa["output"] or ""
            if not qa["passed"] and _qa_environment_blocked(output):
                pending.append(row["id"])
                continue
            if not qa["passed"] and "Base branch was modified" in output:
                prior = conn.execute("SELECT output FROM qa_runs WHERE issue_id=?", (row["id"],)).fetchall()
                stops = sum(1 for item in prior if "Base branch was modified" in (item["output"] or ""))
                if stops < 2:
                    pending.append(row["id"])
                continue
            if not qa["passed"] and "made no commit" in output:
                prior = conn.execute("SELECT output FROM qa_runs WHERE issue_id=?", (row["id"],)).fetchall()
                stops = sum(1 for item in prior if "made no commit" in (item["output"] or ""))
                if stops < 3:
                    pending.append(row["id"])
                continue
            if qa["passed"]:
                deployed = conn.execute("SELECT id FROM deploys WHERE issue_id=? LIMIT 1", (row["id"],)).fetchone()
                if not deployed:
                    pending.append(row["id"])
    results = []
    for issue_id in pending:
        print(f"[jops] resuming issue {issue_id} now that QA can run")
        try:
            fleet.comment_issue(issue_id, "QA can run now. Starting this issue again.")
            results.append(fleet.run_coder(issue_id))
        except Exception as exc:
            print(f"[jops] resume of issue {issue_id} failed: {exc}")
            try:
                fleet.comment_issue(issue_id, "The coder stopped.\n\n" + str(exc)[:1500])
            except Exception as comment_error:
                print(f"[jops] could not comment on issue {issue_id}: {comment_error}")
            results.append({"issue_id": issue_id, "deployed": False, "error": str(exc)})
    return results


def _coder_can_retry(fleet, app: dict, attempt: int) -> bool:
    if attempt + 1 >= CODER_ATTEMPTS:
        return False
    if not app.get("coder_edits"):
        return False
    return bool(fleet.get_secret("ANTHROPIC_API_KEY") or fleet.get_secret("anthropic_api_key"))


def _coder_prompt(issue: dict, private_context: str | None) -> str:
    private = ""
    if private_context:
        private = (
            "\n\nSlack thread for this run only. Do not copy it into a file, a commit, a comment, "
            "a pull request, or the issue.\n\n" + private_context[:8000]
        )
    return (
        "Fix this issue on the current branch. Read the logs before editing. "
        "Choose the change that makes the next run do the job: the prompt, a skill, or the code. "
        "Do not special-case one ticket or one sentence. "
        "Commit the change on this branch. Do not commit on the default branch.\n\n"
        f"{issue['title']}\n\n{issue.get('body') or ''}{private}"
    )


def _coder_retry_prompt(issue: dict, reason: str) -> str:
    return (
        f"{reason}\n\n"
        "This is another pass on the same branch. Commit the change. Do not commit on the default branch.\n\n"
        f"{issue['title']}\n\n{issue.get('body') or ''}"
    )


def suite_directory(app: dict) -> str:
    """Where the suite runs. A catalog dot does not mean the JOPS process directory."""
    raw = app.get("suite_cwd") or ""
    checkout = app.get("checkout") or ""
    if raw not in ("", ".") and Path(raw).is_dir():
        return str(Path(raw).resolve())
    if checkout and Path(checkout).is_dir():
        return str(Path(checkout).resolve())
    return ""


def _qa_environment_blocked(output: str) -> bool:
    return "No module named pytest" in output or "file or directory not found" in output


def _keep_checkout(fleet: Fleet, catalog: dict) -> None:
    """Seeding the catalog must not forget the clone QA and the coder edit."""
    try:
        current = fleet.get_app(catalog["id"])
    except KeyError:
        return
    checkout = current.get("checkout") or ""
    if not checkout or not Path(checkout).is_dir():
        return
    catalog["checkout"] = checkout
    suite = current.get("suite_cwd") or ""
    if suite not in ("", ".") and Path(suite).is_dir():
        catalog["suite_cwd"] = suite
    else:
        catalog["suite_cwd"] = checkout


def _scrub_text(message: dict, scrub) -> None:
    content = message.get("content")
    if isinstance(content, str):
        message["content"] = scrub(content)
    elif isinstance(content, list):
        for block in content:
            if block.get("type") == "text":
                block["text"] = scrub(block.get("text") or "")


def _ensure_issue_columns(conn) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(issues)")}
    if "resolution" not in existing:
        conn.execute("ALTER TABLE issues ADD COLUMN resolution TEXT")
    if "problem" not in existing:
        conn.execute("ALTER TABLE issues ADD COLUMN problem TEXT")


def _ensure_session_columns(conn) -> None:
    """Older databases were created before sessions stored a transcript."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(chat_sessions)")}
    statements = {
        "pinned": "ALTER TABLE chat_sessions ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0",
        "origin": "ALTER TABLE chat_sessions ADD COLUMN origin TEXT NOT NULL DEFAULT 'chat'",
        "messages": "ALTER TABLE chat_sessions ADD COLUMN messages TEXT NOT NULL DEFAULT '[]'",
        "is_running": "ALTER TABLE chat_sessions ADD COLUMN is_running INTEGER NOT NULL DEFAULT 0",
        "app_id": "ALTER TABLE chat_sessions ADD COLUMN app_id TEXT",
    }
    for name, statement in statements.items():
        if name not in existing:
            conn.execute(statement)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS session_artifacts (
             session_id INTEGER NOT NULL,
             filename TEXT NOT NULL,
             content TEXT NOT NULL,
             PRIMARY KEY (session_id, filename)
           )"""
    )


def _repo_from_remote(remote: str) -> str:
    remote = remote.removesuffix(".git")
    if remote.startswith("git@github.com:"):
        return remote.split(":", 1)[1]
    marker = "github.com/"
    if marker in remote:
        return remote.split(marker, 1)[1]
    return remote


def _post_json(url: str, headers: dict, payload: dict | None = None) -> str:
    data = json.dumps(payload or {}).encode()
    req = urllib.request.Request(url, data=data, method="POST", headers={**headers, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return f"{resp.status}"
    except urllib.error.HTTPError as exc:
        return f"http {exc.code}"
    except urllib.error.URLError as exc:
        return f"error {exc.reason}"


def seed_app(fleet: Fleet, app_dir: Path, agents_dir: Path, skills_dir: Path, checkout: str | None = None) -> dict:
    """Register one product from its folder: apps/<product>/app.json plus apps/<product>/skills/.

    Each role the product turns on is read from agents/<role>.md and stored as one
    agent record for this product. The role file is the only place its prompt and
    settings are written.
    """
    from fleet.agent_md import build_agent, load_role, role_agent_id

    app_dir = Path(app_dir)
    catalog = json.loads((app_dir / "app.json").read_text())
    catalog["id"] = catalog.get("id") or catalog["app_id"]
    roles = catalog.pop("agents", None) or {}
    loaded = {role: load_role(agents_dir, role) for role in roles}
    catalog["roles"] = list(roles)
    for key in ("coder_agent", "qa_agent"):
        role = catalog.get(key)
        if role in loaded:
            catalog[key] = role_agent_id(catalog["id"], role, bool(loaded[role][0].get("shared")))
    catalog["github_repo"] = _repo_from_remote(catalog["git_remote"])
    if checkout:
        catalog["checkout"] = checkout
        catalog["suite_cwd"] = checkout
    else:
        _keep_checkout(fleet, catalog)
    fleet.save_app(catalog)
    for folder in sorted(Path(skills_dir).iterdir()) if Path(skills_dir).is_dir() else []:
        _save_skill_folder(fleet, Path(skills_dir), folder.name)
    own_skills = app_dir / "skills"
    for folder in sorted(own_skills.iterdir()) if own_skills.is_dir() else []:
        _save_skill_folder(fleet, own_skills, folder.name)
    for role, (fields, body) in loaded.items():
        agent_rec = build_agent(catalog, role, fields, body, roles[role])
        if fields.get("shared"):
            existing = None
            try:
                existing = fleet.get_agent(agent_rec["id"])
            except KeyError:
                pass
            if existing:
                from fleet.agent_md import _merge
                agent_rec["skills"] = _merge(existing.get("skills"), agent_rec["skills"])
                agent_rec["tools"] = _merge(existing.get("tools"), agent_rec["tools"])
        fleet.save_agent(agent_rec)
    return catalog


def seed_apps(fleet: Fleet, root: Path) -> list[str]:
    """Register every product folder under apps/. Remove stale agent records afterwards."""
    seeded = []
    seeded_agent_ids: set[str] = set()
    for app_json in sorted((Path(root) / "apps").glob("*/app.json")):
        catalog = seed_app(fleet, app_json.parent, Path(root) / "agents", Path(root) / "skills")
        seeded.append(catalog["id"])
        from fleet.agent_md import role_agent_id, load_role
        agents_dir = Path(root) / "agents"
        for role in catalog.get("roles") or []:
            fields, _ = load_role(agents_dir, role)
            seeded_agent_ids.add(role_agent_id(catalog["id"], role, bool(fields.get("shared"))))
    with fleet._conn() as conn:
        rows = conn.execute("SELECT id, app_id FROM agents").fetchall()
    for row in rows:
        if row["app_id"] in seeded and row["id"] not in seeded_agent_ids:
            fleet.delete_agent(row["id"])
    return seeded


def seed_rivet(fleet: Fleet, catalog_path: Path, skills_dir: Path, checkout: str | None = None) -> None:
    """Kept for callers that name one product. The product folder is the catalog's folder."""
    seed_app(fleet, Path(catalog_path).parent, Path(skills_dir).parent / "agents", skills_dir, checkout)


def seed_jarvis(fleet: Fleet, catalog_path: Path, skills_dir: Path) -> None:
    seed_app(fleet, Path(catalog_path).parent, Path(skills_dir).parent / "agents", skills_dir)


def _save_skill_folder(fleet: Fleet, skills_dir: Path, name: str) -> None:
    folder = skills_dir / name
    path = folder / "SKILL.md"
    if path.exists():
        fleet.save_skill(name, path.read_text())
        _seed_skill_files(fleet, folder, name)


def _git(cwd: Path, args: list[str], token: str | None = None, timeout: int = 120) -> dict:
    """Run git without writing a token into the remote URL or the shell environment."""
    command = ["git"]
    if token:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        command += ["-c", f"http.extraheader=AUTHORIZATION: basic {basic}"]
    command += args
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        proc = subprocess.run(
            command, cwd=cwd, capture_output=True, text=True, timeout=timeout,
            env=env, stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": "git timed out"}
    output = (proc.stdout or "") + (proc.stderr or "")
    if token and token in output:
        output = output.replace(token, "[redacted]")
    return {"ok": proc.returncode == 0, "output": output}


def sync_production_checkout(fleet: Fleet, app_id: str, checkouts: Path) -> dict:
    """Clone the app remote into a JOPS-owned directory and match origin/<default branch>.

    A developer working tree is not the code customers are running. When this
    clone is on the default branch it is reset to the remote tip. An issue
    branch already cut from that tip is left in place.
    """
    app = fleet.get_app(app_id)
    remote = app.get("git_remote")
    branch = app.get("default_branch") or "main"
    if not remote:
        return {"aligned": False, "reason": "no git remote"}
    checkouts.mkdir(parents=True, exist_ok=True)
    dest = checkouts / app_id
    from fleet.vault import platform_secret
    token = platform_secret(fleet, "github_token")
    if not (dest / ".git").exists():
        if dest.exists():
            return {"aligned": False, "reason": "checkout path exists and is not a git repo"}
        cloned = _git(checkouts, ["clone", "--branch", branch, remote, app_id], token, timeout=180)
        if not cloned["ok"]:
            _drop_foreign_checkout(fleet, app, dest)
            return {"aligned": False, "reason": cloned["output"][-400:]}
    fetched = _git(dest, ["fetch", "origin", branch], token)
    if not fetched["ok"]:
        _drop_foreign_checkout(fleet, app, dest)
        return {"aligned": False, "reason": fetched["output"][-400:], "path": str(dest.resolve())}
    head = _git(dest, ["rev-parse", "--abbrev-ref", "HEAD"])
    current = head["output"].strip()
    if current in {branch, "HEAD"}:
        reset = _git(dest, ["reset", "--hard", f"origin/{branch}"])
        if not reset["ok"]:
            return {"aligned": False, "reason": reset["output"][-400:], "path": str(dest.resolve())}
    commit = _git(dest, ["rev-parse", "HEAD"])
    checkout = str(dest.resolve())
    app["checkout"] = checkout
    app["suite_cwd"] = checkout
    fleet.save_app(app)
    return {"aligned": True, "path": checkout, "branch": branch, "commit": commit["output"].strip()}


def change_material(workspace: str, branch: str, base: str) -> str:
    """Commit subjects and the diff, captured before the fix branch is deleted."""
    cwd = Path(workspace)
    log = _git(cwd, ["log", "--format=%s", f"origin/{base}..{branch}"])
    diff = _git(cwd, ["diff", "--unified=3", f"origin/{base}...{branch}"])
    subjects = [line.strip() for line in (log.get("output") or "").splitlines() if line.strip()]
    lines = [f"commit: {subject}" for subject in subjects]
    patch = (diff.get("output") or "").strip()
    if patch:
        lines.append(patch[:6000])
    return "\n".join(lines).strip()


def explain_problem(fleet: Fleet, body: str) -> str:
    """Plain sentences for what failed. The stored report stays available behind them."""
    source = (body or "").strip()
    if not source:
        return ""
    explained = _model_sentences(
        fleet,
        "Explain what went wrong for the person who owns the product. "
        "Write two or three plain sentences. Name the job or check and what failed. "
        "Do not quote JSON. Do not describe a code change.",
        source,
    )
    return explained or _plain_problem(source)


def _plain_problem(body: str) -> str:
    error = _report_error(body)
    if error:
        return error
    prose = body.split("{", 1)[0].strip()
    return prose[:600]


def _report_error(body: str) -> str:
    start = body.find("{")
    if start < 0:
        return ""
    try:
        payload = json.loads(body[start:])
    except json.JSONDecodeError:
        return ""
    if not isinstance(payload, dict):
        return ""
    return str(payload.get("error") or "").strip()[:600]


def explain_change(fleet: Fleet, material: str) -> str:
    """Plain sentences for the incident card. A missing model key still names the commits and files."""
    text = (material or "").strip()
    if not text:
        return ""
    explained = _model_sentences(
        fleet,
        "Explain a merged code change for the person who owns the product. "
        "Write two or three plain sentences. Say what behavior changed and name the files. "
        "If a person still has to set a credential or take a step outside the code, say that step first. "
        "Do not quote the diff. Do not mention commit hashes.",
        text,
    )
    return explained or _plain_change(text)


def _model_sentences(fleet: Fleet, system: str, material: str) -> str:
    key = fleet.get_secret("ANTHROPIC_API_KEY") or fleet.get_secret("anthropic_api_key")
    if not key:
        return ""
    try:
        data = fleet._anthropic(
            system, [], [{"role": "user", "content": material[:8000]}], key,
            model="claude-haiku-5-5", max_tokens=400,
        )
    except Exception:
        return ""
    parts = [
        block.get("text") or ""
        for block in (data.get("content") or [])
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    return "\n".join(part for part in parts if part).strip()


def _plain_change(material: str) -> str:
    subjects = []
    files = []
    for line in material.splitlines():
        if line.startswith("commit: "):
            subject = line[len("commit: "):].strip()
            if subject and "left uncommitted" not in subject and not subject.startswith("Merge "):
                subjects.append(subject)
        if line.startswith("diff --git "):
            parts = line.split()
            if parts:
                files.append(parts[-1].removeprefix("b/"))
    unique_files = list(dict.fromkeys(files))
    if subjects:
        text = " ".join(subjects)
        if unique_files:
            text += " Files: " + ", ".join(unique_files)
        return text
    if unique_files:
        return "Files changed: " + ", ".join(unique_files)
    return ""


def fill_resolutions(fleet: Fleet) -> int:
    """Write a card note for issues that already merged before the note existed."""
    with fleet._conn() as conn:
        rows = conn.execute(
            """SELECT id FROM issues
               WHERE github_number IS NOT NULL AND (resolution IS NULL OR resolution = '')
               ORDER BY id DESC LIMIT 15"""
        ).fetchall()
    filled = 0
    for row in rows:
        issue = fleet.get_issue(row["id"])
        app = fleet.get_app(issue["app_id"])
        github = fleet._github_for_app(app)
        if not hasattr(github, "issue_comments"):
            continue
        try:
            comments = github.issue_comments(issue["repo"], issue["github_number"])
        except Exception as exc:
            print(f"[jops] resolution for issue {issue['id']} failed: {exc}")
            continue
        number = _pull_number(comments)
        if number:
            text = explain_change(fleet, _pull_material(github, issue["repo"], number))
            if text:
                fleet.set_resolution(issue["id"], "changed", text)
                filled += 1
            continue
        human = _human_comment(comments)
        if human:
            fleet.set_resolution(issue["id"], "human", human)
            filled += 1
    return filled + fill_problems(fleet)


def fill_problems(fleet: Fleet) -> int:
    """Summarize the raw report for issues that do not yet say what went wrong."""
    with fleet._conn() as conn:
        rows = conn.execute(
            """SELECT id FROM issues
               WHERE problem IS NULL OR problem = ''
               ORDER BY id DESC LIMIT 15"""
        ).fetchall()
    filled = 0
    for row in rows:
        issue = fleet.get_issue(row["id"])
        text = explain_problem(fleet, issue.get("body") or "")
        if not text:
            continue
        fleet.set_problem(issue["id"], text)
        filled += 1
    return filled


def _pull_number(comments: list) -> int | None:
    for comment in comments:
        match = re.search(r"/pull/(\d+)", comment.get("body") or "")
        if match:
            return int(match.group(1))
    return None


def _human_comment(comments: list) -> str:
    for comment in reversed(comments):
        body = comment.get("body") or ""
        if "still open" in body or "Renew the credential" in body:
            return body[:1500]
    return ""


def _pull_material(github, repo: str, number: int) -> str:
    try:
        commits = github.pull_commits(repo, number)
        files = github.pull_files(repo, number)
    except Exception:
        return ""
    lines = [f"commit: {subject}" for subject in commits if subject]
    for item in files:
        name = item.get("filename") or ""
        if name:
            lines.append(f"diff --git a/{name} b/{name}")
        patch = item.get("patch") or ""
        if patch:
            lines.append(patch)
    return "\n".join(lines)[:8000]


def commit_worktree(workspace: str, branch: str) -> dict:
    """Commit edits the coder left uncommitted. A protected branch is left untouched."""
    cwd = Path(workspace)
    head = _git(cwd, ["branch", "--show-current"])
    current = (head["output"] or "").strip()
    if current in PROTECTED_BRANCHES or current != branch:
        return {"ok": True, "committed": False}
    status = _git(cwd, ["status", "--porcelain"])
    if not status["ok"] or not (status["output"] or "").strip():
        return {"ok": True, "committed": False}
    added = _git(cwd, ["add", "-A"])
    if not added["ok"]:
        return {"ok": False, "committed": False, "output": added["output"]}
    committed = _git(cwd, [
        "-c", "user.email=jops@localhost", "-c", "user.name=jops",
        "commit", "-m", "Apply the fix left uncommitted on this branch.",
    ])
    return {"ok": committed["ok"], "committed": committed["ok"], "output": committed["output"]}


def branch_commit_count(workspace: str, branch: str, base: str) -> dict:
    """Commits on the fix branch that are not on origin/<base>."""
    counted = _git(Path(workspace), ["rev-list", "--count", f"origin/{base}..{branch}"])
    if not counted["ok"]:
        return {"ok": False, "count": 0, "output": counted["output"]}
    try:
        count = int((counted["output"] or "0").strip() or "0")
    except ValueError:
        count = 0
    return {"ok": True, "count": count, "output": counted["output"]}


def merge_is_stale(merged: dict) -> bool:
    """GitHub says this when the default branch moved after the pull request was prepared."""
    return "Base branch was modified" in str(merged.get("error") or "")


def conflicted_files(workspace: str) -> str:
    listed = _git(Path(workspace), ["diff", "--name-only", "--diff-filter=U"])
    return (listed.get("output") or "").strip()


def conflict_brief(workspace: str, names: str) -> str:
    parts = []
    root = Path(workspace)
    for name in names.splitlines():
        path = root / name.strip()
        if not name.strip() or not path.is_file():
            continue
        text = path.read_text(errors="replace")
        parts.append(f"--- {name.strip()}\n{text[:4000]}")
    return "\n".join(parts)[:8000]


def bring_base_into_branch(workspace: str, branch: str, base: str, token: str | None) -> dict:
    """Merge origin/<base> into the fix branch. A conflict stays in the worktree for the coder."""
    cwd = Path(workspace)
    fetched = _git(cwd, ["fetch", "origin", base], token)
    if not fetched["ok"]:
        return {"ok": False, "conflicts": "", "output": fetched["output"]}
    checked = _git(cwd, ["checkout", branch])
    if not checked["ok"]:
        return {"ok": False, "conflicts": "", "output": checked["output"]}
    merged = _git(cwd, [
        "-c", "user.email=jops@localhost", "-c", "user.name=jops",
        "merge", "--no-edit", f"origin/{base}",
    ])
    if merged["ok"]:
        return {"ok": True, "conflicts": "", "output": merged["output"]}
    names = conflicted_files(workspace)
    if not names:
        _git(cwd, ["merge", "--abort"])
    return {"ok": False, "conflicts": names, "output": merged["output"]}


def drop_issue_branch(workspace: str, branch: str, base: str) -> dict:
    """Return the checkout to the default branch and remove the finished fix branch."""
    if not str(branch).startswith("jops/issue-"):
        return {"ok": False, "output": "refused"}
    cwd = Path(workspace)
    checked = _git(cwd, ["checkout", base])
    if not checked["ok"]:
        return checked
    return _git(cwd, ["branch", "-D", branch])


def cut_issue_branch(workspace: str, branch: str, base: str, token: str | None) -> dict:
    """Point a fix branch at origin/<base>. An existing fix branch is checked out as it is."""
    cwd = Path(workspace)
    fetched = _git(cwd, ["fetch", "origin", base], token)
    if not fetched["ok"]:
        return fetched
    listed = _git(cwd, ["branch", "--list", branch])
    if listed["output"].strip():
        return _git(cwd, ["checkout", branch])
    return _git(cwd, ["checkout", "-B", branch, f"origin/{base}"])


def _drop_foreign_checkout(fleet: Fleet, app: dict, owned: Path) -> None:
    current = app.get("checkout")
    if not current:
        return
    try:
        foreign = Path(current).resolve() != owned.resolve()
    except OSError:
        foreign = True
    if foreign:
        app["checkout"] = None
        fleet.save_app(app)


def attach_checkout(fleet: Fleet, app_id: str, path: Path) -> dict:
    """Point an app at a local git checkout. The path stays in the database, not in the catalog file."""
    if not (path / ".git").exists():
        return {"attached": False, "reason": "no git checkout"}
    app = fleet.get_app(app_id)
    checkout = str(path.resolve())
    app["checkout"] = checkout
    app["suite_cwd"] = checkout
    fleet.save_app(app)
    return {"attached": True, "path": checkout}


def _seed_skill_files(fleet: Fleet, folder: Path, name: str) -> None:
    for kind in ("references", "scripts", "assets", "examples"):
        root = folder / kind
        if not root.is_dir():
            continue
        for file in root.rglob("*"):
            if not file.is_file() or file.stat().st_size > 200_000:
                continue
            relative = file.relative_to(folder).as_posix()
            with fleet._conn() as conn:
                conn.execute(
                    """INSERT INTO skill_files(skill_name, path, content) VALUES(?,?,?)
                       ON CONFLICT(skill_name, path) DO UPDATE SET content=excluded.content""",
                    (name, relative, file.read_text()),
                )
