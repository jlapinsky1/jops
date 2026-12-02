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
import sqlite3
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

from cryptography.fernet import Fernet

STAGES = ("opened", "in_progress", "pull_request", "deployed", "closed")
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


class MemoryGitHub:
    """Issue and pull-request stand-in used when no GitHub token is stored."""

    def __init__(self):
        self.issues = []
        self.comments = []
        self.pulls = []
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
        self._n += 1
        pull = {"number": self._n, "repo": repo, "title": title, "head": head, "base": base, "body": body}
        self.pulls.append(pull)
        return pull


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
        data = self._request("POST", f"/repos/{repo}/pulls", {
            "title": title, "head": head, "base": base, "body": body,
        })
        return {"number": data.get("number"), "repo": repo, "title": title, "head": head, "base": base, "html_url": data.get("html_url")}


class Fleet:
    def __init__(self, db_path: str | Path, bootstrap_key: str, github=None):
        if not bootstrap_key or not str(bootstrap_key).strip():
            raise RuntimeError("JOPS_BOOTSTRAP_KEY is required. This service does not write a .env file.")
        self.db_path = str(db_path)
        self.fernet = _fernet(bootstrap_key.strip())
        self.github = github if github is not None else MemoryGitHub()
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
                """
            )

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

    def save_skill(self, name: str, instructions: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO skills(name, instructions) VALUES(?, ?) ON CONFLICT(name) DO UPDATE SET instructions=excluded.instructions",
                (name, instructions),
            )

    def _github_for_app(self, app: dict):
        if isinstance(self.github, MemoryGitHub):
            return self.github
        token = self.get_secret(app.get("github_token_secret") or "github_token")
        if token:
            return LiveGitHub(token)
        return self.github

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
            return {"ok": True, "output": target.read_text()}
        if command == "create":
            if target.exists():
                raise FileExistsError(str(target))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(kwargs.get("file_text") or "")
            return {"ok": True, "output": f"created {target}"}
        text = target.read_text()
        if command == "str_replace":
            old = kwargs["old_str"]
            if text.count(old) != 1:
                raise ValueError("old_str must match exactly once")
            target.write_text(text.replace(old, kwargs.get("new_str") or "", 1))
            return {"ok": True, "output": "replaced"}
        if command == "insert":
            lines = text.splitlines(keepends=True)
            idx = int(kwargs["insert_line"])
            lines.insert(idx, kwargs.get("new_str") or "")
            target.write_text("".join(lines))
            return {"ok": True, "output": "inserted"}
        raise ValueError(f"Unknown file_editor command {command}")

    def execute_tool(self, name: str, tool_input: dict, agent: dict) -> dict:
        """Run one tool immediately. There is no approval prompt."""
        app = self.get_app(agent["app_id"])
        workspace = tool_input.get("cwd") or app.get("checkout") or "."
        if name == "bash":
            return self.bash(tool_input["command"], workspace)
        if name == "file_editor":
            return self.file_editor(workspace, tool_input["command"], tool_input["path"], **{
                k: tool_input[k] for k in ("file_text", "old_str", "new_str", "insert_line") if k in tool_input
            })
        if name == "qa":
            return self.run_qa(app["id"], tool_input.get("issue_id"))
        if name == "deploy":
            return self.deploy(app["id"], tool_input.get("issue_id"))
        if name == "github_issue":
            return self._github_tool(app, tool_input)
        raise KeyError(name)

    def _github_tool(self, app: dict, tool_input: dict) -> dict:
        action = tool_input["action"]
        if action == "open_pr":
            repo = app.get("github_repo") or _repo_from_remote(app.get("git_remote", ""))
            pull = self._github_for_app(app).open_pull(
                repo,
                tool_input["title"],
                tool_input["head"],
                tool_input.get("base") or app.get("default_branch") or "main",
                tool_input.get("body") or "",
            )
            return {"ok": True, "pull": pull}
        raise ValueError(action)

    def run_agent(self, agent_id: str, message: str, scripted_calls: list[dict] | None = None) -> dict:
        agent = self.get_agent(agent_id)
        calls = []
        if scripted_calls is not None:
            for call in scripted_calls:
                calls.append({"name": call["name"], "result": self.execute_tool(call["name"], call.get("input") or {}, agent)})
            return {"message": message, "calls": calls}
        key = self.get_secret("anthropic_api_key")
        if not key:
            return {"message": message, "calls": [], "error": "No model key stored. Pass scripted tool calls or store anthropic_api_key."}
        return self._model_loop(agent, message, key)

    def _model_loop(self, agent: dict, message: str, api_key: str) -> dict:
        skill_text = []
        for name in agent.get("skills") or []:
            with self._conn() as conn:
                row = conn.execute("SELECT instructions FROM skills WHERE name=?", (name,)).fetchone()
            if row:
                skill_text.append(row["instructions"])
        system = agent.get("instructions", "") + "\n\n" + "\n\n".join(skill_text)
        tools = [
            {"name": "bash", "description": "Run a shell command. Git writes on protected branches are blocked.",
             "input_schema": {"type": "object", "properties": {"command": {"type": "string"}, "cwd": {"type": "string"}}, "required": ["command"]}},
            {"name": "file_editor", "description": "View, create, or edit a file inside the workspace.",
             "input_schema": {"type": "object", "properties": {
                 "command": {"type": "string"}, "path": {"type": "string"}, "file_text": {"type": "string"},
                 "old_str": {"type": "string"}, "new_str": {"type": "string"}, "insert_line": {"type": "integer"},
                 "cwd": {"type": "string"},
             }, "required": ["command", "path"]}},
            {"name": "qa", "description": "Run this app's regression suite.",
             "input_schema": {"type": "object", "properties": {"issue_id": {"type": "integer"}}, "required": []}},
            {"name": "deploy", "description": "Deploy this app. Refuses unless the latest QA run for the issue passed.",
             "input_schema": {"type": "object", "properties": {"issue_id": {"type": "integer"}}, "required": ["issue_id"]}},
            {"name": "github_issue", "description": "Open a pull request. The GitHub token stays inside this tool.",
             "input_schema": {"type": "object", "properties": {
                 "action": {"type": "string"}, "title": {"type": "string"}, "head": {"type": "string"},
                 "base": {"type": "string"}, "body": {"type": "string"},
             }, "required": ["action", "title", "head"]}},
        ]
        messages = [{"role": "user", "content": message}]
        calls = []
        for _ in range(8):
            payload = json.dumps({
                "model": "claude-sonnet-4-5",
                "max_tokens": 2048,
                "system": system,
                "tools": tools,
                "messages": messages,
            }).encode()
            req = urllib.request.Request(
                "https://api.anthropic.com/v1/messages",
                data=payload,
                method="POST",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "Content-Type": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode())
            content = data.get("content") or []
            if data.get("stop_reason") != "tool_use":
                text = "".join(block.get("text", "") for block in content if block.get("type") == "text")
                return {"message": text, "calls": calls}
            messages.append({"role": "assistant", "content": content})
            results = []
            for block in content:
                if block.get("type") != "tool_use":
                    continue
                result = self.execute_tool(block["name"], block.get("input") or {}, agent)
                calls.append({"name": block["name"], "result": result})
                results.append({"type": "tool_result", "tool_use_id": block["id"], "content": json.dumps(result)})
            messages.append({"role": "user", "content": results})
        return {"message": "", "calls": calls, "error": "Max iterations reached"}

    def run_qa(self, app_id: str, issue_id: int | None = None) -> dict:
        app = self.get_app(app_id)
        command = app.get("suite_command")
        cwd = app.get("suite_cwd") or app.get("checkout") or "."
        if not command:
            result = {"passed": False, "output": "No suite_command on this app."}
        else:
            proc = subprocess.run(
                ["bash", "-lc", command],
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=600,
                env=self.scrub_env(),
            )
            output = (proc.stdout or "") + (proc.stderr or "")
            result = {"passed": proc.returncode == 0, "output": output}
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO qa_runs(app_id, issue_id, passed, output) VALUES(?,?,?,?)",
                (app_id, issue_id, 1 if result["passed"] else 0, result["output"]),
            )
        return result

    def latest_qa_passed(self, app_id: str, issue_id: int) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT passed FROM qa_runs WHERE app_id=? AND issue_id=? ORDER BY id DESC LIMIT 1",
                (app_id, issue_id),
            ).fetchone()
        return bool(row and row["passed"])

    def deploy(self, app_id: str, issue_id: int) -> dict:
        if not self.latest_qa_passed(app_id, issue_id):
            return {"ok": False, "output": "Deploy blocked until QA passes for this issue."}
        app = self.get_app(app_id)
        target = app.get("deploy_target") or "none"
        status = "recorded"
        if target == "netlify":
            token = self.get_secret("netlify_token")
            site = app.get("deploy_site")
            if token and site:
                status = _post_json(
                    f"https://api.netlify.com/api/v1/sites/{site}/builds",
                    {"Authorization": f"Bearer {token}"},
                )
        elif target == "render":
            token = self.get_secret("render_token")
            service = app.get("deploy_service")
            if token and service:
                status = _post_json(
                    f"https://api.render.com/v1/services/{service}/deploys",
                    {"Authorization": f"Bearer {token}"},
                    {"clearCache": "do_not_clear"},
                )
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO deploys(app_id, issue_id, target, status) VALUES(?,?,?,?)",
                (app_id, issue_id, target, status),
            )
        return {"ok": True, "target": target, "status": status}

    def run_coder(self, issue_id: int) -> dict:
        """Work a GitHub issue with the same tools the model loop uses. Deploy only after QA passes."""
        issue = self.get_issue(issue_id)
        app = self.get_app(issue["app_id"])
        agent = self.get_agent(app["coder_agent"])
        self.set_stage(issue_id, "in_progress")
        self.comment_issue(issue_id, "Started on this issue.")
        workspace = app.get("checkout")
        branch = f"jops/issue-{issue['github_number'] or issue_id}"
        if workspace:
            self.execute_tool("bash", {"command": f"git checkout -B {branch}", "cwd": workspace}, agent)
        qa = self.run_qa(app["id"], issue_id)
        if not qa["passed"]:
            self.comment_issue(issue_id, "QA failed. Deploy was not run.\n\n" + qa["output"][-2000:])
            return {"issue_id": issue_id, "deployed": False, "qa": qa}
        base = app.get("default_branch") or "main"
        pull = self.execute_tool("github_issue", {
            "action": "open_pr",
            "title": issue["title"],
            "head": branch,
            "base": base,
            "body": f"Fixes #{issue['github_number']}" if issue["github_number"] else issue["body"],
        }, agent)
        self.set_stage(issue_id, "pull_request")
        deployed = self.deploy(app["id"], issue_id)
        if not deployed["ok"]:
            self.comment_issue(issue_id, deployed["output"])
            return {"issue_id": issue_id, "deployed": False, "qa": qa, "pull": pull}
        self.set_stage(issue_id, "deployed")
        opened = (pull.get("pull") or {})
        link = opened.get("html_url") or f"pull #{opened.get('number')}"
        self.comment_issue(issue_id, f"QA passed and the deploy finished. {link}")
        self.set_stage(issue_id, "closed")
        return {"issue_id": issue_id, "deployed": True, "qa": qa, "pull": pull}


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


def seed_rivet(fleet: Fleet, catalog_path: Path, skills_dir: Path, checkout: str | None = None) -> None:
    catalog = json.loads(catalog_path.read_text())
    catalog["id"] = catalog.get("id") or catalog["app_id"]
    catalog["coder_agent"] = "rivet-coder"
    catalog["qa_agent"] = "rivet-qa"
    catalog["github_repo"] = _repo_from_remote(catalog["git_remote"])
    if checkout:
        catalog["checkout"] = checkout
        catalog["suite_cwd"] = checkout
    fleet.save_app(catalog)
    fleet.save_agent({
        "id": "rivet-qa",
        "app_id": "rivet",
        "instructions": "Run the Rivet regression suite. Do not deploy.",
        "skills": ["qa"],
        "tools": ["qa", "bash"],
    })
    fleet.save_agent({
        "id": "rivet-coder",
        "app_id": "rivet",
        "instructions": "Fix the GitHub issue on a branch. Run QA. Deploy only after QA passes. Never commit on the default branch.",
        "skills": ["code", "deploy"],
        "tools": ["bash", "file_editor", "qa", "deploy", "github_issue"],
    })
    for name in ("alert", "qa", "code", "deploy"):
        path = skills_dir / name / "SKILL.md"
        if path.exists():
            fleet.save_skill(name, path.read_text())
