"""Run a skill script in a short-lived process.

The parent environment is scrubbed. Every Settings variable is added inside the
child, and the script reads the names it needs. Agent bash never receives them.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from fleet.core import Fleet
from fleet.skill_md import SECRET_DENY
from fleet.vault import redact, user_variables

RUNNER = r"""
import json, os, sys
payload = json.loads(sys.stdin.read() or "{}")
for key, value in (payload.get("secrets") or {}).items():
    os.environ[key] = value
code = payload.get("code") or ""
globals_dict = {"__name__": "__main__"}
exec(compile(code, payload.get("path") or "script.py", "exec"), globals_dict)
"""


def run_skill_script(fleet: Fleet, skill_name: str) -> dict:
    _instructions, script = _load(fleet, skill_name)
    if not script:
        raise ValueError("This skill has no scripts/main.py to run.")
    secrets = user_variables(fleet)
    env = _sandbox_env()
    payload = json.dumps({"code": script, "path": "scripts/main.py", "secrets": secrets}).encode()
    with tempfile.TemporaryDirectory(prefix="jops-skill-") as directory:
        try:
            proc = subprocess.run(
                [sys.executable, "-c", RUNNER],
                input=payload,
                capture_output=True,
                timeout=30,
                cwd=directory,
                env=env,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "output": "Timed out after 30 seconds."}
    output = ((proc.stdout or b"") + (proc.stderr or b""))[:8000].decode("utf-8", "replace")
    return {"ok": proc.returncode == 0, "output": redact(output, list(secrets.values()))}


def save_script(fleet: Fleet, skill_name: str, script: str) -> None:
    if len(script) > 100_000:
        raise ValueError("Script is too large.")
    with fleet._conn() as conn:
        conn.execute(
            "INSERT INTO skill_files(skill_name, path, content) VALUES(?, 'scripts/main.py', ?) "
            "ON CONFLICT(skill_name, path) DO UPDATE SET content=excluded.content",
            (skill_name, script),
        )


def _sandbox_env() -> dict[str, str]:
    """Shell config only. Git credentials and secret-looking variables stay out."""
    source = os.environ
    env: dict[str, str] = {}
    for key in ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TMP", "TEMP"):
        value = source.get(key)
        if value and key not in SECRET_DENY:
            env[key] = value
    env["PATH"] = source.get("PATH", "/usr/bin:/bin")
    return env


def _load(fleet: Fleet, skill_name: str) -> tuple[str, str | None]:
    with fleet._conn() as conn:
        skill = conn.execute("SELECT instructions FROM skills WHERE name=?", (skill_name,)).fetchone()
        script = conn.execute(
            "SELECT content FROM skill_files WHERE skill_name=? AND path='scripts/main.py'",
            (skill_name,),
        ).fetchone()
    if not skill:
        raise ValueError(f"Skill '{skill_name}' does not exist.")
    return skill["instructions"], (script["content"] if script else None)
