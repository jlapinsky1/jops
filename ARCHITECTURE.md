# JOPS architecture

JOPS is the control plane for more than one app. An app is a catalog: a git remote, a regression command, a deploy target, and the steps that app reports. Each app has its own agents. Alerting, QA, coding, and deploy are skills those agents carry. Rivet is the first registered app.

The process is one FastAPI service. It stores its own records in SQLite, serves Mission Control, and talks to GitHub, Netlify, Render, and Anthropic only from the tools that need them. It does not write a `.env` file.

## Process

`main.py` refuses to start unless the host has injected `JOPS_BOOTSTRAP_KEY`. It builds the app in `fleet.api.build_default_app` and listens on `PORT` (default `8787`).

Startup:

1. Open `data/jops.sqlite` (the `data/` directory is gitignored).
2. Derive a Fernet key from the bootstrap key and create the tables.
3. If `JOPS_INTAKE_TOKEN` is set, store it as the `intake_token` secret.
4. Seed the Rivet catalog from `fleet/catalogs/rivet.json` and the skills in `skills/`.

The static UI is `web/dist`. Build it with `cd web && npm install && npm run build`. FastAPI serves that directory. A rebuild updates the UI without a Python restart. A schema or route change needs a process restart, because the tables are created at startup.

## Layout

| Path | Role |
| --- | --- |
| `main.py` | Process entry. Requires the bootstrap key. |
| `fleet/api.py` | HTTP routes and static hosting. |
| `fleet/core.py` | SQLite, encryption, catalog intake, QA, deploy, and the model tool loop. |
| `fleet/console.py` | Mission Control snapshot and the writes the UI makes. |
| `fleet/vault.py` | Settings variables. What may be injected, and output redaction. |
| `fleet/webhooks.py` | Inbound webhook registry, token check, message template, session start. |
| `fleet/skill_md.py` | SKILL.md frontmatter. |
| `fleet/skill_runner.py` | Sandbox for `scripts/main.py`. |
| `fleet/catalogs/rivet.json` | The Rivet app record and its watched steps. |
| `skills/*/SKILL.md` | Seeded skill instructions. |
| `web/src` | Mission Control. |
| `tests/test_fleet.py` | The guarantees below. |

## Data

One SQLite file. JSON records for apps and agents. Relational rows for everything that is an event.

| Table | What it holds |
| --- | --- |
| `apps` | One JSON catalog per product. |
| `agents` | One JSON record per agent, scoped to an app. |
| `skills` | Name and SKILL.md instructions. |
| `skill_files` | Optional `scripts/main.py` for a skill. |
| `secrets` | Fernet ciphertext. Names only ever leave this table. |
| `issues` | A GitHub-backed issue and its stage. |
| `emails` | Stage mail stored against an issue. |
| `qa_runs` | Suite output, already redacted. |
| `deploys` | Target and status for one issue. |
| `console_messages` | Oversight chat (`scope` is `all` or a product id) and session chat (`chat:{id}`). |
| `chat_sessions` | A session: agent and title. |
| `webhooks` | Name, agent, enabled flag, message template, SHA-256 of the token. |
| `webhook_deliveries` | One inbound event: status, redacted body, session id. |

Issue stages, in order, are `opened`, `in_progress`, `pull_request`, `deployed`, `closed`.

## Secrets

The host injects `JOPS_BOOTSTRAP_KEY`. JOPS hashes it with SHA-256, urlsafe-base64-encodes the digest, and uses that as the Fernet key (AES-128-CBC plus HMAC-SHA256). The plaintext of every other secret is encrypted before it is written. The process environment is never updated with a stored value.

Two kinds of secret live in the same table:

- **Platform tokens**, lowercase names: `intake_token`, `github_token`, `netlify_token`, `render_token`, `deploy_key`. A tool reads its own token inside that tool. They are not injected into QA or skill scripts.
- **Settings variables**, `UPPER_SNAKE` names such as `STRIPE_SECRET_KEY`. Saved once in Settings. Skill scripts and QA receive every one of them by name. Bash and the model loop do not.

`JOPS_BOOTSTRAP_KEY`, `JOPS_INTAKE_TOKEN`, and `ENV_VAR_ENCRYPTION_KEY` are refused as variable names. A variable whose name is already in the process environment is still stored, and the response sets `conflict_warning`. The value is not copied into the environment.

Snapshots, upsert responses, and saved QA or skill output never contain a secret value. Output is redacted to `[redacted]`, longest value first. There is no reveal endpoint.

`scrub_env` drops any environment variable whose name contains `SECRET`, `TOKEN`, `PASSWORD`, `KEY`, or `CREDENTIAL`, then restores `PATH`. `GIT_` and `SSH_` prefixes are kept so a deploy key path can be passed as `GIT_SSH_COMMAND` without putting the key material in an environment value. The key file, when used, is written next to the database at mode `0600`.

## Auth

Two gates.

Intake routes (`/apps`, `/alerts/log`, `/issues`, `/issues/{id}/comment`, `/runs/coder`) require `Authorization: Bearer <intake_token>`. With no token stored they reject every caller.

Console routes (`/api/console/...`) are open when no `intake_token` is stored, which is the local default. When a token is stored, the same bearer header is required.

Inbound webhooks are a third gate. `POST /api/hooks/{id}` accepts the token from `X-Webhook-Token` or `?token=`. The comparison is the SHA-256 of the presented token against the stored hash, constant-time. A webhook token is useless against the console and the intake routes.

## HTTP

| Method and path | What it does |
| --- | --- |
| `GET /health` | Liveness. |
| `POST /apps` | Replace an app catalog. Intake auth. |
| `POST /alerts/log` | A catalog step reported by an app. `outcome=failed` on a known step opens an issue and starts the coder. |
| `POST /issues/report` | An in-app report. Opens an issue and starts the coder. |
| `GET /issues` | Issues for one `app_id`, `business_id`, and `user_id`. |
| `POST /issues/{id}/comment` | Comment, restricted to the business and user on the issue. |
| `POST /runs/coder` | Run the coder for an issue id. |
| `GET /api/console` | Mission Control snapshot. Names of secrets, never values. |
| `POST /api/console/skills` | Create or update a skill. |
| `POST /api/console/skills/run` | Run that skill's sandbox script. |
| `POST /api/console/variables` | Upsert a Settings variable. Returns the key and `conflict_warning`. |
| `DELETE /api/console/variables/{key}` | Delete a Settings variable. Platform tokens are not deletable here. |
| `POST /api/console/agents` | Create or replace an agent. |
| `POST /api/console/sessions` | Open a chat session on an agent. |
| `POST /api/console/sessions/{id}/agent` | Change the agent on a session. |
| `POST /api/console/sessions/{id}/messages` | One turn. The reply is stored on `chat:{id}`. |
| `POST /api/console/ask` | Oversight answer from stored records. |
| `POST /api/console/webhooks` | Create a webhook, disabled. Returns the token once. |
| `POST /api/console/webhooks/{id}` | Update name, agent, enabled, or the message template. |
| `DELETE /api/console/webhooks/{id}` | Delete the webhook and its deliveries. |
| `POST /api/console/webhooks/{id}/rotate` | New token, shown once. The previous token stops working. |
| `POST /api/hooks/{id}` | Inbound event from New Relic, Slack, or any other sender. |

## Catalog and alerting

An app catalog is the JSON in `apps.record`. The fields JOPS uses are `id`, `name`, `git_remote`, `default_branch`, `github_repo`, `checkout`, `suite_command`, `suite_cwd`, `deploy_target`, `deploy_site` or `deploy_service`, `coder_agent`, `qa_agent`, and `steps`.

A step is `{workflow, step, owner, failure}`. `owner` is the app function that reports the step. `failure` is the sentence written onto the GitHub issue.

`POST /alerts/log` looks up `workflow` plus `step` on that app. A line whose outcome is not `failed`, or whose pair is not in the catalog, is ignored. A match opens one issue titled `{workflow}: {step} failed`, with the failure sentence and the raw line, then calls the coder.

Rivet reports a line through `workflowLog` in `netlify/functions/_shared/workflowLog.js`. The line is always written to the function log. When `JOPS_URL` and `JOPS_INTAKE_TOKEN` are set, a failed line is also posted to `{JOPS_URL}/alerts/log`.

### Rivet steps

This is the job a customer starts on a contractor's site, in the order Rivet actually runs it.

| Workflow | Step | Owner | What correct looks like |
| --- | --- | --- | --- |
| `request` | `booking_stored` | `create-booking` | The form stores the request. |
| `request` | `customer_confirmed` | `create-booking` | The customer gets the request-received email. |
| `request` | `contractor_alerted` | `create-booking` | The contractor gets the new-request email. |
| `intake` | `work_item_created` | `process-handyman-booking` | The job shows up in Rivet as Needs Review. |
| `estimate` | `research_finished` | `process-enrichment-queue` | AI research writes a brief for how to do the job. |
| `estimate` | `materials_priced` | `process-enrichment-queue` | Material pricing fills the bill of materials. |
| `estimate` | `price_produced` | `re-estimate-job` | A price lands on the job for the contractor. |
| `review` | `notes_saved` | `work-detail` | The contractor saves notes and the job updates. |
| `quote_email` | `email_accepted` | `send-work-item-quote` | The customer receives the quote and the job moves to Quoted. |
| `quote_page` | `page_rendered` | `get-work-item-quote` | The quote page offers Accept Estimate, or Accept & Pay Deposit when a deposit is required. |
| `approval` | `accepted` | `accept-work-item-quote` | With no deposit, accepting moves the job to Approved. |
| `deposit` | `deposit_paid` | `stripe-connect-webhook` | The card succeeds and the job moves to Approved. Creating the payment form is not this step. |
| `remaining_invoice` | `balance_emailed` | `request-work-item-payment` | The balance email is the amount left after a deposit. |
| `final_payment` | `billing_paid` | `stripe-connect-webhook` | The balance payment marks the job paid. |

`notes_saved` is in the catalog because it is a real branch in the contractor UI. That save writes to the database from the browser and does not call `workflowLog` yet, so JOPS cannot open an issue for it until Rivet reports the step.

After Approved, Rivet also has Scheduled, In Progress, and Completed. Those statuses are not catalog steps yet. The monthly Stripe reconcile is a platform run, not a step of this job.

## Agents, skills, and the model loop

An agent belongs to one app. It has instructions, a list of skill names, and a list of tools. The tools are `bash`, `file_editor`, `qa`, `deploy`, and `github_issue`. The model only receives the tools that agent has.

Seeded agents:

- `rivet-qa` carries `qa` and `bash`. It runs the suite and does not deploy.
- `rivet-coder` carries `code` and `deploy`, and the tools `bash`, `file_editor`, `qa`, `deploy`, `github_issue`.

A skill is a SKILL.md. Frontmatter requires `name` and `description`. `name` is lowercase letters, digits, and single hyphens, and it must match the stored name. An optional `secrets:` list documents names. It is not an allowlist. An optional `scripts/main.py` is the only code that receives Settings variables.

Seeded skills are `alert`, `qa`, `code`, `deploy`, and `skill-creator`.

`run_agent` looks up `ANTHROPIC_API_KEY`, then the legacy name `anthropic_api_key`. With a key it calls `claude-sonnet-4-5` for at most eight tool rounds. Without a key the session reply is the sentence that tells the operator to store `ANTHROPIC_API_KEY` in Variables. A caller can also pass scripted tool calls and skip the model. That path is what tests use.

Tool rules:

- `bash` runs through a scrubbed environment. `git commit`, `push`, `merge`, `rebase`, `reset`, `cherry-pick`, `revert`, `pull`, and `am` are blocked while HEAD is `main`, `master`, `develop`, `development`, `release`, or `releases`. A `git push` that names one of those branches is blocked from any HEAD.
- `file_editor` stays inside the workspace (`view`, `create`, `str_replace`, `insert`).
- `qa` runs the app's `suite_command` with every Settings variable in the child environment. Timeout is 600 seconds. The stored output is redacted.
- `deploy` refuses unless the latest QA run for that issue passed. Netlify posts a build to `deploy_site` with `netlify_token`. Render posts a deploy to `deploy_service` with `render_token`. Those tokens are read inside `deploy` and are not part of the QA environment.
- `github_issue` currently opens a pull request. The GitHub token stays inside the tool.

`run_coder` is the unattended path for a new issue. It moves the issue to `in_progress`, checks out `jops/issue-{number}`, runs QA, and stops if QA fails. On a pass it opens a pull request, deploys, moves through `pull_request` and `deployed`, comments, and closes the issue.

A skill script runs in a fresh process with a 30 second timeout. The parent passes a scrubbed environment. The child receives every Settings variable on stdin and sets them in its own environment. Output is capped at 8000 characters and redacted before it is returned.

## Sessions

A session is a row in `chat_sessions` plus messages at scope `chat:{id}`. The first message renames a title of "New session" to the first line, at most 48 characters. The selected agent is whoever the operator picked. The reply path is `run_agent` for that agent, and the stored reply is redacted.

Oversight (`POST /api/console/ask`) answers from the snapshot. It counts products, agents, and issues. It does not invent token or cost figures. Those messages use scope `all` or a product id.

The right-hand Artifacts pane is empty. Nothing writes an artifact yet.

## Webhooks

A webhook is an inbound URL for an outside sender. It is not a watched catalog step. Catalog steps are the app reporting its own workflow. A webhook is New Relic, Slack, or anyone else posting an event at JOPS.

Create returns the plaintext token once, with the path `/api/hooks/{id}`. The token is stored as a SHA-256 hash. New webhooks are disabled, so a hook cannot fire before its message is written. Enable it from the Webhooks page.

On a delivery:

| Condition | Status | HTTP |
| --- | --- | --- |
| Unknown id | | 404 |
| Body is not a JSON object | | 400 |
| Body over 64 KB | | 413 |
| Token does not match | `rejected_token` | 401 |
| Webhook is off | `rejected_disabled` | 410 |
| Accepted | `processed`, a session is opened | 202 |
| The agent turn raises | `error` | 500 |

The message template understands `{{ payload }}`, `{{ payload.a.b }}`, `{{ payload.items[0].id }}`, `{{ payload.field | json }}`, and `{{ webhook.name }}`. A blank template sends the event JSON. Vault values that appear in the payload are redacted before the message is stored. The session title is the webhook name.

## Mission Control

`web/src` is a React app. `GET /api/console` is the only read. The product picker in the shell filters every page.

| Route | Page |
| --- | --- |
| `/` | Portfolio: health, open issues, recent activity, oversight. |
| `/products/:id` | One product. |
| `/agents` | Agents for the selected product. Create and edit. |
| `/sessions` | Session list, a chat with the picked agent, an empty artifacts pane. |
| `/tasks` | Issues as work, plus the note that schedules are not stored. |
| `/skills` | Blank skill form: name, description, instructions, optional credentials, optional script. |
| `/catalog` | Watched steps from the app catalog. |
| `/webhooks` | Create a sender URL, pick an agent, write the message, enable it, read deliveries. |
| `/incidents` | Issue stage, stage mail, QA output, deploy record. |
| `/monitoring` | Stored QA runs and deploys. CPU and queues are not measured. |
| `/usage` | Token use and cost are labeled as not measured. |
| `/settings` | Variables and the product record. Platform tokens are listed masked. |

The snapshot also lists what is not measured: token consumption, estimated cost, schedules, autonomous tool transcripts, and live runtime. Chat sessions are stored. A transcript of the unattended coder loop is not.

## Adding an app

1. Add `fleet/catalogs/{app}.json` with the fields above and a `steps` list that matches the app's real workflow.
2. Teach the app to post a failed step to `{JOPS_URL}/alerts/log` with `app_id`, `workflow`, `step`, `outcome`, and whatever customer fields it has (`businessId`, `userId`, `email`, `workItemId`).
3. Seed an agent pair, or create them in Mission Control. Point `coder_agent` and `qa_agent` at them.
4. Set `suite_command` to a command that exits non-zero on failure. QA receives Settings variables. It does not receive platform tokens.
5. Set `deploy_target` to `netlify` or `render` and store that platform token in the secret table, not as a Settings variable.

## Tests

```bash
python -m unittest tests/test_fleet.py
```

The suite covers the secret store, protected-branch git, the file editor, catalog intake, customer-scoped issue reads, variable injection and redaction, webhook sessions, and the deploy gate. It does not call Anthropic, Stripe, GitHub, Netlify, or Render.
