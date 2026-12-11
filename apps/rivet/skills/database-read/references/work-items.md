# work_items

Rivet stores the job on `work_items`. Read these columns when a catalog step fails:

- `id` — the work item id on the log line
- `business_id`
- `title`
- `op_status` — needs_review, quoted, approved, scheduled, in_progress, completed, declined
- `billing_status`
- `estimate_state` — where the estimate engine stopped
- `contractor_notes`
- `price`
- `created_at`

`estimate_state_transitions` is the audit of estimate_state changes, keyed by `work_item_id`.

Example:

```sql
SELECT id, op_status, billing_status, estimate_state, price
FROM work_items
WHERE id = 2018
```
