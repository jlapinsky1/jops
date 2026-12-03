---
name: skill-creator
description: Create a new JOPS skill with a validated SKILL.md, encrypted credentials, and an optional sandbox script. Use when someone asks to add a skill.
---

# Skill creator

A skill is the way a chat adds a new tool. The model calls it as `skill_{name}`. Create it with `skill_resource`. Do not edit `fleet/tools.py`.

## Create

Call `skill_resource` with `action=create_skill`. `skill_name` is the new name. `content` is the full SKILL.md. The frontmatter `name` must equal `skill_name`.

```text
skill_name: git-reader
action: create_skill
content: the SKILL.md below
```

Then add files with `action=write`:

- `references/notes.md` for long notes
- `scripts/main.py` for the only script this service runs

`action=list` shows the files. `action=resource` reads one. `str_replace` and `insert` edit a file. `old_str` must match once. `delete` removes a file and cannot remove SKILL.md.

You can read and edit any skill. Do not grant the skill to yourself in order to open it.

After it is saved, grant the skill to an agent with `agent_manager` when the person wants that agent to use it.

A skill is a SKILL.md record plus an optional `scripts/main.py`. The markdown is the instructions. The script is the only code that receives credentials.

## SKILL.md

Start with frontmatter:

```yaml
---
name: git-reader
description: Read a repository. Use when the agent needs git history or file contents.
secrets:
  - GIT_TOKEN
---
```

`name` is lowercase letters, digits, and single hyphens. It must match the name the skill is stored under. `description` is required.

## Credentials

Store each value once in Settings → Variables, under an uppercase name such as `GIT_TOKEN` or `STRIPE_SECRET_KEY`. The value is encrypted at rest. Mission Control returns names only.

A skill script reads the names it needs from the environment. It does not need a separate allowlist. Never put a token, password, or key in SKILL.md, in the script source, or in agent bash. `JOPS_BOOTSTRAP_KEY` and `JOPS_INTAKE_TOKEN` are never injected.

## Sandbox

`scripts/main.py` runs in a short-lived process. That process starts with a scrubbed environment, then receives every Settings variable. The script reads what it needs with `os.environ`. Agent bash does not receive them. The run times out after 30 seconds. QA runs the same way.

A git-reading skill stores `GIT_TOKEN` in Settings and reads it inside the script. The rest of the agent still cannot see it.
