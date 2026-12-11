# JOPS architecture contract

Follow this on every change. The agent loop matches AI QRT. JOPS keeps its own store and its own size. Port the loop. Leave QRT's Postgres, SQS, Lambda ingress, filter scripts, `python_exec`, message compaction, and scheduled-task manager alone unless someone asks for them.

`ARCHITECTURE.md` describes the pieces. This file is the rule for how new code uses them.

## Read the AI QRT source first

When a JOPS change touches a session, a turn, a skill, a tool, or a webhook, open the AI QRT code for that mechanism and match it in the first implementation. The QRT repository is the example. A summary, a screenshot, or a memory of how QRT works is not enough to write the JOPS version.

The failure this rule exists to stop: a chat turn whose model request contains only the newest user message. The agent then forgets the thread, and the tool calls disappear. AI QRT keeps one transcript and continues it. JOPS does the same on the first commit of that path. A one-message call that is repaired later is a broken turn, not a draft.

Before writing the request, confirm all of these in the QRT source and in the JOPS code:

- The session stores one transcript of standard messages: user text, assistant text, thinking, `tool_use`, and `tool_result`.
- The messages sent to the model are that transcript. The newest line is the last item, appended to what is already stored.
- A tool stop appends the assistant `tool_use` and a user `tool_result`, then calls the model again on that same list.
- The next thing the person types is another turn on that transcript.
- Display messages are a projection of the transcript for the screen. The model reads the transcript.

A test for any turn change sends two messages in one session and asserts the second model payload still contains the first user message, the first assistant message, and any tool call and tool result between them.

The same rule covers the rest of the loop. Skills are tools the model calls. Reference files load through `skill_resource`. Webhooks render a template and start this turn. A shorter stand-in, a phrase router, or a product branch is a new invention. Write the QRT mechanism.

## Conversation transcript

A chat session stores one transcript of standard messages. A turn appends the user's text, sends that whole transcript to the model, and while the model stops for a tool it appends the assistant tool call and a user `tool_result` before the next model call. The following message in the same session is the next turn on that transcript. Display messages (user, assistant, thinking, tool) are a projection of the transcript. They are not a second copy that the model reads.

Code lives in `fleet/turn.py` (`apply_model_turn`, `messages_for_model`) and `Fleet.continue_transcript`.

## One loop

A session message, a webhook delivery, and a task all enter the same turn.

1. Resolve the agent. A session has one. A webhook names one. A task uses the agent recorded on the app.
2. Build the system prompt and tool list with `build_turn` in `fleet/loop.py`.
3. Send the stored transcript. `messages_for_model` is that list.
4. Run each tool call with `dispatch` in `fleet/loop.py`, append the `tool_result` to the transcript, and call the model again while the stop reason is tool use.
5. Store the transcript after vault values in the new text are replaced with `[redacted]`.

`Fleet.continue_transcript` is that loop. A new entry point calls it with the session's transcript. Behavior is a tool the model chooses, or a skill the model opens. A product name, a user phrase, or a sender name is data on a record.

## System prompt

The system prompt contains two things:

- The agent's own instructions.
- An `## Available Skills` list. Each skill that agent carries is one line: the tool name `skill_{name}` and the frontmatter `description`. Hyphens in the skill name become underscores in the tool name.

The description is the only skill text in the prompt. It is what the model sees before it decides to open the skill.

`SKILL.md` body, `references/*.md`, scripts, assets, examples, catalog steps, log lines, issue bodies, and webhook payloads stay out of the system prompt. The model loads each one with a tool call when the turn needs it.

## Skills

A skill is a set of files stored for that skill name.

| File | When it is loaded |
| --- | --- |
| `SKILL.md` | When the model calls `skill_{name}`. The result is the procedure plus the list of other files. |
| `references/*.md` | When the model calls `skill_resource` with `action=resource` and that path. A reference file such as `references/resource.md` is one of these files. |
| `scripts/` | When the model calls `skill_resource` with `action=execute`. |
| `assets/`, `examples/` | When the model calls `skill_resource` with `action=resource` for that path. |

`skill_resource` is added to the request automatically when the agent carries any skill. It is not an engine-tool checkbox.

Its actions are the QRT set: `list`, `resource`, `execute`, `write`, `str_replace`, `insert`, `delete`, `create_skill`. `list`, `resource`, and `execute` run for a skill the agent carries. The editing actions run on this same tool when the agent carries `skill-creator`. They do not become a second prompt or a special case in the session handler.

`execute` runs the skill script in a short-lived process. That process receives Settings variables. Bash does not. Output is redacted before it is stored.

Frontmatter `name` and `description` are required. `name` is lowercase letters, digits, and single hyphens, and it matches the stored skill name. `secrets:` in frontmatter documents names the procedure expects. It does not decide which variables the script receives.

`skill-creator` is how a new skill is added: the agent writes files through `skill_resource`. A new skill is a `SKILL.md` plus any reference and script files. It is not a paragraph added to an agent instruction.

## Tools

An engine tool is one `register()` call in `fleet/tools.py`: name, description, parameters, and the function that runs it. The Tools page, the agent checkboxes, and the schemas in the model request all read that registry.

The request includes an engine tool only when that tool is checked on the agent. `dispatch` runs `skill_{name}` and `skill_resource` first, then looks up the registry.

A platform token stays inside the tool that uses it. The model call does not receive `github_token`, `netlify_token`, `render_token`, `deploy_key`, or `intake_token`.

## Webhooks

A webhook row stores a name, an agent, and a message template. It is created disabled. The token is shown once and stored as a hash.

Ingress authenticates the token, renders the template from the JSON payload, and posts that text as the user message on a session for the named agent. The template may use `{{ payload }}`, `{{ payload.a.b }}`, `{{ payload.items[0].id }}`, and `{{ webhook.name }}`.

The agent then runs the same loop as a typed message. A new sender is a new webhook row and a template. The receiver does not branch on New Relic, Slack, GitHub, or any other source.

## Apps and tasks

An app record holds the catalog steps, git remote, checkout, suite command, deploy target, and the agents for that app. Rivet is one folder, `apps/rivet/`. The loop has no branch for it. The checkout is a clone JOPS keeps of `origin/<default branch>`. That is the branch production deploys. A developer working tree is not that checkout. A fix branch is cut from the remote tip.

Working an issue means the coder agent uses the tools it was granted: git in the checkout, the log tool, GitHub issues, the file editor, QA, deploy. Which step failed comes from the catalog record and from log lines the log tool returns. The step list is not copied into the prompt and not written as a chain of conditions.

## Agent roles

A role (coder, QA, reviewer, general) is written once, in `agents/<role>.md`. The frontmatter holds the model, token limit, and the skills and tools every product's copy gets. The body is the system prompt, with `{product}` for the product's name.

A product turns a role on under `agents` in its `app.json` and adds only what is specific to it: extra skills and tools. `seed_app` builds one record per product and role, `<product>-<role>`, or one record named for the role when the role file says `shared: true`. `coder_agent` and `qa_agent` in `app.json` name roles.

Do not write an agent's prompt or settings in Python or in a product folder. Do not copy a role to make a product variant. A difference between products is a grant in `app.json` or a skill in `apps/<product>/skills/`.

## Credentials

`JOPS_BOOTSTRAP_KEY` is injected by the host. Every other secret is Fernet-encrypted in the database. The process environment is left unchanged.

Settings variables use `UPPER_SNAKE` names. Skill scripts and the QA command receive them. Bash and the model request do not.

## When adding code

- Add a capability as a registered tool or as skill files.
- Add an agent as a role file in `agents/`. Turn it on for a product in that product's `app.json`.
- Add a product as a folder under `apps/`.
- Keep `SKILL.md` to the procedure. Put long notes in `references/`.
- Put the frontmatter description on the skill tool line. That is the catalog text.
- Open the AI QRT source for the mechanism and match it in the first implementation.
- Continue the stored transcript. The model payload for a later message still contains the earlier user text, assistant text, tool call, and tool result.
- Build the system prompt and tool list with `build_turn`.
- Run each tool call with `dispatch` and append the result to the transcript.
- Grant engine tools on the agent record.
- Start a webhook turn from the rendered template.
- Read suite commands, deploy targets, checkouts, and catalog steps from the app record.
- A loop test plants a marker only in the `SKILL.md` body or in `references/*.md`, asserts the marker is absent from the system prompt, and asserts the marker is present after `skill_{name}` or `skill_resource` returns that file.

## Where it lives

| Piece | File |
| --- | --- |
| System prompt and skill tool list | `fleet/loop.py` `build_turn` |
| Transcript and one model step | `fleet/turn.py` |
| Tool loop over that transcript | `Fleet.continue_transcript` |
| Skill load and `skill_resource` | `fleet/loop.py` `dispatch` |
| Engine tools | `fleet/tools.py` |
| Skill markdown rules | `fleet/skill_md.py` |
| Script run and vault injection | `fleet/skill_runner.py` |
| Webhooks | `fleet/webhooks.py` |
| Products | `apps/<product>/app.json`, with product-only skills in `apps/<product>/skills/` |
| Agent roles | `agents/<role>.md`, built per product by `seed_app` in `fleet/core.py` |
| Production checkout | `sync_production_checkout` and `cut_issue_branch` in `fleet/core.py` |
| Log breakdown | `fleet/logs.py`, registered as `logs` |
| Read-only SQL | `fleet/sql_read.py`, registered as `execute_sql` |
