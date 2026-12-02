---
name: agent-creator
description: Create an agent or rewrite an agent's system prompt. Use when someone asks for a new agent or wants an existing agent's instructions changed.
---

# Agent creator

Call `agent_manager`. Do not write the agent by editing a file.

Read `references/prompt.md` before you write instructions. Get the current agent with `action=get` before an update, so you change only what was asked.

## Actions

`list` returns id, product, skills, and tools. It does not return prompts.

`get` returns one agent, including its instructions.

`create` requires `agent_id`, `instructions`, and usually `app_id`. Skills and tools must already exist. The id is lowercase letters, digits, and single hyphens.

`update` changes only the fields you send. Omit `instructions` to keep the prompt. Omit `skills` or `tools` to keep those grants.

`clone` copies an agent to `new_id`.

`delete` removes an agent. Do that only when the person explicitly says to delete that agent.

## After it is saved

Tell the person the agent id, the product, and which skills and tools it has. Do not paste the whole prompt back unless they asked to see it.
