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


_EDIT_ACTIONS = {"create_skill", "write", "str_replace", "insert", "delete"}
_FILE_CAP = 100_000


def _resource(fleet, tool_input: dict, agent: dict) -> dict:
    action = (tool_input.get("action") or "").strip()
    skill_name = (tool_input.get("skill_name") or "").strip()
    allowed = set(agent.get("skills") or [])
    creator = "skill-creator" in allowed
    if action in _EDIT_ACTIONS:
        if not creator:
            return {"ok": False, "output": "This agent does not carry skill-creator."}
        try:
            return _edit_skill(fleet, action, skill_name, tool_input)
        except ValueError as exc:
            return {"ok": False, "output": str(exc)}
    if skill_name not in allowed and not (creator and action in {"list", "resource"}):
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
    return {"ok": False, "output": "action must be list, resource, execute, write, str_replace, insert, delete, or create_skill."}


def _edit_skill(fleet, action: str, skill_name: str, tool_input: dict) -> dict:
    """QRT skill_resource edits. create_skill makes a new skill. The other actions change its files."""
    if action == "create_skill":
        content = tool_input.get("content") or ""
        if not str(content).strip():
            return {"ok": False, "output": "Error: 'content' is required for 'create_skill' action (provide SKILL.md text)."}
        if len(content.encode()) > _FILE_CAP:
            return {"ok": False, "output": f"Validation error — file too large: {len(content.encode()):,} bytes exceeds limit of {_FILE_CAP:,} bytes."}
        try:
            parsed, _body = parse_skill_md(content)
        except ValueError as exc:
            return {"ok": False, "output": f"Validation error — SKILL.md rejected:\n{exc}"}
        if parsed["name"] != skill_name:
            return {"ok": False, "output": f"Validation error: frontmatter name '{parsed['name']}' must equal the registered skill name '{skill_name}'."}
        if _skill(fleet, skill_name):
            return {"ok": False, "output": f"Error creating skill: A skill named '{skill_name}' already exists."}
        fleet.save_skill(skill_name, content)
        return {"ok": True, "output": f"Skill '{skill_name}' created successfully. It is immediately activatable. Add more files with action='write'."}
    if not _skill(fleet, skill_name):
        return {"ok": False, "output": f"Skill '{skill_name}' not found."}
    path = _skill_path(tool_input.get("path") or "")
    if action == "write":
        content = tool_input.get("content")
        if content is None:
            return {"ok": False, "output": "Error: 'content' is required for 'write' action."}
        text = str(content)
        _reject_large(text)
        if path == "SKILL.md":
            _require_skill_md(text, skill_name)
            fleet.save_skill(skill_name, text)
        else:
            _write_file(fleet, skill_name, path, text)
        return {"ok": True, "output": f"File '{path}' written successfully to skill '{skill_name}'."}
    if action == "delete":
        if path == "SKILL.md":
            return {"ok": False, "output": "Cannot delete SKILL.md. To remove the entire skill, use the Skills page."}
        if _file(fleet, skill_name, path) is None:
            return {"ok": False, "output": f"File '{path}' not found in skill '{skill_name}'."}
        with fleet._conn() as conn:
            conn.execute("DELETE FROM skill_files WHERE skill_name=? AND path=?", (skill_name, path))
        return {"ok": True, "output": f"File '{path}' deleted from skill '{skill_name}'."}
    text = _read_skill_text(fleet, skill_name, path)
    if text is None:
        return {"ok": False, "output": f"File '{path}' not found in skill '{skill_name}'."}
    if action == "str_replace":
        old = tool_input.get("old_str")
        if old is None:
            return {"ok": False, "output": "Error: 'old_str' is required for 'str_replace' action."}
        found = text.count(old)
        if found == 0:
            return {"ok": False, "output": "Error: The specified text was not found in the file."}
        if found > 1:
            return {"ok": False, "output": f"Error: Found {found} occurrences of the specified text. The replacement must be unique."}
        new_str = tool_input.get("new_str")
        updated = text.replace(old, "" if new_str is None else str(new_str), 1)
        _store_skill_text(fleet, skill_name, path, updated)
        return {"ok": True, "output": f"Successfully replaced text in '{path}' of skill '{skill_name}'."}
    if action == "insert":
        if tool_input.get("insert_line") is None:
            return {"ok": False, "output": "Error: 'insert_line' is required for 'insert' action."}
        if tool_input.get("new_str") is None:
            return {"ok": False, "output": "Error: 'new_str' is required for 'insert' action."}
        try:
            insert_line = int(tool_input.get("insert_line"))
        except (TypeError, ValueError):
            return {"ok": False, "output": "Error: 'insert_line' must be an integer."}
        lines = text.splitlines(keepends=True)
        if insert_line < 0 or insert_line > len(lines):
            return {"ok": False, "output": f"Invalid line number. The file has {len(lines)} lines."}
        insert_str = str(tool_input.get("new_str"))
        if insert_line < len(lines) and not insert_str.endswith("\n"):
            insert_str += "\n"
        lines.insert(insert_line, insert_str)
        _store_skill_text(fleet, skill_name, path, "".join(lines))
        return {"ok": True, "output": f"Successfully inserted text after line {insert_line} in '{path}' of skill '{skill_name}'."}
    return {"ok": False, "output": "action must be list, resource, execute, write, str_replace, insert, delete, or create_skill."}


def _skill_path(path: str) -> str:
    cleaned = str(path).replace("\\", "/").strip()
    if not cleaned or cleaned.startswith("/") or ".." in cleaned.split("/"):
        raise ValueError("Validation error — path rejected: path must be relative and stay inside the skill.")
    if cleaned != "SKILL.md" and not cleaned.startswith(("scripts/", "references/", "assets/", "examples/")):
        raise ValueError("Validation error — path rejected: use SKILL.md or a file under scripts/, references/, assets/, or examples/.")
    if cleaned.endswith("/"):
        raise ValueError("Validation error — path rejected: path must be a file.")
    return cleaned


def _reject_large(text: str) -> None:
    if len(text.encode()) > _FILE_CAP:
        raise ValueError(f"Validation error — file too large: {len(text.encode()):,} bytes exceeds limit of {_FILE_CAP:,} bytes.")


def _require_skill_md(text: str, skill_name: str) -> None:
    parsed, _body = parse_skill_md(text)
    if parsed["name"] != skill_name:
        raise ValueError(f"Validation error: frontmatter name '{parsed['name']}' must equal skill name '{skill_name}'.")


def _read_skill_text(fleet, skill_name: str, path: str) -> str | None:
    if path == "SKILL.md":
        record = _skill(fleet, skill_name)
        return record["instructions"] if record else None
    return _file(fleet, skill_name, path)


def _store_skill_text(fleet, skill_name: str, path: str, text: str) -> None:
    _reject_large(text)
    if path == "SKILL.md":
        _require_skill_md(text, skill_name)
        fleet.save_skill(skill_name, text)
        return
    _write_file(fleet, skill_name, path, text)


def _write_file(fleet, skill_name: str, path: str, text: str) -> None:
    with fleet._conn() as conn:
        conn.execute(
            """INSERT INTO skill_files(skill_name, path, content) VALUES(?,?,?)
               ON CONFLICT(skill_name, path) DO UPDATE SET content=excluded.content""",
            (skill_name, path, text),
        )


def _resource_schema() -> dict:
    return {
        "name": "skill_resource",
        "description": (
            "Read or edit a skill, or create one. execute runs scripts/main.py and that process receives Settings variables. "
            "create_skill, write, str_replace, insert, and delete require the skill-creator skill."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "skill_name": {"type": "string", "description": "Skill to open. For create_skill, the new skill name."},
                "action": {"type": "string", "description": "list, resource, execute, write, str_replace, insert, delete, or create_skill."},
                "path": {"type": "string", "description": "SKILL.md or a file under scripts/, references/, assets/, or examples/."},
                "content": {"type": "string", "description": "Full file text for write, or the SKILL.md text for create_skill."},
                "old_str": {"type": "string", "description": "Exact text to replace. It must match once."},
                "new_str": {"type": "string", "description": "Replacement for str_replace, or the text to insert."},
                "insert_line": {"type": "integer", "description": "Insert new_str after this line. 0 inserts before the first line."},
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
