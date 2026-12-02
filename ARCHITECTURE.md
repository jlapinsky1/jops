# JOPS

JOPS is an autonomous system for the apps it is given. An app has agents. An agent is instructions, the skills it knows, and the tools it is allowed to use. A person talks to that agent in a session. An outside sender can open a session through a webhook. A task is work the system takes on without someone sitting in the chat.

This document is how that system is built, so it can be extended. A product catalog, such as Rivet, is an app registered into this system. It is not the system.

## The loop

```
session message  ─┐
webhook event    ─┼─► one agent ─► model loop ─► only that agent's tools
task (an issue)  ─┘         │
                            └─ skill text is part of the agent's instructions
```

One turn:

1. Resolve the agent. A session has one. A webhook names one. A task uses the app's coder agent.
2. Load that agent's instructions and the SKILL.md of every skill it carries.
3. Call the model with only the tools checked on that agent.
4. Run each tool call inside JOPS. The model does not receive a shell of its own.
5. Store the reply. Vault values are replaced with `[redacted]` before they are saved.

The model is `claude-sonnet-4-5`, at most eight tool rounds. The key is the Settings variable `ANTHROPIC_API_KEY` (the older name `anthropic_api_key` still works). With no key, the session stays open and the reply tells the operator to store one. Tests skip the model and pass scripted tool calls instead.

## Agents

An agent belongs to one app. The record is `id`, `app_id`, `instructions`, `skills`, and `tools`.

Creating an agent in Mission Control picks the app, writes the instructions, and checks skills and tools. The model never sees a tool that was not checked. An agent with no tools gets no `tools` field on the request, so it can only answer in text.

Two agents are seeded for the first app:

- A QA agent, skills `qa`, tools `qa` and `bash`. It runs the suite and does not deploy.
- A coder agent, skills `code` and `deploy`, tools `bash`, `file_editor`, `qa`, `deploy`, and `github_issue`.

Code lives in `fleet/console.py` (`create_agent`) and `fleet/core.py` (`run_agent`, `_model_loop`). The Agents page is `web/src/pages/work.tsx`.

## Skills

A skill is a procedure, stored as SKILL.md. Frontmatter requires `name` and `description`. `name` is lowercase letters, digits, and single hyphens, and it must match the name the skill is stored under. An optional `secrets:` list names credentials the procedure expects. That list is documentation. It does not gate which variables the script receives.

An optional `scripts/main.py` is the only code that receives Settings variables. The Skills page can run it. The model cannot. There is no `use_skill` tool. When an agent carries a skill, the markdown is concatenated into the system prompt. The script stays on the shelf until someone runs it from the page, or a future tool is allowed to call it.

The script runs in a short-lived process. The parent starts from a scrubbed environment. The child is given every Settings variable and reads the names it needs. The run times out after 30 seconds. Output is capped and redacted.

Seeded skills are `alert`, `qa`, `code`, `deploy`, and `skill-creator`. `skill-creator` is the procedure for adding another skill in this shape.

Code lives in `fleet/skill_md.py`, `fleet/skill_runner.py`, and `skills/`.

## Tools

A tool is a capability the model can call. JOPS has five, fixed in code:

| Tool | What the agent can do | What it cannot see |
| --- | --- | --- |
| `bash` | A shell command in the app workspace. | Settings variables and platform tokens. Git writes are blocked on `main`, `master`, `develop`, `development`, `release`, and `releases`. |
| `file_editor` | View, create, or edit a file inside the workspace. | Anything outside that directory. |
| `qa` | The app's regression command. | Platform tokens. It does receive every Settings variable, because a suite may need them. Output is redacted before it is stored. |
| `deploy` | A Netlify build or a Render deploy, after QA has passed for that issue. | The platform token stays inside this function. Deploy refuses when the latest QA run for the issue did not pass. |
| `github_issue` | Open a pull request. | The GitHub token stays inside this function. |

`execute_tool` in `fleet/core.py` is the switch. The JSON schemas sent to the model are written next to it in `_model_loop`. The names the form offers are `AGENT_TOOLS` in `fleet/console.py`.

There is no Tools page. On the Agents screen the five names are checkboxes. AI QRT registers each tool as its own object, with a description and a parameter schema, and lists them from `GET /api/tools`. JOPS does not. Adding a sixth tool means editing the tuple, the schema list, and `execute_tool`. A Tools page would be a view over a registry that does not exist yet.

## Tasks

A task is work the system does without a person in the session.

The path that exists is an issue. `POST /alerts/log` with `outcome=failed` on a known catalog step, or `POST /issues/report`, opens an issue and calls `run_coder`. The coder comments, checks out `jops/issue-{number}`, runs QA, and stops if QA fails. On a pass it opens a pull request, deploys, and closes the issue. Stages are `opened`, `in_progress`, `pull_request`, `deployed`, `closed`.

The Tasks page is not that list. It shows each app's suite command and says it is not scheduled. JOPS does not store a calendar, a queue, or a task record separate from issues. AI QRT has a scheduled-task tool the agent can create and run. JOPS does not.

Incidents is where the issue, its stage mail, the QA output, and the deploy record are read.

## Webhooks

A webhook lets an outside system start a session. New Relic, Slack, or any other sender POSTs JSON to a URL JOPS generated.

Creating one asks for a name, an agent, and a message template. It is saved disabled, so it cannot fire before the message is written. The token is returned once and stored as a SHA-256 hash. Rotate replaces it. The path is `/api/hooks/{id}`. The sender passes the token as `X-Webhook-Token` or `?token=`.

The template can use `{{ payload }}`, `{{ payload.a.b }}`, `{{ payload.items[0].id }}`, and `{{ webhook.name }}`. A blank template sends the event JSON. An accepted event opens a session titled with the webhook name and posts the rendered message to that agent. The same redaction used everywhere else runs before the message is stored.

A bad token is refused. A disabled webhook is refused. The body must be a JSON object of at most 64 KB.

Code lives in `fleet/webhooks.py`. The page is Webhooks in Mission Control.

## Sessions

A session is the place an agent is spoken to. The row stores the agent and a title. Messages are stored at scope `chat:{id}`. The first message renames "New session" to its first line. Changing the agent changes who answers the next turn. It does not rewrite earlier messages.

The Artifacts pane on that page is empty. Nothing writes an artifact yet.

Oversight, on the portfolio page, is a separate chat. It answers from stored counts. It does not call the model and it does not run tools.

## Credentials

The host injects `JOPS_BOOTSTRAP_KEY`. Every other secret is Fernet-encrypted in the `secrets` table. The process environment is never updated with a stored value.

Settings variables are `UPPER_SNAKE` names. They are injected into skill scripts and into QA. Bash and the model do not receive them.

Platform tokens stay lowercase: `intake_token`, `github_token`, `netlify_token`, `render_token`, `deploy_key`. A tool reads its own token inside that tool. They are not injected into a skill or a suite.

`JOPS_BOOTSTRAP_KEY` and `JOPS_INTAKE_TOKEN` cannot be saved as variables. Snapshots return names only.

## Where to change it

| To extend | Edit |
| --- | --- |
| A new tool | `AGENT_TOOLS`, the schema in `_model_loop`, and `execute_tool`. Then it can be checked on an agent. |
| A tool the agent can see as a catalog | A registry with name, description, and schema, plus a Tools page. That does not exist yet. |
| A new skill | Skills page, or `skills/{name}/SKILL.md` so the next startup seeds it. |
| A skill the model can run | A tool that calls `run_skill_script`. The model cannot do that today. |
| A scheduled task | A task store and a runner. The Tasks page would read it. Today it only shows the suite command. |
| Another app | A catalog JSON, agents for that app, and a way for the app to open an issue. The loop above does not change. |
