"""SKILL.md frontmatter, the same shape AI QRT requires."""

from __future__ import annotations

import re

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
SECRET_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
from fleet.vault import INJECT_DENY

# These grant access to every other secret. A skill manifest cannot request them.
SECRET_DENY = INJECT_DENY


def parse_skill_md(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        raise ValueError("SKILL.md must start with --- frontmatter.")
    end = text.find("\n---", 3)
    if end < 0:
        raise ValueError("Frontmatter must close with a line that is just ---.")
    raw = text[4:end]
    body = text[end + 4 :].lstrip("\n")
    fields: dict[str, str] = {}
    secrets: list[str] = []
    in_secrets = False
    for line in raw.splitlines():
        if not line.strip():
            continue
        if line.startswith("secrets:"):
            in_secrets = True
            inline = line.split(":", 1)[1].strip()
            if inline.startswith("[") and inline.endswith("]"):
                secrets.extend(_secret(part.strip()) for part in inline[1:-1].split(",") if part.strip())
            continue
        if in_secrets:
            if line.startswith((" ", "\t")) and line.strip().startswith("-"):
                secrets.append(_secret(line.strip()[1:].strip()))
                continue
            in_secrets = False
        if ":" not in line or line.startswith((" ", "\t")):
            continue
        key, value = line.split(":", 1)
        fields[key.strip()] = value.strip().strip('"').strip("'")
    name = fields.get("name") or ""
    description = fields.get("description") or ""
    if not NAME_RE.match(name):
        raise ValueError("Skill name must be lowercase letters, digits, and single hyphens.")
    if not description:
        raise ValueError("Frontmatter description is required. It is what an agent sees before the skill is opened.")
    return {"name": name, "description": description, "secrets": secrets}, body


def _secret(name: str) -> str:
    cleaned = name.strip().strip('"').strip("'")
    if cleaned in SECRET_DENY or not SECRET_RE.match(cleaned):
        raise ValueError(f"Secret name '{cleaned}' is not allowed. Use uppercase names like GIT_TOKEN.")
    return cleaned
