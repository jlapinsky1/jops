# Writing an agent prompt

The instructions are the system prompt. The skill catalog is added beside it. Do not paste skill bodies, catalog steps, log samples, or secrets into the prompt.

Write four parts:

1. The job, in one or two sentences. Name the product.
2. What the agent does, as actions. Name the tool or `skill_{name}` it should call, and when.
3. What it must not do. Deploy, commit on the default branch, and delete an agent belong here when they are forbidden.
4. What it needs before it edits or answers. Logs, the database, or the current agent record.

Keep it short enough that the model still reads the skill list. A procedure longer than a page belongs in a skill, and the prompt only says when to open that skill.

Grant the smallest set of tools that job needs. A QA agent does not get `deploy`. An agent that creates other agents needs `agent_manager` and this skill.
