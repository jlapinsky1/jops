"""Agent role files: agents/<role>.md.

A role is written once. Frontmatter holds the settings, skills, and tools every
product's copy gets. The body is the system prompt. A product's app.json turns a
role on and adds the skills and tools that are specific to that product.
"""

from __future__ import annotations

import re
from pathlib import Path

ROLE_RE = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")


def parse_agent_md(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        raise ValueError("An agent file must start with --- frontmatter.")
    end = text.find("\n---", 3)
    if end < 0:
        raise ValueError("Frontmatter must close with a line that is just ---.")
    fields: dict = {}
    for line in text[4:end].splitlines():
        if not line.strip() or ":" not in line:
            continue
        key, value = line.split(":", 1)
        fields[key.strip()] = _value(value.strip())
    body = text[end + 4:].strip("\n") + "\n"
    name = fields.get("name") or ""
    if not ROLE_RE.match(str(name)):
        raise ValueError("Role name must be lowercase letters, digits, and single hyphens.")
    for key in ("display_name", "description"):
        if not fields.get(key):
            raise ValueError(f"Frontmatter {key} is required.")
    if not body.strip():
        raise ValueError("The body is the system prompt and cannot be empty.")
    return fields, body


def load_role(agents_dir: Path, role: str) -> tuple[dict, str]:
    path = Path(agents_dir) / f"{role}.md"
    if not path.is_file():
        raise ValueError(f"No role file agents/{role}.md for the role '{role}'.")
    fields, body = parse_agent_md(path.read_text())
    if fields["name"] != role:
        raise ValueError(f"agents/{role}.md names itself '{fields['name']}'.")
    return fields, body


def role_agent_id(app_id: str, role: str, shared: bool) -> str:
    return role if shared else f"{app_id}-{role}"


def build_agent(app: dict, role: str, fields: dict, body: str, grants: dict | None) -> dict:
    """One agent record for one product: the role's settings plus the product's grants."""
    grants = grants or {}
    product = app.get("name") or app["id"]
    shared = bool(fields.get("shared"))
    display = fields["display_name"] if shared else f"{product} {fields['display_name']}"
    return {
        "id": role_agent_id(app["id"], role, shared),
        "app_id": app["id"],
        "role": role,
        "display_name": display,
        "description": fields["description"].replace("{product}", product),
        "department": fields.get("department") or "General",
        "model": fields.get("model") or "claude-sonnet-5-5",
        "temperature": float(fields.get("temperature", 0.7)),
        "max_tokens": int(fields.get("max_tokens") or 16000),
        "instructions": body.replace("{product}", product),
        "skills": _merge(fields.get("skills"), grants.get("skills")),
        "tools": _merge(fields.get("tools"), grants.get("tools")),
    }


def _merge(base, extra) -> list[str]:
    merged: list[str] = []
    for name in list(base or []) + list(extra or []):
        if name not in merged:
            merged.append(name)
    return merged


def _value(raw: str):
    text = raw.strip().strip('"').strip("'")
    if raw.startswith("[") and raw.endswith("]"):
        return [part.strip().strip('"').strip("'") for part in raw[1:-1].split(",") if part.strip()]
    if text.lower() in ("true", "false"):
        return text.lower() == "true"
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text
