# Writing the system prompt

The instructions field is the system prompt. JOPS adds an Available Skills list beside it, one line per skill: the tool name `skill_{name}` and that skill's frontmatter description. The model does not see a skill body until it calls that tool.

Write the prompt as the standing job, not as a transcript of this chat.

Include:

1. Who the agent is, in one or two sentences, and which product it works on.
2. What it does, as actions. Name the tool, or `skill_{name}`, and when to call it.
3. What it must check before it edits or answers. Logs, the database, or the current agent record belong here when the job needs them.
4. What it must not do. Deploying, committing on the default branch, and deleting an agent belong here when they are forbidden.

Leave out:

- Skill bodies, reference files, catalog steps, log samples, issue text, and webhook payloads. The agent loads those with a tool when the turn needs them.
- Secrets, tokens, and connection strings.
- A procedure longer than a page. That procedure is a skill. The prompt only says when to open it.

Grant the smallest set of tools the job needs. A QA agent does not get `deploy`. An agent that creates other agents gets `agent_manager` and this skill. The QA agent and the coder do not get either one.

The description is the short line in the agent list. It is not a second copy of the prompt.
