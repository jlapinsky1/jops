"""Read models for Mission Control. Secret values never leave the store."""

from __future__ import annotations

import json
import re

from fleet.core import STAGES, Fleet
from fleet.skill_md import parse_skill_md, _secret
from fleet.skill_runner import save_script
from fleet.tools import catalog as tool_catalog
from fleet.tools import names as tool_names
from fleet.vault import KEY_RE

NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
DEFAULT_MODEL = "claude-sonnet-5-5"
DEFAULT_TEMPERATURE = 0.7
DEFAULT_DEPARTMENT = "General"
DEFAULT_MAX_TOKENS = 42000

UNAVAILABLE = [
    {
        "key": "tokens",
        "title": "Token consumption",
        "reason": "JOPS does not record model token usage yet.",
    },
    {
        "key": "cost",
        "title": "Estimated cost",
        "reason": "Cost is not measured. A token ledger is required before a dollar figure is real.",
    },
    {
        "key": "schedules",
        "title": "Scheduled tasks",
        "reason": "JOPS does not store schedules. The QA suite runs when the coder works an issue.",
    },
    {
        "key": "sessions",
        "title": "Agent sessions",
        "reason": "A chat session is stored. JOPS does not store a separate autonomous tool session.",
    },
    {
        "key": "runtime",
        "title": "Live runtime",
        "reason": "JOPS does not report CPU, queues, or whether an agent process is currently executing.",
    },
]


def snapshot(fleet: Fleet) -> dict:
    with fleet._conn() as conn:
        apps = [json.loads(row["record"]) for row in conn.execute("SELECT record FROM apps ORDER BY id")]
        agents = [json.loads(row["record"]) for row in conn.execute("SELECT record FROM agents ORDER BY id")]
        scripted = {
            row["skill_name"]
            for row in conn.execute("SELECT skill_name FROM skill_files WHERE path='scripts/main.py'")
        }
        skills = [
            {
                "name": row["name"],
                "instructions": row["instructions"],
                "secrets": _declared_secrets(row["instructions"]),
                "has_script": row["name"] in scripted,
            }
            for row in conn.execute("SELECT name, instructions FROM skills ORDER BY name")
        ]
        from fleet.watch import redact_slack_thread
        issues = [dict(row) for row in conn.execute("SELECT * FROM issues ORDER BY id DESC")]
        for issue in issues:
            issue["body"] = redact_slack_thread(issue.get("body") or "")
        emails = [dict(row) for row in conn.execute("SELECT * FROM emails ORDER BY id DESC")]
        qa_runs = [dict(row) for row in conn.execute("SELECT id, app_id, issue_id, passed, output FROM qa_runs ORDER BY id DESC")]
        deploys = [dict(row) for row in conn.execute("SELECT * FROM deploys ORDER BY id DESC")]
        messages = [dict(row) for row in conn.execute("SELECT * FROM console_messages ORDER BY id")]
        from fleet.turn import session_public
        sessions = [
            session_public(dict(row))
            for row in conn.execute("SELECT * FROM chat_sessions ORDER BY id DESC")
        ]
        webhooks = [
            dict(row) for row in conn.execute(
                "SELECT id, name, agent_id, enabled, instructions, created_at FROM webhooks ORDER BY created_at DESC"
            )
        ]
        deliveries = [
            dict(row) for row in conn.execute(
                "SELECT id, webhook_id, received_at, status, body, detail, session_id FROM webhook_deliveries ORDER BY id DESC LIMIT 40"
            )
        ]
        secret_names = sorted(row["name"] for row in conn.execute("SELECT name FROM secrets"))
    open_issues = [row for row in issues if row["stage"] != "closed"]
    products = [_product(app, agents, issues) for app in apps]
    credentials = _credentials(fleet)
    for product in products:
        if any(
            row["status"] != "ok" and (row["name"] == "intake" or row["name"].endswith(":" + product["id"]))
            for row in credentials
        ):
            product["health"] = "attention"
    return {
        "stages": list(STAGES),
        "products": products,
        "agents": [_agent(agent, issues) for agent in agents],
        "skills": skills,
        "issues": issues,
        "emails": emails,
        "qa_runs": [_trim_run(row) for row in qa_runs],
        "deploys": deploys,
        "messages": messages,
        "sessions": sessions,
        "webhooks": [
            {**row, "enabled": bool(row["enabled"])}
            for row in webhooks
        ],
        "deliveries": deliveries,
        "secret_names": secret_names,
        "variables": [name for name in secret_names if KEY_RE.match(name)],
        "counts": {
            "products": len(apps),
            "agents": len(agents),
            "open_issues": len(open_issues),
            "resolved": sum(1 for row in issues if row["stage"] == "closed"),
            "skills": len(skills),
        },
        "credentials": credentials,
        "unavailable": UNAVAILABLE,
        "tools": tool_catalog(),
        "tool_choices": list(tool_names()),
        "llm_usage": fleet.llm_usage(),
    }


def save_skill(fleet: Fleet, name: str, instructions: str) -> None:
    cleaned = _name(name, "Skill")
    fleet.save_skill(cleaned, instructions)


def create_skill(
    fleet: Fleet,
    name: str,
    instructions: str,
    secrets: dict | None = None,
    script: str | None = None,
) -> None:
    parsed, _body = parse_skill_md(instructions)
    if name != parsed["name"]:
        raise ValueError("The skill name and the frontmatter name must match.")
    if _skill_exists(fleet, parsed["name"]):
        raise ValueError(f"A skill named '{parsed['name']}' already exists.")
    _store_declared_secrets(fleet, parsed["secrets"], secrets or {})
    fleet.save_skill(parsed["name"], instructions)
    if script and script.strip():
        save_script(fleet, parsed["name"], script)


def _declared_secrets(instructions: str) -> list[str]:
    try:
        return parse_skill_md(instructions)[0]["secrets"]
    except ValueError:
        return []


def _store_declared_secrets(fleet: Fleet, declared: list[str], provided: dict) -> None:
    unknown = [key for key in provided if key not in declared]
    if unknown:
        raise ValueError("Only secret names listed in the SKILL.md frontmatter can be stored.")
    for name in declared:
        _secret(name)
        value = provided.get(name)
        if value:
            fleet.put_secret(name, str(value))
        elif fleet.get_secret(name) is None:
            raise ValueError(f"Store a value for {name}. It is encrypted and injected only when this skill's script runs.")


def create_agent(fleet: Fleet, record: dict, *, replace: bool = False) -> dict:
    """Store one agent. Create requires a name, display name, description, and instructions."""
    agent_id = _name(record.get("id") or record.get("name") or "", "Agent")
    exists = _agent_exists(fleet, agent_id)
    if exists and not replace:
        raise ValueError(f"An agent named '{agent_id}' already exists.")
    if replace and not exists:
        raise ValueError(f"An agent named '{agent_id}' does not exist.")
    current = fleet.get_agent(agent_id) if replace else {}
    app_id = (record.get("app_id") or current.get("app_id") or "").strip()
    try:
        fleet.get_app(app_id)
    except KeyError:
        raise ValueError("Pick a registered product.") from None
    skills = _known_skills(fleet, _kept(record, current, "skills", []))
    tools = _known_tools(_kept(record, current, "tools", []))
    display_name = str(_kept(record, current, "display_name", "")).strip()
    description = str(_kept(record, current, "description", "")).strip()
    instructions = str(_kept(record, current, "instructions", ""))
    if not display_name:
        raise ValueError("display_name is required.")
    if not description:
        raise ValueError("description is required.")
    if not instructions.strip():
        raise ValueError("instructions are required.")
    department = str(_kept(record, current, "department", DEFAULT_DEPARTMENT)).strip() or DEFAULT_DEPARTMENT
    model = str(_kept(record, current, "model", DEFAULT_MODEL)).strip() or DEFAULT_MODEL
    temperature = _temperature(_kept(record, current, "temperature", DEFAULT_TEMPERATURE))
    max_tokens = _max_tokens(_kept(record, current, "max_tokens", DEFAULT_MAX_TOKENS))
    saved = {
        "id": agent_id,
        "app_id": app_id,
        "display_name": display_name,
        "description": description,
        "department": department,
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "instructions": instructions,
        "skills": skills,
        "tools": tools,
    }
    fleet.save_agent(saved)
    return saved


def _kept(record: dict, current: dict, key: str, default):
    if key in record and record[key] is not None:
        return record[key]
    if key in current:
        return current[key]
    return default


def _temperature(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError("temperature must be a number from 0 to 1.") from None
    if not 0 <= number <= 1:
        raise ValueError("temperature must be a number from 0 to 1.")
    return number


def _max_tokens(value) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError("max_tokens must be a positive integer.") from None
    if number < 1:
        raise ValueError("max_tokens must be a positive integer.")
    return number


def _name(value: str, kind: str) -> str:
    cleaned = value.strip()
    if not NAME_PATTERN.match(cleaned):
        raise ValueError(f"{kind} name must be lowercase letters, numbers, and hyphens, and start with a letter.")
    return cleaned


def _skill_exists(fleet: Fleet, name: str) -> bool:
    with fleet._conn() as conn:
        row = conn.execute("SELECT 1 FROM skills WHERE name=?", (name,)).fetchone()
    return row is not None


def _agent_exists(fleet: Fleet, agent_id: str) -> bool:
    with fleet._conn() as conn:
        row = conn.execute("SELECT 1 FROM agents WHERE id=?", (agent_id,)).fetchone()
    return row is not None


def _known_skills(fleet: Fleet, skills: list) -> list[str]:
    with fleet._conn() as conn:
        known = {row["name"] for row in conn.execute("SELECT name FROM skills")}
    chosen = []
    for name in skills:
        if name not in known:
            raise ValueError(f"Unknown skill '{name}'.")
        if name not in chosen:
            chosen.append(name)
    return chosen


def _known_tools(tools: list) -> list[str]:
    chosen = []
    for name in tools:
        if name not in tool_names():
            raise ValueError(f"Unknown tool '{name}'.")
        if name not in chosen:
            chosen.append(name)
    return chosen


def create_chat_session(fleet: Fleet, agent_id: str) -> dict:
    try:
        fleet.get_agent(agent_id)
    except KeyError:
        raise ValueError("Pick an agent.") from None
    with fleet._conn() as conn:
        cur = conn.execute(
            "INSERT INTO chat_sessions(agent_id, title) VALUES(?, 'New session')",
            (agent_id,),
        )
        row = conn.execute("SELECT id, agent_id, title FROM chat_sessions WHERE id=?", (cur.lastrowid,)).fetchone()
    return dict(row)


def delete_chat_session(fleet: Fleet, session_id: int) -> None:
    with fleet._conn() as conn:
        cur = conn.execute("DELETE FROM chat_sessions WHERE id=?", (session_id,))
        if cur.rowcount == 0:
            raise ValueError("That session does not exist.")
        conn.execute("DELETE FROM console_messages WHERE scope=?", (f"chat:{session_id}",))
        conn.execute("DELETE FROM session_artifacts WHERE session_id=?", (session_id,))


def set_session_agent(fleet: Fleet, session_id: int, agent_id: str) -> dict:
    try:
        fleet.get_agent(agent_id)
    except KeyError:
        raise ValueError("Pick an agent.") from None
    with fleet._conn() as conn:
        cur = conn.execute("UPDATE chat_sessions SET agent_id=? WHERE id=?", (agent_id, session_id))
        if cur.rowcount == 0:
            raise ValueError("That session does not exist.")
        row = conn.execute("SELECT id, agent_id, title FROM chat_sessions WHERE id=?", (session_id,)).fetchone()
    return dict(row)


def post_session_message(fleet: Fleet, session_id: int, message: str) -> dict:
    """One QRT-shaped turn. The stored transcript is what the model sees on the next message."""
    import json
    import uuid

    from fleet.turn import display_messages
    from fleet.vault import redact, user_variables

    text = (message or "").strip()
    if not text:
        raise ValueError("Message is required.")
    with fleet._conn() as conn:
        row = conn.execute("SELECT * FROM chat_sessions WHERE id=?", (session_id,)).fetchone()
    if not row:
        raise ValueError("That session does not exist.")
    session = dict(row)
    agent = fleet.get_agent(session["agent_id"])
    try:
        transcript = json.loads(session.get("messages") or "[]")
    except json.JSONDecodeError:
        transcript = []
    transcript.append({"id": str(uuid.uuid4()), "role": "user", "content": text})
    if session["title"] in ("New session", "New Session"):
        title = text.splitlines()[0][:48]
        with fleet._conn() as conn:
            conn.execute("UPDATE chat_sessions SET title=? WHERE id=?", (title, session_id))
    _save_transcript(fleet, session_id, transcript, running=True)
    key = fleet.get_secret("ANTHROPIC_API_KEY") or fleet.get_secret("anthropic_api_key")
    try:
        if not key:
            answer = "This session is open. Store ANTHROPIC_API_KEY in Variables and this agent can answer with its own tools."
            transcript.append({"id": str(uuid.uuid4()), "role": "assistant", "content": answer})
        else:
            outcome = fleet.continue_transcript(agent, transcript, key)
            transcript = outcome["messages"]
            answer = (outcome.get("message") or "").strip() or "Done."
    finally:
        _save_transcript(fleet, session_id, transcript, running=False)
    secrets = list(user_variables(fleet).values())
    answer = redact(answer, secrets)
    scope = f"chat:{session_id}"
    add_message(fleet, scope, "user", text)
    saved = add_message(fleet, scope, "assistant", answer)
    return {"answer": answer, "message": saved, "display_messages": display_messages(transcript)}


def _save_transcript(fleet: Fleet, session_id: int, transcript: list, running: bool) -> None:
    import json
    with fleet._conn() as conn:
        conn.execute(
            "UPDATE chat_sessions SET messages=?, is_running=? WHERE id=?",
            (json.dumps(transcript), 1 if running else 0, session_id),
        )


def add_message(fleet: Fleet, scope: str, role: str, body: str) -> dict:
    with fleet._conn() as conn:
        cur = conn.execute(
            "INSERT INTO console_messages(scope, role, body) VALUES(?, ?, ?)",
            (scope, role, body),
        )
        row = conn.execute("SELECT * FROM console_messages WHERE id=?", (cur.lastrowid,)).fetchone()
    return dict(row)


def _product(app: dict, agents: list[dict], issues: list[dict]) -> dict:
    app_id = app.get("id") or app.get("app_id")
    own_issues = [row for row in issues if row["app_id"] == app_id]
    open_count = sum(1 for row in own_issues if row["stage"] != "closed")
    return {
        "id": app_id,
        "name": app.get("name") or app_id,
        "git_remote": app.get("git_remote"),
        "default_branch": app.get("default_branch"),
        "deploy_target": app.get("deploy_target"),
        "deploy_site": app.get("deploy_site"),
        "log_sources": app.get("log_sources") or [],
        "suite_command": app.get("suite_command"),
        "steps": app.get("steps") or [],
        "health": "attention" if open_count else "healthy",
        "open_issues": open_count,
        "resolved": sum(1 for row in own_issues if row["stage"] == "closed"),
        "agents": sum(1 for row in agents if row.get("app_id") == app_id),
    }


def _credentials(fleet: Fleet) -> list[dict]:
    from fleet.credentials import listed
    rows = listed(fleet)
    return [
        {
            "name": row["name"],
            "title": row["title"],
            "status": row["status"],
            "detail": row["detail"],
            "checked_at": row["checked_at"],
        }
        for row in rows
    ]


def _agent(agent: dict, issues: list[dict]) -> dict:
    related = [
        row for row in issues
        if row["app_id"] == agent.get("app_id") and row["stage"] in ("in_progress", "pull_request", "deployed")
    ]
    coder = "code" in (agent.get("skills") or []) or "file_editor" in (agent.get("tools") or [])
    status = "working" if coder and any(row["stage"] in ("in_progress", "pull_request") for row in related) else "idle"
    return {
        "id": agent.get("id"),
        "name": agent.get("display_name") or agent.get("id"),
        "app_id": agent.get("app_id"),
        "display_name": agent.get("display_name") or agent.get("id"),
        "description": agent.get("description") or "",
        "department": agent.get("department") or "General",
        "model": agent.get("model") or "claude-sonnet-5-5",
        "temperature": agent.get("temperature", 0.7),
        "max_tokens": agent.get("max_tokens", 42000),
        "instructions": agent.get("instructions") or "",
        "skills": agent.get("skills") or [],
        "tools": agent.get("tools") or [],
        "status": status,
        "open_issues": [
            {"id": row["id"], "title": row["title"], "stage": row["stage"], "number": row.get("github_number")}
            for row in related
        ],
    }


def _trim_run(row: dict) -> dict:
    output = row.get("output") or ""
    return {
        "id": row["id"],
        "app_id": row["app_id"],
        "issue_id": row["issue_id"],
        "passed": bool(row["passed"]),
        "output": output[-2000:],
    }
