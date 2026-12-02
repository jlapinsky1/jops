"""The tool registry. One record is the catalog, the model schema, and the call.

Adding a tool means one register() call. The Tools page, the agent checkboxes,
and the model loop all read this list.
"""

from __future__ import annotations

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
    "execute_sql",
    "Run one read-only SQL query against the app database. SUPABASE_DB_URL stays in Settings. Writes are refused. PostgreSQL is opened read-only.",
    [
        Parameter("sql", "string", True, "One SELECT or WITH query."),
        Parameter("max_rows", "integer", False, "Rows to return. Default 10. Maximum 1000."),
    ],
    _execute_sql,
)
