---
name: agent-creator
description: Create an agent or revise an agent's system prompt. Use when the person asks for a new agent, a prompt rewrite, a clone, or a change to an agent's skills or tools.
---

# Agent creator

This is the general chat's procedure. Call `agent_manager`. Do not write the agent by editing a file.

Read `references/prompt.md` before you write or change instructions.

## Before you write

`list` returns id, display name, description, department, model, product, skills, and tools. It does not return prompts.

`get` with `agent_id` returns one agent, including its instructions. Do this before an update so you change only what was asked.

## Create

`create` requires all four:

- `name` — the agent id. Lowercase letters, digits, hyphens, and underscores. It must start with a letter.
- `display_name` — the name shown in the UI.
- `description` — one or two sentences on what the agent does.
- `instructions` — the system prompt. Write it from `references/prompt.md`.

Optional, and omitted values use these defaults:

- `model` is `claude-sonnet-5-5`.
- `temperature` is `0.7`.
- `max_tokens` is `42000`.
- `department` is `General`.
- `app_id` is this chat's product.
- `skills` and `tools` are JSON arrays of names that already exist. Leave them empty when the job is text only.

## Update

`update` requires `agent_id`. Send only the fields that should change. Omit `instructions` to keep the prompt. Omit `skills` or `tools` to keep those grants. A `name` that differs from `agent_id` renames the agent.

## Clone and delete

`clone` requires `agent_id`. `name` is the new id. When `name` is omitted, the id is `{id}_clone` and the display name gains `(Clone)`.

`delete` requires `agent_id`. Delete an agent only when the person explicitly says to delete that agent.

## After it is saved

Tell the person the id, the display name, the product, and which skills and tools it has. Do not paste the whole prompt back unless they asked to see it.
