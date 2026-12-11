# JOPS

JOPS watches more than one app. Each app has its own agents. Alerting, QA, and coding are skills. Rivet is the first registered app.

The host injects `JOPS_BOOTSTRAP_KEY`. The process encrypts any other secret into its database and does not write a `.env` file. Agent bash does not receive those secrets. Deploy, GitHub, and email tokens stay inside those tools.

```bash
python -m unittest tests/test_fleet.py
JOPS_BOOTSTRAP_KEY=... JOPS_INTAKE_TOKEN=... python main.py
```

`POST /alerts/log` opens a GitHub Issue when a catalog step logs `outcome=failed`. `POST /issues/report` does the same for an in-app chat report. Stage changes are emailed to the address on the issue. `GET /issues` returns only the issues for that business and user.

Mission Control is the UI. Build it once, then start the service and open the site.

```bash
cd web && npm install && npm run build && cd ..
JOPS_BOOTSTRAP_KEY=... python main.py
```

The console reads registered products, agents, skills, tools, issues, sessions, and webhooks. Token cost, schedules, and live runtime are labeled as not measured. Secret values are not shown. The UI source is `web/`. Opening it requires Google sign-in for the allowed account. Each app's files come from a clone of `origin/<default branch>` under `data/checkouts/`, which is gitignored.

## Where things live

| Folder | What it holds |
| --- | --- |
| `apps/<product>/` | One folder per product: `app.json` (catalog steps, repo, suite, deploy target, which agent roles it uses and what each gets on top) and `skills/` only that product needs. |
| `agents/` | Each agent role, written once: coder, QA, reviewer, general. |
| `skills/` | Skills every product shares. |
| `fleet/` | The engine: the loop, tools, webhooks, and storage. |
| `web/` | Mission Control. |

Adding a product is adding a folder under `apps/`. Changing how every coder behaves is one edit to `agents/coder.md`.

How the autonomous system fits together — agents, skills, tools, tasks, and webhooks — is in [ARCHITECTURE.md](ARCHITECTURE.md). The rule for changing that loop is [AGENTS.md](AGENTS.md).
