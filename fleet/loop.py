"""One agent turn, in the same shape AI QRT uses.

The system prompt names the skills. It does not paste them in.
Each skill the agent carries becomes a tool, skill_{name}. Calling it loads the
SKILL.md. skill_resource then lists files or runs the skill script.
Engine tools are only the ones checked on the agent.
"""

from __future__ import annotations

from fleet.skill_md import parse_skill_md
from fleet.skill_runner import run_skill_script
from fleet.tools import schemas_for

SKILL_TOOL_PREFIX = "skill_"


def build_turn(fleet, agent: dict) -> tuple[str, list[dict]]:
    system = agent.get("instructions") or ""
    skill_tools = []
    names = []
    for skill_name in agent.get("skills") or []:
        record = _skill(fleet, skill_name)
        if not record:
            continue
        names.append(skill_name)
        tool_name = f"{SKILL_TOOL_PREFIX}{skill_name.replace('-', '_')}"
        description = _description(skill_name, record["instructions"])
        skill_tools.append({
            "name": tool_name,
            "description": (
                f"Load the {skill_name} skill for detailed instructions and examples. "
                f"{description} "
                "Call this tool to get the procedure before acting on it."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "context": {
                        "type": "string",
                        "description": "Optional: what you are trying to accomplish.",
                    }
                },
                "required": [],
            },
        })
    if names:
        lines = ["", "", "## Available Skills", "", "Call the skill tool directly to load detailed instructions:", ""]
        for skill_name in names:
            record = _skill(fleet, skill_name)
            tool_name = f"{SKILL_TOOL_PREFIX}{skill_name.replace('-', '_')}"
            lines.append(f"- **{tool_name}**: {_description(skill_name, record['instructions'])}")
        lines.append("")
        lines.append("After loading a skill, use `skill_resource` to read its files or execute its script.")
        system += "\n".join(lines)
        skill_tools.append(_resource_schema())
    engine = schemas_for(set(agent.get("tools") or []))
    return system, skill_tools + engine


def dispatch(fleet, name: str, tool_input: dict, agent: dict):
    """Skill load, then skill_resource, then a registered engine tool."""
    if name == "skill_resource":
        return _resource(fleet, tool_input or {}, agent)
    skill_name = _skill_name_from_tool(name)
    if skill_name:
        return _load(fleet, skill_name, (tool_input or {}).get("context"))
    from fleet.tools import execute
    return execute(fleet, name, tool_input, agent)


def _skill_name_from_tool(tool_name: str) -> str | None:
    if not tool_name.startswith(SKILL_TOOL_PREFIX) or tool_name == "skill_resource":
        return None
    return tool_name[len(SKILL_TOOL_PREFIX):].replace("_", "-")


def _load(fleet, skill_name: str, context: str | None) -> dict:
    record = _skill(fleet, skill_name)
    if not record:
        known = ", ".join(row["name"] for row in _all_skills(fleet)) or "(none)"
        return {"ok": False, "output": f"Skill '{skill_name}' not found. Available skills: {known}"}
    files = _files(fleet, skill_name)
    parts = [f"# {skill_name}", "", record["instructions"]]
    if context:
        parts.extend(["", f"Context: {context}"])
    if files:
        parts.extend(["", "## Available Resources", "", "Use `skill_resource` to read or execute these:", ""])
        parts.extend(f"- `{path}`" for path in files)
    return {"ok": True, "output": "\n".join(parts)}


def _resource(fleet, tool_input: dict, agent: dict) -> dict:
    action = (tool_input.get("action") or "").strip()
    skill_name = (tool_input.get("skill_name") or "").strip()
    allowed = set(agent.get("skills") or [])
    if skill_name not in allowed:
        return {"ok": False, "output": "This agent does not carry that skill."}
    if action == "list":
        files = ["SKILL.md", *_files(fleet, skill_name)]
        return {"ok": True, "output": "\n".join(files)}
    if action == "resource":
        path = tool_input.get("path") or "SKILL.md"
        if path == "SKILL.md":
            record = _skill(fleet, skill_name)
            return {"ok": bool(record), "output": record["instructions"] if record else "Missing SKILL.md"}
        content = _file(fleet, skill_name, path)
        if content is None:
            return {"ok": False, "output": f"No file {path}"}
        return {"ok": True, "output": content}
    if action == "execute":
        path = tool_input.get("path") or "scripts/main.py"
        if path != "scripts/main.py":
            return {"ok": False, "output": "JOPS runs scripts/main.py. Other paths are not executed."}
        try:
            return run_skill_script(fleet, skill_name)
        except ValueError as exc:
            return {"ok": False, "output": str(exc)}
    return {"ok": False, "output": "action must be list, resource, or execute."}


def _resource_schema() -> dict:
    return {
        "name": "skill_resource",
        "description": (
            "Read a skill file or execute its script after the skill has been loaded. "
            "execute runs scripts/main.py. That process receives Settings variables. Bash does not."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "skill_name": {"type": "string", "description": "Skill to open."},
                "action": {"type": "string", "description": "list, resource, or execute."},
                "path": {"type": "string", "description": "SKILL.md or scripts/main.py. Defaults depend on the action."},
            },
            "required": ["skill_name", "action"],
        },
    }


def _description(skill_name: str, instructions: str) -> str:
    try:
        return parse_skill_md(instructions)[0]["description"]
    except ValueError:
        for line in instructions.splitlines():
            text = line.strip("# ").strip()
            if text:
                return text[:240]
        return skill_name


def _skill(fleet, name: str):
    with fleet._conn() as conn:
        row = conn.execute("SELECT name, instructions FROM skills WHERE name=?", (name,)).fetchone()
    return dict(row) if row else None


def _all_skills(fleet) -> list:
    with fleet._conn() as conn:
        return [dict(row) for row in conn.execute("SELECT name FROM skills ORDER BY name")]


def _files(fleet, skill_name: str) -> list[str]:
    with fleet._conn() as conn:
        rows = conn.execute(
            "SELECT path FROM skill_files WHERE skill_name=? ORDER BY path",
            (skill_name,),
        ).fetchall()
    return [row["path"] for row in rows]


def _file(fleet, skill_name: str, path: str) -> str | None:
    with fleet._conn() as conn:
        row = conn.execute(
            "SELECT content FROM skill_files WHERE skill_name=? AND path=?",
            (skill_name, path),
        ).fetchone()
    return row["content"] if row else None
