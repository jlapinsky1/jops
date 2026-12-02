---
name: skill-creator
description: Create a new JOPS skill with a validated SKILL.md, encrypted credentials, and an optional sandbox script. Use when someone asks to add a skill.
---

# Skill creator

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
