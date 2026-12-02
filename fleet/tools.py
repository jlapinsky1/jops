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
        for key in ("file_text", "old_str", "new_str", "insert_line")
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


def _agent_public(record: dict) -> dict:
    return {
        "id": record["id"],
        "app_id": record["app_id"],
        "instructions": record.get("instructions") or "",
        "skills": record.get("skills") or [],
        "tools": record.get("tools") or [],
    }


def _agent_manager(fleet, tool_input: dict, agent: dict) -> dict:
    """QRT agent_manager, on JOPS records: list, get, create, update, clone, delete."""
    from fleet.console import create_agent, snapshot
    action = (tool_input.get("action") or "").strip()
    agent_id = (tool_input.get("agent_id") or "").strip()
    try:
        if action == "list":
            rows = [_agent_public(row) for row in snapshot(fleet)["agents"]]
            for row in rows:
                row.pop("instructions", None)
            return {"ok": True, "output": rows}
        if action == "get":
            if not agent_id:
                return {"ok": False, "output": "get requires agent_id."}
            return {"ok": True, "output": _agent_public(fleet.get_agent(agent_id))}
        if action == "create":
            saved = create_agent(fleet, {
                "id": agent_id,
                "app_id": (tool_input.get("app_id") or agent["app_id"]).strip(),
                "instructions": tool_input.get("instructions") or "",
                "skills": _as_list(tool_input.get("skills")) or [],
                "tools": _as_list(tool_input.get("tools")) or [],
            })
            return {"ok": True, "output": _agent_public(saved)}
        if action == "update":
            if not agent_id:
                return {"ok": False, "output": "update requires agent_id."}
            current = fleet.get_agent(agent_id)
            saved = create_agent(fleet, {
                "id": agent_id,
                "app_id": (tool_input.get("app_id") or current["app_id"]).strip(),
                "instructions": current["instructions"] if "instructions" not in tool_input else (tool_input.get("instructions") or ""),
                "skills": current["skills"] if tool_input.get("skills") is None else (_as_list(tool_input.get("skills")) or []),
                "tools": current["tools"] if tool_input.get("tools") is None else (_as_list(tool_input.get("tools")) or []),
            }, replace=True)
            return {"ok": True, "output": _agent_public(saved)}
        if action == "clone":
            if not agent_id:
                return {"ok": False, "output": "clone requires agent_id."}
            new_id = (tool_input.get("new_id") or "").strip()
            if not new_id:
                return {"ok": False, "output": "clone requires new_id."}
            current = fleet.get_agent(agent_id)
            saved = create_agent(fleet, {**_agent_public(current), "id": new_id})
            return {"ok": True, "output": _agent_public(saved)}
        if action == "delete":
            if not agent_id:
                return {"ok": False, "output": "delete requires agent_id."}
            fleet.get_agent(agent_id)
            with fleet._conn() as conn:
                conn.execute("DELETE FROM agents WHERE id=?", (agent_id,))
            return {"ok": True, "output": f"Deleted {agent_id}."}
        return {"ok": False, "output": "action must be list, get, create, update, clone, or delete."}
    except (ValueError, KeyError, json.JSONDecodeError) as exc:
        return {"ok": False, "output": str(exc)}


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
    "List, get, create, update, clone, or delete an agent. Create and update store the instructions as that agent's system prompt. Skills and tools must already exist.",
    [
        Parameter("action", "string", True, "list, get, create, update, clone, or delete."),
        Parameter("agent_id", "string", False, "Agent id. Lowercase letters, digits, and single hyphens. Required for get, create, update, clone, and delete."),
        Parameter("new_id", "string", False, "Id for the cloned agent."),
        Parameter("app_id", "string", False, "Product id. Defaults to the current agent's product on create."),
        Parameter("instructions", "string", False, "System prompt. Required for a useful create. On update, omit it to leave the prompt unchanged."),
        Parameter("skills", "string", False, "JSON array of skill names. On update, omit to leave them unchanged."),
        Parameter("tools", "string", False, "JSON array of tool names. On update, omit to leave them unchanged."),
    ],
    _agent_manager,
)
register(
    "execute_sql",
    "Run one read-only SQL query against the app database. SUPABASE_DB_URL stays in Settings. Writes are refused. PostgreSQL is opened read-only.",
    [
        Parameter("sql", "string", True, "One SELECT or WITH query."),
        Parameter("max_rows", "integer", False, "Rows to return. Default 10. Maximum 1000."),
    ],
    _execute_sql,
)
