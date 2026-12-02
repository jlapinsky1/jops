---
name: database-read
description: Read the app database when a catalog step fails and the stored row would explain it. Use for Supabase troubleshooting. Selects only.
---

# Database read

Call `execute_sql` with one `SELECT` or `WITH` query. The connection is the Settings variable `SUPABASE_DB_URL`. Do not pass a URL, a password, or a service-role key.

The tool refuses `INSERT`, `UPDATE`, `DELETE`, `DROP`, and any second statement. PostgreSQL is opened read-only.

Read `references/work-items.md` before choosing columns. Start from the work item id on the failed step. Compare `op_status`, `billing_status`, and `estimate_state` with the step that failed.

Keep the query narrow: a `WHERE` on `id` or `business_id`, and `max_rows` at 10 unless a count needs more.
