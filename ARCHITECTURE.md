# JOPS

JOPS is an autonomous system for the apps it is given. An app has agents. An agent is instructions, the skills it knows, and the tools it is allowed to use. A person talks to that agent in a session. An outside sender can open a session through a webhook. A task is work the system takes on without someone sitting in the chat.

This document is how that system is built, so it can be extended. A product catalog, such as Rivet, is an app registered into this system. It is not the system.

## The loop

```
session message  ─┐
webhook event    ─┼─► one agent ─► build_turn ─► model ─► dispatch
task (an issue)  ─┘
```

The coding rule for this loop is [AGENTS.md](AGENTS.md). A session, a webhook, and a task share it.

One turn:

1. Resolve the agent. A session has one. A webhook names one. A task uses the agent recorded on the app.
2. `build_turn` sets the system prompt to the agent instructions plus an `## Available Skills` list. Each line is `skill_{name}` and that skill's frontmatter description.
3. The request also carries `skill_resource` when the agent has any skill, and the engine tools checked on the agent.
4. `dispatch` runs the call. A `skill_{name}` call returns that `SKILL.md` and the file list. `skill_resource` lists a file, reads one path, or executes a script. Any other name is an engine tool.
5. Store the reply. Vault values are replaced with `[redacted]` before they are saved.

Each agent stores its model, temperature, and max tokens. The role file sets them. A new agent defaults to that model, temperature `0.7`, and `42000` max tokens. The call sends the stored values. A turn stops after eight tool rounds. The key is the Settings variable `ANTHROPIC_API_KEY` (the older name `anthropic_api_key` still works). With no key, the session stays open and the reply tells the operator to store one. Tests skip the model and pass scripted tool calls instead.

## Agents

An agent belongs to one app. The record is `id`, `app_id`, `display_name`, `description`, `department`, `model`, `temperature`, `max_tokens`, `instructions`, `skills`, and `tools`. Create requires the id, display name, description, and instructions. An update changes only the fields that were sent.

Creating an agent in Mission Control picks the app, writes the display name, description, and instructions, and checks skills and engine tools. The model receives an engine tool when it is checked on that agent. `skill_{name}` tools and `skill_resource` are added from the skills list. An agent with no skills and no tools gets no `tools` field, so it can only answer in text.

Agents are built from two folders. `agents/<role>.md` defines a role once: its prompt, model, token limit, and the skills and tools every product's copy gets. `apps/<product>/app.json` turns roles on for that product under `agents` and adds that product's own grants. Startup stores one record per product and role, `<product>-<role>`.

| Role | Base skills | Base tools | What it does |
| --- | --- | --- | --- |
| `general` (one shared record) | `agent-creator`, `skill-creator` | `agent_manager` | Creates or revises an agent, and creates a skill. It does not run the suite or deploy. |
| `coder` | `code`, `deploy` | `bash`, `file_editor`, `qa`, `deploy`, `github_issue`, `logs` | Works an issue on a branch, runs QA, and deploys after QA passes. |
| `qa` | `qa` | `qa`, `bash`, `logs` | Runs the suite and reads logs. It does not deploy. |
| `reviewer` | none | `logs` | Spot-checks a product and returns a JSON verdict. Read-only. |

Rivet adds `database-read` and `execute_sql` to its coder and QA. Jarvis adds `jarvis-behavior` and `slack` to its coder and reviewer. `coder_agent` and `qa_agent` in each `app.json` name the role that works issues and the role that checks.

An agent created in Mission Control is stored as it is written. A generated role agent is rebuilt from its files at startup, so change those in `agents/`.

Code lives in `fleet/console.py` (`create_agent`), `fleet/loop.py` (`build_turn`, `dispatch`), and `fleet/core.py` (`run_agent`, `continue_transcript`). The Agents page is `web/src/pages/work.tsx`.

## Skills

A skill is a procedure plus the files the procedure asks for. Frontmatter requires `name` and `description`. `name` is lowercase letters, digits, and single hyphens, and it must match the name the skill is stored under. The description is the catalog line in the system prompt. An optional `secrets:` list names credentials the procedure expects. That list is documentation. The script receives every Settings variable.

Calling `skill_{name}` returns the `SKILL.md` body and the list of other files. `references/*.md` (the resource notes), `assets/`, and `examples/` come back from `skill_resource` with `action=resource`. `action=execute` runs `scripts/main.py`. The general chat carries `skill-creator`, and only that grant can `create_skill`, `write`, `str_replace`, `insert`, or `delete`. The Skills page can run `scripts/main.py` the same way.

The script runs in a short-lived process. The parent starts from a scrubbed environment. The child is given every Settings variable and reads the names it needs. The run times out after 30 seconds. Output is capped and redacted. Bash and the model request do not receive those variables.

Shared skills live in `skills/`: `alert`, `qa`, `code`, `deploy`, `skill-creator`, and `agent-creator`. A skill only one product needs lives in `apps/<product>/skills/`: `database-read` for Rivet and `jarvis-behavior` for Jarvis. Startup seeds both folders. `skill-creator` is the procedure for adding another skill in this shape. `database-read` tells the agent when a failed step should be checked with `execute_sql`, and `references/work-items.md` names the columns to compare.

Code lives in `fleet/loop.py`, `fleet/skill_md.py`, `fleet/skill_runner.py`, and `skills/`.

## Tools

A tool is one registered object: a name, a description, its parameters, and the function that runs it. `fleet/tools.py` is that registry. The Tools page, the checkboxes on an agent, and the schemas sent to the model all read it. Adding a tool is one `register()` call.

The model receives an engine tool when it is checked on that agent. `skill_resource` is separate: the loop adds it when the agent has skills, and it is not a row in this registry.

| Tool | What the agent can do | What it cannot see |
| --- | --- | --- |
| `bash` | A shell command in the app workspace. | Settings variables and platform tokens. Git writes are blocked on `main`, `master`, `develop`, `development`, `release`, and `releases`. |
| `file_editor` | View, create, or edit a file inside the workspace. | Anything outside that directory. |
| `qa` | The app's regression command. | Platform tokens. It does receive every Settings variable, because a suite may need them. Output is redacted before it is stored. |
| `deploy` | A Netlify build or a Render deploy, after QA has passed for that issue. | The platform token stays inside this function. Deploy refuses when the latest QA run for the issue did not pass. |
| `github_issue` | List, create, comment, close, or code an issue, or open a pull request. `work` checks out `jops/issue-{number}` and runs the coder. | The GitHub token stays inside this function. A stored `github_token` is the client. Tests pass an in-memory client. |
| `logs` | Netlify and Render log lines counted per catalog step: ok, failed, and the last error. | `netlify_token`, `render_token`, and `render_service` stay inside this function. A missing token or service id is reported on that source. |
| `execute_sql` | One read-only query. PostgreSQL is opened read-only. Writes and a second statement are refused. | `SUPABASE_DB_URL` stays in Settings. The model passes the SQL only. |
| `agent_manager` | List, get, create, update, clone, or delete an agent. Create requires name, display name, description, and instructions. The instructions field is that agent's system prompt. Granted on the general chat only. | A skill or tool name that is not already registered. |

`Fleet.execute_tool` calls `dispatch`. A skill tool or `skill_resource` is handled there. Every other name is this registry.

## Checkout

The files an agent reads and edits are a clone JOPS keeps under `data/checkouts/<app>`. On startup `sync_production_checkout` clones `git_remote` and, while that clone is on the default branch, resets it to `origin/<default branch>`. That remote tip is the branch production deploys. A developer working tree is never attached.

`run_coder` fetches that remote and cuts `jops/issue-{number}` from `origin/<default branch>`. An existing fix branch is checked out as it is. The GitHub token, when one is stored, is passed only as a one-shot git header. It is not written into the remote URL. `bash` still refuses commits and pushes on `main`, `master`, `develop`, `development`, `release`, and `releases`.

## Tasks

A task is work the system does without a person in the session.

The path that exists is an issue. `POST /alerts/log` with `outcome=failed` on a known catalog step, or `POST /issues/report`, opens an issue and calls `run_coder`. The coder comments, cuts `jops/issue-{number}` from `origin/<default branch>`, runs QA, and stops if QA fails. On a pass it opens a pull request, deploys, and closes the issue. Stages are `opened`, `in_progress`, `pull_request`, `deployed`, `closed`. The steps it can recognize are the app's catalog. The suite command and the checkout are fields on that app.

The Tasks page is not that list. It shows each app's suite command and says it is not scheduled. JOPS does not store a calendar, a queue, or a task record separate from issues. AI QRT has a scheduled-task tool the agent can create and run. JOPS does not.

Incidents is where the issue, its stage mail, the QA output, and the deploy record are read.

## Webhooks

A webhook lets an outside system start a session. New Relic, Slack, or any other sender POSTs JSON to a URL JOPS generated.

Creating one asks for a name, an agent, and a message template. It is saved disabled, so it cannot fire before the message is written. The token is returned once and stored as a SHA-256 hash. Rotate replaces it. The path is `/api/hooks/{id}`. The sender passes the token as `X-Webhook-Token` or `?token=`.

The template can use `{{ payload }}`, `{{ payload.a.b }}`, `{{ payload.items[0].id }}`, and `{{ webhook.name }}`. A blank template sends the event JSON. An accepted event opens a session titled with the webhook name and posts the rendered message to that agent. That message is a normal turn: `build_turn`, then the model, then `dispatch`. The receiver does not pick a procedure from the sender. The same redaction used everywhere else runs before the message is stored.

A bad token is refused. A disabled webhook is refused. The body must be a JSON object of at most 64 KB.

Code lives in `fleet/webhooks.py`. The page is Webhooks in Mission Control.

## Sessions

A session is one transcript with one agent. The row stores the agent, the title, and the standard messages: user text, assistant text, thinking, tool calls, and tool results. The screen renders those as display messages. The first message renames "New session" to its first line. Changing the agent changes who answers the next turn. It does not rewrite earlier messages.

A turn appends the user message, then calls the model with the whole transcript and the tools from `build_turn`. While the stop reason is tool use, the assistant tool call and a user `tool_result` are appended and the model is called again, up to eight rounds. The next thing the person types is another turn on that same transcript. A failed model call closes any open tool call with an error result so the following message is still a valid turn.

The Artifacts pane on that page is empty. Nothing writes an artifact yet.

## Mission Control

The UI source is `web/`. The service serves the built files from `web/dist`. Navigation:

| Page | Path | What it shows |
| --- | --- | --- |
| Overview | `/` | The registered apps, open issues, and recent activity. |
| Incidents | `/incidents` | Issues, stage mail, QA output, and deploy records. |
| Agents | `/agents` | Create an agent and edit its instructions, skills, and tools. |
| Sessions | `/sessions` | Pick any agent and continue one transcript. Display messages are user, assistant, thinking, and tool. |
| Tasks | `/tasks` | Each app's suite command. It is not a task queue. |
| Skills | `/skills` | Create a skill from a blank form, or open a seeded one. |
| Tools | `/tools` | Every `register()` row and which agents have it. |
| Watched steps | `/catalog` | The catalog steps for the selected app. |
| Webhooks | `/webhooks` | Create, rotate, and delete a webhook, and read its deliveries. |
| Monitoring | `/monitoring` | Log and suite status that the snapshot already stores. |
| Usage & Costs | `/usage` | Token and cost figures. They are labeled when they are not measured. |
| Settings | `/settings` | Variable names. Values are write-only. |

## Credentials

The host injects `JOPS_BOOTSTRAP_KEY`. Every other secret is Fernet-encrypted in the `secrets` table. The process environment is never updated with a stored value.

Mission Control, its JavaScript, and `/api/console` require a Google sign-in. The OAuth client is `JOPS_GOOGLE_CLIENT_ID` and `JOPS_GOOGLE_CLIENT_SECRET`. The session is an HttpOnly cookie holding a Fernet token of the verified email. The allowed account is the default operator address, unless `JOPS_GOOGLE_ALLOWED_EMAILS` names a different list. The sign-in page does not show that address. Webhooks still use their own token. The intake routes still use `intake_token`. Neither of those opens the UI.

Settings variables are `UPPER_SNAKE` names. They are injected into skill scripts and into QA. Bash and the model do not receive them.

Platform credentials are saved in Settings under `GITHUB_TOKEN`, `NETLIFY_TOKEN`, `RENDER_TOKEN`, and `RENDER_SERVICE`. A tool also accepts the older lowercase name. They are not injected into a skill or a suite. `intake_token` and `deploy_key` stay lowercase and are not Settings variables.

The home page checks those credentials. A missing token, an HTTP 401 or 403, or a refused intake post is stored and shown there. A log read that is refused does not come back as an empty success.

`JOPS_BOOTSTRAP_KEY` and `JOPS_INTAKE_TOKEN` cannot be saved as variables. Snapshots return names only.

## Where to change it

| To extend | Edit |
| --- | --- |
| A new tool | One `register()` call in `fleet/tools.py`. It shows on the Tools page and can be checked on an agent. |
| A new skill | `SKILL.md` with a description, plus `references/` or `scripts/` when the procedure needs them. The agent opens them with `skill_{name}` and `skill_resource`. |
| A longer note | A file under `references/`. The model reads it with `skill_resource` `action=resource`. |
| A scheduled task | A task store and a runner that calls the same turn. The Tasks page would read it. Today it only shows the suite command. |
| Another app | A folder `apps/<app>/` with `app.json` (catalog steps, remote, suite, deploy target, and the roles it turns on) and any product-only skills. No new agent file and no Python. Startup clones `git_remote` into `data/checkouts/<app>`. The loop in [AGENTS.md](AGENTS.md) stays the same. |
| An agent role | A file `agents/<role>.md`, then turn it on in the products that need it. |
