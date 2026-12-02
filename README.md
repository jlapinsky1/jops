# JOPS

JOPS watches more than one app. Each app has its own agents. Alerting, QA, and coding are skills. Rivet is the first registered app.

The host injects `JOPS_BOOTSTRAP_KEY`. The process encrypts any other secret into its database and does not write a `.env` file. Agent bash does not receive those secrets. Deploy, GitHub, and email tokens stay inside those tools.

```bash
python -m unittest tests/test_fleet.py
JOPS_BOOTSTRAP_KEY=... JOPS_INTAKE_TOKEN=... python main.py
```

`POST /alerts/log` opens a GitHub Issue when a catalog step logs `outcome=failed`. `POST /issues/report` does the same for an in-app chat report. Stage changes are emailed to the address on the issue. `GET /issues` returns only the issues for that business and user.
