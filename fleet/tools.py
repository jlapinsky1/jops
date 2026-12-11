"""The tool registry. One record is the catalog, the model schema, and the call.

Adding a tool means one register() call. The Tools page, the agent checkboxes,
and the model loop all read this list.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Parameter:
    name: str
    type: str
    required: bool
    description: str


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: tuple[Parameter, ...]
    run: Callable


def register(name: str, description: str, parameters: list[Parameter], run: Callable) -> Tool:
    tool = Tool(name, description, tuple(parameters), run)
    if any(item.name == name for item in _TOOLS):
        raise RuntimeError(f"Tool '{name}' is already registered.")
    _TOOLS.append(tool)
    return tool


def names() -> tuple[str, ...]:
    return tuple(tool.name for tool in _TOOLS)


def catalog() -> list[dict]:
    return [
        {
            "name": tool.name,
            "description": tool.description,
            "parameters": [
                {
                    "name": param.name,
                    "type": param.type,
                    "required": param.required,
                    "description": param.description,
                }
                for param in tool.parameters
            ],
        }
        for tool in _TOOLS
    ]


def schemas_for(allowed: set[str]) -> list[dict]:
    """Anthropic tool definitions for the tools this agent is allowed to call."""
    chosen = []
    for tool in _TOOLS:
        if tool.name not in allowed:
            continue
        properties = {
            param.name: {"type": param.type, "description": param.description}
            for param in tool.parameters
        }
        required = [param.name for param in tool.parameters if param.required]
        chosen.append({
            "name": tool.name,
            "description": tool.description,
            "input_schema": {"type": "object", "properties": properties, "required": required},
        })
    return chosen


def execute(fleet, name: str, tool_input: dict, agent: dict) -> dict:
    for tool in _TOOLS:
        if tool.name == name:
            return tool.run(fleet, tool_input or {}, agent)
    raise KeyError(name)


def _workspace(fleet, tool_input: dict, agent: dict) -> str:
    app = fleet.get_app(agent["app_id"])
    return tool_input.get("cwd") or app.get("checkout") or "."


def _bash(fleet, tool_input: dict, agent: dict) -> dict:
    return fleet.bash(tool_input["command"], _workspace(fleet, tool_input, agent))


def _file_editor(fleet, tool_input: dict, agent: dict) -> dict:
    extras = {
        key: tool_input[key]
        for key in ("file_text", "old_str", "new_str", "insert_line", "view_start", "view_end")
        if key in tool_input
    }
    return fleet.file_editor(_workspace(fleet, tool_input, agent), tool_input["command"], tool_input["path"], **extras)


def _qa(fleet, tool_input: dict, agent: dict) -> dict:
    app = fleet.get_app(agent["app_id"])
    return fleet.run_qa(app["id"], tool_input.get("issue_id"))


def _deploy(fleet, tool_input: dict, agent: dict) -> dict:
    app = fleet.get_app(agent["app_id"])
    return fleet.deploy(app["id"], tool_input.get("issue_id"))


def _github_issue(fleet, tool_input: dict, agent: dict) -> dict:
    app = fleet.get_app(agent["app_id"])
    return fleet._github_tool(app, tool_input)


def _logs(fleet, tool_input: dict, agent: dict) -> dict:
    from fleet.logs import breakdown
    app = fleet.get_app(agent["app_id"])
    return breakdown(fleet, app["id"], tool_input.get("workflow"), tool_input.get("step"))


def _as_list(value):
    if value is None:
        return None
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        parsed = json.loads(value)
        if not isinstance(parsed, list):
            raise ValueError("skills and tools must be a list of names.")
        return parsed
    return None


def _agent_summary(record: dict) -> dict:
    return {
        "id": record["id"],
        "name": record["id"],
        "display_name": record.get("display_name") or record["id"],
        "description": record.get("description") or "",
        "department": record.get("department") or "General",
        "model": record.get("model") or "claude-sonnet-5-5",
        "app_id": record.get("app_id"),
        "tools": record.get("tools") or [],
        "skills": record.get("skills") or [],
    }


def _agent_detail(record: dict) -> dict:
    return {
        **_agent_summary(record),
        "temperature": record.get("temperature", 0.7),
        "max_tokens": record.get("max_tokens", 42000),
        "instructions": record.get("instructions") or "",
    }


def _target_id(tool_input: dict) -> str:
    return (tool_input.get("agent_id") or tool_input.get("name") or "").strip()


def _rename_agent(fleet, old_id: str, new_id: str) -> None:
    current = fleet.get_agent(old_id)
    current["id"] = new_id
    fleet.save_agent(current)
    with fleet._conn() as conn:
        conn.execute("UPDATE chat_sessions SET agent_id=? WHERE agent_id=?", (new_id, old_id))
        conn.execute("UPDATE webhooks SET agent_id=? WHERE agent_id=?", (new_id, old_id))
        conn.execute("DELETE FROM agents WHERE id=?", (old_id,))
    app = fleet.get_app(current["app_id"])
    changed = False
    for key in ("coder_agent", "qa_agent"):
        if app.get(key) == old_id:
            app[key] = new_id
            changed = True
    if changed:
        fleet.save_app(app)


def _agent_manager(fleet, tool_input: dict, agent: dict) -> dict:
    """QRT agent_manager. Opt-in. Create requires name, display_name, description, and instructions."""
    from fleet.console import create_agent
    action = (tool_input.get("action") or "").strip()
    try:
        if action == "list":
            with fleet._conn() as conn:
                rows = [json.loads(row["record"]) for row in conn.execute("SELECT record FROM agents ORDER BY id")]
            return {"ok": True, "output": {"agents": [_agent_summary(row) for row in rows], "count": len(rows)}}
        if action == "get":
            agent_id = _target_id(tool_input)
            if not agent_id:
                return {"ok": False, "output": "Error: 'get' requires agent_id."}
            return {"ok": True, "output": _agent_detail(fleet.get_agent(agent_id))}
        if action == "create":
            name = (tool_input.get("name") or "").strip()
            missing = [
                field for field, value in (
                    ("name", name),
                    ("display_name", (tool_input.get("display_name") or "").strip()),
                    ("description", (tool_input.get("description") or "").strip()),
                    ("instructions", (tool_input.get("instructions") or "").strip()),
                ) if not value
            ]
            if missing:
                return {"ok": False, "output": f"Error: 'create' requires: {', '.join(missing)}."}
            saved = create_agent(fleet, {
                "id": name,
                "app_id": (tool_input.get("app_id") or agent["app_id"]).strip(),
                "display_name": tool_input.get("display_name"),
                "description": tool_input.get("description"),
                "instructions": tool_input.get("instructions"),
                "department": tool_input.get("department"),
                "model": tool_input.get("model"),
                "temperature": tool_input.get("temperature"),
                "max_tokens": tool_input.get("max_tokens"),
                "skills": _as_list(tool_input.get("skills")) or [],
                "tools": _as_list(tool_input.get("tools")) or [],
            })
            return {"ok": True, "output": _agent_detail(saved)}
        if action == "update":
            agent_id = (tool_input.get("agent_id") or "").strip()
            if not agent_id:
                return {"ok": False, "output": "Error: 'update' requires agent_id."}
            new_name = (tool_input.get("name") or "").strip()
            if new_name and new_name != agent_id:
                from fleet.console import NAME_PATTERN
                if not NAME_PATTERN.match(new_name):
                    return {"ok": False, "output": "Error: Agent name must be lowercase letters, numbers, hyphens, and underscores, and start with a letter."}
                try:
                    fleet.get_agent(new_name)
                except KeyError:
                    pass
                else:
                    return {"ok": False, "output": f"Error: An agent named '{new_name}' already exists."}
            current = fleet.get_agent(agent_id)
            fields = {"id": agent_id}
            for key in ("app_id", "display_name", "description", "instructions", "department", "model", "temperature", "max_tokens"):
                if key in tool_input and tool_input[key] is not None:
                    fields[key] = tool_input[key]
            if "skills" in tool_input and tool_input.get("skills") is not None:
                fields["skills"] = _as_list(tool_input.get("skills")) or []
            if "tools" in tool_input and tool_input.get("tools") is not None:
                fields["tools"] = _as_list(tool_input.get("tools")) or []
            saved = create_agent(fleet, fields, replace=True)
            if saved["id"] == agent.get("id"):
                agent.clear()
                agent.update(saved)
            if new_name and new_name != agent_id:
                _rename_agent(fleet, agent_id, new_name)
                saved = fleet.get_agent(new_name)
            return {"ok": True, "output": _agent_detail(saved)}
        if action == "clone":
            agent_id = (tool_input.get("agent_id") or "").strip()
            if not agent_id:
                return {"ok": False, "output": "Error: 'clone' requires agent_id."}
            current = fleet.get_agent(agent_id)
            requested = (tool_input.get("name") or "").strip()
            if requested:
                new_id = requested
                display = requested
            else:
                new_id = _clone_id(fleet, current["id"])
                display = f"{current.get('display_name') or current['id']} (Clone)"
            saved = create_agent(fleet, {**current, "id": new_id, "display_name": display})
            return {"ok": True, "output": _agent_detail(saved)}
        if action == "delete":
            agent_id = (tool_input.get("agent_id") or "").strip()
            if not agent_id:
                return {"ok": False, "output": "Error: 'delete' requires agent_id."}
            current = fleet.get_agent(agent_id)
            with fleet._conn() as conn:
                conn.execute("DELETE FROM agents WHERE id=?", (agent_id,))
            return {"ok": True, "output": f"Agent {agent_id} ('{current.get('display_name') or agent_id}') deleted successfully."}
        return {"ok": False, "output": "Error: Unknown action. Valid actions: list, get, create, update, delete, clone."}
    except (ValueError, KeyError, json.JSONDecodeError) as exc:
        return {"ok": False, "output": f"Error: {exc}"}


def _clone_id(fleet, source: str) -> str:
    base = f"{source}_clone"
    candidate = base
    for index in range(2, 11):
        try:
            fleet.get_agent(candidate)
        except KeyError:
            return candidate
        candidate = f"{base}_{index}"
    raise ValueError(f"Could not generate a unique clone name for '{source}' (tried up to _clone_10).")


def _execute_sql(fleet, tool_input: dict, agent: dict) -> dict:
    from fleet.sql_read import run_query
    from fleet.vault import redact
    url = fleet.get_secret("SUPABASE_DB_URL")
    if not url:
        return {
            "ok": False,
            "output": "Store SUPABASE_DB_URL in Settings. It is the Postgres connection string. The query was not sent.",
        }
    result = run_query(url, tool_input.get("sql") or "", int(tool_input.get("max_rows") or 10))
    result["output"] = redact(result.get("output") or "", [url])
    return result


_TOOLS: list[Tool] = []

register(
    "bash",
    "Run a shell command in the app workspace. Git writes on protected branches are blocked. Settings variables are not in the environment.",
    [
        Parameter("command", "string", True, "The shell command."),
        Parameter("cwd", "string", False, "Working directory. Defaults to the app checkout."),
    ],
    _bash,
)
register(
    "file_editor",
    "View, create, or edit a file inside the app workspace. Paths outside that directory are refused.",
    [
        Parameter("command", "string", True, "view, create, str_replace, or insert."),
        Parameter("path", "string", True, "File path inside the workspace."),
        Parameter("file_text", "string", False, "Contents for create."),
        Parameter("old_str", "string", False, "Text to replace. It must match once."),
        Parameter("new_str", "string", False, "Replacement or inserted text."),
        Parameter("insert_line", "integer", False, "Line index for insert."),
        Parameter("view_start", "integer", False, "First line to view, counting from 1."),
        Parameter("view_end", "integer", False, "Last line to view."),
        Parameter("cwd", "string", False, "Workspace root. Defaults to the app checkout."),
    ],
    _file_editor,
)
register(
    "qa",
    "Run this app's regression suite. The suite receives Settings variables. Platform tokens stay out. Output is redacted before it is stored.",
    [Parameter("issue_id", "integer", False, "Issue this run is for. Deploy checks the latest run for this issue.")],
    _qa,
)
register(
    "deploy",
    "Deploy this app. Refuses unless the latest QA run for the issue passed. The Netlify or Render token stays inside the tool.",
    [Parameter("issue_id", "integer", True, "Issue whose latest QA run must have passed.")],
    _deploy,
)
register(
    "github_issue",
    "List, create, comment on, close, or code a GitHub issue, or open a pull request. The GitHub token stays inside the tool. work checks out jops/issue-{number} and runs the coder.",
    [
        Parameter("action", "string", True, "list, create, comment, close, open_pr, or work."),
        Parameter("title", "string", False, "Issue or pull request title."),
        Parameter("body", "string", False, "Issue, comment, or pull request body."),
        Parameter("number", "integer", False, "GitHub issue number for comment, close, or work."),
        Parameter("issue_id", "integer", False, "Local issue id for comment, close, or work."),
        Parameter("head", "string", False, "Branch to merge, for open_pr."),
        Parameter("base", "string", False, "Base branch. Defaults to the app default branch."),
        Parameter("state", "string", False, "list filter: open, closed, or all."),
    ],
    _github_issue,
)
register(
    "logs",
    "Read this app's Netlify and Render logs and count ok and failed for each catalog step. Tokens stay inside the tool.",
    [
        Parameter("workflow", "string", False, "Limit the breakdown to one workflow."),
        Parameter("step", "string", False, "Limit the breakdown to one step."),
    ],
    _logs,
)
register(
    "agent_manager",
    "Manage agents: list, get, create, update, delete, or clone. Opt-in. Create requires name, display_name, description, and instructions. Update changes only the fields that are sent.",
    [
        Parameter("action", "string", True, "list, get, create, update, delete, or clone."),
        Parameter("agent_id", "string", False, "Agent id. Required for get, update, delete, and clone."),
        Parameter("name", "string", False, "Agent id. Lowercase letters, digits, hyphens, and underscores. Required for create. On update, a new name renames the agent. On clone, the new agent's id."),
        Parameter("display_name", "string", False, "Name shown in the UI. Required for create."),
        Parameter("description", "string", False, "Short description of what the agent does. Required for create."),
        Parameter("instructions", "string", False, "System prompt. Required for create. On update, omit it to leave the prompt unchanged."),
        Parameter("model", "string", False, "Model id. Defaults to claude-sonnet-5-5 on create."),
        Parameter("temperature", "number", False, "Sampling temperature from 0 to 1. Defaults to 0.7 on create."),
        Parameter("max_tokens", "integer", False, "Maximum tokens per response. Defaults to 42000 on create."),
        Parameter("department", "string", False, "Label used to group agents. Defaults to General on create."),
        Parameter("app_id", "string", False, "Product id. Defaults to the current agent's product on create."),
        Parameter("tools", "string", False, "JSON array of tool names. Omit on update to leave them unchanged."),
        Parameter("skills", "string", False, "JSON array of skill names. Omit on update to leave them unchanged."),
    ],
    _agent_manager,
)
def _slack(fleet, tool_input: dict, agent: dict) -> dict:
    from fleet.credentials import slack_bot_token, slack_read
    app = fleet.get_app(agent["app_id"])
    token = slack_bot_token(fleet)
    if not token:
        return {"ok": False, "output": "Store the Jarvis bot token as SLACK_BOT_TOKEN. Jonathan's user token is not read."}
    channel = (tool_input.get("channel") or app.get("slack_channel") or "").strip()
    if not channel:
        return {"ok": False, "output": "This product has no Slack channel."}
    thread = (tool_input.get("thread_ts") or "").strip()
    limit = min(int(tool_input.get("limit") or 20), 100)
    query = {"channel": channel, "limit": str(limit)}
    method = "conversations.replies" if thread else "conversations.history"
    if thread:
        query["ts"] = thread
    try:
        payload = slack_read(token, method, query)
    except RuntimeError as exc:
        return {"ok": False, "output": str(exc)}
    except Exception as exc:
        return {"ok": False, "output": f"Slack could not be reached. {exc}"}
    if not payload.get("ok"):
        return {"ok": False, "output": f"Slack refused the read ({payload.get('error') or 'unknown'})."}
    lines = []
    for message in payload.get("messages") or []:
        text = (message.get("text") or "").replace(token, "[redacted]")
        who = message.get("user") or message.get("bot_id") or "unknown"
        lines.append(f"{who} {message.get('ts') or ''}: {text}")
    return {"ok": True, "output": "\n".join(lines), "channel": channel}


register(
    "execute_sql",
    "Run one read-only SQL query against the app database. SUPABASE_DB_URL stays in Settings. Writes are refused. PostgreSQL is opened read-only.",
    [
        Parameter("sql", "string", True, "One SELECT or WITH query."),
        Parameter("max_rows", "integer", False, "Rows to return. Default 10. Maximum 1000."),
    ],
    _execute_sql,
)
register(
    "slack",
    "Read a Slack channel or thread. Posting, reacting, and joining are refused. Jonathan's user token is never used.",
    [
        Parameter("channel", "string", False, "Channel id. Defaults to the product slack_channel."),
        Parameter("thread_ts", "string", False, "Thread timestamp. When set, the tool reads that thread."),
        Parameter("limit", "integer", False, "Messages to return. Default 20. Maximum 100."),
    ],
    _slack,
)


# ---------------------------------------------------------------------------
# Jira (read-only)
# ---------------------------------------------------------------------------

def _jira_creds(fleet):
    """Return (server_url, auth_tuple) or raise."""
    import urllib.request
    server = fleet.get_secret("JIRA_SERVER_URL")
    email = fleet.get_secret("JIRA_EMAIL")
    token = fleet.get_secret("JIRA_API_TOKEN")
    if not all((server, email, token)):
        raise ValueError("Store JIRA_SERVER_URL, JIRA_EMAIL, and JIRA_API_TOKEN in Settings.")
    return server.rstrip("/"), (email, token)


def _jira_request(server, auth, path, params=None):
    import urllib.request, urllib.parse, base64
    url = f"{server}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    cred = base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
    req = urllib.request.Request(url, headers={
        "Accept": "application/json",
        "Authorization": f"Basic {cred}",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        import json as _json
        return _json.loads(resp.read().decode())


def _flatten_adf(node):
    """Extract text from Jira Atlassian Document Format."""
    if isinstance(node, str):
        return node
    if isinstance(node, dict):
        if node.get("type") == "text":
            return node.get("text", "")
        return " ".join(_flatten_adf(c) for c in node.get("content", []))
    if isinstance(node, list):
        return " ".join(_flatten_adf(item) for item in node)
    return ""


def _jira_get_issue(fleet, tool_input: dict, agent: dict) -> dict:
    key = (tool_input.get("issue_key") or "").strip().upper()
    if not key:
        return {"ok": False, "output": "issue_key is required."}
    try:
        server, auth = _jira_creds(fleet)
    except ValueError as exc:
        return {"ok": False, "output": str(exc)}
    try:
        issue = _jira_request(server, auth, f"/rest/api/3/issue/{key}",
                              {"fields": "summary,status,assignee,labels,description,statuscategorychangedate"})
    except Exception as exc:
        return {"ok": False, "output": f"Jira fetch failed: {exc}"}
    fields = issue.get("fields") or {}
    # Fetch comments
    comments = []
    try:
        cdata = _jira_request(server, auth, f"/rest/api/3/issue/{key}/comment", {"maxResults": "50"})
        for c in (cdata.get("comments") or [])[-10:]:
            body = c.get("body", {})
            text = _flatten_adf(body) if isinstance(body, dict) else str(body)
            comments.append({
                "created": c.get("created"),
                "author": ((c.get("author") or {}).get("displayName")),
                "text": (text or "")[:500],
            })
    except Exception:
        pass
    return {"ok": True, "output": {
        "key": issue.get("key"),
        "summary": fields.get("summary"),
        "status": ((fields.get("status") or {}).get("name")),
        "assignee": ((fields.get("assignee") or {}).get("displayName")),
        "labels": fields.get("labels") or [],
        "days_in_status": _days_in_status(fields.get("statuscategorychangedate")),
        "comments": comments,
    }}


def _days_in_status(changed_date: str | None) -> int | None:
    if not changed_date:
        return None
    from datetime import datetime, timezone
    try:
        dt = datetime.fromisoformat(changed_date.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - dt).days
    except Exception:
        return None


def _jira_board(fleet, tool_input: dict, agent: dict) -> dict:
    try:
        server, auth = _jira_creds(fleet)
    except ValueError as exc:
        return {"ok": False, "output": str(exc)}
    project = (tool_input.get("project") or "TSP").strip().upper()
    labels = tool_input.get("labels") or "QRTSelected,AiAuto"
    label_list = [l.strip() for l in labels.split(",") if l.strip()]
    label_clause = " OR ".join(f'labels = "{l}"' for l in label_list)
    jql = f'project = "{project}" AND ({label_clause}) AND statusCategory != Done'
    try:
        data = _jira_request(server, auth, "/rest/api/3/search/jql", {
            "jql": jql,
            "fields": "key,summary,status,assignee,labels,statuscategorychangedate",
            "maxResults": "100",
        })
    except Exception as exc:
        return {"ok": False, "output": f"Jira board fetch failed: {exc}"}
    by_status: dict[str, list] = {}
    for issue in data.get("issues") or []:
        f = issue.get("fields") or {}
        status = ((f.get("status") or {}).get("name")) or "Unknown"
        entry = {
            "key": issue.get("key"),
            "summary": (f.get("summary") or "")[:100],
            "assignee": ((f.get("assignee") or {}).get("displayName")),
            "days_in_status": _days_in_status(f.get("statuscategorychangedate")),
        }
        by_status.setdefault(status, []).append(entry)
    # Sort each group by days_in_status descending
    for entries in by_status.values():
        entries.sort(key=lambda e: e.get("days_in_status") or 0, reverse=True)
    return {"ok": True, "output": {
        "total": len(data.get("issues") or []),
        "by_status": by_status,
    }}


register(
    "jira_get_issue",
    "Read a Jira issue: status, assignee, labels, days in current status, and recent comments. Read-only.",
    [Parameter("issue_key", "string", True, "Jira issue key, e.g. TSP-1234.")],
    _jira_get_issue,
)
register(
    "jira_board",
    "Snapshot of active Jira board tickets grouped by status. Shows days in status to find stale items. Read-only.",
    [
        Parameter("project", "string", False, "Jira project key. Default TSP."),
        Parameter("labels", "string", False, "Comma-separated labels to filter. Default QRTSelected,AiAuto."),
    ],
    _jira_board,
)


# ---------------------------------------------------------------------------
# TeamSupport (read-only)
# ---------------------------------------------------------------------------

def _ts_creds(fleet):
    """Return (base_url, auth_tuple) or raise."""
    username = fleet.get_secret("TEAMSUPPORT_USERNAME")
    password = fleet.get_secret("TEAMSUPPORT_PASSWORD")
    if not all((username, password)):
        raise ValueError("Store TEAMSUPPORT_USERNAME and TEAMSUPPORT_PASSWORD in Settings.")
    base = fleet.get_secret("TEAMSUPPORT_URL") or "https://app.na5.teamsupport.com/api/json/tickets/"
    return base.rstrip("/") + "/", (username, password)


def _ts_request(base_url, auth, path=""):
    import urllib.request, base64
    url = f"{base_url}{path}"
    cred = base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
    req = urllib.request.Request(url, headers={
        "Accept": "application/json",
        "User-Agent": "cloud agent",
        "Authorization": f"Basic {cred}",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        import json as _json
        return _json.loads(resp.read().decode())


def _ts_get_ticket(fleet, tool_input: dict, agent: dict) -> dict:
    ticket_number = (tool_input.get("ticket_number") or "").strip()
    if not ticket_number:
        return {"ok": False, "output": "ticket_number is required."}
    try:
        base, auth = _ts_creds(fleet)
    except ValueError as exc:
        return {"ok": False, "output": str(exc)}
    try:
        data = _ts_request(base, auth, f"{ticket_number}?include=all")
    except Exception as exc:
        return {"ok": False, "output": f"TeamSupport fetch failed: {exc}"}
    info = data.get("Ticket") or {}
    return {"ok": True, "output": {
        "number": info.get("TicketNumber") or ticket_number,
        "id": info.get("TicketID"),
        "name": info.get("Name"),
        "status": info.get("Status"),
        "type": info.get("TicketType"),
        "severity": info.get("Severity"),
        "jira_links": info.get("JiraLinks"),
    }}


def _ts_get_actions(fleet, tool_input: dict, agent: dict) -> dict:
    ticket_number = (tool_input.get("ticket_number") or "").strip()
    if not ticket_number:
        return {"ok": False, "output": "ticket_number is required."}
    limit = min(int(tool_input.get("limit") or 10), 50)
    try:
        base, auth = _ts_creds(fleet)
    except ValueError as exc:
        return {"ok": False, "output": str(exc)}
    try:
        data = _ts_request(base, auth, f"{ticket_number}/actions")
    except Exception as exc:
        return {"ok": False, "output": f"TeamSupport actions fetch failed: {exc}"}
    actions = data.get("Actions") or []
    # Return most recent actions
    trimmed = []
    for a in actions[-limit:]:
        text = a.get("Description") or ""
        # Strip HTML if present
        if "<" in text:
            import re
            text = re.sub(r"<[^>]+>", " ", text)
            text = " ".join(text.split())
        trimmed.append({
            "date": a.get("DateCreated"),
            "creator": a.get("CreatorName"),
            "type": a.get("ActionType"),
            "text": text[:800],
        })
    return {"ok": True, "output": {"ticket_number": ticket_number, "actions": trimmed}}


register(
    "ts_get_ticket",
    "Read a TeamSupport ticket by number: name, status, type, severity, and Jira links. Read-only.",
    [Parameter("ticket_number", "string", True, "TeamSupport ticket number.")],
    _ts_get_ticket,
)
register(
    "ts_get_actions",
    "Read recent TeamSupport ticket actions (comments). Read-only. Use to check comment volume and content.",
    [
        Parameter("ticket_number", "string", True, "TeamSupport ticket number."),
        Parameter("limit", "integer", False, "Actions to return. Default 10. Maximum 50."),
    ],
    _ts_get_actions,
)
